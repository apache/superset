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
"""Tests for dataset-timezone handling in ``get_time_filter`` (PR #37014)."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone as dt_timezone
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
from flask import Flask
from freezegun import freeze_time
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.models.core import Database
from superset.superset_typing import AdhocColumn
from superset.utils import json
from superset.utils.date_parser import get_since_until
from tests.unit_tests.conftest import with_feature_flags


def _table(extra: str | None) -> tuple[SqlaTable, TableColumn]:
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    time_col = TableColumn(column_name="last_modified", is_dttm=1, type="TIMESTAMP")
    table = SqlaTable(
        table_name="events",
        columns=[time_col],
        main_dttm_col="last_modified",
        database=database,
        extra=extra,
    )
    return table, time_col


def test_get_time_filter_converts_local_boundaries_to_utc(app: Flask) -> None:
    """
    A dataset configured with ``{"timezone": "Europe/Berlin"}`` interprets the
    naive UI boundaries as local time and shifts them to UTC for querying
    UTC-stored data. In January, Berlin is UTC+1, so local midnight becomes
    23:00 the previous day in UTC (matches the PR's reported repro).
    """
    table, time_col = _table('{"timezone": "Europe/Berlin"}')

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 1, 9),
            end_dttm=datetime(2026, 1, 10),
        )

    sql = str(clause)
    assert "2026-01-08 23:00:00" in sql
    assert "2026-01-09 23:00:00" in sql


def test_get_time_filter_without_timezone_keeps_boundaries(app: Flask) -> None:
    """With no dataset timezone configured, boundaries pass through unchanged."""
    table, time_col = _table(None)

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 1, 9),
            end_dttm=datetime(2026, 1, 10),
        )

    sql = str(clause)
    assert "2026-01-09 00:00:00" in sql
    assert "2026-01-10 00:00:00" in sql


@pytest.mark.parametrize("extra", [None, '{"timezone": "Invalid/Zone"}'])
@pytest.mark.parametrize("offset", [0, 4])
def test_aware_filter_queries_sqlite_text_rows(
    app: Flask, extra: str | None, offset: int
) -> None:
    """An explicit offset is converted to naive UTC before SQLite compares text."""
    table, time_col = _table(extra)
    table.offset = offset
    start, end = get_since_until(
        "2024-04-01T00:00:00+08:00 : DATETIME('2024-07-01T00:00:00+08:00')"
    )
    with app.app_context():
        clause = table.get_time_filter(time_col, start, end)
    boundary = "2024-03-31 16:00:00"
    end_boundary = "2024-06-30 16:00:00"
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE events (last_modified TEXT)")
        connection.executemany(
            "INSERT INTO events VALUES (?)",
            [
                ("2024-03-31 11:59:59",),
                (boundary,),
                ("2024-04-01 00:00:00",),
                (end_boundary,),
            ],
        )
        rows = connection.execute(
            # The clause is generated exclusively from the fixed test inputs.
            f"SELECT last_modified FROM events WHERE {clause} ORDER BY last_modified"  # noqa: S608
        ).fetchall()
    assert rows == [(boundary,), ("2024-04-01 00:00:00",)]


@pytest.mark.parametrize(
    "start_offset,end_offset,offset,expected",
    [
        ("+08:00", "", "inherit", "5270400 seconds ago"),
        ("", "+08:00", "inherit", "5270400 seconds ago"),
        ("+08:00", "+00:00", "inherit", "5299200 seconds ago"),
        ("+08:00", "", "2024-03-01", "31 days ago"),
    ],
)
def test_comparison_offsets_accept_mixed_bounds(
    start_offset: str, end_offset: str, offset: str, expected: str
) -> None:
    """Real datasource comparison offsets accept parsed offset-aware bounds."""
    table, _ = _table(None)
    start, end = get_since_until(
        f"2024-04-01T00:00:00{start_offset} : "
        f"DATETIME('2024-06-01T00:00:00{end_offset}')"
    )
    assert start is not None
    assert end is not None
    assert table.get_offset_custom_or_inherit(offset, start, end) == expected


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
@pytest.mark.parametrize(
    "comparison,expected_start,expected_end",
    [
        ("y", "2023-04-01T00:00:00+08:00", "2023-07-01T00:00:00+08:00"),
        ("m", "2024-03-01T00:00:00+08:00", "2024-06-01T00:00:00+08:00"),
        ("w", "2024-03-25T00:00:00+08:00", "2024-06-24T00:00:00+08:00"),
        ("r", "2023-12-31T16:00:00+00:00", "2024-03-31T16:00:00+00:00"),
    ],
)
def test_instant_comparison_preserves_offsets_through_sql(
    app: Flask, comparison: str, expected_start: str, expected_end: str
) -> None:
    """Comparison periods retain offsets through expression rebuilding and SQL."""
    table, time_col = _table('{"timezone": "Europe/Berlin"}')
    start, end = get_since_until(
        "2024-04-01T00:00:00+08:00 : DATETIME('2024-07-01T00:00:00+08:00')",
        instant_time_comparison_range=comparison,
    )
    assert start is not None
    assert end is not None
    assert start.isoformat() == expected_start
    assert end.isoformat() == expected_end
    with app.app_context():
        clause = table.get_time_filter(time_col, start, end)
    for value in (expected_start, expected_end):
        utc_value = datetime.fromisoformat(value).astimezone(dt_timezone.utc)
        assert utc_value.strftime("%Y-%m-%d %H:%M:%S") in str(clause)


@pytest.mark.parametrize(
    "start,end,expected_start,expected_end",
    [
        (
            "2024-04-01T00:00:00+08:00",
            "2024-07-01T00:00:00+08:00",
            "2024-03-31 16:00:00",
            "2024-06-30 16:00:00",
        ),
        (
            "2024-01-01T00:00:00-05:30",
            "2024-04-01T00:00:00+00:00",
            "2024-01-01 05:30:00",
            "2024-04-01 00:00:00",
        ),
        (
            "2024-04-01T00:00:00+08:00",
            "2024-07-01T00:00:00",
            "2024-03-31 16:00:00",
            "2024-06-30 22:00:00",
        ),
        (
            "2024-04-01T00:00:00",
            "2024-07-01T00:00:00+08:00",
            "2024-03-31 22:00:00",
            "2024-06-30 16:00:00",
        ),
    ],
)
def test_get_time_filter_preserves_explicit_offsets(
    app: Flask, start: str, end: str, expected_start: str, expected_end: str
) -> None:
    """Explicit offsets survive parsing and dataset timezone conversion."""
    table, time_col = _table('{"timezone": "Europe/Berlin"}')
    table.offset = 4
    start_dttm, end_dttm = get_since_until(f"DATETIME('{start}') : DATETIME('{end}')")

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col, start_dttm=start_dttm, end_dttm=end_dttm
        )

    sql = str(clause)
    assert expected_start in sql
    assert expected_end in sql


def test_get_time_filter_offset_only_shifts_bounds(app: Flask) -> None:
    """
    With no dataset timezone but a configured "Hour Offset", the legacy
    fixed-offset behavior (#41391, already on ``master``) still applies:
    filter bounds are shifted by -offset to stay consistent with what's
    displayed.
    """
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    time_col = TableColumn(column_name="last_modified", is_dttm=1, type="TIMESTAMP")
    table = SqlaTable(
        table_name="events",
        columns=[time_col],
        main_dttm_col="last_modified",
        database=database,
        offset=4,
    )

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 1, 9),
            end_dttm=datetime(2026, 1, 10),
        )

    sql = str(clause)
    assert "2026-01-08 20:00:00" in sql
    assert "2026-01-09 20:00:00" in sql


def test_get_time_filter_timezone_takes_precedence_over_offset(app: Flask) -> None:
    """
    When a dataset has both a configured timezone and a legacy Hour Offset
    set, the DST-aware timezone conversion wins and the Hour Offset is
    ignored entirely, rather than the two mechanisms stacking.
    """
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    time_col = TableColumn(column_name="last_modified", is_dttm=1, type="TIMESTAMP")
    table = SqlaTable(
        table_name="events",
        columns=[time_col],
        main_dttm_col="last_modified",
        database=database,
        extra='{"timezone": "Europe/Berlin"}',
        offset=4,
    )

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 1, 9),
            end_dttm=datetime(2026, 1, 10),
        )

    sql = str(clause)
    # Berlin is UTC+1 in January, so the timezone conversion (not the +4h
    # Hour Offset) determines the shift.
    assert "2026-01-08 23:00:00" in sql
    assert "2026-01-09 23:00:00" in sql


def test_get_time_filter_non_string_timezone_falls_back_to_offset(app: Flask) -> None:
    """
    ``extra`` is arbitrary user-supplied JSON, so ``timezone`` could hold a
    non-string value (a number, object, list, ...). That must not raise
    ``TypeError`` out of ``ZoneInfo``, and should fall back to the Hour
    Offset if one is configured.
    """
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    time_col = TableColumn(column_name="last_modified", is_dttm=1, type="TIMESTAMP")
    table = SqlaTable(
        table_name="events",
        columns=[time_col],
        main_dttm_col="last_modified",
        database=database,
        extra='{"timezone": 123}',
        offset=4,
    )

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 1, 9),
            end_dttm=datetime(2026, 1, 10),
        )

    sql = str(clause)
    assert "2026-01-08 20:00:00" in sql
    assert "2026-01-09 20:00:00" in sql


def test_get_time_filter_epoch_column_uses_utc_regardless_of_server_tz(
    app: Flask,
) -> None:
    """
    Epoch-formatted columns (``epoch_s``/``epoch_ms``) compute seconds-since-
    epoch from an explicitly UTC-anchored datetime (see ``dttm_sql_literal``),
    not the server's local timezone. This matters for the dataset-timezone
    path above, since it hands ``dttm_sql_literal`` a naive datetime that
    represents UTC wall-clock time after the local-to-UTC conversion.
    """
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    time_col = TableColumn(
        column_name="last_modified",
        is_dttm=1,
        type="INTEGER",
        python_date_format="epoch_s",
    )
    table = SqlaTable(
        table_name="events",
        columns=[time_col],
        main_dttm_col="last_modified",
        database=database,
        extra='{"timezone": "Europe/Berlin"}',
    )

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 1, 9),
            end_dttm=None,
        )

    # Berlin is UTC+1 in January: local midnight -> 2026-01-08 23:00 UTC.
    expected_epoch = int(
        datetime(2026, 1, 8, 23, 0, 0, tzinfo=dt_timezone.utc).timestamp()
    )
    assert str(expected_epoch) in str(clause)


def test_get_time_filter_epoch_ms_column_compares_milliseconds(
    app: Flask,
) -> None:
    """Epoch milliseconds are used only when the column format is ``epoch_ms``."""
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    time_col = TableColumn(
        column_name="start_time",
        is_dttm=1,
        type="LONGINTEGER",
        python_date_format="epoch_ms",
    )
    table = SqlaTable(
        table_name="project_management",
        columns=[time_col],
        main_dttm_col="start_time",
        database=database,
    )

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2003, 10, 1),
            end_dttm=datetime(2004, 1, 1),
        )

    sql = str(clause)
    start_ms = int(datetime(2003, 10, 1, tzinfo=dt_timezone.utc).timestamp()) * 1000
    end_ms = int(datetime(2004, 1, 1, tzinfo=dt_timezone.utc).timestamp()) * 1000
    assert str(start_ms) in sql
    assert str(end_ms) in sql
    assert "2003-10-01" not in sql


def _date_table(
    extra: str | None,
    sqlalchemy_uri: str = "sqlite://",
    offset: int = 0,
) -> tuple[SqlaTable, TableColumn]:
    """A dataset with one ``DATE`` column ``day``, for compiling time filters."""
    database = Database(database_name="test_db", sqlalchemy_uri=sqlalchemy_uri)
    time_col = TableColumn(column_name="day", is_dttm=1, type="DATE")
    table = SqlaTable(
        table_name="events",
        columns=[time_col],
        main_dttm_col="day",
        database=database,
        extra=extra,
        offset=offset,
    )
    return table, time_col


@pytest.mark.parametrize("dataset_timezone", ["America/New_York", "Asia/Tokyo"])
@pytest.mark.parametrize(
    ("sqlalchemy_uri", "expected_start", "expected_end"),
    [
        ("sqlite://", "'2026-09-20'", "'2026-09-22'"),
        (
            "postgresql://u:p@localhost:5432/db",
            "TO_DATE('2026-09-20', 'YYYY-MM-DD')",
            "TO_DATE('2026-09-22', 'YYYY-MM-DD')",
        ),
    ],
)
def test_get_time_filter_date_column_keeps_boundaries(
    dataset_timezone: str,
    sqlalchemy_uri: str,
    expected_start: str,
    expected_end: str,
    app: Flask,
) -> None:
    """
    A ``DATE`` column holds calendar days with no time of day, so the dataset
    timezone does not move its bounds. Converted bounds land off midnight and
    select one day early or late: west of UTC on SQLite, which compares the
    text, and east of UTC on PostgreSQL, which cuts each bound to its date.
    """
    table, time_col = _date_table(
        json.dumps({"timezone": dataset_timezone}), sqlalchemy_uri
    )

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 9, 20),
            end_dttm=datetime(2026, 9, 22),
        )

    sql = str(clause)
    assert f"day >= {expected_start}" in sql, sql
    assert f"day < {expected_end}" in sql, sql


def test_get_time_filter_date_column_timezone_takes_precedence_over_offset(
    app: Flask,
) -> None:
    """
    On a ``DATE`` column the timezone still takes precedence over the Hour
    Offset, so a whole-day offset is not applied in its place.
    """
    table, time_col = _date_table('{"timezone": "Asia/Tokyo"}', offset=24)

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 9, 20),
            end_dttm=datetime(2026, 9, 22),
        )

    sql = str(clause)
    assert "day >= '2026-09-20'" in sql, sql
    assert "day < '2026-09-22'" in sql, sql


def test_get_time_filter_date_column_invalid_timezone_falls_back_to_offset(
    app: Flask,
) -> None:
    """An unknown timezone on a ``DATE`` column falls back to the Hour Offset."""
    table, time_col = _date_table('{"timezone": "Not/AZone"}', offset=24)

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2026, 9, 20),
            end_dttm=datetime(2026, 9, 22),
        )

    sql = str(clause)
    assert "day >= '2026-09-19'" in sql, sql
    assert "day < '2026-09-21'" in sql, sql


def _sqlite_dataset(
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
    column_type: str,
    rows: list[str],
    dataset_timezone: str,
) -> SqlaTable:
    """An in-memory SQLite dataset with one temporal column ``day``. The engine
    is disposed when the test ends."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    request.addfinalizer(engine.dispose)
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    connection = engine.raw_connection()
    connection.execute(f"CREATE TABLE events (day {column_type}, val INTEGER)")
    connection.executemany(
        "INSERT INTO events VALUES (?, 1)",
        [(row,) for row in rows],
    )
    connection.commit()
    connection.close()

    @contextmanager
    def mock_get_sqla_engine(
        catalog: str | None = None,
        schema: str | None = None,
        **kwargs: Any,
    ) -> Iterator[Engine]:
        """Hand out the in-memory engine instead of connecting."""
        yield engine

    mocker.patch.object(database, "get_sqla_engine", new=mock_get_sqla_engine)
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.is_guest_user",
        return_value=False,
    )

    return SqlaTable(
        database=database,
        table_name="events",
        main_dttm_col="day",
        extra=json.dumps({"timezone": dataset_timezone}),
        columns=[
            TableColumn(column_name="day", is_dttm=True, type=column_type),
            TableColumn(column_name="val", type="INTEGER"),
        ],
    )


def _axis_query(table: SqlaTable, time_grain: str | None) -> QueryObject:
    """A chart query on ``day`` as the x-axis, from 2026-09-20 to 2026-09-22."""
    base_axis: AdhocColumn = {
        "sqlExpression": "day",
        "label": "day",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
    }
    if time_grain:
        base_axis["timeGrain"] = time_grain
    return QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[base_axis],
        filters=[
            {"col": "day", "op": "TEMPORAL_RANGE", "val": "2026-09-20 : 2026-09-22"}
        ],
        is_timeseries=False,
        row_limit=100,
    )


