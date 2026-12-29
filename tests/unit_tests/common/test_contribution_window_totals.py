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
"""Window totals: the denominators of "Row limit" percentages on a paged table."""

from __future__ import annotations

import copy
import sqlite3
from contextlib import closing
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch, PropertyMock

import pandas as pd
import pyarrow as pa
import pytest
from flask import current_app
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from superset_core.semantic_layers.types import SemanticResult
from superset_core.semantic_layers.view import SemanticView as ProviderView

from superset.charts.data.api import ChartDataRestApi
from superset.common.db_query_status import QueryStatus
from superset.common.query_context import QueryContext
from superset.common.query_context_processor import (
    normalize_contribution_totals,
    QueryContextProcessor,
    window_totals_frame,
)
from superset.common.query_object import QueryObject
from superset.exceptions import QueryObjectValidationError
from superset.models.helpers import QueryResult
from superset.semantic_layers.mapper import (
    _ViewMetadata,
    map_semantic_result_to_query_result,
    ValidatedQueryObject,
)
from superset.semantic_layers.models import SemanticView
from superset.utils import json


def _contribution(window_row_limit: int | None = None) -> dict[str, Any]:
    options: dict[str, Any] = {"columns": ["m"], "rename_columns": ["%m"]}
    if window_row_limit is not None:
        options["window_row_limit"] = window_row_limit
    return {"operation": "contribution", "options": options}


def _query(**kwargs: Any) -> Any:
    defaults: dict[str, Any] = {
        "columns": ["d"],
        "metrics": ["m"],
        "post_processing": [],
        "row_limit": 10,
        "is_window_totals": False,
    }
    return SimpleNamespace(**{**defaults, **kwargs})


# --- wiring ---------------------------------------------------------------


def test_window_query_is_the_totals_query_of_marked_pages_only() -> None:
    queries = [
        _query(row_limit=2, post_processing=[_contribution(10)]),  # page
        _query(row_limit=10),  # row count
        _query(row_limit=10, is_window_totals=True),  # window
        _query(
            columns=[], row_limit=None, post_processing=[_contribution()]
        ),  # summary
    ]
    cache_values: dict[str, Any] = {"queries": [{"row_limit": 10}] * 4}

    needing, totals_idx = normalize_contribution_totals(queries, cache_values)

    assert (needing, totals_idx) == ([0], 2)
    # The window keeps its row limit; only an all-records query loses it.
    assert queries[2].row_limit == 10
    assert cache_values["queries"][2] == {"row_limit": 10}


def test_page_declares_the_window_it_is_given() -> None:
    """A caller that overrides the limits, or a server cap, changes the window:
    the page's declared window follows it, in the query and in its cache entry,
    so the page's cache key names the window its shares are over."""
    page_rule = _contribution(6)
    raw_page_rule = _contribution(6)
    queries = [
        _query(row_limit=2, post_processing=[page_rule]),
        _query(row_limit=4, is_window_totals=True),
    ]
    cache_values: dict[str, Any] = {
        "queries": [{"post_processing": [raw_page_rule]}, {"row_limit": 4}]
    }

    assert normalize_contribution_totals(queries, cache_values) == ([0], 1)
    assert page_rule["options"]["window_row_limit"] == 4
    assert raw_page_rule["options"]["window_row_limit"] == 4


def test_marked_page_never_gets_all_records_totals() -> None:
    queries = [
        _query(post_processing=[_contribution(10)]),
        _query(post_processing=[_contribution()]),
        _query(columns=[], row_limit=0),  # all records
    ]

    assert normalize_contribution_totals(queries, {"queries": []}) == ([1], 2)


def test_all_records_wiring_is_unchanged() -> None:
    queries = [
        _query(post_processing=[_contribution()]),
        _query(columns=[], row_limit=0),
    ]
    cache_values: dict[str, Any] = {"queries": [{}, {"row_limit": 0}]}

    assert normalize_contribution_totals(queries, cache_values) == ([0], 1)
    assert queries[1].row_limit is None
    assert cache_values["queries"][1]["row_limit"] is None


# --- reduction ------------------------------------------------------------


