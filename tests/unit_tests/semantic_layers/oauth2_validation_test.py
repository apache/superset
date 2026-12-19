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

"""Reject invalid OAuth exchanges and preserve private draft lifecycle boundaries."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture
from superset_core.semantic_layers.layer import SemanticLayerAuthenticationRequiredError

from superset.extensions.storage.secret_model import ExtensionSecret
from superset.extensions.storage.secrets import SecretsState
from superset.semantic_layers import drafts, oauth2_client
from superset.semantic_layers.models import SemanticLayer
from superset.utils import json
from tests.unit_tests.semantic_layers.oauth2_client_test import response
from tests.unit_tests.semantic_layers.oauth2_fixtures import (
    Configuration,
    Provider,
)


@pytest.mark.parametrize(
    "user,guest,manager",
    [(None, False, True), (42, True, True), (42, False, False), (42, False, True)],
)
def test_private_draft_management_principals(
    mocker: MockerFixture, user: int | None, guest: bool, manager: bool
) -> None:
    """Only authenticated connection managers may create private drafts."""
    mocker.patch.object(drafts, "get_user_id", return_value=user)
    mocker.patch.object(drafts.security_manager, "is_guest_user", return_value=guest)
    mocker.patch.object(drafts.security_manager, "can_access", return_value=manager)
    if user is not None and not guest and manager:
        assert drafts.require_manager() == user
    else:
        with pytest.raises(ValueError, match="management permission"):
            drafts.require_manager()


@pytest.mark.parametrize("user,guest", [(None, False), (42, True), (42, False)])
def test_oauth_principal_must_be_interactive(
    mocker: MockerFixture, user: int | None, guest: bool
) -> None:
    """Guests and anonymous users cannot start a personal authorization flow."""
    mocker.patch.object(oauth2_client, "get_user_id", return_value=user)
    mocker.patch.object(
        oauth2_client.security_manager, "is_guest_user", return_value=guest
    )
    if user is not None and not guest:
        assert oauth2_client._authenticated_user() == user
    else:
        with pytest.raises(ValueError, match="signed-in user"):
            oauth2_client._authenticated_user()
        with pytest.raises(SemanticLayerAuthenticationRequiredError):
            oauth2_client.resolve_credentials(Provider, {})


@pytest.mark.parametrize("identifier", ["invalid", None, 42])
def test_invalid_draft_identifier_is_a_validation_error(
    flow: SimpleNamespace, identifier: Any
) -> None:
    """Malformed identifiers never escape the private-draft validation boundary."""
    with pytest.raises(ValueError, match="Invalid draft identifier"):
        drafts.load_draft(flow.session, identifier)


@pytest.mark.parametrize("missing", [False, True])
def test_edit_draft_loses_access_with_its_target(
    flow: SimpleNamespace, mocker: MockerFixture, missing: bool
) -> None:
    """Deleted or no-longer-editable connections cannot retain usable edit drafts."""
    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=False
    )
    layer = SemanticLayer(uuid=uuid4(), name="saved", type="test", configuration="{}")
    if not missing:
        flow.session.add(layer)
    flow.draft.target_uuid = layer.uuid
    flow.session.commit()
    with pytest.raises(ValueError, match="Connection is unavailable"):
        drafts.load_draft(flow.session, flow.identifier)
    with pytest.raises(ValueError, match="Connection is unavailable"):
        drafts.save_draft({"semantic_layer_uuid": str(layer.uuid), "configuration": {}})


@pytest.mark.parametrize(
    "change", ["same", "display", "destination", "invalid-same", "invalid-changed"]
)
def test_draft_updates_invalidate_only_changed_authentication(
    flow: SimpleNamespace, mocker: MockerFixture, change: str
) -> None:
    """Display-only edits retain grants; changing the token destination purges them."""
    SecretsState.set("token", "staged")
    generation = flow.draft.generation
    configuration = dict(flow.config)
    if change in {"destination", "invalid-changed"}:
        configuration["host"] = "https://other.example"
    elif change == "display":
        configuration["label"] = "Renamed"
    binding = mocker.spy(drafts, "auth_binding")
    if change.startswith("invalid"):
        binding.side_effect = ValueError
    draft = drafts.save_draft(
        {"type": "test", "configuration": configuration}, flow.identifier
    )
    if change.startswith("invalid"):
        binding.assert_called_once()
    changed = change in {"destination", "invalid-changed"}
    assert (draft.generation != generation) is changed
    assert SecretsState.get("token") == (None if changed else "staged")
    from sqlalchemy import func, select

    assert flow.session.scalar(
        select(func.count())
        .select_from(ExtensionSecret)
        .where(ExtensionSecret.resource == flow.identifier)
    ) == (0 if changed else 1)
    assert json.loads(draft.configuration) == configuration


def test_new_drafts_and_provider_auth_binding(
    flow: SimpleNamespace, mocker: MockerFixture
) -> None:
    """New connections have no saved baseline; non-OAuth providers bind full config."""
    draft = drafts.save_draft({"type": "test", "configuration": flow.config})
    assert draft.base_generation is None
    first = drafts.auth_binding("test", flow.config)
    assert first == drafts.auth_binding("test", {**flow.config, "label": "display"})
    mocker.patch.object(Provider, "get_oauth2_config", return_value=None)
    assert drafts.auth_binding("test", flow.config) != drafts.auth_binding(
        "test", {**flow.config, "label": "display"}
    )


def test_edit_draft_captures_existing_generation(
    flow: SimpleNamespace, mocker: MockerFixture
) -> None:
    """Opening an edit draft preserves a saved connection's existing grant identity."""
    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    mocker.patch.object(SemanticLayer, "raise_for_access")
    mocker.patch(
        "superset.commands.semantic_layer.update.unmask_stored_configuration",
        return_value=flow.config,
    )
    generation = uuid4()
    layer = SemanticLayer(
        uuid=uuid4(),
        name="saved",
        type="test",
        configuration=json.dumps(flow.config),
        credential_generation=generation,
    )
    flow.session.add(layer)
    flow.session.commit()
    draft = drafts.save_draft(
        {
            "semantic_layer_uuid": str(layer.uuid),
            "configuration": flow.config,
            "base_generation": str(generation),
        }
    )
    assert draft.base_generation == layer.credential_generation == generation


