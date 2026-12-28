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
Table percent metrics under server pagination, over a real database.

In the default "Row limit" percentage mode a percentage is a share of the rows
within the chart row limit. With server pagination the Table chart sends one
page at a time, so it also sends a window-totals query (the page query without
its offset, limited to the row limit, flagged ``is_window_totals``) and marks
the page's ``contribution`` rule with that row limit. These tests run those
request shapes, synchronously and through the per-query async tasks, against
SQLite.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from flask import current_app
from flask_caching import Cache
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.charts.schemas import ChartDataQueryContextSchema
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.db_query_status import QueryStatus
from superset.common.query_context import QueryContext
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_serialization import load_serialized_query, serialize_query
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.constants import CacheRegion
from superset.models.core import Database

# Six regions fit the chart row limit (40 + 30 + 25 + 20 + 10 + 5 = 130); G
# falls outside it.
SALES = [("A", 40), ("B", 30), ("C", 25), ("D", 20), ("E", 10), ("F", 5), ("G", 3)]
ROW_LIMIT = 6
PAGE_SIZE = 2


@pytest.fixture
def table(session: Session, tmp_path: Path) -> SqlaTable:
    path = tmp_path / "paged_percent.db"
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
    sqla_table.changed_on = datetime(2024, 1, 1)
    session.flush()
    return sqla_table


@pytest.fixture
def data_cache(app_context: None) -> Iterator[Cache]:
    """A working result cache, which the unit-test app otherwise disables."""
    cache = Cache()
    cache.init_app(current_app, config={"CACHE_TYPE": "SimpleCache"})
    with mock.patch.dict(
        "superset.common.utils.query_cache_manager._cache",
        {CacheRegion.DATA: cache},
    ):
        yield cache


def contribution(window_row_limit: int | None = None) -> dict[str, Any]:
    options: dict[str, Any] = {
        "columns": ["revenue_sum"],
        "rename_columns": ["%revenue_sum"],
    }
    if window_row_limit is not None:
        options["window_row_limit"] = window_row_limit
    return {"operation": "contribution", "options": options}


GROUPED = {
    "columns": ["region"],
    "metrics": ["revenue_sum"],
    "orderby": [["revenue_sum", False]],
}


def paged_request(
    page: int,
    row_limit: int = ROW_LIMIT,
    *,
    window: bool = True,
    marked: bool = True,
    summary: bool = False,
) -> list[dict[str, Any]]:
    """The queries the Table chart sends for one page, in its order."""
    queries: list[dict[str, Any]] = [
        {
            **GROUPED,
            "row_limit": PAGE_SIZE,
            "row_offset": page * PAGE_SIZE,
            "post_processing": [contribution(row_limit if marked else None)],
        },
        {
            **GROUPED,
            "row_limit": row_limit,
            "row_offset": 0,
            "post_processing": [],
            "is_rowcount": True,
        },
    ]
    if window:
        queries.append(
            {
                **GROUPED,
                "row_limit": row_limit,
                "row_offset": 0,
                "post_processing": [],
                "is_window_totals": True,
            }
        )
    if summary:
        queries.append(
            {
                "columns": [],
                "metrics": ["revenue_sum"],
                "row_limit": 0,
                "row_offset": 0,
                "post_processing": [contribution()],
            }
        )
    return queries


def query_context(
    table: SqlaTable,
    queries: list[dict[str, Any]],
    force: bool = True,
    result_type: ChartDataResultType = ChartDataResultType.FULL,
) -> QueryContext:
    schema = ChartDataQueryContextSchema()
    schema.query_context_factory = QueryContextFactory()
    return schema.load(
        {
            "datasource": {"id": table.id, "type": "table"},
            "queries": queries,
            "form_data": {"server_pagination": True},
            "result_format": ChartDataResultFormat.JSON.value,
            "result_type": result_type.value,
            "force": force,
        }
    )


def shares(data: list[dict[str, Any]]) -> dict[str, float]:
    return {row["region"]: round(row["%revenue_sum"], 4) for row in data}


