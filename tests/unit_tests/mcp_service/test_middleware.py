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
Unit tests for MCP service middleware.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import FastMCP
from fastmcp.client import Client
from fastmcp.exceptions import ToolError, ValidationError as FastMCPValidationError
from fastmcp.server.middleware import MiddlewareContext
from flask import Flask
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from superset.commands.exceptions import (
    CommandInvalidError,
    ForbiddenError,
    ObjectNotFoundError,
)
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetErrorException,
    SupersetException,
    SupersetSecurityException,
)
from superset.mcp_service.auth import MCPNoAuthSourceError, MCPPermissionDeniedError
from superset.mcp_service.constants import DEFAULT_MAX_LIST_ITEMS
from superset.mcp_service.mcp_config import MCP_RESPONSE_SIZE_CONFIG
from superset.mcp_service.middleware import (
    _is_user_error,
    _sanitize_error_for_logging,
    create_response_size_guard_middleware,
    GlobalErrorHandlerMiddleware,
    LoggingMiddleware,
    RBACToolVisibilityMiddleware,
    ResponseSizeGuardMiddleware,
    StructuredContentStripperMiddleware,
    ToolResultCompatibilityMiddleware,
)
from superset.mcp_service.utils.response_size_utils import (
    get_response_size_bytes,
    UNMEASURABLE_RESPONSE_BYTES,
)
from superset.mcp_service.utils.tool_errors import (
    MCPValidationError,
    UNEXPECTED_ERROR_MESSAGE,
)
from superset.mcp_service.utils.validation import validation_message
from superset.utils import json as utils_json
from superset.utils.log import DBEventLogger, redact_request_payload, REDACTION_MASK


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["get_dashboard_info", "call_tool"])
@pytest.mark.parametrize("structured_only", [False, True])
async def test_filter_discovery_transport_synchronizes_exact_payloads(
    tool_name: str, structured_only: bool
) -> None:
    """Both MCP channels contain the same bounded whole-scalar response."""
    from fastmcp.tools import ToolResult
    from mcp.types import TextContent

    payload = {
        "native_filters": [
            {
                "id": f"filter-{index}",
                "available_values": {
                    "status": "complete",
                    "values": ['Smith, Jones & Partners, LLC "雪"' * 1000],
                    "query_mode": "exact",
                    "exact_value": None,
                    "search": None,
                    "reason": None,
                    "scope": "filter_selection",
                },
            }
            for index in range(20)
        ],
        "filter_value_discovery": {
            "scope": "filter_selection",
            "total_filter_count": 47,
            "offset": None,
            "next_offset": None,
            "validated_proposed_filter_values": [],
            "query_count": 20,
        },
        "description": "x" * 50_000,
    }
    # A stale text duplicate must not survive when the structured result is
    # canonical. Structured-only results must not bypass choice protection.
    original = ToolResult(
        content=[]
        if structured_only
        else [TextContent(type="text", text='{"stale":true}')],
        structured_content=payload,
        meta={"mcp_call_id": "abc"},
    )
    context = MagicMock()
    context.message.name = tool_name
    guard = ResponseSizeGuardMiddleware(
        max_bytes=15_000, max_list_items=1, excluded_tools=[tool_name]
    )
    result = await guard.on_call_tool(context, AsyncMock(return_value=original))
    assert isinstance(result, ToolResult)
    assert len(result.content) == 1
    assert isinstance(result.content[0], TextContent)
    final = utils_json.loads(result.content[0].text)
    assert final == result.structured_content
    assert len(result.content[0].text.encode("utf-8")) <= 15_000
    assert [item["id"] for item in final["native_filters"]] == [
        f"filter-{index}" for index in range(20)
    ]
    assert final["filter_value_discovery"] == payload["filter_value_discovery"]
    assert result.meta == original.meta
    assert final["_response_truncated"] is True
    for native_filter in final["native_filters"]:
        choices = native_filter["available_values"]
        assert choices["values"] == []
        assert choices["status"] == "truncated"
        assert choices["reason"] == "response_limit"
        assert "exact_value" in choices
        assert choices["exact_value"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["get_dashboard_info", "call_tool", "invoke"])
async def test_filter_discovery_transport_preserves_unicode(tool_name: str) -> None:
    """UTF-8 text and structured results share the same whole option values."""
    from fastmcp.tools import ToolResult
    from mcp.types import TextContent

    value = "雪🚲" * 1700
    payload = {
        "native_filters": [
            {
                "id": "filter",
                "available_values": {"status": "complete", "values": [value]},
            }
        ],
        "filter_value_discovery": {"scope": "filter_selection"},
    }
    context = MagicMock()
    context.message.name = tool_name
    guard = ResponseSizeGuardMiddleware(max_bytes=14_000, excluded_tools=[tool_name])
    original = ToolResult(content=[], structured_content=payload)
    with patch.object(
        LoggingMiddleware, "_call_tool_proxy_name", return_value="invoke"
    ):
        result = await guard.on_call_tool(context, AsyncMock(return_value=original))
    assert isinstance(result, ToolResult)
    assert isinstance(result.content[0], TextContent)
    text = result.content[0].text
    assert value in text
    assert "\\u96ea" not in text
    assert len(text.encode("utf-8")) <= 14_000
    assert utils_json.loads(text) == result.structured_content == payload


@pytest.mark.asyncio
async def test_excluded_tools_skip_response_payload_extraction() -> None:
    """An excluded catalog response does not pay for JSON payload parsing."""
    context = MagicMock()
    context.message.name = "search_tools"
    original = MagicMock()
    guard = ResponseSizeGuardMiddleware(excluded_tools=["search_tools"])
    with patch.object(guard, "_extract_payload_from_tool_result") as extract:
        assert (
            await guard.on_call_tool(context, AsyncMock(return_value=original))
            is original
        )
    extract.assert_not_called()


@pytest.mark.asyncio
async def test_filter_discovery_minimal_envelope_error_never_clips_values() -> None:
    """An impossible envelope returns a compact error without choice claims."""
    payload = {
        "native_filters": [
            {
                "id": "filter",
                "available_values": {
                    "status": "complete",
                    "values": ["Bikes"],
                    "exact_value": "x" * 30_000,
                },
            }
        ],
        "filter_value_discovery": {"scope": "filter_selection"},
    }
    context = MagicMock()
    context.message.name = "get_dashboard_info"
    guard = ResponseSizeGuardMiddleware(max_bytes=50_000)
    compatibility = ToolResultCompatibilityMiddleware(structured_output_enabled=True)

    async def run_guard(_: Any) -> Any:
        """Exercise the outer compatibility boundary's real error serialization."""
        return await guard.on_call_tool(context, AsyncMock(return_value=payload))

    result = await compatibility.on_call_tool(context, run_guard)
    assert result.is_error
    assert result.structured_content is None
    assert "Response too large" in result.content[0].text
    assert "Bikes" not in result.content[0].text
    assert "complete" not in result.content[0].text
    assert len(result.content[0].text) < 250