def test_window_totals_sum_nullable_object_integers() -> None:
    """Semantic views hand back nullable integers as Python objects."""
    df = pd.DataFrame(
        {"d": ["a", "b", "c"], "m": pd.Series([40, None, 25], dtype=object)}
    )

    totals = window_totals_frame(df, ["m"])

    assert totals.to_dict("records") == [{"m": 65}]


def test_window_totals_sum_decimals_and_numeric_strings() -> None:
    df = pd.DataFrame(
        {
            "m": [Decimal("1.5"), Decimal("2.5"), None],
            "n": ["3", "4", None],  # e.g. ClickHouse SUM() results
        }
    )

    totals = window_totals_frame(df, ["m", "n"]).iloc[0].to_dict()

    assert totals == {"m": 4.0, "n": 7}


def test_window_totals_of_an_empty_or_all_null_window_are_zero() -> None:
    empty = pd.DataFrame({"m": pd.Series([], dtype=object)})
    nulls = pd.DataFrame({"m": [None, None]})

    assert window_totals_frame(empty, ["m"]).iloc[0]["m"] == 0
    assert window_totals_frame(nulls, ["m"]).iloc[0]["m"] == 0


def test_window_totals_refuse_a_missing_metric() -> None:
    with pytest.raises(QueryObjectValidationError, match="m2"):
        window_totals_frame(pd.DataFrame({"m": [1]}), ["m", "m2"])


def test_window_totals_refuse_a_non_numeric_metric() -> None:
    with pytest.raises(QueryObjectValidationError, match="m"):
        window_totals_frame(pd.DataFrame({"m": ["x", "y"]}), ["m"])


# --- routing per datasource -------------------------------------------------


def _processor(datasource: Any) -> QueryContextProcessor:
    context = MagicMock()
    context.datasource = datasource
    context.client_id = None
    return QueryContextProcessor(cast(QueryContext, context))


def _window_query(datasource: Any, row_limit: int = 10, **kwargs: Any) -> QueryObject:
    if isinstance(datasource, MagicMock):
        datasource.verbose_map = {}
    return QueryObject(
        datasource=datasource,
        columns=["d"],
        metrics=["m"],
        orderby=[("m", False)],
        row_limit=row_limit,
        is_window_totals=True,
        **kwargs,
    )


def _result(df: pd.DataFrame) -> QueryResult:
    return QueryResult(
        df=df, query="", duration=timedelta(0), status=QueryStatus.SUCCESS
    )


def test_sql_datasource_sums_natively(app_context: None) -> None:
    from superset.connectors.sqla.models import SqlaTable

    datasource = MagicMock(spec=SqlaTable)
    datasource.get_query_result.return_value = _result(pd.DataFrame({"m": [130]}))
    query = _window_query(datasource)

    result = _processor(datasource).get_query_result(query)

    sent: QueryObject = datasource.get_query_result.call_args.args[0]
    assert sent.is_window_totals is True
    assert result.df.to_dict("records") == [{"m": 130}]


def test_sql_window_sums_a_saved_metric_with_a_label(app_context: None) -> None:
    """The result names the metric's column by its name, not by its label."""
    from superset.connectors.sqla.models import SqlaTable

    datasource = MagicMock(spec=SqlaTable)
    datasource.get_query_result.return_value = _result(pd.DataFrame({"m": [130]}))
    query = _window_query(datasource)
    datasource.verbose_map = {"m": "Total sales"}

    result = _processor(datasource).get_query_result(query)

    assert result.df.to_dict("records") == [{"m": 130}]


def test_other_datasources_read_the_window_and_sum_it(app_context: None) -> None:
    datasource = MagicMock()  # not a SQL datasource: no native window sum
    datasource.get_query_result.return_value = _result(
        pd.DataFrame({"d": ["a", "b"], "m": pd.Series([40, None], dtype=object)})
    )
    query = _window_query(datasource)

    result = _processor(datasource).get_query_result(query)

    sent: QueryObject = datasource.get_query_result.call_args.args[0]
    assert sent.is_window_totals is False  # an ordinary limited table read
    assert (sent.row_limit, sent.row_offset) == (10, 0)
    assert query.is_window_totals is True  # the request itself is untouched
    assert result.df.to_dict("records") == [{"m": 40}]


