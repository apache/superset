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

"""Unit tests for the get_chart_performance MCP tool."""

import importlib
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from superset.mcp_service.app import mcp
from superset.mcp_service.auth import CLASS_PERMISSION_ATTR, METHOD_PERMISSION_ATTR
from superset.mcp_service.chart.tool.get_chart_performance import (
    get_chart_performance,
)
from superset.utils import chart_cache_stats
from superset.utils.log import DBEventLogger

_mod = importlib.import_module("superset.mcp_service.chart.tool.get_chart_performance")


@pytest.fixture(autouse=True)
def mock_auth():
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_get_user.return_value = Mock(id=1, username="admin", roles=[], groups=[])
        yield mock_get_user


def _chart() -> MagicMock:
    chart = MagicMock()
    chart.id = 7
    chart.slice_name = "Sales"
    chart.cache_timeout = None
    chart.datasource.cache_timeout = 600
    return chart


def _stats(**overrides: Any) -> dict[str, Any]:
    stats = chart_cache_stats.summarize_chart_requests([], 7, 1000)
    stats.update(overrides)
    return stats


async def _call(
    chart: Any,
    admin: bool = True,
    logger: Any = None,
    stats: dict[str, Any] | None = None,
    valid: bool = True,
    semantic_view_valid: bool = True,
) -> tuple[dict[str, Any], MagicMock]:
    validation = MagicMock(is_valid=valid, error=None if valid else "no access")
    view_validation = MagicMock(
        is_valid=semantic_view_valid, error=None if semantic_view_valid else "no view"
    )
    security_manager = MagicMock()
    security_manager.is_admin.return_value = admin
    with (
        patch.object(_mod, "_find_chart_by_identifier", return_value=chart),
        patch.object(_mod, "validate_chart_dataset", return_value=validation),
        patch.object(
            _mod, "validate_chart_semantic_view", return_value=view_validation
        ),
        patch.object(_mod, "event_logger", logger or MagicMock(spec=DBEventLogger)),
        patch.object(
            _mod.chart_cache_stats,
            "chart_request_stats",
            return_value=stats or _stats(),
        ) as read_stats,
        patch("superset.security_manager", security_manager),
    ):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "get_chart_performance",
                {"request": {"identifier": 7, "window_days": 3, "max_rows": 50}},
            )
    data = result.structured_content.get("result", result.structured_content)
    return data, read_stats


def test_requires_chart_read_permission() -> None:
    assert getattr(get_chart_performance, CLASS_PERMISSION_ATTR) == "Chart"
    assert getattr(get_chart_performance, METHOD_PERMISSION_ATTR) == "read"


@pytest.mark.asyncio
async def test_admin_gets_cache_miss_time_first() -> None:
    stats = _stats(
        cache_miss_query_ms_total=1234.5,
        cache_hit_rate=0.25,
        requests=8,
        requests_with_query_details=8,
        executed_queries=6,
        cached_queries=2,
    )
    data, read_stats = await _call(_chart(), stats=stats)

    read_stats.assert_called_once_with(7, 3, 50)
    assert list(data)[:3] == ["chart_id", "chart_name", "request_stats"]
    assert list(data["request_stats"])[:2] == [
        "cache_miss_query_ms_total",
        "cache_hit_rate",
    ]
    assert data["request_stats"]["cache_miss_query_ms_total"] == 1234.5
    assert data["cache_timeout"] == 600
    assert data["cache_timeout_source"] == "dataset"
    assert any("not warehouse execution time" in note for note in data["notes"])


@pytest.mark.asyncio
async def test_null_cache_and_empty_logs_are_explained() -> None:
    data, _ = await _call(_chart())
    notes = " ".join(data["notes"])
    assert data["cache_backend"] == "NullCache"
    assert "not cached" in notes
    assert "logs table was pruned" in notes


@pytest.mark.asyncio
async def test_old_rows_and_async_requests_are_explained() -> None:
    data, _ = await _call(
        _chart(), stats=_stats(requests=3, async_submitted_requests=1)
    )
    notes = " ".join(data["notes"])
    assert "#47121" in notes
    assert "undercounts" in notes
    assert "newest" not in notes


@pytest.mark.asyncio
async def test_id_capped_scan_is_explained() -> None:
    data, _ = await _call(_chart(), stats=_stats(requests=3, id_capped=True))
    assert any("newest 200000 log rows" in note for note in data["notes"])


@pytest.mark.asyncio
async def test_window_days_is_capped_at_30() -> None:
    async with Client(mcp) as client:
        with pytest.raises(ToolError):
            await client.call_tool(
                "get_chart_performance",
                {"request": {"identifier": 7, "window_days": 31}},
            )


@pytest.mark.asyncio
async def test_non_admin_gets_no_request_stats() -> None:
    data, read_stats = await _call(_chart(), admin=False)
    assert data["request_stats"] is None
    assert any("admins only" in note for note in data["notes"])
    read_stats.assert_not_called()


@pytest.mark.asyncio
async def test_custom_event_logger_is_not_read() -> None:
    data, read_stats = await _call(_chart(), logger=MagicMock())
    assert data["request_stats"] is None
    assert any("custom EVENT_LOGGER" in note for note in data["notes"])
    read_stats.assert_not_called()


@pytest.mark.asyncio
async def test_not_found_and_inaccessible() -> None:
    missing, _ = await _call(None)
    assert missing["error_type"] == "NotFound"
    hidden, _ = await _call(_chart(), valid=False)
    assert hidden["error_type"] == "DatasetNotAccessible"


@pytest.mark.asyncio
async def test_semantic_view_chart_uses_its_own_view() -> None:
    chart = _chart()
    chart.datasource_type = "semantic_view"
    chart.datasource = None
    chart.semantic_view.cache_timeout = 120

    # A SQL dataset with the same id is not consulted, for access or timeout.
    data, _ = await _call(chart, valid=False)
    assert (data["cache_timeout"], data["cache_timeout_source"]) == (120, "dataset")

    hidden, _ = await _call(chart, semantic_view_valid=False)
    assert hidden["error_type"] == "DatasetNotAccessible"
