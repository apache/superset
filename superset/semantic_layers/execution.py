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

"""Host-owned execution policy and session-local provider bindings."""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass, field
from typing import Any, cast, NoReturn, TYPE_CHECKING, TypeAlias
from uuid import uuid4

from flask import current_app, g, has_request_context
from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import object_session, Session
from sqlalchemy.pool import SingletonThreadPool, StaticPool
from sqlalchemy.sql import Select
from superset_core.semantic_layers.context import (
    ExecutionMethod,
    ExecutionOrigin,
    SemanticExecutionContext,
)
from superset_core.semantic_layers.layer import SemanticLayer as ProviderLayer
from superset_core.semantic_layers.view import SemanticView as ProviderView

from superset import db, security_manager
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.extensions import feature_flag_manager
from superset.extensions.storage.connection import credential_bind
from superset.key_value.models import KeyValueEntry
from superset.key_value.types import (
    JsonKeyValueCodec,
    KeyValueResource,
    SEMANTIC_INSTALL_ID_KEY,
)
from superset.semantic_layers.exceptions import provider_code
from superset.semantic_layers.registry import registry, semantic_layer_context
from superset.semantic_layers.transport import build_provider_transport
from superset.utils import json

if TYPE_CHECKING:
    from superset.semantic_layers.models import SemanticLayer

logger: logging.Logger = logging.getLogger(__name__)


def configured_namespace() -> str:
    """Return SEMANTIC_LAYER_CACHE_NAMESPACE as a string, nonblank if set."""
    configured: Any = current_app.config.get("SEMANTIC_LAYER_CACHE_NAMESPACE", "")
    configured = configured() if callable(configured) else configured
    if not isinstance(configured, str) or (configured and not configured.strip()):
        raise TypeError(
            "SEMANTIC_LAYER_CACHE_NAMESPACE must resolve to a string, nonblank if set"
        )
    return configured


def bootstrap_semantic_namespace() -> None:
    """Load durable deployment identity at startup or after a deferred upgrade."""
    configured: Any = current_app.config.get("SEMANTIC_LAYER_CACHE_NAMESPACE", "")
    if isinstance(configured, str) and configured:
        return
    if "semantic_execution_namespace" not in current_app.extensions:
        current_app.extensions["semantic_execution_namespace"] = _install_namespace(
            db.session.get_bind(mapper=KeyValueEntry).engine
        )


def semantic_namespace() -> str:
    """Resolve identity, retrying initialization after a deferred database upgrade."""
    namespace: str | None = configured_namespace() or current_app.extensions.get(
        "semantic_execution_namespace"
    )
    if namespace is None:
        # Helm can start web workers before its post-install migration creates
        # key_value. Retry once per access until initialization succeeds; never
        # publish a process-local fallback or commit the caller's transaction.
        bootstrap_semantic_namespace()
        namespace = current_app.extensions["semantic_execution_namespace"]
    return namespace


def metadata_namespace(connection: Connection) -> str:
    """Read the active metadata store's identity, not the app's startup bind.

    Use the caller's connection without ORM autoflush or another pool checkout.
    Only a missing identity needs an independent, durable bootstrap transaction.
    Callers memoize this value only within their metadata session.
    """
    value: bytes | None = connection.scalar(_namespace_statement())
    if value is not None:
        return _decode_namespace(value)
    if connection.dialect.name == "sqlite" and getattr(
        connection.connection.driver_connection, "in_transaction", False
    ):
        # A separate writer could wait on this caller's SQLite transaction.
        # Do not commit or roll back caller work to make bootstrap possible.
        raise ValueError(
            "Initialize the semantic execution namespace "
            "before starting a SQLite transaction"
        )
    engine: Engine = connection.engine
    if connection.dialect.name == "sqlite" and isinstance(
        engine.pool, (SingletonThreadPool, StaticPool)
    ):
        # These pools share the caller's connection; recreating them loses an
        # in-memory store. The transaction guard above protects caller writes.
        return _install_namespace(engine)
    # A separate pool preserves the configured connection creator/on-connect
    # hooks without waiting for capacity held by this caller in the original pool.
    bootstrap: Engine = Engine(
        engine.pool.recreate(),
        engine.dialect,
        engine.url,
        execution_options=engine.get_execution_options(),
    )
    try:
        return _install_namespace(bootstrap)
    finally:
        bootstrap.dispose()


