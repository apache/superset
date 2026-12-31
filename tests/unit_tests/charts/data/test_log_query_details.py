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
"""Cache and query details logged on ChartDataRestApi.data event rows."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import current_app
from flask_caching import Cache
from sqlalchemy.orm.session import Session

from superset import security_manager
from superset.charts.data.api import ChartDataRestApi
from superset.charts.schemas import ChartDataQueryContextSchema
from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.commands.chart.exceptions import ChartDataCacheLoadError
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.chart_data_timing import (
    cache_age_seconds,
    ChartDataExecutionResult,
    datasource_engine,
    QueryDataResult,
    QueryTiming,
)
from superset.common.query_context_factory import QueryContextFactory
from superset.common.utils.query_cache_manager import QueryCacheManager
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.constants import CacheRegion
from superset.models.core import Database
from superset.utils import json
from superset.utils.dates import naive_utcnow

LOG_KEYS = {"db_engine", "cache_age_s", "row_count", "query_ms"}


def _logged(log: MagicMock) -> dict[str, Any]:
    logged: dict[str, Any] = {}
    for call in log.call_args_list:
        logged.update(call.kwargs)
    return logged


# Requests run through the real query context, processor and result cache.

SALES = [("A", 40), ("B", 30), ("C", 25), ("D", 20)]


@pytest.fixture
def table(session: Session, tmp_path: Path) -> SqlaTable:
    path = tmp_path / "sales.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE sales (region TEXT, revenue INTEGER)")
    connection.executemany("INSERT INTO sales VALUES (?, ?)", SALES)
    connection.commit()
    connection.close()

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = Database(database_name="db", sqlalchemy_uri=f"sqlite:///{path}")
    sqla_table = SqlaTable(
        table_name="sales",
        database=database,
        columns=[
            TableColumn(column_name="region", type="TEXT", groupby=True),
            TableColumn(column_name="revenue", type="INTEGER"),
        ],
        metrics=[SqlMetric(metric_name="revenue_sum", expression="SUM(revenue)")],
    )
    session.add(database)
    session.add(sqla_table)
    session.flush()
    # ``changed_on`` is part of the cache key; pin it so requests share entries.
    sqla_table.changed_on = datetime(2024, 1, 1)
    session.flush()
    return sqla_table


@pytest.fixture
def data_cache(app_context: None) -> Iterator[Cache]:
    """A working result cache, which the unit-test app otherwise disables."""
    cache = Cache()
    cache.init_app(current_app, config={"CACHE_TYPE": "SimpleCache"})
    with patch.dict(
        "superset.common.utils.query_cache_manager._cache",
        {CacheRegion.DATA: cache},
    ):
        yield cache


GROUPED = {"columns": ["region"], "metrics": ["revenue_sum"]}


def _command(table: SqlaTable, queries: list[dict[str, Any]]) -> ChartDataCommand:
    schema = ChartDataQueryContextSchema()
    schema.query_context_factory = QueryContextFactory()
    query_context = schema.load(
        {
            "datasource": {"id": table.id, "type": "table"},
            "queries": queries,
            "result_format": ChartDataResultFormat.JSON.value,
            "result_type": ChartDataResultType.FULL.value,
        }
    )
    return ChartDataCommand(query_context)


def _request(table: SqlaTable, queries: list[dict[str, Any]]) -> tuple[Any, Any]:
    """Run one synchronous chart data request; return its log fields and body."""
    api = ChartDataRestApi()
    log: MagicMock = MagicMock()
    with (
        current_app.test_request_context("/api/v1/chart/data"),
        # The response redaction checks "can view query on Dashboard" for the
        # requesting user, and these requests run without one.
        patch.object(
            security_manager,
            "can_access",
            side_effect=lambda permission, view: (
                (permission, view) == ("can_view_query", "Dashboard")
            ),
        ),
    ):
        response = ChartDataRestApi._get_data_response.__wrapped__(
            api, _command(table, queries), add_extra_log_payload=log
        )
    return _logged(log), json.loads(response.data)


def test_real_request_logs_a_miss_then_a_hit(
    table: SqlaTable, data_cache: Cache
) -> None:
    miss, miss_body = _request(table, [GROUPED])
    assert miss["is_cached"] == [None]
    assert miss["db_engine"] == "sqlite"
    assert miss["cache_age_s"] == [None]
    assert miss["row_count"] == [len(SALES)]
    assert isinstance(miss["query_ms"][0], float)

    hit, hit_body = _request(table, [GROUPED])
    assert hit["is_cached"] == [True]
    assert hit["db_engine"] == "sqlite"
    # ``cached_dttm`` has whole seconds, so a fresh entry is 0 or 1 second old.
    assert hit["cache_age_s"][0] in (0, 1)
    assert hit["row_count"] == [len(SALES)]
    assert hit["query_ms"] == [None]

    # The fields are log-only.
    for body in (miss_body, hit_body):
        assert all(LOG_KEYS.isdisjoint(query) for query in body["result"])
    json.dumps(hit)


def test_logging_does_not_change_the_response(
    table: SqlaTable, data_cache: Cache
) -> None:
    _request(table, [GROUPED])  # warm the cache, so both reads are identical hits

    logged, with_logging = _request(table, [GROUPED])
    with patch.object(ChartDataRestApi, "_log_query_details"):
        _, without_logging = _request(table, [GROUPED])

    assert LOG_KEYS <= set(logged)
    assert with_logging == without_logging


def test_all_records_totals_query_uses_the_result_cache(
    table: SqlaTable, data_cache: Cache
) -> None:
    """
    Totals populate the shared result cache before the chart queries run.
    Their later read is a cache hit, including on the first request.
    """
    contribution = {
        **GROUPED,
        "post_processing": [
            {
                "operation": "contribution",
                "options": {
                    "columns": ["revenue_sum"],
                    "rename_columns": ["%revenue_sum"],
                },
            }
        ],
    }
    totals = {"columns": [], "metrics": ["revenue_sum"]}

    cold, _ = _request(table, [contribution, totals])
    assert cold["is_cached"] == [None, True]
    assert isinstance(cold["query_ms"][0], float)
    assert cold["query_ms"][1] is None

    get_query_result = SqlaTable.get_query_result
    with patch.object(
        SqlaTable, "get_query_result", autospec=True, side_effect=get_query_result
    ) as spy:
        cached, _ = _request(table, [contribution, totals])

    assert cached["is_cached"] == [True, True]
    assert cached["query_ms"] == [None, None]
    assert cached["row_count"] == [len(SALES), 1]
    spy.assert_not_called()


def test_all_records_totals_refresh_on_page_miss(
    table: SqlaTable, data_cache: Cache
) -> None:
    """
    A cached all-records totals entry refreshes when a dependent page misses
    the result cache, while a fully cached page still skips database reads.
    """

    def paged_queries(offset: int) -> list[dict[str, Any]]:
        return [
            {
                **GROUPED,
                "orderby": [("region", True)],
                "row_limit": 1,
                "row_offset": offset,
                "post_processing": [
                    {
                        "operation": "contribution",
                        "options": {
                            "columns": ["revenue_sum"],
                            "rename_columns": ["%revenue_sum"],
                        },
                    }
                ],
            },
            {"columns": [], "metrics": ["revenue_sum"]},
        ]

    _, cold_body = _request(table, paged_queries(0))
    page_one = cold_body["result"][0]["data"][0]
    assert page_one["region"] == "A"
    assert page_one["revenue_sum"] == 40
    assert page_one["%revenue_sum"] == pytest.approx(40 / 115)
    assert cold_body["result"][1]["data"][0]["revenue_sum"] == 115

    get_query_result = SqlaTable.get_query_result
    with patch.object(
        SqlaTable, "get_query_result", autospec=True, side_effect=get_query_result
    ) as spy:
        cached, cached_body = _request(table, paged_queries(0))
    assert cached["is_cached"] == [True, True]
    assert cached_body["result"][0]["data"][0]["%revenue_sum"] == pytest.approx(
        40 / 115
    )
    spy.assert_not_called()

    connection = sqlite3.connect(
        table.database.sqlalchemy_uri.removeprefix("sqlite:///")
    )
    try:
        connection.execute("INSERT INTO sales VALUES (?, ?)", ("E", 150))
        connection.commit()
    finally:
        connection.close()

    logged, miss_body = _request(table, paged_queries(4))
    page_five = miss_body["result"][0]["data"][0]
    assert page_five["region"] == "E"
    assert page_five["revenue_sum"] == 150
    assert page_five["%revenue_sum"] == pytest.approx(150 / 265)
    assert miss_body["result"][1]["data"][0]["revenue_sum"] == 265
    assert logged["is_cached"] == [None, True]

    with patch.object(
        SqlaTable, "get_query_result", autospec=True, side_effect=get_query_result
    ) as spy:
        reloaded, reloaded_body = _request(table, paged_queries(4))
    assert reloaded["is_cached"] == [True, True]
    assert reloaded_body["result"][0]["data"][0]["%revenue_sum"] == pytest.approx(
        150 / 265
    )
    spy.assert_not_called()

    returned_log, returned_body = _request(table, paged_queries(0))
    returned_page_one = returned_body["result"][0]["data"][0]
    assert returned_page_one["region"] == "A"
    assert returned_page_one["revenue_sum"] == 40
    assert returned_body["result"][1]["data"][0]["revenue_sum"] == 265
    assert returned_page_one["%revenue_sum"] == pytest.approx(40 / 265)
    assert returned_log["is_cached"] == [None, True]

    with patch.object(
        SqlaTable, "get_query_result", autospec=True, side_effect=get_query_result
    ) as spy:
        returned_cached, returned_cached_body = _request(table, paged_queries(0))
    assert returned_cached["is_cached"] == [True, True]
    assert returned_cached_body["result"][0]["data"][0][
        "%revenue_sum"
    ] == pytest.approx(40 / 265)
    spy.assert_not_called()


def test_cached_pages_survive_float_drift_in_the_totals(
    table: SqlaTable, data_cache: Cache
) -> None:
    """A last-digit difference between totals runs doesn't expire cached pages."""
    contribution = {
        "operation": "contribution",
        "options": {
            "columns": ["revenue_sum"],
            "rename_columns": ["%revenue_sum"],
        },
    }
    totals_runs = 0
    get_query_result = SqlaTable.get_query_result

    def drifting(self: SqlaTable, query: Any) -> Any:
        nonlocal totals_runs
        result = get_query_result(self, query)
        if not query.columns:
            totals_runs += 1
            result.df = result.df.astype(float) * (1 + totals_runs * 2.3e-16)
        return result

    def load(offset: int) -> list[bool | None]:
        page = {
            **GROUPED,
            "orderby": [("region", True)],
            "row_limit": 1,
            "row_offset": offset,
            "post_processing": [contribution],
        }
        logged, _ = _request(table, [page, {"columns": [], "metrics": ["revenue_sum"]}])
        return logged["is_cached"]

    with patch.object(
        SqlaTable, "get_query_result", autospec=True, side_effect=drifting
    ):
        assert load(0) == [None, True]
        assert load(1) == [None, True]
        assert totals_runs == 2
        assert load(0) == [True, True]
        assert totals_runs == 2


