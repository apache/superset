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
"""Settings for the built-in chat assistant, and the CSP sources it needs."""

from __future__ import annotations

import copy
from typing import Any
from urllib.parse import urlsplit

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "provider": "webllm",
    "webllm_model": "Qwen3-4B-q4f16_1-MLC",
    "webllm_model_url": None,
    "webllm_model_lib_url": None,
    "endpoint_url": None,
    "endpoint_model": None,
    "mcp_url": "/mcp",
    "confirm_writes": False,
    "mcp_token_ttl": 600,
    "extend_csp": True,
}

# Settings the browser receives. Nothing secret lives in BUILTIN_CHAT_ASSISTANT,
# but only these keys are served, so a stray key can't leak.
CLIENT_KEYS = (
    "provider",
    "webllm_model",
    "webllm_model_url",
    "webllm_model_lib_url",
    "endpoint_url",
    "endpoint_model",
    "mcp_url",
    "confirm_writes",
)

# Where WebLLM fetches prebuilt weights and model libraries when no
# self-hosted URLs are set. Weight downloads redirect to CDN subdomains.
WEBLLM_DEFAULT_SOURCES = (
    "https://huggingface.co",
    "https://*.huggingface.co",
    "https://*.hf.co",
    "https://raw.githubusercontent.com",
)


def settings(config: Any) -> dict[str, Any]:
    """``BUILTIN_CHAT_ASSISTANT`` overlaid on the defaults."""
    return {**DEFAULTS, **(config.get("BUILTIN_CHAT_ASSISTANT") or {})}


def is_enabled(config: Any) -> bool:
    return bool(settings(config)["enabled"])


def client_config(config: Any) -> dict[str, Any]:
    """The settings the chat needs in the browser. Never includes secrets."""
    current = settings(config)
    return {key: current[key] for key in CLIENT_KEYS}


def _origin(url: str | None) -> str | None:
    """``scheme://host[:port]`` of an absolute URL; None for relative ones."""
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return None


def csp_sources(config: Any) -> dict[str, list[str]]:
    """CSP sources to add, by directive, for the configured assistant."""
    current = settings(config)
    connect: list[str] = []
    if current["provider"] == "webllm":
        custom = [
            origin
            for origin in (
                _origin(current["webllm_model_url"]),
                _origin(current["webllm_model_lib_url"]),
            )
            if origin
        ]
        if not (current["webllm_model_url"] and current["webllm_model_lib_url"]):
            connect.extend(WEBLLM_DEFAULT_SOURCES)
        connect.extend(custom)
    if endpoint := _origin(current["endpoint_url"]):
        connect.append(endpoint)
    if mcp := _origin(current["mcp_url"]):
        connect.append(mcp)
    sources: dict[str, list[str]] = {"connect-src": connect}
    if current["provider"] == "webllm":
        # WebLLM compiles the model library with WebAssembly.
        sources["script-src"] = ["'wasm-unsafe-eval'"]
        sources["worker-src"] = ["'self'", "blob:"]
    return sources


def extend_talisman_config(
    talisman_config: dict[str, Any], config: Any
) -> dict[str, Any]:
    """A copy of ``talisman_config`` with the assistant's CSP sources added.

    Returns the config unchanged when the assistant is disabled, when
    ``extend_csp`` is off, or when there is no ``content_security_policy``.
    """
    current = settings(config)
    policy = (talisman_config or {}).get("content_security_policy")
    if not current["enabled"] or not current["extend_csp"] or not policy:
        return talisman_config
    result = copy.deepcopy(talisman_config)
    policy = result["content_security_policy"]
    for directive, additions in csp_sources(config).items():
        existing = policy.get(directive)
        if existing is None:
            # Without the directive the browser falls back to default-src;
            # start from that so nothing it allowed is lost.
            existing = policy.get("default-src", ["'self'"])
        values = [existing] if isinstance(existing, str) else list(existing)
        values.extend(value for value in additions if value not in values)
        policy[directive] = values
    return result
