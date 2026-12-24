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

from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app

from superset.dashboards.excel_export import email
from superset.dashboards.excel_export.sync_budget import (
    InlineExportPlan,
    plan_inline_export,
)
from superset.utils import json

MODULE = "superset.dashboards.excel_export.sync_budget"


def _saved_metric(name: str, expression: str) -> mock.MagicMock:
    """A metric saved on a dataset."""
    metric = mock.MagicMock()
    metric.metric_name = name
    metric.expression = expression
    return metric


def _chart(
    chart_id: int,
    *queries: dict[str, Any],
    saved_metrics: tuple[tuple[str, str], ...] = (),
    engine: str = "base",
) -> mock.MagicMock:
    """A chart whose saved query context holds ``queries``."""
    chart = mock.MagicMock()
    chart.id = chart_id
    chart.slice_name = f"Chart {chart_id}"
    chart.viz_type = "table"
    chart.query_context = json.dumps({"queries": list(queries)})
    chart.datasource.metrics = [_saved_metric(*metric) for metric in saved_metrics]
    chart.datasource.database.backend = engine
    return chart


def _unexportable_chart(chart_id: int) -> mock.MagicMock:
    """A chart the export has to skip: no context, and no rebuilding it."""
    chart = _chart(chart_id)
    chart.query_context = None
    chart.viz_type = "mixed_timeseries"  # outside the rebuild allowlist
    return chart


@pytest.fixture
def charts() -> Iterator[mock.MagicMock]:
    """Patch the layout walk so tests supply the dashboard's charts directly."""
    with mock.patch(f"{MODULE}.get_charts_in_layout_order") as ordered:
        yield ordered


@pytest.fixture(autouse=True)
def restore_config() -> Iterator[None]:
    """Undo config edits: the app fixture is shared by every test in the module."""
    original_sync_max_rows = current_app.config["EXCEL_EXPORT_SYNC_MAX_ROWS"]
    original_row_limit = current_app.config["ROW_LIMIT"]
    yield
    current_app.config["EXCEL_EXPORT_SYNC_MAX_ROWS"] = original_sync_max_rows
    current_app.config["ROW_LIMIT"] = original_row_limit


def test_plan_sums_the_row_limit_of_every_chart(charts: mock.MagicMock) -> None:
    """Each chart is charged its row limit, and the budget is their sum."""
    charts.return_value = [
        _chart(10, {"row_limit": 1000}),
        _chart(20, {"row_limit": 250}),
    ]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 1250


def test_plan_counts_every_query_of_a_multi_query_chart(
    charts: mock.MagicMock,
) -> None:
    """Count every query in a multi-query chart."""
    charts.return_value = [_chart(10, {"row_limit": 100}, {"row_limit": 400})]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 500


@pytest.mark.parametrize(
    "query",
    [
        {"row_limit": -5},  # below the schema's minimum
        {"row_limit": "many"},  # not a number
        {"row_limit": [100]},  # not a scalar
    ],
)
def test_plan_skips_a_chart_without_a_finite_row_limit(
    charts: mock.MagicMock, query: dict[str, Any]
) -> None:
    """Only the unbounded chart is left out; the rest still download."""
    charts.return_value = [_chart(10, {"row_limit": 100}), _chart(20, query)]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.skipped == {20: email.ERROR_UNBOUNDED}
    assert 20 not in plan.query_contexts
    assert plan.requested_rows == 100
    assert plan.fits_row_budget is True


@pytest.mark.parametrize("row_limit", ["1000", 1000.0])
def test_plan_reads_a_row_limit_the_query_schema_accepts(
    charts: mock.MagicMock, row_limit: Any
) -> None:
    """`ChartDataQueryContextSchema` coerces these to 1000 and runs the export, so
    planning has to size them instead of refusing the whole dashboard."""
    charts.return_value = [_chart(10, {"row_limit": row_limit})]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 1000


