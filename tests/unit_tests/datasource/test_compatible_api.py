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

"""Compatibility API preserves semantic provider identities before caching."""

from typing import Any, NamedTuple
from unittest.mock import MagicMock
from uuid import uuid4

import pyarrow as pa
import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from superset_core.semantic_layers.errors import SemanticQueryRejectedError
from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    GrainDefault,
    Grains,
    Metric,
)
from superset_core.semantic_layers.view import CompatibilityEvidence
from werkzeug.test import TestResponse

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import QueryObjectValidationError, SupersetSecurityException
from superset.semantic_layers.dimension_resolution import GrainSelectionError
from superset.semantic_layers.execution import SemanticBindingMemo
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.utils import json
from superset.utils.cache import ONE_YEAR


@pytest.mark.parametrize("ambiguous", [False, True])
def test_compatible_endpoint_resolves_semantic_variants(
    app: Flask,
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    ambiguous: bool,
) -> None:
    """The public endpoint uses the real model resolver on cache misses."""
    mocker.patch.dict(
        app.config, {"SEMANTIC_LAYER_CACHE_NAMESPACE": "compatible-endpoint-tests"}
    )
    raw: Dimension = Dimension(
        "raw",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY, Grains.MONTH}),
    )
    month: Dimension = Dimension(
        "month", "event_time", pa.timestamp("us"), grains=frozenset({Grains.MONTH})
    )
    other: Dimension = Dimension(
        "other-month",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.MONTH}),
    )
    metric: Metric = Metric("count", "count", pa.int64(), "COUNT(*)")
    provider: MagicMock = MagicMock()
    provider.get_compatibility_evidence.return_value = None
    provider.uid.return_value = "semantic-view-73"
    provider.get_metrics.return_value = {metric}
    provider.get_dimensions.return_value = [raw, other] if ambiguous else [raw]
    provider.get_compatible_metrics.return_value = {metric}
    provider.get_compatible_dimensions.return_value = {month}
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid4(), name="events-layer", type="test", cache_version=0
    )
    view: SemanticView = SemanticView(
        id=73, name="events", semantic_layer=layer, configuration="{}"
    )
    # `implementation` is a plain (non-settable) property that resolves through
    # `SemanticBindingMemo`, not a `cached_property` instance attributes can
    # override directly -- stub the binding step itself instead.
    mocker.patch.object(
        SemanticBindingMemo,
        "bind",
        return_value=(
            MagicMock(get_semantic_view=MagicMock(return_value=provider)),
            {},
        ),
    )
    mocker.patch(
        "superset.datasource.api.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(SemanticView, "raise_for_access")
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={"selected_metrics": ["count"], "selected_dimensions": ["event_time"]},
    )
    if ambiguous:
        assert response.status_code == 400
        assert response.json is not None
        assert "ambiguous" in response.json["message"]
        provider.get_compatible_metrics.assert_not_called()
        provider.get_compatible_dimensions.assert_not_called()
        cache.set.assert_not_called()
    else:
        assert response.status_code == 200
        assert response.json is not None
        assert response.json["result"] == {
            "compatible_metrics": ["count"],
            "compatible_dimensions": ["event_time"],
            "dimension_support": {
                "event_time": {
                    "grains": ["P1M"],
                    "grain_options": month.grain_options,
                    "allows_default_grain": True,
                    "omitted_grain": "native",
                    "ungrained_filter": "native",
                }
            },
        }
        provider.get_compatible_metrics.assert_called_once_with(
            {metric}, {DimensionSelection(raw)}
        )
        provider.get_compatible_dimensions.assert_called_once_with(
            {metric}, {DimensionSelection(raw)}
        )
        cache.set.assert_called_once()
        assert cache.get.call_args.args[0].startswith("compatible:v5:")
        entry: dict[str, Any] = cache.set.call_args.args[1]
        cache.get.return_value = entry
        entry["dimension_support"]["event_time"]["grain_options"] = None
        provider.get_compatible_dimensions.return_value = {
            Dimension("raw", "event_time", pa.timestamp("us"))
        }
        fresh: TestResponse = client.post(
            "/api/v1/datasource/semantic_view/73/compatible",
            json={"selected_metrics": ["count"], "selected_dimensions": ["event_time"]},
        )
        assert fresh.json is not None
        assert (
            fresh.json["result"]["dimension_support"]["event_time"]["grain_options"]
            == []
        )
        assert provider.get_compatible_dimensions.call_count == 2


