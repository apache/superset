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

"""Tests for MCP response caching middleware."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from superset.mcp_service.caching import (
    _build_caching_settings,
    _bypass_dashboard_scoped_calls,
    _version_cache_prefix,
    MCP_RESPONSE_CACHE_NAMESPACE,
)
from superset.utils import json


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier_alias", ["identifier", "id", "dashboard_id"])
@pytest.mark.parametrize("request_encoding", ["object", "json", "flat"])
@pytest.mark.parametrize("tool_name", ["get_dashboard_info", "call_tool", "invoke"])
@pytest.mark.parametrize("scoped", [False, True])
async def test_filter_discovery_bypasses_response_cache(
    identifier_alias: str, request_encoding: str, tool_name: str, scoped: bool
) -> None:
    """A warm response cache cannot skip discovery's fresh authorization."""
    request: dict[str, Any] = {identifier_alias: 7, "include_filter_values": True}
    arguments: dict[str, Any] = (
        request
        if request_encoding == "flat"
        else {"request": json.dumps(request) if request_encoding == "json" else request}
    )
    if tool_name != "get_dashboard_info":
        arguments = {"name": "get_dashboard_info", "arguments": arguments}
    context = SimpleNamespace(
        message=SimpleNamespace(name=tool_name, arguments=arguments)
    )
    cached_call = AsyncMock(return_value={"secret": "old authorized choices"})
    middleware = SimpleNamespace(on_call_tool=cached_call)
    call_next = AsyncMock(side_effect=[{"values": ["authorized"]}, PermissionError])
    scope = SimpleNamespace(has_constraints=False) if scoped else None
    with patch(
        "superset.mcp_service.dashboard_scope.get_request_dashboard_scope",
        return_value=scope,
    ):
        _bypass_dashboard_scoped_calls(middleware, proxy_name="invoke")
        assert await middleware.on_call_tool(context, call_next) == {
            "values": ["authorized"]
        }
        with pytest.raises(PermissionError):
            await middleware.on_call_tool(context, call_next)
    # Neither the cache read nor the write path can run, even with no active
    # scope constraints, and a revoked grant is checked on the second call.
    cached_call.assert_not_called()
    assert call_next.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("include", [None, False])
async def test_filter_metadata_preserves_response_cache(include: bool | None) -> None:
    """Ordinary dashboard metadata keeps its existing cache policy."""
    request = {"identifier": 7}
    if include is not None:
        request["include_filter_values"] = include
    context = SimpleNamespace(
        message=SimpleNamespace(
            name="get_dashboard_info", arguments={"request": request}
        )
    )
    cached_call = AsyncMock(return_value={"id": 7})
    middleware = SimpleNamespace(on_call_tool=cached_call)
    call_next = AsyncMock()
    with patch(
        "superset.mcp_service.dashboard_scope.get_request_dashboard_scope",
        return_value=None,
    ):
        _bypass_dashboard_scoped_calls(middleware)
        assert await middleware.on_call_tool(context, call_next) == {"id": 7}
    cached_call.assert_awaited_once_with(context, call_next)
    call_next.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy_name", [None, "call_tool"])
@pytest.mark.parametrize("scoped", [False, True])
async def test_filter_discovery_real_cache_rechecks_changed_access(
    proxy_name: str | None, scoped: bool
) -> None:
    """Actual FastMCP cache hits cannot replay authorized values after revocation."""
    from fastmcp import Client, FastMCP
    from fastmcp.exceptions import ToolError
    from fastmcp.server.middleware.caching import ResponseCachingMiddleware

    from superset.mcp_service.server import _apply_tool_search_transform

    middleware = _bypass_dashboard_scoped_calls(ResponseCachingMiddleware())
    server = FastMCP("filter-discovery-cache-test", middleware=[middleware])
    allowed = True
    query_calls = 0

    @server.tool
    def get_dashboard_info(request: dict[str, Any]) -> dict[str, Any]:
        """Simulate fresh native authorization on each data-bearing call."""
        nonlocal query_calls
        assert request["include_filter_values"] is True
        query_calls += 1
        if not allowed:
            raise ToolError("Access denied")
        return {"values": ["authorized choice"]}

    if proxy_name:
        _apply_tool_search_transform(
            server, {"enabled": True, "call_tool_name": proxy_name}
        )
    arguments: dict[str, Any] = {
        "request": {"dashboard_id": 7, "include_filter_values": True}
    }
    if proxy_name:
        arguments = {"name": "get_dashboard_info", "arguments": arguments}
    scope = SimpleNamespace(has_constraints=False) if scoped else None
    with patch(
        "superset.mcp_service.dashboard_scope.get_request_dashboard_scope",
        return_value=scope,
    ):
        async with Client(server) as client:
            first = await client.call_tool(
                proxy_name or "get_dashboard_info", arguments
            )
            assert first.data == {"values": ["authorized choice"]}
            allowed = False
            second = await client.call_tool(
                proxy_name or "get_dashboard_info", arguments, raise_on_error=False
            )
            assert second.is_error
            assert "authorized choice" not in str(second.content)
    assert query_calls == 2


