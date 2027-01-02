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
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import freezegun
import pytest
from dateutil.relativedelta import relativedelta

from superset.commands.chart.exceptions import (
    TimeRangeAmbiguousError,
    TimeRangeParseFailError,
)
from superset.constants import InstantTimeComparison
from superset.utils.date_parser import (
    DateArithmeticOutOfRangeError,
    DateRangeMigration,
    datetime_eval,
    elapsed_shifts_in,
    get_past_or_future,
    get_since_until,
    is_constant_human_timedelta,
    is_parseable_human_timedelta,
    normalize_time_delta,
    parse_human_datetime,
    parse_human_timedelta,
    parse_past_timedelta,
    reference_now,
    shift_bounds,
    TimeDeltaAmbiguousError,
)
from tests.unit_tests.conftest import with_feature_flags


def mock_parse_human_datetime(s: str) -> Optional[datetime]:  # noqa: C901
    if s == "now":
        return datetime(2016, 11, 7, 9, 30, 10)
    elif s == "2018":
        return datetime(2018, 1, 1)
    elif s == "2018-9":
        return datetime(2018, 9, 1)
    elif s == "today":
        return datetime(2016, 11, 7)
    elif s == "yesterday":
        return datetime(2016, 11, 6)
    elif s == "tomorrow":
        return datetime(2016, 11, 8)
    elif s == "Last year":
        return datetime(2015, 11, 7)
    elif s == "Last week":
        return datetime(2015, 10, 31)
    elif s == "Last 5 months":
        return datetime(2016, 6, 7)
    elif s == "Next 5 months":
        return datetime(2017, 4, 7)
    elif s in ["5 days", "5 days ago"]:
        return datetime(2016, 11, 2)
    elif s == "2000-01-01T00:00:00":
        return datetime(2000, 1, 1)
    elif s == "2018-01-01T00:00:00":
        return datetime(2018, 1, 1)
    elif s == "2018-01-10T00:00:00":
        return datetime(2018, 1, 10)
    elif s == "2018-12-31T23:59:59":
        return datetime(2018, 12, 31, 23, 59, 59)
    elif s == "2022-01-01T00:00:00":
        return datetime(2022, 1, 1)
    else:
        return None


@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_get_since_until() -> None:
    result: tuple[Optional[datetime], Optional[datetime]]
    expected: tuple[Optional[datetime], Optional[datetime]]

    result = get_since_until()
    expected = None, datetime(2016, 11, 7)
    assert result == expected

    result = get_since_until(" : now")
    expected = None, datetime(2016, 11, 7, 9, 30, 10)
    assert result == expected

    result = get_since_until("yesterday : tomorrow")
    expected = datetime(2016, 11, 6), datetime(2016, 11, 8)
    assert result == expected

    result = get_since_until(" : now")
    expected = None, datetime(2016, 11, 7, 9, 30, 10)
    assert result == expected

    result = get_since_until(" : last 2 minutes")
    expected = None, datetime(2016, 11, 7, 9, 28, 10)
    assert result == expected

    result = get_since_until(" : prior 2 minutes")
    expected = None, datetime(2016, 11, 7, 9, 28, 10)
    assert result == expected

    result = get_since_until(" : next 2 minutes")
    expected = None, datetime(2016, 11, 7, 9, 32, 10)
    assert result == expected

    result = get_since_until("start of this month : ")
    expected = datetime(2016, 11, 1), None
    assert result == expected

    result = get_since_until("start of next month : ")
    expected = datetime(2016, 12, 1), None
    assert result == expected

    result = get_since_until("end of this month : ")
    expected = datetime(2016, 11, 30), None
    assert result == expected

    result = get_since_until("end of next month : ")
    expected = datetime(2016, 12, 31), None
    assert result == expected

    result = get_since_until("beginning of next year : ")
    expected = datetime(2017, 1, 1), None
    assert result == expected

    result = get_since_until("beginning of last year : ")
    expected = datetime(2015, 1, 1), None
    assert result == expected

    result = get_since_until("last day of this month : ")
    expected = datetime(2016, 11, 30), None
    assert result == expected

    result = get_since_until("last day of next month : ")
    expected = datetime(2016, 12, 31), None
    assert result == expected

    result = get_since_until("last day of this quarter : ")
    expected = datetime(2016, 12, 31), None
    assert result == expected

    result = get_since_until("last day of last quarter : ")
    expected = datetime(2016, 9, 30), None
    assert result == expected

    result = get_since_until("last of the month : ")
    expected = datetime(2016, 11, 30), None
    assert result == expected

    result = get_since_until("last day of the quarter : ")
    expected = datetime(2016, 12, 31), None
    assert result == expected

    # whitespace variants inside the phrase are tolerated like the
    # "start of/end of" patterns
    result = get_since_until("last  day  of	this month : ")
    expected = datetime(2016, 11, 30), None
    assert result == expected

    result = get_since_until("last of	the month : ")
    expected = datetime(2016, 11, 30), None
    assert result == expected

    result = get_since_until("2018-01-01T00:00:00 : 2018-12-31T23:59:59")
    expected = datetime(2018, 1, 1), datetime(2018, 12, 31, 23, 59, 59)
    assert result == expected

    result = get_since_until("Last year")
    expected = datetime(2015, 11, 7), datetime(2016, 11, 7)
    assert result == expected

    result = get_since_until("Last quarter")
    expected = datetime(2016, 8, 7), datetime(2016, 11, 7)
    assert result == expected

    result = get_since_until("Last 5 months")
    expected = datetime(2016, 6, 7), datetime(2016, 11, 7)
    assert result == expected

    result = get_since_until("Last 1 month")
    expected = datetime(2016, 10, 7), datetime(2016, 11, 7)
    assert result == expected

    result = get_since_until("Next 5 months")
    expected = datetime(2016, 11, 7), datetime(2017, 4, 7)
    assert result == expected

    result = get_since_until("Next 1 month")
    expected = datetime(2016, 11, 7), datetime(2016, 12, 7)
    assert result == expected

    result = get_since_until(since="5 days")
    expected = datetime(2016, 11, 2), datetime(2016, 11, 7)
    assert result == expected

    result = get_since_until(since="5 days ago", until="tomorrow")
    expected = datetime(2016, 11, 2), datetime(2016, 11, 8)
    assert result == expected

    result = get_since_until(time_range="yesterday : tomorrow", time_shift="1 day")
    expected = datetime(2016, 11, 5), datetime(2016, 11, 7)
    assert result == expected

    result = get_since_until(time_range="5 days : now")
    expected = datetime(2016, 11, 2), datetime(2016, 11, 7, 9, 30, 10)
    assert result == expected

    result = get_since_until("Last week", relative_end="now")
    expected = datetime(2016, 10, 31), datetime(2016, 11, 7, 9, 30, 10)
    assert result == expected

    result = get_since_until("Last week", relative_start="now")
    expected = datetime(2016, 10, 31, 9, 30, 10), datetime(2016, 11, 7)
    assert result == expected

    result = get_since_until("Last week", relative_start="now", relative_end="now")
    expected = datetime(2016, 10, 31, 9, 30, 10), datetime(2016, 11, 7, 9, 30, 10)
    assert result == expected

    result = get_since_until("previous calendar week")
    expected = datetime(2016, 10, 31, 0, 0, 0), datetime(2016, 11, 7, 0, 0, 0)
    assert result == expected

    result = get_since_until("previous calendar month")
    expected = datetime(2016, 10, 1, 0, 0, 0), datetime(2016, 11, 1, 0, 0, 0)
    assert result == expected

    result = get_since_until("previous calendar year")
    expected = datetime(2015, 1, 1, 0, 0, 0), datetime(2016, 1, 1, 0, 0, 0)
    assert result == expected

    result = get_since_until("Current day")
    expected = datetime(2016, 11, 7, 0, 0, 0), datetime(2016, 11, 8, 0, 0, 0)
    assert result == expected

    result = get_since_until("Current week")
    expected = datetime(2016, 11, 7, 0, 0, 0), datetime(2016, 11, 14, 0, 0, 0)
    assert result == expected

    result = get_since_until("Current month")
    expected = datetime(2016, 11, 1, 0, 0, 0), datetime(2016, 12, 1, 0, 0, 0)
    assert result == expected

    result = get_since_until("Current quarter")
    expected = datetime(2016, 10, 1, 0, 0, 0), datetime(2017, 1, 1, 0, 0, 0)
    assert result == expected

    result = get_since_until("Current year")
    expected = expected = datetime(2016, 1, 1, 0, 0, 0), datetime(2017, 1, 1, 0, 0, 0)
    assert result == expected

    # Tests for our new instant_time_comparison logic and Feature Flag off
    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="y",
    )
    expected = datetime(2000, 1, 1), datetime(2018, 1, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="m",
    )
    expected = datetime(2000, 1, 1), datetime(2018, 1, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="w",
    )
    expected = datetime(2000, 1, 1), datetime(2018, 1, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="r",
    )
    expected = datetime(2000, 1, 1), datetime(2018, 1, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        time_shift="1 year ago",
    )
    expected = datetime(1999, 1, 1), datetime(2017, 1, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        time_shift="1 month ago",
    )
    expected = datetime(1999, 12, 1), datetime(2017, 12, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        time_shift="1 week ago",
    )
    expected = datetime(1999, 12, 25), datetime(2017, 12, 25)
    assert result == expected

    # Test time_shift with date range format (contains ' : ')
    result = get_since_until(
        time_range="today : tomorrow",
        time_shift="yesterday : today",
    )
    # When time_shift contains ' : ', it should be parsed as a new time range
    expected = datetime(2016, 11, 6), datetime(2016, 11, 7)
    assert result == expected

    with pytest.raises(ValueError):  # noqa: PT011
        get_since_until(time_range="tomorrow : yesterday")


