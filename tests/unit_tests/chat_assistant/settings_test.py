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
from typing import Any

from superset.chat_assistant.settings import (
    client_config,
    csp_sources,
    extend_talisman_config,
    is_enabled,
    WEBLLM_DEFAULT_SOURCES,
)

BASE_TALISMAN: dict[str, Any] = {
    "content_security_policy": {
        "default-src": ["'self'"],
        "connect-src": ["'self'", "https://api.mapbox.com"],
        "script-src": ["'self'", "'strict-dynamic'"],
        "worker-src": ["'self'", "blob:"],
    },
    "force_https": False,
}


def test_disabled_by_default() -> None:
    assert is_enabled({}) is False
    assert extend_talisman_config(BASE_TALISMAN, {}) is BASE_TALISMAN


def test_client_config_serves_known_keys_only() -> None:
    result = client_config(
        {
            "BUILTIN_CHAT_ASSISTANT": {
                "provider": "endpoint",
                "endpoint_url": "http://localhost:11434/v1",
                "endpoint_model": "some-model",
                "api_key": "must-not-leak",
                "mcp_token_ttl": 120,
            }
        }
    )
    assert result["provider"] == "endpoint"
    assert result["endpoint_url"] == "http://localhost:11434/v1"
    assert result["webllm_model"] == "Qwen3-4B-q4f16_1-MLC"
    assert result["mcp_url"] == "/mcp"
    assert result["confirm_writes"] is False
    assert "api_key" not in result
    assert "mcp_token_ttl" not in result


def test_csp_for_default_webllm() -> None:
    config = {"BUILTIN_CHAT_ASSISTANT": {"enabled": True}}
    extended = extend_talisman_config(BASE_TALISMAN, config)
    policy = extended["content_security_policy"]
    assert policy["connect-src"][:2] == ["'self'", "https://api.mapbox.com"]
    for source in WEBLLM_DEFAULT_SOURCES:
        assert source in policy["connect-src"]
    assert policy["script-src"] == ["'self'", "'strict-dynamic'", "'wasm-unsafe-eval'"]
    assert policy["worker-src"] == ["'self'", "blob:"]
    # The configured dict is not modified.
    assert (
        "'wasm-unsafe-eval'"
        not in BASE_TALISMAN["content_security_policy"]["script-src"]
    )


def test_csp_for_self_hosted_weights() -> None:
    config = {
        "BUILTIN_CHAT_ASSISTANT": {
            "enabled": True,
            "webllm_model_url": "https://models.internal.example/qwen3-4b",
            "webllm_model_lib_url": "https://models.internal.example/libs/q.wasm",
        }
    }
    connect = csp_sources(config)["connect-src"]
    assert connect == [
        "https://models.internal.example",
        "https://models.internal.example",
    ]
    policy = extend_talisman_config(BASE_TALISMAN, config)["content_security_policy"]
    assert policy["connect-src"] == [
        "'self'",
        "https://api.mapbox.com",
        "https://models.internal.example",
    ]


def test_csp_for_endpoint_provider() -> None:
    config = {
        "BUILTIN_CHAT_ASSISTANT": {
            "enabled": True,
            "provider": "endpoint",
            "endpoint_url": "https://llm.internal.example:8443/v1",
        }
    }
    sources = csp_sources(config)
    assert sources == {"connect-src": ["https://llm.internal.example:8443"]}


def test_csp_relative_urls_need_nothing() -> None:
    config = {
        "BUILTIN_CHAT_ASSISTANT": {
            "enabled": True,
            "provider": "endpoint",
            "endpoint_url": "/llm/v1",
        }
    }
    assert csp_sources(config) == {"connect-src": []}


def test_csp_can_be_left_to_the_operator() -> None:
    config = {"BUILTIN_CHAT_ASSISTANT": {"enabled": True, "extend_csp": False}}
    assert extend_talisman_config(BASE_TALISMAN, config) is BASE_TALISMAN


def test_missing_directive_starts_from_default_src() -> None:
    talisman = {"content_security_policy": {"default-src": ["'self'"]}}
    config = {"BUILTIN_CHAT_ASSISTANT": {"enabled": True}}
    policy = extend_talisman_config(talisman, config)["content_security_policy"]
    assert policy["script-src"] == ["'self'", "'wasm-unsafe-eval'"]
    assert policy["connect-src"][0] == "'self'"
