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

import logging
import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Literal, TYPE_CHECKING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd
import pytz
from dateutil.parser import isoparse

from superset.constants import EPOCH_FORMATS

if TYPE_CHECKING:
    from superset.db_engine_specs.base import BaseEngineSpec

logger = logging.getLogger(__name__)

EPOCH = datetime(1970, 1, 1)

#: ``strftime`` directives a ``python_date_format`` may use: each one renders to
#: digits, letters or a sign, and reads back with ``strptime``.
PYTHON_DATE_FORMAT_DIRECTIVES = frozenset("aAbBdfGHIjmMpSuVyYz")

#: Characters allowed between directives. The format is rendered into SQL string
#: literals when filtering a temporal string column, so quotes, backslashes,
#: ``%%`` and other punctuation stay out.
PYTHON_DATE_FORMAT_SEPARATORS = frozenset(" -/:.,_+")

# Fixed probe date with a two-digit day, month and hour above 12, so every
# directive renders to its widest form.
_PYTHON_DATE_FORMAT_PROBE = datetime(2024, 12, 31, 23, 59, 58, 123456, timezone.utc)

_PYTHON_DATE_FORMAT_YEAR_DIRECTIVES = frozenset("GYy")


#: How significant each directive an ISO 8601 format can use is. Text sorts in
#: date order only when these appear most significant first.
_ISO_DIRECTIVE_RANK = {
    "G": 0,
    "Y": 0,
    "V": 1,
    "m": 1,
    "d": 2,
    "j": 2,
    "u": 2,
    "H": 3,
    "M": 4,
    "S": 5,
    "f": 6,
    "z": 7,
}


def is_iso_python_date_format(fmt: str) -> bool:
    """
    Whether ``fmt`` renders an ISO 8601 timestamp whose text sorts in date
    order, so it can be compared as text.

    Rendered on a fixed date whose day and hour are above 12, so a format
    with the day and month swapped never passes whatever the current date,
    and its directives have to run from most to least significant, so one
    that renders valid ISO text in the wrong order (``%H:%S:%M``) doesn't
    either.
    """
    try:
        # Naive, so ``%z`` and ``%Z`` render empty, as in the earlier rule.
        isoparse(_PYTHON_DATE_FORMAT_PROBE.replace(tzinfo=None).strftime(fmt))
    except ValueError:
        return False
    # glibc's shorthands for the ISO date and time; ``%Z`` ranks as ``%z``.
    expanded = (
        fmt.replace("%F", "%Y-%m-%d").replace("%T", "%H:%M:%S").replace("%Z", "%z")
    )
    ranks = [
        _ISO_DIRECTIVE_RANK.get(directive, -1)
        for directive in re.findall(r"%(.)", expanded)
    ]
    return all(rank >= 0 for rank in ranks) and ranks == sorted(ranks)


def _passes_earlier_python_date_format_rule(fmt: str) -> bool:
    """
    Whether ``fmt`` passes the rule ``python_date_format`` had before: the
    current time, rendered with it, parses as ISO 8601.

    Kept so a format that saves today (``%Y-%m-%d %I:%M:%S``, ``%Y-%m-%d %R``,
    ``%Y-%m-%d %X``, ...) keeps saving and re-importing on every engine. Time
    range filters compare such a column as they did before, unless the engine
    parses it (`BaseEngineSpec.get_string_to_timestamp_template`).
    """
    try:
        isoparse(datetime.now().strftime(fmt))
    except ValueError:
        return False
    return True


