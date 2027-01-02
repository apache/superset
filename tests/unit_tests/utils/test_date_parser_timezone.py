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
Relative time ranges evaluated in a dataset's business zone.

The server clock under ``freezegun`` is UTC, so every "server vs dataset"
difference below is a real zone difference.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import mock
from zoneinfo import ZoneInfo

import freezegun
import pytest

from superset.utils.date_parser import (
    _ANCHOR_ZONE,
    _without_calendar_units,
    get_since_until,
    parse_human_datetime,
    parse_human_timedelta,
    resolve_wall_time,
    to_instant,
)

LA = ZoneInfo("America/Los_Angeles")
TOKYO = ZoneInfo("Asia/Tokyo")
SAO_PAULO = ZoneInfo("America/Sao_Paulo")  # 2018: DST began AT local midnight
HAVANA = ZoneInfo("America/Havana")  # DST ends at 01:00 -> 00:00 (midnight repeats)


@pytest.fixture(autouse=True)
def server_clock_is_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """
    Pin the server's local zone. parsedatetime reads ``time.localtime`` and
    freezegun does not apply the machine's zone to it, so on a non-UTC machine
    the "server" side of these tests would otherwise be unreproducible.
    """
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _elapsed(start: datetime | None, end: datetime | None, zone: ZoneInfo) -> timedelta:
    """Real elapsed time between two naive wall times in ``zone``."""
    assert start is not None
    assert end is not None
    return resolve_wall_time(end, zone).astimezone(timezone.utc) - resolve_wall_time(
        start, zone
    ).astimezone(timezone.utc)


# --- "today" near local midnight, server and dataset zones differ -------------


@freezegun.freeze_time("2024-06-15 02:00:00")  # server UTC: Jun 15; LA: Jun 14 19:00
def test_today_is_the_dataset_day_not_the_server_day_behind_the_server() -> None:
    assert get_since_until("Current day") == (
        datetime(2024, 6, 15),
        datetime(2024, 6, 16),
    )
    assert get_since_until("Current day", zone=LA) == (
        datetime(2024, 6, 14),
        datetime(2024, 6, 15),
    )


@freezegun.freeze_time("2024-06-14 20:00:00")  # server UTC: Jun 14; Tokyo: Jun 15 05:00
def test_today_is_the_dataset_day_not_the_server_day_ahead_of_the_server() -> None:
    assert get_since_until("Current day") == (
        datetime(2024, 6, 14),
        datetime(2024, 6, 15),
    )
    assert get_since_until("Current day", zone=TOKYO) == (
        datetime(2024, 6, 15),
        datetime(2024, 6, 16),
    )
    assert parse_human_datetime("today", zone=TOKYO) == datetime(2024, 6, 15)
    assert parse_human_datetime("now", zone=TOKYO) == datetime(2024, 6, 15, 5, 0)
    assert parse_human_datetime("yesterday", zone=TOKYO) == datetime(2024, 6, 14)


@freezegun.freeze_time("2024-06-15 02:00:00")
def test_explicit_dates_and_expressions_follow_the_zone_anchor() -> None:
    assert get_since_until(
        "datetrunc(datetime('now'), month) : datetime('today')", zone=LA
    ) == (datetime(2024, 6, 1), datetime(2024, 6, 14))
    # An absolute date is not touched by the zone.
    assert get_since_until("2020-01-02 : 2020-01-03", zone=LA) == (
        datetime(2020, 1, 2),
        datetime(2020, 1, 3),
    )
    assert parse_human_timedelta("1 day", zone=LA) == timedelta(days=1)


@freezegun.freeze_time("2024-06-15 02:00:00")
def test_zone_does_not_leak_out_of_the_call() -> None:
    get_since_until("Current day", zone=LA)
    assert _ANCHOR_ZONE.get() is None
    assert parse_human_datetime("today") == datetime(2024, 6, 15)


# --- ranges across DST transitions ---------------------------------------------


@freezegun.freeze_time("2024-03-10 20:00:00")  # LA 13:00 PDT, after spring forward
def test_calendar_and_fixed_duration_diverge_across_spring_forward() -> None:
    last_24_hours = get_since_until("Last 24 hours", zone=LA)
    last_1_day = get_since_until("Last 1 day", relative_start="now", zone=LA)

    # 24 hours stays 24 elapsed hours: the wall clock moved 25.
    assert last_24_hours == (datetime(2024, 3, 9, 12), datetime(2024, 3, 10, 13))
    assert _elapsed(*last_24_hours, LA) == timedelta(hours=24)

    # A calendar day is the same wall time yesterday: only 23 elapsed hours.
    assert last_1_day[0] == datetime(2024, 3, 9, 13)
    assert _elapsed(last_1_day[0], datetime(2024, 3, 10, 13), LA) == timedelta(hours=23)
    assert last_24_hours[0] != last_1_day[0]