@pytest.mark.parametrize("sql", [True, False], ids=["sql", "semantic"])
def test_time_comparison_is_refused(app_context: None, sql: bool) -> None:
    """Offset metrics are joined per group after the query: SQL cannot sum
    them, and a read of the window would depend on unreliable truncation
    signals, so the combination is refused rather than approximated."""
    from superset.connectors.sqla.models import SqlaTable

    datasource = MagicMock(spec=SqlaTable) if sql else MagicMock()
    query = _window_query(datasource, time_offsets=["1 year ago"])

    with pytest.raises(QueryObjectValidationError, match="time comparison"):
        _processor(datasource).get_query_result(query)

    datasource.get_query_result.assert_not_called()


def test_rollups_are_refused(app_context: None) -> None:
    datasource = MagicMock()

    with pytest.raises(QueryObjectValidationError, match="rollups"):
        _processor(datasource).get_query_result(
            _window_query(datasource, grouping_sets=[["d"], []])
        )


def test_window_read_selects_its_ordering_but_sums_only_its_metrics(
    app_context: None,
) -> None:
    """A page ordered by another metric reads the same rows; that metric (here
    a date) is selected for the ordering and never summed."""
    datasource = MagicMock()
    datasource.get_query_result.return_value = _result(
        pd.DataFrame(
            {"d": ["a", "b"], "m": [3, 4], "last_day": ["2024-01-02", "2024-01-01"]}
        )
    )
    query = _window_query(datasource)
    query.orderby = [("last_day", False)]

    result = _processor(datasource).get_query_result(query)

    sent: QueryObject = datasource.get_query_result.call_args.args[0]
    assert sent.metrics == ["m", "last_day"]
    assert query.metrics == ["m"]
    assert result.df.to_dict("records") == [{"m": 7}]


def test_window_read_sorted_by_a_time_grained_axis_adds_no_metric(
    app_context: None,
) -> None:
    """A semantic table's time-grained axis is an ad hoc column named after its
    dimension; sorting by it must not turn the dimension into a metric."""
    datasource = MagicMock()
    datasource.get_query_result.return_value = _result(
        pd.DataFrame({"order_date": ["2024-01-01"], "m": [3]})
    )
    query = _window_query(datasource)
    query.columns = [
        cast(
            Any,
            {
                "label": "order_date",
                "sqlExpression": "order_date",
                "columnType": "BASE_AXIS",
                "timeGrain": "P1D",
                "expressionType": "SQL",
                "isColumnReference": True,
            },
        )
    ]
    query.orderby = [("order_date", True)]

    _processor(datasource).get_query_result(query)

    assert datasource.get_query_result.call_args.args[0].metrics == ["m"]


def test_empty_window_sums_to_zero(app_context: None) -> None:
    datasource = MagicMock()
    datasource.get_query_result.return_value = _result(pd.DataFrame())

    result = _processor(datasource).get_query_result(_window_query(datasource))

    assert result.df.to_dict("records") == [{"m": 0}]


def test_window_read_is_bounded(app_context: None) -> None:
    datasource = MagicMock()
    limit = current_app.config["SQL_MAX_ROW"]

    with pytest.raises(QueryObjectValidationError, match="row limit"):
        _processor(datasource).get_query_result(
            _window_query(datasource, row_limit=limit + 1)
        )

    datasource.get_query_result.assert_not_called()


def test_incomplete_provider_result_propagates(app_context: None) -> None:
    """A provider that cannot return the whole window says so by raising."""
    from superset.exceptions import SemanticResultCompletenessError

    datasource = MagicMock()
    datasource.get_query_result.side_effect = SemanticResultCompletenessError(
        "incomplete"
    )

    with pytest.raises(SemanticResultCompletenessError):
        _processor(datasource).get_query_result(_window_query(datasource))


def test_failed_window_read_is_returned_unsummed(app_context: None) -> None:
    datasource = MagicMock()
    failed = QueryResult(
        df=pd.DataFrame(),
        query="",
        duration=timedelta(0),
        status=QueryStatus.FAILED,
        error_message="boom",
    )
    datasource.get_query_result.return_value = failed

    assert _processor(datasource).get_query_result(_window_query(datasource)) is failed


