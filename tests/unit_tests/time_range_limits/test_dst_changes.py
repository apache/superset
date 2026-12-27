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
Time range limits on a dataset whose clocks change.

A rule in units under a day counts elapsed time, so an hour is an hour. A rule of
a day or longer counts calendar days, which last 23 or 25 hours on those days. In
Chicago the clocks go back at 07:00Z on November 1, 2026, from 02:00 to 01:00, and
forward at 08:00Z on March 8, 2026, from 02:00 to 03:00.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.extensions import security_manager
from superset.time_range_limits.api import _judge, _range
from superset.time_range_limits.enforcement import (
    _combine,
    _passes_without_dashboard,
    _with_grain,
    get_query_ranges,
)
from superset.time_range_limits.policy import (
    date_range_failures,
    is_empty_window,
    naive_bound,
    resolve_time_range_limits,
    ResolvedTimeRangeLimits,
    Rule,
    TimeRangeLimitError,
    TimeRangeLimits,
    value_list_window,
)
from superset.utils import json
from superset.utils.dates import instant_key, local_wall_time
from tests.unit_tests.conftest import with_feature_flags
from tests.unit_tests.utils.test_time_range_enforcement import (
    check,
    make_context,
    make_dataset,
    policy,
    set_limits,
    tr,
    use_datasource,
)

CHICAGO = ZoneInfo("America/Chicago")
FLAG_ON = {"TIME_RANGE_LIMITS": True}
HOUR = Rule(1, "PT1H")


def utc(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=timezone.utc)


def limits_at(
    now: datetime, zone: ZoneInfo | None = CHICAGO, **rules: Rule
) -> ResolvedTimeRangeLimits:
    limits = resolve_time_range_limits(
        [("global", TimeRangeLimits(**rules))],
        local_wall_time(now, zone or CHICAGO),
        zone,
    )
    assert limits is not None
    return limits


def failures(
    since: datetime, until: datetime, limits: ResolvedTimeRangeLimits
) -> list[tuple[str, str | None]]:
    """The failures of a range, the same with and without UTC offsets."""
    aware = date_range_failures(since, until, limits)
    local = date_range_failures(
        local_wall_time(since, CHICAGO), local_wall_time(until, CHICAGO), limits
    )
    assert local == aware
    return [(failure.reason_code, failure.length_text) for failure in aware]


@pytest.mark.parametrize(
    ("since", "until", "expected"),
    [
        # Back: 30 minutes apart on the clock, 90 minutes long.
        (utc(11, 1, 6, 10), utc(11, 1, 7, 40), [("MAX_SPAN_EXCEEDED", "2 hours")]),
        # 01:30 to 01:30, and 01:45 to 01:30.
        (utc(11, 1, 6, 30), utc(11, 1, 7, 30), []),
        (utc(11, 1, 6, 45), utc(11, 1, 7, 30), []),
        # Forward: 01:30 to 03:30, two hours apart on the clock, one hour long.
        (utc(3, 8, 7, 30), utc(3, 8, 8, 30), []),
        (utc(3, 8, 7, 29), utc(3, 8, 8, 30), [("MAX_SPAN_EXCEEDED", "2 hours")]),
    ],
)
def test_a_sub_day_span_is_elapsed_time(
    since: datetime, until: datetime, expected: list[Any]
) -> None:
    assert failures(since, until, limits_at(until, max_span=HOUR)) == expected


@pytest.mark.parametrize("now", [utc(11, 1, 7, 30), utc(3, 8, 8, 30)])
def test_a_sub_day_look_back_is_elapsed_time(now: datetime) -> None:
    limits = limits_at(now, max_look_back=HOUR)
    hour_ago = now - timedelta(hours=1)

    assert failures(hour_ago, now, limits) == []
    assert failures(hour_ago - timedelta(minutes=1), now, limits) == [
        ("MAX_LOOK_BACK_EXCEEDED", None)
    ]


@pytest.mark.parametrize("now", [utc(11, 1, 6, 30), utc(3, 8, 7, 30)])
def test_a_sub_day_look_forward_is_elapsed_time(now: datetime) -> None:
    limits = limits_at(now, max_look_forward=HOUR)
    in_an_hour = now + timedelta(hours=1)

    assert failures(now, in_an_hour, limits) == []
    assert failures(now, in_an_hour + timedelta(minutes=1), limits) == [
        ("MAX_LOOK_FORWARD_EXCEEDED", None)
    ]


