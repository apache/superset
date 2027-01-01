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
from __future__ import annotations

import calendar
import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from time import struct_time
from zoneinfo import ZoneInfo

import parsedatetime
from dateutil.parser import parse
from dateutil.relativedelta import relativedelta
from flask_babel import lazy_gettext as _
from holidays import country_holidays
from pyparsing import (
    CaselessKeyword,
    Forward,
    Group,
    Optional as ppOptional,
    ParseException,
    ParserElement,
    ParseResults,
    pyparsing_common,
    quoted_string,
    Suppress,
)

from superset.commands.chart.exceptions import (
    TimeDeltaAmbiguousError,
    TimeRangeAmbiguousError,
    TimeRangeParseFailError,
)
from superset.constants import InstantTimeComparison, LRU_CACHE_MAX_SIZE, NO_TIME_RANGE
from superset.utils.dates import normalize_time_bound

ParserElement.enable_packrat()

# parsedatetime emits a noisy DEBUG record ("eval now with context - False, False")
# on every relative-date evaluation. Superset has no actionable use for that
# internal trace, and it floods production logs whenever the root logger is at
# DEBUG. Suppress the library's own logger to WARNING; real failures still
# surface, just not the per-call chatter.
logging.getLogger("parsedatetime").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


class DateArithmeticOutOfRangeError(ValueError):
    """Date arithmetic left the range the datetime type can represent."""


# The naive wall-clock time that "today" and "now" resolve against. Unset means
# the server clock; a dataset with its own timezone sets it so a relative range
# covers that zone's current day rather than the server's.
_reference_now: ContextVar[datetime | None] = ContextVar("reference_now", default=None)


@contextmanager
def reference_now(now: datetime | None) -> Iterator[None]:
    """
    Resolve relative expressions against ``now`` instead of the server clock.

    ``now=None`` restores the server clock for the block, even inside an outer
    ``reference_now``, so a caller that does not pass the dataset's ``now`` gets
    the server clock rather than whatever an outer caller set.
    """
    token = _reference_now.set(now)
    try:
        yield
    finally:
        _reference_now.reset(token)


# Source times used by ``is_constant_human_timedelta`` to tell a delta from an
# anchor. The first two share a date and differ only in the hour, detecting
# sensitivity to time of day. The third changes the date and weekday, detecting
# weekday and month-name anchors. All are mid-month and mid-year, away from any
# boundary a relative shift could clamp against. Neither hour is parsedatetime's
# 09:00 default, so an anchor cannot coincide with a probe and masquerade as a
# zero shift.
_SHIFT_PROBE_TIMES: tuple[datetime, ...] = (
    datetime(2024, 6, 15, 3, 0, 0),
    datetime(2024, 6, 15, 21, 0, 0),
    datetime(2024, 6, 18, 3, 0, 0),
)


# The zone "now" is evaluated in. A context variable, because the parse actions
# that need it are built once and cached by ``datetime_parser``. It wins over
# ``_reference_now``, which has no zone to tell a repeated hour apart or to measure
# elapsed time in. ``None`` leaves the clock to ``_reference_now``.
_ANCHOR_ZONE: ContextVar[ZoneInfo | None] = ContextVar("anchor_zone", default=None)

# Units that are a fixed span of elapsed time. Every other unit is calendar
# relative. Across a DST change a local day is 23 or 25 hours long while
# "24 hours" stays 24, so the two must not share an arithmetic.
_FIXED_DURATION_UNITS = frozenset({"hour", "minute", "second"})


@contextmanager
def _anchor_context(zone: ZoneInfo | None) -> Iterator[None]:
    """Evaluate ``now`` in ``zone`` for the duration of the block."""
    token = _ANCHOR_ZONE.set(zone)
    try:
        yield
    finally:
        _ANCHOR_ZONE.reset(token)


def _now(zone: ZoneInfo | None = None) -> datetime:
    """
    Naive wall-clock ``now``: the wall clock in ``zone``, or without one the
    ``reference_now`` of the block, or the server clock. ``fold`` is preserved so
    the second pass through a repeated hour is not mistaken for the first.
    """
    if zone is None:
        return _reference_now.get() or datetime.now()
    return datetime.now(zone).replace(tzinfo=None)


def resolve_wall_time(dttm: datetime, zone: ZoneInfo) -> datetime:
    """
    The timezone-aware instant a naive wall time denotes in ``zone``.

    A repeated time is its first occurrence, unless ``fold`` is already set. A
    missing time moves forward past the gap.
    """
    aware = dttm.replace(tzinfo=zone)
    try:
        # Round trip through UTC: a missing wall time comes back shifted.
        return aware.astimezone(timezone.utc).astimezone(zone)
    except OverflowError:
        # The first or last day of the calendar can have no time in UTC.
        return aware


def to_instant(bound: datetime, zone: ZoneInfo) -> datetime:
    """
    ``bound`` with a UTC offset, to compare or subtract. A naive one is a wall time
    in ``zone``, and is returned in UTC, unless it is out of range there.
    """
    if bound.utcoffset() is not None:
        return bound
    aware = resolve_wall_time(bound, zone)
    try:
        return aware.astimezone(timezone.utc)
    except OverflowError:
        # Subtracting two datetimes in one zone ignores its offset changes, so the
        # offset is fixed.
        return aware.replace(tzinfo=timezone(aware.utcoffset() or timedelta(0)))


def name_instants(
    bounds: tuple[datetime | None, datetime | None], zone: ZoneInfo
) -> tuple[datetime | None, datetime | None]:
    """
    Snap each naive bound onto a real instant (a missing local midnight, say).

    When one is in the second pass of a repeated hour, both get their UTC offset:
    neither ``==`` nor text can tell the two passes apart without it. A bound that
    has an offset already names an instant, so it is left as it is.
    """
    aware = [
        bound
        if not bound or bound.utcoffset() is not None
        else resolve_wall_time(bound, zone)
        for bound in bounds
    ]
    repeated = any(bound is not None and bound.fold for bound in aware)

    def named(given: datetime | None, bound: datetime | None) -> datetime | None:
        if given is None or bound is None or given.utcoffset() is not None:
            return given
        offset = timezone(bound.utcoffset() or timedelta(0))
        return bound.replace(tzinfo=offset if repeated else None, fold=0)

    return named(bounds[0], aware[0]), named(bounds[1], aware[1])


def move_elapsed(dttm: datetime, delta: timedelta, zone: ZoneInfo) -> datetime:
    """``dttm`` moved by elapsed time. A naive one is a wall time in ``zone``."""
    if dttm.utcoffset() is not None:
        # Through UTC: ``EDT`` can parse as the server's zone, whose clocks change.
        return (dttm.astimezone(timezone.utc) + delta).astimezone(dttm.tzinfo)
    moved = to_instant(dttm, zone) + delta
    return moved.astimezone(zone).replace(tzinfo=None)


def _add_elapsed(dttm: datetime, delta: int, unit: str, zone: ZoneInfo) -> datetime:
    """
    ``dttm`` plus ``delta`` hours/minutes/seconds of ELAPSED time, as a naive
    wall time in ``zone``. Across a DST change the wall clock moves by more or
    less than ``delta``; that is the point.
    """
    return move_elapsed(dttm, timedelta(**{f"{unit}s": delta}), zone)


_UNIT_WORDS = parsedatetime.Constants().units
_FIXED_WORDS = {
    w for unit in ("hours", "minutes", "seconds") for w in _UNIT_WORDS[unit]
}
_CALENDAR_WORDS = {w for words in _UNIT_WORDS.values() for w in words} - _FIXED_WORDS


def _without_calendar_units(phrase: str) -> str:
    """``phrase`` with only its hours, minutes and seconds: "0 day 24 hours ago"."""
    tokens = re.findall(r"[\d.]+|[a-z]+|[^a-z\d.]+", phrase.lower())
    for index, token in enumerate(tokens):
        if token in _CALENDAR_WORDS and index:
            # A space or a hyphen can stand between the amount and the unit.
            amount = index - 1 if tokens[index - 1][-1].isalnum() else index - 2
            tokens[max(amount, 0)] = "0"
    return "".join(tokens)


