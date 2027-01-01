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

"""
Composite token verifier for MCP authentication.

Routes Bearer tokens to the appropriate verifier based on prefix:
- Tokens matching FAB_API_KEY_PREFIXES (e.g. ``sst_``) are validated against
  the FAB database at the transport layer. Invalid keys are rejected before
  any MCP method (tools/list, resources/list, tool calls) is reached.
- All other tokens are delegated to the wrapped JWT verifier (when one is
  configured); when no JWT verifier is configured, non-API-key tokens are
  rejected at the transport layer.
"""

import logging
from typing import Any

from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.jwt import TokenVerifier

from superset.mcp_service.guest_token_verifier import GUEST_TOKEN_CLAIM

logger = logging.getLogger(__name__)

# Namespaced claim that flags an AccessToken as an API-key token.
# Namespacing avoids collision with custom claims an external IdP might
# happen to mint on a JWT — a plain ``_api_key_passthrough`` claim could
# be silently misidentified as a Superset API-key request.
API_KEY_PASSTHROUGH_CLAIM = "_superset_mcp_api_key_passthrough"

# Compatibility claim carrying the username after transport-layer validation.
# Resolution trusts TransportValidatedAPIKeyToken, never this claim alone.
API_KEY_VALIDATED_USERNAME_CLAIM = "_superset_mcp_validated_username"


class TransportValidatedAPIKeyToken(AccessToken):
    """Carry FAB validation evidence that an external JWT cannot manufacture.

    MultiAuth's model_copy preserves this type. If a transport serializes it
    into a plain AccessToken, resolution falls back to FAB validation instead
    of trusting the serialized claims.
    """

    validated_username: str


def get_verifier_client_id(access_token: Any) -> str | None:
    """Return the ``client_id`` set by the verifier that admitted the token.

    FastMCP 4's ``MultiAuth`` replaces ``AccessToken.client_id`` with a
    source-qualified JSON string and keeps the verifier's own value in
    ``original_client_id``. Comparisons against the identifiers this module and
    ``GuestTokenVerifier`` assign (``"api_key"``, ``"guest"``) must use the
    verifier's value, which is ``client_id`` itself on FastMCP 3 or when no
    ``MultiAuth`` wraps the verifier.
    """
    original = getattr(access_token, "original_client_id", None)
    if isinstance(original, str):
        return original
    return getattr(access_token, "client_id", None)


