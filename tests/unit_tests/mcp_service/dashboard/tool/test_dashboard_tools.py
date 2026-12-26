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
Unit tests for MCP dashboard tools (list_dashboards, get_dashboard_info)
"""

import logging
from importlib import import_module
from typing import Any, cast
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastmcp import Client, Context
from fastmcp.exceptions import ToolError
from jsonschema import validate

from superset.dashboards.permalink.types import DashboardPermalinkValue
from superset.mcp_service.app import mcp
from superset.mcp_service.dashboard.schemas import (
    DashboardError,
    DashboardInfo,
    DashboardInfoWithFilterValues,
    DEFAULT_GET_DASHBOARD_INFO_COLUMNS,
    ListDashboardsRequest,
)
from superset.utils import json

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)
get_dashboard_info_module = import_module(
    "superset.mcp_service.dashboard.tool.get_dashboard_info"
)


def _wrapped(value: str) -> str:
    return value


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture(autouse=True)
def mock_auth():
    """Mock authentication for all tests."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_user = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_basic(mock_list, mcp_server):
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.slug = "test-dashboard"
    dashboard.url = "/dashboard/1"
    dashboard.published = True
    dashboard.changed_by_name = "admin"
    dashboard.changed_on = None
    dashboard.changed_on_humanized = None
    dashboard.created_by_name = "admin"
    dashboard.created_on = None
    dashboard.created_on_humanized = None
    dashboard.tags = []
    dashboard.editors = []
    dashboard.slices = []
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = None
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.uuid = "test-dashboard-uuid-1"
    dashboard.thumbnail_url = None
    dashboard.embedded = []
    dashboard.charts = []
    dashboard._mapping = {
        "id": dashboard.id,
        "dashboard_title": dashboard.dashboard_title,
        "slug": dashboard.slug,
        "url": dashboard.url,
        "published": dashboard.published,
        "changed_by_name": dashboard.changed_by_name,
        "changed_on": dashboard.changed_on,
        "changed_on_humanized": dashboard.changed_on_humanized,
        "created_by_name": dashboard.created_by_name,
        "created_on": dashboard.created_on,
        "created_on_humanized": dashboard.created_on_humanized,
        "tags": dashboard.tags,
        "editors": dashboard.editors,
        "charts": [],
    }
    mock_list.return_value = ([dashboard], 1)
    async with Client(mcp_server) as client:
        request = ListDashboardsRequest(page=1, page_size=10)
        result = await client.call_tool(
            "list_dashboards", {"request": request.model_dump()}
        )
        data = json.loads(result.content[0].text)
        dashboards = data["dashboards"]
        assert len(dashboards) == 1
        assert dashboards[0]["dashboard_title"] == _wrapped("Test Dashboard")
        assert dashboards[0]["slug"] == "test-dashboard"
        # Note: published is not in minimal default columns (id, dashboard_title,
        # slug, url, changed_on_humanized) - use select_columns to include it

        assert "url" in data["columns_requested"]
        assert "slug" in data["columns_requested"]
        assert "changed_on_humanized" in data["columns_requested"]
        assert "url" in data["columns_loaded"]
        assert "slug" in data["columns_loaded"]


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_with_filters(mock_list, mcp_server):
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Filtered Dashboard"
    dashboard.slug = "filtered-dashboard"
    dashboard.url = "/dashboard/2"
    dashboard.published = True
    dashboard.changed_by_name = "admin"
    dashboard.changed_on = None
    dashboard.changed_on_humanized = None
    dashboard.created_by_name = "admin"
    dashboard.created_on = None
    dashboard.created_on_humanized = None
    dashboard.tags = []
    dashboard.editors = []
    dashboard.slices = []
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = None
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.uuid = None
    dashboard.thumbnail_url = None
    dashboard.embedded = []
    dashboard.charts = []
    dashboard._mapping = {
        "id": dashboard.id,
        "dashboard_title": dashboard.dashboard_title,
        "slug": dashboard.slug,
        "url": dashboard.url,
        "published": dashboard.published,
        "changed_by_name": dashboard.changed_by_name,
        "changed_on": dashboard.changed_on,
        "changed_on_humanized": dashboard.changed_on_humanized,
        "created_by_name": dashboard.created_by_name,
        "created_on": dashboard.created_on,
        "created_on_humanized": dashboard.created_on_humanized,
        "tags": dashboard.tags,
        "editors": dashboard.editors,
        "charts": [],
    }
    mock_list.return_value = ([dashboard], 1)
    async with Client(mcp_server) as client:
        filters = [
            {"col": "dashboard_title", "opr": "sw", "value": "Sales"},
            {"col": "published", "opr": "eq", "value": True},
        ]
        request = ListDashboardsRequest(
            filters=filters,
            select_columns=["id", "dashboard_title"],
            order_column="changed_on",
            order_direction="desc",
            page=1,
            page_size=50,
        )
        result = await client.call_tool(
            "list_dashboards", {"request": request.model_dump()}
        )
        data = json.loads(result.content[0].text)
        assert data["count"] == 1
        assert data["dashboards"][0]["dashboard_title"] == _wrapped(
            "Filtered Dashboard"
        )


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_with_string_filters(mock_list, mcp_server):
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:  # noqa: F841
        filters = '[{"col": "dashboard_title", "opr": "sw", "value": "Sales"}]'

        # Test that string filters are now properly parsed to objects
        request = ListDashboardsRequest(filters=filters)
        assert len(request.filters) == 1
        assert request.filters[0].col == "dashboard_title"
        assert request.filters[0].opr == "sw"
        assert request.filters[0].value == "Sales"


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_api_error(mock_list, mcp_server):
    mock_list.side_effect = ToolError("API request failed")
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError) as excinfo:  # noqa: PT012
            request = ListDashboardsRequest()
            await client.call_tool("list_dashboards", {"request": request.model_dump()})
        assert "API request failed" in str(excinfo.value)


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_with_search(mock_list, mcp_server):
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "search_dashboard"
    dashboard.slug = "search-dashboard"
    dashboard.url = "/dashboard/1"
    dashboard.published = True
    dashboard.changed_by_name = "admin"
    dashboard.changed_on = None
    dashboard.changed_on_humanized = None
    dashboard.created_by_name = "admin"
    dashboard.created_on = None
    dashboard.created_on_humanized = None
    dashboard.tags = []
    dashboard.editors = []
    dashboard.slices = []
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = None
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.uuid = None
    dashboard.thumbnail_url = None
    dashboard.embedded = []
    dashboard.charts = []
    dashboard._mapping = {
        "id": dashboard.id,
        "dashboard_title": dashboard.dashboard_title,
        "slug": dashboard.slug,
        "url": dashboard.url,
        "published": dashboard.published,
        "changed_by_name": dashboard.changed_by_name,
        "changed_on": dashboard.changed_on,
        "changed_on_humanized": dashboard.changed_on_humanized,
        "created_by_name": dashboard.created_by_name,
        "created_on": dashboard.created_on,
        "created_on_humanized": dashboard.created_on_humanized,
        "tags": dashboard.tags,
        "editors": dashboard.editors,
        "charts": [],
    }
    mock_list.return_value = ([dashboard], 1)
    async with Client(mcp_server) as client:
        request = ListDashboardsRequest(search="search_dashboard")
        result = await client.call_tool(
            "list_dashboards", {"request": request.model_dump()}
        )
        data = json.loads(result.content[0].text)
        assert data["count"] == 1
        assert data["dashboards"][0]["dashboard_title"] == _wrapped("search_dashboard")
        args, kwargs = mock_list.call_args
        assert kwargs["search"] == "search_dashboard"
        assert "dashboard_title" in kwargs["search_columns"]
        assert "slug" in kwargs["search_columns"]


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_with_simple_filters(mock_list, mcp_server):
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:
        filters = [
            {"col": "dashboard_title", "opr": "eq", "value": "Sales"},
            {"col": "published", "opr": "eq", "value": True},
        ]
        request = ListDashboardsRequest(filters=filters)
        result = await client.call_tool(
            "list_dashboards", {"request": request.model_dump()}
        )
        data = json.loads(result.content[0].text)
        assert "count" in data


def test_get_dashboard_info_docstring_documents_list_charts_escape_hatch() -> None:
    """The tool docstring tells agents how to page past the charts cap.

    Regression test for the Medialab large-dashboard report: agents calling
    get_dashboard_info on a dashboard with more charts than the response-size
    guard's cap need a documented way to retrieve the rest. This is surfaced
    to the LLM via the tool's docstring (in addition to the charts field
    description on DashboardInfo).
    """
    doc = get_dashboard_info_module.get_dashboard_info.__doc__
    assert doc is not None
    assert "list_charts" in doc


@patch(
    "superset.mcp_service.utils.url_utils.can_open_chart",
    side_effect=lambda chart: chart.id != 7,
)
@patch(
    "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
    return_value=True,
)
@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_returns_only_links_that_resolve(
    mock_info, mock_can_view_data_model_metadata, mock_can_open_chart, mcp_server
):
    """A trashed chart, or one the caller cannot open, is listed without a link."""
    from datetime import datetime

    def chart(chart_id: int, deleted_at: datetime | None = None) -> Mock:
        return Mock(
            id=chart_id,
            slice_name=f"Chart {chart_id}",
            viz_type="table",
            datasource_type="table",
            datasource_id=3,
            datasource_name="sales",
            description=None,
            deleted_at=deleted_at,
        )

    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Links"
    dashboard.slug = "links"
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.json_metadata = "{}"
    dashboard.position_json = None
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.uuid = "dashboard-uuid-links"
    dashboard.url = "/dashboard/links/"
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.deleted_at = None
    dashboard.slices = [chart(5), chart(6, deleted_at=datetime(2026, 1, 1)), chart(7)]
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []
    mock_info.return_value = dashboard

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": 1}}
        )

    urls = {c["id"]: c["url"] for c in result.structured_content["charts"]}
    assert urls[5].endswith("/explore/?slice_id=5")
    assert urls[6] is None  # trashed
    assert urls[7] is None  # the caller cannot open it
    assert result.structured_content["url"].endswith("/dashboard/links/")


