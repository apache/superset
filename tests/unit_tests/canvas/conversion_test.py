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
"""Dashboard layout and metadata as canvas operations."""

from __future__ import annotations

from typing import Any

from superset.canvas.conversion import (
    ChartInfo,
    convert_dashboard,
    rows_for_height,
    span_for_width,
    text_rows_for_height,
)

# Reported for every dashboard with charts and cross-filtering on, which is
# the default when its metadata leaves the key out.
CROSS_FILTERING = ("unsupported_setting", "cross_filters_enabled")
# Said once for a conversion with a select filter that accepts typed values.
CREATABLE = ("unsupported_filter_setting", None)

CHARTS = {
    1: ChartInfo(1, "Revenue trend"),
    2: ChartInfo(2, "Orders"),
    3: ChartInfo(3, "Churn", readable=False),
}


def component(
    kind: str, cid: str, children: list[str] | None = None, **meta: Any
) -> dict[str, Any]:
    return {"id": cid, "type": kind, "children": children or [], "meta": meta}


def dashboard(
    *grid_children: dict[str, Any], **extra: dict[str, Any]
) -> dict[str, Any]:
    """A position tree whose grid holds ``grid_children``; ``extra`` adds nodes."""
    position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": component("ROOT", "ROOT_ID", ["GRID_ID"]),
        "GRID_ID": component("GRID", "GRID_ID", [c["id"] for c in grid_children]),
        "HEADER_ID": component("HEADER", "HEADER_ID", text="Sales"),
    }
    for child in grid_children:
        position[child["id"]] = child
    position.update(extra)
    return position


def adds(ops: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {op["id"]: op for op in ops if op["op"] == "add"}


def test_sizes_map_from_dashboard_units_to_the_canvas_grid() -> None:
    # 12 dashboard columns on 24 canvas columns: widths double.
    assert span_for_width(4, 24, 12) == 8
    assert span_for_width(12, 24, 12) == 24
    assert span_for_width(None, 24, 12) == 8
    # Inside a 6-wide column mapped to a 12-column group grid.
    assert span_for_width(3, 12, 6) == 6
    assert span_for_width(100, 24, 12) == 24
    # A default chart (50 units of 8px) is about seven 40px rows plus gaps.
    assert rows_for_height(50) == 7
    assert rows_for_height(None) == 7
    assert rows_for_height(1) == 1


def test_rows_become_bands_with_explicit_positions() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1", "CHART-2"]),
        component("ROW", "ROW-2", ["CHART-3", "MARKDOWN-1"]),
        **{
            "CHART-1": component("CHART", "CHART-1", chartId=1, width=8, height=50),
            "CHART-2": component("CHART", "CHART-2", chartId=2, width=4, height=20),
            "CHART-3": component("CHART", "CHART-3", chartId=3, width=4),
            "MARKDOWN-1": component(
                "MARKDOWN", "MARKDOWN-1", code="# Hello", width=4, height=10
            ),
        },
    )
    result = convert_dashboard(position, {}, CHARTS)
    placed = adds(result.ops)

    assert placed["revenue-trend"]["widgetType"] == "chart"
    assert placed["revenue-trend"]["name"] == "Revenue trend"
    assert placed["revenue-trend"]["props"] == {"chartId": 1}
    assert placed["revenue-trend"]["layout"] == {
        "col": 1,
        "row": 1,
        "colSpan": 16,
        "rowSpan": 7,
    }
    assert placed["orders"]["layout"] == {
        "col": 17,
        "row": 1,
        "colSpan": 8,
        "rowSpan": 3,
    }
    # The second band starts under the tallest widget of the first.
    assert placed["markdown"]["layout"]["row"] == 8
    # The unreadable chart is left out and its slot closes up.
    assert placed["markdown"]["layout"]["col"] == 1
    assert placed["markdown"]["props"] == {"content": "# Hello"}
    assert [issue.code for issue in result.report] == [
        "unreadable_chart",
        "unsupported_setting",
    ]
    assert result.report[0].source == "CHART-3"
    assert result.chart_nodes == {1: ["revenue-trend"], 2: ["orders"]}


