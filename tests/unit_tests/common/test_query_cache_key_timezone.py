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
"""Chart-data cache key must track the effective dataset/deployment zone."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.common.query_context_processor import (
    QueryContextProcessor,
    temporal_cache_parts,
)
from superset.utils.temporal_semantics import (
    resolve_temporal_semantics,
    TemporalSemantics,
)

AXIS = {"sqlExpression": "ts", "label": "When", "timeGrain": "PT1H"}
MODULE = "superset.common.query_context_processor"


class FakeDatasource:
    flag = False
    default: str | None = None
    uid = "1__table"
    changed_on = datetime(2026, 1, 1)
    offset = 0

    def __init__(self, zone: str | None = None) -> None:
        self._zone = zone

    @property
    def temporal_semantics(self) -> TemporalSemantics:
        return resolve_temporal_semantics(
            dataset_zone_name=self._zone,
            deployment_default=self.default,
            engine_supports_bucketing=True,
            feature_enabled=self.flag,
        )

    def get_dataset_timezone(self) -> str | None:
        return self._zone

    def get_extra_cache_keys(self, query_obj: Any) -> list[Any]:
        return []


def _key(
    ds: FakeDatasource,
    *,
    flag: bool,
    default: str | None = None,
    filters: list[dict[str, Any]] | None = None,
) -> str | None:
    query_obj = MagicMock()
    query_obj.filter = filters or []
    query_obj.columns = [AXIS]
    query_obj.annotation_layers = None
    query_obj.to_dict.return_value = {}
    query_obj.cache_key.side_effect = lambda **kw: repr(sorted(kw.items(), key=str))
    processor = MagicMock()
    processor._qc_datasource = ds
    ds.flag, ds.default = flag, default
    with (
        patch(f"{MODULE}.security_manager", new=MagicMock()) as sm,
        patch(
            "superset.extensions.feature_flag_manager.is_feature_enabled",
            return_value=flag,
        ),
    ):
        sm.get_rls_cache_key.return_value = []
        return QueryContextProcessor.query_cache_key(processor, query_obj)


def test_no_zone_flag_off_adds_nothing() -> None:
    """Byte-identical to today: the key receives no extra argument at all."""
    ds = FakeDatasource("Asia/Tokyo")
    ds.default = "Europe/Berlin"
    # Even a zone on the row and a deployment default are inert when off.
    assert temporal_cache_parts(ds) is None

    key = _key(FakeDatasource(), flag=False)
    assert key is not None
    assert "temporal_semantics" not in key
    # The exact kwargs passed to QueryObject.cache_key are what hashing sees.
    buckets = [{"col": "When", "op": "IN", "val": [0], "grain": "PT1H"}]
    for filters in ([], buckets):
        assert _key(FakeDatasource(), flag=False, filters=filters) == _key(
            FakeDatasource("Asia/Tokyo"), flag=False, filters=filters
        )


@pytest.mark.parametrize("name", ["Not/AZone", "Factory"])
def test_a_name_that_is_ignored_has_its_own_results(name: str) -> None:
    """The Hours offset moves the time buckets of its dataset with the flag on only."""
    off = _key(FakeDatasource(name), flag=False)
    assert off == _key(FakeDatasource(), flag=False)
    assert _key(FakeDatasource(name), flag=True) != off
    assert _key(FakeDatasource(""), flag=True) == off


def test_flag_on_but_no_zone_is_unchanged() -> None:
    """Flag on with nothing resolved behaves as today, so keys must not move."""
    assert _key(FakeDatasource(), flag=True) == _key(FakeDatasource(), flag=False)


def test_two_datasets_with_different_zones_differ() -> None:
    assert _key(FakeDatasource("Europe/Berlin"), flag=True) != _key(
        FakeDatasource("America/New_York"), flag=True
    )


def test_same_dataset_is_stable_across_calls() -> None:
    assert _key(FakeDatasource("Europe/Berlin"), flag=True) == _key(
        FakeDatasource("Europe/Berlin"), flag=True
    )


def test_flag_flip_changes_key_and_rollback_restores_it() -> None:
    on = _key(FakeDatasource("Europe/Berlin"), flag=True)
    off = _key(FakeDatasource("Europe/Berlin"), flag=False)
    assert on != off
    # Rolling back reads the pre-feature entry again.
    assert off == _key(FakeDatasource(), flag=False)


def test_deployment_default_change_changes_key() -> None:
    """The default lives in config; no row moves, so only the key can notice."""
    ds = FakeDatasource()
    none = _key(ds, flag=True)
    berlin = _key(ds, flag=True, default="Europe/Berlin")
    tokyo = _key(ds, flag=True, default="Asia/Tokyo")
    assert len({none, berlin, tokyo}) == 3


def test_dataset_override_beats_default_in_key() -> None:
    a = _key(FakeDatasource("Asia/Tokyo"), flag=True, default="Europe/Berlin")
    b = _key(FakeDatasource("Asia/Tokyo"), flag=True, default="America/Chicago")
    assert a == b


def test_a_datasource_without_time_zones_adds_nothing() -> None:
    """A semantic view, which no deployment default applies to."""
    assert temporal_cache_parts(SimpleNamespace(offset=0)) is None