@pytest.mark.parametrize("day", [datetime(2026, 11, 1), datetime(2026, 3, 8)])
def test_a_day_is_a_calendar_day(day: datetime) -> None:
    """The days of 25 and 23 hours each fit one day, and a minute more doesn't."""
    next_day = day + timedelta(days=1)
    now = day.replace(hour=12, tzinfo=CHICAGO)
    span = limits_at(now, max_span=Rule(1, "P1D"))
    assert date_range_failures(day, next_day, span) == []
    (failure,) = date_range_failures(day, next_day + timedelta(minutes=1), span)
    assert (failure.reason_code, failure.length_text) == (
        "MAX_SPAN_EXCEEDED",
        "2 days",
    )

    window = limits_at(
        now, max_look_back=Rule(1, "P1D"), max_look_forward=Rule(0, "P1D")
    )
    yesterday = day - timedelta(days=1)
    assert date_range_failures(yesterday, next_day, window) == []
    assert [
        failure.reason_code
        for failure in date_range_failures(
            yesterday - timedelta(minutes=1), next_day + timedelta(minutes=1), window
        )
    ] == ["MAX_LOOK_BACK_EXCEEDED", "MAX_LOOK_FORWARD_EXCEEDED"]


def test_the_strictest_of_mixed_units_is_the_latest_instant() -> None:
    """
    At midnight after the day of 25 hours, 24 hours reach back to 01:00 on it and
    one day to 00:00, so the 24 hours are stricter. After the day of 23 hours they
    reach back an hour further than the day does.
    """
    levels = [
        ("global", TimeRangeLimits(max_span=Rule(1, "P1D"))),
        ("dataset", TimeRangeLimits(max_span=Rule(24, "PT1H"))),
    ]
    for day, source in (
        (datetime(2026, 11, 1), "dataset"),
        (datetime(2026, 3, 8), None),
    ):
        end = day + timedelta(days=1)
        limits = resolve_time_range_limits(levels, end, CHICAGO)
        assert limits is not None
        found = date_range_failures(day, end, limits)
        assert [failure.source for failure in found] == ([source] if source else [])


def test_a_reversed_range_is_an_error_even_when_the_clock_reads_forward() -> None:
    limits = limits_at(utc(11, 1, 7, 30), max_span=HOUR)
    with pytest.raises(ValueError, match="since must not be later than until"):
        # The second 01:30 to the first 01:45.
        date_range_failures(utc(11, 1, 7, 30), utc(11, 1, 6, 45), limits)


def test_without_a_zone_the_wall_clock_is_measured() -> None:
    limits = limits_at(utc(3, 8, 8, 30), zone=None, max_span=HOUR)
    (failure,) = date_range_failures(
        datetime(2026, 3, 8, 1, 30), datetime(2026, 3, 8, 3, 30), limits
    )
    assert failure.length_text == "2 hours"


def test_naive_bound_keeps_the_second_pass() -> None:
    second = datetime(2026, 11, 1, 1, 30, fold=1)
    for value in (second, utc(11, 1, 7, 30)):
        bound = naive_bound(value, CHICAGO)
        assert bound is not None
        assert (bound, bound.fold) == (second, 1)


# --- The window of a value list ---


@pytest.mark.parametrize(
    ("now", "since", "until"),
    [
        # 01:32 on the second pass: it ends after now, not an hour before it.
        (utc(11, 1, 7, 32), utc(11, 1, 6, 35), utc(11, 1, 7, 35)),
        (utc(3, 8, 8, 32), utc(3, 8, 7, 35), utc(3, 8, 8, 35)),
    ],
)
def test_a_value_list_window_is_as_long_as_its_rule(
    now: datetime, since: datetime, until: datetime
) -> None:
    limits = limits_at(now, max_span=HOUR)
    window = value_list_window(limits, local_wall_time(now, CHICAGO))

    assert window is not None
    assert not is_empty_window(window, CHICAGO)
    assert tuple(
        bound.replace(tzinfo=CHICAGO).astimezone(timezone.utc) for bound in window
    ) == (since, until)
    assert date_range_failures(*window, limits) == []