def test_headers_and_dividers_become_markdown() -> None:
    position = dashboard(
        component("HEADER", "HEADER-1", text="Overview", headerSize="LARGE_HEADER"),
        component("DIVIDER", "DIVIDER-1"),
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    placed = adds(convert_dashboard(position, {}, CHARTS).ops)

    assert placed["heading-overview"]["props"] == {"content": "# Overview"}
    # Two rows: a one-row card is all padding and shows nothing.
    assert placed["heading-overview"]["layout"] == {
        "col": 1,
        "row": 1,
        "colSpan": 24,
        "rowSpan": 2,
    }
    assert placed["divider"]["props"] == {"content": "---"}
    assert placed["divider"]["layout"]["row"] == 3
    assert placed["revenue-trend"]["layout"]["row"] == 5


def test_a_column_stacks_its_children_in_its_columns() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["COLUMN-1", "CHART-2"]),
        **{
            "COLUMN-1": component("COLUMN", "COLUMN-1", ["CHART-1", "ROW-2"], width=6),
            "CHART-1": component("CHART", "CHART-1", chartId=1, height=20),
            "ROW-2": component("ROW", "ROW-2", ["MARKDOWN-1"]),
            "MARKDOWN-1": component(
                "MARKDOWN", "MARKDOWN-1", code="x", width=3, height=20
            ),
            "CHART-2": component("CHART", "CHART-2", chartId=2, width=6, height=20),
        },
    )
    placed = adds(convert_dashboard(position, {}, CHARTS).ops)

    # No container: the column's children sit on the root grid, one under the
    # other, in the column's twelve canvas columns.
    assert "column" not in placed
    assert placed["revenue-trend"]["parent"] == "root"
    assert placed["revenue-trend"]["layout"] == {
        "col": 1,
        "row": 1,
        "colSpan": 12,
        "rowSpan": 3,
    }
    # Half the column's width, under the first child, with room for the
    # card's padding on top of the dashboard's height.
    assert placed["markdown"]["layout"] == {
        "col": 1,
        "row": 4,
        "colSpan": 6,
        "rowSpan": 4,
    }
    # The band beside the column is as tall as the stack.
    assert placed["orders"]["layout"] == {
        "col": 13,
        "row": 1,
        "colSpan": 12,
        "rowSpan": 3,
    }


def test_tabs_become_a_tabs_container_sized_to_the_tallest_tab() -> None:
    position = dashboard(
        component("TABS", "TABS-1", ["TAB-a", "TAB-b"]),
        **{
            "TAB-a": component("TAB", "TAB-a", ["ROW-1"], text="Sales"),
            "TAB-b": component("TAB", "TAB-b", ["ROW-2"], text="Ops"),
            "ROW-1": component("ROW", "ROW-1", ["CHART-1"]),
            "ROW-2": component("ROW", "ROW-2", ["CHART-2"]),
            "CHART-1": component("CHART", "CHART-1", chartId=1, height=50),
            "CHART-2": component("CHART", "CHART-2", chartId=2, height=20),
        },
    )
    result = convert_dashboard(position, {}, CHARTS)
    placed = adds(result.ops)

    assert placed["tabs"]["layout"] == {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 8}
    assert placed["tab-sales"] == {
        "op": "add",
        "id": "tab-sales",
        "widgetType": "tab",
        "props": {"title": "Sales"},
        "layout": {},
        "parent": "tabs",
    }
    assert placed["revenue-trend"]["parent"] == "tab-sales"
    assert placed["orders"]["parent"] == "tab-ops"
    # Children are added after the containers they go into.
    order = [op["id"] for op in result.ops if op["op"] == "add"]
    assert order.index("tabs") < order.index("tab-sales") < order.index("revenue-trend")