def test_null_contribution_totals_use_the_frame_sums(
    table: SqlaTable, data_cache: Cache
) -> None:
    """An explicit null means no separate totals, so the frame's sums apply."""
    query = {
        **GROUPED,
        "orderby": [("region", True)],
        "post_processing": [
            {
                "operation": "contribution",
                "options": {
                    "columns": ["revenue_sum"],
                    "rename_columns": ["%revenue_sum"],
                    "contribution_totals": None,
                },
            }
        ],
    }
    _, body = _request(table, [query])
    assert body["result"][0]["data"][0]["%revenue_sum"] == pytest.approx(40 / 115)


def _paged_contribution(offset: int) -> list[dict[str, Any]]:
    """One page of a contribution chart plus its all-records totals query."""
    contribution = {
        "operation": "contribution",
        "options": {"columns": ["revenue_sum"], "rename_columns": ["%revenue_sum"]},
    }
    page = {
        **GROUPED,
        "orderby": [("region", True)],
        "row_limit": 1,
        "row_offset": offset,
        "post_processing": [contribution],
    }
    return [page, {"columns": [], "metrics": ["revenue_sum"]}]


def _write(table: SqlaTable, statement: str) -> None:
    connection = sqlite3.connect(
        table.database.sqlalchemy_uri.removeprefix("sqlite:///")
    )
    try:
        connection.execute(statement)
        connection.commit()
    finally:
        connection.close()