class TestResponseSizeGuardMiddleware:
    """Test ResponseSizeGuardMiddleware class."""

    def test_init_default_values(self) -> None:
        """Should initialize with default values."""
        middleware = ResponseSizeGuardMiddleware()
        assert middleware.max_bytes == 50_000
        assert middleware.warn_threshold_pct == 80
        assert middleware.warn_threshold == 40_000
        assert middleware.excluded_tools == set()
        assert middleware.max_list_items == 100

    def test_init_custom_values(self) -> None:
        """Should initialize with custom values."""
        middleware = ResponseSizeGuardMiddleware(
            max_bytes=10000,
            warn_threshold_pct=70,
            excluded_tools=["health_check", "get_chart_preview"],
            max_list_items=50,
        )
        assert middleware.max_bytes == 10000
        assert middleware.warn_threshold_pct == 70
        assert middleware.warn_threshold == 7000
        assert middleware.excluded_tools == {"health_check", "get_chart_preview"}
        assert middleware.max_list_items == 50

    def test_init_excluded_tools_as_string(self) -> None:
        """Should handle excluded_tools as a single string."""
        middleware = ResponseSizeGuardMiddleware(
            excluded_tools="health_check",
        )
        assert middleware.excluded_tools == {"health_check"}

    @pytest.mark.parametrize("configured_value", [0, -1, -100])
    def test_init_clamps_non_positive_max_list_items(
        self, configured_value: int
    ) -> None:
        """A misconfigured max_list_items of 0 or negative should clamp to 1."""
        middleware = ResponseSizeGuardMiddleware(max_list_items=configured_value)
        assert middleware.max_list_items == 1

    @pytest.mark.asyncio
    async def test_allows_small_response(self) -> None:
        """Should allow responses under the byte limit."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=25000)

        context = MagicMock()
        context.message.name = "list_charts"
        context.message.arguments = {}

        small_response = {"charts": [{"id": 1, "name": "test"}]}
        call_next = AsyncMock(return_value=small_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result == small_response
        call_next.assert_called_once_with(context)

    @pytest.mark.asyncio
    async def test_blocks_large_response(self) -> None:
        """Should block responses over the byte limit."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=100)  # Very low limit

        context = MagicMock()
        context.message.name = "list_charts"
        context.message.arguments = {"page_size": 100}

        large_response = {
            "charts": [{"id": i, "name": f"chart_{i}"} for i in range(1000)]
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            pytest.raises(ToolError) as exc_info,
        ):
            await middleware.on_call_tool(context, call_next)

        error_message = str(exc_info.value)
        assert "Response too large" in error_message
        assert "limit" in error_message.lower()

    @pytest.mark.asyncio
    async def test_skips_excluded_tools(self) -> None:
        """Should skip checking for excluded tools."""
        middleware = ResponseSizeGuardMiddleware(
            max_bytes=100, excluded_tools=["health_check"]
        )

        # Create mock context for excluded tool
        context = MagicMock()
        context.message.name = "health_check"
        context.message.arguments = {}

        # Create response that would exceed limit
        large_response = {"data": "x" * 10000}
        call_next = AsyncMock(return_value=large_response)

        # Should not raise even though response exceeds limit
        result = await middleware.on_call_tool(context, call_next)
        assert result == large_response

    @pytest.mark.asyncio
    async def test_logs_warning_at_threshold(self) -> None:
        """Should log warning when approaching limit.

        Mocks the size measurement to return a specific value above the
        warn threshold but below the hard limit.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=1000, warn_threshold_pct=80)

        context = MagicMock()
        context.message.name = "list_charts"
        context.message.arguments = {}

        response = {"data": "approaching the limit"}
        call_next = AsyncMock(return_value=response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=850,
            ),
            patch("superset.mcp_service.middleware.logger") as mock_logger,
        ):
            result = await middleware.on_call_tool(context, call_next)

        # Should return response (not blocked at 85% of limit)
        assert result == response
        mock_logger.warning.assert_called()

    @pytest.mark.asyncio
    async def test_error_includes_suggestions(self) -> None:
        """Should include suggestions in error message."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=100)

        context = MagicMock()
        context.message.name = "list_charts"
        context.message.arguments = {"page_size": 100}

        large_response = {"charts": [{"id": i} for i in range(1000)]}
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            pytest.raises(ToolError) as exc_info,
        ):
            await middleware.on_call_tool(context, call_next)

        error_message = str(exc_info.value)
        assert "1." in error_message
        # Should suggest reducing page_size
        assert "page_size" in error_message.lower() or "limit" in error_message.lower()

    @pytest.mark.asyncio
    async def test_unmeasurable_response_is_treated_as_oversized(self) -> None:
        """A response whose size cannot be measured must not slip through.

        The size helper never raises; it reports an unmeasurable response as
        larger than any limit, so the guard takes the oversized path even
        when ``max_bytes`` is configured above any fixed fallback value.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=10_000_000)

        context = MagicMock()
        context.message.name = "list_charts"
        context.message.arguments = {}
        call_next = AsyncMock(return_value={"charts": []})

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=UNMEASURABLE_RESPONSE_BYTES,
            ),
            pytest.raises(ToolError) as exc_info,
        ):
            await middleware.on_call_tool(context, call_next)

        assert "size could not be measured" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_logs_size_exceeded_event(self) -> None:
        """Should log to event logger when size exceeded."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=100)

        context = MagicMock()
        context.message.name = "list_charts"
        context.message.arguments = {}

        large_response = {"data": "x" * 10000}
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger") as mock_event_logger,
            pytest.raises(ToolError),
        ):
            await middleware.on_call_tool(context, call_next)

        mock_event_logger.log.assert_called()
        call_args = mock_event_logger.log.call_args
        assert call_args.kwargs["action"] == "mcp_response_size_exceeded"

    @pytest.mark.asyncio
    async def test_truncates_info_tool_instead_of_blocking(self) -> None:
        """Should truncate info tool responses instead of blocking them."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=1000)

        context = MagicMock()
        context.message.name = "get_dataset_info"
        context.message.arguments = {}

        # Large info tool response with a big description
        large_response = {
            "id": 1,
            "table_name": "test",
            "description": "x" * 50000,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        # Should return truncated response, not raise ToolError
        assert isinstance(result, dict)
        assert result["id"] == 1
        assert result["_response_truncated"] is True
        assert "[truncated" in result["description"]

    @pytest.mark.asyncio
    async def test_truncates_info_tool_under_small_byte_budget(self) -> None:
        """A budget below the fixed string clip must degrade, not block.

        Clipping a string to a fixed 500 chars can never fit a 500-byte
        budget, so the clip length has to follow the budget; otherwise the
        info tool raises ToolError instead of returning a truncated response.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "get_dataset_info"
        context.message.arguments = {}
        call_next = AsyncMock(
            return_value={"id": 1, "table_name": "test", "description": "x" * 50000}
        )

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["id"] == 1
        assert result["_response_truncated"] is True
        assert "[truncated" in result["description"]
        assert get_response_size_bytes(result) <= 500

    @pytest.mark.asyncio
    async def test_truncates_chart_info_with_large_form_data(self) -> None:
        """Should truncate get_chart_info with large form_data."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "get_chart_info"
        context.message.arguments = {}

        large_response = {
            "id": 1,
            "slice_name": "My Chart",
            "form_data": {f"key_{i}": f"value_{i}" for i in range(100)},
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["id"] == 1
        assert result["_response_truncated"] is True

    @pytest.mark.asyncio
    async def test_still_blocks_non_info_tools(self) -> None:
        """Should still block non-info tools that exceed limit."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=100)

        context = MagicMock()
        context.message.name = "list_charts"  # Not an info tool
        context.message.arguments = {}

        large_response = {"data": "x" * 10000}
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            pytest.raises(ToolError),
        ):
            await middleware.on_call_tool(context, call_next)

    @pytest.mark.asyncio
    async def test_logs_truncation_event(self) -> None:
        """Should log mcp_response_truncated event on successful truncation."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=1000)

        context = MagicMock()
        context.message.name = "get_dashboard_info"
        context.message.arguments = {}

        large_response = {
            "id": 1,
            "description": "x" * 50000,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger") as mock_event_logger,
        ):
            await middleware.on_call_tool(context, call_next)

        # Should log truncation event (not size_exceeded)
        mock_event_logger.log.assert_called()
        call_args = mock_event_logger.log.call_args
        assert call_args.kwargs["action"] == "mcp_response_truncated"

    @pytest.mark.asyncio
    async def test_truncates_dashboard_info_with_custom_max_list_items(self) -> None:
        """Should respect a custom max_list_items cap for get_dashboard_info.

        Regression test for the Medialab large-dashboard report: with the
        default hardcoded cap of 30, a dashboard's charts/native_filters
        lists were always truncated to 30 regardless of configuration. This
        verifies the cap is now threaded through from the middleware
        constructor rather than hardcoded.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=6000, max_list_items=50)

        context = MagicMock()
        context.message.name = "get_dashboard_info"
        context.message.arguments = {}

        large_response = {
            "id": 1,
            "dashboard_title": "x" * 2000,
            "charts": [{"id": i, "slice_name": f"chart_{i}"} for i in range(463)],
            "native_filters": [{"id": i, "name": f"filter_{i}"} for i in range(48)],
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["_response_truncated"] is True
        # Truncated to the custom cap (50), not the old hardcoded 30
        assert len(result["charts"]) == 50
        # native_filters (48 items) fits under the custom cap, untouched
        assert len(result["native_filters"]) == 48

    @pytest.mark.asyncio
    async def test_truncates_execute_sql_rows_instead_of_blocking(self) -> None:
        """execute_sql should truncate rows, not raise ToolError."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=1500)

        context = MagicMock()
        context.message.name = "execute_sql"
        context.message.arguments = {}

        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        large_response = {
            "status": "success",
            "rows": [row] * 200,
            "columns": [{"name": f"col_{i}", "type": "STRING"} for i in range(10)],
            "row_count": 200,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["_response_truncated"] is True
        assert len(result["rows"]) < 200
        assert isinstance(result.get("_truncation_notes"), list)
        assert result["_truncation_notes"]

    @pytest.mark.asyncio
    async def test_truncates_query_dataset_data_field(self) -> None:
        """query_dataset should truncate the 'data' list, not raise ToolError."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "query_dataset"
        context.message.arguments = {}

        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        large_response = {
            "dataset_id": 1,
            "dataset_name": "test",
            "data": [row] * 200,
            "row_count": 200,
            "summary": "",
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["_response_truncated"] is True
        assert len(result["data"]) < 200

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tool_name", ["query_dataset", "get_chart_data", "execute_sql"]
    )
    @pytest.mark.parametrize("row_width", [100, 1000])
    async def test_tight_row_budget_includes_truncation_metadata(
        self, tool_name: str, row_width: int
    ) -> None:
        """Return a bounded prefix, including zero rows when only metadata fits."""
        from superset.mcp_service.utils.response_size_utils import (
            get_response_size_bytes,
        )

        middleware = ResponseSizeGuardMiddleware(max_bytes=500)
        context = MagicMock()
        context.message.name = tool_name
        context.message.arguments = {}
        field = "rows" if tool_name == "execute_sql" else "data"
        response = {
            field: [{"value": "x" * row_width}] * 200,
            "row_count": 200,
            "summary": "200 rows returned",
            "warnings": ["Existing warning"],
            "truncated": False,
            "total_rows": 200,
        }
        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(
                context, AsyncMock(return_value=response)
            )

        assert get_response_size_bytes(result) <= 500
        assert result["row_count"] == len(result[field]) < 200
        assert bool(result[field]) is (row_width == 100)
        assert result["truncated"] is True
        assert result["warnings"][0] == "Existing warning"
        if tool_name == "query_dataset":
            assert result["total_rows"] is None
            assert f"{result['row_count']} rows returned" in result["summary"]
            assert "truncated" in result["summary"]
            assert len(result["warnings"]) == 2
            assert result["warnings"][-1] not in result["_truncation_notes"]

    @pytest.mark.asyncio
    async def test_truncates_get_chart_data_rows(self) -> None:
        """get_chart_data should truncate rows, not raise ToolError."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "get_chart_data"
        context.message.arguments = {}

        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        large_response = {
            "chart_id": 1,
            "chart_name": "test chart",
            "chart_type": "table",
            "data": [row] * 200,
            "row_count": 200,
            "summary": "",
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["_response_truncated"] is True
        assert len(result["data"]) < 200

    @pytest.mark.asyncio
    async def test_truncates_multi_query_chart_rows_across_whole_response(self) -> None:
        """All query results share the response's byte budget."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=1500)
        context = MagicMock()
        context.message.name = "get_chart_data"
        context.message.arguments = {}
        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        large_response = {
            "chart_id": 1,
            "data": [row] * 200,
            "row_count": 200,
            "query_results": [
                {"query_index": 0, "data": [row] * 200, "row_count": 200},
                {"query_index": 1, "data": [row] * 200, "row_count": 200},
            ],
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["_response_truncated"] is True
        assert all(query["data"] for query in result["query_results"])
        returned_counts = [len(query["data"]) for query in result["query_results"]]
        assert len(set(returned_counts)) == 1
        assert returned_counts[0] < 200
        assert [
            query["row_count"] for query in result["query_results"]
        ] == returned_counts

    @pytest.mark.asyncio
    async def test_multi_query_truncation_result_fits_budget(self) -> None:
        """The final multi-query truncation note stays within the byte budget."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=1500)
        context = MagicMock()
        context.message.name = "get_chart_data"
        context.message.arguments = {}
        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        response = {
            "chart_id": 1,
            "data": [row] * 200,
            "row_count": 200,
            "query_results": [
                {"query_index": 0, "data": [row] * 200, "row_count": 200},
                {"query_index": 1, "data": [row] * 200, "row_count": 200},
            ],
        }

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(
                context, AsyncMock(return_value=response)
            )

        assert isinstance(result, dict)
        assert get_response_size_bytes(result) <= 1500
        assert " of 400 rows returned" in result["_truncation_notes"][0]

    @pytest.mark.asyncio
    async def test_data_query_truncation_updates_row_count(self) -> None:
        """row_count should reflect the truncated count, not the original."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "execute_sql"
        context.message.arguments = {}

        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        large_response = {
            "status": "success",
            "rows": [row] * 200,
            "row_count": 200,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result["_response_truncated"] is True
        assert result["row_count"] == len(result["rows"])

    @pytest.mark.asyncio
    async def test_data_query_truncation_note_mentions_limit_clause(self) -> None:
        """Truncation note must tell the caller to add a LIMIT clause."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "execute_sql"
        context.message.arguments = {}

        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        large_response = {
            "status": "success",
            "rows": [row] * 200,
            "row_count": 200,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        notes = result.get("_truncation_notes", [])
        assert notes, "Should have at least one truncation note"
        assert any("LIMIT" in note for note in notes)

    @pytest.mark.asyncio
    async def test_data_query_truncation_logs_truncation_event(self) -> None:
        """Should log mcp_response_truncated (not size_exceeded) for query tools."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "execute_sql"
        context.message.arguments = {}

        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        large_response = {
            "status": "success",
            "rows": [row] * 200,
            "row_count": 200,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger") as mock_event_logger,
        ):
            await middleware.on_call_tool(context, call_next)

        mock_event_logger.log.assert_called()
        assert (
            mock_event_logger.log.call_args.kwargs["action"] == "mcp_response_truncated"
        )

    @pytest.mark.asyncio
    async def test_truncates_get_chart_data_csv_export(self) -> None:
        """CSV exports (data=[], payload in csv_data) should be truncated too."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=700)

        context = MagicMock()
        context.message.name = "get_chart_data"
        context.message.arguments = {}

        large_response: dict[str, Any] = {
            "chart_id": 1,
            "chart_name": "test chart",
            "chart_type": "table",
            "columns": [],
            "data": [],
            "row_count": 2000,
            "total_rows": 2000,
            "truncated": False,
            "row_limit": 10000,
            "limit_reached": False,
            "summary": "",
            "csv_data": "col_0,col_1\n" + ("value,value\n" * 2000),
            "format": "csv",
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["_response_truncated"] is True
        assert len(result["csv_data"]) < len(large_response["csv_data"])

        assert result["truncated"] is True
        assert result["row_count"] == len(result["csv_data"].splitlines()) - 1
        assert result["total_rows"] == 2000
        assert result["row_limit"] == 10000
        assert result["limit_reached"] is False
        assert get_response_size_bytes(result) <= 700

    @pytest.mark.asyncio
    async def test_csv_large_cell_keeps_fitting_prefix(self) -> None:
        """A valid oversized CSV cell must not turn truncation into a tool error."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=1000)
        context = MagicMock()
        context.message.name = "get_chart_data"
        context.message.arguments = {}
        response = {
            "data": [],
            "csv_data": "value\r\nsmall\r\n" + "x" * 131073 + "\r\n",
            "format": "csv",
            "row_count": 2,
            "total_rows": 2,
            "truncated": False,
        }
        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(
                context, AsyncMock(return_value=response)
            )

        assert result["csv_data"] == "value\r\nsmall\r\n"
        assert result["row_count"] == 1
        assert result["total_rows"] == 2
        assert result["truncated"] is True
        assert get_response_size_bytes(result) <= 1000

    @pytest.mark.asyncio
    async def test_data_query_blocks_when_metadata_exceeds_limit(self) -> None:
        """Should raise ToolError, not ship an over-budget response.

        Even the empty-row response needs truncation metadata. The middleware
        must reject it if that metadata alone exceeds the byte limit.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=50)

        context = MagicMock()
        context.message.name = "execute_sql"
        context.message.arguments = {}

        huge_row = {"col": "x" * 5000}
        large_response = {
            "status": "success",
            "rows": [huge_row] * 3,
            "row_count": 3,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            pytest.raises(ToolError),
        ):
            await middleware.on_call_tool(context, call_next)

    @pytest.mark.asyncio
    async def test_multi_query_metadata_fits_without_any_rows(self) -> None:
        """Multi-query charts can return their metadata when no row fits."""
        from superset.mcp_service.utils.response_size_utils import (
            get_response_size_bytes,
        )

        context = MagicMock()
        context.message.name = "get_chart_data"
        context.message.arguments = {}
        response = {
            "data": [{"value": "x" * 1000}],
            "row_count": 1,
            "query_results": [
                {"data": [{"value": "x" * 1000}], "row_count": 1},
                {"data": [{"value": "y" * 1000}], "row_count": 1},
            ],
        }
        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await ResponseSizeGuardMiddleware(max_bytes=500).on_call_tool(
                context, AsyncMock(return_value=response)
            )
        assert get_response_size_bytes(result) <= 500
        assert result["data"] == []
        assert result["row_count"] == 0
        assert all(query["data"] == [] for query in result["query_results"])
        assert all(query["row_count"] == 0 for query in result["query_results"])
        assert "0 of 2 rows" in result["_truncation_notes"][0]

    @pytest.mark.asyncio
    async def test_data_query_under_limit_passes_through(self) -> None:
        """Small query results should pass through unchanged."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=25000)

        context = MagicMock()
        context.message.name = "execute_sql"
        context.message.arguments = {}

        small_response = {
            "status": "success",
            "rows": [{"a": 1, "b": 2}] * 3,
            "row_count": 3,
        }
        call_next = AsyncMock(return_value=small_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result == small_response
        assert "_response_truncated" not in result

    @pytest.mark.asyncio
    async def test_update_chart_write_committed_before_size_check_still_succeeds(
        self,
    ) -> None:
        """A committed update_chart write must never surface as ToolError.

        UpdateChartCommand.run() commits the write (via @transaction) before
        the middleware ever inspects the response size -- call_next below
        mutates ``chart_state`` the same way, then returns an oversized
        payload. The guard must report success with a truncation marker so a
        retrying agent doesn't replay an already-successful mutation.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_chart"
        context.message.arguments = {"identifier": 42}

        chart_state = {"slice_name": "Original"}

        async def call_next_committing_write(_ctx: Any) -> dict[str, Any]:
            # Mirrors the real tool: the DB write commits here, before the
            # middleware ever sees the (oversized) response.
            chart_state["slice_name"] = "Updated Q1 Revenue"
            return {
                "chart": {
                    "id": 42,
                    "slice_name": "Updated Q1 Revenue",
                    "url": "http://example.test/explore/?slice_id=42",
                },
                "success": True,
                "error": None,
                "form_data": {f"key_{i}": f"value_{i}" for i in range(100)},
            }

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next_committing_write)

        # The write committed regardless of what the guard does afterward.
        assert chart_state["slice_name"] == "Updated Q1 Revenue"
        # The guard must not report the completed write as a failure.
        assert isinstance(result, dict)
        assert result["success"] is True
        assert result["chart"]["id"] == 42
        assert result.get("_response_truncated") is True

    @pytest.mark.asyncio
    async def test_committed_write_falls_back_to_minimal_response_not_error(
        self,
    ) -> None:
        """If truncation somehow still can't fit, a committed write must
        degrade to a minimal success response rather than ever raising
        ToolError -- unlike INFO_TOOLS, which fall through to a hard error
        in this situation (see test_still_blocks_non_info_tools)."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_chart"
        context.message.arguments = {"identifier": 7}

        large_response = {
            "chart": {"id": 7, "slice_name": "Wide Table", "url": "http://x"},
            "success": True,
            "error": None,
            "form_data": {f"key_{i}": f"value_{i}" for i in range(200)},
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            # Keep every estimate over budget, including both _fits checks,
            # to exercise the minimal fallback and its full shrink path.
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=600,
            ),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["success"] is True
        assert result["chart"]["id"] == 7
        assert result.get("_response_truncated") is True
        # The note must not claim the write "committed" -- update_chart
        # defaults to generate_preview=True, which persists nothing.
        note = result["_truncation_notes"][0]
        assert "was not rolled back by this size limit" in note
        assert "committed" not in note

    def test_minimal_response_already_fits_without_shrinking(self) -> None:
        """A minimal payload that fits must retain its fields without clipping."""
        from superset.mcp_service.utils.response_size_utils import COMMITTED_WRITE_SPECS

        middleware = ResponseSizeGuardMiddleware(max_bytes=500)
        minimal = {
            "chart": {"id": 7, "description": "Keep this non-identity field"},
            "success": True,
            "_response_truncated": True,
            "_truncation_notes": ["Non-essential fields were dropped."],
        }
        original = utils_json.loads(utils_json.dumps(minimal))

        assert get_response_size_bytes(minimal) <= 500
        middleware._shrink_minimal_response(
            minimal, COMMITTED_WRITE_SPECS["update_chart"]
        )

        assert minimal == original

    @pytest.mark.parametrize("oversized_field", ["chart", "error", "explore_url"])
    def test_minimal_response_shrinks_with_real_estimates(
        self, oversized_field: str
    ) -> None:
        """Real over-budget measurements must drive reduction, not mock errors."""
        from superset.mcp_service.utils.response_size_utils import (
            COMMITTED_WRITE_SPECS,
        )

        middleware = ResponseSizeGuardMiddleware(max_bytes=2000)
        minimal: dict[str, Any] = {
            "chart": {"id": 7, "is_unsaved_state": True},
            "success": False,
            "error": {"message": "Query failed"},
            "explore_url": "/explore/",
            "_response_truncated": True,
            "_truncation_notes": [],
        }
        if oversized_field == "chart":
            minimal["chart"].update(slice_name="N" * 40000, query_context="Q" * 40000)
        elif oversized_field == "error":
            minimal["error"].update(
                details="D" * 40000, query_info={"sql": "S" * 40000}
            )
        else:
            minimal["explore_url"] = "http://host/explore/?key=" + "k" * 40000

        assert get_response_size_bytes(minimal) > middleware.max_bytes
        with patch(
            "superset.mcp_service.middleware.get_response_size_bytes",
            wraps=get_response_size_bytes,
        ) as estimate:
            middleware._shrink_minimal_response(
                minimal, COMMITTED_WRITE_SPECS["update_chart"]
            )

        assert estimate.call_count == 2
        assert get_response_size_bytes(minimal) <= middleware.max_bytes
        assert minimal["chart"] == {
            "id": 7,
            "is_unsaved_state": True,
            **(
                {"slice_name": "N" * 200 + "... [truncated]"}
                if oversized_field == "chart"
                else {}
            ),
        }
        assert minimal["success"] is False
        assert minimal["error"]["message"] == "Query failed"
        assert "query_info" not in minimal["error"]

    @pytest.mark.parametrize(
        "changed_fields, retained",
        [
            ([], True),
            (["css", "dashboard_title"], True),
            (["x" * 10] * 20, True),
            (["x" * 201], False),
            (["x" * 11] * 20, False),
            ([""] * 21, False),
            ([{"field": "css"}], False),
            (["css", 1], False),
        ],
    )
    def test_minimal_response_retains_only_bounded_string_lists(
        self, changed_fields: list[Any], retained: bool
    ) -> None:
        """Keep useful patch confirmations without admitting unbounded lists."""
        from superset.mcp_service.utils.response_size_utils import COMMITTED_WRITE_SPECS

        middleware = ResponseSizeGuardMiddleware(max_bytes=2000)
        spec = COMMITTED_WRITE_SPECS["update_dashboard"]
        minimal = middleware._select_confirmation_fields(
            {
                "dashboard": {"id": 7, "dashboard_title": "D" * 40000},
                "changed_fields": changed_fields,
                "error": None,
            },
            spec,
        )
        minimal["_truncation_notes"] = []
        middleware._shrink_minimal_response(minimal, spec)

        assert ("changed_fields" in minimal) is retained
        if retained:
            assert minimal["changed_fields"] == changed_fields
        assert minimal["dashboard"]["id"] == 7
        assert get_response_size_bytes(minimal) <= 2000

    @pytest.mark.asyncio
    async def test_update_dashboard_committed_write_is_not_hard_blocked(
        self,
    ) -> None:
        """A committed update_dashboard write must never surface as ToolError.

        update_dashboard commits (``db.session.commit()``) before it builds
        UpdateDashboardResponse, so by the time the size guard runs the
        dashboard is already written -- the same invariant that puts
        update_chart on this path. Hard-blocking here would report a
        completed write as a failure and let a retrying client replay it.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_dashboard"
        context.message.arguments = {"identifier": 42}

        dashboard_state = {"dashboard_title": "Original"}

        async def call_next_committing_write(_ctx: Any) -> dict[str, Any]:
            # Mirrors the real tool: the commit happens here, before the
            # middleware ever sees the (oversized) response.
            dashboard_state["dashboard_title"] = "Q1 Revenue"
            return {
                "dashboard": {
                    "id": 42,
                    "uuid": "dash-uuid",
                    "dashboard_title": "Q1 Revenue",
                    "url": "/superset/dashboard/42/",
                },
                "dashboard_url": "/superset/dashboard/42/",
                "changed_fields": ["dashboard_title"],
                "error": None,
                "position_json": {f"key_{i}": f"value_{i}" for i in range(200)},
            }

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next_committing_write)

        assert dashboard_state["dashboard_title"] == "Q1 Revenue"
        assert isinstance(result, dict)
        assert result["dashboard"]["id"] == 42
        assert result.get("_response_truncated") is True

    @pytest.mark.asyncio
    async def test_update_dashboard_identifying_field_survives_nuclear_phase(
        self,
    ) -> None:
        """The protected field must follow the tool, not a hardcoded 'chart'.

        Phase 5 empties every unprotected dict, so protecting 'chart' on a
        dashboard response would protect nothing and clear the very field
        that says which dashboard was written.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_dashboard"
        context.message.arguments = {"identifier": 7}

        large_response: dict[str, Any] = {
            "dashboard": {
                "id": 7,
                "uuid": "dash-uuid",
                "dashboard_title": "Wide Dashboard",
            },
            "dashboard_url": "/superset/dashboard/7/",
            "changed_fields": ["css"],
            "error": None,
        }
        # Dicts small enough to escape Phase 4's summarizer (<= 20 keys) and
        # strings short enough to escape the Phase 1/3 clippers, but together
        # far over budget -- so truncation has to reach Phase 5, the only
        # phase that would empty the 'dashboard' dict.
        for index in range(6):
            large_response[f"filter_scope_{index}"] = {
                f"key_{i}": "v" * 100 for i in range(20)
            }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        # The write confirmation survived the destructive phases intact.
        assert result["dashboard"]["id"] == 7
        assert result["dashboard"]["dashboard_title"] == "Wide Dashboard"

    @pytest.mark.asyncio
    async def test_minimal_response_adds_no_fields_the_schema_lacks(
        self,
    ) -> None:
        """The minimal confirmation must not invent chart-shaped fields.

        UpdateDashboardResponse declares no ``chart``, ``explore_url`` or
        ``success``; synthesizing them would hand the caller a payload its
        own output schema does not describe.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_dashboard"
        context.message.arguments = {"identifier": 7}

        large_response = {
            "dashboard": {"id": 7, "dashboard_title": "D" * 40000},
            "dashboard_url": "/superset/dashboard/7/",
            "changed_fields": ["css"],
            "error": None,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            # Force the minimal-response fallback to be the path under test.
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=600,
            ),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        for absent in ("chart", "explore_url", "success"):
            assert absent not in result
        # ...while still confirming which dashboard was written, bounded.
        assert result["dashboard"]["id"] == 7
        assert get_response_size_bytes(result) <= 2000
        assert result["changed_fields"] == ["css"]
        assert "re-read the dashboard" in result["_truncation_notes"][0]

    @pytest.mark.asyncio
    async def test_minimal_response_is_bounded_by_every_unbounded_field(
        self,
    ) -> None:
        """The minimal confirmation must be small whichever field was huge.

        Reducing ``chart`` to identifying fields is not by itself enough:
        ``error``, ``explore_url`` and the identifying ``slice_name``/``url``
        scalars are all free-form strings copied verbatim from the
        untruncated payload, so any one of them can keep the "minimal"
        response far over budget.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_chart"
        context.message.arguments = {"identifier": 7}

        # Each of these fields survives the chart-to-identifying-fields
        # reduction, so each one alone must still be cut down.
        large_response = {
            "chart": {
                "id": 7,
                "uuid": "abc",
                "slice_name": "N" * 40000,
                "url": "/explore/?slice_id=7",
                "query_context": "Q" * 40000,
            },
            "success": True,
            "error": "E" * 40000,
            "explore_url": "http://host/explore/?form_data_key=" + "k" * 40000,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            # Keep every estimate over budget, including both _fits checks,
            # to exercise the minimal fallback and its full shrink path.
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=600,
            ),
        ):
            result = await middleware.on_call_tool(context, call_next)

        # The write confirmation survives: the caller still learns what was
        # written, which is the entire point of this fallback.
        assert isinstance(result, dict)
        assert result["success"] is True
        assert result["chart"]["id"] == 7
        assert result["chart"]["uuid"] == "abc"

        # ...but nothing unbounded rides along with it.
        assert get_response_size_bytes(result) <= 2000
        for value in (
            result["chart"]["slice_name"],
            result["error"],
            result["explore_url"],
        ):
            assert len(value) < 300

    @pytest.mark.asyncio
    async def test_minimal_response_bounds_structured_error_object(self) -> None:
        """``error`` is a nested model, not a string, in every real response.

        ``update_chart`` returns ``GenerateChartResponse``, whose ``error`` is
        a ``ChartGenerationError`` -- so once the ToolResult payload is parsed
        it reaches the guard as a dict carrying unbounded ``query_info`` and
        ``validation_errors``. Treating ``error`` as a string would bound only
        a shape the tools never emit and leave the real one to blow the limit.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_chart"
        context.message.arguments = {"request": {"identifier": 7}}

        large_response = {
            "chart": {"id": 7, "uuid": "abc", "slice_name": "Chart"},
            "success": False,
            "error": {
                "error_type": "execution",
                "message": "Query failed",
                "error": "Query failed",
                "details": "D" * 40000,
                "validation_errors": [
                    {"field": f"f_{i}", "message": "M" * 200} for i in range(200)
                ],
                "query_info": {"sql": "S" * 40000},
            },
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=600,
            ),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert get_response_size_bytes(result) <= 2000

        # The error still identifies itself -- only the unbounded context goes.
        assert result["error"]["error_type"] == "execution"
        assert result["error"]["message"] == "Query failed"
        assert "query_info" not in result["error"]
        assert "validation_errors" not in result["error"]
        assert len(result["error"]["details"]) < 300
        assert "[truncated]" in result["error"]["details"]

    @pytest.mark.asyncio
    async def test_minimal_response_keeps_unsaved_state_flag(self) -> None:
        """Shrinking must not drop the preview-vs-persisted signal.

        update_chart defaults to ``generate_preview=True``, which caches an
        unsaved preview and persists nothing; ``chart.is_unsaved_state`` is
        how the caller tells that apart from a persisted write. Reducing the
        chart to identifying fields must keep it, or the size guard turns a
        preview into something indistinguishable from a committed update.
        """
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_chart"
        context.message.arguments = {"request": {"identifier": 7}}

        large_response = {
            "chart": {
                "id": 7,
                "slice_name": "Preview",
                "url": "/explore/?form_data_key=abc",
                "is_unsaved_state": True,
                "form_data": {f"key_{i}": "v" * 200 for i in range(200)},
            },
            "success": True,
            "error": None,
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=600,
            ),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["chart"]["is_unsaved_state"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tool_name", ["get_dashboard_info", "get_chart_sql", "execute_sql"]
    )
    async def test_opaque_tool_result_is_blocked_not_returned_as_dict(
        self,
        tool_name: str,
    ) -> None:
        """An unparseable ToolResult must not degrade to a dict on any path.

        truncate_oversized_response would model_dump() the ToolResult wrapper
        itself and the middleware would hand FastMCP a plain dict, failing in
        to_mcp_result(). Declining to truncate surfaces the normal size-limit
        error instead.
        """
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent

        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = tool_name
        context.message.arguments = {}

        opaque = ToolResult(content=[TextContent(type="text", text="<html>" * 500)])
        call_next = AsyncMock(return_value=opaque)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=600,
            ),
            patch.object(
                ToolResult, "model_dump", wraps=opaque.model_dump
            ) as model_dump,
            pytest.raises(ToolError),
        ):
            await middleware.on_call_tool(context, call_next)

        model_dump.assert_not_called()

    @pytest.mark.asyncio
    async def test_committed_write_fallback_rewraps_unparseable_tool_result(
        self,
    ) -> None:
        """An unparseable ToolResult must still come back as a ToolResult.

        Returning a bare dict here would fail in FastMCP's
        ``to_mcp_result()``, surfacing the completed write as an internal
        error -- exactly what this fallback exists to prevent.
        """
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent

        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "update_chart"
        context.message.arguments = {"identifier": 7}

        # Not valid JSON, so _extract_payload_from_tool_result returns None.
        unparseable = ToolResult(
            content=[TextContent(type="text", text="<not json>" * 500)]
        )
        call_next = AsyncMock(return_value=unparseable)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.middleware.get_response_size_bytes",
                return_value=600,
            ),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, ToolResult)
        payload = utils_json.loads(result.content[0].text)
        assert payload["success"] is True
        assert payload["_response_truncated"] is True

    @pytest.mark.asyncio
    async def test_truncates_get_chart_sql_by_bisecting_sql_field(self) -> None:
        """get_chart_sql has no limit/row lever -- the oversized 'sql' field
        itself must be bisected down instead of hard-blocking or emitting
        the unactionable 'Reduction needed: ~0%' guidance."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=500)

        context = MagicMock()
        context.message.name = "get_chart_sql"
        context.message.arguments = {"identifier": 5}

        large_response: dict[str, Any] = {
            "chart_id": 5,
            "chart_name": "Revenue by Region",
            "sql": "SELECT " + ", ".join(f"col_{i}" for i in range(2000)),
            "language": "sql",
        }
        call_next = AsyncMock(return_value=large_response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, dict)
        assert result["chart_id"] == 5
        assert result["_response_truncated"] is True
        assert 0 < len(result["sql"]) < len(large_response["sql"])


class TestCreateResponseSizeGuardMiddleware:
    """Test create_response_size_guard_middleware factory function."""

    def test_default_config_checks_chart_preview(self) -> None:
        """Only PNG responses may use the separate image budget."""
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = MCP_RESPONSE_SIZE_CONFIG

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            middleware = create_response_size_guard_middleware()

        assert middleware is not None
        assert middleware.png_max_bytes == 1_000_000
        assert "get_chart_preview" not in middleware.excluded_tools
        assert "health_check" in middleware.excluded_tools

    def test_creates_middleware_when_enabled(self) -> None:
        """Should create middleware when enabled in config."""
        mock_config = {
            "enabled": True,
            "max_bytes": 30000,
            "png_max_bytes": 250000,
            "warn_threshold_pct": 75,
            "excluded_tools": ["health_check"],
        }

        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_config

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            middleware = create_response_size_guard_middleware()

        assert middleware is not None
        assert isinstance(middleware, ResponseSizeGuardMiddleware)
        assert middleware.max_bytes == 30000
        assert middleware.png_max_bytes == 250000
        assert middleware.warn_threshold_pct == 75
        assert "health_check" in middleware.excluded_tools

    def test_returns_none_when_disabled(self) -> None:
        """Should return None when disabled in config."""
        mock_config = {"enabled": False}

        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_config

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            middleware = create_response_size_guard_middleware()

        assert middleware is None

    def test_uses_defaults_when_config_missing(self) -> None:
        """Should use defaults when config values are missing."""
        mock_config = {"enabled": True}  # Only enabled, no other values

        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_config

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            middleware = create_response_size_guard_middleware()

        assert middleware is not None
        assert middleware.max_bytes == 50_000  # Default
        assert middleware.warn_threshold_pct == 80  # Default

    def test_falls_back_to_default_when_max_list_items_is_none(self) -> None:
        """A config explicitly set to None (not just missing) shouldn't crash.

        `dict.get(key, default)` only falls back when the key is absent, so
        an operator setting MCP_RESPONSE_SIZE_CONFIG["max_list_items"] = None
        would otherwise reach `int(None)` and raise TypeError.
        """
        mock_config = {"enabled": True, "max_list_items": None}

        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_config

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            middleware = create_response_size_guard_middleware()

        assert middleware is not None
        assert middleware.max_list_items == DEFAULT_MAX_LIST_ITEMS

    def test_falls_back_to_default_when_max_list_items_is_non_numeric(self) -> None:
        """A non-numeric config value (e.g. a typo in superset_config.py)
        should fall back to the default instead of raising ValueError and
        aborting middleware initialization.
        """
        mock_config = {"enabled": True, "max_list_items": "many"}

        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_config

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            middleware = create_response_size_guard_middleware()

        assert middleware is not None
        assert middleware.max_list_items == DEFAULT_MAX_LIST_ITEMS

    def test_handles_exception_gracefully(self) -> None:
        """Should return None on expected configuration exceptions."""
        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            side_effect=ImportError("Config error"),
        ):
            middleware = create_response_size_guard_middleware()

        assert middleware is None


class TestExtractPayloadFromToolResult:
    """Tests for _extract_payload_from_tool_result static method."""

    def _make_tool_result(self, text: str, meta: dict[str, Any] | None = None) -> Any:
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent

        return ToolResult(
            content=[TextContent(type="text", text=text)],
            meta=meta,
        )

    def test_extracts_dict_payload(self) -> None:
        """Should parse the JSON text inside content[0] and return the dict."""
        from superset.utils import json

        payload = {"id": 1, "name": "test", "charts": [1, 2, 3]}
        tool_result = self._make_tool_result(json.dumps(payload))

        result = ResponseSizeGuardMiddleware._extract_payload_from_tool_result(
            tool_result
        )

        assert result is not None
        assert result == payload

    def test_returns_none_for_plain_dict(self) -> None:
        """Should return None when given a plain dict (not a ToolResult)."""
        assert (
            ResponseSizeGuardMiddleware._extract_payload_from_tool_result(
                {"key": "val"}
            )
            is None
        )

    def test_returns_none_for_string(self) -> None:
        """Should return None when given a plain string."""
        assert (
            ResponseSizeGuardMiddleware._extract_payload_from_tool_result("string")
            is None
        )

    def test_returns_none_for_list(self) -> None:
        """Should return None when given a plain list."""
        assert (
            ResponseSizeGuardMiddleware._extract_payload_from_tool_result([1, 2, 3])
            is None
        )

    def test_returns_none_for_none(self) -> None:
        """Should return None when given None."""
        assert (
            ResponseSizeGuardMiddleware._extract_payload_from_tool_result(None) is None
        )

    def test_returns_none_when_payload_is_list(self) -> None:
        """Should return None when JSON payload is a list, not a dict."""
        from superset.utils import json

        tool_result = self._make_tool_result(json.dumps([{"id": 1}, {"id": 2}]))

        result = ResponseSizeGuardMiddleware._extract_payload_from_tool_result(
            tool_result
        )

        assert result is None

    def test_returns_none_for_invalid_json(self) -> None:
        """Should return None when content text is not valid JSON."""
        tool_result = self._make_tool_result("not valid {{{json")

        result = ResponseSizeGuardMiddleware._extract_payload_from_tool_result(
            tool_result
        )

        assert result is None

    def test_returns_none_for_empty_text(self) -> None:
        """Should return None when content[0].text is empty."""
        tool_result = self._make_tool_result("")

        result = ResponseSizeGuardMiddleware._extract_payload_from_tool_result(
            tool_result
        )

        assert result is None

    def test_returns_none_for_empty_content(self) -> None:
        """Should return None when ToolResult has no content items."""
        from fastmcp.tools import ToolResult

        tool_result = ToolResult(content=[], meta=None)

        result = ResponseSizeGuardMiddleware._extract_payload_from_tool_result(
            tool_result
        )

        assert result is None


class TestRewrapAsToolResult:
    """Tests for _rewrap_as_tool_result static method."""

    def _make_tool_result(
        self, payload: dict[str, Any], meta: dict[str, Any] | None = None
    ) -> Any:
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent

        from superset.utils import json

        return ToolResult(
            content=[TextContent(type="text", text=json.dumps(payload))],
            meta=meta,
        )

    def test_returns_tool_result_with_serialized_payload(self) -> None:
        """Should return a ToolResult whose content[0].text is the JSON payload."""
        from fastmcp.tools import ToolResult

        from superset.utils import json

        original = self._make_tool_result({"old": "data"})
        new_payload = {"id": 1, "name": "truncated", "_response_truncated": True}

        result = ResponseSizeGuardMiddleware._rewrap_as_tool_result(
            new_payload, original
        )

        assert isinstance(result, ToolResult)
        assert result.content[0].type == "text"
        reparsed = json.loads(result.content[0].text)
        assert reparsed == new_payload

    def test_preserves_meta_from_original_tool_result(self) -> None:
        """Should copy meta from the original ToolResult."""
        from fastmcp.tools import ToolResult

        meta = {"request_id": "abc-123", "trace": "xyz"}
        original = self._make_tool_result({"key": "val"}, meta=meta)

        result = ResponseSizeGuardMiddleware._rewrap_as_tool_result(
            {"key": "val"}, original
        )

        assert isinstance(result, ToolResult)
        assert result.meta == meta

    def test_sets_meta_none_for_non_tool_result_original(self) -> None:
        """Should set meta=None when original is not a ToolResult."""
        from fastmcp.tools import ToolResult

        result = ResponseSizeGuardMiddleware._rewrap_as_tool_result(
            {"key": "val"}, {"not": "a ToolResult"}
        )

        assert isinstance(result, ToolResult)
        assert result.meta is None


class TestToolResultWrapping:
    """Integration tests for ToolResult unwrap/truncate/rewrap in on_call_tool."""

    def _make_tool_result(
        self, payload: dict[str, Any], meta: dict[str, Any] | None = None
    ) -> Any:
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent

        from superset.utils import json

        return ToolResult(
            content=[TextContent(type="text", text=json.dumps(payload))],
            meta=meta,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name", ["get_dashboard_info", "get_chart_data", "query_dataset"]
    )
    async def test_truncation_keeps_structured_and_text_content_in_sync(
        self, name: str
    ) -> None:
        from superset.utils import json

        middleware = ResponseSizeGuardMiddleware()
        context = MagicMock()
        context.message.name = name
        context.message.arguments = {}
        payload = (
            {"id": 1, "description": "x" * 60_000}
            if name == "get_dashboard_info"
            else {"data": [{"value": "x" * 300}] * 200, "row_count": 200}
        )
        original = self._make_tool_result(payload, meta={"request_id": "abc"})
        original.structured_content = payload

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(
                context, AsyncMock(return_value=original)
            )

        truncated = json.loads(result.content[0].text)
        assert truncated["_response_truncated"] is True
        assert get_response_size_bytes(truncated) < get_response_size_bytes(payload)
        assert result.structured_content == truncated
        assert result.meta == original.meta

    @pytest.mark.asyncio
    async def test_info_byte_limit_includes_truncation_notes(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The columns fit after clipping, but the detailed note puts them over."""
        from fastmcp.tools import ToolResult

        from superset.mcp_service.dataset.schemas import DatasetInfo, TableColumnInfo
        from superset.mcp_service.utils.response_size_utils import (
            get_response_size_bytes,
        )

        context = MagicMock()
        context.message.name = "get_dataset_info"
        payload = DatasetInfo(
            id=10,
            table_name="sales",
            columns=[
                TableColumnInfo(column_name=f"c{i:03d}", description="x" * 339)
                for i in range(120)
            ],
        ).model_dump(mode="json", by_alias=True)
        guard = ResponseSizeGuardMiddleware(max_list_items=100)
        # Include list-count evidence when choosing the boundary: short notes
        # must fit without requiring another cut of the selected columns.
        selected = {
            **payload,
            "columns": payload["columns"][: guard.max_list_items],
            "_response_truncated": True,
            "_truncation_notes": ["Partial result. Narrow the request."],
        }
        guard._report_truncated_lists("get_dataset_info", payload, selected, None)
        guard = ResponseSizeGuardMiddleware(max_bytes=get_response_size_bytes(selected))

        original = ToolResult(structured_content=payload)
        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch(
                "superset.mcp_service.middleware.event_logger", new_callable=MagicMock
            ) as logger,
        ):
            result = await guard.on_call_tool(context, AsyncMock(return_value=original))

        text = result.content[0].text
        size = len(text.encode("utf-8"))
        assert size <= guard.max_bytes
        assert result.structured_content == utils_json.loads(text)
        assert result.structured_content["_response_truncated"] is True
        assert result.structured_content["_truncation_notes"]
        assert (
            result.structured_content["columns"]
            == payload["columns"][: guard.max_list_items]
        )
        audit = logger.log.call_args.kwargs["curated_payload"]
        assert audit["truncated_bytes"] == size
        assert "columns" in audit["truncation_notes"][0]
        assert (
            audit["truncation_notes"] != result.structured_content["_truncation_notes"]
        )
        assert audit["truncation_notes"][0] in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"id": 1, "description": "x" * 1000}, id="warning-too-large"),
            pytest.param(
                {"id": 1, **{f"field_{i}": i for i in range(10)}},
                id="nothing-to-truncate",
            ),
        ],
    )
    async def test_info_rejects_payload_that_cannot_fit(
        self, payload: dict[str, Any]
    ) -> None:
        guard = ResponseSizeGuardMiddleware(max_bytes=100)
        context = MagicMock()
        context.message.name = "get_dataset_info"
        context.message.arguments = {}
        original = self._make_tool_result(payload)
        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch(
                "superset.mcp_service.middleware.event_logger", new_callable=MagicMock
            ),
            pytest.raises(ToolError),
        ):
            await guard.on_call_tool(context, AsyncMock(return_value=original))

    @pytest.mark.asyncio
    async def test_info_tool_result_is_truncated_and_rewrapped(self) -> None:
        """Truncate a ToolResult-wrapped info response and return a ToolResult."""
        from fastmcp.tools import ToolResult

        from superset.utils import json

        middleware = ResponseSizeGuardMiddleware(max_bytes=1000)
        context = MagicMock()
        context.message.name = "get_dataset_info"
        context.message.arguments = {}

        large_payload = {"id": 1, "table_name": "test", "description": "x" * 50000}
        tool_result = self._make_tool_result(large_payload)
        call_next = AsyncMock(return_value=tool_result)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        # Must return a ToolResult, not a raw dict
        assert isinstance(result, ToolResult)
        assert result.structured_content is None
        reparsed = json.loads(result.content[0].text)
        assert reparsed["id"] == 1
        assert reparsed["_response_truncated"] is True
        assert "[truncated" in reparsed["description"]

    @pytest.mark.asyncio
    async def test_small_tool_result_passes_through_unchanged(self) -> None:
        """Should return the original ToolResult when within the byte limit."""

        middleware = ResponseSizeGuardMiddleware(max_bytes=25000)
        context = MagicMock()
        context.message.name = "get_chart_info"
        context.message.arguments = {}

        small_payload = {"id": 1, "name": "My Chart"}
        tool_result = self._make_tool_result(small_payload)
        call_next = AsyncMock(return_value=tool_result)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result is tool_result

    @pytest.mark.asyncio
    async def test_large_non_info_tool_result_is_blocked(self) -> None:
        """Should raise ToolError for a non-info ToolResult that exceeds the limit."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=100)
        context = MagicMock()
        context.message.name = "list_charts"
        context.message.arguments = {}

        large_payload = {
            "charts": [{"id": i, "name": f"chart_{i}"} for i in range(500)]
        }
        tool_result = self._make_tool_result(large_payload)
        call_next = AsyncMock(return_value=tool_result)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            pytest.raises(ToolError),
        ):
            await middleware.on_call_tool(context, call_next)

    @pytest.mark.asyncio
    async def test_data_query_tool_result_is_truncated_and_rewrapped(self) -> None:
        """Truncate a ToolResult-wrapped execute_sql response and re-wrap it.

        Regression test for the production path: FastMCP always wraps tool
        return values in ToolResult before middleware sees them, so
        data-query truncation must be exercised through that wrapper, not
        just against a plain dict.
        """
        from fastmcp.tools import ToolResult

        from superset.utils import json

        middleware = ResponseSizeGuardMiddleware(max_bytes=500)
        context = MagicMock()
        context.message.name = "execute_sql"
        context.message.arguments = {}

        row = {f"col_{i}": f"value_{i}" for i in range(10)}
        large_payload = {
            "status": "success",
            "rows": [row] * 200,
            "row_count": 200,
        }
        tool_result = self._make_tool_result(large_payload)
        call_next = AsyncMock(return_value=tool_result)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, ToolResult)
        reparsed = json.loads(result.content[0].text)
        assert reparsed["_response_truncated"] is True
        assert len(reparsed["rows"]) < 200

    @pytest.mark.asyncio
    async def test_meta_preserved_after_truncation(self) -> None:
        """Should preserve the original ToolResult meta through truncation."""
        from fastmcp.tools import ToolResult

        from superset.utils import json

        middleware = ResponseSizeGuardMiddleware(max_bytes=1000)
        context = MagicMock()
        context.message.name = "get_dashboard_info"
        context.message.arguments = {}

        meta = {"request_id": "abc-123"}
        large_payload = {"id": 1, "title": "My Dashboard", "description": "x" * 50000}
        tool_result = self._make_tool_result(large_payload, meta=meta)
        call_next = AsyncMock(return_value=tool_result)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert isinstance(result, ToolResult)
        assert result.meta == meta
        reparsed = json.loads(result.content[0].text)
        assert reparsed["_response_truncated"] is True


class TestMiddlewareIntegration:
    """Integration tests for middleware behavior."""

    @pytest.mark.asyncio
    async def test_pydantic_model_response(self) -> None:
        """Should handle Pydantic model responses."""
        from pydantic import BaseModel

        class ChartInfo(BaseModel):
            id: int
            name: str

        middleware = ResponseSizeGuardMiddleware(max_bytes=25000)

        context = MagicMock()
        context.message.name = "get_chart_info"
        context.message.arguments = {}

        response = ChartInfo(id=1, name="Test Chart")
        call_next = AsyncMock(return_value=response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result == response

    @pytest.mark.asyncio
    async def test_list_response(self) -> None:
        """Should handle list responses."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=25000)

        context = MagicMock()
        context.message.name = "list_charts"
        context.message.arguments = {}

        response = [{"id": 1}, {"id": 2}, {"id": 3}]
        call_next = AsyncMock(return_value=response)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result == response

    @pytest.mark.asyncio
    async def test_string_response(self) -> None:
        """Should handle string responses."""
        middleware = ResponseSizeGuardMiddleware(max_bytes=25000)

        context = MagicMock()
        context.message.name = "health_check"
        context.message.arguments = {}

        response = "OK"
        call_next = AsyncMock(return_value=response)

        result = await middleware.on_call_tool(context, call_next)
        assert result == response


def _make_security_exception(msg: str = "access denied") -> SupersetSecurityException:
    """Helper to construct SupersetSecurityException with a proper SupersetError."""
    return SupersetSecurityException(
        SupersetError(
            message=msg,
            error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
            level=ErrorLevel.ERROR,
        )
    )


class TestIsUserError:
    """Test _is_user_error classification helper."""

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            # User errors (WARNING) — expected in normal MCP operation
            (ToolError("bad request"), True),
            (PermissionError("access denied"), True),
            (ObjectNotFoundError("Chart", "123"), True),
            (ForbiddenError(), True),
            (_make_security_exception(), True),
            (ValueError("invalid param"), True),
            (FileNotFoundError("not found"), True),
            # System errors (ERROR) — unexpected failures
            (RuntimeError("unexpected"), False),
            (ConnectionError("connection refused"), False),
            (TypeError("type mismatch"), False),
            (KeyError("missing key"), False),
            (Exception("generic"), False),
        ],
        ids=[
            "ToolError",
            "PermissionError",
            "ObjectNotFoundError",
            "ForbiddenError",
            "SupersetSecurityException",
            "ValueError",  # user error — bad param from LLM
            "FileNotFoundError",
            "RuntimeError",
            "ConnectionError",
            "TypeError",
            "KeyError",
            "Exception",
        ],
    )
    def test_error_classification(self, error: Exception, expected: bool) -> None:
        """Test that _is_user_error correctly classifies error types."""
        assert _is_user_error(error) == expected

    def test_validation_error(self) -> None:
        """Test ValidationError is classified as user error."""
        from pydantic import BaseModel

        class TestModel(BaseModel):
            """Test model for validation error testing."""

            name: str

        with pytest.raises(ValidationError) as exc_info:
            TestModel.model_validate({})
        assert _is_user_error(exc_info.value) is True

    def test_command_invalid_error(self) -> None:
        """Test CommandInvalidError is classified as user error."""
        error = CommandInvalidError()
        assert _is_user_error(error) is True
        assert error.status == 422

    def test_operational_error(self) -> None:
        """Test OperationalError is classified as system error."""
        error = OperationalError("db error", {}, Exception())
        assert _is_user_error(error) is False

    def test_superset_exception_status_based(self) -> None:
        """Test SupersetException classification is based on .status attribute."""
        # 4xx status → user error
        error_400 = SupersetException("bad request")
        error_400.status = 400
        assert _is_user_error(error_400) is True

        error_408 = SupersetException("timeout")
        error_408.status = 408
        assert _is_user_error(error_408) is True

        error_422 = SupersetException("unprocessable")
        error_422.status = 422
        assert _is_user_error(error_422) is True

        # 5xx status → system error
        error_500 = SupersetException("internal error")
        error_500.status = 500
        assert _is_user_error(error_500) is False

        error_503 = SupersetException("unavailable")
        error_503.status = 503
        assert _is_user_error(error_503) is False


class TestGlobalErrorHandlerLogLevels:
    """Test that GlobalErrorHandlerMiddleware logs at correct levels."""

    @pytest.mark.asyncio
    async def test_user_error_logs_warning(self) -> None:
        """User errors (e.g. ValueError) should log at WARNING."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"

        call_next = AsyncMock(side_effect=ValueError("invalid page"))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger") as mock_logger,
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        # Should log at WARNING, not ERROR
        mock_logger.warning.assert_called()
        mock_logger.error.assert_not_called()

    @pytest.mark.asyncio
    async def test_system_error_logs_error(self) -> None:
        """System errors (OperationalError, generic Exception) should log at ERROR."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "execute_sql"
        context.method = "tools/call"

        call_next = AsyncMock(side_effect=OperationalError("db error", {}, Exception()))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger") as mock_logger,
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        # Should log at ERROR
        mock_logger.error.assert_called()

    @pytest.mark.asyncio
    async def test_unexpected_error_logs_error(self) -> None:
        """Truly unexpected errors should log at ERROR with error_id."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"

        call_next = AsyncMock(side_effect=RuntimeError("something broke"))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger") as mock_logger,
            pytest.raises(ToolError, match="Internal error"),
        ):
            await middleware.on_message(context, call_next)

        # Should log at ERROR (both the classification log and the error_id log)
        assert mock_logger.error.call_count >= 1

    @pytest.mark.asyncio
    async def test_value_error_message_is_sanitized(self) -> None:
        """A ValueError's text reaches the client through _sanitize_error_for_logging.

        ValueError is deliberately not in that sanitizer's generic-message
        list (so LLM callers still get parameter feedback), but a connection
        string embedded in the message must still be redacted, not returned
        verbatim.
        """
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "execute_sql"
        context.method = "tools/call"

        call_next = AsyncMock(
            side_effect=ValueError(
                "Invalid config: postgresql://admin:hunter2@db.internal/prod"
            )
        )

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger"),
        ):
            with pytest.raises(ToolError) as exc_info:
                await middleware.on_message(context, call_next)

        message = str(exc_info.value)
        assert "hunter2" not in message
        assert "db.internal" not in message
        assert "Invalid config" not in message
        assert message == (
            f"Invalid parameter in execute_sql: {UNEXPECTED_ERROR_MESSAGE}"
        )

    @pytest.mark.asyncio
    async def test_host_validation_value_error_keeps_its_guidance(self) -> None:
        """A ValueError Superset raised about the caller's arguments is the one
        ValueError whose text reaches the client."""
        from superset.utils.date_parser import get_since_until

        try:
            get_since_until(time_range="2025-01-01 : 2024-01-01")
        except ValueError as ex:
            error = ex
        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "get_chart_data"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=error)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger"),
            pytest.raises(ToolError) as exc_info,
        ):
            await middleware.on_message(context, call_next)

        assert str(exc_info.value) == (
            "Invalid parameter in get_chart_data: From date cannot be larger "
            "than to date"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "make_error",
        [
            pytest.param(lambda text: ConnectionError(text), id="connection"),
            pytest.param(lambda text: SupersetException(text), id="superset"),
            pytest.param(lambda text: CommandInvalidError(text), id="invalid"),
            pytest.param(lambda text: ForbiddenError(text), id="forbidden"),
            pytest.param(lambda text: ObjectNotFoundError(text), id="not-found"),
        ],
    )
    async def test_guest_response_never_carries_exception_text(
        self, make_error: Callable[[str], Exception]
    ) -> None:
        """An embedded guest gets the generic message, whichever branch renders
        the error."""
        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=make_error("REVIEW_SENTINEL_INTERNAL"))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger"),
            patch(
                "superset.utils.error_sanitization.is_sanitization_required",
                return_value=True,
            ),
            pytest.raises(ToolError) as exc_info,
        ):
            await middleware.on_message(context, call_next)

        assert "REVIEW_SENTINEL_INTERNAL" not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_http_exception_detail_is_sanitized(self) -> None:
        """HTTPException.detail reaches the client through
        _sanitize_error_for_logging instead of being interpolated raw."""
        from starlette.exceptions import HTTPException

        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "get_chart_preview"
        context.method = "tools/call"

        call_next = AsyncMock(
            side_effect=HTTPException(
                status_code=502,
                detail="Upstream failed: postgresql://admin:hunter2@db.internal/prod",
            )
        )

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger"),
        ):
            with pytest.raises(ToolError) as exc_info:
                await middleware.on_message(context, call_next)

        message = str(exc_info.value)
        assert "hunter2" not in message
        assert "db.internal" not in message
        assert "Upstream failed" not in message
        assert message == (
            f"Service error in get_chart_preview: {UNEXPECTED_ERROR_MESSAGE}"
        )


