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

"""Host-owned OAuth state, PKCE, token exchange, and serialized refresh."""

from __future__ import annotations

import base64
import hashlib
import math
import secrets
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from flask import current_app, url_for
from flask_appbuilder import Model
from flask_babel import gettext as _
from sqlalchemy import Column, DateTime, delete, ForeignKey, Integer, select, String
from sqlalchemy.orm import Mapped, Session
from sqlalchemy_utils import UUIDType
from sqlalchemy_utils.types.json import JSONType
from superset_core.semantic_layers.layer import (
    SemanticLayerAction,
    SemanticLayerAuthenticationRequiredError,
)
from superset_core.semantic_layers.oauth2 import OAuth2Config, OAuth2Credentials
from superset_core.semantic_layers.transport import ProviderRequestError, RequestBudget

from superset import db, security_manager
from superset.extensions import encrypted_field_factory
from superset.extensions.storage.connection import credential_bind
from superset.extensions.storage.secrets import (
    _scope,
    decode_secret,
    encode_secret,
    locked_secret,
)
from superset.models.helpers import AuditMixinNullable
from superset.semantic_layers.execution import metadata_namespace
from superset.semantic_layers.transport import build_provider_transport
from superset.utils import json
from superset.utils.core import get_user_id
from superset.utils.oauth2 import generate_code_challenge, generate_code_verifier

TOKEN_KEY = "superset:oauth2:tokens"  # noqa: S105


class OAuth2Attempt(AuditMixinNullable, Model):
    """Short-lived, encrypted verifier and callback identity; nonce is opaque."""

    __tablename__ = "semantic_oauth2_attempts"
    uuid: Mapped[UUID] = Column(UUIDType(binary=True), primary_key=True, default=uuid4)
    nonce_hash: Mapped[str] = Column(String(64), nullable=False, unique=True)
    user_fk: Mapped[int] = Column(
        Integer, ForeignKey("ab_user.id", ondelete="CASCADE"), nullable=False
    )
    payload: Mapped[str] = Column(
        encrypted_field_factory.create(JSONType), nullable=False
    )
    expires_on: Mapped[datetime] = Column(DateTime, nullable=False, index=True)


def oauth_config(provider: Any, configuration: dict[str, Any]) -> OAuth2Config | None:
    """Read provider policy without constructing a data-bearing implementation."""
    parsed = provider.configuration_class.model_validate(
        configuration, context={"partial": True}
    )
    value = provider.get_oauth2_config(parsed)
    if value is None:
        return None
    if not isinstance(value, OAuth2Config):
        raise ValueError("Provider returned an invalid OAuth2 configuration")
    from superset.semantic_layers.registry import require_extension_owner

    require_extension_owner(provider)
    return value


def _authenticated_user() -> int:
    """Personal OAuth cannot offer an interactive flow to guests or anonymous users."""
    user = get_user_id()
    if user is None or security_manager.is_guest_user():
        raise ValueError(_("Personal authorization requires a signed-in user."))
    return user


def _binding(config: OAuth2Config) -> str:
    """Bind the client, issuer and all provider-declared resource destinations."""
    if not config.resource_origins:
        raise ValueError("OAuth providers must declare credential resource origins")
    for value in (config.authorization_url, config.token_url, *config.resource_origins):
        parts = urlsplit(value)
        if (
            parts.scheme
            not in (
                {"http", "https"}
                if current_app.config.get("SEMANTIC_LAYER_ALLOW_INTERNAL_HOSTS", False)
                is True
                else {"https"}
            )
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.fragment
        ):
            raise ValueError("Invalid OAuth destination")
    return hashlib.sha256(
        json.dumps(asdict(config), sort_keys=True).encode()
    ).hexdigest()


