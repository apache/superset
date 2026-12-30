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
from typing import Any

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import text

from superset.common.form_data_query_context import (
    adhoc_filters_to_query_filters,
    build_query_context_from_form_data,
    build_query_objects_from_form_data,
    columns_from_form_data,
    FORM_DATA_QUERY_FIELD_ALIASES,
    orderby_from_form_data,
    query_fields_from_form_data,
    retain_mixed_timeseries_secondary_form_data,
)
from superset.exceptions import QueryObjectValidationError
from superset.utils.core import get_column_name, QueryObjectFilterClause

DATASOURCE = {"id": 7, "type": "table"}


@pytest.mark.parametrize(
    "viz", ["table", "echarts_timeseries_line", "mixed_timeseries"]
)
def test_saved_snowflake_iso_grain_slots_are_unchanged(viz: str) -> None:
    """Legacy requests retain the standard slots, without even an empty map."""
    form: dict[str, Any] = {
        "datasource": "42__semantic_view",
        "viz_type": viz,
        "metrics": ["SALES"],
        "groupby": ["ORDER_DATE"],
        "time_grain_sqla": "P1M",
        "semantic_selection_version": "snowflake-table-qualified-v1",
    }
    if viz != "table":
        form.update(x_axis="ORDER_DATE", groupby=["REGION"], metrics_b=["TAX"])
    queries: list[dict[str, Any]] = build_query_objects_from_form_data(form)
    assert len(queries) == (2 if viz == "mixed_timeseries" else 1)
    query: dict[str, Any]
    for query in queries:
        assert query["extras"] == {"time_grain_sqla": "P1M"}
        if viz != "table":
            assert query["columns"][0]["timeGrain"] == "P1M"


@pytest.mark.parametrize("saved", [None, "7__semantic_view"])
def test_table_export_ignores_semantic_overrides_for_resolved_sql_source(
    saved: str | None,
) -> None:
    """Dashboard masks can outlive their original target."""
    form: dict[str, Any] = {
        "viz_type": "table",
        "groupby": ["day"],
        "metrics": ["sales"],
        "extra_form_data": {"dimension_grains": {"day": "calendar:sunday"}},
    }
    if saved:
        form["datasource"] = saved
    context: dict[str, Any] = build_query_context_from_form_data(form, DATASOURCE)
    assert "dimension_grains" not in context["queries"][0].get("extras", {})
    form["datasource"] = "7__table"
    semantic: dict[str, Any] = build_query_context_from_form_data(
        form, {"id": 7, "type": "semantic_view"}
    )
    assert semantic["queries"][0]["extras"]["dimension_grains"] == {
        "day": "calendar:sunday"
    }
    assert form["datasource"] == "7__table"


def test_mixed_grains_share_one_axis_and_validate_the_union() -> None:
    """A B-only field is selected, but it must not leak into query A."""
    grains: dict[str, str | None] = {
        "day": "calendar:sunday",
        "shipped": "calendar:fiscal",
        "placed": None,
    }
    form: dict[str, Any] = {
        "datasource": "1__semantic_view",
        "viz_type": "mixed_timeseries",
        "metrics": ["revenue"],
        "metrics_b": ["cost"],
        "x_axis": "day",
        "groupby": ["placed"],
        "groupby_b": ["shipped"],
        "dimension_grains": grains,
    }
    queries: list[dict[str, Any]] = build_query_objects_from_form_data(form)
    assert [query["extras"]["dimension_grains"] for query in queries] == [
        {"day": "calendar:sunday", "placed": None},
        {"day": "calendar:sunday", "shipped": "calendar:fiscal"},
    ]
    with pytest.raises(QueryObjectValidationError):
        build_query_objects_from_form_data({**form, "groupby_b": []})
    with pytest.raises(QueryObjectValidationError):
        build_query_objects_from_form_data({**form, "dimension_grains_b": grains})
    with pytest.raises(QueryObjectValidationError):
        build_query_objects_from_form_data(
            {**form, "extra_form_data_b": {"dimension_grains": grains}}
        )
    with pytest.raises(QueryObjectValidationError, match="shared axis"):
        build_query_objects_from_form_data(
            {
                **form,
                "dimension_grains": {"shipped": "calendar:fiscal"},
                "time_grain_sqla": "P1D",
                "time_grain_sqla_b": "P1Y",
            }
        )
    sql: list[dict[str, Any]] = build_query_objects_from_form_data(
        {**form, "datasource": "1__table"}
    )
    assert all("dimension_grains" not in (q.get("extras") or {}) for q in sql)
    override: dict[str, Any] = {"dimension_grains": {"day": "calendar:fiscal"}}
    rebuilt: list[dict[str, Any]] = build_query_objects_from_form_data(
        {**form, "extra_form_data": override}
    )
    assert [q["extras"]["dimension_grains"] for q in rebuilt] == [
        {**q["extras"]["dimension_grains"], "day": "calendar:fiscal"} for q in queries
    ]
    form.pop("viz_type")
    explicit: list[dict[str, Any]] = build_query_objects_from_form_data(
        form, viz_type="mixed_timeseries"
    )
    assert [q["extras"]["dimension_grains"] for q in explicit] == [
        q["extras"]["dimension_grains"] for q in queries
    ]


@pytest.mark.parametrize("calculation", ["row_limit", "all_records"])
def test_table_projects_grains_only_on_grouped_queries(calculation: str) -> None:
    """Page, count and window totals share the grouping, not mutable extras."""
    grains: dict[str, str] = {"day": "calendar:sunday"}
    form: dict[str, Any] = {
        "datasource": "1__semantic_view",
        "viz_type": "table",
        "groupby": ["day"],
        "dimension_grains": grains,
        "metrics": ["sales"],
        "semantic_selection_version": "fixture-v1",
        "percent_metrics": ["sales"],
        "show_totals": True,
        "server_pagination": True,
        "row_limit": 20,
        "percent_metric_calculation": calculation,
    }
    queries: list[dict[str, Any]] = build_query_objects_from_form_data(form)
    assert len(queries) == 4
    assert all(
        q["extras"]["semantic_selection_version"] == "fixture-v1" for q in queries
    )
    assert queries[1]["is_rowcount"]
    assert queries[2].get("is_window_totals", False) == (calculation == "row_limit")
    query: dict[str, Any]
    for query in queries:
        if query["columns"]:
            assert query["extras"]["dimension_grains"] == grains
        else:
            assert "dimension_grains" not in query.get("extras", {})
    queries[0]["extras"]["dimension_grains"].clear()
    assert (
        queries[1]["extras"]["dimension_grains"] == grains == {"day": "calendar:sunday"}
    )
    with pytest.raises(QueryObjectValidationError):
        build_query_objects_from_form_data({**form, "groupby": ["other"]})


@pytest.mark.parametrize(
    "alias,target",
    FORM_DATA_QUERY_FIELD_ALIASES.items(),
)
def test_shared_query_field_aliases_match_frontend_extraction(
    alias: str, target: str
) -> None:
    """Every extractQueryFields.ts alias reaches its canonical query bucket."""
    value: object = '["region", true]' if target == "orderby" else "revenue"
    columns, metrics, orderby = query_fields_from_form_data({alias: value})
    target = "columns" if target == "groupby" else target
    expected = {
        "columns": ["revenue"],
        "metrics": ["revenue"],
        "orderby": [["region", True]],
    }
    assert {"columns": columns, "metrics": metrics, "orderby": orderby}[target] == (
        expected[target]
    )


def test_shared_query_field_extraction_honors_frontend_query_modes() -> None:
    aggregate = query_fields_from_form_data(
        {
            "query_mode": "aggregate",
            "all_columns": ["raw"],
            "groupby": ["region"],
            "metric_2": "revenue",
        }
    )
    raw = query_fields_from_form_data(
        {
            "query_mode": "raw",
            "all_columns": ["raw"],
            "groupby": ["region"],
            "metric_2": "revenue",
        }
    )
    assert aggregate == (["region"], ["revenue"], [])
    assert raw == (["raw"], [], [])


def test_adhoc_filters_converts_simple_and_drops_custom_sql() -> None:
    adhoc = [
        {
            "expressionType": "SIMPLE",
            "subject": "country",
            "operator": "==",
            "comparator": "US",
        },
        {"expressionType": "SQL", "sqlExpression": "1 = 1"},
    ]
    assert adhoc_filters_to_query_filters(adhoc) == [
        {"col": "country", "op": "==", "val": "US"}
    ]
    assert adhoc_filters_to_query_filters([]) == []


def test_columns_prefers_groupby_and_x_axis() -> None:
    form_data = {"groupby": ["region"], "x_axis": "ds"}
    assert columns_from_form_data(form_data) == ["ds", "region"]


def test_columns_raw_mode_uses_all_columns() -> None:
    form_data = {"query_mode": "raw", "all_columns": ["a", "b"]}
    assert columns_from_form_data(form_data) == ["a", "b"]