class TestRedactToolParams:
    """Tests for the shared redaction applied to MCP tool params."""

    def test_redacts_top_level_sensitive_key(self) -> None:
        result = redact_request_payload({"password": "hunter2", "name": "alice"})
        assert result["password"] == REDACTION_MASK
        assert result["name"] == "alice"

    def test_redacts_sensitive_key_nested_under_arguments(self) -> None:
        result = redact_request_payload({"arguments": {"password": "hunter2"}})
        assert result["arguments"]["password"] == REDACTION_MASK

    def test_redacts_sensitive_key_nested_under_request(self) -> None:
        """Any nested dict wrapper is redacted, not just the literal
        'arguments' key -- Pydantic-request tools wrap params under 'request'."""
        result = redact_request_payload({"request": {"password": "hunter2"}})
        assert result["request"]["password"] == REDACTION_MASK

    def test_redacts_sensitive_key_inside_list_of_dicts(self) -> None:
        result = redact_request_payload({"items": [{"token": "abc123"}, {"name": "x"}]})
        assert result["items"][0]["token"] == REDACTION_MASK
        assert result["items"][1]["name"] == "x"

    def test_redacts_sensitive_key_inside_nested_list_of_lists(self) -> None:
        """A list nested inside another list must still be recursed into,
        not copied unchanged -- otherwise a sensitive key inside it would
        reach the audit log unredacted."""
        result = redact_request_payload({"items": [[{"password": "hunter2"}]]})
        assert result["items"][0][0]["password"] == REDACTION_MASK

    def test_non_dict_passthrough(self) -> None:
        assert redact_request_payload("not-a-dict") == "not-a-dict"

    @pytest.mark.asyncio
    async def test_event_logger_includes_severity(self) -> None:
        """Event logger payload should include severity field."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"

        call_next = AsyncMock(side_effect=ValueError("bad param"))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger") as mock_event_logger,
            patch("superset.mcp_service.middleware.logger"),
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        mock_event_logger.log.assert_called_once()
        payload = mock_event_logger.log.call_args.kwargs["curated_payload"]
        assert payload["severity"] == "warning"

    @pytest.mark.asyncio
    async def test_permission_error_logs_warning(self) -> None:
        """PermissionError should log at WARNING — agents are expected to
        try tools they lack access to."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "generate_chart"
        context.method = "tools/call"

        call_next = AsyncMock(side_effect=PermissionError("not allowed"))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger") as mock_logger,
            pytest.raises(ToolError, match="Permission denied"),
        ):
            await middleware.on_message(context, call_next)

        mock_logger.warning.assert_called()
        mock_logger.error.assert_not_called()

    @pytest.mark.asyncio
    async def test_connection_error_logs_error(self) -> None:
        """ConnectionError should log at ERROR — infrastructure issue."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"

        call_next = AsyncMock(side_effect=ConnectionError("connection refused"))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger") as mock_logger,
            pytest.raises(ToolError, match="Connection error"),
        ):
            await middleware.on_message(context, call_next)

        mock_logger.error.assert_called()

    @pytest.mark.asyncio
    async def test_superset_exception_4xx_logs_warning(self) -> None:
        """SupersetException with 4xx status should log at WARNING."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"

        error = SupersetException("bad request")
        error.status = 400
        call_next = AsyncMock(side_effect=error)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger") as mock_logger,
            pytest.raises(ToolError, match="Invalid request"),
        ):
            await middleware.on_message(context, call_next)

        mock_logger.warning.assert_called()
        mock_logger.error.assert_not_called()

    @pytest.mark.asyncio
    async def test_superset_exception_5xx_logs_error(self) -> None:
        """SupersetException with 5xx status should log at ERROR."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"

        error = SupersetException("internal failure")
        error.status = 500
        call_next = AsyncMock(side_effect=error)

        mock_logger = MagicMock()
        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger", mock_logger),
            pytest.raises(ToolError, match="Internal error"),
        ):
            await middleware.on_message(context, call_next)

        mock_logger.error.assert_called()

    @pytest.mark.asyncio
    async def test_mcp_permission_denied_error_becomes_tool_error(self) -> None:
        """MCPPermissionDeniedError must convert to ToolError, not a generic error."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "generate_dashboard"
        context.method = "tools/call"

        error = MCPPermissionDeniedError(
            permission_name="can_write",
            view_name="Dashboard",
            user="viewer",
            tool_name="generate_dashboard",
        )
        call_next = AsyncMock(side_effect=error)

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=42),
            patch("superset.mcp_service.middleware.event_logger"),
            pytest.raises(ToolError) as exc_info,
        ):
            await middleware.on_message(context, call_next)

        assert "can_write" in str(exc_info.value)
        assert "Dashboard" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_mcp_permission_denied_error_is_user_error(self) -> None:
        """MCPPermissionDeniedError must be classified as a user error (WARNING)."""
        error = MCPPermissionDeniedError(
            permission_name="can_write",
            view_name="Chart",
        )
        assert _is_user_error(error) is True

    @pytest.mark.asyncio
    async def test_mcp_permission_denied_error_logs_at_warning(self) -> None:
        """MCPPermissionDeniedError should log at WARNING, not ERROR."""
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "generate_chart"
        context.method = "tools/call"

        error = MCPPermissionDeniedError(
            permission_name="can_write",
            view_name="Chart",
            user="reader",
        )
        call_next = AsyncMock(side_effect=error)

        mock_logger = MagicMock()
        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=5),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger", mock_logger),
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        mock_logger.warning.assert_called()
        mock_logger.error.assert_not_called()

    @pytest.mark.asyncio
    async def test_fastmcp_validation_error_routes_to_validation_branch(self) -> None:
        """
        Regression for #42578: FastMCP raises its own
        ``fastmcp.exceptions.ValidationError`` for malformed tool arguments,
        which is not a subclass of pydantic's ``ValidationError`` (the only
        one ``_handle_error`` checks for). It must not fall through to the
        generic "Internal error... contact support" branch, since that
        misreports a client-recoverable 400-class error as an opaque 500.
        """
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "execute_sql"
        context.method = "tools/call"

        call_next = AsyncMock(
            side_effect=FastMCPValidationError(
                "1 validation error for call[execute_sql]\n"
                "request\n  Missing required argument"
            )
        )

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger"),
            pytest.raises(
                ToolError, match="Request validation failed: arguments:"
            ) as exc,
        ):
            await middleware.on_message(context, call_next)

        assert "Internal error" not in str(exc.value)

    @pytest.mark.asyncio
    async def test_error_event_reaches_the_real_event_logger(self) -> None:
        """
        Regression for #42579: ``_handle_error`` calls
        ``event_logger.log(user_id=..., action=..., duration_ms=...,
        curated_payload=...)`` without the ``dashboard_id``/``slice_id``/
        ``referrer`` arguments ``DBEventLogger.log`` requires (they have no
        defaults), so the call raises ``TypeError`` on every single MCP
        error, silently swallowed by the surrounding ``except Exception``.

        Every other test in this class patches ``event_logger`` with a bare
        ``MagicMock``, which accepts any kwargs and would never catch this --
        this test uses the real ``DBEventLogger`` instead (with the DB
        session calls stubbed out, so it doesn't need a live database) to
        actually exercise the argument binding that's broken today.
        """
        middleware = GlobalErrorHandlerMiddleware()

        context = MagicMock()
        context.message.name = "execute_sql"
        context.method = "tools/call"

        call_next = AsyncMock(side_effect=ValueError("bad param"))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger", DBEventLogger()),
            patch("superset.db") as mock_db,
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        # If event_logger.log() actually bound its arguments successfully,
        # it would go on to persist a Log row. Today the TypeError is raised
        # (and swallowed) before it ever gets that far.
        mock_db.session.bulk_save_objects.assert_called_once()


