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
"""Regression guards for dataset "Hours offset" bound and grain handling.

Two independent defects are covered here.

Defect 1 -- DATE-column filter bounds use a whole-day effective offset so rendering
    date-only literals cannot discard a sub-day remainder and move the window.

Defect 2 -- grained axis expressions apply the dataset offset in SQL before time
    grain truncation. Dataframe normalization suppresses its legacy post-query
    offset only for labels that were shifted in SQL.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import cast
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy import BigInteger, column, create_engine, DateTime, Float, String
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Engine
from sqlalchemy.orm.session import Session
from sqlalchemy.pool import StaticPool

from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.db_engine_specs.base import BaseEngineSpec
from superset.db_engine_specs.cockroachdb import CockroachDbEngineSpec
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.models.core import Database
from superset.models.helpers import (
    _SqlTimeColumn,
    ExploreMixin,
    get_effective_hours_offset,
)
from superset.superset_typing import AdhocColumn, FilterValues, QueryObjectDict
from superset.utils import json
from superset.utils.core import DateColumn, GenericDataType

# ---------------------------------------------------------------------------
# Defect 1 -- DATE-column filter bound literal truncated to day precision
# ---------------------------------------------------------------------------


def _pg_dataset(offset: int, col_type: str) -> SqlaTable:
    """A Postgres-backed dataset with a single temporal column of ``col_type``
    and the given dataset Hours ``offset``."""
    database = Database(
        id=1,
        database_name="pg",
        # A postgres:// URI selects PostgresEngineSpec; the SQL is only compiled,
        # never executed, so no live server is required.
        sqlalchemy_uri="postgresql://u:p@localhost:5432/db",
    )
    columns = [
        TableColumn(column_name="loan_date", is_dttm=1, type=col_type),
        TableColumn(column_name="value", type="INTEGER"),
    ]
    return SqlaTable(
        table_name="loans",
        columns=columns,
        main_dttm_col="loan_date",
        database=database,
        offset=offset,
    )


def _generated_sql(dataset: SqlaTable, mocker: MockerFixture, app: Flask) -> str:
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.is_guest_user",
        return_value=False,
    )
    # Requested window: the whole month of August 2026, i.e. [2026-08-01, 2026-09-01).
    query_obj: QueryObjectDict = {
        "granularity": "loan_date",
        "from_dttm": datetime(2026, 8, 1),
        "to_dttm": datetime(2026, 9, 1),
        "is_timeseries": False,
        "filter": [
            {
                "col": "loan_date",
                "op": "TEMPORAL_RANGE",
                "val": "2026-08-01 : 2026-09-01",
            }
        ],
        "metrics": [],
        "columns": ["value"],
    }
    with app.test_request_context():
        return dataset.get_query_str_extended(query_obj, mutate=False).sql


def test_date_column_hours_offset_does_not_shift_selected_day_window(
    mocker: MockerFixture, app: Flask
) -> None:
    """A pure ``DATE`` column stores calendar dates at midnight, so a +1h Hours
    offset can never move a value across a day boundary: the selected window must
    stay 2026-08-01 .. 2026-08-31 (identical to offset 0).

    The bug shifts the bounds back 1h (2026-07-31 23:00 / 2026-08-31 23:00) and
    then truncates each with ``.date()`` -> ``TO_DATE('2026-07-31')`` /
    ``TO_DATE('2026-08-31')``. That window, [2026-07-31, 2026-08-31), admits the
    out-of-range day 2026-07-31 and silently drops the last requested day,
    2026-08-31.
    """
    sql = _generated_sql(_pg_dataset(1, "DATE"), mocker, app)

    assert ">= TO_DATE('2026-08-01'" in sql, sql
    assert "< TO_DATE('2026-09-01'" in sql, sql
    # The lower bound must not admit the day before the requested range.
    assert ">= TO_DATE('2026-07-31'" not in sql, (
        f"DATE-column +1h offset admits out-of-range day 2026-07-31; SQL was:\n{sql}"
    )
    # The upper bound must not drop the last requested day (2026-08-31).
    assert "< TO_DATE('2026-08-31'" not in sql, (
        f"DATE-column +1h offset drops last requested day 2026-08-31; SQL was:\n{sql}"
    )


@pytest.mark.parametrize(
    ("offset", "expected_start", "expected_end"),
    [
        (0, "2026-08-01", "2026-09-01"),
        (1, "2026-08-01", "2026-09-01"),
        (24, "2026-07-31", "2026-08-31"),
        (25, "2026-07-31", "2026-08-31"),
        (-1, "2026-08-01", "2026-09-01"),
        (-25, "2026-08-02", "2026-09-02"),
    ],
)
def test_date_column_hours_offset_uses_whole_day_bounds(
    offset: int,
    expected_start: str,
    expected_end: str,
    mocker: MockerFixture,
    app: Flask,
) -> None:
    """DATE bounds discard sub-day remainders symmetrically around zero."""
    sql = _generated_sql(_pg_dataset(offset, "DATE"), mocker, app)

    assert f">= TO_DATE('{expected_start}'" in sql, sql
    assert f"< TO_DATE('{expected_end}'" in sql, sql


def test_timestamp_column_hours_offset_preserves_exact_hour_bounds(
    mocker: MockerFixture, app: Flask
) -> None:
    """Control for Defect 1: the same +1h offset on a ``TIMESTAMP`` column keeps
    exact-hour precision (2026-07-31 23:00:00 / 2026-08-31 23:00:00) and loses
    nothing. This passes today and documents that the defect is DATE-specific."""
    sql = _generated_sql(_pg_dataset(1, "TIMESTAMP"), mocker, app)

    assert "2026-07-31 23:00:00" in sql, sql
    assert "2026-08-31 23:00:00" in sql, sql


@pytest.mark.parametrize(
    ("offset", "expected_start", "expected_end"),
    [
        (0, "2026-08-01 00:00:00", "2026-09-01 00:00:00"),
        (1, "2026-07-31 23:00:00", "2026-08-31 23:00:00"),
        (24, "2026-07-31 00:00:00", "2026-08-31 00:00:00"),
        (25, "2026-07-30 23:00:00", "2026-08-30 23:00:00"),
        (-1, "2026-08-01 01:00:00", "2026-09-01 01:00:00"),
        (-25, "2026-08-02 01:00:00", "2026-09-02 01:00:00"),
    ],
)
def test_timestamp_column_hours_offset_uses_exact_hour_bounds(
    offset: int,
    expected_start: str,
    expected_end: str,
    mocker: MockerFixture,
    app: Flask,
) -> None:
    """Timestamp bounds preserve every configured offset hour."""
    sql = _generated_sql(_pg_dataset(offset, "TIMESTAMP"), mocker, app)

    assert expected_start in sql, sql
    assert expected_end in sql, sql


def test_datetime_named_column_keeps_exact_hour_bounds(
    mocker: MockerFixture, app: Flask
) -> None:
    """A DATETIME type name must not be mistaken for a pure DATE type."""
    sql = _generated_sql(_pg_dataset(1, "DATETIME"), mocker, app)

    assert "2026-07-31 23:00:00" in sql, sql
    assert "2026-08-31 23:00:00" in sql, sql


# ---------------------------------------------------------------------------
# Defect 2 -- Hours offset applied after DB-side time-grain truncation
# ---------------------------------------------------------------------------


def _sqlite_dataset(
    mocker: MockerFixture,
    offset: int,
    column_type: str,
    rows: list[str],
) -> tuple[SqlaTable, Engine]:
    """Build an executable SQLite dataset with controlled temporal rows."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    connection = engine.raw_connection()
    connection.execute(f"CREATE TABLE events (ts {column_type}, val INTEGER)")
    connection.executemany(
        "INSERT INTO events VALUES (?, 1)",
        [(row,) for row in rows],
    )
    connection.commit()

    @contextmanager
    def mock_get_sqla_engine(catalog=None, schema=None, **kwargs):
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

    return (
        SqlaTable(
            database=database,
            schema=None,
            table_name="events",
            main_dttm_col="ts",
            offset=offset,
            columns=[
                TableColumn(column_name="ts", is_dttm=True, type=column_type),
                TableColumn(column_name="val", type="INTEGER"),
            ],
        ),
        engine,
    )


