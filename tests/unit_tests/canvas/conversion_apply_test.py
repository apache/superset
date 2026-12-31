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
"""A converted dashboard applies as operations against the built-in widgets."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_mock import MockerFixture

from superset.canvas.conversion import ChartInfo, convert_dashboard
from superset.canvas.definition.ops import apply_operations
from superset.canvas.definition.schemas import empty_definition
from tests.unit_tests.canvas.fixtures import FakeResolver, ops, sequential_widget_ids


@pytest.fixture
def builtin_widgets(mocker: MockerFixture) -> dict[str, Any]:
    from superset.core.api.core_api_injection import inject_widget_implementations
    from superset.widgets.registry import registry

    inject_widget_implementations()
    # Chart and dataset access are the database's business, not the layout's.
    mocker.patch("superset.widgets.builtin.readable_chart", return_value=MagicMock())
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    return dict(registry)


POSITION = {
    "DASHBOARD_VERSION_KEY": "v2",
    "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
    "GRID_ID": {
        "id": "GRID_ID",
        "type": "GRID",
        "children": ["HEADER-1", "ROW-1", "TABS-1"],
    },
    "HEADER-1": {"id": "HEADER-1", "type": "HEADER", "meta": {"text": "Sales"}},
    "ROW-1": {"id": "ROW-1", "type": "ROW", "children": ["CHART-1", "COLUMN-1"]},
    "CHART-1": {
        "id": "CHART-1",
        "type": "CHART",
        "meta": {"chartId": 1, "width": 6, "height": 50},
    },
    "COLUMN-1": {
        "id": "COLUMN-1",
        "type": "COLUMN",
        "children": ["MARKDOWN-1", "CHART-2"],
        "meta": {"width": 6},
    },
    "MARKDOWN-1": {
        "id": "MARKDOWN-1",
        "type": "MARKDOWN",
        "meta": {"code": "Hello", "height": 10},
    },
    "CHART-2": {"id": "CHART-2", "type": "CHART", "meta": {"chartId": 2, "height": 30}},
    "TABS-1": {"id": "TABS-1", "type": "TABS", "children": ["TAB-a"]},
    "TAB-a": {
        "id": "TAB-a",
        "type": "TAB",
        "children": ["ROW-2"],
        "meta": {"text": "A"},
    },
    "ROW-2": {"id": "ROW-2", "type": "ROW", "children": ["CHART-3"]},
    "CHART-3": {"id": "CHART-3", "type": "CHART", "meta": {"chartId": 3, "width": 12}},
}

METADATA = {
    "native_filter_configuration": [
        {
            "id": "f1",
            "name": "Region",
            "type": "NATIVE_FILTER",
            "filterType": "filter_select",
            "targets": [{"datasetId": 7, "column": {"name": "region"}}],
            "scope": {"rootPath": ["TAB-a"], "excluded": []},
        }
    ],
    "color_scheme": "supersetColors",
    "refresh_frequency": 60,
    "cross_filters_enabled": False,
}

CHARTS = {
    1: ChartInfo(1, "Revenue"),
    2: ChartInfo(2, "Orders"),
    3: ChartInfo(3, "Churn"),
}


def test_converted_operations_build_a_valid_canvas(
    builtin_widgets: dict[str, Any],
) -> None:
    conversion = convert_dashboard(POSITION, METADATA, CHARTS)
    pending: dict[str, Any] = {}

    with patch(
        "superset.canvas.definition.ops.get_widget_types", return_value=builtin_widgets
    ):
        definition, applied = apply_operations(
            empty_definition(),
            ops(*conversion.ops),
            widget_types=builtin_widgets,
            resolver=FakeResolver(),
            pending=pending,
            new_widget_id=sequential_widget_ids(),
        )

    assert len(applied) == len(conversion.ops)
    nodes = definition["nodes"]
    assert definition["root"]["children"] == [
        "filters",
        "heading-sales",
        "revenue",
        "markdown",
        "orders",
        "tabs",
    ]
    # Content widgets are entities, saved with the canvas; containers and text
    # stay on their placements.
    assert {w.widget_type for w in pending.values()} == {"chart", "filter.select"}
    assert nodes["revenue"]["widgetId"] in pending
    assert pending[nodes["revenue"]["widgetId"]].name == "Revenue"
    assert pending[nodes["revenue"]["widgetId"]].props == {"chartId": 1}
    assert nodes["heading-sales"]["widgetType"] == "markdown"
    # The dashboard column's children stack on the root grid, no group around them.
    assert nodes["markdown"]["layout"] == {
        "col": 15,
        "row": 2,
        "colSpan": 10,
        "rowSpan": 2,
    }
    assert nodes["orders"]["layout"] == {
        "col": 15,
        "row": 4,
        "colSpan": 10,
        "rowSpan": 5,
    }
    assert nodes["tabs"]["children"] == ["tab-a"]
    assert nodes["tab-a"]["children"] == ["churn"]
    # The bar is the left panel; the content keeps the dashboard's rows beside
    # it: heading, then the first row.
    assert nodes["filters"]["layout"] == {
        "col": 1,
        "row": 1,
        "colSpan": 4,
        "rowSpan": 3,
    }
    assert nodes["filters"]["props"] == {
        "orientation": "vertical",
        "applyMode": "manual",
    }
    assert nodes["heading-sales"]["layout"]["row"] == 1
    assert nodes["revenue"]["layout"] == {
        "col": 5,
        "row": 2,
        "colSpan": 10,
        "rowSpan": 7,
    }
    # The band is as tall as the chart beside the stack.
    assert nodes["tabs"]["layout"]["row"] == nodes["revenue"]["layout"]["row"] + 7
    scope = definition["interactions"]["filters"]["filter-region"]
    assert (scope["mode"], scope["targets"]) == ("custom", ["churn"])
    assert definition["settings"]["colors"]["scheme"] == "supersetColors"
    assert definition["settings"]["refresh"]["interval"] == 60
    assert definition["settings"]["crossFilters"]["enabled"] is False
    assert conversion.report == []


def test_a_spacer_column_stays_a_gap_on_the_canvas(
    builtin_widgets: dict[str, Any],
) -> None:
    position = {
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["ROW-1"]},
        "ROW-1": {
            "id": "ROW-1",
            "type": "ROW",
            "children": ["CHART-1", "COLUMN-1", "CHART-2"],
        },
        "CHART-1": {"id": "CHART-1", "type": "CHART", "meta": {"chartId": 1}},
        "COLUMN-1": {"id": "COLUMN-1", "type": "COLUMN", "meta": {"width": 4}},
        "CHART-2": {"id": "CHART-2", "type": "CHART", "meta": {"chartId": 2}},
    }
    conversion = convert_dashboard(position, {}, CHARTS)

    with patch(
        "superset.canvas.definition.ops.get_widget_types", return_value=builtin_widgets
    ):
        definition, _ = apply_operations(
            empty_definition(),
            ops(*conversion.ops),
            widget_types=builtin_widgets,
            resolver=FakeResolver(),
            pending={},
            new_widget_id=sequential_widget_ids(),
        )

    nodes = definition["nodes"]
    assert [
        (nodes[node_id]["layout"]["col"], nodes[node_id]["layout"]["row"])
        for node_id in ("revenue", "orders")
    ] == [(1, 1), (17, 1)]


def test_cross_filtering_is_reported_and_the_rest_applies(
    builtin_widgets: dict[str, Any],
) -> None:
    # A narrowed scope once emitted a set_scope no widget could hold, which
    # failed the whole conversion.
    metadata = {
        **{k: v for k, v in METADATA.items() if k != "cross_filters_enabled"},
        "chart_configuration": {
            "1": {
                "id": 1,
                "crossFilters": {"scope": {"rootPath": ["TAB-a"], "excluded": []}},
            }
        },
    }
    conversion = convert_dashboard(POSITION, metadata, CHARTS)

    with patch(
        "superset.canvas.definition.ops.get_widget_types", return_value=builtin_widgets
    ):
        definition, _ = apply_operations(
            empty_definition(),
            ops(*conversion.ops),
            widget_types=builtin_widgets,
            resolver=FakeResolver(),
            pending={},
            new_widget_id=sequential_widget_ids(),
        )

    assert "revenue" in definition["nodes"]
    assert [(i.code, i.source) for i in conversion.report] == [
        ("unsupported_setting", "cross_filters_enabled")
    ]