@pytest.mark.parametrize("query", [{}, {"row_limit": 0}, {"row_limit": None}])
def test_plan_uses_default_when_row_limit_is_omitted(
    charts: mock.MagicMock, query: dict[str, Any]
) -> None:
    """A query with no row limit, or an unset one, is charged ``ROW_LIMIT``."""
    current_app.config["ROW_LIMIT"] = 250
    charts.return_value = [_chart(10, {"row_limit": 100}), _chart(20, query)]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 350


@pytest.mark.parametrize(
    "metric",
    [
        pytest.param("count", id="saved metric"),
        pytest.param(
            {
                "expressionType": "SIMPLE",
                "aggregate": "SUM",
                "column": {"column_name": "amount"},
            },
            id="simple adhoc metric",
        ),
        pytest.param(
            {"expressionType": "SQL", "sqlExpression": "SUM(amount)"},
            id="custom SQL metric that aggregates",
        ),
    ],
)
def test_plan_counts_aggregate_only_queries_as_one_row(
    charts: mock.MagicMock, metric: Any
) -> None:
    """A query that groups nothing and selects only aggregates returns one row."""
    charts.return_value = [
        _chart(
            chart_id,
            {
                "columns": [],
                "metrics": [metric],
                "granularity": "order_date",
            },
            saved_metrics=(("count", "COUNT(*)"),),
        )
        for chart_id in (10, 20, 30)
    ]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 3


@pytest.mark.parametrize(
    "metric",
    [
        pytest.param("amount", id="saved metric that does not aggregate"),
        pytest.param("unknown", id="metric missing from the dataset"),
        pytest.param(
            {"expressionType": "SQL", "sqlExpression": "amount"},
            id="custom SQL metric that does not aggregate",
        ),
        pytest.param(
            {"expressionType": "SQL", "sqlExpression": "{{ my_macro() }}"},
            id="custom SQL metric that cannot be parsed",
        ),
        pytest.param(
            {"expressionType": "SIMPLE"}, id="simple metric with no aggregate"
        ),
    ],
)
def test_plan_charges_the_row_limit_for_metrics_that_may_not_aggregate(
    charts: mock.MagicMock, metric: Any
) -> None:
    """A metric is only worth one row if it provably collapses the rows it reads:
    `SELECT amount FROM t LIMIT 50000` returns 50,000 rows, not one."""
    charts.return_value = [
        _chart(
            10,
            {"columns": [], "metrics": [metric], "row_limit": 50_000},
            saved_metrics=(("count", "COUNT(*)"), ("amount", "amount")),
        )
    ]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 50_000


def test_plan_charges_the_row_limit_when_one_metric_may_not_aggregate(
    charts: mock.MagicMock,
) -> None:
    """One metric that may not aggregate charges the query its full row limit."""
    charts.return_value = [
        _chart(
            10,
            {
                "columns": [],
                "metrics": [
                    "count",
                    {"expressionType": "SQL", "sqlExpression": "amount"},
                ],
                "row_limit": 50_000,
            },
            saved_metrics=(("count", "COUNT(*)"),),
        )
    ]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 50_000


def test_plan_charges_the_row_limit_when_the_dataset_cannot_be_read(
    charts: mock.MagicMock,
) -> None:
    """Without the dataset the saved metric's SQL is unknown, so it is not proven to
    aggregate and the query keeps its row limit."""
    chart = _chart(10, {"columns": [], "metrics": ["count"], "row_limit": 50_000})
    type(chart).datasource = mock.PropertyMock(side_effect=RuntimeError("no dataset"))
    charts.return_value = [chart]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 50_000


def test_plan_does_not_treat_timeseries_as_single_row(
    charts: mock.MagicMock,
) -> None:
    """A timeseries query returns a row per time bucket, not a single row."""
    current_app.config["ROW_LIMIT"] = 250
    charts.return_value = [
        _chart(
            10,
            {"columns": [], "metrics": ["count"], "is_timeseries": True},
        )
    ]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 250