@patch(
    "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
    return_value=True,
)
@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_success(
    mock_info, mock_can_view_data_model_metadata, mcp_server
):
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.slug = "test-dashboard"
    dashboard.description = "Test description"
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = "Certified by data team"
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "native-filter-1",
                    "name": "Region Filter",
                    "filterType": "filter_select",
                    "targets": [{"column": {"name": "region"}, "datasetId": 12}],
                }
            ]
        }
    )
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = None
    dashboard.changed_by = None
    dashboard.uuid = "dashboard-uuid-1"
    dashboard.url = "/dashboard/1"
    dashboard.thumbnail_url = None
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []
    dashboard.charts = []
    dashboard._mapping = {
        "id": dashboard.id,
        "dashboard_title": dashboard.dashboard_title,
        "slug": dashboard.slug,
        "url": dashboard.url,
        "published": dashboard.published,
        "changed_by_name": dashboard.changed_by_name,
        "changed_on": dashboard.changed_on,
        "changed_on_humanized": dashboard.changed_on_humanized,
        "created_by_name": dashboard.created_by_name,
        "created_on": dashboard.created_on,
        "created_on_humanized": dashboard.created_on_humanized,
        "tags": dashboard.tags,
        "editors": dashboard.editors,
        "charts": [],
    }
    mock_info.return_value = dashboard  # Only the dashboard object
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": 1}}
        )
        assert result.structured_content["dashboard_title"] == _wrapped(
            "Test Dashboard"
        )
        assert result.structured_content["description"] == _wrapped("Test description")
        assert result.structured_content["certification_details"] == _wrapped(
            "Certified by data team"
        )
        assert result.structured_content["slug"] == "test-dashboard"
        assert result.structured_content["url"].endswith("/dashboard/1")
        assert result.structured_content["uuid"] == "dashboard-uuid-1"
        assert result.structured_content["native_filters"][0]["id"] == "native-filter-1"
        # The count lets a client detect a native_filters list the size guard cut.
        assert result.structured_content["native_filter_count"] == len(
            result.structured_content["native_filters"]
        )
        assert result.structured_content["native_filters"][0]["name"] == _wrapped(
            "Region Filter"
        )
        assert result.structured_content["native_filters"][0]["targets"] == [
            {"column": {"name": _wrapped("region")}, "datasetId": 12}
        ]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_permalink_does_not_double_sanitize(
    mock_info, mcp_server
):
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.slug = "test-dashboard"
    dashboard.description = "Test description"
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = "Certified by data team"
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "native-filter-1",
                    "name": "Region Filter",
                    "filterType": "filter_select",
                    "targets": [{"column": {"name": "region"}, "datasetId": 12}],
                }
            ]
        }
    )
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = None
    dashboard.changed_by = None
    dashboard.uuid = "dashboard-uuid-1"
    dashboard.url = "/dashboard/1"
    dashboard.thumbnail_url = None
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []
    dashboard.charts = []
    mock_info.return_value = dashboard
    permalink_value = {
        "dashboardId": "1",
        "state": {
            "dataMask": {
                "native-filter-1": {
                    "filterState": {
                        "label": "EMEA",
                        "url": "https://example.com/filter-value",
                    },
                    "extraFormData": {
                        "filters": [{"col": "region", "op": "IN", "val": ["EMEA"]}]
                    },
                }
            },
            "activeTabs": ["TAB-1"],
        },
    }

    with (
        patch(
            "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink."
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink.get_dashboard_permalink",
            return_value=("permalink-1", permalink_value),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1, "permalink_key": "permalink-1"}},
            )

    assert result.structured_content["dashboard_title"] == _wrapped("Test Dashboard")
    assert result.structured_content["description"] == _wrapped("Test description")
    assert result.structured_content["certification_details"] == _wrapped(
        "Certified by data team"
    )
    assert result.structured_content["native_filters"][0]["name"] == _wrapped(
        "Region Filter"
    )
    assert result.structured_content["permalink_key"] == "permalink-1"
    assert result.structured_content["is_permalink_state"] is True
    assert result.structured_content["filter_state"]["dataMask"]["native-filter-1"][
        "filterState"
    ]["label"] == _wrapped("EMEA")
    assert result.structured_content["filter_state"]["dataMask"]["native-filter-1"][
        "filterState"
    ]["url"] == _wrapped("https://example.com/filter-value")
    assert result.structured_content["filter_state"]["dataMask"]["native-filter-1"][
        "extraFormData"
    ]["filters"][0]["val"][0] == _wrapped("EMEA")
    assert result.structured_content["filter_state"]["activeTabs"][0] == _wrapped(
        "TAB-1"
    )


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_permalink_key_includes_filter_state(
    mock_info, mcp_server
):
    """When permalink_key is provided without explicit select_columns, filter_state
    must be present in the response."""
    dashboard = Mock()
    dashboard.id = 42
    dashboard.dashboard_title = "Sales Dashboard"
    dashboard.slug = "sales"
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = None
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = None
    dashboard.changed_by = None
    dashboard.uuid = "dashboard-uuid-42"
    dashboard.url = "/dashboard/42"
    dashboard.thumbnail_url = None
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []
    dashboard.charts = []
    mock_info.return_value = dashboard

    permalink_value = {
        "dashboardId": "42",
        "state": {
            "dataMask": {},
            "activeTabs": ["TAB-A"],
        },
    }

    with (
        patch(
            "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink."
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink.get_dashboard_permalink",
            return_value=("some-key", permalink_value),
        ),
    ):
        async with Client(mcp_server) as client:
            # No explicit select_columns — tool should use its default which
            # includes filter_state when permalink_key is supplied.
            result = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 42, "permalink_key": "some-key"}},
            )

    assert "filter_state" in result.structured_content
    assert result.structured_content["is_permalink_state"] is True
    assert result.structured_content["permalink_key"] == "some-key"


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore.run_tool")
@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.asyncio
async def test_get_dashboard_info_resolves_permalink_without_identifier(
    mock_permalink, mock_run_tool, mcp_server
):
    mock_permalink.return_value = (
        "shared-key",
        {"dashboardId": "42", "state": {"activeTabs": ["TAB-A"], "dataMask": {}}},
    )
    mock_run_tool.return_value = DashboardInfo(id=42, dashboard_title="Sales Dashboard")

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"permalink_key": "shared-key"}}
        )

    assert result.structured_content["id"] == 42
    assert result.structured_content["permalink_key"] == "shared-key"
    assert result.structured_content["filter_state"]["activeTabs"] == [
        _wrapped("TAB-A")
    ]
    mock_run_tool.assert_called_once_with("42")