@pytest.mark.parametrize("grain", [None, "P1D", "P1M"])
def test_explicit_grain_cache_identity_and_live_validation(
    client: FlaskClient, full_api_access: None, mocker: MockerFixture, grain: str | None
) -> None:
    provider: MagicMock = MagicMock()
    provider.get_compatibility_evidence.return_value = None
    dimension: Dimension = Dimension(
        "time", "time", pa.timestamp("us"), grains=frozenset({Grains.DAY, Grains.MONTH})
    )
    provider.get_dimensions.return_value = {dimension}
    provider.get_metrics.return_value = set()
    provider.uid.return_value = "same-view"
    provider.get_compatible_metrics.return_value = set()
    provider.get_compatible_dimensions.return_value = {dimension}
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid4(), name="layer", type="test", cache_version=0
    )
    view: SemanticView = SemanticView(
        id=73, name="saved", semantic_layer=layer, configuration="{}"
    )
    mocker.patch.object(
        SemanticBindingMemo,
        "bind",
        return_value=(
            MagicMock(get_semantic_view=MagicMock(return_value=provider)),
            {},
        ),
    )
    mocker.patch(
        "superset.datasource.api.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(SemanticView, "raise_for_access")
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    keys: set[str] = set()
    representation: str | None
    for representation in [None, "P1D", "P1M"]:
        response: TestResponse = client.post(
            "/api/v1/datasource/semantic_view/73/compatible",
            json={
                "selected_dimensions": ["time"],
                "dimension_grains": {"time": representation},
            },
        )
        assert response.status_code == 200
        keys.add(cache.get.call_args.args[0])
    assert len(keys) == 3
    cache.get.reset_mock()
    provider.get_dimensions.return_value = {
        Dimension(
            "time",
            "time",
            pa.timestamp("us"),
            allows_default_grain=False,
            grains=frozenset({Grains.DAY}),
            omitted_grain=Grains.DAY,
            ungrained_filter=Grains.DAY,
        )
    }
    response = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={
            "selected_dimensions": ["time"],
            "dimension_grains": {"time": grain},
        },
    )
    assert response.status_code == (200 if grain == "P1D" else 400)
    if grain != "P1D":
        cache.get.assert_not_called()


@pytest.mark.parametrize("failure", ["metadata", "provider"])
def test_compatible_reports_recovery_and_selection_errors(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    failure: str,
) -> None:
    from superset_core.semantic_layers.errors import SemanticViewConfigurationError

    layer: SemanticLayer = SemanticLayer(
        uuid=uuid4(), name="layer", type="test", cache_version=0
    )
    view: SemanticView = SemanticView(
        id=73, name="saved", semantic_layer=layer, configuration="{}"
    )
    provider: MagicMock = MagicMock()
    provider.get_compatibility_evidence.return_value = None
    dimension: Dimension = Dimension(
        "time",
        "time",
        pa.timestamp("us"),
        grains=frozenset({Grains.MONTH}),
        allows_default_grain=False,
        omitted_grain=GrainDefault.REJECT,
        ungrained_filter=GrainDefault.REJECT,
    )
    provider.get_dimensions.return_value = {dimension}
    provider.get_metrics.return_value = set()
    provider.uid.return_value = "compatible-error-test"
    binding: MagicMock = MagicMock(get_semantic_view=MagicMock(return_value=provider))
    if failure == "metadata":
        binding.get_semantic_view.side_effect = SemanticViewConfigurationError()
    if failure == "provider":
        provider.get_compatible_metrics.side_effect = QueryObjectValidationError(
            "provider-private-detail"
        )
    mocker.patch.object(SemanticBindingMemo, "bind", return_value=(binding, {}))
    mocker.patch(
        "superset.datasource.api.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(SemanticView, "raise_for_access")
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={
            "selected_dimensions": ["time"],
            **({"dimension_grains": {"time": "P1M"}} if failure == "provider" else {}),
        },
    )
    assert response.status_code == (422 if failure == "metadata" else 400)
    assert response.json is not None
    if failure == "metadata":
        assert response.json["error_type"] == "SemanticViewConfigurationError"
        assert response.json["recovery"]["id"] == 73
        assert "Re-select fields" in response.json["message"]
    else:
        assert "provider-private-detail" not in response.get_data(as_text=True)
    cache.set.assert_not_called()


