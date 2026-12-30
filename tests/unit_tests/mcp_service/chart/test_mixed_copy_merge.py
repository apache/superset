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

"""Full native Mixed state regressions shared by copy and update paths."""

from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
import yaml

from superset.mcp_service.chart.chart_utils import (
    map_config_to_form_data,
    merge_form_data_for_update,
)
from superset.mcp_service.chart.schemas import (
    MixedTimeseriesChartConfig,
    UpdateChartRequest,
)
from superset.mcp_service.chart.tool.update_chart import (
    _build_preview_form_data,
    _build_update_payload,
)
from superset.utils import json


def mixed_yoy_percentage_form_data() -> dict[str, Any]:
    """Load the public Explore export plus synthetic YoY comparison controls."""
    return yaml.safe_load(
        (Path(__file__).parent / "fixtures/mixed_yoy_percentage.yaml").read_text()
    )


def mixed_yoy_percentage_config(**overrides: Any) -> MixedTimeseriesChartConfig:
    """Replace two saved metrics while retaining the exact native adhoc identity."""
    return MixedTimeseriesChartConfig.model_validate(
        {
            "x": {"name": "order_date"},
            "y": [
                {"name": "new_primary", "saved_metric": True},
                {
                    "name": "sales",
                    "aggregate": "SUM",
                    "label": "SUM(sales)",
                    "has_custom_label": False,
                },
                {
                    "name": "sales",
                    "aggregate": "AVG",
                    "label": "Average sale",
                    "has_custom_label": True,
                },
            ],
            "y_secondary": [{"name": "new_secondary", "saved_metric": True}],
            **overrides,
        }
    )


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("absent", [False, True])
def test_update_mixed_yoy_percentage_full_native_diff(
    preview: bool, absent: bool
) -> None:
    """Both update paths change only requested metrics and operation identity."""
    original = mixed_yoy_percentage_form_data()
    if absent:
        for key in ("zoomable", "rich_tooltip", "yAxisIndex", "yAxisIndexB"):
            original.pop(key)
    before = deepcopy(original)
    chart = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        viz_type="mixed_timeseries",
        slice_name="YoY mixed chart",
        params=json.dumps(original),
    )
    config = mixed_yoy_percentage_config()
    request = UpdateChartRequest(identifier=42, config=config, generate_preview=preview)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        result = (_build_preview_form_data if preview else _build_update_payload)(
            request, chart, config
        )
    assert isinstance(result, dict)
    actual = result if preview else json.loads(result["params"])
    expected = deepcopy(original)
    expected.update(
        metrics=["new_primary", *original["metrics"][1:]],
        metrics_b=["new_secondary"],
        slice_id=42,
    )
    if preview:
        expected["slice_name"] = "YoY mixed chart"
    assert actual == expected
    assert original == before
    assert json.loads(chart.params) == before


@pytest.mark.parametrize(
    "overrides,removed",
    [
        ({"groupby": []}, {"columns", "series_columns"}),
        ({"group_by": [{"name": "country"}]}, {"columns", "series_columns"}),
        ({"filters_b": []}, {"where_b", "having_b"}),
        (
            {"filters_secondary": [{"column": "sales", "op": ">", "value": 10}]},
            {"where_b", "having_b"},
        ),
        ({"adhoc_filters_b": None}, {"where_b", "having_b"}),
    ],
)
def test_mixed_replacement_clears_alias_family(
    overrides: dict[str, Any], removed: set[str]
) -> None:
    """Explicit replacement suppresses every saved alias in the same role family."""
    original = mixed_yoy_percentage_form_data()
    original.update(
        series_limit_metric_b="ranking", order_by_cols_b=['["sales", false]']
    )
    config = mixed_yoy_percentage_config(**overrides)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert not removed & result.keys()
    # Primary and secondary predicate/ranking families are independent.
    assert result["series_limit_metric"] == "ranking"


