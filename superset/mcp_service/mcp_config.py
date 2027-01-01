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
"""Default MCP service configuration"""

import logging
import secrets
import sys
from collections.abc import Callable, Sequence
from typing import Any, Optional, TYPE_CHECKING

from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.utilities.auth import parse_scopes
from flask import Flask

from superset.constants import CHANGE_ME_GUEST_TOKEN_JWT_SECRET
from superset.mcp_service.composite_token_verifier import (
    CompositeTokenVerifier,
    get_verifier_client_id,
)
from superset.mcp_service.constants import (
    DEFAULT_MAX_LIST_ITEMS,
    DEFAULT_MAX_PNG_RESPONSE_BYTES,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_WARN_THRESHOLD_PCT,
)
from superset.mcp_service.guest_token_verifier import GuestTokenVerifier
from superset.mcp_service.jwt_verifier import DetailedJWTVerifier, MCPJWTVerifier
from superset.mcp_service.utils.tool_errors import MCPValidationError

if TYPE_CHECKING:
    from superset.mcp_service.dataset_scope import DatasetScopeResolver

logger = logging.getLogger(__name__)


class MCPAuthConfigError(MCPValidationError):
    """Raised when MCP auth is enabled but configured in an unusable state.

    Distinct from the generic build errors (e.g. malformed key material) that
    the auth bootstrap intentionally swallows: a configuration error of this
    kind must propagate so the MCP service fails to start rather than silently
    coming up without the protection the operator asked for.
    """


# MCP Service Configuration
# Note: MCP_DEV_USERNAME MUST be configured in superset_config.py
# There is no default value - the service will fail if not set
SUPERSET_WEBSERVER_ADDRESS = "http://localhost:9001"

# WebDriver Configuration for screenshots
WEBDRIVER_BASEURL = "http://localhost:9001/"
WEBDRIVER_BASEURL_USER_FRIENDLY = WEBDRIVER_BASEURL

# Bug-report support contact surfaced by the generate_bug_report tool. Each
# deployment should override this in superset_config.py to point users at the
# right channel (e.g. an internal support address, a vendor support team).
# When unset, the tool falls back to a neutral default that points at the
# user's Superset administrator and the Apache Superset issue tracker.
MCP_BUG_REPORT_CONTACT: str | None = None

# Instructions the MCP server sends to clients when they connect. When None, the
# built-in instructions are used. A custom text replaces them completely, so it
# must not mention tools removed with MCP_DISABLED_TOOLS.
MCP_INSTRUCTIONS: str | None = None

# Optional dataset routing mode, narrowing MCP tools to a set of registered
# dataset UUIDs (see SCOPED_TOOLS in dataset_scope.py). None preserves the
# complete MCP tool surface. This only narrows access and is not a substitute
# for permissions or RLS.
#
# Two forms:
#   dict[str, list[str]] -- static effective role name -> dataset UUID list,
#     validated at startup. A caller's allowed datasets are the union of
#     their effective roles' lists; an unlisted role (including Admin)
#     contributes nothing. {} permits no datasets. Suitable for single-
#     tenant installs where roles and dataset UUIDs are fixed at deploy time.
#   Callable[[user], Iterable[str | UUID] | UNSCOPED | None] -- resolves the
#     allowed dataset UUIDs for the current request's user instead of a static
#     mapping. Use
#     this when role names and dataset UUIDs are not static -- e.g. one MCP
#     deployment serving many per-workspace tenants, each with its own roles
#     and datasets. Called on every tool call that needs routing enforcement,
#     possibly more than once per call, so it must be cheap, side-effect free
#     and in-process (no slow network I/O per call).
#     Return `superset.mcp_service.dataset_scope.UNSCOPED` to exempt the
#     caller (e.g. a tenant that has not opted in) from routing constraints:
#     full tool surface, no dataset filter. Import it inside the callable,
#     since importing MCP modules while the config loads is circular.
#     Fails CLOSED (denies every dataset for that request) if the callable
#     raises (including during iteration), returns None or an empty iterable,
#     or returns a value that cannot be parsed as dataset UUIDs -- only the
#     explicit UNSCOPED sentinel lifts the constraints.
MCP_DATASET_ROLE_ALLOWLIST: "dict[str, list[str]] | DatasetScopeResolver | None" = None

# Rendered PNG chart previews (get_chart_preview with format="png") drive a
# headless Chromium per request. They are off unless explicitly enabled, which
# also makes this the kill switch: set it to False and restart the MCP process
# to stop all capture work. Only boolean True enables PNG, not strings.
MCP_PNG_PREVIEW_ENABLED: bool = False

# Positive, finite wall-clock budget for one capture, in seconds, cut to end
# before the tool call's own deadline. On expiry (or when the client cancels,
# or the tool call is abandoned) the capture's browser processes are killed,
# freeing the worker instead of waiting for Playwright's own timeouts.
# The tool deadline defaults to SQLLAB_TIMEOUT (30 seconds), leaving about 29
# seconds for capture; raise that deadline too to allow the full 60-second budget.
MCP_PNG_PREVIEW_TIMEOUT_SECONDS: float = 60

# Maximum simultaneous captures per MCP process; also the capture pool size,
# read once when the first capture runs. There is no queue: a request over the
# cap fails at once with a ServerBusy error. Each capture is a full Chromium, so
# size this to the host's memory, not to the number of callers. Each user may
# hold only one capture slot. Concurrency must be a positive integer.
MCP_PNG_PREVIEW_MAX_CONCURRENT: int = 2

# Per-user rate limit: at most this many admitted captures per window, counted
# per MCP process. A nonnegative integer; 0 disables the limit. The window
# must be positive and finite. Malformed limits return ConfigurationError.
MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER: int = 10
MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS: float = 60

# Server-side deadline for query_dataset and get_chart_data, in seconds.
# None keeps the SQLLAB_TIMEOUT used by other tools without a request timeout.
MCP_ANALYTICS_TIMEOUT_SECONDS: int | None = None

# Maximum admitted warehouse-capable tool calls per application/process. There
# is no waiting queue: a saturated pool returns a server-busy error. Timed-out
# calls retain their slots until query/cancellation I/O finishes. Cancellation
# has a separate equally bounded pool so a stuck query cannot starve its own
# cancellation.
#
# Both bounds come out of one metadata-pool budget (capacity is pool_size +
# max_overflow): 2 * MCP_TOOL_WORKERS (each call plus its cancellation) +
# MCP_METADATA_TOOL_WORKERS + 1 transport-side metadata thread (tools/list
# filtering, audit writes, error hooks) + 1 API-key lookup thread never exceeds
# it, so no checkout waits for another holder even with every slot admitted.
# None admits about a third of the remaining connections, up to 16 (4 with the
# default 5 + 10 pool); larger values are reduced with a startup warning.
MCP_TOOL_WORKERS: int | None = None