def test_native_filters_become_a_filter_bar_with_scopes() -> None:
    position = dashboard(
        component("TABS", "TABS-1", ["TAB-a", "TAB-b"]),
        **{
            "TAB-a": component("TAB", "TAB-a", ["ROW-1"], text="Sales"),
            "TAB-b": component("TAB", "TAB-b", ["ROW-2"], text="Ops"),
            "ROW-1": component("ROW", "ROW-1", ["CHART-1"]),
            "ROW-2": component("ROW", "ROW-2", ["CHART-2"]),
            "CHART-1": component("CHART", "CHART-1", chartId=1),
            "CHART-2": component("CHART", "CHART-2", chartId=2),
        },
    )
    metadata = {
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "name": "Region",
                "type": "NATIVE_FILTER",
                "filterType": "filter_select",
                "targets": [{"datasetId": 7, "column": {"name": "region"}}],
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "defaultDataMask": {"filterState": {"value": ["EU"]}},
            },
            {
                "id": "NATIVE_FILTER-2",
                "name": "Country",
                "type": "NATIVE_FILTER",
                "filterType": "filter_select",
                "targets": [{"datasetId": 7, "column": {"name": "country"}}],
                "scope": {"rootPath": ["TAB-b"], "excluded": []},
            },
            {
                "id": "NATIVE_FILTER-3",
                "name": "When",
                "type": "NATIVE_FILTER",
                "filterType": "filter_time",
                "targets": [],
                "scope": {"rootPath": ["ROOT_ID"], "excluded": [1]},
                "defaultDataMask": {"filterState": {"value": "Last year"}},
            },
            {"id": "DIVIDER-1", "type": "DIVIDER", "title": "Section"},
        ]
    }
    result = convert_dashboard(position, metadata, CHARTS)
    placed = adds(result.ops)

    bar = placed["filters"]
    assert bar["widgetType"] == "filter.bar"
    # The dashboard's bar was its left panel, applied on Apply: a vertical bar
    # on the first columns, as tall as its four items plus the buttons.
    assert bar["props"] == {"orientation": "vertical", "applyMode": "manual"}
    # Four 56px items with gaps, the buttons and the padding: 336px, seven rows.
    assert bar["layout"] == {"col": 1, "row": 1, "colSpan": 4, "rowSpan": 7}
    # A dashboard-wide time range keeps no column: it reaches each chart's own.
    assert placed["filter-when"]["widgetType"] == "filter.time_range"
    assert placed["filter-when"]["props"] == {"defaultTimeRange": "Last year"}
    assert placed["filter-region"] == {
        "op": "add",
        "id": "filter-region",
        "widgetType": "filter.select",
        "name": "Region",
        "props": {"datasetId": 7, "column": "region", "defaultSelection": ["EU"]},
        "layout": {"colSpan": 24, "rowSpan": 1},
        "parent": "filters",
    }
    # A divider is a section title in the bar.
    assert placed["section-section"]["props"] == {"content": "**Section**"}
    assert placed["section-section"]["parent"] == "filters"
    # The content lays out beside the bar.
    assert placed["tabs"]["layout"] == {"col": 5, "row": 1, "colSpan": 20, "rowSpan": 8}
    scopes = [op for op in result.ops if op["op"] == "set_scope"]
    # A whole-dashboard scope is the canvas's auto scope; a tab's is explicit,
    # and so is an exclusion.
    assert scopes == [
        {
            "op": "set_scope",
            "kind": "filter",
            "id": "filter-country",
            "scope": {"mode": "custom", "targets": ["orders"]},
        },
        {
            "op": "set_scope",
            "kind": "filter",
            "id": "filter-when",
            "scope": {"mode": "custom", "targets": ["orders"]},
        },
    ]
    assert [(i.code, i.source) for i in result.report] == [
        CREATABLE,
        CROSS_FILTERING,
    ]


def test_a_horizontal_dashboard_bar_stays_a_band_above_the_content() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    metadata = {
        "filter_bar_orientation": "HORIZONTAL",
        "native_filter_configuration": [
            {
                "id": "f",
                "name": "Region",
                "filterType": "filter_select",
                "targets": [{"datasetId": 7, "column": {"name": "region"}}],
            }
        ],
    }
    placed = adds(convert_dashboard(position, metadata, CHARTS).ops)

    bar = placed["filters"]
    assert bar["props"] == {"orientation": "horizontal", "applyMode": "manual"}
    # One row of filters; Apply and Clear all sit beside them.
    assert bar["layout"] == {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 2}
    assert placed["filter-region"]["layout"] == {"colSpan": 6, "rowSpan": 2}
    assert placed["revenue-trend"]["layout"] == {
        "col": 1,
        "row": 3,
        "colSpan": 8,
        "rowSpan": 7,
    }


def test_a_horizontal_bar_counts_its_dividers_and_its_own_rows() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    select = {
        "filterType": "filter_select",
        "targets": [{"datasetId": 7, "column": {"name": "region"}}],
    }
    metadata = {
        "filter_bar_orientation": "HORIZONTAL",
        "native_filter_configuration": [
            {"id": "d", "type": "DIVIDER", "title": "Where"},
            *({"id": f"f{i}", "name": f"F{i}", **select} for i in range(4)),
        ],
    }
    placed = adds(convert_dashboard(position, metadata, CHARTS).ops)

    # The divider and three filters fill the first line and the fourth wraps:
    # two lines of the bar's 20px rows, three canvas rows.
    assert placed["filters"]["layout"]["rowSpan"] == 3


