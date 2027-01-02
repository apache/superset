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
The single answer to "how are this dataset's time buckets built?".

Do not read the dataset time zone, the feature flag, the deployment default or
the Hours offset directly to decide how to bucket or filter. Call
:func:`resolve_temporal_semantics` (or read ``datasource.temporal_semantics``),
so that the axis, filters, drills and exports cannot disagree.

Resolution order, first match wins:

1. feature flag off: no zone; the Hours offset applies as before
2. the dataset's own zone. An empty string is a choice of no zone, and an unusable
   name is no zone either. Neither inherits the deployment default.
3. the deployment default, when the engine can bucket in it. Elsewhere it would
   select days in one zone and group them in another, so it has no effect.
4. no zone; the Hours offset applies as before

A resolved zone replaces the Hours offset. The two are never added together.

With the feature flag off, "no zone" describes SQL buckets only: the older
``extra["timezone"]`` still converts labels and time range bounds.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, MAXYEAR, MINYEAR, timedelta, timezone
from enum import Enum
from functools import lru_cache
from itertools import pairwise
from typing import Any
from zoneinfo import available_timezones, ZoneInfo, ZoneInfoNotFoundError

import isodate
import pandas as pd

from superset.exceptions import QueryObjectValidationError
from superset.utils.timezone_names import current_zone_name

logger = logging.getLogger(__name__)

#: Config key holding the deployment-wide default IANA zone name.
CONFIG_DEFAULT_KEY = "DATASET_TIMEZONE_DEFAULT"

#: Feature flag gating SQL-side time zone bucketing.
FEATURE_FLAG = "DATASET_TIMEZONE_SQL_BUCKETING"

#: Part of the cache key. Raise it with any change to the results of a dataset that
#: has a zone, so that servers on two versions do not share cached results.
SEMANTICS_VERSION = 3


class ZoneSource(str, Enum):
    """Where the effective zone came from. Part of the cache key."""

    DATASET = "dataset"
    DEPLOYMENT = "deployment"
    NONE = "none"


# "Factory" is a tzdata placeholder meaning "no zone configured", and "localtime" is a
# link to the zone of the server that some systems, such as Debian, keep in the tz
# database. ZoneInfo accepts both, but neither names a zone.
_NOT_A_REAL_ZONE = frozenset({"Factory", "localtime"})


@lru_cache(maxsize=1)
def _zone_names() -> frozenset[str]:
    """The names in the tz database. Cached, because each call reads the disk."""
    names = frozenset(available_timezones()) - _NOT_A_REAL_ZONE
    if not names:
        # Every dataset would silently go back to the server clock.
        logger.warning("The time zone database could not be read")
    return names


def parse_zone(name: Any) -> ZoneInfo | None:
    """
    Resolve an IANA zone name, or ``None`` if it is absent or unusable.

    Names must match the tz database exactly, because ``ZoneInfo`` opens a file:
    ``europe/berlin`` would work on macOS and fail on Linux. For the zone stored on
    a dataset, call :func:`parse_dataset_zone`.
    """
    if not isinstance(name, str) or name not in _zone_names():
        return None
    return _load_zone(name)


def parse_dataset_zone(name: Any) -> ZoneInfo | None:
    """
    Resolve the zone name stored on a dataset, or ``None`` if it is unusable.

    With the feature flag off, every name that the system can load still works,
    such as ``localtime``, so that enabling nothing changes nothing.
    """
    # Imported here, because ``superset.extensions`` imports this module while it loads.
    from superset.extensions import feature_flag_manager

    if feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
        return parse_zone(name)
    return _load_zone(name) if isinstance(name, str) and name else None


def _load_zone(name: str) -> ZoneInfo | None:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


#: A second check beside ``parse_zone`` that keeps quotes, backslashes and ``..`` out
#: of SQL whatever the local tz database resolves.
_ZONE_NAME_REGEX = re.compile(r"[A-Za-z0-9_+\-]+(?:/[A-Za-z0-9_+\-]+)*")