def test_version_cache_prefix_appends_response_contract_namespace() -> None:
    assert _version_cache_prefix("mcp_cache_") == (
        f"mcp_cache_{MCP_RESPONSE_CACHE_NAMESPACE}"
    )


def test_version_cache_prefix_preserves_callable_partitioning() -> None:
    prefix = _version_cache_prefix(lambda: "tenant_7_")

    assert callable(prefix)
    assert prefix() == f"tenant_7_{MCP_RESPONSE_CACHE_NAMESPACE}"


def test_build_caching_settings_empty_config():
    """Empty config only carries the always-excluded tools."""
    result = _build_caching_settings({})
    assert result == {"call_tool_settings": {"excluded_tools": ["get_catalog"]}}


@pytest.mark.parametrize("config", [{}, {"max_item_size": None}, {"max_item_size": 0}])
def test_build_caching_settings_max_item_size(config: dict[str, int | None]) -> None:
    """Only an explicit size overrides FastMCP's default."""
    settings = _build_caching_settings(config)
    if config.get("max_item_size") is None:
        assert "max_item_size" not in settings
    else:
        assert settings["max_item_size"] == config["max_item_size"]


@pytest.mark.parametrize(
    "operation",
    [
        "list_tools",
        "list_resources",
        "list_prompts",
        "read_resource",
        "get_prompt",
        "call_tool",
    ],
)
@pytest.mark.parametrize("with_ttl", [False, True])
def test_build_caching_settings_operation_enabled(
    operation: str, with_ttl: bool
) -> None:
    """Each operation accepts an enable switch independently of its TTL."""
    config = {f"{operation}_enabled": int(with_ttl)}
    if with_ttl:
        config[f"{operation}_ttl"] = 60
    settings = _build_caching_settings(config)[f"{operation}_settings"]
    assert settings["enabled"] is with_ttl
    if with_ttl:
        assert settings["ttl"] == 60
    else:
        assert "ttl" not in settings


def test_build_caching_settings_included_tools() -> None:
    """The allowlist is copied and preserves overlapping exclusions."""
    included = ["get_chart_info", "execute_sql", "get_catalog"]
    settings = _build_caching_settings(
        {"included_tools": included, "excluded_tools": ["execute_sql"]}
    )["call_tool_settings"]
    assert settings == {
        "included_tools": included,
        "excluded_tools": ["execute_sql", "get_catalog"],
    }
    assert settings["included_tools"] is not included


@pytest.mark.parametrize(
    "included",
    [("get_chart_info",), {"get_chart_info"}, "get_chart_info"],
)
def test_build_caching_settings_included_tools_accepts_other_collections(
    included: Any,
) -> None:
    """A tuple, set or single name still restricts caching to those tools."""
    settings = _build_caching_settings({"included_tools": included})
    assert settings["call_tool_settings"]["included_tools"] == ["get_chart_info"]


def test_build_caching_settings_none_values_use_defaults() -> None:
    """None for an optional key behaves like leaving the key out."""
    config = {"list_tools_enabled": None, "included_tools": None}
    assert _build_caching_settings(config) == _build_caching_settings({})


@pytest.mark.parametrize(
    "operation",
    [
        "list_tools",
        "list_resources",
        "list_prompts",
        "read_resource",
        "get_prompt",
        "call_tool",
    ],
)
def test_build_caching_settings_none_ttl_uses_default(operation: str) -> None:
    """A None TTL is left out, so FastMCP falls back to its own default."""
    settings = _build_caching_settings(
        {f"{operation}_ttl": None, f"{operation}_enabled": True}
    )[f"{operation}_settings"]
    assert "ttl" not in settings
    assert settings["enabled"] is True