def test_cache_only_read_misses_a_page_computed_against_other_totals(
    table: SqlaTable, data_cache: Cache
) -> None:
    """The async path must not serve shares of totals it no longer holds."""
    _request(table, _paged_contribution(0))
    _write(table, "INSERT INTO sales VALUES ('E', 150)")
    _request(table, _paged_contribution(4))

    with pytest.raises(ChartDataCacheLoadError):
        _command(table, _paged_contribution(0)).execute(force_cached=True)

    _request(table, _paged_contribution(0))
    with patch.object(SqlaTable, "get_query_result") as spy:
        _command(table, _paged_contribution(0)).execute(force_cached=True)
    spy.assert_not_called()


def test_declined_totals_write_keeps_the_response_consistent(
    table: SqlaTable, data_cache: Cache
) -> None:
    """The totals returned are the ones the percentages were computed against."""
    _request(table, _paged_contribution(0))
    _write(table, "INSERT INTO sales VALUES ('E', 150)")
    _request(table, _paged_contribution(4))
    _write(table, "UPDATE sales SET revenue = 200 WHERE region = 'E'")
    store = QueryCacheManager.set

    def decline_totals(**kwargs: Any) -> bool:
        if list(kwargs["value"]["df"].columns) == ["revenue_sum"]:
            return False
        return store(**kwargs)

    with patch.object(QueryCacheManager, "set", side_effect=decline_totals):
        _, body = _request(table, _paged_contribution(0))

    assert body["result"][0]["data"][0]["%revenue_sum"] == pytest.approx(40 / 315)
    assert body["result"][1]["data"][0]["revenue_sum"] == 315


