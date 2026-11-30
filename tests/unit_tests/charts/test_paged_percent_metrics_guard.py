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
Table percent metrics are refused where a page would be its own denominator.

With server pagination on, the Table chart sends the page (offset and page
size) carrying the ``contribution`` rule, and a row-count query for the
window. In the default "Row limit" percentage mode there is no shared totals
query, so each row would be divided by the sum of its page.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.charts.schemas import ChartDataQueryContextSchema
from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_context_processor import validate_paged_contribution
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.exceptions import QueryObjectValidationError
from superset.extensions import security_manager
from superset.models.core import Database

CONTRIBUTION: dict[str, Any] = {
    "operation": "contribution",
    "options": {"columns": ["revenue_sum"], "rename_columns": ["%revenue_sum"]},
}


def _query(**kwargs: Any) -> Mock:
    query: Mock = Mock(spec=QueryObject)
    query.columns = ["region"]
    query.metrics = ["revenue_sum"]
    query.post_processing = []
    query.row_offset = 0
    query.row_limit = 10
    query.is_rowcount = False
    query.is_timeseries = False
    query.result_type = None
    for key, value in kwargs.items():
        setattr(query, key, value)
    return query


def _page(**kwargs: Any) -> Mock:
    return _query(**{"post_processing": [CONTRIBUTION], **kwargs})


def _rowcount(row_limit: int | None = 100) -> Mock:
    return _query(is_rowcount=True, row_limit=row_limit)


def _page_with(**options: Any) -> Mock:
    return _page(
        row_offset=10,
        post_processing=[{"operation": "contribution", "options": options}],
    )


def _all_records_totals() -> Mock:
    return _query(columns=[])


def _summary_row() -> Mock:
    return _query(columns=[], post_processing=[CONTRIBUTION])


def _context(
    *queries: Mock,
    result_type: ChartDataResultType = ChartDataResultType.FULL,
) -> Mock:
    context: Mock = Mock(spec=QueryContext)
    context.result_type = result_type
    context.queries = list(queries)
    return context


@pytest.mark.parametrize(
    "queries",
    [
        # First page: offset 0, paired with the row-count query.
        pytest.param((_page(), _rowcount()), id="first-page"),
        pytest.param((_page(row_offset=10), _rowcount()), id="later-page"),
        pytest.param(
            (_page(row_offset=10), _rowcount(), _summary_row()), id="with-summary"
        ),
        # A caller paging by hand, without the row-count query.
        pytest.param((_page(row_offset=10),), id="offset-only"),
        # The window has no row limit.
        pytest.param((_page(), _rowcount(row_limit=None)), id="unlimited-window"),
        # Empty totals are ignored by the contribution step.
        pytest.param((_page_with(contribution_totals={}),), id="empty-totals"),
        pytest.param((_page_with(contribution_totals=None),), id="null-totals"),
        pytest.param(
            (_page_with(orientation="column"),), id="explicit-column-orientation"
        ),
        # No group-by, but a time axis still returns one row per period.
        pytest.param(
            (_page(row_offset=10, columns=[], is_timeseries=True),),
            id="time-axis-only",
        ),
    ],
)
def test_paged_row_limit_percent_metrics_refused(queries: tuple[Mock, ...]) -> None:
    """A paged request whose shares would be divided by one page is refused."""
    with pytest.raises(QueryObjectValidationError) as error:
        validate_paged_contribution(_context(*queries))
    assert "current page only" in str(error.value)
    assert '"All records"' in str(error.value)


@pytest.mark.parametrize(
    "queries",
    [
        # "All records" mode sends the shared denominator.
        pytest.param(
            (_page(row_offset=10), _rowcount(), _all_records_totals()),
            id="all-records",
        ),
        # Unpaged "Row limit" mode divides by the whole row-limited result.
        pytest.param((_page(),), id="unpaged-row-limit"),
        pytest.param((_page(), _summary_row()), id="unpaged-with-summary"),
        # Server pagination without percent metrics.
        pytest.param((_query(row_offset=10), _rowcount()), id="no-percent-metrics"),
        # The caller already supplies the denominator.
        pytest.param(
            (_page_with(contribution_totals={"revenue_sum": 30}), _rowcount()),
            id="explicit-totals",
        ),
        # A row-oriented share divides each row by its own total.
        pytest.param((_page_with(orientation="row"), _rowcount()), id="row-share"),
        # One page holds the whole window: a row limit that fits in the first
        # page, or page size 0 (Interactive Table's "no pagination").
        pytest.param((_page(row_limit=100), _rowcount()), id="single-page"),
        pytest.param((_page(row_limit=None), _rowcount()), id="page-size-zero"),
    ],
)
def test_percent_metrics_allowed(queries: tuple[Mock, ...]) -> None:
    """Requests whose shares do not depend on the page keep working."""
    validate_paged_contribution(_context(*queries))