def _physical_axis_query(table: SqlaTable, time_grain: str | None) -> QueryObject:
    """Build the physical-axis query shape used by legacy time-series charts."""
    return QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[],
        granularity="ts",
        from_dttm=pd.Timestamp("2026-07-01"),
        to_dttm=pd.Timestamp("2026-10-01"),
        is_timeseries=True,
        extras={"time_grain_sqla": time_grain} if time_grain else {},
        row_limit=100,
    )


_EXPECTED_PHYSICAL_AXIS_TIMESTAMPS = {
    ("TIMESTAMP", None): {
        0: "2026-08-01 23:30:00",
        1: "2026-08-02 00:30:00",
        24: "2026-08-02 23:30:00",
        25: "2026-08-03 00:30:00",
        -1: "2026-08-01 22:30:00",
        -25: "2026-07-31 22:30:00",
    },
    ("TIMESTAMP", "P1D"): {
        0: "2026-08-01 00:00:00",
        1: "2026-08-02 00:00:00",
        24: "2026-08-02 00:00:00",
        25: "2026-08-03 00:00:00",
        -1: "2026-08-01 00:00:00",
        -25: "2026-07-31 00:00:00",
    },
    ("DATE", None): {
        0: "2026-08-02 00:00:00",
        1: "2026-08-02 01:00:00",
        24: "2026-08-03 00:00:00",
        25: "2026-08-03 01:00:00",
        -1: "2026-08-01 23:00:00",
        -25: "2026-07-31 23:00:00",
    },
    ("DATE", "P1D"): {
        0: "2026-08-02 00:00:00",
        1: "2026-08-02 00:00:00",
        24: "2026-08-03 00:00:00",
        25: "2026-08-03 00:00:00",
        -1: "2026-08-02 00:00:00",
        -25: "2026-08-01 00:00:00",
    },
}


@pytest.mark.parametrize("column_type", ["DATE", "TIMESTAMP"])
@pytest.mark.parametrize("time_grain", [None, "P1D"])
@pytest.mark.parametrize("offset", [0, 1, 24, 25, -1, -25])
def test_physical_axis_offset_matrix(
    column_type: str,
    time_grain: str | None,
    offset: int,
    mocker: MockerFixture,
) -> None:
    """Physical axes apply each offset once at the precision of their grain."""
    raw_value = "2026-08-02" if column_type == "DATE" else "2026-08-01 23:30:00"
    table, _engine = _sqlite_dataset(mocker, offset, column_type, [raw_value])

    result = table.get_query_result(_physical_axis_query(table, time_grain))

    assert result.df["__timestamp"].tolist() == [
        pd.Timestamp(
            _EXPECTED_PHYSICAL_AXIS_TIMESTAMPS[(column_type, time_grain)][offset]
        )
    ]
    expected_shifted_labels = {"__timestamp"} if time_grain and offset else set()
    assert result.sql_shifted_temporal_labels == expected_shifted_labels


def test_ungrained_physical_axis_offset_is_applied_exactly_once(
    mocker: MockerFixture,
) -> None:
    """An ungrained axis stays on the established pandas-only offset path."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=1,
        column_type="TIMESTAMP",
        rows=["2026-08-01 23:30:00"],
    )

    result = table.get_query_result(_physical_axis_query(table, time_grain=None))

    assert result.df["__timestamp"].tolist() == [pd.Timestamp("2026-08-02 00:30:00")]
    assert result.sql_shifted_temporal_labels == set()


def test_negative_subday_date_offset_does_not_move_grained_bucket(
    mocker: MockerFixture,
) -> None:
    """A negative sub-day offset on a DATE grain quantizes to zero days."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=-1,
        column_type="DATE",
        rows=["2026-08-02"],
    )

    result = table.get_query_result(_physical_axis_query(table, time_grain="P1D"))

    assert result.df["__timestamp"].tolist() == [pd.Timestamp("2026-08-02 00:00:00")]
    assert result.sql_shifted_temporal_labels == {"__timestamp"}
    assert "+0 hours" not in result.query


def test_adhoc_base_axis_offset_is_applied_exactly_once(
    mocker: MockerFixture,
) -> None:
    """A non-timeseries BASE_AXIS query shifts before its embedded grain."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=1,
        column_type="TIMESTAMP",
        rows=["2026-08-01 23:30:00", "2026-08-02 10:00:00"],
    )
    base_axis: AdhocColumn = {
        "sqlExpression": "ts",
        "label": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    query_object = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[base_axis],
        granularity=None,
        is_timeseries=False,
        extras={},
        row_limit=100,
    )

    result = table.get_query_result(query_object)

    assert result.df["ts"].tolist() == [pd.Timestamp("2026-08-02 00:00:00")]
    assert result.df["ct"].tolist() == [2]
    assert result.sql_shifted_temporal_labels == {"ts"}


def test_adhoc_axis_without_temporal_shift_capability_uses_pandas_fallback(
    mocker: MockerFixture,
) -> None:
    """An ungated engine leaves an adhoc axis shift to pandas."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=1,
        column_type="TIMESTAMP",
        rows=["2026-08-01 23:30:00", "2026-08-02 10:00:00"],
    )
    mocker.patch.object(SqliteEngineSpec, "supports_temporal_column_shift", False)
    base_axis: AdhocColumn = {
        "sqlExpression": "ts",
        "label": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    query_object = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[base_axis],
        granularity=None,
        is_timeseries=False,
        extras={},
        row_limit=100,
    )

    result = table.get_query_result(query_object)

    assert set(result.df["ts"]) == {
        pd.Timestamp("2026-08-01 01:00:00"),
        pd.Timestamp("2026-08-02 01:00:00"),
    }
    assert result.df["ct"].tolist() == [1, 1]
    assert result.sql_shifted_temporal_labels == set()
    assert "+1 hours" not in result.query
    assert "DATETIME(DATETIME(ts" not in result.query


def test_adhoc_base_axis_probe_quantizes_date_offset(
    mocker: MockerFixture,
) -> None:
    """A probed DATE expression quantizes a sub-day offset to zero hours."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=-1,
        column_type="TIMESTAMP",
        rows=["2026-08-02"],
    )
    probe = mocker.patch(
        "superset.connectors.sqla.models.get_columns_description",
        return_value=[{"is_dttm": True, "type": "DATE"}],
    )
    base_axis: AdhocColumn = {
        "sqlExpression": "DATE(ts)",
        "label": "ts",
        "isColumnReference": False,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    query_object = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[base_axis],
        granularity=None,
        is_timeseries=False,
        extras={},
        row_limit=100,
    )

    result = table.get_query_result(query_object)

    probe.assert_called()
    assert result.df["ts"].tolist() == [pd.Timestamp("2026-08-02 00:00:00")]
    assert result.sql_shifted_temporal_labels == {"ts"}
    assert "-1 hours" not in result.query
    assert "DATETIME(DATETIME(DATE(ts)" not in result.query


def test_engine_without_temporal_shift_capability_uses_pandas_fallback(
    mocker: MockerFixture,
) -> None:
    """An ungated engine leaves the axis unshifted and applies the offset in pandas."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=1,
        column_type="TIMESTAMP",
        rows=["2026-08-01 23:30:00"],
    )
    mocker.patch.object(SqliteEngineSpec, "supports_temporal_column_shift", False)

    result = table.get_query_result(_physical_axis_query(table, time_grain="P1D"))

    assert result.df["__timestamp"].tolist() == [pd.Timestamp("2026-08-01 01:00:00")]
    assert result.sql_shifted_temporal_labels == set()
    assert "+1 hours" not in result.query
    assert "DATETIME(DATETIME(ts" not in result.query