def test_build_caching_settings_empty_included_tools() -> None:
    """An empty allowlist disables even explicitly enabled tool-call caching."""
    settings = _build_caching_settings(
        {"included_tools": [], "call_tool_enabled": True}
    )
    assert settings["call_tool_settings"] == {
        "enabled": False,
        "excluded_tools": ["get_catalog"],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "expected_calls"), [(8, 1), (4096, 2)])
async def test_tool_result_cache_size_limit(size: int, expected_calls: int) -> None:
    """Only responses that fit the configured byte limit are reused."""
    from fastmcp import Client, FastMCP
    from fastmcp.server.middleware.caching import ResponseCachingMiddleware

    settings = _build_caching_settings({"max_item_size": 1024})
    server = FastMCP(
        "size-limit-test", middleware=[ResponseCachingMiddleware(**settings)]
    )
    calls = 0

    @server.tool
    def payload() -> str:
        """Return a string of the requested size."""
        nonlocal calls
        calls += 1
        return "x" * size

    async with Client(server) as client:
        for _ in range(2):
            result = await client.call_tool("payload", {})
            assert result.data == "x" * size
    assert calls == expected_calls


def test_build_caching_settings_list_ttls():
    """List operation TTLs are mapped to settings."""
    config = {
        "list_tools_ttl": 300,
        "list_resources_ttl": 300,
        "list_prompts_ttl": 300,
    }
    result = _build_caching_settings(config)

    assert result["list_tools_settings"] == {"ttl": 300}
    assert result["list_resources_settings"] == {"ttl": 300}
    assert result["list_prompts_settings"] == {"ttl": 300}


def test_build_caching_settings_item_ttls():
    """Individual item TTLs are mapped to settings."""
    config = {
        "read_resource_ttl": 3600,
        "get_prompt_ttl": 3600,
    }
    result = _build_caching_settings(config)

    assert result["read_resource_settings"] == {"ttl": 3600}
    assert result["get_prompt_settings"] == {"ttl": 3600}


def test_build_caching_settings_call_tool_with_exclusions():
    """Call tool settings include TTL and exclusions."""
    config = {
        "call_tool_ttl": 3600,
        "excluded_tools": ["execute_sql", "generate_chart"],
    }
    result = _build_caching_settings(config)

    assert result["call_tool_settings"] == {
        "ttl": 3600,
        "excluded_tools": ["execute_sql", "generate_chart", "get_catalog"],
    }


def test_build_caching_settings_always_excludes_catalog():
    """The per-user catalog is never cached, even if the operator's
    excluded_tools list omits it or is empty."""
    for config in ({}, {"call_tool_ttl": 60}, {"excluded_tools": []}):
        result = _build_caching_settings(config)
        assert "get_catalog" in result["call_tool_settings"]["excluded_tools"]


def test_create_response_caching_middleware_returns_none_when_disabled():
    """Caching middleware returns None when disabled in config."""
    mock_flask_app = MagicMock()
    mock_flask_app.config.get.return_value = {"enabled": False}

    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app",
        return_value=mock_flask_app,
    ):
        with patch("flask.has_app_context", return_value=True):
            from superset.mcp_service.caching import create_response_caching_middleware

            result = create_response_caching_middleware()

            assert result is None


def test_create_response_caching_middleware_falls_back_to_memory_when_no_prefix():
    """Caching middleware uses in-memory store when CACHE_KEY_PREFIX is not set."""
    mock_flask_app = MagicMock()
    mock_configs = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "dangerously_share_cache_across_principals": True,
            "list_tools_ttl": 300,
        },
        "MCP_STORE_CONFIG": {"enabled": True},  # Store enabled but no CACHE_KEY_PREFIX
    }
    mock_flask_app.config.get.side_effect = lambda key, default=None: mock_configs.get(
        key, default
    )

    mock_middleware = MagicMock()

    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app",
        return_value=mock_flask_app,
    ):
        with patch("flask.has_app_context", return_value=True):
            with patch(
                "fastmcp.server.middleware.caching.ResponseCachingMiddleware",
                return_value=mock_middleware,
            ) as mock_middleware_class:
                from superset.mcp_service.caching import (
                    create_response_caching_middleware,
                )

                result = create_response_caching_middleware()

                # Middleware should be created with cache_storage=None (in-memory)
                assert result is mock_middleware
                mock_middleware_class.assert_called_once()
                call_kwargs = mock_middleware_class.call_args[1]
                assert call_kwargs["cache_storage"] is None
                assert "max_item_size" not in call_kwargs