def zone_sql_literal(
    zone: ZoneInfo | str, engine_names: Mapping[str, str] | None = None
) -> str:
    """
    ``zone`` as a quoted SQL literal, after checking that it is an IANA name.

    :param engine_names: the name the database needs, where it differs
    :raises ValueError: ``zone`` is not a valid IANA name
    """
    name = zone if isinstance(zone, str) else getattr(zone, "key", None)
    if (
        not isinstance(name, str)
        or not _ZONE_NAME_REGEX.fullmatch(name)
        or parse_zone(name) is None
    ):
        raise ValueError(f"Not a valid IANA time zone: {name!r}")
    return f"'{(engine_names or {}).get(name, name)}'"


#: Every name of UTC in the tz database. A zone at +00:00 today may have had another
#: offset before, such as Africa/Sao_Tome in 2018, so it is not one of them.
_UTC_NAMES = frozenset(
    f"{prefix}{name}"
    for prefix in ("", "Etc/")
    for name in (
        "GMT",
        "GMT+0",
        "GMT-0",
        "GMT0",
        "Greenwich",
        "UCT",
        "UTC",
        "Universal",
        "Zulu",
    )
)


def zone_needs_no_conversion(name: str | None) -> bool:
    """Whether a zone name is UTC (or an alias), so no engine support is needed."""
    return name in _UTC_NAMES