@patch(
    "superset.mcp_service.dashboard.permalink.get_dashboard_permalink",
    return_value=None,
)
@pytest.mark.asyncio
async def test_get_dashboard_info_invalid_permalink_is_actionable(
    mock_permalink, mcp_server
):
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"permalink_key": "expired-key"}}
        )

    assert result.structured_content["error_type"] == "permalink_not_found"
    assert "fresh shared dashboard link" in result.structured_content["error"]


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore.run_tool")
@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.asyncio
async def test_get_dashboard_info_identifier_takes_precedence_over_permalink(
    mock_permalink, mock_run_tool, mcp_server
):
    mock_permalink.return_value = (
        "dashboard-20-key",
        {"dashboardId": "20", "state": {"activeTabs": ["TAB-20"]}},
    )
    mock_run_tool.return_value = DashboardInfo(
        id=10, dashboard_title="Requested Dashboard"
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info",
            {"request": {"identifier": 10, "permalink_key": "dashboard-20-key"}},
        )

    assert result.structured_content["id"] == 10
    assert result.structured_content["is_permalink_state"] is False
    assert "filter_state" not in result.structured_content
    mock_run_tool.assert_called_once_with(10)


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore.run_tool")
@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.asyncio
async def test_get_dashboard_info_permalink_with_uuid_dashboard_id(
    mock_permalink, mock_run_tool, mcp_server
):
    """CreateDashboardPermalinkCommand stores dashboardId as the dashboard UUID,
    so an explicit identifier plus that permalink must still yield filter state.
    """
    dashboard_uuid = "3f1a2b6c-9d4e-4f80-9c2a-7b1d5e6f8a90"
    mock_permalink.return_value = (
        "uuid-key",
        {"dashboardId": dashboard_uuid, "state": {"activeTabs": ["TAB-A"]}},
    )
    mock_run_tool.return_value = DashboardInfo(
        id=42, dashboard_title="Sales Dashboard", uuid=dashboard_uuid
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info",
            {"request": {"identifier": 42, "permalink_key": "uuid-key"}},
        )

    assert result.structured_content["id"] == 42
    assert result.structured_content["is_permalink_state"] is True
    assert result.structured_content["permalink_key"] == "uuid-key"
    assert result.structured_content["filter_state"]["activeTabs"] == [
        _wrapped("TAB-A")
    ]


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore.run_tool")
@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.asyncio
async def test_get_dashboard_info_permalink_with_slug_dashboard_id(
    mock_permalink, mock_run_tool, mcp_server
):
    """Pre-3.1 permalinks can carry a slug in dashboardId."""
    mock_permalink.return_value = (
        "slug-key",
        {"dashboardId": "sales-dashboard", "state": {"activeTabs": ["TAB-A"]}},
    )
    mock_run_tool.return_value = DashboardInfo(
        id=42, dashboard_title="Sales Dashboard", slug="sales-dashboard"
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info",
            {"request": {"identifier": 42, "permalink_key": "slug-key"}},
        )

    assert result.structured_content["is_permalink_state"] is True
    assert result.structured_content["filter_state"]["activeTabs"] == [
        _wrapped("TAB-A")
    ]


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore.run_tool")
@patch(
    "superset.mcp_service.dashboard.permalink.get_dashboard_permalink",
    return_value=None,
)
@pytest.mark.asyncio
async def test_get_dashboard_info_unknown_slug_keeps_not_found_error(
    mock_permalink, mock_run_tool, mcp_server
):
    """A plain slug typo keeps its own not-found error instead of asking the
    user for a shared link they never mentioned.
    """
    mock_run_tool.return_value = DashboardError.create(
        "DashboardInfo with identifier 'sales-dashbord' not found", "not_found"
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": "sales-dashbord"}}
        )

    assert result.structured_content["error_type"] == "not_found"
    assert "sales-dashbord" in result.structured_content["error"]
    assert "fresh shared dashboard link" not in result.structured_content["error"]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_not_found(mock_info, mcp_server):
    mock_info.return_value = None  # Not found returns None
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": 999}}
        )
        assert result.structured_content["error_type"] == "not_found"

    tool = await mcp_server.get_tool("get_dashboard_info")
    assert tool.output_schema is not None
    validate(instance=result.structured_content, schema=tool.output_schema)


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_access_denied(mock_info, mcp_server):
    mock_info.return_value = None  # Access denied returns None
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": 1}}
        )
        assert result.structured_content["error_type"] == "not_found"


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_does_not_expose_access_list(mock_info, mcp_server):
    creator = Mock()
    creator.username = "workspace-admin"

    chart = Mock()
    chart.id = 10
    chart.slice_name = "Chart with access metadata"
    chart.viz_type = "table"
    chart.datasource_name = "examples"
    chart.datasource_type = "table"
    chart.description = None
    chart.cache_timeout = None
    chart.changed_by_name = None
    chart.changed_by = None
    chart.changed_on = None
    chart.created_by_name = None
    chart.created_by = None
    chart.created_on = None
    chart.uuid = None
    chart.tags = []
    chart.editors = []

    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Customer Success Home Dashboard"
    dashboard.slug = "customer-success-home"
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = None
    dashboard.position_json = None
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = creator
    dashboard.changed_by = creator
    dashboard.uuid = None
    dashboard.url = "/dashboard/1"
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.slices = [chart]
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []

    mock_info.return_value = dashboard

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": 1}}
        )

    assert result.structured_content["dashboard_title"] == _wrapped(
        "Customer Success Home Dashboard"
    )
    assert "created_by" not in result.structured_content
    assert "changed_by" not in result.structured_content
    assert "editors" not in result.structured_content
    assert "created_by" not in result.structured_content["charts"][0]
    assert "changed_by" not in result.structured_content["charts"][0]
    assert "editors" not in result.structured_content["charts"][0]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_restricted_user_redacts_data_model_metadata(
    mock_info,
    mcp_server,
):
    chart = Mock()
    chart.id = 10
    chart.slice_name = "Revenue by Deal Size"
    chart.viz_type = "echarts_timeseries_bar"
    chart.datasource_name = "Vehicle Sales"
    chart.description = None
    chart.tags = []

    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Sales Dashboard"
    dashboard.slug = "sales"
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-product-line",
                    "name": "Product Line",
                    "filterType": "filter_select",
                    "targets": [
                        {"column": {"name": "product_line"}, "datasetId": 3},
                    ],
                },
            ],
            "cross_filters_enabled": True,
        }
    )
    dashboard.position_json = None
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = None
    dashboard.changed_by = None
    dashboard.uuid = None
    dashboard.url = "/dashboard/1"
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.slices = [chart]
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []

    mock_info.return_value = dashboard

    with patch(
        "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
        return_value=False,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1}},
            )

    assert result.structured_content["dashboard_title"] == _wrapped("Sales Dashboard")
    assert result.structured_content["charts"][0]["slice_name"] == _wrapped(
        "Revenue by Deal Size"
    )
    assert (
        result.structured_content["charts"][0]["viz_type"] == "echarts_timeseries_bar"
    )
    assert result.structured_content["charts"][0]["datasource_name"] is None
    assert result.structured_content["native_filters"][0]["name"] == _wrapped(
        "Product Line"
    )
    assert result.structured_content["native_filters"][0]["targets"] == []


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_restricted_user_redacts_permalink_filter_state(
    mock_info,
    mcp_server,
):
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Sales Dashboard"
    dashboard.slug = "sales"
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = None
    dashboard.position_json = None
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = None
    dashboard.changed_by = None
    dashboard.uuid = None
    dashboard.url = "/dashboard/1"
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []

    mock_info.return_value = dashboard

    permalink_value = {
        "dashboardId": "1",
        "state": {
            "dataMask": {
                "NATIVE_FILTER-product-line": {
                    "extraFormData": {
                        "filters": [
                            {
                                "col": "product_line",
                                "op": "IN",
                                "val": ["Classic Cars"],
                                "datasetId": 3,
                            }
                        ],
                    },
                    "filterState": {"value": ["Classic Cars"]},
                },
            },
            "chartStates": {
                "42": {
                    "state": {
                        "columnState": [{"colId": "customer_email"}],
                        "filterModel": {"revenue": {"filter": 100}},
                    },
                },
            },
            "activeTabs": ["TAB-products"],
        },
    }

    with (
        patch(
            "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
            return_value=False,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink."
            "user_can_view_data_model_metadata",
            return_value=False,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink.get_dashboard_permalink",
            return_value=("abc123", permalink_value),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1, "permalink_key": "abc123"}},
            )

    assert result.structured_content["permalink_key"] == "abc123"
    assert result.structured_content["is_permalink_state"] is True
    assert result.structured_content["filter_state"] == {
        "activeTabs": [_wrapped("TAB-products")],
        "native_filter_values": [],
        "native_filter_values_incomplete": True,
    }


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_omits_requested_user_directory_fields(
    mock_list, mcp_server
):
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Customer Success Home Dashboard"
    dashboard.slug = "customer-success-home"
    dashboard.url = "/dashboard/1"
    dashboard.published = True
    dashboard.changed_by_name = "workspace-admin"
    dashboard.changed_on = None
    dashboard.changed_on_humanized = None
    dashboard.created_by_name = "workspace-admin"
    dashboard.created_on = None
    dashboard.created_on_humanized = None
    dashboard.tags = []
    dashboard.editors = []
    dashboard.slices = []
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = None
    dashboard.position_json = None
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.uuid = "test-dashboard-uuid-1"
    dashboard._mapping = {}
    mock_list.return_value = ([dashboard], 1)

    async with Client(mcp_server) as client:
        request = ListDashboardsRequest(
            page=1,
            page_size=10,
            select_columns=[
                "id",
                "dashboard_title",
                "editors",
                "created_by",
                "changed_by",
            ],
        )
        result = await client.call_tool(
            "list_dashboards", {"request": request.model_dump()}
        )

    data = json.loads(result.content[0].text)
    dashboard_data = data["dashboards"][0]
    assert dashboard_data == {
        "id": 1,
        "dashboard_title": _wrapped("Customer Success Home Dashboard"),
    }
    for field in ("editors", "created_by", "changed_by"):
        assert field not in data["columns_requested"]
        assert field not in data["columns_loaded"]
        assert field not in data["columns_available"]


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore._find_object")
@pytest.mark.asyncio
async def test_get_dashboard_info_includes_embedded_uuid(mock_find_object, mcp_server):
    """Test that get_dashboard_info returns embedded_uuid when set."""
    from superset.models.embedded_dashboard import EmbeddedDashboard

    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Embedded Dashboard"
    dashboard.slug = ""
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = "{}"
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.uuid = "94b826a5-dbd5-473d-ab58-1af676ee07e4"
    dashboard.url = "/dashboard/1"
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []

    embedded = Mock(spec=EmbeddedDashboard)
    embedded.uuid = "37c56048-d3f1-452d-b3ae-0879802dcb1f"
    dashboard.embedded = [embedded]

    mock_find_object.return_value = dashboard
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": 1}}
        )
        assert (
            result.structured_content["uuid"] == "94b826a5-dbd5-473d-ab58-1af676ee07e4"
        )
        assert (
            result.structured_content["embedded_uuid"]
            == "37c56048-d3f1-452d-b3ae-0879802dcb1f"
        )


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore._find_object")
@pytest.mark.asyncio
async def test_get_dashboard_info_embedded_uuid_none_when_not_embedded(
    mock_find_object, mcp_server
):
    """Test that embedded_uuid is None when the dashboard has not been configured
    for embedding."""
    dashboard = Mock()
    dashboard.id = 2
    dashboard.dashboard_title = "Non-Embedded Dashboard"
    dashboard.slug = ""
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = "{}"
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    dashboard.url = "/dashboard/2"
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []

    mock_find_object.return_value = dashboard
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": 2}}
        )
        assert result.structured_content.get("embedded_uuid") is None


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore._find_object")
@pytest.mark.asyncio
async def test_get_dashboard_info_by_uuid(mock_find_object, mcp_server):
    """Test getting dashboard info using UUID identifier."""
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Test Dashboard UUID"
    dashboard.slug = "test-dashboard-uuid"
    dashboard.description = "Test description"
    dashboard.css = ""
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = "{}"
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = None
    dashboard.changed_by = None
    dashboard.uuid = "c3d4e5f6-g7h8-9012-cdef-gh3456789012"
    dashboard.url = "/dashboard/1"
    dashboard.thumbnail_url = None
    dashboard.created_on_humanized = "2 days ago"
    dashboard.changed_on_humanized = "1 day ago"
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []

    mock_find_object.return_value = dashboard
    async with Client(mcp_server) as client:
        uuid_str = "c3d4e5f6-g7h8-9012-cdef-gh3456789012"
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": uuid_str}}
        )
        assert result.structured_content["dashboard_title"] == _wrapped(
            "Test Dashboard UUID"
        )