def test_a_window_that_ends_at_a_skipped_midnight_fits_its_limits() -> None:
    """Havana's clocks skip midnight on March 8, so 00:00 and 01:00 are one instant."""
    havana = ZoneInfo("America/Havana")
    now = datetime(2026, 3, 7, 23, 59, 34)
    limits = resolve_time_range_limits(
        [("global", TimeRangeLimits(max_span=HOUR, max_look_forward=Rule(0, "P1D")))],
        now,
        havana,
    )
    assert limits is not None
    window = value_list_window(limits, now)

    assert window == (datetime(2026, 3, 7, 23), datetime(2026, 3, 8))
    assert date_range_failures(*window, limits) == []


# --- The query check ---


@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    ("now", "minutes", "refused"),
    [
        ("2026-11-01T07:40:00Z", 90, True),
        ("2026-11-01T07:30:00Z", 60, False),
        ("2026-11-01T07:30:00Z", 45, False),
        ("2026-03-08T08:30:00Z", 60, False),
        ("2026-03-08T08:30:00Z", 61, True),
    ],
)
def test_a_query_is_held_to_the_elapsed_hours(
    mocker: MockerFixture, now: str, minutes: int, refused: bool
) -> None:
    mocker.patch.object(security_manager, "get_guest_rls_filters", return_value=[])
    use_datasource(mocker, make_dataset(extra='{"timezone": "America/Chicago"}'))
    set_limits(mocker, policy(max_span=(1, "PT1H")))
    time_range = f'DATEADD(DATETIME("now"), -{minutes}, minute) : now'

    with freeze_time(now):
        context = make_context([{"filters": [tr(time_range)], "metrics": ["count"]}])
        if not refused:
            check(context)
            return
        with pytest.raises(TimeRangeLimitError) as excinfo:
            check(context)
    assert excinfo.value.error.extra["reason_code"] == "MAX_SPAN_EXCEEDED"


@with_feature_flags(**FLAG_ON)
def test_a_refusal_names_both_passes(mocker: MockerFixture) -> None:
    """The refused bounds read 01:10 to 01:40, 90 minutes apart by their offsets."""
    mocker.patch.object(security_manager, "get_guest_rls_filters", return_value=[])
    use_datasource(mocker, make_dataset(extra='{"timezone": "America/Chicago"}'))
    set_limits(mocker, policy(max_span=(1, "PT1H")))
    time_range = 'DATEADD(DATETIME("now"), -90, minute) : now'

    with (
        freeze_time("2026-11-01T07:40:00Z"),
        pytest.raises(TimeRangeLimitError) as excinfo,
    ):
        check(make_context([{"filters": [tr(time_range)], "metrics": ["count"]}]))
    assert excinfo.value.error.extra["actual"] == {
        "start": "2026-11-01T01:10:00-05:00",
        "end": "2026-11-01T01:40:00-06:00",
    }


@pytest.mark.parametrize(("minutes", "passes"), [(60, True), (90, False)])
def test_the_check_that_skips_the_dashboard_uses_the_zone(
    mocker: MockerFixture, minutes: int, passes: bool
) -> None:
    """A dashboard that sets no limits takes this path instead of the full check."""
    set_limits(mocker, policy(max_span=(1, "PT1H")))
    until = utc(11, 1, 7, 40)
    since = until - timedelta(minutes=minutes)
    bounds = [local_wall_time(bound, CHICAGO) for bound in (since, until)]

    assert (
        _passes_without_dashboard(
            make_dataset(extra='{"timezone": "America/Chicago"}'),
            local_wall_time(until, CHICAGO),
            [[(bounds[0], bounds[1], None)]],
        )
        is passes
    )


def test_ranges_on_one_column_overlap_by_instant() -> None:
    """The latest start is the second 01:15, though 01:45 reads later."""
    first = datetime(2026, 11, 1, 1, 45)
    second = datetime(2026, 11, 1, 1, 15, fold=1)
    until = datetime(2026, 11, 1, 3)

    ((since, _until, _offset, _origins),) = _combine(
        [("ts", first, until, None, ()), ("ts", second, until, None, ())], CHICAGO
    )
    assert since is not None
    assert (since, since.fold) == (second, 1)


