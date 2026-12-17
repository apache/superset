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
"""Endpoint-level tests: filter-value suggestions for semantic views.

The datasource values endpoint duck-types its datasource; these tests pin the
wiring for ``DatasourceType.SEMANTIC_VIEW`` end to end: 200 with
values, search pass-through, the 400 naming an unknown column, and the cache
header contract.
"""

from datetime import datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, PropertyMock

import pyarrow as pa
import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from superset_core.semantic_layers.types import (
    Dimension,
    Metric,
    SemanticRequest,
    SemanticResult,
)
from werkzeug.test import TestResponse

from superset.key_value.models import KeyValueEntry
from superset.semantic_layers.models import SemanticLayer, SemanticView


@pytest.fixture
def semantic_view_datasource(app: Flask, mocker: MockerFixture) -> SemanticView:
    """Give the transient datasource an explicit, isolated cache namespace."""
    mocker.patch.dict(
        app.config, {"SEMANTIC_LAYER_CACHE_NAMESPACE": "values-endpoint-tests"}
    )
    implementation: MagicMock = MagicMock(selection_identity_version=None)
    implementation.get_compatibility_evidence.return_value = None
    implementation.uid.return_value = "semantic_view_uid_123"
    implementation.get_dimensions.return_value = [
        Dimension(id="orders.category", name="category", type=pa.utf8()),
    ]
    implementation.get_metrics.return_value = []
    implementation.get_values.return_value = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="values query")],
        results=pa.table({"category": pa.array(["Books", "Clothing"])}),
    )
    from superset_core.semantic_layers.layer import SemanticLayer as ProviderLayer

    mocker.patch.dict(
        "superset.semantic_layers.models.registry", {"fixture": ProviderLayer}
    )
    view: SemanticView = SemanticView(semantic_layer=SemanticLayer(type="fixture"))
    view.id = 1
    view.cache_timeout = None
    mocker.patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: implementation),
    )
    mocker.patch.object(SemanticView, "raise_for_access")
    mocker.patch(
        "superset.datasource.api.DatasourceDAO.get_datasource",
        return_value=view,
    )
    return view


def _get(client: Any, path: str) -> Any:
    return client.get(f"/api/v1/datasource/semantic_view/1/column/{path}")