@pytest.mark.parametrize("dataset_timezone", ["America/New_York", "Asia/Tokyo"])
@pytest.mark.parametrize("time_grain", [None, "P1D"])
def test_date_column_query_returns_and_shows_selected_days(
    dataset_timezone: str,
    time_grain: str | None,
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
) -> None:
    """
    A chart query on a ``DATE`` axis returns the selected days and shows them
    as stored. Converting them selected 09-21 and 09-22 in New York and showed
    them at 20:00 on the day before, and showed the days at 09:00 in Tokyo.
    """
    table = _sqlite_dataset(
        mocker,
        request,
        "DATE",
        ["2026-09-19", "2026-09-20", "2026-09-21", "2026-09-22"],
        dataset_timezone,
    )

    result = table.get_query_result(_axis_query(table, time_grain))

    assert result.df["day"].tolist() == [
        pd.Timestamp("2026-09-20"),
        pd.Timestamp("2026-09-21"),
    ]


def test_date_column_legacy_time_column_shows_selected_days(
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
) -> None:
    """The legacy ``__timestamp`` column of a ``DATE`` granularity is not moved."""
    table = _sqlite_dataset(
        mocker,
        request,
        "DATE",
        ["2026-09-19", "2026-09-20", "2026-09-21", "2026-09-22"],
        "America/New_York",
    )
    query_object = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[],
        granularity="day",
        from_dttm=pd.Timestamp("2026-09-20"),
        to_dttm=pd.Timestamp("2026-09-22"),
        is_timeseries=True,
        extras={"time_grain_sqla": "P1D"},
        row_limit=100,
    )

    result = table.get_query_result(query_object)

    assert result.df["__timestamp"].tolist() == [
        pd.Timestamp("2026-09-20"),
        pd.Timestamp("2026-09-21"),
    ]