def test_get_since_until_malformed_time_range_raises_clean_error() -> None:
    # A malformed custom/relative date expression (e.g. a hyphen where the
    # grammar expects a comma) must surface as a clean validation error
    # instead of letting the raw pyparsing ValueError escape to the caller.
    with pytest.raises(TimeRangeParseFailError) as exc_info:
        get_since_until(
            time_range="DATEADD(DATETIME('today') - 5, DAYS) : now",
        )
    # Callers that catch the parser's ValueError must keep working.
    assert isinstance(exc_info.value, ValueError)


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_get_since_until_instant_time_comparison_enabled() -> None:
    result: tuple[Optional[datetime], Optional[datetime]]
    expected: tuple[Optional[datetime], Optional[datetime]]

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="y",
    )
    expected = datetime(1999, 1, 1), datetime(2017, 1, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="m",
    )
    expected = datetime(1999, 12, 1), datetime(2017, 12, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="w",
    )
    expected = datetime(1999, 12, 25), datetime(2017, 12, 25)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="r",
    )
    expected = datetime(1981, 12, 31), datetime(2000, 1, 1)
    assert result == expected

    result = get_since_until(
        time_range="2000-01-01T00:00:00 : 2018-01-01T00:00:00",
        instant_time_comparison_range="unknown",
    )
    expected = datetime(2000, 1, 1), datetime(2018, 1, 1)
    assert result == expected


def test_previous_calendar_quarter():
    with freezegun.freeze_time("2023-01-15"):
        result = get_since_until("previous calendar quarter")
        expected = (datetime(2022, 10, 1), datetime(2023, 1, 1))
        assert result == expected

    with freezegun.freeze_time("2023, 4, 15"):
        result = get_since_until("previous calendar quarter")
        expected = (datetime(2023, 1, 1), datetime(2023, 4, 1))
        assert result == expected

    with freezegun.freeze_time("2023, 8, 15"):
        result = get_since_until("previous calendar quarter")
        expected = (datetime(2023, 4, 1), datetime(2023, 7, 1))
        assert result == expected

    with freezegun.freeze_time("2023, 10, 15"):
        result = get_since_until("previous calendar quarter")
        expected = (datetime(2023, 7, 1), datetime(2023, 10, 1))
        assert result == expected

    with freezegun.freeze_time("2024, 1, 1"):
        result = get_since_until("previous calendar quarter")
        expected = (datetime(2023, 10, 1), datetime(2024, 1, 1))
        assert result == expected


@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_get_since_until_to_date() -> None:
    # The mock pins "today" to Monday 2016-11-07. A "<unit> to date" range
    # runs from the start of the current unit through the end of today.
    result = get_since_until("week to date")
    expected = datetime(2016, 11, 7), datetime(2016, 11, 8)
    assert result == expected

    result = get_since_until("month to date")
    expected = datetime(2016, 11, 1), datetime(2016, 11, 8)
    assert result == expected

    result = get_since_until("quarter to date")
    expected = datetime(2016, 10, 1), datetime(2016, 11, 8)
    assert result == expected

    result = get_since_until("year to date")
    expected = datetime(2016, 1, 1), datetime(2016, 11, 8)
    assert result == expected

    # The phrases are matched case-insensitively.
    result = get_since_until("Month to date")
    expected = datetime(2016, 11, 1), datetime(2016, 11, 8)
    assert result == expected

    result = get_since_until("Year to date")
    expected = datetime(2016, 1, 1), datetime(2016, 11, 8)
    assert result == expected


def test_get_since_until_to_date_freezegun() -> None:
    # Real (unmocked) parser, frozen at a Sunday: weeks start on Monday,
    # matching the DATETRUNC week semantics used by "Current week".
    with freezegun.freeze_time("2023-01-15"):
        result = get_since_until("week to date")
        expected = (datetime(2023, 1, 9), datetime(2023, 1, 16))
        assert result == expected

        result = get_since_until("month to date")
        expected = (datetime(2023, 1, 1), datetime(2023, 1, 16))
        assert result == expected

        result = get_since_until("quarter to date")
        expected = (datetime(2023, 1, 1), datetime(2023, 1, 16))
        assert result == expected

        result = get_since_until("year to date")
        expected = (datetime(2023, 1, 1), datetime(2023, 1, 16))
        assert result == expected

    with freezegun.freeze_time("2023, 8, 15"):
        result = get_since_until("quarter to date")
        expected = (datetime(2023, 7, 1), datetime(2023, 8, 16))
        assert result == expected

        result = get_since_until("month to date")
        expected = (datetime(2023, 8, 1), datetime(2023, 8, 16))
        assert result == expected


def test_get_since_until_sub_day_shorthand() -> None:
    """
    Sub-day "Last <unit>" / "Next <unit>" shorthand must resolve to a bounded
    range anchored on `now` (not the literal "today"/midnight) at any wall-clock
    time. Exercises the real, unmocked `get_since_until` (unlike
    `test_get_since_until`, which mocks `parse_human_datetime`), frozen at a
    non-midnight instant so both bounds of the range anchor consistently.
    """
    with freezegun.freeze_time("2026-09-14 17:16:40"):
        result = get_since_until("Last hour")
        expected = (
            datetime(2026, 9, 14, 16, 16, 40),
            datetime(2026, 9, 14, 17, 16, 40),
        )
        assert result == expected

        result = get_since_until("Last minute")
        expected = (
            datetime(2026, 9, 14, 17, 15, 40),
            datetime(2026, 9, 14, 17, 16, 40),
        )
        assert result == expected

        result = get_since_until("Last second")
        expected = (
            datetime(2026, 9, 14, 17, 16, 39),
            datetime(2026, 9, 14, 17, 16, 40),
        )
        assert result == expected

        result = get_since_until("Last 5 minutes")
        expected = (
            datetime(2026, 9, 14, 17, 11, 40),
            datetime(2026, 9, 14, 17, 16, 40),
        )
        assert result == expected

        result = get_since_until("Last 2 hours")
        expected = (
            datetime(2026, 9, 14, 15, 16, 40),
            datetime(2026, 9, 14, 17, 16, 40),
        )
        assert result == expected

        # "Next <unit>" hits the same shorthand rewrite from the other side: the
        # since bound (not the matched unit) used to default to the literal
        # "today", which undershot to midnight instead of anchoring on "now".
        result = get_since_until("Next second")
        expected = (
            datetime(2026, 9, 14, 17, 16, 40),
            datetime(2026, 9, 14, 17, 16, 41),
        )
        assert result == expected

        result = get_since_until("Next minute")
        expected = (
            datetime(2026, 9, 14, 17, 16, 40),
            datetime(2026, 9, 14, 17, 17, 40),
        )
        assert result == expected

        result = get_since_until("Next hour")
        expected = (
            datetime(2026, 9, 14, 17, 16, 40),
            datetime(2026, 9, 14, 18, 16, 40),
        )
        assert result == expected

        result = get_since_until("Next 2 hours")
        expected = (
            datetime(2026, 9, 14, 17, 16, 40),
            datetime(2026, 9, 14, 19, 16, 40),
        )
        assert result == expected


