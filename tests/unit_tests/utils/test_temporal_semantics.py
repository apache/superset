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
"""The rules that decide which time zone a dataset is bucketed and filtered in."""

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from superset.utils.temporal_semantics import (
    _warn_unusable_zone,
    _zone_names,
    instant_with_offset,
    parse_dataset_zone,
    parse_zone,
    resolve_temporal_semantics,
    series_to_local,
    TemporalSemantics,
    utc_to_local,
    zone_needs_no_conversion,
    ZoneSource,
)

MODULE = "superset.utils.temporal_semantics"

UNUSABLE_ZONES: list[Any] = [
    "Not/AZone",
    "/x",
    "America",  # a directory in the tz database
    "europe/berlin",  # a case-insensitive filesystem would find it
    "Factory",  # the tz database entry for "not configured"
    "../../etc/passwd",
    " UTC",
    "UTC\x00",
    "UTC'; DROP TABLE x--",
    "America/New_York' OR '1'='1",
    "UTС",  # a Cyrillic letter
    "A" * 10_240,
    5,
    True,
    ["UTC"],
    {"a": "b"},
]


def _resolve(**overrides: Any) -> TemporalSemantics:
    return resolve_temporal_semantics(
        **{
            "dataset_zone_name": None,
            "deployment_default": None,
            "engine_supports_bucketing": True,
            "feature_enabled": True,
            **overrides,
        }
    )


@pytest.mark.parametrize("name", ["UTC", "Asia/Kolkata", "America/New_York"])
def test_parse_zone_accepts_iana_names(name: str) -> None:
    assert parse_zone(name) == ZoneInfo(name)


@pytest.mark.parametrize("name", [None, "", *UNUSABLE_ZONES])
def test_parse_zone_rejects_everything_else_without_raising(name: Any) -> None:
    assert parse_zone(name) is None