# Maximum admitted calls of metadata-only tools (list_*, get_*_info, ...; see
# METADATA_ONLY_TOOLS in superset/mcp_service/worker.py) per process, on top
# of MCP_TOOL_WORKERS. They never hold a metadata connection across warehouse
# I/O, so they keep answering while slow queries fill MCP_TOOL_WORKERS. One
# that reaches a warehouse must also take an MCP_TOOL_WORKERS slot. None admits
# what the budget above leaves, up to 16 (5 with the default 5 + 10 pool);
# larger values are reduced with a startup warning. 0 admits them under
# MCP_TOOL_WORKERS instead.
MCP_METADATA_TOOL_WORKERS: int | None = None

# MCP Debug mode - shows suppressed initialization output in stdio mode
MCP_DEBUG = False

# Streamable-HTTP session mode used by run_server() (superset/mcp_service/server.py)
# and the CLI entrypoint (superset/mcp_service/__main__.py).
#
# True (default): each HTTP request gets a fresh, ephemeral transport that is
# torn down as soon as that single request/response completes, while the
# tool call it started keeps running as a background task. If a client gives
# up on a still-running call (its own timeout, a reconnect, etc.), the next
# progress notification that tool sends hits the now-closed transport and
# raises anyio.ClosedResourceError/BrokenResourceError -- crashing that
# session and disconnecting other concurrent clients on the same worker.
#
# False: sessions are tracked by Mcp-Session-Id and the transport stays alive
# for the session's lifetime, so a client disconnecting mid-call no longer
# crashes the tool. This requires session-affinity routing on Mcp-Session-Id
# at the mesh/ingress layer for multi-pod deployments -- a client's follow-up
# requests must land on the pod that created its session.
MCP_STATELESS_HTTP = True

# MCP RBAC - when True, tools with class_permission_name are checked
# against the FAB security_manager before execution.
MCP_RBAC_ENABLED = True

# MCP Disabled Tools - a set of tool names to remove from the MCP server at
# startup. Disabled tools are silently omitted from tool discovery, so AI
# clients never see them. Use this when a Superset-provided tool conflicts with
# a custom tool added via an extension and you want to suppress the built-in
# version.
#
# Example:
#   MCP_DISABLED_TOOLS = {"execute_sql", "health_check"}
#
# Extension-prefixed tools can also be disabled using their full name:
#   MCP_DISABLED_TOOLS = {"extensions.myorg.myext.some_tool"}
MCP_DISABLED_TOOLS: set[str] = set()

# Whether agents may publish canvases: commit_canvas_draft,
# convert_dashboard_to_canvas and duplicate_canvas, whose canvases are
# published as they are created, and restore_canvas_version, which
# publishes an earlier definition. With False those tools are removed and
# agents hand drafts to people to publish from the canvas page.
MCP_CANVAS_AGENT_PUBLISH = True

# Structured MCP tool output is opt-in because some clients and transport
# bridges cannot handle outputSchema and structuredContent consistently. False
# preserves the legacy text-only wire contract by removing both fields at the
# outer compatibility middleware. Enable only after validating every MCP client
# and bridge used by the deployment.
MCP_STRUCTURED_OUTPUT_ENABLED = False

# Add one ``result_status`` envelope (status, stable error code, completeness,
# filter enforcement) to classified JSON tool results, flag failures with
# ``isError``, and advertise the contract and its client rules at initialize.
# Opt-in: it adds a key to tool results. See superset/mcp_service/result_contract.py.
MCP_RESULT_CONTRACT_ENABLED = False

# Pluggable error-capture hook, invoked for system-class MCP tool errors
# (unexpected exceptions — database down, bugs — not user errors like bad
# params or permission denials). Lets operators forward failures to an
# external error tracker (e.g. Sentry) without the OSS repo depending on any
# particular vendor SDK: FlaskIntegration does not see FastMCP tool
# execution, since it runs on the asyncio/Starlette stack, not a Flask
# request. See PRODUCTION.md "Error Tracking" for a Sentry wiring example.
#
# Signature: hook(error: Exception, context: dict[str, Any]) -> None
# ``context`` always contains the keys "tool_name", "mcp_call_id",
# "user_id", "error_type", "sanitized_message", and "duration_ms" — but
# values may be unavailable depending on the capture path: "user_id" and
# "duration_ms" are None on the last-resort path
# (ToolResultCompatibilityMiddleware), "mcp_call_id" is None outside a
# tool call, and "tool_name" falls back to "unknown" for non-tool
# messages. Only "sanitized_message" is scrubbed — the ``error`` argument
# is the RAW exception and may contain sensitive data (connection
# strings, tokens); sanitize it before exporting, or report
# "sanitized_message" instead.
#
# The hook runs SYNCHRONOUSLY on the asyncio event loop, so a blocking hook
# stalls all in-flight tool handling. Do not perform network I/O inline;
# hand the event to a background transport (the Sentry SDK's
# capture_exception already queues to a worker thread). Exceptions raised
# by the hook itself are caught and logged as a warning; they never affect
# the MCP response.
MCP_ERROR_HOOK: Callable[[Exception, dict[str, Any]], None] | None = None

# Ignore provider-mandated scopes in per-tool checks only. This does not
# change transport requirements or enable role checks.
#
# Example:
#   MCP_IGNORED_SCOPES = {"openid", "profile", "email", "offline_access"}
MCP_IGNORED_SCOPES: set[str] = set()

# =============================================================================
# MCP Chart Plugin Filtering
# =============================================================================
#
# Overview:
# ---------
# These two settings let operators enable/disable individual chart type plugins
# at runtime without a code deploy.
#
# Use cases:
#   - Emergency kill switch: add "handlebars" to MCP_DISABLED_CHART_PLUGINS and
#     restart to immediately hide it from all callers.
#   - Dynamic per-request control (A/B test, gradual rollout): set
#     MCP_CHART_PLUGIN_ENABLED_FUNC to an in-process predicate that can vary
#     by user, request header, or any other context available at call time.
#
# Priority:
#   MCP_CHART_PLUGIN_ENABLED_FUNC takes precedence over MCP_DISABLED_CHART_PLUGINS.
#   When the callable is set, the deny-list is ignored entirely.
#
# MCP_CHART_PLUGIN_ENABLED_FUNC contract:
#   - Called as enabled_func(chart_type: str) -> bool for every registry lookup.
#   - Must be cheap and in-process: consult already-loaded feature flags or
#     request-local context (e.g. Flask g). Do NOT perform network I/O per call.
#   - On exception, the registry fails CLOSED (plugin hidden) and logs a warning.
#   - Example (Harness / Split via pre-fetched flags in g):
#       from flask import g
#       def MCP_CHART_PLUGIN_ENABLED_FUNC(chart_type: str) -> bool:
#           flags = getattr(g, "feature_flags", {})
#           return flags.get(f"mcp_chart_{chart_type}", True)
# =============================================================================

# Chart types in this set are hidden from all registry lookups.
# Use frozenset to avoid accidental mutation.
MCP_DISABLED_CHART_PLUGINS: frozenset[str] = frozenset()

# Dynamic per-call predicate. When set, overrides MCP_DISABLED_CHART_PLUGINS.
# Signature: (chart_type: str) -> bool
MCP_CHART_PLUGIN_ENABLED_FUNC: Callable[[str], bool] | None = None