def test_create_response_caching_middleware_uses_memory_store_when_store_disabled():
    """Caching middleware uses in-memory store when MCP_STORE_CONFIG is disabled."""
    mock_flask_app = MagicMock()
    mock_configs = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "dangerously_share_cache_across_principals": True,
            "list_tools_ttl": 300,
        },
        "MCP_STORE_CONFIG": {"enabled": False},
    }
    mock_flask_app.config.get.side_effect = lambda key, default=None: mock_configs.get(
        key, default
    )

    mock_middleware = MagicMock()

    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app",
        return_value=mock_flask_app,
    ):
        with patch("flask.has_app_context", return_value=True):
            with patch(
                "fastmcp.server.middleware.caching.ResponseCachingMiddleware",
                return_value=mock_middleware,
            ) as mock_middleware_class:
                from superset.mcp_service.caching import (
                    create_response_caching_middleware,
                )

                result = create_response_caching_middleware()

                # Middleware should be created with cache_storage=None (in-memory)
                assert result is mock_middleware
                mock_middleware_class.assert_called_once()
                call_kwargs = mock_middleware_class.call_args[1]
                assert call_kwargs["cache_storage"] is None


def test_create_response_caching_middleware_creates_middleware():
    """Caching middleware is created when properly configured."""
    mock_flask_app = MagicMock()
    mock_flask_app.config.get.return_value = {
        "enabled": True,
        "dangerously_share_cache_across_principals": True,
        "CACHE_KEY_PREFIX": "mcp_cache_v1_",
        "max_item_size": 4096,
        "list_tools_ttl": 300,
    }

    mock_store = MagicMock()
    mock_middleware = MagicMock()

    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app",
        return_value=mock_flask_app,
    ):
        with patch("flask.has_app_context", return_value=True):
            with patch(
                "superset.mcp_service.caching.get_mcp_store", return_value=mock_store
            ) as mock_get_store:
                with patch(
                    "fastmcp.server.middleware.caching.ResponseCachingMiddleware",
                    return_value=mock_middleware,
                ) as mock_middleware_class:
                    from superset.mcp_service.caching import (
                        create_response_caching_middleware,
                    )

                    result = create_response_caching_middleware()

                    assert result is mock_middleware
                    mock_get_store.assert_called_once_with(
                        prefix=f"mcp_cache_v1_{MCP_RESPONSE_CACHE_NAMESPACE}"
                    )
                    # Verify middleware was created with store and settings
                    mock_middleware_class.assert_called_once()
                    call_kwargs = mock_middleware_class.call_args[1]
                    assert call_kwargs["max_item_size"] == 4096
                    assert call_kwargs["cache_storage"] is mock_store
                    assert call_kwargs["list_tools_settings"] == {"ttl": 300}


def test_cache_options_require_principal_optin() -> None:
    """Per-operation settings cannot enable caching without the sharing opt-in."""
    from superset.mcp_service.caching import create_response_caching_middleware

    app = MagicMock()
    app.config = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "max_item_size": 1024,
            "call_tool_enabled": True,
            "included_tools": ["get_chart_info"],
        }
    }
    with (
        patch("superset.mcp_service.flask_singleton.get_flask_app", return_value=app),
        patch("fastmcp.server.middleware.caching.ResponseCachingMiddleware") as factory,
    ):
        assert create_response_caching_middleware() is None
        factory.assert_not_called()


def test_create_response_caching_middleware_fails_closed_without_principal_optin():
    """Enabling the cache without the explicit cross-principal opt-in is refused.

    The cache key contains no principal and hits are served before any
    authorization runs, so a shared cache would replay one principal's
    responses to another (see create_response_caching_middleware).
    """
    mock_flask_app = MagicMock()
    mock_configs = {
        "MCP_CACHE_CONFIG": {"enabled": True, "call_tool_ttl": 3600},
        "MCP_STORE_CONFIG": {"enabled": False},
    }
    mock_flask_app.config.get.side_effect = lambda key, default=None: mock_configs.get(
        key, default
    )

    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app",
        return_value=mock_flask_app,
    ):
        with patch("flask.has_app_context", return_value=True):
            from superset.mcp_service.caching import (
                create_response_caching_middleware,
            )

            assert create_response_caching_middleware() is None


