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

"""Exact, simultaneous native metric replacement contracts."""

from collections.abc import Callable
from copy import deepcopy
from typing import Any, TYPE_CHECKING
from unittest.mock import patch

import pytest
from pydantic import TypeAdapter, ValidationError

from superset.mcp_service.chart.chart_utils import map_config_to_form_data
from superset.mcp_service.chart.metric_patch import (
    metric_slots,
    MetricSlot,
    replace_native_metrics,
)
from superset.mcp_service.chart.registry import get_registry
from superset.mcp_service.chart.schemas import (
    ChartConfig,
    DuplicateChartRequest,
    MetricReplacement,
    UpdateChartRequest,
)
from superset.mcp_service.chart.tool.get_chart_type_schema import _CHART_EXAMPLES
from superset.utils.core import get_metric_name
from tests.unit_tests.mcp_service.chart.test_mixed_copy_merge import (
    mixed_yoy_percentage_form_data,
)

if TYPE_CHECKING:
    from superset.mcp_service.chart.plugin import ChartTypePlugin
    from superset.mcp_service.chart.schemas import GenerateChartResponse


def swap(old: str, new: str, query: str | None = None) -> MetricReplacement:
    """Build an explicitly saved-metric replacement."""
    return MetricReplacement.model_validate(
        {"old": old, "new": {"name": new, "saved_metric": True}, "query": query}
    )


@pytest.mark.parametrize("query", ["A", "B"])
@pytest.mark.parametrize("inherited", [False, True])
def test_mixed_patch_is_copy_on_write(query: str, inherited: bool) -> None:
    """A replacement changes only its requested query's original effective list."""
    original: dict[str, Any] = mixed_yoy_percentage_form_data()
    if inherited:
        original.pop("metrics_b")
    before: dict[str, Any] = deepcopy(original)
    old: str = "old_primary" if query == "A" or inherited else "old_secondary"
    result: dict[str, Any]
    warnings: list[str]
    result, warnings = replace_native_metrics(
        original, [swap(old, "replacement", query)]
    )
    expected: dict[str, Any] = deepcopy(original)
    if inherited:
        expected["metrics_b"] = deepcopy(original["metrics"])
    expected["metrics" if query == "A" else "metrics_b"][0] = "replacement"
    assert result == expected
    assert original == before


@pytest.mark.parametrize("value", [None, []])
def test_falsey_secondary_does_not_inherit(value: Any) -> None:
    """Explicit empty or null B is not an inherited A metric list."""
    source: dict[str, Any] = {
        "viz_type": "mixed_timeseries",
        "metrics": ["old"],
        "metrics_b": value,
    }
    result: dict[str, Any]
    result, _ = replace_native_metrics(source, [swap("old", "new")])
    assert result["metrics_b"] == value
    assert result["metrics"] == ["new"]


def test_inherited_omitted_query_is_ambiguous() -> None:
    """Omitted query searches both effective queries, not just A."""
    with pytest.raises(ValueError, match="matched 2"):
        replace_native_metrics(
            {"viz_type": "mixed_timeseries", "metrics": ["old"]}, [swap("old", "new")]
        )


@pytest.mark.parametrize(
    "metrics,replacements",
    [
        (["a", "b"], [swap("a", "b")]),
        (["a", "b"], [swap("a", "c"), swap("b", "c")]),
        (["a", "a"], [swap("a", "b")]),
        (["a"], [swap("a", "b"), swap("a", "c")]),
        (["a"], [swap("A", "b")]),
        (["a"], [swap("a", "b", "B")]),
    ],
)
def test_invalid_patch_rejected_before_dedup(
    metrics: list[str], replacements: list[MetricReplacement]
) -> None:
    """Ambiguity, duplicates, collisions and nonexact names cannot drop metrics."""
    with pytest.raises(
        ValueError, match="matched|Duplicate|duplicate|Query B|registered|active"
    ):
        replace_native_metrics(
            {"viz_type": "echarts_timeseries_line", "metrics": metrics}, replacements
        )