class TestRBACToolVisibilityMiddleware:
    """Tests for RBACToolVisibilityMiddleware.on_list_tools."""

    def _make_tool(self, name: str = "test_tool") -> Any:
        """Create a minimal mock tool object."""
        tool = MagicMock()
        tool.name = name
        return tool

    @pytest.mark.asyncio
    async def test_hides_tools_when_app_context_setup_fails(self) -> None:
        tools = [self._make_tool("list_charts"), self._make_tool("generate_chart")]
        call_next = AsyncMock(return_value=tools)
        middleware = RBACToolVisibilityMiddleware()

        with patch(
            "superset.mcp_service.middleware._get_app_context_manager",
            side_effect=RuntimeError("no app"),
        ):
            result = await middleware.on_list_tools(MagicMock(), call_next)

        assert result == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error", "attempts"),
        [
            (RuntimeError("metadata pool exhausted"), 1),
            (OperationalError(None, None, OSError("connection lost")), 2),
        ],
    )
    async def test_hides_tools_when_metadata_thread_setup_fails(
        self, error: Exception, attempts: int
    ) -> None:
        tools = [self._make_tool("list_charts"), self._make_tool("generate_chart")]
        call_next = AsyncMock(return_value=tools)
        middleware = RBACToolVisibilityMiddleware()

        with patch(
            "superset.mcp_service.middleware.run_in_metadata_thread",
            side_effect=error,
        ) as run:
            result = await middleware.on_list_tools(MagicMock(), call_next)

        assert result == []
        assert run.await_count == attempts

    @pytest.mark.asyncio
    async def test_retries_metadata_error_in_a_fresh_session(self, app: Flask) -> None:
        from superset import db
        from superset.mcp_service.app import mcp

        public = await mcp.get_tool("generate_bug_report")
        protected = await mcp.get_tool("health_check")
        assert public is not None
        assert protected is not None
        sessions: list[Session] = []

        def resolve_user() -> None:
            sessions.append(db.session())
            if len(sessions) == 1:
                raise OperationalError(None, None, OSError("connection lost"))
            raise MCPNoAuthSourceError("No credentials")

        call_next = AsyncMock(return_value=[public, protected])
        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app", return_value=app
            ),
            patch(
                "superset.mcp_service.middleware.get_user_from_request", resolve_user
            ),
        ):
            result = await RBACToolVisibilityMiddleware().on_list_tools(
                MagicMock(), call_next
            )

        assert result == [public]
        assert len(sessions) == 2
        assert sessions[0] is not sessions[1]
        call_next.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_hides_tools_when_user_is_none(self, app) -> None:
        tools = [self._make_tool("list_charts"), self._make_tool("generate_chart")]
        call_next = AsyncMock(return_value=tools)
        middleware = RBACToolVisibilityMiddleware()

        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app", return_value=app
            ),
            patch(
                "superset.mcp_service.middleware.get_user_from_request",
                return_value=None,
            ),
        ):
            result = await middleware.on_list_tools(MagicMock(), call_next)

        assert result == []

    @pytest.mark.asyncio
    async def test_filters_tools_by_rbac(self, app) -> None:
        """Tools denied by is_tool_visible_to_current_user are removed."""
        read_tool = self._make_tool("list_charts")
        write_tool = self._make_tool("generate_chart")
        tools = [read_tool, write_tool]
        call_next = AsyncMock(return_value=tools)
        middleware = RBACToolVisibilityMiddleware()

        mock_user = MagicMock()

        def _visible(tool: Any) -> bool:
            return tool.name == "list_charts"

        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app", return_value=app
            ),
            patch(
                "superset.mcp_service.middleware.get_user_from_request",
                return_value=mock_user,
            ),
            patch(
                "superset.mcp_service.middleware.is_tool_visible_to_current_user",
                side_effect=_visible,
            ),
        ):
            result = await middleware.on_list_tools(MagicMock(), call_next)

        assert read_tool in result
        assert write_tool not in result

    @pytest.mark.asyncio
    async def test_discards_partial_list_when_permission_check_fails(self, app) -> None:
        tools = [self._make_tool("list_charts"), self._make_tool("generate_chart")]
        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app", return_value=app
            ),
            patch("superset.mcp_service.middleware.get_user_from_request"),
            patch(
                "superset.mcp_service.middleware.is_tool_visible_to_current_user",
                side_effect=[True, RuntimeError("permission lookup failed")],
            ),
        ):
            result = await RBACToolVisibilityMiddleware().on_list_tools(
                MagicMock(), AsyncMock(return_value=tools)
            )

        assert result == []

    @pytest.mark.asyncio
    async def test_fails_closed_on_permission_error(self, app) -> None:
        """Returns empty list when credentials are invalid (PermissionError)."""
        tools = [self._make_tool("list_charts"), self._make_tool("generate_chart")]
        call_next = AsyncMock(return_value=tools)
        middleware = RBACToolVisibilityMiddleware()

        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app", return_value=app
            ),
            patch(
                "superset.mcp_service.middleware.get_user_from_request",
                side_effect=PermissionError("Invalid API key"),
            ) as resolve_user,
        ):
            result = await middleware.on_list_tools(MagicMock(), call_next)

        assert result == []
        resolve_user.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_fails_closed_on_bad_credentials_value_error(self, app) -> None:
        """Returns empty list when auth was attempted but user not found."""
        tools = [self._make_tool("list_charts"), self._make_tool("generate_chart")]
        call_next = AsyncMock(return_value=tools)
        middleware = RBACToolVisibilityMiddleware()

        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app", return_value=app
            ),
            patch(
                "superset.mcp_service.middleware.get_user_from_request",
                side_effect=ValueError("User 'ghost' not found in database"),
            ) as resolve_user,
        ):
            result = await middleware.on_list_tools(MagicMock(), call_next)

        assert result == []
        resolve_user.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_lists_only_public_tools_without_credentials(self, app) -> None:
        from superset.mcp_service.app import mcp

        public = await mcp.get_tool("generate_bug_report")
        protected = await mcp.get_tool("health_check")
        assert public is not None
        assert protected is not None
        tools = [public, protected]
        call_next = AsyncMock(return_value=tools)
        middleware = RBACToolVisibilityMiddleware()

        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app", return_value=app
            ),
            patch(
                "superset.mcp_service.middleware.get_user_from_request",
                side_effect=MCPNoAuthSourceError(
                    "Authentication required. No valid credentials provided."
                ),
            ),
        ):
            result = await middleware.on_list_tools(MagicMock(), call_next)

        assert result == [public]