@patch("superset.mcp_service.mcp_core.ModelGetInfoCore._find_object")
@pytest.mark.asyncio
async def test_get_dashboard_info_by_slug(mock_find_object, mcp_server):
    """Test getting dashboard info using slug identifier."""
    dashboard = Mock()
    dashboard.id = 2
    dashboard.dashboard_title = "Test Dashboard Slug"
    dashboard.slug = "test-dashboard-slug"
    dashboard.description = "Test description"
    dashboard.css = ""
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = "{}"
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = None
    dashboard.changed_by = None
    dashboard.uuid = "d4e5f6g7-h8i9-0123-defg-hi4567890123"
    dashboard.url = "/dashboard/2"
    dashboard.thumbnail_url = None
    dashboard.created_on_humanized = "2 days ago"
    dashboard.changed_on_humanized = "1 day ago"
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []

    mock_find_object.return_value = dashboard
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_info", {"request": {"identifier": "test-dashboard-slug"}}
        )
        assert result.structured_content["dashboard_title"] == _wrapped(
            "Test Dashboard Slug"
        )


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_custom_uuid_slug_columns(mock_list, mcp_server):
    """Test that custom column selection includes UUID and slug when explicitly
    requested."""
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Custom Columns Dashboard"
    dashboard.slug = "custom-dashboard"
    dashboard.uuid = "test-custom-uuid-123"
    dashboard.url = "/dashboard/1"
    dashboard.published = True
    dashboard.changed_by_name = "admin"
    dashboard.changed_on = None
    dashboard.changed_on_humanized = None
    dashboard.created_by_name = "admin"
    dashboard.created_on = None
    dashboard.created_on_humanized = None
    dashboard.tags = []
    dashboard.editors = []
    dashboard.slices = []
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.json_metadata = None
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.thumbnail_url = None
    dashboard.embedded = []
    dashboard.charts = []
    dashboard._mapping = {
        "id": dashboard.id,
        "dashboard_title": dashboard.dashboard_title,
        "slug": dashboard.slug,
        "uuid": dashboard.uuid,
        "url": dashboard.url,
        "published": dashboard.published,
        "changed_by_name": dashboard.changed_by_name,
        "changed_on": dashboard.changed_on,
        "changed_on_humanized": dashboard.changed_on_humanized,
        "created_by_name": dashboard.created_by_name,
        "created_on": dashboard.created_on,
        "created_on_humanized": dashboard.created_on_humanized,
        "tags": dashboard.tags,
        "editors": dashboard.editors,
        "charts": [],
    }
    mock_list.return_value = ([dashboard], 1)
    async with Client(mcp_server) as client:
        request = ListDashboardsRequest(
            select_columns=["id", "dashboard_title", "uuid", "slug"],
            page=1,
            page_size=10,
        )
        result = await client.call_tool(
            "list_dashboards", {"request": request.model_dump()}
        )
        data = json.loads(result.content[0].text)
        dashboards = data["dashboards"]
        assert len(dashboards) == 1
        assert dashboards[0]["dashboard_title"] == _wrapped("Custom Columns Dashboard")
        assert dashboards[0]["uuid"] == "test-custom-uuid-123"
        assert dashboards[0]["slug"] == "custom-dashboard"


@patch(
    "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
    return_value=True,
)
@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_sanitizes_dashboard_descriptions_and_filter_text(
    mock_list, mock_can_view_data_model_metadata, mcp_server
):
    dashboard = Mock()
    dashboard.id = 3
    dashboard.dashboard_title = "Quarterly Dashboard"
    dashboard.slug = "quarterly-dashboard"
    dashboard.uuid = "uuid-quarterly-3"
    dashboard.deleted_at = None
    dashboard.url = "/dashboard/3"
    dashboard.published = True
    dashboard.changed_by_name = "admin"
    dashboard.changed_on = None
    dashboard.changed_on_humanized = None
    dashboard.created_by_name = "admin"
    dashboard.created_on = None
    dashboard.created_on_humanized = None
    dashboard.tags = []
    dashboard.editors = []
    dashboard.slices = []
    dashboard.description = "Summarize revenue trends"
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = "Approved by finance"
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "native-filter-2",
                    "name": "Market Filter",
                    "filterType": "filter_select",
                    "targets": [{"column": {"name": "market"}, "datasetId": 44}],
                }
            ]
        }
    )
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.thumbnail_url = None
    dashboard.embedded = []
    dashboard.charts = []
    dashboard._mapping = {
        "id": dashboard.id,
        "dashboard_title": dashboard.dashboard_title,
        "slug": dashboard.slug,
        "uuid": dashboard.uuid,
        "url": dashboard.url,
        "description": dashboard.description,
        "certification_details": dashboard.certification_details,
        "published": dashboard.published,
        "changed_by_name": dashboard.changed_by_name,
        "changed_on": dashboard.changed_on,
        "changed_on_humanized": dashboard.changed_on_humanized,
        "created_by_name": dashboard.created_by_name,
        "created_on": dashboard.created_on,
        "created_on_humanized": dashboard.created_on_humanized,
        "tags": dashboard.tags,
        "editors": dashboard.editors,
        "charts": [],
    }
    mock_list.return_value = ([dashboard], 1)

    async with Client(mcp_server) as client:
        request = ListDashboardsRequest(
            select_columns=[
                "id",
                "dashboard_title",
                "description",
                "certification_details",
                "native_filters",
                "slug",
                "uuid",
                "url",
            ],
            page=1,
            page_size=10,
        )
        result = await client.call_tool(
            "list_dashboards", {"request": request.model_dump()}
        )
        data = json.loads(result.content[0].text)
        dashboard_payload = data["dashboards"][0]

        assert dashboard_payload["dashboard_title"] == _wrapped("Quarterly Dashboard")
        assert dashboard_payload["description"] == _wrapped("Summarize revenue trends")
        assert dashboard_payload["certification_details"] == _wrapped(
            "Approved by finance"
        )
        assert dashboard_payload["native_filters"][0]["id"] == "native-filter-2"
        assert dashboard_payload["native_filters"][0]["name"] == _wrapped(
            "Market Filter"
        )
        assert dashboard_payload["native_filters"][0]["targets"] == [
            {"column": {"name": _wrapped("market")}, "datasetId": 44}
        ]
        assert dashboard_payload["slug"] == "quarterly-dashboard"
        assert dashboard_payload["uuid"] == "uuid-quarterly-3"
        assert dashboard_payload["url"].endswith("/dashboard/quarterly-dashboard/")
        assert "/superset/superset/dashboard/" not in dashboard_payload["url"]

        assert "uuid" in data["columns_requested"]
        assert "slug" in data["columns_requested"]
        assert "uuid" in data["columns_loaded"]
        assert "slug" in data["columns_loaded"]


class TestDashboardDefaultColumnFiltering:
    """Test default column filtering behavior for dashboards."""

    def test_minimal_default_columns_constant(self):
        """Test that minimal default columns are properly defined."""
        from superset.mcp_service.common.schema_discovery import (
            DASHBOARD_DEFAULT_COLUMNS,
        )

        assert set(DASHBOARD_DEFAULT_COLUMNS) == {
            "id",
            "dashboard_title",
            "slug",
            "description",
            "certified_by",
            "certification_details",
            "url",
            "changed_on",
            "changed_on_humanized",
        }

        # Heavy columns should NOT be in defaults
        assert "charts" not in DASHBOARD_DEFAULT_COLUMNS
        assert "published" not in DASHBOARD_DEFAULT_COLUMNS
        assert "native_filters" not in DASHBOARD_DEFAULT_COLUMNS
        assert "cross_filters_enabled" not in DASHBOARD_DEFAULT_COLUMNS
        assert "uuid" not in DASHBOARD_DEFAULT_COLUMNS

    def test_empty_select_columns_default(self):
        """Test that select_columns defaults to empty list which triggers
        minimal defaults in tool."""
        request = ListDashboardsRequest()
        assert request.select_columns == []

    def test_explicit_select_columns(self):
        """Test that explicit select_columns can include non-default columns."""
        request = ListDashboardsRequest(
            select_columns=["id", "dashboard_title", "published", "charts"]
        )
        assert "published" in request.select_columns
        assert "charts" in request.select_columns
        # These are explicitly requested, not defaults
        assert len(request.select_columns) == 4

    @patch("superset.daos.dashboard.DashboardDAO.list")
    @pytest.mark.asyncio
    async def test_default_columns_in_response(self, mock_list, mcp_server):
        """Test that minimal default columns appear in response metadata."""
        dashboard = Mock()
        dashboard.id = 1
        dashboard.dashboard_title = "Test Dashboard"
        dashboard.slug = "test-dashboard"
        dashboard.uuid = "test-uuid-123"
        dashboard.url = "/dashboard/1"
        dashboard.published = True
        dashboard.changed_by_name = "admin"
        dashboard.changed_on = None
        dashboard.changed_on_humanized = None
        dashboard.created_by_name = "admin"
        dashboard.created_on = None
        dashboard.created_on_humanized = None
        dashboard.tags = []
        dashboard.editors = []
        dashboard.slices = []
        dashboard.description = None
        dashboard.css = None
        dashboard.certified_by = None
        dashboard.certification_details = None
        dashboard.deleted_at = None
        dashboard.json_metadata = None
        dashboard.is_managed_externally = False
        dashboard.external_url = None
        dashboard.thumbnail_url = None
        dashboard.embedded = []
        dashboard.charts = []
        mock_list.return_value = ([dashboard], 1)

        async with Client(mcp_server) as client:
            request = ListDashboardsRequest(page=1, page_size=10)
            result = await client.call_tool(
                "list_dashboards", {"request": request.model_dump()}
            )
            data = json.loads(result.content[0].text)

            # Verify columns_requested uses minimal defaults
            assert "id" in data["columns_requested"]
            assert "dashboard_title" in data["columns_requested"]
            assert "slug" in data["columns_requested"]
            assert "url" in data["columns_requested"]
            assert "changed_on_humanized" in data["columns_requested"]

            # Verify heavy columns are NOT in columns_loaded by default
            assert "native_filters" not in data["columns_loaded"]
            assert "cross_filters_enabled" not in data["columns_loaded"]