def _namespace_statement() -> Select:
    """Select the existing installation record shared by both identity readers."""
    return select(KeyValueEntry.value).where(
        KeyValueEntry.uuid == SEMANTIC_INSTALL_ID_KEY,
        KeyValueEntry.resource == KeyValueResource.SEMANTIC_EXECUTION.value,
    )


def _decode_namespace(value: bytes | None) -> str:
    """Validate persisted identity without substituting a process-local value."""
    namespace: Any = (
        JsonKeyValueCodec().decode(value).get("namespace")
        if value is not None
        else None
    )
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("Semantic execution namespace is unavailable")
    return namespace


def _install_namespace(engine: Engine) -> str:
    """Create a durable UUID independently, including startup races."""
    codec: JsonKeyValueCodec = JsonKeyValueCodec()
    with Session(engine) as session:
        statement: Select = _namespace_statement()
        value: bytes | None = session.scalar(statement)
        if value is None:
            session.add(
                KeyValueEntry(
                    uuid=SEMANTIC_INSTALL_ID_KEY,
                    # Keep JSON identity out of historic app-resource pickle migrations.
                    resource=KeyValueResource.SEMANTIC_EXECUTION.value,
                    value=codec.encode({"namespace": str(uuid4())}),
                )
            )
            # @transaction owns db.session; this startup session must commit
            # independently and recover a competing worker's insert locally.
            try:
                session.commit()  # pylint: disable=consider-using-transaction
            except IntegrityError:
                session.rollback()  # pylint: disable=consider-using-transaction
            value = session.scalar(statement)
        return _decode_namespace(value)


def effective_role_ids(user: Any) -> tuple[str, ...]:
    """Canonicalize direct and group roles for both host execution contexts."""
    return (
        tuple(sorted({str(role.id) for role in security_manager.get_user_roles(user)}))
        if user is not None
        else ()
    )


def current_host_execution_context() -> SemanticExecutionContext:
    """Build identity only from server-authenticated users and effective roles."""
    user: Any = getattr(g, "user", None)
    origin: ExecutionOrigin = (
        ExecutionOrigin.REQUEST if has_request_context() else ExecutionOrigin.BACKGROUND
    )
    principal: str | None = (
        str(user.id)
        if user is not None
        and not user.is_anonymous
        and getattr(user, "id", None) is not None
        else None
    )
    roles: tuple[str, ...] = effective_role_ids(user)
    guest: bool = bool(user is not None and getattr(user, "is_guest_user", False))
    namespace: str = semantic_namespace()
    payload: bytes = json.dumps(
        [1, namespace, principal, roles, guest], separators=(",", ":")
    ).encode()
    secret: str | bytes = current_app.config["SECRET_KEY"]
    digest: str = hmac.new(
        secret.encode() if isinstance(secret, str) else secret, payload, hashlib.sha256
    ).hexdigest()
    return SemanticExecutionContext(
        principal_id=principal,
        role_ids=roles,
        origin=origin,
        is_guest=guest,
        namespace=namespace,
        identity_digest=digest,
    )