@pytest.mark.parametrize(
    "case", ["valid", "missing", "browser-stale", "interleaved", "existing-stale"]
)
def test_edit_draft_uses_one_locked_configuration_snapshot(
    flow: SimpleNamespace, mocker: MockerFixture, case: str
) -> None:
    """Both browser staleness and a change before row locking reject old drafts."""
    from sqlalchemy import select, update

    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    mocker.patch.object(SemanticLayer, "raise_for_access")
    layer = SemanticLayer(
        uuid=uuid4(), name="saved", type="test", configuration=json.dumps(flow.config)
    )
    flow.session.add(layer)
    flow.session.commit()
    baseline = layer.credential_generation
    identifier = None
    if case == "existing-stale":
        draft = drafts.save_draft(
            {
                "semantic_layer_uuid": str(layer.uuid),
                "configuration": flow.config,
                "base_generation": str(baseline),
            }
        )
        identifier = str(draft.uuid)
    body = {
        "semantic_layer_uuid": str(layer.uuid),
        "configuration": flow.config,
        "base_generation": str(baseline),
    }
    if case == "missing":
        del body["base_generation"]
    updated = {"host": "https://new.example"}
    target_id = layer.uuid
    flow.session.rollback()

    def edit() -> None:
        """Simulate another manager committing independently of the old reader."""
        with flow.engine.begin() as connection:
            connection.execute(
                update(SemanticLayer)
                .where(SemanticLayer.uuid == target_id)
                .values(
                    configuration=json.dumps(updated), credential_generation=uuid4()
                )
            )

    if case in {"browser-stale", "existing-stale"}:
        edit()
    elif case == "interleaved":
        original = drafts.lock_resource

        def edit_before_lock(*args: Any, **kwargs: Any) -> None:
            """Change the target immediately before acquiring its row lock."""
            edit()
            original(*args, **kwargs)

        mocker.patch.object(drafts, "lock_resource", side_effect=edit_before_lock)
    if case == "valid":
        assert drafts.save_draft(body).base_generation == baseline
    else:
        with pytest.raises(
            ValueError,
            match="^Connection changed while this dialog was open; reopen it$",
        ):
            drafts.save_draft(body, identifier)
        flow.session.rollback()
        if case != "missing":
            assert (
                json.loads(
                    flow.session.scalar(
                        select(SemanticLayer.configuration).where(
                            SemanticLayer.uuid == target_id
                        )
                    )
                )
                == updated
            )