@pytest.mark.asyncio
async def test_excluded_tools_covers_every_mutating_tool():
    """Every registered tool without readOnlyHint=True must be listed in
    MCP_CACHE_CONFIG["excluded_tools"].

    Caching is keyed on tool name + arguments and served ahead of
    per-request auth/RBAC, so a mutating tool left off this list can
    silently replay a stale create/update/delete result to a caller who
    repeats an identical call expecting it to actually run again. This
    list is maintained by hand (FastMCP's caching middleware only accepts
    a static exclusion list); this test is what keeps it complete as new
    tools are added, by failing with the specific tool name(s) missing.
    """
    from superset.mcp_service.app import mcp
    from superset.mcp_service.mcp_config import MCP_CACHE_CONFIG

    tools = await mcp.list_tools()
    mutating_tool_names = {
        tool.name
        for tool in tools
        if tool.annotations is None or tool.annotations.readOnlyHint is not True
    }

    excluded = set(MCP_CACHE_CONFIG["excluded_tools"])
    missing = mutating_tool_names - excluded
    assert not missing, (
        f"These mutating tools are cacheable because they're missing from "
        f"MCP_CACHE_CONFIG['excluded_tools']: {sorted(missing)}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy_name", [None, "call_tool", "invoke_tool"])
async def test_catalog_cache_exclusion_survives_revocation(
    proxy_name: str | None,
) -> None:
    """Neither direct calls nor the search proxy may replay a catalog page."""
    from fastmcp import Client, FastMCP

    from superset.mcp_service.caching import create_response_caching_middleware
    from superset.mcp_service.server import _apply_tool_search_transform

    search_config = {"enabled": True, "call_tool_name": proxy_name or "call_tool"}
    flask_app = MagicMock()
    configs = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "dangerously_share_cache_across_principals": True,
            "excluded_tools": [],
        },
        "MCP_STORE_CONFIG": {"enabled": False},
        "MCP_TOOL_SEARCH_CONFIG": search_config,
    }
    flask_app.config.get.side_effect = lambda key, default=None: configs.get(
        key, default
    )
    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app", return_value=flask_app
    ):
        middleware = create_response_caching_middleware()
    assert middleware is not None
    server = FastMCP("catalog-cache-test", middleware=[middleware])
    visible_names = ["Sales"]
    calls = 0

    @server.tool
    def get_catalog() -> list[str]:
        """Simulate a live catalog projection after a grant lookup."""
        nonlocal calls
        calls += 1
        return list(visible_names)

    if proxy_name:
        _apply_tool_search_transform(server, search_config)
    arguments = {"name": "get_catalog", "arguments": {}} if proxy_name else {}
    async with Client(server) as client:
        first = await client.call_tool(proxy_name or "get_catalog", arguments)
        assert first.data == ["Sales"]
        visible_names.clear()
        second = await client.call_tool(proxy_name or "get_catalog", arguments)
        assert second.data == []
    assert calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["error_schema", "raised"])