def test_mixed_metric_matching_is_not_label_only() -> None:
    """Changing an expression while reusing a label must not resurrect old SQL."""
    original = mixed_yoy_percentage_form_data()
    config = mixed_yoy_percentage_config(
        y=[
            {
                "name": "sales",
                "aggregate": "AVG",
                "label": "SUM(sales)",
                "has_custom_label": False,
            }
        ]
    )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result["metrics"][0]["aggregate"] == "AVG"


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("suffix", ["", "_b"])
@pytest.mark.parametrize("clear", [False, True])
def test_update_filter_edit_preserves_native_time_window(
    preview: bool, suffix: str, clear: bool
) -> None:
    """Predicate replacement/clear leaves each query's Explore time window intact."""
    original = mixed_yoy_percentage_form_data()
    chart = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        viz_type="mixed_timeseries",
        slice_name="YoY mixed chart",
        params=json.dumps(original),
    )
    field = "filters_secondary" if suffix else "filters"
    config = mixed_yoy_percentage_config(
        **{field: [] if clear else [{"column": "region", "op": "=", "value": "East"}]}
    )
    request = UpdateChartRequest(identifier=42, config=config, generate_preview=preview)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        result = (_build_preview_form_data if preview else _build_update_payload)(
            request, chart, config
        )
    actual = result if preview else json.loads(result["params"])
    assert original[f"adhoc_filters{suffix}"][0] in actual[f"adhoc_filters{suffix}"]
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(actual, "mixed_timeseries", 22)
    assert context is not None
    for query in context["queries"]:
        assert any(
            f["op"] == "TEMPORAL_RANGE"
            and f["val"] == original["adhoc_filters"][0]["comparator"]
            for f in query["filters"]
        )


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize(
    "field", ["orderby_b", "series_limit_metric_b", "timeseries_limit_metric_b"]
)
@pytest.mark.parametrize("clear", [False, True])
def test_update_query_b_replacement_blocks_primary_aliases(
    preview: bool, field: str, clear: bool
) -> None:
    """The actual B query uses its replacement/clear, never A's competing alias."""
    original = mixed_yoy_percentage_form_data()
    original.update(
        groupby_b=["region"],
        series_limit_b=1,
        series_limit_metric_b="old_secondary_rank",
        timeseries_limit_metric_b="old_secondary_rank",
        order_by_cols_b=['["sales", false]'],
    )
    value: object
    if field == "orderby_b":
        value = [] if clear else [["new_secondary", True]]
    else:
        value = None if clear else {"name": "new_secondary_rank", "saved_metric": True}
    config = mixed_yoy_percentage_config(**{field: value})
    chart = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        viz_type="mixed_timeseries",
        slice_name="YoY mixed chart",
        params=json.dumps(original),
    )
    request = UpdateChartRequest(identifier=42, config=config, generate_preview=preview)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        result = (_build_preview_form_data if preview else _build_update_payload)(
            request, chart, config
        )
    actual = result if preview else json.loads(result["params"])
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(actual, "mixed_timeseries", 22)
    assert context is not None
    primary, secondary = context["queries"]
    assert primary["series_limit_metric"] == "ranking"
    if field == "orderby_b":
        # The native builder defaults an empty ordering to B's own rank metric.
        assert secondary["orderby"] == (
            [["old_secondary_rank", False]] if clear else [["new_secondary", True]]
        )
    else:
        assert secondary.get("series_limit_metric") == (
            None if clear else "new_secondary_rank"
        )


@pytest.mark.parametrize("time_range", [None, "No filter", "Last year"])
@pytest.mark.parametrize("replace_filters", [False, True])
def test_explicit_query_b_time_edit_replaces_saved_temporal_filter(
    time_range: str | None,
    replace_filters: bool,
) -> None:
    """An explicit time edit/clear must not resurrect the saved adhoc comparator."""
    original = mixed_yoy_percentage_form_data()
    config = mixed_yoy_percentage_config(
        time_range_b=time_range,
        **({"filters_secondary": []} if replace_filters else {}),
    )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    expected_filter = {
        **original["adhoc_filters_b"][0],
        "comparator": time_range or "No filter",
    }
    assert result["adhoc_filters_b"] == [expected_filter]
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(result, "mixed_timeseries", 22)
    assert context is not None
    assert {
        "col": "order_date",
        "op": "TEMPORAL_RANGE",
        "val": time_range or "No filter",
    } in context["queries"][1]["filters"]
    assert result["time_range_b"] == time_range
    assert result["adhoc_filters"] == original["adhoc_filters"]


def test_mixed_null_primary_filters_preserve_saved_predicates() -> None:
    """Null primary filters retain the existing update omission semantics."""
    original = mixed_yoy_percentage_form_data()
    original["adhoc_filters"].append(
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "region",
            "operator": "==",
            "comparator": "East",
        }
    )
    config = mixed_yoy_percentage_config(filters=None)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result["adhoc_filters"] == original["adhoc_filters"]


