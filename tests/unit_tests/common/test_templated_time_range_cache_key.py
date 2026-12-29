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
"""Cache identity of a range the query context factory folds out of a filter.

With an adhoc x-axis and no ``time_range``, ``QueryContextFactory`` moves a
``TEMPORAL_RANGE`` filter on the main datetime column into ``time_range``. The
query then matches one that sent the same range as ``time_range``, but
``get_time_filter()`` renders "No filter" for the first and the range for the
second, so a templated dataset's results differ and must not share an entry.
"""

from __future__ import annotations

from collections.abc import Iterator
from copy import deepcopy
from typing import Any
from unittest.mock import patch

import pytest
from flask import current_app
from flask_caching import Cache
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from superset.common.query_context import QueryContext
from superset.common.query_context_factory import QueryContextFactory
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.constants import CacheRegion, NO_TIME_RANGE
from superset.models.core import Database
from tests.unit_tests.conftest import with_feature_flags

TIME_RANGE = "2024-01-10 : 2024-01-20"
TEMPLATED_SQL = "SELECT ds, '{{ get_time_filter().time_range }}' AS seen FROM events"
X_AXIS = {
    "columnType": "BASE_AXIS",
    "expressionType": "SQL",
    "sqlExpression": "ds",
    "label": "day",
}


def _dataset(sql: str, database: Database | None = None) -> SqlaTable:
    return SqlaTable(
        id=7,
        table_name="events",
        main_dttm_col="ds",
        sql=sql,
        database=database
        or Database(id=1, database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name="ds", type="DATETIME", is_dttm=True),
            TableColumn(column_name="seen", type="TEXT"),
        ],
    )


def _request(*, explicit: bool) -> dict[str, Any]:
    """A chart-data request whose range is in a filter, and maybe ``time_range``.

    Explore sends the range only as the filter; a dashboard's native time
    filter also sets ``time_range``.
    """
    query: dict[str, Any] = {
        "columns": [X_AXIS, "seen"],
        "metrics": [
            {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "n"}
        ],
        "filters": [{"col": "ds", "op": "TEMPORAL_RANGE", "val": TIME_RANGE}],
        "orderby": [],
    }
    if explicit:
        query["time_range"] = TIME_RANGE
    return {
        "datasource": {"id": 7, "type": "table"},
        "queries": [query],
        "form_data": {"x_axis": X_AXIS},
    }


def _query_context(dataset: SqlaTable, body: dict[str, Any]) -> QueryContext:
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=dataset,
    ):
        return QueryContextFactory().create(**deepcopy(body))


@pytest.mark.parametrize(
    "sql, keyed_apart",
    [
        (TEMPLATED_SQL, True),
        # No Jinja: the SQL cannot tell the requests apart, so they keep sharing
        # the key they had before.
        ("SELECT ds, 'x' AS seen FROM events", False),
    ],
)
@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_folded_time_range_cache_key(sql: str, keyed_apart: bool) -> None:
    """A templated dataset keys a folded range apart from an explicit one."""
    dataset = _dataset(sql)
    rendered = {}
    keys = {}
    for explicit in (True, False):
        body = _request(explicit=explicit)
        with current_app.test_request_context(json=body):
            query = _query_context(dataset, body).queries[0]
            rendered[explicit] = dataset.get_template_processor().process_template(
                dataset.sql
            )
        assert query.granularity == "ds"
        assert query.time_range == TIME_RANGE
        assert bool(query.folded_time_range_filters) is not explicit
        keys[explicit] = query.cache_key()

    if keyed_apart:
        assert TIME_RANGE in rendered[True]
        assert NO_TIME_RANGE in rendered[False]
        assert keys[True] != keys[False]
    else:
        assert rendered[True] == rendered[False]
        assert keys[True] == keys[False]


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=False)
def test_folded_time_range_cache_key_without_templating() -> None:
    """With templating off the Jinja is never rendered, so the key is shared."""
    dataset = _dataset(TEMPLATED_SQL)
    keys = []
    for explicit in (True, False):
        body = _request(explicit=explicit)
        with current_app.test_request_context(json=body):
            keys.append(_query_context(dataset, body).queries[0].cache_key())
    assert keys[0] == keys[1]


@pytest.fixture
def templated_dataset(
    mocker: MockerFixture, session: Session, app_context: None
) -> Iterator[SqlaTable]:
    """A virtual dataset on a real SQLite table, with a real chart data cache."""
    SqlaTable.metadata.create_all(session.get_bind())
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE events (ds TEXT)")
        connection.exec_driver_sql(
            "INSERT INTO events VALUES ('2024-01-15 00:00:00'), ('2024-03-01 00:00:00')"
        )
    database = Database(id=1, database_name="analytic", sqlalchemy_uri="sqlite://")
    mocker.patch.object(database, "_get_sqla_engine", return_value=engine)
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        return_value=[],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )
    cache = Cache(config={"CACHE_TYPE": "SimpleCache"})
    cache.init_app(current_app._get_current_object())
    mocker.patch(
        "superset.common.utils.query_cache_manager._cache", {CacheRegion.DATA: cache}
    )
    with session.no_autoflush:
        yield _dataset(TEMPLATED_SQL, database)
    cache.clear()
    engine.dispose()


@pytest.mark.parametrize("explicit_first", [True, False])
@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_folded_time_range_is_not_served_the_explicit_range_result(
    templated_dataset: SqlaTable, explicit_first: bool
) -> None:
    """Each request gets the rows its own ``get_time_filter()`` renders."""
    from superset.commands.chart.data.get_data_command import ChartDataCommand

    results = {}
    for explicit in (explicit_first, not explicit_first):
        body = _request(explicit=explicit)
        with current_app.test_request_context(json=body):
            command = ChartDataCommand(_query_context(templated_dataset, body))
            results[explicit] = command.run()["queries"][0]

    assert results[True]["data"] == [
        {"day": "2024-01-15 00:00:00", "seen": TIME_RANGE, "n": 1}
    ]
    assert results[False]["data"] == [
        {"day": "2024-01-15 00:00:00", "seen": NO_TIME_RANGE, "n": 1}
    ]
    assert not results[True]["is_cached"]
    assert not results[False]["is_cached"]
    assert results[True]["cache_key"] != results[False]["cache_key"]