def test_timestamp_column_query_still_uses_dataset_timezone(
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
) -> None:
    """
    A ``TIMESTAMP`` column keeps the conversion: the bounds move to UTC and the
    values are shown in the dataset timezone.
    """
    table = _sqlite_dataset(
        mocker,
        request,
        "TIMESTAMP",
        [
            "2026-09-20 02:00:00",
            "2026-09-20 12:00:00",
            "2026-09-21 12:00:00",
            "2026-09-22 02:00:00",
        ],
        "America/New_York",
    )

    result = table.get_query_result(_axis_query(table, time_grain=None))

    assert "day >= '2026-09-20 04:00:00'" in result.query, result.query
    assert result.df["day"].tolist() == [
        pd.Timestamp("2026-09-20 08:00:00"),
        pd.Timestamp("2026-09-21 08:00:00"),
        pd.Timestamp("2026-09-21 22:00:00"),
    ]


# 2026-07-02 00:30 UTC is still July 1, 19:30 in Chicago.
@freeze_time("2026-07-02T00:30:00Z")
@pytest.mark.parametrize(
    ("dataset_timezone", "time_range", "since", "until"),
    [
        (
            "America/Chicago",
            "Current day",
            "2026-07-01 05:00:00",
            "2026-07-02 05:00:00",
        ),
        (
            "America/Chicago",
            'DATEADD(DATETIME("now"), -1, hour) : now',
            "2026-07-01 23:30:00",
            "2026-07-02 00:30:00",
        ),
        (
            "America/Chicago",
            "Last week",
            "2026-06-24 05:00:00",
            "2026-07-01 05:00:00",
        ),
        # A timezone that does not resolve keeps using the server clock.
        ("Invalid/Zone", "Current day", "2026-07-02 00:00:00", "2026-07-03 00:00:00"),
        # A directory of the tz database raises IsADirectoryError, not
        # ZoneInfoNotFoundError.
        ("America", "Current day", "2026-07-02 00:00:00", "2026-07-03 00:00:00"),
    ],
)
def test_relative_range_resolves_in_dataset_timezone(
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
    dataset_timezone: str,
    time_range: str,
    since: str,
    until: str,
) -> None:
    """
    "today" and "now" are read on the dataset timezone's clock before the bounds
    are converted to UTC, so a relative range covers the dataset's current day
    and the last hour really ends now, whatever the server clock says.
    """
    table = _sqlite_dataset(
        mocker, request, "TIMESTAMP", ["2026-07-01 12:00:00"], dataset_timezone
    )
    query = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[],
        filters=[{"col": "day", "op": "TEMPORAL_RANGE", "val": time_range}],
        is_timeseries=False,
        row_limit=100,
    )

    result = table.get_query_result(query)

    assert f"day >= '{since}'" in result.query, result.query
    assert f"day < '{until}'" in result.query, result.query