def test_plan_does_not_treat_a_legacy_groupby_as_single_row(
    charts: mock.MagicMock,
) -> None:
    """``QueryObject`` promotes ``groupby`` into ``columns``, so this query returns
    one row per country even though its ``columns`` list is empty."""
    charts.return_value = [
        _chart(
            10,
            {
                "columns": [],
                "groupby": ["country"],
                "metrics": ["count"],
                "row_limit": 5000,
            },
            saved_metrics=(("count", "COUNT(*)"),),
        )
    ]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 5000


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param("resample", id="resample fills every period in the range"),
        pytest.param("prophet", id="prophet appends forecast periods"),
        pytest.param("my_custom_op", id="operator-registered operation"),
    ],
)
def test_plan_skips_post_processing_that_can_add_rows(
    charts: mock.MagicMock, operation: str
) -> None:
    """Post-processing that can add rows after the LIMIT leaves the chart out."""
    charts.return_value = [
        _chart(
            10,
            {
                "columns": ["order_date"],
                "metrics": ["count"],
                "row_limit": 100,
                "post_processing": [
                    {"operation": "pivot", "options": {}},
                    {"operation": operation, "options": {}},
                ],
            },
        )
    ]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.skipped == {10: email.ERROR_UNBOUNDED}
    assert plan.requested_rows == 0


def test_plan_skips_resampling_a_single_row_query(charts: mock.MagicMock) -> None:
    """Padding to the time range lets even one aggregate row resample into many."""
    charts.return_value = [
        _chart(
            10,
            {
                "columns": [],
                "metrics": ["count"],
                "post_processing": [{"operation": "resample", "options": {}}],
            },
            saved_metrics=(("count", "COUNT(*)"),),
        )
    ]

    assert plan_inline_export(mock.MagicMock()).skipped == {10: email.ERROR_UNBOUNDED}


def test_plan_keeps_the_row_limit_for_row_preserving_post_processing(
    charts: mock.MagicMock,
) -> None:
    """Empty steps are dropped by ``QueryObject`` before execution."""
    charts.return_value = [
        _chart(
            10,
            {
                "columns": ["order_date"],
                "metrics": ["count"],
                "row_limit": 100,
                "post_processing": [
                    {"operation": "pivot", "options": {}},
                    None,
                    {"operation": "rename", "options": {}},
                    {"operation": "flatten", "options": {}},
                ],
            },
        )
    ]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 100


@pytest.mark.parametrize(
    "grouping_sets",
    [
        # A pivot table with a non-additive metric always sends its leaf level,
        # even with every totals toggle off.
        pytest.param([["country"]], id="leaf level only"),
        pytest.param([["country"], []], id="leaf level and grand total"),
    ],
)
def test_plan_skips_grouping_sets_without_blocking_other_charts(
    charts: mock.MagicMock, grouping_sets: list[list[str]]
) -> None:
    """Grouping sets run without a LIMIT, so the pivot table is left out, but the
    dashboard's other charts still fit the budget and download."""
    pivot = _chart(
        10,
        {
            "columns": ["country"],
            "metrics": ["count"],
            "grouping_sets": grouping_sets,
            "row_limit": 100,
        },
    )
    charts.return_value = [pivot, _chart(20, {"row_limit": 250})]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.skipped == {10: email.ERROR_UNBOUNDED}
    assert plan.query_contexts == {20: {"queries": [{"row_limit": 250}]}}
    assert plan.requested_rows == 250
    assert plan.fits_row_budget is True


def test_plan_skips_the_whole_chart_when_one_of_its_queries_is_unbounded(
    charts: mock.MagicMock,
) -> None:
    """The bounded query's rows are not charged: none of the chart runs."""
    charts.return_value = [
        _chart(10, {"row_limit": 100}, {"grouping_sets": [["country"]]}),
    ]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.skipped == {10: email.ERROR_UNBOUNDED}
    assert plan.requested_rows == 0


def test_plan_of_only_grouping_sets_needs_background_export(
    charts: mock.MagicMock,
) -> None:
    """A dashboard of pivot tables with non-additive metrics has nothing to
    download directly, but the queued export can run every chart."""
    charts.return_value = [
        _chart(chart_id, {"columns": ["country"], "grouping_sets": [["country"]]})
        for chart_id in (10, 20)
    ]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.fits_row_budget is True
    assert plan.needs_background_export is True


