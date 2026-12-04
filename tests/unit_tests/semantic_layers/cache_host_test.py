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

from unittest.mock import MagicMock, PropertyMock

import pytest
from flask import Flask, g
from pytest_mock import MockerFixture
from superset_core.semantic_layers.layer import (
    SemanticCacheCapabilities,
    SemanticCacheExecutionContext,
    SemanticCacheIdentityMaterial,
    SemanticCacheResponsibility,
    SemanticCacheScope,
)

from superset.constants import CACHE_DISABLED_TIMEOUT
from superset.semantic_layers.cache_host import (
    _execution_context,
    build_cache_configuration,
)
from superset.semantic_layers.cache_identity import (
    SemanticCacheIdentityFactory,
    SemanticCacheScopeIdentity,
)
from superset.semantic_layers.cache_policy import ContainmentCapabilities
from superset.semantic_layers.cache_repository import ViewMeta


def _context(
    app: Flask,
    datasource: MagicMock,
    user: MagicMock,
) -> SemanticCacheExecutionContext:
    with app.test_request_context():
        g.user = user
        context: SemanticCacheExecutionContext | None = _execution_context(datasource)
    assert context is not None
    return context


def test_execution_context_fingerprints_all_host_security_inputs(
    mocker: MockerFixture,
) -> None:
    app: Flask = Flask(__name__)
    datasource: MagicMock = MagicMock()
    role: MagicMock = MagicMock(id=7, name="Gamma")
    first_user: MagicMock = MagicMock(
        id=1,
        username="first",
        is_anonymous=False,
        is_authenticated=True,
        groups=[],
        roles=[role],
        guest_token={"rls": [{"clause": "tenant = 1"}]},
    )
    second_user: MagicMock = MagicMock(
        id=2,
        username="second",
        is_anonymous=False,
        is_authenticated=True,
        groups=[],
        roles=[role],
        guest_token={"rls": [{"clause": "tenant = 1"}]},
    )
    rls_key: MagicMock = mocker.patch(
        "superset.semantic_layers.cache_host.security_manager.get_rls_cache_key",
        return_value=["region = 'GB'-group"],
    )

    baseline: SemanticCacheExecutionContext = _context(app, datasource, first_user)
    rls_key.return_value = ["region = 'US'-group"]
    changed_rls: SemanticCacheExecutionContext = _context(app, datasource, first_user)
    rls_key.return_value = ["region = 'GB'-group"]
    changed_principal: SemanticCacheExecutionContext = _context(
        app, datasource, second_user
    )
    first_user.guest_token = {"rls": [{"clause": "tenant = 2"}]}
    changed_guest_rls: SemanticCacheExecutionContext = _context(
        app, datasource, first_user
    )

    assert (
        len(
            {
                baseline.host_identity,
                changed_rls.host_identity,
                changed_principal.host_identity,
                changed_guest_rls.host_identity,
            }
        )
        == 4
    )
    assert "tenant" not in baseline.host_identity
    assert baseline.principal_id == "1"
    assert baseline.role_ids == ("7",)


def test_execution_context_requires_request_and_principal() -> None:
    app: Flask = Flask(__name__)
    datasource: MagicMock = MagicMock()

    assert _execution_context(datasource) is None
    with app.test_request_context():
        g.user = MagicMock(id=None, username=None)
        assert _execution_context(datasource) is None


@pytest.fixture(autouse=True)
def _no_rls(mocker: MockerFixture) -> None:
    mocker.patch(
        "superset.semantic_layers.cache_host.security_manager.get_rls_cache_key",
        return_value=[],
    )


def _datasource() -> MagicMock:
    layer: MagicMock = MagicMock()
    layer.semantic_cache_responsibility = SemanticCacheResponsibility.SUPERSET
    layer.semantic_cache_scope = SemanticCacheScope.GLOBAL
    layer.semantic_cache_capabilities = SemanticCacheCapabilities()
    layer.get_semantic_cache_provider_identity.return_value = (
        SemanticCacheIdentityMaterial({"provider": "fixture"})
    )
    datasource: MagicMock = MagicMock()
    datasource.semantic_layer.implementation = layer
    datasource.implementation.metadata_cache_token = None
    datasource.metadata_cache_token = OBSERVATION
    datasource.result_cache_discriminator = None
    datasource.uuid = "orders"
    datasource.changed_on = None
    datasource.cache_timeout = 60
    return datasource