@freeze_time("2026-07-02T00:30:00Z")
def test_relative_range_on_a_date_column_uses_dataset_day(
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
) -> None:
    """A DATE column keeps its calendar bounds, but "today" is the dataset's day."""
    table = _sqlite_dataset(
        mocker,
        request,
        "DATE",
        ["2026-06-30", "2026-07-01", "2026-07-01", "2026-07-02"],
        "America/Chicago",
    )
    query = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[],
        filters=[{"col": "day", "op": "TEMPORAL_RANGE", "val": "Current day"}],
        is_timeseries=False,
        row_limit=100,
    )

    result = table.get_query_result(query)

    assert result.df["ct"].tolist() == [2]


@pytest.mark.parametrize(
    ("utc_now", "since", "until"),
    [
        # 01:30 CST, the second 01:30 of the day the clocks go back.
        ("2026-11-01T07:30:00Z", "2026-11-01 06:30:00", "2026-11-01 07:30:00"),
        # 03:30 CDT, an hour after the clocks skipped 02:00 to 03:00.
        ("2026-03-08T08:30:00Z", "2026-03-08 07:30:00", "2026-03-08 08:30:00"),
    ],
)
def test_last_hour_across_a_dst_change(
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
    utc_now: str,
    since: str,
    until: str,
) -> None:
    table = _sqlite_dataset(
        mocker, request, "TIMESTAMP", ["2026-07-01 12:00:00"], "America/Chicago"
    )
    query = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[],
        filters=[
            {
                "col": "day",
                "op": "TEMPORAL_RANGE",
                "val": 'DATEADD(DATETIME("now"), -1, hour) : now',
            }
        ],
        is_timeseries=False,
        row_limit=100,
    )

    with freeze_time(utc_now):
        result = table.get_query_result(query)

    assert f"day >= '{since}'" in result.query, result.query
    assert f"day < '{until}'" in result.query, result.query


