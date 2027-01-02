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
Unit tests for LoggingMiddleware on_call_tool() and on_message() methods.

Tests verify that:
- on_call_tool() captures duration_ms and success status
- on_call_tool() resolves call_tool proxy to actual tool name (mcp_tool)
- on_call_tool() captures error_type on failure
- on_message() logs non-tool messages without duration
- _extract_context_info() extracts entity IDs from params
"""

from functools import partial
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp import types as mt
from sqlalchemy.exc import OperationalError

from superset.mcp_service.auth import _mcp_user_id_var
from superset.mcp_service.middleware import LoggingMiddleware


def _make_context(
    method: str = "tools/call",
    name: str = "list_charts",
    params: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
):
    """Create a mock MiddlewareContext."""
    ctx = MagicMock()
    ctx.method = method
    message = MagicMock()
    message.name = name
    message.arguments = params or {}
    ctx.message = message
    if metadata is not None:
        ctx.metadata = metadata
    else:
        ctx.metadata = None
    ctx.session = None
    return ctx


class TestLoggingMiddlewareOnCallTool:
    """Tests for LoggingMiddleware.on_call_tool()."""

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_logs_duration_and_success(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_call_tool records duration_ms and success=True on normal return."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        call_next = AsyncMock(return_value="tool_result")

        result = await middleware.on_call_tool(ctx, call_next)

        assert result == "tool_result"
        call_next.assert_awaited_once_with(ctx)

        # Verify event_logger.log was called with duration_ms and success
        mock_event_logger.log.assert_called_once()
        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["action"] == "mcp_tool_call"
        assert call_kwargs["user_id"] == 42
        assert isinstance(call_kwargs["duration_ms"], int)
        assert call_kwargs["duration_ms"] >= 0
        assert call_kwargs["curated_payload"]["success"] is True
        assert call_kwargs["curated_payload"]["tool"] == "list_charts"

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_logs_failure_on_exception(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_call_tool records success=False and error_type when tool raises."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="execute_sql")
        call_next = AsyncMock(side_effect=ValueError("boom"))

        with pytest.raises(ValueError, match="boom"):
            await middleware.on_call_tool(ctx, call_next)

        # Verify event_logger.log was still called (in the finally block)
        mock_event_logger.log.assert_called_once()
        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["curated_payload"]["success"] is False
        assert call_kwargs["curated_payload"]["error_type"] == "ValueError"
        assert call_kwargs["duration_ms"] >= 0

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_preserves_returned_error_result(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """An error returned as a result keeps isError and is logged as failed.

        The tool-search call_tool proxy forwards a call whose inner middleware
        chain has already converted the exception into an error result, so
        the outer chain receives a returned result rather than an exception.
        """
        middleware = LoggingMiddleware()
        ctx = _make_context(name="call_tool", params={"name": "create_theme"})
        error_result = ToolResult(
            content=[mt.TextContent(type="text", text="Error: Permission denied")],
            is_error=True,
        )
        call_next = AsyncMock(return_value=error_result)

        result = await middleware.on_call_tool(ctx, call_next)

        assert result.is_error is True
        assert result.content == error_result.content
        assert result.meta is not None
        assert "mcp_call_id" in result.meta
        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["curated_payload"]["success"] is False
        assert call_kwargs["curated_payload"]["tool"] == "call_tool"

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_logs_failure_on_tool_error(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_call_tool records success=False when GlobalErrorHandler raises ToolError.

        This simulates the real middleware chain: GlobalErrorHandler catches
        tool exceptions and re-raises them as ToolError. Since LoggingMiddleware
        sits between GlobalErrorHandler and ToolResultCompatibility, it
        catches the ToolError directly.
        """
        middleware = LoggingMiddleware()
        ctx = _make_context(name="get_chart_info")
        call_next = AsyncMock(side_effect=ToolError("Chart 999999 not found"))

        with pytest.raises(ToolError, match="Chart 999999 not found"):
            await middleware.on_call_tool(ctx, call_next)

        mock_event_logger.log.assert_called_once()
        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["curated_payload"]["success"] is False
        assert call_kwargs["curated_payload"]["tool"] == "get_chart_info"
        assert call_kwargs["duration_ms"] >= 0

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_includes_mcp_call_id_in_curated_payload(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_call_tool adds mcp_call_id to curated_payload."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        call_next = AsyncMock(return_value="tool_result")

        await middleware.on_call_tool(ctx, call_next)

        call_kwargs = mock_event_logger.log.call_args[1]
        mcp_call_id = call_kwargs["curated_payload"]["mcp_call_id"]
        assert isinstance(mcp_call_id, str)
        assert len(mcp_call_id) == 32

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_injects_mcp_call_id_into_tool_result_meta(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_call_tool injects mcp_call_id into ToolResult.meta."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        original_result = ToolResult(content=[mt.TextContent(type="text", text="ok")])
        call_next = AsyncMock(return_value=original_result)

        result = await middleware.on_call_tool(ctx, call_next)

        assert isinstance(result, ToolResult)
        assert "mcp_call_id" in result.meta
        assert len(result.meta["mcp_call_id"]) == 32

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_preserves_existing_meta(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_call_tool merges mcp_call_id with existing ToolResult.meta."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        original_result = ToolResult(
            content=[mt.TextContent(type="text", text="ok")],
            meta={"existing_key": "existing_value"},
        )
        call_next = AsyncMock(return_value=original_result)

        result = await middleware.on_call_tool(ctx, call_next)

        assert result.meta["existing_key"] == "existing_value"
        assert "mcp_call_id" in result.meta

    @pytest.mark.parametrize("is_error", [False, True])
    @pytest.mark.asyncio
    async def test_call_id_reuses_payload_without_mutating_cached_result(
        self, is_error: bool
    ) -> None:
        cached = ToolResult(
            structured_content={"rows": [{"n": 1}], "_response_truncated": True},
            meta={"existing": 42, "mcp_call_id": "previous"},
            is_error=is_error,
        )
        call_next = AsyncMock(return_value=cached)
        middleware = LoggingMiddleware()
        context = _make_context(name="execute_sql")
        with patch("superset.mcp_service.middleware.event_logger") as audit:
            first = await middleware.on_call_tool(context, call_next)
            second = await middleware.on_call_tool(context, call_next)

        assert cached.meta == {"existing": 42, "mcp_call_id": "previous"}
        assert first.meta["mcp_call_id"] != second.meta["mcp_call_id"]
        for result, event in zip(
            (first, second), audit.log.call_args_list, strict=True
        ):
            payload = event.kwargs["curated_payload"]
            assert result.meta == {
                "existing": 42,
                "mcp_call_id": payload["mcp_call_id"],
            }
            assert result.structured_content is cached.structured_content
            assert result.content is cached.content
            assert result.is_error is is_error
            assert payload["success"] is not is_error

    def test_unrelated_rows_do_not_require_decoding_the_response(self) -> None:
        result = ToolResult(content='{"rows":[{"value":"example"}]}')
        middleware = LoggingMiddleware()
        with patch("superset.utils.json.loads") as loads:
            assert not middleware._is_error_response(result)
            assert middleware._extract_output_ids(result) == (None, None)
            loads.assert_not_called()

    def test_escaped_audit_keys_still_use_the_first_text_block(self) -> None:
        result = ToolResult(
            content=r'{"\u0065rror_type":"failed","ch\u0061rt_id":42}',
            structured_content={"error_type": None, "chart_id": 7},
        )
        middleware = LoggingMiddleware()
        assert middleware._is_error_response(result)
        assert middleware._extract_error_type_from_response(result) == "failed"
        assert middleware._extract_output_ids(result) == (None, 42)

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_extracts_entity_ids(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_call_tool extracts dashboard_id, chart_id, dataset_id from params."""
        middleware = LoggingMiddleware()
        ctx = _make_context(
            name="get_chart_info",
            params={
                "dashboard_id": 10,
                "chart_id": 20,
                "dataset_id": 30,
            },
        )
        call_next = AsyncMock(return_value="ok")

        await middleware.on_call_tool(ctx, call_next)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["dashboard_id"] == 10
        assert call_kwargs["slice_id"] == 20
        assert call_kwargs["curated_payload"]["dataset_id"] == 30

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_extracts_chart_id_from_response(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """generate_chart takes no chart_id as input, so on a successful
        create the new chart's ID must be pulled from the response body
        instead -- otherwise every retry logs slice_id=None and a
        successful attempt can't be told apart from the failed ones.
        """
        middleware = LoggingMiddleware()
        ctx = _make_context(name="generate_chart", params={"dataset_id": 5})
        response_text = (
            '{"success": true, "chart": {"id": 123, "slice_name": "My Chart"}}'
        )
        original_result = ToolResult(
            content=[mt.TextContent(type="text", text=response_text)]
        )
        call_next = AsyncMock(return_value=original_result)

        await middleware.on_call_tool(ctx, call_next)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["slice_id"] == 123
        assert call_kwargs["curated_payload"]["slice_id"] == 123
        assert call_kwargs["curated_payload"]["success"] is True

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_extracts_dashboard_id_from_response(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """generate_dashboard likewise creates an ID that only appears in
        the response, not the input params."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="generate_dashboard", params={"chart_ids": [1, 2]})
        response_text = '{"success": true, "dashboard": {"id": 456}}'
        original_result = ToolResult(
            content=[mt.TextContent(type="text", text=response_text)]
        )
        call_next = AsyncMock(return_value=original_result)

        await middleware.on_call_tool(ctx, call_next)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["dashboard_id"] == 456
        assert call_kwargs["curated_payload"]["dashboard_id"] == 456

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_does_not_extract_id_on_failed_response(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """A failed create (error schema response, no exception raised)
        must not report a chart_id -- nothing was actually persisted."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="generate_chart", params={"dataset_id": 5})
        response_text = (
            '{"success": false, "chart": null, '
            '"error": "invalid dataset", "error_type": "validation_error"}'
        )
        original_result = ToolResult(
            content=[mt.TextContent(type="text", text=response_text)]
        )
        call_next = AsyncMock(return_value=original_result)

        await middleware.on_call_tool(ctx, call_next)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["curated_payload"]["success"] is False
        assert call_kwargs["slice_id"] is None

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_prefers_input_slice_id_over_response(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """When chart_id is already known from input params (e.g.
        update_chart), the response body must not override it."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="update_chart", params={"chart_id": 111})
        response_text = '{"success": true, "chart": {"id": 999}}'
        original_result = ToolResult(
            content=[mt.TextContent(type="text", text=response_text)]
        )
        call_next = AsyncMock(return_value=original_result)

        await middleware.on_call_tool(ctx, call_next)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["slice_id"] == 111

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_logs_a_dashboard_slug_without_an_id(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """convert_dashboard_to_canvas takes a dashboard by id or slug. A slug
        in the integer dashboard_id column fails the insert on Postgres and the
        rollback loses the audit row, so the column gets None and the slug
        stays in the logged params."""
        middleware = LoggingMiddleware()
        ctx = _make_context(
            name="convert_dashboard_to_canvas",
            params={"dashboard_id": "world_health"},
        )
        response_text = '{"id": 12, "revision": 1, "report": []}'
        call_next = AsyncMock(
            return_value=ToolResult(
                content=[mt.TextContent(type="text", text=response_text)]
            )
        )

        await middleware.on_call_tool(ctx, call_next)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["dashboard_id"] is None
        assert call_kwargs["canvas_id"] == 12
        assert call_kwargs["curated_payload"]["dashboard_id"] is None
        assert call_kwargs["curated_payload"]["params"] == {
            "dashboard_id": "world_health"
        }

    @pytest.mark.parametrize(
        ("tool_name", "identifier", "response_text", "expected_canvas_id"),
        [
            # get_chart_info shares the {"request": {"identifier": ...}}
            # shape; its identifier is a chart, not a canvas.
            ("get_chart_info", 7, '{"id": 7}', None),
            ("list_canvas_versions", 7, '{"object_id": 7}', 7),
            # A uuid identifier cannot fill the integer column, so the
            # response's object_id supplies it.
            ("list_canvas_versions", "a-uuid", '{"object_id": 7}', 7),
        ],
    )
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_attributes_canvas_id_only_to_canvas_tools(
        self,
        mock_get_user_id,
        mock_event_logger,
        tool_name,
        identifier,
        response_text,
        expected_canvas_id,
    ) -> None:
        middleware = LoggingMiddleware()
        ctx = _make_context(
            name=tool_name, params={"request": {"identifier": identifier}}
        )
        call_next = AsyncMock(
            return_value=ToolResult(
                content=[mt.TextContent(type="text", text=response_text)]
            )
        )

        await middleware.on_call_tool(ctx, call_next)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["canvas_id"] == expected_canvas_id


class TestLoggingMiddlewareOnMessage:
    """Tests for LoggingMiddleware.on_message()."""

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=1)
    @pytest.mark.asyncio
    async def test_on_message_logs_without_duration(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_message logs with action=mcp_message and duration_ms=None."""
        middleware = LoggingMiddleware()
        ctx = _make_context(method="resources/read", name="instance/metadata")
        call_next = AsyncMock(return_value="resource_data")

        result = await middleware.on_message(ctx, call_next)

        assert result == "resource_data"
        call_next.assert_awaited_once_with(ctx)

        mock_event_logger.log.assert_called_once()
        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["action"] == "mcp_message"
        assert call_kwargs["duration_ms"] is None
        # on_message should NOT have success field
        assert "success" not in call_kwargs["curated_payload"]

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_no_error_type_on_success(
        self, mock_get_user_id: MagicMock, mock_event_logger: MagicMock
    ) -> None:
        """on_call_tool omits error_type from payload on success."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        call_next = AsyncMock(return_value="ok")

        await middleware.on_call_tool(ctx, call_next)

        payload = mock_event_logger.log.call_args[1]["curated_payload"]
        assert "error_type" not in payload

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_resolves_call_tool_proxy(
        self, mock_get_user_id: MagicMock, mock_event_logger: MagicMock
    ) -> None:
        """call_tool proxy is resolved to the actual tool name via mcp_tool."""
        middleware = LoggingMiddleware()
        ctx = _make_context(
            name="call_tool",
            params={"name": "list_datasets", "arguments": {"page": 1}},
        )
        call_next = AsyncMock(return_value="datasets")

        await middleware.on_call_tool(ctx, call_next)

        payload = mock_event_logger.log.call_args[1]["curated_payload"]
        assert payload["tool"] == "call_tool"
        assert payload["mcp_tool"] == "list_datasets"

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_no_mcp_tool_for_direct_calls(
        self, mock_get_user_id: MagicMock, mock_event_logger: MagicMock
    ) -> None:
        """Direct tool calls (not via proxy) omit mcp_tool from payload."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        call_next = AsyncMock(return_value="charts")

        await middleware.on_call_tool(ctx, call_next)

        payload = mock_event_logger.log.call_args[1]["curated_payload"]
        assert payload["tool"] == "list_charts"
        assert "mcp_tool" not in payload

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_proxy_failure_captures_both_fields(
        self, mock_get_user_id: MagicMock, mock_event_logger: MagicMock
    ) -> None:
        """call_tool proxy failure captures mcp_tool and error_type."""
        middleware = LoggingMiddleware()
        ctx = _make_context(
            name="call_tool",
            params={"name": "get_chart_data", "arguments": {"chart_id": 1}},
        )
        call_next = AsyncMock(side_effect=PermissionError("access denied"))

        with pytest.raises(PermissionError):
            await middleware.on_call_tool(ctx, call_next)

        payload = mock_event_logger.log.call_args[1]["curated_payload"]
        assert payload["tool"] == "call_tool"
        assert payload["mcp_tool"] == "get_chart_data"
        assert payload["success"] is False
        assert payload["error_type"] == "PermissionError"


class TestLoggingMiddlewareUserIdContextVar:
    """Tests for _mcp_user_id_var overriding the pre-call user_id snapshot.

    _extract_context_info() runs *before* call_next(), i.e. before the
    tool's auth decorator (superset/mcp_service/auth.py) has resolved a
    user, so get_user_id() there is always pre-auth (typically None).
    _setup_user_context() sets _mcp_user_id_var while running inside
    call_next(), right before the per-call app context (which g.user
    depends on) is popped. These tests simulate that by setting the
    ContextVar from within call_next(), mirroring the real auth decorator.
    """

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=None)
    @pytest.mark.asyncio
    async def test_on_call_tool_uses_contextvar_set_during_call_next(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """Logged user_id reflects auth resolved during call_next(), not
        the pre-call snapshot."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")

        async def fake_call_next(_ctx):
            _mcp_user_id_var.set(42)
            return "tool_result"

        token = _mcp_user_id_var.set(None)
        try:
            result = await middleware.on_call_tool(ctx, fake_call_next)
        finally:
            _mcp_user_id_var.reset(token)

        assert result == "tool_result"
        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["user_id"] == 42

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=7)
    @pytest.mark.asyncio
    async def test_on_call_tool_falls_back_when_contextvar_unset(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """When the call never runs _setup_user_context() (ContextVar
        stays at its default), the pre-call get_user_id() value is used
        as-is -- no regression for paths that don't set the ContextVar."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="health_check")
        call_next = AsyncMock(return_value="ok")

        token = _mcp_user_id_var.set(None)
        try:
            await middleware.on_call_tool(ctx, call_next)
        finally:
            _mcp_user_id_var.reset(token)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["user_id"] == 7

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=None)
    @pytest.mark.asyncio
    async def test_on_message_uses_contextvar_set_during_call_next(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        middleware = LoggingMiddleware()
        ctx = _make_context(method="resources/read", name="instance/metadata")

        async def fake_call_next(_ctx):
            _mcp_user_id_var.set(99)
            return "resource_data"

        token = _mcp_user_id_var.set(None)
        try:
            result = await middleware.on_message(ctx, fake_call_next)
        finally:
            _mcp_user_id_var.reset(token)

        assert result == "resource_data"
        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["user_id"] == 99

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=13)
    @pytest.mark.asyncio
    async def test_on_message_falls_back_when_contextvar_unset(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        middleware = LoggingMiddleware()
        ctx = _make_context(method="resources/read", name="instance/metadata")
        call_next = AsyncMock(return_value="resource_data")

        token = _mcp_user_id_var.set(None)
        try:
            await middleware.on_message(ctx, call_next)
        finally:
            _mcp_user_id_var.reset(token)

        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["user_id"] == 13


class TestResolveToolName:
    """Tests for LoggingMiddleware._resolve_tool_name()."""

    def test_resolves_call_tool_proxy(self) -> None:
        """Returns the real tool name when call_tool proxy is used."""
        assert (
            LoggingMiddleware._resolve_tool_name(
                "call_tool", {"name": "list_datasets", "arguments": {}}
            )
            == "list_datasets"
        )

    def test_returns_none_for_direct_tool(self) -> None:
        """Returns None for direct tool calls (not via proxy)."""
        assert LoggingMiddleware._resolve_tool_name("list_charts", {"page": 1}) is None

    def test_returns_none_when_name_missing(self) -> None:
        """Returns None when call_tool params lack 'name'."""
        assert LoggingMiddleware._resolve_tool_name("call_tool", {"foo": "bar"}) is None

    def test_returns_none_for_empty_name(self) -> None:
        """Returns None when call_tool params have empty 'name'."""
        assert LoggingMiddleware._resolve_tool_name("call_tool", {"name": ""}) is None

    def test_returns_none_for_non_string_name(self) -> None:
        """Returns None when call_tool name param is not a string."""
        assert LoggingMiddleware._resolve_tool_name("call_tool", {"name": 123}) is None

    def test_returns_none_for_search_tools(self) -> None:
        """search_tools proxy is not resolved (no underlying tool name)."""
        assert (
            LoggingMiddleware._resolve_tool_name("search_tools", {"query": "datasets"})
            is None
        )


class TestExtractContextInfo:
    """Tests for LoggingMiddleware._extract_context_info()."""

    @patch("superset.mcp_service.middleware.get_user_id", return_value=99)
    def test_extract_with_metadata_agent_id(self, mock_get_user_id) -> None:
        """Extracts agent_id from context.metadata."""
        middleware = LoggingMiddleware()
        ctx = _make_context(metadata={"agent_id": "agent-123"})

        agent_id, user_id, dashboard_id, slice_id, dataset_id, params = (
            middleware._extract_context_info(ctx)
        )

        assert agent_id == "agent-123"
        assert user_id == 99

    @patch(
        "superset.mcp_service.middleware.get_user_id",
        side_effect=RuntimeError("no Flask request context"),
    )
    def test_extract_handles_missing_user(self, mock_get_user_id) -> None:
        """Gracefully handles missing user context."""
        middleware = LoggingMiddleware()
        ctx = _make_context()

        agent_id, user_id, dashboard_id, slice_id, dataset_id, params = (
            middleware._extract_context_info(ctx)
        )

        assert user_id is None

    @patch("superset.mcp_service.middleware.get_user_id", return_value=1)
    def test_extract_slice_id_from_chart_id(self, mock_get_user_id) -> None:
        """Extracts slice_id from chart_id param (alias)."""
        middleware = LoggingMiddleware()
        ctx = _make_context(params={"chart_id": 55})

        _, _, _, slice_id, _, _ = middleware._extract_context_info(ctx)

        assert slice_id == 55

    @patch("superset.mcp_service.middleware.get_user_id", return_value=1)
    def test_extract_slice_id_from_slice_id(self, mock_get_user_id) -> None:
        """Extracts slice_id from slice_id param (fallback)."""
        middleware = LoggingMiddleware()
        ctx = _make_context(params={"slice_id": 66})

        _, _, _, slice_id, _, _ = middleware._extract_context_info(ctx)

        assert slice_id == 66

    @pytest.mark.parametrize(
        "value,expected",
        [
            (7, 7),
            ("7", 7),
            ("world_health", None),
            ("9f1c7e30-0000-0000-0000-000000000000", None),
            ("²", None),
            (True, None),
        ],
    )
    @patch("superset.mcp_service.middleware.get_user_id", return_value=1)
    def test_extract_keeps_only_integer_dashboard_and_chart_ids(
        self, mock_get_user_id, value: Any, expected: int | None
    ) -> None:
        """The logs table's dashboard_id and slice_id columns are integers, and
        a value Postgres can't read as one fails the insert of the whole row."""
        middleware = LoggingMiddleware()
        ctx = _make_context(params={"dashboard_id": value, "chart_id": value})

        _, _, dashboard_id, slice_id, _, _ = middleware._extract_context_info(ctx)

        assert dashboard_id == expected
        assert slice_id == expected

    @patch("superset.mcp_service.middleware.get_user_id", return_value=1)
    def test_extract_reads_arguments_on_real_call_tool_request_params(
        self, mock_get_user_id
    ) -> None:
        """Regression test: the real MCP ``CallToolRequestParams`` object
        exposes tool arguments as ``.arguments``, not ``.params`` -- a
        ``MagicMock``-based context would auto-vivify a ``.params``
        attribute and hide a mismatch. Using the real SDK type here
        ensures params/dashboard_id/etc. are actually populated instead
        of silently logging as empty."""
        middleware = LoggingMiddleware()
        message = mt.CallToolRequestParams(
            name="get_dashboard_info",
            arguments={"dashboard_id": 7},
        )
        ctx = MagicMock()
        ctx.message = message
        ctx.metadata = None
        ctx.session = None

        agent_id, user_id, dashboard_id, slice_id, dataset_id, params = (
            middleware._extract_context_info(ctx)
        )

        assert params == {"dashboard_id": 7}
        assert dashboard_id == 7


class TestIsErrorResponse:
    """Tests for LoggingMiddleware._is_error_response()."""

    def test_detects_error_schema_response(self) -> None:
        """Detects ToolResult containing a serialized error schema
        (ChartError, DashboardError, etc.) via "error_type" field."""
        middleware = LoggingMiddleware()
        error_json = (
            '{"error": "Chart 999 not found",'
            ' "error_type": "not_found",'
            ' "timestamp": "2026-04-09T00:00:00Z"}'
        )
        result = ToolResult(content=[mt.TextContent(type="text", text=error_json)])
        assert middleware._is_error_response(result) is True

    def test_success_response_not_detected_as_error(self) -> None:
        """Normal ToolResult is not detected as error."""
        middleware = LoggingMiddleware()
        result = ToolResult(
            content=[mt.TextContent(type="text", text="Successfully retrieved data")]
        )
        assert middleware._is_error_response(result) is False

    def test_empty_content_not_detected_as_error(self) -> None:
        """ToolResult with empty content is not detected as error."""
        middleware = LoggingMiddleware()
        assert middleware._is_error_response(ToolResult(content=[])) is False

    def test_success_response_with_null_error_type_not_detected_as_error(
        self,
    ) -> None:
        """Regression for #42580: response schemas like ExecuteSqlResponse
        declare "error"/"error_type" as always-present nullable fields, so a
        fully successful response still serializes the literal "error_type"
        substring (as "error_type":null). The substring check must not treat
        that the same as an actual error schema payload with a non-null
        error_type value."""
        middleware = LoggingMiddleware()
        success_json = (
            '{"success": true, "rows": [{"database": "bronze_layer", '
            '"tables": 161}], "row_count": 1, "error": null, '
            '"error_type": null}'
        )
        result = ToolResult(content=[mt.TextContent(type="text", text=success_json)])
        assert middleware._is_error_response(result) is False

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_on_call_tool_logs_failure_for_error_schema(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """on_call_tool logs success=False when tool returns an
        error schema (e.g. ChartError)."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="get_chart_info")

        error_json = (
            '{"error": "Chart 999999 not found",'
            ' "error_type": "not_found",'
            ' "timestamp": "2026-04-09T00:00:00Z"}'
        )
        error_result = ToolResult(
            content=[mt.TextContent(type="text", text=error_json)]
        )
        call_next = AsyncMock(return_value=error_result)

        result = await middleware.on_call_tool(ctx, call_next)

        assert isinstance(result, ToolResult)
        assert result.content == error_result.content
        assert "mcp_call_id" in result.meta
        mock_event_logger.log.assert_called_once()
        call_kwargs = mock_event_logger.log.call_args[1]
        assert call_kwargs["curated_payload"]["success"] is False
        assert call_kwargs["curated_payload"]["tool"] == "get_chart_info"


class TestExtractOutputIds:
    """Tests for LoggingMiddleware._extract_output_ids()."""

    def test_returns_none_for_non_json_body(self) -> None:
        """A malformed/non-JSON response body must not raise -- the
        defensive try/except should fall back to (None, None)."""
        middleware = LoggingMiddleware()
        result = ToolResult(
            content=[mt.TextContent(type="text", text="not valid json {{{")]
        )
        assert middleware._extract_output_ids(result) == (None, None)

    def test_returns_none_for_empty_content(self) -> None:
        """A ToolResult with no content items must not raise."""
        middleware = LoggingMiddleware()
        assert middleware._extract_output_ids(ToolResult(content=[])) == (
            None,
            None,
        )

    def test_returns_none_for_non_dict_json_body(self) -> None:
        """A JSON body that parses but isn't an object (e.g. a bare
        list) must not raise and must yield no IDs."""
        middleware = LoggingMiddleware()
        result = ToolResult(content=[mt.TextContent(type="text", text="[1, 2, 3]")])
        assert middleware._extract_output_ids(result) == (None, None)

    def test_extracts_both_ids_from_flat_response(self) -> None:
        middleware = LoggingMiddleware()
        response_text = '{"chart_id": 123, "dashboard_id": 456}'
        result = ToolResult(content=[mt.TextContent(type="text", text=response_text)])
        assert middleware._extract_output_ids(result) == (456, 123)


class TestMiddlewareChainOrder:
    """Test that the middleware order from server.py logs failures correctly.

    If the order is wrong (ToolResultCompatibility innermost),
    it swallows exceptions before LoggingMiddleware can see them,
    causing success=True for failures.
    """

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_real_middleware_chain_logs_exception_as_failure(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """Tool exception is logged as success=False through the
        real middleware chain from build_middleware_list()."""
        from superset.mcp_service.server import build_middleware_list

        middleware_list = build_middleware_list()

        async def failing_tool(context: Any) -> Any:
            raise ValueError("chart not found")

        # Build chain same way FastMCP does
        chain = failing_tool
        for mw in reversed(middleware_list):
            chain = partial(mw, call_next=chain)

        ctx = _make_context(name="get_chart_info")
        result = await chain(ctx)

        # ToolResultCompatibility (outermost) must catch the re-raised
        # exception and convert it to a safe ToolResult with "Error:" text.
        # If it's not outermost, the exception would leak to the MCP SDK.
        assert isinstance(result, ToolResult)
        assert result.content[0].text.startswith("Error:")

        # LoggingMiddleware must log
        # success=False. If the middleware order is wrong
        # (ToolResultCompatibility innermost), this would be
        # success=True because the exception gets swallowed
        # before LoggingMiddleware sees it.
        log_calls = [
            c
            for c in mock_event_logger.log.call_args_list
            if c[1].get("action") == "mcp_tool_call"
        ]
        assert len(log_calls) == 1
        assert log_calls[0][1]["curated_payload"]["success"] is False, (
            "Middleware order is wrong: ToolResultCompatibility is "
            "swallowing exceptions before LoggingMiddleware can detect "
            "them. Ensure ToolResultCompatibility is outermost "
            "(first added) in build_middleware_list()."
        )

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_real_middleware_chain_error_result_has_mcp_call_id(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """When a tool raises, the error ToolResult from
        ToolResultCompatibility still carries mcp_call_id in meta."""
        from superset.mcp_service.server import build_middleware_list

        middleware_list = build_middleware_list()

        async def failing_tool(context: Any) -> Any:
            raise ValueError("chart not found")

        chain = failing_tool
        for mw in reversed(middleware_list):
            chain = partial(mw, call_next=chain)

        ctx = _make_context(name="get_chart_info")
        result = await chain(ctx)

        assert isinstance(result, ToolResult)
        assert result.content[0].text.startswith("Error:")
        assert result.meta is not None
        assert "mcp_call_id" in result.meta
        assert len(result.meta["mcp_call_id"]) == 32

    @pytest.mark.asyncio
    async def test_list_tools_exception_returns_empty_list(self):
        """Exception during tools/list returns [] instead of causing encoding error.

        ToolError raised by GlobalErrorHandlerMiddleware cannot be encoded
        by the MCP SDK in a tools/list response, producing "encoding without
        a string argument". ToolResultCompatibilityMiddleware.on_list_tools
        must catch it and return an empty list.
        """
        from superset.mcp_service.server import build_middleware_list

        middleware_list = build_middleware_list()

        async def failing_list_tools(context: Any) -> Any:
            raise ValueError("auth failed")

        chain = failing_list_tools
        for mw in reversed(middleware_list):
            chain = partial(mw, call_next=chain)

        ctx = _make_context(method="tools/list", name="")
        result = await chain(ctx)

        assert result == [], (
            "on_list_tools must return [] on exception — "
            "ToolError cannot be encoded in a tools/list response."
        )


class TestExtractErrorTypeFromResponse:
    """Tests for LoggingMiddleware._extract_error_type_from_response()."""

    def test_extracts_error_type(self) -> None:
        """Parses the error_type field out of a structured error response
        instead of just sniffing for its presence."""
        result = ToolResult(
            content=[
                mt.TextContent(
                    type="text",
                    text='{"error": "Chart 999 not found", "error_type": "not_found"}',
                )
            ]
        )
        assert (
            LoggingMiddleware._extract_error_type_from_response(result) == "not_found"
        )

    def test_returns_none_for_non_dict_payload(self) -> None:
        result = ToolResult(content=[mt.TextContent(type="text", text="[1, 2, 3]")])
        assert LoggingMiddleware._extract_error_type_from_response(result) is None

    def test_returns_none_for_invalid_json(self) -> None:
        result = ToolResult(content=[mt.TextContent(type="text", text="not json")])
        assert LoggingMiddleware._extract_error_type_from_response(result) is None

    def test_returns_none_for_missing_error_type(self) -> None:
        result = ToolResult(content=[mt.TextContent(type="text", text='{"ok": true}')])
        assert LoggingMiddleware._extract_error_type_from_response(result) is None

    def test_returns_none_for_non_string_error_type(self) -> None:
        result = ToolResult(
            content=[mt.TextContent(type="text", text='{"error_type": 404}')]
        )
        assert LoggingMiddleware._extract_error_type_from_response(result) is None

    def test_returns_none_for_empty_content(self) -> None:
        assert (
            LoggingMiddleware._extract_error_type_from_response(ToolResult(content=[]))
            is None
        )


class TestOnCallToolErrorTypeExtraction:
    """Tests that on_call_tool surfaces the parsed error_type from
    structured error responses (ChartError, DashboardError, etc.), rather
    than discarding it after the substring sniff."""

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_logs_error_type_from_structured_response(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        middleware = LoggingMiddleware()
        ctx = _make_context(name="get_chart_info")

        error_json = (
            '{"error": "Chart 999999 not found",'
            ' "error_type": "not_found",'
            ' "timestamp": "2026-04-09T00:00:00Z"}'
        )
        error_result = ToolResult(
            content=[mt.TextContent(type="text", text=error_json)]
        )
        call_next = AsyncMock(return_value=error_result)

        await middleware.on_call_tool(ctx, call_next)

        payload = mock_event_logger.log.call_args[1]["curated_payload"]
        assert payload["error_type"] == "not_found"

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_exception_error_type_takes_precedence(
        self, mock_get_user_id, mock_event_logger
    ) -> None:
        """When call_next raises, error_type comes from the exception class
        (there is no structured response to parse)."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="execute_sql")
        call_next = AsyncMock(side_effect=ValueError("boom"))

        with pytest.raises(ValueError, match="boom"):
            await middleware.on_call_tool(ctx, call_next)

        payload = mock_event_logger.log.call_args[1]["curated_payload"]
        assert payload["error_type"] == "ValueError"


class TestOnCallToolStatsMetrics:
    """Tests that on_call_tool emits per-tool StatsD counters and timing,
    mirroring the success/warning/error split in base_api.py. This is the
    single emission point — GlobalErrorHandlerMiddleware must not emit."""

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_emits_success_counter_and_timing(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        call_next = AsyncMock(return_value="ok")

        await middleware.on_call_tool(ctx, call_next)

        mock_stats.instance.incr.assert_called_once_with("mcp.tool.list_charts.success")
        mock_stats.instance.timing.assert_called_once()
        timing_key, timing_value = mock_stats.instance.timing.call_args[0]
        assert timing_key == "mcp.tool.list_charts.time"
        assert isinstance(timing_value, int)
        assert timing_value >= 0

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_emits_warning_counter_for_raised_user_error(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        """A raised user-class error (ValueError) counts as warning,
        matching base_api.py's 4xx handling."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="execute_sql")
        call_next = AsyncMock(side_effect=ValueError("boom"))

        with pytest.raises(ValueError, match="boom"):
            await middleware.on_call_tool(ctx, call_next)

        mock_stats.instance.incr.assert_called_once_with("mcp.tool.execute_sql.warning")

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_emits_error_counter_for_raised_system_error(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        """A raised system-class error (RuntimeError) counts as error."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="execute_sql")
        call_next = AsyncMock(side_effect=RuntimeError("db down"))

        with pytest.raises(RuntimeError, match="db down"):
            await middleware.on_call_tool(ctx, call_next)

        mock_stats.instance.incr.assert_called_once_with("mcp.tool.execute_sql.error")

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_unwraps_tool_error_cause_for_classification(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        """A ToolError wrapping a system error (as raised by
        GlobalErrorHandlerMiddleware via ``raise ... from error``) must be
        classified by its __cause__, not by the ToolError wrapper."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="execute_sql")
        wrapped = ToolError("Database error in execute_sql")
        wrapped.__cause__ = OperationalError("db error", {}, Exception())
        call_next = AsyncMock(side_effect=wrapped)

        with pytest.raises(ToolError):
            await middleware.on_call_tool(ctx, call_next)

        mock_stats.instance.incr.assert_called_once_with("mcp.tool.execute_sql.error")
        payload = mock_event_logger.log.call_args[1]["curated_payload"]
        assert payload["error_type"] == "OperationalError"

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_emits_error_counter_for_structured_error_response(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        """A tool that returns an error schema (rather than raising) must
        still increment the error counter, not the success counter."""
        middleware = LoggingMiddleware()
        ctx = _make_context(name="get_chart_info")
        error_result = ToolResult(
            content=[
                mt.TextContent(
                    type="text",
                    text='{"error": "not found", "error_type": "not_found"}',
                )
            ]
        )
        call_next = AsyncMock(return_value=error_result)

        await middleware.on_call_tool(ctx, call_next)

        mock_stats.instance.incr.assert_called_once_with(
            "mcp.tool.get_chart_info.error"
        )

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_forwarded_success_is_not_recounted_by_call_tool_proxy(
        self,
        mock_get_user_id: MagicMock,
        mock_event_logger: MagicMock,
        mock_stats: MagicMock,
    ) -> None:
        """The outer proxy must not repeat the inner tool's success metrics."""
        middleware = LoggingMiddleware()
        ctx = _make_context(
            name="call_tool",
            params={"name": "list_datasets", "arguments": {}},
        )
        call_next = AsyncMock(return_value="ok")

        await middleware.on_call_tool(ctx, call_next)

        mock_stats.instance.incr.assert_not_called()
        mock_stats.instance.timing.assert_not_called()

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "outcome"),
        [(ValueError("bad arguments"), "warning"), (RuntimeError("boom"), "error")],
    )
    async def test_proxy_level_exception_is_still_counted(
        self,
        mock_get_user_id: MagicMock,
        mock_event_logger: MagicMock,
        mock_stats: MagicMock,
        error: Exception,
        outcome: str,
    ) -> None:
        """De-duplication must not suppress an exception raised by the proxy."""
        middleware = LoggingMiddleware()
        ctx = _make_context(
            name="call_tool",
            params={"name": "list_datasets", "arguments": {}},
        )
        call_next = AsyncMock(side_effect=error)

        with pytest.raises(type(error), match=str(error)):
            await middleware.on_call_tool(ctx, call_next)

        mock_stats.instance.incr.assert_called_once_with(
            f"mcp.tool.list_datasets.{outcome}"
        )
        mock_stats.instance.timing.assert_called_once()
        assert (
            mock_stats.instance.timing.call_args.args[0]
            == "mcp.tool.list_datasets.time"
        )

    @patch("superset.mcp_service.middleware.logger")
    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_metrics_failure_does_not_mask_tool_result(
        self, mock_get_user_id, mock_event_logger, mock_stats, mock_logger
    ) -> None:
        """A failing stats backend must not turn a successful tool call
        into an error — metrics are a side effect only. The swallowed
        error must still be logged, not silently dropped."""
        mock_stats.instance.incr.side_effect = RuntimeError("metrics backend down")
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        call_next = AsyncMock(return_value="ok")

        result = await middleware.on_call_tool(ctx, call_next)

        assert result == "ok"
        warning_messages = [c.args[0] for c in mock_logger.warning.call_args_list]
        assert any("Failed to emit MCP tool metrics" in m for m in warning_messages)

    @patch("superset.mcp_service.middleware.logger")
    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_metrics_failure_does_not_mask_tool_exception(
        self, mock_get_user_id, mock_event_logger, mock_stats, mock_logger
    ) -> None:
        """A failing stats backend must not replace the tool's real
        exception with its own error in the finally block."""
        mock_stats.instance.incr.side_effect = RuntimeError("metrics backend down")
        middleware = LoggingMiddleware()
        ctx = _make_context(name="execute_sql")
        call_next = AsyncMock(side_effect=ValueError("boom"))

        with pytest.raises(ValueError, match="boom"):
            await middleware.on_call_tool(ctx, call_next)

        warning_messages = [c.args[0] for c in mock_logger.warning.call_args_list]
        assert any("Failed to emit MCP tool metrics" in m for m in warning_messages)


class TestConfiguredCallToolProxyName:
    """The call proxy name comes from MCP_TOOL_SEARCH_CONFIG, not a literal."""

    @staticmethod
    def _app_with_proxy(name: str) -> MagicMock:
        app = MagicMock()
        app.config = {"MCP_TOOL_SEARCH_CONFIG": {"call_tool_name": name}}
        return app

    def test_resolves_configured_proxy_name(self) -> None:
        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=self._app_with_proxy("invoke_tool"),
        ):
            assert (
                LoggingMiddleware._resolve_tool_name(
                    "invoke_tool", {"name": "list_datasets"}
                )
                == "list_datasets"
            )
            # The default literal is no longer the proxy once renamed.
            assert (
                LoggingMiddleware._resolve_tool_name(
                    "call_tool", {"name": "list_datasets"}
                )
                is None
            )

    def test_falls_back_to_default_without_a_flask_app(self) -> None:
        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            side_effect=RuntimeError("no app"),
        ):
            assert LoggingMiddleware._call_tool_proxy_name() == "call_tool"

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_forwarded_failure_through_renamed_proxy_is_not_recounted(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        middleware = LoggingMiddleware()
        ctx = _make_context(name="invoke_tool", params={"name": "list_datasets"})
        call_next = AsyncMock(
            return_value=ToolResult(
                content=[mt.TextContent(type="text", text="bad arguments")],
                is_error=True,
            )
        )

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=self._app_with_proxy("invoke_tool"),
        ):
            await middleware.on_call_tool(ctx, call_next)

        mock_stats.instance.incr.assert_not_called()
        mock_stats.instance.timing.assert_not_called()


class TestResolveMetricToolName:
    """Tests for the StatsD metric-key validation in
    _resolve_metric_tool_name — client-controlled tool names must never
    reach a metric key unvalidated."""

    @pytest.mark.asyncio
    async def test_registered_tool_name_is_used(self) -> None:
        """A name that resolves in the FastMCP tool registry is used."""
        ctx = _make_context()
        ctx.fastmcp_context.fastmcp.get_tool = AsyncMock(return_value=MagicMock())

        result = await LoggingMiddleware._resolve_metric_tool_name(
            ctx, "call_tool", "list_datasets"
        )

        assert result == "list_datasets"
        ctx.fastmcp_context.fastmcp.get_tool.assert_awaited_once_with("list_datasets")

    @pytest.mark.asyncio
    async def test_unregistered_proxy_name_falls_back_to_call_tool(self) -> None:
        """A bogus call_tool proxy name must not mint a new metric series."""
        ctx = _make_context()
        ctx.fastmcp_context.fastmcp.get_tool = AsyncMock(return_value=None)

        result = await LoggingMiddleware._resolve_metric_tool_name(
            ctx, "call_tool", "totally_fake_tool_9000"
        )

        assert result == "call_tool"

    @pytest.mark.asyncio
    async def test_unregistered_direct_name_falls_back_to_unknown(self) -> None:
        """A bogus direct tool name must not mint a new metric series."""
        ctx = _make_context()
        ctx.fastmcp_context.fastmcp.get_tool = AsyncMock(return_value=None)

        result = await LoggingMiddleware._resolve_metric_tool_name(
            ctx, "totally_fake_tool_9000", None
        )

        assert result == "unknown"

    @pytest.mark.asyncio
    async def test_registry_raise_treated_as_unregistered(self) -> None:
        """get_tool raising (NotFoundError-style) means unregistered."""
        ctx = _make_context()
        ctx.fastmcp_context.fastmcp.get_tool = AsyncMock(
            side_effect=KeyError("not found")
        )

        result = await LoggingMiddleware._resolve_metric_tool_name(
            ctx, "call_tool", "totally_fake_tool_9000"
        )

        assert result == "call_tool"

    @pytest.mark.asyncio
    async def test_injection_shaped_name_rejected_without_registry(self) -> None:
        """With no registry reachable (mocked context), StatsD metadata
        characters must still never reach the metric key."""
        ctx = _make_context()  # plain MagicMock — get_tool is not awaitable

        result = await LoggingMiddleware._resolve_metric_tool_name(
            ctx, "call_tool", "evil\nfake.metric:1|c"
        )

        assert result == "call_tool"

    @pytest.mark.asyncio
    async def test_injection_shaped_name_rejected_via_registry(self) -> None:
        """The production path: a reachable registry that does not know
        the hostile name must fall back to the constant — the metadata
        characters never reach the metric key."""
        ctx = _make_context()
        ctx.fastmcp_context.fastmcp.get_tool = AsyncMock(return_value=None)

        result = await LoggingMiddleware._resolve_metric_tool_name(
            ctx, "call_tool", "evil\nfake.metric:1|c"
        )

        assert result == "call_tool"

    @pytest.mark.asyncio
    async def test_overlong_name_rejected_without_registry(self) -> None:
        ctx = _make_context()

        result = await LoggingMiddleware._resolve_metric_tool_name(ctx, "x" * 500, None)

        assert result == "unknown"

    @pytest.mark.asyncio
    async def test_missing_name_returns_unknown(self) -> None:
        ctx = _make_context()

        assert (
            await LoggingMiddleware._resolve_metric_tool_name(ctx, None, None)
            == "unknown"
        )


class TestChainLevelStatsMetrics:
    """Drive failures through the REAL middleware chain from
    build_middleware_list() and assert the exact set of stats calls —
    pins that per-tool outcome counters are emitted exactly once per call
    (no double-counting between LoggingMiddleware and
    GlobalErrorHandlerMiddleware)."""

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_raised_user_error_counts_warning_exactly_once(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        from superset.mcp_service.server import build_middleware_list

        middleware_list = build_middleware_list()

        async def failing_tool(context: Any) -> Any:
            raise ValueError("chart not found")

        chain = failing_tool
        for mw in reversed(middleware_list):
            chain = partial(mw, call_next=chain)

        ctx = _make_context(name="get_chart_info")
        result = await chain(ctx)

        # Stripper (outermost) converts the ToolError to a safe ToolResult
        assert isinstance(result, ToolResult)
        assert result.content[0].text.startswith("Error:")

        # Exactly ONE outcome counter for the whole chain: ValueError is a
        # user error, classified via the ToolError __cause__ unwrap.
        incr_keys = [c.args[0] for c in mock_stats.instance.incr.call_args_list]
        assert incr_keys == ["mcp.tool.get_chart_info.warning"]
        timing_keys = [c.args[0] for c in mock_stats.instance.timing.call_args_list]
        assert timing_keys == ["mcp.tool.get_chart_info.time"]

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_raised_system_error_counts_error_exactly_once(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        from superset.mcp_service.server import build_middleware_list

        middleware_list = build_middleware_list()

        async def failing_tool(context: Any) -> Any:
            raise RuntimeError("infrastructure down")

        chain = failing_tool
        for mw in reversed(middleware_list):
            chain = partial(mw, call_next=chain)

        ctx = _make_context(name="execute_sql")
        result = await chain(ctx)

        assert isinstance(result, ToolResult)
        assert result.content[0].text.startswith("Error:")

        incr_keys = [c.args[0] for c in mock_stats.instance.incr.call_args_list]
        assert incr_keys == ["mcp.tool.execute_sql.error"]

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_success_counts_success_exactly_once(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        from superset.mcp_service.server import build_middleware_list

        middleware_list = build_middleware_list()

        async def ok_tool(context: Any) -> Any:
            return ToolResult(content=[mt.TextContent(type="text", text="ok")])

        chain = ok_tool
        for mw in reversed(middleware_list):
            chain = partial(mw, call_next=chain)

        ctx = _make_context(name="list_charts")
        await chain(ctx)

        incr_keys = [c.args[0] for c in mock_stats.instance.incr.call_args_list]
        assert incr_keys == ["mcp.tool.list_charts.success"]

    @patch("superset.mcp_service.middleware.stats_logger_manager")
    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @pytest.mark.asyncio
    async def test_structured_error_response_counts_error_exactly_once(
        self, mock_get_user_id, mock_event_logger, mock_stats
    ) -> None:
        """A tool that returns an error schema (no raise) counts one
        .error through the real chain — not .success, not doubled."""
        from superset.mcp_service.server import build_middleware_list

        middleware_list = build_middleware_list()

        async def error_returning_tool(context: Any) -> Any:
            return ToolResult(
                content=[
                    mt.TextContent(
                        type="text",
                        text='{"error": "not found", "error_type": "not_found"}',
                    )
                ]
            )

        chain = error_returning_tool
        for mw in reversed(middleware_list):
            chain = partial(mw, call_next=chain)

        ctx = _make_context(name="get_chart_info")
        await chain(ctx)

        incr_keys = [c.args[0] for c in mock_stats.instance.incr.call_args_list]
        assert incr_keys == ["mcp.tool.get_chart_info.error"]


class TestAppContextFixForAuditRows:
    """Regression tests for the has_app_context() skip bug: the DB audit
    row (event_logger.log) must never be silently dropped just because
    the per-tool app context has already exited by the time the
    middleware finally block runs. Both on_call_tool and on_message must
    wrap the log call in _get_app_context_manager() rather than
    conditionally skipping it."""

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @patch("superset.mcp_service.middleware._get_app_context_manager")
    @pytest.mark.asyncio
    async def test_on_call_tool_uses_app_context_manager(
        self, mock_get_app_context_manager, mock_get_user_id, mock_event_logger
    ) -> None:
        from contextlib import nullcontext

        mock_get_app_context_manager.return_value = nullcontext()
        middleware = LoggingMiddleware()
        ctx = _make_context(name="list_charts")
        call_next = AsyncMock(return_value="ok")

        await middleware.on_call_tool(ctx, call_next)

        mock_get_app_context_manager.assert_called_once()
        mock_event_logger.log.assert_called_once()

    @patch("superset.mcp_service.middleware.event_logger")
    @patch("superset.mcp_service.middleware.get_user_id", return_value=42)
    @patch("superset.mcp_service.middleware._get_app_context_manager")
    @pytest.mark.asyncio
    async def test_on_message_uses_app_context_manager(
        self, mock_get_app_context_manager, mock_get_user_id, mock_event_logger
    ) -> None:
        from contextlib import nullcontext

        mock_get_app_context_manager.return_value = nullcontext()
        middleware = LoggingMiddleware()
        ctx = _make_context(method="resources/read", name="instance/metadata")
        call_next = AsyncMock(return_value="resource_data")

        await middleware.on_message(ctx, call_next)

        mock_get_app_context_manager.assert_called_once()
        mock_event_logger.log.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["on_call_tool", "on_message"])
@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("raises", [False, True])
async def test_logging_clears_guest_principal(
    method: str, guest: bool, raises: bool
) -> None:
    """Neither logging entry point may leave a resolved identity for the next call."""
    from superset.mcp_service.auth import _mcp_guest_var

    async def call_next(context: Any) -> str:
        """Simulate auth resolving a principal before completing or failing."""
        _mcp_guest_var.set(guest)
        if raises:
            raise ValueError("invalid argument")
        return "ok"

    token = _mcp_guest_var.set(None)
    try:
        with (
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.get_user_id", return_value=None),
        ):
            call = getattr(LoggingMiddleware(), method)
            if raises:
                with pytest.raises(ValueError, match="invalid argument"):
                    await call(_make_context(), call_next)
            else:
                assert await call(_make_context(), call_next) == "ok"
        assert _mcp_guest_var.get() is None
    finally:
        _mcp_guest_var.reset(token)


def test_other_tool_names_are_preserved_in_audit_params() -> None:
    """The name field alone does not identify a saved view."""
    params = {"name": "chart", "items": [{"name": "column"}]}
    assert LoggingMiddleware.redact_tool_params("update_chart", params) == params


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy", [False, True])
async def test_saved_view_names_are_redacted_from_audit_params(proxy: bool) -> None:
    """Direct and discovery-proxy calls must not persist personal view names."""
    request = {
        "dashboard_id": 3,
        "name": "Private selection",
        "view_name": "Personal default",
    }
    params: dict[str, Any] = {"request": request}
    if proxy:
        params = {"name": "create_saved_view", "arguments": params}
    context = _make_context(
        name="call_tool" if proxy else "create_saved_view", params=params
    )
    with (
        patch("superset.mcp_service.middleware.event_logger") as event_logger,
        patch("superset.mcp_service.middleware.get_user_id", return_value=42),
    ):
        await LoggingMiddleware().on_call_tool(
            context, AsyncMock(return_value="tool_result")
        )
    payload = event_logger.log.call_args.kwargs["curated_payload"]
    logged = payload["params"]
    if proxy:
        assert payload["mcp_tool"] == "create_saved_view"
        logged = logged["arguments"]
    assert logged["request"] == {
        "dashboard_id": 3,
        "name": "[REDACTED]",
        "view_name": "[REDACTED]",
    }
    assert "Private selection" not in str(payload)
    assert "Personal default" not in str(payload)
    assert request["name"] == "Private selection"


_TOOL_CALL_SECRETS: dict[str, Any] = {
    "request": {
        "dataset_id": 7,
        "sqlalchemy_uri": "postgresql://scott:tiger@db.example.com:5432/prod",
        "api_key": "sk-live-1234",
        "client_secret": "oauth-secret",
        "encrypted_extra": '{"credentials_info": {"private_key": "-----BEGIN"}}',
        "extra": '{"auth": {"refresh_token": "rt-5678"}}',
    },
    "headers": {"Authorization": "Bearer abc", "Cookie": "session=xyz"},
    "draft_token": "draft-9",
}
_TOOL_CALL_SECRET_VALUES = (
    "tiger",
    "sk-live-1234",
    "oauth-secret",
    "-----BEGIN",
    "rt-5678",
    "Bearer abc",
    "session=xyz",
    "draft-9",
)


def _assert_params_redacted_like_event_log(params: dict[str, Any]) -> None:
    """MCP params get the masking of the HTTP event log, not a list of their own."""
    from superset.utils.log import REDACTION_MASK

    assert not any(secret in str(params) for secret in _TOOL_CALL_SECRET_VALUES)
    assert params["request"]["api_key"] == REDACTION_MASK
    assert params["request"]["client_secret"] == REDACTION_MASK
    assert params["headers"]["Authorization"] == REDACTION_MASK
    assert params["draft_token"] == REDACTION_MASK
    # Non-secret context stays readable.
    assert params["request"]["dataset_id"] == 7


@patch("superset.mcp_service.middleware.event_logger")
@patch("superset.mcp_service.middleware.get_user_id", return_value=42)
@pytest.mark.asyncio
async def test_on_call_tool_redacts_params_like_event_log(
    mock_get_user_id, mock_event_logger
) -> None:
    ctx = _make_context(name="update_database", params=_TOOL_CALL_SECRETS)

    await LoggingMiddleware().on_call_tool(ctx, AsyncMock(return_value="ok"))

    payload = mock_event_logger.log.call_args.kwargs["curated_payload"]
    assert payload["tool"] == "update_database"
    assert payload["success"] is True
    _assert_params_redacted_like_event_log(payload["params"])


@patch("superset.mcp_service.middleware.event_logger")
@patch("superset.mcp_service.middleware.get_user_id", return_value=42)
@pytest.mark.asyncio
async def test_on_message_redacts_params_like_event_log(
    mock_get_user_id, mock_event_logger
) -> None:
    ctx = _make_context(
        method="resources/read", name="database", params=_TOOL_CALL_SECRETS
    )

    await LoggingMiddleware().on_message(ctx, AsyncMock(return_value="ok"))

    payload = mock_event_logger.log.call_args.kwargs["curated_payload"]
    _assert_params_redacted_like_event_log(payload["params"])


@patch("superset.mcp_service.middleware.event_logger")
@patch("superset.mcp_service.middleware.get_user_id", return_value=42)
@pytest.mark.asyncio
async def test_size_exceeded_event_redacts_params_like_event_log(
    mock_get_user_id, mock_event_logger
) -> None:
    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware

    ctx = _make_context(name="update_database", params=_TOOL_CALL_SECRETS)

    with pytest.raises(ToolError):
        await ResponseSizeGuardMiddleware(max_bytes=100).on_call_tool(
            ctx, AsyncMock(return_value={"data": "x" * 10000})
        )

    payload = mock_event_logger.log.call_args.kwargs["curated_payload"]
    assert payload["tool"] == "update_database"
    _assert_params_redacted_like_event_log(payload["params"])


@patch("superset.mcp_service.middleware.event_logger")
@patch("superset.mcp_service.middleware.get_user_id", return_value=42)
@pytest.mark.asyncio
async def test_on_call_tool_masks_credential_objects_whole(
    mock_get_user_id, mock_event_logger
) -> None:
    """The field names inside a credential object are not logged either."""
    from superset.utils.log import REDACTION_MASK

    params = {
        "request": {
            "credentials": {"inner-field-name": "v"},
            "encrypted_extra": {"credentials": {"inner-key-name": "v"}},
        }
    }
    ctx = _make_context(name="update_database", params=params)

    await LoggingMiddleware().on_call_tool(ctx, AsyncMock(return_value="ok"))

    logged = mock_event_logger.log.call_args.kwargs["curated_payload"]["params"]
    assert logged == {
        "request": {
            "credentials": REDACTION_MASK,
            "encrypted_extra": {"credentials": REDACTION_MASK},
        }
    }
    assert "inner-" not in str(logged)


_LOG_FAILURE_MARKER = "CANARY-log-failure-text-7a2e"


async def _run_logged_path(path: str) -> None:
    """Drive one middleware path that writes an event-log row."""
    from superset.mcp_service.middleware import (
        GlobalErrorHandlerMiddleware,
        ResponseSizeGuardMiddleware,
    )

    params = {"password": _LOG_FAILURE_MARKER}
    ok = AsyncMock(return_value={"data": "x" * 10000})
    if path == "tool_call":
        ctx = _make_context(name="update_database", params=params)
        await LoggingMiddleware().on_call_tool(ctx, ok)
    elif path == "message":
        ctx = _make_context(name="update_database", params=params)
        await LoggingMiddleware().on_message(ctx, ok)
    elif path == "size_exceeded":
        ctx = _make_context(name="update_database", params=params)
        with pytest.raises(ToolError):
            await ResponseSizeGuardMiddleware(max_bytes=100).on_call_tool(ctx, ok)
    elif path == "size_exceeded_png":
        ctx = _make_context(name="get_chart_preview", params=params)
        png = AsyncMock(return_value={"content": {"type": "png", "data": "x" * 5000}})
        with pytest.raises(ToolError):
            await ResponseSizeGuardMiddleware(
                max_bytes=10_000_000, png_max_bytes=100
            ).on_call_tool(ctx, png)
    elif path == "truncation":
        ctx = _make_context(name="execute_sql", params=params)
        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        rows = AsyncMock(
            return_value={"status": "success", "rows": [row] * 200, "row_count": 200}
        )
        await ResponseSizeGuardMiddleware(max_bytes=500).on_call_tool(ctx, rows)
    elif path == "error_event":
        ctx = _make_context(name="update_database", params=params)
        with pytest.raises(ToolError):
            await GlobalErrorHandlerMiddleware().on_message(
                ctx, AsyncMock(side_effect=ValueError("bad param"))
            )
    else:  # pragma: no cover
        raise AssertionError(path)


class _FailingEventLogger:
    """An event sink whose writes raise, as a failing database or logger would."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls: list[str] = []

    def log(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append(kwargs.get("action", ""))
        raise self.error


_PARAMS_PATHS = ["tool_call", "message", "size_exceeded"]
_SINK_PATHS = [
    *_PARAMS_PATHS,
    "size_exceeded_png",
    "truncation",
    "error_event",
]


@pytest.mark.parametrize(
    ("failure", "path"),
    [("redactor", path) for path in _PARAMS_PATHS]
    + [("sink", path) for path in _SINK_PATHS],
)
@pytest.mark.asyncio
async def test_log_failure_warning_omits_exception_text(
    failure: str, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed event write is logged by exception type and a fixed message.

    The exception text can quote the logged params, so it never reaches the log:
    not in the message, and not through ``exc_info``.
    """
    error = RuntimeError(f"cannot write {_LOG_FAILURE_MARKER}")
    event_logger: Any = _FailingEventLogger(error) if failure == "sink" else MagicMock()
    with (
        patch("superset.mcp_service.middleware.event_logger", event_logger),
        patch("superset.mcp_service.middleware.get_user_id", return_value=42),
        caplog.at_level("DEBUG"),
    ):
        if failure == "sink":
            await _run_logged_path(path)
        else:
            with patch(
                "superset.mcp_service.middleware.redact_request_payload",
                side_effect=error,
            ):
                await _run_logged_path(path)
    if failure == "sink":
        assert event_logger.calls, "the event write was attempted"

    failures = [r for r in caplog.records if "Failed to log" in r.getMessage()]
    assert failures, "the failed write is reported"
    assert all("RuntimeError" in r.getMessage() for r in failures)
    assert all(r.exc_info is None and not r.exc_text for r in failures)
    assert _LOG_FAILURE_MARKER not in caplog.text
    assert "Traceback" not in caplog.text
