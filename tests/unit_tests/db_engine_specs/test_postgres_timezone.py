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
Time zone bucketing on PostgreSQL.

The buckets are checked by running the generated SQL on DuckDB, which has the same
``AT TIME ZONE`` and ``DATE_TRUNC``. ``tests/testcontainers`` repeats this on a real
server.
"""

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import column, literal_column, type_coerce, types
from sqlalchemy.dialects import postgresql

from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.constants import TimeGrain, UTC_LITERAL_KEY
from superset.db_engine_specs.aurora import (
    AuroraPostgresDataAPI,
    AuroraPostgresEngineSpec,
)
from superset.db_engine_specs.base import BaseEngineSpec
from superset.db_engine_specs.cockroachdb import CockroachDbEngineSpec
from superset.db_engine_specs.greenplum import GreenplumEngineSpec
from superset.db_engine_specs.materialize import MaterializeEngineSpec
from superset.db_engine_specs.postgres import (
    _ZONE_GRAINS,
    PostgresBaseEngineSpec,
    PostgresEngineSpec as spec,  # noqa: N813
)
from superset.db_engine_specs.redshift import RedshiftEngineSpec
from superset.db_engine_specs.risingwave import RisingWaveDbEngineSpec
from superset.exceptions import QueryObjectValidationError
from superset.models.core import Database

TZ = "'America/New_York'"
NAIVE = column("ts", types.DateTime())
AWARE = column("ts", postgresql.TIMESTAMP(timezone=True))
WALL = f"(ts AT TIME ZONE 'UTC' AT TIME ZONE {TZ})"
GRAINS = [grain for grain in PostgresBaseEngineSpec._time_grain_expressions if grain]


def _sql(
    col: Any = NAIVE,
    grain: str | None = TimeGrain.DAY,
    zone: Any = "America/New_York",
    pdf: str | None = None,
) -> str:
    expr = spec.get_timezone_timestamp_expr(col, pdf, grain, zone)
    return str(expr.compile(dialect=postgresql.dialect()))


def _plain_sql(
    col: Any, grain: str | None = TimeGrain.DAY, pdf: str | None = None
) -> str:
    expr = spec.get_timestamp_expr(col, pdf, grain)
    return str(expr.compile(dialect=postgresql.dialect()))


# --- buckets --------------------------------------------------------------------


@pytest.mark.parametrize("col,cast", [(NAIVE, "TIMESTAMP"), (AWARE, "TIMESTAMPTZ")])
@pytest.mark.parametrize(
    "zone,grain,utc,bucket",
    [
        # The day before and after the clocks go forward in New York: -5, then -4.
        ("America/New_York", "P1D", "2026-03-08 04:59", "2026-03-07 00:00"),
        ("America/New_York", "P1D", "2026-03-08 05:00", "2026-03-08 00:00"),
        ("America/New_York", "P1D", "2026-03-09 03:59", "2026-03-08 00:00"),
        ("America/New_York", "P1D", "2026-03-09 04:00", "2026-03-09 00:00"),
        ("America/New_York", "PT1H", "2026-03-08 06:59", "2026-03-08 01:00"),
        ("America/New_York", "PT1H", "2026-03-08 07:00", "2026-03-08 03:00"),
        # 01:00 happens twice, and both are the same label.
        ("America/New_York", "PT1H", "2026-11-01 05:30", "2026-11-01 01:00"),
        ("America/New_York", "PT1H", "2026-11-01 06:30", "2026-11-01 01:00"),
        ("America/New_York", "PT1H", "2026-11-01 07:00", "2026-11-01 02:00"),
        ("America/New_York", "PT5M", "2026-11-01 05:34", "2026-11-01 01:30"),
        ("America/New_York", "PT5M", "2026-11-01 06:34", "2026-11-01 01:30"),
        ("America/New_York", "P1W", "2026-03-09 03:59", "2026-03-02 00:00"),
        ("America/New_York", "P1M", "2026-04-01 03:59", "2026-03-01 00:00"),
        ("America/New_York", "P3M", "2026-04-01 04:00", "2026-04-01 00:00"),
        ("America/New_York", "P1Y", "2026-01-01 04:59", "2025-01-01 00:00"),
        # A day without a midnight still has a bucket.
        ("America/Havana", "P1D", "2026-03-08 04:59", "2026-03-07 00:00"),
        ("America/Havana", "P1D", "2026-03-08 05:00", "2026-03-08 00:00"),
        # Offsets that are not a whole number of hours.
        ("Asia/Kathmandu", "PT1H", "2026-01-01 00:14", "2026-01-01 05:00"),
        ("Asia/Kathmandu", "PT1H", "2026-01-01 00:15", "2026-01-01 06:00"),
        ("Asia/Kathmandu", "PT10M", "2026-01-01 00:04", "2026-01-01 05:40"),
        ("Asia/Kathmandu", "PT15M", "2026-01-01 00:14", "2026-01-01 05:45"),
        ("Asia/Kathmandu", "PT1M", "2026-01-01 00:14", "2026-01-01 05:59"),
        # The clocks move by 30 minutes: +11, then +10:30.
        ("Australia/Lord_Howe", "P1D", "2026-04-04 13:00", "2026-04-05 00:00"),
        ("Australia/Lord_Howe", "P1D", "2026-04-05 13:29", "2026-04-05 00:00"),
        ("Australia/Lord_Howe", "P1D", "2026-04-05 13:30", "2026-04-06 00:00"),
        ("UTC", "P1D", "2026-03-08 23:59", "2026-03-08 00:00"),
    ],
)
def test_buckets(
    col: Any, cast: str, zone: str, grain: str, utc: str, bucket: str
) -> None:
    duckdb = pytest.importorskip("duckdb")
    offset = "+00" if cast == "TIMESTAMPTZ" else ""
    with duckdb.connect() as connection:
        # A zone that is under test nowhere, so that nothing can depend on it.
        connection.execute("SET TimeZone = 'Asia/Tokyo'")
        row = connection.execute(
            f"SELECT {_sql(col, grain, zone)} "  # noqa: S608
            f"FROM (SELECT {cast} '{utc}:00{offset}' AS ts)"
        ).fetchone()
    assert row == (datetime.fromisoformat(bucket),)


# --- generated SQL --------------------------------------------------------------


def test_wall_clock_grain_sql() -> None:
    assert _sql() == f"(DATE_TRUNC('day', {WALL}))"
    assert _sql(AWARE) == f"(DATE_TRUNC('day', (ts AT TIME ZONE {TZ})))"
    assert _sql(zone=ZoneInfo("America/New_York")) == _sql()


@pytest.mark.parametrize(
    "col",
    [literal_column("f(ts)", types.DateTime()), type_coerce(NAIVE, types.DateTime())],
)
def test_an_expression_is_read_the_same_whatever_it_returns(col: Any) -> None:
    """The type of an expression is a guess, and it may return a ``timestamptz``."""
    instant = "TO_TIMESTAMP(EXTRACT(EPOCH FROM ("
    assert _sql(col).startswith(f"(DATE_TRUNC('day', ({instant}")
    assert _sql(col).endswith(f"))) AT TIME ZONE {TZ})))")
    assert "AT TIME ZONE 'UTC'" in _sql(col, zone="UTC")


@pytest.mark.parametrize(
    "col,pdf,source",
    [
        (column("s", types.String()), None, "CAST(s AS TIMESTAMP)"),
        (
            column("s", types.String()),
            "%d/%m/%Y %H:%M",
            "(TO_TIMESTAMP('+00 ' || (s), 'TZH DD/MM/YYYY HH24:MI') "
            "AT TIME ZONE 'UTC')",
        ),
        (
            column("e", types.Integer()),
            "epoch_s",
            "(timestamp 'epoch' + (e) * interval '1 second')",
        ),
    ],
)
def test_text_and_epoch_columns_are_read_as_utc(
    col: Any, pdf: str | None, source: str
) -> None:
    assert _sql(col, pdf=pdf) == (
        f"(DATE_TRUNC('day', ({source} AT TIME ZONE 'UTC' AT TIME ZONE {TZ})))"
    )


@pytest.mark.parametrize(
    "col,pdf",
    [
        (column("d", types.Date()), None),
        (column("s", types.String()), "%Y-%m-%d"),
        (column("s", types.String()), "%d/%m/%Y"),
        (column("y", types.Integer()), "%Y"),
    ],
)
def test_a_column_without_a_time_of_day_ignores_the_zone(
    col: Any, pdf: str | None
) -> None:
    assert _sql(col, pdf=pdf) == _plain_sql(col, pdf=pdf)


def test_no_grain_ignores_the_zone() -> None:
    assert _sql(grain=None) == "ts"


@pytest.mark.parametrize("zone", ["UTC", "Etc/UTC", ZoneInfo("UTC")])
def test_utc_converts_only_a_timestamptz(zone: Any) -> None:
    """``DATE_TRUNC`` truncates a ``timestamptz`` in the time zone of the session."""
    assert _sql(AWARE, zone=zone) == "DATE_TRUNC('day', (ts AT TIME ZONE 'UTC'))"
    for col, pdf in [
        (NAIVE, None),
        (column("n"), None),
        (column("e", types.Integer()), "epoch_s"),
    ]:
        assert _sql(col, zone=zone, pdf=pdf) == _plain_sql(col, pdf=pdf)


@pytest.mark.parametrize(
    "zone,name",
    [
        ("CET", "Europe/Brussels"),
        ("MET", "Europe/Brussels"),
        ("EET", "Europe/Athens"),
        ("WET", "Europe/Lisbon"),
        ("EST5EDT", "America/New_York"),
        ("CST6CDT", "America/Chicago"),
        ("MST7MDT", "America/Denver"),
        ("PST8PDT", "America/Los_Angeles"),
    ],
)
def test_names_postgres_reads_differently_are_replaced(zone: str, name: str) -> None:
    assert _sql(zone=zone) == _sql(zone=name)
    # The time range is converted by Python, so both names must agree there.
    for month in range(12 * 50):
        instant = datetime(1975 + month // 12, month % 12 + 1, 15, tzinfo=timezone.utc)
        assert (
            instant.astimezone(ZoneInfo(zone)).utcoffset()
            == instant.astimezone(ZoneInfo(name)).utcoffset()
        )


@pytest.mark.parametrize(
    "col,pdf,grain",
    [
        (column("n", types.Integer()), None, TimeGrain.DAY),
        (column("n"), None, TimeGrain.DAY),
        (NAIVE, None, "P1D/custom"),
    ],
)
def test_what_cannot_be_bucketed_in_a_zone_is_refused(
    col: Any, pdf: str | None, grain: str
) -> None:
    with pytest.raises(QueryObjectValidationError):
        _sql(col, grain, pdf=pdf)


@pytest.mark.parametrize("grain", [None, TimeGrain.DAY])
@pytest.mark.parametrize(
    "zone",
    [
        "",
        "Not/AZone",
        "UTC'; DROP TABLE t; --",
        "America/New_York' AT TIME ZONE 'UTC",
        "America/New_York'||(SELECT 1)||'",
        "/etc/passwd",
        "../UTC",
        "UTC\\",
        "UTC\n",
        "UTC\x00",
        None,
        5,
    ],
)
def test_a_bad_zone_never_reaches_the_sql(zone: Any, grain: str | None) -> None:
    with pytest.raises(ValueError, match="valid IANA"):
        _sql(grain=grain, zone=zone)


def test_every_built_in_grain_is_supported() -> None:
    assert _ZONE_GRAINS == set(GRAINS)


@pytest.mark.parametrize("col", [NAIVE, column("s", types.String())])
@pytest.mark.parametrize("grain", GRAINS)
def test_sql_without_a_zone_does_not_mention_one(col: Any, grain: str) -> None:
    assert "AT TIME ZONE" not in _plain_sql(col, grain)


# --- which engines support it ----------------------------------------------------


@pytest.mark.parametrize(
    "engine",
    [
        PostgresBaseEngineSpec,
        AuroraPostgresDataAPI,
        AuroraPostgresEngineSpec,
        CockroachDbEngineSpec,
        GreenplumEngineSpec,
        MaterializeEngineSpec,
        RedshiftEngineSpec,
        RisingWaveDbEngineSpec,
    ],
)
def test_related_engines_do_not_inherit_the_support(
    engine: type[BaseEngineSpec],
) -> None:
    assert spec.supports_timezone_bucketing is True
    assert engine.supports_timezone_bucketing is False


# --- timestamptz columns and filter bounds ----------------------------------------


@pytest.mark.parametrize(
    "native_type,aware",
    [
        ("TIMESTAMP WITH TIME ZONE", True),
        ("timestamptz", True),
        ("TIMESTAMP(6) WITH TIME ZONE", True),
        ("DATETIMETZ", True),  # what psycopg2 reports
        ("DATETIMETZARRAY", False),
        ("DATETIME", False),
        ("TIMESTAMP WITHOUT TIME ZONE", False),
        ("TIMESTAMP", False),
        ("timestamp(3)", False),
    ],
)
def test_timestamptz_is_a_zone_aware_type(native_type: str, aware: bool) -> None:
    column_spec = spec.get_column_spec(native_type)
    assert column_spec
    assert getattr(column_spec.sqla_type, "timezone", None) is aware


DTTM = datetime(2019, 1, 2, 3, 4, 5, 678900)
PLAIN_LITERAL = "TO_TIMESTAMP('2019-01-02 03:04:05.678900', 'YYYY-MM-DD HH24:MI:SS.US')"
UTC_LITERAL = "TIMESTAMPTZ '2019-01-02 03:04:05.678900+00'"
ZONED_QUERY = {UTC_LITERAL_KEY: True}


@pytest.mark.parametrize(
    "target_type,db_extra,expected",
    [
        ("TIMESTAMP WITH TIME ZONE", None, PLAIN_LITERAL),
        ("TIMESTAMP WITH TIME ZONE", {"other": 1}, PLAIN_LITERAL),
        ("TIMESTAMP WITH TIME ZONE", ZONED_QUERY, UTC_LITERAL),
        ("timestamptz", ZONED_QUERY, UTC_LITERAL),
        ("DATETIMETZ", ZONED_QUERY, UTC_LITERAL),
        ("DATETIMETZ", None, PLAIN_LITERAL),
        ("TIMESTAMP", None, PLAIN_LITERAL),
        ("TIMESTAMP", ZONED_QUERY, "TIMESTAMP '2019-01-02 03:04:05.678900'"),
        ("Date", ZONED_QUERY, "TO_DATE('2019-01-02', 'YYYY-MM-DD')"),
    ],
)
def test_filter_bound_literals(
    target_type: str, db_extra: dict[str, Any] | None, expected: str
) -> None:
    """In a zoned query no bound depends on the time zone of the session."""
    assert spec.convert_dttm(target_type, DTTM, db_extra=db_extra) == expected


def test_an_aware_filter_bound_is_converted_to_utc() -> None:
    aware = DTTM.replace(tzinfo=timezone.utc).astimezone(
        timezone(timedelta(hours=5, minutes=30))
    )
    assert spec.convert_dttm("timestamptz", aware, ZONED_QUERY) == UTC_LITERAL


@pytest.mark.parametrize(
    "column_type,literal",
    [
        ("TIMESTAMP", "TIMESTAMP '{}:00.000000'"),
        ("TIMESTAMP WITH TIME ZONE", "TIMESTAMPTZ '{}:00.000000+00'"),
        ("DATETIMETZ", "TIMESTAMPTZ '{}:00.000000+00'"),
    ],
)
def test_a_chart_query(
    app_context: None, dataset_timezone_flag: Any, column_type: str, literal: str
) -> None:
    table = SqlaTable(
        table_name="events",
        database=Database(database_name="db", sqlalchemy_uri="postgresql://u:p@h/db"),
        columns=[TableColumn(column_name="ts", is_dttm=True, type=column_type)],
        extra='{"timezone": "America/New_York"}',
    )
    axis: Any = {
        "label": "ts",
        "sqlExpression": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    window: Any = {
        "col": "ts",
        "op": "TEMPORAL_RANGE",
        "val": "2026-11-01 : 2026-11-02",
    }
    query = QueryObject(
        datasource=table, columns=[axis], filters=[window], is_timeseries=False
    )
    sql = table.get_query_str(query.to_dict())
    assert f"DATE_TRUNC('day', {'(ts' if column_type != 'TIMESTAMP' else WALL}" in sql
    assert f"ts >= {literal.format('2026-11-01 04:00')}" in sql
    assert f"ts < {literal.format('2026-11-02 05:00')}" in sql


@pytest.mark.parametrize(
    "column_args",
    [
        {"column_name": "ts"},
        {"column_name": "ts", "type": "DATETIME", "expression": "f(raw)"},
    ],
)
def test_a_column_of_unknown_type_is_grouped_as_an_instant(
    app_context: None, dataset_timezone_flag: Any, column_args: dict[str, str]
) -> None:
    table = SqlaTable(
        table_name="events",
        database=Database(database_name="db", sqlalchemy_uri="postgresql://u:p@h/db"),
        columns=[TableColumn(is_dttm=True, **column_args)],
        timezone="America/New_York",
    )
    axis: Any = {
        "label": "ts",
        "sqlExpression": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    query = QueryObject(datasource=table, columns=[axis], is_timeseries=False)
    sql = table.get_query_str(query.to_dict())
    assert "DATE_TRUNC('day', (TO_TIMESTAMP(EXTRACT(EPOCH FROM (" in sql
    assert f"AT TIME ZONE {TZ}" in sql