def start_authorization(
    provider: Any,
    configuration: dict[str, Any],
    tab_id: str,
    view_uuid: str | None = None,
) -> str:
    """Persist a one-use verifier bound to the current user and resource version."""
    user = _authenticated_user()
    config = oauth_config(provider, configuration)
    if config is None:
        raise ValueError("Provider has no standard OAuth configuration")
    binding = _binding(config)
    verifier = generate_code_verifier()
    nonce = secrets.token_urlsafe(32)
    callback = url_for("SemanticLayerRestApi.oauth2_callback", _external=True)
    with Session(bind=credential_bind(db.session, OAuth2Attempt)) as session:
        scope = _scope(session, lock=True)
        payload = {
            "namespace": metadata_namespace(session.connection()),
            "resource": scope.resource,
            "generation": scope.generation,
            "extension": scope.extension_id,
            "binding": binding,
            "configuration": hashlib.sha256(
                json.dumps(configuration, sort_keys=True).encode()
            ).hexdigest(),
            "verifier": verifier,
            "callback": callback,
            "tab_id": str(UUID(tab_id)),
            "view_uuid": view_uuid,
        }
        session.add(
            OAuth2Attempt(
                nonce_hash=hashlib.sha256(nonce.encode()).hexdigest(),
                user_fk=user,
                payload=json.dumps(payload),
                expires_on=datetime.utcnow() + timedelta(minutes=5),
            )
        )
        session.commit()  # pylint: disable=consider-using-transaction
    params = {
        "response_type": "code",
        "client_id": config.client_id,
        "redirect_uri": callback,
        "state": nonce,
        "code_challenge": generate_code_challenge(verifier),
        "code_challenge_method": "S256",
    }
    if config.scopes:
        params["scope"] = " ".join(config.scopes)
    if config.audience:
        params["audience"] = config.audience
    return (
        config.authorization_url
        + ("&" if "?" in config.authorization_url else "?")
        + urlencode(params)
    )


def consume_attempt(state: str) -> dict[str, Any]:
    """Consume before exchange so concurrent callbacks cannot reuse the code."""
    user = _authenticated_user()
    if not state or len(state) > 256:
        raise ValueError("Invalid authorization state")
    with Session(bind=credential_bind(db.session, OAuth2Attempt)) as session:
        attempt = session.scalar(
            select(OAuth2Attempt)
            .where(
                OAuth2Attempt.nonce_hash == hashlib.sha256(state.encode()).hexdigest(),
                OAuth2Attempt.user_fk == user,
                OAuth2Attempt.expires_on > datetime.utcnow(),
            )
            .with_for_update()
        )
        if attempt is None:
            raise ValueError("Authorization expired or was already completed")
        payload = json.loads(attempt.payload)
        if payload["namespace"] != metadata_namespace(session.connection()):
            raise ValueError("Authorization belongs to another installation")
        # A conditional delete makes single use hold on SQLite too.
        result = session.execute(
            delete(OAuth2Attempt).where(OAuth2Attempt.uuid == attempt.uuid)
        )
        if result.rowcount != 1:
            raise ValueError("Authorization was already completed")
        session.commit()  # pylint: disable=consider-using-transaction
        return payload


def _exchange(config: OAuth2Config, form: dict[str, str]) -> dict[str, Any]:
    """Perform one bounded exchange without replaying an ambiguous request."""
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    form = {**form, "client_id": config.client_id}
    if config.client_auth == "client_secret_basic":
        from urllib.parse import quote_plus

        raw = f"{quote_plus(config.client_id)}:{quote_plus(config.client_secret or '')}"
        headers["Authorization"] = "Basic " + base64.b64encode(raw.encode()).decode()
    elif config.client_auth == "client_secret_post":
        form["client_secret"] = config.client_secret or ""
    elif config.client_auth != "none":
        raise ValueError("Unsupported OAuth client authentication")
    response = build_provider_transport().request(
        "OAuth provider",
        "POST",
        config.token_url,
        headers=headers,
        form=form,
        budget=RequestBudget(deadline=time.monotonic() + 20, max_bytes=65536),
    )
    try:
        value = response.json()
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("access_token"), str)
            or not value["access_token"]
        ):
            raise ValueError
        if value.get("token_type", "Bearer").lower() != "bearer":
            raise ValueError
        seconds = float(value.get("expires_in", 3600))
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError
        refresh = value.get("refresh_token")
        if refresh is not None and (not isinstance(refresh, str) or not refresh):
            raise ValueError
        return {
            "access_token": value["access_token"],
            "refresh_token": refresh,
            "expires_at": time.time() + seconds,
            "binding": _binding(config),
        }
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid OAuth token response") from None


