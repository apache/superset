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
MCP response caching using FastMCP's native ResponseCachingMiddleware.
"""

import logging
from collections.abc import Callable
from typing import Any, Dict

from superset.mcp_service.storage import get_mcp_store

logger = logging.getLogger(__name__)

# FastMCP's cache key does not include the serialized result contract. Bump this
# namespace whenever a cached response from an older release is not valid under
# the active contract. This keeps rolling upgrades from serving incompatible
# entries through newly upgraded processes without trying to rewrite cached data.
MCP_RESPONSE_CACHE_NAMESPACE = "response-contract-v5:"

# Tools whose responses must never be served from the response cache,
# regardless of MCP_CACHE_CONFIG["excluded_tools"]. The catalog is a live,
# per-user projection: a cached page could outlive a revoked grant.
ALWAYS_EXCLUDED_TOOLS: frozenset[str] = frozenset({"get_catalog"})


def _version_cache_prefix(
    prefix: str | Callable[[], str],
) -> str | Callable[[], str]:
    """Append the response-contract namespace to a configured store prefix."""
    if callable(prefix):

        def versioned_prefix() -> str:
            return f"{prefix()}{MCP_RESPONSE_CACHE_NAMESPACE}"

        return versioned_prefix

    return f"{prefix}{MCP_RESPONSE_CACHE_NAMESPACE}"


def _is_filter_value_discovery_call(
    tool_name: str, arguments: Any, proxy_name: str = "call_tool"
) -> bool:
    """Recognize opt-in discovery before any argument-keyed cache lookup.

    Identifier aliases do not affect classification. Decode the same object
    and JSON request forms accepted by direct calls and the tool-search proxy.
    Invalid inputs still reach validation instead of an old cached response.
    """
    from pydantic import BaseModel

    from superset.utils import json

    def as_mapping(value: Any) -> dict[str, Any]:
        """Decode a request container without interpreting its predicates."""
        if isinstance(value, BaseModel):
            value = value.model_dump()
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                return {}
        return value if isinstance(value, dict) else {}

    parameters = as_mapping(arguments)
    if tool_name in {"call_tool", proxy_name}:
        tool_name = parameters.get("name", "")
        parameters = as_mapping(parameters.get("arguments"))
    if tool_name != "get_dashboard_info":
        return False
    request = as_mapping(parameters.get("request", parameters))
    include = request.get("include_filter_values")
    # Include Pydantic's accepted boolean spellings, even when the schema
    # rejects them under strict validation: bypassing is safe in either case.
    return (
        include is True
        or include == 1
        or (
            isinstance(include, str)
            and include.lower() in {"1", "true", "t", "yes", "y", "on"}
        )
    )


# Error schemas that mean "the query ran and matched no rows".
NO_ROWS_ERROR_TYPES = frozenset({"NoData", "NoDataError"})


def is_failed_tool_result(result: Any) -> bool:
    """Return True for a tool result that reports a failure.

    Tools report expected failures by returning an error schema
    (``DatasetError``, ``ChartError``...) whose JSON carries a truthy
    ``error_type`` or ``error``, not by raising. An explicit ``success=False``
    also reports failure, including schemas with a null ``error_type``.
    Results flagged ``is_error`` count too.
    """
    from superset.utils import json

    if getattr(result, "is_error", False):
        return True

    def failed_payload(payload: Any) -> bool:
        """Recognize failure contracts without treating warnings as errors."""
        if not isinstance(payload, dict):
            return False
        charts = payload.get("charts")
        # A chart whose query ran and matched no rows (NoData) is an empty
        # result, not a failure: a dashboard of such charts is cacheable. Any
        # other chart error with no chart data to show is a failure to retry.
        all_charts_failed = (
            isinstance(charts, list)
            and bool(charts)
            and all(isinstance(chart, dict) and chart.get("error") for chart in charts)
            and any(
                chart.get("error_type") not in NO_ROWS_ERROR_TYPES for chart in charts
            )
        )
        return (
            bool(payload.get("error_type"))
            or bool(payload.get("error"))
            or payload.get("success") is False
            or all_charts_failed
        )

    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        # FastMCP wraps non-object return types (e.g. a ``Response | Error``
        # union) as ``{"result": ...}``; the text content is the same payload.
        if set(structured) == {"result"}:
            structured = structured["result"]
        return failed_payload(structured)
    content = getattr(result, "content", None) or []
    if len(content) != 1 or not isinstance(getattr(content[0], "text", None), str):
        return False
    try:
        payload = json.loads(content[0].text)
    except (TypeError, ValueError):
        return False
    return failed_payload(payload)


class _UncacheableResult(Exception):  # noqa: N818
    """Carries a failed result past the cache write without storing it."""

    def __init__(self, result: Any) -> None:
        super().__init__("tool result reports a failure")
        self.result = result


def _never_cache_failures(middleware: Any) -> Any:
    """Make ``middleware`` return failed tool results without caching them.

    FastMCP caches every returned ``ToolResult``. A returned error schema would
    otherwise be replayed for the whole TTL as if it were the answer, after the
    failure (for example a warehouse timeout) has cleared. Raising past the
    cache write skips it; the original result is then returned unchanged.
    """
    cached_call_tool = middleware.on_call_tool

    async def on_call_tool(context: Any, call_next: Any) -> Any:
        async def call_next_failing_on_errors(inner_context: Any) -> Any:
            result = await call_next(inner_context)
            if is_failed_tool_result(result):
                raise _UncacheableResult(result)
            return result

        try:
            return await cached_call_tool(context, call_next_failing_on_errors)
        except _UncacheableResult as uncacheable:
            return uncacheable.result

    middleware.on_call_tool = on_call_tool
    return middleware


def _bypass_dashboard_scoped_calls(
    middleware: Any, proxy_name: str = "call_tool"
) -> Any:
    """Make ``middleware`` skip tool calls that carry a dashboard filter scope.

    FastMCP keys cached tool results on the tool name and arguments only. A
    dashboard filter scope arrives in a request header instead, so without
    this a result computed without the scope could be served to a call that
    carries one (or the reverse). Calls whose scope restricts rows, or whose
    header cannot be decoded, are neither read from nor written to the cache.
    A scope with no active filters changes nothing, so those calls are cached
    as before.

    FastMCP resolves ``on_call_tool`` on the instance at dispatch time, so
    wrapping the bound method is enough.
    """
    from superset.mcp_service.dashboard_scope import (
        get_request_dashboard_scope,
        MCPDashboardScopeError,
    )

    cached_call_tool = middleware.on_call_tool

    async def on_call_tool(context: Any, call_next: Any) -> Any:
        if _is_filter_value_discovery_call(
            getattr(context.message, "name", ""),
            getattr(context.message, "arguments", None),
            proxy_name,
        ):
            # Discovery must reauthorize every request, including requests
            # without a dashboard scope or with an empty filter map. Skipping
            # the cache middleware bypasses both its read and write paths.
            return await call_next(context)
        try:
            scope = get_request_dashboard_scope()
        except MCPDashboardScopeError:
            # Never serve a cached result; the tool call refuses the header.
            return await call_next(context)
        if scope is not None and scope.has_constraints:
            return await call_next(context)
        return await cached_call_tool(context, call_next)

    middleware.on_call_tool = on_call_tool
    return middleware


def _build_caching_settings(cache_config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build FastMCP caching settings from MCP_CACHE_CONFIG.

    Maps our config format to FastMCP's middleware kwargs:
    - <operation>_ttl and <operation>_enabled -> <operation>_settings, for
      list_tools, list_resources, list_prompts, read_resource, get_prompt
      and call_tool
    - included_tools + excluded_tools -> call_tool_settings
    - max_item_size -> max_item_size

    Keys that are missing or None are left to FastMCP's defaults. An empty
    included_tools turns tool-call caching off: FastMCP reads an empty
    allowlist as "no allowlist", which would cache every tool instead.
    Exclusions always win over included_tools.

    Args:
        cache_config: MCP_CACHE_CONFIG dict

    Returns:
        Dict of kwargs for ResponseCachingMiddleware
    """
    settings: Dict[str, Any] = {}
    if cache_config.get("max_item_size") is not None:
        settings["max_item_size"] = cache_config["max_item_size"]

    for operation in (
        "list_tools",
        "list_resources",
        "list_prompts",
        "read_resource",
        "get_prompt",
        "call_tool",
    ):
        operation_settings: Dict[str, Any] = {}
        ttl_key = f"{operation}_ttl"
        enabled_key = f"{operation}_enabled"
        if cache_config.get(ttl_key) is not None:
            operation_settings["ttl"] = cache_config[ttl_key]
        if cache_config.get(enabled_key) is not None:
            operation_settings["enabled"] = bool(cache_config[enabled_key])
        if operation_settings:
            settings[f"{operation}_settings"] = operation_settings

    call_tool_settings = settings.setdefault("call_tool_settings", {})
    if (included_tools := cache_config.get("included_tools")) is not None:
        if isinstance(included_tools, str):
            included_tools = [included_tools]
        if included_names := list(included_tools):
            call_tool_settings["included_tools"] = included_names
        else:
            call_tool_settings["enabled"] = False
    excluded_tools = list(cache_config.get("excluded_tools") or [])
    excluded_tools.extend(
        name for name in sorted(ALWAYS_EXCLUDED_TOOLS) if name not in excluded_tools
    )
    call_tool_settings["excluded_tools"] = excluded_tools

    return settings