def test_compatible_access_denial_does_not_bind_provider_or_read_cache(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    view: SemanticView = SemanticView(id=73, name="restricted")
    mocker.patch(
        "superset.datasource.api.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(
        SemanticView,
        "raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="Forbidden",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    )
    binding: MagicMock = mocker.patch.object(SemanticBindingMemo, "bind")
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible", json={}
    )
    assert response.status_code == 403
    binding.assert_not_called()
    cache.get.assert_not_called()
    cache.set.assert_not_called()


@pytest.fixture
def evidence_provider(
    mocker: MockerFixture,
) -> tuple[MagicMock, MagicMock, SemanticView]:
    """Exercise the real endpoint and model, with only provider/cache IO stubbed."""
    provider: MagicMock = MagicMock()
    provider.uid.return_value = "evidence-view"
    provider.get_metrics.return_value = {Metric("m", "m", pa.int64(), "COUNT(*)")}
    provider.get_dimensions.return_value = {Dimension("d", "d", pa.string())}
    provider.get_compatible_metrics.return_value = set()
    provider.get_compatible_dimensions.return_value = set()
    provider.get_compatibility_evidence.return_value = CompatibilityEvidence(
        "known", 2000
    )
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid4(),
        name="evidence",
        type="test",
        cache_version=0,
    )
    view: SemanticView = SemanticView(
        id=73,
        name="evidence",
        semantic_layer=layer,
        configuration="{}",
    )
    mocker.patch.object(
        SemanticBindingMemo,
        "bind",
        return_value=(
            MagicMock(get_semantic_view=MagicMock(return_value=provider)),
            {},
        ),
    )
    mocker.patch(
        "superset.datasource.api.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(SemanticView, "raise_for_access")
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    # On a real clock, a stalled worker outlives the evidence and the endpoint
    # reports it as "unknown".
    mocker.patch("superset.datasource.api.time.monotonic", return_value=5000.0)
    return provider, cache, view


@pytest.mark.parametrize("quality", ["known", "partial", "unknown"])
def test_evidence_quality_and_unknown_are_not_negative_proof(
    client: FlaskClient,
    full_api_access: None,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
    quality: str,
) -> None:
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    provider, cache, view = evidence_provider
    provider.get_compatibility_evidence.return_value = CompatibilityEvidence(
        quality, 2000
    )
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={},
    )
    assert response.status_code == 200
    result: dict[str, Any] = response.json["result"]
    evidence: dict[str, Any] = result["compatibility_evidence"]
    assert evidence["quality"] == quality
    assert evidence["metadata_generation"] == view.metadata_generation
    assert evidence["format_version"] == 1
    if quality == "unknown":
        assert result["compatible_metrics"] == ["m"]
        assert result["compatible_dimensions"] == ["d"]
        assert result["dimension_support"] == {}  # no invented grain permission
        assert evidence["valid_for_ms"] == 0
        cache.set.assert_not_called()
    else:
        assert 0 < evidence["valid_for_ms"] <= 2000
        assert result["compatible_metrics"] == []  # verified empty is meaningful
        cache.set.assert_called_once()
        assert cache.set.call_args.args[0].startswith("compatible:v5:")


