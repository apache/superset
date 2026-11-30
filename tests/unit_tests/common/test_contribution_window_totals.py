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

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pandas as pd
import pyarrow as pa
import pytest
from flask import current_app, g
from superset_core.semantic_layers.types import SemanticResult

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


def test_page_marked_for_another_window_gets_no_totals() -> None:
    queries = [
        _query(row_limit=2, post_processing=[_contribution(6)]),
        _query(row_limit=4, is_window_totals=True),
    ]

    assert normalize_contribution_totals(queries, {"queries": []}) == ([], 1)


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


def test_sql_with_time_comparison_reads_the_window(app_context: None) -> None:
    """Offset metrics are joined per group, so they cannot be summed in SQL."""
    from superset.connectors.sqla.models import SqlaTable

    datasource = MagicMock(spec=SqlaTable)
    datasource.get_query_result.return_value = _result(
        pd.DataFrame({"d": ["a", "b"], "m": [1, 2], "m__1 year ago": [3, None]})
    )
    query = _window_query(datasource, time_offsets=["1 year ago"])

    result = _processor(datasource).get_query_result(query)

    assert datasource.get_query_result.call_args.args[0].is_window_totals is False
    assert result.df.to_dict("records") == [{"m": 3, "m__1 year ago": 3.0}]


def test_window_read_is_bounded(app_context: None) -> None:
    datasource = MagicMock()
    limit = current_app.config["SQL_MAX_ROW"]

    with pytest.raises(QueryObjectValidationError, match="row limit"):
        _processor(datasource).get_query_result(
            _window_query(datasource, row_limit=limit + 1)
        )

    datasource.get_query_result.assert_not_called()


def test_truncated_window_is_refused(app_context: None) -> None:
    datasource = MagicMock()

    def truncated_read(query: QueryObject) -> QueryResult:
        g.bq_memory_limited = True
        return _result(pd.DataFrame({"d": ["a"], "m": [1]}))

    datasource.get_query_result.side_effect = truncated_read

    with pytest.raises(QueryObjectValidationError, match="truncated"):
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
