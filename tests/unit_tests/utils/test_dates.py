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
"""Wall times in a zone whose clocks change."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from superset.utils.dates import (
    elapsed_between,
    format_time_bound,
    instant_key,
    is_repeated_wall_time,
    local_wall_time,
    repeated_bound_offsets,
    shift_elapsed,
)

CHICAGO = ZoneInfo("America/Chicago")
FIRST = datetime(2026, 11, 1, 1, 30)
SECOND = FIRST.replace(fold=1)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)  # type: ignore[misc,arg-type]


@pytest.mark.parametrize(
    ("instant", "wall", "fold"),
    [
        (utc(2026, 11, 1, 6, 30), FIRST, 0),
        (utc(2026, 11, 1, 7, 30), FIRST, 1),
        (utc(2026, 11, 1, 8, 30), datetime(2026, 11, 1, 2, 30), 0),
        (utc(2026, 3, 8, 8, 0), datetime(2026, 3, 8, 3), 0),
    ],
)
def test_local_wall_time_marks_the_second_pass(
    instant: datetime, wall: datetime, fold: int
) -> None:
    local = local_wall_time(instant, CHICAGO)
    assert (local, local.fold, local.tzinfo) == (wall, fold, None)


@pytest.mark.parametrize(
    ("since", "until", "elapsed"),
    [
        (FIRST, SECOND, timedelta(hours=1)),
        (FIRST.replace(minute=45), SECOND, timedelta(minutes=45)),
        (SECOND, FIRST, timedelta(hours=-1)),
        (datetime(2026, 11, 1), datetime(2026, 11, 2), timedelta(hours=25)),
        (datetime(2026, 3, 8), datetime(2026, 3, 9), timedelta(hours=23)),
        (utc(2026, 11, 1, 6, 30), SECOND, timedelta(hours=1)),
        # Converting either of these to UTC would overflow.
        (datetime.min, datetime.min + timedelta(hours=1), timedelta(hours=1)),
        (datetime.max - timedelta(hours=1), datetime.max, timedelta(hours=1)),
    ],
)
def test_elapsed_between(since: datetime, until: datetime, elapsed: timedelta) -> None:
    assert elapsed_between(since, until, CHICAGO) == elapsed


def test_instant_key_without_a_zone_is_the_wall_clock() -> None:
    assert instant_key(FIRST, None) == instant_key(SECOND, None)
    assert instant_key(FIRST, CHICAGO) < instant_key(SECOND, CHICAGO)


def test_shift_elapsed_keeps_naive_and_aware_values_as_they_are() -> None:
    hour = timedelta(hours=1)
    back = shift_elapsed(SECOND, -hour, CHICAGO)
    assert (back, back.fold) == (FIRST, 0)
    ahead = shift_elapsed(FIRST, hour, CHICAGO)
    assert (ahead, ahead.fold) == (FIRST, 1)
    # Over the hour the clocks skip.
    assert shift_elapsed(datetime(2026, 3, 8, 1, 30), hour, CHICAGO) == datetime(
        2026, 3, 8, 3, 30
    )
    aware = shift_elapsed(utc(2026, 7, 1, 12), -hour, CHICAGO)
    assert (aware, aware.utcoffset()) == (utc(2026, 7, 1, 11), timedelta(0))


@pytest.mark.parametrize(
    ("value", "repeated"),
    [
        (FIRST, True),
        (SECOND, True),
        (datetime(2026, 11, 1, 2), False),
        # The skipped hour has two offsets as well, but happens never, not twice.
        (datetime(2026, 3, 8, 2, 30), False),
        (utc(2026, 11, 1, 1, 30), False),
    ],
)
def test_is_repeated_wall_time(value: datetime, repeated: bool) -> None:
    assert is_repeated_wall_time(value, CHICAGO) is repeated


@pytest.mark.parametrize(
    ("value", "zone", "text"),
    [
        (SECOND, CHICAGO, "2026-11-01 01:30:00-06:00"),
        # Text without an offset is read as the first pass.
        (FIRST, CHICAGO, "2026-11-01 01:30:00"),
        (datetime(2026, 7, 1, fold=1), CHICAGO, "2026-07-01 00:00:00"),
        (SECOND, None, "2026-11-01 01:30:00"),
    ],
)
def test_format_time_bound_only_adds_an_offset_text_needs(
    value: datetime, zone: ZoneInfo | None, text: str
) -> None:
    assert format_time_bound(value, zone) == text


def test_repeated_bound_offsets_names_only_ambiguous_bounds() -> None:
    assert repeated_bound_offsets(FIRST, SECOND, CHICAGO) == {
        "since_offset": "-05:00",
        "until_offset": "-06:00",
    }
    assert repeated_bound_offsets(datetime(2026, 11, 1), SECOND, CHICAGO) == {
        "until_offset": "-06:00"
    }
    assert repeated_bound_offsets(None, datetime(2026, 7, 1), CHICAGO) == {}
    assert repeated_bound_offsets(FIRST, SECOND, None) == {}