@freezegun.freeze_time("2024-11-03 20:00:00")  # LA 12:00 PST, after fall back
def test_calendar_and_fixed_duration_diverge_across_fall_back() -> None:
    last_24_hours = get_since_until("Last 24 hours", zone=LA)
    last_1_day = get_since_until("Last 1 day", relative_start="now", zone=LA)

    assert last_24_hours == (datetime(2024, 11, 2, 13), datetime(2024, 11, 3, 12))
    assert _elapsed(*last_24_hours, LA) == timedelta(hours=24)

    assert last_1_day[0] == datetime(2024, 11, 2, 12)
    assert _elapsed(last_1_day[0], datetime(2024, 11, 3, 12), LA) == timedelta(hours=25)


@freezegun.freeze_time("2024-03-10 20:00:00")
def test_a_local_day_is_23_hours_on_spring_forward() -> None:
    since, until = get_since_until("Current day", zone=LA)
    assert (since, until) == (datetime(2024, 3, 10), datetime(2024, 3, 11))
    assert _elapsed(since, until, LA) == timedelta(hours=23)


@freezegun.freeze_time("2024-11-03 20:00:00")
def test_a_local_day_is_25_hours_on_fall_back() -> None:
    since, until = get_since_until("Current day", zone=LA)
    assert _elapsed(since, until, LA) == timedelta(hours=25)


@freezegun.freeze_time("2024-03-10 20:00:00")
def test_range_spanning_spring_forward_week() -> None:
    since, until = get_since_until("Current week", zone=LA)
    assert (since, until) == (datetime(2024, 3, 4), datetime(2024, 3, 11))
    assert _elapsed(since, until, LA) == timedelta(days=7) - timedelta(hours=1)


@freezegun.freeze_time("2024-11-03 20:00:00")
def test_range_spanning_fall_back_week() -> None:
    since, until = get_since_until("Current week", zone=LA)
    assert (since, until) == (datetime(2024, 10, 28), datetime(2024, 11, 4))
    assert _elapsed(since, until, LA) == timedelta(days=7) + timedelta(hours=1)


def test_now_inside_the_repeated_hour_keeps_its_place_in_it() -> None:
    # freezegun's now(tz) drops ``fold``, which the real clock sets, so build
    # the same value the real clock would give: 09:30 UTC is the SECOND 01:30.
    real_now = datetime(2024, 11, 3, 9, 30, tzinfo=timezone.utc).astimezone(LA)
    assert real_now.fold == 1
    with mock.patch(
        "superset.utils.date_parser._now",
        return_value=real_now.replace(tzinfo=None),
    ):
        since, until = get_since_until("Last 2 hours", zone=LA)
    # Two elapsed hours back from 01:30 PST is 00:30 PDT, not 23:30.
    assert (str(since), str(until)) == (
        "2024-11-03 00:30:00-07:00",
        "2024-11-03 01:30:00-08:00",
    )


def test_a_range_may_cross_from_the_first_pass_of_an_hour_into_the_second() -> None:
    """01:45 before the change comes before 01:15 after it."""
    real_now = datetime(2024, 11, 3, 9, 15, tzinfo=timezone.utc).astimezone(LA)
    with mock.patch(
        "superset.utils.date_parser._now", return_value=real_now.replace(tzinfo=None)
    ):
        since, until = get_since_until("Last 30 minutes", zone=LA)
        with pytest.raises(ValueError, match="From date cannot be larger"):
            get_since_until("now : 30 minutes ago", zone=LA)
    assert (str(since), str(until)) == (
        "2024-11-03 01:45:00-07:00",
        "2024-11-03 01:15:00-08:00",
    )


@pytest.mark.parametrize("now", ["2024-03-10 20:00:00", "2024-11-03 20:00:00"])
@pytest.mark.parametrize(
    "time_range",
    [
        "24 hours ago : now",
        "-24 hours : now",
        "1440 minutes ago : now",
        "now : 24 hours from now",
        "now : in 24 hours",
    ],
)
def test_hours_ago_are_elapsed_hours_like_the_last_hours(
    now: str, time_range: str
) -> None:
    with freezegun.freeze_time(now):
        assert _elapsed(*get_since_until(time_range, zone=LA), LA) == timedelta(
            hours=24
        )


