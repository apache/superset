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
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from superset.datasets.column_usage import (
    EXACT,
    find_column_usage,
    POSSIBLE,
    scan_chart_params,
    scan_dashboard_filters,
)
from superset.sql.parse import extract_expression_column_names
from superset.utils import json


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("SUM(amount)", {"amount"}),
        ("t.Amount + tax", {"amount", "tax"}),
        ("COUNT(*)", set()),
        ("SUM(((amount", None),
        ("(" * 5000 + "a" + ")" * 5000, None),
        ("a + " * 10_000 + "a", None),
    ],
)
def test_extract_expression_column_names(
    expression: str, expected: set[str] | None
) -> None:
    assert extract_expression_column_names(expression, "postgresql") == expected


def test_chart_params() -> None:
    params = {
        "groupby": ["Region"],
        "metrics": [
            {"expressionType": "SQL", "sqlExpression": "SUM(amount)"},
            {"expressionType": "SIMPLE", "column": {"column_name": "qty"}},
            "Revenue",
        ],
        "adhoc_filters": [{"expressionType": "SIMPLE", "subject": "tax"}],
        "groupbyRows": ["city"],
        "viz_type": "line",
    }
    hits = scan_chart_params(
        params,
        {"region", "amount", "qty", "tax", "city", "line", "cost"},
        metric_columns={"revenue": frozenset({"cost"})},
    )
    assert hits == {
        "region": EXACT,
        "amount": POSSIBLE,
        "qty": EXACT,
        "tax": EXACT,
        "city": POSSIBLE,
        "cost": POSSIBLE,
    }


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"metric": "amount"}, {"amount": POSSIBLE}),
        (
            {"timeseries_limit_metric": {"sqlExpression": "SUM(amount)"}},
            {"amount": POSSIBLE},
        ),
        ({"order_by_cols": ['["amount", true]']}, {"amount": POSSIBLE}),
        ({"adhoc_filters": [{"subject": "x", "comparator": "amount"}]}, {}),
        ({"filters": [{"col": "x", "val": "amount"}]}, {}),
        (
            {"metrics": [{"column": {"column_name": "x", "type": "amount"}}]},
            {},
        ),
        ({"column_config": {"amount": {"d3NumberFormat": ","}}}, {"amount": POSSIBLE}),
        ({"where": "amount > 1"}, {"amount": POSSIBLE}),
    ],
)
def test_chart_params_possible_only(
    params: dict[str, Any], expected: dict[str, str]
) -> None:
    assert scan_chart_params(params, {"amount"}) == expected


def test_chart_params_exact_wins_and_bad_input_is_ignored() -> None:
    params = {
        "groupby": ["amount", 5, None],
        "metrics": [{"sqlExpression": "SUM(amount"}],
        "columns": [[[[[[[[[[[["amount"]]]]]]]]]]]],
    }
    assert scan_chart_params(params, {"amount"}) == {"amount": EXACT}
    assert scan_chart_params({"metrics": [{"sqlExpression": "SUM(paid"}]}, {"id"}) == {}


def _metadata(dataset_id: Any, column: str) -> str:
    return json.dumps(
        {
            "native_filter_configuration": [
                {
                    "name": "Region filter",
                    "targets": [{"datasetId": dataset_id, "column": {"name": column}}],
                }
            ]
        }
    )


def test_dashboard_filters() -> None:
    assert scan_dashboard_filters(_metadata(1, "region"), 1, {"region"}) == {
        "Region filter": {"region"}
    }
    assert scan_dashboard_filters(_metadata(2, "region"), 1, {"region"}) == {}
    assert scan_dashboard_filters("{oops", 1, {"region"}) == {}
    assert scan_dashboard_filters('{"native_filter_configuration": 3}', 1, {"a"}) == {}


def test_find_column_usage() -> None:
    dataset: Any = SimpleNamespace(
        id=1,
        database=SimpleNamespace(backend="postgresql"),
        metrics=[
            SimpleNamespace(metric_name="Revenue", expression="SUM(amount)"),
            SimpleNamespace(metric_name="Rows", expression="COUNT(*)"),
        ],
        columns=[
            SimpleNamespace(column_name="amount", expression=None),
            SimpleNamespace(column_name="double", expression="amount * 2"),
        ],
    )
    charts: Any = [
        SimpleNamespace(id=10, slice_name="a", params='{"metrics": ["Revenue"]}'),
        SimpleNamespace(
            id=11,
            slice_name="b",
            params='{"groupby": ["Amount"], "metric": {"sqlExpression": "MAX(qty)"}}',
        ),
        SimpleNamespace(id=12, slice_name="c", params="{}"),
        SimpleNamespace(id=13, slice_name="d", params="{oops"),
        SimpleNamespace(id=14, slice_name="e", params="[" * 100_000),
    ]
    dashboards: Any = [
        SimpleNamespace(id=5, dashboard_title="D", json_metadata=_metadata(1, "amount"))
    ]
    usage = find_column_usage(dataset, ["Amount", "amount", "qty"], charts, dashboards)
    both = {"Amount": POSSIBLE, "amount": POSSIBLE}

    assert usage == {
        "metrics": [{"metric_name": "Revenue", "columns": both}],
        "calculated_columns": [{"column_name": "double", "columns": both}],
        "charts": [
            {"id": 10, "slice_name": "a", "columns": both},
            {
                "id": 11,
                "slice_name": "b",
                "columns": {"Amount": EXACT, "amount": EXACT, "qty": POSSIBLE},
            },
        ],
        "dashboards": [
            {
                "id": 5,
                "title": "D",
                "filters": ["Region filter"],
                "columns": {"Amount": EXACT, "amount": EXACT},
            }
        ],
    }


