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
Conversion of a dashboard into canvas operations.

A dashboard is a ``position_json`` tree of rows, columns, tabs, charts and
text, plus ``json_metadata`` holding native filters, cross-filter scopes and
page settings. A canvas is a grid of placements with the same kinds of
content, so most of a dashboard maps one to one:

- a ``ROW`` becomes a band of the parent grid, each child ``width`` (of 12)
  scaled to the grid's columns and each ``height`` (in 8px units) to rows;
- a ``COLUMN`` is a stack: its children go in the column's columns, one band
  under another, on the same grid;
- ``TABS`` and ``TAB`` become ``tabs`` and ``tab``;
- a ``CHART`` becomes a ``chart`` widget holding the saved chart, ``MARKDOWN``,
  ``HEADER`` and ``DIVIDER`` become ``markdown``;
- native filters become filter widgets in a ``filter.bar`` at the top, their
  scope ``auto`` when it was the whole dashboard and an explicit list otherwise.
  A select filter keeps single selection and "inverse selection"; a time range
  filter sets each chart's own time range, as on the dashboard;
- page settings map to canvas settings. No canvas widget emits cross-filters,
  so a dashboard with cross-filtering on gets one report entry for it.

Anything a canvas doesn't model is listed in the conversion report rather
than blocking the conversion, so the result is reviewed, not guessed at.
The functions here are pure: the command around them reads the dashboard
and applies the operations.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from superset.canvas.definition.placements import new_placement_id
from superset.canvas.definition.schemas import ROOT_ID
from superset.utils import json
from superset.widgets.filter_bar_layout import (
    horizontal_bar_rows,
    vertical_bar_rows,
)

# Dashboard layout: 12 columns, heights in 8px units (``GRID_BASE_UNIT``).
DASHBOARD_COLUMNS = 12
DASHBOARD_BASE_UNIT = 8
DASHBOARD_DEFAULT_WIDTH = 4
DASHBOARD_DEFAULT_HEIGHT = 50
# Canvas grid: rows of ``row_unit`` px separated by ``gap`` px (``RootLayout``).
CANVAS_COLUMNS = 24
CANVAS_ROW_UNIT = 40
CANVAS_GAP = 16
# A canvas card's padding on each side (``CARD_PADDING_UNITS`` in the frontend).
CARD_PADDING_PX = 16
# The tab bar the canvas adds above a tabs container's children.
TABS_CHROME_ROWS = 1
# Filters on the bar: the ``filter.select`` default size.
FILTER_COL_SPAN = 6
FILTER_ROW_SPAN = 2
# A vertical bar, as the dashboard's left panel: its width on the root grid,
# about the panel's 250px on a typical screen.
FILTER_BAR_COLUMNS = 4

HEADER_LEVELS = {"LARGE_HEADER": "#", "MEDIUM_HEADER": "##", "SMALL_HEADER": "###"}
# A header or divider card: one row is all padding, so it would show nothing.
TEXT_ROWS = 2

# Native filter types, as the dashboard's filter config modal names them.
FILTER_TYPE_NAMES = {
    "filter_range": "numerical range",
    "filter_timecolumn": "time column",
    "filter_timegrain": "time grain",
}

# A select filter's match modes besides an exact one, which the canvas
# filter's IN cannot express.
OPERATOR_TYPE_NAMES = {
    "ilike_contains": "contain the text",
    "ilike_starts_with": "start with the text",
    "ilike_ends_with": "end with the text",
}

# Dashboard metadata that a canvas has no equivalent for; reported when set.
UNSUPPORTED_METADATA = {
    "expanded_slices": "expanded charts",
    "default_filters": "legacy default filters",
    "filter_scopes": "legacy filter scopes",
    "async_mode": "the dashboard's async mode",
    "custom_time_presets": "custom time range presets",
    "chart_customization_config": "chart customizations",
}


@dataclass(frozen=True)
class ChartInfo:
    """What the conversion needs to know about a chart the dashboard shows."""

    id: int
    name: str
    # Whether the converting user may read it; an unreadable chart is left out.
    readable: bool = True


@dataclass(frozen=True)
class Issue:
    """One thing the conversion could not carry over."""

    code: str
    message: str
    # The dashboard component or filter it concerns, when there is one.
    source: str | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.source is not None:
            payload["source"] = self.source
        return payload