def test_grained_physical_filter_sql_is_unchanged(
    mocker: MockerFixture, app: Flask
) -> None:
    """Physical grained filters keep their pre-existing unshifted expression."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=1,
        column_type="TIMESTAMP",
        rows=[],
    )
    query_object = QueryObject(
        datasource=table,
        columns=["val"],
        metrics=[],
        is_timeseries=False,
        filters=[
            {
                "col": "ts",
                "op": "TEMPORAL_RANGE",
                "val": "2026-08-02 : 2026-08-03",
                "grain": "P1D",
            }
        ],
    )
    with app.test_request_context():
        query = table.get_query_str_extended(query_object.to_dict(), mutate=False)

    assert query.sql == (
        "SELECT val AS val \n"
        "FROM events \n"
        "WHERE DATETIME(ts, 'start of day') >= '2026-08-01 23:00:00' "
        "AND DATETIME(ts, 'start of day') < '2026-08-02 23:00:00' GROUP BY val"
    )
    assert query.sql_shifted_temporal_labels == set()


def test_grained_adhoc_equality_filter_applies_dataset_offset(
    mocker: MockerFixture, app: Flask
) -> None:
    """A BASE_AXIS equality filter shifts before truncation, like its grouping."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=1,
        column_type="TIMESTAMP",
        rows=[],
    )
    base_axis_filter: AdhocColumn = {
        "sqlExpression": "ts",
        "label": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    query_object = QueryObject(
        datasource=table,
        columns=["val"],
        metrics=[],
        is_timeseries=False,
        filters=[
            {
                "col": base_axis_filter,
                "op": "==",
                "val": "2026-08-02 00:00:00",
            }
        ],
    )
    with app.test_request_context():
        query = table.get_query_str_extended(query_object.to_dict(), mutate=False)

    assert query.sql == (
        "SELECT val AS val \n"
        "FROM events \n"
        "WHERE (DATETIME(DATETIME(ts, '+1 hours'), 'start of day')) "
        "= '2026-08-02 00:00:00' GROUP BY val"
    )
    assert query.sql_shifted_temporal_labels == set()


def test_dataset_offset_column_is_float() -> None:
    """A fractional Hours offset needs a column that can hold it; an integer
    column rounds 3.5 to 4 on PostgreSQL and MySQL."""
    assert isinstance(SqlaTable.__table__.c.offset.type, Float)


@pytest.mark.parametrize(
    ("offset", "postgres_sql", "sqlite_sql"),
    [
        (1, "ts + INTERVAL '1' HOUR", "DATETIME(ts, '+1 hours')"),
        (-1, "ts + INTERVAL '-1' HOUR", "DATETIME(ts, '-1 hours')"),
        (24, "ts + INTERVAL '24' HOUR", "DATETIME(ts, '+24 hours')"),
        (-25, "ts + INTERVAL '-25' HOUR", "DATETIME(ts, '-25 hours')"),
        (3.0, "ts + INTERVAL '3' HOUR", "DATETIME(ts, '+3 hours')"),
        (3.5, "ts + INTERVAL '12600' SECOND", "DATETIME(ts, '+12600 seconds')"),
        (-5.75, "ts + INTERVAL '-20700' SECOND", "DATETIME(ts, '-20700 seconds')"),
    ],
)
def test_temporal_column_shift_expression_compiles_for_supported_guard_dialects(
    offset: float,
    postgres_sql: str,
    sqlite_sql: str,
) -> None:
    """The bounded engine hook emits valid PostgreSQL and SQLite shift syntax."""
    source = column("ts", type_=DateTime())

    postgres_shift = PostgresEngineSpec.get_temporal_column_shift_expr(source, offset)
    sqlite_shift = SqliteEngineSpec.get_temporal_column_shift_expr(source, offset)
    postgres_bucket = PostgresEngineSpec.get_timestamp_expr(postgres_shift, None, "P1D")
    sqlite_bucket = SqliteEngineSpec.get_timestamp_expr(sqlite_shift, None, "P1D")

    assert BaseEngineSpec.supports_temporal_column_shift is False
    assert PostgresEngineSpec.supports_temporal_column_shift is True
    assert SqliteEngineSpec.supports_temporal_column_shift is True
    assert str(postgres_shift.compile(dialect=postgresql.dialect())) == postgres_sql
    assert str(sqlite_shift.compile(dialect=sqlite.dialect())) == sqlite_sql
    assert str(postgres_bucket.compile(dialect=postgresql.dialect())) == (
        f"DATE_TRUNC('day', {postgres_sql})"
    )
    assert str(sqlite_bucket.compile(dialect=sqlite.dialect())) == (
        f"DATETIME({sqlite_sql}, 'start of day')"
    )


def _pg_grained_axis_sql(
    dataset: SqlaTable,
    adhoc: bool,
    mocker: MockerFixture,
    app: Flask,
    time_range: tuple[datetime, datetime] | None = None,
) -> str:
    """Compile a daily-grain axis query on ``loan_date``, physical or adhoc."""
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.is_guest_user",
        return_value=False,
    )
    query_obj: QueryObjectDict = {
        "granularity": None if adhoc and not time_range else "loan_date",
        "from_dttm": time_range[0] if time_range else None,
        "to_dttm": time_range[1] if time_range else None,
        "is_timeseries": not adhoc,
        "filter": [],
        "metrics": [
            {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}
        ],
        "columns": [
            {
                "sqlExpression": "loan_date",
                "label": "loan_date",
                "isColumnReference": True,
                "columnType": "BASE_AXIS",
                "timeGrain": "P1D",
            }
        ]
        if adhoc
        else [],
        "extras": {} if adhoc else {"time_grain_sqla": "P1D"},
    }
    with app.test_request_context():
        return dataset.get_query_str_extended(query_obj, mutate=False).sql


@pytest.mark.parametrize("adhoc", [False, True])
@pytest.mark.parametrize(
    ("python_date_format", "parsed", "offset", "shift"),
    [
        (
            "%d/%m/%Y",
            "(TO_TIMESTAMP('+00 ' || (loan_date), 'TZH DD/MM/YYYY') "
            "AT TIME ZONE 'UTC')",
            25,
            24,
        ),
        ("%Y-%m-%d", "CAST(loan_date AS TIMESTAMP)", 25, 24),
        ("%Y-%m-%d %H:%M:%S", "CAST(loan_date AS TIMESTAMP)", 1, 1),
    ],
)
def test_postgres_string_axis_offset_is_applied_after_parsing(
    python_date_format: str,
    parsed: str,
    offset: int,
    shift: int,
    adhoc: bool,
    mocker: MockerFixture,
    app: Flask,
) -> None:
    """A text date column is parsed first, then shifted, then truncated.

    PostgreSQL has no ``character varying + interval`` operator, so a shift
    applied to the text itself fails the whole query. Date-only text moves by
    whole days, as a ``DATE`` column does.
    """
    dataset = _pg_dataset(offset, "VARCHAR(19)")
    dataset.columns[0].python_date_format = python_date_format

    sql = _pg_grained_axis_sql(dataset, adhoc, mocker, app)

    assert f"DATE_TRUNC('day', {parsed} + INTERVAL '{shift}' HOUR)" in sql, sql
    assert "loan_date + INTERVAL" not in sql, sql


@pytest.mark.parametrize("adhoc", [False, True])
@pytest.mark.parametrize(
    ("python_date_format", "column_type", "from_db_extra"),
    [
        ("%d/%m/%Y", "VARCHAR(10)", False),
        ("%Y-%m-%d", "VARCHAR(10)", False),
        ("%Y-%m-%d", "VARCHAR(10)", True),
        (None, "DATE", False),
    ],
)
@pytest.mark.parametrize(
    ("offset", "days", "start", "end"),
    [
        (1, 0, datetime(2026, 8, 1), datetime(2026, 9, 1)),
        (-1, 0, datetime(2026, 8, 1), datetime(2026, 9, 1)),
        (25, 1, datetime(2026, 7, 31), datetime(2026, 8, 31)),
        (-25, -1, datetime(2026, 8, 2), datetime(2026, 9, 2)),
    ],
)
def test_postgres_date_only_text_axis_and_range_move_by_the_same_whole_days(
    offset: int,
    days: int,
    start: datetime,
    end: datetime,
    python_date_format: str | None,
    column_type: str,
    from_db_extra: bool,
    adhoc: bool,
    mocker: MockerFixture,
    app: Flask,
) -> None:
    """With a time range, date-only text picks and buckets the days ``DATE`` does.

    An axis moved by the full offset while its bounds are cut to the day would
    chart the day before the range and drop the range's last day.
    """
    dataset = _pg_dataset(offset, column_type)
    if from_db_extra:
        dataset.database.extra = json.dumps(
            {"python_date_format_by_column_name": {"loan_date": python_date_format}}
        )
    else:
        dataset.columns[0].python_date_format = python_date_format

    sql = _pg_grained_axis_sql(
        dataset, adhoc, mocker, app, (datetime(2026, 8, 1), datetime(2026, 9, 1))
    )

    if days:
        assert f"+ INTERVAL '{days * 24}' HOUR" in sql, sql
    else:
        assert "INTERVAL" not in sql, sql
    if python_date_format == "%d/%m/%Y":
        bounds = [f"CAST('{day:%Y-%m-%d} 00:00:00.000000'" for day in (start, end)]
    elif python_date_format:
        bounds = [f"'{day:%Y-%m-%d}'" for day in (start, end)]
    else:
        bounds = [f"TO_DATE('{day:%Y-%m-%d}'" for day in (start, end)]
    assert f">= {bounds[0]}" in sql, sql
    assert f"< {bounds[1]}" in sql, sql