def test_a_grain_under_a_day_keeps_the_second_pass(app_context: None) -> None:
    dataset = make_dataset(extra='{"timezone": "America/Chicago"}')
    second = datetime(2026, 11, 1, 1, 30, fold=1)

    bounds = _with_grain("PT1M", second, second, dataset, "ds")

    assert [(bound, bound.fold) for bound in bounds if bound] == [(second, 1)] * 2
    # A bound with an offset comes back in the dataset's zone, as the others do.
    assert _with_grain("PT1M", utc(7, 1, 12), None, dataset, "ds") == (
        datetime(2026, 7, 1, 7),
        None,
    )


@pytest.mark.parametrize("extra", [None, '{"timezone": "America/Chicago"}'])
def test_a_grain_leaves_a_bound_past_the_calendar_open(
    app_context: None, extra: str | None
) -> None:
    ahead = timezone(timedelta(hours=14))
    first = datetime(1, 1, 1, tzinfo=ahead)
    last = datetime.max.replace(tzinfo=timezone(timedelta(hours=-14)))
    dataset = make_dataset(extra=extra)
    assert _with_grain("PT1M", first, last, dataset, "ds") == (None, None)


@freeze_time("2026-11-01T07:30:00Z")
@pytest.mark.parametrize(
    ("time_offset", "since", "until"),
    [
        # The hour before the last one is 00:30 to the first 01:30.
        ("inherit", utc(11, 1, 5, 30), utc(11, 1, 6, 30)),
        # Both bounds read 01:30, which is one time the day before.
        ("1 day ago", utc(10, 31, 5, 30), utc(10, 31, 6, 30)),
    ],
)
def test_comparison_ranges_match_the_sql_of_the_repeated_hour(
    mocker: MockerFixture, time_offset: str, since: datetime, until: datetime
) -> None:
    mocker.patch.object(security_manager, "get_guest_rls_filters", return_value=[])
    dataset = make_dataset(extra='{"timezone": "America/Chicago"}')
    use_datasource(mocker, dataset)
    context = make_context(
        [
            {
                "filters": [tr('DATEADD(DATETIME("now"), -60, minute) : now')],
                "metrics": ["count"],
                "time_offsets": [time_offset],
            }
        ]
    )

    ranges = get_query_ranges(dataset, context.queries[0], None)

    assert {
        tuple(
            bound.replace(tzinfo=CHICAGO).astimezone(timezone.utc)
            for bound in pair
            if bound is not None
        )
        for *pair, _offset in ranges
    } == {(utc(11, 1, 6, 30), utc(11, 1, 7, 30)), (since, until)}


# --- Time grains ---
#
# The SQL truncates the stored time, which is in UTC when the dataset has a zone, so
# its periods can start at any minute of the hour the dataset shows. These tests run
# the generated query over a row for every stored minute and count what it reads.

MakeDataset = Callable[..., Any]


@pytest.fixture
def stored_minutes(mocker: MockerFixture) -> MakeDataset:
    """A dataset on SQLite with a row for every minute from one day to another."""
    mocker.patch.object(security_manager, "get_guest_rls_filters", return_value=[])
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    connection = sqlite3.connect(":memory:")

    def make(first: str, last: str, zone: str | None = None, offset: float = 0) -> Any:
        dataset = make_dataset(
            extra=json.dumps({"timezone": zone}) if zone else None,
        )
        dataset.offset = offset
        connection.execute("CREATE TABLE t (ds TIMESTAMP, name TEXT)")
        connection.execute(
            """
            WITH RECURSIVE minutes(ds) AS (
                SELECT datetime(?)
                UNION ALL
                SELECT datetime(ds, '+1 minute') FROM minutes WHERE ds < datetime(?)
            )
            INSERT INTO t SELECT ds, 'a' FROM minutes
            """,
            (first, last),
        )
        mocker.patch.object(
            dataset.database,
            "get_df",
            side_effect=lambda sql, *_args, **_kwargs: pd.read_sql(sql, connection),
        )
        return use_datasource(mocker, dataset)

    return make