def test_columns_x_axis_as_adhoc_dict() -> None:
    # An x_axis stored as an adhoc column dict contributes its column_name,
    # prepended ahead of the groupby dimensions.
    form_data = {"groupby": ["region"], "x_axis": {"column_name": "ds"}}
    assert columns_from_form_data(form_data) == ["ds", "region"]


def test_columns_x_axis_dict_without_column_name_is_ignored() -> None:
    form_data = {
        "groupby": ["region"],
        "x_axis": {"label": "custom", "sqlExpression": "a+b"},
    }
    assert columns_from_form_data(form_data) == ["region"]


def test_columns_empty_columns_key_does_not_shadow_groupby() -> None:
    # A stale, explicitly-present-but-empty ``columns`` key must not drop the
    # group-by dimensions (which would silently change the aggregation).
    form_data = {"groupby": ["country"], "columns": []}
    assert columns_from_form_data(form_data) == ["country"]


def test_columns_scalar_groupby_is_coerced_to_list() -> None:
    # A single-select ``groupby`` control (e.g. heatmap_v2's Y axis, or a
    # heatmap chart migrated via ``MigrateHeatmapChart``) stores the dimension
    # as a bare string. It must be coerced to a one-element list rather than
    # crashing on ``str.copy()``.
    form_data = {"x_axis": "day", "groupby": "hour"}
    assert columns_from_form_data(form_data) == ["day", "hour"]


def test_columns_scalar_columns_is_coerced_to_list() -> None:
    # The raw-columns branch must likewise tolerate a scalar ``columns`` value.
    form_data = {"columns": "region"}
    assert columns_from_form_data(form_data) == ["region"]


def test_build_context_maps_groupby_metrics_and_filters() -> None:
    form_data = {
        "groupby": ["country"],
        "metrics": ["count"],
        "adhoc_filters": [
            {
                "expressionType": "SIMPLE",
                "subject": "year",
                "operator": ">",
                "comparator": 2000,
            },
        ],
        "time_range": "Last year",
        "row_limit": 500,
    }

    ctx = build_query_context_from_form_data(form_data, DATASOURCE)

    assert ctx["datasource"] == DATASOURCE
    assert ctx["form_data"] == form_data
    assert len(ctx["queries"]) == 1
    query = ctx["queries"][0]
    assert query["columns"] == ["country"]
    assert query["metrics"] == ["count"]
    assert query["filters"] == [{"col": "year", "op": ">", "val": 2000}]
    assert query["time_range"] == "Last year"
    assert query["row_limit"] == 500


def test_build_context_big_number_singular_metric_and_default_time_range() -> None:
    form_data = {"metric": "sum__sales"}

    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]

    assert query["metrics"] == ["sum__sales"]
    assert query["time_range"] == "No filter"
    # No row_limit in form data → not forced into the query.
    assert "row_limit" not in query


def test_build_context_keeps_temporal_range_filter_without_time_range() -> None:
    """With the range only in a TEMPORAL_RANGE filter, no time_range is sent.

    The frontend omits ``time_range`` here, and the server copies any
    ``time_range`` (``No filter`` included) over TEMPORAL_RANGE filters.
    """
    form_data = {
        "x_axis": "ds",
        "metrics": ["count"],
        "adhoc_filters": [
            {
                "expressionType": "SIMPLE",
                "clause": "WHERE",
                "subject": "ds",
                "operator": "TEMPORAL_RANGE",
                "comparator": "Last quarter",
            },
        ],
    }

    query = build_query_context_from_form_data(
        form_data, DATASOURCE, viz_type="echarts_timeseries_line"
    )["queries"][0]

    assert query["filters"] == [
        {"col": "ds", "op": "TEMPORAL_RANGE", "val": "Last quarter"}
    ]
    assert "time_range" not in query


def test_build_context_merges_legacy_and_adhoc_filters() -> None:
    # Legacy charts store simple filters directly under ``filters`` (already in
    # QueryObject shape); they are honored alongside adhoc_filters, and malformed
    # entries are dropped.
    form_data = {
        "groupby": ["country"],
        "adhoc_filters": [
            {
                "expressionType": "SIMPLE",
                "subject": "year",
                "operator": ">",
                "comparator": 2000,
            },
        ],
        "filters": [
            {"col": "region", "op": "==", "val": "EMEA"},
            {"not_a_filter": True},
        ],
    }

    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]

    assert query["filters"] == [
        {"col": "year", "op": ">", "val": 2000},
        {"col": "region", "op": "==", "val": "EMEA"},
    ]


def test_big_number_legacy_trendline_uses_timestamp_axis_without_columns() -> None:
    # Legacy Big Number form data carries granularity_sqla without an explicit
    # x_axis. The frontend uses the implicit __timestamp axis in that mode.
    form_data = {"metric": "count", "granularity_sqla": "order_date"}

    query = build_query_context_from_form_data(
        form_data, DATASOURCE, viz_type="big_number"
    )["queries"][0]

    assert query["columns"] == []
    assert query["metrics"] == ["count"]
    assert query["is_timeseries"] is True
    assert query["post_processing"][0]["options"]["index"] == ["__timestamp"]


def test_big_number_total_does_not_promote_granularity_sqla_column() -> None:
    # big_number_total is a single aggregate; promoting granularity_sqla to a
    # column would turn one total into one row per timestamp.
    form_data = {"metric": "count", "granularity_sqla": "order_date"}

    query = build_query_context_from_form_data(
        form_data, DATASOURCE, viz_type="big_number_total"
    )["queries"][0]

    assert query["columns"] == []


def test_timeseries_includes_tooltip_metrics_in_query_and_pivot() -> None:
    form_data = {
        "viz_type": "echarts_timeseries_line",
        "x_axis": "ds",
        "groupby": ["region"],
        "metrics": ["revenue"],
        "tooltip_metrics": ["orders"],
    }

    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]

    assert query["metrics"] == ["revenue", "orders"]
    pivot = next(
        operation
        for operation in query["post_processing"]
        if operation["operation"] == "pivot"
    )
    assert pivot["options"]["aggregates"] == {
        "revenue": {"operator": "mean"},
        "orders": {"operator": "mean"},
    }


def test_timeseries_time_comparison_keeps_shifted_tooltip_metrics() -> None:
    form_data = {
        "viz_type": "echarts_timeseries_line",
        "x_axis": "ds",
        "groupby": ["region"],
        "metrics": ["revenue"],
        "tooltip_metrics": ["orders"],
        "comparison_type": "values",
        "time_compare": ["1 year ago"],
    }

    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]

    pivot = next(
        operation
        for operation in query["post_processing"]
        if operation["operation"] == "pivot"
    )
    assert pivot["options"]["aggregates"] == {
        "revenue": {"operator": "mean"},
        "revenue__1 year ago": {"operator": "mean"},
        "orders": {"operator": "mean"},
        "orders__1 year ago": {"operator": "mean"},
    }


@pytest.mark.parametrize(
    ("overrides", "expected_columns"),
    [
        ({}, ["revenue"]),
        (
            {"comparison_type": "values", "time_compare": ["1 year ago"]},
            ["revenue", "revenue__1 year ago"],
        ),
        (
            {"comparison_type": "difference", "time_compare": ["1 year ago"]},
            ["difference__revenue__revenue__1 year ago"],
        ),
        # Nothing is hidden when the tooltip metric is also plotted.
        ({"tooltip_metrics": ["revenue"]}, None),
    ],
    ids=["no-comparison", "values", "difference", "already-plotted"],
)
def test_timeseries_row_contribution_leaves_out_tooltip_only_metrics(
    overrides: dict[str, Any], expected_columns: list[str] | None
) -> None:
    form_data = {
        "viz_type": "echarts_timeseries_line",
        "x_axis": "ds",
        "groupby": ["region"],
        "metrics": ["revenue"],
        "tooltip_metrics": ["orders"],
        "contributionMode": "row",
        **overrides,
    }

    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]

    contribution = next(
        operation
        for operation in query["post_processing"]
        if operation["operation"] == "contribution"
    )
    assert contribution["options"].get("columns") == expected_columns


@pytest.mark.parametrize(
    ("metrics", "tooltip_metrics"),
    [(["revenue"], ["1 year ago"]), (["1 year ago"], [])],
    ids=["tooltip-metric", "plotted-metric"],
)
@pytest.mark.parametrize(
    "comparison_type", ["values", "difference", "percentage", "ratio"]
)
def test_timeseries_skips_rename_to_an_existing_metric_label(
    comparison_type: str, metrics: list[str], tooltip_metrics: list[str]
) -> None:
    """A metric labeled like a time offset doesn't cause a duplicate rename."""
    form_data = {
        "viz_type": "echarts_timeseries_line",
        "x_axis": "ds",
        "metrics": metrics,
        "tooltip_metrics": tooltip_metrics,
        "comparison_type": comparison_type,
        "time_compare": ["1 year ago"],
    }

    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]

    operations = [operation["operation"] for operation in query["post_processing"]]
    assert "pivot" in operations
    assert "rename" not in operations