class CompositeTokenVerifier(TokenVerifier):
    """Routes Bearer tokens between API key validation and JWT verification.

    API key tokens (identified by prefix) are validated against the FAB
    database at the transport layer so that invalid keys are rejected before
    any MCP method (tools/list, resources/list, tool calls) is reached.

    Args:
        jwt_verifier: The wrapped JWT verifier for non-API-key tokens.
            When ``None``, only API-key tokens are accepted; all other
            Bearer tokens are rejected at the transport layer (used when
            ``MCP_AUTH_ENABLED=False`` but ``FAB_API_KEY_ENABLED=True``).
        api_key_prefixes: List of prefixes that identify API key tokens
            (e.g. ``["sst_"]``). Pass an empty list to disable API-key
            acceptance (e.g. a guest-only deployment).
        app: Flask application instance used to push an app context for
            FAB SecurityManager access during token validation. When
            ``None``, prefix matching is used without DB validation
            (backward-compatible / test mode).
        guest_verifier: Optional verifier for Superset embedded guest tokens.
            When provided, non-API-key tokens are offered to it BEFORE the JWT
            verifier (guest tokens are signed with a different key and would
            otherwise be rejected by the JWT verifier).
        required_scopes: Scopes every accepted token must carry, used only
            when ``jwt_verifier`` is ``None`` (the default auth factory passes
            ``MCP_REQUIRED_SCOPES``). With a JWT verifier, that verifier's own
            ``required_scopes`` apply and this argument is ignored, so one
            transport never checks two different lists.
    """

    def __init__(
        self,
        jwt_verifier: TokenVerifier | None,
        api_key_prefixes: list[str],
        app: Any = None,
        guest_verifier: TokenVerifier | None = None,
        required_scopes: list[str] | None = None,
    ) -> None:
        if jwt_verifier is not None:
            required_scopes = getattr(jwt_verifier, "required_scopes", None)
        super().__init__(
            base_url=getattr(jwt_verifier, "base_url", None),
            required_scopes=list(required_scopes or []),
        )
        self._jwt_verifier = jwt_verifier
        self._guest_verifier = guest_verifier
        self._app = app
        if app is None:
            logger.warning(
                "CompositeTokenVerifier created without a Flask app; API keys "
                "will not be validated at the transport layer. Invalid keys are "
                "rejected later at the Flask layer instead. Pass app=<flask_app> "
                "to enable transport-layer rejection."
            )
        valid: list[str] = []
        invalid_count = 0
        for prefix in api_key_prefixes:
            if isinstance(prefix, str) and (normalized := prefix.strip()):
                valid.append(normalized)
            else:
                invalid_count += 1
        if invalid_count:
            # Log count only — actual values may be config secrets
            # (CodeQL py/clear-text-logging-sensitive-data).
            logger.warning(
                "FAB_API_KEY_PREFIXES has %d invalid entries (empty/non-string)"
                " — ignored",
                invalid_count,
            )
        self._api_key_prefixes = tuple(valid)

    def _validate_api_key_sync(self, token: str) -> tuple[str, list[str]] | None:
        """Validate an API key against FAB and return (username, scopes).

        Runs synchronously inside a thread executor. Pushes a fresh Flask
        app context so that FAB's SecurityManager can access the database.

        ``scopes`` is the key's own ``ApiKey.scopes`` column, parsed from
        FAB's comma-separated string storage format into a list (empty list
        if the key has no scopes set, matching the "no scopes advertised"
        convention used elsewhere in this module and in ``auth.py``).

        Returns ``None`` if the key is invalid, FAB does not support
        ``validate_api_key``, or an unexpected error occurs (fail closed).
        """
        if self._app is None:
            return None
        try:
            with self._app.app_context():
                sm = self._app.appbuilder.sm
                if not hasattr(sm, "validate_api_key"):
                    logger.warning(
                        "FAB SecurityManager does not support validate_api_key; "
                        "rejecting API key token at transport"
                    )
                    return None
                user = sm.validate_api_key(token)
                if user is None:
                    return None
                username = user.username
                scopes_str = (
                    sm.get_api_key_scopes(token)
                    if hasattr(sm, "get_api_key_scopes")
                    else None
                )
                scopes = (
                    [s.strip() for s in scopes_str.split(",") if s.strip()]
                    if scopes_str
                    else []
                )
                token = ""  # noqa: S105 -- unbind raw token, defense-in-depth
                logger.debug(
                    "API key validated at transport layer for user_id=%s", user.id
                )
                return username, scopes
        except Exception:  # noqa: BLE001 — catch-all: DB errors, FAB internals, etc.
            logger.warning(
                "API key transport validation failed unexpectedly; rejecting token",
                exc_info=True,
            )
            return None

    async def verify_token(self, token: str) -> AccessToken | None:
        """Verify a Bearer token.

        For API key tokens (prefix match):
        - When a Flask app is configured, validates the key against FAB at
          the transport layer and rejects invalid keys with a transport-level
          401 before any MCP method is reached.
        - When no app is configured (test/compat mode), falls back to prefix-
          only acceptance and defers DB validation to the Flask layer.

        For embedded guest tokens (when a guest verifier is configured), the
        token is validated against the core ``GUEST_TOKEN_JWT_*`` config before
        the JWT verifier is tried.

        For all other tokens, delegates to the wrapped JWT verifier when one
        is configured; rejects if no JWT verifier is configured.
        """
        if any(token.startswith(prefix) for prefix in self._api_key_prefixes):
            if self._app is not None:
                from superset.mcp_service.worker import (
                    ApiKeyLookupBusyError,
                    run_api_key_lookup,
                )

                # Lookups get their own bounded, pool-budgeted thread so that
                # unauthenticated requests cannot delay audit writes or RBAC
                # filtering on the shared transport thread.
                try:
                    result = await run_api_key_lookup(
                        self._app, self._validate_api_key_sync, token
                    )
                except ApiKeyLookupBusyError:
                    logger.warning(
                        "Too many API key lookups in flight; rejecting token"
                    )
                    return None
                if result is None:
                    logger.debug(
                        "API key rejected at transport layer (invalid or expired)"
                    )
                    return None
                username, key_scopes = result
                return TransportValidatedAPIKeyToken(
                    token=token,
                    client_id="api_key",
                    validated_username=username,
                    # Preserve the key's own scopes exactly. FastMCP's
                    # transport refuses (HTTP 403) a key that lacks any of
                    # ``self.required_scopes``, including an unscoped key.
                    # When none are required, an empty list adds no per-tool
                    # scope restrictions. Role checks depend on MCP_RBAC_ENABLED.
                    scopes=key_scopes,
                    claims={
                        API_KEY_PASSTHROUGH_CLAIM: True,
                        API_KEY_VALIDATED_USERNAME_CLAIM: username,
                    },
                )

            # No app configured: fall back to prefix-only pass-through so
            # ``_resolve_user_from_api_key`` handles DB validation. Without an
            # app there is no DB access here, so the key's own ApiKey.scopes
            # cannot be read — the verifier-global required_scopes are used
            # instead. Authorization is still enforced downstream via
            # ``check_tool_permission`` (RBAC).
            logger.debug("API key token detected (prefix match), passing through")
            return AccessToken(
                token=token,
                client_id="api_key",
                scopes=list(self.required_scopes or []),
                claims={API_KEY_PASSTHROUGH_CLAIM: True},
            )

        # Guest tokens are tried before the JWT verifier (they're HS256-signed
        # with a different key and would otherwise be rejected). A non-guest
        # token returns None and falls through to the JWT path.
        if self._guest_verifier is not None:
            guest_access_token = await self._guest_verifier.verify_token(token)
            if guest_access_token is not None:
                return guest_access_token

        if self._jwt_verifier is None:
            logger.debug(
                "Bearer token does not match any API key prefix and no JWT "
                "verifier is configured; rejecting"
            )
            return None

        jwt_access_token = await self._jwt_verifier.verify_token(token)
        # Internal identity-routing claims are not evidence of validation
        # when supplied by an IdP. Preserve the JWT's own user identity.
        if jwt_access_token is not None:
            jwt_claims = getattr(jwt_access_token, "claims", None)
            internal_claims = {
                GUEST_TOKEN_CLAIM,
                API_KEY_PASSTHROUGH_CLAIM,
                API_KEY_VALIDATED_USERNAME_CLAIM,
            }
            if isinstance(jwt_claims, dict) and internal_claims.intersection(
                jwt_claims
            ):
                # Rebuild, not mutate: claims may be immutable/copied,
                # so pop() can no-op.
                stripped = {
                    k: v for k, v in jwt_claims.items() if k not in internal_claims
                }
                jwt_access_token = jwt_access_token.model_copy(
                    update={"claims": stripped}
                )
        return jwt_access_token