def _is_parseable_python_date_format(fmt: str) -> bool:
    """
    Whether ``fmt`` is a ``strftime`` format made of the directives in
    ``PYTHON_DATE_FORMAT_DIRECTIVES``, with ASCII letters, digits and the
    characters in ``PYTHON_DATE_FORMAT_SEPARATORS`` between them, that has a
    year directive, uses ``%p`` only alongside ``%I``, doesn't combine ``%H``
    with ``%I``, and reads back with ``strptime``.
    """
    directives: set[str] = set()
    i = 0
    while i < len(fmt):
        char = fmt[i]
        if char == "%":
            directive = fmt[i + 1 : i + 2]
            if directive not in PYTHON_DATE_FORMAT_DIRECTIVES:
                return False
            directives.add(directive)
            i += 2
        elif (char.isascii() and char.isalnum()) or (
            char in PYTHON_DATE_FORMAT_SEPARATORS
        ):
            i += 1
        else:
            return False

    # Without a year (``%H``, ``%p``, ``%a``, ...) every value reads back as
    # 1900-01-01.
    if not directives & _PYTHON_DATE_FORMAT_YEAR_DIRECTIVES:
        return False

    # ``%p`` only applies to ``%I`` in Python, but an engine's meridiem
    # switches the whole hour to the 12-hour clock (PostgreSQL reads
    # ``HH24:MI AM`` as ``HH12``), so the two would read different times.
    if "p" in directives and "I" not in directives:
        return False

    # A 24-hour ``%H`` next to a 12-hour ``%I`` names the hour twice; an engine
    # refuses the pair (PostgreSQL's ``HH24`` with ``HH12``) at query time.
    if {"H", "I"} <= directives:
        return False

    try:
        datetime.strptime(_PYTHON_DATE_FORMAT_PROBE.strftime(fmt), fmt)
    except (ValueError, re.error):
        return False
    return True


def is_valid_python_date_format(
    fmt: str,
    engine_spec: type[BaseEngineSpec] | None = None,
    column_type: str | None = None,
) -> bool:
    """
    Whether ``fmt`` is an acceptable ``python_date_format`` for a column.

    Accepted values:

    - an epoch marker from ``EPOCH_FORMATS`` (``epoch_s``, ``epoch_ms``, ...);
    - any format that renders an ISO 8601 timestamp in date order
      (`is_iso_python_date_format`), on every engine, as before. This
      includes ISO week formats such as ``%G-W%V``;
    - any format the earlier rule accepted
      (`_passes_earlier_python_date_format_rule`), on every engine, so nothing
      that saves today is refused. That rule renders the current time, so a
      swapped ``%Y-%d-%m`` passes it on days 1-12 only; on other days it goes
      through the check below like any non-ISO format;
    - a non-ISO ``strftime`` format made of the directives in
      ``PYTHON_DATE_FORMAT_DIRECTIVES``, with ASCII letters, digits and the
      characters in ``PYTHON_DATE_FORMAT_SEPARATORS`` between them, that has
      a year directive (``%Y``, ``%y`` or ``%G``), uses ``%p`` only with
      ``%I``, and reads back with ``strptime`` (e.g. ``%d/%m/%Y``), but only
      on a string ``column_type`` that ``engine_spec`` can convert with it
      (`BaseEngineSpec.get_string_to_timestamp_template`). Its text doesn't
      sort in date order, so anywhere else time range filters would compare
      it as text.

    ``engine_spec`` is ``None`` where the database isn't known yet, such as a
    request or import schema: the format only has to be well formed there, and
    the database is checked once the dataset is resolved.
    """
    if (
        fmt in EPOCH_FORMATS
        or is_iso_python_date_format(fmt)
        or _passes_earlier_python_date_format_rule(fmt)
    ):
        return True
    if not _is_parseable_python_date_format(fmt):
        return False
    if engine_spec is None:
        return True
    return engine_spec.get_string_to_timestamp_template(
        fmt
    ) is not None and engine_spec.is_string_column_type(column_type)


def _date_format_directives(fmt: str | None) -> list[str]:
    return re.findall(r"%[-_0^#:]*\d*[EO]?([a-zA-Z+])", (fmt or "").replace("%%", ""))


def is_date_only_format(fmt: str | None) -> bool:
    """Recognize calendar-only strftime formats without time or epoch fields."""
    directives = _date_format_directives(fmt)
    return bool(directives) and all(
        char in "aAbBdehjmuUwWxyYDCFgGV" for char in directives
    )


