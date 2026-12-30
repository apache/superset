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
"""A mirrored partition predicate covers the instants the time filter selects."""

from __future__ import annotations

import calendar
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from flask import Flask
from pytest_mock import MockerFixture

from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.models.core import Database

pytestmark = pytest.mark.usefixtures(
    "app_context",
    "dataset_timezone_flag",
    "sqlite_supports_partition_filter_mapping",
    "sqlite_supports_timezone_bucketing",
)

PROBE = "superset.connectors.sqla.partition_mapping.evaluate_transform"


@pytest.fixture(autouse=True)
def partition_mapping_flag(app: Flask) -> Iterator[None]:
    app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"] = True
    yield
    del app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"]


def _table(zone: str | None = "America/New_York") -> SqlaTable:
    table = SqlaTable(
        table_name="web_events",
        database=Database(database_name="test_db", sqlalchemy_uri="sqlite://"),
        main_dttm_col="event_time",
        columns=[
            TableColumn(
                column_name="event_time",
                is_dttm=True,
                type="TIMESTAMP",
                partition_value_transform="unix_timestamp(:value)",
                partition_transform_is_monotonic=True,
            ),
            TableColumn(column_name="dt_epoch", type="BIGINT"),
            TableColumn(column_name="country", type="VARCHAR"),
        ],
        metrics=[SqlMetric(metric_name="hits", expression="COUNT(*)")],
        extra=None if zone is None else '{"timezone": "%s"}' % zone,
    )
    table.partition_column = "dt_epoch"
    return table


def _epoch(value: datetime) -> int:
    return calendar.timegm(value.timetuple())


def _mirrored(table: SqlaTable, **kwargs: Any) -> list[datetime]:
    """The UTC bounds mirrored onto the partition column, empty when not mirrored."""
    query: dict[str, Any] = {
        "columns": ["country"],
        "metrics": [],
        "orderby": [],
        "extras": {},
        "filter": [],
        "is_timeseries": False,
        **kwargs,
    }
    # Stands in for the engine evaluating ``unix_timestamp(:value)``.
    with patch(
        PROBE, side_effect=lambda *args, **_: [_epoch(v) for v in args[-1]]
    ) as probe:
        result = table.get_sqla_query(**query)
    sql = str(result.sqla_query.compile(compile_kwargs={"literal_binds": True}))
    if not probe.called:
        assert "dt_epoch" not in sql
        return []
    bounds = list(probe.call_args.args[-1])
    assert f"dt_epoch >= {_epoch(bounds[0])}" in sql
    assert f"dt_epoch <= {_epoch(bounds[1])}" in sql
    return bounds


def _range(start: str, end: str, grain: str | None = None) -> dict[str, Any]:
    flt = {"col": "event_time", "op": "TEMPORAL_RANGE", "val": f"{start} : {end}"}
    return {"filter": [{**flt, "grain": grain} if grain else flt]}


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (
            "2026-01-09",
            "2026-01-10",
            [datetime(2026, 1, 9, 5), datetime(2026, 1, 10, 5)],
        ),
        # 23 hours, then 25 hours.
        (
            "2026-03-08",
            "2026-03-09",
            [datetime(2026, 3, 8, 5), datetime(2026, 3, 9, 4)],
        ),
        (
            "2026-11-01",
            "2026-11-02",
            [datetime(2026, 11, 1, 4), datetime(2026, 11, 2, 5)],
        ),
        # Starts inside the repeated hour, read as its first pass.
        (
            "2026-11-01T01:30:00",
            "2026-11-01T03:00:00",
            [datetime(2026, 11, 1, 5, 30), datetime(2026, 11, 1, 8)],
        ),
    ],
)
def test_the_mirror_uses_the_converted_bounds(
    dataset_timezone_flag: Callable[[bool], None],
    start: str,
    end: str,
    expected: list[datetime],
) -> None:
    assert _mirrored(_table(), **_range(start, end)) == expected
    granularity = {
        "granularity": "event_time",
        "from_dttm": datetime.fromisoformat(start),
        "to_dttm": datetime.fromisoformat(end),
    }
    assert _mirrored(_table(), **granularity) == expected
    # A dataset zone converts bounds with the flag off too.
    dataset_timezone_flag(False)
    assert _mirrored(_table(), **granularity) == expected