def test_get_since_until_sub_day_next_with_explicit_relative_bounds() -> None:
    """
    superset.common.utils.time_range_utils.get_since_until_from_time_range(),
    the production wrapper around this function, always passes explicit
    `relative_start`/`relative_end` -- defaulting to `DEFAULT_RELATIVE_START_TIME`
    / `DEFAULT_RELATIVE_END_TIME`, both "today" out of the box -- rather than
    relying on `get_since_until()`'s own internal default. An explicit override
    always wins over `get_default_bound_for_shorthand()`, so a sub-day
    "Next <unit>" resolves with `since` pinned to literal midnight instead of
    `now`; pin that this still produces a correctly-ordered range.
    """
    with freezegun.freeze_time("2026-09-14 17:16:40"):
        result = get_since_until(
            "Next second", relative_start="today", relative_end="today"
        )
        expected = (datetime(2026, 9, 14, 0, 0), datetime(2026, 9, 14, 0, 0, 1))
        assert result == expected

        result = get_since_until(
            "Next minute", relative_start="today", relative_end="today"
        )
        expected = (datetime(2026, 9, 14, 0, 0), datetime(2026, 9, 14, 0, 1))
        assert result == expected

        result = get_since_until(
            "Next hour", relative_start="today", relative_end="today"
        )
        expected = (datetime(2026, 9, 14, 0, 0), datetime(2026, 9, 14, 1, 0))
        assert result == expected

        result = get_since_until(
            "Next 2 hours", relative_start="today", relative_end="today"
        )
        expected = (datetime(2026, 9, 14, 0, 0), datetime(2026, 9, 14, 2, 0))
        assert result == expected


@pytest.mark.parametrize("month", range(1, 13))
@pytest.mark.parametrize("offset", [None, 0, 480, -330])
def test_datetrunc_quarter_preserves_timezone(
    month: int, offset: Optional[int]
) -> None:
    """Quarter truncation retains the offset and resets all smaller fields."""
    tz = timezone(timedelta(minutes=offset)) if offset is not None else None
    value = datetime(2024, month, 28, 12, 34, 56, 123456, tzinfo=tz)
    result = datetime_eval(f"DATETRUNC(DATETIME('{value.isoformat()}'), QUARTER)")
    expected = datetime(2024, 3 * ((month - 1) // 3) + 1, 1, tzinfo=tz)
    assert result == expected
    assert result is not None
    assert result.utcoffset() == expected.utcoffset()


@pytest.mark.parametrize("offset", [0, 480, -330])
def test_get_since_until_with_timezone_aware_quarter(offset: int) -> None:
    """A quarter boundary can be compared with an offset-aware range end."""
    tz = timezone(timedelta(minutes=offset))
    start = datetime(2024, 5, 31, 12, 34, 56, tzinfo=tz)
    end = datetime(2024, 7, 1, tzinfo=tz)
    result = get_since_until(
        f"DATETRUNC(DATETIME('{start.isoformat()}'), QUARTER) : "
        f"DATETIME('{end.isoformat()}')"
    )
    assert result == (datetime(2024, 4, 1, tzinfo=tz), end)


@pytest.mark.parametrize("offset", [0, 480, -330])
@pytest.mark.parametrize("aware_start", [True, False])
def test_get_since_until_with_mixed_quarter_bounds(
    offset: int, aware_start: bool
) -> None:
    """Mixed bounds retain their offsets and legacy wall-clock ordering."""
    tz = timezone(timedelta(minutes=offset))
    with freezegun.freeze_time("2024-06-01 12:00:00"):
        if aware_start:
            start = datetime(2024, 5, 31, 12, tzinfo=tz).isoformat()
            result = get_since_until(f"DATETRUNC(DATETIME('{start}'), QUARTER) : now")
            expected = (datetime(2024, 4, 1, tzinfo=tz), datetime(2024, 6, 1, 12))
        else:
            result = get_since_until(
                "DATETRUNC(DATETIME('2024-05-31T12:00:00'), QUARTER) : "
                f"DATETIME('{datetime(2024, 6, 1, 12, tzinfo=tz).isoformat()}')"
            )
            expected = (datetime(2024, 4, 1), datetime(2024, 6, 1, 12, tzinfo=tz))
    assert result == expected
    assert result[0] is not None
    assert result[1] is not None
    assert result[0].utcoffset() == expected[0].utcoffset()
    assert result[1].utcoffset() == expected[1].utcoffset()


@pytest.mark.parametrize(
    "start,end",
    [
        ("2024-07-01T00:00:00+08:00", "2024-06-30T23:00:00"),
        ("2024-07-01T00:00:00", "2024-06-30T23:00:00-05:30"),
    ],
)
def test_get_since_until_rejects_reversed_mixed_quarter_bounds(
    start: str, end: str
) -> None:
    """Mixed ranges still reject reversed wall-clock boundaries."""
    with pytest.raises(ValueError, match="From date cannot be larger than to date"):
        get_since_until(f"DATETRUNC(DATETIME('{start}'), QUARTER) : DATETIME('{end}')")


def test_get_since_until_compares_aware_quarter_bounds_as_instants() -> None:
    """Two explicit offsets are ordered by instant rather than wall time."""
    result = get_since_until(
        "DATETRUNC(DATETIME('2024-05-31T12:00:00+08:00'), QUARTER) : "
        "DATETIME('2024-03-31T23:00:00+00:00')"
    )
    assert result == (
        datetime(2024, 4, 1, tzinfo=timezone(timedelta(hours=8))),
        datetime(2024, 3, 31, 23, tzinfo=timezone.utc),
    )
    with pytest.raises(ValueError, match="From date cannot be larger than to date"):
        get_since_until(
            "DATETRUNC(DATETIME('2024-05-31T12:00:00-05:30'), QUARTER) : "
            "DATETIME('2024-04-01T00:00:00+00:00')"
        )


@pytest.mark.parametrize("unit", ["", ", DAY"])
def test_datediff_with_mixed_quarter_bounds(unit: str) -> None:
    """DATEDIFF can still subtract a naive endpoint from an aware quarter."""
    result = datetime_eval(
        "DATEDIFF(DATETRUNC(DATETIME('2024-05-31T12:00:00+08:00'), QUARTER), "
        f"DATETIME('2024-06-01'){unit})"
    )
    assert result == 61


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
def test_inherited_comparison_with_mixed_quarter_bounds() -> None:
    """The inherited window can end at an aware quarter start."""
    with freezegun.freeze_time("2024-04-03 00:00:00"):
        start, end = get_since_until(
            "DATETRUNC(DATETIME('2024-05-31T12:00:00+00:00'), QUARTER) : now",
            instant_time_comparison_range="r",
        )

    assert start is not None
    assert end is not None
    start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
    end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
    assert start == datetime(2024, 3, 30, tzinfo=timezone.utc)
    assert end == datetime(2024, 4, 1, tzinfo=timezone.utc)


@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_datetime_eval() -> None:
    result = datetime_eval("datetime('now')")
    expected = datetime(2016, 11, 7, 9, 30, 10)
    assert result == expected

    result = datetime_eval("datetime('today')")
    expected = datetime(2016, 11, 7)
    assert result == expected

    result = datetime_eval("datetime('2018')")
    expected = datetime(2018, 1, 1)
    assert result == expected

    result = datetime_eval("datetime('2018-9')")
    expected = datetime(2018, 9, 1)
    assert result == expected

    # Parse compact arguments spelling
    result = datetime_eval("dateadd(datetime('today'),1,year,)")
    expected = datetime(2017, 11, 7)
    assert result == expected

    result = datetime_eval("dateadd(datetime('today'), -2, year)")
    expected = datetime(2014, 11, 7)
    assert result == expected

    result = datetime_eval("dateadd(datetime('today'), 2, quarter)")
    expected = datetime(2017, 5, 7)
    assert result == expected

    result = datetime_eval("dateadd(datetime('today'), 3, month)")
    expected = datetime(2017, 2, 7)
    assert result == expected

    result = datetime_eval("dateadd(datetime('today'), -3, week)")
    expected = datetime(2016, 10, 17)
    assert result == expected

    result = datetime_eval("dateadd(datetime('today'), 3, day)")
    expected = datetime(2016, 11, 10)
    assert result == expected

    result = datetime_eval("dateadd(datetime('now'), 3, hour)")
    expected = datetime(2016, 11, 7, 12, 30, 10)
    assert result == expected

    result = datetime_eval("dateadd(datetime('now'), 40, minute)")
    expected = datetime(2016, 11, 7, 10, 10, 10)
    assert result == expected

    result = datetime_eval("dateadd(datetime('now'), -11, second)")
    expected = datetime(2016, 11, 7, 9, 29, 59)
    assert result == expected

    result = datetime_eval("datetrunc(datetime('now'), year)")
    expected = datetime(2016, 1, 1, 0, 0, 0)
    assert result == expected

    result = datetime_eval("datetrunc(datetime('now'), quarter)")
    expected = datetime(2016, 10, 1, 0, 0, 0)
    assert result == expected

    result = datetime_eval("datetrunc(datetime('now'), month)")
    expected = datetime(2016, 11, 1, 0, 0, 0)
    assert result == expected

    result = datetime_eval("datetrunc(datetime('now'), day)")
    expected = datetime(2016, 11, 7, 0, 0, 0)
    assert result == expected

    result = datetime_eval("datetrunc(datetime('now'), week)")
    expected = datetime(2016, 11, 7, 0, 0, 0)
    assert result == expected

    result = datetime_eval("datetrunc(datetime('now'), hour)")
    expected = datetime(2016, 11, 7, 9, 0, 0)
    assert result == expected

    result = datetime_eval("datetrunc(datetime('now'), minute)")
    expected = datetime(2016, 11, 7, 9, 30, 0)
    assert result == expected

    result = datetime_eval("datetrunc(datetime('now'), second)")
    expected = datetime(2016, 11, 7, 9, 30, 10)
    assert result == expected

    result = datetime_eval("lastday(datetime('now'), year)")
    expected = datetime(2016, 12, 31, 0, 0, 0)
    assert result == expected

    result = datetime_eval("lastday(datetime('today'), month)")
    expected = datetime(2016, 11, 30, 0, 0, 0)
    assert result == expected

    result = datetime_eval("holiday('Christmas')")
    expected = datetime(2016, 12, 25, 0, 0, 0)
    assert result == expected

    result = datetime_eval("holiday('Labor day', datetime('2018-01-01T00:00:00'))")
    expected = datetime(2018, 9, 3, 0, 0, 0)
    assert result == expected

    # Saudi Arabia holidays - try both English and Arabic names as the default
    # language varies by environment (ar in some envs, en_US in CI)
    sa_holiday_test_passed = False
    for holiday_name in ["Eid al-Fitr", "عطلة عيد الفطر"]:
        try:
            result = datetime_eval(
                f"holiday('{holiday_name}', datetime('2000-01-01T00:00:00'), 'SA')"
            )
            # Lunar-calendar dates are revised between holidays releases, so
            # accept the adjacent days the package has reported for this year.
            assert result in (datetime(2000, 1, 7), datetime(2000, 1, 8))
            sa_holiday_test_passed = True
            break
        except ValueError:
            continue

    assert sa_holiday_test_passed

    result = datetime_eval(
        "holiday('Boxing day', datetime('2018-01-01T00:00:00'), 'UK')"
    )
    expected = datetime(2018, 12, 26, 0, 0, 0)
    assert result == expected

    result = datetime_eval(
        "holiday('Juneteenth', datetime('2022-01-01T00:00:00'), 'US')"
    )
    expected = datetime(2022, 6, 19, 0, 0, 0)
    assert result == expected

    result = datetime_eval(
        "holiday('Independence Day', datetime('2022-01-01T00:00:00'), 'US')"
    )
    expected = datetime(2022, 7, 4, 0, 0, 0)
    assert result == expected

    result = datetime_eval(
        "lastday(dateadd(datetime('2018-01-01T00:00:00'), 1, month), month)"
    )
    expected = datetime(2018, 2, 28, 0, 0, 0)
    assert result == expected

    result = datetime_eval(
        "datediff(datetime('2018-01-01T00:00:00'), datetime('2018-01-10T00:00:00'))"  # pylint: disable=line-too-long,useless-suppression
    )
    assert result == 9

    result = datetime_eval(
        "datediff(datetime('2018-01-10T00:00:00'), datetime('2018-01-01T00:00:00'))"  # pylint: disable=line-too-long,useless-suppression
    )
    assert result == -9

    result = datetime_eval(
        "datediff(datetime('2018-01-01T00:00:00'), datetime('2018-01-10T00:00:00'), day)"  # pylint: disable=line-too-long,useless-suppression  # noqa: E501
    )
    assert result == 9

    result = datetime_eval(
        "datediff(datetime('2018-01-01T00:00:00'), datetime('2018-01-10T00:00:00'), year)"  # pylint: disable=line-too-long,useless-suppression  # noqa: E501
    )
    assert result == 0

    result = datetime_eval(
        "dateadd("
        "datetime('2018-01-01T00:00:00'), "
        "datediff(datetime('2018-01-10T00:00:00'), datetime('2018-01-01T00:00:00')), "  # pylint: disable=line-too-long,useless-suppression
        "day,"
        "),"
    )
    expected = datetime(2017, 12, 23, 0, 0, 0)
    assert result == expected


def test_holiday_reads_a_country_given_without_a_datetime() -> None:
    """
    Both arguments after the holiday name are optional, so the country can be
    the second one. Boxing Day tells the calendars apart: the UK has it and the
    default US calendar does not.
    """
    with freezegun.freeze_time("2026-06-15"):
        assert datetime_eval("holiday('Boxing Day', 'UK')") == datetime(2026, 12, 26)

        with pytest.raises(ValueError, match="Unable to find such a holiday"):
            datetime_eval("holiday('Boxing Day')")


def test_holiday_reads_a_country_past_an_empty_datetime_slot() -> None:
    with freezegun.freeze_time("2026-06-15"):
        assert datetime_eval("holiday('Boxing Day', , 'UK')") == datetime(2026, 12, 26)


@pytest.mark.parametrize(
    "country",
    [
        "ZZ",
        "United Kingdom",  # written out in full rather than as the ISO code
        "us",  # the right code in the wrong case
    ],
)
def test_holiday_rejects_a_country_without_a_calendar(country: str) -> None:
    """
    A country the holidays package has no calendar for is the caller's to
    correct, so it has to arrive as a ValueError rather than as whatever the
    package raises.
    """
    expression = (
        f"holiday('Christmas Day', datetime('2019-01-01T00:00:00'), '{country}')"
    )
    with pytest.raises(ValueError, match=f"Unable to find such a country: .{country}."):
        datetime_eval(expression)


@patch("superset.utils.date_parser.datetime")
def test_parse_human_timedelta(mock_datetime: Mock) -> None:
    mock_datetime.now.return_value = datetime(2019, 4, 1)
    mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)
    assert parse_human_timedelta("now") == timedelta(0)
    assert parse_human_timedelta("1 year") == timedelta(366)
    assert parse_human_timedelta("-1 year") == timedelta(-365)
    assert parse_human_timedelta(None) == timedelta(0)
    assert parse_human_timedelta("1 month", datetime(2019, 4, 1)) == timedelta(30)
    assert parse_human_timedelta("1 month", datetime(2019, 5, 1)) == timedelta(31)
    assert parse_human_timedelta("1 month", datetime(2019, 2, 1)) == timedelta(28)
    assert parse_human_timedelta("-1 month", datetime(2019, 2, 1)) == timedelta(-31)


@patch("superset.utils.date_parser.datetime")
def test_parse_past_timedelta(mock_datetime: Mock) -> None:
    mock_datetime.now.return_value = datetime(2019, 4, 1)
    mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)
    assert parse_past_timedelta("1 year") == timedelta(365)
    assert parse_past_timedelta("-1 year") == timedelta(365)
    assert parse_past_timedelta("52 weeks") == timedelta(364)
    assert parse_past_timedelta("1 month") == timedelta(31)