#: The calendar period a date-only format compares at: a day format such as
#: ``%Y-%m-%d``, a month-only format such as ``%Y-%m``, or a year-only
#: format such as ``%Y``.
CalendarDateResolution = Literal["day", "month", "year"]


def date_only_format_resolution(fmt: str | None) -> CalendarDateResolution | None:
    """The period a date-only format resolves to, or ``None`` if it is not one.

    A format holding a day (or week) directive compares whole days, one
    holding only a month compares whole months, and one holding neither
    compares whole years.
    """
    if not is_date_only_format(fmt):
        return None
    directives = set(_date_format_directives(fmt))
    if directives & set("dejuV"):
        return "day"
    if directives & set("mbB"):
        return "month"
    return "year"


def normalize_time_bound(
    value: datetime,
    *,
    dataset_timezone: tzinfo | None = None,
    offset_hours: float = 0,
    is_date: bool = False,
) -> datetime:
    """Resolve timestamp instants without shifting explicit calendar dates.

    Explicit offsets take precedence over dataset settings. Naive bounds retain
    the legacy dataset timezone or Hour Offset interpretation.
    """
    if value.utcoffset() is not None:
        return (
            value.replace(tzinfo=None)
            if is_date
            else value.astimezone(timezone.utc).replace(tzinfo=None)
        )
    if dataset_timezone is not None and is_date:
        return value
    if dataset_timezone is not None:
        return (
            value.replace(tzinfo=dataset_timezone)
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )
    return value - timedelta(hours=offset_hours)


def _calendar_period_start(
    value: datetime, resolution: CalendarDateResolution
) -> datetime:
    """``value`` moved down to the start of its day, month or year."""
    start = value.replace(hour=0, minute=0, second=0, microsecond=0)
    if resolution == "month":
        return start.replace(day=1)
    if resolution == "year":
        return start.replace(month=1, day=1)
    return start


def round_date_bound(
    value: datetime,
    *,
    is_end: bool,
    resolution: CalendarDateResolution = "day",
) -> datetime:
    """Round a calendar-date bound outward to a whole period.

    A DATE value carries no time of day, so a bound such as
    ``2024-06-15T12:00:00`` cannot be compared as an instant against it.
    Truncating both bounds to midnight drops the end bound's day from the
    ``column < end`` comparison. Rounding the start bound down and the end
    bound up instead keeps every day the range touches, and midnight bounds
    are already whole days, so they pass through unchanged.

    A month-only or year-only column compares whole months or years, so
    its bounds round to those periods instead: an end bound at midnight on
    the last day of a month is not yet the next month, and rendering it as
    that month would drop the month from ``column < end``. Only an end
    bound already at a period start is exclusive and passes through.

    Callers pass naive wall-clock bounds (offset-aware bounds are resolved
    to their calendar date first); an aware value rounds on its own
    calendar date and keeps its tzinfo. An end bound in the last
    representable period cannot round up past ``9999-12-31``, so it is
    returned unchanged rather than overflowing.
    """
    period_start = _calendar_period_start(value, resolution)
    if not is_end or value == period_start:
        return period_start
    try:
        if resolution == "month":
            if period_start.month == 12:
                return period_start.replace(year=period_start.year + 1, month=1)
            return period_start.replace(month=period_start.month + 1)
        if resolution == "year":
            return period_start.replace(year=period_start.year + 1)
        return period_start + timedelta(days=1)
    except (OverflowError, ValueError):
        return value


def bound_is_period_aligned(
    value: datetime | None, resolution: CalendarDateResolution = "day"
) -> bool:
    """Whether a bound already sits at the start of its calendar period.

    For a day-resolution column that is midnight; for a month-only column
    it is midnight on the first of the month, so a bound at midnight on
    any other day still has to round outward.
    """
    return value is not None and value == _calendar_period_start(value, resolution)


