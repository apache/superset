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

"""OAuth lifecycle tests with real private storage and isolated transactions."""

from __future__ import annotations

# ruff: noqa: S105, S106
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session
from superset_core.semantic_layers.transport import ProviderResponse

from superset.extensions.context import use_context
from superset.extensions.storage.secret_model import ExtensionSecret
from superset.extensions.storage.secrets import SecretsState, semantic_secret_resource
from superset.semantic_layers.drafts import promote_draft, SemanticLayerDraft
from superset.semantic_layers.models import SemanticLayer
from superset.semantic_layers.oauth2_client import (
    consume_attempt,
    finish_authorization,
    OAuth2Attempt,
    resolve_credentials,
    start_authorization,
    TOKEN_KEY,
)
from superset.utils import json
from tests.unit_tests.extensions.storage.conftest import (
    create_context,
    set_user,
)
from tests.unit_tests.semantic_layers.oauth2_fixtures import Configuration, Provider


def test_standard_oauth_requires_registered_extension_ownership(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Saving and connecting reject unowned providers, even in an ambient extension."""
    from superset.commands.semantic_layer.create import CreateSemanticLayerCommand
    from superset.commands.semantic_layer.exceptions import SemanticLayerInvalidError
    from superset.semantic_layers.registry import _extension_manifests

    manifest = _extension_manifests["test"]
    mocker.patch.dict(_extension_manifests, {"unrelated": manifest}, clear=True)
    dao = mocker.patch("superset.commands.semantic_layer.create.SemanticLayerDAO")
    dao.validate_uniqueness.return_value = True
    with pytest.raises(SemanticLayerInvalidError, match="rejected the configuration"):
        CreateSemanticLayerCommand(
            {"name": "Unowned", "type": "test", "configuration": flow.config}
        ).run()
    dao.create.assert_not_called()
    with pytest.raises(ValueError, match="extension-owned provider"):
        start_authorization(Provider, flow.config, str(uuid4()))
    assert flow.session.scalar(select(OAuth2Attempt)) is None
    from superset.semantic_layers.oauth2_client import configuration_actions

    action = configuration_actions(Provider, flow.config)[0]
    assert action.status == "error"
    assert action.required
    assert action.message is not None
    assert "extension-owned provider" in action.message


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        "configuration",
        1,
        {"configuration": []},
        {"configuration": {}, "type": []},
        {"configuration": {}, "semantic_layer_uuid": 42},
        {"configuration": {}, "semantic_layer_uuid": "bad"},
    ],
)
def test_malformed_drafts_fail_validation(flow: SimpleNamespace, body: Any) -> None:
    """Malformed JSON shapes fail with a controlled validation error."""
    from superset.semantic_layers.drafts import save_draft

    with pytest.raises(ValueError, match="Invalid configuration draft"):
        save_draft(body)


def test_cleanup_uses_one_cutoff_and_exact_bounded_candidates(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Crossing an expiry boundary cannot delete a draft without its secrets."""
    from superset.semantic_layers.drafts import prune_drafts

    now = datetime.utcnow()
    SecretsState.set("token", "expired")
    flow.draft.expires_on = now - timedelta(seconds=1)
    future_uuid = uuid4()
    flow.session.add(
        SemanticLayerDraft(
            uuid=future_uuid,
            user_fk=42,
            type="test",
            configuration="{}",
            generation=uuid4(),
            expires_on=now + timedelta(seconds=1),
        )
    )
    flow.session.commit()
    token = semantic_secret_resource.set(str(future_uuid))
    try:
        SecretsState.set("token", "future")
    finally:
        semantic_secret_resource.reset(token)
    clock = mocker.patch("superset.semantic_layers.drafts.datetime")
    clock.utcnow.side_effect = [now, now + timedelta(seconds=2)]
    prune_drafts(max_rows=1)
    flow.session.commit()
    clock.utcnow.assert_called_once()
    assert flow.session.get(SemanticLayerDraft, UUID(flow.identifier)) is None
    assert flow.session.get(SemanticLayerDraft, future_uuid) is not None
    assert [
        entry.resource for entry in flow.session.scalars(select(ExtensionSecret))
    ] == [str(future_uuid)]


def test_old_writer_generation_is_initialized_before_credentials(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """A rolling-deploy insert with NULL generation acquires its own namespace."""
    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    layer = SemanticLayer(
        uuid=uuid4(), name="legacy", type="test", configuration=json.dumps(flow.config)
    )
    flow.session.add(layer)
    flow.session.commit()
    identifier = layer.uuid
    flow.session.execute(
        update(SemanticLayer)
        .where(SemanticLayer.uuid == identifier)
        .values(
            credential_generation=None,
            changed_on=datetime(2020, 1, 1),
            changed_by_fk=43,
        )
    )
    flow.session.commit()
    token = semantic_secret_resource.set(str(identifier))
    try:
        SecretsState.set("token", "private")
        assert SecretsState.get("token") == "private"
    finally:
        semantic_secret_resource.reset(token)
    flow.session.expire_all()
    saved = flow.session.get(SemanticLayer, identifier)
    assert saved.credential_generation is not None
    assert saved.changed_on == datetime(2020, 1, 1)
    assert saved.changed_by_fk == 43


def test_concurrent_cleanup_workers_delete_disjoint_batches(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Two cleaners serialize bounded claims without leaving private rows behind."""
    from threading import Barrier

    from sqlalchemy.orm import scoped_session, sessionmaker

    from superset.semantic_layers import drafts

    SecretsState.set("token", "one")
    other = uuid4()
    flow.session.add(
        SemanticLayerDraft(
            uuid=other,
            user_fk=42,
            type="test",
            configuration="{}",
            generation=uuid4(),
            expires_on=datetime.utcnow() + timedelta(hours=1),
        )
    )
    flow.session.commit()
    token = semantic_secret_resource.set(str(other))
    try:
        SecretsState.set("token", "two")
    finally:
        semantic_secret_resource.reset(token)
    flow.session.execute(
        update(SemanticLayerDraft).values(
            expires_on=datetime.utcnow() - timedelta(seconds=1)
        )
    )
    flow.session.commit()
    flow.session.close()
    sessions = scoped_session(sessionmaker(bind=flow.engine))
    mocker.patch.object(drafts, "db", SimpleNamespace(session=sessions))
    barrier = Barrier(2)

    def cleanup() -> None:
        """Start each bounded batch on its own connection."""
        with flow.app.app_context():
            try:
                barrier.wait(timeout=10)
                drafts.prune_drafts(max_rows=1)
                sessions.commit()
            finally:
                sessions.remove()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: cleanup(), range(2)))
    with Session(flow.engine) as session:
        assert session.scalar(select(SemanticLayerDraft)) is None
        assert session.scalar(select(ExtensionSecret)) is None


def test_first_authorization_and_delete_leave_no_orphan(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Deletion waits on the resource even before its first secret is committed."""
    from threading import Event

    from sqlalchemy import event
    from sqlalchemy.orm import scoped_session, sessionmaker

    from superset.extensions.storage.secrets import encode_secret, locked_secret

    for hook in [
        "semantic_layer_after_insert",
        "semantic_layer_after_delete",
    ]:
        mocker.patch(f"superset.security_manager.{hook}")
    layer = SemanticLayer(
        uuid=uuid4(),
        name="delete-me",
        type="test",
        configuration=json.dumps(flow.config),
    )
    flow.session.add(layer)
    flow.session.commit()
    identifier = layer.uuid
    flow.session.close()
    sessions = scoped_session(sessionmaker(bind=flow.engine))
    store = SimpleNamespace(session=sessions)
    mocker.patch("superset.extensions.storage.secrets.db", store)
    writing, deleting, attempted, release = Event(), Event(), Event(), Event()

    def before_sql(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        many: bool,
    ) -> None:
        """Observe the deletion's blocking lock without depending on thread timing."""
        if not deleting.is_set():
            return
        if "semantic_layers" in statement and "FOR UPDATE" in statement:
            attempted.set()
        if connection.dialect.name == "sqlite" and statement.startswith(
            "UPDATE semantic_layers"
        ):
            attempted.set()

    def after_sql(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        many: bool,
    ) -> None:
        """The old implementation would reach this purge before locking the layer."""
        if deleting.is_set() and statement.startswith("DELETE FROM extension_secrets"):
            attempted.set()

    event.listen(flow.engine, "before_cursor_execute", before_sql)
    event.listen(flow.engine, "after_cursor_execute", after_sql)

    def authorize() -> None:
        """Hold the first authorization's resource and secret until deletion starts."""
        with flow.app.app_context(), use_context(create_context()):
            set_user(42)
            resource = semantic_secret_resource.set(str(identifier))
            try:
                with locked_secret(TOKEN_KEY) as (session, entry, scope):
                    entry.value = encode_secret(
                        {"access_token": "first"}, scope, session
                    )
                    writing.set()
                    assert release.wait(10)
            finally:
                semantic_secret_resource.reset(resource)
                sessions.remove()

    def delete_layer() -> None:
        """Use the actual ORM deletion hook in an independent transaction."""
        with flow.app.app_context(), Session(flow.engine) as session:
            target = session.get(SemanticLayer, identifier)
            deleting.set()
            session.delete(target)
            session.commit()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            writer = pool.submit(authorize)
            assert writing.wait(10)
            deletion = pool.submit(delete_layer)
            assert deleting.wait(10)
            assert attempted.wait(10)
            release.set()
            writer.result(timeout=15)
            deletion.result(timeout=15)
        with Session(flow.engine) as session:
            assert session.get(SemanticLayer, identifier) is None
            assert (
                session.scalar(
                    select(ExtensionSecret).where(
                        ExtensionSecret.resource == str(identifier)
                    )
                )
                is None
            )
    finally:
        release.set()
        sessions.remove()
        event.remove(flow.engine, "before_cursor_execute", before_sql)
        event.remove(flow.engine, "after_cursor_execute", after_sql)


def test_cleanup_waits_for_promotion_and_preserves_saved_credentials(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Cleanup cannot act on a draft claimed by a save before its expiry."""
    from threading import Event

    from sqlalchemy.orm import scoped_session, sessionmaker

    from superset.semantic_layers import drafts

    now = datetime.utcnow()
    flow.draft.expires_on = now + timedelta(seconds=1)
    flow.session.commit()
    SecretsState.set("token", "saved")
    flow.session.close()
    sessions = scoped_session(sessionmaker(bind=flow.engine))
    mocker.patch.object(drafts, "db", SimpleNamespace(session=sessions))
    clock = mocker.patch.object(drafts, "datetime")
    clock.utcnow.return_value = now
    claimed, cleaning, release = Event(), Event(), Event()
    original_load = drafts.load_draft

    def claim(*args: Any, **kwargs: Any) -> SemanticLayerDraft:
        """Pause after the promotion has acquired and validated its draft."""
        draft = original_load(*args, **kwargs)
        claimed.set()
        assert release.wait(10)
        return draft

    mocker.patch.object(drafts, "load_draft", side_effect=claim)
    mocker.patch("superset.security_manager.semantic_layer_after_insert")

    def promote() -> None:
        """Complete a save which began while the draft was still valid."""
        with flow.app.app_context():
            try:
                layer = SemanticLayer(
                    type="test", name="promoted", configuration=json.dumps(flow.config)
                )
                drafts.promote_draft(flow.identifier, layer, flow.config, creating=True)
                sessions.add(layer)
                sessions.commit()
            finally:
                sessions.remove()

    def cleanup() -> None:
        """Try cleanup after expiry while the earlier promotion owns the row."""
        with flow.app.app_context():
            try:
                cleaning.set()
                drafts.prune_drafts()
                sessions.commit()
            finally:
                sessions.remove()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            promotion = pool.submit(promote)
            assert claimed.wait(10)
            clock.utcnow.return_value = now + timedelta(seconds=2)
            cleanup_future = pool.submit(cleanup)
            assert cleaning.wait(10)
            release.set()
            promotion.result(timeout=15)
            cleanup_future.result(timeout=15)
        with Session(flow.engine) as session:
            assert session.get(SemanticLayer, UUID(flow.identifier)) is not None
            assert session.get(SemanticLayerDraft, UUID(flow.identifier)) is None
            assert (
                session.scalar(
                    select(ExtensionSecret).where(
                        ExtensionSecret.resource == flow.identifier
                    )
                )
                is not None
            )
    finally:
        release.set()
        sessions.remove()


@pytest.mark.parametrize("size", [37000, 65534])
def test_allowed_secret_sizes_survive_encryption_expansion(
    flow: SimpleNamespace, size: int
) -> None:
    """The plaintext limit must remain writable after encryption exceeds 64 KiB."""
    value = "x" * size
    SecretsState.set("large", value)
    assert SecretsState.get("large") == value
    with Session(flow.engine) as reader:
        entry = reader.scalar(
            select(ExtensionSecret).where(ExtensionSecret.key == "large")
        )
        assert entry is not None
        assert len(entry.value) > 65535


def test_one_users_slow_refresh_does_not_lock_out_other_users(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Shared resource locks allow independent users to obtain their own secrets."""
    from threading import Event

    from sqlalchemy.orm import scoped_session, sessionmaker

    from superset.extensions.storage.secrets import encode_secret, locked_secret

    if flow.engine.dialect.name == "sqlite":
        pytest.skip("SQLite serializes writers instead of supporting shared row locks")
    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    layer = SemanticLayer(
        uuid=uuid4(), name="shared", type="test", configuration=json.dumps(flow.config)
    )
    flow.session.add(layer)
    flow.session.commit()
    identifier = str(layer.uuid)
    flow.session.close()
    sessions = scoped_session(sessionmaker(bind=flow.engine))
    mocker.patch(
        "superset.extensions.storage.secrets.db", SimpleNamespace(session=sessions)
    )
    held, release = Event(), Event()

    def refresh(user: int) -> None:
        """Hold one user's exchange while another user writes independently."""
        with flow.app.test_request_context(), use_context(create_context()):
            set_user(user)
            resource = semantic_secret_resource.set(identifier)
            try:
                with locked_secret(TOKEN_KEY) as (session, entry, scope):
                    entry.value = encode_secret(
                        {"access_token": str(user)}, scope, session
                    )
                    if user == 42:
                        held.set()
                        assert release.wait(10)
            finally:
                semantic_secret_resource.reset(resource)
                sessions.remove()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(refresh, 42)
        try:
            assert held.wait(10)
            pool.submit(refresh, 43).result(timeout=5)
        finally:
            release.set()
        first.result(timeout=10)
    with Session(flow.engine) as reader:
        assert {
            row.user_fk
            for row in reader.scalars(
                select(ExtensionSecret).where(ExtensionSecret.resource == identifier)
            )
        } == {42, 43}


def response(access: str, refresh: str | None = "rotated") -> ProviderResponse:
    """Build a bounded token response returned by the host transport."""
    payload = {"access_token": access, "expires_in": 3600, "token_type": "Bearer"}
    if refresh is not None:
        payload["refresh_token"] = refresh
    return ProviderResponse(
        200, {}, json.dumps(payload).encode(), "https://auth.example/token"
    )


def test_reconnect_rotates_all_cache_identities_but_refresh_does_not(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Warm A entries cannot be reused after the same user authorizes account B."""
    from superset_core.semantic_layers.context import ExecutionMethod
    from superset_core.semantic_layers.layer import (
        SemanticCacheCapabilities,
        SemanticCacheIdentityMaterial,
        SemanticCacheResponsibility,
        SemanticCacheScope,
    )

    from superset.datasource.api import _column_values_cache_key
    from superset.semantic_layers.cache_host import build_cache_configuration
    from superset.semantic_layers.execution import (
        personal_authorization_epoch,
        SemanticBindingMemo,
    )
    from superset.semantic_layers.models import SemanticView
    from tests.unit_tests.semantic_layers.conftest import make_execution_context

    mocker.patch(
        "superset.semantic_layers.execution.current_host_execution_context",
        return_value=make_execution_context(principal_id="42", is_guest=False),
    )
    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    mocker.patch("superset.security_manager.get_rls_cache_key", return_value=[])
    mocker.patch(
        "superset.semantic_layers.cache_host._execution_context",
        return_value=SimpleNamespace(host_identity="alice"),
    )
    mocker.patch(
        "superset.semantic_layers.execution.db", SimpleNamespace(session=flow.session)
    )
    mocker.patch.object(
        Provider,
        "supported_execution_methods",
        frozenset({ExecutionMethod.PERSONAL_OAUTH2}),
        create=True,
    )
    mocker.patch.object(Provider, "result_cache_version", None, create=True)
    bound = mocker.Mock()
    bound.semantic_cache_responsibility = SemanticCacheResponsibility.SUPERSET
    bound.semantic_cache_scope = SemanticCacheScope.GLOBAL
    bound.semantic_cache_capabilities = SemanticCacheCapabilities()
    bound.get_semantic_cache_provider_identity.return_value = (
        SemanticCacheIdentityMaterial({"provider": "test"})
    )
    construct = mocker.patch.object(
        Provider, "from_configuration", return_value=bound, create=True
    )
    mocker.patch.object(
        SemanticView, "uid", new_callable=mocker.PropertyMock, return_value="view"
    )
    layer = SemanticLayer(
        uuid=UUID(flow.identifier),
        name="cache",
        type="test",
        configuration=json.dumps(flow.config),
        credential_generation=flow.draft.generation,
    )
    flow.session.add(layer)
    flow.session.delete(flow.draft)
    flow.session.commit()
    flow.app.config["SEMANTIC_LAYER_CACHE_NAMESPACE"] = "oauth-cache-test"
    view = SemanticView(uuid=uuid4(), semantic_layer=layer)

    def connect(account: str) -> None:
        """Perform the actual host authorization completion for this account."""
        url = start_authorization(Provider, flow.config, str(uuid4()))
        state = parse_qs(urlsplit(url).query)["state"][0]
        payload = consume_attempt(state)
        flow.transport.request.return_value = response(account)
        finish_authorization(Provider, flow.config, payload, account)

    def identities() -> tuple[Any, ...]:
        """Represent a new request while preserving the warmed cache entries."""
        flow.session.rollback()
        flow.session.info.pop("semantic_authorization_epochs", None)
        result = tuple(view.get_extra_cache_keys({}))
        filters = _column_values_cache_key(view, {"col": "region"})
        containment = build_cache_configuration(view)
        assert containment is not None
        SemanticBindingMemo.for_layer(layer).bind(layer)
        provider_metadata = construct.call_args.kwargs["cache_token"]
        return result, filters, containment[0], provider_metadata

    connect("account-a")
    account_a = identities()
    alice_epoch = personal_authorization_epoch(layer)
    # A fresh read of the same grant reuses every identity without HTTP refresh.
    flow.transport.request.reset_mock()
    assert identities() == account_a
    flow.transport.request.assert_not_called()
    connect("account-b")
    account_b = identities()
    assert all(
        before != after for before, after in zip(account_a, account_b, strict=True)
    )
    assert personal_authorization_epoch(layer) != alice_epoch
    epoch_b = personal_authorization_epoch(layer)
    with Session(flow.engine) as session:
        entry = session.scalar(
            select(ExtensionSecret).where(ExtensionSecret.key == TOKEN_KEY)
        )
        from superset.extensions.storage.secrets import (
            decode_secret,
            encode_secret,
            SecretScope,
        )

        scope = SecretScope(
            entry.extension_id, entry.user_fk, entry.resource, entry.generation
        )
        tokens = decode_secret(entry, scope, session)
        tokens["expires_at"] = time.time() - 1
        entry.value = encode_secret(tokens, scope, session)
        session.commit()
    flow.transport.request.return_value = response("refreshed-b")
    resolve_credentials(Provider, flow.config, expected_epoch=epoch_b)
    assert identities() == account_b
    # An operation pinned before reconnect must not run using a different grant.
    from superset.exceptions import QueryObjectValidationError

    with pytest.raises(QueryObjectValidationError, match="Authorization changed"):
        resolve_credentials(Provider, flow.config, expected_epoch=alice_epoch)


def test_pkce_state_and_host_callback(flow: SimpleNamespace) -> None:
    """State is opaque, one-use, and the verifier never reaches the browser."""
    tab = str(uuid4())
    url = start_authorization(Provider, flow.config, tab)
    query = parse_qs(urlsplit(url).query)
    assert query["code_challenge_method"] == ["S256"]
    assert "client-secret" not in url
    assert "code_verifier" not in query
    payload = consume_attempt(query["state"][0])
    assert payload["resource"] == flow.identifier
    assert payload["tab_id"] == tab
    with pytest.raises(ValueError, match="already completed"):
        consume_attempt(query["state"][0])
    flow.transport.request.return_value = response("access")
    assert finish_authorization(Provider, flow.config, payload, "code") == tab
    sent = flow.transport.request.call_args.kwargs
    assert sent["form"]["code_verifier"] == payload["verifier"]
    assert sent["form"]["grant_type"] == "authorization_code"
    assert sent["budget"].max_bytes == 65536
    credentials = resolve_credentials(Provider, flow.config)
    assert credentials.access_token == "access"
    assert "access" not in repr(credentials)


@pytest.mark.parametrize(
    "change", ["generation", "configuration", "user", "expiry", "namespace"]
)
def test_reject_obsolete_or_wrong_identity_callback(
    flow: SimpleNamespace, mocker: Any, change: str
) -> None:
    """Callbacks bind the user, customer, configuration and generation."""
    target = start_authorization(Provider, flow.config, str(uuid4()))
    nonce = parse_qs(urlsplit(target).query)["state"][0]
    if change == "user":
        mocker.patch(
            "superset.semantic_layers.oauth2_client._authenticated_user",
            return_value=43,
        )
    elif change == "expiry":
        with Session(flow.engine) as session:
            session.execute(
                update(OAuth2Attempt).values(
                    expires_on=datetime.utcnow() - timedelta(seconds=1)
                )
            )
            session.commit()
    elif change == "namespace":
        mocker.patch(
            "superset.semantic_layers.oauth2_client.metadata_namespace",
            return_value="customer-b",
        )
    if change in {"user", "expiry", "namespace"}:
        with pytest.raises(ValueError, match="Authorization"):
            consume_attempt(nonce)
    else:
        payload = consume_attempt(nonce)
        if change == "generation":
            with Session(flow.engine) as session:
                session.execute(update(SemanticLayerDraft).values(generation=uuid4()))
                session.commit()
        config = (
            {"host": "https://changed.example"}
            if change == "configuration"
            else flow.config
        )
        with pytest.raises(ValueError, match="Connection changed"):
            finish_authorization(Provider, config, payload, "code")
    flow.transport.request.assert_not_called()


def test_refresh_rereads_and_preserves_rotating_token(flow: SimpleNamespace) -> None:
    """An independent refresh is durable and omitted refresh tokens are retained."""
    from superset.semantic_layers.oauth2_client import _binding

    SecretsState.set(
        TOKEN_KEY,
        {
            "access_token": "old",
            "refresh_token": "refresh",
            "expires_at": time.time() - 1,
            "binding": _binding(Provider.get_oauth2_config(Configuration())),
        },
    )
    assert SecretsState.get(TOKEN_KEY)["access_token"] == "old"
    flow.transport.request.return_value = response("new", None)
    assert resolve_credentials(Provider, flow.config).access_token == "new"
    flow.session.rollback()
    assert SecretsState.get(TOKEN_KEY)["refresh_token"] == "refresh"
    assert SecretsState.get(TOKEN_KEY)["access_token"] == "new"
    assert resolve_credentials(Provider, flow.config).access_token == "new"
    flow.transport.request.assert_called_once()


def test_new_connection_consumes_draft_without_copying_credentials(
    flow: SimpleNamespace,
) -> None:
    """A saved layer reuses the reserved draft identity and tokens."""
    SecretsState.set("example", "personal")
    layer = SemanticLayer(
        type="test", name="saved", configuration=json.dumps(flow.config)
    )
    promote_draft(flow.identifier, layer, flow.config, creating=True)
    assert str(layer.uuid) == flow.identifier
    assert layer.credential_generation == flow.draft.generation
    flow.session.flush()
    assert flow.session.get(SemanticLayerDraft, UUID(flow.identifier)) is None
    assert flow.session.scalar(select(ExtensionSecret)).resource == str(layer.uuid)
    flow.session.rollback()


def test_layers_do_not_share_fixed_token_keys(flow: SimpleNamespace) -> None:
    """The same extension and user cannot read another layer's fixed key."""
    SecretsState.set("token", "first")
    other_id = uuid4()
    with Session(flow.engine) as session:
        session.add(
            SemanticLayerDraft(
                uuid=other_id,
                user_fk=42,
                type="test",
                configuration=json.dumps(flow.config),
                generation=uuid4(),
                expires_on=datetime.utcnow() + timedelta(hours=1),
            )
        )
        session.commit()
    token = semantic_secret_resource.set(str(other_id))
    try:
        assert SecretsState.get("token") is None
    finally:
        semantic_secret_resource.reset(token)


@pytest.mark.parametrize("spelling", ["upper", "hex"])
def test_draft_secret_resource_is_canonical(
    flow: SimpleNamespace, spelling: str
) -> None:
    """Equivalent UUID spellings share grants and lifecycle cleanup."""
    from superset.semantic_layers.drafts import discard_draft

    identifier = UUID(flow.identifier)
    resource = semantic_secret_resource.set(
        str(identifier).upper() if spelling == "upper" else identifier.hex
    )
    try:
        SecretsState.set("token", "personal")
    finally:
        semantic_secret_resource.reset(resource)
    assert SecretsState.get("token") == "personal"
    with Session(flow.engine) as reader:
        assert reader.scalar(select(ExtensionSecret.resource)) == str(identifier)
    discard_draft(identifier.hex)
    with Session(flow.engine) as reader:
        assert reader.scalar(select(ExtensionSecret)) is None


def test_secret_scope_is_rechecked_after_primary_key_lock(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """A row moved between the lookup and relock is retried in a fresh session."""
    SecretsState.set("token", "personal")
    scalar = Session.scalar
    moved = False

    def relock(session: Session, statement: Any, *args: Any, **kwargs: Any) -> Any:
        """Simulate a concurrent change visible only after acquiring the lock."""
        nonlocal moved
        entry = scalar(session, statement, *args, **kwargs)
        if (
            not moved
            and isinstance(entry, ExtensionSecret)
            and statement._for_update_arg is not None  # pylint: disable=protected-access
        ):
            entry.key = "other"
            moved = True
        return entry

    mocker.patch.object(Session, "scalar", relock)
    SecretsState.set("token", "updated")
    assert moved
    assert SecretsState.get("token") == "updated"


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("deleted_during_read", [False, True])
def test_read_preserves_legacy_generation_until_draft_creation(
    flow: SimpleNamespace, mocker: Any, existing: bool, deleted_during_read: bool
) -> None:
    """Reading is side-effect free; an intentional Connect initializes a draft."""
    from superset.semantic_layers.api import _serialize_layer
    from superset.semantic_layers.drafts import save_draft

    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    mocker.patch.object(SemanticLayer, "raise_for_access")
    mocker.patch.object(SemanticLayer, "changed_on_delta_humanized", return_value="")
    mocker.patch(
        "superset.semantic_layers.api._mask_configuration",
        side_effect=lambda layer, config: config,
    )
    layer = SemanticLayer(
        uuid=uuid4(), name="legacy", type="test", configuration=json.dumps(flow.config)
    )
    flow.session.add(layer)
    flow.session.commit()
    if not existing:
        flow.session.execute(
            update(SemanticLayer)
            .where(SemanticLayer.uuid == layer.uuid)
            .values(credential_generation=None)
        )
        flow.session.commit()
    audit_before = layer.changed_on, layer.changed_by_fk
    if deleted_during_read:
        # Simulate deletion after a list query loaded its rows, before serialization.
        with flow.engine.begin() as connection:
            connection.execute(
                delete(SemanticLayer).where(SemanticLayer.uuid == layer.uuid)
            )
    serialized = _serialize_layer(layer)
    baseline = layer.credential_generation
    assert serialized["credential_generation"] == (str(baseline) if baseline else None)
    assert (baseline is not None) is existing
    assert not flow.session.dirty
    if deleted_during_read:
        assert serialized["uuid"] == str(layer.uuid)
        return
    resource = semantic_secret_resource.set(str(layer.uuid))
    try:
        assert SecretsState.get("token") is None
    finally:
        semantic_secret_resource.reset(resource)
    flow.session.refresh(layer)
    assert layer.credential_generation == baseline
    assert (layer.changed_on, layer.changed_by_fk) == audit_before
    draft = save_draft(
        {
            "semantic_layer_uuid": str(layer.uuid),
            "base_generation": str(baseline) if baseline else None,
            "configuration": flow.config,
        }
    )
    assert draft.base_generation is not None
    flow.session.refresh(layer)
    assert (layer.changed_on, layer.changed_by_fk) == audit_before
    if existing:
        assert draft.base_generation == baseline


def test_generation_initialization_rejects_deleted_layer(flow: SimpleNamespace) -> None:
    """An editor cannot initialize a connection deleted before acquiring its lock."""
    from superset.semantic_layers.resource_lock import initialize_generation

    layer = SemanticLayer(uuid=uuid4(), credential_generation=None)
    with pytest.raises(ValueError, match="unavailable"):
        initialize_generation(layer, flow.session)


def test_generation_initialization_preserves_initialized_layer(
    flow: SimpleNamespace,
) -> None:
    """Repeated initialization leaves an existing configuration baseline intact."""
    from superset.semantic_layers.resource_lock import initialize_generation

    generation = uuid4()
    layer = SemanticLayer(uuid=uuid4(), credential_generation=generation)
    assert initialize_generation(layer, flow.session) == (generation, False)
    assert not flow.session.dirty


@pytest.mark.parametrize("browser_baseline", [False, True])
@pytest.mark.parametrize("concurrent_edit", [False, True])
def test_legacy_update_keeps_generation_from_initialization_snapshot(
    flow: SimpleNamespace,
    mocker: Any,
    browser_baseline: bool,
    concurrent_edit: bool,
) -> None:
    """Only our own NULL initialization may replace a browser's NULL baseline."""
    from superset.commands.semantic_layer.exceptions import SemanticLayerInvalidError
    from superset.commands.semantic_layer.update import UpdateSemanticLayerCommand
    from superset.semantic_layers import resource_lock

    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    layer = SemanticLayer(
        uuid=uuid4(), name="legacy", type="test", configuration=json.dumps(flow.config)
    )
    flow.session.add(layer)
    flow.session.commit()
    flow.session.execute(
        update(SemanticLayer)
        .where(SemanticLayer.uuid == layer.uuid)
        .values(credential_generation=None)
    )
    flow.session.commit()
    assert layer.credential_generation is None
    identifier = layer.uuid
    initialize = resource_lock.initialize_generation

    def race(*args: Any, **kwargs: Any) -> tuple[UUID, bool]:
        """Commit another editor's save after the initial read but before the lock."""
        if concurrent_edit:
            with flow.engine.begin() as connection:
                connection.execute(
                    update(SemanticLayer)
                    .where(SemanticLayer.uuid == identifier)
                    .values(
                        credential_generation=uuid4(),
                        configuration=json.dumps({"host": "https://new.example"}),
                    )
                )
        return initialize(*args, **kwargs)

    mocker.patch.object(resource_lock, "initialize_generation", side_effect=race)
    mocker.patch(
        "superset.commands.semantic_layer.update._load_modifiable_layer",
        return_value=layer,
    )
    mocker.patch(
        "superset.commands.semantic_layer.update.unmask_stored_configuration",
        side_effect=lambda stored, submitted, kind: submitted,
    )
    mocker.patch("superset.commands.semantic_layer.update.validate_configuration")
    dao = mocker.patch("superset.commands.semantic_layer.update.SemanticLayerDAO")
    mocker.patch(
        "superset.commands.semantic_layer.update.db",
        SimpleNamespace(session=flow.session),
    )
    refresh = mocker.spy(flow.session, "refresh")
    command = UpdateSemanticLayerCommand(
        str(identifier),
        {
            "configuration": {"host": "https://submitted.example"},
            **({"base_generation": None} if browser_baseline else {}),
        },
    )
    validated = command._validated_model_and_properties()  # noqa: SLF001
    refresh.assert_not_called()
    # ``run()`` consumes what validation returned; replay that one snapshot.
    mocker.patch.object(
        command, "_validated_model_and_properties", return_value=validated
    )
    if browser_baseline and concurrent_edit:
        with pytest.raises(SemanticLayerInvalidError, match="Connection changed"):
            command.run()
        dao.update.assert_not_called()
        assert json.loads(layer.configuration)["host"] == "https://new.example"
    else:
        mocker.patch.object(layer, "clear_metadata_cache")
        command.run()
        dao.update.assert_called_once()


def test_draft_rechecks_target_after_lock(flow: SimpleNamespace, mocker: Any) -> None:
    """A connection deleted after the access probe cannot produce an edit draft."""
    from superset.semantic_layers.drafts import _draft_target

    layer = SemanticLayer(uuid=uuid4(), credential_generation=uuid4())
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    mocker.patch.object(SemanticLayer, "raise_for_access")
    mocker.patch.object(flow.session, "scalar", side_effect=[layer, None])
    with pytest.raises(ValueError, match="unavailable"):
        _draft_target({"semantic_layer_uuid": layer.uuid}, None)


def test_invalid_oauth_policy_does_not_break_action_status(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """A stored grant with an invalid destination still leaves the form usable."""
    from superset.semantic_layers.oauth2_client import configuration_actions

    SecretsState.set(TOKEN_KEY, {"binding": "old"})
    mocker.patch(
        "superset.semantic_layers.oauth2_client._binding", side_effect=ValueError
    )
    assert configuration_actions(Provider, flow.config)[0].status == "required"


def test_oauth_destination_policy_is_validated_on_save(flow: SimpleNamespace) -> None:
    """An invalid HTTP destination cannot be persisted, but local testing can opt in."""
    from typing import cast

    from superset_core.semantic_layers.layer import SemanticLayer as SemanticLayerABC

    from superset.commands.semantic_layer.exceptions import SemanticLayerInvalidError
    from superset.commands.semantic_layer.utils import validate_configuration

    provider = cast(type[SemanticLayerABC[Any, Any]], Provider)
    flow.app.config["SEMANTIC_LAYER_ALLOW_INTERNAL_HOSTS"] = False
    with pytest.raises(SemanticLayerInvalidError, match="Provider rejected"):
        validate_configuration(provider, {"host": "http://localhost:8000"})
    flow.app.config["SEMANTIC_LAYER_ALLOW_INTERNAL_HOSTS"] = True
    validate_configuration(provider, {"host": "http://localhost:8000"})


def test_concurrent_requests_exchange_a_rotating_token_once(
    flow: SimpleNamespace,
) -> None:
    """Concurrent requests reread the winner after its rotating-token refresh."""
    from superset.semantic_layers.oauth2_client import _binding

    SecretsState.set(
        TOKEN_KEY,
        {
            "access_token": "old",
            "refresh_token": "single-use",
            "expires_at": time.time() - 1,
            "binding": _binding(Provider.get_oauth2_config(Configuration())),
        },
    )
    flow.transport.request.return_value = response("winner")
    flow.session.rollback()

    def resolve() -> str:
        """Model a separate web/worker execution context."""
        with flow.app.app_context(), use_context(create_context()):
            set_user(42)
            token = semantic_secret_resource.set(flow.identifier)
            try:
                return resolve_credentials(Provider, flow.config).access_token
            finally:
                semantic_secret_resource.reset(token)

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: resolve(), range(4))) == ["winner"] * 4
    flow.transport.request.assert_called_once()


def test_saved_layer_refresh_serializes_the_same_secret(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Shared layer locks still serialize refreshes of one user's existing grant."""
    from threading import Event

    from sqlalchemy.orm import scoped_session, sessionmaker

    from superset.semantic_layers.oauth2_client import _binding

    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    layer = SemanticLayer(
        uuid=uuid4(), name="shared", type="test", configuration=json.dumps(flow.config)
    )
    flow.session.add(layer)
    flow.session.commit()
    identifier = str(layer.uuid)
    resource = semantic_secret_resource.set(identifier)
    try:
        SecretsState.set(
            TOKEN_KEY,
            {
                "access_token": "old",
                "refresh_token": "single-use",
                "expires_at": time.time() - 1,
                "binding": _binding(Provider.get_oauth2_config(Configuration())),
            },
        )
    finally:
        semantic_secret_resource.reset(resource)
    flow.session.close()
    sessions = scoped_session(sessionmaker(bind=flow.engine))
    store = SimpleNamespace(session=sessions)
    mocker.patch("superset.extensions.storage.secrets.db", store)
    mocker.patch("superset.semantic_layers.oauth2_client.db", store)
    exchanging, release, second_started = Event(), Event(), Event()

    def exchange(*args: Any, **kwargs: Any) -> ProviderResponse:
        """Keep the first exchange in flight until the competing request starts."""
        exchanging.set()
        assert release.wait(10)
        return response("winner")

    flow.transport.request.side_effect = exchange

    def resolve(second: bool = False) -> str:
        """Use independent worker sessions for the same resource and principal."""
        with flow.app.test_request_context(), use_context(create_context()):
            set_user(42)
            resource = semantic_secret_resource.set(identifier)
            try:
                if second:
                    second_started.set()
                return resolve_credentials(Provider, flow.config).access_token
            finally:
                semantic_secret_resource.reset(resource)
                sessions.remove()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(resolve)
        try:
            assert exchanging.wait(10)
            second = pool.submit(resolve, True)
            assert second_started.wait(5)
            # Give the second SELECT time to reach the secret lock. Without it,
            # both requests exchange the same single-use refresh token.
            time.sleep(0.3)
            assert flow.transport.request.call_count == 1
        finally:
            release.set()
        assert first.result(timeout=10) == second.result(timeout=10) == "winner"
    flow.transport.request.assert_called_once()


def test_refused_personal_principals_get_no_authorization_link(
    flow: SimpleNamespace, mocker: Any
) -> None:
    """Embedded and anonymous callers receive a non-interactive refusal."""
    from superset_core.semantic_layers.layer import (
        SemanticLayerAuthenticationRequiredError,
    )

    from superset.exceptions import SupersetSecurityException
    from superset.semantic_layers.oauth2 import check_for_oauth2

    mocker.patch("superset.utils.core.get_user_id", return_value=None)
    with pytest.raises(SupersetSecurityException) as raised:
        with check_for_oauth2(flow.identifier):
            raise SemanticLayerAuthenticationRequiredError("oauth2")
    assert raised.value.error.error_type.value != "OAUTH2_REDIRECT"


@pytest.mark.parametrize("draft_state", ["new", "existing", "stale"])
def test_old_writer_edit_promotes_reachable_credentials(
    flow: SimpleNamespace, mocker: Any, draft_state: str
) -> None:
    """NULL-generation edits acquire a real namespace without accepting stale drafts."""
    from superset.semantic_layers.drafts import save_draft

    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    mocker.patch.object(SemanticLayer, "raise_for_access")
    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    mocker.patch("superset.security_manager.semantic_layer_before_update")
    mocker.patch(
        "superset.commands.semantic_layer.update.unmask_stored_configuration",
        return_value=flow.config,
    )
    layer = SemanticLayer(
        uuid=uuid4(), name="legacy", type="test", configuration=json.dumps(flow.config)
    )
    flow.session.add(layer)
    flow.session.commit()
    flow.session.execute(
        update(SemanticLayer)
        .where(SemanticLayer.uuid == layer.uuid)
        .values(credential_generation=None)
    )
    flow.session.commit()
    if draft_state == "new":
        draft = save_draft(
            {
                "semantic_layer_uuid": str(layer.uuid),
                "configuration": flow.config,
                "base_generation": None,
            }
        )
        assert draft.base_generation == layer.credential_generation
        assert draft.base_generation is not None
    else:
        draft = flow.draft
        draft.target_uuid = layer.uuid
        draft.base_generation = None
        flow.session.commit()
    token = semantic_secret_resource.set(str(draft.uuid))
    try:
        url = start_authorization(Provider, flow.config, str(uuid4()))
        state = parse_qs(urlsplit(url).query)["state"][0]
        payload = consume_attempt(state)
        flow.transport.request.return_value = response("edit-access")
        finish_authorization(Provider, flow.config, payload, "code")
        if draft_state == "stale":
            # Another writer changes the baseline after this draft was captured.
            with flow.engine.begin() as connection:
                connection.execute(
                    update(SemanticLayer)
                    .where(SemanticLayer.uuid == layer.uuid)
                    .values(credential_generation=uuid4())
                )
            with pytest.raises(ValueError, match="Connection changed"):
                promote_draft(str(draft.uuid), layer, flow.config, creating=False)
            flow.session.rollback()
            assert (
                resolve_credentials(Provider, flow.config).access_token == "edit-access"
            )
            return
        promote_draft(str(draft.uuid), layer, flow.config, creating=False)
        flow.session.commit()
    finally:
        semantic_secret_resource.reset(token)
    token = semantic_secret_resource.set(str(layer.uuid))
    try:
        assert layer.credential_generation is not None
        assert resolve_credentials(Provider, flow.config).access_token == "edit-access"
        entry = flow.session.scalar(
            select(ExtensionSecret).where(ExtensionSecret.resource == str(layer.uuid))
        )
        assert entry.generation == str(layer.credential_generation)
    finally:
        semantic_secret_resource.reset(token)


@pytest.mark.parametrize("changed", [False, True])
def test_edit_promotion_preserves_or_replaces_saved_grants(
    flow: SimpleNamespace,
    mocker: Any,
    changed: bool,
) -> None:
    """Only changed configurations invalidate other users' saved grants."""
    from superset.extensions.storage.secrets import (
        decode_secret,
        encode_secret,
        SecretScope,
    )

    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    mocker.patch.object(SemanticLayer, "raise_for_access")
    mocker.patch("superset.security_manager.semantic_layer_after_insert")
    mocker.patch("superset.security_manager.semantic_layer_before_update")
    identifier, generation = uuid4(), uuid4()
    layer = SemanticLayer(
        uuid=identifier,
        name="saved",
        type="test",
        credential_generation=generation,
        configuration=json.dumps(
            {"host": "https://old.example"} if changed else flow.config
        ),
    )
    flow.session.add(layer)
    flow.draft.target_uuid = identifier
    flow.draft.base_generation = generation
    for user, key in [(42, "token"), (42, "other-key"), (43, "token")]:
        scope = SecretScope("test-org.test-ext", user, str(identifier), str(generation))
        flow.session.add(
            ExtensionSecret(
                extension_id=scope.extension_id,
                user_fk=user,
                resource=scope.resource,
                generation=scope.generation,
                key=key,
                value=encode_secret("saved", scope, flow.session),
            )
        )
    flow.session.commit()
    # The editing user's new authorization stays private until Save.
    SecretsState.set("token", "staged")
    promote_draft(flow.identifier, layer, flow.config, creating=False)
    layer.configuration = json.dumps(flow.config)
    flow.session.commit()
    entries = flow.session.scalars(select(ExtensionSecret)).all()
    assert len(entries) == (1 if changed else 3)
    own = next(
        entry for entry in entries if entry.user_fk == 42 and entry.key == "token"
    )
    assert own.resource == str(identifier)
    assert (
        decode_secret(
            own,
            SecretScope(own.extension_id, 42, own.resource, own.generation),
            flow.session,
        )
        == "staged"
    )
    assert (layer.credential_generation != generation) is changed
    if not changed:
        untouched = next(entry for entry in entries if entry.key == "other-key")
        assert (
            decode_secret(
                untouched,
                SecretScope(
                    untouched.extension_id, 42, untouched.resource, untouched.generation
                ),
                flow.session,
            )
            == "saved"
        )


@pytest.mark.parametrize("action", ["cancel", "expire", "rollback", "stale"])
def test_draft_failure_paths_preserve_saved_connection(
    flow: SimpleNamespace,
    mocker: Any,
    action: str,
) -> None:
    """Cancel, expiry and failed saves cannot replace a saved connection's grant."""
    from superset.semantic_layers.drafts import discard_draft, load_draft, prune_drafts

    SecretsState.set("token", "private")
    if action == "cancel":
        discard_draft(flow.identifier)
    elif action == "expire":
        flow.draft.expires_on = datetime.utcnow() - timedelta(seconds=1)
        flow.session.commit()
        with pytest.raises(ValueError, match="unavailable or expired"):
            load_draft(flow.session, flow.identifier)
        prune_drafts()
        flow.session.commit()
    elif action == "rollback":
        layer = SemanticLayer(
            type="test", name="saved", configuration=json.dumps(flow.config)
        )
        promote_draft(flow.identifier, layer, flow.config, creating=True)
        flow.session.flush()
        flow.session.rollback()
        assert SecretsState.get("token") == "private"
        assert load_draft(flow.session, flow.identifier) is not None
        return
    else:
        mocker.patch(
            "superset.commands.utils.current_user_can_modify_object", return_value=True
        )
        mocker.patch.object(SemanticLayer, "raise_for_access")
        mocker.patch("superset.security_manager.semantic_layer_after_insert")
        layer = SemanticLayer(
            uuid=uuid4(),
            type="test",
            name="saved",
            configuration="{}",
            credential_generation=uuid4(),
        )
        flow.session.add(layer)
        flow.draft.target_uuid = layer.uuid
        flow.draft.base_generation = uuid4()
        flow.session.commit()
        with pytest.raises(ValueError, match="Connection changed"):
            promote_draft(flow.identifier, layer, flow.config, creating=False)
        assert SecretsState.get("token") == "private"
        return
    assert flow.session.scalar(select(ExtensionSecret)) is None
    assert flow.session.get(SemanticLayerDraft, UUID(flow.identifier)) is None


@pytest.mark.parametrize("status", [400, 401, 403, 503])
def test_refresh_refusal_clears_only_definitively_rejected_grants(
    flow: SimpleNamespace,
    status: int,
) -> None:
    """Reauthorization is durable while transient refresh failures preserve state."""
    from superset_core.semantic_layers.layer import (
        SemanticLayerAuthenticationRequiredError,
    )
    from superset_core.semantic_layers.transport import (
        ProviderRequestError,
        ProviderRequestFailure,
    )

    from superset.semantic_layers.oauth2_client import _binding

    tokens = {
        "access_token": "old",
        "refresh_token": "refresh",
        "expires_at": time.time() - 1,
        "binding": _binding(Provider.get_oauth2_config(Configuration())),
    }
    SecretsState.set(TOKEN_KEY, tokens)
    flow.transport.request.side_effect = ProviderRequestError(
        ProviderRequestFailure.HTTP_STATUS, status=status
    )
    expected = (
        ProviderRequestError
        if status == 503
        else SemanticLayerAuthenticationRequiredError
    )
    with pytest.raises(expected):
        resolve_credentials(Provider, flow.config)
    flow.session.rollback()
    assert SecretsState.get(TOKEN_KEY) == (tokens if status == 503 else None)
    flow.transport.request.assert_called_once()


@pytest.mark.parametrize(
    "principal,guest", [(None, False), ("42", True), ("42", False)]
)
def test_personal_execution_policy_never_falls_back_to_shared_credentials(
    flow: SimpleNamespace,
    principal: str | None,
    guest: bool,
) -> None:
    """Only signed-in, non-guest execution resolves to the declared personal method."""
    from superset_core.semantic_layers.context import ExecutionMethod

    from superset.semantic_layers.execution import Refused, resolve_method
    from tests.unit_tests.semantic_layers.conftest import make_execution_context

    layer = SemanticLayer(type="test", configuration=json.dumps(flow.config))
    method = resolve_method(
        layer, make_execution_context(principal_id=principal, is_guest=guest)
    )
    if principal is None or guest:
        assert isinstance(method, Refused)
    else:
        assert method is ExecutionMethod.PERSONAL_OAUTH2


def test_standard_configuration_form_can_render_before_a_draft_exists(
    flow: SimpleNamespace,
    mocker: Any,
) -> None:
    """Unbound schema discovery requests a connection without reading secrets."""
    from superset_core.semantic_layers.layer import (
        SemanticLayerAuthenticationRequiredError,
    )

    from superset.semantic_layers.oauth2_client import (
        configuration_actions,
        discovery_credentials,
    )

    read = mocker.patch("superset.semantic_layers.oauth2_client.locked_secret")
    token = semantic_secret_resource.set("")
    try:
        with pytest.raises(SemanticLayerAuthenticationRequiredError):
            discovery_credentials(Provider, flow.config)
        assert configuration_actions(Provider, flow.config)[0].status == "required"
    finally:
        semantic_secret_resource.reset(token)
    read.assert_not_called()


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
def test_standard_oauth_schema_api_before_connect(
    flow: SimpleNamespace,
    client: Any,
    full_api_access: None,
    mocker: Any,
) -> None:
    """The initial personal OAuth form returns Connect without a private draft."""
    schema = mocker.patch.object(
        Provider,
        "get_configuration_schema",
        create=True,
        return_value={"type": "object", "properties": {}},
    )
    result = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "test", "configuration": flow.config},
    )
    assert result.status_code == 200
    assert result.json["actions"][0]["status"] == "required"
    assert schema.call_args.kwargs["credentials"] is None
    flow.transport.request.assert_not_called()


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
def test_connected_draft_status_preserves_secretstr_client_binding(
    flow: SimpleNamespace,
    client: Any,
    full_api_access: None,
    mocker: Any,
) -> None:
    """Internal action status must fingerprint the real client secret, not its mask."""
    from superset.semantic_layers.oauth2_client import _binding

    mocker.patch(
        "superset.semantic_layers.api.db", SimpleNamespace(session=flow.session)
    )

    mocker.patch(
        "superset.extensions.storage.secrets.get_current_user_id", return_value=42
    )
    mocker.patch.object(
        Provider,
        "get_configuration_schema",
        create=True,
        return_value={"type": "object", "properties": {}},
    )
    SecretsState.set(
        TOKEN_KEY,
        {
            "access_token": "personal",
            "refresh_token": "refresh",
            "expires_at": time.time() + 3600,
            "binding": _binding(Provider.get_oauth2_config(Configuration())),
        },
    )
    result = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={
            "type": "test",
            "configuration": flow.config,
            "draft_uuid": flow.identifier,
        },
    )
    assert result.status_code == 200
    assert result.json["actions"][0]["status"] == "connected"
    assert "client-secret" not in result.text
    assert "personal" not in result.text


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
def test_schema_enrichment_auth_failure_enables_reconnect(
    flow: SimpleNamespace,
    client: Any,
    full_api_access: None,
    mocker: Any,
) -> None:
    """A rejected unexpired token leaves the static form and Connect available."""
    from superset_core.semantic_layers.config import SemanticCredentialReadiness
    from superset_core.semantic_layers.layer import (
        SemanticLayerAuthenticationRequiredError,
    )

    from superset.semantic_layers.oauth2_client import _binding

    mocker.patch(
        "superset.semantic_layers.api.db", SimpleNamespace(session=flow.session)
    )
    mocker.patch(
        "superset.extensions.storage.secrets.get_current_user_id", return_value=42
    )
    SecretsState.set(
        TOKEN_KEY,
        {
            "access_token": "revoked-test-token",
            "expires_at": time.time() + 3600,
            "binding": _binding(Provider.get_oauth2_config(Configuration())),
        },
    )
    static_schema = {"type": "object", "properties": {"endpoint": {"type": "string"}}}
    schema = mocker.patch.object(
        Provider,
        "get_configuration_schema",
        create=True,
        side_effect=[SemanticLayerAuthenticationRequiredError("oauth2"), static_schema],
    )
    result = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={
            "type": "test",
            "configuration": flow.config,
            "draft_uuid": flow.identifier,
        },
    )
    assert result.status_code == 200
    assert result.json["result"] == static_schema
    assert result.json["actions"][0]["status"] == "required"
    assert "warning" not in result.json
    assert "revoked-test-token" not in result.text
    assert schema.call_count == 2
    assert schema.call_args.args == (None,)
    assert (
        schema.call_args.kwargs["readiness"] == SemanticCredentialReadiness.UNRESOLVED
    )


@pytest.mark.parametrize(
    "expires_in,refresh_token,expected",
    [
        (3600, None, "connected"),
        (-1, None, "expired"),
        (20, None, "expired"),
        (-1, "refresh", "connected"),
        (20, "refresh", "connected"),
    ],
)
def test_connection_status_checks_token_expiry_without_refreshing(
    flow: SimpleNamespace,
    mocker: Any,
    expires_in: int,
    refresh_token: str | None,
    expected: str,
) -> None:
    """Status offers reconnect for unusable grants without exchanging credentials."""
    from superset.semantic_layers.oauth2_client import _binding, configuration_actions

    mocker.patch("superset.semantic_layers.oauth2_client.time.time", return_value=1000)
    tokens = {
        "access_token": "personal",
        "refresh_token": refresh_token,
        "expires_at": 1000 + expires_in,
        "binding": _binding(Provider.get_oauth2_config(Configuration())),
    }
    SecretsState.set(TOKEN_KEY, tokens)
    assert configuration_actions(Provider, flow.config)[0].status == expected
    assert SecretsState.get(TOKEN_KEY) == tokens
    flow.transport.request.assert_not_called()
