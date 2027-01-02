# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""
What a renderer needs besides the stored definition.

Placement rules live on the server only: ``placements`` gives every node on a
grid its resolved position, auto-placed nodes included, so clients render
without re-implementing auto-placement and collision push-down.
``widgetTypes`` maps placements to their widget so clients pick a renderer;
placements that don't resolve, including those of a type unavailable to the
request, are left out and render as placeholders.
``gridColumns`` gives the column count of each grid container, whose
children's placements are in its own grid units. ``layoutConstraints`` gives
the span limits a widget declares, so a client that lets the user drag and
resize clamps to the same bounds the server validates against. For a container
it also carries the row minimum its own content imposes, which validation
enforces by growing the container to fit (see ``_fit``) and which no declared
limit describes. ``chromeRows`` gives what a container keeps above its grid for
its own chrome, which is what that growing adds on top. ``titles`` gives the
title shown above each placement of a widget entity: its name, unless the
widget labels itself or the canvas' ``display.hiddenTitles`` lists the node.
``widgets`` holds the content of the widget entities placements hold, keyed by
UUID: whoever can read the canvas can read the widgets it places, except those
of a type unavailable to the request, which no renderer may read.

``layouts`` gives each node's *stored* layout, which is what placement is
resolved from and is not recoverable from ``placements``: an auto-placed node
has no stored ``col``/``row`` at all, and validation writes a collided node's
pushed-down ``row`` back to its layout. ``childOrder`` gives each grid's
children in reading order, which the ``place`` operation rewrites when a drop
lands on an earlier sibling. A client previewing a drag needs both to reach the
same answer the server will.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from superset_core.canvas import GridPlacement, WidgetResolver
from superset_core.widgets import Widget, WidgetUi

from superset.canvas.definition.grid import (
    resolve_grid,
    span_errors,
    SpanLimits,
    unpositioned,
)
from superset.canvas.definition.pending import widget_payload
from superset.canvas.definition.placements import (
    placement_types,
    row_limits,
    upgrade_entities,
)
from superset.canvas.definition.registry import (
    get_widget_resolver,
    get_widget_types,
    widget_type_unavailable,
    WidgetTypes,
)
from superset.canvas.definition.schemas import ROOT_ID


def render_context(
    definition: dict[str, Any],
    widget_types: WidgetTypes | None = None,
    resolver: WidgetResolver | None = None,
) -> dict[str, Any]:
    nodes = definition["nodes"]
    resolver = resolver or get_widget_resolver()
    widget_types = get_widget_types() if widget_types is None else widget_types
    node_types = placement_types(nodes, widget_types, resolver)
    widgets = upgrade_entities(
        resolver.widgets(
            {node["widgetId"] for node in nodes.values() if node.get("widgetId")}
        ),
        widget_types,
    )
    hidden = {
        widget_type
        for widget_type in {entity.widget_type for entity in widgets.values()}
        if widget_type_unavailable(widget_type)
    }
    widgets = {
        widget_id: entity
        for widget_id, entity in widgets.items()
        if entity.widget_type not in hidden
    }
    type_ids = {node_id: w.widget_type for node_id, w in node_types.items()}

    grids: list[tuple[str, list[str], int]] = [
        (
            ROOT_ID,
            definition["root"]["children"],
            definition["root"]["layout"]["columns"],
        )
    ]
    grid_columns: dict[str, int] = {}
    for node_id, widget in node_types.items():
        columns = widget.behavior.grid_columns
        if widget.behavior.container and columns is not None:
            grids.append((node_id, nodes[node_id].get("children") or [], columns))
            grid_columns[node_id] = columns

    placements: dict[str, dict[str, int]] = {}
    stored_layouts: dict[str, dict[str, Any]] = {}
    grid_extents: dict[str, int] = {}
    for parent, children, columns in grids:
        layouts = [_grid_layout(nodes[c]["layout"], columns) for c in children]
        rects, _ = resolve_grid(layouts, columns)
        for child, rect, layout in zip(children, rects, layouts, strict=True):
            placements[child] = {
                "col": rect.col,
                "row": rect.row,
                "colSpan": rect.col_span,
                "rowSpan": rect.row_span,
            }
            stored_layouts[child] = layout
        grid_extents[parent] = max((r.row + r.row_span - 1 for r in rects), default=0)

    content_rows = _content_rows(nodes, node_types, grid_extents)
    parents = {child: parent for parent, children, _ in grids for child in children}
    row_spans = {
        node_id: row_limits(
            widget,
            node_types.get(parents[node_id]),
            (nodes.get(parents[node_id]) or {}).get("props"),
        )
        for node_id, widget in node_types.items()
        if node_id in parents
    }
    hidden_titles = set(
        definition.get("settings", {}).get("display", {}).get("hiddenTitles", [])
    )
    titles = {
        node_id: widgets[widget_id].name
        for node_id, widget in node_types.items()
        if (widget_id := nodes[node_id].get("widgetId")) in widgets
        and widget.ui.show_title
        and node_id not in hidden_titles
    }
    return {
        "widgetTypes": type_ids,
        "placements": placements,
        "layouts": stored_layouts,
        "childOrder": {parent: list(children) for parent, children, _ in grids},
        "gridColumns": grid_columns,
        # What a container keeps for itself above its grid. Validation grows a
        # container to its children's extent plus this (``_fit``), and a client
        # previewing a drop has to grow it the same way or the last row of a
        # group is drawn outside the group's box until the write comes back.
        "chromeRows": {
            node_id: widget.ui.chrome_rows
            for node_id, widget in node_types.items()
            if node_id in placements and widget.ui.chrome_rows
        },
        "layoutConstraints": {
            node_id: constraints
            for node_id, widget in node_types.items()
            if node_id in placements
            and (
                constraints := _span_constraints(
                    widget.ui, row_spans[node_id], content_rows.get(node_id, 0)
                )
            )
        },
        "titles": titles,
        "widgets": widget_payload(widgets),
    }


