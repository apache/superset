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
"""Tests for the ``python -m superset.mcp_service`` entrypoint's non-stdio path.

Network transports (streamable-http, sse, ...) must install the same auth
provider as the supported CLI path (``superset mcp run`` -> server.run_server()
-> _create_auth_provider()) instead of starting with no verifier at all.
"""

import logging
from unittest.mock import MagicMock, patch

import fastmcp
import pytest
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from starlette.middleware import Middleware
from starlette.testclient import TestClient


def _network_middleware(
    transport: str,
    monkeypatch: pytest.MonkeyPatch,
) -> list[Middleware]:
    """Capture the middleware passed to FastMCP without starting a listener."""
    monkeypatch.setenv("FASTMCP_TRANSPORT", transport)

    from superset.mcp_service import __main__ as main_module

    flask_app = MagicMock()
    auth_provider = object()
    mcp_instance = MagicMock()

    with (
        patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=flask_app,
        ),
        patch(
            "superset.mcp_service.server._create_auth_provider",
            return_value=auth_provider,
        ) as mock_create_auth_provider,
        patch.object(
            main_module, "init_fastmcp_server", return_value=mcp_instance
        ) as mock_init,
        patch.object(main_module, "_add_default_middlewares"),
        patch.object(main_module.mcp, "run") as mock_run,
    ):
        main_module.main()

    mock_create_auth_provider.assert_called_once_with(flask_app)
    mock_init.assert_called_once_with(auth=auth_provider)
    mock_run.assert_called_once()
    kwargs = mock_run.call_args.kwargs
    assert kwargs["transport"] == transport
    return kwargs["middleware"]


@pytest.mark.parametrize("transport", ["streamable-http", "http", "sse"])
def test_main_installs_auth_and_trailing_slash_middleware(
    transport: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every network transport must install auth and normalize paths before routing."""
    from superset.mcp_service.jwt_verifier import TrailingSlashMiddleware

    assert _network_middleware(transport, monkeypatch)[0].cls is TrailingSlashMiddleware


@pytest.mark.parametrize(
    ("sse_path", "message_path"), [("/sse", "/messages/"), ("/api/sse/", "/api/post")]
)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_sse_slash_variants_reach_auth(
    monkeypatch: pytest.MonkeyPatch, sse_path: str, message_path: str, method: str
) -> None:
    """Both forms must reach the protected route without opening a long-lived stream."""
    monkeypatch.setattr(fastmcp.settings, "sse_path", sse_path)
    monkeypatch.setattr(fastmcp.settings, "message_path", message_path)
    middleware = _network_middleware("sse", monkeypatch)
    server = FastMCP("test", auth=StaticTokenVerifier(tokens={}))
    app = server.http_app(transport="sse", middleware=middleware)
    path = (sse_path if method == "GET" else message_path).rstrip("/")
    with TestClient(app) as client:
        for variant in (path, path + "/"):
            response = client.request(method, variant, follow_redirects=False)
            assert response.status_code == 401
            assert "location" not in response.headers


def test_main_propagates_auth_config_error_for_network_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A verifier-construction failure must abort startup, not fall through to
    an unauthenticated server.

    Before the fix, the non-stdio branch never called _create_auth_provider
    at all, so MCP_AUTH_ENABLED was silently discarded by this entrypoint.
    """
    monkeypatch.setenv("FASTMCP_TRANSPORT", "streamable-http")

    from superset.mcp_service import __main__ as main_module
    from superset.mcp_service.mcp_config import MCPAuthConfigError

    flask_app = MagicMock()

    with (
        patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=flask_app,
        ),
        patch(
            "superset.mcp_service.server._create_auth_provider",
            side_effect=MCPAuthConfigError("bad auth config"),
        ),
        patch.object(main_module, "init_fastmcp_server") as mock_init,
        patch.object(main_module, "_add_default_middlewares"),
        patch.object(main_module.mcp, "run") as mock_run,
    ):
        with pytest.raises(MCPAuthConfigError):
            main_module.main()

    mock_init.assert_not_called()
    mock_run.assert_not_called()


def test_add_default_middlewares_installs_response_caching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_add_default_middlewares`` must install response caching when
    configured, matching ``run_server()``'s default (non-factory) path --
    otherwise MCP_CACHE_CONFIG has no effect for this entrypoint's transports.
    """
    # Without a transport, importing the module redirects click.echo and
    # click.secho to stderr for the rest of the test process.
    monkeypatch.setenv("FASTMCP_TRANSPORT", "sse")

    from superset.mcp_service import __main__ as main_module

    caching_middleware = object()

    with (
        patch.object(
            main_module, "build_middleware_list", return_value=[]
        ) as mock_build_middleware_list,
        patch.object(
            main_module, "create_response_size_guard_middleware", return_value=None
        ),
        patch.object(
            main_module,
            "create_response_caching_middleware",
            return_value=caching_middleware,
        ),
        patch.object(main_module.mcp, "add_middleware") as mock_add_middleware,
    ):
        main_module._add_default_middlewares(structured_output_enabled=True)

    mock_build_middleware_list.assert_called_once_with(
        structured_output_enabled=True, result_contract_enabled=False
    )
    mock_add_middleware.assert_called_once_with(caching_middleware)


@pytest.mark.parametrize("transport", ["stdio", "sse", "streamable-http"])
@pytest.mark.parametrize("enabled", [False, True])
def test_main_passes_result_contract_setting(
    monkeypatch: pytest.MonkeyPatch, transport: str, enabled: bool
) -> None:
    """Every module startup transport forwards the opt-in setting."""
    monkeypatch.setenv("FASTMCP_TRANSPORT", transport)
    from superset.mcp_service import __main__ as main_module

    flask_app = MagicMock()
    flask_app.config = {"MCP_RESULT_CONTRACT_ENABLED": enabled}
    logger = logging.getLogger("superset")
    original_level = logger.level
    original_handlers = logger.handlers[:]
    with (
        patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=flask_app,
        ),
        patch("superset.mcp_service.server._create_auth_provider"),
        # Stdio startup changes global logger levels and handlers. Keep those
        # process-wide changes out of this middleware configuration test.
        patch.object(main_module, "logging"),
        patch.object(main_module, "init_fastmcp_server"),
        patch.object(main_module, "_add_default_middlewares") as add_middlewares,
        patch.object(main_module.mcp, "run"),
    ):
        main_module.main()
    assert logger.level == original_level
    assert logger.handlers == original_handlers
    add_middlewares.assert_called_once_with(
        structured_output_enabled=False, result_contract_enabled=enabled
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_add_default_middlewares_advertises_result_contract(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """Module startup advertises only when the middleware is enabled."""
    monkeypatch.setenv("FASTMCP_TRANSPORT", "sse")
    from superset.mcp_service import __main__ as main_module

    with (
        patch.object(main_module, "build_middleware_list", return_value=[]) as build,
        patch.object(
            main_module, "create_response_size_guard_middleware", return_value=None
        ),
        patch.object(
            main_module, "create_response_caching_middleware", return_value=None
        ),
        patch(
            "superset.mcp_service.result_contract.advertise_result_contract"
        ) as advertise,
    ):
        main_module._add_default_middlewares(result_contract_enabled=enabled)
    build.assert_called_once_with(
        structured_output_enabled=False, result_contract_enabled=enabled
    )
    if enabled:
        advertise.assert_called_once_with(main_module.mcp)
    else:
        advertise.assert_not_called()