def test_semantic_view_window_with_nullable_integers(app_context: None) -> None:
    """A fake provider returns nullable integers; the window still sums them."""
    view = SemanticView()
    provider_rows = pa.table({"d": ["a", "b", "c"], "m": pa.array([40, None, 25])})

    def fake_provider(query: QueryObject) -> QueryResult:
        assert query.is_window_totals is False
        assert (query.row_limit, query.row_offset, query.post_processing) == (10, 0, [])
        return map_semantic_result_to_query_result(
            SemanticResult(requests=[], results=provider_rows),
            cast(ValidatedQueryObject, query),
            timedelta(0),
            _ViewMetadata(metrics=(), dimensions=()),
        )

    with (
        patch("superset.semantic_layers.models.get_results", side_effect=fake_provider),
        patch("superset.security_manager.raise_for_unsupported_guest_rls"),
    ):
        result = _processor(view).get_query_result(_window_query(view))

    assert result.df.to_dict("records") == [{"m": 65}]


# --- the window reads the page's groups ------------------------------------

# Two facts behind one view: units are recorded for A, B and C, revenue for B,
# C and D. Which regions a read returns depends on the metrics it selects.
UNITS = {"A": 1, "B": 2, "C": 3}
REVENUE = {"B": 10, "C": 20, "D": 30}


def _two_fact_provider(query: QueryObject) -> QueryResult:
    """Return the regions the selected metrics have rows for, ordered by
    region and limited like the query."""
    facts = {"units": UNITS, "revenue": REVENUE}
    selected = [name for name in query.metric_names if name in facts]
    regions = sorted({region for name in selected for region in facts[name]})
    regions = regions[: query.row_limit] if query.row_limit else regions
    columns: dict[str, Any] = {"region": regions}
    for name in query.metric_names:
        values = facts.get(name, {})
        columns[name] = [values.get(region) for region in regions]
    return _result(pd.DataFrame(columns))


def _paged_context(datasource: Any, page_metrics: list[str]) -> QueryContext:
    """One page of a chart over ``page_metrics`` with "Row limit" percentages
    of revenue (row limit 3, page size 2), and its window-totals query."""
    from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType

    datasource.verbose_map = {}
    page_rule = {
        "operation": "contribution",
        "options": {
            "columns": ["revenue"],
            "rename_columns": ["%revenue"],
            "window_row_limit": 3,
        },
    }
    shared = {
        "datasource": datasource,
        "columns": ["region"],
        "orderby": [("region", True)],
    }
    page = QueryObject(
        metrics=list[Any](page_metrics),
        row_limit=2,
        post_processing=[page_rule],
        **shared,
    )
    window = QueryObject(
        metrics=["revenue"], row_limit=3, is_window_totals=True, **shared
    )
    return QueryContext(
        datasource=datasource,
        queries=[page, window],
        slice_=None,
        form_data=None,
        result_type=ChartDataResultType.FULL,
        result_format=ChartDataResultFormat.JSON,
        cache_values={"queries": [page.to_dict(), window.to_dict()]},
    )


def test_semantic_window_reads_the_page_groups(app_context: None) -> None:
    """The page shows A, B and C, so revenue's share is over A, B and C
    (10 + 20 = 30). A read of revenue alone would sum B, C and D (60)."""
    datasource = MagicMock()  # not a SQL datasource: the window is read
    datasource.get_query_result.side_effect = _two_fact_provider
    context = _paged_context(datasource, ["units", "revenue"])
    window = context.queries[1]

    result = context._processor.get_query_result(window)

    sent: QueryObject = datasource.get_query_result.call_args.args[0]
    # The page's request: its metrics, in its order.
    assert sent.metric_names == ["units", "revenue"]
    assert result.df["revenue"].tolist() == [30]
    # The cache key covers what is read: the window's cache entry selects the
    # page's metrics too.
    assert context.cache_values["queries"][1]["metrics"] == ["units", "revenue"]


