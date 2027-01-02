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
"""``MCP_REQUIRED_SCOPES`` at the HTTP transport, for every credential type.

The default auth factory wraps the JWT verifier in ``CompositeTokenVerifier``,
which inherits the JWT verifier's ``required_scopes``; without a JWT verifier
(``MCP_AUTH_ENABLED`` off) the composite takes them from config. FastMCP's
``RequireAuthMiddleware`` then checks those scopes on *every* accepted token,
whichever verifier admitted it. These tests send real requests through the
streamable-HTTP ASGI app built from the default auth factory and pin what the
docs promise: with required scopes set, a JWT that lacks them is not accepted
(401), an API key that lacks them is refused with 403, and so is every
embedded guest token, since a guest token carries no scopes. The API-key and
guest-token outcomes are the same with JWT auth on and off.
"""

import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import jwt
import pytest
from fastmcp import FastMCP
from starlette.applications import Starlette

from superset.app import SupersetApp
from superset.mcp_service.composite_token_verifier import CompositeTokenVerifier
from superset.mcp_service.mcp_config import (
    _build_composite_verifier,
    _get_required_scopes,
    create_default_mcp_auth_factory,
    MCPAuthConfigError,
)
from superset.utils import json

JWT_SECRET = "a-strong-mcp-jwt-secret-for-scope-tests"  # noqa: S105
JWT_AUDIENCE = "superset-mcp"
GUEST_SECRET = "a-strong-guest-token-secret-for-scope-tests"  # noqa: S105
GUEST_AUDIENCE = "superset-guest-scope-test"
REQUIRED = ["superset:dashboard:read"]

_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "scope-test", "version": "0"},
    },
}
_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


@pytest.fixture(autouse=True)
def isolate_config(app: SupersetApp) -> Iterator[None]:
    """Restore the module-scoped app's configuration after each test."""
    with patch.dict(app.config):
        yield


def _configure(app: SupersetApp, required_scopes: list[str]) -> None:
    app.config.update(
        {
            "MCP_AUTH_ENABLED": True,
            "MCP_AUTH_FACTORY": None,
            "MCP_DEV_USERNAME": None,
            "MCP_JWT_ALGORITHM": "HS256",
            "MCP_JWT_SECRET": JWT_SECRET,
            "MCP_JWT_PUBLIC_KEY": None,
            "MCP_JWKS_URI": None,
            "MCP_JWT_ISSUER": None,
            "MCP_JWT_AUDIENCE": JWT_AUDIENCE,
            "MCP_REQUIRED_SCOPES": required_scopes,
            "MCP_API_KEY_ENABLED": True,
            "FAB_API_KEY_PREFIXES": ["sst_"],
            "MCP_EMBEDDED_GUEST_AUTH_ENABLED": True,
            "GUEST_TOKEN_JWT_SECRET": GUEST_SECRET,
            "GUEST_TOKEN_JWT_ALGO": "HS256",
            "GUEST_TOKEN_JWT_AUDIENCE": GUEST_AUDIENCE,
        }
    )


def _mint_jwt(scopes: list[str]) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": "scope-test-user",
        "aud": JWT_AUDIENCE,
        "iat": now,
        "exp": now + 300,
    }
    if scopes:
        claims["scope"] = " ".join(scopes)
    return jwt.encode(claims, JWT_SECRET, algorithm="HS256")


def _mint_guest_token() -> str:
    now = int(time.time())
    claims = {
        "user": {"username": "embed-guest"},
        "resources": [{"type": "dashboard", "id": "abc-uuid"}],
        "rls_rules": [],
        "iat": now,
        "exp": now + 300,
        "aud": GUEST_AUDIENCE,
        "type": "guest",
    }
    return jwt.encode(claims, GUEST_SECRET, algorithm="HS256")