@pytest.mark.parametrize("comparator", ["No filter", "Last year"])
def test_mixed_explicit_native_temporal_filter_wins(comparator: str) -> None:
    """A native Query B temporal replacement does not compete with the old range."""
    original = mixed_yoy_percentage_form_data()
    replacement = {**original["adhoc_filters_b"][0], "comparator": comparator}
    config = mixed_yoy_percentage_config(adhoc_filters_b=[replacement])
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result["adhoc_filters_b"] == [replacement]
    assert result["adhoc_filters"] == original["adhoc_filters"]


@pytest.mark.parametrize(
    "axis, native, alias",
    [
        ("x_axis", "x_axis_title", "xAxisTitle"),
        ("y_axis", "y_axis_title", "yAxisTitle"),
        ("y_axis_secondary", "yAxisTitleSecondary", "yAxisTitleSecondary"),
    ],
)
@pytest.mark.parametrize("title", ["Replacement", "", None])
@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_explicit_axis_title_replaces_aliases(
    axis: str, native: str, alias: str, title: str | None, reverse: bool
) -> None:
    """Explore hydrates native controls and ChartProps has no competing alias."""
    original = mixed_yoy_percentage_form_data()
    titles = {native: "Native title", alias: "Legacy title"}
    original.update(dict(reversed(list(titles.items()))) if reverse else titles)
    config = mixed_yoy_percentage_config(**{axis: {"title": title}})
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result.get(native) == title
    if alias != native:
        assert alias not in result
    assert result["yAxisIndex"] == 1
    assert result["yAxisIndexB"] == 0
    # The creation mapper uses the same native Explore controls.
    assert mapped.get(native) == title


@pytest.mark.parametrize("axis", ["x_axis", "y_axis", "y_axis_secondary"])
def test_mixed_format_only_retains_native_title(axis: str) -> None:
    """Changing a format must not set, clear or normalize an omitted title."""
    original = mixed_yoy_percentage_form_data()
    original.update(xAxisTitle="legacy x", yAxisTitle="legacy y")
    config = mixed_yoy_percentage_config(**{axis: {"format": ".2f"}})
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    for key in (
        "x_axis_title",
        "y_axis_title",
        "xAxisTitle",
        "yAxisTitle",
        "yAxisTitleSecondary",
    ):
        assert (key in result, result.get(key)) == (key in original, original.get(key))


@pytest.mark.parametrize("grain", ["P1M", "P1D", "P1Y", None])
@pytest.mark.parametrize("binding", ["absent", None, "order_date"])
@pytest.mark.parametrize("kind", ["mixed_timeseries", "xy"])
def test_grain_edit_keeps_saved_time_binding(
    grain: str | None, binding: str | None, kind: str
) -> None:
    """A grain edit cannot introduce an axis override that removes date bounds."""
    from superset.mcp_service.chart.schemas import XYChartConfig

    original = mixed_yoy_percentage_form_data()
    if binding != "absent":
        original["granularity_sqla"] = binding
    config = mixed_yoy_percentage_config(time_grain=grain)
    if kind == "xy":
        original["viz_type"] = "echarts_timeseries_line"
        config = XYChartConfig(
            x={"name": "order_date"},
            y=[{"name": "old_primary", "saved_metric": True}],
            time_grain=grain,
        )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert ("granularity_sqla" in result, result.get("granularity_sqla")) == (
        "granularity_sqla" in original,
        original.get("granularity_sqla"),
    )
    assert result["adhoc_filters"] == original["adhoc_filters"]
    assert result["time_compare"] == original["time_compare"]
    assert result.get("time_grain_sqla") == grain