class TestGlobalErrorHandlerStatsMetrics:
    """GlobalErrorHandlerMiddleware must NOT emit per-tool outcome
    counters: it re-raises every failure as ToolError, which the outer
    LoggingMiddleware catches and counts (classified via __cause__).
    Emitting here as well would double-count raised errors."""

    @pytest.mark.asyncio
    async def test_no_stats_emitted_for_system_error(self) -> None:
        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "execute_sql"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=OperationalError("db error", {}, Exception()))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.stats_logger_manager") as mock_stats,
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        mock_stats.instance.incr.assert_not_called()
        mock_stats.instance.timing.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_stats_emitted_for_user_error(self) -> None:
        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=ValueError("bad param"))

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.stats_logger_manager") as mock_stats,
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        mock_stats.instance.incr.assert_not_called()
        mock_stats.instance.timing.assert_not_called()


class TestGlobalErrorHandlerErrorHook:
    """Test that _handle_error invokes MCP_ERROR_HOOK for system-class
    errors only, and never lets a raising hook affect the MCP response."""

    @pytest.mark.asyncio
    async def test_invokes_hook_for_system_error(self) -> None:
        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "execute_sql"
        context.method = "tools/call"
        error = OperationalError("db error", {}, Exception())
        call_next = AsyncMock(side_effect=error)
        mock_hook = MagicMock()
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_hook

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app",
                return_value=mock_flask_app,
            ),
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        mock_hook.assert_called_once()
        hook_error, hook_context = mock_hook.call_args[0]
        assert hook_error is error
        assert hook_context["tool_name"] == "execute_sql"
        assert hook_context["error_type"] == "OperationalError"

    @pytest.mark.asyncio
    async def test_does_not_invoke_hook_for_user_error(self) -> None:
        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=ValueError("bad param"))
        mock_hook = MagicMock()
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_hook

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app",
                return_value=mock_flask_app,
            ),
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

        mock_hook.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_hook_configured_is_a_noop(self) -> None:
        """Default config (MCP_ERROR_HOOK=None) must not raise."""
        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "execute_sql"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=OperationalError("db error", {}, Exception()))
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = None

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app",
                return_value=mock_flask_app,
            ),
            pytest.raises(ToolError),
        ):
            await middleware.on_message(context, call_next)

    @pytest.mark.asyncio
    async def test_hook_exception_is_swallowed(self) -> None:
        """A raising MCP_ERROR_HOOK must not affect the MCP response."""
        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "execute_sql"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=OperationalError("db error", {}, Exception()))
        mock_hook = MagicMock(side_effect=RuntimeError("sentry unreachable"))
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_hook

        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app",
                return_value=mock_flask_app,
            ),
            pytest.raises(ToolError, match="Database error"),
        ):
            await middleware.on_message(context, call_next)

        mock_hook.assert_called_once()