def _move_by_phrase(
    source: datetime,
    phrase: str,
    parse_delta: Callable[[str, datetime], timedelta],
    zone: ZoneInfo,
) -> datetime:
    """
    ``source`` moved by a phrase such as "an hour ago", which ``parse_delta`` turns
    into a wall clock difference. Hours, minutes and seconds are elapsed time in
    ``zone``; days and longer move the wall clock, and do so first.
    """
    phrase = _rewrite_quarters_as_months(phrase)
    delta, day = parse_delta(phrase, source), timedelta(days=1)
    words = set(re.findall("[a-z]+", phrase.lower()))
    # "2 hours before noon" names a time of day, so its difference depends on the
    # time it starts from.
    other_time = datetime(2001, 1, 1, (source.hour + 5) % 24, source.minute)
    if not words & _FIXED_WORDS or (delta - parse_delta(phrase, other_time)) % day:
        return source + delta
    if words & _CALENDAR_WORDS:
        elapsed = parse_delta(_without_calendar_units(phrase), source)
        calendar = day * int((delta - elapsed) / day)
        source, delta = source + calendar, delta - calendar
    return move_elapsed(source, delta, zone)


# Mapping of ordinal words to their numeric values for date expressions
ORDINAL_MAP: dict[str, int] = {
    "first": 1,
    "1st": 1,
}

# The two phrase shapes below are scanned by hand in a single pass rather
# than with a regex. Both allow unbounded digit and whitespace runs in
# user-provided strings (leading zeros must not smuggle an out-of-range
# shift past the range check, and a long count of a small unit such as
# seconds can still land inside the range), which is exactly the shape
# that backtracking matchers -- and CodeQL's polynomial-regex query --
# flag on uncontrolled data. The scanners never re-scan a run, so their
# cost stays linear in the length of the phrase.
_NUMERIC_SHIFT_UNITS: tuple[str, ...] = (
    "second",
    "minute",
    "hour",
    "day",
    "week",
    "month",
    "quarter",
    "year",
)

_MONTHS_PER_UNIT: dict[str, int] = {"month": 1, "quarter": 3, "year": 12}


def _is_whitespace(char: str) -> bool:
    # str.isspace() also accepts the \x1c-\x1f separators, which the
    # whitespace class of the regexes this replaced did not.
    return char.isspace() and char not in "\x1c\x1d\x1e\x1f"


def _skip_whitespace(text: str, index: int) -> int:
    while index < len(text) and _is_whitespace(text[index]):
        index += 1
    return index


def _scan_digits(text: str, index: int) -> int:
    while index < len(text) and "0" <= text[index] <= "9":
        index += 1
    return index


def _match_word(text: str, index: int, word: str) -> int | None:
    """End index if ``word`` occurs at ``index`` (case-insensitively)."""
    end = index + len(word)
    if text[index:end].lower() == word:
        return end
    return None


def _rewrite_quarters_as_months(human_readable: str | None) -> str:
    """Rewrite "N quarter(s)" phrases to the equivalent number of months.

    parsedatetime does not understand "N quarters" (it leaves the source
    time unchanged), so such phrases are rewritten before parsing. A
    count with more than ten significant digits is left untouched: the
    numeric-shift range check in ``get_past_or_future`` rejects it
    without converting a huge int, and keeping the conversion small
    also keeps this scan linear.
    """
    text = human_readable or ""
    pieces: list[str] = []
    copied_until = 0
    index = 0
    while index < len(text):
        if not "0" <= text[index] <= "9":
            index += 1
            continue
        digits_end = _scan_digits(text, index)
        word_start = _skip_whitespace(text, digits_end)
        word_end = (
            _match_word(text, word_start, "quarter")
            if word_start > digits_end
            else None
        )
        if word_end is not None:
            if word_end < len(text) and text[word_end].lower() == "s":
                word_end += 1
            # The word must end there: "quartersx" and "quarter_" are
            # not quarter phrases.
            if word_end < len(text) and (
                text[word_end] == "_" or text[word_end].isalnum()
            ):
                word_end = None
        if word_end is None:
            index = digits_end
            continue
        digits = text[index:digits_end].lstrip("0")
        replacement = (
            text[index:word_end]
            if len(digits) > 10
            else f"{int(digits or '0') * 3} months"
        )
        pieces.append(text[copied_until:index])
        pieces.append(replacement)
        copied_until = word_end
        index = word_end
    pieces.append(text[copied_until:])
    return "".join(pieces)


def _parse_shift_unit(text: str, index: int) -> tuple[str, int] | None:
    """Unit word at ``index`` (with any plural "s" consumed), if any."""
    for candidate in _NUMERIC_SHIFT_UNITS:
        if (end := _match_word(text, index, candidate)) is not None:
            if end < len(text) and text[end].lower() == "s":
                end += 1
            return candidate, end
    return None


def _parse_shift_direction(text: str, index: int) -> tuple[str, int] | None:
    """Direction word ("ago", "later" or "from now") at ``index``, if any."""
    for candidate in ("ago", "later"):
        if (end := _match_word(text, index, candidate)) is not None:
            return candidate, end
    from_end = _match_word(text, index, "from")
    if from_end is None:
        return None
    now_start = _skip_whitespace(text, from_end)
    if now_start == from_end:
        return None
    now_end = _match_word(text, now_start, "now")
    if now_end is None:
        return None
    return "from now", now_end


def _parse_numeric_shift(
    text: str,
) -> tuple[str, str, str, str | None] | None:
    """Parse a plain numeric shift such as "3000 years ago" or "-1 days".

    Returns ``(sign, digits, unit, direction)`` with the unit and
    direction lowercased, or ``None`` when the whole phrase is not a
    numeric shift. When parsedatetime cannot apply one of these it
    echoes the source time back (with a zero parse flag, unless a word
    like "now" was recognized); for a phrase this well-formed that only
    happens when the result falls outside datetime's supported range
    (before year 1 or after year 9999), so the shift must fail instead
    of silently becoming a no-op.
    """
    index = _skip_whitespace(text, 0)
    sign = ""
    if index < len(text) and text[index] in "+-":
        sign = text[index]
        index += 1
    digits_start = index
    index = _scan_digits(text, index)
    if index == digits_start:
        return None
    digits = text[digits_start:index]
    unit_start = _skip_whitespace(text, index)
    if unit_start == index:
        return None
    parsed_unit = _parse_shift_unit(text, unit_start)
    if parsed_unit is None:
        return None
    unit, index = parsed_unit
    direction_start = _skip_whitespace(text, index)
    if direction_start == len(text):
        return sign, digits, unit, None
    if direction_start == index:
        return None
    parsed_direction = _parse_shift_direction(text, direction_start)
    if parsed_direction is None:
        return None
    direction, index = parsed_direction
    if _skip_whitespace(text, index) != len(text):
        return None
    return sign, digits, unit, direction


def _numeric_shift_out_of_range(
    shift: tuple[str, str, str, str | None], source_time: datetime
) -> bool:
    """Whether a numeric shift lands outside datetime's supported range.

    The shift is range-checked directly instead of trusting
    parsedatetime's parse flag: "10000 years from now" echoes the source
    time back with a non-zero flag because "now" was recognized.
    """
    sign, digits, unit, direction = shift
    digits = digits.lstrip("0")
    if not digits:
        return False
    if len(digits) > 12:
        # Even in seconds, a count this large spans more than the whole
        # supported range; checking the length first also keeps int()
        # away from arbitrarily long user-provided digit runs.
        return True
    value = int(digits)
    # parsedatetime honors a leading "-" even when "later"/"from now"
    # follows ("-1 day from now" shifts backwards), and "ago" always
    # shifts backwards regardless of the sign, so either one negates.
    if sign == "-" or direction == "ago":
        value = -value
    if unit in _MONTHS_PER_UNIT:
        total_months = (
            source_time.year * 12
            + (source_time.month - 1)
            + value * _MONTHS_PER_UNIT[unit]
        )
        return not 12 <= total_months <= 9999 * 12 + 11
    try:
        source_time + timedelta(**{f"{unit}s": value})
    except OverflowError:
        return True
    return False