def window_shares(regions: str) -> dict[str, float]:
    revenue = dict(SALES)
    return {region: round(revenue[region] / 130, 4) for region in regions}


@pytest.mark.parametrize(
    "page, regions",
    [
        pytest.param(0, "AB", id="1"),
        pytest.param(1, "CD", id="2"),
        pytest.param(2, "EF", id="3"),
    ],
)
def test_paged_percentages_are_shares_of_the_row_limit_window(
    app_context: None, table: SqlaTable, page: int, regions: str
) -> None:
    payload = query_context(table, paged_request(page)).get_payload()

    assert shares(payload["queries"][0]["data"]) == window_shares(regions)


def test_unpaged_percentages_are_unchanged(app_context: None, table: SqlaTable) -> None:
    """The same window fetched in one request gives the same percentages."""
    unpaged = [{**GROUPED, "row_limit": ROW_LIMIT, "post_processing": [contribution()]}]

    payload = query_context(table, unpaged).get_payload()

    assert shares(payload["queries"][0]["data"]) == window_shares("ABCDEF")


def test_window_totals_are_one_native_sum_over_the_limited_query(
    app_context: None, table: SqlaTable
) -> None:
    window = query_context(table, paged_request(1)).get_payload()["queries"][2]

    assert window["data"] == [{"revenue_sum": 130}]
    sql = " ".join(window["query"].split()).upper()
    assert sql.count("SUM(") == 2  # the metric, and the window sum around it
    assert "LIMIT 6" in sql
    assert "OFFSET 2" not in sql  # the page's offset is not the window's


def test_summary_row_keeps_its_own_denominator(
    app_context: None, table: SqlaTable
) -> None:
    payload = query_context(table, paged_request(1, summary=True)).get_payload()

    assert shares(payload["queries"][0]["data"]) == window_shares("CD")
    summary = payload["queries"][3]["data"]
    assert summary[0]["%revenue_sum"] == 1.0


def test_marked_page_without_window_query_is_refused(
    app_context: None, table: SqlaTable
) -> None:
    """A page that declares window percentages never falls back to the page."""
    context = query_context(table, paged_request(1, window=False))

    page = context.get_df_payload(context.queries[0])

    assert page["status"] == QueryStatus.FAILED
    assert "row limit" in str(page["error"])


def test_page_cache_key_carries_the_window(app_context: None, table: SqlaTable) -> None:
    """Pages of different windows, or cached before the fix, never share a key."""

    def page_key(queries: list[dict[str, Any]]) -> str | None:
        context = query_context(table, queries)
        return context.query_cache_key(context.queries[0])

    marked_6 = page_key(paged_request(1, row_limit=6))
    marked_4 = page_key(paged_request(1, row_limit=4))
    unmarked = page_key(paged_request(1, window=False, marked=False))

    assert len({marked_6, marked_4, unmarked}) == 3
    assert page_key(paged_request(1, row_limit=6)) == marked_6


def test_unflagged_query_cache_key_is_unchanged(
    app_context: None, table: SqlaTable
) -> None:
    """Adding the flag must not change the key of any existing query."""
    context = query_context(table, paged_request(1, window=False, marked=False))
    query = context.queries[1]

    assert "is_window_totals" not in query.to_dict()


def test_async_page_task_depends_on_the_window_query(
    app_context: None, table: SqlaTable, mocker: MockerFixture
) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled: list[dict[str, Any]] = []

    def schedule(*args: Any, **kwargs: Any) -> mock.MagicMock:
        task = mock.MagicMock()
        scheduled.append({"args": args, "kwargs": kwargs, "task": task})
        return task

    mocker.patch(
        "superset.tasks.async_queries.execute_chart_query.schedule",
        side_effect=schedule,
    )
    mocker.patch(
        "superset.tasks.async_queries.serialize_query",
        side_effect=lambda ctx, index, dashboard_id=None: {"query": index},
    )
    guest = mocker.patch("superset.tasks.async_queries.security_manager")
    guest.get_current_guest_user_if_guest = mock.MagicMock(return_value=None)

    submit_chart_data_query_tasks(
        query_context(table, paged_request(1, summary=True)), user_id=1
    )

    by_query = {call["args"][0]["query"]: call for call in scheduled}
    window = by_query[2]
    assert window["kwargs"]["is_totals_prerequisite"] is True
    assert by_query[0]["kwargs"]["options"].depends_on == [window["task"]]
    assert by_query[0]["args"][3] is True  # requires_totals
    for index in (1, 3):  # row count and summary row run on their own
        assert by_query[index]["kwargs"]["options"].depends_on is None
        assert by_query[index]["args"][3] is False