@dataclass
class Conversion:
    """The operations that build the canvas, and what was left out."""

    ops: list[dict[str, Any]] = field(default_factory=list)
    report: list[Issue] = field(default_factory=list)
    # Canvas placement ids of each converted chart, by chart id: a chart the
    # dashboard shows twice has two placements.
    chart_nodes: dict[int, list[str]] = field(default_factory=dict)


def rows_for_height(height: Any) -> int:
    """
    Canvas rows covering a dashboard height in 8px units: ``n`` rows span
    ``n * row_unit + (n - 1) * gap`` pixels.
    """
    units = height if isinstance(height, (int, float)) and height > 0 else None
    pixels = (units or DASHBOARD_DEFAULT_HEIGHT) * DASHBOARD_BASE_UNIT
    return max(1, round((pixels + CANVAS_GAP) / (CANVAS_ROW_UNIT + CANVAS_GAP)))


def text_rows_for_height(height: Any) -> int:
    """
    Canvas rows giving a markdown block at least the dashboard's height for
    its text: a canvas card's padding comes on top, so text that filled the
    dashboard's block isn't pushed out of view.
    """
    units = height if isinstance(height, (int, float)) and height > 0 else None
    pixels = (units or DASHBOARD_DEFAULT_HEIGHT) * DASHBOARD_BASE_UNIT
    pixels += 2 * CARD_PADDING_PX
    return max(1, math.ceil((pixels + CANVAS_GAP) / (CANVAS_ROW_UNIT + CANVAS_GAP)))


def span_for_width(width: Any, columns: int, of: int) -> int:
    """``width`` dashboard units out of ``of`` as a span on a ``columns`` grid."""
    units = width if isinstance(width, (int, float)) and width > 0 else None
    span = round((units or DASHBOARD_DEFAULT_WIDTH) * columns / max(of, 1))
    return max(1, min(columns, span))