def _content_rows(
    nodes: dict[str, Any],
    node_types: dict[str, type[Widget]],
    grid_extents: dict[str, int],
) -> dict[str, int]:
    """
    Rows each container's content needs, which validation grows it to fit.

    Mirrors ``_resolve_layouts``: a grid container takes the extent of its own
    children, a container that is not a grid takes the tallest of its
    children's, and either way its chrome is added on top. Deepest first, so a
    container holding a container sees the inner one's height already resolved
    -- which is the case that makes a non-grid container's own minimum
    anything other than zero.
    """
    parents = {
        child: node_id
        for node_id, node in nodes.items()
        for child in (node.get("children") or [])
    }

    def depth(node_id: str) -> int:
        levels = 0
        while (node_id := parents.get(node_id, ROOT_ID)) != ROOT_ID:
            levels += 1
        return levels

    containers = sorted(
        (i for i, w in node_types.items() if w.behavior.container),
        key=depth,
        reverse=True,
    )
    content_rows: dict[str, int] = {}
    for node_id in containers:
        widget = node_types[node_id]
        if widget.behavior.grid_columns is not None:
            rows = grid_extents.get(node_id, 0)
        else:
            rows = max(
                (
                    content_rows.get(child, 0)
                    for child in (nodes[node_id].get("children") or [])
                ),
                default=0,
            )
        content_rows[node_id] = widget.content_rows(nodes[node_id].get("props"), rows)
    return content_rows


def _span_constraints(
    ui: WidgetUi, rows: SpanLimits, content_rows: int = 0
) -> dict[str, int]:
    """
    A widget's span limits, omitting the ones it leaves open. ``rows`` is its
    row span limits where it is placed; see ``row_limits``.

    ``content_rows`` is the rows a container's children occupy. Validation
    grows a container to fit them and never shrinks it, so that is a real
    minimum even though the widget declares none: without it a client dragging
    a container's top edge down would compute the shrink against 1, send a
    span the server replaces, and move the container's bottom edge down into
    whatever sits below instead of shrinking it.
    """
    # A minimum of one row is what every widget already gets, so it is left
    # out rather than sent as a constraint that constrains nothing.
    minimum = max(rows.min_row_span or 0, content_rows)
    default_col, default_row = ui.default_size or (None, None)
    limits = {
        "minColSpan": ui.min_col_span,
        "maxColSpan": ui.max_col_span,
        "minRowSpan": minimum if minimum > 1 else None,
        "maxRowSpan": rows.max_row_span,
        # Its natural size, for a client that moves it onto a grid laid out
        # differently from the one it came from.
        "defaultColSpan": default_col,
        "defaultRowSpan": default_row,
    }
    return {name: limit for name, limit in limits.items() if limit is not None}


def _grid_layout(layout: dict[str, Any], columns: int) -> dict[str, Any]:
    """A stored layout as grid placement; one kept from another layout model,
    or that overflows a grid narrowed since, is auto-placed instead -- the
    latter at the size it had."""
    try:
        placement = GridPlacement.model_validate(layout).model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
    except ValidationError:
        return {}
    return (
        unpositioned(placement, columns)
        if span_errors(placement, columns)
        else placement
    )