@pytest.mark.parametrize(
    ("saved_viz_type", "viz_type"),
    [
        ({"viz_type": "mixed_timeseries"}, None),
        ({}, "mixed_timeseries"),
    ],
    ids=["in-form-data", "passed-separately"],
)
def test_mixed_timeseries_ignores_tooltip_metrics(
    saved_viz_type: dict[str, str], viz_type: str | None
) -> None:
    """Neither mixed query uses a leftover tooltip setting, as in the frontend."""
    form_data = {
        **saved_viz_type,
        "x_axis": "ds",
        "metrics": ["revenue"],
        "metrics_b": ["cost"],
        "tooltip_metrics": ["orders"],
    }

    queries = build_query_context_from_form_data(form_data, DATASOURCE, viz_type)[
        "queries"
    ]

    assert [query["metrics"] for query in queries] == [["revenue"], ["cost"]]
    assert [
        list(query["post_processing"][0]["options"]["aggregates"]) for query in queries
    ] == [["revenue"], ["cost"]]


def test_build_context_sets_granularity_for_time_filtering() -> None:
    # Without a `granularity`, the `time_range` is inert downstream, so a legacy
    # chart with granularity_sqla + time_range would export its full history.
    form_data = {
        "metrics": ["count"],
        "granularity_sqla": "ds",
        "time_range": "Last quarter",
    }

    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]

    assert query["granularity"] == "ds"
    assert query["time_range"] == "Last quarter"