class TestDashboardSortableColumns:
    """Test sortable columns configuration for dashboard tools."""

    def test_dashboard_sortable_columns_definition(self):
        """Test that dashboard sortable columns are properly defined."""
        from superset.mcp_service.common.schema_discovery import (
            DASHBOARD_SORTABLE_COLUMNS,
        )

        assert DASHBOARD_SORTABLE_COLUMNS == [
            "id",
            "dashboard_title",
            "slug",
            "published",
            "changed_on",
            "changed_on_delta_humanized",
            "created_on",
        ]
        # Ensure unsupported computed properties are excluded
        assert "changed_by_name" not in DASHBOARD_SORTABLE_COLUMNS
        assert "uuid" not in DASHBOARD_SORTABLE_COLUMNS

    @patch("superset.daos.dashboard.DashboardDAO.list")
    @pytest.mark.asyncio
    async def test_list_dashboards_with_valid_order_column(self, mock_list, mcp_server):
        """Test list_dashboards with valid order column."""
        mock_list.return_value = ([], 0)

        async with Client(mcp_server) as client:
            # Test with valid sortable column
            request = ListDashboardsRequest(
                order_column="dashboard_title", order_direction="desc"
            )
            result = await client.call_tool(
                "list_dashboards", {"request": request.model_dump()}
            )

            # Verify the DAO was called with the correct order column
            mock_list.assert_called_once()
            call_args = mock_list.call_args[1]
            assert call_args["order_column"] == "dashboard_title"
            assert call_args["order_direction"] == "desc"

            data = json.loads(result.content[0].text)
            assert data["count"] == 0
            assert data["dashboards"] == []

    def test_sortable_columns_in_docstring(self):
        """Test that sortable columns are documented in tool docstring."""
        from superset.mcp_service.common.schema_discovery import (
            DASHBOARD_SORTABLE_COLUMNS,
        )
        from superset.mcp_service.dashboard.tool.list_dashboards import list_dashboards

        # Check list_dashboards docstring for sortable columns documentation
        assert list_dashboards.__doc__ is not None
        assert "Sortable columns for" in list_dashboards.__doc__
        assert "order_column" in list_dashboards.__doc__
        for col in DASHBOARD_SORTABLE_COLUMNS:
            assert col in list_dashboards.__doc__

    @patch("superset.daos.dashboard.DashboardDAO.list")
    @pytest.mark.asyncio
    async def test_list_dashboards_changed_on_delta_humanized_order_column(
        self, mock_list, mcp_server
    ):
        """Regression test: order_column='changed_on_delta_humanized' is the
        "Last modified" column name used by Superset's own REST API and list
        views. Production chatbot calls pass it when asked to sort dashboards
        by "most recently modified" and must not be rejected. It resolves to
        'changed_on' for the DAO, matching REST API sort behaviour (see
        dashboards/api.py's order_columns and
        models/helpers.py:changed_on_delta_humanized)."""
        mock_list.return_value = ([], 0)

        async with Client(mcp_server) as client:
            request = ListDashboardsRequest(order_column="changed_on_delta_humanized")
            result = await client.call_tool(
                "list_dashboards", {"request": request.model_dump()}
            )

            mock_list.assert_called_once()
            call_args = mock_list.call_args[1]
            assert call_args["order_column"] == "changed_on"

            data = json.loads(result.content[0].text)
            assert data["dashboards"] == []

    @patch("superset.daos.dashboard.DashboardDAO.list")
    @pytest.mark.asyncio
    async def test_list_dashboards_invalid_order_column_raises_tool_error(
        self, mock_list, mcp_server
    ):
        """A genuinely unknown order_column must still be rejected."""
        async with Client(mcp_server) as client:
            with pytest.raises(ToolError) as excinfo:  # noqa: PT012
                await client.call_tool(
                    "list_dashboards", {"request": {"order_column": "random"}}
                )
            assert "Invalid order_column" in str(excinfo.value)
        mock_list.assert_not_called()


@patch("superset.daos.dashboard.DashboardDAO.list")
@pytest.mark.asyncio
async def test_list_dashboards_no_arguments(mock_list, mcp_server):
    """Regression test: list_dashboards must accept zero arguments without raising
    pydantic_core.ValidationError: Missing required argument: request."""
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:
        result = await client.call_tool("list_dashboards", {})
    data = json.loads(result.content[0].text)
    assert "dashboards" in data


def _minimal_dashboard() -> Mock:
    dashboard = Mock()
    dashboard.id = 1
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.slug = "test-dashboard"
    dashboard.description = None
    dashboard.css = None
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.json_metadata = json.dumps({"native_filter_configuration": []})
    dashboard.published = True
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = None
    dashboard.changed_on = None
    dashboard.created_by = None
    dashboard.changed_by = None
    dashboard.uuid = "dashboard-uuid-1"
    dashboard.url = "/dashboard/1"
    dashboard.thumbnail_url = None
    dashboard.created_on_humanized = None
    dashboard.changed_on_humanized = None
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []
    dashboard.charts = []
    return dashboard


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_direct_filter_state(mock_info, mcp_server):
    """filter_state supplied directly (no permalink) is attached to the result."""
    mock_info.return_value = _minimal_dashboard()
    filter_state = {"applied_filters": [{"col": "gender", "op": "IN", "val": ["F"]}]}
    with patch(
        "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
        return_value=True,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1, "filter_state": filter_state}},
            )
    assert result.structured_content["is_permalink_state"] is False
    assert result.structured_content["permalink_key"] is None
    assert (
        result.structured_content["filter_state"]["applied_filters"][0]["col"]
        == "gender"
    )


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_direct_filter_state_redacts_data_model_metadata(mock_info, mcp_server):
    """A caller without data-model metadata access gets dataMask/chartStates
    stripped from a directly supplied filter_state, as on the permalink path."""
    mock_info.return_value = _minimal_dashboard()
    filter_state = {
        "applied_filters": [{"col": "gender", "op": "IN", "val": ["F"]}],
        "dataMask": {"native-1": {}},
        "chartStates": {"c1": {}},
    }
    with (
        patch(
            "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dashboard.tool.get_dashboard_info."
            "user_can_view_data_model_metadata",
            return_value=False,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1, "filter_state": filter_state}},
            )
    assert "dataMask" not in result.structured_content["filter_state"]
    assert "chartStates" not in result.structured_content["filter_state"]
    assert "applied_filters" in result.structured_content["filter_state"]


@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_permalink_wins_over_filter_state(
    mock_info, mock_permalink, mcp_server
):
    """When both are given, permalink_key takes precedence over filter_state."""
    mock_info.return_value = _minimal_dashboard()
    mock_permalink.return_value = (
        "permalink-1",
        {"dashboardId": "1", "state": {"dataMask": {"native-filter-1": {}}}},
    )
    filter_state = {"applied_filters": [{"col": "gender", "op": "IN", "val": ["F"]}]}
    with (
        patch(
            "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink."
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {
                    "request": {
                        "identifier": 1,
                        "permalink_key": "permalink-1",
                        "filter_state": filter_state,
                    }
                },
            )
    assert result.structured_content["permalink_key"] == "permalink-1"
    assert "dataMask" in result.structured_content["filter_state"]
    assert "applied_filters" not in result.structured_content["filter_state"]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_direct_empty_filter_state_is_honored(mock_info, mcp_server):
    """An explicit empty {} filter_state is a cleared context, not an absent one."""
    mock_info.return_value = _minimal_dashboard()
    with patch(
        "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
        return_value=True,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1, "filter_state": {}}},
            )
    assert result.structured_content["is_permalink_state"] is False
    assert result.structured_content["filter_state"] == {}


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_explicit_default_columns_excludes_filter_state(mock_info, mcp_server):
    """A caller who explicitly projects the default columns keeps that projection:
    filter_state is not force-appended even though the values equal the defaults."""
    mock_info.return_value = _minimal_dashboard()
    filter_state = {"applied_filters": [{"col": "gender", "op": "IN", "val": ["F"]}]}
    with patch(
        "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
        return_value=True,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {
                    "request": {
                        "identifier": 1,
                        "filter_state": filter_state,
                        "select_columns": list(DEFAULT_GET_DASHBOARD_INFO_COLUMNS),
                    }
                },
            )
    assert "filter_state" not in result.structured_content
    tool = await mcp_server.get_tool("get_dashboard_info")
    assert tool.output_schema is not None
    validate(instance=result.structured_content, schema=tool.output_schema)