def test_semantic_page_shares_are_over_its_own_groups(app_context: None) -> None:
    """End to end: the page's revenue shares divide by the window it shows."""
    from superset.utils.pandas_postprocessing import contribution

    datasource = MagicMock()
    datasource.get_query_result.side_effect = _two_fact_provider
    context = _paged_context(datasource, ["units", "revenue"])
    page = context.queries[0]

    window = context._processor.get_query_result(context.queries[1]).df
    totals = {column: window[column].sum() for column in window.columns}
    # The first page: A and B.
    shares = contribution(
        pd.DataFrame({"units": [1, 2], "revenue": [None, 10]}),
        **page.post_processing[0]["options"],
        contribution_totals=totals,
    )

    assert shares["%revenue"].tolist() == [0, pytest.approx(1 / 3)]


def test_semantic_window_refuses_a_missing_percentage_column(
    app_context: None,
) -> None:
    """Every metric of the window was asked for, so a provider that leaves
    one out is refused, as for a SQL window."""

    def provider(query: QueryObject) -> QueryResult:
        result = _two_fact_provider(query)
        result.df = result.df.drop(columns=["revenue"])
        return result

    datasource = MagicMock()
    datasource.get_query_result.side_effect = provider
    context = _paged_context(datasource, ["units", "revenue"])

    with pytest.raises(QueryObjectValidationError, match="no revenue column"):
        context._processor.get_query_result(context.queries[1])


def test_semantic_window_skips_page_metrics_it_cannot_sum(
    app_context: None,
) -> None:
    """A page metric that is not a percentage is read for the groups only; one
    that is not a number (here a date) does not stop the totals."""

    def provider(query: QueryObject) -> QueryResult:
        result = _two_fact_provider(query)
        result.df["last_day"] = "2024-01-01"
        return result

    datasource = MagicMock()
    datasource.get_query_result.side_effect = provider
    context = _paged_context(datasource, ["units", "revenue", "last_day"])

    result = context._processor.get_query_result(context.queries[1])

    assert result.df.to_dict("records") == [{"revenue": 30, "units": 6}]


def test_sql_window_keeps_its_own_metrics(app_context: None) -> None:
    """A SQL query's groups do not depend on its metrics, so the native sum
    keeps selecting the percentage metrics only."""
    from superset.connectors.sqla.models import SqlaTable

    context = _paged_context(MagicMock(spec=SqlaTable), ["units", "revenue"])

    assert context.queries[1].metric_names == ["revenue"]
    assert context.cache_values["queries"][1]["metrics"] == ["revenue"]


def _two_pages(
    first_metrics: list[Any],
    second_metrics: list[Any],
    verbose_map: dict[str, str] | None = None,
) -> tuple[list[QueryObject], dict[str, Any]]:
    """Two pages over one window on ``revenue``, and their cache values."""
    datasource = MagicMock()
    datasource.verbose_map = verbose_map or {}
    shared: dict[str, Any] = {"datasource": datasource, "columns": ["region"]}
    queries = [
        QueryObject(
            metrics=metrics,
            row_limit=2,
            post_processing=[_contribution(3)],
            **shared,
        )
        for metrics in (first_metrics, second_metrics)
    ]
    queries.append(
        QueryObject(metrics=["revenue"], row_limit=3, is_window_totals=True, **shared)
    )
    return queries, {"queries": [query.to_dict() for query in queries]}


@pytest.mark.parametrize(
    "first_metrics, second_metrics",
    [
        (["units", "revenue"], ["cost", "revenue"]),
        (["cost", "revenue"], ["units", "revenue"]),
    ],
)
def test_semantic_window_refuses_pages_with_different_metrics(
    app_context: None, first_metrics: list[str], second_metrics: list[str]
) -> None:
    """One window serves every page of a request. On a semantic view its
    groups depend on the metrics it selects, so pages that select different
    metrics cannot share it: whichever page's metrics it took, another page's
    shares would come from the wrong groups. Refused in either page order."""
    queries, cache_values = _two_pages(first_metrics, second_metrics)

    with pytest.raises(QueryObjectValidationError, match="same metrics"):
        normalize_contribution_totals(queries, cache_values, select_page_metrics=True)


def _sql_metric(expression: str) -> dict[str, Any]:
    return {"expressionType": "SQL", "sqlExpression": expression, "label": "revenue"}


