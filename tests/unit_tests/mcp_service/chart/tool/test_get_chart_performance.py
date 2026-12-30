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

from superset.mcp_service.app import mcp
from superset.mcp_service.auth import CLASS_PERMISSION_ATTR, METHOD_PERMISSION_ATTR
from superset.mcp_service.chart.tool.get_chart_performance import (
    get_chart_performance,
)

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


async def _call(chart: Any, valid: bool = True) -> dict[str, Any]:
    validation = MagicMock(is_valid=valid, error=None if valid else "no access")
    with (
        patch.object(_mod, "_find_chart_by_identifier", return_value=chart),
        patch.object(_mod, "check_chart_data_access", return_value=validation),
    ):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "get_chart_performance", {"request": {"identifier": 7}}
            )
    return result.structured_content.get("result", result.structured_content)


def test_requires_chart_read_permission() -> None:
    assert getattr(get_chart_performance, CLASS_PERMISSION_ATTR) == "Chart"
    assert getattr(get_chart_performance, METHOD_PERMISSION_ATTR) == "read"


@pytest.mark.asyncio
async def test_cache_timeout_and_source() -> None:
    data = await _call(_chart())
    assert data["chart_id"] == 7
    assert data["cache_timeout"] == 600
    assert data["cache_timeout_source"] == "dataset"

    chart = _chart()
    chart.cache_timeout = 30
    data = await _call(chart)
    assert (data["cache_timeout"], data["cache_timeout_source"]) == (30, "chart")


@pytest.mark.asyncio
async def test_null_cache_is_explained() -> None:
    data = await _call(_chart())
    assert data["cache_backend"] == "NullCache"
    assert "not cached" in " ".join(data["notes"])


@pytest.mark.asyncio
async def test_not_found_and_inaccessible() -> None:
    missing = await _call(None)
    assert missing["error_type"] == "NotFound"
    hidden = await _call(_chart(), valid=False)
    assert hidden["error_type"] == "DatasetNotAccessible"


@pytest.mark.asyncio
async def test_semantic_view_chart_uses_its_own_view() -> None:
    chart = _chart()
    chart.datasource_type = "semantic_view"
    chart.datasource = None
    chart.semantic_view.cache_timeout = 120

    # The timeout comes from the view, not from a SQL dataset with the same id.
    data = await _call(chart)
    assert (data["cache_timeout"], data["cache_timeout_source"]) == (120, "dataset")