async def test_failed_tool_result_is_never_replayed_from_cache(failure: str) -> None:
    """A failure must not be cached and served later as if it were the answer.

    Error schemas (``DatasetError``, ``ChartError``...) are returned, not
    raised, so a cache that stores every returned result would replay a
    transient query failure for the whole TTL after the warehouse recovers.
    """
    from fastmcp import Client, FastMCP
    from fastmcp.exceptions import ToolError

    from superset.mcp_service.caching import create_response_caching_middleware

    flask_app = MagicMock()
    configs = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "dangerously_share_cache_across_principals": True,
            "excluded_tools": [],
        },
        "MCP_STORE_CONFIG": {"enabled": False},
    }
    flask_app.config.get.side_effect = lambda key, default=None: configs.get(
        key, default
    )
    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app", return_value=flask_app
    ):
        middleware = create_response_caching_middleware()
    assert middleware is not None
    server = FastMCP("failure-cache-test", middleware=[middleware])
    warehouse_up = False
    calls = 0

    @server.tool
    def query_dataset() -> dict[str, Any]:
        """Fail once like a warehouse timeout, then return rows."""
        nonlocal calls
        calls += 1
        if warehouse_up:
            return {"data": [{"count": 3}], "row_count": 1}
        if failure == "raised":
            raise ToolError("warehouse timeout")
        return {"error": "Query execution failed", "error_type": "QueryError"}

    async with Client(server) as client:
        first = await client.call_tool("query_dataset", {}, raise_on_error=False)
        assert first.is_error or "error_type" in first.content[0].text
        warehouse_up = True
        second = await client.call_tool("query_dataset", {}, raise_on_error=False)
        third = await client.call_tool("query_dataset", {}, raise_on_error=False)

    assert json.loads(second.content[0].text)["row_count"] == 1
    # The successful result is cached as before.
    assert json.loads(third.content[0].text)["row_count"] == 1
    assert calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize(
    "failure",
    [
        {"error": "operation failed"},
        {"success": False, "error_type": None},
        {"error": "operation failed", "dataset_id": None, "warnings": []},
    ],
)
async def test_error_only_and_unsuccessful_results_are_not_cached(
    failure: dict[str, Any], structured: bool
) -> None:
    import mcp.types as mt
    from fastmcp import Client, FastMCP
    from fastmcp.tools import ToolResult

    from superset.mcp_service.caching import create_response_caching_middleware

    flask_app = MagicMock()
    configs = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "dangerously_share_cache_across_principals": True,
            "excluded_tools": [],
        },
        "MCP_STORE_CONFIG": {"enabled": False},
    }
    flask_app.config.get.side_effect = lambda key, default=None: configs.get(
        key, default
    )
    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app", return_value=flask_app
    ):
        middleware = create_response_caching_middleware()
    assert middleware is not None
    server = FastMCP("failure-shape-cache-test", middleware=[middleware])
    calls = 0

    @server.tool
    def query_dataset() -> ToolResult:
        """Recover on the second execution, then cache the successful result."""
        nonlocal calls
        calls += 1
        payload = failure if calls == 1 else {"data": [{"count": 3}], "row_count": 1}
        return ToolResult(
            content=[
                mt.TextContent(
                    type="text",
                    text="structured result" if structured else json.dumps(payload),
                )
            ],
            structured_content=payload if structured else None,
        )

    async with Client(server) as client:
        await client.call_tool("query_dataset", {}, raise_on_error=False)
        second = await client.call_tool("query_dataset", {}, raise_on_error=False)
        third = await client.call_tool("query_dataset", {}, raise_on_error=False)
    assert calls == 2
    for result in (second, third):
        payload = (
            result.structured_content
            if structured
            else json.loads(result.content[0].text)
        )
        assert payload["row_count"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_all_errored_dashboard_is_not_cached(
    structured: bool, search: bool
) -> None:
    """Retry the warehouse after every chart failed, on either catalog path."""
    import mcp.types as mt
    from fastmcp import Client, FastMCP
    from fastmcp.tools import ToolResult

    from superset.mcp_service.caching import create_response_caching_middleware

    flask_app = MagicMock()
    configs = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "dangerously_share_cache_across_principals": True,
            "excluded_tools": [],
        },
        "MCP_STORE_CONFIG": {"enabled": False},
    }
    flask_app.config.get.side_effect = lambda key, default=None: configs.get(
        key, default
    )
    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app", return_value=flask_app
    ):
        middleware = create_response_caching_middleware()
    assert middleware is not None
    server = FastMCP("dashboard-failure-cache", middleware=[middleware])
    calls = 0

    @server.tool
    def get_dashboard_data() -> ToolResult:
        """Recover on the second execution, then cache the healthy result."""
        nonlocal calls
        calls += 1
        payload = {
            "charts": [
                {
                    "chart_id": index,
                    "error": "warehouse timeout" if calls == 1 else None,
                }
                for index in (1, 2)
            ]
        }
        return ToolResult(
            content=[
                mt.TextContent(
                    type="text",
                    text="structured result" if structured else json.dumps(payload),
                )
            ],
            structured_content=payload if structured else None,
        )

    if search:
        from superset.mcp_service.server import _apply_tool_search_transform

        _apply_tool_search_transform(server, {"strategy": "regex"})
    tool = "call_tool" if search else "get_dashboard_data"
    arguments = {"name": "get_dashboard_data", "arguments": {}} if search else {}
    async with Client(server) as client:
        await client.call_tool(tool, arguments)
        second = await client.call_tool(tool, arguments)
        third = await client.call_tool(tool, arguments)
    assert calls == 2
    for result in (second, third):
        payload = (
            result.structured_content
            if structured
            else json.loads(result.content[0].text)
        )
        assert all(chart["error"] is None for chart in payload["charts"])


@pytest.mark.parametrize(
    "charts", [[], [{"error": None}], [{"error": "timeout"}, {"error": None}]]
)
def test_dashboard_without_total_failure_remains_cacheable(
    charts: list[dict[str, Any]],
) -> None:
    """Do not mistake an empty or partially available dashboard for total failure."""
    from fastmcp.tools import ToolResult

    from superset.mcp_service.caching import is_failed_tool_result

    assert not is_failed_tool_result(
        ToolResult(content=[], structured_content={"charts": charts})
    )