def test_personal_global_cache_requires_an_execution_context(
    mocker: MockerFixture,
) -> None:
    """A personal provider cannot use global containment reuse without a principal."""
    datasource = _datasource()
    datasource.semantic_layer.implementation._superset_personal_oauth = True
    mocker.patch(
        "superset.semantic_layers.cache_host._execution_context", return_value=None
    )
    assert build_cache_configuration(datasource) is None


@pytest.mark.parametrize(
    "mutation",
    [
        "provider_responsibility",
        "provider_identity",
        "invalid_scope",
        "invalid_capabilities",
    ],
)
def test_cache_configuration_bypasses_invalid_provider_contract(
    mutation: str,
) -> None:
    datasource: MagicMock = _datasource()
    layer: MagicMock = datasource.semantic_layer.implementation
    if mutation == "provider_responsibility":
        layer.semantic_cache_responsibility = SemanticCacheResponsibility.PROVIDER
    elif mutation == "provider_identity":
        layer.get_semantic_cache_provider_identity.return_value = None
    elif mutation == "invalid_scope":
        layer.semantic_cache_scope = "unknown"
    else:
        layer.semantic_cache_capabilities = object()

    assert build_cache_configuration(datasource) is None


def test_context_scope_requires_host_and_provider_identity(
    mocker: MockerFixture,
) -> None:
    datasource: MagicMock = _datasource()
    layer: MagicMock = datasource.semantic_layer.implementation
    layer.semantic_cache_scope = SemanticCacheScope.EXECUTION_CONTEXT
    execution_context: MagicMock = mocker.patch(
        "superset.semantic_layers.cache_host._execution_context",
        return_value=None,
    )

    assert build_cache_configuration(datasource) is None

    execution_context.return_value = SemanticCacheExecutionContext(
        "principal", ("role",), "host"
    )
    layer.get_semantic_cache_context_identity.return_value = None

    assert build_cache_configuration(datasource) is None


def test_cache_configuration_bypasses_disabled_caching() -> None:
    """``cache_timeout == -1`` means no caching; a backend would read the raw
    sentinel as "never expire", so containment must be bypassed entirely."""
    datasource: MagicMock = _datasource()
    datasource.cache_timeout = CACHE_DISABLED_TIMEOUT

    assert build_cache_configuration(datasource) is None


def test_cache_configuration_bypasses_disabled_caching_resolved_per_request() -> None:
    """A chart-level or custom ``-1`` reaches containment as the resolved
    timeout even when the datasource itself would cache, and must bypass."""
    datasource: MagicMock = _datasource()
    datasource.cache_timeout = 60

    assert (
        build_cache_configuration(datasource, cache_timeout=CACHE_DISABLED_TIMEOUT)
        is None
    )


def test_cache_configuration_prefers_resolved_timeout() -> None:
    """The resolved request timeout, not the datasource default, bounds how
    long a stored containment value may be reused."""
    datasource: MagicMock = _datasource()
    datasource.cache_timeout = 3600

    configuration: tuple[ViewMeta, ContainmentCapabilities] | None = (
        build_cache_configuration(datasource, cache_timeout=60)
    )
    assert configuration is not None
    assert configuration[0].timeout == 60

    fallback: tuple[ViewMeta, ContainmentCapabilities] | None = (
        build_cache_configuration(datasource)
    )
    assert fallback is not None
    assert fallback[0].timeout == 3600


def test_global_scope_yields_to_row_level_security(mocker: MockerFixture) -> None:
    """Global reuse rests on the provider's guarantee that results do not vary
    by principal; Superset RLS is a variation the provider cannot see."""
    datasource: MagicMock = _datasource()
    assert build_cache_configuration(datasource) is not None

    mocker.patch(
        "superset.semantic_layers.cache_host.security_manager.get_rls_cache_key",
        return_value=["region = 'GB'-group"],
    )

    assert build_cache_configuration(datasource) is None