@freeze_time("2026-07-02T00:30:00Z")
def test_relative_comparison_resolves_in_dataset_timezone(
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
) -> None:
    """A "1 day ago" comparison covers the dataset's previous day."""
    table = _sqlite_dataset(
        mocker,
        request,
        "TIMESTAMP",
        ["2026-06-30 12:00:00", "2026-07-01 12:00:00", "2026-07-01 13:00:00"],
        "America/Chicago",
    )
    query = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=["val"],
        filters=[{"col": "day", "op": "TEMPORAL_RANGE", "val": "Current day"}],
        time_offsets=["1 day ago"],
        is_timeseries=False,
        row_limit=100,
    )

    result = table.get_query_result(query)

    assert result.df["ct"].tolist() == [2]
    assert result.df["ct__1 day ago"].tolist() == [1]


def _count_query(table: SqlaTable, time_range: str, **kwargs: Any) -> QueryObject:
    return QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=["val"],
        filters=[{"col": "day", "op": "TEMPORAL_RANGE", "val": time_range}],
        is_timeseries=False,
        row_limit=100,
        **kwargs,
    )


OFFSET_RANGE = "2026-07-01T12:00:00+00:00 : 2026-07-01T13:00:00+00:00"


def test_an_offset_range_with_a_sub_day_shift_keeps_its_instants(
    mocker: MockerFixture, request: pytest.FixtureRequest
) -> None:
    """
    A range written with a UTC offset, moved an hour back, on a dataset with a
    timezone: the bounds stay aware all the way, and 12:00Z to 13:00Z becomes
    11:00Z to 12:00Z, as a query time shift and as a time comparison.
    """
    table = _sqlite_dataset(
        mocker,
        request,
        "TIMESTAMP",
        ["2026-07-01 11:30:00", "2026-07-01 12:15:00", "2026-07-01 12:45:00"],
        "America/Chicago",
    )

    shifted = table.get_query_result(
        _count_query(table, OFFSET_RANGE, time_shift="1 hour ago")
    )
    assert "day >= '2026-07-01 11:00:00'" in shifted.query, shifted.query
    assert "day < '2026-07-01 12:00:00'" in shifted.query, shifted.query
    assert shifted.df["ct"].tolist() == [1]

    compared = table.get_query_result(
        _count_query(table, OFFSET_RANGE, time_offsets=["1 hour ago"])
    )
    assert compared.df["ct"].tolist() == [2]
    assert compared.df["ct__1 hour ago"].tolist() == [1]