NEW_YORK = ZoneInfo("America/New_York")


def _bounds_at(now: str, **kwargs: Any) -> list[str]:
    """The bounds, in UTC, of a New York range evaluated at the UTC time ``now``."""
    instant = datetime.fromisoformat(now).replace(tzinfo=timezone.utc)
    local = instant.astimezone(NEW_YORK).replace(tzinfo=None)
    parser = "superset.utils.date_parser"
    with (
        # freezegun drops ``fold``, which the real clock sets.
        mock.patch(f"{parser}._now", return_value=local),
        mock.patch("superset.feature_flag_manager.is_feature_enabled"),
    ):
        bounds = get_since_until(zone=NEW_YORK, **kwargs)
    instants = [to_instant(bound, NEW_YORK) for bound in bounds if bound]
    return [f"{bound.astimezone(timezone.utc):%m-%d %H:%M}" for bound in instants]


@pytest.mark.parametrize(
    "now,time_range,expected",
    [
        # 01:15 for the second time: the hour before is the first pass.
        ("2026-11-01T06:15", "Last 1 hour", ["11-01 04:15", "11-01 05:15"]),
        ("2026-03-08T07:30", "Last 1 hour", ["03-08 05:30", "03-08 06:30"]),
        # The day before a day of 23 or 25 hours is a whole day too.
        ("2026-03-08T17:00", "Current day", ["03-07 05:00", "03-08 05:00"]),
        ("2026-11-01T17:00", "Current day", ["10-31 04:00", "11-01 04:00"]),
        # Subtracting on the wall clock gives an empty period here.
        (
            "2026-03-09T00:00",
            "2026-03-08T03:30:00 : 2026-03-08T04:30:00",
            ["03-08 06:30", "03-08 07:30"],
        ),
        # A bound with an offset and a local one: 29 hours.
        (
            "2026-11-03T00:00",
            "2026-11-01T00:00:00Z : 2026-11-02T00:00:00",
            ["10-30 19:00", "11-01 00:00"],
        ),
    ],
)
def test_the_inherited_comparison_is_the_period_before(
    now: str, time_range: str, expected: list[str]
) -> None:
    assert (
        _bounds_at(now, time_range=time_range, instant_time_comparison_range="r")
        == expected
    )


@pytest.mark.parametrize(
    "time_shift",
    ["1 hour ago", "1 hour", "60 minutes ago", "an hour ago", "1 hr ago", "1h ago"],
)
def test_a_shift_by_hours_is_elapsed_time(time_shift: str) -> None:
    """The first hour after clocks go forward, compared with the hour before."""
    assert _bounds_at(
        "2026-03-09T00:00",
        time_range="2026-03-08T03:30:00 : 2026-03-08T04:30:00",
        time_shift=time_shift,
    ) == ["03-08 06:30", "03-08 07:30"]


@pytest.mark.parametrize(
    "time_shift,expected",
    [
        ("1 day ago", ["03-07 17:00", "03-07 18:00"]),
        ("1 day 1 hour ago", ["03-07 16:00", "03-07 17:00"]),
        ("24 hours ago", ["03-07 16:00", "03-07 17:00"]),
        ("1.5 hours ago", ["03-08 14:30", "03-08 15:30"]),
        # Names a time of day, whatever the bound is.
        ("2 hours before noon", ["03-08 14:00", "03-08 14:00"]),
    ],
)
def test_a_shift_moves_days_on_the_clock_and_hours_as_elapsed_time(
    time_shift: str, expected: list[str]
) -> None:
    noon = "2026-03-08T12:00:00 : 2026-03-08T13:00:00"
    assert (
        _bounds_at("2026-03-09T00:00", time_range=noon, time_shift=time_shift)
        == expected
    )