@pytest.mark.parametrize(
    "first_metric, second_metric, verbose_map",
    [
        pytest.param(
            _sql_metric("SUM(revenue)"), _sql_metric("AVG(revenue)"), {}, id="adhoc"
        ),
        pytest.param(
            "rev_a", "rev_b", {"rev_a": "Revenue", "rev_b": "Revenue"}, id="verbose"
        ),
    ],
)
def test_semantic_window_refuses_different_metrics_under_one_label(
    app_context: None,
    first_metric: Any,
    second_metric: Any,
    verbose_map: dict[str, str],
) -> None:
    """Pages are compared by what their metrics are, not by how they are
    labeled: two metrics that share a label are still different metrics."""
    queries, cache_values = _two_pages([first_metric], [second_metric], verbose_map)
    assert queries[0].metric_names == queries[1].metric_names

    with pytest.raises(QueryObjectValidationError, match="same metrics"):
        normalize_contribution_totals(queries, cache_values, select_page_metrics=True)


def test_semantic_window_serves_pages_with_the_same_adhoc_metric(
    app_context: None,
) -> None:
    """The order of an ad-hoc metric's keys is not part of its definition."""
    metric = _sql_metric("SUM(revenue)")
    queries, cache_values = _two_pages([metric], [dict(reversed(metric.items()))])

    assert normalize_contribution_totals(
        queries, cache_values, select_page_metrics=True
    ) == ([0, 1], 2)


@pytest.mark.parametrize("run_async", [False, True], ids=["sync", "async"])
def test_chart_data_returns_400_for_pages_with_different_metrics(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    run_async: bool,
) -> None:
    """The refusal reaches an API caller as a 400, before a query runs or an
    async task is submitted."""
    provider = MagicMock(spec=ProviderView)
    provider.features = frozenset()
    provider.get_dimensions.return_value = set()
    provider.get_metrics.return_value = set()
    mocker.patch.object(
        SemanticView, "implementation", new_callable=PropertyMock, return_value=provider
    )
    mocker.patch(
        "superset.common.query_context_factory.DatasourceDAO.get_datasource",
        return_value=SemanticView(id=7, name="Sales", configuration="{}"),
    )
    mocker.patch.object(ChartDataRestApi, "_should_run_async", return_value=run_async)
    submit = mocker.patch.object(ChartDataRestApi, "_run_async")
    run = mocker.patch.object(ChartDataRestApi, "_get_data_response")
    page = {
        "columns": ["region"],
        "row_limit": 2,
        "post_processing": [_contribution(3)],
    }

    response = client.post(
        "/api/v1/chart/data",
        json={
            "datasource": {"id": 7, "type": "semantic_view"},
            "queries": [
                {**page, "metrics": ["units", "revenue"]},
                {**page, "metrics": ["cost", "revenue"]},
                {
                    "columns": ["region"],
                    "metrics": ["revenue"],
                    "row_limit": 3,
                    "is_window_totals": True,
                },
            ],
            "result_format": "json",
            "result_type": "full",
        },
    )

    assert response.status_code == 400
    assert "to select the same metrics" in response.get_json()["message"]
    submit.assert_not_called()
    run.assert_not_called()


def test_semantic_window_serves_pages_with_the_same_metrics(
    app_context: None,
) -> None:
    """Pages that select the same metrics share one window, which selects
    them. Normalization runs more than once per request and gives the same
    window each time."""
    queries, cache_values = _two_pages(["units", "revenue"], ["revenue", "units"])
    first, second, window = queries

    for _ in range(2):
        assert normalize_contribution_totals(
            queries, cache_values, select_page_metrics=True
        ) == ([0, 1], 2)
        assert window.metric_names == ["revenue", "units"]
        assert cache_values["queries"][2]["metrics"] == ["revenue", "units"]

    # The pages themselves are untouched.
    assert first.metric_names == ["units", "revenue"]
    assert second.metric_names == ["revenue", "units"]


def test_sql_window_serves_pages_with_different_metrics(app_context: None) -> None:
    """A SQL window's groups do not depend on the metrics it selects, so pages
    with different metrics still share it, and it keeps its own metrics."""
    queries, cache_values = _two_pages(["units", "revenue"], ["cost", "revenue"])

    assert normalize_contribution_totals(queries, cache_values) == ([0, 1], 2)
    assert queries[2].metric_names == ["revenue"]