class TestGlobalErrorHandlerErrorIdUsesCallId:
    """Test that the generic 'Internal error' branch uses mcp_call_id
    instead of a collision-prone f'err_{int(time.time())}' timestamp."""

    @pytest.mark.asyncio
    async def test_unexpected_error_uses_mcp_call_id(self) -> None:
        from superset.mcp_service.middleware import _mcp_call_id_var

        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=RuntimeError("boom"))

        token = _mcp_call_id_var.set("abc123deadbeef")
        try:
            with (
                patch("superset.mcp_service.middleware.get_user_id", return_value=1),
                patch("superset.mcp_service.middleware.event_logger"),
                pytest.raises(ToolError) as exc_info,
            ):
                await middleware.on_message(context, call_next)
        finally:
            _mcp_call_id_var.reset(token)

        assert "abc123deadbeef" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_falls_back_to_generated_id_when_no_call_id_set(self) -> None:
        """When no mcp_call_id is in context (e.g. a non-tool-call message
        path), fall back to a generated ID rather than raising."""
        from superset.mcp_service.middleware import _mcp_call_id_var

        middleware = GlobalErrorHandlerMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        context.method = "tools/call"
        call_next = AsyncMock(side_effect=RuntimeError("boom"))

        token = _mcp_call_id_var.set(None)
        try:
            with (
                patch("superset.mcp_service.middleware.get_user_id", return_value=1),
                patch("superset.mcp_service.middleware.event_logger"),
                pytest.raises(ToolError, match="Error ID: err_"),
            ):
                await middleware.on_message(context, call_next)
        finally:
            _mcp_call_id_var.reset(token)