@pytest.mark.parametrize("allow_internal", [False, True])
def test_authorization_redirect_requires_https_unless_explicitly_enabled(
    flow: SimpleNamespace, mocker: MockerFixture, allow_internal: bool
) -> None:
    """Browser redirects follow the explicit HTTP opt-in used by provider calls."""
    flow.app.config["SEMANTIC_LAYER_ALLOW_INTERNAL_HOSTS"] = allow_internal
    config = replace(
        Provider.get_oauth2_config(Configuration()),
        authorization_url="http://localhost:8000/authorize",
    )
    mocker.patch.object(Provider, "get_oauth2_config", return_value=config)
    if allow_internal:
        assert oauth2_client.start_authorization(
            Provider, flow.config, str(uuid4())
        ).startswith("http://localhost:8000/authorize?")
    else:
        with pytest.raises(ValueError, match="Invalid OAuth destination"):
            oauth2_client.start_authorization(Provider, flow.config, str(uuid4()))
    flow.transport.request.assert_not_called()


def test_draft_target_and_provider_are_immutable(
    flow: SimpleNamespace, mocker: MockerFixture
) -> None:
    """An existing draft cannot switch to another provider or become an edit draft."""
    with pytest.raises(ValueError, match="Unknown semantic layer type"):
        drafts.save_draft({"type": "unknown", "configuration": {}})
    mocker.patch.dict("superset.semantic_layers.registry.registry", {"other": Provider})
    with pytest.raises(ValueError, match="target cannot change"):
        drafts.save_draft(
            {"type": "other", "configuration": flow.config}, flow.identifier
        )


@pytest.mark.parametrize(
    "failure",
    [
        "configuration",
        "create-edit",
        "wrong-target",
        "stale-instance",
        "stale-database",
    ],
)
def test_promotion_rejects_mismatched_draft(
    flow: SimpleNamespace, mocker: MockerFixture, failure: str
) -> None:
    """Promotion requires matching config, target and both database/ORM baselines."""
    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    mocker.patch.object(SemanticLayer, "raise_for_access")
    layer = SemanticLayer(
        uuid=uuid4(), name="saved", type="test", configuration=json.dumps(flow.config)
    )
    flow.session.add(layer)
    flow.session.commit()
    if failure != "configuration":
        flow.draft.base_generation = layer.credential_generation
        flow.draft.target_uuid = layer.uuid
        flow.session.commit()
    if failure == "wrong-target":
        flow.draft.target_uuid = None
        flow.session.commit()
    if failure == "stale-instance":
        # Preserve a stale ORM generation while the locked database read is fresh.
        from sqlalchemy.orm.attributes import set_committed_value

        set_committed_value(layer, "credential_generation", uuid4())
    if failure == "stale-database":
        from sqlalchemy import update

        with flow.engine.begin() as connection:
            connection.execute(
                update(SemanticLayer)
                .where(SemanticLayer.uuid == layer.uuid)
                .values(credential_generation=uuid4())
            )
    with pytest.raises(
        ValueError,
        match=(
            "^Configuration changed; refresh the draft before saving$"
            if failure == "configuration"
            else "^An edit draft cannot create a connection$"
            if failure == "create-edit"
            else "^Connection changed while this dialog was open; reopen it$"
        ),
    ):
        drafts.promote_draft(
            flow.identifier,
            layer,
            {} if failure == "configuration" else flow.config,
            creating=failure in {"configuration", "create-edit"},
        )


@pytest.mark.parametrize(
    "destination",
    [
        "ftp://issuer.example",
        "https:///missing",
        "https://user@issuer.example",
        "https://issuer.example/#fragment",
    ],
)
def test_oauth_rejects_unsafe_destinations(destination: str) -> None:
    """Credential destinations must be absolute HTTP URLs without userinfo/fragments."""
    config = Provider.get_oauth2_config(Configuration())
    with pytest.raises(ValueError, match="Invalid OAuth destination"):
        oauth2_client._binding(replace(config, token_url=destination))


def test_oauth_requires_resource_destinations() -> None:
    """A provider must bind the origins that will receive its bearer credentials."""
    with pytest.raises(ValueError, match="resource origins"):
        oauth2_client._binding(
            replace(Provider.get_oauth2_config(Configuration()), resource_origins=())
        )