def test_get_past_or_future() -> None:
    # 2020 is a leap year
    dttm = datetime(2020, 2, 29)
    assert get_past_or_future("1 year", dttm) == datetime(2021, 2, 28)
    assert get_past_or_future("-1 year", dttm) == datetime(2019, 2, 28)
    assert get_past_or_future("1 month", dttm) == datetime(2020, 3, 29)
    assert get_past_or_future("3 month", dttm) == datetime(2020, 5, 29)


def test_get_past_or_future_quarters() -> None:
    # parsedatetime has no notion of quarters (it would leave the source time
    # unchanged); quarter phrases are rewritten to months before parsing
    dttm = datetime(2024, 5, 15, 10, 30, 45)
    assert get_past_or_future("1 quarter ago", dttm) == datetime(
        2024, 2, 15, 10, 30, 45
    )
    assert get_past_or_future("2 quarters ago", dttm) == datetime(
        2023, 11, 15, 10, 30, 45
    )
    assert get_past_or_future("1 quarter later", dttm) == datetime(
        2024, 8, 15, 10, 30, 45
    )
    assert get_past_or_future("1 QUARTER ago", dttm) == datetime(
        2024, 2, 15, 10, 30, 45
    )
    # leading zeros and any whitespace run between the count and the unit
    # are part of the phrase, however long they are
    assert get_past_or_future("00000000002\tquarters  ago", dttm) == datetime(
        2023, 11, 15, 10, 30, 45
    )
    # a unit that merely starts with "quarter" is not a quarter phrase
    assert get_past_or_future("1 quartersx ago", dttm) == dttm
    assert get_past_or_future("1 quarter_ ago", dttm) == dttm
    # absurdly long digit runs are not rewritten (bounded to keep matching
    # linear and the month count small); they parse like any other
    # unintelligible phrase, i.e. the source time comes back unchanged
    assert get_past_or_future("0" * 100_000 + " quarters ago", dttm) == dttm