def test_simultaneous_swap_and_reference_warnings() -> None:
    """Chains do not cascade; retained native references and colors are unchanged."""
    source: dict[str, Any] = {
        "viz_type": "table",
        "query_mode": "aggregate",
        "metrics": ["a", "b"],
        "orderby": [["a", False]],
        "order_by_cols": ['["a", true]'],
        "series_limit_metric": "a",
        "x_axis_sort": "a",
        "column_config": {"a": {"d3NumberFormat": ".2f"}},
        "conditional_formatting": [{"column": "a"}],
        "label_colors": {"a": "red"},
    }
    result: dict[str, Any]
    warnings: list[str]
    result, warnings = replace_native_metrics(source, [swap("a", "b"), swap("b", "a")])
    assert result == {**source, "metrics": ["b", "a"]}
    for name in (
        "orderby",
        "order_by_cols",
        "series_limit_metric",
        "x_axis_sort",
        "column_config",
        "conditional_formatting",
    ):
        assert any(name in warning for warning in warnings)


@pytest.mark.parametrize(
    "metric,old",
    [
        ({"expressionType": "SQL", "sqlExpression": "SUM(sales)"}, "SUM(sales)"),
        (
            {
                "expressionType": "SIMPLE",
                "column": {"column_name": "sales"},
                "aggregate": "SUM",
            },
            "SUM(sales)",
        ),
    ],
)
def test_unlabeled_legacy_metric_uses_native_name(
    metric: dict[str, Any], old: str
) -> None:
    """Unlabeled SQL and SIMPLE metric selectors use get_metric_name's fallback."""
    result: dict[str, Any]
    result, _ = replace_native_metrics(
        {"viz_type": "big_number_total", "metric": metric}, [swap(old, "new")]
    )
    assert result["metric"] == "new"


def test_registered_plugins_have_patch_coverage() -> None:
    """Every registered example with active metrics supports a narrow replacement."""
    covered: set[str] = set()
    for plugin in get_registry().all_plugins():
        for example in _CHART_EXAMPLES.get(plugin.chart_type, []):
            config: ChartConfig = TypeAdapter(ChartConfig).validate_python(example)
            with patch(
                "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
                return_value=True,
            ):
                native: dict[str, Any] = map_config_to_form_data(
                    config, None, include_disabled=True
                )
            if native["viz_type"] == "mixed_timeseries":
                continue
            slots: list[MetricSlot] = metric_slots(native)
            if not slots:
                continue
            old: str = get_metric_name(slots[0].metric)
            if sum(get_metric_name(slot.metric) == old for slot in slots) != 1:
                continue
            result: dict[str, Any]
            result, _ = replace_native_metrics(native, [swap(old, "replacement")])
            assert "replacement" in [
                get_metric_name(slot.metric) for slot in metric_slots(result)
            ]
            covered.add(plugin.chart_type)
    assert {
        "xy",
        "table",
        "big_number",
        "bubble_v2",
        "sunburst",
        "treemap_v2",
    } <= covered


@pytest.mark.parametrize(
    "source",
    [
        {"viz_type": "unregistered", "metrics": ["old"]},
        {
            "viz_type": "table",
            "query_mode": "raw",
            "metrics": ["old"],
            "all_columns": ["name"],
        },
        {"viz_type": "histogram_v2", "column": "sales", "metric": "old"},
    ],
)
def test_no_active_metric_role_is_refused(source: dict[str, Any]) -> None:
    with pytest.raises(
        ValueError, match="matched|Duplicate|duplicate|Query B|registered|active"
    ):
        replace_native_metrics(source, [swap("old", "new")])