def test_semantic_view_values_endpoint_returns_values(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    cache = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None

    response = _get(client, "category/values/")

    assert response.status_code == 200
    assert response.json["result"] == ["Books", "Clothing"]
    assert response.headers["X-Cache-Status"] == "MISS"
    cache.set.assert_called_once()

    cache.get.return_value = ["Books", "Clothing"]
    cached = _get(client, "category/values/")
    assert cached.status_code == 200
    assert cached.json["result"] == ["Books", "Clothing"]
    assert cached.headers["X-Cache-Status"] == "HIT"


def test_values_endpoint_bootstraps_identity_without_flushing_datasource(
    app: Flask,
    client: FlaskClient,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    """The default request path uses a migrated store, not a fixture override."""
    mocker.patch.dict(app.config, {"SEMANTIC_LAYER_CACHE_NAMESPACE": ""})
    mocker.patch(
        "superset.datasource.api.cache_manager"
    ).data_cache.get.return_value = None
    engine: Engine = create_engine(f"sqlite:///{tmp_path / 'metadata.db'}")
    try:
        KeyValueEntry.__table__.create(engine)
        with Session(engine) as session:
            session.add(semantic_view_datasource.semantic_layer)
            response: TestResponse = _get(client, "category/values/")
            assert response.status_code == 200
            assert response.json is not None
            assert response.json["result"] == ["Books", "Clothing"]
            assert semantic_view_datasource.semantic_layer in session.new
            identity: bytes | None = session.connection().scalar(
                select(KeyValueEntry.value)
            )
            assert identity is not None
        # Closing the caller session rolls back its pending work, not the identity.
        with engine.connect() as connection:
            assert connection.scalar(select(KeyValueEntry.value)) == identity
    finally:
        engine.dispose()


def test_semantic_view_values_endpoint_passes_search_to_the_provider(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.datasource.api.cache_manager"
    ).data_cache.get.return_value = None

    response = _get(client, "category/values/?q=oo")

    assert response.status_code == 200
    implementation = cast(MagicMock, semantic_view_datasource.implementation)
    _, filters = implementation.get_values.call_args.args
    (narrowing,) = filters
    assert narrowing.value == "%oo%"


def test_semantic_view_values_endpoint_unknown_column_is_a_400(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.datasource.api.cache_manager"
    ).data_cache.get.return_value = None

    response = _get(client, "no_such_column/values/")

    assert response.status_code == 400
    assert "no_such_column" in response.json["message"]


def test_completeness_failure_returns_safe_error_without_cache_write(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    from superset.exceptions import SemanticResultCompletenessError

    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    mocker.patch.object(
        SemanticView,
        "values_for_column",
        side_effect=SemanticResultCompletenessError("unverified"),
    )
    response: Any = _get(client, "category/values/?q=needle")
    assert response.status_code == 400
    assert "verify" in str(response.get_json()).lower()
    cache.set.assert_not_called()


@pytest.mark.parametrize("is_guest", [False, True])
def test_validation_error_message_is_sanitized_for_guests(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    is_guest: bool,
) -> None:
    """Guests get generic text; other users keep the specific 400 message."""
    from superset.exceptions import QueryObjectValidationError
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        return_value=is_guest,
    )
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    detail: str = "Fetch values predicate failed SQL validation: secret_schema.t"
    mocker.patch.object(
        SemanticView,
        "values_for_column",
        side_effect=QueryObjectValidationError(detail),
    )

    response: Any = _get(client, "category/values/")

    assert response.status_code == 400
    expected: str = str(GENERIC_ERROR_MESSAGE) if is_guest else detail
    assert response.json["message"] == expected
    cache.set.assert_not_called()


@pytest.mark.parametrize("is_guest", [False, True])
def test_completeness_error_message_follows_guest_sanitization(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    is_guest: bool,
) -> None:
    """The completeness 400 survives, with guidance redacted only for guests."""
    from superset.exceptions import SemanticResultCompletenessError
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    mocker.patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        return_value=is_guest,
    )
    mocker.patch(
        "superset.datasource.api.cache_manager"
    ).data_cache.get.return_value = None
    error: SemanticResultCompletenessError = SemanticResultCompletenessError(
        "incomplete"
    )
    mocker.patch.object(SemanticView, "values_for_column", side_effect=error)

    response: Any = _get(client, "category/values/")

    assert response.status_code == 400
    expected: str = str(GENERIC_ERROR_MESSAGE) if is_guest else str(error)
    assert response.json["message"] == expected


def test_values_cache_excludes_legacy_generation(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    from unittest.mock import PropertyMock

    semantic_view_datasource.semantic_layer = SemanticLayer(type="fixture")
    version: PropertyMock = mocker.patch.object(
        SemanticView,
        "result_cache_version",
        new_callable=PropertyMock,
        return_value=None,
    )
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    stored: dict[str, Any] = {}
    cache.get.side_effect = stored.get
    first: Any = _get(client, "category/values/")
    assert first.status_code == 200
    legacy_key: str = cache.get.call_args.args[0]
    stored[legacy_key] = ["legacy partial value"]
    version.return_value = "guarded-v1"
    second: Any = _get(client, "category/values/")
    assert second.status_code == 200
    assert cache.get.call_args.args[0] != legacy_key
    assert second.get_json()["result"] != stored[legacy_key]


@pytest.mark.parametrize("warm", [False, True])
def test_denied_values_request_never_reads_cache_or_calls_provider(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    warm: bool,
) -> None:
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = ["old result"] if warm else None
    mocker.patch.object(
        SemanticView,
        "raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                message="Denied fixture",
                level=ErrorLevel.ERROR,
            )
        ),
    )
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    response: Any = _get(client, "category/values/")
    assert response.status_code == 403
    cache.get.assert_not_called()
    implementation.get_values.assert_not_called()
    implementation.uid.assert_not_called()