def round_date_bounds_outward(
    start: datetime | None,
    end: datetime | None,
    *,
    round_start: bool = True,
    round_end: bool = True,
    resolution: CalendarDateResolution = "day",
) -> tuple[datetime | None, datetime | None]:
    """Round a start/end pair outward to whole periods, keeping ``None`` bounds.

    A bound whose ``round_*`` flag is false passes through unchanged. The
    chart and Jinja filters clear the flag for a bound that already sat at
    a period start before the dataset timezone or Hour Offset shifted it:
    that shift alone must not widen the range by a period, so such a bound
    renders exactly as it did before whole-period rounding existed. The
    partition mirror leaves both flags set, since rounding the adjusted
    bounds keeps it at least as wide as the predicate it stands in for.
    """
    return (
        round_date_bound(start, is_end=False, resolution=resolution)
        if start is not None and round_start
        else start,
        round_date_bound(end, is_end=True, resolution=resolution)
        if end is not None and round_end
        else end,
    )


def _total_seconds(delta: timedelta) -> float:
    """``delta.total_seconds()`` at microsecond precision.

    ``pandas.Timedelta.total_seconds`` includes the sub-microsecond residual of
    nanosecond timestamps from pandas 3.1, while earlier versions dropped it.
    Rebuilding the value from the day, second and microsecond components keeps
    the epoch values of nanosecond ``pandas.Timestamp`` inputs identical across
    pandas versions.
    """
    if isinstance(delta, pd.Timedelta):
        return delta.days * 24 * 3600 + delta.seconds + delta.microseconds / 1_000_000
    return delta.total_seconds()


def datetime_to_epoch(dttm: datetime) -> float:
    """Convert datetime to milliseconds to epoch"""
    if dttm.tzinfo:
        dttm = dttm.astimezone(pytz.utc)
        epoch_with_tz = pytz.utc.localize(EPOCH)
        return _total_seconds(dttm - epoch_with_tz) * 1000
    return _total_seconds(dttm - EPOCH) * 1000


def now_as_float() -> float:
    return datetime_to_epoch(naive_utcnow())


def naive_utcnow() -> datetime:
    """Naive-UTC now — the single clock for naive-UTC datetime columns.

    Continuum stores ``version_transaction.issued_at`` tz-naive in UTC, and
    the task timestamp columns (``started_at``, ``ended_at``,
    ``subscribed_at``) are likewise naive ``DateTime`` columns holding UTC.
    Writing a tz-aware value to such a column lets some DB drivers convert
    it to the session-local timezone, skewing every duration computed from
    it by the local UTC offset — so the offset is dropped here, once, before
    the value reaches the DB. Every writer and comparator of these columns
    (the baseline capture stamp, the retention prune's cutoff, the task
    lifecycle stamps) must derive its value from this one helper so their
    agreement is structural, not comment-enforced. Callers in different
    processes still read their own host's wall clock — the guarantee is a
    shared UTC reference and derivation, not cross-process monotonic
    ordering.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_zone(name: object) -> ZoneInfo | None:
    """
    The IANA zone ``name`` names, or ``None`` when it names none.

    ``ZoneInfo`` raises more than ``ZoneInfoNotFoundError`` for a bad name: a
    directory of the tz database, such as ``"America"``, raises an ``OSError``
    (``IsADirectoryError`` on Linux).
    """
    if not isinstance(name, str) or not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    except OSError:
        # Also what an unreadable tz database raises, which would otherwise pass
        # unnoticed as every dataset silently going back to the server clock.
        logger.warning("Time zone %r could not be read", name, exc_info=True)
        return None


def to_naive_utc(value: datetime | None) -> datetime | None:
    """Convert a datetime to the naive-UTC form stored in DateTime columns.

    Tz-aware values are converted to UTC and made naive; naive values and
    ``None`` pass through unchanged. Use this before comparing a payload
    datetime against a stored naive value (aware/naive comparison raises
    ``TypeError``) and before writing one to a naive ``DateTime`` column.
    """
    if value is not None and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value