def test_async_tasks_cache_window_percentages(
    table: SqlaTable, data_cache: Cache
) -> None:
    """Replay the per-query tasks: the window first, then the page with its sums."""
    from superset.tasks.async_queries import _inject_contribution_totals

    context = query_context(table, paged_request(1), force=False)

    window_task = load_serialized_query(serialize_query(context, 2))
    window = window_task.get_df_payload(window_task.queries[0])
    assert window["status"] == QueryStatus.SUCCESS

    page_task = load_serialized_query(serialize_query(context, 0))
    page_query = page_task.queries[0]
    _inject_contribution_totals(page_query, window["cache_key"])
    page = page_task.get_df_payload(page_query)
    assert page["status"] == QueryStatus.SUCCESS

    # The client's read-back serves the page from the cache the task wrote.
    readback = query_context(table, paged_request(1), force=False)
    cached = readback.get_df_payload(readback.queries[0], force_cached=True)
    assert cached["cache_key"] == page["cache_key"]
    assert cached["is_cached"] is True
    assert shares(cached["df"].to_dict("records")) == window_shares("CD")


def test_async_page_without_window_totals_is_refused(
    table: SqlaTable, data_cache: Cache
) -> None:
    """A page task that ran without its prerequisite caches nothing."""
    context = query_context(table, paged_request(1), force=False)
    page_task = load_serialized_query(serialize_query(context, 0))

    page = page_task.get_df_payload(page_task.queries[0])

    assert page["status"] == QueryStatus.FAILED
    assert data_cache.get(page["cache_key"]) is None


def test_caller_overriding_every_row_limit_gets_shares_of_its_window(
    app_context: None, table: SqlaTable
) -> None:
    """An API caller replaying a saved paged chart with its own limit (one
    `row_limit` for every query) gets shares of the window it asked for, not a
    refusal: the page's declared window follows the window query's limit."""
    queries = [{**query, "row_limit": 100} for query in paged_request(0)]
    queries[0]["row_offset"] = 0

    data = query_context(table, queries).get_payload()["queries"][0]["data"]

    total = sum(revenue for _region, revenue in SALES)
    assert shares(data) == {
        region: round(revenue / total, 4) for region, revenue in SALES
    }


def test_paged_chart_without_a_row_limit_gets_shares_of_the_effective_limit(
    app_context: None, table: SqlaTable
) -> None:
    """A row limit of 0 is the server's default limit for every query, so the
    window is the default-limited result the pages are cut from (not every
    row: the fixture has more rows than the limit)."""
    with mock.patch.dict(current_app.config, {"ROW_LIMIT": ROW_LIMIT}):
        payload = query_context(table, paged_request(1, row_limit=0)).get_payload()

    assert shares(payload["queries"][0]["data"]) == window_shares("CD")


def test_server_cap_below_the_chart_row_limit_still_pages(
    app_context: None, table: SqlaTable
) -> None:
    """The window is the capped one the pages are cut from."""
    with mock.patch.dict(current_app.config, {"TABLE_VIZ_MAX_ROW_SERVER": 4}):
        payload = query_context(table, paged_request(1)).get_payload()

    revenue = dict(SALES)
    assert shares(payload["queries"][0]["data"]) == {
        region: round(revenue[region] / 115, 4) for region in "CD"
    }