def user_cache_partition() -> tuple[str, str | None] | None:
    """Partition cached results by user when ``CACHE_QUERY_BY_USER`` is on.

    Shared by the chart-data result cache, the column-values cache and
    ``GLOBAL``-scope containment so all three apply the same rule.
    Semantic views have no ``database``, so the per-user key that
    ``add_impersonation_cache_key_if_needed`` adds for datasets is never
    applied to them. The server-authenticated principal
    stands in for it, as the username does for datasets. The identity
    digest is not used: it rotates with ``SECRET_KEY``, which must not
    change semantic result identity, so web and worker processes would
    disagree during a key rotation.

    Guests share one fixed partition rather than one per guest: a guest
    principal cannot tell guest tokens apart, semantic views refuse guest
    row rules, and connection mode runs every guest under the same
    upstream account. The fixed marker keeps guest keys apart from the
    unpartitioned keys written while the flag was off, so enabling the
    flag does not let guests read entries that logged-in users cached
    before it. Principal IDs are numeric, so the marker cannot collide.

    Anonymous and public-role requests have no principal, so they all
    share the ``("semantic-user", None)`` partition, which stays distinct
    from every member and guest partition.
    """
    if not feature_flag_manager.is_feature_enabled("CACHE_QUERY_BY_USER"):
        return None
    context: SemanticExecutionContext = current_host_execution_context()
    if context.is_guest:
        return ("semantic-user", "guest")
    return ("semantic-user", context.principal_id)


@dataclass(frozen=True)
class Refused:
    """An explicit policy refusal; never a request for credential fallback."""

    reason: str


MethodResolution: TypeAlias = ExecutionMethod | Refused


def resolve_method(
    layer: SemanticLayer, context: SemanticExecutionContext
) -> MethodResolution:
    """Resolve declared personal OAuth without falling back to shared credentials."""
    from superset.semantic_layers.oauth2_client import oauth_config

    provider = registry[layer.type]
    configuration = json.loads(layer.configuration)
    with provider_code():
        config = oauth_config(provider, configuration)
    if config is not None:
        if context.is_guest or context.principal_id is None:
            return Refused("personal_authorization_required")
        return ExecutionMethod.PERSONAL_OAUTH2
    return ExecutionMethod.CONNECTION


def refuse(
    layer: SemanticLayer,
    context: SemanticExecutionContext,
    reason: str,
    method: ExecutionMethod | None,
    declared: tuple[str, ...],
) -> NoReturn:
    """Expose a generic error and log only non-secret operational identifiers."""
    logger.warning(
        "Semantic execution refused: connection=%s provider=%s "
        "origin=%s reason=%s identity=%s method=%s declared=%s",
        layer.uuid,
        layer.type,
        context.origin.value,
        reason,
        context.identity_digest[:8],
        method.value if method is not None else "unresolved",
        declared,
    )
    raise SupersetSecurityException(
        SupersetError(
            message="This data source can't be queried in the current context.",
            error_type=SupersetErrorType.SEMANTIC_EXECUTION_REFUSED_ERROR,
            level=ErrorLevel.ERROR,
            extra={"reason": reason},
        )
    )


def check_execution_allowed(
    layer: SemanticLayer, context: SemanticExecutionContext
) -> ExecutionMethod:
    """Refuse unsupported policy before constructing or reusing a provider."""
    resolution: MethodResolution = resolve_method(layer, context)
    supported: frozenset[ExecutionMethod] = registry[
        layer.type
    ].supported_execution_methods
    declared: tuple[str, ...] = tuple(sorted(method.value for method in supported))
    if isinstance(resolution, Refused):
        refuse(layer, context, resolution.reason, None, declared)
    method: ExecutionMethod = resolution
    if method not in supported:
        refuse(layer, context, "method_not_supported", method, declared)
    return method


def _binding_owner(layer: SemanticLayer) -> object:
    """Identify persisted and transient layers consistently within the memo."""
    return layer.uuid or id(layer)


