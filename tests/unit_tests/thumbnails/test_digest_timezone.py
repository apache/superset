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
"""Thumbnail digests must track the effective timezone of every datasource."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.common.query_context_processor import QueryContextProcessor
from superset.semantic_layers.access import SemanticLayersDisabledError
from superset.tasks.types import ExecutorType
from superset.thumbnails import digest as digest_module
from superset.utils.temporal_semantics import (
    resolve_temporal_semantics,
    TemporalSemantics,
)


class Ds:
    flag = False
    default: str | None = None

    def __init__(self, id_: int, zone: str | None = None) -> None:
        self.id = id_
        self.offset = 0
        self._zone = zone
        self.is_rls_supported = False

    def get_dataset_timezone(self) -> str | None:
        return self._zone

    @property
    def temporal_semantics(self) -> TemporalSemantics:
        return resolve_temporal_semantics(
            dataset_zone_name=self._zone,
            deployment_default=self.default,
            engine_supports_bucketing=True,
            feature_enabled=self.flag,
        )


def _chart(ds: Ds, params: str = '{"a": 1}') -> Any:
    return SimpleNamespace(id=1, params=params, table=ds)


def _dash(*datasources: Ds, slices: Any = ()) -> Any:
    return SimpleNamespace(
        id=1,
        charts=[],
        position_json="{}",
        css="",
        json_metadata="{}",
        datasources=set(datasources),
        slices=slices,
    )


def _digest(fn: Any, obj: Any, *, flag: bool, default: str | None = None) -> Any:
    with (
        patch.object(
            digest_module,
            "_get_thumbnail_executor",
            return_value=(ExecutorType.FIXED_USER, "admin"),
        ),
        patch.object(digest_module, "app") as app,
        patch.object(digest_module, "security_manager") as sm,
        patch.object(digest_module, "is_feature_enabled", return_value=flag),
        patch(
            "superset.extensions.feature_flag_manager.is_feature_enabled",
            return_value=flag,
        ),
        patch.object(Ds, "flag", flag),
        patch.object(Ds, "default", default),
    ):
        app.config = {
            "THUMBNAIL_CHART_DIGEST_FUNC": None,
            "THUMBNAIL_DASHBOARD_DIGEST_FUNC": None,
        }
        sm.get_current_guest_user_if_guest.return_value = None
        sm.find_user.return_value = None
        return fn(obj)


def test_chart_digest_unchanged_without_zone() -> None:
    off = _digest(
        digest_module.get_chart_digest, _chart(Ds(1, "Asia/Tokyo")), flag=False
    )
    none = _digest(digest_module.get_chart_digest, _chart(Ds(1)), flag=True)
    plain = _digest(digest_module.get_chart_digest, _chart(Ds(1)), flag=False)
    assert off == none == plain


def test_chart_digest_changes_with_zone_flag_and_default() -> None:
    f = digest_module.get_chart_digest
    base = _digest(f, _chart(Ds(1)), flag=False)
    berlin = _digest(f, _chart(Ds(1, "Europe/Berlin")), flag=True)
    ny = _digest(f, _chart(Ds(1, "America/New_York")), flag=True)
    assert len({base, berlin, ny}) == 3
    assert berlin == _digest(f, _chart(Ds(1, "Europe/Berlin")), flag=True)
    # Rollback restores the pre-feature digest.
    assert base == _digest(f, _chart(Ds(1, "Europe/Berlin")), flag=False)
    # Deployment default (config only) moves the digest.
    assert _digest(f, _chart(Ds(1)), flag=True, default="Asia/Tokyo") != base


def test_digests_change_for_a_name_that_is_ignored_with_the_flag_on() -> None:
    chart, plain = _chart(Ds(1, "Not/AZone")), _chart(Ds(1))
    chart_digest = digest_module.get_chart_digest
    dashboard_digest = digest_module.get_dashboard_digest
    for flag in (False, True):
        assert flag is (
            _digest(chart_digest, chart, flag=flag)
            != _digest(chart_digest, plain, flag=False)
        )
        assert flag is (
            _digest(dashboard_digest, _dash(chart.table), flag=flag)
            != _digest(dashboard_digest, _dash(plain.table), flag=False)
        )


@pytest.mark.parametrize("saved_context", [True, False])
def test_a_disabled_semantic_annotation_does_not_fail_the_digest(
    app_context: None, saved_context: bool
) -> None:
    """The thumbnail is part of the chart list, which must load for other charts."""
    source = SimpleNamespace(
        query_context='{"datasource": {"type": "semantic_view", "id": 3}}',
        resolved_datasource=None,
    )
    if not saved_context:
        source.query_context = None
    host = _chart(
        Ds(1, "Asia/Tokyo"),
        '{"annotation_layers": [{"sourceType": "table", "value": 7}]}',
    )
    find = "superset.common.query_context_processor.ChartDAO.find_by_id"
    with (
        patch(find, return_value=source),
        patch(
            "superset.daos.datasource.is_semantic_layers_enabled", return_value=False
        ),
    ):
        digest = _digest(digest_module.get_chart_digest, host, flag=True)
        dashboard = _dash(host.table, slices=[host])
        assert _digest(digest_module.get_dashboard_digest, dashboard, flag=True)
        if saved_context:
            # A query for the annotation is still refused.
            with pytest.raises(SemanticLayersDisabledError):
                QueryContextProcessor._annotation_source_datasource(7)
    assert digest == _digest(
        digest_module.get_chart_digest, _chart(host.table, host.params), flag=True
    )


def test_digests_follow_the_zone_of_an_annotating_chart() -> None:
    """The host has its own zone, so only the annotation inherits the default."""
    host = _chart(
        Ds(1, "Asia/Tokyo"),
        """{"annotation_layers": [
            {"sourceType": "table", "value": 7},
            {"sourceType": "NATIVE", "value": 8}
        ]}""",
    )
    with patch.object(
        QueryContextProcessor, "_annotation_source_datasource", return_value=Ds(2)
    ) as find:
        for digest, model in (
            (digest_module.get_chart_digest, host),
            (digest_module.get_dashboard_digest, _dash(host.table, slices=[host])),
        ):
            find.reset_mock()
            paris = _digest(digest, model, flag=True, default="Europe/Paris")
            berlin = _digest(digest, model, flag=True, default="Europe/Berlin")
            assert paris != berlin
            # An annotation layer of its own (NATIVE) has no dataset.
            assert [call.args for call in find.call_args_list] == [(7,), (7,)]
            # One digest for every user, whatever they can access.
            assert find.call_args.kwargs == {"skip_base_filter": True}
            find.reset_mock()
            _digest(digest, model, flag=False)
            find.assert_not_called()


@pytest.mark.parametrize(
    "params", ["", "not json", "[]", '{"annotation_layers": [1]}', "null"]
)
def test_unreadable_annotation_layers_do_not_fail_the_digest(params: str) -> None:
    chart = _chart(Ds(1, "Asia/Tokyo"), params)
    assert _digest(digest_module.get_chart_digest, chart, flag=True)


def test_dashboard_digest_unchanged_without_zone() -> None:
    f = digest_module.get_dashboard_digest
    assert _digest(f, _dash(Ds(1), Ds(2)), flag=True) == _digest(
        f, _dash(Ds(1), Ds(2, "Asia/Tokyo")), flag=False
    )


def test_dashboard_digest_changes_when_any_datasource_zone_changes() -> None:
    f = digest_module.get_dashboard_digest
    base = _digest(f, _dash(Ds(1, "Europe/Berlin"), Ds(2, "Asia/Tokyo")), flag=True)
    first = _digest(f, _dash(Ds(1, "Europe/Paris"), Ds(2, "Asia/Tokyo")), flag=True)
    second = _digest(f, _dash(Ds(1, "Europe/Berlin"), Ds(2, "Asia/Seoul")), flag=True)
    assert len({base, first, second}) == 3
    # Stable for the same input; independent of set iteration order.
    assert base == _digest(
        f, _dash(Ds(2, "Asia/Tokyo"), Ds(1, "Europe/Berlin")), flag=True
    )


def test_dashboard_digest_includes_zone_free_dataset_becoming_zoned() -> None:
    f = digest_module.get_dashboard_digest
    assert _digest(f, _dash(Ds(1, "Europe/Berlin"), Ds(2)), flag=True) != _digest(
        f, _dash(Ds(1, "Europe/Berlin"), Ds(2, "Asia/Tokyo")), flag=True
    )


def test_custom_digest_hook_bypasses_timezone() -> None:
    """Documented limit: a deployment's own digest func must add the zone."""
    hook = MagicMock(return_value="custom")
    with (
        patch.object(
            digest_module,
            "_get_thumbnail_executor",
            return_value=(ExecutorType.FIXED_USER, "admin"),
        ),
        patch.object(digest_module, "app") as app,
    ):
        app.config = {"THUMBNAIL_CHART_DIGEST_FUNC": hook}
        assert digest_module.get_chart_digest(_chart(Ds(1, "Asia/Tokyo"))) == "custom"