def test_the_zone_of_the_server_is_not_a_zone_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Debian lists ``localtime``, a link to ``/etc/localtime``, in the tz database."""
    monkeypatch.setattr(f"{MODULE}.available_timezones", lambda: {"localtime", "UTC"})
    monkeypatch.setattr(f"{MODULE}.ZoneInfo", lambda name: ZoneInfo("Asia/Tokyo"))
    _zone_names.cache_clear()
    try:
        assert parse_zone("localtime") is None
        assert parse_zone("UTC") is not None
    finally:
        _zone_names.cache_clear()


@pytest.mark.parametrize("enabled", [False, True])
def test_names_the_system_can_load_keep_working_with_the_flag_off(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """``Factory`` loads on every system, and is not the name of a zone."""
    monkeypatch.setattr(
        "superset.extensions.feature_flag_manager.is_feature_enabled",
        lambda flag: enabled,
    )
    assert (parse_dataset_zone("Factory") is None) is enabled
    assert parse_dataset_zone("Asia/Tokyo") == ZoneInfo("Asia/Tokyo")
    for name in (None, "", "America", "Not/AZone", "../../etc/passwd", 5):
        assert parse_dataset_zone(name) is None


@pytest.mark.parametrize(
    "dataset,default,zone,source",
    [
        ("Asia/Tokyo", "America/New_York", "Asia/Tokyo", ZoneSource.DATASET),
        ("UTC", "America/New_York", "UTC", ZoneSource.DATASET),
        (None, "America/New_York", "America/New_York", ZoneSource.DEPLOYMENT),
        # Only a dataset that says nothing inherits the default.
        ("", "America/New_York", None, ZoneSource.NONE),
        ("Not/AZone", "Asia/Tokyo", None, ZoneSource.NONE),
        ("Not/AZone", None, None, ZoneSource.NONE),
        (None, None, None, ZoneSource.NONE),
    ],
)
def test_resolution_order(
    dataset: str | None, default: str | None, zone: str | None, source: ZoneSource
) -> None:
    semantics = _resolve(dataset_zone_name=dataset, deployment_default=default)
    assert semantics.zone_name == zone
    assert semantics.zone == (ZoneInfo(zone) if zone else None)
    assert semantics.source is source
    assert semantics.is_unchanged is (zone is None)


@pytest.mark.parametrize("name", UNUSABLE_ZONES)
def test_an_unusable_zone_is_ignored_and_logged_on_one_line(
    name: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _warn_unusable_zone.cache_clear()
    semantics = _resolve(dataset_zone_name=name, offset_hours=3)
    # A chart resolves its zone many times.
    _resolve(dataset_zone_name=name)
    assert len(caplog.records) == 1
    assert semantics.is_unchanged
    assert semantics.offset_hours == 3
    assert repr(name)[:20] in caplog.text
    assert "\x00" not in caplog.text


def test_flag_off_resolves_no_zone_and_keeps_the_offset() -> None:
    semantics = _resolve(
        dataset_zone_name="Asia/Tokyo",
        deployment_default="America/New_York",
        offset_hours=-4,
        feature_enabled=False,
    )
    assert semantics == _resolve(offset_hours=-4)
    assert semantics.is_unchanged
    assert semantics.offset_hours == -4


@pytest.mark.parametrize(
    "dataset,default,supported,refuses,zone",
    [
        ("Asia/Tokyo", None, False, True, "Asia/Tokyo"),
        ("Asia/Tokyo", "Europe/Paris", False, True, "Asia/Tokyo"),
        (None, "Asia/Tokyo", False, False, None),
        ("Asia/Tokyo", None, True, False, "Asia/Tokyo"),
        (None, "Asia/Tokyo", True, False, "Asia/Tokyo"),
        # Every engine can bucket in UTC.
        ("UTC", "Asia/Tokyo", False, False, "UTC"),
        (None, "UTC", False, False, "UTC"),
        (None, None, False, False, None),
    ],
)
def test_an_engine_without_support_fails_only_a_zone_chosen_for_the_dataset(
    dataset: str | None,
    default: str | None,
    supported: bool,
    refuses: bool,
    zone: str | None,
) -> None:
    semantics = _resolve(
        dataset_zone_name=dataset,
        deployment_default=default,
        engine_supports_bucketing=supported,
    )
    assert semantics.refuses_buckets is refuses
    # An inherited zone would select local days there and group them by UTC days.
    assert semantics.zone_name == zone


def test_cache_key_differs_for_everything_that_changes_a_result() -> None:
    variants = [
        _resolve(),
        _resolve(offset_hours=1),
        _resolve(dataset_zone_name="UTC"),
        _resolve(dataset_zone_name="Asia/Tokyo"),
        _resolve(deployment_default="Asia/Tokyo"),
        _resolve(dataset_zone_name="Asia/Tokyo", engine_supports_bucketing=False),
    ]
    assert len({variant.cache_key_parts() for variant in variants}) == len(variants)


def test_cache_key_differs_between_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    semantics = _resolve(dataset_zone_name="Asia/Tokyo")
    before = semantics.cache_key_parts()
    monkeypatch.setattr(f"{MODULE}.SEMANTICS_VERSION", -1)
    assert semantics.cache_key_parts() != before


@pytest.mark.parametrize(
    "name,expected",
    [
        ("UTC", True),
        ("Etc/UTC", True),
        ("GMT", True),
        ("Africa/Sao_Tome", False),  # at +01:00 in 2018
        ("Europe/London", False),  # at +00:00 in winter only
        ("Antarctica/Troll", False),
        ("Asia/Kolkata", False),
        ("Not/AZone", False),
        ("", False),
        (None, False),
    ],
)
def test_zone_needs_no_conversion(name: str | None, expected: bool) -> None:
    assert zone_needs_no_conversion(name) is expected


def test_explicit_utc_is_a_choice_and_not_an_unset_zone() -> None:
    semantics = _resolve(
        dataset_zone_name="UTC", deployment_default="Asia/Tokyo", offset_hours=5
    )
    assert semantics.needs_no_conversion
    assert not semantics.is_unchanged
    assert not _resolve().needs_no_conversion


@pytest.mark.parametrize(
    ("zone", "edge"),
    [
        ("Asia/Kolkata", datetime(9999, 12, 31, 23, 59, 59)),
        ("Europe/Berlin", datetime(9999, 12, 31, 23, 59, 59)),
        ("America/New_York", datetime(1, 1, 1)),
    ],
)
def test_a_date_at_the_edge_of_the_calendar_is_kept(zone: str, edge: datetime) -> None:
    """9999-12-31 often stands for "no end". It has no local time in some zones."""
    noon = datetime(2026, 1, 1, 12)
    local = noon.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone))
    values = [edge, noon, None]
    expected = [edge, local.replace(tzinfo=None)]
    for aware in (False, True):
        series = pd.Series(values, dtype="datetime64[us]")
        shown = series_to_local(
            series.dt.tz_localize("UTC") if aware else series, ZoneInfo(zone)
        )
        assert shown.iloc[:2].tolist() == expected
        assert pd.isna(shown.iloc[2])
        instants = series_to_local(series, ZoneInfo(zone), keep_offset=True)
        assert str(instants.dt.tz) == zone
        assert [v.replace(tzinfo=None) for v in instants.iloc[:2]] == expected
    for wrap in (lambda v: v, pd.Timestamp):
        assert [utc_to_local(wrap(v), ZoneInfo(zone)) for v in values[:2]] == expected


@pytest.mark.parametrize(
    ("zone", "value", "text"),
    [
        # No local time, so it is the stored UTC time and +01:00 would be wrong.
        ("Europe/Berlin", datetime(9999, 12, 31, 23), "9999-12-31 23:00:00"),
        ("America/New_York", datetime(1, 1, 1, 2), "0001-01-01 02:00:00"),
        ("Europe/Berlin", datetime(9999, 12, 31), "9999-12-31 01:00:00+01:00"),
        ("America/New_York", datetime(9999, 12, 31), "9999-12-30 19:00:00-05:00"),
    ],
)
def test_a_time_kept_in_utc_is_written_without_an_offset(
    zone: str, value: datetime, text: str
) -> None:
    """Also after ``series_to_local`` gave it the zone of its column."""
    tz = ZoneInfo(zone)
    series = pd.Series([value], dtype="datetime64[us]")
    kept = series_to_local(series, tz, keep_offset=True).iloc[0]
    for instant in (value, pd.Timestamp(value), kept, kept.to_pydatetime()):
        assert instant_with_offset(instant, tz) == text