@pytest.mark.parametrize(
    ("warm", "current", "served"),
    [
        ("known", CompatibilityEvidence("known", 5_000), "hit"),
        ("known", CompatibilityEvidence("known", 1_000), "hit"),
        ("partial", CompatibilityEvidence("partial", 5_000), "hit"),
        ("known", CompatibilityEvidence("unknown", 5_000), "miss"),
        # Same generation, different quality: the warm exclusions are not reused.
        ("known", CompatibilityEvidence("partial", 5_000), "miss"),
        ("partial", CompatibilityEvidence("known", 5_000), "miss"),
    ],
)
def test_cache_hit_is_bounded_by_current_evidence(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
    warm: str,
    current: CompatibilityEvidence,
    served: str,
) -> None:
    """Warm guidance cannot outlive or override the provider's current evidence."""
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    provider, cache, view = evidence_provider
    mocker.patch("superset.datasource.api.time.time", return_value=100.0)
    provider.get_compatibility_evidence.return_value = CompatibilityEvidence(
        warm, 60_000
    )
    client.post("/api/v1/datasource/semantic_view/73/compatible", json={})
    assert 59 <= cache.set.call_args.kwargs["timeout"] <= 60
    cache.get.return_value = json.loads(json.dumps(cache.set.call_args.args[1]))
    provider.get_compatibility_evidence.return_value = current
    # The live projection now differs from the warm one, so a hit is visible.
    provider.get_compatible_metrics.return_value = set(provider.get_metrics())
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible", json={}
    )
    assert response.status_code == 200
    assert response.json is not None
    evidence: dict[str, Any] = response.json["result"]["compatibility_evidence"]
    assert evidence["quality"] == current.quality
    assert response.json["result"]["compatible_metrics"] == (
        [] if served == "hit" else ["m"]
    )
    if served == "hit":
        assert provider.get_compatible_metrics.call_count == 1
        assert 0 < evidence["valid_for_ms"] <= current.valid_for_ms
    elif current.quality == "unknown":
        # Unknown evidence lists every metric without asking the provider.
        assert provider.get_compatible_metrics.call_count == 1
    else:
        assert provider.get_compatible_metrics.call_count == 2


@pytest.mark.parametrize(
    "cache_timeout,expected", [(300, 300), (0, ONE_YEAR)], ids=["finite", "zero"]
)
def test_large_evidence_lifetime_is_bounded_by_cache_timeout(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
    cache_timeout: int,
    expected: int,
) -> None:
    """A provider's integer lifetime cannot overflow cache timestamp arithmetic."""
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    provider, cache, view = evidence_provider
    view.cache_timeout = cache_timeout
    mocker.patch("superset.datasource.api.time.time", return_value=100.0)
    provider.get_compatibility_evidence.return_value = CompatibilityEvidence(
        "known", 10**400
    )
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible", json={}
    )
    assert response.status_code == 200
    assert response.json is not None
    assert response.json["result"]["compatibility_evidence"]["quality"] == "known"
    assert cache.set.call_args.kwargs["timeout"] == expected
    assert cache.set.call_args.args[1]["_expires_at"] == 100.0 + expected


def test_serialized_cache_does_not_renew_lifetime(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
) -> None:
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    provider, cache, view = evidence_provider
    clock: MagicMock = mocker.patch(
        "superset.datasource.api.time.time", return_value=100.0
    )
    client.post("/api/v1/datasource/semantic_view/73/compatible", json={})
    cached: dict[str, Any] = json.loads(json.dumps(cache.set.call_args.args[1]))
    cache.get.return_value = cached
    clock.return_value = 101.0
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible", json={}
    )
    assert 0 < response.json["result"]["compatibility_evidence"]["valid_for_ms"] <= 1000
    assert provider.get_compatible_metrics.call_count == 1
    assert "_expires_at" not in response.json["result"]
    # Even an unexpired payload placed under the wrong generation key is ignored.
    cached["compatibility_evidence"]["metadata_generation"] = "different"
    client.post("/api/v1/datasource/semantic_view/73/compatible", json={})
    assert provider.get_compatible_metrics.call_count == 2
    clock.return_value = 103.0
    provider.get_compatibility_evidence.return_value = CompatibilityEvidence(
        "unknown", 0
    )
    response = client.post("/api/v1/datasource/semantic_view/73/compatible", json={})
    assert response.json["result"]["compatibility_evidence"]["quality"] == "unknown"
    assert response.json["result"]["compatible_metrics"] == ["m"]


def test_denied_request_never_reads_warmed_evidence(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
) -> None:
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    provider, cache, view = evidence_provider
    client.post("/api/v1/datasource/semantic_view/73/compatible", json={})
    cache.get.reset_mock()
    provider.get_compatibility_evidence.reset_mock()
    mocker.patch.object(
        SemanticView,
        "raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="denied",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            ),
        ),
    )
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible", json={}
    )
    assert response.status_code == 403
    cache.get.assert_not_called()
    provider.get_compatibility_evidence.assert_not_called()