def test_select_filter_settings_carry_over_or_are_reported() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    target = [{"datasetId": 7, "column": {"name": "state"}}]
    metadata = {
        "native_filter_configuration": [
            {
                "id": "not-other",
                "name": "State",
                "filterType": "filter_select",
                "targets": target,
                "controlValues": {
                    "inverseSelection": True,
                    "multiSelect": False,
                    "operatorType": "ilike_contains",
                },
                # An inverse selection's default, kept only as its query filter.
                "defaultDataMask": {
                    "extraFormData": {
                        "filters": [{"col": "state", "op": "NOT IN", "val": ["other"]}]
                    }
                },
            },
            {
                "id": "picky",
                "name": "Year",
                "filterType": "filter_select",
                "targets": target,
                "cascadeParentIds": ["not-other"],
                "sortMetric": "count",
                "controlValues": {
                    "enableEmptyFilter": True,
                    "defaultToFirstItem": True,
                    "sortAscending": False,
                    "creatable": False,
                },
                "defaultDataMask": {"filterState": {"value": [2008, 2009.0]}},
            },
        ]
    }
    result = convert_dashboard(position, metadata, CHARTS)
    placed = adds(result.ops)

    # Excluding "other" stays an exclusion, never a filter on "other" alone.
    assert placed["filter-state"]["props"] == {
        "datasetId": 7,
        "column": "state",
        "defaultSelection": ["other"],
        "multiple": False,
        "exclude": True,
    }
    assert placed["filter-year"]["props"]["defaultSelection"] == ["2008", "2009"]
    assert [
        (i.code, i.source, i.message)
        for i in result.report
        if i.code == "unsupported_filter_setting"
    ] == [
        (
            "unsupported_filter_setting",
            "not-other",
            "Filter 'State' matches values that contain the text; the canvas "
            "filter does not.",
        ),
        *(
            (
                "unsupported_filter_setting",
                "picky",
                f"Filter 'Year' {what}; the canvas filter does not.",
            )
            for what in (
                "a value is required",
                "selects the first value by default",
                "sorts its values descending",
                "sorts its values by a metric",
                "depends on another filter's selection",
            )
        ),
        # Accepting typed values is the default, so it is said once, not per
        # filter; "Year" turned it off and "State" never set it.
        (
            "unsupported_filter_setting",
            None,
            "Select filters accept values not in their list; the canvas filter "
            "does not.",
        ),
    ]


def test_a_time_range_filter_on_a_column_sets_each_charts_time_range() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    metadata = {
        "native_filter_configuration": [
            {
                "id": "t",
                "name": "Years",
                "filterType": "filter_time",
                "targets": [{"datasetId": 7, "column": {"name": "year"}}],
                "defaultDataMask": {"filterState": {"value": "1990 : 2005"}},
            }
        ]
    }
    placed = adds(convert_dashboard(position, metadata, CHARTS).ops)

    # As on the dashboard, where the filter sets each chart's ``time_range``.
    assert placed["filter-years"]["props"] == {"defaultTimeRange": "1990 : 2005"}


def test_filters_without_a_usable_target_leave_no_bar() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    metadata = {
        "native_filter_configuration": [
            {"id": "f", "name": "Range", "filterType": "filter_range", "targets": []}
        ]
    }
    result = convert_dashboard(position, metadata, CHARTS)
    placed = adds(result.ops)

    assert "filters" not in placed
    assert placed["revenue-trend"]["layout"] == {
        "col": 1,
        "row": 1,
        "colSpan": 8,
        "rowSpan": 7,
    }
    assert [issue.code for issue in result.report] == [
        "unsupported_filter",
        "unsupported_setting",
    ]
    # Named as the dashboard's filter config names the type.
    assert result.report[0].message == (
        "Filter 'Range' is a numerical range filter, which a canvas has no "
        "widget for; left out."
    )