@lru_cache(maxsize=1024)
def _clocks_go_back(zone: ZoneInfo) -> tuple[datetime, ...]:
    """
    When clocks go back in ``zone``, from 2000 to 2037.

    Older changes do not count, or a zone such as Asia/Shanghai, which last changed
    its clocks in 1991, would lose hourly charts. A weekly step finds every change:
    the shortest time between two, Ramadan in Morocco, is about a month.
    """

    def offset(value: datetime) -> timedelta:
        return value.astimezone(zone).utcoffset() or timedelta(0)

    start = datetime(2000, 1, 1, tzinfo=timezone.utc)
    changes = []
    for before, after in pairwise(start + timedelta(weeks=n) for n in range(38 * 52)):
        if (old := offset(before)) <= offset(after):
            continue
        while (seconds := int((after - before).total_seconds())) > 1:
            middle = before + timedelta(seconds=seconds // 2)
            before, after = (
                (middle, after) if offset(middle) == old else (before, middle)
            )
        changes.append(after)
    return tuple(changes)


def is_hour_or_less(time_grain: Any) -> bool:
    """Whether buckets of ``time_grain`` can count a repeated hour as one."""
    try:
        width = isodate.parse_duration(time_grain or "")
    except (TypeError, ValueError):
        # A week with an anchor date, or a grain that a deployment has named.
        return False
    return isinstance(width, timedelta) and width <= timedelta(hours=1)


class BucketLabels(set[str]):
    """
    The labels of a query whose values the SQL returns on the clock of the dataset.

    With :attr:`split_hours`, a bucket of an hour or less is returned as the instant
    it starts at instead, so that the two passes of a repeated hour stay apart. Its
    label is then in :attr:`instants`, and not in the set.
    """

    def __init__(self, split_hours: bool = False) -> None:
        super().__init__()
        self.split_hours = split_hours
        self.instants: set[str] = set()


#: Key in ``extras`` with which a caller accepts :attr:`BucketLabels.instants`.
SPLIT_HOURS_KEY = "separate_repeated_hours"


class RepeatedHourError(QueryObjectValidationError):
    """A bucket would count two different hours as one, but could keep them apart."""


def can_split_hours(zone: ZoneInfo, time_grain: str) -> bool:
    """
    Whether every repeated hour of ``zone`` starts and ends between two buckets.

    Not so on Lord Howe Island, whose clocks go back by half an hour. A bucket of an
    hour would then start at a time that belongs to another one.
    """
    width = isodate.parse_duration(time_grain)
    second = timedelta(seconds=1)

    def is_between_buckets(value: datetime) -> bool:
        since_midnight = timedelta(
            hours=value.hour, minutes=value.minute, seconds=value.second
        )
        return not since_midnight % width

    return all(
        is_between_buckets((change - second).astimezone(zone) + second)
        and is_between_buckets(change.astimezone(zone))
        for change in _clocks_go_back(zone)
    )


def repeats_an_hour(
    zone: ZoneInfo, since: datetime | None = None, until: datetime | None = None
) -> bool:
    """
    Whether clocks go back in ``zone`` between two instants. ``None`` is no limit.

    Both passes of the repeated hour then have the same wall time.
    """
    return any(
        (since is None or since < change) and (until is None or change < until)
        for change in _clocks_go_back(zone)
    )


def series_to_local(
    series: pd.Series, zone: ZoneInfo, keep_offset: bool = False
) -> pd.Series:
    """
    Datetimes as naive wall clock in ``zone``. Naive values are UTC.

    With ``keep_offset`` they stay instants, in ``zone``.

    A time within a day of the edge of the calendar is converted on its own, because
    pandas fails on it or moves it to a year that Python cannot read. ``9999-12-31``
    often stands for "no end". See :func:`utc_to_local`. A column has one zone, so a
    kept time has that zone too, and :func:`instant_with_offset` leaves its offset out.
    """
    aware = series.dt.tz_localize("UTC") if series.dt.tz is None else series
    utc = aware.dt.tz_convert("UTC").dt.tz_localize(None)
    edges = (utc < datetime(MINYEAR, 1, 2)) | (utc >= datetime(MAXYEAR, 12, 31))
    local = aware.mask(edges).dt.tz_convert(zone)
    if not keep_offset:
        local = local.dt.tz_localize(None)
    # By value, because "no end" can be in most of the rows.
    for value in aware[edges].unique():
        wall = utc_to_local(value, zone)
        rows = (aware == value).to_numpy()
        local[rows] = wall.replace(tzinfo=zone) if keep_offset else wall
    return local


def utc_to_local(value: datetime, zone: ZoneInfo) -> datetime:
    """
    ``value`` as naive wall clock in ``zone``. A naive value is UTC.

    A date at the edge of the calendar, such as the ``9999-12-31`` that stands for
    "no end", has no local time and is returned without its zone.
    """
    if pd.isnull(value):
        return value
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        local = aware.astimezone(zone).replace(tzinfo=None)
    except (OverflowError, pd.errors.OutOfBoundsDatetime):
        return value.replace(tzinfo=None)
    return local if MINYEAR <= local.year <= MAXYEAR else value.replace(tzinfo=None)


def instant_with_offset(value: datetime, zone: ZoneInfo) -> str:
    """
    An instant as text on the clock of ``zone``, with its offset. Naive is UTC.

    A time within that offset of the edge of the calendar is written without it. It
    can be one that :func:`series_to_local` kept in UTC, because it has no local time.
    """
    wall = utc_to_local(value, zone)
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        local = aware.astimezone(zone)
        if MINYEAR <= local.year <= MAXYEAR:
            beyond = wall + (local.utcoffset() or timedelta(0))
            if MINYEAR <= beyond.year <= MAXYEAR:
                return local.isoformat(sep=" ")
    except (OverflowError, pd.errors.OutOfBoundsDatetime):
        pass
    return str(wall)


def local_with_offset(value: datetime, zone: ZoneInfo, is_bucket: bool = False) -> str:
    """
    A naive wall clock time in ``zone`` as text, with its UTC offset.

    A time in the hour that clocks repeat has two offsets. The start of a bucket longer
    than an hour is the first of them. Any other is written without an offset, because
    the wrong one would name another instant.
    """
    first, second = (value.replace(tzinfo=zone, fold=fold) for fold in (0, 1))
    try:
        repeated = (first.utcoffset() or timedelta(0)) > (
            second.utcoffset() or timedelta(0)
        )
    except OverflowError:
        return str(value)
    if repeated and not is_bucket:
        return str(value)
    return first.isoformat(sep=" ")


def is_skipped(value: datetime, zone: ZoneInfo) -> bool:
    """Whether clocks in ``zone`` go forward past this wall clock time."""
    first, second = (value.replace(tzinfo=zone, fold=fold) for fold in (0, 1))
    return (first.utcoffset() or timedelta(0)) < (second.utcoffset() or timedelta(0))


@dataclass(frozen=True)
class TemporalSemantics:
    """The resolved zone settings of a dataset. Immutable and hashable."""

    #: Resolved zone, or ``None`` when no zone applies.
    zone: ZoneInfo | None

    #: The current IANA name, for SQL, labels and cache keys.
    zone_name: str | None

    source: ZoneSource

    #: The Hours offset. Applies only when :attr:`zone` is ``None``.
    offset_hours: float = 0

    #: Whether a zone resolved and the engine has a verified SQL path. When this
    #: is False, see :attr:`refuses_buckets`.
    sql_bucketing: bool = False

    @property
    def is_unchanged(self) -> bool:
        """True when no zone applies, so the dataset behaves as before."""
        return self.zone is None

    @property
    def needs_no_conversion(self) -> bool:
        """
        True when the zone is UTC, which every engine can bucket in.

        This is not the same as :attr:`is_unchanged`. An explicit UTC opts a
        dataset out of a non-UTC deployment default, still replaces the Hours
        offset, and must stay in the cache key.
        """
        return zone_needs_no_conversion(self.zone_name)

    @property
    def refuses_buckets(self) -> bool:
        """
        True when grouping by time must fail: somebody chose this zone for the
        dataset, and the engine cannot bucket in it.
        """
        return (
            self.zone is not None
            and not self.sql_bucketing
            and not self.needs_no_conversion
        )

    def cache_key_parts(self) -> tuple[Any, ...]:
        """
        Contribution to the query cache key.

        The flag and the deployment default live in config, so changing them
        does not touch any row that would otherwise change the key.
        """
        return (
            SEMANTICS_VERSION,
            self.zone_name,
            self.source.value,
            self.offset_hours,
            self.sql_bucketing,
        )


@lru_cache(maxsize=1024)
def _warn_unusable_zone(source: ZoneSource, name: str) -> None:
    """Warn once for each name. A chart resolves its zone many times."""
    logger.warning("The %s time zone %r is not a usable IANA zone.", source.value, name)


def resolve_temporal_semantics(
    *,
    dataset_zone_name: str | None,
    deployment_default: str | None,
    offset_hours: float = 0,
    engine_supports_bucketing: bool = False,
    feature_enabled: bool = False,
) -> TemporalSemantics:
    """
    Resolve the temporal semantics of a dataset. See the module docstring.

    :param dataset_zone_name: the dataset's own zone, ``""`` for a dataset that has
        opted out of one, or ``None`` to inherit the deployment default
    :param deployment_default: the ``DATASET_TIMEZONE_DEFAULT`` config value
    :param offset_hours: the Hours offset
    :param engine_supports_bucketing: whether the engine has a verified SQL path
    :param feature_enabled: whether the feature flag is on
    """
    if feature_enabled:
        for name, source in (
            (dataset_zone_name, ZoneSource.DATASET),
            (deployment_default, ZoneSource.DEPLOYMENT),
        ):
            if name is None:
                continue
            if isinstance(name, str):
                name = current_zone_name(name)
            if (zone := parse_zone(name)) is not None:
                if source is ZoneSource.DEPLOYMENT and not (
                    engine_supports_bucketing or zone_needs_no_conversion(name)
                ):
                    break
                return TemporalSemantics(
                    zone=zone,
                    zone_name=name,
                    source=source,
                    offset_hours=offset_hours,
                    sql_bucketing=engine_supports_bucketing,
                )
            if name != "":
                _warn_unusable_zone(source, str(name))
            break

    return TemporalSemantics(
        zone=None,
        zone_name=None,
        source=ZoneSource.NONE,
        offset_hours=offset_hours,
    )