@pytest.mark.parametrize(
    "mutation", ["expired", "rollback", "format", "malformed", "infinite"]
)
def test_unusable_cache_evidence_is_recomputed(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
    mutation: str,
) -> None:
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    provider, cache, view = evidence_provider
    clock: MagicMock = mocker.patch(
        "superset.datasource.api.time.time", return_value=100.0
    )
    client.post("/api/v1/datasource/semantic_view/73/compatible", json={})
    cached: dict[str, Any] = json.loads(json.dumps(cache.set.call_args.args[1]))
    if mutation == "expired":
        clock.return_value = 103.0
    elif mutation == "rollback":
        clock.return_value = 99.0
    elif mutation == "format":
        cached["compatibility_evidence"]["format_version"] = 0
    elif mutation == "malformed":
        cached["compatibility_evidence"] = None
    else:
        cached["_expires_at"] = float("inf")
    cache.get.return_value = cached
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible", json={}
    )
    assert response.status_code == 200
    assert provider.get_compatible_metrics.call_count == 2


def test_evidence_lifetime_spent_computing_response_is_not_reissued(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
) -> None:
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    provider, cache, view = evidence_provider
    clock: list[float] = [100.0]
    mocker.patch("superset.datasource.api.time.monotonic", side_effect=lambda: clock[0])

    def slow_projection(*args: object) -> set[Metric]:
        clock[0] += 3.0
        return set()

    provider.get_compatible_metrics.side_effect = slow_projection
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible", json={}
    )
    assert response.json["result"]["compatibility_evidence"]["quality"] == "unknown"
    assert response.json["result"]["compatible_metrics"] == ["m"]
    cache.set.assert_not_called()


def test_disabled_cache_keeps_evidence_but_never_reads_or_writes(
    client: FlaskClient,
    full_api_access: None,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
) -> None:
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    provider, cache, view = evidence_provider
    view.cache_timeout = -1
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible", json={}
    )
    assert response.json["result"]["compatibility_evidence"]["quality"] == "known"
    cache.get.assert_not_called()
    cache.set.assert_not_called()


class _RejectView(NamedTuple):
    provider: MagicMock
    cache: MagicMock
    view: SemanticView
    time: Dimension
    region: Dimension


def _reject_view(mocker: MockerFixture) -> _RejectView:
    """A saved view whose time field declares no omitted grain (REJECT)."""
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid4(), name="layer", type="test", cache_version=0
    )
    view: SemanticView = SemanticView(
        id=73, name="saved", semantic_layer=layer, configuration="{}"
    )
    time: Dimension = Dimension(
        "time",
        "time",
        pa.timestamp("us"),
        grains=frozenset({Grains.MONTH}),
        allows_default_grain=False,
        omitted_grain=GrainDefault.REJECT,
        ungrained_filter=GrainDefault.REJECT,
    )
    region: Dimension = Dimension("region", "region", pa.string())
    provider: MagicMock = MagicMock()
    provider.get_dimensions.return_value = {time, region}
    provider.get_metrics.return_value = set()
    provider.uid.return_value = "compatible-reject-test"
    provider.get_compatibility_evidence.return_value = None
    provider.get_compatible_metrics.return_value = set()
    provider.get_compatible_dimensions.return_value = {time, region}
    mocker.patch.object(
        SemanticBindingMemo,
        "bind",
        return_value=(
            MagicMock(get_semantic_view=MagicMock(return_value=provider)),
            {},
        ),
    )
    mocker.patch(
        "superset.datasource.api.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(SemanticView, "raise_for_access")
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    return _RejectView(provider, cache, view, time, region)


@pytest.mark.parametrize("warm_cache", [False, True])
@pytest.mark.parametrize("fault_type", [RuntimeError, ValueError])
def test_evidence_fault_keeps_advisory_choices_and_grain_restrictions(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    warm_cache: bool,
    fault_type: type[Exception],
) -> None:
    """Failed evidence cannot hide members, grant grains or reuse cached guidance."""
    setup: _RejectView = _reject_view(mocker)
    setup.provider.get_metrics.return_value = {Metric("m", "m", pa.int64(), "COUNT(*)")}
    setup.provider.get_compatible_dimensions.return_value = {setup.time}
    if warm_cache:
        setup.provider.get_compatibility_evidence.return_value = CompatibilityEvidence(
            "known", 60_000
        )
        cached_response: TestResponse = client.post(
            "/api/v1/datasource/semantic_view/73/compatible",
            json={"selected_dimensions": ["time", "region"]},
        )
        assert cached_response.status_code == 200
        assert cached_response.json is not None
        assert cached_response.json["result"]["compatible_dimensions"] == ["time"]
        setup.cache.get.return_value = setup.cache.set.call_args.args[1]
        setup.cache.set.reset_mock()
        setup.provider.get_compatible_metrics.reset_mock()

    marker: str = "provider-private-evidence-detail"
    setup.provider.get_compatibility_evidence.side_effect = fault_type(marker)
    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={"selected_dimensions": ["time", "region"]},
    )

    assert response.status_code == 200
    assert response.json is not None
    assert response.json["result"]["compatibility_evidence"]["quality"] == "unknown"
    assert response.json["result"]["compatibility_evidence"]["valid_for_ms"] == 0
    assert response.json["result"]["compatible_dimensions"] == ["region", "time"]
    assert response.json["result"]["compatible_metrics"] == ["m"]
    assert response.json["result"]["dimension_support"]["time"] == {
        "grains": ["P1M"],
        "grain_options": setup.time.grain_options,
        "allows_default_grain": False,
        "omitted_grain": "reject",
        "ungrained_filter": "reject",
    }
    # Unknown evidence lists every metric, so the metrics lookup is skipped.
    setup.provider.get_compatible_metrics.assert_not_called()
    assert setup.provider.get_compatible_dimensions.call_args.args[1] == {
        DimensionSelection(setup.region)
    }
    setup.cache.set.assert_not_called()
    assert marker not in response.get_data(as_text=True)
    assert marker not in caplog.text
    assert "Semantic provider compatibility evidence unavailable" in caplog.text
    assert fault_type.__name__ in caplog.text