@pytest.mark.parametrize(
    ("engine_spec", "column_type", "python_date_format", "expected"),
    [
        (PostgresEngineSpec, "VARCHAR(10)", "%Y-%m-%d", 0),
        (PostgresEngineSpec, "VARCHAR(7)", "%Y-%m", 0),
        (PostgresEngineSpec, "VARCHAR(10)", "%d/%m/%Y", 0),
        (PostgresEngineSpec, "VARCHAR(19)", "%Y-%m-%d %H:%M:%S", 1),
        (PostgresEngineSpec, "VARCHAR(10)", "epoch_s", 1),
        (PostgresEngineSpec, "VARCHAR(10)", None, 1),
        (PostgresEngineSpec, "VARCHAR(10)", "", 1),
        (PostgresEngineSpec, "TIMESTAMP", "%Y-%m-%d", 1),
        (PostgresEngineSpec, "INTEGER", "%Y%m%d", 1),
        (PostgresEngineSpec, None, "%Y-%m-%d", 1),
        # These write text bounds with their time of day.
        (CockroachDbEngineSpec, "VARCHAR(10)", "%Y-%m-%d", 1),
        (SqliteEngineSpec, "VARCHAR(10)", "%Y-%m-%d", 1),
    ],
)
def test_only_date_only_text_with_day_bounds_drops_a_subday_offset(
    engine_spec: type[BaseEngineSpec],
    column_type: str | None,
    python_date_format: str | None,
    expected: int,
) -> None:
    """Other text, and text compared with exact bounds, keeps the full offset."""
    for sign in (1, -1):
        assert (
            get_effective_hours_offset(
                engine_spec,
                column_type,
                sign,
                python_date_format=python_date_format,
            )
            == sign * expected
        )


@pytest.mark.parametrize(
    ("column_type", "expected"),
    [("VARCHAR(10)", "172800 seconds ago"), ("TIMESTAMP", "86400 seconds ago")],
)
def test_inherited_period_is_aligned_with_the_offset_the_axis_used(
    column_type: str, expected: str
) -> None:
    """The comparison is aligned on the buckets the SQL axis returned: Jul 30 to
    Aug 1 for date-only text, Jul 31 to Aug 1 where the hour counts."""
    dataset = _pg_dataset(1, column_type)
    dataset.columns[0].python_date_format = "%Y-%m-%d"
    query = QueryObject(
        datasource=dataset, granularity="loan_date", columns=["__timestamp"]
    )

    assert (
        dataset._inherit_alignment_offset(
            datetime(2026, 8, 1),
            datetime(2026, 7, 30, 23, 30),
            "P1D",
            _SqlTimeColumn(
                values=pd.DatetimeIndex([]),
                index=pd.RangeIndex(0),
                display=DateColumn(col_label="__timestamp"),
                shifted_in_sql=True,
            ),
            query,
        )
        == expected
    )


def test_sqlite_date_only_text_range_still_selects_the_requested_days(
    mocker: MockerFixture,
) -> None:
    """SQLite compares text with a bound that keeps its time of day.

    ``'2026-07-01' < '2026-07-01 00:00:00'`` as text, so dropping the offset from
    these bounds would lose the first day of the range and add one after it.
    """
    table, _engine = _sqlite_dataset(
        mocker, 1, "VARCHAR(10)", ["2026-06-30", "2026-07-01", "2026-09-30"]
    )
    table.columns[0].python_date_format = "%Y-%m-%d"

    result = table.get_query_result(_physical_axis_query(table, "P1D"))

    assert sorted(result.df["__timestamp"]) == [
        pd.Timestamp("2026-07-01"),
        pd.Timestamp("2026-09-30"),
    ]


@pytest.mark.parametrize("adhoc", [False, True])
@pytest.mark.parametrize(
    ("column_type", "offset", "expected"),
    [
        ("TIMESTAMP", 1, "DATE_TRUNC('day', loan_date + INTERVAL '1' HOUR)"),
        (
            "DATE",
            24,
            "CAST(DATE_TRUNC('day', loan_date + INTERVAL '24' HOUR) AS DATE)",
        ),
    ],
)
def test_postgres_native_temporal_axis_offset_sql_is_unchanged(
    column_type: str,
    offset: int,
    expected: str,
    adhoc: bool,
    mocker: MockerFixture,
    app: Flask,
) -> None:
    """TIMESTAMP and DATE columns need no parsing and are shifted as they are."""
    sql = _pg_grained_axis_sql(_pg_dataset(offset, column_type), adhoc, mocker, app)

    assert expected in sql, sql


@pytest.mark.parametrize("adhoc", [False, True])
@pytest.mark.parametrize(
    ("python_date_format", "units", "converted"),
    [
        ("epoch_s", 1, "(timestamp 'epoch' + (loan_date) * interval '1 second')"),
        (
            "epoch_ms",
            1_000,
            "(timestamp 'epoch' + (loan_date) * interval '1 millisecond')",
        ),
    ],
)
@pytest.mark.parametrize("offset", [1, -1, 25])
def test_postgres_epoch_axis_offset_is_applied_after_converting(
    offset: int,
    python_date_format: str,
    units: int,
    converted: str,
    adhoc: bool,
    mocker: MockerFixture,
    app: Flask,
) -> None:
    """An epoch column is converted once, then shifted, then truncated, and its
    bounds move back by the same hours.

    PostgreSQL has no ``bigint + interval`` operator, so a shift applied to the
    number itself fails the whole query.
    """
    dataset = _pg_dataset(offset, "BIGINT")
    dataset.columns[0].python_date_format = python_date_format
    start, end = datetime(2026, 8, 1), datetime(2026, 9, 1)

    sql = _pg_grained_axis_sql(dataset, adhoc, mocker, app, (start, end))

    axis = f"DATE_TRUNC('day', {converted} + INTERVAL '{offset}' HOUR)"
    assert f"SELECT {axis} AS" in sql, sql
    assert f"GROUP BY {axis}" in sql, sql
    first, last = (
        int((bound - timedelta(hours=offset)).replace(tzinfo=timezone.utc).timestamp())
        * units
        for bound in (start, end)
    )
    assert f"loan_date >= {first} AND loan_date < {last}" in sql, sql


def _epoch_dataset(
    mocker: MockerFixture, offset: int, python_date_format: str, rows: list[str]
) -> SqlaTable:
    """An executable SQLite dataset storing ``rows`` as epoch numbers."""
    units = {"epoch_s": 1, "epoch_ms": 1_000, "epoch_us": 1_000_000}
    table, engine = _sqlite_dataset(mocker, offset, "BIGINT", [])
    connection = engine.raw_connection()
    connection.executemany(
        "INSERT INTO events VALUES (?, 1)",
        [
            (int(pd.Timestamp(row).timestamp()) * units[python_date_format],)
            for row in rows
        ],
    )
    connection.commit()
    table.columns[0].python_date_format = python_date_format
    return table


@pytest.mark.parametrize("adhoc", [False, True])
@pytest.mark.parametrize("python_date_format", ["epoch_s", "epoch_ms", "epoch_us"])
@pytest.mark.parametrize("time_grain", [None, "P1D"])
@pytest.mark.parametrize("offset", [0, 1, -1, 25])
def test_epoch_axis_and_range_agree_in_chart_data(
    offset: int,
    time_grain: str | None,
    python_date_format: str,
    adhoc: bool,
    mocker: MockerFixture,
) -> None:
    """A chart on an epoch column shifts each row once and keeps the rows whose
    shifted time is in the range, with and without a grain.

    The command runs the whole path: generated SQL, execution and the pandas
    normalization, which must not add the offset again.
    """
    rows = [
        str(stamp)
        for stamp in pd.date_range("2026-06-28 00:30", "2026-07-06 00:30", freq="h")
    ]
    table = _epoch_dataset(mocker, offset, python_date_format, rows)
    start, end = pd.Timestamp("2026-07-01"), pd.Timestamp("2026-07-04")
    axis: AdhocColumn = {
        "sqlExpression": "ts",
        "label": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
    }
    if time_grain:
        axis["timeGrain"] = time_grain
    query = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[axis] if adhoc else [],
        granularity="ts",
        from_dttm=start,
        to_dttm=end,
        is_timeseries=not adhoc,
        extras={"time_grain_sqla": time_grain} if time_grain else {},
        row_limit=1000,
    )
    context = QueryContext(
        datasource=table,
        queries=[query],
        slice_=None,
        form_data={},
        result_type=ChartDataResultType.FULL,
        result_format=ChartDataResultFormat.JSON,
        force=True,
        cache_values={"queries": [{}]},
    )

    [payload] = ChartDataCommand(context).run()["queries"]

    shifted = [pd.Timestamp(row) + pd.Timedelta(hours=offset) for row in rows]
    expected = Counter(
        stamp.floor("D") if time_grain else stamp
        for stamp in shifted
        if start <= stamp < end
    )
    label = "ts" if adhoc else "__timestamp"
    assert {
        pd.Timestamp(row[label]): row["ct"] for row in payload["data"]
    } == expected, payload["query"]