def test_window_totals_query_is_logged_as_a_hit(
    table: SqlaTable, data_cache: Cache
) -> None:
    """
    A window totals query (server-paginated percentages) runs first, to compute
    the totals, and is then read back from the cache in the same request. Its
    log entry describes that read: a hit with no query time.
    """
    page = {
        **GROUPED,
        "row_limit": 2,
        "row_offset": 0,
        "post_processing": [
            {
                "operation": "contribution",
                "options": {
                    "columns": ["revenue_sum"],
                    "rename_columns": ["%revenue_sum"],
                    "window_row_limit": 4,
                },
            }
        ],
    }
    window = {**GROUPED, "row_limit": 4, "row_offset": 0, "is_window_totals": True}

    logged, _ = _request(table, [page, window])

    assert logged["is_cached"] == [None, True]
    assert logged["cache_age_s"][0] is None
    assert logged["cache_age_s"][1] in (0, 1)
    assert logged["query_ms"][1] is None
    assert isinstance(logged["query_ms"][0], float)


# The helper and both async outcomes, on hand-built results.


def _query_context(engine: str | None = "postgresql") -> MagicMock:
    query_context: MagicMock = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.JSON
    if engine is None:
        query_context.datasource.database = None
    else:
        query_context.datasource.database.db_engine_spec.engine = engine
    return query_context


def _timing(data_acquisition_ns: int | None) -> QueryTiming:
    return QueryTiming(
        query_planning_ns=1_000_000,
        cache_resolution_ns=2_000_000,
        data_acquisition_ns=data_acquisition_ns,
        payload_assembly_ns=1_000_000,
        total_ns=4_000_000 + (data_acquisition_ns or 0),
    )


def _hit(age_s: int = 120, rowcount: int = 10) -> QueryDataResult:
    cached_dttm = (naive_utcnow() - timedelta(seconds=age_s)).isoformat()
    return QueryDataResult(
        payload={
            "cached_dttm": cached_dttm.split(".")[0],
            "is_cached": True,
            "rowcount": rowcount,
        },
        timing=_timing(None),
    )


def _miss(query_ms: float = 1234.5, rowcount: int = 3) -> QueryDataResult:
    return QueryDataResult(
        payload={"cached_dttm": None, "is_cached": None, "rowcount": rowcount},
        timing=_timing(int(query_ms * 1_000_000)),
    )


def _result(
    *queries: QueryDataResult, engine: str | None = "postgresql"
) -> ChartDataExecutionResult:
    return ChartDataExecutionResult(
        query_context=_query_context(engine), queries=tuple(queries)
    )


def test_logs_hit_and_miss_details_aligned_with_queries() -> None:
    log: MagicMock = MagicMock()
    ChartDataRestApi._log_query_details(_result(_hit(age_s=120), _miss()), log)

    logged = _logged(log)
    assert set(logged) == LOG_KEYS
    assert logged["db_engine"] == "postgresql"
    assert 119 <= logged["cache_age_s"][0] <= 125
    assert logged["cache_age_s"][1] is None
    assert logged["row_count"] == [10, 3]
    assert logged["query_ms"] == [None, 1234.5]