@pytest.mark.parametrize(
    "column_name", ["order_date", "order date", "order-date", 'order"date']
)
@pytest.mark.parametrize("native_axis", [False, True])
@pytest.mark.parametrize("kind", ["mixed_timeseries", "xy"])
@pytest.mark.parametrize("grain", ["P1M", "P1D", "P1Y", None])
@pytest.mark.parametrize("same_column", [False, True])
def test_grain_edit_executes_built_time_comparisons(
    app_context: None,
    kind: str,
    grain: str | None,
    same_column: bool,
    native_axis: bool,
    column_name: str,
) -> None:
    """Exercise post-factory bounds, SQL, offset joins and percentage output."""
    import sqlite3
    from datetime import timedelta
    from types import SimpleNamespace

    import pandas as pd

    from superset.commands.chart.query_context_builder import build_query_context_config
    from superset.common.query_context_factory import QueryContextFactory
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.mcp_service.chart.schemas import XYChartConfig
    from superset.models.core import Database
    from superset.models.helpers import QueryResult
    from superset.superset_typing import QueryObjectDict

    original = mixed_yoy_percentage_form_data()
    original["x_axis"] = column_name
    if native_axis:
        original["x_axis"] = {
            "expressionType": "SQL",
            "sqlExpression": column_name,
            "columnType": "BASE_AXIS",
            "label": column_name,
            "timeGrain": "P1M",
        }

    if native_axis and column_name != "order_date":
        original["x_axis"]["isColumnReference"] = True

    for suffix in ("", "_b"):
        original[f"adhoc_filters{suffix}"][0]["subject"] = column_name
        original[f"adhoc_filters{suffix}"][0]["comparator"] = "2024-01-01 : 2025-01-01"
    kwargs = {"temporal_column": column_name} if same_column else {}
    config = mixed_yoy_percentage_config(
        x={"name": column_name}, time_grain=grain, **kwargs
    )
    if kind == "xy":
        original["viz_type"] = "echarts_timeseries_line"
        config = XYChartConfig(
            x={"name": column_name},
            y=[{"name": "old_primary", "saved_metric": True}],
            time_grain=grain,
            **kwargs,
        )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert "granularity_sqla" not in result
    dataset = SqlaTable(
        id=22,
        table_name="sales_data",
        main_dttm_col=column_name,
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name=column_name, type="TIMESTAMP", is_dttm=True),
            TableColumn(column_name="sales", type="FLOAT"),
        ],
        metrics=[
            SqlMetric(metric_name=name, expression="SUM(sales)")
            for name in (
                "old_primary",
                "old_secondary",
                "new_primary",
                "new_secondary",
                "ranking",
            )
        ],
    )
    payload = build_query_context_config(result, result["viz_type"], 22)
    assert payload is not None
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=dataset
    ):
        context = QueryContextFactory().create(**payload)
    assert len(context.queries) == (2 if kind == "mixed_timeseries" else 1)
    with sqlite3.connect(":memory:") as connection:
        quoted_column = '"' + column_name.replace('"', '""') + '"'
        connection.execute(
            f"CREATE TABLE sales_data ({quoted_column} TEXT, sales FLOAT)"
        )
        connection.executemany(
            "INSERT INTO sales_data VALUES (?, ?)",
            [
                (f"{year}-{month:02d}-01 00:00:00", 10 if year == 2023 else 20)
                for year in (2023, 2024)
                for month in range(1, 13)
            ],
        )

        def execute(request: QueryObjectDict) -> QueryResult:
            """Execute the actual generated SQL, not a compile-result stub."""
            sql = dataset.get_query_str(request)
            return QueryResult(
                df=pd.read_sql_query(sql, connection),
                query=sql,
                duration=timedelta(),
            )

        for query in context.queries:
            assert query.time_offsets == ["1 year ago"]
            assert any(
                f["col"] == column_name
                and f["op"] == "TEMPORAL_RANGE"
                and f["val"] == "2024-01-01 : 2025-01-01"
                for f in query.filter
            )
            executed = execute(query.to_dict())
            assert "2024-01-01" in executed.query
            assert "2025-01-01" in executed.query
            assert "WHERE" in executed.query
            frame = dataset.normalize_df(executed.df, query)
            assert not frame.empty
            with (
                patch(
                    "superset.common.utils.query_cache_manager.QueryCacheManager.get",
                    return_value=SimpleNamespace(is_loaded=False),
                ),
                patch.object(dataset, "query", side_effect=execute),
            ):
                compared = dataset.processing_time_offsets(frame, query)["df"]
            output = query.exec_post_processing(compared)
            assert not output.empty
            if kind == "mixed_timeseries" and query is context.queries[1]:
                assert output["1 year ago"].tolist() == [1.0] * len(output)
                assert any(
                    rule["operation"] == "compare" for rule in query.post_processing
                )


def test_same_temporal_column_is_a_native_binding_noop() -> None:
    """Restating a binding does not introduce provenance or replace filter metadata."""
    from superset.mcp_service.chart.chart_utils import MCP_DASHBOARD_TIME_FILTER_SUBJECT

    original = mixed_yoy_percentage_form_data()
    original["adhoc_filters"][0]["filterOptionName"] = "saved_filter"
    config = mixed_yoy_percentage_config(temporal_column="order_date", time_grain="P1M")
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    result = merge_form_data_for_update(original, mapped, config)
    assert result["adhoc_filters"] == original["adhoc_filters"]
    assert MCP_DASHBOARD_TIME_FILTER_SUBJECT not in result
    assert "granularity_sqla" not in result