@pytest.mark.parametrize("request_type", [DuplicateChartRequest, UpdateChartRequest])
def test_patch_schema_rejects_empty_or_full_config(request_type: Any) -> None:
    with pytest.raises(ValidationError):
        request_type(identifier=1, replace_metrics=[])
    with pytest.raises(ValidationError):
        request_type(
            identifier=1,
            replace_metrics=[swap("old", "new")],
            config={
                "chart_type": "big_number",
                "metric": {"name": "sales", "aggregate": "SUM"},
            },
        )


@pytest.mark.parametrize("preview", [False, True])
def test_update_patch_builders_and_rebind(preview: bool) -> None:
    """Both update products patch native state and refuse an actual target change."""
    from unittest.mock import Mock

    from superset.mcp_service.chart.tool.update_chart import (
        _build_preview_form_data,
        _build_update_payload,
    )
    from superset.utils import json

    original: dict[str, Any] = mixed_yoy_percentage_form_data()
    chart: Mock = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        params=json.dumps(original),
        slice_name="Mixed",
    )
    request: UpdateChartRequest = UpdateChartRequest(
        identifier=42, replace_metrics=[swap("old_secondary", "new")]
    )
    build: Callable[..., dict[str, Any] | GenerateChartResponse] = (
        _build_preview_form_data if preview else _build_update_payload
    )
    result: dict[str, Any] | GenerateChartResponse = build(request, chart)
    assert isinstance(result, dict)
    actual: dict[str, Any] = result if preview else json.loads(result["params"])
    assert actual["metrics_b"] == ["new"]
    assert actual["adhoc_filters_b"] == original["adhoc_filters_b"]
    with pytest.raises(ValueError, match="rebind"):
        build(request.model_copy(update={"dataset_id": 23}), chart)
    assert build(request.model_copy(update={"dataset_id": 22}), chart)


@pytest.mark.parametrize("invalid", [None, "new_metric", "retained_column"])
def test_patch_validation_checks_new_and_retained_roles(
    app_context: None, invalid: str | None
) -> None:
    """Exercise the real dataset/native validators, isolating only DB execution."""
    from unittest.mock import Mock

    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.mcp_service.chart.compile import CompileResult
    from superset.mcp_service.chart.schemas import TableChartConfig
    from superset.mcp_service.chart.tool.update_chart import (
        _validate_metric_patch_against_target,
    )
    from superset.models.core import Database

    dataset: SqlaTable = SqlaTable(
        id=3,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name="category", type="TEXT"),
            TableColumn(column_name="sales", type="FLOAT"),
        ],
        metrics=[SqlMetric(metric_name="revenue", expression="SUM(sales)")],
    )
    metric: str = "missing" if invalid == "new_metric" else "revenue"
    config: ChartConfig = TableChartConfig(
        columns=[{"name": metric, "saved_metric": True}]
    )
    native: dict[str, Any] = {
        "viz_type": "echarts_timeseries_bar",
        "x_axis": "missing" if invalid == "retained_column" else "category",
        "metrics": [metric],
        "datasource": "3__table",
    }
    before: dict[str, Any] = deepcopy(native)
    chart: Mock = Mock(id=42, datasource=dataset, datasource_id=3)
    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch(
            "superset.mcp_service.chart.tool.update_chart._compile_chart",
            return_value=CompileResult(success=True),
        ) as compile_chart,
    ):
        error: GenerateChartResponse | None = _validate_metric_patch_against_target(
            config, native, chart, None, "table"
        )
    assert (error is not None) is (invalid is not None)
    assert compile_chart.call_count == (0 if invalid else 1)
    assert native == before


