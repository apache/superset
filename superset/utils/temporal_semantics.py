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
2. the dataset's own zone
3. the deployment default
4. no zone; the Hours offset applies as before

A resolved zone replaces the Hours offset. The two are never added together.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, MAXYEAR, MINYEAR, timezone
from enum import Enum
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd

logger = logging.getLogger(__name__)

#: Config key holding the deployment-wide default IANA zone name.
CONFIG_DEFAULT_KEY = "DATASET_TIMEZONE_DEFAULT"

#: Feature flag gating SQL-side time zone bucketing.
FEATURE_FLAG = "DATASET_TIMEZONE_SQL_BUCKETING"


class ZoneSource(str, Enum):
    """Where the effective zone came from. Part of the cache key."""

    DATASET = "dataset"
    DEPLOYMENT = "deployment"
    NONE = "none"


# A tzdata placeholder meaning "no zone configured". ZoneInfo accepts it, but
# offering it in a picker invites a silent mistake.
_NOT_A_REAL_ZONE = frozenset({"Factory"})


def parse_zone(name: Any) -> ZoneInfo | None:
    """
    Resolve an IANA zone name, or ``None`` if it is absent or unusable.

    This is the only zone-validity check. ``ZoneInfo`` rejects bad names in
    several ways: ``ZoneInfoNotFoundError`` for an unknown zone, ``ValueError``
    for a malformed key such as ``"/x"``, and an ``OSError`` for a directory in
    the tz database such as ``"America"``.
    """
    if not isinstance(name, str) or not name or name in _NOT_A_REAL_ZONE:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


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


def series_to_local(series: pd.Series, zone: ZoneInfo) -> pd.Series:
    """
    Datetimes as naive wall clock in ``zone``. Naive values are UTC.

    pandas can move ``9999-12-31``, which often stands for "no end", to the year
    10000, which Python cannot read. Such a value is kept as it is stored.
    """
    aware = series.dt.tz_localize("UTC") if series.dt.tz is None else series
    local = aware.dt.tz_convert(zone).dt.tz_localize(None)
    readable = local.isna() | local.dt.year.between(MINYEAR, MAXYEAR)
    return local.where(readable, aware.dt.tz_localize(None))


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


@dataclass(frozen=True)
class TemporalSemantics:
    """The resolved zone settings of a dataset. Immutable and hashable."""

    #: Resolved zone, or ``None`` when no zone applies.
    zone: ZoneInfo | None

    #: The IANA name as configured, for labels and cache keys.
    zone_name: str | None

    source: ZoneSource

    #: The Hours offset. Applies only when :attr:`zone` is ``None``.
    offset_hours: float = 0

    #: Whether a zone resolved and the engine has a verified SQL path. When
    #: this is False with a zone set, callers must refuse to bucket rather than
    #: fall back to UTC.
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

    def cache_key_parts(self) -> tuple[Any, ...]:
        """
        Contribution to the query cache key.

        The flag and the deployment default live in config, so changing them
        does not touch any row that would otherwise change the key.
        """
        return (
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

    :param dataset_zone_name: the dataset's own zone; an explicit ``"UTC"`` wins
        over a non-UTC deployment default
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
            if not name:
                continue
            if (zone := parse_zone(name)) is not None:
                return TemporalSemantics(
                    zone=zone,
                    zone_name=name,
                    source=source,
                    offset_hours=offset_hours,
                    sql_bucketing=engine_supports_bucketing,
                )
            _warn_unusable_zone(source, str(name))

    return TemporalSemantics(
        zone=None,
        zone_name=None,
        source=ZoneSource.NONE,
        offset_hours=offset_hours,
    )
