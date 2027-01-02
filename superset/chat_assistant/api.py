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
"""REST endpoints for the built-in chat assistant.

The MCP service only accepts ``Authorization: Bearer`` credentials and never
reads the Superset session cookie. The chat runs in the browser, so it asks
this API for a token bound to the current user, valid for a few minutes, and
sends it to a same-origin ``/mcp`` route. Every tool call then runs as that
user, with their roles and row-level security.

Signing: RS256 with ``BUILTIN_CHAT_ASSISTANT_MCP_JWT_PRIVATE_KEY`` when set
(the MCP service holds only the public key, ``MCP_JWT_PUBLIC_KEY``), otherwise
HS256 with the shared ``MCP_JWT_SECRET``. The audience is ``MCP_JWT_AUDIENCE``.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import jwt
from flask import current_app, g
from flask.wrappers import Response
from flask_appbuilder.api import expose, protect, safe

from superset.chat_assistant.settings import client_config, settings
from superset.extensions import security_manager
from superset.views.base_api import BaseSupersetApi

MIN_TTL_SECONDS = 60
MAX_TTL_SECONDS = 15 * 60


class ChatAssistantTokenError(Exception):
    """The deployment isn't configured to mint MCP tokens."""


def build_mcp_token(username: str, config: dict[str, Any], now: int) -> dict[str, Any]:
    """Return ``{"token", "expires_at"}`` for ``username``.

    Raises ``ChatAssistantTokenError`` when no signing key or audience is set.
    """
    audience = config.get("MCP_JWT_AUDIENCE")
    if not audience:
        raise ChatAssistantTokenError("MCP_JWT_AUDIENCE is not configured")
    ttl = int(settings(config)["mcp_token_ttl"])
    ttl = max(MIN_TTL_SECONDS, min(ttl, MAX_TTL_SECONDS))
    if private_key := config.get("BUILTIN_CHAT_ASSISTANT_MCP_JWT_PRIVATE_KEY"):
        key, algorithm = private_key, "RS256"
    elif secret := config.get("MCP_JWT_SECRET"):
        key, algorithm = secret, "HS256"
    else:
        raise ChatAssistantTokenError("no MCP signing key is configured")
    claims: dict[str, Any] = {
        "sub": username,
        "preferred_username": username,
        "aud": audience,
        "iat": now,
        "nbf": now,
        "exp": now + ttl,
        "jti": uuid.uuid4().hex,
        "azp": "superset-chat-assistant",
    }
    if isinstance(issuer := config.get("MCP_JWT_ISSUER"), str) and issuer:
        claims["iss"] = issuer
    return {
        "token": jwt.encode(claims, key, algorithm=algorithm),
        "expires_at": now + ttl,
    }


class ChatAssistantRestApi(BaseSupersetApi):
    """Client settings and short-lived MCP tokens for the chat assistant."""

    allow_browser_login = True
    resource_name = "chat_assistant"
    class_permission_name = "ChatAssistant"
    method_permission_name = {"mcp_token": "read", "config": "read"}
    openapi_spec_tag = "Chat Assistant"

    @expose("/config/", methods=("GET",))
    @protect()
    @safe
    def config(self) -> Response:
        """The chat assistant's client settings.
        ---
        get:
          summary: The chat assistant's client settings
          responses:
            200:
              description: Provider, model and MCP route settings
            403:
              $ref: '#/components/responses/403'
        """
        if security_manager.is_guest_user():
            return self.response(403, message="Not available to guest users")
        return self.response(200, result=client_config(current_app.config))

    @expose("/mcp_token/", methods=("POST",))
    @protect()
    @safe
    def mcp_token(self) -> Response:
        """Mint a short-lived MCP token for the current user.
        ---
        post:
          summary: Mint a short-lived MCP token for the current user
          responses:
            200:
              description: The token and its expiry (epoch seconds)
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        if security_manager.is_guest_user():
            return self.response(403, message="Not available to guest users")
        username = getattr(getattr(g, "user", None), "username", None)
        if not username:
            return self.response(403, message="No user")
        try:
            payload = build_mcp_token(username, current_app.config, int(time.time()))
        except ChatAssistantTokenError as ex:
            return self.response(500, message=str(ex))
        return self.response(200, **payload)