def grained_context(time_range: str, grain: str, **query: Any) -> Any:
    filters = [{**tr(time_range), "grain": grain}]
    return make_context(
        [{"filters": filters, "columns": ["name"], "metrics": ["count"], **query}]
    )


KOLKATA_90_MINUTES = "2026-11-01T00:00:00Z : 2026-11-01T01:30:00Z"
KOLKATA_ONE_HOUR = "2026-11-01T00:00:00Z : 2026-11-01T01:00:00Z"
# SQLite writes bounds in whole seconds, so these start at 00:00Z in the SQL.
FRACTIONAL_START = "2026-11-01T00:00:00.500Z : 2026-11-01T01:30:00Z"
FRACTIONAL_SECOND = "2026-11-01T00:00:00.500Z : 2026-11-01T00:00:01Z"
FRACTIONAL_END = "2026-11-01T00:00:00Z : 2026-11-01T01:00:00.500Z"


@pytest.mark.parametrize(
    ("clock", "grain", "time_range", "minutes"),
    [
        # The 01:00Z hour runs to 02:00Z.
        ("Asia/Kolkata", "PT1H", KOLKATA_90_MINUTES, 120),
        # 05:30 to 06:30 is one hour of the SQL, though it is parts of two locally.
        ("Asia/Kolkata", "PT1H", KOLKATA_ONE_HOUR, 60),
        ("Asia/Kolkata", "PT1H", "2026-11-01T05:30 : 2026-11-01T07:00", 120),
        # The one hour that starts in this range is 05:30 to 06:30.
        ("Asia/Kolkata", "PT1H", "2026-11-01T05:00 : 2026-11-01T06:00", 60),
        ("America/Chicago", "PT1H", "2026-07-01T05:00 : 2026-07-01T06:00", 60),
        ("America/Chicago", "PT6H", "2026-07-01T06:00 : 2026-07-01T12:00", 360),
        # Local midnight is 05:00Z, inside a day and a month of the SQL.
        ("America/Chicago", "P1D", "2026-07-01 : 2026-07-08", 7 * 1440),
        ("America/Chicago", "P1M", "2026-07-01 : 2026-08-01", 31 * 1440),
        # The Hours offset moves the stored time the same way.
        (5.5, "PT1H", "2026-07-01T05:00 : 2026-07-01T06:00", 60),
        (5.5, "PT1H", "2026-07-01T05:30 : 2026-07-01T07:00", 120),
        (5, "P1D", "2026-07-01 : 2026-07-08", 7 * 1440),
        # The clocks go back, then forward.
        ("America/Chicago", "PT1H", "2026-11-01T06:30Z : 2026-11-01T07:30Z", 60),
        ("America/Chicago", "PT1H", "2026-11-01T01:00 : 2026-11-01T02:00", 120),
        ("America/Chicago", "P1D", "2026-10-31 : 2026-11-02", 2 * 1440),
        ("America/Chicago", "PT1H", "2026-03-08T07:30Z : 2026-03-08T08:30Z", 60),
        ("America/Chicago", "PT1H", "2026-03-08T01:00 : 2026-03-08T03:00", 60),
        ("America/Chicago", "P1D", "2026-03-07 : 2026-03-09", 2 * 1440),
        # The SQL has no fractions of a second, at either end.
        ("Asia/Kolkata", "PT1H", FRACTIONAL_START, 120),
        ("Asia/Kolkata", "PT1H", FRACTIONAL_SECOND, 60),
        ("Asia/Kolkata", "PT1H", FRACTIONAL_END, 60),
        (
            "America/Chicago",
            "P1M",
            "2026-07-01T00:00:00.500Z : 2026-07-01T00:00:01Z",
            31 * 1440,
        ),
        (5.5, "PT1H", "2026-07-01T05:30:00.500 : 2026-07-01T07:00", 120),
        # Both ends are 00:00:00 in the SQL, which reads nothing.
        (
            "Asia/Kolkata",
            "PT1H",
            "2026-11-01T00:00:00.200Z : 2026-11-01T00:00:00.800Z",
            0,
        ),
    ],
)
def test_a_grained_filter_is_as_long_as_the_rows_it_reads(
    stored_minutes: MakeDataset,
    clock: str | float,
    grain: str,
    time_range: str,
    minutes: int,
) -> None:
    start, end = (
        datetime.fromisoformat(bound[:10]) for bound in time_range.split(" : ")
    )
    margin = timedelta(days=32 if grain == "P1M" else 2)
    zone, offset = (clock, 0) if isinstance(clock, str) else (None, clock)
    dataset = stored_minutes(
        str(start - margin), str(end + margin), zone=zone, offset=offset
    )
    context = grained_context(time_range, grain)

    result = dataset.get_query_result(context.queries[0])
    ((since, until, _offset),) = get_query_ranges(dataset, context.queries[0], None)

    assert result.df["count"].tolist() == ([minutes] if minutes else [])
    assert since is not None
    assert until is not None
    tz = ZoneInfo(zone) if zone else None
    assert instant_key(until, tz) - instant_key(since, tz) == timedelta(minutes=minutes)