# MCP JWT Debug Errors - controls server-side JWT debug logging.
# When False (default), uses the default JWTVerifier with minimal logging.
# When True, uses DetailedJWTVerifier with tiered logging:
#   - WARNING level: generic failure categories only (e.g. "Issuer mismatch")
#   - DEBUG level: detailed claim values for troubleshooting
#   - Secrets (e.g. HS256 keys) are NEVER logged at any level
# HTTP responses ALWAYS return generic errors regardless of this setting,
# per RFC 6750 Section 3.1. This flag NEVER affects client-facing output.
MCP_JWT_DEBUG_ERRORS = False

# MCP API Key Authentication - controls whether FAB API keys are accepted by
# the MCP transport. When None (default), falls back to FAB_API_KEY_ENABLED.
# Set explicitly to True/False to control MCP transport behavior independently
# of the FAB REST API setting. When FAB_API_KEY_ENABLED=True and this is None,
# Superset logs a startup warning to make the implicit enablement visible.
MCP_API_KEY_ENABLED: bool | None = None

# URL surfaced to users when an API key is rejected, pointing them at the
# place to create or rotate a key. Defaults to the user info page, where API
# keys are managed; deployments that manage keys elsewhere can override this to
# point at their own key-management UI without forking the auth code.
MCP_API_KEY_CREATE_URL = "/user_info/"

# Accept Superset embedded guest tokens on the MCP transport (opt-in, default
# False). Requires the EMBEDDED_SUPERSET flag and the shared core
# GUEST_TOKEN_JWT_* config. See SECURITY.md "Embedded Guest Authentication".
MCP_EMBEDDED_GUEST_AUTH_ENABLED: bool = False

# The only tools an embedded guest may call (default-deny, regardless of RBAC).
# Guest data is further scoped to the token's dashboards by the chart/dashboard
# filters and redacted by the data-model privacy gate. Sync with
# _DEFAULT_GUEST_ALLOWED_TOOLS in auth.py.
MCP_GUEST_ALLOWED_TOOLS: set[str] = {
    "get_dashboard_info",
    "get_dashboard_layout",
    "get_dashboard_data",
    "list_dashboards",
    "list_charts",
    "get_chart_info",
    "get_chart_data",
    "get_chart_preview",
}

# Hook to restrict which MCP tools a principal may call, independent of RBAC.
# Given the current user, return an allow-list (only these tools are callable) or
# None if the principal is not restricted. Defaults to restricting embedded guests
# to MCP_GUEST_ALLOWED_TOOLS; set a callable to add other restricted principals.
MCP_RESTRICTED_TOOL_POLICY: Callable[[Any], frozenset[str] | None] | None = None


# Session configuration for local development
MCP_SESSION_CONFIG = {
    "SESSION_COOKIE_HTTPONLY": True,
    "SESSION_COOKIE_SECURE": False,
    "SESSION_COOKIE_SAMESITE": "Lax",
    "SESSION_COOKIE_NAME": "superset_session",
    "PERMANENT_SESSION_LIFETIME": 86400,
}

# CSRF Protection
MCP_CSRF_CONFIG = {
    "WTF_CSRF_ENABLED": True,
    "WTF_CSRF_TIME_LIMIT": None,
}

# =============================================================================
# MCP Storage and Caching Configuration
# =============================================================================
#
# Overview:
# ---------
# MCP caching uses FastMCP's ResponseCachingMiddleware to cache tool responses.
# By default, caching is DISABLED. When enabled, it can use either:
#   1. In-memory store (default) - no additional configuration needed
#   2. Redis store - requires MCP_STORE_CONFIG to be enabled
#
# Configuration Flow:
# -------------------
# - MCP_CACHE_CONFIG controls whether caching is enabled and its TTL settings.
#   Note "enabled" alone is not sufficient -- see
#   "dangerously_share_cache_across_principals" below.
# - MCP_STORE_CONFIG controls the Redis store (optional)
#
# Scenarios:
# ----------
# 1. Caching disabled (default):
#    MCP_CACHE_CONFIG["enabled"] = False
#    → No caching, MCP_STORE_CONFIG is ignored
#
# 2. Caching with in-memory store:
#    MCP_CACHE_CONFIG["enabled"] = True
#    MCP_CACHE_CONFIG["dangerously_share_cache_across_principals"] = True
#    MCP_STORE_CONFIG["enabled"] = False (or not configured)
#    → Caching uses FastMCP's default in-memory store, no Prefix wrapper used
#
# 3. Caching with Redis store:
#    MCP_CACHE_CONFIG["enabled"] = True
#    MCP_CACHE_CONFIG["dangerously_share_cache_across_principals"] = True
#    MCP_STORE_CONFIG["enabled"] = True
#    MCP_STORE_CONFIG["CACHE_REDIS_URL"] = "redis://..."
#    → Caching uses Redis with PrefixKeysWrapper
#
# Redis Store Details:
# --------------------
# When MCP_STORE_CONFIG is enabled, it creates a RedisStore wrapped with
# PrefixKeysWrapper (configurable via WRAPPER_TYPE). The wrapper prepends a
# prefix to all keys, allowing multiple features to share the same Redis
# instance with isolated key namespaces. The prefix comes from the consumer
# (e.g., MCP_CACHE_CONFIG["CACHE_KEY_PREFIX"] for caching).
#
# Advanced Usage:
# ---------------
# The store factory (get_mcp_store) can be used independently for custom
# purposes like auth token storage or event logging. Import and call:
#
#   from superset.mcp_service.storage import get_mcp_store
#   my_store = get_mcp_store(prefix="my_feature_v1_")
#
# Currently, the store is only used by the caching layer when enabled.
# =============================================================================

# MCP Store Configuration - shared Redis infrastructure for all MCP storage needs
# (caching, auth, events, session state, etc.).
#
# When CACHE_REDIS_URL is set:
# - Response caching uses Redis (if MCP_CACHE_CONFIG enabled)
# - EventStore uses Redis for multi-pod session management
#
# For multi-pod/Kubernetes deployments, setting CACHE_REDIS_URL automatically
# enables Redis-backed EventStore to share session state across pods.
MCP_STORE_CONFIG: dict[str, Any] = {
    "enabled": False,  # Disabled by default - caching uses in-memory store
    "CACHE_REDIS_URL": None,  # Redis URL, e.g., "redis://localhost:6379/0"
    # TLS settings, applied to rediss:// URLs only. The server certificate and
    # hostname are verified by default. Point CACHE_REDIS_SSL_CA_CERTS at a CA
    # bundle (PEM) when Redis uses a certificate from a private CA.
    # CACHE_REDIS_SSL_CERT_REQS accepts ssl.CERT_* constants (integers) or
    # "required" (default), "optional" or "none". "none" / ssl.CERT_NONE
    # disables certificate verification and is an explicit opt-out.
    "CACHE_REDIS_SSL_CERT_REQS": "required",
    "CACHE_REDIS_SSL_CA_CERTS": None,
    # Set False to verify the certificate chain but not the hostname, e.g.
    # when connecting by IP address or through a name the certificate does
    # not cover. Ignored when CACHE_REDIS_SSL_CERT_REQS is "none".
    "CACHE_REDIS_SSL_CHECK_HOSTNAME": True,
    # Seconds per attempt before a Redis read/write or connection attempt is
    # abandoned. redis-py retries timeouts, so with redis-py 8 defaults a
    # stalled Redis fails an operation after roughly a minute.
    "CACHE_REDIS_SOCKET_TIMEOUT": 5.0,
    "CACHE_REDIS_SOCKET_CONNECT_TIMEOUT": 5.0,
    # Wrapper class that prefixes all keys. Each consumer provides their own prefix.
    "WRAPPER_TYPE": "key_value.aio.wrappers.prefix_keys.PrefixKeysWrapper",
    # EventStore settings (for multi-pod session management)
    "event_store_max_events": 100,  # Keep last 100 events per session
    "event_store_ttl": 3600,  # Events expire after 1 hour
}