@contextlib.asynccontextmanager
async def _client(
    app: SupersetApp, api_key_scopes: list[str]
) -> AsyncIterator[httpx.AsyncClient]:
    """Serve a FastMCP app guarded by the default auth factory's verifier.

    API-key validation against FAB is stubbed to accept any ``sst_`` key with
    ``api_key_scopes``; guest-token verification runs for real against the
    core guest-token config, with only revocation and role lookup stubbed.
    """
    sm = app.appbuilder.sm
    with (
        patch("superset.is_feature_enabled", return_value=True),
        patch.object(sm, "_is_guest_token_revoked", return_value=False),
        patch.object(sm, "find_role", return_value=object()),
        patch.object(
            CompositeTokenVerifier,
            "_validate_api_key_sync",
            return_value=("api-key-user", list(api_key_scopes)),
        ),
    ):
        verifier = create_default_mcp_auth_factory(app)
        assert isinstance(verifier, CompositeTokenVerifier)
        server = FastMCP("required-scopes-test", auth=verifier)
        asgi_app: Starlette = server.http_app(
            transport="streamable-http", stateless_http=True
        )
        async with asgi_app.router.lifespan_context(asgi_app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=asgi_app),
                base_url="http://testserver",
            ) as client:
                yield client


async def _initialize(client: httpx.AsyncClient, bearer: str) -> httpx.Response:
    return await client.post(
        "/mcp",
        json=_INITIALIZE,
        headers={**_HEADERS, "Authorization": f"Bearer {bearer}"},
    )


def _assert_insufficient_scope(response: httpx.Response) -> None:
    assert response.status_code == 403
    assert "insufficient_scope" in response.headers.get("www-authenticate", "")


@pytest.mark.asyncio
async def test_jwt_without_required_scope_is_refused(app: SupersetApp) -> None:
    """The JWT verifier checks required scopes itself, so the token is not
    accepted at all (401) rather than refused for its scopes (403)."""
    _configure(app, REQUIRED)
    async with _client(app, api_key_scopes=[]) as client:
        refused = await _initialize(client, _mint_jwt([]))
        accepted = await _initialize(client, _mint_jwt(REQUIRED))
    assert refused.status_code == 401
    assert accepted.status_code == 200


@pytest.mark.asyncio
async def test_unscoped_api_key_is_refused_when_scopes_are_required(
    app: SupersetApp,
) -> None:
    _configure(app, REQUIRED)
    async with _client(app, api_key_scopes=[]) as client:
        _assert_insufficient_scope(await _initialize(client, "sst_unscoped_key"))