@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    ("time_range", "limit", "refused_until"),
    [
        (KOLKATA_90_MINUTES, (90, "PT1M"), "07:30"),
        (KOLKATA_ONE_HOUR, (1, "PT1H"), None),
        (FRACTIONAL_START, (90, "PT1M"), "07:30"),
        (FRACTIONAL_START, (2, "PT1H"), None),
        (FRACTIONAL_SECOND, (1, "PT1M"), "06:30"),
        (FRACTIONAL_END, (1, "PT1H"), None),
    ],
)
def test_an_hourly_filter_is_judged_by_the_hours_of_the_sql(
    mocker: MockerFixture,
    time_range: str,
    limit: tuple[int, str],
    refused_until: str | None,
) -> None:
    mocker.patch.object(security_manager, "get_guest_rls_filters", return_value=[])
    use_datasource(mocker, make_dataset(extra='{"timezone": "Asia/Kolkata"}'))
    set_limits(mocker, policy(max_span=limit))
    context = grained_context(time_range, "PT1H")

    if refused_until is None:
        check(context)
        return
    with pytest.raises(TimeRangeLimitError) as excinfo:
        check(context)
    assert excinfo.value.error.extra["actual"] == {
        "start": "2026-11-01T05:30:00+05:30",
        "end": f"2026-11-01T{refused_until}:00+05:30",
    }


def kolkata_dataset(uri: str, column_type: str, date_format: str | None = None) -> Any:
    """A dataset on another engine, to read the SQL of: nothing connects to it."""
    from superset.models.core import Database

    dataset = make_dataset(extra='{"timezone": "Asia/Kolkata"}')
    dataset.database = Database(id=1, database_name="db", sqlalchemy_uri=uri)
    column = next(col for col in dataset.columns if col.column_name == "ds")
    column.type = column_type
    column.python_date_format = date_format
    return dataset


SQL_SERVER = "mssql+pymssql://h/d"


@pytest.mark.parametrize(
    ("uri", "column_type", "date_format", "start"),
    [
        # Written in milliseconds.
        ("presto://h/c", "TIMESTAMP", None, "00:00:00.000500"),
        (SQL_SERVER, "DATETIME", None, "00:00:00.000500"),
        # Written in full, then rounded to .000 by the server.
        (SQL_SERVER, "DATETIME", None, "00:00:00.001000"),
        # Written in full, then rounded to the minute by the server.
        (SQL_SERVER, "SMALLDATETIME", None, "00:00:10"),
        (SQL_SERVER, "SMALLDATETIME", None, "00:00:29"),
        # Kept in full, so the first hour isn't read. It is counted all the same, as
        # the check doesn't know what a server does with the text.
        ("postgresql://h/d", "TIMESTAMP", None, "00:00:00.500000"),
        # Written in the format of the column.
        ("postgresql://h/d", "VARCHAR", "%Y-%m-%d %H:%M", "00:00:40"),
        ("postgresql://h/d", "BIGINT", "epoch_s", "00:00:00.500000"),
    ],
)
def test_a_start_the_sql_moves_back_counts_the_period_it_reads(
    app_context: None,
    uri: str,
    column_type: str,
    date_format: str | None,
    start: str,
) -> None:
    dataset = kolkata_dataset(uri, column_type, date_format)
    since, until = (
        datetime.fromisoformat(f"2026-11-01T{time}+00:00")
        for time in (start, "01:30:00")
    )

    assert _with_grain("PT1H", since, until, dataset, "ds") == (
        datetime(2026, 11, 1, 5, 30),
        datetime(2026, 11, 1, 7, 30),
    )