# MCP Response Caching Configuration - controls caching behavior and TTLs
# When enabled without MCP_STORE_CONFIG, uses in-memory store.
# When enabled with MCP_STORE_CONFIG, uses Redis store.
MCP_CACHE_CONFIG: dict[str, Any] = {
    "enabled": False,  # Disabled by default
    # Cache keys are method/tool + arguments only and cache hits are served
    # ahead of per-request auth/RBAC, so a shared cache can return one
    # caller's response to another. Response caching refuses to start
    # unless this is explicitly set -- only appropriate when every request
    # is guaranteed to come from the same principal (e.g. a single-user
    # development deployment).
    "dangerously_share_cache_across_principals": False,
    # Base prefix for the shared store. Superset appends an internal response-
    # contract namespace so incompatible cached values are not reused.
    "CACHE_KEY_PREFIX": None,  # Only needed when using the store
    "list_tools_ttl": 60 * 5,  # 5 minutes
    "list_resources_ttl": 60 * 5,  # 5 minutes
    "list_prompts_ttl": 60 * 5,  # 5 minutes
    "read_resource_ttl": 60 * 60,  # 1 hour
    "get_prompt_ttl": 60 * 60,  # 1 hour
    "call_tool_ttl": 60 * 60,  # 1 hour
    # Responses larger than this many bytes are not cached.
    "max_item_size": 1024 * 1024,  # 1MB
    # Optional keys, unset by default:
    # - "<operation>_enabled" (list_tools, list_resources, list_prompts,
    #   read_resource, get_prompt, call_tool): False skips caching for that
    #   operation.
    # - "included_tools": cache only these tools. An empty list turns
    #   tool-call caching off. "excluded_tools" still takes precedence.
    # Every tool whose ToolAnnotations set readOnlyHint=False, i.e. every tool
    # with a side effect. A cache hit is served ahead of per-request
    # auth/RBAC, so caching a mutating tool can replay a stale create/update/
    # delete result -- including to a caller who repeats an identical call
    # expecting it to run again. This list is enforced complete by
    # test_mcp_caching.py::test_excluded_tools_covers_every_mutating_tool,
    # which fails with the specific missing tool name(s) if a new
    # non-read-only tool is added without also being added here.
    "excluded_tools": [
        "add_chart_to_existing_dashboard",
        "apply_canvas_draft_ops",
        "commit_canvas_draft",
        "convert_dashboard_to_canvas",
        "create_canvas",
        "create_canvas_draft",
        "delete_canvas_draft",
        "duplicate_canvas",
        # Changes with every draft write; a cached read would be stale.
        "get_canvas_draft",
        "restore_canvas_version",
        "update_canvas",
        "apply_dashboard_filters",
        "create_dataset",
        "create_dataset_column",
        "create_dataset_metric",
        "create_theme",
        "create_virtual_dataset",
        "delete_chart",
        "delete_dashboard",
        "delete_dataset",
        "delete_dataset_column",
        "delete_dataset_metric",
        "duplicate_dashboard",
        "execute_sql",
        "generate_chart",
        "duplicate_chart",
        "generate_dashboard",
        "generate_explore_link",
        "manage_dashboard_certification",
        "manage_dashboard_markdown",
        "move_dashboard_component",
        "manage_dashboard_owners",
        "manage_dashboard_roles",
        "manage_native_filters",
        "remove_chart_from_dashboard",
        "restore_chart",
        "restore_chart_version",
        "restore_dashboard",
        "restore_dashboard_version",
        "restore_dataset",
        # Version history is edit-gated per object and changes on every save,
        # so a principal-blind cache must never serve it.
        "list_canvas_versions",
        "list_chart_versions",
        "list_dashboard_versions",
        "save_sql_query",
        "update_chart",
        "update_chart_preview",
        "update_dashboard",
        "update_dataset",
        "update_dataset_column",
        "update_dataset_metric",
    ],
}

# =============================================================================
# MCP Response Size Guard Configuration
# =============================================================================
#
# Overview:
# ---------
# The Response Size Guard prevents oversized responses from overwhelming LLM
# clients (e.g., Claude Desktop). When a tool response exceeds the byte limit,
# it returns a helpful error with suggestions for reducing the response size.
#
# How it works:
# -------------
# 1. After a tool executes, the middleware measures the response's serialized
#    UTF-8 byte size
# 2. If the response exceeds the configured limit, it blocks the response
# 3. Instead, it returns an error message with smart suggestions:
#    - Reduce page_size/limit
#    - Use select_columns to exclude large fields
#    - Add filters to narrow results
#    - Tool-specific recommendations
#
# Configuration:
# --------------
# - enabled: Toggle the guard on/off (default: True)
# - max_bytes: Maximum serialized response size in bytes (default: 50,000)
# - png_max_bytes: Maximum serialized PNG preview response size (default: 1,000,000)
# - excluded_tools: Tools to skip checking (e.g., streaming tools)
# - warn_threshold_pct: Log warnings above this % of limit (default: 80%)
# - max_list_items: Cap applied to list fields (e.g. ``charts``,
#   ``native_filters``) during Phase 2 of dynamic truncation for the "info"
#   tools (get_chart_info, get_dataset_info, get_dashboard_info,
#   get_instance_info) when a response exceeds max_bytes (default: 100).
#   Operators with tenants that have unusually large dashboards (hundreds of
#   charts/filters) can raise this value to return more complete responses.
#
# Size Measurement:
# ------------------
# Uses the exact serialized UTF-8 byte length of the response. This is not an
# LLM token estimate: an MCP server cannot know which client (Claude, GPT,
# Gemini, a local model) or tokenizer is consuming a given response, so byte
# size is used as a deterministic, tokenizer-agnostic proxy for response size.
# =============================================================================
MCP_RESPONSE_SIZE_CONFIG: dict[str, Any] = {
    "enabled": True,  # Enabled by default to protect LLM clients
    "max_bytes": DEFAULT_MAX_RESPONSE_BYTES,
    "png_max_bytes": DEFAULT_MAX_PNG_RESPONSE_BYTES,
    "warn_threshold_pct": DEFAULT_WARN_THRESHOLD_PCT,
    "max_list_items": DEFAULT_MAX_LIST_ITEMS,
    "excluded_tools": [  # Tools to skip size checking
        "health_check",  # Always small
        "generate_explore_link",  # Returns URLs
        "open_sql_lab_with_context",  # Returns URLs
        "search_tools",  # Returns tool schemas for discovery (intentionally large)
    ],
}