class _Converter:
    def __init__(
        self,
        position: dict[str, Any],
        metadata: dict[str, Any],
        charts: dict[int, ChartInfo],
        readable_datasets: set[int] | None,
    ) -> None:
        self.position = position
        self.metadata = metadata
        self.charts = charts
        self.readable_datasets = readable_datasets
        self.result = Conversion()
        self.taken: set[str] = set()
        # Canvas placement id of each converted native filter, by filter id.
        self.filter_nodes: dict[str, str] = {}
        # Whether a select filter takes typed values, said once per conversion.
        self.creatable_selects = False
        # Dashboard component ids on the path to each chart placement, by
        # node id, for filter and cross-filter scopes, which name tabs and the
        # root.
        self.node_paths: dict[str, list[str]] = {}

    # -- helpers ----------------------------------------------------------

    def new_id(self, base: str) -> str:
        node_id = new_placement_id(base, self.taken)
        self.taken.add(node_id)
        return node_id

    def report(self, code: str, message: str, source: str | None = None) -> None:
        self.result.report.append(Issue(code, message, source))

    def component(self, component_id: str) -> dict[str, Any] | None:
        component = self.position.get(component_id)
        return component if isinstance(component, dict) else None

    def children(self, component: dict[str, Any]) -> list[str]:
        children = component.get("children")
        return [c for c in children if isinstance(c, str)] if children else []

    def add(self, op: dict[str, Any]) -> None:
        self.result.ops.append({"op": "add", **op})

    # -- layout -----------------------------------------------------------

    def convert(self) -> Conversion:
        root = self.component("ROOT_ID") or {}
        # The root usually holds a GRID, but a dashboard whose top level is
        # tabs puts the TABS straight under the root.
        top: list[str] = []
        for child_id in self.children(root):
            child = self.component(child_id)
            if child is not None and child.get("type") == "GRID":
                top.extend(self.children(child))
            else:
                top.append(child_id)
        bar = self.filter_bar()
        vertical = bar is not None and bar["props"]["orientation"] == "vertical"
        # A vertical bar is the dashboard's left panel: it takes the first
        # columns for the content's full height, and the bands lay out beside
        # it. A horizontal bar is a band of its own above the content.
        start_row = 1 if vertical or bar is None else 1 + bar["layout"]["rowSpan"]
        content_rows = self.place_band_children(
            top,
            parent=ROOT_ID,
            columns=CANVAS_COLUMNS - FILTER_BAR_COLUMNS if vertical else CANVAS_COLUMNS,
            width_units=DASHBOARD_COLUMNS,
            start_row=start_row,
            path=["ROOT_ID", "GRID_ID"],
            col_offset=FILTER_BAR_COLUMNS if vertical else 0,
        )
        del content_rows
        self.filter_scopes()
        self.cross_filter_scopes()
        self.settings()
        self.unsupported_metadata()
        return self.result

    def place_band_children(
        self,
        children: Iterable[str],
        *,
        parent: str,
        columns: int,
        width_units: int,
        start_row: int,
        path: list[str],
        col_offset: int = 0,
    ) -> int:
        """
        Place a grid container's children: each dashboard row becomes a band
        of ``columns``, each other child a band of its own, starting after
        ``col_offset`` columns. Returns the rows used, so the caller can size
        the container.
        """
        row = start_row
        for child_id in children:
            child = self.component(child_id)
            if child is None:
                continue
            if child.get("type") == "ROW":
                rows = self.place_row(
                    child,
                    parent,
                    columns,
                    width_units,
                    row,
                    [*path, child_id],
                    col_offset,
                )
            else:
                rows = self.place_component(
                    child,
                    parent,
                    columns,
                    width_units,
                    col=1 + col_offset,
                    row=row,
                    path=path,
                )
                rows = rows or 0
            row += rows
        return row - start_row

    def place_row(
        self,
        row_component: dict[str, Any],
        parent: str,
        columns: int,
        width_units: int,
        row: int,
        path: list[str],
        col_offset: int = 0,
    ) -> int:
        start = row
        # Children are placed by their cumulative dashboard width, so rounding
        # never drifts a row past the grid: each child ends where the next
        # begins, as on the dashboard.
        used = 0.0
        tallest = 0
        for child_id in self.children(row_component):
            child = self.component(child_id)
            if child is None:
                continue
            meta = child.get("meta") or {}
            width = meta.get("width")
            units = (
                width
                if isinstance(width, (int, float)) and width > 0
                else DASHBOARD_DEFAULT_WIDTH
            )
            if used + units > width_units:
                # Over-full rows wrap, as the grid would make them anyway.
                used, row = 0.0, row + max(tallest, 1)
                tallest = 0
            col = col_offset + 1 + round(used * columns / width_units)
            end = col_offset + round((used + units) * columns / width_units)
            span = max(1, min(columns, end - col + 1))
            rows = self.place_component(
                child,
                parent,
                columns,
                width_units,
                col=col,
                row=row,
                path=[*path, child_id],
                span=span,
            )
            if rows:
                used += units
                tallest = max(tallest, rows)
        return row - start + tallest

    def place_component(  # noqa: C901
        self,
        component: dict[str, Any],
        parent: str,
        columns: int,
        width_units: int,
        *,
        col: int,
        row: int,
        path: list[str],
        span: int | None = None,
    ) -> int:
        """Place one dashboard component; returns the rows it takes, 0 if none."""
        kind = component.get("type")
        meta = component.get("meta") or {}
        component_id = str(component.get("id", ""))
        span = columns if span is None else span
        layout = {"col": col, "row": row, "colSpan": span}

        if kind == "CHART":
            return self.place_chart(meta, parent, layout, path, component_id)

        if kind == "MARKDOWN":
            rows = text_rows_for_height(meta.get("height"))
            self.add(
                {
                    "id": self.new_id("markdown"),
                    "widgetType": "markdown",
                    "props": {"content": str(meta.get("code") or "")},
                    "layout": {**layout, "rowSpan": rows},
                    "parent": parent,
                }
            )
            return rows

        if kind == "HEADER":
            text = str(meta.get("text") or "")
            level = HEADER_LEVELS.get(str(meta.get("headerSize")), "##")
            self.add(
                {
                    "id": self.new_id(f"heading-{text}" if text else "heading"),
                    "widgetType": "markdown",
                    "props": {"content": f"{level} {text}".rstrip()},
                    "layout": {**layout, "rowSpan": TEXT_ROWS},
                    "parent": parent,
                }
            )
            return TEXT_ROWS

        if kind == "DIVIDER":
            self.add(
                {
                    "id": self.new_id("divider"),
                    "widgetType": "markdown",
                    "props": {"content": "---"},
                    "layout": {**layout, "rowSpan": TEXT_ROWS},
                    "parent": parent,
                }
            )
            return TEXT_ROWS

        if kind == "COLUMN":
            return self.place_column(component, parent, layout, path)

        if kind == "TABS":
            return self.place_tabs(component, parent, layout, path)

        if kind == "ROW":
            # A row nested where a band is expected: its children fill it.
            return self.place_row(component, parent, columns, width_units, row, path)

        what = str(kind or "unknown").replace("_", " ").lower()
        self.report(
            "unsupported_component",
            f"A {what} component has no canvas equivalent and was left out.",
            component_id or None,
        )
        return 0

    def place_chart(
        self,
        meta: dict[str, Any],
        parent: str,
        layout: dict[str, Any],
        path: list[str],
        component_id: str,
    ) -> int:
        chart_id = meta.get("chartId")
        chart = self.charts.get(chart_id) if isinstance(chart_id, int) else None
        if chart is None:
            self.report(
                "missing_chart",
                f"Chart {chart_id!r} is not on the dashboard any more; left out.",
                component_id or None,
            )
            return 0
        if not chart.readable:
            self.report(
                "unreadable_chart",
                f"Chart {chart.id} ({chart.name}) cannot be read by the converting "
                "user; left out.",
                component_id or None,
            )
            return 0
        name = str(meta.get("sliceNameOverride") or chart.name or f"chart-{chart.id}")
        rows = rows_for_height(meta.get("height"))
        node_id = self.new_id(name)
        self.add(
            {
                "id": node_id,
                "widgetType": "chart",
                "name": name,
                "props": {"chartId": chart.id},
                "layout": {**layout, "rowSpan": rows},
                "parent": parent,
            }
        )
        self.result.chart_nodes.setdefault(chart.id, []).append(node_id)
        self.node_paths[node_id] = path
        return rows

    def place_column(
        self,
        column: dict[str, Any],
        parent: str,
        layout: dict[str, Any],
        path: list[str],
    ) -> int:
        """
        A dashboard column is a vertical stack inside a row. The grid's explicit
        positions express that directly: its children go on the parent grid,
        in the column's columns, one band under another. A ``group`` would add
        a title row the column never had.
        """
        meta = column.get("meta") or {}
        width = meta.get("width")
        width_units = width if isinstance(width, int) and width > 0 else 1
        rows = self.place_band_children(
            self.children(column),
            parent=parent,
            columns=layout["colSpan"],
            width_units=width_units,
            start_row=layout["row"],
            path=path,
            col_offset=layout["col"] - 1,
        )
        return rows

    def place_tabs(
        self,
        tabs: dict[str, Any],
        parent: str,
        layout: dict[str, Any],
        path: list[str],
    ) -> int:
        tabs_id = self.new_id("tabs")
        op: dict[str, Any] = {
            "id": tabs_id,
            "widgetType": "tabs",
            "props": {},
            "layout": dict(layout),
            "parent": parent,
        }
        self.add(op)
        tallest = 0
        for tab_id in self.children(tabs):
            tab = self.component(tab_id)
            if tab is None or tab.get("type") != "TAB":
                continue
            title = str((tab.get("meta") or {}).get("text") or "")
            node_id = self.new_id(f"tab-{title}" if title else "tab")
            self.add(
                {
                    "id": node_id,
                    "widgetType": "tab",
                    "props": {"title": title} if title else {},
                    "layout": {},
                    "parent": tabs_id,
                }
            )
            rows = self.place_band_children(
                self.children(tab),
                parent=node_id,
                columns=CANVAS_COLUMNS,
                width_units=DASHBOARD_COLUMNS,
                start_row=1,
                path=[*path, tab_id],
            )
            tallest = max(tallest, rows)
        total = max(tallest, 1) + TABS_CHROME_ROWS
        op["layout"]["rowSpan"] = total
        return total

    # -- native filters ---------------------------------------------------

    def native_filters(self) -> list[dict[str, Any]]:
        configured = self.metadata.get("native_filter_configuration")
        return [f for f in configured if isinstance(f, dict)] if configured else []

    def filter_bar(self) -> dict[str, Any] | None:
        """
        Place the filter bar and its filters, as the dashboard's bar was: a
        vertical panel on the left unless the dashboard laid its bar out
        horizontally, applying its filters together on Apply, with its
        dividers as section titles. A vertical bar is as tall as its filters
        and buttons. Returns the bar's add operation, or ``None`` with nothing
        to place.
        """
        filters = self.native_filters()
        if not filters:
            return None
        vertical = self.metadata.get("filter_bar_orientation") != "HORIZONTAL"
        bar_id = self.new_id("filters")
        ops: list[dict[str, Any]] = []
        for config in filters:
            if config.get("type") == "DIVIDER":
                ops.append(self.filter_divider(config, bar_id, vertical))
            elif op := self.filter_widget(config, bar_id, vertical):
                ops.append(op)
        if self.creatable_selects:
            self.report(
                "unsupported_filter_setting",
                "Select filters accept values not in their list; the canvas "
                "filter does not.",
            )
        if not any(op["widgetType"] != "markdown" for op in ops):
            # Titles with no filters under them are not a bar.
            self.taken.discard(bar_id)
            for op in ops:
                self.taken.discard(op["id"])
            return None
        props = {
            "orientation": "vertical" if vertical else "horizontal",
            "applyMode": "manual",
        }
        if vertical:
            # As tall as the bar's own accounting makes it: one filter per
            # row, the buttons and padding under them.
            layout = {
                "col": 1,
                "row": 1,
                "colSpan": FILTER_BAR_COLUMNS,
                "rowSpan": vertical_bar_rows(len(ops), manual=True),
            }
        else:
            # Dividers take a filter's slot on the bar's grid too.
            per_row = CANVAS_COLUMNS // FILTER_COL_SPAN
            lines = math.ceil(len(ops) / per_row)
            layout = {
                "col": 1,
                "row": 1,
                "colSpan": CANVAS_COLUMNS,
                # Its buttons sit beside the filters, as on a dashboard.
                "rowSpan": horizontal_bar_rows(lines * FILTER_ROW_SPAN),
            }
        bar: dict[str, Any] = {
            "id": bar_id,
            "widgetType": "filter.bar",
            "props": props,
            "layout": layout,
            "parent": ROOT_ID,
        }
        self.add(bar)
        for op in ops:
            self.add(op)
        # The dict the add took, so the caller's sizing lands in the op.
        return self.result.ops[-len(ops) - 1]

    def filter_divider(
        self, config: dict[str, Any], bar_id: str, vertical: bool
    ) -> dict[str, Any]:
        title = str(config.get("title") or "").strip()
        description = str(config.get("description") or "").strip()
        parts = [
            part for part in (f"**{title}**" if title else "", description) if part
        ]
        return {
            "id": self.new_id(f"section-{title}" if title else "section"),
            "widgetType": "markdown",
            "props": {"content": "\n\n".join(parts) or "---"},
            "layout": {
                "colSpan": CANVAS_COLUMNS if vertical else FILTER_COL_SPAN,
                "rowSpan": 1,
            },
            "parent": bar_id,
        }

    def filter_widget(
        self, config: dict[str, Any], bar_id: str, vertical: bool
    ) -> dict[str, Any] | None:
        filter_id = str(config.get("id") or "")
        name = str(config.get("name") or "Filter")
        layout = (
            {"colSpan": CANVAS_COLUMNS, "rowSpan": 1}
            if vertical
            else {"colSpan": FILTER_COL_SPAN, "rowSpan": FILTER_ROW_SPAN}
        )
        filter_type = config.get("filterType")
        targets = [t for t in config.get("targets") or [] if isinstance(t, dict)]
        target = targets[0] if targets else {}
        dataset_id = target.get("datasetId")
        column = (target.get("column") or {}).get("name")
        # A time filter keeps no dataset (see below), so only a select is
        # held back by one the converting user cannot read.
        if (
            filter_type == "filter_select"
            and isinstance(dataset_id, int)
            and self.readable_datasets is not None
            and dataset_id not in self.readable_datasets
        ):
            self.report(
                "unreadable_dataset",
                f"Filter {name!r} is on dataset {dataset_id}, which the converting "
                "user cannot read; left out.",
                filter_id or None,
            )
            return None
        if filter_type == "filter_select":
            if not isinstance(dataset_id, int) or not isinstance(column, str):
                self.report(
                    "unsupported_filter",
                    f"Filter {name!r} names no dataset column; left out.",
                    filter_id or None,
                )
                return None
            props: dict[str, Any] = {"datasetId": dataset_id, "column": column}
            if selection := self.select_default(config, name, filter_id):
                props["defaultSelection"] = selection
            props.update(self.select_settings(config, name, filter_id))
            node_id = self.new_id(f"filter-{name}")
            self.filter_nodes[filter_id] = node_id
            return {
                "id": node_id,
                "widgetType": "filter.select",
                "name": name,
                "props": props,
                "layout": layout,
                "parent": bar_id,
            }
        if filter_type == "filter_time":
            # A dashboard's time range filter sets each chart's own time range,
            # whatever column its target names, which the canvas filter does
            # with no dataset and column.
            props = {}
            default = (
                (config.get("defaultDataMask") or {}).get("filterState") or {}
            ).get("value")
            if isinstance(default, str) and default:
                props["defaultTimeRange"] = default
            node_id = self.new_id(f"filter-{name}")
            self.filter_nodes[filter_id] = node_id
            return {
                "id": node_id,
                "widgetType": "filter.time_range",
                "name": name,
                "props": props,
                "layout": layout,
                "parent": bar_id,
            }
        what = FILTER_TYPE_NAMES.get(
            str(filter_type), str(filter_type or "unknown").removeprefix("filter_")
        )
        self.report(
            "unsupported_filter",
            f"Filter {name!r} is a {what} filter, which a canvas has no widget "
            "for; left out.",
            filter_id or None,
        )
        return None

    def select_settings(
        self, config: dict[str, Any], name: str, filter_id: str
    ) -> dict[str, Any]:
        """
        The ``filter.select`` props for a select filter's settings, reporting
        by name the ones a canvas filter has no equivalent for.
        """
        controls = config.get("controlValues") or {}
        props: dict[str, Any] = {}
        if controls.get("multiSelect") is False:
            props["multiple"] = False
        if controls.get("inverseSelection"):
            props["exclude"] = True
        dropped = [
            what
            for key, what in (
                ("enableEmptyFilter", "a value is required"),
                ("defaultToFirstItem", "selects the first value by default"),
                ("searchAllOptions", "searches all options on the database"),
            )
            if controls.get(key)
        ]
        # On by default, and saved by the filter modal, so almost every select
        # filter has it: one entry for the conversion rather than one each.
        if controls.get("creatable") is not False:
            self.creatable_selects = True
        operator = controls.get("operatorType")
        if operator and operator != "exact":
            what = OPERATOR_TYPE_NAMES.get(str(operator), str(operator))
            dropped.append(f"matches values that {what}")
        if controls.get("sortAscending") is False:
            dropped.append("sorts its values descending")
        if config.get("sortMetric"):
            dropped.append("sorts its values by a metric")
        if [p for p in config.get("cascadeParentIds") or [] if p]:
            dropped.append("depends on another filter's selection")
        if config.get("adhoc_filters") or (config.get("time_range") or "") not in (
            "",
            "No filter",
        ):
            dropped.append("limits its values with a pre-filter")
        for what in dropped:
            self.report(
                "unsupported_filter_setting",
                f"Filter {name!r} {what}; the canvas filter does not.",
                filter_id or None,
            )
        return props

    def select_default(
        self, config: dict[str, Any], name: str, filter_id: str
    ) -> list[str] | None:
        mask = config.get("defaultDataMask") or {}
        default = (mask.get("filterState") or {}).get("value")
        if default is None:
            # Some dashboards keep a default only as the query filter it makes.
            default = next(
                (
                    f.get("val")
                    for f in (mask.get("extraFormData") or {}).get("filters") or []
                    if isinstance(f, dict) and f.get("op") in ("IN", "NOT IN")
                ),
                None,
            )
        if isinstance(default, (str, int, float)):
            default = [default]
        if not isinstance(default, list) or not default:
            return None
        selection = default_selection(default)
        if selection is None:
            self.report(
                "unsupported_filter_default",
                f"Filter {name!r} has a default value a canvas select filter "
                "cannot hold; it starts empty.",
                filter_id or None,
            )
        return selection

    # -- scopes -----------------------------------------------------------

    def charts_in_scope(self, scope: Any) -> list[str] | None:
        """
        Node ids of the charts a dashboard scope reaches, or ``None`` when it
        reaches everything, which the canvas's auto scope already does.
        """
        scope = scope if isinstance(scope, dict) else {}
        # An empty ``rootPath`` reaches nothing, unlike a missing one.
        raw_root = scope["rootPath"] if "rootPath" in scope else ["ROOT_ID"]
        root_path = [p for p in raw_root or [] if isinstance(p, str)]
        excluded = {c for c in scope.get("excluded") or [] if isinstance(c, int)}
        if root_path == ["ROOT_ID"] and not excluded:
            return None
        return [
            node_id
            for chart_id, node_ids in self.result.chart_nodes.items()
            if chart_id not in excluded
            for node_id in node_ids
            if any(p in root_path for p in self.node_paths.get(node_id, []))
        ]

    def set_scope(self, kind: str, node_id: str, targets: list[str]) -> None:
        self.result.ops.append(
            {
                "op": "set_scope",
                "kind": kind,
                "id": node_id,
                "scope": {"mode": "custom", "targets": targets},
            }
        )

    def filter_scopes(self) -> None:
        for config in self.native_filters():
            node_id = self.filter_nodes.get(str(config.get("id") or ""))
            if node_id is None:
                continue
            targets = self.charts_in_scope(config.get("scope"))
            if targets is not None:
                self.set_scope("filter", node_id, targets)

    def cross_filter_scopes(self) -> None:
        # No canvas widget emits cross-filters, so cross-filtering is lost
        # whatever its scope, the dashboard-wide default included. A dashboard
        # leaves the key out when it is on.
        if self.metadata.get("cross_filters_enabled") is False:
            return
        if self.result.chart_nodes:
            self.report(
                "unsupported_setting",
                "Cross-filtering has no canvas equivalent: clicking a chart "
                "on the canvas does not filter the others.",
                "cross_filters_enabled",
            )

    # -- settings ---------------------------------------------------------

    def set_settings(self, key: str, value: dict[str, Any]) -> None:
        self.result.ops.append({"op": "set_settings", "key": key, "value": value})

    def settings(self) -> None:
        metadata = self.metadata
        colors: dict[str, Any] = {}
        if scheme := metadata.get("color_scheme"):
            colors["scheme"] = scheme
        if label_colors := metadata.get("label_colors"):
            colors["labelColors"] = {
                str(label): str(color) for label, color in label_colors.items()
            }
        if colors:
            self.set_settings("colors", colors)

        interval = metadata.get("refresh_frequency")
        if isinstance(interval, int) and interval > 0:
            refresh: dict[str, Any] = {"interval": interval}
            stagger = metadata.get("stagger_time")
            if metadata.get("stagger_refresh") and isinstance(stagger, int):
                refresh["stagger"] = max(stagger, 0)
            exempt = [
                node_id
                for c in metadata.get("timed_refresh_immune_slices") or []
                for node_id in self.result.chart_nodes.get(c, [])
            ]
            if exempt:
                refresh["exempt"] = exempt
            self.set_settings("refresh", refresh)

        if metadata.get("show_chart_timestamps"):
            self.set_settings("display", {"showTimestamps": True})

        if metadata.get("cross_filters_enabled") is False:
            self.set_settings("crossFilters", {"enabled": False})

    def unsupported_metadata(self) -> None:
        for key, what in UNSUPPORTED_METADATA.items():
            if is_set(self.metadata.get(key)):
                self.report(
                    "unsupported_setting",
                    f"The dashboard's {what} have no canvas equivalent.",
                    key,
                )