def test_cross_filter_scopes_and_settings_carry_over() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1", "CHART-2"]),
        **{
            "CHART-1": component("CHART", "CHART-1", chartId=1, width=6),
            "CHART-2": component("CHART", "CHART-2", chartId=2, width=6),
        },
    )
    metadata = {
        "chart_configuration": {
            "1": {
                "id": 1,
                "crossFilters": {
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": [2]},
                    "chartsInScope": [],
                },
            },
            "2": {"id": 2, "crossFilters": {"scope": "global", "chartsInScope": [1]}},
        },
        "color_scheme": "supersetColors",
        "label_colors": {"EU": "#111111"},
        "refresh_frequency": 300,
        "stagger_refresh": True,
        "stagger_time": 5000,
        "timed_refresh_immune_slices": [2, 99],
        "show_chart_timestamps": True,
        "cross_filters_enabled": False,
        "expanded_slices": {"1": True},
        "default_filters": "{}",
    }
    result = convert_dashboard(position, metadata, CHARTS)
    others = [op for op in result.ops if op["op"] != "add"]

    # Cross-filtering is off, so its scopes are not reported.
    assert others == [
        {
            "op": "set_settings",
            "key": "colors",
            "value": {"scheme": "supersetColors", "labelColors": {"EU": "#111111"}},
        },
        {
            "op": "set_settings",
            "key": "refresh",
            "value": {"interval": 300, "stagger": 5000, "exempt": ["orders"]},
        },
        {"op": "set_settings", "key": "display", "value": {"showTimestamps": True}},
        {"op": "set_settings", "key": "crossFilters", "value": {"enabled": False}},
    ]
    # An empty ``default_filters`` (``"{}"``, as dashboards save it) is not set.
    assert [(issue.code, issue.source) for issue in result.report] == [
        ("unsupported_setting", "expanded_slices"),
    ]
    assert result.report[0].message == (
        "The dashboard's expanded charts have no canvas equivalent."
    )


def test_legacy_default_filters_are_reported_when_set() -> None:
    result = convert_dashboard(
        dashboard(), {"default_filters": '{"1": {"region": ["EU"]}}'}, CHARTS
    )

    assert [(i.code, i.source) for i in result.report] == [
        ("unsupported_setting", "default_filters")
    ]


def test_missing_and_unknown_components_are_reported() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-9", "DYNAMIC-1"]),
        **{
            "CHART-9": component("CHART", "CHART-9", chartId=9),
            "DYNAMIC-1": component("DYNAMIC", "DYNAMIC-1"),
        },
    )
    result = convert_dashboard(position, {}, CHARTS)

    assert result.ops == []
    assert [(i.code, i.source) for i in result.report] == [
        ("missing_chart", "CHART-9"),
        ("unsupported_component", "DYNAMIC-1"),
    ]
    assert result.report[-1].message == (
        "A dynamic component has no canvas equivalent and was left out."
    )


def test_an_empty_dashboard_converts_to_no_operations() -> None:
    assert convert_dashboard(None, None, {}).ops == []
    assert convert_dashboard({}, {}, {}).report == []


def test_placement_ids_stay_unique_and_readable() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1", "CHART-1b"]),
        **{
            "CHART-1": component("CHART", "CHART-1", chartId=1, width=6),
            "CHART-1b": component(
                "CHART",
                "CHART-1b",
                chartId=2,
                width=6,
                sliceNameOverride="Revenue trend",
            ),
        },
    )
    placed = adds(convert_dashboard(position, {}, CHARTS).ops)

    assert set(placed) == {"revenue-trend", "revenue-trend-2"}
    assert placed["revenue-trend-2"]["name"] == "Revenue trend"


def test_tabs_directly_under_the_root_convert_like_grid_children() -> None:
    position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": component("ROOT", "ROOT_ID", ["TABS-1"]),
        "TABS-1": component("TABS", "TABS-1", ["TAB-a"]),
        "TAB-a": component("TAB", "TAB-a", ["ROW-1"], text="Sales"),
        "ROW-1": component("ROW", "ROW-1", ["CHART-1"]),
        "CHART-1": component("CHART", "CHART-1", chartId=1),
    }
    placed = adds(convert_dashboard(position, {}, CHARTS).ops)

    assert placed["tabs"]["parent"] == "root"
    assert placed["revenue-trend"]["parent"] == "tab-sales"


def select_filter(fid: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": fid,
        "name": fid,
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "targets": [{"datasetId": 7, "column": {"name": "region"}}],
        **extra,
    }