def test_saved_metric_name_is_not_a_column_mention() -> None:
    hits = scan_chart_params(
        {"metrics": ["count"]}, {"count"}, metric_columns={"count": frozenset()}
    )
    assert hits == {}


def test_usage_through_calculated_column() -> None:
    dataset: Any = SimpleNamespace(
        id=1,
        database=SimpleNamespace(backend="postgresql"),
        metrics=[SimpleNamespace(metric_name="total", expression="SUM(double)")],
        columns=[
            SimpleNamespace(column_name="amount", expression=None),
            SimpleNamespace(column_name="double", expression="amount * 2"),
        ],
    )
    charts: Any = [
        SimpleNamespace(id=10, slice_name="a", params='{"groupby": ["double"]}'),
        SimpleNamespace(id=11, slice_name="b", params='{"metrics": ["total"]}'),
        SimpleNamespace(
            id=12,
            slice_name="c",
            params='{"metrics": [{"sqlExpression": "MAX(double)"}]}',
        ),
    ]
    usage = find_column_usage(dataset, ["amount"], charts, [])
    assert usage["metrics"] == [
        {"metric_name": "total", "columns": {"amount": POSSIBLE}}
    ]
    assert [chart["id"] for chart in usage["charts"]] == [10, 11, 12]


def test_metric_name_shadows_column_only_in_metric_params() -> None:
    hits = scan_chart_params(
        {"groupbyRows": ["count"]}, {"count"}, metric_columns={"count": frozenset()}
    )
    assert hits == {"count": POSSIBLE}


def test_semantic_view_filter_target_is_not_the_dataset() -> None:
    metadata = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "F",
                    "targets": [
                        {
                            "datasetId": 1,
                            "datasourceType": "semantic_view",
                            "column": {"name": "amount"},
                        }
                    ],
                }
            ]
        }
    )
    assert scan_dashboard_filters(metadata, 1, {"amount"}) == {}


def test_unparsable_expression_keeps_quoted_names() -> None:
    from superset.datasets.column_usage import _expression_columns

    names = _expression_columns(
        'SUM("Order Amount") {% if x %}+ [Tax Rate]{% endif %}', "postgresql"
    )
    assert {"order amount", "tax rate"} <= names


@pytest.mark.parametrize(
    "params",
    [
        {"seriesType": "line"},
        {"legendOrientation": "top", "label_position": "top"},
        {"comparison_type": "values", "sort_series_type": "sum"},
        {"y_axis_title": "count", "x_axis_title": "value"},
        {"label_colors": {"line": "#000000"}},
        {"matrixify_mode_columns": "metrics"},
        {"queryFields": {"columns": "groupby"}},
    ],
)
def test_chart_settings_are_not_column_mentions(params: dict[str, Any]) -> None:
    wanted = {"line", "top", "values", "sum", "count", "value", "metrics", "groupby"}
    assert scan_chart_params(params, wanted) == {}


@pytest.mark.parametrize(
    "params",
    [
        {"groupbyRows": ["line"]},
        {"source": "line", "target": "other"},
        {"source_category": "line", "target_category": "other"},
        {"x_axis_sort": "line"},
        {"legacy_order_by": "line"},
        {"orderby": "line"},
        {"spatial": {"type": "latlong", "latCol": "line", "lonCol": "other"}},
        {"tooltip_columns": ["line"]},
        {"metrics_b": ["line"]},
        {"temporal_columns_lookup": {"line": True}},
        {"point_radius_fixed": {"type": "metric", "value": {"column": "line"}}},
        {"custom_plugin_setting": {"sqlExpression": "MAX(line)"}},
    ],
)
def test_column_controls_still_match(params: dict[str, Any]) -> None:
    assert scan_chart_params(params, {"line"}) == {"line": POSSIBLE}