def test_parse_human_timedelta_unparseable_is_zero() -> None:
    # the parser leaves unparseable phrases as the source time, so their
    # delta is zero; a zero delta alone cannot distinguish them from
    # legitimate zero-shift phrases (see is_parseable_human_timedelta)
    dttm = datetime(2024, 5, 15)
    assert parse_human_timedelta("not a real offset", dttm) == timedelta(0)


def test_is_parseable_human_timedelta() -> None:
    assert is_parseable_human_timedelta("1 week ago")
    assert is_parseable_human_timedelta("one year ago")
    assert is_parseable_human_timedelta("1 quarter ago")
    # zero-shift phrases parse successfully even though their delta is zero
    assert is_parseable_human_timedelta("0 days ago")
    assert not is_parseable_human_timedelta("not a real offset")
    assert not is_parseable_human_timedelta("invalid-date-range")
    assert not is_parseable_human_timedelta("")
    assert not is_parseable_human_timedelta(None)
    # absurdly long digit runs are not rewritten to months; they are
    # unparseable like any other unintelligible phrase
    assert not is_parseable_human_timedelta("9" * 100_000 + " quarters ago")


def test_is_constant_human_timedelta() -> None:
    # phrases that shift every source time by the same amount
    assert is_constant_human_timedelta("1 week ago")
    assert is_constant_human_timedelta("1 month ago")
    assert is_constant_human_timedelta("52 weeks ago")
    assert is_constant_human_timedelta("1 year ago")
    assert is_constant_human_timedelta("one year ago")
    assert is_constant_human_timedelta("1 quarter ago")
    assert is_constant_human_timedelta("2 days later")
    # a zero shift is still a constant one
    assert is_constant_human_timedelta("0 days ago")
    # anchors resolve to a fixed point instead: how far they move a source
    # time depends on where in the day that source time falls
    assert not is_constant_human_timedelta("yesterday")
    assert not is_constant_human_timedelta("last month")
    assert not is_constant_human_timedelta("noon")
    assert not is_constant_human_timedelta("friday")
    assert not is_constant_human_timedelta("june")
    # a phrase nothing can parse is not a delta either
    assert not is_constant_human_timedelta("not a real offset")
    assert not is_constant_human_timedelta("")
    assert not is_constant_human_timedelta(None)


def test_is_constant_human_timedelta_matches_applied_shift() -> None:
    """
    The probes stand in for real source timestamps, so the verdict has to hold
    for source times they never looked at: an accepted phrase shifts arbitrary
    timestamps equally, a rejected one does not.
    """
    sources = [
        datetime(2021, 3, 14, 2, 30),
        datetime(2021, 11, 7, 1, 30),
        datetime(2024, 2, 29, 23, 59, 59),
        datetime(2020, 1, 1, 0, 0),
    ]

    deltas = {get_past_or_future("1 week ago", src) - src for src in sources}
    assert deltas == {timedelta(days=-7)}

    anchored = {get_past_or_future("yesterday", src) - src for src in sources}
    assert len(anchored) > 1


def test_normalize_time_delta() -> None:
    assert normalize_time_delta("30 seconds ago") == {"seconds": -30}
    assert normalize_time_delta("5 minutes later") == {"minutes": 5}
    assert normalize_time_delta("12 hours ago") == {"hours": -12}
    assert normalize_time_delta("2 weeks ago") == {"weeks": -2}
    assert normalize_time_delta("28 days ago") == {"days": -28}
    assert normalize_time_delta("2 months later") == {"months": 2}
    assert normalize_time_delta("1 year ago") == {"years": -1}
    # quarters are converted to months (pd.DateOffset has no quarters argument)
    assert normalize_time_delta("1 quarter ago") == {"months": -3}
    assert normalize_time_delta("2 quarters later") == {"months": 6}
    # matching is case-insensitive and the result uses lowercase keys
    assert normalize_time_delta("1 QUARTER ago") == {"months": -3}
    assert normalize_time_delta("1 Year AGO") == {"years": -1}
    # a bare phrase is ambiguous here: the comparison join reads the
    # offset through this function while the fetch reads it as a past
    # range, so "1 year" must fail instead of joining a year forward
    # against data fetched from the previous year. Callers that know
    # the direction (the dttm-column shift) accept the bare form
    # themselves.
    for bare in ("1 month", "1 year", "2 years", " 1 quarter "):
        with pytest.raises(TimeDeltaAmbiguousError):
            normalize_time_delta(bare)

    with pytest.raises(TimeDeltaAmbiguousError):
        normalize_time_delta("one year ago")


def test_parse_human_datetime() -> None:
    with pytest.raises(TimeRangeAmbiguousError):
        parse_human_datetime("2 days")

    with pytest.raises(TimeRangeAmbiguousError):
        parse_human_datetime("2 day")

    with pytest.raises(TimeRangeParseFailError):
        parse_human_datetime("xxxxxxx")

    assert parse_human_datetime("2015-04-03") == datetime(2015, 4, 3, 0, 0)
    assert parse_human_datetime("2/3/1969") == datetime(1969, 2, 3, 0, 0)

    assert parse_human_datetime("now") <= datetime.now()
    assert parse_human_datetime("yesterday") < datetime.now()
    assert date.today() - timedelta(1) == parse_human_datetime("yesterday").date()

    assert (
        parse_human_datetime("one year ago").date()
        == (datetime.now() - relativedelta(years=1)).date()
    )
    assert (
        parse_human_datetime("2 years after").date()
        == (datetime.now() + relativedelta(years=2)).date()
    )


def test_parse_human_datetime_quarters() -> None:
    # Neither dateutil nor parsedatetime understands quarters, so
    # "1 quarter ago" used to fail to parse while "1 quarter from now"
    # silently resolved to the current time. Quarter phrases must
    # behave like the equivalent month phrases.
    with reference_now(datetime(2026, 12, 26, 9, 40)):
        assert parse_human_datetime("1 quarter ago") == datetime(2026, 9, 26)
        assert parse_human_datetime("2 quarters ago") == datetime(2026, 6, 26)
        assert parse_human_datetime("1 quarter later") == datetime(2027, 3, 26)
        assert parse_human_datetime("1 QUARTER ago") == datetime(2026, 9, 26)
        assert parse_human_datetime("1 quarter from now") == parse_human_datetime(
            "3 months from now"
        )
        assert parse_human_datetime("0 quarters ago") == datetime(2026, 12, 26)
        # a bare quarter phrase stays ambiguous, as with other units
        with pytest.raises(TimeRangeAmbiguousError):
            parse_human_datetime("1 quarter")
        # a unit that merely starts with "quarter" is not a quarter phrase
        with pytest.raises(TimeRangeParseFailError):
            parse_human_datetime("1 quartersx ago")
        # out-of-range shifts must fail instead of silently becoming now
        with pytest.raises(DateArithmeticOutOfRangeError):
            parse_human_datetime("10000 quarters ago")
        with pytest.raises(DateArithmeticOutOfRangeError):
            parse_human_datetime("10000 years from now")


def test_get_since_until_quarter_bounds() -> None:
    with reference_now(datetime(2026, 12, 26, 9, 40)):
        since, until = get_since_until("1 quarter ago : now")
        assert since == datetime(2026, 9, 26)
        assert until == datetime(2026, 12, 26, 9, 40)


def test_date_range_migration() -> None:
    params = '{"time_range": "   8 days     : 2020-03-10T00:00:00"}'
    assert re.search(DateRangeMigration.x_dateunit_in_since, params)

    params = '{"time_range": "2020-03-10T00:00:00 :    8 days    "}'
    assert re.search(DateRangeMigration.x_dateunit_in_until, params)

    params = '{"time_range": "   2 weeks    :    8 days    "}'
    assert re.search(DateRangeMigration.x_dateunit_in_since, params)
    assert re.search(DateRangeMigration.x_dateunit_in_until, params)

    params = '{"time_range": "2 weeks ago : 8 days later"}'
    assert not re.search(DateRangeMigration.x_dateunit_in_since, params)
    assert not re.search(DateRangeMigration.x_dateunit_in_until, params)

    field = "   8 days   "
    assert re.search(DateRangeMigration.x_dateunit, field)

    field = "last week"
    assert not re.search(DateRangeMigration.x_dateunit, field)

    field = "10 years ago"
    assert not re.search(DateRangeMigration.x_dateunit, field)