def test_values_cache_keeps_rls_isolation_and_force_refresh(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    from unittest.mock import PropertyMock

    mocker.patch.object(
        SemanticView,
        "result_cache_version",
        new_callable=PropertyMock,
        return_value="guarded-v1",
    )
    scope: MagicMock = mocker.patch(
        "superset.datasource.api.security_manager.get_rls_cache_key",
        return_value=["scope-a"],
    )
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    stored: dict[str, Any] = {}
    cache.get.side_effect = stored.get
    cache.set.side_effect = lambda key, value, **kwargs: stored.__setitem__(key, value)
    first: Any = _get(client, "category/values/")
    assert first.status_code == 200
    assert first.headers["X-Cache-Status"] == "MISS"
    key_a: str = cache.get.call_args.args[0]
    assert _get(client, "category/values/").headers["X-Cache-Status"] == "HIT"
    scope.return_value = ["scope-b"]
    assert _get(client, "category/values/").headers["X-Cache-Status"] == "MISS"
    assert cache.get.call_args.args[0] != key_a
    assert (
        _get(client, "category/values/?force=true").headers["X-Cache-Status"] == "MISS"
    )


def test_unregistered_provider_values_return_safe_error_before_cache_lookup(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    """A missing producer must not turn cache-key construction into a 500."""
    mocker.patch.dict("superset.semantic_layers.models.registry", {}, clear=True)
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    response: Any = _get(client, "category/values/")
    assert response.status_code == 400
    assert "unavailable" in str(response.get_json())
    cache.get.assert_not_called()
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    implementation.uid.assert_not_called()
    implementation.get_values.assert_not_called()


@pytest.mark.parametrize("provider_type", ["sql", "cube", "snowflake", "metricflow"])
def test_default_provider_value_cache_key_preserves_scope(
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    provider_type: str,
) -> None:
    """Shared providers retain RLS scope without unconditional per-user partitioning."""
    import hashlib

    from superset_core.semantic_layers.layer import SemanticLayer as ProviderLayer

    from superset.datasource.api import _column_values_cache_key
    from superset.utils import json

    mocker.patch("superset.utils.core.get_user_id", return_value=42)
    datasource: Any = semantic_view_datasource
    if provider_type == "sql":
        datasource = MagicMock(uid="semantic_view_uid_123", changed_on=None)
    else:
        datasource.semantic_layer.type = provider_type
        mocker.patch.dict(
            "superset.semantic_layers.models.registry", {provider_type: ProviderLayer}
        )
    mocker.patch(
        "superset.datasource.api.security_manager.get_rls_cache_key",
        return_value=["scope-a"],
    )
    query: dict[str, Any] = {
        "col": "category",
        "limit": 500,
        "denorm": False,
        "elements": False,
        "q": None,
    }
    legacy: dict[str, Any] = {
        **query,
        "uid": "semantic_view_uid_123",
        "rls": ["scope-a"],
        "changed_on": "None",
    }
    if isinstance(datasource, SemanticView):
        legacy["metadata_version"] = datasource.metadata_generation
    expected: str = (
        "col_values:"
        + hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest()
    )
    assert _column_values_cache_key(datasource, query) == expected
    assert "semantic_result_version" not in query


@pytest.mark.parametrize("authorized", [True, False])
def test_column_values_cache_isolates_personal_grants(
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    authorized: bool,
) -> None:
    """A warm cache cannot bypass another user's narrower or missing OAuth grant."""
    from superset.datasource.api import get_cached_column_values
    from superset.exceptions import OAuth2RedirectError

    user = mocker.patch("superset.utils.core.get_user_id", return_value=42)
    mocker.patch.object(
        SemanticView,
        "metadata_generation",
        property(lambda view: f"personal-grant-{user.return_value}"),
    )
    mocker.patch(
        "superset.datasource.api.security_manager.get_rls_cache_key", return_value=[]
    )
    cache = mocker.patch("superset.datasource.api.cache_manager").data_cache
    stored: dict[str, Any] = {}
    cache.get.side_effect = stored.get
    cache.set.side_effect = lambda key, value, **kwargs: stored.__setitem__(key, value)
    implementation = cast(MagicMock, semantic_view_datasource.implementation)

    def values() -> tuple[list[Any], bool]:
        return get_cached_column_values(
            semantic_view_datasource,
            column_name="category",
            limit=500,
            denormalize_column=False,
        )

    assert values() == (["Books", "Clothing"], False)
    assert values() == (["Books", "Clothing"], True)
    implementation.get_values.assert_called_once()

    user.return_value = 43
    if authorized:
        implementation.get_values.return_value = SemanticResult(
            requests=[], results=pa.table({"category": ["Books"]})
        )
        assert values() == (["Books"], False)
        assert values() == (["Books"], True)
    else:
        implementation.get_values.side_effect = OAuth2RedirectError(
            "https://example.com/oauth", "tab-id", "https://example.com/complete"
        )
        with pytest.raises(OAuth2RedirectError):
            values()
        assert cache.set.call_count == 1

    assert implementation.get_values.call_count == 2
    user.return_value = 42
    assert values() == (["Books", "Clothing"], True)


def test_versioned_suggestions_are_unavailable_before_cache(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    implementation.selection_identity_version = "cube-member-id-v1"
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    response: Any = _get(client, "category/values/")
    assert response.status_code == 200
    assert response.json == {
        "result": [],
        "suggestions_status": "unavailable_versioned_view",
    }
    cache.get.assert_not_called()
    implementation.get_values.assert_not_called()


@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("search", [False, True])
@pytest.mark.parametrize(
    "code",
    [
        "UNSUPPORTED_QUERY",
        "UNSUPPORTED_OFFSET",
        "INVALID_FILTER",
        "INVALID_QUERY",
        "unknown-private-code",
    ],
)
def test_values_provider_rejection_matches_chart_error(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    guest: bool,
    search: bool,
    code: str,
) -> None:
    """Use sync-chart guidance without an unfiltered retry or cache write."""
    from superset_core.semantic_layers.errors import SemanticQueryRejectedError

    from superset.semantic_layers.exceptions import SemanticLayerQueryRejectedError

    mocker.patch("superset.security_manager.is_guest_user", return_value=guest)
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    rejection: SemanticQueryRejectedError = SemanticQueryRejectedError(code)
    implementation.get_values.side_effect = rejection
    expected: SemanticLayerQueryRejectedError = SemanticLayerQueryRejectedError(
        rejection.code
    )
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None

    response: Any = _get(
        client, "category/values/?q=oo" if search else "category/values/"
    )

    assert response.status_code == expected.status == 400
    assert response.json == {"message": expected.message}
    assert "private" not in response.get_data(as_text=True)
    implementation.get_values.assert_called_once()
    cache.set.assert_not_called()


@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("search", [False, True])
@pytest.mark.parametrize("fault", [ValueError, RuntimeError, TimeoutError])
def test_values_provider_fault_stays_server_error(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    guest: bool,
    search: bool,
    fault: type[Exception],
) -> None:
    """Provider bugs are not caller errors and must not trigger an unfiltered retry."""
    from superset.semantic_layers.exceptions import SemanticLayerExecutionError

    mocker.patch("superset.security_manager.is_guest_user", return_value=guest)
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    implementation.get_values.side_effect = fault("private-provider-diagnostic")
    expected: SemanticLayerExecutionError = SemanticLayerExecutionError()
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None

    response: Any = _get(
        client, "category/values/?q=oo" if search else "category/values/"
    )

    assert response.status_code == expected.status == 500
    assert response.json == {"message": expected.message}
    assert "private" not in response.get_data(as_text=True)
    implementation.get_values.assert_called_once()
    cache.set.assert_not_called()


@pytest.mark.parametrize("version", [None, "old-title-version", "cube-member-id-v1"])
@pytest.mark.parametrize("cached", [False, True])
def test_versioned_suggestions_require_selection_provenance(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    version: str | None,
    cached: bool,
) -> None:
    """A legacy title equal to an ID must not borrow metadata's version."""
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    implementation.selection_identity_version = "cube-member-id-v1"
    implementation.get_dimensions.return_value = [
        Dimension(
            id="old-member", name="old-member", verbose_name="category", type=pa.utf8()
        ),
        Dimension(
            id="category",
            name="category",
            verbose_name="Different member",
            type=pa.utf8(),
        ),
    ]
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = ["Cached"] if cached else None
    query: str = f"?semantic_selection_version={version}" if version else ""
    response: Any = _get(client, f"category/values/{query}")
    assert response.status_code == 200
    if version == "cube-member-id-v1":
        assert response.json["result"] == (
            ["Cached"] if cached else ["Books", "Clothing"]
        )
        cache.get.assert_called_once()
        assert implementation.get_values.call_count == (0 if cached else 1)
        if not cached:
            assert (
                implementation.get_values.call_args.args[0].dimension.id == "category"
            )
    else:
        assert response.json == {
            "result": [],
            "suggestions_status": "unavailable_versioned_view",
        }
        cache.get.assert_not_called()
        implementation.get_values.assert_not_called()


def test_suggestion_cache_separates_selection_versions(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    keys: list[str] = []
    version: str
    for version in ("cube-member-id-v1", "cube-member-id-v2"):
        implementation.selection_identity_version = version
        response: Any = _get(
            client, f"category/values/?semantic_selection_version={version}"
        )
        assert response.json["result"] == ["Books", "Clothing"]
        keys.append(cache.get.call_args.args[0])
    assert keys[0] != keys[1]


def test_unversioned_suggestion_cache_material_is_unchanged(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    """Unversioned views keep their pre-marker cache identity, even if sent one."""
    from superset.datasource.api import _column_values_cache_key

    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    key_fn: MagicMock = mocker.patch(
        "superset.datasource.api._column_values_cache_key",
        wraps=_column_values_cache_key,
    )
    keys: list[str] = []
    path: str
    for path in (
        "category/values/",
        "category/values/?semantic_selection_version=cube-member-id-v1",
    ):
        assert _get(client, path).json["result"] == ["Books", "Clothing"]
        assert set(key_fn.call_args.args[1]) == {
            "col",
            "limit",
            "denorm",
            "elements",
            "q",
        }
        keys.append(cache.get.call_args.args[0])
    assert keys[0] == keys[1]


@pytest.mark.parametrize("use_default", [False, True])
@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("search", [False, True])
def test_disabled_values_cache_skips_reads_and_writes(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    use_default: bool,
    warm: bool,
    force: bool,
    search: bool,
) -> None:
    """A disabled effective timeout bypasses warm and cold suggestion caches."""
    from flask import current_app

    from superset.constants import CACHE_DISABLED_TIMEOUT

    semantic_view_datasource.cache_timeout = (
        None if use_default else CACHE_DISABLED_TIMEOUT
    )
    mocker.patch.dict(
        current_app.config,
        {"CACHE_DEFAULT_TIMEOUT": CACHE_DISABLED_TIMEOUT if use_default else 300},
    )
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = ["stale"] if warm else None
    response: Any = _get(
        client,
        f"category/values/?force={str(force).lower()}" + ("&q=oo" if search else ""),
    )

    assert response.status_code == 200
    assert response.json["result"] == ["Books", "Clothing"]
    assert response.headers["X-Cache-Status"] == "MISS"
    cache.get.assert_not_called()
    cache.set.assert_not_called()
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    implementation.get_values.assert_called_once()


@pytest.mark.parametrize("use_default", [False, True])
@pytest.mark.parametrize("warm", [False, True])
def test_disabled_compatible_cache_skips_reads_and_writes(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    use_default: bool,
    warm: bool,
) -> None:
    """A disabled compatibility cache must recompute even with a stored result."""
    from flask import current_app

    from superset.constants import CACHE_DISABLED_TIMEOUT

    semantic_view_datasource.cache_timeout = (
        None if use_default else CACHE_DISABLED_TIMEOUT
    )
    mocker.patch.dict(
        current_app.config,
        {"CACHE_DEFAULT_TIMEOUT": CACHE_DISABLED_TIMEOUT if use_default else 300},
    )
    metrics: MagicMock = mocker.patch.object(
        SemanticView, "get_compatible_metrics", return_value=["revenue"]
    )
    dimensions: MagicMock = mocker.patch.object(
        SemanticView,
        "get_compatible_dimension_metadata",
        return_value={Dimension("category", "category", pa.string())},
    )
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = {"stale": True} if warm else None

    response: Any = client.post(
        "/api/v1/datasource/semantic_view/1/compatible", json={}
    )

    assert response.status_code == 200
    assert response.json["result"] == {
        "compatible_metrics": ["revenue"],
        "compatible_dimensions": ["category"],
        "dimension_support": {
            "category": {
                "grains": [],
                "allows_default_grain": True,
                "omitted_grain": "native",
                "ungrained_filter": "native",
            }
        },
    }
    metrics.assert_called_once_with([], [], {})
    dimensions.assert_called_once_with([], [], {})
    cache.get.assert_not_called()
    cache.set.assert_not_called()


@pytest.mark.parametrize("compatible", [False, True])
@pytest.mark.parametrize(
    "datasource_timeout, default_timeout, expected_timeout",
    [(120, 300, 120), (None, 300, 300), (0, 300, 300), (120, -1, 120), (None, 0, 0)],
)
def test_enabled_suggestion_caches_preserve_timeout_and_hits(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    compatible: bool,
    datasource_timeout: int | None,
    default_timeout: int,
    expected_timeout: int,
) -> None:
    """Explicit/default timeout selection and warm hits remain unchanged."""
    from flask import current_app

    semantic_view_datasource.cache_timeout = datasource_timeout
    mocker.patch.dict(current_app.config, {"CACHE_DEFAULT_TIMEOUT": default_timeout})
    mocker.patch.object(SemanticView, "get_compatible_metrics", return_value=[])
    mocker.patch.object(
        SemanticView,
        "get_compatible_dimension_metadata",
        return_value={Dimension("category", "category", pa.string())},
    )
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    response: Any = (
        client.post("/api/v1/datasource/semantic_view/1/compatible", json={})
        if compatible
        else _get(client, "category/values/")
    )
    assert response.status_code == 200
    cache.get.assert_called_once()
    cache.set.assert_called_once()
    assert cache.set.call_args.kwargs["timeout"] == expected_timeout
    cache.get.return_value = response.json["result"]
    cache.reset_mock()
    cached_response: Any = (
        client.post("/api/v1/datasource/semantic_view/1/compatible", json={})
        if compatible
        else _get(client, "category/values/")
    )
    assert cached_response.status_code == 200
    assert cached_response.json["result"] == response.json["result"]
    cache.get.assert_called_once()
    cache.set.assert_not_called()


def test_compatible_cache_invalidates_after_datasource_edit(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    """Unedited datasources hit warm entries; edited ones recompute compatibility."""
    semantic_view_datasource.cache_timeout = 300
    semantic_view_datasource.changed_on = datetime(2026, 1, 1)
    metrics: MagicMock = mocker.patch.object(
        SemanticView, "get_compatible_metrics", return_value=["old_metric"]
    )
    dimensions: MagicMock = mocker.patch.object(
        SemanticView,
        "get_compatible_dimension_metadata",
        return_value={Dimension("category", "category", pa.string())},
    )
    entries: dict[str, dict[str, Any]] = {}

    def write_entry(key: str, value: dict[str, Any], timeout: int) -> None:
        entries[key] = value

    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.side_effect = entries.get
    cache.set.side_effect = write_entry
    endpoint: str = "/api/v1/datasource/semantic_view/1/compatible"
    response: Any = client.post(endpoint, json={})
    assert response.status_code == 200
    assert response.json["result"]["compatible_metrics"] == ["old_metric"]
    first_key: str = cache.get.call_args.args[0]
    cached_response: Any = client.post(endpoint, json={})
    assert cached_response.status_code == 200
    assert cached_response.json == response.json
    assert cache.get.call_args.args[0] == first_key
    metrics.assert_called_once()
    dimensions.assert_called_once()
    cache.set.assert_called_once()

    semantic_view_datasource.changed_on = datetime(2026, 1, 2)
    metrics.return_value = ["new_metric"]
    edited_response: Any = client.post(endpoint, json={})
    assert edited_response.status_code == 200
    assert edited_response.json["result"]["compatible_metrics"] == ["new_metric"]
    assert cache.get.call_args.args[0] != first_key
    assert metrics.call_count == 2
    assert dimensions.call_count == 2
    assert cache.set.call_count == 2


def test_ambiguous_values_are_a_400_without_query_or_cache_write(
    client: FlaskClient,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
) -> None:
    """Report catalog ambiguity before executing or caching a values query."""
    implementation: MagicMock = cast(MagicMock, semantic_view_datasource.implementation)
    implementation.get_dimensions.return_value = [
        Dimension("first", "category", pa.utf8()),
        Dimension("second", "category", pa.utf8()),
    ]
    cache: MagicMock = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None

    response: TestResponse = client.get(
        "/api/v1/datasource/semantic_view/1/column/category/values/"
    )

    assert response.status_code == 400
    assert response.json is not None
    assert "ambiguous" in response.json["message"]
    implementation.get_values.assert_not_called()
    cache.set.assert_not_called()


@pytest.mark.parametrize(
    "method,path,payload",
    [
        (
            "get_values",
            "/api/v1/datasource/semantic_view/1/column/category/values/",
            None,
        ),
        ("get_compatible_metrics", "/api/v1/datasource/semantic_view/1/compatible", {}),
        (
            "get_compatible_dimensions",
            "/api/v1/datasource/semantic_view/1/compatible",
            {},
        ),
        (
            "get_metrics",
            "/api/v1/datasource/semantic_view/1/compatible",
            {"selected_metrics": ["orders"]},
        ),
    ],
)
def test_metadata_endpoints_preserve_oauth(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    method: str,
    path: str,
    payload: dict[str, Any] | None,
) -> None:
    """Metadata calls preserve structured authorization rather than generic 500s."""
    from superset.exceptions import OAuth2RedirectError

    mocker.patch(
        "superset.datasource.api.cache_manager"
    ).data_cache.get.return_value = None
    error = OAuth2RedirectError("/connect", "flow", "/complete")
    getattr(semantic_view_datasource.implementation, method).side_effect = error
    response = client.get(path) if payload is None else client.post(path, json=payload)
    assert response.status_code == 403
    assert response.json["errors"][0]["error_type"] == "OAUTH2_REDIRECT"
    assert response.json["errors"][0]["extra"] == error.error.extra


@pytest.mark.parametrize("personal", [False, True])
@pytest.mark.parametrize("cache_by_user", [False, True])
def test_compatibility_cache_is_user_scoped(
    client: Any,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    personal: bool,
    cache_by_user: bool,
) -> None:
    """Personal grants always isolate; shared layers honor the per-user flag."""
    cached: dict[str, Any] = {}
    cache = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.side_effect = cached.get
    cache.set.side_effect = lambda key, value, **kwargs: cached.update({key: value})
    identity = mocker.patch("superset.utils.core.get_user_id", return_value=1)
    mocker.patch(
        "superset.datasource.api.user_cache_partition",
        side_effect=lambda: str(identity.return_value) if cache_by_user else None,
    )
    if personal:
        mocker.patch.object(
            SemanticView,
            "metadata_generation",
            property(lambda view: f"personal-grant-{identity.return_value}"),
        )
    isolated = personal or cache_by_user
    provider = semantic_view_datasource.implementation
    provider.get_compatible_metrics.return_value = [
        Metric(id="alice_metric", name="alice_metric", type=pa.int64(), definition="")
    ]
    provider.get_compatible_dimensions.return_value = [
        Dimension(id="alice_dimension", name="alice_dimension", type=pa.utf8())
    ]
    path = "/api/v1/datasource/semantic_view/1/compatible"
    assert client.post(path, json={}).json["result"]["compatible_metrics"] == [
        "alice_metric"
    ]
    identity.return_value = 2
    provider.get_compatible_metrics.return_value = [
        Metric(id="bob_metric", name="bob_metric", type=pa.int64(), definition="")
    ]
    provider.get_compatible_dimensions.return_value = [
        Dimension(id="bob_dimension", name="bob_dimension", type=pa.utf8())
    ]
    expected = ["bob_metric" if isolated else "alice_metric"]
    assert client.post(path, json={}).json["result"]["compatible_metrics"] == expected
    assert len(cached) == (2 if isolated else 1)
    assert provider.get_compatible_metrics.call_count == (2 if isolated else 1)
    assert client.post(path, json={}).json["result"]["compatible_metrics"] == expected
    assert provider.get_compatible_metrics.call_count == (2 if isolated else 1)


@pytest.mark.parametrize("endpoint", ["column/category/values/", "compatible"])
def test_metadata_endpoints_hide_unexpected_provider_errors(
    client: FlaskClient,
    full_api_access: None,
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    endpoint: str,
) -> None:
    """A reader must not receive saved configuration from provider validation errors."""
    mocker.patch.object(
        SemanticView,
        "implementation",
        new_callable=PropertyMock,
        side_effect=ValueError("stored-configuration-secret"),
    )
    cache = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    path = f"/api/v1/datasource/semantic_view/1/{endpoint}"
    response = (
        client.post(path, json={}) if endpoint == "compatible" else client.get(path)
    )
    assert response.status_code == 500
    assert response.json == {"error": "Fatal error"}
    assert "stored-configuration-secret" not in response.text


@pytest.mark.parametrize("cache_by_user", [False, True])
def test_shared_values_cache_honors_user_flag(
    semantic_view_datasource: SemanticView,
    mocker: MockerFixture,
    cache_by_user: bool,
) -> None:
    """Shared-credential values are reusable across users only when configured."""
    from superset.datasource.api import _column_values_cache_key

    partition = mocker.patch(
        "superset.datasource.api.user_cache_partition",
        return_value="user-1" if cache_by_user else None,
    )
    first = _column_values_cache_key(semantic_view_datasource, {})
    partition.return_value = "user-2" if cache_by_user else None
    second = _column_values_cache_key(semantic_view_datasource, {})
    assert (first != second) is cache_by_user