def test_build_context_prefers_explicit_granularity_over_sqla() -> None:
    form_data = {
        "metrics": ["count"],
        "granularity": "event_time",
        "granularity_sqla": "ds",
        "time_range": "Last week",
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["granularity"] == "event_time"


def test_build_context_sets_granularity_without_active_time_range() -> None:
    # `granularity` also drives time-grain bucketing of a selected column, not just
    # the time filter, so it is set whenever form data carries one — matching
    # extractExtras.ts, which sets it unconditionally.
    form_data = {"metrics": ["count"], "granularity_sqla": "ds"}
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["granularity"] == "ds"


def test_orderby_defaults_to_first_metric_descending() -> None:
    # With a row_limit, ordering must be deterministic so the export returns the
    # chart's top-N, not an arbitrary N.
    form_data = {"metrics": ["count"], "groupby": ["c"], "row_limit": 10}
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["orderby"] == [["count", False]]


def test_orderby_uses_timeseries_limit_metric_and_order_desc() -> None:
    form_data = {
        "metrics": ["count"],
        "groupby": ["c"],
        "timeseries_limit_metric": "revenue",
        "order_desc": False,
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["orderby"] == [["revenue", True]]


def test_orderby_uses_series_limit_metric_and_order_desc() -> None:
    # series_limit_metric is the current field name; timeseries_limit_metric is
    # the deprecated alias kept above for back-compat with old saved charts.
    form_data = {
        "metrics": ["count"],
        "groupby": ["c"],
        "series_limit_metric": "revenue",
        "order_desc": False,
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["orderby"] == [["revenue", True]]


def test_orderby_prefers_series_limit_metric_over_deprecated_alias() -> None:
    form_data = {
        "metrics": ["count"],
        "groupby": ["c"],
        "series_limit_metric": "revenue",
        "timeseries_limit_metric": "profit",
        "order_desc": False,
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["orderby"] == [["revenue", True]]


def test_orderby_pie_sort_by_metric() -> None:
    form_data = {"metric": "count", "groupby": ["c"], "sort_by_metric": True}
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="pie")[
        "queries"
    ][0]
    assert query["orderby"] == [["count", False]]


def test_orderby_raw_mode_parses_order_by_cols() -> None:
    form_data = {
        "query_mode": "raw",
        "all_columns": ["a"],
        # A malformed entry is skipped rather than raising.
        "order_by_cols": ['["a", true]', "not json", ["b", False]],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["orderby"] == [["a", True], ["b", False]]


def test_column_extraction_ignores_stale_malformed_ordering() -> None:
    form_data = {
        "groupby": ["region"],
        "order_by_cols": ["not json"],
    }

    assert columns_from_form_data(form_data) == ["region"]
    assert query_fields_from_form_data(form_data) == (["region"], [], [])


def test_aggregate_mode_ignores_stale_order_by_cols() -> None:
    # order_by_cols is a raw-mode-only control (resetOnHide: false), so it isn't
    # reset when switching to aggregate mode. The rebuild must ignore a stale value
    # and order by the metric like the chart does, or a row_limit would return a
    # different top-N than the chart shows.
    form_data = {
        "metrics": ["count"],
        "groupby": ["c"],
        "order_by_cols": ['["a", true]'],
        "row_limit": 10,
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert query["orderby"] == [["count", False]]


def test_sql_filters_and_legacy_where_go_into_extras() -> None:
    form_data = {
        "groupby": ["c"],
        "where": "region = 'EMEA'",
        "adhoc_filters": [
            {"expressionType": "SQL", "clause": "WHERE", "sqlExpression": "sales > 0"},
            {
                "expressionType": "SQL",
                "clause": "HAVING",
                "sqlExpression": "SUM(x) > 5",
            },
        ],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["extras"]["where"] == "(region = 'EMEA') AND (sales > 0)"
    assert query["extras"]["having"] == "(SUM(x) > 5)"


def test_table_carries_time_grain() -> None:
    # ``time_grain_sqla`` is passed through in ``extras`` so a temporal dimension
    # is bucketed as the chart does. (Charts with percent_metrics are skipped
    # upstream in the export, not rebuilt — see the export task tests.)
    form_data = {
        "groupby": ["c"],
        "metrics": ["count"],
        "time_grain_sqla": "P1M",
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert query["metrics"] == ["count"]
    assert query["extras"]["time_grain_sqla"] == "P1M"


def test_table_groupby_time_column_without_time_range_is_bucketed() -> None:
    # Verified against a live export (dashboard Excel export, PR #42284): a table
    # chart grouped by its own time column, with a time grain but no active
    # time_range ("all-time totals by month" — a very ordinary configuration),
    # must still bucket that column by its time grain. Confirmed live: the same
    # chart with an explicit time_range instead of "No filter" correctly returns
    # one row per year; with "No filter" it instead returns one row per *raw*
    # timestamp (e.g. one per individual order date) — i.e. completely
    # unaggregated data, not merely "the full history" the granularity comment
    # in build_query_context_from_form_data anticipates. Gating ``granularity``
    # on ``time_range != "No filter"`` conflates "should we apply a WHERE time
    # filter" (legitimately time_range-dependent) with "should this selected
    # column be truncated to its time grain" (not time_range-dependent at all —
    # the real frontend's extractExtras.ts sets `granularity` unconditionally
    # whenever granularity_sqla/granularity is present).
    form_data = {
        "groupby": ["order_date"],
        "metrics": ["count"],
        "granularity_sqla": "order_date",
        "time_grain_sqla": "P1Y",
        "time_range": "No filter",
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert query["columns"] == ["order_date"]
    assert query["extras"]["time_grain_sqla"] == "P1Y"
    assert query["granularity"] == "order_date"


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
def test_table_grains_every_temporal_groupby_and_keeps_first_axis_first(
    viz_type: str,
) -> None:
    form_data = {
        "groupby": ["category", "EndDate", "StartDate"],
        "metrics": ["count"],
        "time_grain_sqla": "P1M",
        "temporal_columns_lookup": {"EndDate": True, "StartDate": True},
    }

    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type)[
        "queries"
    ][0]

    assert query["columns"] == [
        {
            "timeGrain": "P1M",
            "columnType": "BASE_AXIS",
            "sqlExpression": "EndDate",
            "label": "EndDate",
            "expressionType": "SQL",
            "isColumnReference": True,
        },
        "category",
        {
            "timeGrain": "P1M",
            "columnType": "BASE_AXIS",
            "sqlExpression": "StartDate",
            "label": "StartDate",
            "expressionType": "SQL",
            "isColumnReference": True,
        },
    ]


def test_table_temporal_dimensions_use_dashboard_grain_override() -> None:
    form_data = {
        "groupby": ["StartDate", "EndDate"],
        "metrics": ["count"],
        "time_grain_sqla": "P1D",
        "extra_form_data": {"time_grain_sqla": "P1M"},
        "temporal_columns_lookup": {"StartDate": True, "EndDate": True},
    }

    query = build_query_context_from_form_data(form_data, DATASOURCE, "table")[
        "queries"
    ][0]

    assert [column["timeGrain"] for column in query["columns"]] == ["P1M", "P1M"]


def test_simple_having_filter_rejected_by_default_but_not_where_only() -> None:
    # Default conversion must not silently turn HAVING into WHERE.
    # where_only=True: SIMPLE HAVING is dropped (matching the chart), which the
    # export uses so it doesn't filter on a clause the chart ignores.
    adhoc = [
        {
            "expressionType": "SIMPLE",
            "clause": "HAVING",
            "subject": "count",
            "operator": ">",
            "comparator": 5,
        }
    ]
    with pytest.raises(ValueError, match="SIMPLE HAVING filters are unsupported"):
        adhoc_filters_to_query_filters(adhoc)
    assert adhoc_filters_to_query_filters(adhoc, where_only=True) == []


def test_build_context_ignores_simple_having_filter() -> None:
    # The export must not apply a SIMPLE HAVING filter the chart itself ignores.
    form_data = {
        "groupby": ["c"],
        "metrics": ["count"],
        "adhoc_filters": [
            {
                "expressionType": "SIMPLE",
                "clause": "HAVING",
                "subject": "count",
                "operator": ">",
                "comparator": 5,
            },
            {
                "expressionType": "SIMPLE",
                "subject": "region",
                "operator": "==",
                "comparator": "EMEA",
            },
        ],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["filters"] == [{"col": "region", "op": "==", "val": "EMEA"}]


def test_big_number_trendline_sets_granularity_without_time_range() -> None:
    # Legacy Big Number relies on is_timeseries + __timestamp rather than
    # materializing granularity_sqla as an explicit query column.
    form_data = {
        "metric": "count",
        "granularity_sqla": "ds",
        "time_grain_sqla": "P1M",
    }
    query = build_query_context_from_form_data(
        form_data, DATASOURCE, viz_type="big_number"
    )["queries"][0]
    assert query["columns"] == []
    assert query["is_timeseries"] is True
    assert query["granularity"] == "ds"
    assert query["extras"]["time_grain_sqla"] == "P1M"
    assert query["post_processing"][0]["options"]["index"] == ["__timestamp"]


def test_time_range_falls_back_to_since_until() -> None:
    # Older charts store the range as separate since/until rather than time_range.
    form_data = {"metrics": ["count"], "since": "2020-01-01", "until": "2020-12-31"}
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["time_range"] == "2020-01-01 : 2020-12-31"


def test_table_inherit_offset_requires_an_inherited_value() -> None:
    base = {
        "metrics": ["count"],
        "groupby": ["region"],
        "time_compare": ["inherit"],
        "comparison_type": "values",
    }
    without_value = build_query_context_from_form_data(
        base, DATASOURCE, viz_type="table"
    )["queries"][0]
    with_value = build_query_context_from_form_data(
        {**base, "extra_form_data": {"time_compare": "1 year ago"}},
        DATASOURCE,
        viz_type="table",
    )["queries"][0]

    assert without_value["time_offsets"] == []
    assert with_value["time_offsets"] == ["1 year ago"]


@pytest.mark.parametrize("clause", [None, "where", "Where"])
def test_legacy_simple_filter_where_clause_is_normalized(clause: str | None) -> None:
    filters = adhoc_filters_to_query_filters(
        [
            {
                "expressionType": "SIMPLE",
                "clause": clause,
                "subject": "region",
                "operator": "==",
                "comparator": "EMEA",
            }
        ],
        where_only=True,
    )

    assert filters == [{"col": "region", "op": "==", "val": "EMEA"}]


def test_raw_mode_ignores_stale_metrics_and_groupby() -> None:
    # Raw-mode form data can carry stale metrics/groupby (the controls aren't
    # reset when hidden); the rebuild must ignore them like the chart does, or it
    # would aggregate/group and re-order by a stale metric.
    form_data = {
        "query_mode": "raw",
        "all_columns": ["name", "sales"],
        "metrics": ["count"],
        "groupby": ["genre"],
        "timeseries_limit_metric": "count",
        "row_limit": 10,
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert query["columns"] == ["name", "sales"]
    # No metrics key at all: an empty list would still GROUP BY the columns.
    assert "metrics" not in query
    # No order_by_cols and no metrics → no metric-based ordering.
    assert query["orderby"] == []


def test_raw_mode_inferred_from_all_columns_without_query_mode() -> None:
    # No explicit query_mode, but all_columns present → raw (mirrors getQueryMode).
    form_data = {"all_columns": ["a", "b"], "groupby": ["c"], "metrics": ["m"]}
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert query["columns"] == ["a", "b"]
    assert "metrics" not in query


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
def test_orderby_table_sort_metric_defaults_descending(viz_type: str) -> None:
    # The control panels default ``order_desc`` to True and the frontend fills a
    # missing value from that default before building the query, so a chart
    # with no saved direction sorts descending: a row limit keeps its top-N.
    form_data = {
        "metrics": ["count"],
        "groupby": ["c"],
        "timeseries_limit_metric": "revenue",
    }
    query = build_query_context_from_form_data(
        form_data, DATASOURCE, viz_type=viz_type
    )["queries"][0]
    assert query["orderby"] == [["revenue", False]]


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table", "para", None])
def test_orderby_sort_metric_default_direction_is_the_same_for_every_viz_type(
    viz_type: str | None,
) -> None:
    form_data = {"timeseries_limit_metric": "revenue"}
    assert orderby_from_form_data(form_data, ["count"], viz_type) == [
        ["revenue", False]
    ]


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table", "para", None])
@pytest.mark.parametrize("saved", [None, False, 0, ""])
def test_orderby_sort_metric_saved_falsy_direction_ascending(
    viz_type: str | None, saved: Any
) -> None:
    # Only a missing key takes the default. The frontend fills ``undefined``
    # alone, so a saved null, 0 or empty string stays falsy and sorts ascending.
    form_data = {"timeseries_limit_metric": "revenue", "order_desc": saved}
    assert orderby_from_form_data(form_data, ["count"], viz_type) == [["revenue", True]]


# Charts whose adapters build the sort-metric ordering from ``order_desc``
# themselves, with the form data each needs and the metric it orders by.
_ORDER_DESC_ADAPTER_CASES = [
    pytest.param(
        "pivot_table_v2",
        {"groupbyRows": ["a"], "groupbyColumns": [], "metrics": ["count"]},
        "count",
        id="pivot_table_v2",
    ),
    pytest.param(
        "handlebars",
        {"query_mode": "aggregate", "groupby": ["a"], "metrics": ["count"]},
        "count",
        id="handlebars",
    ),
    pytest.param(
        "echarts_timeseries_line",
        {"x_axis": "ds", "groupby": ["a"], "metrics": ["count"]},
        "count",
        id="echarts_timeseries_line",
    ),
    pytest.param(
        "bubble_v2",
        {"entity": "a", "series": "b", "orderby": ["count"]},
        "count",
        id="bubble_v2",
    ),
]


@pytest.mark.parametrize(("viz_type", "form_data", "metric"), _ORDER_DESC_ADAPTER_CASES)
@pytest.mark.parametrize("saved", [None, False, 0, ""])
def test_adapter_sort_metric_saved_falsy_direction_ascending(
    viz_type: str, form_data: dict[str, Any], metric: str, saved: Any
) -> None:
    # The frontend ``buildQuery`` of each of these charts orders by
    # ``!order_desc``, so a saved null sorts ascending there, like a saved False.
    [query] = build_query_objects_from_form_data(
        {**form_data, "order_desc": saved}, viz_type=viz_type
    )
    assert query["orderby"] == [[metric, True]]
    # ``QueryObject`` reads a missing ``order_desc`` as True, so the falsy value
    # has to reach it too: the series-limit ranking uses it.
    assert "order_desc" in query
    assert not query["order_desc"]


@pytest.mark.parametrize("order_desc", [None, False, True])
def test_mixed_timeseries_secondary_form_data_keeps_its_own_direction(
    order_desc: bool | None,
) -> None:
    # The MCP Mixed Chart plugin builds query B's form data with this helper.
    secondary = retain_mixed_timeseries_secondary_form_data(
        {"order_desc": order_desc, "metrics_b": ["sum"]}
    )
    assert "order_desc" not in secondary
    assert (
        retain_mixed_timeseries_secondary_form_data(
            {"order_desc": True, "order_desc_b": order_desc}
        )["order_desc"]
        is order_desc
    )


@pytest.mark.parametrize("saved", [None, False])
def test_timeseries_series_limit_saved_falsy_direction_ranks_ascending(
    saved: bool | None,
) -> None:
    # With a series limit, the ranking subquery reads ``order_desc`` itself,
    # so it must agree with the ascending ``orderby``.
    [query] = build_query_objects_from_form_data(
        {
            "x_axis": "ds",
            "groupby": ["a"],
            "metrics": ["count"],
            "limit": 1,
            "order_desc": saved,
        },
        viz_type="echarts_timeseries_line",
    )
    assert query["orderby"] == [["count", True]]
    assert query["order_desc"] is False


@pytest.mark.parametrize(("viz_type", "form_data", "metric"), _ORDER_DESC_ADAPTER_CASES)
@pytest.mark.parametrize("saved", ["missing", True])
def test_adapter_sort_metric_missing_or_true_direction_descending(
    viz_type: str, form_data: dict[str, Any], metric: str, saved: Any
) -> None:
    # A missing key takes the control panels' default, descending.
    if saved != "missing":
        form_data = {**form_data, "order_desc": saved}
    [query] = build_query_objects_from_form_data(form_data, viz_type=viz_type)
    assert query["orderby"] == [[metric, False]]


@pytest.mark.parametrize(("viz_type", "form_data", "metric"), _ORDER_DESC_ADAPTER_CASES)
@pytest.mark.parametrize("explicit", [True, False])
def test_adapter_sort_metric_explicit_order_desc_wins_over_saved_null(
    viz_type: str, form_data: dict[str, Any], metric: str, explicit: bool
) -> None:
    # A caller's ``order_desc`` argument overrides whatever the form data holds.
    [query] = build_query_objects_from_form_data(
        {**form_data, "order_desc": None}, viz_type=viz_type, order_desc=explicit
    )
    assert query["orderby"] == [[metric, not explicit]]


_MISSING = object()


@pytest.mark.parametrize(
    ("order_desc", "order_desc_b", "expected"),
    [
        (None, None, (True, True)),
        (None, True, (True, False)),
        (True, None, (False, True)),
        # An unsaved ``order_desc_b`` takes its own control's default,
        # descending, rather than query A's direction.
        (None, _MISSING, (True, False)),
        (False, _MISSING, (True, False)),
        (_MISSING, None, (False, True)),
    ],
)
def test_mixed_timeseries_saved_null_direction_ascending_per_query(
    order_desc: Any, order_desc_b: Any, expected: tuple[bool, bool]
) -> None:
    # Each Mixed Chart query orders by its own ``!order_desc``/``!order_desc_b``.
    form_data: dict[str, Any] = {
        "viz_type": "mixed_timeseries",
        "x_axis": "ds",
        "groupby": ["a"],
        "metrics": ["count"],
        "groupby_b": ["b"],
        "metrics_b": ["sum"],
    }
    if order_desc is not _MISSING:
        form_data["order_desc"] = order_desc
    if order_desc_b is not _MISSING:
        form_data["order_desc_b"] = order_desc_b
    queries = build_query_objects_from_form_data(form_data)
    assert [query["orderby"] for query in queries] == [
        [["count", expected[0]]],
        [["sum", expected[1]]],
    ]


@pytest.mark.parametrize(("viz_type", "form_data", "metric"), _ORDER_DESC_ADAPTER_CASES)
def test_adapter_saved_null_direction_through_query_context(
    viz_type: str, form_data: dict[str, Any], metric: str
) -> None:
    query = build_query_context_from_form_data(
        {**form_data, "order_desc": None}, DATASOURCE, viz_type=viz_type
    )["queries"][0]
    assert query["orderby"] == [[metric, True]]


def test_orderby_unwraps_list_valued_sort_metric() -> None:
    # The drag-and-drop "sort by" control persists timeseries_limit_metric as a
    # list; the frontend unwraps it with ensureIsArray(...)[0]. Read raw, the
    # nested list produces an orderby the query runner rejects, so the chart
    # lands in the general error bucket instead of exporting.
    form_data = {
        "metrics": ["count"],
        "groupby": ["c"],
        "timeseries_limit_metric": ["revenue"],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert query["orderby"] == [["revenue", False]]


def test_orderby_empty_list_sort_metric_falls_back_to_first_metric() -> None:
    # An emptied sort-by control leaves `[]` behind; treat it as unset.
    form_data = {"metrics": ["count"], "groupby": ["c"], "timeseries_limit_metric": []}
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert query["orderby"] == [["count", False]]


def test_orderby_adhoc_sort_metric_is_not_unwrapped() -> None:
    # An adhoc metric is a dict, not a list: it must pass through whole rather
    # than being reduced to one of its keys.
    adhoc_metric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "sales"},
        "aggregate": "SUM",
        "label": "SUM(sales)",
    }
    form_data = {
        "metrics": ["count"],
        "groupby": ["c"],
        "timeseries_limit_metric": adhoc_metric,
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert query["orderby"] == [[adhoc_metric, False]]


def test_raw_mode_order_by_cols_drops_non_pair_entries() -> None:
    # order_by_cols entries that parse but aren't [col, asc] pairs (a stray null,
    # a bare column, an over-long tuple) would append junk to orderby and fail the
    # query; only well-formed pairs survive.
    form_data = {
        "query_mode": "raw",
        "all_columns": ["a"],
        "order_by_cols": ["null", '["a"]', '["b", true, 1]', '["c", false]', 5],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["orderby"] == [["c", False]]


def test_freeform_where_clause_with_sql_comment_is_newline_terminated() -> None:
    # A free-form SQL filter ending in a `--` comment would otherwise comment out
    # the closing paren and every predicate joined after it, so the export fails
    # on a chart that renders fine. Mirrors sanitizeClause in processFilters.ts.
    form_data = {
        "groupby": ["c"],
        "adhoc_filters": [
            {
                "expressionType": "SQL",
                "clause": "WHERE",
                "sqlExpression": "sales > 0 -- note",
            },
            {"expressionType": "SQL", "clause": "WHERE", "sqlExpression": "qty > 1"},
        ],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["extras"]["where"] == "(sales > 0 -- note\n) AND (qty > 1)"


def test_freeform_having_clause_with_sql_comment_is_newline_terminated() -> None:
    form_data = {
        "groupby": ["c"],
        "adhoc_filters": [
            {
                "expressionType": "SQL",
                "clause": "HAVING",
                "sqlExpression": "SUM(x) > 5 -- note",
            },
        ],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE)["queries"][0]
    assert query["extras"]["having"] == "(SUM(x) > 5 -- note\n)"


def test_pie_carries_contribution_post_processing() -> None:
    # Pie's buildQuery attaches the contribution operator unconditionally and its
    # transformProps reads the renamed column, so a rebuilt pie sheet must carry
    # the same percentage column a saved-context pie sheet has.
    form_data = {"metric": "count", "groupby": ["c"]}
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="pie")[
        "queries"
    ][0]
    assert query["post_processing"] == [
        {
            "operation": "contribution",
            "options": {
                "columns": ["count"],
                "rename_columns": ["count__contribution"],
            },
        }
    ]


def test_pie_contribution_uses_adhoc_metric_label() -> None:
    # getMetricLabel resolves an adhoc metric to its label; the renamed column
    # must match what the chart produces for the same metric.
    form_data = {
        "metric": {
            "expressionType": "SIMPLE",
            "column": {"column_name": "sales"},
            "aggregate": "SUM",
            "label": "Total sales",
        },
        "groupby": ["c"],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="pie")[
        "queries"
    ][0]
    assert query["post_processing"][0]["options"] == {
        "columns": ["Total sales"],
        "rename_columns": ["Total sales__contribution"],
    }


def test_non_pie_carries_no_post_processing() -> None:
    form_data = {"metrics": ["count"], "groupby": ["c"]}
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type="table")[
        "queries"
    ][0]
    assert "post_processing" not in query


def test_mixed_secondary_sort_direction_ignores_primary_override() -> None:
    """Query B owns its top-N direction even when the caller overrides A."""
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )

    queries = build_query_objects_from_form_data(
        {
            "viz_type": "mixed_timeseries",
            "x_axis": "ds",
            "metrics": ["revenue"],
            "metrics_b": ["cost"],
            "groupby_b": ["region"],
            "order_desc": True,
            "order_desc_b": False,
            "series_limit_b": 1,
        },
        order_desc=True,
    )
    assert queries[0]["order_desc"] is True
    assert queries[1]["order_desc"] is False
    assert queries[1]["series_limit"] == 1


def test_big_number_native_axis_pivot_references_selected_column() -> None:
    """Native axes must use the same label in SELECT and post-processing."""
    context = build_query_context_from_form_data(
        {
            "viz_type": "big_number",
            "x_axis": {"column_name": "ds"},
            "granularity_sqla": "ds",
            "metric": "revenue",
        },
        DATASOURCE,
    )
    query = context["queries"][0]
    assert query["columns"][0]["sqlExpression"] == "ds"
    assert query["columns"][0]["isColumnReference"] is True
    assert query["granularity"] == "ds"
    pivot = next(p for p in query["post_processing"] if p["operation"] == "pivot")
    assert pivot["options"]["index"] == ["ds"]


def test_candlestick_fallback_selects_all_ohlc_metrics() -> None:
    """Saved Candlestick controls participate in the shared metric extractor."""
    context = build_query_context_from_form_data(
        {
            "viz_type": "candlestick",
            "open": "opening",
            "close": "closing",
            "high": "highest",
            "low": "lowest",
        },
        DATASOURCE,
    )
    assert context["queries"][0]["metrics"] == [
        "opening",
        "closing",
        "highest",
        "lowest",
    ]


def test_unused_query_builders_are_removed() -> None:
    """Only the shared query adapter remains available for future fixes."""
    import superset.common.form_data_query_context as common
    import superset.mcp_service.chart.chart_helpers as helpers

    assert not hasattr(common, "_columns_and_metrics")
    for name in (
        "with_x_axis_column",
        "build_mixed_timeseries_secondary",
        "_DECK_TIMESERIES_VIZ_TYPES",
    ):
        assert not hasattr(helpers, name)


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize(
    "page_size,row_limit,expected",
    [
        (0, 2, 2),
        (None, 2, 2),
        (1, 2, 1),
        (10, 2, 2),
        (10, 0, 10),
        (0, 0, 0),
    ],
    ids=[
        "zero-page",
        "missing-page",
        "smaller-page",
        "larger-page",
        "page-only",
        "defaults",
    ],
)
def test_table_pagination_respects_explicit_limit_without_positive_page_size(
    viz_type: str,
    page_size: int | None,
    row_limit: int,
    expected: int,
) -> None:
    """An unset pagination size cannot erase a caller's compile or preview cap."""
    query = build_query_context_from_form_data(
        {
            "viz_type": viz_type,
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "server_pagination": True,
            "server_page_length": page_size,
            "row_limit": row_limit,
        },
        DATASOURCE,
    )["queries"][0]
    assert query["row_limit"] == expected
    assert query["row_offset"] == 0


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize("page_size,expected", [(0, 2), (10, 2), (1, 1)])
def test_table_pagination_keeps_query_builder_caller_cap(
    viz_type: str, page_size: int, expected: int
) -> None:
    """The explicit compile cap takes precedence over the saved chart row limit."""
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )

    query = build_query_objects_from_form_data(
        {
            "viz_type": viz_type,
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "server_pagination": True,
            "server_page_length": page_size,
            "row_limit": 1000,
        },
        row_limit=2,
    )[0]
    assert query["row_limit"] == expected


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize(
    "result_format,expected_queries",
    [("json", 3), ("csv", 2), ("xlsx", 2)],
)
def test_table_file_export_skips_summary_but_keeps_percent_denominator(
    viz_type: str, result_format: str, expected_queries: int
) -> None:
    """A CSV or Excel export drops the summary query but keeps the all-records
    query, which is the denominator of the percent metrics."""
    queries = build_query_context_from_form_data(
        {
            "viz_type": viz_type,
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "percent_metrics": ["revenue"],
            "percent_metric_calculation": "all_records",
            "show_totals": True,
            "result_format": result_format,
        },
        DATASOURCE,
    )["queries"]
    assert len(queries) == expected_queries


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
@pytest.mark.parametrize("result_format", ["csv", "xlsx"])
def test_table_file_export_skips_the_summary_query(
    viz_type: str, result_format: str
) -> None:
    """Show summary alone adds a totals query for json, but not for a file."""
    form_data = {
        "viz_type": viz_type,
        "query_mode": "aggregate",
        "groupby": ["region"],
        "metrics": ["revenue"],
        "show_totals": True,
    }

    display = build_query_context_from_form_data(
        {**form_data, "result_format": "json"}, DATASOURCE
    )["queries"]
    export = build_query_context_from_form_data(
        {**form_data, "result_format": result_format}, DATASOURCE
    )["queries"]

    assert len(display) == 2
    assert len(export) == 1


@pytest.mark.parametrize(
    "axis",
    [
        {"column_name": "ds"},
        {"expressionType": "SQL", "sqlExpression": "ds", "label": "ds"},
    ],
)
def test_big_number_saved_axis_keeps_monthly_range_binding(
    axis: dict[str, str],
) -> None:
    """Native saved axes retain the same temporal contract as physical strings."""
    form_data = {
        "viz_type": "big_number",
        "granularity_sqla": "ds",
        "time_grain_sqla": "P1M",
        "time_range": "2026-01-01 : 2026-02-01",
        "metric": "revenue",
    }
    query = build_query_context_from_form_data(
        {**form_data, "x_axis": axis}, DATASOURCE
    )["queries"][0]
    assert query["granularity"] == "ds"
    assert query["extras"]["time_grain_sqla"] == "P1M"
    assert query["time_range"] == form_data["time_range"]
    assert query["columns"][0]["sqlExpression"] == "ds"
    assert query["columns"][0]["timeGrain"] == "P1M"
    pivot = next(p for p in query["post_processing"] if p["operation"] == "pivot")
    assert pivot["options"]["index"] == ["ds"]


@pytest.mark.parametrize("viz_type", ["pivot_table_v2", "ag-grid-pivot-table"])
def test_temporal_lookup_non_mapping_on_pivot_siblings(viz_type: str) -> None:
    """Sibling pivot adapters ignore malformed temporal metadata like Sunburst."""
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )

    [query] = build_query_objects_from_form_data(
        {
            "viz_type": viz_type,
            "groupbyRows": ["ts"],
            "groupbyColumns": [],
            "groupby": ["ts"],
            "metrics": ["count"],
            "time_grain_sqla": "P1M",
            "temporal_columns_lookup": ["ts"],
        }
    )
    assert query["columns"] == ["ts"]


def test_pivot_series_limit_names_row_dimensions_as_series_columns() -> None:
    """The backend only applies series_limit to named series_columns.

    The frontend Pivot buildQuery sends the (post-transpose) row dimensions;
    a server-side rebuild must do the same or the limit is silently ignored
    and every row group comes back.
    """
    base = {
        "viz_type": "pivot_table_v2",
        "groupbyRows": ["region"],
        "groupbyColumns": ["year"],
        "metrics": ["revenue"],
        "series_limit": 2,
        "series_limit_metric": "revenue",
    }
    [query] = build_query_objects_from_form_data(base)
    assert query["series_columns"] == ["region"]

    [query] = build_query_objects_from_form_data({**base, "transposePivot": True})
    assert query["series_columns"] == ["year"]

    # A limit saved as text still applies, like the frontend's Number() check.
    [query] = build_query_objects_from_form_data({**base, "series_limit": "2"})
    assert query["series_columns"] == ["region"]

    # No limit set: leave series_columns unset, like the frontend.
    [query] = build_query_objects_from_form_data(
        {**base, "series_limit": 0},
    )
    assert "series_columns" not in query

    # Semantic views hide the control and drop a saved limit.
    [query] = build_query_objects_from_form_data(
        {**base, "datasource": "7__semantic_view"},
    )
    assert "series_columns" not in query


def test_pivot_series_limit_temporal_row_matches_column_handling() -> None:
    """A grained temporal row dimension is named the same way in both lists."""
    [query] = build_query_objects_from_form_data(
        {
            "viz_type": "pivot_table_v2",
            "groupbyRows": ["ds"],
            "groupbyColumns": ["region"],
            "metrics": ["revenue"],
            "series_limit": 2,
            "time_grain_sqla": "P1M",
            "temporal_columns_lookup": {"ds": True},
        }
    )
    assert query["series_columns"] == [query["columns"][0]]
    assert query["series_columns"][0]["columnType"] == "BASE_AXIS"


@pytest.mark.parametrize("entry_point", ["common", "mcp-normalizer", "legacy-to-adhoc"])
def test_temporal_drill_grain_survives_adhoc_adapters(entry_point: str) -> None:
    """A modal filter retains its grain through every server filter adapter."""
    from superset.utils.core import (
        simple_filter_to_adhoc,
        split_adhoc_filters_into_base_filters,
    )

    expected: QueryObjectFilterClause = {
        "col": "ts",
        "op": "==",
        "val": 1785542400000,
        "grain": "P1M",
    }
    adhoc = {
        "expressionType": "SIMPLE",
        "clause": "WHERE",
        "subject": "ts",
        "operator": "==",
        "comparator": 1785542400000,
        "timeGrain": "P1M",
    }
    if entry_point == "common":
        assert adhoc_filters_to_query_filters([adhoc]) == [expected]
    elif entry_point == "mcp-normalizer":
        form_data = {"adhoc_filters": [adhoc]}
        split_adhoc_filters_into_base_filters(form_data)
        assert form_data["filters"] == [expected]
    else:
        assert simple_filter_to_adhoc(expected)["timeGrain"] == "P1M"


@pytest.mark.parametrize(
    "metadata", [{}, {"temporal_columns_lookup": None}, {"temporal_columns_lookup": {}}]
)
@pytest.mark.parametrize("entrypoint", ["shared", "export", "mcp"])
def test_legacy_sunburst_dashboard_grain_without_lookup(
    metadata: dict[str, object], entrypoint: str, mocker: MockerFixture
) -> None:
    """Unknown temporal metadata preserves the semantic mapper's grain fallback."""
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )
    from superset.mcp_service.chart.chart_helpers import (
        build_query_dicts_from_form_data,
    )

    form_data = {
        "viz_type": "sunburst_v2",
        "columns": ["order_date", "category"],
        "metric": "total_sales",
        "time_grain_sqla": "P1M",
        **metadata,
    }
    if entrypoint == "export":
        [query] = build_query_context_from_form_data(
            form_data, {"id": 7, "type": "semantic_view"}
        )["queries"]
    elif entrypoint == "mcp":
        mocker.patch(
            "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
            return_value=None,
        )
        [query] = build_query_dicts_from_form_data(
            {**form_data, "time_grain_sqla": "P1D"},
            7,
            "semantic_view",
            extra_form_data={"time_grain_sqla": "P1M"},
        )
    else:
        [query] = build_query_objects_from_form_data(form_data)
    assert query["columns"] == ["order_date", "category"]
    if metadata.get("temporal_columns_lookup") is None:
        assert query.get("extras", {}).get("time_grain_sqla") == "P1M"
    else:
        assert "time_grain_sqla" not in query.get("extras", {})


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
def test_paged_row_limit_percentages_request_the_window_totals(viz_type: str) -> None:
    """A paged table's "Row limit" percentages are shares of the row-limit
    window, so the page declares that window and a window-totals query follows
    it in the slot the all-records query would use; the summary row keeps its
    own denominator."""
    queries = build_query_context_from_form_data(
        {
            "viz_type": viz_type,
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "percent_metrics": ["revenue"],
            "show_totals": True,
            "server_pagination": True,
            "server_page_length": 10,
            "row_limit": 100,
        },
        DATASOURCE,
    )["queries"]

    page, rowcount, window, summary = queries
    assert page["post_processing"][0]["options"]["window_row_limit"] == 100
    assert rowcount["is_rowcount"] is True
    assert window["is_window_totals"] is True
    assert (window["row_limit"], window["row_offset"]) == (100, 0)
    assert window["post_processing"] == []
    assert window["columns"] == page["columns"]
    assert window["orderby"] == page["orderby"]
    assert "window_row_limit" not in summary["post_processing"][0]["options"]


@pytest.mark.parametrize("row_limit", [0, None], ids=["zero", "unset"])
def test_paged_percentages_without_a_row_limit_still_declare_the_window(
    row_limit: int | None,
) -> None:
    """Without a row limit the pages are still cut from the effective limit,
    so the page declares a window of 0 (resolved by the server, which then
    sets the page's window to match) rather than dividing by itself."""
    queries = build_query_context_from_form_data(
        {
            "viz_type": "table",
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "percent_metrics": ["revenue"],
            "server_pagination": True,
            "server_page_length": 10,
            "row_limit": row_limit,
        },
        DATASOURCE,
    )["queries"]

    page, _rowcount, window = queries
    assert page["post_processing"][0]["options"]["window_row_limit"] == 0
    assert window["is_window_totals"] is True
    assert window["row_limit"] == 0


@pytest.mark.parametrize(
    "form_data",
    [
        {"server_pagination": False},
        {"percent_metric_calculation": "all_records"},
        {"result_format": "csv"},
        {"percent_metrics": []},
    ],
    ids=["unpaged", "all-records", "download", "no-percent"],
)
def test_window_totals_only_for_paged_row_limit_percentages(
    form_data: dict[str, Any],
) -> None:
    queries = build_query_context_from_form_data(
        {
            "viz_type": "table",
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "percent_metrics": ["revenue"],
            "server_pagination": True,
            "server_page_length": 10,
            "row_limit": 100,
            **form_data,
        },
        DATASOURCE,
    )["queries"]

    assert not any(query.get("is_window_totals") for query in queries)
    for query in queries:
        for rule in query.get("post_processing") or []:
            assert "window_row_limit" not in (rule.get("options") or {})


@pytest.mark.parametrize(
    ("datasource", "expected_reference"),
    [("7__semantic_view", {"isColumnReference": True}), ("7__table", {})],
)
def test_box_plot_marks_grained_time_column_only_on_semantic_views(
    datasource: str, expected_reference: dict[str, Any]
) -> None:
    form_data: dict[str, Any] = {
        "datasource": datasource,
        "viz_type": "box_plot",
        "columns": [],
        "granularity_sqla": "ds",
        "groupby": ["region"],
        "metrics": ["count"],
        "time_grain_sqla": "P1M",
        "temporal_columns_lookup": {"ds": True},
        "whiskerOptions": "Tukey / Outliers",
    }

    ctx: dict[str, Any] = build_query_context_from_form_data(
        form_data, {"id": 7, "type": datasource.split("__")[1]}, viz_type="box_plot"
    )

    assert ctx["queries"][0]["columns"] == [
        {
            "timeGrain": "P1M",
            "columnType": "BASE_AXIS",
            "sqlExpression": "ds",
            "label": "ds",
            "expressionType": "SQL",
            **expected_reference,
        },
        "region",
    ]


@pytest.mark.parametrize("groupby", [["ds"], ["placed", "ds"]])
def test_semantic_table_rebuild_uses_dashboard_grain_in_both_slots(
    groupby: list[str],
) -> None:
    """A temporal Table already applies the dashboard grain to the column."""
    form: dict[str, Any] = {
        "datasource": "7__semantic_view",
        "viz_type": "table",
        "groupby": groupby,
        "granularity_sqla": "ds",
        "temporal_columns_lookup": {"ds": True, "placed": True},
        "metrics": ["sales"],
        "time_grain_sqla": "P1D",
        "extra_form_data": {"time_grain_sqla": "P1M"},
    }
    result: dict[str, Any] = build_query_objects_from_form_data(form)[0]
    assert all(column["timeGrain"] == "P1M" for column in result["columns"])
    assert result["extras"]["time_grain_sqla"] == "P1M"
    del form["datasource"]
    saved: dict[str, Any] = build_query_context_from_form_data(
        form, {"type": "semantic_view", "id": 7}
    )
    assert saved["queries"][0]["extras"]["time_grain_sqla"] == "P1M"
    assert "datasource" not in form


def test_semantic_rebuild_preserves_explicit_axis_over_default() -> None:
    """Rebuilding a saved physical reference cannot manufacture a conflict."""
    form: dict[str, Any] = {
        "datasource": "7__semantic_view",
        "viz_type": "echarts_timeseries_line",
        "x_axis": {
            "sqlExpression": "ds",
            "label": "ds",
            "expressionType": "SQL",
            "isColumnReference": True,
            "timeGrain": "P1D",
        },
        "metrics": ["sales"],
        "time_grain_sqla": "P1M",
    }
    result: dict[str, Any] = build_query_context_from_form_data(
        form, {"id": 7, "type": "semantic_view"}
    )
    assert result["queries"][0]["columns"][0]["timeGrain"] == "P1D"
    assert result["queries"][0]["extras"]["time_grain_sqla"] == "P1D"


WATERFALL_FORM_DATA = {
    "viz_type": "waterfall",
    "x_axis": "stage",
    "groupby": ["region"],
    "metric": "revenue",
}


def test_waterfall_orders_by_axis_columns_without_custom_sort() -> None:
    query = build_query_objects_from_form_data(WATERFALL_FORM_DATA)[0]
    assert query["orderby"] == [["stage", True], ["region", True]]


def test_waterfall_sort_by_ungrouped_column_wraps_it_in_min() -> None:
    """Mirror Waterfall buildQuery: the sort key must not widen the GROUP BY."""
    query = build_query_objects_from_form_data(
        {**WATERFALL_FORM_DATA, "x_axis_sort": "sort_order", "x_axis_sort_asc": False}
    )[0]
    # the sort key must not join the GROUP BY; the axis is a BASE_AXIS column
    assert [get_column_name(column) for column in query["columns"]] == [
        "stage",
        "region",
    ]
    assert query["metrics"] == ["revenue"]
    assert query["orderby"] == [
        [
            {
                "expressionType": "SIMPLE",
                "column": {"column_name": "sort_order"},
                "aggregate": "MIN",
                "label": "sort_order",
                "hasCustomLabel": True,
            },
            False,
        ],
        ["stage", True],
        ["region", True],
    ]


def test_waterfall_sort_by_metric_uses_its_label() -> None:
    query = build_query_objects_from_form_data(
        {**WATERFALL_FORM_DATA, "x_axis_sort": "revenue"}
    )[0]
    assert query["orderby"] == [["revenue", True], ["stage", True], ["region", True]]


def test_waterfall_sort_by_axis_does_not_repeat_it_as_tiebreaker() -> None:
    """``ORDER BY stage DESC, stage ASC`` is rejected by SQL Server."""
    query = build_query_objects_from_form_data(
        {**WATERFALL_FORM_DATA, "x_axis_sort": "stage", "x_axis_sort_asc": False}
    )[0]
    assert query["orderby"] == [["stage", False], ["region", True]]


def test_waterfall_sort_by_adhoc_axis_matches_by_label() -> None:
    query = build_query_objects_from_form_data(
        {
            **WATERFALL_FORM_DATA,
            "x_axis": {
                "label": "derived",
                "sqlExpression": "UPPER(stage)",
                "expressionType": "SQL",
            },
            "x_axis_sort": "derived",
        }
    )[0]
    assert query["orderby"][0] == ["derived", True]
    assert [entry[0] for entry in query["orderby"][1:]] == ["region"]


def test_funnel_orders_by_its_metric_only_when_sort_by_metric() -> None:
    """Mirror Funnel buildQuery, which ignores stale sort-direction controls."""
    form_data = {
        "groupby": ["status"],
        "metric": "count",
        "row_limit": 10,
        "series_limit_metric": "revenue",
        "order_desc": False,
    }
    query = build_query_objects_from_form_data(
        {**form_data, "sort_by_metric": True}, viz_type="funnel"
    )[0]
    assert query["columns"] == ["status"]
    assert query["metrics"] == ["count"]
    assert query["orderby"] == [["count", False]]

    query = build_query_objects_from_form_data(
        {**form_data, "sort_by_metric": False}, viz_type="funnel"
    )[0]
    assert "orderby" not in query

    # a saved ordering is kept when ``sort_by_metric`` is off, as in buildQuery
    query = build_query_objects_from_form_data(
        {**form_data, "sort_by_metric": False, "orderby": [["status", True]]},
        viz_type="funnel",
    )[0]
    assert query["orderby"] == [["status", True]]


@pytest.mark.parametrize(
    "sort_controls,sort_metric",
    [
        ({"series_limit_metric": "revenue"}, "revenue"),
        ({"series_limit_metric": ["revenue"]}, "revenue"),
        ({"timeseries_limit_metric": "revenue"}, "count"),
    ],
)
def test_radar_always_orders_descending(
    sort_controls: dict[str, Any], sort_metric: str
) -> None:
    """Mirror Radar buildQuery: ``series_limit_metric`` or the first metric, DESC."""
    form_data = {
        "groupby": ["product_line"],
        "metrics": ["count", "avg_sales"],
        "row_limit": 10,
        "order_desc": False,
        **sort_controls,
    }
    query = build_query_objects_from_form_data(form_data, viz_type="radar")[0]
    assert query["columns"] == ["product_line"]
    assert query["metrics"] == ["count", "avg_sales"]
    assert query["orderby"] == [[sort_metric, False]]


@pytest.mark.parametrize(
    "controls,orderby",
    [
        ({}, [["name", True]]),
        ({"sort_by_metric": True}, [["sum__num", False], ["name", True]]),
        (
            {"sort_by_metric": True, "sort_by_series": False, "order_desc": False},
            [["sum__num", False]],
        ),
        ({"sort_by_series": False}, None),
        ({"row_limit": 0}, None),
        ({"row_limit": None}, None),
    ],
)
def test_word_cloud_groups_by_series_and_orders_like_frontend(
    controls: dict[str, Any], orderby: list[list[Any]] | None
) -> None:
    """Mirror Word Cloud buildQuery, which orders only under a row limit."""
    form_data = {"series": "name", "metric": "sum__num", "row_limit": 50000}
    query = build_query_objects_from_form_data(
        {**form_data, **controls}, viz_type="word_cloud"
    )[0]
    assert query["columns"] == ["name"]
    assert query["metrics"] == ["sum__num"]
    assert query.get("orderby") == orderby


RAW_TABLE_FORM_DATA = {
    "query_mode": "raw",
    "all_columns": ["name"],
    "row_limit": 100,
}


@pytest.mark.parametrize(
    "viz_type,form_data",
    [
        ("table", RAW_TABLE_FORM_DATA),
        ("ag-grid-table", RAW_TABLE_FORM_DATA),
        ("handlebars", RAW_TABLE_FORM_DATA),
        ("histogram_v2", {"column": "name", "bins": 5, "row_limit": 100}),
    ],
)
def test_unaggregated_queries_omit_metrics(
    viz_type: str, form_data: dict[str, Any]
) -> None:
    # The frontend buildQuery leaves ``metrics`` undefined for raw-mode
    # queries and histograms. An empty list is not equivalent: any non-None ``metrics``
    # makes ``get_sqla_query`` add a GROUP BY over the selected columns.
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type)[
        "queries"
    ][0]
    assert "metrics" not in query
    assert query["columns"] == ["name"]


@pytest.mark.parametrize(
    "raw_trigger",
    [{"query_mode": "raw"}, {"all_columns": ["name"]}],
)
def test_raw_mode_box_plot_without_metrics(raw_trigger: dict[str, Any]) -> None:
    # Raw mode leaves ``metrics`` unset, so the box plot adapter must not
    # assume the key exists when building its post-processing step.
    form_data = {
        "columns": ["name"],
        "groupby": ["region"],
        "metrics": ["count"],
        "whiskerOptions": "Tukey / Outliers",
        **raw_trigger,
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, "box_plot")[
        "queries"
    ][0]
    assert "metrics" not in query
    assert query["post_processing"][0]["options"]["metrics"] == []


@pytest.mark.parametrize(
    "controls,expected",
    [
        ({}, {}),
        ({"distribution_style": "box", "density_bandwidth": 1.5}, {}),
        (
            {"distribution_style": "violin"},
            {"density_points": 100, "density_bandwidth": 1},
        ),
        (
            {"distribution_style": "ridgeline", "density_bandwidth": 1.5},
            {"density_points": 100, "density_bandwidth": 1.5},
        ),
    ],
)
def test_box_plot_rebuild_keeps_the_density_options(
    controls: dict[str, Any], expected: dict[str, Any]
) -> None:
    # Mirrors boxplotOperator.ts; without them the curves come back empty.
    form_data = {
        "columns": ["name"],
        "groupby": ["region"],
        "metrics": ["count"],
        "whiskerOptions": "Tukey",
        **controls,
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, "box_plot")[
        "queries"
    ][0]
    options = query["post_processing"][0]["options"]
    assert {k: v for k, v in options.items() if k.startswith("density")} == expected


def test_histogram_with_having_filter_keeps_count_metric() -> None:
    # A HAVING filter needs an aggregate, so the frontend adds COUNT(*).
    form_data = {
        "column": "name",
        "adhoc_filters": [
            {
                "expressionType": "SQL",
                "clause": "HAVING",
                "sqlExpression": "COUNT(*) > 1",
            }
        ],
    }
    query = build_query_context_from_form_data(form_data, DATASOURCE, "histogram_v2")[
        "queries"
    ][0]
    assert query["metrics"] == [
        {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "COUNT(*)"}
    ]


@pytest.fixture
def duplicate_rows_database(mocker: MockerFixture, session: Any) -> Any:
    from contextlib import contextmanager

    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    connection = engine.raw_connection()
    connection.execute("CREATE TABLE t (name TEXT)")
    connection.executemany(
        "INSERT INTO t VALUES (?)", [("Alice",), ("Alice",), ("Bob",)]
    )
    connection.commit()

    database = Database(database_name="db", sqlalchemy_uri="sqlite://")

    @contextmanager
    def get_sqla_engine(*args: Any, **kwargs: Any) -> Any:
        yield engine

    mocker.patch.object(database, "get_sqla_engine", new=get_sqla_engine)
    return database


@pytest.mark.parametrize(
    "viz_type,form_data",
    [
        ("table", RAW_TABLE_FORM_DATA),
        ("ag-grid-table", RAW_TABLE_FORM_DATA),
        ("handlebars", RAW_TABLE_FORM_DATA),
        ("histogram_v2", {"column": "name", "bins": 5, "row_limit": 100}),
    ],
)
def test_server_built_unaggregated_query_keeps_duplicate_rows(
    duplicate_rows_database: Any, viz_type: str, form_data: dict[str, Any]
) -> None:
    # Raw tables must show every row and histograms must bin every value, so
    # the SQL compiled from a server-built query context must not GROUP BY.
    # Load the built query the way a stored query context is replayed (chart
    # data schema, then the query object factory), so a ``metrics`` default
    # added on that path would fail here too.
    from unittest.mock import Mock

    from superset.charts.schemas import ChartDataQueryObjectSchema
    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_object_factory import QueryObjectFactory
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=duplicate_rows_database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="name", type="TEXT")],
    )
    query = build_query_context_from_form_data(form_data, DATASOURCE, viz_type)[
        "queries"
    ][0]
    loaded = ChartDataQueryObjectSchema().load(query)
    assert loaded.get("metrics") is None
    query_obj = QueryObjectFactory({"ROW_LIMIT": 100}, Mock()).create(
        ChartDataResultType.FULL,
        datasource_model_instance=table,
        **loaded,
    )
    assert query_obj.metrics is None

    sql = table.get_query_str_extended(query_obj.to_dict()).sql
    assert "GROUP BY" not in sql.upper()
    with duplicate_rows_database.get_sqla_engine() as engine:
        with engine.connect() as connection:
            rows = connection.execute(text(sql)).fetchall()
    assert sorted(row[0] for row in rows) == ["Alice", "Alice", "Bob"]