@pytest.mark.parametrize(
    ("charts", "failed"),
    [
        ([{"error": "No data", "error_type": "NoData"}], False),
        (
            [
                {"error": "No data", "error_type": "NoData"},
                {"error": "No preview", "error_type": "NoDataError"},
            ],
            False,
        ),
        (
            [
                {"error": "No data", "error_type": "NoData"},
                {"error": "warehouse timeout", "error_type": "ExecutionError"},
            ],
            True,
        ),
        ([{"error": "warehouse timeout"}, {"error": "warehouse timeout"}], True),
    ],
    ids=["all-no-data", "all-no-rows-types", "no-data-and-failure", "untyped-errors"],
)
def test_dashboard_of_empty_charts_is_not_a_failure(
    charts: list[dict[str, Any]], failed: bool
) -> None:
    """Cache all-empty dashboards but retry failed-plus-empty results."""
    from fastmcp.tools import ToolResult

    from superset.mcp_service.caching import is_failed_tool_result

    result = ToolResult(content=[], structured_content={"charts": charts})
    assert is_failed_tool_result(result) is failed


@pytest.mark.asyncio
async def test_all_empty_dashboard_is_cached() -> None:
    """A dashboard whose charts matched no rows is an answer, not a failure."""
    from fastmcp import Client, FastMCP

    from superset.mcp_service.caching import create_response_caching_middleware

    flask_app = MagicMock()
    configs = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "dangerously_share_cache_across_principals": True,
            "excluded_tools": [],
        },
        "MCP_STORE_CONFIG": {"enabled": False},
    }
    flask_app.config.get.side_effect = lambda key, default=None: configs.get(
        key, default
    )
    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app", return_value=flask_app
    ):
        middleware = create_response_caching_middleware()
    assert middleware is not None
    server = FastMCP("dashboard-empty-cache", middleware=[middleware])
    calls = 0

    @server.tool
    def get_dashboard_data() -> dict[str, Any]:
        """Every chart's query ran and matched no rows."""
        nonlocal calls
        calls += 1
        return {
            "charts": [
                {"chart_id": index, "error": "No data", "error_type": "NoData"}
                for index in (1, 2)
            ]
        }

    async with Client(server) as client:
        await client.call_tool("get_dashboard_data", {})
        await client.call_tool("get_dashboard_data", {})
    assert calls == 1


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("failed", [False, True])
def test_structured_results_do_not_parse_text(wrapped: bool, failed: bool) -> None:
    """Structured union errors and successes need no duplicate JSON decoding."""
    from fastmcp.tools import ToolResult
    from mcp.types import TextContent

    from superset.mcp_service.caching import is_failed_tool_result

    payload: dict[str, Any] = {"error_type": "DatasetError"} if failed else {"data": []}
    structured = {"result": payload} if wrapped else payload
    result = ToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))],
        structured_content=structured,
    )
    with patch("superset.utils.json.loads", side_effect=AssertionError("text parsed")):
        assert is_failed_tool_result(result) is failed


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
@pytest.mark.parametrize("key", ["charts", "widgets"])
@pytest.mark.parametrize(
    "empty_result",
    [
        {"error": "No rows", "error_type": "NoData"},
        {"error": "No rows", "error_type": "NoDataError"},
        {"data": [], "row_count": 0},
    ],
)
async def test_failed_and_empty_children_retry_then_cache(
    structured: bool, search: bool, key: str, empty_result: dict[str, Any]
) -> None:
    """Retry failed-plus-empty results, then reuse the recovered answer."""
    import mcp.types as mt
    from fastmcp import Client, FastMCP
    from fastmcp.tools import ToolResult

    from superset.mcp_service.caching import create_response_caching_middleware

    flask_app = MagicMock()
    configs = {
        "MCP_CACHE_CONFIG": {
            "enabled": True,
            "dangerously_share_cache_across_principals": True,
            "excluded_tools": [],
        },
        "MCP_STORE_CONFIG": {"enabled": False},
    }
    flask_app.config.get.side_effect = lambda key, default=None: configs.get(
        key, default
    )
    with patch(
        "superset.mcp_service.flask_singleton.get_flask_app", return_value=flask_app
    ):
        middleware = create_response_caching_middleware()
    assert middleware is not None
    server = FastMCP("dashboard-failure-cache", middleware=[middleware])
    calls = 0

    tool_name = "get_dashboard_data" if key == "charts" else "get_canvas_data"

    @server.tool(name=tool_name)
    def get_data() -> ToolResult:
        """Recover on the second execution, then cache the healthy result."""
        nonlocal calls
        calls += 1
        payload: dict[str, Any] = {
            key: [
                empty_result,
                (
                    {"error": "warehouse timeout", "error_type": "ExecutionError"}
                    if calls == 1
                    else {"data": [{"count": 3}], "row_count": 1}
                ),
            ]
        }
        return ToolResult(
            content=[
                mt.TextContent(
                    type="text",
                    text="structured result" if structured else json.dumps(payload),
                )
            ],
            structured_content=payload if structured else None,
        )

    if search:
        from superset.mcp_service.server import _apply_tool_search_transform

        _apply_tool_search_transform(server, {"strategy": "regex"})
    tool = "call_tool" if search else tool_name
    arguments = {"name": tool_name, "arguments": {}} if search else {}
    async with Client(server) as client:
        await client.call_tool(tool, arguments)
        second = await client.call_tool(tool, arguments)
        third = await client.call_tool(tool, arguments)
    assert calls == 2
    for result in (second, third):
        payload = (
            result.structured_content
            if structured
            else json.loads(result.content[0].text)
        )
        assert payload[key][1]["row_count"] == 1


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        (None, False),
        ({}, False),
        ([], False),
        ([{"error_type": "NoData"}], False),
        ([{"error_type": "NoData"}, {"error_type": "NoDataError"}], False),
        ([{"error_type": "ExecutionError"}], True),
        ([{"error_type": "ExecutionError"}, {"error_type": "NoData"}], True),
        ([{"success": False}, {"error_type": "NoDataError"}], True),
        ([{"permission_denied": True}, {"error_type": "NoData"}], True),
        ([{"error": "timeout"}, {"data": [{"count": 1}]}], False),
        ([{"error": "timeout"}, {"warnings": ["No preview"]}], False),
        ([{"error": "timeout"}, None], False),
    ],
)
def test_no_usable_results_requires_failure_and_only_empty_siblings(
    results: Any, expected: bool
) -> None:
    """Only failures mixed with explicit no-row outcomes prevent caching."""
    from superset.mcp_service.result_status import no_usable_results

    assert no_usable_results(results) is expected