def parse_human_datetime(human_readable: str, zone: ZoneInfo | None = None) -> datetime:
    """
    Returns ``datetime.datetime`` from human readable strings

    ``zone`` is the already-resolved zone to evaluate "now"/"today" in; ``None``
    uses the zone set by an enclosing :func:`get_since_until`, else the server
    clock (unchanged behaviour). The result is always a naive wall time.
    """
    zone = zone or _ANCHOR_ZONE.get()
    x_periods = r"^\s*([0-9]+)\s+(second|minute|hour|day|week|month|quarter|year)s?\s*$"
    if re.search(x_periods, human_readable, re.IGNORECASE):
        raise TimeRangeAmbiguousError(human_readable)
    if (shift := _parse_numeric_shift(human_readable)) and (
        _numeric_shift_out_of_range(shift, _now(zone))
    ):
        # Neither parser can represent the result, and parsedatetime
        # would echo the current time back for phrases like
        # "10000 years from now", silently querying the wrong window.
        raise DateArithmeticOutOfRangeError(
            _(
                "Date arithmetic out of range: %(phrase)s",
                phrase=human_readable,
            )
        )
    # Neither dateutil nor parsedatetime understands "N quarter(s)":
    # "1 quarter ago" fails to parse and "1 quarter from now" silently
    # resolves to now. Rewrite to months, as get_past_or_future does,
    # so quarter phrases behave like every other unit here.
    rewritten = _rewrite_quarters_as_months(human_readable)
    try:
        default = datetime(year=_now(zone).year, month=1, day=1)
        dttm = parse(rewritten, default=default)
    except (ValueError, OverflowError) as ex:
        if zone is not None and human_readable.strip().lower() == "now":
            # Keeps ``fold``, which the struct_time round trip below would drop.
            return _now(zone).replace(microsecond=0)
        cal = parsedatetime.Calendar()
        parsed_dttm, parsed_flags = cal.parseDT(
            rewritten,
            sourceTime=_reference_now.get() if zone is None else _now(zone),
        )
        # 0 == not parsed at all
        if parsed_flags == 0:
            logger.debug(ex)
            raise TimeRangeParseFailError(human_readable) from ex
        # when time is not extracted, we 'reset to midnight'
        if parsed_flags & 2 == 0:
            parsed_dttm = parsed_dttm.replace(hour=0, minute=0, second=0)
        elif zone is not None:
            return _move_by_phrase(
                _now(zone).replace(microsecond=0),
                rewritten,
                lambda phrase, source: (
                    cal.parseDT(phrase, sourceTime=source)[0] - source
                ),
                zone,
            )
        dttm = dttm_from_timetuple(parsed_dttm.utctimetuple())
    return dttm


def normalize_time_delta(human_readable: str) -> dict[str, int]:
    # The ago/later suffix is required: a bare "1 year" is ambiguous
    # (the comparison fetch reads it as a past range), so it must fail
    # here rather than silently mean a forward shift. Callers that
    # know the direction accept the bare form themselves.
    x_unit = r"^\s*([0-9]+)\s+(second|minute|hour|day|week|month|quarter|year)s?\s+(ago|later)\s*$"  # noqa: E501
    matched = re.match(x_unit, human_readable, re.IGNORECASE)
    if not matched:
        raise TimeDeltaAmbiguousError(human_readable)

    key = matched[2].lower() + "s"
    value = int(matched[1])
    value = -value if (matched[3] or "").lower() == "ago" else value
    if key == "quarters":
        # pd.DateOffset does not accept a `quarters` argument
        key, value = "months", value * 3
    return {key: value}


def dttm_from_timetuple(date_: struct_time) -> datetime:
    return datetime(
        date_.tm_year,
        date_.tm_mon,
        date_.tm_mday,
        date_.tm_hour,
        date_.tm_min,
        date_.tm_sec,
    )


def get_past_or_future(
    human_readable: str | None,
    source_time: datetime | None = None,
    zone: ZoneInfo | None = None,
) -> datetime:
    zone = zone or _ANCHOR_ZONE.get()
    cal = parsedatetime.Calendar()
    source_dttm = dttm_from_timetuple(
        source_time.timetuple() if source_time else _now(zone).timetuple()
    )
    human_readable = _rewrite_quarters_as_months(human_readable)
    out_of_range = DateArithmeticOutOfRangeError(
        _(
            "Date arithmetic out of range: %(phrase)s",
            phrase=human_readable,
        )
    )
    if (shift := _parse_numeric_shift(human_readable)) and (
        _numeric_shift_out_of_range(shift, source_dttm)
    ):
        # The echoed source time would silently present unshifted data.
        raise out_of_range
    try:
        parsed, parsed_flag = cal.parse(human_readable, source_dttm)
    except OverflowError as ex:
        raise out_of_range from ex
    if parsed_flag == 0 and shift:
        # A well-formed numeric shift that parsedatetime could not apply
        # for any other reason must not silently become a no-op either.
        raise out_of_range
    return dttm_from_timetuple(parsed).replace(
        tzinfo=source_time.tzinfo if source_time else None
    )


def is_parseable_human_timedelta(human_readable: str | None) -> bool:
    """
    Returns whether parsedatetime understands the phrase.

    parsedatetime echoes the source time back for phrases it cannot parse,
    so a zero ``parse_human_timedelta`` result cannot distinguish an
    uninterpretable phrase from one that legitimately parses to no shift
    (e.g. "0 days ago"). The parse flag makes that distinction: it is 0
    only when nothing in the phrase was understood.
    """
    cal = parsedatetime.Calendar()
    return cal.parse(_rewrite_quarters_as_months(human_readable))[1] != 0


def is_constant_human_timedelta(human_readable: str | None) -> bool:
    """
    Returns whether the phrase shifts every source time by the same amount.

    ``is_parseable_human_timedelta`` accepts anchors such as "yesterday" and
    "last month" alongside true deltas such as "1 year ago", but the two
    behave differently when applied per row: an anchor resolves to a single
    timestamp (parsedatetime defaults to 09:00) no matter where the source
    time sits within the day, so it shifts each row by a different amount.

    Probing source times across hours and dates separates the two. A delta
    shifts every probe equally; an anchor depends on at least the source hour,
    weekday, or month and therefore yields differing shifts. The probes avoid
    calendar boundaries so leap years and month lengths cannot skew the
    comparison.
    """
    if not is_parseable_human_timedelta(human_readable):
        return False
    deltas = {
        get_past_or_future(human_readable, probe) - probe
        for probe in _SHIFT_PROBE_TIMES
    }
    return len(deltas) == 1


def parse_human_timedelta(
    human_readable: str | None,
    source_time: datetime | None = None,
    zone: ZoneInfo | None = None,
) -> timedelta:
    """
    Returns ``datetime.timedelta`` from natural language time deltas

    >>> parse_human_timedelta('1 day') == timedelta(days=1)
    True
    """
    zone = zone or _ANCHOR_ZONE.get()
    source_dttm = dttm_from_timetuple(
        source_time.timetuple() if source_time else _now(zone).timetuple()
    )
    return get_past_or_future(human_readable, source_time, zone) - source_dttm.replace(
        tzinfo=source_time.tzinfo if source_time else None
    )


def parse_past_timedelta(
    delta_str: str, source_time: datetime | None = None
) -> timedelta:
    """
    Takes a delta like '1 year' and finds the timedelta for that period in
    the past, then represents that past timedelta in positive terms.

    parse_human_timedelta('1 year') find the timedelta 1 year in the future.
    parse_past_timedelta('1 year') returns -datetime.timedelta(-365)
    or datetime.timedelta(365).
    """
    return -parse_human_timedelta(
        delta_str if delta_str.startswith("-") else f"-{delta_str}",
        source_time,
    )