@pytest.mark.parametrize(
    "result_type", [ChartDataResultType.QUERY, ChartDataResultType.SAMPLES]
)
def test_paged_percent_metrics_allowed_without_post_processing(
    result_type: ChartDataResultType,
) -> None:
    """Viewing the SQL or samples of a paged chart runs no contribution step."""
    validate_paged_contribution(
        _context(_page(row_offset=10), _rowcount(), result_type=result_type)
    )


def test_page_result_type_overrides_the_context() -> None:
    """A page asking for post-processed rows is refused under a QUERY context."""
    page = _page(row_offset=10, result_type=ChartDataResultType.FULL)
    with pytest.raises(QueryObjectValidationError):
        validate_paged_contribution(
            _context(page, _rowcount(), result_type=ChartDataResultType.QUERY)
        )


# Six regions fit the chart row limit (40 + 30 + 25 + 20 + 10 + 5 = 130).
SALES = [("A", 40), ("B", 30), ("C", 25), ("D", 20), ("E", 10), ("F", 5), ("G", 3)]
ROW_LIMIT = 6
PAGE_SIZE = 2
GROUPED: dict[str, Any] = {
    "columns": ["region"],
    "metrics": ["revenue_sum"],
    "orderby": [["revenue_sum", False]],
}


@pytest.fixture
def table(session: Session, tmp_path: Path) -> SqlaTable:
    path = tmp_path / "paged_percent_guard.db"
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


def _command(table: SqlaTable, queries: list[dict[str, Any]]) -> ChartDataCommand:
    schema = ChartDataQueryContextSchema()
    schema.query_context_factory = QueryContextFactory()
    query_context = schema.load(
        {
            "datasource": {"id": table.id, "type": "table"},
            "queries": queries,
            "form_data": {},
            "result_format": ChartDataResultFormat.JSON.value,
            "result_type": ChartDataResultType.FULL.value,
            "force": True,
        }
    )
    return ChartDataCommand(query_context)


def _paged(page: int, *extra: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            **GROUPED,
            "row_limit": PAGE_SIZE,
            "row_offset": page * PAGE_SIZE,
            "post_processing": [CONTRIBUTION],
        },
        {
            **GROUPED,
            "row_limit": ROW_LIMIT,
            "row_offset": 0,
            "post_processing": [],
            "is_rowcount": True,
        },
        *extra,
    ]


def _percentages(command: ChartDataCommand) -> dict[str, float]:
    data = command.run()["queries"][0]["data"]
    return {row["region"]: round(row["%revenue_sum"], 4) for row in data}


@pytest.fixture
def access_granted(mocker: MockerFixture) -> None:
    mocker.patch.object(security_manager, "raise_for_access")


@pytest.mark.parametrize("page", [0, 1, 2])
def test_server_paged_row_limit_percentages_refused(
    app_context: None, access_granted: None, table: SqlaTable, page: int
) -> None:
    """Every page is refused before a page-local share can be computed."""
    command = _command(table, _paged(page))
    with pytest.raises(QueryObjectValidationError, match="current page only"):
        command.validate()


def test_server_paged_all_records_percentages_unchanged(
    app_context: None, access_granted: None, table: SqlaTable
) -> None:
    """ "All records" divides each page by the whole table, as before."""
    all_records = {
        "columns": [],
        "metrics": ["revenue_sum"],
        "row_limit": 0,
        "row_offset": 0,
        "post_processing": [],
        "orderby": [],
    }
    command = _command(table, _paged(1, all_records))
    command.validate()

    assert _percentages(command) == {
        "C": round(25 / 133, 4),
        "D": round(20 / 133, 4),
    }


def test_unpaged_row_limit_percentages_unchanged(
    app_context: None, access_granted: None, table: SqlaTable
) -> None:
    """Without server pagination the row-limited result is the denominator."""
    command = _command(
        table,
        [{**GROUPED, "row_limit": ROW_LIMIT, "post_processing": [CONTRIBUTION]}],
    )
    command.validate()

    assert _percentages(command) == {
        region: round(value / 130, 4) for region, value in SALES[:ROW_LIMIT]
    }