@pytest.mark.parametrize("offset", [1, -1, 25])
def test_epoch_time_comparison_pairs_the_same_days(
    offset: int, mocker: MockerFixture
) -> None:
    """The comparison period of an epoch axis is shifted like the main one."""
    rows = [
        str(stamp)
        for stamp in pd.date_range("2026-06-20 00:30", "2026-07-12 00:30", freq="h")
    ]
    table = _epoch_dataset(mocker, offset, "epoch_ms", rows)
    query = _physical_axis_query(table, "P1D")
    query.from_dttm = datetime(2026, 7, 8)
    query.to_dttm = datetime(2026, 7, 10)
    query.time_range = "2026-07-08 : 2026-07-10"
    query.columns = ["__timestamp"]
    query.time_offsets = ["1 week ago"]
    # One extra row on Jul 1, so a comparison off by a day shows.
    with table.database.get_sqla_engine() as engine:
        connection = engine.raw_connection()
        extra = pd.Timestamp("2026-07-01 12:00") - pd.Timedelta(hours=offset)
        connection.execute(
            "INSERT INTO events VALUES (?, 1)", (int(extra.timestamp()) * 1000,)
        )
        connection.commit()

    result = table.get_query_result(query).df

    assert result["__timestamp"].tolist() == [
        pd.Timestamp("2026-07-08"),
        pd.Timestamp("2026-07-09"),
    ]
    assert result["ct"].tolist() == [24, 24]
    assert result["ct__1 week ago"].tolist() == [25, 24]


def test_only_text_and_epoch_columns_are_converted_before_the_shift() -> None:
    """The conversion leaves timestamp columns, and SQLite text, untouched."""
    text_column = column("ts", type_=String(10))
    timestamp_column = column("ts", type_=DateTime())
    epoch_column = column("ts", type_=BigInteger())

    parsed = PostgresEngineSpec.get_parsed_temporal_column_expr(text_column, None)

    assert str(parsed.compile(dialect=postgresql.dialect())) == (
        "CAST(ts AS TIMESTAMP)"
    )
    assert isinstance(parsed.type, DateTime)
    assert (
        PostgresEngineSpec.get_parsed_temporal_column_expr(timestamp_column, None)
        is timestamp_column
    )
    # SQLite's DATETIME() shift reads ISO text directly.
    assert (
        SqliteEngineSpec.get_parsed_temporal_column_expr(text_column, None)
        is text_column
    )
    assert (
        BaseEngineSpec.get_parsed_temporal_column_expr(text_column, "%Y-%m-%d")
        is text_column
    )
    for engine_spec, sql in (
        (PostgresEngineSpec, "(timestamp 'epoch' + (ts) * interval '1 second')"),
        (SqliteEngineSpec, "datetime(ts, 'unixepoch')"),
    ):
        converted = engine_spec.get_parsed_temporal_column_expr(epoch_column, "epoch_s")
        assert str(converted.compile(dialect=postgresql.dialect())) == sql
        assert isinstance(converted.type, DateTime)


def test_hours_offset_is_applied_before_time_grain_truncation(
    mocker: MockerFixture, session: Session
) -> None:
    """A row near a day boundary must be bucketed by the grain using its
    offset-shifted (local) time, not its raw time.

    Raw ``2026-08-01 23:30`` at a +1h dataset offset is locally ``2026-08-02
    00:30``; under a daily grain it belongs to 2026-08-02. The bug truncates the
    raw value to 2026-08-01 in the database and only then adds the offset in
    pandas, so the row is mislabeled as 2026-08-01 (a full day early).
    """
    SqlaTable.metadata.create_all(session.get_bind())

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    connection = engine.raw_connection()
    connection.execute("CREATE TABLE events (ts TIMESTAMP, val INTEGER)")
    # Boundary row (local day 2026-08-02) and a same-local-day daytime row.
    connection.execute("INSERT INTO events VALUES ('2026-08-01 23:30:00', 1)")
    connection.execute("INSERT INTO events VALUES ('2026-08-02 10:00:00', 1)")
    connection.commit()

    @contextmanager
    def mock_get_sqla_engine(catalog=None, schema=None, **kwargs):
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

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="events",
        main_dttm_col="ts",
        offset=1,
        columns=[
            TableColumn(column_name="ts", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="val", type="INTEGER"),
        ],
    )

    from superset.common.query_object import QueryObject

    query_object = QueryObject(
        datasource=table,
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        columns=[],
        granularity="ts",
        from_dttm=pd.Timestamp("2026-07-01"),
        to_dttm=pd.Timestamp("2026-10-01"),
        is_timeseries=True,
        extras={"time_grain_sqla": "P1D"},
        filters=[
            {"col": "ts", "op": "TEMPORAL_RANGE", "val": "2026-07-01 : 2026-10-01"}
        ],
        row_limit=100,
    )

    result = table.get_query_result(query_object)
    bucket_days = {ts.date() for ts in result.df["__timestamp"]}

    # Both rows are locally on 2026-08-02, so every bucket must be 2026-08-02.
    # The bug leaves the boundary row on 2026-08-01.
    assert date(2026, 8, 1) not in bucket_days, (
        "Row raw 2026-08-01 23:30 (local 2026-08-02 00:30) was bucketed to "
        f"2026-08-01, a day early. Buckets: {sorted(bucket_days)}"
    )
    assert bucket_days == {date(2026, 8, 2)}, (
        f"All rows should bucket to 2026-08-02; got {sorted(bucket_days)}"
    )