@pytest.mark.parametrize(
    ("query_contexts", "skipped", "needs_background"),
    [
        pytest.param({}, {10: email.ERROR_UNBOUNDED}, True, id="only unbounded"),
        pytest.param(
            {20: None},
            {10: email.ERROR_UNBOUNDED},
            True,
            id="unbounded and no query context",
        ),
        pytest.param(
            {20: {"queries": [{"row_limit": 5}]}},
            {10: email.ERROR_UNBOUNDED},
            False,
            id="a bounded chart still downloads",
        ),
        pytest.param({20: None}, {}, False, id="only no query context"),
        pytest.param({}, {10: email.ERROR_GENERAL}, False, id="only planning errors"),
    ],
)
def test_plan_needs_background_export_only_when_no_chart_can_run(
    query_contexts: dict[int, Any],
    skipped: dict[int, str],
    needs_background: bool,
) -> None:
    """Only charts left out as unbounded are ones a queued export could add.
    Charts that no path can export keep the download, whose summary sheet says
    how to fix them."""
    plan = InlineExportPlan(
        query_contexts=query_contexts,
        requested_rows=0,
        max_rows=100_000,
        skipped=skipped,
    )

    assert plan.needs_background_export is needs_background


def test_plan_ignores_charts_that_cannot_be_exported(charts: mock.MagicMock) -> None:
    """Skipped charts add no rows."""
    charts.return_value = [_chart(10, {"row_limit": 100}), _unexportable_chart(20)]

    assert plan_inline_export(mock.MagicMock()).requested_rows == 100


@pytest.mark.parametrize(
    ("row_limit", "fits"),
    [
        (99_999, True),  # below the limit
        (100_000, True),  # exactly at the limit
        (100_001, False),  # above the limit
    ],
)
def test_plan_fits_totals_up_to_and_including_the_limit(
    charts: mock.MagicMock, row_limit: int, fits: bool
) -> None:
    """A total equal to the limit still downloads directly."""
    charts.return_value = [_chart(10, {"row_limit": row_limit})]

    assert plan_inline_export(mock.MagicMock()).fits_row_budget is fits


def test_plan_honors_the_configured_limit(charts: mock.MagicMock) -> None:
    """The budget follows ``EXCEL_EXPORT_SYNC_MAX_ROWS``."""
    charts.return_value = [_chart(10, {"row_limit": 5_000})]
    current_app.config["EXCEL_EXPORT_SYNC_MAX_ROWS"] = 1_000

    assert plan_inline_export(mock.MagicMock()).fits_row_budget is False

    current_app.config["EXCEL_EXPORT_SYNC_MAX_ROWS"] = 10_000

    assert plan_inline_export(mock.MagicMock()).fits_row_budget is True


def test_plan_carries_the_resolved_context_of_every_chart(
    charts: mock.MagicMock,
) -> None:
    """Return the contexts used to calculate the budget."""
    exportable = _chart(10, {"row_limit": 100})
    charts.return_value = [exportable, _unexportable_chart(20)]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.query_contexts[10] == {"queries": [{"row_limit": 100}]}
    # ``None`` marks a resolved chart that cannot be exported.
    assert 20 in plan.query_contexts
    assert plan.query_contexts[20] is None


def test_plan_resolves_each_chart_exactly_once(charts: mock.MagicMock) -> None:
    """Resolve each chart once so planning and export use the same context."""
    first = _chart(10, {"row_limit": 1})
    second = _chart(20, {"row_limit": 2})
    charts.return_value = [first, second]

    with mock.patch(f"{MODULE}.resolve_query_context") as resolve:
        resolve.return_value = {"queries": [{"row_limit": 1}]}
        plan_inline_export(mock.MagicMock())

    assert resolve.call_args_list == [mock.call(first), mock.call(second)]