@pytest.mark.asyncio
async def test_api_key_missing_a_required_scope_is_refused(
    app: SupersetApp,
) -> None:
    """A key matching only one of two required scopes is insufficient."""
    _configure(app, ["superset:read", "superset:dashboard:read"])
    async with _client(app, api_key_scopes=["superset:dashboard:read"]) as client:
        _assert_insufficient_scope(await _initialize(client, "sst_narrow_key"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "document",
    [
        "docs/admin_docs/configuration/mcp-server.mdx",
        "superset/mcp_service/PRODUCTION.md",
        "superset/mcp_service/SECURITY.md",
    ],
)
async def test_documented_api_key_scopes(app: SupersetApp, document: str) -> None:
    """A dashboard reader can meet the example requirement using the key dialog."""
    path = Path(__file__).parents[3] / document
    match = re.search(
        r"^MCP_REQUIRED_SCOPES\s*=\s*(\[.*?\])", path.read_text(encoding="utf-8"), re.M
    )
    assert match
    required_scopes = json.loads(match.group(1))
    assert required_scopes
    _configure(app, required_scopes)
    async with _client(app, api_key_scopes=["superset:dashboard:read"]) as client:
        response = await _initialize(client, "sst_scoped_key")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_guest_token_is_refused_when_scopes_are_required(
    app: SupersetApp,
) -> None:
    _configure(app, REQUIRED)
    async with _client(app, api_key_scopes=[]) as client:
        _assert_insufficient_scope(await _initialize(client, _mint_guest_token()))


@pytest.mark.asyncio
@pytest.mark.parametrize("jwt_enabled", [True, False])
async def test_without_required_scopes_unscoped_credentials_are_accepted(
    app: SupersetApp, jwt_enabled: bool
) -> None:
    """An empty requirement leaves both credentials usable in either mode."""
    _configure(app, [])
    app.config["MCP_AUTH_ENABLED"] = jwt_enabled
    async with _client(app, api_key_scopes=[]) as client:
        api_key = await _initialize(client, "sst_unscoped_key")
        guest = await _initialize(client, _mint_guest_token())
    assert api_key.status_code == 200
    assert guest.status_code == 200


@pytest.mark.asyncio
async def test_unscoped_api_key_is_refused_without_jwt_auth(
    app: SupersetApp,
) -> None:
    """With MCP_AUTH_ENABLED off the composite verifier takes the required
    scopes from config, so an unscoped key is refused as it is with JWT auth."""
    _configure(app, REQUIRED)
    app.config["MCP_AUTH_ENABLED"] = False
    async with _client(app, api_key_scopes=[]) as client:
        _assert_insufficient_scope(await _initialize(client, "sst_unscoped_key"))


@pytest.mark.asyncio
async def test_api_key_missing_a_required_scope_is_refused_without_jwt_auth(
    app: SupersetApp,
) -> None:
    _configure(app, ["superset:read", "superset:dashboard:read"])
    app.config["MCP_AUTH_ENABLED"] = False
    async with _client(app, api_key_scopes=["superset:dashboard:read"]) as client:
        _assert_insufficient_scope(await _initialize(client, "sst_narrow_key"))


@pytest.mark.asyncio
async def test_api_key_with_required_scopes_is_accepted_without_jwt_auth(
    app: SupersetApp,
) -> None:
    _configure(app, REQUIRED)
    app.config["MCP_AUTH_ENABLED"] = False
    async with _client(
        app, api_key_scopes=[*REQUIRED, "superset:chart:read"]
    ) as client:
        response = await _initialize(client, "sst_scoped_key")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_guest_token_is_refused_without_jwt_auth_when_scopes_are_required(
    app: SupersetApp,
) -> None:
    """Guest tokens carry no scopes, so they are refused in this mode too."""
    _configure(app, REQUIRED)
    app.config["MCP_AUTH_ENABLED"] = False
    async with _client(app, api_key_scopes=[]) as client:
        _assert_insufficient_scope(await _initialize(client, _mint_guest_token()))


@pytest.mark.asyncio
async def test_jwt_is_not_accepted_without_jwt_auth(app: SupersetApp) -> None:
    """Required scopes from config don't add a JWT path: with no JWT verifier
    a JWT carrying the required scopes is still not accepted."""
    _configure(app, REQUIRED)
    app.config["MCP_AUTH_ENABLED"] = False
    async with _client(app, api_key_scopes=[]) as client:
        response = await _initialize(client, _mint_jwt(REQUIRED))
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_string_required_scopes_mean_the_same_without_jwt_auth(
    app: SupersetApp,
) -> None:
    """A comma-separated string is split the way the JWT verifier splits it."""
    _configure(app, [])
    app.config.update(
        MCP_AUTH_ENABLED=False,
        MCP_REQUIRED_SCOPES="superset:read, superset:dashboard:read",
    )
    async with _client(
        app, api_key_scopes=["superset:read", "superset:dashboard:read"]
    ) as client:
        accepted = await _initialize(client, "sst_both_scopes")
    async with _client(app, api_key_scopes=["superset:read"]) as client:
        refused = await _initialize(client, "sst_one_scope")
    assert accepted.status_code == 200
    _assert_insufficient_scope(refused)


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        (None, []),
        ([], []),
        ("", []),
        (["superset:read"], ["superset:read"]),
        ([" superset:read ", ""], ["superset:read"]),
        (
            ("superset:read", "superset:chart:read"),
            ["superset:read", "superset:chart:read"],
        ),
        ({"b", "a"}, ["a", "b"]),
        (frozenset({"a"}), ["a"]),
        ((" superset:read ", ""), ["superset:read"]),
        ("superset:read superset:chart:read", ["superset:read", "superset:chart:read"]),
        ('["superset:read"]', ["superset:read"]),
    ],
)
def test_get_required_scopes_parses_the_setting(
    app: SupersetApp, configured: Any, expected: list[str]
) -> None:
    app.config["MCP_REQUIRED_SCOPES"] = configured
    assert _get_required_scopes(app) == expected