@pytest.mark.parametrize(
    ("uri", "since", "until", "expected"),
    [
        # SQL Server rounds both bounds to the nearest minute, 30 seconds up.
        (SQL_SERVER, "00:00:29", "01:00:29", ("05:30", "06:30")),
        (SQL_SERVER, "00:00:30", "01:00:30", ("06:30", "07:30")),
        # The last hour is one hour, whatever second it is read at.
        (SQL_SERVER, "09:00:10", "10:00:10", ("14:30", "15:30")),
        (SQL_SERVER, "09:00:40", "10:00:40", ("15:30", "16:30")),
        # Sybase is SAP ASE, which rounds, or SQL Anywhere, which keeps the seconds,
        # so every hour either of them reads is counted. Kusto documents neither.
        ("sybase+pyodbc://dsn", "00:00:40", "01:00:10", ("05:30", "07:30")),
        ("kustosql+https://h/d", "00:00:40", "01:00:10", ("05:30", "07:30")),
    ],
)
def test_a_small_datetime_is_compared_in_whole_minutes(
    app_context: None,
    uri: str,
    since: str,
    until: str,
    expected: tuple[str, str],
) -> None:
    dataset = kolkata_dataset(uri, "SMALLDATETIME")
    start, end = (
        datetime.fromisoformat(f"2026-11-01T{time}+00:00") for time in (since, until)
    )

    assert _with_grain("PT1H", start, end, dataset, "ds") == tuple(
        datetime.fromisoformat(f"2026-11-01T{time}") for time in expected
    )


@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    ("grain", "time_range", "minutes", "refused"),
    [
        (
            "PT1H",
            "2026-11-01T00:00:10Z : 2026-11-01T01:30:00Z",
            90,
            ("2026-11-01T05:30:00+05:30", "2026-11-01T07:30:00+05:30"),
        ),
        # 00:00 and 00:01 to the server, which reads the whole year between them.
        (
            "P1Y",
            "2026-01-01T00:00:10Z : 2026-01-01T00:00:40Z",
            1,
            ("2026-01-01T05:30:00+05:30", "2027-01-01T05:30:00+05:30"),
        ),
        ("PT1H", "2026-11-01T09:00:10Z : 2026-11-01T10:00:10Z", 60, None),
    ],
)
def test_a_small_datetime_filter_is_judged_by_what_sql_server_reads(
    mocker: MockerFixture,
    grain: str,
    time_range: str,
    minutes: int,
    refused: tuple[str, str] | None,
) -> None:
    mocker.patch.object(security_manager, "get_guest_rls_filters", return_value=[])
    use_datasource(mocker, kolkata_dataset(SQL_SERVER, "SMALLDATETIME"))
    set_limits(mocker, policy(max_span=(minutes, "PT1M")))
    context = grained_context(time_range, grain)

    if refused is None:
        check(context)
        return
    with pytest.raises(TimeRangeLimitError) as excinfo:
        check(context)
    start, end = refused
    assert excinfo.value.error.extra["reason_code"] == "MAX_SPAN_EXCEEDED"
    assert excinfo.value.error.extra["actual"] == {"start": start, "end": end}