@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_first_of_with_explicit_scope() -> None:
    """Test 'first of [scope] [unit]' expressions that return a single date."""
    result = get_since_until("first of this month : ")
    assert result == (datetime(2016, 11, 1), None)

    result = get_since_until("first of last month : ")
    assert result == (datetime(2016, 10, 1), None)

    result = get_since_until("first of next month : ")
    assert result == (datetime(2016, 12, 1), None)

    result = get_since_until("first of prior month : ")
    assert result == (datetime(2016, 10, 1), None)

    result = get_since_until("first day of this year : ")
    assert result == (datetime(2016, 1, 1), None)

    result = get_since_until("first day of last year : ")
    assert result == (datetime(2015, 1, 1), None)

    result = get_since_until("first day of this week : ")
    assert result == (datetime(2016, 11, 7), None)


@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_first_of_with_default_scope() -> None:
    """Test 'first of the [unit]' expressions that default to 'this'."""
    result = get_since_until("first of the month : ")
    assert result == (datetime(2016, 11, 1), None)

    result = get_since_until("first of the year : ")
    assert result == (datetime(2016, 1, 1), None)

    result = get_since_until("first day of the month : ")
    assert result == (datetime(2016, 11, 1), None)

    result = get_since_until("first day of the week : ")
    assert result == (datetime(2016, 11, 7), None)


@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_first_subunit_of_with_explicit_scope() -> None:
    """Test 'first [subunit] of [scope] [unit]' expressions that return a range."""
    result = get_since_until("first week of this year")
    assert result == (datetime(2016, 1, 1), datetime(2016, 1, 8))

    result = get_since_until("first month of this quarter")
    assert result == (datetime(2016, 10, 1), datetime(2016, 11, 1))

    result = get_since_until("first week of last month")
    assert result == (datetime(2016, 10, 1), datetime(2016, 10, 8))


@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_first_subunit_of_with_default_scope() -> None:
    """Test 'first [subunit] of the [unit]' expressions that default to 'this'."""
    result = get_since_until("first week of the year")
    assert result == (datetime(2016, 1, 1), datetime(2016, 1, 8))

    result = get_since_until("first month of the quarter")
    assert result == (datetime(2016, 10, 1), datetime(2016, 11, 1))


# Tests for bounded whitespace regex patterns in time_range_lookup
@pytest.mark.parametrize(
    "time_range",
    [
        "last 7 days : ",
        "this week : ",
        "start of next month : ",
        "prior quarter : ",
        "last  7 days : ",
        "last   7 days : ",
        "last    7 days : ",
        "last     7 days : ",
        "start of     next     month : ",  # 5 spaces - valid
        "last week : ",
        "last  week : ",
        "last     week : ",
        "next 12 months : ",
        "next  12  months : ",
        "next     12     months : ",
        "last 7days : ",  # \s{0,5} allows 0 spaces after number - valid
    ],
)
@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_time_range_bounded_whitespace_regex_valid(time_range: str) -> None:
    """Match expressions with 1-5 spaces between tokens."""
    result = get_since_until(time_range)
    assert result[0] is not None, f"Expected '{time_range}' to parse successfully"


@pytest.mark.parametrize(
    "time_range",
    [
        "last      7 days : ",
        "last7days : ",
        "lastweek : ",
        "last : ",
        "start of : ",
        "last 7 days extra : ",
    ],
)
@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_time_range_bounded_whitespace_regex_invalid(time_range: str) -> None:
    """Reject expressions with 0 or 6+ spaces (fall back to DATETIME wrapping)."""
    result = get_since_until(time_range)
    assert result[0] is None, f"Expected '{time_range}' to NOT match bounded regex"