def personal_authorization_epoch(layer: SemanticLayer) -> str | None:
    """Pin a fresh, non-secret grant identity for one operation's cache and I/O."""
    if (
        layer.type not in registry
        or ExecutionMethod.PERSONAL_OAUTH2
        not in registry[layer.type].supported_execution_methods
    ):
        return None
    context = current_host_execution_context()
    if resolve_method(layer, context) is not ExecutionMethod.PERSONAL_OAUTH2:
        return None
    from superset.extensions.storage.secret_model import ExtensionSecret
    from superset.semantic_layers.oauth2_client import TOKEN_KEY
    from superset.utils.core import get_user_id

    session = object_session(layer) or db.session
    snapshots = session.info.setdefault("semantic_authorization_epochs", {})
    key = (layer.uuid, str(layer.credential_generation), get_user_id())
    if key not in snapshots:
        with Session(bind=credential_bind(session, ExtensionSecret)) as reader:
            epoch = reader.scalar(
                select(ExtensionSecret.authorization_epoch).where(
                    ExtensionSecret.resource == str(layer.uuid),
                    ExtensionSecret.generation == str(layer.credential_generation),
                    ExtensionSecret.user_fk == get_user_id(),
                    ExtensionSecret.key == TOKEN_KEY,
                )
            )
        snapshots[key] = str(epoch) if epoch is not None else "unconnected"
    return cast(str, snapshots[key])


def personal_cache_identity(layer: SemanticLayer) -> str | None:
    """Partition every personal cache by the operation's authorization snapshot."""
    epoch = personal_authorization_epoch(layer)
    if epoch is None:
        return None
    context = current_host_execution_context()
    return hashlib.sha256(
        json.dumps(
            [str(layer.credential_generation), context.identity_digest, epoch]
        ).encode()
    ).hexdigest()


@dataclass
class SemanticBindingMemo:
    """One session's identity-bound layers and their views, cleared with the session."""

    bindings: dict[
        tuple[object, SemanticExecutionContext, ExecutionMethod, str | None],
        tuple[ProviderLayer[Any, Any], dict[tuple[str, str], ProviderView]],
    ] = field(default_factory=dict)

    @classmethod
    def for_layer(cls, layer: SemanticLayer) -> SemanticBindingMemo:
        """Keep binding state on the model's owning session."""
        session: Session = object_session(layer) or db.session
        key: str = "semantic_execution"
        if key not in session.info:
            session.info[key] = cls()
        return cast(SemanticBindingMemo, session.info[key])

    def forget(self, layer: SemanticLayer) -> None:
        """Invalidate every identity-bound instance for this connection."""
        key: tuple[object, SemanticExecutionContext, ExecutionMethod, str | None]
        for key in list(self.bindings):
            if key[0] == _binding_owner(layer):
                del self.bindings[key]

    def bind(
        self, layer: SemanticLayer, view_uuid: str | None = None
    ) -> tuple[ProviderLayer[Any, Any], dict[tuple[str, str], ProviderView]]:
        """Construct once after policy validation, including on a warm memo hit."""
        context: SemanticExecutionContext = current_host_execution_context()
        method: ExecutionMethod = check_execution_allowed(layer, context)
        authorization_identity = personal_cache_identity(layer)
        key: tuple[object, SemanticExecutionContext, ExecutionMethod, str | None] = (
            _binding_owner(layer),
            context,
            method,
            authorization_identity,
        )
        if key not in self.bindings:
            provider: type[ProviderLayer[Any, Any]] = registry[layer.type]
            configuration: dict[str, Any] = json.loads(layer.configuration)
            cache_token: str = layer.metadata_generation
            with (
                provider_code(),
                semantic_layer_context(layer.type, str(layer.uuid), view_uuid),
            ):
                credentials = None
                if method is ExecutionMethod.PERSONAL_OAUTH2:
                    from superset.semantic_layers.oauth2_client import (
                        resolve_credentials,
                    )

                    credentials = resolve_credentials(
                        provider,
                        configuration,
                        expected_epoch=personal_authorization_epoch(layer),
                    )
                    cache_token = (
                        f"{cache_token}:personal:{layer.credential_generation}:"
                        f"{context.identity_digest}:{authorization_identity}"
                    )
                bound: ProviderLayer[Any, Any] = provider.from_configuration(
                    configuration,
                    cache_token=cache_token,
                    context=context,
                    credentials=credentials,
                    transport=build_provider_transport(),
                )
            setattr(  # noqa: B010 -- host marker, outside the provider SDK contract
                bound,
                "_superset_personal_oauth",
                method is ExecutionMethod.PERSONAL_OAUTH2,
            )
            self.bindings[key] = (bound, {})
        return self.bindings[key]