@pytest.mark.parametrize("error_type", [{}, [], {"kind": "failure"}, ["failure"]])
@pytest.mark.parametrize("key", [None, "charts", "widgets"])
def test_unhashable_error_types_do_not_break_classification(
    error_type: Any, key: str | None
) -> None:
    """Custom error types must not crash caching or contract classification."""
    from fastmcp.tools import ToolResult

    from superset.mcp_service.caching import is_failed_tool_result
    from superset.mcp_service.result_contract import build_result_status

    child = {"error_type": error_type, "error": "query failed"}
    payload = {key: [child, {"row_count": 0}]} if key else child
    result = ToolResult(structured_content=payload)
    assert is_failed_tool_result(result)
    tool = {"charts": "get_dashboard_data", "widgets": "get_canvas_data"}.get(
        key or "", "custom_tool"
    )
    status = build_result_status(tool, {}, result, payload)
    assert status["status"] == ("partial" if key else "failure")


@pytest.mark.parametrize("error_type", [{}, []])
def test_empty_custom_error_types_remain_cacheable(error_type: Any) -> None:
    """Empty error containers without failure evidence are not failures."""
    from fastmcp.tools import ToolResult

    from superset.mcp_service.caching import is_failed_tool_result
    from superset.mcp_service.result_contract import build_result_status

    payload = {"error_type": error_type}
    result = ToolResult(structured_content=payload)
    assert not is_failed_tool_result(result)
    assert (
        build_result_status("custom_tool", {}, result, payload)["status"] == "success"
    )


@pytest.mark.parametrize(
    ("children", "expected"),
    [
        ([{"row_count": 0}], False),
        ([{"row_count": 0}, {"row_count": 0}], False),
        ([{"error": "timeout"}, {"row_count": 0}], True),
        ([{"error": "timeout"}, {"row_count": 1}], False),
        ([{"error": "timeout"}, {}], False),
        ([{"error": "timeout"}, {"error_type": [], "row_count": 0}], True),
    ],
)
def test_zero_row_children_cache_semantics(
    children: list[dict[str, Any]], expected: bool
) -> None:
    """Explicit zero-row siblings allow retries only when a child failed."""
    from superset.mcp_service.result_status import no_usable_results

    assert no_usable_results(children) is expected