# --- page cache keys --------------------------------------------------------


def _page_and_window(
    window_metrics: list[Any],
    page_metrics: list[Any] | None = None,
) -> tuple[list[QueryObject], dict[str, Any]]:
    """One page of revenue shares over a window on ``window_metrics``, and
    their cache values."""
    datasource = MagicMock()
    datasource.uid = "1__table"
    datasource.database = None
    datasource.verbose_map = {}
    shared: dict[str, Any] = {"datasource": datasource, "columns": ["region"]}
    queries = [
        QueryObject(
            metrics=list(page_metrics or ["units", "revenue"]),
            row_limit=2,
            post_processing=[_contribution(3)],
            **shared,
        ),
        QueryObject(
            metrics=list(window_metrics), row_limit=3, is_window_totals=True, **shared
        ),
    ]
    # Copies, as from a request's JSON: the query and its cache values entry
    # each need the page's window.
    return queries, {"queries": [copy.deepcopy(query.to_dict()) for query in queries]}


def _page_keys(window_metrics: list[Any], select_page_metrics: bool) -> tuple[str, str]:
    """The page's cache key, from its ``QueryObject`` and from its cache values
    entry, once normalized."""
    queries, cache_values = _page_and_window(window_metrics)
    normalize_contribution_totals(queries, cache_values, select_page_metrics)
    raw_page = QueryObject(
        datasource=queries[0].datasource, **cache_values["queries"][0]
    )
    return queries[0].cache_key(), raw_page.cache_key()


@pytest.mark.parametrize("select_page_metrics", [False, True], ids=["sql", "semantic"])
def test_page_cache_key_names_the_window_metrics(
    app_context: None, select_page_metrics: bool
) -> None:
    """The page's shares divide by the window's sums, so two requests whose
    pages differ only in the window's metrics must not share a cached page."""
    revenue = _page_keys(["revenue"], select_page_metrics)
    revenue_and_cost = _page_keys(["revenue", "cost"], select_page_metrics)

    assert revenue[0] != revenue_and_cost[0]
    assert revenue[1] != revenue_and_cost[1]


def test_page_cache_key_names_window_metrics_by_definition(
    app_context: None,
) -> None:
    """Two window metrics with one label are still different metrics. (A
    semantic view's window selects the page's metric under that label instead,
    so there the two windows are the same.)"""
    assert _page_keys([_sql_metric("SUM(revenue)")], False) != (
        _page_keys([_sql_metric("AVG(revenue)")], False)
    )


def test_semantic_page_cache_key_ignores_percentage_metric_order(
    app_context: None,
) -> None:
    """A semantic view's window selects the page's metrics first, in the page's
    order. A request that only lists its percentage metrics in another order
    gives the same window, so the page's key is the same."""
    assert _page_keys(["revenue", "cost"], True) == _page_keys(
        ["cost", "revenue"], True
    )


def test_sql_page_cache_key_names_the_window_metric_order(
    app_context: None, mocker: MockerFixture
) -> None:
    """A series limit with no metric of its own ranks the groups by the query's
    first metric. Two windows on the same metrics in another order then keep
    other groups and sum other totals, so their pages must not share a key."""
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.is_guest_user",
        return_value=False,
    )
    dataset = SqlaTable(
        id=1,
        table_name="sales",
        columns=[TableColumn(column_name="region", type="TEXT")],
        metrics=[
            SqlMetric(metric_name="revenue", expression="SUM(revenue)"),
            SqlMetric(metric_name="cost", expression="SUM(cost)"),
        ],
        database=Database(id=1, database_name="sales", sqlalchemy_uri="sqlite://"),
    )

    def revenue_total_and_page_keys(metrics: list[Any]) -> tuple[float, str, str]:
        shared: dict[str, Any] = {"datasource": dataset, "columns": ["region"]}
        queries = [
            QueryObject(
                metrics=["revenue"],
                row_limit=2,
                post_processing=[_contribution(10)],
                **shared,
            ),
            QueryObject(
                metrics=metrics,
                row_limit=10,
                series_columns=["region"],
                series_limit=2,
                is_window_totals=True,
                **shared,
            ),
        ]
        cache_values: dict[str, Any] = {
            "queries": [copy.deepcopy(query.to_dict()) for query in queries]
        }
        normalize_contribution_totals(queries, cache_values)
        sql = dataset.get_query_str_extended(queries[1].to_dict()).sql
        with closing(sqlite3.connect(":memory:")) as con:
            con.execute("CREATE TABLE sales (region TEXT, revenue REAL, cost REAL)")
            con.executemany(
                "INSERT INTO sales VALUES (?, ?, ?)",
                [("a", 40, 1), ("b", 30, 2), ("c", 10, 50), ("d", 5, 60)],
            )
            window = pd.read_sql_query(sql, con)
        raw_page = QueryObject(datasource=dataset, **cache_values["queries"][0])
        return window["revenue"].sum(), queries[0].cache_key(), raw_page.cache_key()

    by_revenue = revenue_total_and_page_keys(["revenue", "cost"])
    by_cost = revenue_total_and_page_keys(["cost", "revenue"])

    # The top two regions by revenue, then by cost.
    assert (by_revenue[0], by_cost[0]) == (70, 15)
    assert by_revenue[1] != by_cost[1]
    assert by_revenue[2] != by_cost[2]


