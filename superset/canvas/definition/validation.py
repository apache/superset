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
Whole-canvas validation and normalization.

Checks the envelope, tree integrity, each widget's nesting rules, each
child's layout under its parent and widget props, and resolves grid
collisions.

A placement whose widget doesn't resolve (see ``placements``) is kept as an
unresolved placeholder: it and its children stay as stored, so the rest of the
canvas can still be edited. Whether a persisted instance may be placed is
checked by the caller.

Widgets' behavior (nesting, sizes, child layouts, filter roles) can change
after a canvas is saved. With ``strict_nodes`` given, only those placements
are checked against it; the others keep their stored placement, so a
tightened rule never blocks edits elsewhere. Props are validated where they
were written (``props_nodes``), so a write can't introduce an error but
never fails over props it didn't touch. Tree integrity is always checked.

Grids named in ``tidy`` have their rows evened out and are compacted upward
once resolved; see ``grid``. No other write compacts.

Placements named in ``grow`` that are shorter than the minimum where they sit,
say one saved before its widget's minimum was raised, grow to it in place
rather than failing that check, pushing what they then overlap straight down.
In a grid that also holds a placement kept as stored because it no longer fits,
what they overlap resolves as it does on a drop instead. A write passes the
placements it touched without asking for a height.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError
from superset_core.canvas import GridPlacement, WidgetResolver
from superset_core.canvas.base import MAX_GRID_ROW, MAX_GRID_ROW_SPAN
from superset_core.widgets import Widget

from superset.canvas.definition.grid import (
    compact,
    compact_grid,
    equalized,
    grown_grid,
    Rect,
    resolve_grid,
    span_errors,
    SpanLimits,
    unpositioned,
)
from superset.canvas.definition.placements import (
    placement_types,
    row_limits,
    upgrade_inline_props,
)
from superset.canvas.definition.registry import (
    get_widget_resolver,
    get_widget_types,
    WidgetTypes,
)
from superset.canvas.definition.schemas import (
    CanvasDefinition,
    ROOT_ID,
    SCOPE_FIELDS,
)
from superset.widgets.format_validation import control_value_errors

# The behavior a placement needs to own each kind of scope override.
SCOPE_ROLES = {
    "filter": ("filter", "a filter"),
    "crossFilter": ("emits_filters", "a cross-filter source"),
    "customization": ("customization", "a customization"),
}


@dataclass(frozen=True)
class Issue:
    path: str
    message: str


class DefinitionValidationError(ValueError):
    def __init__(self, issues: list[Issue]) -> None:
        self.issues = issues
        # The operation that likely caused the first issue, when the
        # definition came from applying operations.
        self.operation: int | None = None
        super().__init__("; ".join(f"{i.path}: {i.message}" for i in issues))


def pointer(*parts: object) -> str:
    return "/" + "/".join(
        str(part).replace("~", "~0").replace("/", "~1") for part in parts
    )


def request_pointer(loc: tuple[int | str, ...]) -> str:
    """
    A request validation error's location as a JSON pointer into the body.

    Pydantic puts the matched op tag after an op's index (``ops/0/add/layout``);
    the body has no such level.
    """
    parts = list(loc)
    if len(parts) > 2 and parts[0] == "ops" and isinstance(parts[1], int):
        del parts[2]
    return pointer(*parts)


def _pydantic_issues(prefix: tuple[object, ...], ex: ValidationError) -> list[Issue]:
    return [
        Issue(pointer(*prefix, *error["loc"]), error["msg"]) for error in ex.errors()
    ]


class _EmptyLayout(BaseModel):
    model_config = {"extra": "forbid"}


