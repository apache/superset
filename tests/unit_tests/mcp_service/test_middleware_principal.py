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

"""Transport regressions for errors before MCP principal resolution."""

from unittest.mock import patch

import pytest
from fastmcp import FastMCP
from fastmcp.client import Client

from superset.commands.exceptions import CommandInvalidError
from superset.mcp_service.middleware import GlobalErrorHandlerMiddleware


@pytest.mark.asyncio
@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
async def test_middleware_redacts_error_without_auth_hook(is_async: bool) -> None:
    """An absent principal must fail closed for tools without an auth hook."""
    import asyncio
    import contextvars

    from flask import has_app_context

    from superset.mcp_service.auth import _mcp_guest_var
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    error = CommandInvalidError("Invalid dataset definition")
    tool_calls: list[bool] = []

    def fail() -> str:
        """Raise host guidance without ever resolving the caller's identity."""
        assert not has_app_context()
        assert _mcp_guest_var not in contextvars.copy_context()
        tool_calls.append(True)
        raise error

    async def async_fail() -> str:
        """Exercise an unwrapped async tool as well as a sync tool."""
        return fail()

    mcp = FastMCP("absent principal error regression")
    mcp.add_middleware(GlobalErrorHandlerMiddleware())
    mcp.tool(async_fail if is_async else fail, name="fail")

    async def call_without_principal() -> None:
        """Use a fresh transport context with no principal key, not a None value."""
        assert not has_app_context()
        assert _mcp_guest_var not in contextvars.copy_context()
        async with Client(mcp) as client:
            result = await client.call_tool("fail", {}, raise_on_error=False)
        assert result.is_error
        text = " ".join(block.text for block in result.content if block.type == "text")
        assert str(error) not in text
        assert str(GENERIC_ERROR_MESSAGE) in text

    with (
        patch("superset.is_feature_enabled", return_value=True) as feature_enabled,
        patch("superset.mcp_service.middleware.event_logger"),
    ):
        await asyncio.create_task(
            call_without_principal(), context=contextvars.Context()
        )
    assert tool_calls == [True]
    feature_enabled.assert_called_with("EMBEDDED_SUPERSET")