@pytest.mark.parametrize(
    ("time_range", "rows", "current", "previous"),
    [
        # The day of 25 hours. 05:30Z is 00:30 on it, not part of the day before.
        (
            "2026-11-01 : 2026-11-02",
            ["2026-10-31 12:00:00", "2026-11-01 05:30:00", "2026-11-02 05:30:00"],
            2,
            1,
        ),
        # The day of 23 hours. 05:30Z is 23:30 on the day before.
        (
            "2026-03-08 : 2026-03-09",
            ["2026-03-07 12:00:00", "2026-03-08 05:30:00", "2026-03-08 12:00:00"],
            1,
            2,
        ),
        (
            "2026-10-28 : 2026-11-04",
            ["2026-10-22 12:00:00", "2026-10-28 05:30:00", "2026-11-04 05:30:00"],
            2,
            1,
        ),
    ],
)
def test_the_previous_period_of_a_dst_change_is_in_calendar_days(
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
    time_range: str,
    rows: list[str],
    current: int,
    previous: int,
) -> None:
    """An "inherit" comparison neither repeats nor skips the hour that changes."""
    table = _sqlite_dataset(mocker, request, "TIMESTAMP", rows, "America/Chicago")

    result = table.get_query_result(
        _count_query(table, time_range, time_offsets=["inherit"])
    )

    assert result.df["ct"].tolist() == [current]
    assert result.df["ct__inherit"].tolist() == [previous]