class _Validator:
    def __init__(
        self,
        raw: dict[str, Any],
        widget_types: WidgetTypes,
        resolver: WidgetResolver,
        strict_nodes: Iterable[str] | None,
        props_nodes: Iterable[str] | None,
        tidy: Iterable[str] = (),
        shrink: Iterable[str] = (),
        previous_props: dict[str, dict[str, Any]] | None = None,
        grow: Iterable[str] = (),
    ) -> None:
        self.raw = raw
        self.previous_props = previous_props or {}
        self.tidy = set(tidy)
        self.shrink = set(shrink)
        self.grow = set(grow)
        self.widget_types = widget_types
        self.resolver = resolver
        self.strict = None if strict_nodes is None else set(strict_nodes)
        self.props_nodes = None if props_nodes is None else set(props_nodes)
        self.issues: list[Issue] = []
        self.parents: dict[str, str] = {}
        self.node_types: dict[str, type[Widget]] = {}
        self.unresolved: set[str] = set()

    def fail(self, path: str, message: str) -> None:
        self.issues.append(Issue(path, message))

    def is_strict(self, node_id: str) -> bool:
        return self.strict is None or node_id in self.strict

    def wrote_props(self, node_id: str) -> bool:
        return self.props_nodes is None or node_id in self.props_nodes

    def widget_id(self, node_id: str) -> str:
        return self.node_types[node_id].widget_type

    def run(self) -> dict[str, Any]:
        try:
            canvas = CanvasDefinition.model_validate(self.raw)
        except ValidationError as ex:
            raise DefinitionValidationError(_pydantic_issues((), ex)) from ex
        doc = canvas.model_dump(mode="json", by_alias=True, exclude_none=True)
        upgrade_inline_props(doc, self.widget_types)

        self._check_tree(doc)
        self._check_widgets(doc)
        self._check_nesting()
        self._check_interactions(doc)
        self._check_settings(doc)
        if not self.issues:
            self._resolve_layouts(doc)
        if self.issues:
            raise DefinitionValidationError(self.issues)
        return doc

    def _children_of(self, doc: dict[str, Any], parent_id: str) -> list[str]:
        if parent_id == ROOT_ID:
            return doc["root"]["children"]
        return doc["nodes"][parent_id].get("children") or []

    def _check_tree(self, doc: dict[str, Any]) -> None:
        nodes = doc["nodes"]
        containers = [ROOT_ID, *(i for i, n in nodes.items() if "children" in n)]
        for parent_id in containers:
            for index, child_id in enumerate(self._children_of(doc, parent_id)):
                path = (
                    pointer("root", "children", index)
                    if parent_id == ROOT_ID
                    else pointer("nodes", parent_id, "children", index)
                )
                if child_id not in nodes:
                    self.fail(path, f"unknown node {child_id!r}")
                elif child_id in self.parents:
                    self.fail(path, f"node {child_id!r} has more than one parent")
                else:
                    self.parents[child_id] = parent_id

        # Every node has one parent, so any node the root cannot reach sits on
        # a cycle or is an orphan.
        reachable: set[str] = set()
        stack = list(doc["root"]["children"])
        while stack:
            node_id = stack.pop()
            if node_id in reachable or node_id not in nodes:
                continue
            reachable.add(node_id)
            stack.extend(nodes[node_id].get("children") or [])
        for node_id in nodes:
            if node_id not in reachable:
                self.fail(pointer("nodes", node_id), "not reachable from the root")

    def _check_widgets(self, doc: dict[str, Any]) -> None:
        nodes = doc["nodes"]
        resolved = placement_types(nodes, self.widget_types, self.resolver)
        # An instance may be placed more than once; everything the canvas
        # tracks (placement, scopes, values) is keyed by placement.
        for node_id, node in nodes.items():
            widget = resolved.get(node_id)
            if widget is not None and (
                widget.behavior.container or not node.get("children")
            ):
                self.node_types[node_id] = widget
                if widget.behavior.container:
                    node.setdefault("children", [])
                else:
                    node.pop("children", None)
                if "widgetType" in node:
                    if not widget.behavior.structural and self.is_strict(node_id):
                        self.fail(
                            pointer("nodes", node_id, "widgetType"),
                            f"a {widget.widget_type} widget is its own entity: "
                            "place it by widgetId",
                        )
                    if self.wrote_props(node_id):
                        # Stored as parsed, so the dataset check and every
                        # reader see the id the controls model reads.
                        node["props"] = widget.normalize_control_values(node["props"])
                        self._check_props(node_id, widget, node["props"])
                elif self.props_nodes is not None and node_id in self.props_nodes:
                    stored = self.resolver.widgets({node["widgetId"]})
                    if node["widgetId"] in stored:
                        self._check_props(
                            node_id, widget, stored[node["widgetId"]].props
                        )
                continue
            self.unresolved.add(node_id)
            if "widgetType" in node and self.wrote_props(node_id):
                self.fail(
                    pointer("nodes", node_id, "widgetType"),
                    f"unknown widget type {node['widgetType']!r}, or props at a schema "
                    "version it doesn't support",
                )

    def _check_props(
        self, node_id: str, widget: type[Widget], props: dict[str, Any]
    ) -> None:
        for error in control_value_errors(
            widget, props, self.previous_props.get(node_id)
        ):
            self.fail(
                pointer("nodes", node_id, "props", *error["loc"]), error["message"]
            )

    def _check_nesting(self) -> None:
        for node_id, parent_id in self.parents.items():
            widget = self.node_types.get(node_id)
            if widget is None or not self.is_strict(node_id):
                continue
            accepted: frozenset[str] | None = None
            if parent_id == ROOT_ID:
                parent_type = ROOT_ID
            elif parent_id in self.node_types:
                parent_type = self.widget_id(parent_id)
                accepted = self.node_types[parent_id].behavior.accepted_children
            else:
                continue
            widget_type = widget.widget_type
            allowed_parents = widget.behavior.allowed_parents
            allowed = (accepted is None or widget_type in accepted) and (
                allowed_parents is None or parent_type in allowed_parents
            )
            if not allowed:
                self.fail(
                    pointer("nodes", node_id),
                    f"a {widget_type} widget cannot be placed in {parent_type}",
                )

    def _check_interactions(self, doc: dict[str, Any]) -> None:
        nodes = doc["nodes"]
        for kind, field_name in SCOPE_FIELDS.items():
            role, noun = SCOPE_ROLES[kind]
            for owner_id, scope in doc["interactions"][field_name].items():
                path = ("interactions", field_name, owner_id)
                if owner_id not in nodes:
                    self.fail(pointer(*path), f"unknown node {owner_id!r}")
                    continue
                strict = self.is_strict(owner_id)
                owner = self.node_types.get(owner_id)
                if strict and owner is not None and not getattr(owner.behavior, role):
                    self.fail(pointer(*path), f"node {owner_id!r} is not {noun}")
                for field in ("targets", "exclude"):
                    for index, target in enumerate(scope[field]):
                        target_widget = self.node_types.get(target)
                        if target not in nodes:
                            self.fail(
                                pointer(*path, field, index),
                                f"unknown node {target!r}",
                            )
                        elif (
                            strict
                            and target_widget is not None
                            and not target_widget.behavior.filterable
                        ):
                            self.fail(
                                pointer(*path, field, index),
                                f"node {target!r} cannot be filtered",
                            )

    def _check_settings(self, doc: dict[str, Any]) -> None:
        for section, key in (("refresh", "exempt"), ("display", "hiddenTitles")):
            for index, node_id in enumerate(doc["settings"][section][key]):
                if node_id not in doc["nodes"]:
                    self.fail(
                        pointer("settings", section, key, index),
                        f"unknown node {node_id!r}",
                    )

    def _resolve_layouts(self, doc: dict[str, Any]) -> None:
        # Deepest containers first: each grows to fit its children before its
        # parent places it, so a push-down inside a container never spills
        # over the widgets below it.
        containers = sorted(
            (i for i, w in self.node_types.items() if w.behavior.container),
            key=self._depth,
            reverse=True,
        )
        content_rows: dict[str, int] = {}
        for node_id in containers:
            widget = self.node_types[node_id]
            columns = widget.behavior.grid_columns
            rects = self._resolve_children(
                doc,
                node_id,
                columns,
                widget.behavior.child_layout_model or _EmptyLayout,
            )
            if columns is not None:
                rows = max((r.row + r.row_span - 1 for r in rects), default=0)
            else:
                rows = max(
                    (
                        content_rows.get(child_id, 0)
                        for child_id in self._children_of(doc, node_id)
                    ),
                    default=0,
                )
            content_rows[node_id] = widget.content_rows(
                doc["nodes"][node_id].get("props"), rows
            )
            self._fit(doc, node_id, content_rows[node_id])
        self._resolve_children(doc, ROOT_ID, doc["root"]["layout"]["columns"], None)

    def _depth(self, node_id: str) -> int:
        depth = 0
        while (node_id := self.parents.get(node_id, ROOT_ID)) != ROOT_ID:
            depth += 1
        return depth

    def _fit(self, doc: dict[str, Any], node_id: str, rows: int) -> None:
        """
        Size a container placed on its parent's grid to ``rows`` rows: grown
        whenever its content needs it, shrunk only when a write took content
        out of it (``shrink``), so a container someone sized taller than what
        is in it keeps that height until something leaves it.
        """
        parent_id = self.parents.get(node_id, ROOT_ID)
        if node_id in self.shrink and parent_id != ROOT_ID:
            # Content taken out of it was taken out of what holds it too: a
            # group in a group, or a tab, which its tabs container sizes.
            self.shrink.add(parent_id)
        parent = self.node_types.get(parent_id)
        on_grid = parent_id == ROOT_ID or (
            parent is not None and parent.behavior.grid_columns is not None
        )
        layout = doc["nodes"][node_id].get("layout")
        if on_grid and isinstance(layout, dict):
            # Clamped rather than refused: content taller than a widget can
            # span is clipped, where a refusal would also block the write
            # that narrows the container back and let it grow in the first
            # place (a write that only adds to a container never names its
            # layout).
            current = layout.get("rowSpan") or 1
            if current < rows:
                layout["rowSpan"] = min(rows, MAX_GRID_ROW_SPAN)
            elif rows and current > rows and node_id in self.shrink:
                # Not below its type's minimum, which later writes enforce.
                layout["rowSpan"] = max(
                    rows, self.node_types[node_id].ui.min_row_span or 1
                )

    def _resolve_children(
        self,
        doc: dict[str, Any],
        parent_id: str,
        columns: int | None,
        child_model: type[BaseModel] | None,
    ) -> list[Rect]:
        children = self._children_of(doc, parent_id)
        model = GridPlacement if columns is not None else child_model
        assert model is not None  # noqa: S101
        layouts: list[dict[str, Any]] = []
        limits = self._row_limits(doc, parent_id, children)
        # Children whose stored layout no longer fits a changed rule, kept as
        # stored and auto-placed when resolving the grid.
        kept: set[str] = set()
        # By index, the row span each child in ``grow`` grows to, or None.
        grown: dict[int, int | None] = {}
        for index, (child_id, rows) in enumerate(zip(children, limits, strict=True)):
            layout_path = ("nodes", child_id, "layout")
            strict = self.is_strict(child_id)
            try:
                layout = model.model_validate(
                    doc["nodes"][child_id]["layout"]
                ).model_dump(mode="json", by_alias=True, exclude_none=True)
            except ValidationError as ex:
                if strict:
                    self.issues.extend(_pydantic_issues(layout_path, ex))
                    continue
                kept.add(child_id)
                layouts.append({})
                continue
            row_span = grown[index] = self._grown(child_id, layout, rows, columns)
            if columns is not None and strict:
                for message in [
                    *span_errors(layout, columns),
                    *self._size_errors(child_id, layout, columns, rows, row_span),
                ]:
                    self.fail(pointer(*layout_path), message)
            elif columns is not None and span_errors(layout, columns):
                # Its grid narrowed since it was placed: auto-placed at the
                # size it had, as wide as the grid allows.
                kept.add(child_id)
                layouts.append(unpositioned(layout, columns))
                continue
            layouts.append(layout)
            doc["nodes"][child_id]["layout"] = layout

        if columns is None or len(layouts) != len(children):
            return []
        rects, stored = self._settle(
            parent_id, limits, layouts, columns, tidy=not kept, grown=grown
        )
        self._check_rows(children, rects)
        for child_id, layout in zip(children, stored, strict=True):
            if child_id not in kept:
                doc["nodes"][child_id]["layout"] = layout
        return rects

    def _grown(
        self,
        child_id: str,
        layout: dict[str, Any],
        rows: SpanLimits,
        columns: int | None,
    ) -> int | None:
        """The row span a child in ``grow`` grows to, if under its minimum."""
        row_span = layout.get("rowSpan") or 1
        if (
            columns is not None
            and child_id in self.grow
            and row_span < (rows.min_row_span or 1)
        ):
            return rows.clamp(row_span)
        return None

    def _settle(
        self,
        parent_id: str,
        limits: list[SpanLimits],
        layouts: list[dict[str, Any]],
        columns: int,
        tidy: bool,
        grown: dict[int, int | None],
    ) -> tuple[list[Rect], list[dict[str, Any]]]:
        """
        Resolve a grid, tidying it if a write asked to, and growing the
        children ``grown`` gives a row span (by index) to it.
        """
        row_spans = {index: span for index, span in grown.items() if span}
        # Not a grid holding kept children (``tidy`` false): those resolve
        # from a layout that is never stored, so tidying would not hold.
        if tidy and parent_id in self.tidy:
            return compact_grid(
                self._evened(limits, layouts, columns, row_spans), columns
            )
        if row_spans and tidy:
            return grown_grid(layouts, columns, row_spans)
        # Beside kept children, pinning what a grown one pushes doesn't hold
        # either: a kept child can land elsewhere on the next read and displace
        # it. Resolved at its new height, the grid saves what it renders.
        return resolve_grid(
            [
                {**layout, "rowSpan": row_spans[index]}
                if index in row_spans
                else layout
                for index, layout in enumerate(layouts)
            ],
            columns,
        )

    def _evened(
        self,
        limits: list[SpanLimits],
        layouts: list[dict[str, Any]],
        columns: int,
        row_spans: dict[int, int],
    ) -> list[dict[str, Any]]:
        """
        ``layouts`` with each row's heights evened out, the children in
        ``row_spans`` (by index) grown to theirs first; see ``equalized``.
        """
        rects, _ = resolve_grid(layouts, columns)
        rects = compact(
            [
                Rect(
                    rect.col,
                    rect.row,
                    rect.col_span,
                    row_spans.get(index, rect.row_span),
                )
                for index, rect in enumerate(rects)
            ],
            keep_gaps=True,
        )
        # Grown in place: a taller row pushes what is under it straight down,
        # where ``resolve_grid`` would slide it sideways as it does a drop.
        # Pushed down, a widget can start a row with others, so even out again
        # until nothing changes: heights only grow, so this settles, and a
        # second tidy then finds nothing to do.
        grown = rects
        for _ in range(len(rects) + 1):
            evened = compact(
                [
                    Rect(rect.col, rect.row, rect.col_span, span)
                    for rect, span in zip(grown, equalized(grown, limits), strict=True)
                ]
            )
            if evened == grown:
                break
            grown = evened
        return [
            {**layout, "col": rect.col, "row": rect.row, "rowSpan": rect.row_span}
            for layout, rect in zip(layouts, grown, strict=True)
        ]

    def _check_rows(self, children: list[str], rects: list[Rect]) -> None:
        """Push-down can carry a widget past where any write may place one."""
        for child_id, rect in zip(children, rects, strict=True):
            if rect.row > MAX_GRID_ROW:
                self.fail(
                    pointer("nodes", child_id, "layout", "row"),
                    f"pushed down to row {rect.row}, past the last row "
                    f"({MAX_GRID_ROW})",
                )

    def _row_limits(
        self, doc: dict[str, Any], parent_id: str, children: list[str]
    ) -> list[SpanLimits]:
        """Each child's row span limits where ``parent_id`` places it."""
        parent = self.node_types.get(parent_id)
        props = (doc["nodes"].get(parent_id) or {}).get("props")
        return [
            row_limits(widget, parent, props)
            if (widget := self.node_types.get(child)) is not None
            else SpanLimits()
            for child in children
        ]

    def _size_errors(
        self,
        node_id: str,
        layout: dict[str, Any],
        columns: int,
        rows: SpanLimits,
        grown: int | None = None,
    ) -> list[str]:
        """Reasons ``layout`` breaks its widget's span limits; ``grown`` is the
        row span it grows to instead of its own (see ``_grown``)."""
        widget = self.node_types.get(node_id)
        if widget is None:
            return []
        ui = widget.ui
        errors = []
        spans = {
            "colSpan": (
                layout.get("colSpan") or columns,
                ui.min_col_span,
                ui.max_col_span,
            ),
            "rowSpan": (
                grown or layout.get("rowSpan") or 1,
                rows.min_row_span,
                rows.max_row_span,
            ),
        }
        for name, (span, minimum, maximum) in spans.items():
            if minimum is not None and span < minimum:
                errors.append(f"{name} {span} is below the minimum of {minimum}")
            if maximum is not None and span > maximum:
                errors.append(f"{name} {span} is above the maximum of {maximum}")
        return errors


def normalize_definition(
    raw: dict[str, Any],
    widget_types: WidgetTypes | None = None,
    resolver: WidgetResolver | None = None,
    strict_nodes: Iterable[str] | None = None,
    props_nodes: Iterable[str] | None = None,
    tidy: Iterable[str] = (),
    shrink: Iterable[str] = (),
    previous_props: dict[str, dict[str, Any]] | None = None,
    grow: Iterable[str] = (),
) -> dict[str, Any]:
    """
    Validate ``raw`` and return the normalized canvas to store.

    ``strict_nodes`` limits the widget behavior checks to those placements, and
    ``props_nodes`` the props checks; ``None`` checks every placement.
    ``tidy`` names the grids (``"root"`` or a container) to even out and
    compact, and ``shrink`` the containers a write took content out of, which
    shrink back to fit. Placements in ``grow`` under their row minimum grow
    to it instead of failing.
    Raises ``DefinitionValidationError`` listing every problem found, each
    with a JSON-pointer path into the canvas.
    """
    return _Validator(
        raw,
        get_widget_types() if widget_types is None else widget_types,
        resolver or get_widget_resolver(),
        strict_nodes,
        props_nodes,
        tidy,
        shrink,
        previous_props,
        grow,
    ).run()
