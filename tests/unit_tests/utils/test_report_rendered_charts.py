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
Which charts of a dashboard a report renders: ``report_state_charts`` for the
report save check and ``report_rendered_chart_ids`` for the report form.
"""

from types import SimpleNamespace
from typing import Any

import pytest

from superset.utils import json

LAYOUTS: dict[str, dict[str, Any]] = {
    "nested": {
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["TABS-ROOT"]},
        "TABS-ROOT": {
            "type": "TABS",
            "id": "TABS-ROOT",
            "children": ["TAB-A", "TAB-B"],
        },
        "TAB-A": {"type": "TAB", "id": "TAB-A", "children": ["CHART-1"]},
        "TAB-B": {"type": "TAB", "id": "TAB-B", "children": ["CHART-2", "TABS-NEST"]},
        "TABS-NEST": {
            "type": "TABS",
            "id": "TABS-NEST",
            "children": ["TAB-B1", "TAB-B2"],
        },
        "TAB-B1": {"type": "TAB", "id": "TAB-B1", "children": ["CHART-3"]},
        "TAB-B2": {"type": "TAB", "id": "TAB-B2", "children": ["CHART-4"]},
        "CHART-1": {"type": "CHART", "id": "CHART-1", "meta": {"chartId": 1}},
        "CHART-2": {"type": "CHART", "id": "CHART-2", "meta": {"chartId": 2}},
        "CHART-3": {"type": "CHART", "id": "CHART-3", "meta": {"chartId": 3}},
        "CHART-4": {"type": "CHART", "id": "CHART-4", "meta": {"chartId": 4}},
    },
    "grid_tabs": {
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": ["TABS-1"]},
        "TABS-1": {"type": "TABS", "id": "TABS-1", "children": ["TAB-A", "TAB-B"]},
        "TAB-A": {"type": "TAB", "id": "TAB-A", "children": ["CHART-1"]},
        "TAB-B": {"type": "TAB", "id": "TAB-B", "children": ["CHART-2"]},
        "CHART-1": {"type": "CHART", "id": "CHART-1", "meta": {"chartId": 1}},
        "CHART-2": {"type": "CHART", "id": "CHART-2", "meta": {"chartId": 2}},
    },
    "mixed_tab_children": {
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["TABS-ROOT"]},
        "TABS-ROOT": {
            "type": "TABS",
            "id": "TABS-ROOT",
            "children": [None, "TAB-A", "TAB-B"],
        },
        "TAB-A": {"type": "TAB", "id": "TAB-A", "children": ["CHART-1"]},
        "TAB-B": {"type": "TAB", "id": "TAB-B", "children": ["CHART-2"]},
        "CHART-1": {"type": "CHART", "id": "CHART-1", "meta": {"chartId": 1}},
        "CHART-2": {"type": "CHART", "id": "CHART-2", "meta": {"chartId": 2}},
    },
    "mixed_root_children": {
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": [None, "TABS-ROOT"]},
        "TABS-ROOT": {
            "type": "TABS",
            "id": "TABS-ROOT",
            "children": ["TAB-A", "TAB-B"],
        },
        "TAB-A": {"type": "TAB", "id": "TAB-A", "children": ["CHART-1"]},
        "TAB-B": {"type": "TAB", "id": "TAB-B", "children": ["CHART-2"]},
        "CHART-1": {"type": "CHART", "id": "CHART-1", "meta": {"chartId": 1}},
        "CHART-2": {"type": "CHART", "id": "CHART-2", "meta": {"chartId": 2}},
    },
    "repeated_chart": {
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["TABS-ROOT"]},
        "TABS-ROOT": {
            "type": "TABS",
            "id": "TABS-ROOT",
            "children": ["TAB-A", "TAB-B"],
        },
        "TAB-A": {"type": "TAB", "id": "TAB-A", "children": ["CHART-1"]},
        "TAB-B": {
            "type": "TAB",
            "id": "TAB-B",
            "children": ["CHART-1-COPY", "CHART-2"],
        },
        "CHART-1": {"type": "CHART", "id": "CHART-1", "meta": {"chartId": 1}},
        "CHART-1-COPY": {"type": "CHART", "id": "CHART-1-COPY", "meta": {"chartId": 1}},
        "CHART-2": {"type": "CHART", "id": "CHART-2", "meta": {"chartId": 2}},
    },
    "repeated_node": {
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["TABS-ROOT"]},
        "TABS-ROOT": {
            "type": "TABS",
            "id": "TABS-ROOT",
            "children": ["TAB-A", "TAB-B"],
        },
        "TAB-A": {"type": "TAB", "id": "TAB-A", "children": ["CHART-1"]},
        "TAB-B": {"type": "TAB", "id": "TAB-B", "children": ["CHART-1", "CHART-2"]},
        "CHART-1": {"type": "CHART", "id": "CHART-1", "meta": {"chartId": 1}},
        "CHART-2": {"type": "CHART", "id": "CHART-2", "meta": {"chartId": 2}},
    },
}

# (name, layout name, position_json when there is no layout name, slices,
#  dashboard state, ALERT_REPORT_TABS, rendered charts)
CASES: list[tuple[str, str | None, str | None, list[int], Any, bool, list[int]]] = [
    (
        "no anchor: the first tab of each group, an unplaced chart in the first tab",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {},
        True,
        [1, 5],
    ),
    (
        "tabs flag off: the anchor is ignored",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": "TAB-B"},
        False,
        [1, 5],
    ),
    (
        "root tab anchor, first nested tab",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": "TAB-B"},
        True,
        [2, 3],
    ),
    (
        "nested tab anchor",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": "TAB-B2"},
        True,
        [2, 4],
    ),
    ("legacy hash", "nested", None, [1, 2, 3, 4, 5], {"hash": "TAB-B"}, True, [2, 3]),
    (
        "an anchor key, even null, hides the hash",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": None, "hash": "TAB-B"},
        True,
        [1, 5],
    ),
    (
        "nested active tab",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": "TAB-B", "activeTabs": ["TAB-B2"]},
        True,
        [2, 4],
    ),
    (
        "root active tab is not used",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"activeTabs": ["TAB-B"]},
        True,
        [1, 5],
    ),
    (
        "active tabs that aren't all strings are not used",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": "TAB-B", "activeTabs": ["TAB-B2", 3]},
        True,
        [2, 3],
    ),
    (
        "multi-page anchors",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": '["TAB-A", "TAB-B"]'},
        True,
        [1, 2, 3, 5],
    ),
    (
        "multi-page anchors drop active tabs",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": '["TAB-B"]', "activeTabs": ["TAB-B2"]},
        True,
        [2, 3],
    ),
    (
        "multi-page anchors with a non-string entry",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": '[7, "TAB-B2"]'},
        True,
        [1, 2, 4, 5],
    ),
    (
        "unknown anchor counts as no anchor",
        "nested",
        None,
        [1, 2, 3, 4, 5],
        {"anchor": "TAB-GONE"},
        True,
        [1, 5],
    ),
    ("non-string anchor", "nested", None, [1, 2, 3, 4, 5], {"anchor": 5}, True, [1, 5]),
    (
        "tab group under the grid, second tab; an unplaced chart sits in the grid",
        "grid_tabs",
        None,
        [1, 2, 3],
        {"anchor": "TAB-B"},
        True,
        [2, 3],
    ),
    (
        "tab group under the grid, active tab",
        "grid_tabs",
        None,
        [1, 2, 3],
        {"activeTabs": ["TAB-B"]},
        True,
        [2, 3],
    ),
    (
        "mixed tab children: no anchor shows no tab",
        "mixed_tab_children",
        None,
        [1, 2, 3],
        {},
        True,
        [],
    ),
    (
        "mixed tab children: an unplaced chart falls into the first string tab",
        "mixed_tab_children",
        None,
        [1, 2, 3],
        {"anchor": "TAB-A"},
        True,
        [1, 3],
    ),
    (
        "mixed tab children: anchored to the second tab",
        "mixed_tab_children",
        None,
        [1, 2, 3],
        {"anchor": "TAB-B"},
        True,
        [2],
    ),
    (
        "mixed root children: the root group takes active tabs",
        "mixed_root_children",
        None,
        [1, 2, 3],
        {"activeTabs": ["TAB-B"]},
        True,
        [2],
    ),
    (
        "missing charts: a layout chart that isn't on the dashboard is not rendered",
        "nested",
        None,
        [1, 2],
        {},
        True,
        [1],
    ),
    (
        "repeated chart id keeps the last walked node",
        "repeated_chart",
        None,
        [1, 2],
        {"anchor": "TAB-B"},
        True,
        [1, 2],
    ),
    (
        "repeated chart id with the other tab",
        "repeated_chart",
        None,
        [1, 2],
        {"anchor": "TAB-A"},
        True,
        [],
    ),
    (
        "repeated node: every chart",
        "repeated_node",
        None,
        [1, 2, 3],
        {"anchor": "TAB-A"},
        True,
        [1, 2, 3],
    ),
    (
        "fractional chart id is not a chart",
        None,
        json.dumps(
            {
                "ROOT_ID": {"type": "ROOT", "children": ["TABS-ROOT"]},
                "TABS-ROOT": {"type": "TABS", "children": ["TAB-A", "TAB-B"]},
                "TAB-A": {"type": "TAB", "children": []},
                "TAB-B": {"type": "TAB", "children": ["CHART-1"]},
                "CHART-1": {"type": "CHART", "meta": {"chartId": 1.0}},
            }
        ),
        [1],
        {},
        True,
        [1],
    ),
    (
        "boolean chart id counts as 1",
        None,
        json.dumps(
            {
                "ROOT_ID": {"type": "ROOT", "children": ["TABS-ROOT"]},
                "TABS-ROOT": {"type": "TABS", "children": ["TAB-A", "TAB-B"]},
                "TAB-A": {"type": "TAB", "children": []},
                "TAB-B": {"type": "TAB", "children": ["CHART-1"]},
                "CHART-1": {"type": "CHART", "meta": {"chartId": True}},
            }
        ),
        [1],
        {},
        True,
        [],
    ),
    (
        "unreadable layout: every chart",
        None,
        "not json",
        [1, 2],
        {"anchor": "TAB-B"},
        True,
        [1, 2],
    ),
    (
        "layout that isn't an object: every chart",
        None,
        "[]",
        [1, 2],
        {"anchor": "TAB-B"},
        True,
        [1, 2],
    ),
    ("no layout: every chart", None, None, [1, 2], {"anchor": "TAB-B"}, True, [1, 2]),
]


def _dashboard(layout: str | None, position_json: str | None, slices: list[int]) -> Any:
    return SimpleNamespace(
        slices=[SimpleNamespace(id=chart_id) for chart_id in slices],
        position_json=json.dumps(LAYOUTS[layout]) if layout else position_json,
    )


@pytest.mark.parametrize(
    "layout, position_json, slices, state, tabs_enabled, expected",
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_report_state_charts(
    layout: str | None,
    position_json: str | None,
    slices: list[int],
    state: Any,
    tabs_enabled: bool,
    expected: list[int],
) -> None:
    from superset.time_range_limits.enforcement import report_state_charts

    dashboard = _dashboard(layout, position_json, slices)

    rendered = report_state_charts(dashboard, state, tabs_enabled)

    assert [chart.id for chart in rendered] == expected


@pytest.mark.parametrize(
    "layout, position_json, slices, state, tabs_enabled, expected",
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_report_rendered_chart_ids_match_report_state_charts(
    layout: str | None,
    position_json: str | None,
    slices: list[int],
    state: Any,
    tabs_enabled: bool,
    expected: list[int],
) -> None:
    from superset.time_range_limits.enforcement import report_rendered_chart_ids

    dashboard = _dashboard(layout, position_json, slices)

    result = report_rendered_chart_ids(dashboard, state, tabs_enabled)

    assert set(result["rendered"]).isdisjoint(result["hidden"])
    assert [chart_id for chart_id in slices if chart_id in result["rendered"]] == (
        expected
    )
    assert set(slices) <= {*result["rendered"], *result["hidden"]}
    assert all(type(chart_id) is int for chart_id in result["rendered"])
    assert all(type(chart_id) is int for chart_id in result["hidden"])


def test_report_rendered_chart_ids_include_layout_charts_not_on_the_dashboard() -> None:
    from superset.time_range_limits.enforcement import report_rendered_chart_ids

    dashboard = _dashboard("nested", None, [1, 5])

    result = report_rendered_chart_ids(dashboard, {"anchor": "TAB-B"}, True)

    assert result == {
        "rendered": [2, 3],
        "hidden": [1, 4, 5],
        "unplaced_rendered": False,
    }


def test_report_rendered_chart_ids_unplaced_chart_on_the_first_tab() -> None:
    from superset.time_range_limits.enforcement import report_rendered_chart_ids

    dashboard = _dashboard("nested", None, [1, 5])

    result = report_rendered_chart_ids(dashboard, {}, True)

    assert result == {
        "rendered": [1, 5],
        "hidden": [2, 3, 4],
        "unplaced_rendered": True,
    }


def test_report_rendered_chart_ids_unreadable_layout_renders_every_chart() -> None:
    from superset.time_range_limits.enforcement import report_rendered_chart_ids

    dashboard = _dashboard(None, "not json", [2, 1])

    result = report_rendered_chart_ids(dashboard, {"anchor": "TAB-B"}, True)

    assert result == {"rendered": [1, 2], "hidden": [], "unplaced_rendered": True}


def test_report_rendered_chart_ids_read_a_boolean_chart_id_as_1() -> None:
    from superset.time_range_limits.enforcement import report_rendered_chart_ids

    position = {
        "ROOT_ID": {"type": "ROOT", "children": ["TABS-ROOT"]},
        "TABS-ROOT": {"type": "TABS", "children": ["TAB-A", "TAB-B"]},
        "TAB-A": {"type": "TAB", "children": ["CHART-2"]},
        "TAB-B": {"type": "TAB", "children": ["CHART-1"]},
        "CHART-1": {"type": "CHART", "meta": {"chartId": True}},
        "CHART-2": {"type": "CHART", "meta": {"chartId": 2}},
    }
    dashboard = _dashboard(None, json.dumps(position), [2])

    result = report_rendered_chart_ids(dashboard, {"anchor": "TAB-B"}, True)

    assert json.dumps(result) == (
        '{"rendered": [1], "hidden": [2], "unplaced_rendered": false}'
    )