def test_datetime_eval_does_not_emit_parsedatetime_debug_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    Regression for #33365: ``parsedatetime`` emits a noisy DEBUG record
    (``parsedatetime:eval now with context - False, False``) every time
    ``datetime_eval`` runs against a relative expression. In production
    deployments running at DEBUG level this floods the logs — the user
    report notes "this appears frequently" and a search of the issue
    tracker turns up "dozens of places where people have posted a log
    with that in it."

    The fix is to silence the ``parsedatetime`` logger at module load
    in ``superset/utils/date_parser.py`` (e.g.
    ``logging.getLogger("parsedatetime").setLevel(logging.WARNING)``).
    Their own DEBUG output is internal library chatter that Superset
    does not surface to operators in any actionable way.

    This test captures all log records at DEBUG level during a single
    ``datetime_eval`` call and asserts that none of them come from the
    ``parsedatetime`` logger. If the suppression is removed or bypassed,
    the test fails immediately.
    """
    import logging

    with caplog.at_level(logging.DEBUG):
        datetime_eval("datetime('now')")

    parsedatetime_records = [
        r for r in caplog.records if r.name.startswith("parsedatetime")
    ]
    assert not parsedatetime_records, (
        "parsedatetime emitted DEBUG records during datetime_eval — these "
        "flood production logs. Records: "
        + repr([(r.levelname, r.getMessage()) for r in parsedatetime_records])
    )


def test_lastday_supports_quarter_and_day() -> None:
    """`handle_end_of` emits LASTDAY for quarter and day, so the grammar must
    accept them.

    The `lastday` rule only matched `year | month | week`, so every "end of ...
    quarter" and "end of ... day" range raised
    `ValueError: Expected {'year' | 'month' | 'week'}` instead of resolving.
    """
    assert datetime_eval(
        "LASTDAY(datetime('2026-08-12T15:30:45'), quarter)"
    ) == datetime(2026, 9, 30)
    assert datetime_eval("LASTDAY(datetime('2026-08-12T15:30:45'), day)") == datetime(
        2026, 8, 12
    )


def test_lastday_quarter_boundaries() -> None:
    """Every month resolves to the last day of the quarter containing it."""
    expected = {
        1: datetime(2026, 3, 31),
        2: datetime(2026, 3, 31),
        3: datetime(2026, 3, 31),
        4: datetime(2026, 6, 30),
        5: datetime(2026, 6, 30),
        6: datetime(2026, 6, 30),
        7: datetime(2026, 9, 30),
        8: datetime(2026, 9, 30),
        9: datetime(2026, 9, 30),
        10: datetime(2026, 12, 31),
        11: datetime(2026, 12, 31),
        12: datetime(2026, 12, 31),
    }
    for month, last_day in expected.items():
        assert (
            datetime_eval("LASTDAY(datetime('2026-%02d-15'), quarter)" % month)
            == last_day
        )


def test_lastday_quarter_from_a_longer_month() -> None:
    """The 31st must survive a move into a 30-day quarter-end month."""
    assert datetime_eval("LASTDAY(datetime('2026-08-31'), quarter)") == datetime(
        2026, 9, 30
    )
    # Q1 of a leap year, where the source month is shorter than the target.
    assert datetime_eval("LASTDAY(datetime('2024-02-15'), quarter)") == datetime(
        2024, 3, 31
    )


@patch("superset.utils.date_parser.parse_human_datetime", mock_parse_human_datetime)
def test_get_since_until_end_of_quarter_and_day() -> None:
    """End-to-end: the "end of ..." time ranges these units feed."""
    for time_range, expected_until in [
        ("2020-01-01 : end of this quarter", datetime(2016, 12, 31)),
        ("2020-01-01 : end of last quarter", datetime(2016, 9, 30)),
        ("2020-01-01 : end of next quarter", datetime(2017, 3, 31)),
        ("2020-01-01 : end of this day", datetime(2016, 11, 7)),
        ("2020-01-01 : end of prior 3 days", datetime(2016, 11, 4)),
    ]:
        _, until = get_since_until(time_range)
        assert until == expected_until, time_range


@pytest.mark.parametrize(
    "time_range",
    [
        "2025-03-15 - 2025-04-01",
        "2025-03-15:",
        "last week",
        "",
        ": 2025-04-01",
        "garbage",
        "2025-03-15 :",
        "2025-03-15 :2025-04-01",
        "2025-03-15: 2025-04-01",
    ],
)
def test_reject_malformed_time_range(time_range: str) -> None:
    """Explicit malformed ranges must not become an upper-bound-only scan."""
    error: pytest.ExceptionInfo[TimeRangeParseFailError]
    with pytest.raises(TimeRangeParseFailError) as error:
        get_since_until(time_range=time_range)
    assert error.value.field_name == "time_range"


@pytest.mark.parametrize(
    ("time_range", "expected"),
    [
        ("2025-03-15 : 2025-04-01", (datetime(2025, 3, 15), datetime(2025, 4, 1))),
        ("2025-03-15 : ", (datetime(2025, 3, 15), None)),
        (" : 2025-04-01", (None, datetime(2025, 4, 1))),
        (" : ", (None, None)),
        ("No filter", (None, None)),
        ("2025-03-15 : No filter", (datetime(2025, 3, 15), None)),
        ("No filter : 2025-04-01", (None, datetime(2025, 4, 1))),
        ("No filter : No filter", (None, None)),
    ],
)
def test_explicit_time_ranges_remain_valid(
    time_range: str, expected: tuple[datetime | None, datetime | None]
) -> None:
    """Explicit open bounds and the no-filter sentinel retain their meaning."""
    assert get_since_until(time_range=time_range) == expected


def test_legacy_bounds_without_time_range() -> None:
    """Omitting time_range still permits legacy separately supplied bounds."""
    assert get_since_until(since="2025-03-15", until="2025-04-01") == (
        datetime(2025, 3, 15),
        datetime(2025, 4, 1),
    )


def test_datetime_eval_rejects_deeply_nested_expressions() -> None:
    """
    The expression grammar recurses once per nesting level, so a pathological
    or pasted expression exhausts the interpreter stack before the parser can
    report a parse failure. It must surface as a ValueError like every other
    malformed expression, not as a RecursionError.
    """
    expression = "dateadd(" * 200 + "datetime('2024-01-01')" + ")" * 200
    with pytest.raises(ValueError, match="nested too deeply"):
        datetime_eval(expression)


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
def test_get_since_until_inherited_comparison_with_mixed_offset_bounds() -> None:
    """Inherited duration accepts the same mixed bounds as range validation."""
    with freezegun.freeze_time("2024-06-01 12:00:00"):
        result = get_since_until(
            "2024-04-01T00:00:00+08:00 : now",
            instant_time_comparison_range="r",
        )
    assert result == (
        datetime(2024, 1, 29, 20, tzinfo=timezone.utc),
        datetime(2024, 3, 31, 16, tzinfo=timezone.utc),
    )


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
@pytest.mark.parametrize(
    "duration",
    [timedelta(hours=4, minutes=30), timedelta(hours=12), timedelta(hours=36)],
)
def test_inherited_comparison_preserves_naive_duration(duration: timedelta) -> None:
    """An inherited comparison ends at the start and has the same duration."""
    start = datetime(2024, 4, 2, 12)
    end = start + duration
    assert get_since_until(
        f"{start.isoformat()} : {end.isoformat()}", instant_time_comparison_range="r"
    ) == (start - duration, start)


@pytest.mark.parametrize(
    "phrase,source",
    [
        ("3000 years ago", datetime(2026, 12, 13)),
        ("1 day later", datetime(9999, 12, 31)),
        ("1 year ago", datetime(1, 6, 1)),
        ("2 months ago", datetime(1, 1, 15)),
        ("-99999 years", datetime(2024, 1, 1)),
        ("999999999 days ago", datetime(2024, 1, 15)),
        # Leading zeros must not smuggle an out-of-range shift past the
        # check, however many digits the phrase carries.
        ("00000003000 years ago", datetime(2026, 12, 13)),
        ("10000000000 years ago", datetime(2026, 12, 13)),
        # parsedatetime recognizes "now" here and returns a non-zero flag
        # with the source time unchanged, so the shift itself has to be
        # range-checked rather than relying on the flag.
        ("10000 years from now", datetime(2026, 12, 13)),
        ("10000 years later", datetime(2026, 12, 13)),
        # A leading "-" is honored even with "later"/"from now", so these
        # shift backwards past the start of the supported range.
        ("-1 day later", datetime(1, 1, 1)),
        ("-10000 years from now", datetime(2026, 12, 13)),
        # "ago" does not negate a second time: "-3000 years ago" still
        # shifts backwards, matching parsedatetime ("-1 day ago" is one
        # day before the source, not one day after).
        ("-3000 years ago", datetime(2024, 1, 1)),
        # Whitespace runs of any kind/length and a leading "+" do not
        # take a shift out of the range check.
        ("3000\tyears   ago", datetime(2026, 12, 13)),
        ("  10000 years  from   now ", datetime(2026, 12, 13)),
        ("+10000 years later", datetime(2026, 12, 13)),
        # A quarter count too large to rewrite to months is still a
        # numeric shift, and still out of range.
        ("99999999999 quarters ago", datetime(2024, 1, 1)),
    ],
)
def test_get_past_or_future_overflow_raises(phrase: str, source: datetime) -> None:
    """
    A numeric shift whose result falls outside datetime's supported range
    must fail loudly. parsedatetime echoes the source time back with a zero
    parse flag for such phrases, which used to turn the shift into a silent
    no-op (e.g. "Last 3000 years" rendered an empty range).
    """
    with pytest.raises(ValueError, match="out of range"):
        get_past_or_future(phrase, source)


def test_get_past_or_future_in_range_boundaries_still_work() -> None:
    """Shifts landing exactly on the range ends keep working."""
    assert get_past_or_future("2023 years ago", datetime(2024, 1, 1)) == datetime(
        1, 1, 1
    )
    assert get_past_or_future("7975 years later", datetime(2024, 1, 1)) == datetime(
        9999, 1, 1
    )
    assert get_past_or_future("0 days ago", datetime(2024, 1, 15)) == datetime(
        2024, 1, 15
    )
    # An 11-digit count is not out of range by itself: this many seconds
    # lands well inside the supported range and must keep working.
    assert get_past_or_future(
        "10000000000 seconds later", datetime(2026, 12, 15)
    ) == datetime(2343, 11, 4, 17, 46, 40)
    # parsedatetime honors a leading "-" even when "later"/"from now"
    # follows, so these shift backwards and stay in range at the top end
    # instead of overflowing forwards.
    assert get_past_or_future("-1 day from now", datetime(9999, 12, 31)) == datetime(
        9999, 12, 30
    )
    assert get_past_or_future("-1 day later", datetime(9999, 12, 31)) == datetime(
        9999, 12, 30
    )
    assert get_past_or_future("-1 year later", datetime(9999, 1, 1)) == datetime(
        9998, 1, 1
    )
    # A leading "-" with "ago" shifts backwards once, not forwards:
    # parsedatetime resolves "-1 day ago" to the day before the source.
    assert get_past_or_future("-1 day ago", datetime(2024, 1, 15)) == datetime(
        2024, 1, 14
    )
    # Irregular whitespace and casing keep parsing as the same shift.
    assert get_past_or_future("  1  DAY   Later ", datetime(2024, 1, 1)) == datetime(
        2024, 1, 2
    )
    assert get_past_or_future("-1 day from\tnow", datetime(9999, 12, 31)) == datetime(
        9999, 12, 30
    )


def test_get_since_until_overflow_range_raises() -> None:
    """ "Last 3000 years" must error instead of returning an empty range."""
    with pytest.raises(DateArithmeticOutOfRangeError, match="out of range") as error:
        get_since_until("Last 3000 years : today")
    # Callers tell this apart from an unreadable range.
    assert not isinstance(error.value, TimeRangeParseFailError)


def test_get_since_until_open_start_time_shift_shifts_end() -> None:
    """An open start must not break a time shift; the end bound still shifts."""
    assert get_since_until(" : 5000-01-01", time_shift="3000 years") == (
        None,
        datetime(2000, 1, 1),
    )


def test_datetime_eval_overflow_raises_value_error() -> None:
    """
    DATEADD past the supported range and LASTDAY at datetime.max must
    surface as ValueError, like every other unparseable expression, instead
    of silently returning the input or leaking OverflowError.
    """
    with pytest.raises(ValueError, match="out of range"):
        datetime_eval("DATEADD(DATETIME('2024-01-01'), -99999, year)")
    with pytest.raises(ValueError, match="out of range"):
        datetime_eval("DATEADD(DATETIME('2024-01-01'), -10000000000, year)")
    with pytest.raises(ValueError, match="out of range"):
        datetime_eval("LASTDAY(DATETIME('9999-12-31'), week)")


@freezegun.freeze_time("2026-07-02T00:30:00")
def test_reference_now_replaces_the_server_clock() -> None:
    """Relative expressions resolve against the reference time while it is set."""
    with reference_now(datetime(2026, 7, 1, 19, 30)):
        assert get_since_until("Current day") == (
            datetime(2026, 7, 1),
            datetime(2026, 7, 2),
        )
        assert get_since_until("Last hour") == (
            datetime(2026, 7, 1, 18, 30),
            datetime(2026, 7, 1, 19, 30),
        )
        assert parse_human_datetime("now") == datetime(2026, 7, 1, 19, 30)

    assert get_since_until("Current day") == (
        datetime(2026, 7, 2),
        datetime(2026, 7, 3),
    )


@freezegun.freeze_time("2026-07-02T00:30:00")
def test_reference_now_none_restores_the_server_clock() -> None:
    """An inner ``reference_now(None)`` reads the server clock, then gives back."""
    with reference_now(datetime(2026, 7, 1, 19, 30)):
        with reference_now(None):
            assert parse_human_datetime("now") == datetime(2026, 7, 2, 0, 30)
        assert parse_human_datetime("now") == datetime(2026, 7, 1, 19, 30)


def test_datetime_eval_overflow_names_the_expression() -> None:
    """The error says which expression could not be evaluated."""
    expression: str = "LASTDAY(DATETIME('9999-12-31'), week)"
    with pytest.raises(DateArithmeticOutOfRangeError) as error:
        datetime_eval(expression)
    assert str(error.value) == f"Date arithmetic out of range: {expression}"


def test_aware_offset_range_with_hour_shift_keeps_utc() -> None:
    """
    An explicit UTC offset plus a sub-day shift stays aware, matching the
    elapsed hour rather than mixing naive and aware datetimes.
    """
    chicago = ZoneInfo("America/Chicago")
    with reference_now(datetime(2026, 7, 1, 12, 0, tzinfo=chicago)):
        assert get_since_until(
            time_range="2026-07-01T12:00:00+00:00 : 2026-07-01T13:00:00+00:00",
            time_shift="1 hour ago",
        ) == (
            datetime(2026, 7, 1, 11, 0, tzinfo=timezone.utc),
            datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc),
        )


def test_naive_source_hour_shift_stays_naive_on_dataset_clock() -> None:
    """A naive bound shifted by an hour stays naive on the dataset clock."""
    chicago = ZoneInfo("America/Chicago")
    with reference_now(datetime(2026, 7, 1, 12, 0, tzinfo=chicago)):
        shifted = get_past_or_future("1 hour ago", datetime(2026, 7, 1, 12, 0))
    assert shifted == datetime(2026, 7, 1, 11, 0)
    assert shifted.tzinfo is None


CHICAGO = ZoneInfo("America/Chicago")
# 01:30 CST, the second 01:30 of the day the clocks go back.
SECOND_0130 = datetime(2026, 11, 1, 1, 30, tzinfo=CHICAGO, fold=1)


def utc_bounds(
    time_range: str, now: datetime = SECOND_0130, **kwargs: Any
) -> tuple[datetime, ...]:
    """The bounds on a Chicago dataset, as the instants a query compares with."""
    with reference_now(now):
        bounds = get_since_until(time_range, **kwargs)
    return tuple(
        bound.replace(tzinfo=CHICAGO).astimezone(timezone.utc)
        for bound in bounds
        if bound is not None
    )


@pytest.mark.parametrize(
    ("time_range", "minutes"),
    [
        ("DATEADD(DATETIME('now'), -45, minute) : now", 45),
        ("DATEADD(DATETIME('now'), -60, minute) : now", 60),
        ("DATEADD(DATETIME('now'), -90, minute) : now", 90),
        ("Last hour", 60),
        ("Last 2 hours", 120),
        ("2 hours ago : now", 120),
        ("45 minutes ago : now", 45),
    ],
)
def test_a_sub_day_range_is_elapsed_time_in_the_repeated_hour(
    time_range: str, minutes: int
) -> None:
    """
    01:45 comes before the second 01:30, so the 45 minute range isn't reversed,
    and the 60 minute one, 01:30 to 01:30 on the clock, isn't empty.
    """
    now = datetime(2026, 11, 1, 7, 30, tzinfo=timezone.utc)
    assert utc_bounds(time_range) == (now - timedelta(minutes=minutes), now)


def test_a_range_reversed_in_the_repeated_hour_is_rejected() -> None:
    """The second 01:30 to 01:45 on the first pass runs backwards."""
    with (
        reference_now(SECOND_0130),
        pytest.raises(ValueError, match="From date cannot be larger than to date"),
    ):
        get_since_until("now : DATEADD(DATETIME('now'), -45, minute)")


def test_a_sub_day_time_shift_lands_on_the_right_pass() -> None:
    """Two hours before 03:00 CST is the second 01:00, not the first."""
    assert utc_bounds("2026-11-01T03:00 : 2026-11-01T04:00", time_shift="2 hours") == (
        datetime(2026, 11, 1, 7, tzinfo=timezone.utc),
        datetime(2026, 11, 1, 8, tzinfo=timezone.utc),
    )


def test_a_day_starts_on_the_first_pass_of_a_repeated_midnight() -> None:
    """Havana's clocks go back from 01:00 to 00:00, so its midnight repeats."""
    havana = ZoneInfo("America/Havana")
    with reference_now(datetime(2026, 11, 1, 0, 30, tzinfo=havana, fold=1)):
        for time_range in ("Current day", "today : DATETIME('tomorrow')"):
            since, _until = get_since_until(time_range)
            assert since is not None
            assert (since, since.fold) == (datetime(2026, 11, 1), 0)