@pytest.mark.parametrize("adhoc", [False, True])
@pytest.mark.parametrize("offset", [1, -1])
def test_grained_drill_equality_returns_the_segment_rows_with_hours_offset(
    mocker: MockerFixture,
    offset: int,
    adhoc: bool,
) -> None:
    """Drill equality uses the same shifted bucket as the segment grouping."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=offset,
        column_type="TIMESTAMP",
        rows=[
            "2026-08-01 23:30:00",
            "2026-08-02 00:30:00",
            "2026-08-02 01:30:00",
            "2026-08-02 23:30:00",
        ],
    )
    grouped = table.get_query_result(_physical_axis_query(table, time_grain="P1D"))
    segment = grouped.df.loc[grouped.df["__timestamp"] == pd.Timestamp("2026-08-02")]
    expected_count = 3 if offset == 1 else 2
    assert segment["ct"].tolist() == [expected_count]
    col: str | AdhocColumn = "ts"
    if adhoc:
        col = {
            "sqlExpression": "ts",
            "label": "ts",
            "isColumnReference": True,
            "columnType": "BASE_AXIS",
            "timeGrain": "P1D",
        }
    query = QueryObject(
        datasource=table,
        columns=["ts", "val"],
        metrics=[],
        is_timeseries=False,
        filters=[
            {
                "col": col,
                "op": "==",
                "val": "2026-08-02 00:00:00" if adhoc else 1785628800000,
                "grain": "P1D",
            }
        ],
    )
    detail = table.get_query_result(query)
    assert len(detail.df) == expected_count
    assert detail.df["val"].tolist() == [1] * expected_count
    expected_rows = (
        ["2026-08-01 23:30:00", "2026-08-02 00:30:00", "2026-08-02 01:30:00"]
        if offset == 1
        else ["2026-08-02 01:30:00", "2026-08-02 23:30:00"]
    )
    assert sorted(pd.to_datetime(detail.df["ts"]).tolist()) == [
        pd.Timestamp(value) for value in expected_rows
    ]


@pytest.mark.parametrize("offset,expected_count", [(1, 3), (-1, 2)])
def test_grained_drill_filter_by_adhoc_label_applies_hours_offset(
    mocker: MockerFixture,
    offset: int,
    expected_count: int,
) -> None:
    """A filter referring to an adhoc axis by label uses its shifted expression."""
    table, _engine = _sqlite_dataset(
        mocker,
        offset=offset,
        column_type="TIMESTAMP",
        rows=[
            "2026-08-01 23:30:00",
            "2026-08-02 00:30:00",
            "2026-08-02 01:30:00",
            "2026-08-02 23:30:00",
        ],
    )
    axis: AdhocColumn = {
        "sqlExpression": "ts",
        "label": "bucket",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    result = table.get_query_result(
        QueryObject(
            datasource=table,
            columns=[axis],
            metrics=[
                {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}
            ],
            is_timeseries=False,
            filters=[{"col": "bucket", "op": "==", "val": "2026-08-02 00:00:00"}],
        )
    )
    assert result.df["ct"].tolist() == [expected_count]


@pytest.mark.parametrize("supports_sql_shift", [False, True])
@pytest.mark.parametrize(
    "filter_path", ["physical", "verbose", "timestamp", "adhoc", "label"]
)
@pytest.mark.parametrize("offset", [0, 1, -1, 25, -25])
@pytest.mark.parametrize("operator", ["==", "!=", "IN", "NOT IN", ">", "<", ">=", "<="])
def test_grained_drill_matches_every_bucket_with_hours_offset(
    mocker: MockerFixture,
    supports_sql_shift: bool,
    filter_path: str,
    offset: int,
    operator: str,
) -> None:
    """Bucket comparisons invert display-only offsets for every operand."""
    mocker.patch.object(
        SqliteEngineSpec, "supports_temporal_column_shift", supports_sql_shift
    )
    raw_rows = [
        "2026-08-01 23:30:00",
        "2026-08-02 00:30:00",
        "2026-08-02 01:30:00",
        "2026-08-02 23:30:00",
    ]
    table, _engine = _sqlite_dataset(mocker, offset, "TIMESTAMP", raw_rows)
    table.columns[0].verbose_name = "Event time"
    axis: AdhocColumn = {
        "sqlExpression": "ts",
        "label": "bucket" if filter_path == "label" else "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    grouped_query = _physical_axis_query(table, time_grain="P1D")
    if filter_path in {"adhoc", "label"}:
        grouped_query = QueryObject(
            datasource=table,
            columns=[axis],
            metrics=[
                {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}
            ],
            is_timeseries=False,
        )
    grouped = table.get_query_result(grouped_query)
    bucket_label = (
        str(axis["label"]) if filter_path in {"adhoc", "label"} else "__timestamp"
    )
    assert grouped.df["ct"].sum() == len(raw_rows)
    expected_buckets = [
        (pd.Timestamp(value) + pd.Timedelta(hours=offset)).floor("D")
        if supports_sql_shift
        else pd.Timestamp(value).floor("D")
        + pd.Timedelta(hours=0 if filter_path == "label" else offset)
        for value in raw_rows
    ]
    for _, segment in grouped.df.iterrows():
        bucket = pd.Timestamp(segment[bucket_label])
        matching_buckets = [
            expected_bucket
            for expected_bucket in expected_buckets
            if {
                "==": expected_bucket == bucket,
                "!=": expected_bucket != bucket,
                "IN": expected_bucket == bucket,
                "NOT IN": expected_bucket != bucket,
                ">": expected_bucket > bucket,
                "<": expected_bucket < bucket,
                ">=": expected_bucket >= bucket,
                "<=": expected_bucket <= bucket,
            }[operator]
        ]
        assert segment["ct"] == expected_buckets.count(bucket)
        expected_rows = sorted(
            pd.Timestamp(value)
            for value, expected_bucket in zip(raw_rows, expected_buckets, strict=True)
            if expected_bucket in matching_buckets
        )
        filter_columns: dict[str, str | AdhocColumn] = {
            "physical": "ts",
            "verbose": "Event time",
            "timestamp": "__timestamp",
            "adhoc": axis,
            "label": "bucket",
        }
        filter_column = filter_columns[filter_path]
        # Adhoc filter values use SQL-formatted dates; physical columns exercise
        # epoch coercion into an engine-native timestamp literal.
        value = (
            str(bucket)
            if filter_path in {"adhoc", "label"}
            else int(bucket.value // 10**6)
        )
        query = QueryObject(
            datasource=table,
            columns=[axis] if filter_path == "label" else ["ts", "val"],
            metrics=[
                {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}
            ]
            if filter_path == "label"
            else [],
            is_timeseries=filter_path == "timestamp",
            granularity="ts" if filter_path == "timestamp" else None,
            filters=[
                {
                    "col": filter_column,
                    "op": operator,
                    "val": [value] if operator in {"IN", "NOT IN"} else value,
                    **({} if filter_path in {"adhoc", "label"} else {"grain": "P1D"}),
                }
            ],
        )
        detail = table.get_query_result(query)
        if filter_path == "label":
            actual = sorted(
                zip(
                    pd.to_datetime(detail.df["bucket"]),
                    detail.df["ct"],
                    strict=True,
                )
            )
            expected = sorted(
                (value, matching_buckets.count(value))
                for value in dict.fromkeys(matching_buckets)
            )
            assert actual == expected
        else:
            assert len(detail.df) == len(expected_rows)
            # A timeseries detail query also normalizes its returned time axis.
            if filter_path == "timestamp":
                expected_rows = [
                    value + pd.Timedelta(hours=offset) for value in expected_rows
                ]
            assert sorted(pd.to_datetime(detail.df["ts"]).tolist()) == expected_rows


@pytest.mark.parametrize("supports_sql_shift", [True, False])
@pytest.mark.parametrize("axis_kind", ["physical", "expression"])
@pytest.mark.parametrize("zone", ["America", "Not/AZone"])
def test_an_ignored_timezone_name_leaves_the_hours_offset_everywhere(
    mocker: MockerFixture,
    dataset_timezone_flag: Callable[[bool], None],
    zone: str,
    axis_kind: str,
    supports_sql_shift: bool,
) -> None:
    """Buckets, labels and bucket filters are those of a dataset without a zone."""
    mocker.patch.object(
        SqliteEngineSpec, "supports_temporal_column_shift", supports_sql_shift
    )
    mocker.patch(
        "superset.connectors.sqla.models.get_columns_description",
        return_value=[{"is_dttm": True, "type": "TIMESTAMP"}],
    )
    rows = ["2026-08-01 23:30:00", "2026-08-02 00:30:00", "2026-08-02 23:30:00"]
    axis: AdhocColumn = {
        "sqlExpression": "datetime(ts)",
        "label": "bucket",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }

    def answers(extra: str | None) -> list[list[tuple[str, int]]]:
        table, _engine = _sqlite_dataset(mocker, 1, "TIMESTAMP", rows)
        table.extra = extra
        grouped = table.get_query_result(
            _physical_axis_query(table, time_grain="P1D")
            if axis_kind == "physical"
            else QueryObject(
                datasource=table,
                columns=[axis],
                metrics=_physical_axis_query(table, None).metrics,
                is_timeseries=False,
            )
        ).df
        label = "__timestamp" if axis_kind == "physical" else "bucket"
        labels = grouped[label].tolist()
        found = [
            list(zip(map(str, labels), grouped["ct"].tolist(), strict=True)),
        ]
        for bucket in map(pd.Timestamp, labels if axis_kind == "physical" else []):
            query = QueryObject(
                datasource=table,
                columns=["ts"],
                metrics=[],
                is_timeseries=False,
                filters=[
                    {
                        "col": "ts",
                        "op": "==",
                        "val": int(bucket.value // 10**6),
                        "grain": "P1D",
                    }
                ],
            )
            detail = table.get_query_result(query).df
            found.append([(str(value), 1) for value in detail["ts"]])
        return found

    expected = answers(None)
    assert sum(ct for _bucket, ct in expected[0]) == len(rows)
    assert answers(json.dumps({"timezone": zone})) == expected


@pytest.mark.parametrize("axis_kind", ["physical", "expression"])
@pytest.mark.parametrize("zone", ["America", "Not/AZone", "localtime"])
def test_with_the_flag_off_a_zone_name_keeps_the_offset_out_of_the_buckets(
    mocker: MockerFixture,
    dataset_timezone_flag: Callable[[bool], None],
    zone: str,
    axis_kind: str,
) -> None:
    """It always did, also when the name is unusable."""
    dataset_timezone_flag(False)
    mocker.patch.object(SqliteEngineSpec, "supports_temporal_column_shift", True)
    mocker.patch(
        "superset.connectors.sqla.models.get_columns_description",
        return_value=[{"is_dttm": True, "type": "TIMESTAMP"}],
    )
    axis: AdhocColumn = {
        "sqlExpression": "datetime(ts)",
        "label": "bucket",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }

    def sql(extra: str | None, offset: int) -> str:
        table, _engine = _sqlite_dataset(
            mocker, offset, "TIMESTAMP", ["2026-08-01 23:30:00"]
        )
        table.extra = extra
        return table.get_query_str(
            {
                "columns": ["ts"] if axis_kind == "physical" else [axis],
                "metrics": [],
                "granularity": "ts" if axis_kind == "physical" else None,
                "is_timeseries": axis_kind == "physical",
                "extras": {"time_grain_sqla": "P1D"},
                "from_dttm": None,
                "to_dttm": None,
                "filter": [],
            }
        )

    stored = json.dumps({"timezone": zone})
    assert sql(stored, 3) == sql(None, 0) != sql(None, 3)


@pytest.mark.parametrize(
    "value,expected",
    [
        (1785632400000, 1785628800000),
        (1785632400000.0, 1785628800000.0),
        ("1785632400000", "1785628800000"),
        ("2026-08-02T01:00:00", "2026-08-02 00:00:00"),
        (datetime(2026, 8, 2, 1), datetime(2026, 8, 2)),
        ([1785632400000, None], [1785628800000, None]),
        (None, None),
        (True, True),
        ("not a date", "not a date"),
    ],
)
def test_display_only_bucket_offset_value_formats(
    value: FilterValues | None, expected: FilterValues | None
) -> None:
    """Fallback shifts retain value types and preserve invalid or null values."""
    assert (
        ExploreMixin.filter_values_handler(
            values=value,
            operator="IN" if isinstance(value, list) else "==",
            target_generic_type=GenericDataType.TEMPORAL,
            is_list_target=isinstance(value, list),
            temporal_offset_hours=1,
        )
        == expected
    )


@pytest.mark.parametrize("supports_sql_shift", [False, True])
@pytest.mark.parametrize("offset", [1, -1])
@pytest.mark.parametrize("operator", ["==", "IN", "NOT IN"])
def test_grained_drill_with_dataset_timezone_ignores_hours_offset(
    mocker: MockerFixture, supports_sql_shift: bool, offset: int, operator: str
) -> None:
    """Dataset timezone takes precedence over Hours offset on both engine paths."""
    mocker.patch.object(
        SqliteEngineSpec, "supports_temporal_column_shift", supports_sql_shift
    )
    table, _engine = _sqlite_dataset(
        mocker, offset, "TIMESTAMP", ["2026-08-01 23:30:00", "2026-08-02 00:30:00"]
    )
    table.extra = '{"timezone": "UTC"}'
    grouped = table.get_query_result(_physical_axis_query(table, time_grain="P1D"))
    assert grouped.df["__timestamp"].tolist() == [
        pd.Timestamp("2026-08-01"),
        pd.Timestamp("2026-08-02"),
    ]
    assert grouped.df["ct"].tolist() == [1, 1]
    for bucket in grouped.df["__timestamp"]:
        detail = table.get_query_result(
            QueryObject(
                datasource=table,
                columns=["ts", "val"],
                metrics=[],
                is_timeseries=False,
                filters=[
                    {
                        "col": "ts",
                        "op": operator,
                        "grain": "P1D",
                        "val": [int(bucket.value // 10**6)]
                        if operator in {"IN", "NOT IN"}
                        else int(bucket.value // 10**6),
                    }
                ],
            )
        )
        assert len(detail.df) == 1


@pytest.mark.parametrize("supports_sql_shift", [False, True])
@pytest.mark.parametrize("offset", [1, -1])
@pytest.mark.parametrize("operator", ["IN", "NOT IN"])
def test_grained_membership_filter_shifts_each_bucket_value(
    mocker: MockerFixture, supports_sql_shift: bool, offset: int, operator: str
) -> None:
    """Multi-bucket filters invert every displayed operand without losing NULL."""
    mocker.patch.object(
        SqliteEngineSpec, "supports_temporal_column_shift", supports_sql_shift
    )
    raw_rows = [
        "2026-08-01 12:30:00",
        "2026-08-02 12:30:00",
        "2026-08-03 12:30:00",
    ]
    table, engine = _sqlite_dataset(mocker, offset, "TIMESTAMP", raw_rows)
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO events VALUES (NULL, 1)")
    grouped = table.get_query_result(_physical_axis_query(table, time_grain="P1D"))
    buckets = sorted(pd.to_datetime(grouped.df["__timestamp"]).dropna())
    assert len(buckets) == 3
    assert grouped.df["ct"].sum() == 3
    # Select nonadjacent buckets, so NOT IN must retain the middle bucket.
    values: FilterValues = [
        int(buckets[0].value // 10**6),
        int(buckets[2].value // 10**6),
        None,
    ]
    detail = table.get_query_result(
        QueryObject(
            datasource=table,
            columns=["ts", "val"],
            metrics=[],
            is_timeseries=False,
            filters=[{"col": "ts", "op": operator, "val": values, "grain": "P1D"}],
        )
    )
    if operator == "IN":
        assert len(detail.df) == 3
        assert pd.to_datetime(detail.df["ts"]).isna().sum() == 1
        expected_rows = [pd.Timestamp(raw_rows[0]), pd.Timestamp(raw_rows[2])]
    else:
        assert len(detail.df) == 1
        assert pd.to_datetime(detail.df["ts"]).isna().sum() == 0
        expected_rows = [pd.Timestamp(raw_rows[1])]
    assert sorted(pd.to_datetime(detail.df["ts"]).dropna()) == expected_rows


@pytest.mark.parametrize("supports_sql_shift", [False, True])
@pytest.mark.parametrize("offset", [1, -1])
@pytest.mark.parametrize("operator", ["==", "IN", "NOT IN"])
def test_grained_drill_with_invalid_dataset_timezone_uses_hours_offset(
    mocker: MockerFixture, supports_sql_shift: bool, offset: int, operator: str
) -> None:
    """An unresolvable timezone falls back to Hours offset in pandas and filters."""
    mocker.patch.object(
        SqliteEngineSpec, "supports_temporal_column_shift", supports_sql_shift
    )
    raw_rows = ["2026-08-01 23:30:00", "2026-08-02 00:30:00"]
    table, _engine = _sqlite_dataset(mocker, offset, "TIMESTAMP", raw_rows)
    table.extra = '{"timezone": "Not/A_Zone"}'
    grouped = table.get_query_result(_physical_axis_query(table, time_grain="P1D"))
    # The SQL shift needs no configured timezone, so grouping stays unshifted
    # on both engine groups; pandas then adds the Hours offset to each label.
    assert grouped.df["__timestamp"].tolist() == [
        pd.Timestamp("2026-08-01") + pd.Timedelta(hours=offset),
        pd.Timestamp("2026-08-02") + pd.Timedelta(hours=offset),
    ]
    assert grouped.df["ct"].tolist() == [1, 1]
    for bucket in grouped.df["__timestamp"]:
        value = int(bucket.value // 10**6)
        detail = table.get_query_result(
            QueryObject(
                datasource=table,
                columns=["ts", "val"],
                metrics=[],
                is_timeseries=False,
                filters=[
                    {
                        "col": "ts",
                        "op": operator,
                        "grain": "P1D",
                        "val": [value] if operator in {"IN", "NOT IN"} else value,
                    }
                ],
            )
        )
        assert len(detail.df) == 1


@pytest.mark.parametrize("supports_sql_shift", [False, True])
@pytest.mark.parametrize("offset", [0, 1, -1])
def test_drill_by_bucket_range_returns_the_segment_rows_with_hours_offset(
    mocker: MockerFixture, supports_sql_shift: bool, offset: int
) -> None:
    """
    Drill by drops a filter grain, so a grained segment is sent as the
    TEMPORAL_RANGE of its displayed bucket (the shape the Sunburst and
    Timeseries Drill by requests carry after convertFilter).
    """
    mocker.patch.object(
        SqliteEngineSpec, "supports_temporal_column_shift", supports_sql_shift
    )
    raw_rows = [
        "2026-08-01 23:30:00",
        "2026-08-02 00:30:00",
        "2026-08-02 12:00:00",
        "2026-08-02 23:30:00",
    ]
    table, _engine = _sqlite_dataset(mocker, offset, "TIMESTAMP", raw_rows)
    grouped = table.get_query_result(_physical_axis_query(table, time_grain="P1D"))
    assert grouped.df["ct"].sum() == len(raw_rows)
    for _, segment in grouped.df.iterrows():
        since = pd.Timestamp(segment["__timestamp"])
        until = since + pd.Timedelta(days=1)
        detail = table.get_query_result(
            QueryObject(
                datasource=table,
                columns=["ts", "val"],
                metrics=[],
                is_timeseries=False,
                filters=[
                    {
                        "col": "ts",
                        "op": "TEMPORAL_RANGE",
                        "val": f"{since:%Y-%m-%dT%H:%M:%S} : {until:%Y-%m-%dT%H:%M:%S}",
                    }
                ],
            )
        )
        assert len(detail.df) == segment["ct"]


@pytest.mark.parametrize(
    "value,expected",
    [
        (1785628800000, "= 1785628800000"),
        ("2026-08-02T00:00:00", "= '2026-08-02T00:00:00'"),
    ],
)
def test_adhoc_label_drill_comparator_is_not_coerced(
    mocker: MockerFixture, app: Flask, value: FilterValues, expected: str
) -> None:
    """
    A filter on an adhoc x-axis label reaches SQL as sent, so Drill by must send
    a datetime literal rather than an epoch integer.
    """
    table, _engine = _sqlite_dataset(mocker, 0, "TIMESTAMP", rows=[])
    axis: AdhocColumn = {
        "sqlExpression": "DATETIME(ts, 'start of day')",
        "label": "order_day",
        "columnType": "BASE_AXIS",
    }
    query_object = QueryObject(
        datasource=table,
        columns=[axis],
        metrics=[{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}],
        is_timeseries=False,
        filters=[{"col": "order_day", "op": "==", "val": value}],
    )
    with app.test_request_context():
        sql = table.get_query_str_extended(query_object.to_dict(), mutate=False).sql
    assert f"WHERE (DATETIME(ts, 'start of day')) {expected} " in sql


@pytest.mark.parametrize("supports_sql_shift", [False, True])
@pytest.mark.parametrize("dataset_timezone", ["America/Los_Angeles", "Asia/Kolkata"])
@pytest.mark.parametrize("offset", [0, 1, -1])
@pytest.mark.parametrize("operator", ["==", "!=", "<", "<=", ">", ">=", "IN", "NOT IN"])
def test_grained_drill_with_valid_dataset_timezone_matches_displayed_bucket(
    mocker: MockerFixture,
    supports_sql_shift: bool,
    dataset_timezone: str,
    offset: int,
    operator: str,
) -> None:
    """Displayed bucket labels are in the dataset timezone, so filters invert it."""
    mocker.patch.object(
        SqliteEngineSpec, "supports_temporal_column_shift", supports_sql_shift
    )
    raw_rows = [
        "2026-08-01 12:30:00",
        "2026-08-02 12:30:00",
        "2026-08-03 12:30:00",
    ]
    table, _engine = _sqlite_dataset(mocker, offset, "TIMESTAMP", raw_rows)
    table.extra = f'{{"timezone": "{dataset_timezone}"}}'
    grouped = table.get_query_result(_physical_axis_query(table, time_grain="P1D"))
    # Grouping truncates the stored UTC value; pandas then moves each label into
    # the dataset timezone (which overrides the Hours offset).
    zone = ZoneInfo(dataset_timezone)
    expected_labels = [
        pd.Timestamp(
            pd.Timestamp(day).tz_localize("UTC").astimezone(zone).replace(tzinfo=None)
        )
        for day in ("2026-08-01", "2026-08-02", "2026-08-03")
    ]
    assert grouped.df["__timestamp"].tolist() == expected_labels
    assert grouped.df["ct"].tolist() == [1, 1, 1]

    def _value(label: pd.Timestamp) -> int:
        return int(label.value // 10**6)

    # Compare scalars to the middle bucket to distinguish inclusive boundaries.
    # Membership selects nonadjacent buckets, so NOT IN keeps the middle one.
    is_membership = operator in {"IN", "NOT IN"}
    selected = expected_labels[::2] if is_membership else [expected_labels[1]]
    values: FilterValues = (
        _value(selected[0])
        if not is_membership
        else cast(FilterValues, [_value(x) for x in selected])
    )
    detail = table.get_query_result(
        QueryObject(
            datasource=table,
            columns=["ts", "val"],
            metrics=[],
            is_timeseries=False,
            filters=[
                {
                    "col": "ts",
                    "op": operator,
                    "grain": "P1D",
                    "val": values,
                }
            ],
        )
    )
    expected_raw = {
        "==": raw_rows[1:2],
        "!=": [raw_rows[0], raw_rows[2]],
        "<": raw_rows[:1],
        "<=": raw_rows[:2],
        ">": raw_rows[2:],
        ">=": raw_rows[1:],
        "IN": [raw_rows[0], raw_rows[2]],
        "NOT IN": [raw_rows[1]],
    }[operator]
    # A plain detail column is not a bucket label, so it keeps its stored UTC value.
    assert sorted(pd.to_datetime(detail.df["ts"]).tolist()) == [
        pd.Timestamp(value) for value in expected_raw
    ]


@pytest.mark.parametrize(
    "value,expected",
    [
        (1785628800000, 1785654000000),
        (1785628800000.0, 1785654000000.0),
        ("1785628800000", "1785654000000"),
        ("2026-08-02T00:00:00", "2026-08-02 07:00:00"),
        (datetime(2026, 8, 2), datetime(2026, 8, 2, 7)),
        ([1785628800000, None], [1785654000000, None]),
        (None, None),
        (True, True),
        ("not a date", "not a date"),
    ],
)
def test_display_only_bucket_timezone_value_formats(
    value: FilterValues | None, expected: FilterValues | None
) -> None:
    """A bucket label in the dataset timezone is converted back to UTC."""
    assert (
        ExploreMixin.filter_values_handler(
            values=value,
            operator="IN" if isinstance(value, list) else "==",
            target_generic_type=GenericDataType.TEMPORAL,
            is_list_target=isinstance(value, list),
            temporal_timezone="America/Los_Angeles",
        )
        == expected
    )


@pytest.mark.parametrize("as_iso_string", [False, True])
@pytest.mark.parametrize("is_list_target", [False, True])
def test_display_only_bucket_timezone_preserves_aware_values(
    as_iso_string: bool, is_list_target: bool
) -> None:
    """Aware operands retain their wall time and offset, even inside a list."""
    aware = datetime.fromisoformat("2026-08-02T00:00:00+05:30")
    value = aware.isoformat() if as_iso_string else aware
    result = ExploreMixin.filter_values_handler(
        values=[value] if is_list_target else value,
        operator="IN" if is_list_target else "==",
        target_generic_type=GenericDataType.TEMPORAL,
        is_list_target=is_list_target,
        temporal_offset_hours=1,
        temporal_timezone="America/Los_Angeles",
    )
    if is_list_target:
        assert isinstance(result, list)
        assert len(result) == 1
        result = result[0]
    if as_iso_string:
        assert result == value
    else:
        assert isinstance(result, datetime)
        # Datetime equality alone permits a different offset for the same instant.
        assert result.isoformat() == aware.isoformat()


@pytest.mark.parametrize(
    "column_type,expected",
    [("DATE", "2026-08-01"), ("TIMESTAMP", "2026-07-31 12:00:00")],
)
def test_grained_drill_value_conversion_skips_date_columns(
    mocker: MockerFixture, app: Flask, column_type: str, expected: str
) -> None:
    """A DATE column has no time of day, so its labels are never zone-converted."""
    table, _engine = _sqlite_dataset(mocker, 0, column_type, ["2026-08-01"])
    table.extra = '{"timezone": "Pacific/Auckland"}'
    query_object: QueryObjectDict = {
        "granularity": None,
        "from_dttm": None,
        "to_dttm": None,
        "is_timeseries": False,
        "filter": [{"col": "ts", "op": "==", "val": 1785542400000, "grain": "P1D"}],
        "metrics": [],
        "columns": ["ts", "val"],
    }
    with app.test_request_context():
        sql = table.get_query_str_extended(query_object, mutate=False).sql
    assert f"= '{expected}'" in sql, sql