def _pydantic_validation_error() -> ValidationError:
    """A real pydantic ValidationError for a missing required field."""

    class Request(BaseModel):
        dataset_id: int

    try:
        Request.model_validate({})
    except ValidationError as exc:
        return exc
    raise AssertionError("expected a ValidationError")


class TestToolResultCompatibilityErrorHook:
    """Test the last-resort MCP_ERROR_HOOK capture point in
    ToolResultCompatibilityMiddleware.on_call_tool's except block."""

    @pytest.mark.asyncio
    async def test_invokes_hook_for_exception_bypassing_error_handler(self) -> None:
        """A non-ToolError exception reaching this final catch means it
        slipped past GlobalErrorHandlerMiddleware entirely — invoke the
        hook here as the true last-resort capture point."""
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        call_next = AsyncMock(side_effect=RuntimeError("boom"))
        mock_hook = MagicMock()
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_hook

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result.content[0].text.startswith("Error:")
        mock_hook.assert_called_once()
        hook_error, hook_context = mock_hook.call_args[0]
        assert isinstance(hook_error, RuntimeError)
        assert hook_context["tool_name"] == "list_charts"
        # The context contract: all keys always present, even on the
        # last-resort path where user_id/duration_ms are unknown.
        assert set(hook_context) == {
            "tool_name",
            "mcp_call_id",
            "user_id",
            "error_type",
            "sanitized_message",
            "duration_ms",
        }
        assert hook_context["user_id"] is None
        assert hook_context["duration_ms"] is None
        assert hook_context["error_type"] == "RuntimeError"

    @pytest.mark.asyncio
    async def test_does_not_double_invoke_hook_for_tool_error(self) -> None:
        """ToolError has already been classified and hooked by
        GlobalErrorHandlerMiddleware — avoid double-reporting the same
        failure to the error tracker."""
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        call_next = AsyncMock(side_effect=ToolError("already handled"))
        mock_hook = MagicMock()
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_hook

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result.content[0].text.startswith("Error:")
        mock_hook.assert_not_called()

    @pytest.mark.asyncio
    async def test_hostile_str_does_not_escape_last_resort_handler(self) -> None:
        """The last-resort handler must never propagate — even when the
        exception's own __str__ raises, it must fall back to the class
        name rather than letting a formatting error escape to the MCP SDK
        (the exact encoding failure this handler exists to prevent)."""

        class HostileStrError(Exception):
            def __str__(self) -> str:
                raise RuntimeError("hostile __str__")

        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        call_next = AsyncMock(side_effect=HostileStrError())
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = None

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            result = await middleware.on_call_tool(context, call_next)

        # Classification never formats an exception Superset did not write.
        assert result.content[0].text == f"Error: {UNEXPECTED_ERROR_MESSAGE}"

    @pytest.mark.asyncio
    async def test_failing_classification_does_not_escape_last_resort_handler(
        self,
    ) -> None:
        """When rendering the client text itself raises, the handler falls back
        to the exception class name instead of propagating."""
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        call_next = AsyncMock(side_effect=SupersetException("boom"))
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = None

        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app",
                return_value=mock_flask_app,
            ),
            patch(
                "superset.mcp_service.middleware.safe_error",
                side_effect=RuntimeError("classification failed"),
            ),
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result.is_error is True
        assert result.content[0].text == "Error: SupersetException"

    @pytest.mark.asyncio
    async def test_classification_failure_does_not_escape_last_resort_handler(
        self,
    ) -> None:
        """Classifying the error for reporting inspects attributes of an
        arbitrary exception and can itself raise (an unhashable
        ``error_type`` makes the datasource membership check throw
        TypeError). The last-resort handler must still return an is_error
        result rather than propagate, and treat the error as system-class
        so the hook fires."""

        class UnhashableErrorTypeError(Exception):
            error_type: dict[str, str] = {}

        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        error = UnhashableErrorTypeError("boom")
        call_next = AsyncMock(side_effect=error)
        mock_hook = MagicMock()
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_hook

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result.is_error is True
        assert result.content[0].text.startswith("Error:")
        mock_hook.assert_called_once()
        assert mock_hook.call_args[0][0] is error

    @pytest.mark.asyncio
    async def test_client_facing_text_is_sanitized(self) -> None:
        """An exception bypassing GlobalErrorHandlerMiddleware must not
        leak raw internals to the client — the last-resort response text
        goes through the same sanitizer as every other error path."""
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "execute_sql"
        # Connection string with embedded credentials — must be redacted.
        call_next = AsyncMock(
            side_effect=SupersetException(
                "connect failed: postgresql://user:s3cret@db.internal:5432/prod"
            )
        )
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = None

        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app",
                return_value=mock_flask_app,
            ),
            patch(
                "superset.utils.error_sanitization.is_sanitization_required",
                return_value=False,
            ),
        ):
            result = await middleware.on_call_tool(context, call_next)

        text = result.content[0].text
        assert text.startswith("Error:")
        assert "s3cret" not in text
        assert "db.internal" not in text
        assert "[REDACTED]" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("guest", [False, True])
    async def test_client_facing_text_uses_the_shared_classification(
        self, guest: bool
    ) -> None:
        """An exception Superset did not write never reaches the client, and a
        guest gets no Superset text either."""
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = None

        for error in (
            ValueError("REVIEW_SENTINEL_INTERNAL"),
            ConnectionError("REVIEW_SENTINEL_INTERNAL"),
            SupersetException("REVIEW_SENTINEL_INTERNAL"),
        ):
            with (
                patch(
                    "superset.mcp_service.flask_singleton.get_flask_app",
                    return_value=mock_flask_app,
                ),
                patch(
                    "superset.utils.error_sanitization.is_sanitization_required",
                    return_value=guest,
                ),
            ):
                result = await middleware.on_call_tool(
                    context, AsyncMock(side_effect=error)
                )

            text = result.content[0].text
            assert result.is_error is True
            leaked = "REVIEW_SENTINEL_INTERNAL" in text
            assert leaked is (not guest and isinstance(error, SupersetException))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "make_error",
        [
            pytest.param(
                _pydantic_validation_error,
                id="pydantic-ValidationError",
            ),
            pytest.param(
                lambda: FastMCPValidationError("request: Field required"),
                id="fastmcp-ValidationError",
            ),
            pytest.param(lambda: ValueError("page must be >= 1"), id="ValueError"),
            pytest.param(lambda: PermissionError("denied"), id="PermissionError"),
            pytest.param(
                lambda: SupersetErrorException(
                    SupersetError(
                        message="gone",
                        error_type=SupersetErrorType.TABLE_DOES_NOT_EXIST_ERROR,
                        level=ErrorLevel.ERROR,
                    )
                ),
                id="missing-table-datasource-error",
            ),
        ],
    )
    async def test_does_not_invoke_hook_for_user_error(
        self, make_error: Callable[[], Exception]
    ) -> None:
        """User-class errors (bad arguments, denials, missing objects) are
        expected MCP traffic. GlobalErrorHandlerMiddleware deliberately keeps
        them out of MCP_ERROR_HOOK; the last-resort catch must apply the same
        classification instead of paging on every one that reaches it — which
        is every one when this middleware is registered inside that handler.
        The client-facing response is unchanged."""
        error = make_error()
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "get_dataset_info"
        context.fastmcp_context = None
        call_next = AsyncMock(side_effect=error)
        mock_hook = MagicMock()
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_hook

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            result = await middleware.on_call_tool(context, call_next)

        mock_hook.assert_not_called()
        assert result.is_error is True
        if isinstance(error, (ValidationError, FastMCPValidationError)):
            expected = await validation_message(error, context)
        elif isinstance(error, ValueError):
            expected = UNEXPECTED_ERROR_MESSAGE
        else:
            expected = _sanitize_error_for_logging(error)
        assert result.content[0].text == f"Error: {expected}"

    @pytest.mark.asyncio
    async def test_invokes_hook_for_datasource_connection_failure(self) -> None:
        """A datasource failure is classified as GlobalErrorHandlerMiddleware
        classifies it: an unreachable database is still paged."""
        error = SupersetErrorException(
            SupersetError(
                message="could not connect to host",
                error_type=SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
                level=ErrorLevel.ERROR,
            )
        )
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "get_chart_data"
        call_next = AsyncMock(side_effect=error)
        mock_hook = MagicMock()
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = mock_hook

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result.is_error is True
        mock_hook.assert_called_once()
        assert mock_hook.call_args[0][0] is error

    @pytest.mark.asyncio
    async def test_invalid_arguments_do_not_page_when_registered_inside_handler(
        self,
    ) -> None:
        """End to end, with the compatibility middleware registered *after*
        (i.e. inside) GlobalErrorHandlerMiddleware: FastMCP's argument
        validation error reaches the last-resort catch first. It must come
        back as an is_error result without invoking MCP_ERROR_HOOK."""
        mcp: FastMCP = FastMCP("compat-innermost")

        class Request(BaseModel):
            dataset_id: int

        @mcp.tool
        def get_dataset_info(request: Request) -> dict[str, int]:
            return {"id": request.dataset_id}

        mcp.add_middleware(GlobalErrorHandlerMiddleware())
        mcp.add_middleware(ToolResultCompatibilityMiddleware())

        mock_hook = MagicMock()
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.side_effect = lambda key, default=None: (
            mock_hook if key == "MCP_ERROR_HOOK" else default
        )

        with (
            patch(
                "superset.mcp_service.flask_singleton.get_flask_app",
                return_value=mock_flask_app,
            ),
            patch("superset.mcp_service.middleware.get_user_id", return_value=None),
            patch("superset.mcp_service.middleware.event_logger"),
        ):
            async with Client(mcp) as client:
                result = await client.call_tool(
                    "get_dataset_info", {}, raise_on_error=False
                )

        assert result.is_error is True
        assert result.content[0].text == (
            "Error: Validation error in get_dataset_info: request: Field required"
        )
        mock_hook.assert_not_called()


