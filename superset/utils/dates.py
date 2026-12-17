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
from datetime import datetime, timedelta, timezone, tzinfo

import pandas as pd
import pytz

EPOCH = datetime(1970, 1, 1)


def is_date_only_format(fmt: str | None) -> bool:
    """Recognize calendar-only strftime formats without time or epoch fields."""
    directives = re.findall(
        r"%[-_0^#:]*\d*[EO]?([a-zA-Z+])", (fmt or "").replace("%%", "")
    )
    return bool(directives) and all(
        char in "aAbBdehjmuUwWxyYDCFgGV" for char in directives
    )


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


def round_date_bound(value: datetime, *, is_end: bool) -> datetime:
    """Round a calendar-date bound outward to a whole day.

    A DATE value carries no time of day, so a bound such as
    ``2024-06-15T12:00:00`` cannot be compared as an instant against it.
    Truncating both bounds to midnight drops the end bound's day from the
    ``column < end`` comparison. Rounding the start bound down and the end
    bound up instead keeps every day the range touches, and midnight bounds
    are already whole days, so they pass through unchanged.

    Callers pass naive wall-clock bounds (offset-aware bounds are resolved
    to their calendar date first); an aware value rounds on its own
    calendar date and keeps its tzinfo. An end bound on the last
    representable day cannot round up past ``9999-12-31``, so it is
    returned unchanged rather than overflowing.
    """
    midnight = value.replace(hour=0, minute=0, second=0, microsecond=0)
    if is_end and value != midnight:
        try:
            return midnight + timedelta(days=1)
        except OverflowError:
            return value
    return midnight


def has_time_of_day(value: datetime | None) -> bool:
    """Whether a bound carries a time of day rather than sitting at midnight."""
    return value is not None and bool(
        value.hour or value.minute or value.second or value.microsecond
    )


def round_date_bounds_outward(
    start: datetime | None,
    end: datetime | None,
    *,
    round_start: bool = True,
    round_end: bool = True,
) -> tuple[datetime | None, datetime | None]:
    """Round a start/end pair outward to whole days, keeping ``None`` bounds.

    A bound whose ``round_*`` flag is false passes through unchanged. The
    chart and Jinja filters clear the flag for a bound that sat at midnight
    before the dataset timezone or Hour Offset shifted it: that shift alone
    must not widen a midnight range by a day, so such a bound renders
    exactly as it did before whole-day rounding existed. The partition
    mirror leaves both flags set, since rounding the adjusted bounds keeps
    it at least as wide as the predicate it stands in for.
    """
    return (
        round_date_bound(start, is_end=False)
        if start is not None and round_start
        else start,
        round_date_bound(end, is_end=True) if end is not None and round_end else end,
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