def get_relative_base(unit: str, relative_start: str | None = None) -> str:
    """
    Determines the relative base (`now` or `today`) based on the granularity of the unit
    and an optional user-provided base expression. This is used as the base for all
    queries parsed from `time_range_lookup`.

    Args:
        unit (str): The time unit (e.g., "second", "minute", "hour", "day", etc.).
        relative_start (datetime | None): Optional user-provided base time.

    Returns:
        datetime: The base time (`now`, `today`, or user-provided).
    """
    if relative_start is not None:
        return relative_start

    granular_units = {"second", "minute", "hour"}
    broad_units = {"day", "week", "month", "quarter", "year"}

    if unit.lower() in granular_units:
        return "now"
    elif unit.lower() in broad_units:
        return "today"
    raise ValueError(f"Unknown unit: {unit}")


def handle_start_of(base_expression: str, unit: str) -> str:
    """
    Generates a datetime expression for the start of a given unit (e.g., start of month,
     start of year).
    This function is used to handle queries matching the first regex in
    `time_range_lookup`.

    Args:
        base_expression (str): The base datetime expression (e.g., "DATETIME('now')"),
            provided by `get_relative_base`.
        unit (str): The granularity to calculate the start for (e.g., "year",
        "month", "week"),
            extracted from the regex.

    Returns:
        str: The resulting expression for the start of the specified unit.

    Raises:
        ValueError: If the unit is not one of the valid options.

    Relation to `time_range_lookup`:
        - Handles the "start of" or "beginning of" modifiers in the first regex pattern.
        - Example: "start of this month" → `DATETRUNC(DATETIME('today'), month)`.
    """
    valid_units = {"year", "quarter", "month", "week", "day"}
    if unit in valid_units:
        return f"DATETRUNC({base_expression}, {unit})"
    raise ValueError(f"Invalid unit for 'start of': {unit}")


def handle_end_of(base_expression: str, unit: str) -> str:
    """
    Generates a datetime expression for the end of a given unit (e.g., end of month,
      end of year).
    This function is used to handle queries matching the first regex in
    `time_range_lookup`.

    Args:
        base_expression (str): The base datetime expression (e.g., "DATETIME('now')"),
            provided by `get_relative_base`.
        unit (str): The granularity to calculate the end for (e.g., "year", "month",
          "week"), extracted from the regex.

    Returns:
        str: The resulting expression for the end of the specified unit.

    Raises:
        ValueError: If the unit is not one of the valid options.

    Relation to `time_range_lookup`:
        - Handles the "end of" modifier in the first regex pattern.
        - Example: "end of last month" → `LASTDAY(DATETIME('today'), month)`.
    """
    valid_units = {"year", "quarter", "month", "week", "day"}
    if unit in valid_units:
        return f"LASTDAY({base_expression}, {unit})"
    raise ValueError(f"Invalid unit for 'end of': {unit}")


def handle_nth_of(
    ordinal: str,
    subunit: str | None,
    scope: str | None,
    unit: str,
    relative_start: str | None,
) -> str:
    """
    Handles "first" time expressions like "first of the month" or
    "first week of this year".

    This handler returns either a single date expression or a range expression
    depending on whether a subunit is provided.

    Args:
        ordinal: The ordinal word or number ("first", "1st")
        subunit: The smaller time unit ("week", "day", "month") or None
        scope: Time scope ("this", "last", "next", "prior") or None
            (defaults to "this")
        unit: The larger time unit ("month", "year", "quarter", "week")
        relative_start: Optional user-provided base time

    Returns:
        - Single date expression if subunit is None (e.g., "first of the month")
        - Range expression "since : until" if subunit is provided
          (e.g., "first week of year")

    Examples:
        >>> handle_nth_of("first", None, "this", "month", None)
        "DATETRUNC(DATETIME('today'), month)"

        >>> handle_nth_of("first", "week", "this", "year", None)
        "DATETRUNC(..., year) : DATEADD(DATETRUNC(..., year), 1, week)"
    """
    # Convert ordinal to number
    n = ORDINAL_MAP.get(ordinal.lower(), int(ordinal) if ordinal.isdecimal() else 1)

    relative_base = get_relative_base(unit, relative_start)
    effective_scope = scope.lower() if scope else "this"

    # Get the start of the larger unit with scope applied
    base_expr = handle_scope_and_unit(effective_scope, "", unit, relative_base)
    start_of_unit = f"DATETRUNC({base_expr}, {unit.lower()})"

    if subunit is None:
        # "first of the month" -> single date (first day of the unit)
        return start_of_unit
    else:
        # "first week of the year" -> range
        # Start: beginning of unit + (n-1) subunits
        if n == 1:
            range_start = start_of_unit
        else:
            range_start = f"DATEADD({start_of_unit}, {n - 1}, {subunit.lower()})"

        # End: start + 1 subunit
        range_end = f"DATEADD({range_start}, 1, {subunit.lower()})"

        return f"{range_start} : {range_end}"


def handle_modifier_and_unit(
    modifier: str, scope: str, delta: str, unit: str, relative_base: str
) -> str:
    """
    Generates a datetime expression based on a modifier, scope, delta, unit,
    and relative base.
    This function handles queries matching the first regex pattern in
    `time_range_lookup`.

    Args:
        modifier (str): Specifies the operation (e.g., "start of", "end of").
            Extracted from the regex to determine whether to calculate the start or end.
        scope (str): The time scope (e.g., "this", "last", "next", "prior"),
            extracted from the regex.
        delta (str): The numeric delta value (e.g., "1", "2"), extracted from the regex.
        unit (str): The granularity (e.g., "day", "month", "year"), extracted from
                    the regex.
        relative_base (str): The base datetime expression (e.g., "now" or "today"),
            determined by `get_relative_base`.

    Returns:
        str: The resulting datetime expression.

    Raises:
        ValueError: If the modifier is invalid.

    Relation to `time_range_lookup`:
        - Processes queries like "start of this month" or "end of prior 2 years".
        - Example: "start of this month" → `DATETRUNC(DATETIME('today'), month)`.

    Example:
        >>> handle_modifier_and_unit("start of", "this", "", "month", "today")
        "DATETRUNC(DATETIME('today'), month)"

        >>> handle_modifier_and_unit("end of", "last", "1", "year", "today")
        "LASTDAY(DATEADD(DATETIME('today'), -1, year), year)"
    """
    base_expression = handle_scope_and_unit(scope, delta, unit, relative_base)

    if modifier.lower() in ["start of", "beginning of"]:
        return handle_start_of(base_expression, unit.lower())
    elif modifier.lower() == "end of":
        return handle_end_of(base_expression, unit.lower())
    else:
        raise ValueError(f"Unknown modifier: {modifier}")


def handle_scope_and_unit(scope: str, delta: str, unit: str, relative_base: str) -> str:
    """
    Generates a datetime expression based on the scope, delta, unit, and relative base.
    This function handles queries matching the second regex pattern in
    `time_range_lookup`.

    Args:
        scope (str): The time scope (e.g., "this", "last", "next", "prior"),
            extracted from the regex.
        delta (str): The numeric delta value (e.g., "1", "2"), extracted from the regex.
        unit (str): The granularity (e.g., "second", "minute", "hour", "day"),
            extracted from the regex.
        relative_base (str): The base datetime expression (e.g., "now" or "today"),
            determined by `get_relative_base`.

    Returns:
        str: The resulting datetime expression.

    Raises:
        ValueError: If the scope is invalid.

    Relation to `time_range_lookup`:
        - Processes queries like "last 2 weeks" or "this month".
        - Example: "last 2 weeks" → `DATEADD(DATETIME('today'), -2, week)`.
    """
    _delta = int(delta) if delta else 1
    if scope.lower() == "this":
        return f"DATETIME('{relative_base}')"
    elif scope.lower() in ["last", "prior"]:
        return f"DATEADD(DATETIME('{relative_base}'), -{_delta}, {unit})"
    elif scope.lower() == "next":
        return f"DATEADD(DATETIME('{relative_base}'), {_delta}, {unit})"
    else:
        raise ValueError(f"Invalid scope: {scope}")


# Shared by _shorthand_unit_pattern below and the "this|last|next|prior <unit>"
# regex in get_since_until()'s time_range_lookup -- kept as one constant so the
# two can't drift out of sync the way this alternation once did (it was missing
# "hour" in one of the two, which is what caused this file's sub-day bug).
_RELATIVE_UNIT_PATTERN = r"(second|minute|hour|day|week|month|quarter|year)"