def test_window_sums_only_its_own_metrics(app_context: None, table: SqlaTable) -> None:
    """A page that also shows a non-numeric metric (here the last region name)
    sends only the percent metric in its window query; SQL sums nothing else."""
    last_region = {
        "expressionType": "SQL",
        "sqlExpression": "MAX(region)",
        "label": "last_region",
    }
    queries = paged_request(1)
    for query in queries[:2]:
        query["metrics"] = ["revenue_sum", last_region]

    payload = query_context(table, queries).get_payload()

    assert shares(payload["queries"][0]["data"]) == window_shares("CD")
    window = payload["queries"][2]
    assert window["data"] == [{"revenue_sum": 130}]
    assert "MAX(region)" not in window["query"]


@pytest.mark.parametrize(
    "result_type", [ChartDataResultType.SAMPLES, ChartDataResultType.DRILL_DETAIL]
)
def test_samples_of_a_paged_chart_ignore_the_window(
    app_context: None, table: SqlaTable, result_type: ChartDataResultType
) -> None:
    """Samples and drill-to-detail replace the metrics; the window query then
    reads rows like every other query instead of summing nothing."""
    payload = query_context(
        table, paged_request(1), result_type=result_type
    ).get_payload()

    for query in payload["queries"]:
        assert query["status"] == QueryStatus.SUCCESS, query.get("error")


def test_async_page_rejects_totals_that_are_not_window_totals(
    table: SqlaTable, data_cache: Cache
) -> None:
    """A worker from before this protocol runs the window query as an ordinary
    (possibly truncated) grouped read and publishes that. The page task must
    not divide by it and cache the result under its window-declaring key."""
    from superset.exceptions import SupersetException
    from superset.tasks.async_queries import _inject_contribution_totals

    old_worker_read = {**paged_request(1)[2]}
    old_worker_read.pop("is_window_totals")
    old_context = query_context(table, [old_worker_read], force=False)
    grouped = old_context.get_df_payload(old_context.queries[0])
    assert len(grouped["df"].index) == ROW_LIMIT

    page_task = load_serialized_query(
        serialize_query(query_context(table, paged_request(1), force=False), 0)
    )
    with pytest.raises(SupersetException, match="Window totals"):
        _inject_contribution_totals(page_task.queries[0], grouped["cache_key"])


@pytest.mark.parametrize(
    "dialect",
    [
        pytest.param("postgresql+psycopg2", id="pyformat"),
        pytest.param("mysql+mysqldb", id="format"),
        pytest.param("sqlite", id="qmark"),
    ],
)
@pytest.mark.parametrize("label", ["Revenue %", 'Rev "q"', "Rev `b`", "Rev ]x"])
def test_window_sum_names_the_inner_alias_on_every_paramstyle(
    app_context: None,
    table: SqlaTable,
    mocker: MockerFixture,
    dialect: str,
    label: str,
) -> None:
    """The outer SUM must name the inner alias exactly. On drivers whose
    paramstyle doubles ``%``, a ``%`` in a metric label must not be escaped
    twice, or the outer query names a column the inner query never defined."""
    engine = sa.create_mock_engine(f"{dialect}://", executor=lambda *_: None)

    @contextmanager
    def sqla_engine(*_: Any, **__: Any) -> Iterator[Any]:
        yield engine

    mocker.patch.object(Database, "get_dialect", return_value=engine.dialect)
    mocker.patch.object(Database, "get_sqla_engine", sqla_engine)
    metric = {"expressionType": "SQL", "sqlExpression": "SUM(revenue)", "label": label}
    window = {**paged_request(1)[2], "metrics": [metric], "orderby": [[metric, False]]}
    query = query_context(table, [window]).queries[0]

    sql = table.get_query_str(query.to_dict())

    alias = engine.dialect.identifier_preparer.quote(label)
    if engine.dialect.identifier_preparer._double_percents:  # noqa: SLF001
        alias = alias.replace("%%", "%")  # as Database.compile_sqla_query does
    assert f"AS {alias}" in sql
    assert f"window_qry.{alias}" in sql