def test_plan_skips_a_chart_when_context_resolution_fails(
    charts: mock.MagicMock,
) -> None:
    """A chart whose context cannot be resolved is left out, not the whole plan."""
    first = _chart(10, {"row_limit": 25})
    malformed = _chart(20, {"row_limit": 50})
    charts.return_value = [first, malformed]

    with mock.patch(f"{MODULE}.resolve_query_context") as resolve:
        resolve.side_effect = [
            {"queries": [{"row_limit": 25}]},
            ValueError("invalid legacy params"),
        ]
        plan = plan_inline_export(mock.MagicMock())

    # Listed as an export error, the same reason the queued path gives it.
    assert plan.query_contexts == {10: {"queries": [{"row_limit": 25}]}}
    assert plan.skipped == {20: email.ERROR_GENERAL}
    assert plan.requested_rows == 25


def test_plan_propagates_soft_time_limits(charts: mock.MagicMock) -> None:
    """A Celery soft time limit is not swallowed as a per-chart failure."""
    charts.return_value = [_chart(10, {"row_limit": 25})]

    with (
        mock.patch(
            f"{MODULE}.resolve_query_context",
            side_effect=SoftTimeLimitExceeded,
        ),
        pytest.raises(SoftTimeLimitExceeded),
    ):
        plan_inline_export(mock.MagicMock())


@pytest.mark.parametrize("query_mode", ["aggregate", "raw"])
@pytest.mark.parametrize("max_rows, fits", [(999, False), (1000, True)])
def test_rebuilt_paginated_table_budget_uses_full_export_limit(
    charts: mock.MagicMock, query_mode: str, max_rows: int, fits: bool
) -> None:
    """Inline exports size the full table, not an interactive page or rowcount."""
    form_data = {
        "groupby": ["country"],
        "all_columns": ["country"],
        "metrics": ["count"],
        "query_mode": query_mode,
        "server_pagination": True,
        "server_page_length": 10,
        "row_limit": 1000,
        "row_offset": 20,
        "result_format": "json",
        "result_type": "full",
    }
    chart = _chart(10)
    chart.query_context = None
    chart.params = json.dumps(form_data)
    chart.datasource_id = 1
    chart.datasource_type = "table"
    charts.return_value = [chart]

    with mock.patch.dict(
        current_app.config,
        {
            "EXPORT_STORAGE": {},
            "EXCEL_EXPORT_QUERY_CONTEXT_BUILDER": None,
            "EXCEL_EXPORT_SYNC_MAX_ROWS": max_rows,
        },
    ):
        plan = plan_inline_export(mock.MagicMock())

    assert plan.requested_rows == 1000
    assert plan.fits_row_budget is fits
    context = plan.query_contexts[10]
    assert context is not None
    assert len(context["queries"]) == 1
    query = context["queries"][0]
    assert query["row_limit"] == 1000
    assert query.get("row_offset", 0) == 0
    assert not query.get("is_rowcount")
    assert json.loads(chart.params) == form_data


def _saved_paged_chart(chart_id: int, window_totals: bool) -> mock.MagicMock:
    """A table whose saved query context holds its third server-side page."""
    data_query: dict[str, Any] = {
        "columns": ["country"],
        "metrics": ["count"],
        "row_limit": 10,
        "row_offset": 20,
        "post_processing": [],
    }
    queries = [
        data_query,
        {
            "columns": ["country"],
            "metrics": ["count"],
            "row_limit": 1000,
            "row_offset": 0,
            "is_rowcount": True,
        },
    ]
    if window_totals:
        data_query["post_processing"] = [
            {
                "operation": "contribution",
                "options": {
                    "columns": ["count"],
                    "rename_columns": ["%count"],
                    "window_row_limit": 1000,
                },
            }
        ]
        queries.append(
            {
                "columns": [],
                "metrics": ["count"],
                "row_limit": 1000,
                "row_offset": 0,
                "is_window_totals": True,
            }
        )
    chart = _chart(chart_id)
    chart.query_context = json.dumps(
        {
            "form_data": {
                "server_pagination": True,
                "server_page_length": 10,
                "row_limit": 1000,
            },
            "queries": queries,
        }
    )
    return chart