@pytest.mark.parametrize(
    "time_shift,expected",
    [
        # 8 March at noon, 16:00Z, less 24 hours: 11:00 on the 7th.
        ("1 day 24 hours ago", "03-07 16:00"),
        ("24 hours 1 day ago", "03-07 16:00"),
        ("1 day, 24 hours ago", "03-07 16:00"),
        ("1d24h ago", "03-07 16:00"),
        ("1 day 36 hours ago", "03-07 04:00"),
        # 2 March at noon, 17:00Z, on the other side of the change.
        ("1 week 48 hours ago", "02-28 17:00"),
        ("1 month 24 hours ago", "02-08 17:00"),
        ("1 quarter 24 hours ago", "12-08 17:00"),
        ("3 months 24 hours ago", "12-08 17:00"),
        ("2 days ago", "03-07 17:00"),
        ("48 hours ago", "03-07 16:00"),
    ],
)
def test_a_shift_by_days_and_a_day_of_hours_keeps_the_hours_elapsed(
    time_shift: str, expected: str
) -> None:
    noon = "2026-03-09T12:00:00 : 2026-03-09T12:00:00"
    bounds = _bounds_at("2026-03-10T00:00", time_range=noon, time_shift=time_shift)
    assert bounds == [expected] * 2


@pytest.mark.parametrize(
    "now,time_range,expected",
    [
        # From 01:40 to the second 01:10, which is earlier on the clock.
        ("2026-11-01T06:10", "30 minutes ago : now", ["10-31 05:40", "10-31 06:10"]),
        # From the first 01:15 to the second, which are equal on the clock.
        ("2026-11-01T06:15", "Last 1 hour", ["10-31 05:15", "10-31 06:15"]),
        # A range of a day or more, or one that ends later, keeps its clock times.
        (
            "2026-11-01T06:10",
            "2026-10-30T01:10:00 : now",
            ["10-29 05:10", "10-31 05:10"],
        ),
        ("2026-11-01T20:00", "today : now", ["10-31 04:00", "10-31 19:00"]),
        ("2026-03-08T19:00", "today : now", ["03-07 05:00", "03-07 20:00"]),
    ],
)
def test_a_shift_by_a_day_from_a_day_of_23_or_25_hours(
    now: str, time_range: str, expected: list[str]
) -> None:
    assert _bounds_at(now, time_range=time_range, time_shift="1 day ago") == expected


@pytest.mark.parametrize(
    "shift,day",
    [
        ({"time_shift": "1 week ago"}, "10-25"),
        ({"time_shift": "1 month ago"}, "10-01"),
        ({"instant_time_comparison_range": "w"}, "10-25"),
        ({"instant_time_comparison_range": "m"}, "10-01"),
    ],
)
def test_a_longer_shift_from_a_repeated_hour(shift: dict[str, str], day: str) -> None:
    time_range = "30 minutes ago : now"
    assert _bounds_at("2026-11-01T06:10", time_range=time_range, **shift) == [
        f"{day} 05:40",
        f"{day} 06:10",
    ]


def test_a_shift_that_names_a_time_does_not_keep_the_length() -> None:
    since, until = _bounds_at(
        "2026-11-01T06:10", time_range="30 minutes ago : now", time_shift="yesterday"
    )
    assert since == until


@pytest.mark.parametrize("since", ["1 hour ago", "1 hr ago", "an hour ago"])
def test_a_phrase_for_a_bound_is_elapsed_time_too(since: str) -> None:
    spring = _bounds_at("2026-03-08T07:30", time_range=f"{since} : now")
    assert spring == ["03-08 06:30", "03-08 07:30"]
    # From the second 01:15 to the first.
    autumn = _bounds_at("2026-11-01T06:15", time_range=f"{since} : now")
    assert autumn == ["11-01 05:15", "11-01 06:15"]


def test_hours_are_elapsed_when_a_name_is_the_zone_of_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    until = " : DATEADD(DATETIME('2026-11-01 00:30 EDT'), 2, HOUR)"
    assert _bounds_at("2026-11-02T00:00", time_range=until) == ["11-01 06:30"]


def test_a_bound_with_an_offset_is_ordered_with_a_local_one() -> None:
    now, since = "2024-06-16T00:00", "2024-06-15T12:00:00Z"
    assert _bounds_at(now, since=since, until="2024-06-15T09:00:00") == [
        "06-15 12:00",
        "06-15 13:00",
    ]
    with pytest.raises(ValueError, match="From date cannot be larger"):
        _bounds_at(now, since=since, until="2024-06-15T07:00:00")


def test_the_normalizer_keeps_its_position() -> None:
    args: Any = ["2024-01-01 : 2024-01-02", *[None] * 6, mock.Mock()]
    assert get_since_until(*args)[0] == datetime(2024, 1, 1)


# --- missing and repeated local midnight ----------------------------------------


