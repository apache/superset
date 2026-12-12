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

"""Version list tools must paginate within the MCP response guard."""

from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pytest
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from flask import Flask

from superset.mcp_service.app import mcp
from superset.mcp_service.constants import DEFAULT_MAX_RESPONSE_BYTES
from superset.mcp_service.middleware import ResponseSizeGuardMiddleware
from superset.mcp_service.utils.response_size_utils import get_response_size_bytes
from tests.unit_tests.mcp_service.conftest import regular_user


@pytest.mark.asyncio
@pytest.mark.parametrize("noun", ["chart", "dashboard"])
@pytest.mark.parametrize("page_size", [10, 20, 50])
@pytest.mark.parametrize("value", ["x", "😀"])
@pytest.mark.parametrize("max_bytes", [DEFAULT_MAX_RESPONSE_BYTES, 30_000])
async def test_large_history_is_bounded_and_continuable(
    app: Flask, noun: str, page_size: int, value: str, max_bytes: int
) -> None:
    """Exercise registered tools, the size guard and every continuation.

    A deployment that lowers ``MCP_RESPONSE_SIZE_CONFIG["max_bytes"]`` gets
    smaller pages, not a guard refusal.
    """
    entity: Mock = Mock(id=10, uuid=UUID(int=100))
    entity.slice_name = "😀" * 250
    entity.dashboard_title = "😀" * 500
    rows: list[dict[str, Any]] = [
        {
            "version_uuid": UUID(int=n),
            "version_number": n,
            "operation_type": "update",
            "changes": [
                {
                    "kind": "field",
                    "operation": "edit",
                    "path": ["params", f"field_{i}"],
                    "from_value": "界" * 200,
                    "to_value": value * 200,
                }
                for i in range(12)
            ],
        }
        for n in range(23)
    ]
    request: dict[str, Any] = {"identifier": 10, "page_size": page_size}
    seen: list[int] = []
    context: Mock = Mock()
    context.message.name = f"list_{noun}_versions"
    guard: ResponseSizeGuardMiddleware = ResponseSizeGuardMiddleware(
        max_bytes=max_bytes
    )
    content: dict[str, Any]
    result: CallToolResult
    with (
        patch.dict(
            app.config,
            {"MCP_RESPONSE_SIZE_CONFIG": {"max_bytes": max_bytes}},
        ),
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=regular_user(id=1, username="editor"),
        ),
        patch(
            "superset.mcp_service.version_history.is_feature_enabled", return_value=True
        ),
        patch("superset.security_manager.is_guest_user", return_value=False),
        patch("superset.security_manager.is_editor", return_value=True),
        patch(
            "superset.mcp_service.privacy.user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            f"superset.daos.{noun}.{noun.title()}DAO.find_by_id_or_uuid",
            return_value=entity,
        ),
        patch("superset.daos.version.VersionDAO.list_versions", return_value=rows),
        patch("superset.mcp_service.middleware.get_user_id", return_value=1),
        patch("superset.mcp_service.middleware.event_logger"),
    ):
        async with Client(mcp) as client:
            for _ in range(len(rows)):
                result = await client.call_tool(
                    f"list_{noun}_versions", {"request": request}
                )
                content = result.structured_content
                context.message.arguments = {"request": request}
                assert (
                    await guard.on_call_tool(context, AsyncMock(return_value=content))
                    is content
                )
                assert content["success"] is True
                assert get_response_size_bytes(content) <= max_bytes
                assert content["returned_count"] == len(content["versions"]) > 0
                if max_bytes == DEFAULT_MAX_RESPONSE_BYTES:
                    assert len(content["versions"][0]["changes"]) == 10
                # Dropped change details are always counted.
                assert all(
                    len(v["changes"]) + v["changes_omitted"] == 12
                    for v in content["versions"]
                )
                seen.extend(v["version_number"] for v in content["versions"])
                if not content["has_more"]:
                    assert content["next_offset"] is None
                    break
                assert content["truncated"] is True
                assert content["next_offset"] == len(seen)
                assert f"offset={len(seen)}" in content["message"]
                assert "not page+1" in content["message"]
                request["offset"] = content["next_offset"]
            else:
                pytest.fail("Version pagination did not terminate")
    assert seen == list(reversed(range(23)))