def test_query_that_ran_has_no_cache_age() -> None:
    """A loaded entry that was re-queried keeps its old dttm but is not a hit."""
    query = QueryDataResult(payload=_hit().payload, timing=_miss().timing)
    log: MagicMock = MagicMock()
    ChartDataRestApi._log_query_details(_result(query), log)

    logged = _logged(log)
    assert logged["cache_age_s"] == [None]
    assert logged["query_ms"] == [1234.5]


def test_datasource_without_database_logs_null_engine() -> None:
    log: MagicMock = MagicMock()
    ChartDataRestApi._log_query_details(_result(_hit(), engine=None), log)

    assert _logged(log)["db_engine"] is None


def test_trimmed_results_payload_logs_null_cache_age() -> None:
    """``results`` payloads only keep data, columns and row counts."""
    query = QueryDataResult(
        payload={"data": [], "colnames": [], "rowcount": 0}, timing=_timing(None)
    )
    log: MagicMock = MagicMock()
    ChartDataRestApi._log_query_details(_result(query), log)

    logged = _logged(log)
    assert logged["cache_age_s"] == [None]
    assert logged["row_count"] == [0]


def test_no_queries_or_no_logger_logs_nothing() -> None:
    log: MagicMock = MagicMock()
    ChartDataRestApi._log_query_details(_result(), log)
    log.assert_not_called()
    ChartDataRestApi._log_query_details(_result(_hit()), None)


def test_async_cached_path_logs_the_same_details(app_context: None) -> None:
    """A cached async request is answered inline and logged like a sync one."""
    api = ChartDataRestApi()
    command: MagicMock = MagicMock()
    command.execute.return_value = _result(_hit(age_s=60))
    log: MagicMock = MagicMock()

    with patch.object(api, "_send_chart_response") as send:
        api._run_async({}, command, log)

    send.assert_called_once()
    command.execute.assert_called_once_with(force_cached=True)
    logged = _logged(log)
    assert logged["is_cached"] is True  # unchanged: a scalar for one query
    assert logged["db_engine"] == "postgresql"
    assert 59 <= logged["cache_age_s"][0] <= 65
    assert logged["query_ms"] == [None]
    assert logged["row_count"] == [10]


def test_async_submitted_request_is_marked(app_context: None) -> None:
    """A request that schedules worker tasks has no query details to log."""
    api = ChartDataRestApi()
    command: MagicMock = MagicMock()
    command.query_context = _query_context()
    log: MagicMock = MagicMock()

    with (
        patch(
            "superset.charts.data.api.submit_chart_data_query_tasks",
            return_value={"task_ids": [], "cursor": None},
        ),
        patch.object(api, "response") as response,
    ):
        api._run_async({"force": True}, command, log)

    assert response.call_args.args[0] == 202
    assert _logged(log) == {"db_engine": "postgresql", "async_submitted": True}


@pytest.mark.parametrize(
    ("cached_dttm", "expected"),
    [
        ("2026-01-01T00:00:00", 90.0),  # naive UTC, as set_and_log_cache writes it
        ("2026-01-01T00:00:00+00:00", 90.0),
        ("2026-01-01T09:00:00+09:00", 90.0),
        ("2026-01-01T00:05:00", 0.0),  # clock skew never yields a negative age
        (None, None),
        ("not a date", None),
        (MagicMock(), None),
    ],
)
def test_cache_age_seconds(cached_dttm: Any, expected: float | None) -> None:
    now = datetime(2026, 1, 1, 0, 1, 30, tzinfo=timezone.utc)
    with patch("superset.common.chart_data_timing.datetime") as mock_datetime:
        mock_datetime.now.return_value = now
        mock_datetime.fromisoformat = datetime.fromisoformat
        assert cache_age_seconds(cached_dttm) == expected


def test_datasource_engine() -> None:
    datasource: MagicMock = MagicMock()
    datasource.database.db_engine_spec.engine = "bigquery"
    assert datasource_engine(datasource) == "bigquery"
    # Datasources without a database (e.g. semantic views) have no engine.
    assert datasource_engine(MagicMock(database=None)) is None
    assert datasource_engine(object()) is None