@pytest.mark.parametrize(
    "radius",
    [
        {"type": "metric", "value": "old"},
        "old",
        {"type": "fix", "value": 100},
        "100",
    ],
)
def test_geographic_radius_slots(radius: Any) -> None:
    """Only metric-backed radius controls participate, including native legacy refs."""
    source: dict[str, Any] = {
        "viz_type": "deck_scatter",
        "mcp_geographic": True,
        "spatial": {"type": "latlong", "latCol": "latitude", "lonCol": "longitude"},
        "point_radius_fixed": radius,
    }
    before: dict[str, Any] = deepcopy(source)
    metric_backed: bool = (
        radius == "old" or isinstance(radius, dict) and radius["type"] == "metric"
    )
    if metric_backed:
        candidate: dict[str, Any]
        candidate, _ = replace_native_metrics(source, [swap("old", "new")])
        assert [slot.metric for slot in metric_slots(candidate)] == ["new"]
    else:
        assert metric_slots(source) == []
        with pytest.raises(ValueError, match="no active metric"):
            replace_native_metrics(source, [swap("old", "new")])
    assert source == before


def test_same_query_ambiguity_guidance() -> None:
    """A query selector cannot resolve duplicate roles within one query."""
    with pytest.raises(ValueError, match="full config") as error:
        replace_native_metrics(
            {
                "viz_type": "table",
                "query_mode": "aggregate",
                "metrics": ["old"],
                "percent_metrics": ["old"],
            },
            [swap("old", "new")],
        )
    assert "specify query A/B" not in str(error.value)


@pytest.mark.parametrize("explicit", [False, True])
def test_secondary_warning_names_actual_control(explicit: bool) -> None:
    """Inherited controls have no fictional suffixed path in warnings."""
    source: dict[str, Any] = {
        "viz_type": "mixed_timeseries",
        "metrics": ["old"],
        "series_limit_metric": "old",
    }
    if explicit:
        source["series_limit_metric_b"] = "old"
    warnings: list[str]
    _, warnings = replace_native_metrics(source, [swap("old", "new", "B")])
    assert any(
        (
            "series_limit_metric_b"
            if explicit
            else "series_limit_metric (inherited by Query B)"
        )
        in warning
        for warning in warnings
    )
    if not explicit:
        assert all("series_limit_metric_b" not in warning for warning in warnings)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(
    "new",
    [
        {"name": "replacement", "saved_metric": True},
        {"name": "100", "saved_metric": True},
        {"name": "sales", "aggregate": "SUM"},
        {"sql_expression": "SUM(sales)", "label": "Revenue"},
    ],
)
def test_geographic_radius_replacement_encoding(
    legacy: bool, new: dict[str, Any]
) -> None:
    """Legacy and typed radius slots stay queryable for every replacement shape."""
    from superset.mcp_service.chart.chart_utils import create_metric_object
    from superset.mcp_service.chart.plugins.geographic import DeckScatterChartPlugin
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    source: dict[str, Any] = {
        "viz_type": "deck_scatter",
        "mcp_geographic": True,
        "spatial": {"type": "latlong", "latCol": "latitude", "lonCol": "longitude"},
        "point_radius_fixed": "old" if legacy else {"type": "metric", "value": "old"},
        "unknown_control": {"keep": True},
    }
    before: dict[str, Any] = deepcopy(source)
    replacement: MetricReplacement = MetricReplacement(old="old", new=new)
    expected: dict[str, Any] | str = create_metric_object(replacement.new)
    candidate: dict[str, Any]
    candidate, _ = replace_native_metrics(source, [replacement])
    assert candidate["point_radius_fixed"] == {"type": "metric", "value": expected}
    plugin: ChartTypePlugin | None = plugin_for_viz_type("deck_scatter")
    assert isinstance(plugin, DeckScatterChartPlugin)
    assert plugin.result_metrics(candidate) == [expected]
    queries: list[dict[str, Any]] | None = plugin.build_query_dicts(
        candidate, viz_type="deck_scatter", engine="", row_limit=None, order_desc=None
    )
    assert queries is not None
    assert queries[0]["metrics"] == [expected]
    assert [slot.metric for slot in metric_slots(candidate)] == [expected]
    assert candidate["spatial"] == before["spatial"]
    assert candidate["unknown_control"] == before["unknown_control"]
    assert source == before
