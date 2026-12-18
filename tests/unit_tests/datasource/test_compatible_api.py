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

from typing import NamedTuple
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
from werkzeug.test import TestResponse

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import QueryObjectValidationError, SupersetSecurityException
from superset.semantic_layers.dimension_resolution import GrainSelectionError
from superset.semantic_layers.execution import SemanticBindingMemo
from superset.semantic_layers.models import SemanticLayer, SemanticView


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


@pytest.mark.parametrize("grain", [None, "P1D", "P1M"])
def test_explicit_grain_cache_identity_and_live_validation(
    client: FlaskClient, full_api_access: None, mocker: MockerFixture, grain: str | None
) -> None:
    provider: MagicMock = MagicMock()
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