# =============================================================================
# MCP Tool Search Transform Configuration
# =============================================================================
#
# Overview:
# ---------
# When enabled, replaces the full tool catalog with a search interface.
# LLMs see only 2 synthetic tools (search_tools + call_tool) plus any
# pinned tools, and discover other tools on-demand via natural language search.
# This reduces initial context by ~70% (from ~40k tokens to ~5-8k tokens).
#
# Strategies:
# -----------
# - "bm25": Natural language search using BM25 ranking (recommended)
# - "regex": Pattern-based search using regular expressions
#
# Schema Serialization:
# ---------------------
# Input schemas preserve $defs, $ref, nullable unions, and validation constraints;
# titles and output schemas are omitted. Clients should resolve references within
# each tool's inputSchema. Inlining references duplicates shared chart models.
# The legacy compact_schemas setting only selects the default description limit
# (300 when True, 0 when False) if max_description_length is omitted.
# Field descriptions on a tool's request parameter carry untruncated calling
# instructions in inputSchema or parameters_hint. These instructions do not
# consume the description prose budget.
#
# Rollback:
# ---------
# - Set enabled=False to disable tool search entirely (full catalog exposed).
# - Set max_description_length=0 to disable description truncation only.
#
# Summary Mode (include_schemas):
# --------------------------------
# When include_schemas=False, search results omit inputSchema entirely and
# include a lightweight "parameters_hint" field listing top-level parameter
# names and any request-wrapper instructions. This reduces per-search
# token cost by ~80% vs compact mode while still conveying what parameters
# a tool accepts. Full schemas remain available when invoking the tool via
# call_tool.
# - include_schemas defaults to True: search results carry full inputSchema
#   so LLMs can see structured/discriminated-union configs (e.g. chart
#   generation) without a second round trip. Set include_schemas=False to
#   switch to summary mode if search_tools response size becomes a problem
#   again; compact_schemas is ignored when include_schemas=False.
#   max_description_length still applies in summary mode.
# =============================================================================
MCP_TOOL_SEARCH_CONFIG: dict[str, Any] = {
    "enabled": True,  # Enabled by default — reduces initial context by ~70%
    "strategy": "bm25",  # "bm25" (natural language) or "regex" (pattern matching)
    "max_results": 5,  # Max tools returned per search
    "always_visible": [  # Tools always shown in list_tools (pinned)
        "health_check",
        "get_instance_info",
    ],
    "search_tool_name": "search_tools",  # Name of the search tool
    "call_tool_name": "call_tool",  # Name of the call proxy tool
    "compact_schemas": True,  # Legacy default description limit for full schemas
    "max_description_length": 300,  # Truncate tool descriptions (0 = no truncation)
    "include_schemas": True,  # full inputSchema in search results
}


# =============================================================================
# MCP Native Tool List Configuration
# =============================================================================
#
# Applies only when tool search is disabled (MCP_TOOL_SEARCH_CONFIG["enabled"]
# = False), where tools/list advertises every tool the caller may use.
#
# compact=True bounds each listed description to max_description_length with
# whole paragraphs first, then whole sentences. After a whole paragraph fits,
# a following heading, IMPORTANT block or list is not partly advertised.
# Request-parameter instructions stay untruncated in the input schema and are
# not deducted from the native prose budget. Names and schemas ($defs, nullable
# unions, constraints), and annotations are served unchanged, and tools/call
# validates against the same server-side models, so only the listed prose
# changes. Detailed chart guidance remains available from get_chart_type_schema.
#
# Disabled by default: the native listing serves full descriptions.
# =============================================================================
MCP_NATIVE_TOOL_LIST_CONFIG: dict[str, Any] = {
    "compact": False,  # Bound tools/list descriptions (native mode only)
    "max_description_length": 300,  # Prose budget per tool when compact
}


def get_mcp_api_key_enabled(app: Flask, *, startup_warning: bool = False) -> bool:
    """Return whether API key auth is enabled for the MCP transport.

    Prefers ``MCP_API_KEY_ENABLED`` when explicitly set; falls back to
    ``FAB_API_KEY_ENABLED``. When ``startup_warning=True`` and the value
    is inherited from ``FAB_API_KEY_ENABLED``, logs a warning so operators
    know a FAB config change now also affects the MCP transport.
    """
    if (mcp_setting := app.config.get("MCP_API_KEY_ENABLED", None)) is not None:
        return bool(mcp_setting)
    fab_enabled = bool(app.config.get("FAB_API_KEY_ENABLED", False))
    if startup_warning and fab_enabled:
        logger.warning(
            "MCP API key auth is enabled via FAB_API_KEY_ENABLED=True. "
            "Set MCP_API_KEY_ENABLED=True to silence this warning or "
            "MCP_API_KEY_ENABLED=False to disable API keys on the MCP "
            "transport without affecting the FAB REST API."
        )
    return fab_enabled