@pytest.mark.parametrize(
    "evidence, metrics_lookups",
    [
        (CompatibilityEvidence("unknown", 60_000), 0),
        (CompatibilityEvidence("known", 0), 0),
        (CompatibilityEvidence("partial", 0), 0),
        (RuntimeError("evidence fault"), 0),
        (CompatibilityEvidence("known", 60_000), 1),
    ],
)
def test_cold_path_skips_metrics_lookup_that_unknown_evidence_discards(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    evidence: CompatibilityEvidence | Exception,
    metrics_lookups: int,
) -> None:
    """Unknown evidence lists every metric, so the provider lookup is not made."""
    setup: _RejectView = _reject_view(mocker)
    narrowed: Metric = Metric("n", "n", pa.int64(), "SUM(x)")
    setup.provider.get_metrics.return_value = {
        Metric("m", "m", pa.int64(), "COUNT(*)"),
        narrowed,
    }
    setup.provider.get_compatible_metrics.return_value = {narrowed}
    setup.provider.get_compatible_dimensions.return_value = {setup.time}
    if isinstance(evidence, Exception):
        setup.provider.get_compatibility_evidence.side_effect = evidence
    else:
        setup.provider.get_compatibility_evidence.return_value = evidence

    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={"selected_dimensions": ["time", "region"]},
    )

    assert response.status_code == 200
    assert response.json is not None
    result: dict[str, Any] = response.json["result"]
    assert setup.provider.get_compatible_metrics.call_count == metrics_lookups
    # The dimension lookup still feeds dimension_support on every path.
    assert setup.provider.get_compatible_dimensions.call_count == 1
    assert result["dimension_support"]["time"]["grains"] == ["P1M"]
    if metrics_lookups:
        assert result["compatibility_evidence"]["quality"] == "known"
        assert result["compatible_metrics"] == ["n"]
        assert result["compatible_dimensions"] == ["time"]
    else:
        assert result["compatibility_evidence"]["quality"] == "unknown"
        assert result["compatible_metrics"] == ["m", "n"]
        assert result["compatible_dimensions"] == ["region", "time"]
        setup.cache.set.assert_not_called()