def finish_authorization(
    provider: Any, configuration: dict[str, Any], payload: dict[str, Any], code: str
) -> str:
    """Store tokens only if the connection still matches the initiating attempt."""
    config = oauth_config(provider, configuration)
    if (
        config is None
        or payload["binding"] != _binding(config)
        or payload["configuration"]
        != hashlib.sha256(
            json.dumps(configuration, sort_keys=True).encode()
        ).hexdigest()
    ):
        raise ValueError("Connection changed; start authorization again")
    with locked_secret(TOKEN_KEY) as (session, entry, scope):
        if (scope.resource, scope.generation, scope.extension_id) != (
            payload["resource"],
            payload["generation"],
            payload["extension"],
        ):
            raise ValueError("Connection changed; start authorization again")
        tokens = _exchange(
            config,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": payload["callback"],
                "code_verifier": payload["verifier"],
            },
        )
        entry.value = encode_secret(tokens, scope, session)
        entry.authorization_epoch = uuid4()
    return payload["tab_id"]


def _validate_authorization_epoch(
    expected: str | None, actual: str, tokens: Any
) -> None:
    """Prevent a request pinned before reconnect from executing with a new grant."""
    if tokens and expected is not None and expected != actual:
        from superset.exceptions import QueryObjectValidationError

        raise QueryObjectValidationError("Authorization changed; retry this operation")


def resolve_credentials(
    provider: Any, configuration: dict[str, Any], *, expected_epoch: str | None = None
) -> OAuth2Credentials:
    """Reread under a transaction-lifetime lock and refresh exactly once."""
    try:
        _authenticated_user()
    except ValueError:
        raise SemanticLayerAuthenticationRequiredError("oauth2") from None
    config = oauth_config(provider, configuration)
    if config is None:
        raise ValueError("Provider has no standard OAuth configuration")
    binding = _binding(config)
    with locked_secret(TOKEN_KEY) as (session, entry, scope):
        tokens = decode_secret(entry, scope, session)
        _validate_authorization_epoch(
            expected_epoch, str(entry.authorization_epoch), tokens
        )
        if not tokens or tokens.get("binding") != binding:
            tokens = None
        if tokens and tokens["expires_at"] <= time.time() + 30:
            if tokens.get("refresh_token"):
                try:
                    updated = _exchange(
                        config,
                        {
                            "grant_type": "refresh_token",
                            "refresh_token": tokens["refresh_token"],
                        },
                    )
                except ProviderRequestError as ex:
                    if ex.status in {400, 401, 403}:
                        entry.value = encode_secret(None, scope, session)
                        tokens = None
                    else:
                        raise
                else:
                    updated["refresh_token"] = (
                        updated["refresh_token"] or tokens["refresh_token"]
                    )
                    tokens = updated
                    entry.value = encode_secret(tokens, scope, session)
            else:
                tokens = None
                entry.value = encode_secret(None, scope, session)
    if tokens is None:
        raise SemanticLayerAuthenticationRequiredError("oauth2")
    return OAuth2Credentials(access_token=tokens["access_token"])


def configuration_actions(
    provider: Any, configuration: dict[str, Any]
) -> list[SemanticLayerAction]:
    """Expose standard connect status without refreshing or transmitting a token."""
    from superset.extensions.storage.secrets import (
        SecretsState,
        semantic_secret_resource,
    )
    from superset.semantic_layers.registry import UnsupportedOAuthProviderError

    try:
        config = oauth_config(provider, configuration)
    except UnsupportedOAuthProviderError:
        return [
            SemanticLayerAction(
                id="oauth2",
                label=_("Connect account"),
                status="error",
                required=True,
                message=_("Standard OAuth requires an extension-owned provider."),
            )
        ]
    if config is None:
        return provider.get_configuration_actions(
            provider.configuration_class.model_validate(
                configuration, context={"partial": True}
            )
        )
    try:
        tokens = SecretsState.get(TOKEN_KEY) if semantic_secret_resource.get() else None
    except ValueError:
        tokens = None
    try:
        connected = bool(tokens and tokens.get("binding") == _binding(config))
    except ValueError:
        connected = False
    expired = bool(
        tokens
        and connected
        and tokens.get("expires_at", 0) <= time.time() + 30
        and not tokens.get("refresh_token")
    )
    return [
        SemanticLayerAction(
            id="oauth2",
            label=_("Connect account"),
            status="expired" if expired else "connected" if connected else "required",
            required=True,
        )
    ]


def discovery_credentials(
    provider: Any, configuration: dict[str, Any]
) -> dict[str, Any]:
    """Pass the typed credential channel only to providers declaring personal OAuth."""
    if oauth_config(provider, configuration) is None:
        return {}
    from superset.extensions.storage.secrets import semantic_secret_resource

    if not semantic_secret_resource.get():
        raise SemanticLayerAuthenticationRequiredError("oauth2")
    return {"credentials": resolve_credentials(provider, configuration)}