@pytest.mark.parametrize("state", ["", "x" * 257])
def test_invalid_state_is_refused_before_lookup(
    flow: SimpleNamespace, state: str
) -> None:
    """An absent or oversized OAuth state cannot consume a stored attempt."""
    with pytest.raises(ValueError, match="Invalid authorization state"):
        oauth2_client.consume_attempt(state)


def test_authorization_preserves_issuer_query_and_audience(
    flow: SimpleNamespace, mocker: MockerFixture
) -> None:
    """Public clients keep issuer query parameters, audience and PKCE without scopes."""
    config = replace(
        Provider.get_oauth2_config(Configuration()),
        authorization_url="https://auth.example/authorize?tenant=one",
        scopes=(),
        audience="warehouse",
    )
    mocker.patch.object(Provider, "get_oauth2_config", return_value=config)
    url = oauth2_client.start_authorization(Provider, flow.config, str(uuid4()))
    params = parse_qs(urlsplit(url).query)
    assert params["tenant"] == ["one"]
    assert params["audience"] == ["warehouse"]
    assert "scope" not in params


@pytest.mark.parametrize(
    "client_auth", ["client_secret_basic", "client_secret_post", "none", "invalid"]
)
def test_token_endpoint_client_authentication(
    flow: SimpleNamespace, client_auth: Any
) -> None:
    """Clients send only the credentials their declared authentication mode needs."""
    config = replace(
        Provider.get_oauth2_config(Configuration()), client_auth=client_auth
    )
    flow.transport.request.return_value = response("access")
    if client_auth == "invalid":
        with pytest.raises(ValueError, match="Unsupported OAuth client authentication"):
            oauth2_client._exchange(config, {"code": "code"})
        flow.transport.request.assert_not_called()
    else:
        assert (
            oauth2_client._exchange(config, {"code": "code"})["access_token"]
            == "access"  # noqa: S105 -- fake OAuth token
        )
        sent = flow.transport.request.call_args.kwargs
        if client_auth == "client_secret_basic":
            import base64

            assert (
                base64.b64decode(
                    sent["headers"]["Authorization"].removeprefix("Basic ")
                ).decode()
                == "client:client-secret"
            )
        else:
            assert "Authorization" not in sent["headers"]
        assert ("client_secret" in sent["form"]) is (
            client_auth == "client_secret_post"
        )


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"access_token": 42},
        {"access_token": ""},
        {"access_token": "access", "token_type": "mac"},
        {"access_token": "access", "expires_in": "bad"},
        {"access_token": "access", "expires_in": float("inf")},
        {"access_token": "access", "expires_in": 0},
        {"access_token": "access", "refresh_token": ""},
        {"access_token": "access", "refresh_token": 42},
        {"access_token": "access", "token_type": None},
    ],
)
def test_malformed_token_response_is_refused(
    flow: SimpleNamespace, payload: Any
) -> None:
    """Malformed token payloads never become usable credentials or leak raw errors."""
    flow.transport.request.return_value = SimpleNamespace(json=lambda: payload)
    with pytest.raises(ValueError, match="Invalid OAuth token response"):
        oauth2_client._exchange(Provider.get_oauth2_config(Configuration()), {})


def test_non_oauth_provider_retains_custom_actions(
    flow: SimpleNamespace, mocker: MockerFixture
) -> None:
    """Non-OAuth providers retain custom actions and receive no personal credentials."""
    mocker.patch.object(Provider, "get_oauth2_config", return_value=None)
    custom = mocker.patch.object(
        Provider, "get_configuration_actions", return_value=[], create=True
    )
    assert oauth2_client.configuration_actions(Provider, flow.config) == []
    custom.assert_called_once()
    assert oauth2_client.discovery_credentials(Provider, flow.config) == {}
    with pytest.raises(ValueError, match="no standard OAuth configuration"):
        oauth2_client.start_authorization(Provider, flow.config, str(uuid4()))
    with pytest.raises(ValueError, match="no standard OAuth configuration"):
        oauth2_client.resolve_credentials(Provider, flow.config)
    with pytest.raises(ValueError, match="Connection changed"):
        oauth2_client.finish_authorization(Provider, flow.config, {}, "code")