def test_global_scope_follows_cache_query_by_user(
    app: Flask,
    mocker: MockerFixture,
) -> None:
    """GLOBAL containment follows the ``CACHE_QUERY_BY_USER`` partition.

    With the flag on, each logged-in user gets their own bucket, guests share
    one partition and anonymous requests share another. With the flag off every
    caller keeps the unpartitioned ``{"scope": "global"}`` key.
    """
    from superset.extensions import feature_flag_manager

    cache_by_user: dict[str, bool] = {"enabled": False}
    mocker.patch.object(
        feature_flag_manager,
        "is_feature_enabled",
        side_effect=lambda feature: (
            feature == "CACHE_QUERY_BY_USER" and cache_by_user["enabled"]
        ),
    )
    mocker.patch(
        "superset.semantic_layers.execution.security_manager.get_user_roles",
        return_value=[MagicMock(id=2)],
    )
    datasource: MagicMock = _datasource()

    def scope_identity_for(
        user: MagicMock, in_request: bool = True
    ) -> SemanticCacheScopeIdentity:
        # ``in_request=False`` resolves it as a background worker would.
        with app.test_request_context() if in_request else app.app_context():
            g.user = user
            configuration: tuple[ViewMeta, ContainmentCapabilities] | None = (
                build_cache_configuration(datasource)
            )
        assert configuration is not None
        return configuration[0].scope_identity

    alice: MagicMock = MagicMock(id=7, is_anonymous=False, is_guest_user=False)
    bob: MagicMock = MagicMock(id=8, is_anonymous=False, is_guest_user=False)
    guest: MagicMock = MagicMock(id=None, is_anonymous=False, is_guest_user=True)
    other_guest: MagicMock = MagicMock(id=None, is_anonymous=False, is_guest_user=True)
    anonymous: MagicMock = MagicMock(id=None, is_anonymous=True, is_guest_user=False)
    callers: list[MagicMock] = [alice, bob, guest, other_guest, anonymous]

    shared: SemanticCacheScopeIdentity = SemanticCacheIdentityFactory.scope(
        {"scope": "global"}
    )
    assert [scope_identity_for(user) for user in callers] == [shared] * len(callers)

    cache_by_user["enabled"] = True
    alice_key: SemanticCacheScopeIdentity = scope_identity_for(alice)
    bob_key: SemanticCacheScopeIdentity = scope_identity_for(bob)
    guest_key: SemanticCacheScopeIdentity = scope_identity_for(guest)
    anonymous_key: SemanticCacheScopeIdentity = scope_identity_for(anonymous)
    assert scope_identity_for(other_guest) == guest_key
    assert scope_identity_for(alice) == alice_key
    assert scope_identity_for(alice, in_request=False) == alice_key
    assert len({shared, alice_key, bob_key, guest_key, anonymous_key}) == 5


