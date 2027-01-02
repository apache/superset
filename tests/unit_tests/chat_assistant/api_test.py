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
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from superset.chat_assistant.api import build_mcp_token, ChatAssistantTokenError

NOW = 1_800_000_000


def test_hs256_token_binds_user_audience_and_expiry() -> None:
    config = {"MCP_JWT_SECRET": "s3cret", "MCP_JWT_AUDIENCE": "superset-mcp"}
    result = build_mcp_token("alice", config, NOW)
    claims = jwt.decode(
        result["token"],
        "s3cret",
        algorithms=["HS256"],
        audience="superset-mcp",
        options={"verify_exp": False, "verify_nbf": False, "verify_iat": False},
    )
    assert claims["sub"] == "alice"
    assert claims["preferred_username"] == "alice"
    assert claims["exp"] == NOW + 600
    assert result["expires_at"] == NOW + 600


def test_ttl_is_clamped() -> None:
    config = {
        "MCP_JWT_SECRET": "s",
        "MCP_JWT_AUDIENCE": "a",
        "BUILTIN_CHAT_ASSISTANT": {"mcp_token_ttl": 86400},
    }
    assert build_mcp_token("bob", config, NOW)["expires_at"] == NOW + 900


def test_rs256_preferred_over_shared_secret() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    config = {
        "BUILTIN_CHAT_ASSISTANT_MCP_JWT_PRIVATE_KEY": pem,
        "MCP_JWT_SECRET": "unused",
        "MCP_JWT_AUDIENCE": "aud",
        "MCP_JWT_ISSUER": "superset",
    }
    token = build_mcp_token("carol", config, NOW)["token"]
    assert jwt.get_unverified_header(token)["alg"] == "RS256"
    claims = jwt.decode(
        token,
        key.public_key(),
        algorithms=["RS256"],
        audience="aud",
        issuer="superset",
        options={"verify_exp": False, "verify_nbf": False, "verify_iat": False},
    )
    assert claims["sub"] == "carol"


@pytest.mark.parametrize(
    "config",
    [
        {"MCP_JWT_SECRET": "s"},
        {"MCP_JWT_AUDIENCE": "a"},
    ],
)
def test_misconfigured(config: dict[str, str]) -> None:
    with pytest.raises(ChatAssistantTokenError):
        build_mcp_token("dave", config, NOW)
