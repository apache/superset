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
from dateutil.parser import isoparse

from superset.constants import EPOCH_FORMATS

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


def _is_iso_python_date_format(fmt: str) -> bool:
    """Whether ``fmt`` renders an ISO 8601 timestamp."""
    try:
        isoparse(datetime.now().strftime(fmt))
    except ValueError:
        return False
    return True


def is_valid_python_date_format(fmt: str) -> bool:
    """
    Whether ``fmt`` is an acceptable ``python_date_format`` for a column.

    Accepted values:

    - an epoch marker from ``EPOCH_FORMATS`` (``epoch_s``, ``epoch_ms``, ...);
    - a ``strftime`` format made of the directives in
      ``PYTHON_DATE_FORMAT_DIRECTIVES``, with ASCII letters, digits and the
      characters in ``PYTHON_DATE_FORMAT_SEPARATORS`` between them, that has
      a year directive (``%Y``, ``%y`` or ``%G``) and reads back with
      ``strptime`` (e.g. ``%d/%m/%Y``, ``%Y%m%d``, ``%Y-%m-%dT%H:%M:%S.%f``);
    - any format that renders an ISO 8601 timestamp, the rule before non-ISO
      formats were allowed, so values accepted then are still accepted.
    """
    if fmt in EPOCH_FORMATS:
        return True

    has_year = False
    i = 0
    while i < len(fmt):
        char = fmt[i]
        if char == "%":
            directive = fmt[i + 1 : i + 2]
            if directive not in PYTHON_DATE_FORMAT_DIRECTIVES:
                return _is_iso_python_date_format(fmt)
            has_year = has_year or directive in _PYTHON_DATE_FORMAT_YEAR_DIRECTIVES
            i += 2
        elif (char.isascii() and char.isalnum()) or (
            char in PYTHON_DATE_FORMAT_SEPARATORS
        ):
            i += 1
        else:
            return _is_iso_python_date_format(fmt)

    # Without a year (``%H``, ``%p``, ``%a``, ...) every value reads back as
    # 1900-01-01, so only the earlier ISO rule can accept the format.
    if not has_year:
        return _is_iso_python_date_format(fmt)

    try:
        datetime.strptime(_PYTHON_DATE_FORMAT_PROBE.strftime(fmt), fmt)
    except (ValueError, re.error):
        return _is_iso_python_date_format(fmt)
    return True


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