def create_response_caching_middleware() -> Any | None:
    """
    Create ResponseCachingMiddleware with optional RedisStore backend.

    Uses MCP_CACHE_CONFIG for caching settings.
    When MCP_STORE_CONFIG is enabled, uses Redis store with prefix.
    Otherwise, uses FastMCP's default in-memory store (no prefix needed).

    Returns:
        ResponseCachingMiddleware instance or None if not configured/disabled
    """
    from flask import has_app_context

    from superset.mcp_service.flask_singleton import get_flask_app

    flask_app = get_flask_app()

    def _create_middleware() -> Any | None:
        cache_config = flask_app.config.get("MCP_CACHE_CONFIG", {})
        store_config = flask_app.config.get("MCP_STORE_CONFIG", {})

        if not cache_config.get("enabled", False):
            logger.debug("MCP response caching disabled")
            return None

        # ResponseCachingMiddleware keys cache entries on the method/tool
        # name + arguments only and runs ahead of the per-request auth/RBAC
        # checks, so a cache hit returns a response computed for a different
        # caller. Only appropriate when every request is guaranteed to come
        # from the same principal.
        # that sends byte-identical arguments within the TTL, skipping every
        # authorization check. Fail closed unless the operator explicitly
        # accepts a cache shared across principals -- only safe when every
        # request is guaranteed to come from the same principal (e.g. a
        # single-user development deployment).
        if not cache_config.get("dangerously_share_cache_across_principals", False):
            logger.warning(
                "MCP_CACHE_CONFIG['enabled'] is set, but response caching "
                "stays disabled: cache keys do not include the requesting "
                "principal, so cached responses would be served across users "
                "without any authorization checks. Set "
                "'dangerously_share_cache_across_principals': True only when "
                "all requests share a single principal."
            )
            return None

        try:
            from fastmcp.server.middleware.caching import ResponseCachingMiddleware
        except ImportError:
            logger.warning(
                "ResponseCachingMiddleware not available. Requires FastMCP >= 2.13.0"
            )
            return None

        # Determine which store to use
        store = None
        if store_config.get("enabled", False):
            # Redis store requires a prefix
            cache_prefix: str | Callable[[], str] | None = cache_config.get(
                "CACHE_KEY_PREFIX"
            )
            if not cache_prefix:
                logger.warning(
                    "MCP_STORE_CONFIG enabled but no CACHE_KEY_PREFIX configured - "
                    "falling back to in-memory store"
                )
            else:
                store = get_mcp_store(prefix=_version_cache_prefix(cache_prefix))

        # Build per-operation settings from config
        settings = _build_caching_settings(cache_config)

        from superset.mcp_service.mcp_config import MCP_TOOL_SEARCH_CONFIG

        search_config = flask_app.config.get(
            "MCP_TOOL_SEARCH_CONFIG", MCP_TOOL_SEARCH_CONFIG
        )
        proxy_name = search_config.get("call_tool_name", "call_tool")
        # The proxy forwards to FastMCP's tool execution, where the target's
        # cache policy applies. Caching the outer proxy response would bypass
        # that policy and could replay an always-excluded catalog response.
        excluded_tools = settings["call_tool_settings"]["excluded_tools"]
        if proxy_name not in excluded_tools:
            excluded_tools.append(proxy_name)

        # Create middleware (store=None uses FastMCP's default in-memory store)
        middleware = ResponseCachingMiddleware(
            cache_storage=store,
            **settings,
        )
        logger.info("MCP caching middleware enabled")
        return _bypass_dashboard_scoped_calls(
            _never_cache_failures(middleware), proxy_name
        )

    # Use existing app context if available, otherwise push one
    if has_app_context():
        return _create_middleware()
    else:
        with flask_app.app_context():
            return _create_middleware()