@pytest.mark.parametrize(
    ("time_range", "time_offset", "since", "until"),
    [
        (
            KOLKATA_90_MINUTES,
            "1 week ago",
            datetime(2026, 10, 25, 5, 30),
            datetime(2026, 10, 25, 7, 30),
        ),
        # The 90 minutes before start at 22:30Z, inside an hour that isn't read.
        (
            KOLKATA_90_MINUTES,
            "inherit",
            datetime(2026, 11, 1, 4, 30),
            datetime(2026, 11, 1, 5, 30),
        ),
        (
            FRACTIONAL_START,
            "1 week ago",
            datetime(2026, 10, 25, 5, 30),
            datetime(2026, 10, 25, 7, 30),
        ),
        # Moved back by its length in whole seconds, 5399, it ends at 00:00:01Z, so
        # the hour from 00:00Z is read as well.
        (
            FRACTIONAL_START,
            "inherit",
            datetime(2026, 11, 1, 4, 30),
            datetime(2026, 11, 1, 6, 30),
        ),
    ],
)
def test_a_grained_comparison_is_as_long_as_the_rows_it_reads(
    stored_minutes: MakeDataset,
    time_range: str,
    time_offset: str,
    since: datetime,
    until: datetime,
) -> None:
    dataset = stored_minutes("2026-10-24", "2026-11-03", zone="Asia/Kolkata")
    context = grained_context(time_range, "PT1H", time_offsets=[time_offset])

    result = dataset.get_query_result(context.queries[0])
    ranges = get_query_ranges(dataset, context.queries[0], None)

    assert result.df["count"].tolist() == [120]
    minutes = (until - since) / timedelta(minutes=1)
    assert result.df[f"count__{time_offset}"].tolist() == [minutes]
    assert (since, until, time_offset) in ranges


def test_a_grained_date_column_keeps_its_calendar_days(mocker: MockerFixture) -> None:
    """The dates are not in UTC, so neither the SQL nor the check moves them."""
    mocker.patch.object(security_manager, "get_guest_rls_filters", return_value=[])
    dataset = make_dataset(extra='{"timezone": "America/Chicago"}')
    next(col for col in dataset.columns if col.column_name == "ds").type = "DATE"
    use_datasource(mocker, dataset)
    context = grained_context("2026-07-01 : 2026-07-08", "P1D")
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE t (ds DATE, name TEXT)")
    connection.executemany(
        "INSERT INTO t VALUES (?, 'a')",
        [(f"2026-07-{day:02}",) for day in range(1, 32)],
    )

    sql = dataset.get_query_str_extended(context.queries[0].to_dict()).sql

    assert connection.execute(sql).fetchall() == [("a", 7)]
    assert get_query_ranges(dataset, context.queries[0], None) == [
        (datetime(2026, 7, 1), datetime(2026, 7, 8), None)
    ]


@pytest.mark.parametrize(
    ("uri", "since"),
    [
        ("sqlite://", datetime(2026, 7, 1, 19)),
        # DuckDB truncates to a DATE and may read the bound as one, so July 1 in UTC
        # is counted too.
        ("duckdb:///:memory:", datetime(2026, 6, 30, 19)),
    ],
)
def test_a_day_starts_early_where_the_engine_may_compare_dates(
    app_context: None, uri: str, since: datetime
) -> None:
    from superset.models.core import Database

    if uri.startswith("duckdb"):
        pytest.importorskip("duckdb_engine")
    dataset = make_dataset(extra='{"timezone": "America/Chicago"}')
    dataset.database = Database(id=1, database_name="db", sqlalchemy_uri=uri)

    assert _with_grain(
        "P1D", datetime(2026, 7, 1), datetime(2026, 7, 8), dataset, "ds"
    ) == (since, datetime(2026, 7, 8, 19))


# --- The ranges answered for a dashboard's charts ---


@pytest.mark.parametrize(("minutes", "status"), [(60, "valid"), (90, "invalid")])
def test_a_chart_range_is_judged_on_the_pass_it_was_on(
    app_context: None, minutes: int, status: str
) -> None:
    """The range is judged from its answer, whose text alone doesn't say."""
    until = utc(11, 1, 7, 40)
    since = until - timedelta(minutes=minutes)
    bounds = [local_wall_time(bound, CHICAGO) for bound in (since, until)]
    chart_range = _range(0, (bounds[0], bounds[1], None, ()), CHICAGO)
    assert chart_range["since_offset"] == "-05:00"
    assert chart_range["until_offset"] == "-06:00"

    answer = _judge(
        {
            "ranges": json.loads(json.dumps([chart_range])),
            "dataset_id": None,
            "dashboard_id": None,
        },
        {
            "global_": {
                "max_span": {"quantity": 1, "time_grain": "PT1H"},
                "max_look_back": None,
                "max_look_forward": None,
            },
            "datasets": [],
            "dashboard": None,
        },
        local_wall_time(until, CHICAGO),
        open_time_filter=False,
        explore=False,
        zone=CHICAGO,
    )
    assert answer["judgement"]["status"] == status