def create_default_mcp_auth_factory(app: Flask) -> Optional[Any]:
    """Default MCP auth factory using app.config values.

    Returns an auth provider when ``MCP_AUTH_ENABLED=True`` (JWT verifier,
    optionally wrapped with ``CompositeTokenVerifier`` for API keys) or
    when only ``MCP_API_KEY_ENABLED=True`` (or ``FAB_API_KEY_ENABLED=True``
    as a fallback) — API-key-only verifier that rejects all non-API-key
    Bearer tokens at the transport.

    ``MCP_API_KEY_ENABLED=None`` (default) defers to ``FAB_API_KEY_ENABLED``
    and logs a startup warning when that setting is True, so operators are
    aware that a FAB config change now also affects the MCP transport.
    """
    auth_enabled = app.config.get("MCP_AUTH_ENABLED", False)
    api_key_enabled = get_mcp_api_key_enabled(app, startup_warning=True)
    guest_enabled = _is_mcp_guest_auth_enabled(app)

    if not (auth_enabled or api_key_enabled or guest_enabled):
        return None

    # MCP_DEV_USERNAME makes user resolution fall back to a fixed user for
    # requests that carry no resolvable identity, which defeats the point of
    # having transport auth enabled. Refuse the combination outright.
    if auth_enabled and app.config.get("MCP_DEV_USERNAME"):
        raise MCPAuthConfigError(
            "MCP_DEV_USERNAME must not be set when MCP_AUTH_ENABLED is True: "
            "it would execute callers without a resolvable identity as that "
            "user. Unset MCP_DEV_USERNAME (a development-only convenience)."
        )

    # When JWT auth is enabled, an audience must be configured so issued tokens
    # are bound to this service. Without it the verifier accepts any otherwise
    # valid same-issuer token, regardless of which service it was minted for.
    # Treat a missing audience as a fatal configuration error so the service
    # fails to start instead of coming up in a permissive state — the
    # surrounding bootstrap would otherwise turn a None/raised provider into an
    # unauthenticated server.
    if auth_enabled and not app.config.get("MCP_JWT_AUDIENCE"):
        raise MCPAuthConfigError(
            "MCP_JWT_AUDIENCE must be set when MCP_AUTH_ENABLED is True so that "
            "tokens are bound to this service. Set MCP_JWT_AUDIENCE to the "
            "audience value your identity provider issues for the MCP service."
        )

    jwt_verifier: Any | None = None

    if auth_enabled:
        validate_multi_issuer_user_resolver(app)

        jwks_uri = app.config.get("MCP_JWKS_URI")
        public_key = app.config.get("MCP_JWT_PUBLIC_KEY")
        secret = app.config.get("MCP_JWT_SECRET")

        if not (jwks_uri or public_key or secret):
            # Fail closed regardless of API-key/guest fallbacks: JWT auth was
            # explicitly enabled, so silently starting without it would leave
            # the operator's chosen JWT mode disabled without warning them
            # via anything louder than a log line.
            raise MCPAuthConfigError(
                "MCP_AUTH_ENABLED is True but no JWT verification key is "
                "configured; refusing to start an unauthenticated MCP "
                "server. Set MCP_JWKS_URI, MCP_JWT_PUBLIC_KEY, or "
                "MCP_JWT_SECRET (with MCP_JWT_ALGORITHM='HS256')."
            )

        try:
            jwt_verifier = _build_jwt_verifier(
                app=app,
                jwks_uri=jwks_uri,
                public_key=public_key,
                secret=secret,
            )
        except MCPAuthConfigError:
            raise
        except Exception:
            # Do not log or chain the exception — it may contain secrets
            # (e.g., key material)
            logger.error("Failed to create MCP JWT verifier")
            # Fail closed regardless of API-key/guest fallbacks: JWT auth
            # was explicitly enabled, so silently starting without it is
            # a permissive state the operator did not choose.
            raise MCPAuthConfigError(
                "Failed to construct the MCP JWT verifier from the "
                "configured key material; refusing to start with JWT "
                "auth silently disabled. Verify MCP_JWT_ALGORITHM "
                "matches the configured key (HS256 for MCP_JWT_SECRET; "
                "RS256 needs MCP_JWKS_URI or MCP_JWT_PUBLIC_KEY)."
            ) from None

    # A composite verifier is needed whenever API-key OR guest auth is on, so
    # those token types are recognized before (or instead of) the JWT verifier.
    if api_key_enabled or guest_enabled:
        return _build_composite_verifier(
            app,
            jwt_verifier,
            api_key_enabled=api_key_enabled,
            guest_enabled=guest_enabled,
        )

    return jwt_verifier


def _is_mcp_guest_auth_enabled(app: Flask) -> bool:
    """Return True when embedded guest auth should be active for the MCP transport.

    Requires the opt-in ``MCP_EMBEDDED_GUEST_AUTH_ENABLED`` config AND the
    ``EMBEDDED_SUPERSET`` feature flag — guest tokens only exist, and
    ``is_guest_user`` only returns True, when embedding is enabled.
    """
    if not app.config.get("MCP_EMBEDDED_GUEST_AUTH_ENABLED", False):
        return False
    with app.app_context():
        # Deferred: is_feature_enabled isn't bound until app init completes.
        from superset import is_feature_enabled

        if not is_feature_enabled("EMBEDDED_SUPERSET"):
            logger.warning(
                "MCP_EMBEDDED_GUEST_AUTH_ENABLED is True but the EMBEDDED_SUPERSET "
                "feature flag is disabled; embedded guest auth for MCP will not be "
                "enabled. Enable EMBEDDED_SUPERSET to accept guest tokens over MCP."
            )
            return False
    return True


def validate_multi_issuer_user_resolver(app: Flask) -> None:
    """Reject a multi-issuer JWT trust config that has no issuer-aware resolver.

    ``default_user_resolver`` maps token claims to Superset users by
    username/email without binding the token's ``iss`` claim. When more than
    one issuer is trusted (``MCP_JWT_ISSUER`` configured as a list/tuple/set),
    that lookup is not issuer-scoped: distinct issuers minting the same
    username or email claim would resolve to the identical Superset user.
    Single-issuer deployments are unaffected — the issuer is already pinned
    by the verifier, so the username space is unambiguous.

    Operators trusting more than one issuer must supply an ``MCP_USER_RESOLVER``
    that derives its identity from the token's ``iss`` claim (e.g. a compound
    iss+sub identity), not merely one that returns a username or email, before
    the service will consider that configuration usable. This function can only
    confirm that a resolver is configured -- it cannot verify an arbitrary
    operator-supplied callable actually binds the issuer; enforcing that is the
    operator's responsibility.
    """
    configured_issuer = app.config.get("MCP_JWT_ISSUER")
    if (
        isinstance(configured_issuer, (list, tuple, set))
        # str()-normalize before deduplicating: a plain set() would raise
        # TypeError on unhashable entries (e.g. an accidental nested list),
        # and that TypeError is not MCPAuthConfigError, so the caller's
        # except MCPAuthConfigError / except Exception split would swallow
        # it and fail OPEN (start unauthenticated) instead of fail closed.
        and len({str(issuer) for issuer in configured_issuer}) > 1
        and not app.config.get("MCP_USER_RESOLVER")
    ):
        # MCPAuthConfigError specifically: callers re-raise this type to
        # refuse startup / fail closed rather than silently proceeding with
        # an identity lookup that is not scoped to the trusted issuer.
        raise MCPAuthConfigError(
            "MCP_JWT_ISSUER trusts multiple issuers but no MCP_USER_RESOLVER "
            "is configured. The default user resolver maps token claims to "
            "Superset users by username/email without binding the issuer, so "
            "distinct trusted issuers minting the same username/email would "
            "resolve to the same Superset user. This check only confirms a "
            "resolver is configured, not that it binds the issuer -- the "
            "configured MCP_USER_RESOLVER MUST derive its identity from the "
            "token's iss claim (e.g. a compound iss+sub identity), not just "
            "username/email, or the same collision risk persists under a "
            "custom resolver that happens to be username/email-only too."
        )


def _validate_guest_config(app: Flask) -> None:
    """Hard-fail on the default GUEST_TOKEN_JWT_SECRET; warn on an unset audience."""
    if app.config.get("GUEST_TOKEN_JWT_SECRET") == CHANGE_ME_GUEST_TOKEN_JWT_SECRET:
        # MCPAuthConfigError specifically: the bootstrap re-raises this type to
        # refuse startup but swallows others. See _create_auth_provider.
        raise MCPAuthConfigError(
            "MCP_EMBEDDED_GUEST_AUTH_ENABLED is set but GUEST_TOKEN_JWT_SECRET is "
            "the insecure default; refusing to wire guest auth. Set a strong "
            "GUEST_TOKEN_JWT_SECRET shared with the guest-token minting service."
        )
    if not app.config.get("GUEST_TOKEN_JWT_AUDIENCE"):
        # Don't interpolate the fallback host: CodeQL flags logging config-derived
        # values as clear-text secrets, and the warning alone suffices.
        logger.warning(
            "MCP embedded guest auth enabled but GUEST_TOKEN_JWT_AUDIENCE is unset; "
            "audience validation falls back to the request URL host. Set "
            "GUEST_TOKEN_JWT_AUDIENCE consistently across the web and MCP services."
        )