def test_the_deployment_default_converts_the_mirror(
    app: Flask, mocker: MockerFixture, dataset_timezone_flag: Callable[[bool], None]
) -> None:
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "America/New_York"})
    day = _range("2026-03-08", "2026-03-09")
    assert _mirrored(_table(None), **day) == [
        datetime(2026, 3, 8, 5),
        datetime(2026, 3, 9, 4),
    ]
    dataset_timezone_flag(False)
    assert _mirrored(_table(None), **day) == [
        datetime(2026, 3, 8),
        datetime(2026, 3, 9),
    ]


@pytest.mark.parametrize(
    ("zone", "start"),
    [
        ("America/New_York", datetime(2026, 11, 1)),
        ("America/New_York", datetime(2026, 3, 8)),
        ("Antarctica/Troll", datetime(2026, 10, 25)),
        # The day after clocks go back two hours, inside the widening window.
        ("Antarctica/Troll", datetime(2026, 10, 26)),
        ("Australia/Lord_Howe", datetime(2026, 4, 5)),
        # Samoa had no 30 December 2011.
        ("Pacific/Apia", datetime(2011, 12, 29)),
    ],
)
@pytest.mark.parametrize(
    ("grain", "days"), [("P1D", 1), ("P1W", 7), ("1969-12-28T00:00:00Z/P1W", 7)]
)
def test_a_filter_with_a_grain_covers_its_local_buckets(
    zone: str, start: datetime, grain: str, days: int
) -> None:
    """A bucket can start or end up to its width from the bounds of the filter."""
    end = start + timedelta(days=1)
    low, high = _mirrored(
        _table(zone), **_range(start.isoformat(), end.isoformat(), grain=grain)
    )
    width, tz = timedelta(days=days), ZoneInfo(zone)
    for hour in range(-24 * 30, 24 * 30):
        instant = start.replace(tzinfo=timezone.utc) + timedelta(hours=hour)
        local = instant.astimezone(tz).replace(tzinfo=None)
        if start - width < local < end + width:
            assert low <= instant.replace(tzinfo=None) <= high


@pytest.mark.parametrize("grain", ["P1D", "P1W", "P1M"])
@pytest.mark.parametrize(
    ("start", "mirrored"),
    [(datetime(1994, 1, 31), False), (datetime(1994, 6, 15), True)],
)
def test_a_filter_near_a_large_clock_change_is_not_mirrored(
    start: datetime, mirrored: bool, grain: str
) -> None:
    """Vostok went back seven hours, so the bucket ends after any widened bound."""
    end = start + timedelta(minutes=30)
    bounds = _mirrored(
        _table("Antarctica/Vostok"),
        **_range(start.isoformat(), end.isoformat(), grain=grain),
    )
    assert bool(bounds) is mirrored


def test_a_filter_with_a_grain_is_widened_more_in_a_zone(
    dataset_timezone_flag: Callable[[bool], None],
) -> None:
    day = _range("2026-11-01", "2026-11-02", grain="P1D")
    assert _mirrored(_table(), **day) == [
        datetime(2026, 10, 31, 1),
        datetime(2026, 11, 3, 8),
    ]
    assert _mirrored(_table("UTC"), **day) == [
        datetime(2026, 10, 31),
        datetime(2026, 11, 3),
    ]
    dataset_timezone_flag(False)
    assert _mirrored(_table(), **day) == [
        datetime(2026, 10, 31, 4),
        datetime(2026, 11, 3, 5),
    ]