@pytest.mark.parametrize("select_page_metrics", [False, True], ids=["sql", "semantic"])
def test_page_cache_key_is_stable_across_normalizations(
    app_context: None, select_page_metrics: bool
) -> None:
    """Normalization runs more than once per request; the page's key is the
    same after each run, on the query and in its cache values."""
    queries, cache_values = _page_and_window(["revenue", "cost"])
    keys = []
    for _ in range(3):
        normalize_contribution_totals(queries, cache_values, select_page_metrics)
        keys.append(
            (
                queries[0].cache_key(),
                json.dumps(cache_values["queries"][0], sort_keys=True, default=str),
            )
        )

    assert keys[0] == keys[1] == keys[2]


def test_page_without_a_window_keeps_its_rule() -> None:
    """Only pages that declare a window are given the window's metrics: an
    "All records" chart's contribution rule, and so its key, is unchanged."""
    rule = _contribution()
    queries = [
        _query(post_processing=[rule]),
        _query(columns=[], row_limit=0),  # all records
    ]

    normalize_contribution_totals(queries, {"queries": []})

    assert rule == _contribution()


def test_contribution_accepts_the_window_metrics_option() -> None:
    """The option is part of the page's key only: the shares are the same."""
    from superset.utils.pandas_postprocessing import contribution

    df = pd.DataFrame({"m": [1.0, 3.0]})
    options = {
        "columns": ["m"],
        "rename_columns": ["%m"],
        "contribution_totals": {"m": 8.0},
        "window_row_limit": 3,
    }

    with_metrics = contribution(df, **options, window_metrics=["m", "n"])

    pd.testing.assert_frame_equal(with_metrics, contribution(df, **options))
    assert with_metrics["%m"].tolist() == [0.125, 0.375]


@pytest.mark.parametrize("sql", [True, False], ids=["sql", "semantic"])
def test_chart_data_page_keys_differ_by_window_metrics(
    app_context: None, mocker: MockerFixture, sql: bool
) -> None:
    """Through ``QueryContext``, which normalizes on construction, and the
    processor's cache key, which keys the cached page."""
    from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
    from superset.connectors.sqla.models import SqlaTable

    mocker.patch(
        "superset.common.query_context_processor.security_manager.get_rls_cache_key",
        return_value=[],
    )

    def page_key(window_metrics: list[str]) -> str | None:
        datasource = MagicMock(spec=SqlaTable) if sql else MagicMock()
        datasource.uid = "1__table"
        datasource.database = None
        datasource.changed_on = None
        datasource.verbose_map = {}
        datasource.get_extra_cache_keys.return_value = []
        queries, cache_values = _page_and_window(window_metrics)
        for query in queries:
            query.datasource = datasource
        context = QueryContext(
            datasource=datasource,
            queries=queries,
            slice_=None,
            form_data=None,
            result_type=ChartDataResultType.FULL,
            result_format=ChartDataResultFormat.JSON,
            cache_values=cache_values,
        )
        return context.query_cache_key(context.queries[0])

    assert page_key(["revenue"]) != page_key(["revenue", "cost"])