@pytest.mark.parametrize("privileged", [True, False])
@pytest.mark.parametrize("use_permalink", [True, False])
@pytest.mark.parametrize(
    "historical_filter_type",
    [
        None,
        "filter_select",
        "filter_range",
        "filter_time",
        "filter_timegrain",
        "filter_timecolumn",
    ],
)
@pytest.mark.asyncio
async def test_dashboard_filter_values_for_both_access_branches(
    mcp_server: Any,
    privileged: bool,
    use_permalink: bool,
    historical_filter_type: str | None,
) -> None:
    """Both input paths preserve display context without relaxing metadata access."""
    dashboard = _minimal_dashboard()
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "region",
                    "name": "Region",
                    "filterType": historical_filter_type or "filter_select",
                    "targets": [{"datasetId": 3, "column": {"name": "secret_region"}}],
                }
            ],
        }
    )
    state: dict[str, Any] = {
        "dataMask": {
            "region": {
                "filterState": {"value": ["EMEA"], "label": "EMEA"},
                "extraFormData": {
                    "filters": [{"col": "secret_region", "val": ["EMEA"]}]
                },
            }
        },
        "chartStates": {"42": {"column": "secret_region"}},
    }
    if historical_filter_type:
        # A permalink saved before an editor changed the type retains the old mask.
        state["dataMask"]["region"] = {
            "filterState": {"value": ["secret_region"], "label": "secret_region"},
            "extraFormData": {"granularity_sqla": "secret_region"},
        }
    request: dict[str, Any] = {"identifier": 1}
    if use_permalink:
        request["permalink_key"] = "key"
    else:
        request["filter_state"] = state
    with (
        patch(
            "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
        ),
        patch(
            "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
            return_value=privileged,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink.user_can_view_data_model_metadata",
            return_value=privileged,
        ),
        patch(
            "superset.mcp_service.dashboard.tool.get_dashboard_info."
            "user_can_view_data_model_metadata",
            return_value=privileged,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink.get_dashboard_permalink",
            return_value=("key", {"dashboardId": "1", "state": state}),
        ),
    ):
        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_dashboard_info", {"request": request}
            )
    returned_state = response.structured_content["filter_state"]
    if privileged:
        assert returned_state == state
    else:
        assert returned_state == {
            "native_filter_values": []
            if historical_filter_type
            else [
                {
                    "id": "region",
                    "name": "Region",
                    "filter_type": "filter_select",
                    "value": ["EMEA"],
                    "label": "EMEA",
                }
            ],
            "native_filter_values_incomplete": True,
        }
        assert "secret_region" not in str(response.structured_content)
    assert response.structured_content["is_permalink_state"] is use_permalink


def _discovery_info(**values: Any) -> DashboardInfoWithFilterValues:
    """Validate dashboard fixtures through the same public JSON schema."""
    return DashboardInfoWithFilterValues.model_validate(values)


@pytest.mark.asyncio
@pytest.mark.parametrize("include_choices", [False, True])
async def test_dashboard_discovery_projection_does_not_query(
    mcp_server: Any, include_choices: bool
) -> None:
    """Metadata-only and projected-out choice calls never schedule queries."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult

    info = _discovery_info(id=1, dashboard_title="Sales")
    with (
        patch.object(
            get_dashboard_info_module,
            "_lookup_dashboard",
            return_value=(info, DashboardLookupResult(result=info)),
        ),
        patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug"),
        patch(
            "superset.mcp_service.dashboard.filter_values.validate_discovery_configuration"
        ) as validate_config,
        patch(
            "superset.mcp_service.dashboard.filter_values.discover_filter_values"
        ) as discover,
        patch("superset.mcp_service.dashboard.filter_values._execute") as query,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {
                    "request": {
                        "identifier": 1,
                        "include_filter_values": include_choices,
                        "select_columns": ["id"],
                    }
                },
            )
    assert result.structured_content == {"id": 1}
    assert validate_config.call_count == int(include_choices)
    discover.assert_not_called()
    query.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state_kind", ["matched", "mismatched", "expired", "malformed"]
)
async def test_dashboard_discovery_uses_only_matching_raw_snapshot(
    mcp_server: Any, state_kind: str
) -> None:
    """Viewer redaction remains public while authorized raw masks hydrate choices."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult
    from superset.mcp_service.dashboard.schemas import (
        FilterValueDiscovery,
        NativeFilterAvailableValues,
        NativeFilterValueSummary,
    )

    native_filter = NativeFilterValueSummary(
        id="region", name="Region", filter_type="filter_select"
    )
    info = _discovery_info(
        id=1, uuid="board-uuid", slug="sales", native_filters=[native_filter]
    )
    state = {"dataMask": {"region": {"filterState": {"value": ["EMEA"]}}}}
    value = {
        "dashboardId": "board-uuid" if state_kind != "mismatched" else "other-uuid",
        "state": "bad-state" if state_kind == "malformed" else state,
    }
    lookup = DashboardLookupResult(
        result=info,
        permalink_key="snapshot",
        permalink_value=None
        if state_kind == "expired"
        else cast("DashboardPermalinkValue", value),
    )
    discovered = native_filter.model_copy(
        update={
            "available_values": NativeFilterAvailableValues(
                status="complete", values=["Europe, Middle East & Africa"]
            )
        }
    )
    with (
        patch.object(
            get_dashboard_info_module, "_lookup_dashboard", return_value=(info, lookup)
        ),
        patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug") as authorize,
        patch(
            "superset.mcp_service.dashboard.filter_values.validate_discovery_configuration"
        ) as validate_config,
        patch(
            "superset.mcp_service.dashboard.filter_values.discover_filter_values",
            return_value=(
                [discovered],
                FilterValueDiscovery(total_filter_count=1, offset=0),
            ),
        ) as discover,
        patch(
            "superset.mcp_service.dashboard.permalink.user_can_view_data_model_metadata",
            return_value=False,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {
                    "request": {
                        "identifier": 1,
                        "permalink_key": "snapshot",
                        "include_filter_values": True,
                    }
                },
            )
    authorize.assert_called_once_with("1")
    kwargs = discover.call_args.kwargs
    assert kwargs["snapshot_state"] == (state if state_kind == "matched" else None)
    assert kwargs["state_error"] == (
        None if state_kind == "matched" else "state_invalid"
    )
    assert isinstance(kwargs["started_at"], float)
    validate_config.assert_called_once_with(
        authorize.return_value,
        validate_config.call_args.args[1],
        started_at=kwargs["started_at"],
    )
    assert kwargs["discovery_context"] is validate_config.return_value
    payload = result.structured_content
    assert payload["native_filters"][0]["targets"] == []
    assert payload["native_filters"][0]["available_values"]["values"] == [
        "Europe, Middle East & Africa"
    ]
    assert payload["filter_value_discovery"]["scope"] == "filter_selection"
    if state_kind == "matched":
        assert "dataMask" not in payload["filter_state"]
        assert payload["filter_state"]["native_filter_values"][0]["value"] == ["EMEA"]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [None, {}, {"dataMask": None}])
async def test_scoped_dashboard_discovery_does_not_fall_back_to_defaults(
    mcp_server: Any,
    state: dict[str, Any] | None,
) -> None:
    """Scoped calls with no snapshot retain a per-filter state_missing refusal."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult
    from superset.mcp_service.dashboard.schemas import FilterValueDiscovery
    from superset.mcp_service.dashboard_scope import DashboardScope

    info = _discovery_info(id=1)
    with (
        patch.object(
            get_dashboard_info_module,
            "_lookup_dashboard",
            return_value=(info, DashboardLookupResult(result=info)),
        ),
        patch.object(
            get_dashboard_info_module,
            "get_request_dashboard_scope",
            return_value=DashboardScope(dashboard_id=1, chart_filters={}),
        ),
        patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug"),
        patch(
            "superset.mcp_service.dashboard.filter_values.validate_discovery_configuration"
        ),
        patch(
            "superset.mcp_service.dashboard.filter_values.discover_filter_values",
            return_value=([], FilterValueDiscovery(total_filter_count=0, offset=0)),
        ) as discover,
    ):
        async with Client(mcp_server) as client:
            request: dict[str, Any] = {"identifier": 1, "include_filter_values": True}
            if state is not None:
                request["filter_state"] = state
            await client.call_tool("get_dashboard_info", {"request": request})
    assert discover.call_args.kwargs["state_error"] == "state_missing"
    assert discover.call_args.kwargs["snapshot_state"] is None


@pytest.mark.parametrize("permalink", [False, True])
@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ({}, "state_missing"),
        ({"dataMask": None}, "state_missing"),
        ({"activeTabs": ["tab-1"]}, "state_missing"),
        ({"filters": []}, "state_missing"),
        ({"dataMask": []}, "state_invalid"),
        ({"dataMask": "invalid"}, "state_invalid"),
        ({"dataMask": {}}, None),
        ({"dataMask": {"region": {"filterState": {"value": ["EMEA"]}}}}, None),
    ],
)
def test_scoped_discovery_snapshot_requires_dictionary_mask(
    permalink: bool, state: dict[str, Any], reason: str | None
) -> None:
    """Both state sources require raw selection masks under dashboard scope."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult
    from superset.mcp_service.dashboard.schemas import GetDashboardInfoRequest
    from superset.mcp_service.dashboard_scope import DashboardScope

    info = _discovery_info(id=1)
    inputs: dict[str, Any] = {"identifier": 1, "include_filter_values": True}
    lookup = DashboardLookupResult(result=info)
    if permalink:
        inputs["permalink_key"] = "snapshot"
        lookup = DashboardLookupResult(
            result=info,
            permalink_key="snapshot",
            permalink_value=cast(
                "DashboardPermalinkValue", {"dashboardId": "1", "state": state}
            ),
        )
    else:
        inputs["filter_state"] = state
    with patch.object(
        get_dashboard_info_module,
        "get_request_dashboard_scope",
        return_value=DashboardScope(dashboard_id=1, chart_filters={}),
    ):
        assert get_dashboard_info_module._discovery_snapshot(
            GetDashboardInfoRequest.model_validate(inputs), info, lookup
        ) == (state if reason is None else None, reason)