def test_now_is_in_whole_seconds() -> None:
    with reference_now(datetime(2026, 7, 1, 12, 0, 0, 999)):
        assert parse_human_datetime("now") == datetime(2026, 7, 1, 12)


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
@pytest.mark.parametrize(
    ("time_range", "expected"),
    [
        # An hour range is compared with the hour before it...
        (
            "DATEADD(DATETIME('now'), -60, minute) : now",
            (
                datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc),
                datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc),
            ),
        ),
        # ...and the 25 hour day with the calendar day before it.
        (
            "2026-11-01 : 2026-11-02",
            (
                datetime(2026, 10, 31, 5, tzinfo=timezone.utc),
                datetime(2026, 11, 1, 5, tzinfo=timezone.utc),
            ),
        ),
    ],
)
def test_the_inherited_period_across_a_dst_change(
    time_range: str, expected: tuple[datetime, datetime]
) -> None:
    assert (
        utc_bounds(
            time_range,
            instant_time_comparison_range=InstantTimeComparison.INHERITED,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("phrase", "since", "until", "in_zone", "on_the_clock"),
    [
        # From 01:30 to the second 01:30, an hour later.
        (
            "1 day ago",
            datetime(2026, 11, 1, 1, 30),
            datetime(2026, 11, 1, 1, 30, fold=1),
            (datetime(2026, 10, 31, 0, 30), datetime(2026, 10, 31, 1, 30)),
            (datetime(2026, 10, 31, 1, 30), datetime(2026, 10, 31, 1, 30)),
        ),
        # 02:30 doesn't exist a week before, where the clocks skip to 03:00.
        (
            "1 week ago",
            datetime(2026, 3, 15, 2, 30),
            datetime(2026, 3, 15, 3, 30),
            (datetime(2026, 3, 8, 1, 30), datetime(2026, 3, 8, 3, 30)),
            (datetime(2026, 3, 8, 2, 30), datetime(2026, 3, 8, 3, 30)),
        ),
        # A calendar day is compared with a calendar day, whatever their lengths.
        (
            "1 week ago",
            datetime(2026, 11, 1),
            datetime(2026, 11, 2),
            (datetime(2026, 10, 25), datetime(2026, 10, 26)),
            (datetime(2026, 10, 25), datetime(2026, 10, 26)),
        ),
        (
            "1 week ago",
            None,
            datetime(2026, 11, 8, 1, 30),
            (None, datetime(2026, 11, 1, 1, 30)),
            (None, datetime(2026, 11, 1, 1, 30)),
        ),
        # The first hour of the calendar has no time in UTC before it.
        (
            "2025 years ago",
            datetime(2026, 1, 1),
            datetime(2026, 1, 1, 1),
            (datetime(1, 1, 1), datetime(1, 1, 1, 1)),
            (datetime(1, 1, 1), datetime(1, 1, 1, 1)),
        ),
    ],
)
def test_a_range_under_a_day_keeps_its_length_in_a_zone(
    phrase: str,
    since: datetime | None,
    until: datetime,
    in_zone: tuple[datetime | None, datetime],
    on_the_clock: tuple[datetime | None, datetime],
) -> None:
    zone = ZoneInfo("Asia/Kolkata" if in_zone[1].year == 1 else "America/Chicago")
    with elapsed_shifts_in(zone):
        assert shift_bounds(phrase, since, until) == in_zone
    assert shift_bounds(phrase, since, until) == on_the_clock


def test_a_shifted_range_keeps_its_microseconds() -> None:
    assert utc_bounds(
        "2026-11-01T01:00:00.25 : 2026-11-01T02:00:00.75", time_shift="1 day"
    ) == (
        datetime(2026, 10, 31, 5, 0, 0, 250000, tzinfo=timezone.utc),
        datetime(2026, 10, 31, 7, 0, 0, 750000, tzinfo=timezone.utc),
    )