def test_disconnected_and_expired_grants_require_reauthorization(
    flow: SimpleNamespace, mocker: MockerFixture
) -> None:
    """Mismatched grants and expired tokens without refresh tokens cannot be reused."""
    for tokens in [
        None,
        {"binding": "other"},
        {
            "binding": oauth2_client._binding(
                Provider.get_oauth2_config(Configuration())
            ),
            "expires_at": 0,
            "refresh_token": None,
        },
    ]:
        SecretsState.set(oauth2_client.TOKEN_KEY, tokens)
        with pytest.raises(SemanticLayerAuthenticationRequiredError):
            oauth2_client.resolve_credentials(Provider, flow.config)
    assert SecretsState.get(oauth2_client.TOKEN_KEY) is None
    mocker.patch.object(SecretsState, "get", side_effect=ValueError)
    assert (
        oauth2_client.configuration_actions(Provider, flow.config)[0].status
        == "required"
    )


def test_callback_requires_a_claimed_attempt(
    flow: SimpleNamespace, mocker: MockerFixture
) -> None:
    """A lost conditional-delete race cannot exchange the same authorization code."""
    url = oauth2_client.start_authorization(Provider, flow.config, str(uuid4()))
    state = parse_qs(urlsplit(url).query)["state"][0]
    execute = oauth2_client.Session.execute

    def lose_claim(session: Any, statement: Any, *args: Any, **kwargs: Any) -> Any:
        """Simulate the SQLite conditional delete losing to another callback."""
        if getattr(statement, "is_delete", False):
            return SimpleNamespace(rowcount=0)
        return execute(session, statement, *args, **kwargs)

    mocker.patch.object(oauth2_client.Session, "execute", lose_claim)
    with pytest.raises(ValueError, match="^Authorization was already completed$"):
        oauth2_client.consume_attempt(state)


def test_sqlite_writer_reservation_is_dialect_specific(mocker: MockerFixture) -> None:
    """Row-locking databases must not issue SQLite's synthetic writer reservation."""
    from superset.semantic_layers.resource_lock import reserve_sqlite_writer

    connection = mocker.Mock()
    connection.dialect.name = "postgresql"
    reserve_sqlite_writer(connection, drafts.SemanticLayerDraft.__table__)
    connection.execute.assert_not_called()


@pytest.mark.parametrize("shared", [False, True])
def test_resource_locks_compile_for_row_locking_databases(
    mocker: MockerFixture, shared: bool
) -> None:
    """Saved-resource locks distinguish shared readers from lifecycle writers."""
    from sqlalchemy.dialects import postgresql

    from superset.semantic_layers.resource_lock import lock_resource

    connection = mocker.Mock()
    connection.dialect.name = "postgresql"
    lock_resource(connection, SemanticLayer.__table__, uuid4(), shared=shared)
    statement = connection.execute.call_args.args[0]
    assert ("FOR SHARE" if shared else "FOR UPDATE") in str(
        statement.compile(dialect=postgresql.dialect())
    )
    connection.execute.return_value.close.assert_called_once()


def test_connection_execution_has_no_personal_epoch(
    flow: SimpleNamespace, mocker: MockerFixture
) -> None:
    """Supporting OAuth does not make a connection-credential operation personal."""
    from superset_core.semantic_layers.context import ExecutionMethod

    from superset.semantic_layers import execution

    mocker.patch.object(
        execution, "current_host_execution_context", return_value=mocker.Mock()
    )
    mocker.patch.object(
        Provider,
        "supported_execution_methods",
        frozenset({ExecutionMethod.CONNECTION, ExecutionMethod.PERSONAL_OAUTH2}),
        create=True,
    )
    mocker.patch.object(Provider, "get_oauth2_config", return_value=None)
    assert (
        execution.personal_authorization_epoch(
            SemanticLayer(type="test", configuration="{}")
        )
        is None
    )


@pytest.mark.parametrize("value", [False, {}, "oauth2", 1])
def test_invalid_oauth_configuration_fails_closed(
    mocker: MockerFixture, value: Any
) -> None:
    """A malformed provider policy must not silently enable shared execution."""
    mocker.patch.object(Provider, "get_oauth2_config", return_value=value)
    with pytest.raises(ValueError, match="invalid OAuth2 configuration"):
        oauth2_client.oauth_config(Provider, {})