def test_a_filter_on_an_unreadable_dataset_is_reported_not_placed() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    metadata = {"native_filter_configuration": [select_filter("region")]}
    result = convert_dashboard(position, metadata, CHARTS, readable_datasets=set())

    assert "filters" not in adds(result.ops)
    assert [(i.code, i.source) for i in result.report] == [
        ("unreadable_dataset", "region"),
        CROSS_FILTERING,
    ]
    readable = convert_dashboard(position, metadata, CHARTS, readable_datasets={7})
    assert "filter-region" in adds(readable.ops)


def test_a_time_filter_on_an_unreadable_dataset_is_still_placed() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    metadata = {
        "native_filter_configuration": [
            select_filter("when", filterType="filter_time"),
        ]
    }
    result = convert_dashboard(position, metadata, CHARTS, readable_datasets=set())

    assert "filter-when" in adds(result.ops)
    assert "unreadable_dataset" not in [i.code for i in result.report]


def test_numeric_select_defaults_become_strings() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    metadata = {
        "native_filter_configuration": [
            select_filter("a", defaultDataMask={"filterState": {"value": [1, 2.0]}}),
            select_filter("b", defaultDataMask={"filterState": {"value": 3}}),
            select_filter("c", defaultDataMask={"filterState": {"value": [{"x": 1}]}}),
        ]
    }
    result = convert_dashboard(position, metadata, CHARTS)
    placed = adds(result.ops)

    assert placed["filter-a"]["props"]["defaultSelection"] == ["1", "2"]
    assert placed["filter-b"]["props"]["defaultSelection"] == ["3"]
    assert "defaultSelection" not in placed["filter-c"]["props"]
    assert [(i.code, i.source) for i in result.report] == [
        ("unsupported_filter_default", "c"),
        CREATABLE,
        CROSS_FILTERING,
    ]


def test_an_empty_root_path_scopes_a_filter_to_nothing() -> None:
    position = dashboard(
        component("ROW", "ROW-1", ["CHART-1"]),
        **{"CHART-1": component("CHART", "CHART-1", chartId=1)},
    )
    metadata = {
        "native_filter_configuration": [
            select_filter("none", scope={"rootPath": [], "excluded": []}),
            select_filter("all", scope={"excluded": []}),
        ]
    }
    scopes = [
        op
        for op in convert_dashboard(position, metadata, CHARTS).ops
        if op["op"] == "set_scope"
    ]

    assert scopes == [
        {
            "op": "set_scope",
            "kind": "filter",
            "id": "filter-none",
            "scope": {"mode": "custom", "targets": []},
        }
    ]


def test_a_chart_placed_twice_keeps_every_placement_in_scopes_and_refresh() -> None:
    position = dashboard(
        component("TABS", "TABS-1", ["TAB-a", "TAB-b"]),
        **{
            "TAB-a": component("TAB", "TAB-a", ["ROW-1"], text="Sales"),
            "TAB-b": component("TAB", "TAB-b", ["ROW-2"], text="Ops"),
            "ROW-1": component("ROW", "ROW-1", ["CHART-1", "CHART-2"]),
            "ROW-2": component("ROW", "ROW-2", ["CHART-1b"]),
            "CHART-1": component("CHART", "CHART-1", chartId=1, width=6),
            "CHART-2": component("CHART", "CHART-2", chartId=2, width=6),
            "CHART-1b": component("CHART", "CHART-1b", chartId=1),
        },
    )
    metadata = {
        "native_filter_configuration": [
            select_filter("region", scope={"rootPath": ["ROOT_ID"], "excluded": [2]}),
        ],
        "refresh_frequency": 60,
        "timed_refresh_immune_slices": [1],
    }
    result = convert_dashboard(position, metadata, CHARTS)
    others = [op for op in result.ops if op["op"] != "add"]

    assert result.chart_nodes[1] == ["revenue-trend", "revenue-trend-2"]
    assert others == [
        {
            "op": "set_scope",
            "kind": "filter",
            "id": "filter-region",
            "scope": {
                "mode": "custom",
                "targets": ["revenue-trend", "revenue-trend-2"],
            },
        },
        {
            "op": "set_settings",
            "key": "refresh",
            "value": {"interval": 60, "exempt": ["revenue-trend", "revenue-trend-2"]},
        },
    ]


def test_markdown_keeps_the_dashboards_height_for_its_text() -> None:
    # 40 units are 320px of text; the card's padding comes on top: 352px
    # needs 7 rows (6 rows are 320px).
    assert text_rows_for_height(40) == 7
    assert text_rows_for_height(40) > rows_for_height(40)
    assert text_rows_for_height(None) == 8