def _get_required_scopes(app: Flask) -> list[str]:
    """Return ``MCP_REQUIRED_SCOPES`` as a list, parsed as the JWT verifier does.

    ``parse_scopes`` is what FastMCP's ``JWTVerifier`` applies to the same
    setting, so a string value (comma- or space-separated, or a JSON array)
    means the same scopes with and without JWT auth. A value that is not a
    string or a collection of scopes refuses startup rather than leaving the
    transport without the scopes the operator asked for.
    """
    parsed = parse_scopes(app.config.get("MCP_REQUIRED_SCOPES"))
    if parsed is None:
        return []
    if isinstance(parsed, (set, frozenset)):
        parsed = sorted(parsed, key=str)
    if not isinstance(parsed, (list, tuple)):
        # MCPAuthConfigError specifically: the bootstrap re-raises this type
        # to refuse startup but swallows others. See _create_auth_provider.
        raise MCPAuthConfigError(
            "MCP_REQUIRED_SCOPES must be a list of scope strings (or a comma- "
            f"or space-separated string), not {type(parsed).__name__}."
        )
    return [scope for item in parsed if (scope := str(item).strip())]


def _warn_required_scopes(
    required_scopes: list[str],
    *,
    api_key_enabled: bool,
    guest_enabled: bool,
) -> None:
    """Log how ``MCP_REQUIRED_SCOPES`` applies to API keys and guest tokens.

    ``required_scopes`` is what ``CompositeTokenVerifier`` enforces: the JWT
    verifier's required scopes, or the configured ones when there is no JWT
    verifier. FastMCP's transport refuses (HTTP 403) every accepted token that
    lacks one of them, whichever verifier admitted it. An API key is checked
    against the scopes stored on it, so a key without the required scopes
    (including a key with no scopes) is refused. A guest token carries no
    scopes, so every guest token is refused.
    """
    if not required_scopes:
        return
    if api_key_enabled:
        logger.warning(
            "MCP_REQUIRED_SCOPES=%r is enforced on API keys: an API key whose "
            "stored scopes don't include all of them, including a key with no "
            "scopes, is refused with HTTP 403.",
            required_scopes,
        )
    if guest_enabled:
        logger.warning(
            "MCP_REQUIRED_SCOPES=%r is set and embedded guest tokens carry no "
            "scopes, so every guest token is refused with HTTP 403. Leave "
            "MCP_REQUIRED_SCOPES empty to accept embedded guest tokens.",
            required_scopes,
        )


def _build_composite_verifier(
    app: Flask,
    jwt_verifier: Any,
    *,
    api_key_enabled: bool = True,
    guest_enabled: bool = False,
) -> CompositeTokenVerifier:
    """Build a CompositeTokenVerifier wiring API-key and/or guest verification.

    ``api_key_prefixes`` is left empty when API-key auth is disabled (e.g. a
    guest-only deployment) so API-key tokens are not silently accepted.

    With a JWT verifier the composite enforces that verifier's required
    scopes. Without one (``MCP_AUTH_ENABLED`` off) it takes
    ``MCP_REQUIRED_SCOPES`` from config, so the setting applies to API keys
    and guest tokens in both modes.
    """
    required_scopes = (
        _get_required_scopes(app)
        if jwt_verifier is None
        else list(getattr(jwt_verifier, "required_scopes", None) or [])
    )
    _warn_required_scopes(
        required_scopes,
        api_key_enabled=api_key_enabled,
        guest_enabled=guest_enabled,
    )

    api_key_prefixes: list[str] = []
    if api_key_enabled:
        raw_prefixes: str | Sequence[str] = app.config.get(
            "FAB_API_KEY_PREFIXES", ["sst_"]
        )
        # Normalize: a plain string (e.g. "sst_") would iterate as characters;
        # wrap it in a list so CompositeTokenVerifier receives a proper sequence.
        # Guard against non-iterable config values (e.g. None, integers) that
        # would raise TypeError and cause _create_auth_provider to fail open.
        if isinstance(raw_prefixes, str):
            api_key_prefixes = [raw_prefixes]
        else:
            try:
                api_key_prefixes = list(raw_prefixes)
            except TypeError:
                logger.warning(
                    "FAB_API_KEY_PREFIXES must be a string or list; using default"
                )
                api_key_prefixes = ["sst_"]
        logger.info("API key auth enabled for MCP")

    guest_verifier: GuestTokenVerifier | None = None
    if guest_enabled:
        _validate_guest_config(app)
        guest_verifier = GuestTokenVerifier(app=app)
        logger.info("Embedded guest token auth enabled for MCP")

    return CompositeTokenVerifier(
        jwt_verifier=jwt_verifier,
        api_key_prefixes=api_key_prefixes,
        app=app,
        guest_verifier=guest_verifier,
        required_scopes=required_scopes,
    )


def _build_jwt_verifier(
    app: Flask,
    jwks_uri: Optional[str],
    public_key: Optional[str],
    secret: Optional[str],
) -> JWTVerifier:
    """Construct the JWT verifier from configured keys/secret."""
    debug_errors = app.config.get("MCP_JWT_DEBUG_ERRORS", False)

    common_kwargs: dict[str, Any] = {
        "issuer": app.config.get("MCP_JWT_ISSUER"),
        "audience": app.config.get("MCP_JWT_AUDIENCE"),
        "required_scopes": app.config.get("MCP_REQUIRED_SCOPES", []),
    }

    algorithm = app.config.get("MCP_JWT_ALGORITHM", "RS256")

    if algorithm in ("HS256", "HS384", "HS512"):
        # HMAC algorithms are symmetric: verification MUST be keyed on an
        # explicit shared secret, never on public-key material (PEM or
        # JWKS), which isn't confidential. Refuse the contradictory
        # configuration outright instead of honoring it.
        if not secret:
            raise MCPAuthConfigError(
                f"MCP_JWT_ALGORITHM is '{algorithm}' but MCP_JWT_SECRET is "
                "not set. Refusing to build an HMAC verifier keyed on "
                "public-key material. Set MCP_JWT_SECRET, or switch to an "
                "asymmetric algorithm (e.g. RS256) with MCP_JWT_PUBLIC_KEY "
                "or MCP_JWKS_URI."
            )
        if public_key or jwks_uri:
            raise MCPAuthConfigError(
                "MCP_JWT_PUBLIC_KEY/MCP_JWKS_URI are configured alongside "
                f"MCP_JWT_ALGORITHM='{algorithm}'. This usually indicates "
                "leftover asymmetric-key configuration; remove the public "
                "key/JWKS settings, or switch back to an asymmetric "
                "algorithm."
            )
        # For HMAC (symmetric), use the secret as the public_key parameter
        common_kwargs["public_key"] = secret
        common_kwargs["algorithm"] = algorithm
    else:
        # For RS256 (asymmetric), use public key or JWKS
        if not (jwks_uri or public_key):
            # Only a secret is configured but the algorithm is asymmetric: a
            # keyless verifier cannot validate anything. Name the fix rather
            # than letting the verifier constructor raise opaquely (it would
            # still fail closed via the caller's fail-closed exception
            # handling, but with a less actionable message).
            raise MCPAuthConfigError(
                "MCP_JWT_SECRET is set but MCP_JWT_ALGORITHM is not 'HS256' "
                "and no MCP_JWKS_URI/MCP_JWT_PUBLIC_KEY is configured. Set "
                "MCP_JWT_ALGORITHM='HS256' to use the secret, or configure "
                "an asymmetric key."
            )
        common_kwargs["jwks_uri"] = jwks_uri
        common_kwargs["public_key"] = public_key
        common_kwargs["algorithm"] = algorithm

    if debug_errors:
        # DetailedJWTVerifier: detailed server-side logging of JWT
        # validation failures. HTTP responses are always generic per
        # RFC 6750 Section 3.1.
        return DetailedJWTVerifier(**common_kwargs)

    # MCPJWTVerifier: minimal logging + browser-friendly error page.
    return MCPJWTVerifier(**common_kwargs)


