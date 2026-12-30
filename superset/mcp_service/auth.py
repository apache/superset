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
Authentication and authorization hooks for MCP tools.

This module provides:
- User authentication from JWT, API key, or configured dev user
- RBAC permission checking aligned with Superset's REST API permissions
- Dataset access validation
- Session lifecycle management

The RBAC enforcement mirrors Flask-AppBuilder's @protect() decorator,
ensuring MCP tools respect the same permission model as the REST API.

Supports multiple authentication methods:
1. API Key authentication via FAB SecurityManager (configurable prefix)
2. JWT token authentication (via FastMCP BearerAuthProvider)
3. Development mode (MCP_DEV_USERNAME configuration)

API Key Authentication:
- Users create API keys via FAB's /api/v1/security/api_keys/ endpoints
- Keys use configurable prefixes (FAB_API_KEY_PREFIXES, default: ["sst_"])
- Keys are validated by FAB's SecurityManager.validate_api_key()
- Keys inherit the user's roles and permissions via FAB's RBAC

Configuration:
- FAB_API_KEY_ENABLED: Flask config key to enable API key auth (default: False)
- FAB_API_KEY_PREFIXES: Key prefixes (default: ["sst_"])
- MCP_DEV_USERNAME: Fallback username for development
"""

import logging
import time
from collections.abc import Callable, Coroutine, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from typing import (
    Any,
    cast,
    TYPE_CHECKING,
    TypeAlias,
    TypeVar,
)

from flask import current_app, g, has_app_context, has_request_context
from flask_appbuilder.security.sqla.models import User

from superset import is_feature_enabled, security_manager
from superset.mcp_service.composite_token_verifier import (
    API_KEY_PASSTHROUGH_CLAIM,
    get_verifier_client_id,
    TransportValidatedAPIKeyToken,
)
from superset.mcp_service.guest_token_verifier import GUEST_TOKEN_CLAIM
from superset.mcp_service.mcp_config import (
    default_user_resolver,
    get_mcp_analytics_timeout,
    get_mcp_api_key_enabled,
    MCP_GUEST_ALLOWED_TOOLS,
    validate_multi_issuer_user_resolver,
)
from superset.mcp_service.session_scope import _mcp_session_token
from superset.mcp_service.utils.error_sanitization import (
    sanitize_for_log as _sanitize_for_log,
)
from superset.mcp_service.utils.tool_errors import MCPValidationError
from superset.security.api_key_scopes import (
    get_resource_scope,
    METHOD_PERMISSION_SCOPE_ACTION,
    RESOURCE_SCOPE_NAME as RESOURCE_SCOPE_NAME,
)
from superset.security.guest_token import GuestUser
from superset.security.session_invalidation import is_credential_invalidated

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable
    from superset.mcp_service.chart.chart_utils import DatasetValidationResult
    from superset.security.guest_token import GuestToken

# Type variable for decorated functions
F = TypeVar("F", bound=Callable[..., Any])

logger = logging.getLogger(__name__)

# The resolved user's id for the current tool call, set by
# _setup_user_context(). g.user is only valid for the lifetime of the
# per-call app context pushed by _get_app_context_manager() (see its
# docstring) and is gone by the time LoggingMiddleware's on_call_tool/
# on_message finally-blocks run after call_next() returns. This ContextVar
# survives that context pop (mirrors _mcp_call_id_var in middleware.py) so
# audit logging can attribute the call to the right user.
_mcp_user_id_var: ContextVar[int | None] = ContextVar("mcp_user_id", default=None)

# Whether the call resolved to an embedded guest. The error middleware renders
# the response outside the tool's app context, where ``g.user`` no longer
# holds the guest, so this survives the pop like ``_mcp_user_id_var`` and lets
# the response follow the same redaction rule as the tool's own messages.
_mcp_guest_var: ContextVar[bool | None] = ContextVar("mcp_guest", default=None)

# An MCP request resolves to a real DB ``User`` or, for embedded guests, a
# ``GuestUser`` (an AnonymousUserMixin, not a ``User`` subclass). Both are valid
# authenticated principals for tool execution.
MCPUser: TypeAlias = User | GuestUser

# Constants for RBAC permission attributes (mirrors FAB conventions)
PERMISSION_PREFIX = "can_"
CLASS_PERMISSION_ATTR = "_class_permission_name"
METHOD_PERMISSION_ATTR = "_method_permission_name"

# How far a JWT's ``iat`` may be ahead of this server's clock and still count
# as its issue time for the sign-out check.
_JWT_IAT_CLOCK_SKEW_SECONDS: int = 30

# Tools already warned about for declaring no class_permission_name, so the
# warning surfaces once per tool instead of on every protected-tool call.
_warned_permissionless_tools: set[str] = set()


class MCPNoAuthSourceError(MCPValidationError):
    """Raised when no authentication source is configured for MCP."""


# Maps a tool's method permission to the OAuth-style token scope it requires.
# Used by ``check_tool_permission`` for scope-aware authorization: enforcement
# is the INTERSECTION of token scopes and DB RBAC. Only applied when the token
# actually carries scopes — see ``_token_scope_allows``.
#
# SECURITY: this map must cover EVERY method permission used by an MCP tool.
# A scoped token presented for a method that is NOT in this map is denied
# (fail closed) rather than allowed, so adding a tool with a new custom
# permission cannot silently bypass scope enforcement. ``execute_sql_query``
# is a privileged, write-class operation and therefore requires the write
# scope. When introducing a new method permission, add it here.
_METHOD_TO_REQUIRED_SCOPE = {
    method: f"superset:{action}"
    for method, action in METHOD_PERMISSION_SCOPE_ACTION.items()
}


def _required_resource_scope(
    class_permission_name: str, method_permission_name: str
) -> str | None:
    """Compute the ``superset:<resource>:<action>`` scope string for a tool.

    Returns None if either the resource or the action isn't mapped — callers
    must treat that as "no per-resource scope available," not as a grant;
    the flat ``_METHOD_TO_REQUIRED_SCOPE`` fallback still applies in that case
    (see ``_token_scope_allows``).
    """
    return get_resource_scope(class_permission_name, method_permission_name)


def _get_token_scopes() -> set[str] | None:
    """Return the set of scopes on the current JWT access token, or None.

    Returns None when there is no JWT context or the token carries no scopes,
    so callers can fall back to RBAC-only behavior (back-compat for API-key and
    scope-less JWT deployments). Returns a (possibly populated) set only when
    the token explicitly advertises scopes.
    """
    try:
        from fastmcp.server.dependencies import get_access_token
    except ImportError:
        return None

    try:
        access_token = get_access_token()
    except Exception:  # noqa: BLE001 - fail closed on token-context errors
        logger.exception("Unable to resolve MCP access-token scopes")
        # ``None`` means that no scoped credential was presented and enables
        # legacy RBAC-only behavior. An empty set instead makes every scope
        # check fail, so an unexpected context error cannot erase restrictions
        # carried by a credential.
        return set()

    if access_token is None:
        return None

    scopes_from_token = getattr(access_token, "scopes", None)
    if not scopes_from_token:
        # Token present but no scopes advertised: do NOT enforce scope checks.
        return None
    ignored_scopes = current_app.config.get("MCP_IGNORED_SCOPES", {})
    scopes = {str(s) for s in scopes_from_token if str(s) not in ignored_scopes}
    if not scopes:
        # Token where all scopes advertised are ignored: do NOT enforce scope checks.
        return None
    return scopes


def _token_scope_allows(
    method_permission_name: str, class_permission_name: str | None = None
) -> bool:
    """Return whether the current token's scopes permit the given method.

    Back-compat: returns True (allow) when the token carries no scopes or there
    is no JWT context, so deployments not using scopes keep RBAC-only behavior.
    Only when the token advertises scopes is the mapped required scope enforced.

    The per-resource scope (``superset:<resource>:<action>``, derived via
    ``_required_resource_scope``) is an ALTERNATIVE grant path alongside the
    flat method scope: a token carrying either the flat scope
    (e.g. ``superset:read``) or the matching per-resource scope
    (e.g. ``superset:dashboard:read``) is allowed, so already-issued
    flat-scoped tokens keep working unchanged.
    """
    token_scopes = _get_token_scopes()
    if token_scopes is None:
        return True
    required_scope = _METHOD_TO_REQUIRED_SCOPE.get(method_permission_name)
    if required_scope is None:
        # Fail closed: a scoped token was presented for a method permission that
        # is not in the scope map. Rather than silently bypassing scope
        # enforcement, deny it so an unmapped (e.g. newly added custom) method
        # permission cannot be reached by a scoped token. Map the permission in
        # ``_METHOD_TO_REQUIRED_SCOPE`` to grant access.
        logger.warning(
            "Denying scoped token for unmapped method permission '%s'; "
            "add it to _METHOD_TO_REQUIRED_SCOPE to grant scoped access.",
            method_permission_name,
        )
        return False
    if required_scope in token_scopes:
        return True
    if class_permission_name is not None:
        resource_scope = _required_resource_scope(
            class_permission_name, method_permission_name
        )
        if resource_scope is not None and resource_scope in token_scopes:
            return True
    return False


class MCPPermissionDeniedError(PermissionError):
    """Raised when user lacks required RBAC permission for an MCP tool.

    Inherits from ``PermissionError`` so the middleware classifies denials as
    user errors (HTTP 403 / WARNING log / "Access denied" sanitized message)
    rather than unexpected server errors.
    """

    def __init__(
        self,
        permission_name: str,
        view_name: str,
        user: str | None = None,
        tool_name: str | None = None,
    ):
        self.permission_name = permission_name
        self.view_name = view_name
        self.user = user
        self.tool_name = tool_name
        message = (
            f"Permission denied: {permission_name} on {view_name}"
            + (f" for user {user}" if user else "")
            + (f" (tool: {tool_name})" if tool_name else "")
        )
        super().__init__(message)


def _log_scope_denial(
    func: Callable[..., Any],
    method_permission_name: str,
    permission_str: str,
    class_permission_name: str,
    *,
    log_denial: bool,
) -> None:
    """Log a scope-based denial for a tool the user has RBAC access to.

    Extracted from ``check_tool_permission`` to keep that function's
    cyclomatic complexity in check.
    """
    required_scope = _METHOD_TO_REQUIRED_SCOPE.get(method_permission_name)
    resource_scope = _required_resource_scope(
        class_permission_name, method_permission_name
    )
    scope_desc = (
        resource_scope
        or required_scope
        or f"unmapped method permission '{method_permission_name}'"
    )
    if log_denial:
        logger.warning(
            "Scope denied for user %s: token lacks required scope "
            "'%s' for %s on %s (tool: %s)",
            _sanitize_for_log(g.user.username),
            scope_desc,
            permission_str,
            class_permission_name,
            func.__name__,
        )
    else:
        logger.debug(
            "Tool hidden for user %s: token lacks required scope '%s' (tool: %s)",
            _sanitize_for_log(g.user.username),
            scope_desc,
            func.__name__,
        )


# Default-deny allow-list for embedded guests: a guest may call only these tools,
# regardless of MCP_RBAC_ENABLED or how the guest role (PUBLIC_ROLE_LIKE) is
# configured. Everything else is denied, including newly added tools until listed.
# Single source of truth: MCP_GUEST_ALLOWED_TOOLS in mcp_config.py.
_DEFAULT_GUEST_ALLOWED_TOOLS: frozenset[str] = frozenset(MCP_GUEST_ALLOWED_TOOLS)


def _guest_allowed_tools() -> frozenset[str]:
    """The tool allow-list for embedded guests (``MCP_GUEST_ALLOWED_TOOLS`` or the
    default). A str config is rejected — it would make ``in`` do substring
    matching — and falls back to the safe default."""
    allowed = current_app.config.get("MCP_GUEST_ALLOWED_TOOLS")
    if not isinstance(allowed, (set, frozenset, list, tuple)):
        if allowed is not None:
            logger.warning(
                "MCP_GUEST_ALLOWED_TOOLS must be a set/list of tool names, got %s; "
                "using the default allow-list",
                type(allowed).__name__,
            )
        return _DEFAULT_GUEST_ALLOWED_TOOLS
    return frozenset(allowed)


def _default_restricted_tool_policy(user: Any) -> frozenset[str] | None:
    """Map a principal to its MCP tool allow-list, or None when the principal is
    not allow-list-restricted (RBAC governs instead). Embedded guests are the
    built-in restricted principal; override ``MCP_RESTRICTED_TOOL_POLICY`` to add
    others (e.g. a future embedded principal type)."""
    if isinstance(user, GuestUser):
        return _guest_allowed_tools()
    return None


def _tool_denied_for_principal(func: Callable[..., Any]) -> bool:
    """True when the current principal is allow-list-restricted and ``func`` is
    not on its allow-list. Default-deny for restricted principals (embedded guests
    by default), holds even with MCP_RBAC_ENABLED off; unrestricted principals are
    governed by RBAC and never blocked here."""
    policy = (
        current_app.config.get("MCP_RESTRICTED_TOOL_POLICY")
        or _default_restricted_tool_policy
    )
    if not callable(policy):
        # A misconfigured (non-callable) policy must not crash every tool call:
        # fall back to the built-in default, same as MCP_GUEST_ALLOWED_TOOLS.
        logger.warning(
            "MCP_RESTRICTED_TOOL_POLICY is not callable (%s); using the default policy",
            type(policy).__name__,
        )
        policy = _default_restricted_tool_policy
    allowed = policy(getattr(g, "user", None))
    if allowed is None:
        return False
    if not isinstance(allowed, (set, frozenset, list, tuple)):
        # A misbehaving custom policy must not open the surface: fail closed.
        logger.warning(
            "MCP_RESTRICTED_TOOL_POLICY returned %s, expected a set/list or None; "
            "denying all tools for this principal",
            type(allowed).__name__,
        )
        return True
    return getattr(func, "__name__", None) not in allowed


def manual_class_permissions(*class_names: str) -> Callable[[F], F]:
    """Declare resource classes checked manually by a multi-resource tool.

    The outer auth gate accepts a scope for any declared class. The tool MUST
    enforce both RBAC and token scope for the actual requested class before
    accessing it. Apply below @tool so registration sees this metadata.
    """

    def decorate(func: F) -> F:
        """Attach the resource-scope alternatives without bypassing auth."""
        func._manual_class_permissions = class_names  # type: ignore[attr-defined]
        return func

    return decorate


def _tool_scope_allows(
    func: Callable[..., Any], method_name: str, class_name: str | None = None
) -> bool:
    """Check static scopes or the declared alternatives for a manual check."""
    if class_name:
        return _token_scope_allows(method_name, class_name)
    if classes := getattr(func, "_manual_class_permissions", ()):
        return any(_token_scope_allows(method_name, name) for name in classes)
    return _token_scope_allows(method_name)


def check_tool_permission(  # noqa: C901
    func: Callable[..., Any], *, log_denial: bool = True
) -> bool:
    """Check if the current user has RBAC permission for an MCP tool.

    Reads permission metadata stored on the function by the @tool decorator
    and uses Superset's security_manager to verify access.

    Controlled by the ``MCP_RBAC_ENABLED`` config flag (default True).
    Set to False in superset_config.py to disable RBAC checking.

    Args:
        func: The tool function with optional permission attributes.
        log_denial: When False, log denials at DEBUG level instead of WARNING.
            Pass False for list-time visibility checks to avoid per-tool warning
            noise for every hidden tool on every ``tools/list`` request.

    Returns:
        True if user has permission or no permission is required.
    """
    try:
        # Restricted principals (embedded guests by default) are default-deny:
        # only allow-listed tools pass, enforced regardless of RBAC config (holds
        # even when MCP_RBAC_ENABLED is False).
        if _tool_denied_for_principal(func):
            if log_denial:
                logger.warning(
                    "Tool %s denied for restricted principal (not allow-listed)",
                    func.__name__,
                )
            else:
                logger.debug(
                    "Tool %s hidden for restricted principal (not allow-listed)",
                    func.__name__,
                )
            return False

        method_permission_name = getattr(func, METHOD_PERMISSION_ATTR, "read")
        class_permission_name = getattr(func, CLASS_PERMISSION_ATTR, None)

        # Token capabilities and user RBAC are independent restrictions.
        # Disabling RBAC must not discard scopes explicitly carried by a key.
        if not current_app.config.get("MCP_RBAC_ENABLED", True):
            return _tool_scope_allows(
                func, method_permission_name, class_permission_name
            )

        if not hasattr(g, "user") or not g.user:
            if log_denial:
                logger.warning(
                    "No user context for permission check on tool: %s", func.__name__
                )
            else:
                logger.debug(
                    "No user context for permission check on tool: %s", func.__name__
                )
            return False

        if not class_permission_name:
            # No RBAC configured for this tool; allow by default. This is a
            # supported configuration (a protected tool may intentionally
            # declare no permission class), but surface it ONCE per tool so an
            # accidental omission on a sensitive tool doesn't silently fail open
            # — without emitting a WARNING on every protected-tool call.
            if func.__name__ not in _warned_permissionless_tools:
                _warned_permissionless_tools.add(func.__name__)
                logger.warning(
                    "Tool %s is permission-protected but declares no "
                    "class_permission_name; allowing access without an RBAC check",
                    func.__name__,
                )
            if not _tool_scope_allows(func, method_permission_name):
                if log_denial:
                    logger.warning(
                        "Scope denied for permission-less tool %s: token lacks "
                        "required scope for method %s",
                        func.__name__,
                        method_permission_name,
                    )
                return False
            return True

        permission_str = f"{PERMISSION_PREFIX}{method_permission_name}"

        has_permission = security_manager.can_access(
            permission_str, class_permission_name
        )

        # Scope-aware authorization: enforce the INTERSECTION of token scopes
        # and DB RBAC. A tool is allowed only if the user has the RBAC
        # permission AND the token carries the required scope.
        #
        # Back-compat: scope enforcement applies ONLY when the token actually
        # advertises scopes. Tokens/deployments that don't use scopes (API keys,
        # scope-less JWTs, dev-mode) fall through to RBAC-only behavior — see
        # ``_token_scope_allows``.
        if has_permission and not _token_scope_allows(
            method_permission_name, class_permission_name
        ):
            _log_scope_denial(
                func,
                method_permission_name,
                permission_str,
                class_permission_name,
                log_denial=log_denial,
            )
            return False

        if not has_permission:
            if log_denial:
                logger.warning(
                    "Permission denied for user id=%s: %s on %s (tool: %s)",
                    getattr(g.user, "id", "?"),
                    permission_str,
                    class_permission_name,
                    func.__name__,
                )
            else:
                logger.debug(
                    "Tool hidden for user id=%s: %s on %s (tool: %s)",
                    getattr(g.user, "id", "?"),
                    permission_str,
                    class_permission_name,
                    func.__name__,
                )

        return has_permission

    except (AttributeError, ValueError, RuntimeError) as e:
        logger.warning("Error checking tool permission: %s", e)
        return False


def is_tool_visible_without_user(tool: Any) -> bool:
    """Protected tools can require authentication even without an RBAC class."""
    func = getattr(tool, "fn", None)
    return (
        callable(func)
        and not getattr(func, "_mcp_auth_protected", False)
        and not getattr(func, CLASS_PERMISSION_ATTR, None)
    )


def is_tool_visible_to_current_user(tool: Any) -> bool:
    """Return whether the current user can see a tool in tools/list.

    Checks both RBAC permissions and data-model metadata privacy. The caller
    must set ``g.user`` before calling this function.

    This is the single source of truth for tool visibility — called from both
    ``RBACToolVisibilityMiddleware`` (``tools/list``) and
    ``_tool_allowed_for_current_user()`` (tool search).

    Args:
        tool: A FastMCP Tool object.

    Returns:
        True if the tool is visible to the current user, False otherwise.
    """
    try:
        tool_func = getattr(tool, "fn", None)
        if tool_func is None:
            return True

        # Hide non-allow-listed tools from restricted principals in tools/list
        # regardless of RBAC config (enforced again at call time in
        # check_tool_permission, including for permission-less tools).
        if _tool_denied_for_principal(tool_func):
            return False

        if not current_app.config.get("MCP_RBAC_ENABLED", True):
            return check_tool_permission(tool_func, log_denial=False)

        from superset.mcp_service.privacy import (
            tool_requires_data_model_metadata_access,
            user_can_view_data_model_metadata,
        )

        if (
            tool_requires_data_model_metadata_access(tool_func)
            and not user_can_view_data_model_metadata()
        ):
            return False

        return check_tool_permission(tool_func, log_denial=False)

    except (AttributeError, RuntimeError, ValueError):
        logger.debug("Could not evaluate tool visibility for current user")
        return False


def load_user_with_relationships(
    username: str | None = None, email: str | None = None
) -> User | None:
    """Load a user with roles and group roles eagerly loaded.

    Delegates to :meth:`SupersetSecurityManager.find_user_with_relationships`,
    which mirrors FAB's ``find_user`` (including ``auth_username_ci`` and
    ``MultipleResultsFound`` handling) while adding eager loading of
    ``User.roles`` and ``User.groups.roles`` to prevent detached-instance
    errors when the SQLAlchemy session is closed or rolled back after the
    lookup — as happens in MCP tool-execution contexts.

    Raises:
        ValueError: If neither username nor email is provided
    """
    if not username and not email:
        raise ValueError("Either username or email must be provided")

    return security_manager.find_user_with_relationships(username=username, email=email)


def _reverify_guest_bearer(access_token: Any) -> dict[str, Any]:
    """Re-verify a guest-marked token's raw bearer as a Superset guest token.

    The guest marker and ``client_id == "guest"`` identify a token admitted by
    ``GuestTokenVerifier``, but neither is bound to the bearer: a token source
    that does not strip the marker (e.g. a verifier wrapped next to the
    ``CompositeTokenVerifier`` in a FastMCP ``MultiAuth``) can pass both through
    from an external IdP JWT. Decoding the bearer with ``GUEST_TOKEN_JWT_SECRET``
    binds the guest identity to a token only Superset can mint, and the decoded
    claims (not the ``AccessToken`` copy) build the ``GuestUser``.

    Raises:
        ValueError: If the bearer is not a valid guest token (fail closed).
    """
    raw_token = getattr(access_token, "token", None)
    parsed: Any = None
    try:
        if isinstance(raw_token, str) and raw_token:
            parsed = security_manager.parse_jwt_guest_token(raw_token)
        if (
            not isinstance(parsed, dict)
            or parsed.get("type") != "guest"
            or parsed.get("user") is None
            or parsed.get("resources") is None
            or parsed.get("rls_rules") is None
            or not parsed.get("exp")
            or security_manager._is_guest_token_revoked(parsed)  # noqa: SLF001
        ):
            parsed = None
    except Exception:  # noqa: BLE001 — verification or revocation backend failure
        # Discovery must treat backend failures as rejected credentials, not
        # unexpected setup errors that can expose public tools.
        parsed = None
    if parsed is None:
        logger.warning("Guest-marked token is not a valid guest token; rejecting")
        raise MCPValidationError("Guest-marked token is not a valid guest token")
    return parsed


def _resolve_user_from_jwt_context(app: Any) -> MCPUser | None:  # noqa: C901
    """
    Resolve the current user from the MCP SDK's per-request JWT context.

    Uses FastMCP's ``get_access_token()`` which returns the JWT AccessToken
    for the current async task via a ContextVar — safe across concurrent
    requests, unlike ``g.user`` which can be stale.

    The username is extracted from token claims using a configurable resolver
    (``MCP_USER_RESOLVER`` config) or the default ``default_user_resolver()``.

    Returns:
        User object with relationships loaded, or None if no JWT context
        (i.e. no token present — caller should fall through to next source).
        For a verified embedded guest token (verifier ``client_id == "guest"``,
        see ``get_verifier_client_id``) returns the corresponding ``GuestUser``
        built from the re-verified bearer's resources/RLS.

    Raises:
        ValueError: If JWT resolves a username that doesn't exist in the DB,
            or a guest-marked token is presented while guest auth is disabled
            or its bearer is not a valid guest token (fail closed — do NOT fall
            through to weaker auth sources).
        MCPAuthConfigError: If more than one JWT issuer is trusted
            (``MCP_JWT_ISSUER`` is a list/tuple/set) and no issuer-aware
            ``MCP_USER_RESOLVER`` is configured (fail closed — see
            ``validate_multi_issuer_user_resolver``).
    """
    try:
        from fastmcp.server.dependencies import get_access_token
    except ImportError:
        logger.debug("fastmcp.server.dependencies not available, skipping JWT context")
        return None

    access_token = get_access_token()
    if access_token is None:
        return None

    # API key pass-through: CompositeTokenVerifier accepted this token
    # at the transport layer but defers actual validation to
    # _resolve_user_from_api_key() (priority 2 in get_user_from_request).
    # Require client_id=="api_key" (set by CompositeTokenVerifier) in addition
    # to the claim so that an external IdP JWT that happens to include the
    # claim name is not misclassified as an API-key pass-through.
    claims = getattr(access_token, "claims", None)

    # Embedded guest token (already admitted by the GuestTokenVerifier): resolve
    # as the highest-priority identity so a valid guest is never downgraded.
    # Anti-forgery: only the GuestTokenVerifier sets the marker (the composite
    # verifier strips it from JWT tokens), this branch requires guest auth
    # enabled, and the raw bearer is re-verified as a guest token below, so a
    # crafted IdP JWT with the marker can't pose as a guest even when it reaches
    # here through a token source that does not strip the marker.
    if (
        isinstance(claims, dict)
        and claims.get(GUEST_TOKEN_CLAIM)
        and get_verifier_client_id(access_token) == "guest"
    ):
        if not (
            is_feature_enabled("EMBEDDED_SUPERSET")
            and app.config.get("MCP_EMBEDDED_GUEST_AUTH_ENABLED", False)
        ):
            logger.warning(
                "Guest-marked token presented but embedded guest auth is not "
                "enabled; rejecting"
            )
            # Fail closed, matching the sibling failure branches below: a
            # guest-marked token is an explicit (rejected) authentication
            # attempt, not an absent one. Returning None here would let the
            # request degrade to weaker auth sources (API key,
            # MCP_DEV_USERNAME, or a middleware-set g.user).
            raise MCPValidationError(
                "Guest-marked token presented but embedded guest auth is not enabled"
            )
        guest_claims = _reverify_guest_bearer(access_token)
        logger.debug("Resolving MCP request as embedded guest user")
        return security_manager.get_guest_user_from_token(
            cast("GuestToken", guest_claims)
        )

    if isinstance(claims, dict) and claims.get(API_KEY_PASSTHROUGH_CLAIM):
        if get_verifier_client_id(access_token) == "api_key":
            if not get_mcp_api_key_enabled(app):
                # An explicit authentication attempt must not fall through to
                # a development or middleware identity when keys are disabled.
                raise PermissionError(
                    "Authentication required. No valid credentials provided."
                )
            logger.debug(
                "API key pass-through token detected, deferring to API key auth"
            )
            return None
        logger.debug(
            "API key passthrough claim present but client_id is not 'api_key';"
            " processing as JWT"
        )

    # Multi-issuer safety: when more than one issuer is trusted, a bare
    # username/email lookup is NOT issuer-scoped, so two issuers that mint the
    # same username/email claim would resolve to the same Superset user.
    #
    # Single-issuer deployments (the common case) are safe — the issuer is
    # already pinned by the verifier, so the username space is unambiguous and
    # we keep the existing lookup key to avoid breaking them. For multi-issuer
    # configs without an issuer-aware MCP_USER_RESOLVER, fail closed rather
    # than resolving an identity that isn't actually scoped to the trusted
    # issuer (mirrors the startup-time config checks in
    # create_default_mcp_auth_factory / superset.initialization).
    validate_multi_issuer_user_resolver(app)

    # Use configurable resolver or default

    resolver = app.config.get("MCP_USER_RESOLVER", default_user_resolver)
    username = resolver(app, access_token)

    if not username:
        # Fail closed: JWT is present but identity cannot be determined.
        # Do NOT fall through to weaker auth sources.
        raise MCPValidationError(
            "JWT context present but no username could be extracted from claims"
        )

    # Try username lookup first, then email fallback for OIDC email claims
    user = load_user_with_relationships(username)
    if not user and "@" in username:
        user = load_user_with_relationships(email=username)
    if not user:
        # Fail closed: JWT says this user should exist but they don't.
        # Do NOT fall through to MCP_DEV_USERNAME or stale g.user.
        # Avoid echoing the JWT-extracted username in the exception message
        # (CodeQL py/clear-text-logging-sensitive-data).
        logger.debug("JWT-authenticated user not found in database (identity from JWT)")
        raise MCPValidationError(
            "JWT authenticated user not found in Superset database. "
            "Ensure the user exists before granting MCP access."
        )

    _refuse_jwt_issued_before_sign_out(user, claims)
    return user


def _refuse_jwt_issued_before_sign_out(user: User, claims: Any) -> None:
    """
    Apply the sign-out rule of browser sessions and Superset's own JWTs: a
    token issued before the user's invalidation epoch is not accepted.

    An ``iat`` later than now (beyond a small clock skew), such as one in
    milliseconds, is not a usable issue time, so it is handled like a missing
    one. Superset's own JWTs never get this far with such an ``iat``: the REST
    API decoder refuses them.
    """
    issued_at: Any = claims.get("iat") if isinstance(claims, dict) else None
    iat_in_future: bool = (
        isinstance(issued_at, (int, float))
        and not isinstance(issued_at, bool)
        and issued_at > time.time() + _JWT_IAT_CLOCK_SKEW_SECONDS
    )
    if not is_credential_invalidated(user, None if iat_in_future else issued_at):
        return
    if iat_in_future:
        raise MCPValidationError(
            "JWT iat claim is in the future, which is not accepted for users "
            "with a recorded sign-out. Configure the issuer to send iat in "
            "seconds since the epoch."
        )
    if issued_at is None:
        # Without an ``iat`` claim the issue time is unknown, so the token is
        # handled like a session with no recorded login time.
        raise MCPValidationError(
            "JWT has no iat claim, which is required for users with a "
            "recorded sign-out. Configure the issuer to include iat."
        )
    raise MCPValidationError(
        "JWT was issued before the user's most recent sign-out. Obtain a new token."
    )


def _redact_access_token(access_token: Any) -> None:
    """Redact the raw token value after validation so it does not persist."""
    try:
        object.__setattr__(access_token, "token", "")
    except (AttributeError, TypeError):
        # Immutable AccessToken: the raw token still lives on the object.
        # Log so the failure is visible; downstream log sanitization (where
        # configured) must redact it.
        logger.debug("Could not redact raw API key from AccessToken")


def _load_api_key_user_by_username(username: str) -> User:
    """Load a user by username after transport-layer API key validation."""
    user_with_rels = load_user_with_relationships(username=username)
    if user_with_rels is None:
        raise PermissionError(f"API key user '{username}' not found in database.")
    return user_with_rels


def _validate_api_key_fallback(app: Any, api_key_string: str | None) -> User:
    """Validate an API key via FAB when transport-layer validation was skipped."""
    if not api_key_string:
        raise PermissionError(
            "API key pass-through token is missing the raw token value."
        )

    sm = app.appbuilder.sm
    if not hasattr(sm, "validate_api_key"):
        logger.warning(
            "FAB SecurityManager does not have validate_api_key; "
            "cannot validate API key"
        )
        raise PermissionError(
            "API key validation is not available in this FAB version."
        )

    user = sm.validate_api_key(api_key_string)
    if not user:
        create_url = app.config.get("MCP_API_KEY_CREATE_URL", "/user_info/")
        raise PermissionError(
            f"Invalid or expired API key. Create a new key at {create_url}."
        )

    user_with_rels = load_user_with_relationships(username=user.username)
    if user_with_rels is None:
        logger.warning(
            "Failed to reload API key user id=%s with relationships; "
            "using original user object which may have lazy-loaded relationships",
            getattr(user, "id", "?"),
        )
        return user
    return user_with_rels


def _resolve_user_from_api_key(app: Any) -> User | None:
    """
    Resolve the current user from an API key passed via Bearer token.

    Reads the token from FastMCP's per-request ``AccessToken`` (set by
    ``CompositeTokenVerifier`` when a Bearer token matches an API key
    prefix). The streamable-http transport does not push a Flask request
    context, so we cannot rely on ``flask.request`` headers — the verifier
    already saw the token and stashed it on the ``AccessToken``.

    Returns:
        User object with relationships loaded, or None if no API key
        pass-through token is present or API key auth is not enabled.

    Raises:
        PermissionError: If an API key pass-through token is present but
            invalid/expired (fail closed — do NOT fall through to weaker
            auth sources like ``MCP_DEV_USERNAME``), or if validation is
            not available in this FAB version.
    """
    if not get_mcp_api_key_enabled(app):
        return None

    try:
        from fastmcp.server.dependencies import get_access_token
    except ImportError:
        logger.debug("fastmcp.server.dependencies not available, skipping API key auth")
        return None

    access_token = get_access_token()
    if access_token is None:
        return None

    # Only validate tokens that the CompositeTokenVerifier flagged as
    # API key pass-throughs. Plain JWTs were already validated by the JWT
    # verifier and resolved in _resolve_user_from_jwt_context.
    claims = getattr(access_token, "claims", None)
    if not (isinstance(claims, dict) and claims.get(API_KEY_PASSTHROUGH_CLAIM)):
        return None
    # Defense-in-depth: require client_id=="api_key" (set by CompositeTokenVerifier)
    # to guard against rogue external IdP JWTs that include the passthrough claim.
    if get_verifier_client_id(access_token) != "api_key":
        return None

    # Fast path: only our FAB-validating verifier can produce this token type.
    # A username claim and client_id alone can both come from an external IdP.
    if isinstance(access_token, TransportValidatedAPIKeyToken):
        _redact_access_token(access_token)
        return _load_api_key_user_by_username(access_token.validated_username)

    # Fallback: prefix-only acceptance, a deserialized token, or an external
    # source's claims. Validate the raw token against FAB here instead.
    api_key_string = getattr(access_token, "token", None)
    _redact_access_token(access_token)
    return _validate_api_key_fallback(app, api_key_string)


def get_user_from_request() -> MCPUser:
    """
    Get the current user for the MCP tool request.

    Priority order:
    1. JWT auth context (per-request ContextVar from MCP SDK) — safest. This
       also resolves a verified embedded guest token to a ``GuestUser`` (when
       ``MCP_EMBEDDED_GUEST_AUTH_ENABLED`` + ``EMBEDDED_SUPERSET`` are on), so a
       guest can never be downgraded to a lower-priority source.
    2. API key from Authorization header (via FAB SecurityManager)
    3. MCP_DEV_USERNAME from configuration (for development/testing)
    4. g.user fallback (for external middleware like Preset's
       WorkspaceContextMiddleware that sets g.user fresh per request)

    This ordering prevents stale ``g.user`` from a previous tool call
    from being used in open-source deployments where no middleware
    refreshes ``g.user`` per request.

    Returns:
        User object with roles and groups eagerly loaded

    Raises:
        ValueError: If user cannot be authenticated or found
    """
    # Priority 1: JWT context (per-request safe via ContextVar)
    if (jwt_user := _resolve_user_from_jwt_context(current_app)) is not None:
        return jwt_user

    # Priority 2: API key authentication via FAB SecurityManager
    if (api_key_user := _resolve_user_from_api_key(current_app)) is not None:
        return api_key_user

    # Priority 3: Configured dev username for development/single-user deployments
    if username := current_app.config.get("MCP_DEV_USERNAME"):
        user = load_user_with_relationships(username)
        if not user:
            raise MCPValidationError(
                f"User '{username}' not found. "
                f"Please create admin user with: superset fab create-admin"
            )
        return user

    # Priority 4: g.user fallback (set by external middleware, e.g. Preset)
    if hasattr(g, "user") and g.user:
        return g.user

    # No auth source available. Keep the configuration diagnostics in the
    # server logs only -- the message returned to the (unauthenticated) client
    # must not reveal which auth mechanisms are configured.
    auth_enabled = current_app.config.get("MCP_AUTH_ENABLED", False)
    jwt_configured = bool(
        current_app.config.get("MCP_JWKS_URI")
        or current_app.config.get("MCP_JWT_PUBLIC_KEY")
        or current_app.config.get("MCP_JWT_SECRET")
    )
    details = [
        f"No JWT access token in MCP request context "
        f"(MCP_AUTH_ENABLED={auth_enabled}, "
        f"JWT keys configured={jwt_configured})",
        "No API key in Authorization header",
        "MCP_DEV_USERNAME is not configured",
        "g.user was not set by external middleware",
    ]
    logger.warning(
        "MCP request could not be authenticated. Tried: %s",
        "; ".join(details),
    )
    raise MCPNoAuthSourceError(
        "Authentication required. No valid credentials provided."
    )


def has_dataset_access(dataset: "SqlaTable") -> bool:
    """
    Validate user has access to the dataset.

    This function checks if the current user (from Flask g.user context)
    has permission to access the given dataset using Superset's security manager.

    Args:
        dataset: The SqlaTable dataset to check access for

    Returns:
        True if user has access, False otherwise

    Security Note:
        This should be called after mcp_auth_hook has set g.user.
        Returns False on any error to fail securely.
    """
    try:
        # Check if user has read access to the dataset
        if hasattr(g, "user") and g.user:
            # Use Superset's security manager to check dataset access
            return security_manager.can_access_datasource(datasource=dataset)

        # If no user context, deny access
        return False

    except Exception as e:
        logger.warning("Error checking dataset access: %s", e)
        return False  # Deny access on error


def check_chart_data_access(chart: Any) -> "DatasetValidationResult":
    """Validate that the current user can access a chart's underlying dataset.

    This extends the RBAC system: ``mcp_auth_hook`` enforces class-level
    permissions before tool execution; this function enforces data-level
    permissions inside tools after retrieving specific objects.

    Semantic views share the numeric id space with datasets, so the source is
    resolved by ``datasource_type``, never by id alone.

    Args:
        chart: A Slice ORM object with datasource_id and datasource_type

    Returns:
        DatasetValidationResult with is_valid, error, etc.
    """
    from superset.mcp_service.chart.chart_utils import (
        validate_chart_dataset,
        validate_chart_semantic_view,
    )
    from superset.utils.core import DatasourceType

    if getattr(chart, "datasource_type", None) == DatasourceType.SEMANTIC_VIEW.value:
        return validate_chart_semantic_view(chart.datasource_id, check_access=True)
    return validate_chart_dataset(chart.datasource_id, check_access=True)


def _log_user_resolution_failure(exc: ValueError | PermissionError) -> None:
    """Log a user-resolution failure at the appropriate level.

    "No authenticated user found" is expected in unauthenticated/dev
    deployments (no JWT, no API key, no MCP_DEV_USERNAME configured) and
    during tools/list scanning — log at DEBUG to avoid ERROR noise.
    All other failures (e.g. dev username not in DB, permission denied) are
    genuine credential failures and are logged at ERROR.
    """
    if isinstance(exc, MCPNoAuthSourceError):
        logger.debug("MCP: no auth source configured, unauthenticated request")
    else:
        logger.error("MCP user resolution failed, denying request: %s", exc)


def _assert_user_active(user: MCPUser | None) -> None:
    """Raise ValueError if the user account is disabled (no-op for None)."""
    if user is None:
        return
    if not getattr(user, "is_active", getattr(user, "active", True)):
        raise MCPValidationError(
            f"Account for user '{getattr(user, 'username', user)}' is disabled."
        )


def _resolve_user_with_retry() -> MCPUser | None:
    """
    Resolve the current user, retrying once on a stale DB connection.

    Includes retry logic for stale database connections (e.g., SSL dropped
    by proxy/load balancer after idle periods). On OperationalError, the
    session is reset and the user lookup is retried once.

    Returns:
        User object with roles and groups loaded, or None if no Flask context
    """
    from sqlalchemy.exc import OperationalError

    user = None  # Ensure defined before loop in case of unexpected exit

    for attempt in range(2):
        try:
            user = get_user_from_request()

            # Validate user has necessary relationships loaded.
            # Force access to ensure they're loaded if lazy.
            # This is inside the retry loop because relationship loading
            # also hits the DB and can fail on stale SSL connections.
            user_roles = user.roles  # noqa: F841
            if hasattr(user, "groups"):
                user_groups = user.groups  # noqa: F841

            return user
        except RuntimeError as e:
            # No Flask application context (e.g., prompts before middleware runs)
            if "application context" in str(e):
                logger.debug("No Flask app context available for user setup")
                return None
            raise
        except OperationalError as e:
            if attempt == 0:
                # Only retry on connection-level errors (SSL drops, server
                # closed connection). Other OperationalErrors (e.g., lock
                # timeouts) are unlikely to succeed on immediate retry but
                # are bounded to one attempt so the cost is acceptable.
                logger.warning(
                    "Stale DB connection during user setup (attempt 1), "
                    "resetting session and retrying: %s",
                    e,
                )
                _cleanup_session_on_error()
                continue
            logger.error("DB connection failed on retry during user setup: %s", e)
            _cleanup_session_on_error()
            raise
        except (ValueError, PermissionError) as e:
            # User resolution failed — fail closed. Do not fall back to
            # g.user from middleware, as that could allow a request to
            # proceed as a different user in multi-tenant deployments.
            # Clear g.user so error/audit logging doesn't attribute
            # the denied request to the middleware-provided identity.
            _log_user_resolution_failure(e)
            if has_request_context():
                g.pop("user", None)
            raise

    return user


def _setup_user_context() -> MCPUser | None:
    """
    Set up user context for MCP tool execution.

    Returns:
        User object with roles and groups loaded, or None if no Flask context
    """
    # Clear stale g.user to prevent user impersonation across
    # tool calls when no per-request middleware refreshes it.
    # Only clear in app-context-only mode; preserve g.user when
    # a request context is active (external middleware set it).

    if not has_request_context():
        g.pop("user", None)
    # Clear any user_id left over from a previous call in this context
    # (e.g. sequential calls sharing one asyncio task) so a failed/
    # unauthenticated lookup below doesn't inherit a stale value.
    _mcp_user_id_var.set(None)
    _mcp_guest_var.set(None)

    user = _resolve_user_with_retry()
    if user is None:
        return None

    _assert_user_active(user)
    g.user = user
    # GuestUser (embedded auth) has no numeric id; leave the ContextVar
    # cleared (already reset above) rather than raise.
    if (user_id := getattr(user, "id", None)) is not None:
        _mcp_user_id_var.set(user_id)
    from superset.mcp_service.worker import _active_call

    is_guest = isinstance(user, GuestUser)
    _mcp_guest_var.set(is_guest)
    if call := _active_call.get():
        call.user_id = _mcp_user_id_var.get()
        call.is_guest = is_guest
    return user


def _cleanup_session_on_error() -> None:
    """Clean up database session after an exception."""
    from superset.extensions import db

    # pylint: disable=consider-using-transaction
    try:
        db.session.rollback()
        db.session.remove()
    except Exception as e:
        logger.warning("Error cleaning up session after exception: %s", e)


def _remove_session_safe() -> None:
    """Remove the scoped SQLAlchemy session, tolerating SSL/connection errors.

    Thread-pool workers reuse threads across requests.  Before each tool call
    the session is removed to prevent a prior request's thread-local session
    from leaking into the next one.  If the underlying DBAPI connection died
    between requests (e.g. RDS SSL idle-timeout or max-connection-age), the
    rollback implicit in ``session.close()`` raises a ``DBAPIError`` subclass
    (``OperationalError`` for psycopg2, ``InterfaceError`` for some other
    drivers).

    When that happens:
    1. Invalidate the dead connection so the pool discards it (rather than
       returning a broken connection to the next caller).
    2. Retry ``remove()`` to deregister the session from the scoped registry.

    The tool call still proceeds because a fresh connection will be obtained
    on the next DB access.
    """
    from sqlalchemy.exc import DBAPIError

    from superset.extensions import db

    try:
        db.session.remove()
    except DBAPIError as exc:
        logger.warning(
            "Connection error during pre-call session cleanup "
            "(likely SSL/idle timeout); invalidating connection and retrying: %s",
            exc,
        )
        try:
            db.session().invalidate()
        except Exception as invalidate_exc:
            logger.debug(
                "Could not invalidate session after connection error: %s",
                invalidate_exc,
            )
        db.session.remove()  # retry: session deregisters cleanly after invalidation


def _get_app_context_manager() -> AbstractContextManager[None]:
    """Return the right context manager for the current Flask state.

    When a request context is present, external middleware (e.g.
    Preset's WorkspaceContextMiddleware) has already set ``g.user``
    on a per-request app context — reuse it, but still tag the call
    with a per-call session token (see ``_request_tool_call_context``).

    When only a bare app context exists (no request context), push a
    **new** app context so concurrent tool calls do not share one ``g``
    namespace (which would cause ``g.user`` races under asyncio).

    When no context exists at all, push a fresh app context from the
    Flask singleton.

    Every path tags the call with a per-call session token (see
    session_scope.py) so each tool call gets its own SQLAlchemy
    session — otherwise all in-flight async calls on one greenlet
    share the greenlet-scoped session, and one call's teardown
    detaches the others' ORM instances.

    This is the single source of truth for context selection — called
    from both ``mcp_auth_hook`` (tool execution) and
    ``RBACToolVisibilityMiddleware`` (tools/list filtering).
    """
    from contextlib import nullcontext

    from superset.mcp_service.worker import _active_call, _metadata_context_owned

    if _active_call.get() is not None or _metadata_context_owned.get():
        # The tool or metadata worker owns a fresh context/session, including
        # nested helpers and cleanup after its caller stops waiting.
        return nullcontext()
    if has_request_context():
        return _request_tool_call_context()
    return _mcp_tool_call_context()


@contextmanager
def _request_tool_call_context() -> Generator[None, None, None]:
    """Tag a request-backed tool call with a per-call session token.

    The request context is reused as-is (middleware already populated
    ``g.user``), so no new app context is pushed — but without the
    token, concurrent tool calls on the request's greenlet would share
    the greenlet-scoped SQLAlchemy session, the same race that
    ``_mcp_tool_call_context()`` prevents on the no-request path.
    """
    token = _mcp_session_token.set(object())
    try:
        yield
    finally:
        # Deregister this call's session while the token still resolves
        # the registry to it; the request's own greenlet-scoped session
        # is left for the request lifecycle to tear down.
        _remove_session_safe()
        _mcp_session_token.reset(token)


@contextmanager
def _mcp_tool_call_context() -> Generator[None, None, None]:
    """Push a fresh app context tagged with a per-call session token."""
    token = _mcp_session_token.set(object())
    try:
        if has_app_context():
            # Push a new context for the CURRENT app (not get_flask_app()
            # which may return a different instance in test environments).
            with current_app._get_current_object().app_context():
                try:
                    yield
                finally:
                    _remove_session_safe()
        else:
            # Deferred: importing at module level would trigger create_app()
            # before Superset is fully initialised (e.g. during unit-test
            # collection).
            from superset.mcp_service.flask_singleton import get_flask_app

            with get_flask_app().app_context():
                try:
                    yield
                finally:
                    _remove_session_safe()
    finally:
        # Reset only after the app context popped, so teardown's
        # db.session.remove() still resolves to this call's session.
        _mcp_session_token.reset(token)


def mcp_auth_hook(  # noqa: C901
    tool_func: F, *, tool_name: str | None = None
) -> Callable[..., Coroutine[Any, Any, Any]]:
    """
    Authentication and authorization decorator for MCP tools.

    This decorator pushes Flask application context, sets up g.user,
    and enforces RBAC permission checks for MCP tool execution.

    Permission metadata (class_permission_name, method_permission_name) is
    stored on tool_func by the @tool decorator in core_mcp_injection.py.
    If present, check_tool_permission() verifies the user has the required
    FAB permission before the tool function runs.

    tool_name is the registered tool identity, including any extension prefix.
    When supplied, dataset routing scope is checked and the request's dashboard
    filter scope (see dashboard_scope.py) is applied before execution. None
    skips only those checks for resources and prompts, not authentication or
    RBAC. Tools must register through @tool, which supplies this identity.

    A handler wrapped while an extension loads runs in that extension's
    context on every call, as ``get_context()`` and extension storage need.

    Supports both sync and async tool functions.
    """
    import functools
    import inspect
    import types

    # Defer the scope modules' FastMCP dependency until a handler is wrapped,
    # alongside the Context import below.
    from superset.mcp_service.dashboard_scope import apply_call_dashboard_scope
    from superset.mcp_service.dataset_scope import enforce_call_dataset_scope

    is_async = inspect.iscoroutinefunction(tool_func)

    # Detect if the original function expects a ctx: Context parameter.
    # If so, we inject it via get_context() at call time.
    from fastmcp import Context as FMContext

    _tool_sig = inspect.signature(tool_func)
    _needs_ctx = any(
        p.annotation is FMContext
        or (hasattr(p.annotation, "__name__") and p.annotation.__name__ == "Context")
        for p in _tool_sig.parameters.values()
    )

    def _inject_ctx(kwargs: dict[str, Any]) -> dict[str, Any]:
        """Inject FastMCP Context into kwargs if the tool function expects it."""
        if _needs_ctx and "ctx" not in kwargs:
            from fastmcp.server.dependencies import get_context

            kwargs["ctx"] = get_context()
        return kwargs

    if is_async:

        @functools.wraps(tool_func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            with _get_app_context_manager():
                user = _setup_user_context()

                # No Flask context - this is a FastMCP internal operation
                # (e.g., tool discovery, prompt listing) that doesn't require auth
                if user is None:
                    logger.debug(
                        "MCP internal call without Flask context: tool=%s",
                        tool_func.__name__,
                    )
                    return await tool_func(*args, **_inject_ctx(kwargs))

                # RBAC permission check
                if not check_tool_permission(tool_func):
                    method_name = getattr(tool_func, METHOD_PERMISSION_ATTR, "read")
                    raise MCPPermissionDeniedError(
                        permission_name=f"{PERMISSION_PREFIX}{method_name}",
                        view_name=getattr(tool_func, CLASS_PERMISSION_ATTR, "unknown"),
                        user=user.username,
                        tool_name=tool_func.__name__,
                    )

                try:
                    if tool_name is not None:
                        enforce_call_dataset_scope(tool_name, _tool_sig, args, kwargs)
                        # Rewrites the request before the tool builds any
                        # query, so the dashboard's filters reach every
                        # internal path and cache key (or the call is refused).
                        args, kwargs = apply_call_dashboard_scope(
                            tool_name, _tool_sig, args, kwargs
                        )
                    logger.debug(
                        "MCP tool call: user=%s, tool=%s",
                        user.username,
                        tool_func.__name__,
                    )
                    result = await tool_func(*args, **_inject_ctx(kwargs))
                    return result
                except Exception:
                    _cleanup_session_on_error()
                    raise

        inner_wrapper = async_wrapper

    else:

        @functools.wraps(tool_func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            with _get_app_context_manager():
                user = _setup_user_context()

                # No Flask context - this is a FastMCP internal operation
                # (e.g., tool discovery, prompt listing) that doesn't require auth
                if user is None:
                    logger.debug(
                        "MCP internal call without Flask context: tool=%s",
                        tool_func.__name__,
                    )
                    return tool_func(*args, **_inject_ctx(kwargs))

                # RBAC permission check
                if not check_tool_permission(tool_func):
                    method_name = getattr(tool_func, METHOD_PERMISSION_ATTR, "read")
                    raise MCPPermissionDeniedError(
                        permission_name=f"{PERMISSION_PREFIX}{method_name}",
                        view_name=getattr(tool_func, CLASS_PERMISSION_ATTR, "unknown"),
                        user=user.username,
                        tool_name=tool_func.__name__,
                    )

                try:
                    if tool_name is not None:
                        enforce_call_dataset_scope(tool_name, _tool_sig, args, kwargs)
                        # Rewrites the request before the tool builds any
                        # query, so the dashboard's filters reach every
                        # internal path and cache key (or the call is refused).
                        args, kwargs = apply_call_dashboard_scope(
                            tool_name, _tool_sig, args, kwargs
                        )
                    logger.debug(
                        "MCP tool call: user=%s, tool=%s",
                        user.username,
                        tool_func.__name__,
                    )
                    result = tool_func(*args, **_inject_ctx(kwargs))
                    return result
                except Exception:
                    _cleanup_session_on_error()
                    raise

        inner_wrapper = sync_wrapper

    from superset.extensions.context import (
        get_current_extension_context,
        use_context,
    )

    # Set only while an extension's entry point loads: its tools and prompts are
    # wrapped then and run much later, when get_context() and storage need it.
    extension = get_current_extension_context()

    async def invoke(*args: Any, **kwargs: Any) -> Any:
        """Invoke either tool kind inside the worker-owned lifecycle."""
        with use_context(extension) if extension is not None else nullcontext():
            result = inner_wrapper(*args, **kwargs)
            return await result if is_async else result

    from superset.mcp_service.worker import ANALYTICS_READ_TOOLS, METADATA_ONLY_TOOLS

    metadata_only = tool_name in METADATA_ONLY_TOOLS
    # Match the full registered name so extension tools keep their own timeouts.
    analytics_read = tool_name in ANALYTICS_READ_TOOLS

    @functools.wraps(tool_func)
    async def worker_wrapper(*args: Any, **kwargs: Any) -> Any:
        from superset.mcp_service.worker import run_in_worker

        bound = _tool_sig.bind_partial(*args, **kwargs)
        request = bound.arguments.get("request")
        seconds = None if analytics_read else getattr(request, "timeout", None)
        if seconds is None:
            if has_app_context():
                config = current_app.config
            else:
                from superset.mcp_service.flask_singleton import get_flask_app

                config = get_flask_app().config
            if analytics_read:
                seconds = get_mcp_analytics_timeout(config)
            if seconds is None:
                seconds = config.get("SQLLAB_TIMEOUT", 30)
        # Bind ctx once on the transport loop, including positional callers.
        bound.arguments.update(_inject_ctx(dict(bound.arguments)))
        return await run_in_worker(
            invoke, (), dict(bound.arguments), seconds, metadata_only
        )

    wrapper = worker_wrapper

    # Merge original function's __globals__ into wrapper's __globals__
    # This allows get_type_hints() to resolve type annotations from the
    # original module (e.g., Context from fastmcp)
    # FastMCP 2.13.2+ uses get_type_hints() which needs access to these types
    merged_globals = {**wrapper.__globals__, **tool_func.__globals__}  # type: ignore[attr-defined]
    new_wrapper = types.FunctionType(
        wrapper.__code__,  # type: ignore[attr-defined]
        merged_globals,
        wrapper.__name__,
        wrapper.__defaults__,  # type: ignore[attr-defined]
        wrapper.__closure__,  # type: ignore[attr-defined]
    )
    # Copy __dict__ but exclude __wrapped__
    # NOTE: We intentionally do NOT preserve __wrapped__ here.
    # Setting __wrapped__ causes inspect.signature() to follow the chain
    # and find 'ctx' in the original function's signature, even after
    # FastMCP's create_function_without_params removes it from annotations.
    # This breaks Pydantic's TypeAdapter which expects signature params
    # to match type_hints.
    new_wrapper.__dict__.update(
        {k: v for k, v in wrapper.__dict__.items() if k != "__wrapped__"}
    )
    new_wrapper.__module__ = wrapper.__module__
    new_wrapper.__qualname__ = wrapper.__qualname__
    new_wrapper.__annotations__ = wrapper.__annotations__
    # Copy docstring from original function (not wrapper, which may have lost it)
    new_wrapper.__doc__ = tool_func.__doc__

    # Set __signature__ from the original function, removing ctx parameter
    # since FastMCP tools don't expose it to clients.
    new_params = []
    for _name, param in _tool_sig.parameters.items():
        # Skip ctx parameter - FastMCP tools don't expose it to clients
        if param.annotation is FMContext or (
            hasattr(param.annotation, "__name__")
            and param.annotation.__name__ == "Context"
        ):
            continue
        new_params.append(param)
    new_wrapper.__signature__ = _tool_sig.replace(  # type: ignore[attr-defined]
        parameters=new_params
    )

    # Also remove ctx from annotations to match signature
    if "ctx" in new_wrapper.__annotations__:
        del new_wrapper.__annotations__["ctx"]

    # Mark this wrapper as protected so a startup assertion can verify every
    # registered tool went through mcp_auth_hook (see issue #39395).
    new_wrapper._mcp_auth_protected = True  # type: ignore[attr-defined]

    return new_wrapper