@freeze_time("2026-11-01T07:30:00Z")
def test_the_hour_before_the_repeated_hour_is_its_previous_period(
    mocker: MockerFixture, request: pytest.FixtureRequest
) -> None:
    """
    From the second 01:30, the last hour started at the first 01:30 (06:30Z), and
    the hour before that at 00:30 (05:30Z). Both ends of the comparison are in the
    text of its filter, where the two passes of 01:30 would read the same.
    """
    table = _sqlite_dataset(
        mocker,
        request,
        "TIMESTAMP",
        ["2026-11-01 05:45:00", "2026-11-01 06:45:00", "2026-11-01 07:15:00"],
        "America/Chicago",
    )

    result = table.get_query_result(
        _count_query(
            table,
            'DATEADD(DATETIME("now"), -60, minute) : now',
            time_offsets=["inherit", "30 minutes ago"],
        )
    )

    assert result.df["ct"].tolist() == [2]
    assert result.df["ct__inherit"].tolist() == [1]
    # 06:00Z to 07:00Z, which ends on the second 01:00.
    assert result.df["ct__30 minutes ago"].tolist() == [1]


@pytest.mark.parametrize(
    ("now", "rows"),
    [
        # Back: the second 01:30. Both ends of the hour read 01:30, which is one
        # time the day before, where the hour is 00:30 (05:30Z) to 01:30.
        (
            "2026-11-01T07:30:00Z",
            ["2026-11-01 07:15:00", "2026-10-31 05:15:00", "2026-10-31 05:45:00"]
            + ["2026-10-31 06:15:00", "2026-10-31 06:45:00"],
        ),
        # Forward: 03:30. The hour started at 01:30, two hours before 03:30 (09:30Z)
        # on the clock of the day before.
        (
            "2026-03-08T08:30:00Z",
            ["2026-03-08 08:15:00", "2026-03-07 07:45:00", "2026-03-07 08:15:00"]
            + ["2026-03-07 08:45:00", "2026-03-07 09:15:00", "2026-03-07 09:45:00"],
        ),
    ],
)
def test_the_last_hour_of_a_dst_change_is_compared_with_an_hour(
    mocker: MockerFixture, request: pytest.FixtureRequest, now: str, rows: list[str]
) -> None:
    """The hour up to the same time the day before, as a comparison and a shift."""
    table = _sqlite_dataset(mocker, request, "TIMESTAMP", rows, "America/Chicago")
    last_hour = 'DATEADD(DATETIME("now"), -60, minute) : now'

    with freeze_time(now):
        compared = table.get_query_result(
            _count_query(table, last_hour, time_offsets=["1 day ago"])
        )
        shifted = table.get_query_result(
            _count_query(table, last_hour, time_shift="1 day ago")
        )

    assert compared.df["ct"].tolist() == [1]
    assert compared.df["ct__1 day ago"].tolist() == [2]
    assert shifted.df["ct"].tolist() == [2]