_shorthand_unit_pattern = re.compile(
    r"^(?:Last|Next)\s{1,5}(?:[0-9]+\s{0,5})?" + _RELATIVE_UNIT_PATTERN + r"s?$",
    re.IGNORECASE,
)


def get_default_bound_for_shorthand(time_range: str) -> str:
    """
    Determines the default anchor (`now` or `today`) for the bound not covered by
    a separator-less "Last <unit>" / "Next <unit>" `time_range` shorthand, matching
    the anchor `get_relative_base` picks for the unit that *is* covered.

    Without this, a sub-day unit (second/minute/hour) paired an unconditional
    "today" (midnight) against a "now"-anchored other bound, so "Last hour" and
    similar resolved to since > until whenever evaluated after local midnight.

    Args:
        time_range (str): The separator-less shorthand, e.g. "Last hour".

    Returns:
        str: `now` for a granular unit (second/minute/hour), `today` otherwise.
    """
    match = _shorthand_unit_pattern.match(time_range)
    return get_relative_base(match.group(1)) if match else "today"


def is_no_time_range(time_range: str | None) -> bool:
    """Recognize the canonical or request-localized unbounded time range."""
    return time_range == NO_TIME_RANGE or time_range == _(NO_TIME_RANGE)


def get_comparable_bounds(
    since: datetime, until: datetime
) -> tuple[datetime, datetime]:
    """Use legacy wall-clock ordering for mixed bounds without mutating them."""
    if (since.utcoffset() is None) != (until.utcoffset() is None):
        # No common timezone exists at the parser layer, so mixed bounds are
        # ordered by their wall-clock values.
        return since.replace(tzinfo=None), until.replace(tzinfo=None)
    return since, until


def _is_reversed(since: datetime, until: datetime) -> bool:
    """
    Whether ``since`` is after ``until``.

    With a zone in effect wall times are compared as instants, because inside a
    repeated hour the later instant can have the earlier wall time.
    """
    if (zone := _ANCHOR_ZONE.get()) is not None:
        return to_instant(since, zone) > to_instant(until, zone)
    since, until = get_comparable_bounds(since, until)
    return since > until


def _shift_to_past(bound: datetime, time_shift: str) -> datetime:
    """
    ``bound`` moved back by ``time_shift``.

    With a zone in effect hours, minutes and seconds are elapsed time, as they are
    in a relative range. Days and longer move the wall clock.
    """
    if (zone := _ANCHOR_ZONE.get()) is not None:
        return _move_by_phrase(
            bound,
            time_shift,
            lambda phrase, dttm: -parse_past_timedelta(phrase, dttm),
            zone,
        )
    return bound - parse_past_timedelta(time_shift, bound)


def _keep_length(
    given: tuple[datetime | None, datetime | None],
    moved: tuple[datetime | None, datetime | None],
) -> tuple[datetime | None, datetime | None]:
    """
    ``moved``, the bounds of ``given`` on another day, with its length if needed.

    A range shorter than a day that ends in the second pass of a repeated hour has
    no equivalent on the clock of another day: 01:40 to the second 01:10 would end
    before it starts. Such a range keeps its elapsed length. Any other range keeps
    its clock times, so that midnight to 15:00 is compared with midnight to 15:00
    even when clocks change in between.
    """
    zone, (since, until) = _ANCHOR_ZONE.get(), given
    if (
        zone is None
        or since is None
        or until is None
        or moved[0] is None
        or until.utcoffset() is not None
        or not resolve_wall_time(until, zone).fold
    ):
        return moved
    length = to_instant(until, zone) - to_instant(since, zone)
    if not timedelta(0) <= length < timedelta(days=1):
        return moved
    return moved[0], move_elapsed(moved[0], length, zone)


def shift_range(
    since: datetime | None, until: datetime | None, phrase: str, zone: ZoneInfo
) -> tuple[datetime | None, datetime | None]:
    """
    The range that a time comparison such as "24 hours ago" compares a range with.

    Hours, minutes and seconds are elapsed time in ``zone``. Days and longer move
    its clock.
    """

    def on_clock(bound: datetime | None) -> datetime | None:
        """Drop the offset that ``name_instants`` gave to a time in ``zone``."""
        if bound is None or bound.utcoffset() is None:
            return bound
        local = bound.astimezone(zone)
        same = local.utcoffset() == bound.utcoffset()
        return local.replace(tzinfo=None) if same else bound

    forward = re.search(r"\b(later|from now)\s*$", phrase, re.IGNORECASE)

    def delta(text: str, source: datetime) -> timedelta:
        if forward:
            return parse_human_timedelta(text, source)
        return -parse_past_timedelta(text, source)

    given = on_clock(since), on_clock(until)
    with _anchor_context(zone):
        start, end = (
            bound and _move_by_phrase(bound, phrase, delta, zone) for bound in given
        )
        if until is not None and is_constant_human_timedelta(phrase):
            start, end = _keep_length(given, (start, end))
    return name_instants((start, end), zone)


def previous_period_phrase(since: datetime, until: datetime, zone: ZoneInfo) -> str:
    """
    How long before a range the period of the same length starts, as a phrase.

    See ``_previous_period`` for why days between two local midnights are counted.
    """
    if since.utcoffset() is None and until.utcoffset() is None:
        if since.time() == until.time() == time.min:
            return f"{(until - since).days} days ago"
    length = to_instant(until, zone) - to_instant(since, zone)
    return f"{int(length.total_seconds())} seconds ago"


def _previous_period(since: datetime, until: datetime) -> tuple[datetime, datetime]:
    """
    The period of the same length that ends at ``since``.

    With a zone in effect the length is elapsed time, except between two local
    midnights: the day before a 23 hour day starts at midnight, not at 01:00.
    """
    zone = _ANCHOR_ZONE.get()
    whole_days = all(
        bound.utcoffset() is None and bound.time() == time.min
        for bound in (since, until)
    )
    if zone is None or whole_days:
        since_comparison, until_comparison = get_comparable_bounds(since, until)
        return since - abs(until_comparison - since_comparison), since
    length = to_instant(until, zone) - to_instant(since, zone)
    return move_elapsed(since, -length, zone), since


def get_since_until(  # pylint: disable=too-many-arguments
    time_range: str | None = None,
    since: str | None = None,
    until: str | None = None,
    time_shift: str | None = None,
    relative_start: str | None = None,
    relative_end: str | None = None,
    instant_time_comparison_range: str | None = None,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
    *,
    zone: ZoneInfo | None = None,
) -> tuple[datetime | None, datetime | None]:
    """
    Resolve a range, evaluating "now"/"today" in ``zone`` when one is given.

    ``zone`` is an already-resolved zone (see ``temporal_semantics``); this
    function never derives one. With ``zone=None`` nothing changes: the server
    clock is used and the code path is the one that existed before zone support.

    With a zone the bounds are still naive wall times, now in that zone, except in a
    repeated hour, where both have their UTC offset. Calendar
    units (day/week/month/quarter/year) move the wall clock; fixed-duration units
    (hour/minute/second) move elapsed time, so "Last 24 hours" is 24 hours even
    across a DST change while "Last 1 day" may be 23 or 25.
    """
    if zone is None:
        return _get_since_until(
            time_range,
            since,
            until,
            time_shift,
            relative_start,
            relative_end,
            instant_time_comparison_range,
            time_range_normalizer,
        )
    with _anchor_context(zone):
        bounds = _get_since_until(
            time_range,
            since,
            until,
            time_shift,
            relative_start,
            relative_end,
            instant_time_comparison_range,
            time_range_normalizer,
        )
    return name_instants(bounds, zone)