def is_set(value: Any) -> bool:
    """
    Whether a metadata value holds anything. Some keys hold JSON as a string,
    and a dashboard saves ``"{}"`` for an empty one.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return bool(value.strip())
    return bool(value)


def default_selection(values: list[Any]) -> list[str] | None:
    """
    A select filter's default as the strings ``filter.select`` compares
    options as (JavaScript's ``String``), or ``None`` when a value has no such
    form.
    """
    selection: list[str] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return None
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        selection.append(str(value))
    return selection


def filter_dataset_ids(metadata: dict[str, Any] | None) -> set[int]:
    """The datasets the dashboard's native filters target."""
    configured = (metadata or {}).get("native_filter_configuration") or []
    return {
        target["datasetId"]
        for config in configured
        if isinstance(config, dict)
        for target in config.get("targets") or []
        if isinstance(target, dict) and isinstance(target.get("datasetId"), int)
    }


def convert_dashboard(
    position: dict[str, Any] | None,
    metadata: dict[str, Any] | None,
    charts: dict[int, ChartInfo],
    readable_datasets: set[int] | None = None,
) -> Conversion:
    """
    The operations that rebuild a dashboard as a canvas, from its parsed
    ``position_json`` and ``json_metadata``, and the report of what was left
    out. ``charts`` are the dashboard's charts by id; ``readable_datasets``,
    when given, are the filter datasets the converting user may read, and a
    filter on any other is left out.
    """
    return _Converter(
        position or {}, metadata or {}, charts, readable_datasets
    ).convert()