@pytest.mark.parametrize("kind", ["expired", "mismatched", "malformed", "null"])
def test_scoped_invalid_snapshot_does_not_become_missing(kind: str) -> None:
    """A scoped request does not disguise invalid source state as omitted state."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult
    from superset.mcp_service.dashboard.schemas import GetDashboardInfoRequest
    from superset.mcp_service.dashboard_scope import DashboardScope

    info = _discovery_info(id=1)
    inputs: dict[str, Any] = {"identifier": 1, "include_filter_values": True}
    lookup = DashboardLookupResult(result=info)
    if kind == "null":
        inputs["filter_state"] = None
    else:
        inputs["permalink_key"] = "snapshot"
        lookup = DashboardLookupResult(
            result=info,
            permalink_key="snapshot",
            permalink_value=None
            if kind == "expired"
            else cast(
                "DashboardPermalinkValue",
                {
                    "dashboardId": "2" if kind == "mismatched" else "1",
                    "state": "invalid" if kind == "malformed" else {},
                },
            ),
        )
    with patch.object(
        get_dashboard_info_module,
        "get_request_dashboard_scope",
        return_value=DashboardScope(dashboard_id=1, chart_filters={}),
    ):
        assert get_dashboard_info_module._discovery_snapshot(
            GetDashboardInfoRequest.model_validate(inputs), info, lookup
        ) == (None, "state_invalid")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "private_error",
    [
        "Unknown native filter ID: missing",
        "Target column secret_metric requires a numeric scalar",
        "Filter private_parent must be an ancestor of child",
    ],
)
async def test_dashboard_discovery_configuration_failure_is_validation_error(
    mcp_server: Any,
    private_error: str,
) -> None:
    """Invalid configured IDs fail before the discovery helper can query."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult

    info = _discovery_info(id=1)
    with (
        patch.object(
            get_dashboard_info_module,
            "_lookup_dashboard",
            return_value=(info, DashboardLookupResult(result=info)),
        ),
        patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug"),
        patch(
            "superset.mcp_service.dashboard.filter_values.validate_discovery_configuration",
            side_effect=ValueError(private_error),
        ),
        patch(
            "superset.mcp_service.dashboard.filter_values.discover_filter_values"
        ) as discover,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_dashboard_info",
                {
                    "request": {
                        "identifier": 1,
                        "include_filter_values": True,
                        "filter_value_requests": [{"filter_id": "missing"}],
                    }
                },
            )
    assert result.structured_content["error_type"] == "invalid_request"
    assert result.structured_content["error"] == (
        "Invalid native filter discovery request. Check configured filter IDs, "
        "request modes, scalar types, and proposed parent selections."
    )
    discover.assert_not_called()


def test_discovery_size_contract_applies_with_general_guard_disabled(app: Any) -> None:
    """Tool-side finalization removes whole scalars without middleware."""
    from superset.mcp_service.dashboard.schemas import (
        FilterValueDiscovery,
        NativeFilterAvailableValues,
        NativeFilterValueSummary,
    )

    info = _discovery_info(
        id=1,
        native_filters=[
            NativeFilterValueSummary(
                id="region",
                name="Region",
                filter_type="filter_select",
                available_values=NativeFilterAvailableValues(
                    status="complete", values=["é" * 22_000]
                ),
            )
        ],
        filter_value_discovery=FilterValueDiscovery(total_filter_count=1, offset=0),
    )
    with patch.dict(app.config, {"MCP_RESPONSE_SIZE_CONFIG": {"enabled": False}}):
        result = get_dashboard_info_module._serialize_info(
            info, ["id", "native_filters", "filter_value_discovery"]
        )
    options = result["native_filters"][0]["available_values"]
    assert options["values"] == []
    assert options["status"] == "truncated"
    assert options["reason"] == "response_limit"
    assert info.native_filters[0].available_values is not None
    assert info.native_filters[0].available_values.values == ["é" * 22_000]


@pytest.mark.parametrize("key", [None, ""])
def test_supplied_empty_discovery_permalink_never_uses_defaults(
    key: str | None,
) -> None:
    """Invalid supplied snapshot controls are distinct from omitted controls."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult
    from superset.mcp_service.dashboard.schemas import GetDashboardInfoRequest

    info = _discovery_info(id=1)
    request = GetDashboardInfoRequest.model_validate(
        {"identifier": 1, "include_filter_values": True, "permalink_key": key}
    )
    assert get_dashboard_info_module._discovery_snapshot(
        request, info, DashboardLookupResult(result=info)
    ) == (None, "state_invalid")


def test_omitted_discovery_snapshot_survives_model_roundtrip() -> None:
    """Client serialization must not turn default hydration into invalid null state."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult
    from superset.mcp_service.dashboard.schemas import GetDashboardInfoRequest

    info = _discovery_info(id=1)
    request = GetDashboardInfoRequest.model_validate(
        GetDashboardInfoRequest.model_validate(
            {"identifier": 1, "include_filter_values": True}
        ).model_dump()
    )
    with patch.object(
        get_dashboard_info_module, "get_request_dashboard_scope", return_value=None
    ):
        assert get_dashboard_info_module._discovery_snapshot(
            request, info, DashboardLookupResult(result=info)
        ) == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("redirect", [False, True])
async def test_discovery_oauth_errors_preserve_authentication_guidance(
    mcp_server: Any, redirect: bool
) -> None:
    """Authentication handoffs must not become internal/query failure responses."""
    from superset.exceptions import OAuth2Error, OAuth2RedirectError
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult

    error = (
        OAuth2RedirectError(
            "https://oauth.example.test/authorize",
            "tab",
            "https://superset.example.test",
        )
        if redirect
        else OAuth2Error("provider error password=hunter2 host=db.internal")
    )
    info = _discovery_info(id=1)
    with (
        patch.object(
            get_dashboard_info_module,
            "_lookup_dashboard",
            return_value=(info, DashboardLookupResult(result=info)),
        ),
        patch.object(
            get_dashboard_info_module, "_enrich_filter_values", side_effect=error
        ),
        patch.object(Context, "error", new_callable=AsyncMock) as log_error,
    ):
        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1, "include_filter_values": True}},
            )
    assert response.structured_content["error_type"] == (
        "OAuth2Redirect" if redirect else "OAuth2Error"
    )
    log_error.assert_awaited_once()
    notification = log_error.call_args.args[0]
    assert "hunter2" not in notification
    assert "hunter2" not in str(response.structured_content)
    if redirect:
        assert "needs database OAuth authorization" in notification
        assert (
            "https://oauth.example.test/authorize"
            in response.structured_content["error"]
        )
        assert "authorize access, then retry" in response.structured_content["error"]
    else:
        assert notification.startswith(
            "OAuth2 authentication error: Something went wrong while doing OAuth2"
        )
        assert response.structured_content["error"].startswith(
            "OAuth2 authentication error: Something went wrong while doing OAuth2"
        )


@pytest.mark.asyncio
async def test_discovery_unexpected_failure_logs_exception_class(
    mcp_server: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The exception class and text go to the server log, not to the client."""
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult

    leak_marker = "password=hunter2 host=db.internal"

    info = _discovery_info(id=1)
    with (
        patch.object(
            get_dashboard_info_module,
            "_lookup_dashboard",
            return_value=(info, DashboardLookupResult(result=info)),
        ),
        patch.object(
            get_dashboard_info_module,
            "_enrich_filter_values",
            side_effect=RuntimeError(f"unexpected fixture failure {leak_marker}"),
        ),
        patch.object(Context, "error", new_callable=AsyncMock) as log_error,
        caplog.at_level(logging.ERROR),
    ):
        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1, "include_filter_values": True}},
            )
    assert response.structured_content["error_type"] == "InternalError"
    assert leak_marker not in str(response.structured_content)
    log_error.assert_awaited_once()
    notification = log_error.call_args.args[0]
    assert leak_marker not in notification
    assert notification.startswith("Failed to get dashboard info: ")
    assert "error_type=RuntimeError" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True])
async def test_discovery_superset_error_reaches_signed_in_users_only(
    mcp_server: Any, guest: bool
) -> None:
    """A Superset exception's message reaches signed-in users, not guests."""
    from superset.commands.exceptions import CommandException
    from superset.mcp_service.dashboard.permalink import DashboardLookupResult
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    marker = "filter values unavailable password=hunter2 host=db.internal"
    info = _discovery_info(id=1)
    with (
        patch.object(
            get_dashboard_info_module,
            "_lookup_dashboard",
            return_value=(info, DashboardLookupResult(result=info)),
        ),
        patch.object(
            get_dashboard_info_module,
            "_enrich_filter_values",
            side_effect=CommandException(marker),
        ),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
        patch.object(Context, "error", new_callable=AsyncMock) as log_error,
    ):
        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_dashboard_info",
                {"request": {"identifier": 1, "include_filter_values": True}},
            )
    error = response.structured_content["error"]
    assert response.structured_content["error_type"] == "InternalError"
    log_error.assert_awaited_once()
    notification = log_error.call_args.args[0]
    if guest:
        expected = f"Failed to get dashboard info: {GENERIC_ERROR_MESSAGE}"
        assert error.startswith(expected)
        assert notification.startswith(expected)
        assert "hunter2" not in str(response.structured_content)
        assert "hunter2" not in notification
    else:
        assert error.startswith(f"Failed to get dashboard info: {marker}")
        assert notification.startswith(f"Failed to get dashboard info: {marker}")