@freezegun.freeze_time("2018-11-04 15:00:00")
def test_a_missing_midnight_moves_to_the_first_instant_of_the_day() -> None:
    assert get_since_until("Current day", zone=SAO_PAULO)[0] == datetime(2018, 11, 4, 1)


def test_truncating_a_second_pass_gives_the_first_midnight() -> None:
    """In Havana 00:30 happens twice; the day starts at the first 00:00."""
    real_now = datetime(2024, 11, 3, 5, 30, tzinfo=timezone.utc).astimezone(HAVANA)
    assert real_now.fold == 1
    with mock.patch(
        "superset.utils.date_parser._now", return_value=real_now.replace(tzinfo=None)
    ):
        since, _ = get_since_until("datetrunc(datetime('now'), day) : now", zone=HAVANA)
    assert str(since) == "2024-11-03 00:00:00-04:00"


def test_a_repeated_midnight_is_its_first_occurrence() -> None:
    midnight = datetime(2024, 11, 3)
    assert resolve_wall_time(midnight, HAVANA).astimezone(timezone.utc) == datetime(
        2024, 11, 3, 4, tzinfo=timezone.utc
    )
    # A time already known to be the second occurrence stays there.
    assert resolve_wall_time(midnight.replace(fold=1), HAVANA).astimezone(
        timezone.utc
    ) == datetime(2024, 11, 3, 5, tzinfo=timezone.utc)


# --- no zone --------------------------------------------------------------------


@freezegun.freeze_time("2024-06-15 02:00:00")
@pytest.mark.parametrize(
    "time_range",
    [
        "Current day",
        "Last day",
        "Last week",
        "Last 24 hours",
        "Last hour",
        "Next 2 hours",
        "previous calendar month",
        "today : tomorrow",
        "start of this month : end of this month",
    ],
)
def test_no_zone_is_unchanged(time_range: str) -> None:
    without = get_since_until(time_range)
    assert get_since_until(time_range, zone=None) == without
    # UTC equals the (frozen) server clock, so it must agree too.
    assert get_since_until(time_range, zone=ZoneInfo("UTC")) == without
    assert all(b is None or b.tzinfo is None for b in without)


@freezegun.freeze_time("2024-06-15 02:00:00")
def test_no_zone_pins_the_server_clock_values() -> None:
    assert get_since_until("Current day") == (
        datetime(2024, 6, 15),
        datetime(2024, 6, 16),
    )
    assert get_since_until("Last 24 hours") == (
        datetime(2024, 6, 14, 2),
        datetime(2024, 6, 15, 2),
    )
    assert parse_human_datetime("today") == datetime(2024, 6, 15)
    assert parse_human_datetime("now") == datetime(2024, 6, 15, 2)
    assert get_since_until(
        "Last hour", relative_start="today", relative_end="today"
    ) == (
        datetime(2024, 6, 14, 23),
        datetime(2024, 6, 15),
    )


@freezegun.freeze_time("2024-06-15 02:00:00")
def test_wrapper_default_relative_start_still_anchors_on_midnight_in_a_zone() -> None:
    """
    An explicit ``relative_start`` wins, so "Last hour" at 19:00 in Los Angeles is
    23:00 to 00:00 of the previous day there, as it is without a zone.
    """
    assert get_since_until(
        "Last hour", relative_start="today", relative_end="today", zone=LA
    ) == (datetime(2024, 6, 13, 23), datetime(2024, 6, 14))


@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("1 day 2 hours ago", "0 day 2 hours ago"),
        ("1-day 2 hours ago", "0-day 2 hours ago"),
        ("1.5day 2 hours ago", "0day 2 hours ago"),
        ("1.5-day 2 hours ago", "0-day 2 hours ago"),
        ("-1d2h", "-0d2h"),
        ("a week, 2 hours ago", "0 week, 2 hours ago"),
    ],
)
def test_the_amount_of_a_calendar_unit_is_replaced_not_its_separator(
    phrase: str, expected: str
) -> None:
    assert _without_calendar_units(phrase) == expected


def test_a_hyphenated_unit_does_not_move_the_hours_across_a_clock_change() -> None:
    """The parser does not read "1-day", so only the 2 hours are left."""
    noon = "2026-03-06T12:00:00 : 2026-03-06T12:00:00"
    for phrase in ("1-day 2 hours ago", "2 hours ago"):
        bounds = _bounds_at("2026-03-10T00:00", time_range=noon, time_shift=phrase)
        assert bounds == ["03-06 15:00"] * 2
