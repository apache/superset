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

"""The MCP app must not answer a trailing-slash request with a redirect.

Starlette builds slash redirects from the request's ``Host`` header. Behind an
ingress that header names the in-cluster service, so a redirect leaks the
internal host and sends clients configured with ``/mcp/`` somewhere they
cannot reach. These tests run the real FastMCP app with the Starlette
middleware the server installs, using an internal ``Host``.
"""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import fastmcp
import pytest
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from superset.mcp_service.server import _build_starlette_middleware

INTERNAL_BASE_URL = "http://superset-mcp.ns.svc.cluster.local:5008"
FORWARDED_HEADERS = {
    "X-Forwarded-Host": "workspace.example.com",
    "X-Forwarded-Proto": "https",
}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
MCP_HEADERS = {
    **FORWARDED_HEADERS,
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
TOKEN = "test-token"  # noqa: S105


def _flask_app() -> Any:
    flask_app = MagicMock()
    flask_app.config = {"APP_NAME": "Superset"}
    return flask_app


def _client(stateless_http: bool, auth: Any | None = None) -> Iterator[TestClient]:
    mcp = FastMCP("test", auth=auth)

    @mcp.custom_route("/health", methods=["GET"])
    async def _health(_: Any) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    app = mcp.http_app(
        transport="streamable-http",
        stateless_http=stateless_http,
        middleware=_build_starlette_middleware(
            flask_app=_flask_app(), auth_provider=auth
        ),
    )
    with TestClient(app, base_url=INTERNAL_BASE_URL) as client:
        yield client


@pytest.fixture(params=[True, False], ids=["stateless", "stateful"])
def client(request: pytest.FixtureRequest) -> Iterator[TestClient]:
    yield from _client(stateless_http=request.param)


@pytest.fixture
def auth_client() -> Iterator[TestClient]:
    auth = StaticTokenVerifier(tokens={TOKEN: {"client_id": "c", "scopes": []}})
    yield from _client(stateless_http=True, auth=auth)


def _assert_no_redirect(response: Any) -> None:
    assert not 300 <= response.status_code < 400, response.headers.get("location")
    assert "location" not in response.headers


@pytest.mark.parametrize("path", ["/mcp/", "/mcp//", "/health/"])
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_trailing_slash_never_redirects(
    client: TestClient, method: str, path: str
) -> None:
    response = client.request(
        method, path, headers=FORWARDED_HEADERS, follow_redirects=False
    )
    _assert_no_redirect(response)


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_mcp_with_trailing_slash_matches_canonical_path(
    client: TestClient, method: str
) -> None:
    canonical = client.request(
        method, "/mcp", headers=FORWARDED_HEADERS, follow_redirects=False
    )
    slashed = client.request(
        method, "/mcp/", headers=FORWARDED_HEADERS, follow_redirects=False
    )
    assert slashed.status_code == canonical.status_code


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_initialize_is_served_on_both_paths(client: TestClient, path: str) -> None:
    response = client.post(
        path, json=INITIALIZE, headers=MCP_HEADERS, follow_redirects=False
    )
    assert response.status_code == 200
    assert '"serverInfo"' in response.text


def test_health_with_trailing_slash_is_not_found(client: TestClient) -> None:
    assert client.get("/health", follow_redirects=False).status_code == 200
    assert client.get("/health/", follow_redirects=False).status_code == 404


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_unauthenticated_trailing_slash_does_not_redirect(
    auth_client: TestClient, method: str
) -> None:
    canonical = auth_client.request(
        method, "/mcp", headers=FORWARDED_HEADERS, follow_redirects=False
    )
    slashed = auth_client.request(
        method, "/mcp/", headers=FORWARDED_HEADERS, follow_redirects=False
    )
    _assert_no_redirect(slashed)
    assert slashed.status_code == canonical.status_code


def test_authenticated_initialize_on_trailing_slash(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/mcp/",
        json=INITIALIZE,
        headers={**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert '"serverInfo"' in response.text


@pytest.mark.parametrize("configured_path", ["/mcp/", "/api/mcp/"])
def test_initialize_with_configured_trailing_slash(
    monkeypatch: pytest.MonkeyPatch, configured_path: str
) -> None:
    """Both request forms must reach the route registered with a slash."""
    monkeypatch.setattr(fastmcp.settings, "streamable_http_path", configured_path)
    for client in _client(stateless_http=True):
        for path in (configured_path.rstrip("/"), configured_path):
            response = client.post(
                path, json=INITIALIZE, headers=MCP_HEADERS, follow_redirects=False
            )
            assert response.status_code == 200
            assert '"serverInfo"' in response.text
