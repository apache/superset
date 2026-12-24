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
# ruff: noqa: S608  (SQL is built from an engine spec's own output and a
# fixed column name, against a throwaway container)
"""
PostgreSQL time zone buckets, executed on a real server.

Expected buckets come from Python's ``zoneinfo``, which shares no code with the
SQL under test or with the server's own time zone handling.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import (
    Column,
    column,
    create_engine,
    DateTime,
    MetaData,
    Table as SATable,
    text,
    types,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Engine

from superset.constants import TimeGrain
from superset.db_engine_specs.postgres import PostgresEngineSpec

pytestmark = pytest.mark.testcontainers

from ._driver import require_driver  # noqa: E402

require_driver("testcontainers.community.postgres")

from testcontainers.community.postgres import PostgresContainer  # noqa: E402

# Across both clock changes of 2024, and the start of 2025. A year in the past,
# because the server and Python can disagree about rules that changed recently. The
# step falls on every minute of the hour over time, and is short enough to hit both
# passes of a repeated hour.
START = datetime(2024, 3, 8, tzinfo=timezone.utc)
ROWS = [START + timedelta(minutes=23) * i for i in range(63 * 305)]

COLUMNS = {
    "ts": column("ts", types.DateTime()),
    "tstz": column("tstz", postgresql.TIMESTAMP(timezone=True)),
}

#: Width of the grains shorter than a day.
MINUTES = {
    TimeGrain.MINUTE: 1,
    TimeGrain.FIVE_MINUTES: 5,
    TimeGrain.TEN_MINUTES: 10,
    TimeGrain.FIFTEEN_MINUTES: 15,
    TimeGrain.THIRTY_MINUTES: 30,
    TimeGrain.HOUR: 60,
}
GRAINS = [
    *MINUTES,
    TimeGrain.DAY,
    TimeGrain.WEEK,
    TimeGrain.MONTH,
    TimeGrain.QUARTER,
    TimeGrain.YEAR,
]

ZONES = [
    "America/New_York",
    "Asia/Kolkata",  # +05:30
    "Asia/Kathmandu",  # +05:45
    "America/Havana",  # clocks change at midnight, so one day has no 00:00
    "America/Santiago",
    "Australia/Lord_Howe",  # clocks move by half an hour
    "CET",  # also an abbreviation, which has no daylight saving time
    "PST8PDT",
    "UTC",
]


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    """``events`` holding the same instants as naive UTC and as ``timestamptz``."""
    with PostgresContainer("postgres:17-alpine") as container:
        engine = create_engine(container.get_connection_url())
        metadata = MetaData()
        SATable(
            "events",
            metadata,
            Column("ts", DateTime(timezone=False)),
            Column("tstz", DateTime(timezone=True)),
        )
        metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO events (ts, tstz) VALUES (:naive, :aware)"),
                [{"naive": row.replace(tzinfo=None), "aware": row} for row in ROWS],
            )
        yield engine


def _buckets(
    engine: Engine, name: str, grain: str, zone: str, instants: bool = False
) -> list[datetime]:
    """The spec's own expression over every row, in stored order."""
    from tests.integration_tests.test_app import app

    with app.app_context():
        build = (
            PostgresEngineSpec.get_timezone_instant_expr
            if instants
            else PostgresEngineSpec.get_timezone_timestamp_expr
        )
        expression = build(COLUMNS[name], None, grain, zone).compile(
            dialect=postgresql.dialect()
        )
    with engine.connect() as conn:
        # Not UTC and not a zone under test, so a result that depends on the
        # session zone cannot agree by accident.
        conn.execute(text("SET TIME ZONE 'Asia/Tokyo'"))
        result = conn.execute(text(f"SELECT {expression} FROM events ORDER BY {name}"))
        return [row[0] for row in result]


def _expected(grain: str, zone: str) -> list[datetime]:
    """The local wall clock of every row, truncated to ``grain``."""
    walls = [row.astimezone(ZoneInfo(zone)).replace(tzinfo=None) for row in ROWS]
    if minutes := MINUTES.get(TimeGrain(grain)):
        return [wall.replace(minute=wall.minute // minutes * minutes) for wall in walls]
    days = [wall.replace(hour=0, minute=0) for wall in walls]
    if grain == TimeGrain.WEEK:
        return [day - timedelta(days=day.weekday()) for day in days]
    if grain == TimeGrain.MONTH:
        return [day.replace(day=1) for day in days]
    if grain == TimeGrain.QUARTER:
        return [day.replace(month=(day.month - 1) // 3 * 3 + 1, day=1) for day in days]
    if grain == TimeGrain.YEAR:
        return [day.replace(month=1, day=1) for day in days]
    return days


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("grain", GRAINS)
@pytest.mark.parametrize("name", ["ts", "tstz"])
def test_buckets_match_zoneinfo(
    engine: Engine, name: str, grain: str, zone: str
) -> None:
    assert _buckets(engine, name, grain, zone) == _expected(grain, zone)


@pytest.mark.parametrize("zone", ["America/New_York", "Asia/Kathmandu"])
@pytest.mark.parametrize("grain", list(MINUTES))
@pytest.mark.parametrize("name", ["ts", "tstz"])
def test_instants_match_zoneinfo(
    engine: Engine, name: str, grain: str, zone: str
) -> None:
    starts = [
        row
        - timedelta(
            minutes=row.astimezone(ZoneInfo(zone)).minute % MINUTES[TimeGrain(grain)]
        )
        for row in ROWS
    ]
    assert _buckets(engine, name, grain, zone, instants=True) == [
        start.replace(tzinfo=None) for start in starts
    ]


def test_rows_per_hour_around_clock_changes(engine: Engine) -> None:
    buckets = set(_buckets(engine, "ts", TimeGrain.HOUR, "America/New_York"))
    # 02:00 on the spring day never happens.
    assert datetime(2024, 3, 10, 1) in buckets
    assert datetime(2024, 3, 10, 2) not in buckets
    assert datetime(2024, 3, 10, 3) in buckets


@pytest.mark.parametrize("name,aware", [("ts", False), ("tstz", True)])
def test_the_cursor_type_of_a_column(engine: Engine, name: str, aware: bool) -> None:
    """A virtual dataset gets its column types from the cursor, not the catalog."""
    with engine.connect() as conn:
        result = conn.execute(text(f"SELECT {name} FROM events LIMIT 1"))
        type_code = result.cursor.description[0][1]
    native_type = PostgresEngineSpec.get_datatype(type_code)
    column_spec = PostgresEngineSpec.get_column_spec(native_type)
    assert column_spec
    assert getattr(column_spec.sqla_type, "timezone", False) is aware