@pytest.mark.parametrize("window_totals", [False, True])
@pytest.mark.parametrize("max_rows, fits", [(999, False), (1000, True)])
def test_saved_paginated_table_budget_uses_full_export_limit(
    charts: mock.MagicMock, window_totals: bool, max_rows: int, fits: bool
) -> None:
    """Inline exports size a saved paged table as one full-limit query."""
    chart = _saved_paged_chart(10, window_totals)
    saved = json.loads(chart.query_context)
    charts.return_value = [chart]

    with mock.patch.dict(current_app.config, {"EXCEL_EXPORT_SYNC_MAX_ROWS": max_rows}):
        plan = plan_inline_export(mock.MagicMock())

    assert plan.requested_rows == 1000
    assert plan.fits_row_budget is fits
    context = plan.query_contexts[10]
    assert context is not None
    assert context["queries"] == [
        {
            "columns": ["country"],
            "metrics": ["count"],
            "row_limit": 1000,
            "row_offset": 0,
            "post_processing": [
                {
                    "operation": "contribution",
                    "options": {"columns": ["count"], "rename_columns": ["%count"]},
                }
            ]
            if window_totals
            else [],
        }
    ]
    assert json.loads(chart.query_context) == saved


def test_saved_unpaginated_context_is_planned_as_saved(
    charts: mock.MagicMock,
) -> None:
    """A saved context without server pagination is budgeted unchanged."""
    chart = _chart(10, {"row_limit": 10, "row_offset": 20}, {"row_limit": 5})
    charts.return_value = [chart]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.requested_rows == 15
    assert plan.query_contexts[10] == json.loads(chart.query_context)


def test_plan_skips_an_unsupported_semantic_chart(charts: mock.MagicMock) -> None:
    """A refused semantic chart is left out before its query is resolved."""
    refused = _chart(20, {"row_limit": 500})
    refused.datasource_type = "semantic_view"
    refused.viz_type = "histogram_v2"
    charts.return_value = [_chart(10, {"row_limit": 100}), refused]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.skipped == {20: email.ERROR_UNSUPPORTED_CHART_TYPE}
    assert 20 not in plan.query_contexts
    assert plan.requested_rows == 100


def test_plan_skips_a_time_option_semantic_partition(charts: mock.MagicMock) -> None:
    """A Partition using a time option is refused on a semantic view."""
    refused: mock.MagicMock = _chart(20, {"row_limit": 500})
    refused.datasource_type = "semantic_view"
    refused.viz_type = "partition"
    refused.params = json.dumps({"time_series_option": "time_series"})
    charts.return_value = [_chart(10, {"row_limit": 100}), refused]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.skipped == {20: email.ERROR_UNSUPPORTED_CHART_TYPE}


def test_plan_skips_a_multi_dataset_chart(charts: mock.MagicMock) -> None:
    """A two-dataset chart is left out rather than exported as Query A only."""
    refused = _chart(20, {"row_limit": 500})
    refused.viz_type = "mixed_timeseries"
    refused.params = json.dumps(
        {"use_secondary_dataset": True, "datasource_b": "2__table"}
    )
    charts.return_value = [_chart(10, {"row_limit": 100}), refused]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.skipped == {20: email.ERROR_MULTI_DATASET_PARTIAL}
    assert 20 not in plan.query_contexts
    assert plan.requested_rows == 100


def test_plan_skips_an_incomplete_multi_dataset_chart(
    charts: mock.MagicMock,
) -> None:
    """The switch alone is enough: Dataset B missing must not export Query A."""
    refused = _chart(20, {"row_limit": 500})
    refused.viz_type = "mixed_timeseries"
    refused.params = json.dumps({"use_secondary_dataset": True})
    charts.return_value = [_chart(10, {"row_limit": 100}), refused]

    plan = plan_inline_export(mock.MagicMock())

    assert plan.skipped == {20: email.ERROR_MULTI_DATASET_PARTIAL}
    assert 20 not in plan.query_contexts