def test_discovery_metadata_bounding_uses_configured_list_limit(app: Any) -> None:
    """The tool-side guard honors operator chart-list limits with exact choices."""
    from superset.mcp_service.dashboard.schemas import (
        FilterValueDiscovery,
        NativeFilterAvailableValues,
        NativeFilterValueSummary,
    )

    info = _discovery_info(
        id=1,
        charts=[
            {"id": number, "slice_name": "x" * 500, "description": "y" * 500}
            for number in range(8)
        ],
        native_filters=[
            NativeFilterValueSummary(
                id="region",
                name="Region",
                filter_type="filter_select",
                available_values=NativeFilterAvailableValues(
                    status="complete", values=["France"]
                ),
            )
        ],
        filter_value_discovery=FilterValueDiscovery(total_filter_count=1, offset=0),
    )
    with patch.dict(
        app.config,
        {
            "MCP_RESPONSE_SIZE_CONFIG": {
                "enabled": False,
                "max_bytes": 4000,
                "max_list_items": 2,
            }
        },
    ):
        response = get_dashboard_info_module._serialize_info(
            info, ["id", "charts", "native_filters", "filter_value_discovery"]
        )
    assert len(response["charts"]) == 2
    assert response["native_filters"][0]["available_values"]["values"] == ["France"]
    assert len(info.charts) == 8


TAB_BASE_URL = "https://bi.example.test"
TAB_DASHBOARD_URL = f"{TAB_BASE_URL}/superset/dashboard/sales/"


def _tabbed_dashboard() -> Mock:
    """A dashboard whose second tab holds nested tabs with stored URL names."""
    dashboard = _minimal_dashboard()
    dashboard.url = "/superset/dashboard/sales/"
    dashboard.position_json = json.dumps(
        {
            "ROOT_ID": {"type": "ROOT", "children": ["TABS-1"]},
            "TABS-1": {"type": "TABS", "children": ["TAB-1", "TAB-2"]},
            "TAB-1": {"type": "TAB", "meta": {"text": "Overview"}, "children": []},
            "TAB-2": {
                "type": "TAB",
                "meta": {
                    "text": "Regions",
                    "urlName": "regions",
                    "previousUrlNames": ["markets"],
                },
                "children": ["TABS-2"],
            },
            "TABS-2": {"type": "TABS", "children": ["TAB-3", "TAB-4"]},
            "TAB-3": {"type": "TAB", "meta": {"text": "EMEA"}, "children": []},
            "TAB-4": {"type": "TAB", "meta": {"text": "Overview"}, "children": []},
        }
    )
    return dashboard


async def _call_dashboard_info_with_tabs(
    mcp_server: Any, request: dict[str, Any], permalink: Any = None
) -> dict[str, Any]:
    with (
        patch(
            "superset.mcp_service.dashboard.schemas.get_superset_base_url",
            return_value=TAB_BASE_URL,
        ),
        patch(
            "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink."
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.dashboard.permalink.get_dashboard_permalink",
            return_value=permalink,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool("get_dashboard_info", {"request": request})
    return cast(dict[str, Any], json.loads(result.content[0].text))


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize(
    "tab, active_tabs",
    [
        ("TAB-3", "regions/emea"),
        ("regions/emea", "regions/emea"),
        ("Regions/EMEA", "regions/emea"),
        ("MARKETS/EMEA", "regions/emea"),
        ("Regions", "regions"),
        ("REGIONS", "regions"),
        ("markets/emea", "regions/emea"),
        ("regions", "regions"),
        ("EMEA", "regions/emea"),
        ("overview", "overview"),
    ],
)
@pytest.mark.asyncio
async def test_get_dashboard_info_tab_returns_readable_tab_url(
    mock_info: Mock, mcp_server: Any, tab: str, active_tabs: str
) -> None:
    """A tab selector returns the link opening the dashboard on that tab, even
    with the default select_columns."""
    mock_info.return_value = _tabbed_dashboard()
    data = await _call_dashboard_info_with_tabs(
        mcp_server, {"identifier": 1, "tab": tab}
    )
    assert data["tab_url"] == f"{TAB_DASHBOARD_URL}?active_tabs={active_tabs}"
    assert data["url"] == TAB_DASHBOARD_URL


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_tab_url_survives_explicit_select_columns(
    mock_info: Mock, mcp_server: Any
) -> None:
    """An explicitly requested tab returns its link under any projection."""
    mock_info.return_value = _tabbed_dashboard()
    data = await _call_dashboard_info_with_tabs(
        mcp_server,
        {"identifier": 1, "tab": "regions", "select_columns": ["id"]},
    )
    assert data == {"id": 1, "tab_url": f"{TAB_DASHBOARD_URL}?active_tabs=regions"}


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize(
    "tab, error_type",
    [
        ("Missing", "tab_not_found"),
        ("emea", "tab_not_found"),
        ("", "tab_not_found"),
        ("Overview", "ambiguous_tab"),
    ],
)
@pytest.mark.asyncio
async def test_get_dashboard_info_unknown_tab_points_to_layout_tool(
    mock_info: Mock, mcp_server: Any, tab: str, error_type: str
) -> None:
    """An unknown or ambiguous tab is an actionable error, not a silent default."""
    mock_info.return_value = _tabbed_dashboard()
    data = await _call_dashboard_info_with_tabs(
        mcp_server, {"identifier": 1, "tab": tab}
    )
    assert data["error_type"] == error_type
    assert "get_dashboard_layout" in data["error"]
    assert "tabs_only=true" in data["error"]
    assert "tab_url" not in data


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_tab_on_untabbed_dashboard(
    mock_info: Mock, mcp_server: Any
) -> None:
    mock_info.return_value = _minimal_dashboard()
    data = await _call_dashboard_info_with_tabs(
        mcp_server, {"identifier": 1, "tab": "TAB-1"}
    )
    assert data["error_type"] == "tab_not_found"


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize(
    "active_tabs, expected",
    [
        (["TAB-2", "TAB-3"], f"{TAB_DASHBOARD_URL}?active_tabs=regions/emea"),
        (["TAB-1"], f"{TAB_DASHBOARD_URL}?active_tabs=overview"),
        # A stale nested ID does not change the explicitly selected top-level tab.
        (["TAB-1", "TAB-3"], f"{TAB_DASHBOARD_URL}?active_tabs=overview"),
        # A lone nested ID opens its enclosing tabs too, as in the browser.
        (["TAB-3"], f"{TAB_DASHBOARD_URL}?active_tabs=regions/emea"),
        (["TAB-4"], f"{TAB_DASHBOARD_URL}?active_tabs=regions/overview"),
        (["TAB-unknown"], None),
        ("TAB-1", None),
    ],
)
@pytest.mark.asyncio
async def test_get_dashboard_info_permalink_active_tabs_give_tab_url(
    mock_info: Mock, mcp_server: Any, active_tabs: Any, expected: str | None
) -> None:
    """A shared permalink's active tabs are returned as a readable link."""
    mock_info.return_value = _tabbed_dashboard()
    data = await _call_dashboard_info_with_tabs(
        mcp_server,
        {"identifier": 1, "permalink_key": "shared-key"},
        permalink=(
            "shared-key",
            {"dashboardId": "1", "state": {"activeTabs": active_tabs}},
        ),
    )
    assert data["filter_state"]["activeTabs"] == active_tabs
    assert data.get("tab_url") == expected


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_requested_tab_wins_over_permalink_tabs(
    mock_info: Mock, mcp_server: Any
) -> None:
    mock_info.return_value = _tabbed_dashboard()
    data = await _call_dashboard_info_with_tabs(
        mcp_server,
        {"identifier": 1, "permalink_key": "shared-key", "tab": "TAB-1"},
        permalink=(
            "shared-key",
            {"dashboardId": "1", "state": {"activeTabs": ["TAB-2", "TAB-3"]}},
        ),
    )
    assert data["tab_url"] == f"{TAB_DASHBOARD_URL}?active_tabs=overview"


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_info_without_tab_omits_tab_url(
    mock_info: Mock, mcp_server: Any
) -> None:
    """The default response shape is unchanged when no tab is involved."""
    mock_info.return_value = _tabbed_dashboard()
    data = await _call_dashboard_info_with_tabs(mcp_server, {"identifier": 1})
    assert "tab_url" not in data


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize("selector", ["sales", "Sales"])
@pytest.mark.asyncio
async def test_get_dashboard_info_title_and_other_tabs_url_name_are_ambiguous(
    mock_info: Mock, mcp_server: Any, selector: str
) -> None:
    """Conflicting exact titles and URL names must not return another tab's URL."""
    dashboard = _tabbed_dashboard()
    position = json.loads(dashboard.position_json)
    position["TAB-1"]["meta"].update(text="revenue", urlName="sales")
    position["TAB-2"]["meta"].update(text=selector, urlName="sales-2")
    dashboard.position_json = json.dumps(position)
    mock_info.return_value = dashboard
    data = await _call_dashboard_info_with_tabs(
        mcp_server, {"identifier": 1, "tab": selector}
    )
    assert data["error_type"] == "ambiguous_tab"
    assert "Multiple tabs match this selector" in data["error"]
    assert "tab_url" not in data