def test_get_required_scopes_defaults_to_none_required(app: SupersetApp) -> None:
    app.config.pop("MCP_REQUIRED_SCOPES", None)
    assert _get_required_scopes(app) == []


@pytest.mark.parametrize("configured", [5, True, {"superset:read": True}, object()])
def test_malformed_required_scopes_refuse_startup_without_jwt_auth(
    app: SupersetApp, configured: Any
) -> None:
    """A value that is not a string or a collection of scopes must not start
    a server that checks no scopes."""
    _configure(app, [])
    app.config.update(MCP_AUTH_ENABLED=False, MCP_REQUIRED_SCOPES=configured)
    with (
        patch("superset.is_feature_enabled", return_value=True),
        pytest.raises(MCPAuthConfigError, match="MCP_REQUIRED_SCOPES"),
    ):
        create_default_mcp_auth_factory(app)


def _startup_warnings(app: SupersetApp, caplog: pytest.LogCaptureFixture) -> list[str]:
    with (
        caplog.at_level(logging.WARNING, logger="superset.mcp_service.mcp_config"),
        patch("superset.is_feature_enabled", return_value=True),
    ):
        create_default_mcp_auth_factory(app)
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "superset.mcp_service.mcp_config"
    ]


def test_startup_warning_says_unscoped_api_keys_are_refused(
    app: SupersetApp, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(app, REQUIRED)
    app.config["MCP_EMBEDDED_GUEST_AUTH_ENABLED"] = False
    warnings = _startup_warnings(app, caplog)
    scope_warnings = [w for w in warnings if "MCP_REQUIRED_SCOPES" in w]
    assert scope_warnings
    assert not any("RBAC-only" in w for w in scope_warnings)
    assert any("API key" in w and "403" in w for w in scope_warnings)
    assert not any("guest" in w.lower() for w in scope_warnings)


def test_startup_warning_says_guest_tokens_are_refused(
    app: SupersetApp, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(app, REQUIRED)
    app.config["MCP_API_KEY_ENABLED"] = False
    warnings = [w for w in _startup_warnings(app, caplog) if "MCP_REQUIRED_SCOPES" in w]
    assert len(warnings) == 1
    assert "guest" in warnings[0].lower()
    assert "403" in warnings[0]
    assert "API key" not in warnings[0]


def test_both_scope_warnings_with_inherited_api_key_auth(
    app: SupersetApp, caplog: pytest.LogCaptureFixture
) -> None:
    """FAB-inherited key auth and guest auth must each produce a warning."""
    _configure(app, REQUIRED)
    app.config.update(MCP_API_KEY_ENABLED=None, FAB_API_KEY_ENABLED=True)
    warnings = [w for w in _startup_warnings(app, caplog) if "MCP_REQUIRED_SCOPES" in w]
    assert len(warnings) == 2
    assert all("403" in w and REQUIRED[0] in w for w in warnings)
    assert any("API key" in w for w in warnings)
    assert any("guest" in w for w in warnings)


def test_no_required_scopes_warning_without_required_scopes(
    app: SupersetApp, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(app, [])
    warnings = _startup_warnings(app, caplog)
    assert not any("MCP_REQUIRED_SCOPES" in w for w in warnings)


def test_required_scopes_without_jwt_auth_warn_they_are_enforced(
    app: SupersetApp, caplog: pytest.LogCaptureFixture
) -> None:
    """Without JWT auth the startup log says the same as with it: API keys
    need the scopes and guest tokens are refused."""
    _configure(app, REQUIRED)
    app.config["MCP_AUTH_ENABLED"] = False
    warnings = [w for w in _startup_warnings(app, caplog) if "MCP_REQUIRED_SCOPES" in w]
    assert len(warnings) == 2
    assert all("403" in w and REQUIRED[0] in w for w in warnings)
    assert not any("not enforced" in w for w in warnings)
    assert any("API key" in w for w in warnings)
    assert any("guest" in w for w in warnings)


def test_no_required_scopes_warning_without_jwt_auth_or_required_scopes(
    app: SupersetApp, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(app, [])
    app.config["MCP_AUTH_ENABLED"] = False
    warnings = _startup_warnings(app, caplog)
    assert not any("MCP_REQUIRED_SCOPES" in w for w in warnings)


def test_no_required_scopes_warning_when_only_jwt_auth_is_enabled(
    app: SupersetApp, caplog: pytest.LogCaptureFixture
) -> None:
    """With neither API-key nor guest auth enabled there is nothing to warn about."""
    _configure(app, REQUIRED)
    app.config.update(MCP_API_KEY_ENABLED=False, MCP_EMBEDDED_GUEST_AUTH_ENABLED=False)
    warnings = _startup_warnings(app, caplog)
    assert not any("MCP_REQUIRED_SCOPES" in w for w in warnings)


def test_a_jwt_verifier_without_required_scopes_keeps_the_composite_unscoped(
    app: SupersetApp, caplog: pytest.LogCaptureFixture
) -> None:
    """With a JWT verifier the composite follows that verifier, not config, so
    API keys are never held to scopes the JWT path does not check."""
    app.config["MCP_REQUIRED_SCOPES"] = list(REQUIRED)
    with caplog.at_level(logging.WARNING, logger="superset.mcp_service.mcp_config"):
        verifier = _build_composite_verifier(app, object())
    assert verifier.required_scopes == []
    assert not any("MCP_REQUIRED_SCOPES" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("document", ["SECURITY.md", "ARCHITECTURE.md"])
async def test_documented_jwt_scopes(app: SupersetApp, document: str) -> None:
    """Verify the scope claims in the documented JWT payloads with fresh tokens."""
    _configure(app, REQUIRED)
    app.config.update(MCP_API_KEY_ENABLED=False, MCP_EMBEDDED_GUEST_AUTH_ENABLED=False)
    verifier = create_default_mcp_auth_factory(app)
    assert verifier is not None
    path = Path(__file__).parents[3] / "superset" / "mcp_service" / document
    blocks = re.findall(r"```json\s+(.*?)```", path.read_text(encoding="utf-8"), re.S)
    examples = [json.loads(block) for block in blocks if '"sub"' in block]
    assert examples
    for claims in examples:
        claims["exp"] = int(time.time()) + 300
        token = jwt.encode(claims, JWT_SECRET, algorithm="HS256")
        verified = await verifier.verify_token(token)
        assert verified is not None
        assert set(REQUIRED).issubset(verified.scopes)
        assert set(verified.scopes) <= {*REQUIRED, "superset:chart:write"}


@pytest.mark.asyncio
async def test_required_provider_scope_refuses_api_keys_even_when_ignored(
    app: SupersetApp,
) -> None:
    """A required identity-provider scope refuses every API key, and listing it
    in MCP_IGNORED_SCOPES (a per-tool check only) does not change that."""
    _configure(app, ["openid"])
    app.config["MCP_IGNORED_SCOPES"] = {"openid"}
    async with _client(app, api_key_scopes=["superset:dashboard:read"]) as client:
        _assert_insufficient_scope(await _initialize(client, "sst_dashboard_key"))


def test_documentation_scopes_the_gate_to_http_and_states_the_key_limit() -> None:
    """The docs name the HTTP transports as the scope gate, exclude stdio, and
    say API keys store only ``superset:`` scopes."""
    root = Path(__file__).parents[3]
    security = (root / "superset/mcp_service/SECURITY.md").read_text(encoding="utf-8")
    assert "The stdio entry point runs without an auth provider" in security
    assert re.search(r"Streamable HTTP and SSE", security)
    admin = (root / "docs/admin_docs/configuration/mcp-server.mdx").read_text(
        encoding="utf-8"
    )
    assert "API keys can only store `superset:` scopes" in admin
    assert "even if you also list that scope in `MCP_IGNORED_SCOPES`" in " ".join(
        admin.split()
    )