def test_secret_like_identity_material_bypasses_containment(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A provider that offers secret-like identity material must cost a bypass
    for the view, never a failed chart; the material is not echoed."""
    datasource: MagicMock = _datasource()
    layer: MagicMock = datasource.semantic_layer.implementation
    layer.get_semantic_cache_provider_identity.return_value = (
        SemanticCacheIdentityMaterial({"api_token_version": "v1-hunter2"})
    )

    with caplog.at_level("WARNING"):
        assert build_cache_configuration(datasource) is None

    assert "secret-like identity material" in caplog.text
    assert "hunter2" not in caplog.text
    assert "api_token_version" not in caplog.text


# A metadata observation identity, not a secret.
OBSERVATION: str = "observation-1"


def _definition_identity(
    token: object,
    discriminator: tuple[str, str] | None = None,
) -> object:
    datasource: MagicMock = _datasource()
    datasource.metadata_cache_token = token
    datasource.result_cache_discriminator = discriminator
    configuration: tuple[ViewMeta, ContainmentCapabilities] | None = (
        build_cache_configuration(datasource)
    )
    assert configuration is not None
    return configuration[0].definition_identity


def test_metadata_cache_token_is_part_of_definition_identity() -> None:
    """A metadata refresh changes the token, not ``changed_on``, so the token
    must key containment entries or results from the old metadata are reused."""
    legacy: object = SemanticCacheIdentityFactory.definition({"changed_on": "None"})
    first: object = _definition_identity("observation-1")
    second: object = _definition_identity("observation-2")
    assert first != second
    assert first != legacy
    assert _definition_identity("observation-1") == first


def test_result_discriminator_and_host_generation_both_partition_definition() -> None:
    unversioned: object = _definition_identity(OBSERVATION)
    first: object = _definition_identity(OBSERVATION, ("fixture", "v1"))
    changed_version: object = _definition_identity(OBSERVATION, ("fixture", "v2"))
    changed_provider: object = _definition_identity(OBSERVATION, ("other", "v1"))
    changed_generation: object = _definition_identity(
        "observation-2", ("fixture", "v1")
    )

    assert first != unversioned
    assert changed_version != first
    assert changed_provider != first
    assert changed_generation != first


def test_missing_host_metadata_token_bypasses_containment() -> None:
    """A provider token cannot substitute for a missing host generation."""
    datasource: MagicMock = _datasource()
    del datasource.metadata_cache_token
    datasource.implementation.metadata_cache_token = OBSERVATION
    assert build_cache_configuration(datasource) is None


@pytest.mark.parametrize("token", [None, "", 42])
def test_invalid_host_metadata_token_bypasses_containment(token: object) -> None:
    """Invalid host generations must never fall back to legacy reuse."""
    datasource: MagicMock = _datasource()
    datasource.metadata_cache_token = token
    datasource.implementation.metadata_cache_token = OBSERVATION
    assert build_cache_configuration(datasource) is None


def test_unavailable_host_metadata_token_bypasses_containment(
    mocker: MockerFixture,
) -> None:
    """An AttributeError from the token property is a miss, not a legacy key."""
    datasource: MagicMock = _datasource()
    del datasource.metadata_cache_token
    mocker.patch.object(
        type(datasource),
        "metadata_cache_token",
        new_callable=PropertyMock,
        side_effect=AttributeError,
        create=True,
    )
    assert build_cache_configuration(datasource) is None


def test_cache_identity_does_not_consult_provider_token_or_removed_adapter(
    mocker: MockerFixture,
) -> None:
    """The captured ORM host token works with legacy provider implementations."""
    datasource: MagicMock = _datasource()
    layer: MagicMock = datasource.semantic_layer.implementation
    mocker.patch.object(
        type(layer),
        "metadata_refresh",
        new_callable=PropertyMock,
        side_effect=AssertionError("removed adapter accessed"),
        create=True,
    )
    mocker.patch.object(
        type(datasource.implementation),
        "metadata_cache_token",
        new_callable=PropertyMock,
        side_effect=AssertionError("provider token accessed"),
        create=True,
    )
    configuration: tuple[ViewMeta, ContainmentCapabilities] | None = (
        build_cache_configuration(datasource)
    )
    assert configuration is not None
    assert configuration[0].definition_identity == _definition_identity(OBSERVATION)


def test_definition_digest_rotates_for_grouped_filter_format() -> None:
    """Pin the v6 digest, independently computed as SHA256 of its canonical input."""
    assert SemanticCacheIdentityFactory.definition({"changed_on": "None"}).digest == (
        "v6:1d2f7cac56934582ecc212b52952d3a21b955e57e09c3e2ab849016aadf166cf"
    )


def test_personal_oauth_cannot_opt_out_of_host_containment_partition(
    mocker: MockerFixture,
) -> None:
    """A GLOBAL provider declaration cannot share personal results across users."""
    datasource = _datasource()
    datasource.semantic_layer.implementation._superset_personal_oauth = True
    context = MagicMock(host_identity="first-user")
    mocker.patch(
        "superset.semantic_layers.cache_host._execution_context", return_value=context
    )
    first = build_cache_configuration(datasource)
    context.host_identity = "second-user"
    second = build_cache_configuration(datasource)
    assert first is not None
    assert second is not None
    assert first[0] != second[0]