@pytest.mark.parametrize("edit", ["filters", "column", "column_with_window", "clear"])
def test_xy_retains_windows_without_duplicate_rebinding(edit: str) -> None:
    """Filter-only edits retain dates; a destination's own window wins on rebind."""
    from superset.mcp_service.chart.schemas import XYChartConfig

    original = mixed_yoy_percentage_form_data()
    original["viz_type"] = "echarts_timeseries_line"
    previous = deepcopy(original["adhoc_filters"][0])
    destination = {
        **previous,
        "subject": "created_at",
        "comparator": "2020-01-01 : 2021-01-01",
    }
    if edit == "column_with_window":
        original["adhoc_filters"].append(destination)
    changes: dict[str, Any] = (
        {"filters": []}
        if edit == "filters"
        else {"temporal_column": None if edit == "clear" else "created_at"}
    )
    config = XYChartConfig(
        x={"name": "order_date"},
        y=[{"name": "old_primary", "saved_metric": True}],
        **changes,
    )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, 22)
    candidate = merge_form_data_for_update(original, mapped, config)
    temporal = [
        f for f in candidate["adhoc_filters"] if f.get("operator") == "TEMPORAL_RANGE"
    ]
    if edit == "filters":
        assert temporal == [previous]
    elif edit == "clear":
        assert temporal == []
    elif edit == "column_with_window":
        assert temporal == [destination]
    else:
        assert len(temporal) == 1
        assert temporal[0]["subject"] == "created_at"
        assert temporal[0]["comparator"] == previous["comparator"]


def test_axis_identity_does_not_treat_arbitrary_sql_as_physical() -> None:
    """A derived SQL axis is a changed selection even if its label is a column."""
    from superset.mcp_service.chart.chart_utils import _physical_axis_name

    assert _physical_axis_name({"column_name": "order_date"}) == "order_date"
    assert (
        _physical_axis_name(
            {
                "columnType": "BASE_AXIS",
                "sqlExpression": "DATE(order_date)",
                "label": "order_date",
            }
        )
        is None
    )
    assert (
        _physical_axis_name(
            {
                "expressionType": "SQL",
                "sqlExpression": "order_date",
                "label": "order_date",
            }
        )
        is None
    )


@pytest.mark.parametrize(
    "change",
    [
        {"isColumnReference": False},
        {"isColumnReference": "true"},
        {"columnType": "OTHER"},
        {"label": "other date"},
        {"sqlExpression": "DATE(order_date)"},
    ],
)
def test_special_axis_names_require_explicit_matching_physical_reference(
    change: dict[str, Any],
) -> None:
    """The physical-reference marker does not bypass the native shape checks."""
    from superset.mcp_service.chart.chart_utils import _physical_axis_name

    axis = {
        "expressionType": "SQL",
        "columnType": "BASE_AXIS",
        "sqlExpression": "order date",
        "label": "order date",
        "isColumnReference": True,
    }
    assert _physical_axis_name(axis) == "order date"
    assert _physical_axis_name({**axis, **change}) is None


@pytest.mark.parametrize("kind", ["mixed_timeseries", "xy"])
@pytest.mark.parametrize("change_axis", [False, True])
@pytest.mark.parametrize("clear_grain", [False, True])
def test_non_temporal_axis_change_does_not_restore_saved_grain(
    kind: str, change_axis: bool, clear_grain: bool
) -> None:
    """An omitted grain retains old bucketing only when the axis is unchanged."""
    from superset.mcp_service.chart.schemas import XYChartConfig

    original: dict[str, Any] = mixed_yoy_percentage_form_data()
    original["time_grain_sqla"] = "P1M"
    overrides: dict[str, Any] = {
        "x": {"name": "year" if change_axis else "order_date"},
    }
    if clear_grain:
        overrides["time_grain"] = None
    config: MixedTimeseriesChartConfig | XYChartConfig
    if kind == "xy":
        original["viz_type"] = "echarts_timeseries_line"
        config = XYChartConfig(
            y=[{"name": "old_primary", "saved_metric": True}], **overrides
        )
    else:
        config = mixed_yoy_percentage_config(**overrides)
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=not change_axis,
    ):
        mapped: dict[str, Any] = map_config_to_form_data(config, 22)
    if change_axis:
        assert mapped.get("time_grain_sqla") is None
    result: dict[str, Any] = merge_form_data_for_update(original, mapped, config)
    assert result.get("time_grain_sqla") == (
        None if change_axis or clear_grain else "P1M"
    )