def _get_since_until(  # pylint: disable=too-many-arguments,too-many-locals,too-many-branches,too-many-statements  # noqa: C901
    time_range: str | None = None,
    since: str | None = None,
    until: str | None = None,
    time_shift: str | None = None,
    relative_start: str | None = None,
    relative_end: str | None = None,
    instant_time_comparison_range: str | None = None,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Return `since` and `until` date time tuple from string representations of
    time_range, since, until and time_shift.

    This function supports both reading the keys separately (from `since` and
    `until`), as well as the new `time_range` key. Valid formats are:

        - ISO 8601
        - X days/years/hours/day/year/weeks
        - X days/years/hours/day/year/weeks ago
        - X days/years/hours/day/year/weeks from now
        - freeform

    Additionally, for `time_range` (these specify both `since` and `until`):

        - Last day
        - Last week
        - Last month
        - Last quarter
        - Last year
        - No filter
        - Last X seconds/minutes/hours/days/weeks/months/years
        - Next X seconds/minutes/hours/days/weeks/months/years
        - Week to date
        - Month to date
        - Quarter to date
        - Year to date

    """
    separator = " : "
    _relative_end = relative_end if relative_end else "today"

    if is_no_time_range(time_range):
        return None, None

    if time_range and time_range.startswith("Last") and separator not in time_range:
        _end = relative_end or get_default_bound_for_shorthand(time_range)
        time_range = time_range + separator + _end

    if time_range and time_range.startswith("Next") and separator not in time_range:
        _start = relative_start or get_default_bound_for_shorthand(time_range)
        time_range = _start + separator + time_range

    if (
        time_range
        and time_range.startswith("previous calendar week")
        and separator not in time_range
    ):
        time_range = "DATETRUNC(DATEADD(DATETIME('today'), -1, WEEK), WEEK) : DATETRUNC(DATETIME('today'), WEEK)"  # noqa: E501
    if (
        time_range
        and time_range.startswith("previous calendar month")
        and separator not in time_range
    ):
        time_range = "DATETRUNC(DATEADD(DATETIME('today'), -1, MONTH), MONTH) : DATETRUNC(DATETIME('today'), MONTH)"  # noqa: E501
    if (
        time_range
        and time_range.startswith("previous calendar quarter")
        and separator not in time_range
    ):
        time_range = (
            "DATETRUNC(DATEADD(DATETIME('today'), -1, QUARTER), QUARTER) : "
            "DATETRUNC(DATETIME('today'), QUARTER)"  # noqa: E501
        )
    if (
        time_range
        and time_range.startswith("previous calendar year")
        and separator not in time_range
    ):
        time_range = "DATETRUNC(DATEADD(DATETIME('today'), -1, YEAR), YEAR) : DATETRUNC(DATETIME('today'), YEAR)"  # noqa: E501
    if (
        time_range
        and time_range.startswith("Current day")
        and separator not in time_range
    ):
        time_range = "DATETRUNC(DATEADD(DATETIME('today'), 0, DAY), DAY) : DATETRUNC(DATEADD(DATETIME('today'), 1, DAY), DAY)"  # noqa: E501
    if (
        time_range
        and time_range.startswith("Current week")
        and separator not in time_range
    ):
        time_range = "DATETRUNC(DATEADD(DATETIME('today'), 0, WEEK), WEEK) : DATETRUNC(DATEADD(DATETIME('today'), 1, WEEK), WEEK)"  # noqa: E501
    if (
        time_range
        and time_range.startswith("Current month")
        and separator not in time_range
    ):
        time_range = "DATETRUNC(DATEADD(DATETIME('today'), 0, MONTH), MONTH) : DATETRUNC(DATEADD(DATETIME('today'), 1, MONTH), MONTH)"  # noqa: E501
    if (
        time_range
        and time_range.startswith("Current quarter")
        and separator not in time_range
    ):
        time_range = "DATETRUNC(DATEADD(DATETIME('today'), 0, QUARTER), QUARTER) : DATETRUNC(DATEADD(DATETIME('today'), 1, QUARTER), QUARTER)"  # noqa: E501
    if (
        time_range
        and time_range.startswith("Current year")
        and separator not in time_range
    ):
        time_range = "DATETRUNC(DATEADD(DATETIME('today'), 0, YEAR), YEAR) : DATETRUNC(DATEADD(DATETIME('today'), 1, YEAR), YEAR)"  # noqa: E501

    # Handle "<unit> to date" phrases, which run from the start of the
    # current unit through the end of today, e.g. "month to date" covers
    # the 1st of the current month up to and including today.
    if time_range and separator not in time_range:
        to_date_match = re.fullmatch(
            r"(week|month|quarter|year)\s{1,5}to\s{1,5}date",
            time_range.strip(),
            re.IGNORECASE,
        )
        if to_date_match:
            to_date_unit = to_date_match.group(1).upper()
            time_range = (
                f"DATETRUNC(DATETIME('today'), {to_date_unit}) : "
                "DATEADD(DATETIME('today'), 1, DAY)"
            )

    # Handle "first [subunit] of [scope] [unit]" patterns that produce a range
    # e.g., "first week of this year" -> returns start of year to end of first week
    # e.g., "first month of this quarter" -> returns start of first month to end
    # Note: "day" is NOT included as a subunit here because "first day of X" should
    # return a single date, not a range. Those are handled in time_range_lookup below.
    if time_range and separator not in time_range:
        nth_subunit_pattern = (
            r"^(first|1st)\s{1,5}"
            r"(week|month|quarter)\s{1,5}of\s{1,5}"
            r"(?:(this|last|next|prior)\s{1,5})?"
            r"(?:the\s{1,5})?"
            r"(week|month|quarter|year)$"
        )
        match = re.search(nth_subunit_pattern, time_range, re.IGNORECASE)
        if match:
            ordinal, subunit, scope, unit = match.groups()
            time_range = handle_nth_of(ordinal, subunit, scope, unit, relative_start)

    if time_range and separator in time_range:
        time_range_lookup = [
            (
                r"^(start of|beginning of|end of)\s{1,5}"
                r"(this|last|next|prior)\s{1,5}"
                r"([0-9]+)?\s{0,5}"
                r"(day|week|month|quarter|year)s?$",  # Matches phrases like "start of next month"  # noqa: E501
                lambda modifier, scope, delta, unit: handle_modifier_and_unit(
                    modifier,
                    scope,
                    delta,
                    unit,
                    get_relative_base(unit, relative_start),
                ),
            ),
            (
                # Pattern for "first of [scope] [unit]" - single date
                # e.g., "first of this month", "first of last year"
                r"^(first|1st)\s{1,5}"
                r"(?:day\s{1,5})?of\s{1,5}"
                r"(this|last|next|prior)\s{1,5}"
                r"(day|week|month|quarter|year)s?$",
                lambda ordinal, scope, unit: handle_nth_of(
                    ordinal, None, scope, unit, relative_start
                ),
            ),
            (
                # Pattern for "first of the [unit]" - single date with default scope
                # e.g., "first of the month", "first day of the year"
                r"^(first|1st)\s{1,5}"
                r"(?:day\s{1,5})?of\s{1,5}"
                r"(?:the\s{1,5})?"
                r"(week|month|quarter|year)$",
                lambda ordinal, unit: handle_nth_of(
                    ordinal, None, None, unit, relative_start
                ),
            ),
            (
                # Pattern for "last day of [scope] [unit]" — mirrors the
                # "first day of" pattern with an end-of modifier.
                # e.g., "last day of this quarter", "last day of next month"
                r"^(?:last\s{1,5}day\s{1,5}of|last\s{1,5}of)\s{1,5}"
                r"(this|last|next|prior)\s{1,5}"
                r"([0-9]+)?\s{0,5}"
                r"(day|week|month|quarter|year)s?$",
                lambda scope, delta, unit: handle_modifier_and_unit(
                    "end of",
                    scope,
                    delta,
                    unit,
                    get_relative_base(unit, relative_start),
                ),
            ),
            (
                # Pattern for "last day of the [unit]" / "last of the [unit]"
                # - single date with default scope.
                # e.g., "last of the month", "last day of the quarter"
                r"^(?:last\s{1,5}day\s{1,5}of|last\s{1,5}of)\s{1,5}"
                r"(?:the\s{1,5})?"
                r"(week|month|quarter|year)$",
                lambda unit: handle_modifier_and_unit(
                    "end of", "this", "", unit, get_relative_base(unit, relative_start)
                ),
            ),
            (
                r"^(this|last|next|prior)\s{1,5}"
                r"([0-9]+)?\s{0,5}"
                + _RELATIVE_UNIT_PATTERN
                + r"s?$",  # Matches "next 5 days" or "last 2 weeks" # noqa: E501
                lambda scope, delta, unit: handle_scope_and_unit(
                    scope, delta, unit, get_relative_base(unit, relative_start)
                ),
            ),
            (
                r"^(DATETIME.*|DATEADD.*|DATETRUNC.*|LASTDAY.*|HOLIDAY.*)$",  # Matches date-related keywords # noqa: E501
                lambda text: text,
            ),
        ]

        since_and_until_partition = [_.strip() for _ in time_range.split(separator, 1)]
        since_and_until: list[str | None] = []
        for part in since_and_until_partition:
            if not part or is_no_time_range(part):
                # an empty part or the "No filter" sentinel is an open-ended bound
                since_and_until.append(None)
                continue

            # Is it possible to match to time_range_lookup
            matched = False
            for pattern, fn in time_range_lookup:
                result = re.search(pattern, part, re.IGNORECASE)
                if result:
                    matched = True
                    # converted matched time_range to "formal time expressions"
                    since_and_until.append(fn(*result.groups()))  # type: ignore
            if not matched:
                # default matched case
                since_and_until.append(f"DATETIME('{part}')")

        try:
            _since, _until = map(datetime_eval, since_and_until)
        except (TimeRangeParseFailError, DateArithmeticOutOfRangeError):
            # Already say precisely what is wrong; wrapping them would
            # replace that with the whole range.
            raise
        except ValueError as ex:
            raise TimeRangeParseFailError(time_range) from ex
    else:
        # Only an omitted time_range may use the legacy separate bounds.
        # Explicit values must resolve through the range grammar above.
        if time_range is not None:
            raise TimeRangeParseFailError(time_range)
        since = since or ""
        if since:
            since = add_ago_to_since(since)
        _since = parse_human_datetime(since) if since else None
        _until = (
            parse_human_datetime(until)
            if until
            else parse_human_datetime(_relative_end)
        )

    if time_shift:
        separator = " : "
        if separator in time_shift:
            # Date range format: parse as a new time range
            parts = time_shift.split(separator, 1)
            if len(parts) != 2:
                raise ValueError(f"Invalid time_shift format: {time_shift}")
            since_part, until_part = (part.strip() for part in parts)
            _since = parse_human_datetime(since_part)
            _until = parse_human_datetime(until_part)
        else:
            # Skip absent bounds: shifting a missing bound would evaluate
            # the phrase against the current time, which can raise (or
            # silently succeed) for a bound that is not even in the range.
            given = _since, _until
            if _since is not None:
                _since = _shift_to_past(_since, time_shift)
            if _until is not None:
                _until = _shift_to_past(_until, time_shift)
            # "yesterday" names a time, so it does not move the bounds alike.
            if _ANCHOR_ZONE.get() and is_constant_human_timedelta(time_shift):
                _since, _until = _keep_length(given, (_since, _until))

    if instant_time_comparison_range:
        # This is only set using the new time comparison controls
        # that is made available in some plugins behind the experimental
        # feature flag.
        # pylint: disable=import-outside-toplevel
        from superset import feature_flag_manager

        if feature_flag_manager.is_feature_enabled("CHART_PLUGINS_EXPERIMENTAL"):
            if (
                instant_time_comparison_range == InstantTimeComparison.INHERITED
                # ``_previous_period`` reads each bound in the zone.
                and (time_range_normalizer or _ANCHOR_ZONE.get() is None)
                and _since
                and _until
                and (_since.utcoffset() is not None or _until.utcoffset() is not None)
            ):
                _since, _until = (
                    time_range_normalizer(_since, _until)
                    if time_range_normalizer
                    else (
                        normalize_time_bound(_since).replace(tzinfo=timezone.utc),
                        normalize_time_bound(_until).replace(tzinfo=timezone.utc),
                    )
                )

            time_unit = ""
            if instant_time_comparison_range == InstantTimeComparison.YEAR:
                time_unit = "YEAR"
            elif instant_time_comparison_range == InstantTimeComparison.MONTH:
                time_unit = "MONTH"
            elif instant_time_comparison_range == InstantTimeComparison.WEEK:
                time_unit = "WEEK"
            elif instant_time_comparison_range == InstantTimeComparison.INHERITED:
                if _since and _until:
                    if _is_reversed(_since, _until):
                        raise ValueError(_("From date cannot be larger than to date"))
                    return _previous_period(_since, _until)
                time_unit = "DAY"

            if time_unit:
                iso_since = _since.isoformat() if _since else relative_start
                iso_until = _until.isoformat() if _until else relative_end

                since_and_until = [
                    f"DATEADD(DATETIME('{iso_since}'), -1, {time_unit})",
                    f"DATEADD(DATETIME('{iso_until}'), -1, {time_unit})",
                ]

                given = _since, _until
                _since, _until = map(datetime_eval, since_and_until)
                _since, _until = _keep_length(given, (_since, _until))

    if _since and _until:
        if _is_reversed(_since, _until):
            raise ValueError(_("From date cannot be larger than to date"))

    return _since, _until


def add_ago_to_since(since: str) -> str:
    """
    Backwards compatibility hack. Without this slices with since: 7 days will
    be treated as 7 days in the future.

    :param str since:
    :returns: Since with ago added if necessary
    :rtype: str
    """
    since_words = since.split(" ")
    grains = ["days", "years", "hours", "day", "year", "weeks"]
    if len(since_words) == 2 and since_words[1] in grains:
        since += " ago"
    return since


class EvalText:  # pylint: disable=too-few-public-methods
    def __init__(self, tokens: ParseResults) -> None:
        self.value = tokens[0]

    def eval(self) -> str:
        # strip quotes
        return self.value[1:-1]


class EvalDateTimeFunc:  # pylint: disable=too-few-public-methods
    def __init__(self, tokens: ParseResults) -> None:
        self.value = tokens[1]

    def eval(self) -> datetime:
        return parse_human_datetime(self.value.eval())


class EvalDateAddFunc:  # pylint: disable=too-few-public-methods
    def __init__(self, tokens: ParseResults) -> None:
        self.value = tokens[1]

    def eval(self) -> datetime:
        dttm_expression, delta, unit = self.value
        dttm = dttm_expression.eval()
        delta = delta.eval() if hasattr(delta, "eval") else delta
        if unit.lower() == "quarter":
            delta = delta * 3
            unit = "month"
        zone = _ANCHOR_ZONE.get()
        if zone is not None and unit.lower() in _FIXED_DURATION_UNITS:
            return _add_elapsed(dttm, delta, unit.lower(), zone)
        return dttm + parse_human_timedelta(f"{delta} {unit}s", dttm)


class EvalDateDiffFunc:  # pylint: disable=too-few-public-methods
    def __init__(self, tokens: ParseResults) -> None:
        self.value = tokens[1]

    def eval(self) -> int:
        if len(self.value) in (2, 3):
            since, until = get_comparable_bounds(
                self.value[0].eval(), self.value[1].eval()
            )
            if len(self.value) == 2 or self.value[2] == "day":
                return (until - since).days
            if self.value[2] == "year":
                return until.year - since.year
        raise ValueError(_("Unable to calculate such a date delta"))


class EvalDateTruncFunc:  # pylint: disable=too-few-public-methods
    def __init__(self, tokens: ParseResults) -> None:
        self.value = tokens[1]

    def eval(self) -> datetime:
        dttm_expression, unit = self.value
        dttm = dttm_expression.eval()
        if unit == "year":
            dttm = dttm.replace(
                month=1, day=1, hour=0, minute=0, second=0, microsecond=0
            )
        if unit == "quarter":
            dttm = dttm.replace(
                month=3 * ((dttm.month - 1) // 3) + 1,
                day=1,
                hour=0,
                minute=0,
                second=0,
                microsecond=0,
            )
        elif unit == "month":
            dttm = dttm.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        elif unit == "week":
            dttm -= relativedelta(days=dttm.weekday())
            dttm = dttm.replace(hour=0, minute=0, second=0, microsecond=0)
        elif unit == "day":
            dttm = dttm.replace(hour=0, minute=0, second=0, microsecond=0)
        elif unit == "hour":
            dttm = dttm.replace(minute=0, second=0, microsecond=0)
        elif unit == "minute":
            dttm = dttm.replace(second=0, microsecond=0)
        else:
            dttm = dttm.replace(microsecond=0)
        if unit not in _FIXED_DURATION_UNITS:
            # Midnight is on the first pass of a repeated hour, wherever "now" was.
            dttm = dttm.replace(fold=0)
        return dttm


class EvalLastDayFunc:  # pylint: disable=too-few-public-methods
    def __init__(self, tokens: ParseResults) -> None:
        self.value = tokens[1]

    def eval(self) -> datetime:
        dttm_expression, unit = self.value
        dttm = dttm_expression.eval()
        if unit == "year":
            return dttm.replace(
                month=12, day=31, hour=0, minute=0, second=0, microsecond=0
            )
        if unit == "quarter":
            # Both arguments are passed to a single `replace` so the day is
            # never briefly out of range for the new month (e.g. the 31st
            # moving into a 30-day quarter-end month).
            last_month = 3 * ((dttm.month - 1) // 3) + 3
            return dttm.replace(
                month=last_month,
                day=calendar.monthrange(dttm.year, last_month)[1],
                hour=0,
                minute=0,
                second=0,
                microsecond=0,
            )
        if unit == "month":
            return dttm.replace(
                day=calendar.monthrange(dttm.year, dttm.month)[1],
                hour=0,
                minute=0,
                second=0,
                microsecond=0,
            )
        if unit == "day":
            # The last day of a day is that same day. Truncating to midnight
            # keeps the result consistent with every other unit here, which
            # all return the final day at midnight rather than at its end.
            return dttm.replace(hour=0, minute=0, second=0, microsecond=0)
        # unit == "week":
        mon = dttm - relativedelta(days=dttm.weekday())
        mon = mon.replace(hour=0, minute=0, second=0, microsecond=0)
        return mon + relativedelta(days=6)


class EvalHolidayFunc:  # pylint: disable=too-few-public-methods
    def __init__(self, tokens: ParseResults) -> None:
        self.value = tokens[1]

    def eval(self) -> datetime:
        holiday = self.value[0].eval()
        dttm: datetime | None = None
        country: str | None = None
        # Both arguments after the holiday name are optional, so the second one
        # is the datetime or the country depending on which were supplied. What
        # tells them apart is the kind of argument: a datetime is always a
        # function call (`datetime(...)`, `dateadd(...)`, ...) and a country is
        # always quoted text.
        for argument in self.value[1:]:
            if isinstance(argument, EvalText):
                country = argument.eval()
            else:
                dttm = argument.eval()
        holiday_year = dttm.year if dttm else parse_human_datetime("today").year

        try:
            holiday_lookup = country_holidays(
                country or "US", years=[holiday_year], observed=False
            )
        except NotImplementedError as ex:
            # `country_holidays` has no calendar for the country, which the
            # caller can correct: the accepted spellings are the ISO code and
            # the registered name, so a lowercase code or a country written out
            # in full both land here.
            raise ValueError(
                _("Unable to find such a country: [%(country)s]", country=country)
            ) from ex
        searched_result = holiday_lookup.get_named(holiday, lookup="istartswith")
        if len(searched_result) > 0:
            return dttm_from_timetuple(searched_result[0].timetuple())
        raise ValueError(
            _("Unable to find such a holiday: [%(holiday)s]", holiday=holiday)
        )


@lru_cache(maxsize=LRU_CACHE_MAX_SIZE)
def datetime_parser() -> ParseResults:  # pylint: disable=too-many-locals
    (  # pylint: disable=invalid-name
        DATETIME,  # noqa: N806
        DATEADD,  # noqa: N806
        DATEDIFF,  # noqa: N806
        DATETRUNC,  # noqa: N806
        LASTDAY,  # noqa: N806
        HOLIDAY,  # noqa: N806
        YEAR,  # noqa: N806
        QUARTER,  # noqa: N806
        MONTH,  # noqa: N806
        WEEK,  # noqa: N806
        DAY,  # noqa: N806
        HOUR,  # noqa: N806
        MINUTE,  # noqa: N806
        SECOND,  # noqa: N806
    ) = map(
        CaselessKeyword,
        "datetime dateadd datediff datetrunc lastday holiday "
        "year quarter month week day hour minute second".split(),
    )
    lparen, rparen, comma = map(Suppress, "(),")
    text_operand = quoted_string.set_name("text_operand").set_parse_action(EvalText)

    # allow expression to be used recursively
    datetime_func = Forward().set_name("datetime")
    dateadd_func = Forward().set_name("dateadd")
    datetrunc_func = Forward().set_name("datetrunc")
    lastday_func = Forward().set_name("lastday")
    holiday_func = Forward().set_name("holiday")
    date_expr = (
        datetime_func | dateadd_func | datetrunc_func | lastday_func | holiday_func
    )

    # literal integer and expression that return a literal integer
    datediff_func = Forward().set_name("datediff")
    int_operand = (
        pyparsing_common.signed_integer().set_name("int_operand") | datediff_func
    )

    datetime_func <<= (DATETIME + lparen + text_operand + rparen).set_parse_action(
        EvalDateTimeFunc
    )
    dateadd_func <<= (
        DATEADD
        + lparen
        + Group(
            date_expr
            + comma
            + int_operand
            + comma
            + (YEAR | QUARTER | MONTH | WEEK | DAY | HOUR | MINUTE | SECOND)
            + ppOptional(comma)
        )
        + rparen
    ).set_parse_action(EvalDateAddFunc)
    datetrunc_func <<= (
        DATETRUNC
        + lparen
        + Group(
            date_expr
            + comma
            + (YEAR | QUARTER | MONTH | WEEK | DAY | HOUR | MINUTE | SECOND)
            + ppOptional(comma)
        )
        + rparen
    ).set_parse_action(EvalDateTruncFunc)
    lastday_func <<= (
        LASTDAY
        + lparen
        + Group(
            date_expr
            + comma
            + (YEAR | QUARTER | MONTH | WEEK | DAY)
            + ppOptional(comma)
        )
        + rparen
    ).set_parse_action(EvalLastDayFunc)
    holiday_func <<= (
        HOLIDAY
        + lparen
        + Group(
            text_operand
            + ppOptional(comma)
            + ppOptional(date_expr)
            + ppOptional(comma)
            + ppOptional(text_operand)
            + ppOptional(comma)
        )
        + rparen
    ).set_parse_action(EvalHolidayFunc)
    datediff_func <<= (
        DATEDIFF
        + lparen
        + Group(
            date_expr
            + comma
            + date_expr
            + ppOptional(comma + (YEAR | DAY) + ppOptional(comma))
        )
        + rparen
    ).set_parse_action(EvalDateDiffFunc)

    return date_expr | datediff_func


def datetime_eval(datetime_expression: str | None = None) -> datetime | None:
    if datetime_expression:
        try:
            return datetime_parser().parse_string(datetime_expression)[0].eval()
        except ParseException as ex:
            raise ValueError(ex) from ex
        except OverflowError as ex:
            # e.g. LASTDAY(..., week) at datetime.max: the result is not
            # representable, which is a bad expression, not a server error.
            raise DateArithmeticOutOfRangeError(
                _(
                    "Date arithmetic out of range: %(phrase)s",
                    phrase=datetime_expression,
                )
            ) from ex
        except RecursionError as ex:
            # The expression grammar recurses once per nesting level, so a
            # pathological or pasted expression exhausts the interpreter stack
            # before the parser can report it as a parse failure.
            raise ValueError(_("Expression is nested too deeply")) from ex
    return None


class DateRangeMigration:  # pylint: disable=too-few-public-methods
    x_dateunit_in_since = (
        r'"time_range":\s*"\s*[0-9]+\s+(day|week|month|quarter|year)s?\s*\s:\s'
    )
    x_dateunit_in_until = (
        r'"time_range":\s*".*\s:\s*[0-9]+\s+(day|week|month|quarter|year)s?\s*"'
    )
    x_dateunit = r"^\s*[0-9]+\s+(day|week|month|quarter|year)s?\s*$"