class TestToolResultCompatibilityIsErrorFlag:
    """Failures caught by ToolResultCompatibilityMiddleware must still be
    reported as errors on the wire — a client that only inspects isError
    would otherwise read a denial or a crash as a successful call."""

    @pytest.mark.asyncio
    async def test_tool_error_is_flagged_as_error(self) -> None:
        """A permission denial surfaces as ToolError; it must not come back
        looking like a successful tool call."""
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "save_sql_query"
        call_next = AsyncMock(
            side_effect=ToolError("Permission denied: can_write on SavedQuery")
        )
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = None

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result.is_error is True
        assert result.content[0].text.startswith("Error:")

    @pytest.mark.asyncio
    async def test_unexpected_exception_is_flagged_as_error(self) -> None:
        """The same holds for exceptions that bypass
        GlobalErrorHandlerMiddleware and reach the last-resort catch."""
        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        call_next = AsyncMock(side_effect=RuntimeError("boom"))
        mock_flask_app = MagicMock()
        mock_flask_app.config.get.return_value = None

        with patch(
            "superset.mcp_service.flask_singleton.get_flask_app",
            return_value=mock_flask_app,
        ):
            result = await middleware.on_call_tool(context, call_next)

        assert result.is_error is True

    @pytest.mark.asyncio
    async def test_successful_result_is_not_flagged(self) -> None:
        """The success path, including structured output, stays untouched."""
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent

        middleware = ToolResultCompatibilityMiddleware(structured_output_enabled=True)
        context = MagicMock()
        context.message.name = "list_charts"
        call_next = AsyncMock(
            return_value=ToolResult(
                content=[TextContent(type="text", text="ok")],
                structured_content={"status": "ok"},
            )
        )

        result = await middleware.on_call_tool(context, call_next)

        assert result.is_error is False
        assert result.content[0].text == "ok"
        assert result.structured_content == {"status": "ok"}

    @pytest.mark.asyncio
    async def test_default_strips_structured_content(self) -> None:
        """The default preserves the legacy text-only bridge contract."""
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent

        middleware = ToolResultCompatibilityMiddleware()
        context = MagicMock()
        context.message.name = "list_charts"
        call_next = AsyncMock(
            return_value=ToolResult(
                content=[TextContent(type="text", text='{"status":"ok"}')],
                structured_content={"status": "ok"},
            )
        )

        result = await middleware.on_call_tool(context, call_next)

        assert result.content[0].text == '{"status":"ok"}'
        assert result.structured_content is None
        assert result.meta == {}

    @pytest.mark.asyncio
    async def test_task_protocol_result_passes_through_unchanged(self) -> None:
        """Compatibility mode must not treat task results as tool results."""
        from datetime import datetime, timezone

        from mcp.types import CreateTaskResult, Task

        now = datetime.now(timezone.utc)
        task_result = CreateTaskResult(
            task=Task(
                taskId="task-1",
                status="working",
                createdAt=now.isoformat(),
                lastUpdatedAt=now.isoformat(),
                ttl=None,
            )
        )

        result = await ToolResultCompatibilityMiddleware().on_call_tool(
            MagicMock(), AsyncMock(return_value=task_result)
        )

        assert result is task_result

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enabled", [False, True])
    async def test_output_schema_follows_compatibility_setting(
        self, enabled: bool
    ) -> None:
        """Discovery and call results use the same structured-output setting."""
        from fastmcp.tools import Tool

        def sample_tool() -> dict[str, str]:
            """Return a structured test result."""
            return {"status": "ok"}

        tool = Tool.from_function(sample_tool)
        assert tool.output_schema is not None
        middleware = ToolResultCompatibilityMiddleware(
            structured_output_enabled=enabled
        )

        result = await middleware.on_list_tools(
            MagicMock(), AsyncMock(return_value=[tool])
        )

        assert (result[0].output_schema is not None) is enabled

    @pytest.mark.asyncio
    async def test_deprecated_stripper_warns_and_still_strips(self) -> None:
        """The deprecated import name must not silently reverse behavior."""
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent

        with pytest.warns(DeprecationWarning, match="is deprecated"):
            middleware = StructuredContentStripperMiddleware()

        result = await middleware.on_call_tool(
            MagicMock(),
            AsyncMock(
                return_value=ToolResult(
                    content=[TextContent(type="text", text="ok")],
                    structured_content={"status": "ok"},
                )
            ),
        )

        assert result.structured_content is None


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True])
async def test_middleware_redacts_using_worker_guest_context(guest: bool) -> None:
    """Worker guest identity controls output even without Flask guest state."""
    from superset.mcp_service.auth import _mcp_guest_var
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    context = MagicMock()
    context.message.name = "list_charts"
    context.method = "tools/call"
    token = _mcp_guest_var.set(guest)
    try:
        with (
            patch("superset.mcp_service.middleware.get_user_id", return_value=1),
            patch("superset.mcp_service.middleware.event_logger"),
            patch("superset.mcp_service.middleware.logger"),
            patch(
                "superset.utils.error_sanitization.is_sanitization_required",
                return_value=False,
            ),
            pytest.raises(ToolError) as raised,
        ):
            await GlobalErrorHandlerMiddleware().on_message(
                context,
                AsyncMock(side_effect=SupersetException("host validation guidance")),
            )
        text = str(raised.value)
        assert ("host validation guidance" in text) is not guest
        if guest:
            assert str(GENERIC_ERROR_MESSAGE) in text
    finally:
        _mcp_guest_var.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("principal", ["signed_in", "guest", "unresolved"])
@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: CommandInvalidError("Invalid dataset definition"),
        lambda: ObjectNotFoundError("Chart not found."),
        lambda: ForbiddenError("You do not own this dataset"),
        lambda: MCPValidationError("Invalid order_column 'x'. Allowed columns: id"),
    ],
    ids=["command", "not_found", "ownership", "validation"],
)
async def test_middleware_worker_error_text_without_flask_context(
    app: Any, is_async: bool, principal: str, error_factory: Callable[[], Exception]
) -> None:
    """Resolved worker identity controls real transport errors outside Flask."""
    import asyncio
    import contextvars
    import logging

    from flask import has_app_context

    from superset.mcp_service.auth import _mcp_guest_var, mcp_auth_hook
    from superset.security.guest_token import GuestUser
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE
    from tests.unit_tests.mcp_service.conftest import regular_user

    user = (
        GuestUser(
            token={
                "user": {"username": "guest"},
                "resources": [],
                "rls_rules": [],
                "iat": 1,
                "exp": 9_999_999_999,
            },
            roles=[],
        )
        if principal == "guest"
        else regular_user(id=7, username="signed-in-user", is_active=True)
        if principal == "signed_in"
        else None
    )
    error = error_factory()
    resolved_principals: list[bool | None] = []

    def fail() -> str:
        """Raise actionable host guidance inside the real auth/worker wrapper."""
        assert has_app_context()
        resolved_principals.append(_mcp_guest_var.get())
        raise error

    async def async_fail() -> str:
        """Exercise the async wrapper as well as the synchronous wrapper."""
        return fail()

    class NoFlaskErrorHandler(GlobalErrorHandlerMiddleware):
        """Assert the production middleware boundary has no Flask context."""

        async def on_message(
            self,
            context: MiddlewareContext,
            call_next: Callable[[MiddlewareContext], Awaitable[Any]],
        ) -> Any:
            assert not has_app_context()
            return await super().on_message(context, call_next)

    mcp = FastMCP("principal error regression")
    mcp.add_middleware(NoFlaskErrorHandler())
    mcp.tool(mcp_auth_hook(async_fail if is_async else fail), name="fail")

    async def call_without_flask() -> None:
        """Start the FastMCP transport in a clean context, as the HTTP server does."""
        assert not has_app_context()
        async with Client(mcp) as client:
            result = await client.call_tool("fail", {}, raise_on_error=False)
        assert result.is_error
        text = " ".join(block.text for block in result.content if block.type == "text")
        if principal == "signed_in":
            assert str(error) in text
        else:
            assert str(error) not in text
            assert str(GENERIC_ERROR_MESSAGE) in text

    with (
        patch("superset.is_feature_enabled", return_value=True),
        patch("superset.mcp_service.flask_singleton.get_flask_app", return_value=app),
        patch("superset.mcp_service.auth._resolve_user_with_retry", return_value=user),
        patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
        patch("superset.mcp_service.middleware.event_logger"),
        patch.object(
            logging.getLogger("superset.utils.error_sanitization"), "warning"
        ) as sanitization_warning,
    ):
        await asyncio.create_task(call_without_flask(), context=contextvars.Context())
    assert resolved_principals == [
        None if principal == "unresolved" else principal == "guest"
    ]
    if principal == "unresolved":
        sanitization_warning.assert_called()
    else:
        sanitization_warning.assert_not_called()


@pytest.mark.parametrize("max_bytes", range(910, 4000, 23))
def test_info_truncation_metadata_fits_the_limit(max_bytes: int) -> None:
    """``_truncation_notes`` and ``_truncated_lists`` count against the limit.

    They are added after the payload is cut, so a cut that only just fits must
    be cut again rather than shipped over the limit with its metadata.
    """
    middleware = ResponseSizeGuardMiddleware(max_bytes=max_bytes, max_list_items=40)
    payload = {
        "id": 7,
        "table_name": "wide_table",
        "columns": [
            {"column_name": f"column_{index}", "type": "VARCHAR"}
            for index in range(120)
        ],
        "metrics": [
            {"metric_name": f"metric_{index}", "expression": "COUNT(*)"}
            for index in range(60)
        ],
        "columns_truncated": False,
        "metrics_truncated": False,
    }
    original = utils_json.loads(utils_json.dumps(payload))
    with (
        patch("superset.mcp_service.middleware.get_user_id", return_value=1),
        patch("superset.mcp_service.middleware.event_logger"),
    ):
        result = middleware._try_truncate_info_response(
            "get_dataset_info",
            payload,
            get_response_size_bytes(payload),
            params={"request": {"identifier": 7}},
        )

    assert payload == original
    assert result is not None
    assert get_response_size_bytes(result) <= max_bytes
    assert result["_response_truncated"] is True
    for field, report in result["_truncated_lists"].items():
        assert report["returned"] == len(result[field])