def test_compatible_skips_unpinned_reject_dimension(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Explore sends no grains, so an unpinned REJECT field cannot break narrowing."""
    setup: _RejectView = _reject_view(mocker)
    provider: MagicMock = setup.provider

    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={"selected_dimensions": ["time", "region"]},
    )

    assert response.status_code == 200
    assert response.json is not None
    assert response.json["result"]["compatible_dimensions"] == ["region", "time"]
    for lookup in (provider.get_compatible_metrics, provider.get_compatible_dimensions):
        assert lookup.call_args.args[1] == {DimensionSelection(setup.region)}


def test_compatible_skips_unpinned_reject_beside_pinned_dimension(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Pinning another field does not make the unpinned REJECT field strict."""
    setup: _RejectView = _reject_view(mocker)
    provider: MagicMock = setup.provider

    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={
            "selected_dimensions": ["time", "region"],
            "dimension_grains": {"region": None},
        },
    )

    assert response.status_code == 200
    assert provider.get_compatible_metrics.call_args.args[1] == {
        DimensionSelection(setup.region)
    }


def test_compatible_keeps_pinned_reject_dimension(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A pinned REJECT field still narrows the advisory lookup at its grain."""
    setup: _RejectView = _reject_view(mocker)
    provider: MagicMock = setup.provider

    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={"selected_dimensions": ["time"], "dimension_grains": {"time": "P1M"}},
    )

    assert response.status_code == 200
    assert provider.get_compatible_metrics.call_args.args[1] == {
        DimensionSelection(setup.time, Grains.MONTH)
    }


def test_unpinned_reject_dimension_still_refused_outside_explore(
    mocker: MockerFixture,
) -> None:
    """MCP callers can pin grains, so the model keeps refusing a missing one."""
    view: SemanticView = _reject_view(mocker).view

    with pytest.raises(GrainSelectionError, match="explicit time grain"):
        view.get_compatible_dimension_metadata([], ["time"])
    with pytest.raises(GrainSelectionError, match="explicit time grain"):
        view.get_compatible_metrics([], ["time"])


@pytest.mark.parametrize(
    "lookup", ["get_compatible_metrics", "get_compatible_dimensions"]
)
def test_compatible_classifies_provider_rejection(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    lookup: str,
) -> None:
    """A provider rejection is a 400 with fixed guidance and is never cached."""
    setup: _RejectView = _reject_view(mocker)
    provider: MagicMock = setup.provider
    getattr(provider, lookup).side_effect = SemanticQueryRejectedError(
        "UNRELATED_FIELDS"
    )

    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={"selected_dimensions": ["region"]},
    )

    assert response.status_code == 400
    setup.cache.set.assert_not_called()


@pytest.mark.parametrize(
    "view_timeout, data_cache_default, expected",
    [
        # DATA_CACHE_CONFIG's default applies, not the metadata cache's.
        (None, 600, 600),
        (120, 600, 120),
        # 0 is flask-caching's "never expire", not "unset".
        (0, 600, 0),
        (-1, 600, None),
    ],
)
def test_compatible_cache_timeout_follows_data_cache_chain(
    app: Flask,
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    view_timeout: int | None,
    data_cache_default: int,
    expected: int | None,
) -> None:
    setup: _RejectView = _reject_view(mocker)
    setup.view.cache_timeout = view_timeout
    mocker.patch.dict(
        app.config,
        {
            "CACHE_DEFAULT_TIMEOUT": 86400,
            "DATA_CACHE_CONFIG": {"CACHE_DEFAULT_TIMEOUT": data_cache_default},
        },
    )

    response: TestResponse = client.post(
        "/api/v1/datasource/semantic_view/73/compatible",
        json={"selected_dimensions": ["region"]},
    )

    assert response.status_code == 200
    if expected is None:
        setup.cache.get.assert_not_called()
        setup.cache.set.assert_not_called()
    else:
        assert setup.cache.set.call_args.kwargs["timeout"] == expected


def test_never_expiring_timeout_still_reuses_evidence(
    app: Flask,
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    evidence_provider: tuple[MagicMock, MagicMock, SemanticView],
) -> None:
    """A timeout of 0 never expires, so only the evidence bounds the entry."""
    provider, cache, view = evidence_provider
    view.cache_timeout = 0
    clock = mocker.patch("superset.datasource.api.time.time", return_value=100.0)
    client.post("/api/v1/datasource/semantic_view/73/compatible", json={})
    cached = cache.set.call_args.args[1]
    assert cached["_expires_at"] > cached["_created_at"]
    assert cache.set.call_args.kwargs["timeout"] > 0
    cache.get.return_value = cached
    clock.return_value = 101.0
    client.post("/api/v1/datasource/semantic_view/73/compatible", json={})
    assert provider.get_compatible_metrics.call_count == 1