def default_user_resolver(app: Any, access_token: Any) -> str | None:
    """Extract username from JWT token claims.

    Checks the ``claims`` dict first (FastMCP's AccessToken format),
    then falls back to legacy attribute access for backward compatibility.
    """
    # FastMCP AccessToken stores JWT claims in a dict
    claims = getattr(access_token, "claims", None)
    if isinstance(claims, dict) and claims:
        # Prefer human-readable username claims over opaque `sub`
        # (OIDC `sub` is often a stable opaque ID, not a Superset username)
        username = (
            claims.get("preferred_username")
            or claims.get("username")
            or claims.get("email")
            or claims.get("sub")
        )
        if username:
            return username

    # Legacy attribute access for backward compatibility
    if hasattr(access_token, "subject") and access_token.subject:
        return access_token.subject
    # The verifier's own client_id, not FastMCP MultiAuth's qualified form.
    if client_id := get_verifier_client_id(access_token):
        return client_id
    if hasattr(access_token, "payload") and isinstance(access_token.payload, dict):
        return (
            access_token.payload.get("sub")
            or access_token.payload.get("email")
            or access_token.payload.get("username")
        )
    return None


def generate_secret_key() -> str:
    """Generate a secure random secret key."""
    return secrets.token_urlsafe(42)


def get_mcp_analytics_timeout(config: dict[str, Any]) -> int | None:
    """Validate the optional override for standalone and embedded MCP servers."""
    value = config.get("MCP_ANALYTICS_TIMEOUT_SECONDS", MCP_ANALYTICS_TIMEOUT_SECONDS)
    if value is None:
        return None
    # WorkerCall adds seconds to a floating-point monotonic clock.
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 < value <= sys.float_info.max
    ):
        raise ValueError(
            "MCP_ANALYTICS_TIMEOUT_SECONDS must be None or a positive integer "
            "in floating-point range"
        )
    return value


def get_mcp_config(app_config: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Get complete MCP configuration dictionary.

    Reads from app_config first, then falls back to defaults if values are not provided.

    Args:
        app_config: Optional Flask app configuration dict to read values from
    """
    app_config = app_config or {}

    # Default MCP configuration
    defaults = {
        "SUPERSET_WEBSERVER_ADDRESS": SUPERSET_WEBSERVER_ADDRESS,
        "WEBDRIVER_BASEURL": WEBDRIVER_BASEURL,
        "WEBDRIVER_BASEURL_USER_FRIENDLY": WEBDRIVER_BASEURL_USER_FRIENDLY,
        "MCP_DEBUG": MCP_DEBUG,
        "MCP_STATELESS_HTTP": MCP_STATELESS_HTTP,
        "MCP_RBAC_ENABLED": MCP_RBAC_ENABLED,
        "MCP_DISABLED_TOOLS": set(MCP_DISABLED_TOOLS),
        "MCP_INSTRUCTIONS": MCP_INSTRUCTIONS,
        "MCP_PNG_PREVIEW_ENABLED": MCP_PNG_PREVIEW_ENABLED,
        "MCP_PNG_PREVIEW_TIMEOUT_SECONDS": MCP_PNG_PREVIEW_TIMEOUT_SECONDS,
        "MCP_PNG_PREVIEW_MAX_CONCURRENT": MCP_PNG_PREVIEW_MAX_CONCURRENT,
        "MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER": MCP_PNG_PREVIEW_RATE_LIMIT_PER_USER,
        "MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS": (
            MCP_PNG_PREVIEW_RATE_LIMIT_WINDOW_SECONDS
        ),
        "MCP_CANVAS_AGENT_PUBLISH": MCP_CANVAS_AGENT_PUBLISH,
        "MCP_STRUCTURED_OUTPUT_ENABLED": MCP_STRUCTURED_OUTPUT_ENABLED,
        "MCP_RESULT_CONTRACT_ENABLED": MCP_RESULT_CONTRACT_ENABLED,
        "MCP_IGNORED_SCOPES": set(MCP_IGNORED_SCOPES),
        "MCP_DISABLED_CHART_PLUGINS": MCP_DISABLED_CHART_PLUGINS,
        "MCP_CHART_PLUGIN_ENABLED_FUNC": MCP_CHART_PLUGIN_ENABLED_FUNC,
        "MCP_EMBEDDED_GUEST_AUTH_ENABLED": MCP_EMBEDDED_GUEST_AUTH_ENABLED,
        "MCP_GUEST_ALLOWED_TOOLS": set(MCP_GUEST_ALLOWED_TOOLS),
        "MCP_RESTRICTED_TOOL_POLICY": MCP_RESTRICTED_TOOL_POLICY,
        "MCP_DATASET_ROLE_ALLOWLIST": MCP_DATASET_ROLE_ALLOWLIST,
        **MCP_SESSION_CONFIG,
        **MCP_CSRF_CONFIG,
    }

    # Merge app_config over defaults - app_config takes precedence
    return {
        **defaults,
        **{k: v for k, v in app_config.items() if k in defaults},
        "MCP_ANALYTICS_TIMEOUT_SECONDS": get_mcp_analytics_timeout(app_config),
    }


def get_mcp_config_with_overrides(
    app_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Alternative approach: Allow any app_config keys, not just predefined ones.

    This version lets users add custom MCP config keys in superset_config.py
    that aren't predefined in the defaults.
    """
    app_config = app_config or {}
    defaults = get_mcp_config(app_config)

    # Start with defaults, then overlay any app_config values
    return {**defaults, **app_config}