@pytest.mark.parametrize("extra", ["[]", '"text"', "42", "{", None])
def test_unreadable_extra_has_no_timezone(extra: str | None) -> None:
    table, _time_col = _table(extra)
    assert table.get_dataset_timezone() is None


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ({"column_name": "day", "type": "DATE"}, True),
        ({"column_name": "day", "type": "TIMESTAMP"}, False),
        (TableColumn(column_name="day", type="DATE"), True),
        (TableColumn(column_name="day", type="DATETIME"), False),
        (None, False),
    ],
)
def test_is_date_only_column(column: object, expected: bool) -> None:
    """Column objects and dicts are both read, as in ``_python_date_format``."""
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.helpers import ExploreMixin

    datasource = MagicMock()
    datasource.db_engine_spec = SqliteEngineSpec
    datasource.db_extra = None
    datasource.get_column = lambda name: column if name == "day" else None

    assert ExploreMixin._is_date_only_column(datasource, "day") is expected


def test_a_zone_directory_name_reads_as_no_zone() -> None:
    """A tz database directory, such as ``"America"``, names no zone."""
    from superset.utils.dates import get_zone

    assert get_zone("America") is None


def test_an_unreadable_zone_name_is_logged(
    mocker: MockerFixture, caplog: pytest.LogCaptureFixture
) -> None:
    """
    A zone that cannot be read reads as no zone, with a warning to find it by.

    ``ZoneInfo`` is patched because the exception a directory name raises
    depends on the Python version: ``IsADirectoryError`` from the ``tzdata``
    package up to early 3.13 releases, ``ZoneInfoNotFoundError`` after that.
    """
    from superset.utils.dates import get_zone

    mocker.patch(
        "superset.utils.dates.ZoneInfo",
        side_effect=IsADirectoryError(21, "Is a directory"),
    )
    with caplog.at_level(logging.WARNING, logger="superset.utils.dates"):
        assert get_zone("America") is None

    assert "Time zone 'America' could not be read" in caplog.text
