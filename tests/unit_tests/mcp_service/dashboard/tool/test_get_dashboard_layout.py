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

"""Unit tests for the MCP get_dashboard_layout tool."""

from typing import Any
from unittest.mock import Mock, patch

import pytest
from fastmcp import Client, FastMCP

from superset.mcp_service.app import mcp
from superset.mcp_service.dashboard.schemas import (
    _extract_layout_from_position,
)
from superset.utils import json
from tests.unit_tests.mcp_service.conftest import regular_user

BASE_URL = "https://bi.example.test"
DASHBOARD_URL = f"{BASE_URL}/superset/dashboard/sales/"


def _wrapped(value: str) -> str:
    return value


def _build_dashboard_mock(
    *,
    dashboard_id: int = 1,
    title: str = "Test Dashboard",
    uuid: str | None = "dashboard-uuid-1",
    position_json: str | None = None,
    url: str | None = None,
) -> Mock:
    dashboard = Mock()
    dashboard.id = dashboard_id
    dashboard.dashboard_title = title
    dashboard.uuid = uuid
    dashboard.position_json = position_json
    dashboard.url = url
    dashboard.slices = []
    return dashboard


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture(autouse=True)
def mock_auth():
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_user = regular_user()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


def _simple_layout() -> str:
    return json.dumps(
        {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {
                "type": "ROOT",
                "id": "ROOT_ID",
                "children": ["GRID_ID"],
            },
            "GRID_ID": {
                "type": "GRID",
                "id": "GRID_ID",
                "parents": ["ROOT_ID"],
                "children": ["ROW-1"],
            },
            "ROW-1": {
                "type": "ROW",
                "id": "ROW-1",
                "parents": ["ROOT_ID", "GRID_ID"],
                "children": ["CHART-a"],
                "meta": {"background": "BACKGROUND_TRANSPARENT"},
            },
            "CHART-a": {
                "type": "CHART",
                "id": "CHART-a",
                "parents": ["ROOT_ID", "GRID_ID", "ROW-1"],
                "children": [],
                "meta": {
                    "chartId": 42,
                    "sliceName": "Revenue Chart",
                    "width": 4,
                    "height": 50,
                },
            },
        }
    )


def _tabbed_layout() -> str:
    return json.dumps(
        {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {
                "type": "ROOT",
                "id": "ROOT_ID",
                "children": ["TABS-1"],
            },
            "TABS-1": {
                "type": "TABS",
                "id": "TABS-1",
                "parents": ["ROOT_ID"],
                "children": ["TAB-1", "TAB-2"],
                "meta": {},
            },
            "TAB-1": {
                "type": "TAB",
                "id": "TAB-1",
                "parents": ["ROOT_ID", "TABS-1"],
                "children": ["ROW-1"],
                "meta": {"text": "Overview"},
            },
            "ROW-1": {
                "type": "ROW",
                "id": "ROW-1",
                "parents": ["ROOT_ID", "TABS-1", "TAB-1"],
                "children": ["CHART-a"],
                "meta": {},
            },
            "CHART-a": {
                "type": "CHART",
                "id": "CHART-a",
                "parents": ["ROOT_ID", "TABS-1", "TAB-1", "ROW-1"],
                "children": [],
                "meta": {
                    "chartId": 10,
                    "sliceNameOverride": "Top KPIs",
                    "sliceName": "Top KPIs Source",
                    "width": 6,
                    "height": 40,
                },
            },
            "TAB-2": {
                "type": "TAB",
                "id": "TAB-2",
                "parents": ["ROOT_ID", "TABS-1"],
                "children": ["ROW-2"],
                "meta": {"text": "Details"},
            },
            "ROW-2": {
                "type": "ROW",
                "id": "ROW-2",
                "parents": ["ROOT_ID", "TABS-1", "TAB-2"],
                "children": ["CHART-b"],
                "meta": {},
            },
            "CHART-b": {
                "type": "CHART",
                "id": "CHART-b",
                "parents": ["ROOT_ID", "TABS-1", "TAB-2", "ROW-2"],
                "children": [],
                "meta": {
                    "chartId": 20,
                    "sliceName": "Detail Chart",
                    "width": 12,
                    "height": 60,
                },
            },
        }
    )


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_layout_basic(mock_find, mcp_server):
    mock_find.return_value = _build_dashboard_mock(position_json=_simple_layout())

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1}}
        )
        data = json.loads(result.content[0].text)

    assert data["id"] == 1
    assert data["dashboard_title"] == _wrapped("Test Dashboard")
    assert data["uuid"] == "dashboard-uuid-1"
    assert data["has_layout"] is True
    assert data["tabs"] == []
    assert len(data["charts"]) == 1
    chart = data["charts"][0]
    assert chart["chart_id"] == 42
    assert chart["slice_name"] == _wrapped("Revenue Chart")
    assert chart.get("tab_id") is None
    assert chart["tab_path"] == []
    assert chart["width"] == 4
    assert chart["height"] == 50


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_layout_tabbed(mock_find, mcp_server):
    mock_find.return_value = _build_dashboard_mock(
        title="Sales Overview", position_json=_tabbed_layout()
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1}}
        )
        data = json.loads(result.content[0].text)

    assert data["has_layout"] is True
    assert [t["id"] for t in data["tabs"]] == ["TAB-1", "TAB-2"]
    assert data["tabs"][0]["name"] == _wrapped("Overview")
    assert data["tabs"][0]["chart_ids"] == [10]
    assert data["tabs"][1]["name"] == _wrapped("Details")
    assert data["tabs"][1]["chart_ids"] == [20]

    charts_by_id = {c["chart_id"]: c for c in data["charts"]}
    assert charts_by_id[10]["slice_name"] == _wrapped("Top KPIs")
    assert charts_by_id[10]["tab_id"] == "TAB-1"
    assert charts_by_id[10]["tab_path"] == [_wrapped("Overview")]
    assert charts_by_id[20]["tab_id"] == "TAB-2"
    assert charts_by_id[20]["tab_path"] == [_wrapped("Details")]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_layout_empty(mock_find, mcp_server):
    mock_find.return_value = _build_dashboard_mock(position_json=None)

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1}}
        )
        data = json.loads(result.content[0].text)

    assert data["has_layout"] is False
    assert data["tabs"] == []
    assert data["charts"] == []


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_layout_not_found(mock_find, mcp_server):
    mock_find.return_value = None

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 999}}
        )
        data = json.loads(result.content[0].text)

    assert data["error_type"] == "not_found"


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.parametrize("options", [{}, {"tabs_only": True}, {"tab": "TAB-1"}])
@pytest.mark.asyncio
async def test_get_dashboard_layout_resolves_shared_permalink(
    mock_permalink, mock_find, mcp_server, options
):
    mock_permalink.return_value = (
        "shared-key",
        {
            "dashboardId": "42",
            "state": {
                "activeTabs": ["TAB-2"],
                "dataMask": {"FILTER-1": {"filterState": {"value": "EMEA"}}},
            },
        },
    )
    mock_find.return_value = _build_dashboard_mock(
        dashboard_id=42, position_json=_tabbed_layout()
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {
                "request": {
                    "identifier": "https://example.test/superset/dashboard/p/shared-key/",
                    **options,
                }
            },
        )
        data = json.loads(result.content[0].text)

    assert data["id"] == 42
    assert data["permalink_key"] == "shared-key"
    assert data["is_permalink_state"] is True
    assert data["filter_state"]["activeTabs"] == [_wrapped("TAB-2")]
    assert mock_find.call_args_list[-1].args == (42,)
    # The explicit scope applies on top of the preserved permalink state, even
    # when it selects a tab other than the permalink's active tab.
    if options.get("tabs_only"):
        assert data["scope"] == {
            "tabs_only": True,
            "tab_id": None,
            "untabbed_only": False,
        }
        assert [tab["id"] for tab in data["tab_tree"]] == ["TAB-1", "TAB-2"]
        assert data["charts"] == []
    elif options.get("tab"):
        assert data["scope"] == {
            "tabs_only": False,
            "tab_id": "TAB-1",
            "untabbed_only": False,
        }
        assert [tab["id"] for tab in data["tabs"]] == ["TAB-1"]
        assert [chart["chart_id"] for chart in data["charts"]] == [10]
    else:
        assert data["scope"] is None
        assert [chart["chart_id"] for chart in data["charts"]] == [10, 20]


@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.asyncio
async def test_get_dashboard_layout_invalid_permalink_is_actionable(
    mock_permalink, mcp_server
):
    mock_permalink.return_value = None

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"permalink_key": "expired-key"}}
        )
        data = json.loads(result.content[0].text)

    assert data["error_type"] == "permalink_not_found"
    assert "fresh shared dashboard link" in data["error"]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.asyncio
async def test_get_dashboard_layout_identifier_takes_precedence_over_permalink(
    mock_permalink, mock_find, mcp_server
):
    mock_permalink.return_value = (
        "dashboard-20-key",
        {"dashboardId": "20", "state": {"activeTabs": ["TAB-20"]}},
    )
    mock_find.return_value = _build_dashboard_mock(
        dashboard_id=10, position_json=_tabbed_layout()
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {"request": {"identifier": 10, "permalink_key": "dashboard-20-key"}},
        )
        data = json.loads(result.content[0].text)

    assert data["id"] == 10
    assert data["is_permalink_state"] is False
    mock_find.assert_called_once_with(10, query_options=None)


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.asyncio
async def test_get_dashboard_layout_permalink_with_uuid_dashboard_id(
    mock_permalink, mock_find, mcp_server
):
    """CreateDashboardPermalinkCommand stores dashboardId as the dashboard UUID,
    so an explicit identifier plus that permalink must still yield filter state.
    """
    dashboard_uuid = "3f1a2b6c-9d4e-4f80-9c2a-7b1d5e6f8a90"
    mock_permalink.return_value = (
        "uuid-key",
        {"dashboardId": dashboard_uuid, "state": {"activeTabs": ["TAB-2"]}},
    )
    mock_find.return_value = _build_dashboard_mock(
        dashboard_id=42, uuid=dashboard_uuid, position_json=_tabbed_layout()
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {"request": {"identifier": 42, "permalink_key": "uuid-key"}},
        )
        data = json.loads(result.content[0].text)

    assert data["id"] == 42
    assert data["is_permalink_state"] is True
    assert data["permalink_key"] == "uuid-key"
    assert data["filter_state"]["activeTabs"] == [_wrapped("TAB-2")]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@patch(
    "superset.mcp_service.dashboard.permalink.get_dashboard_permalink",
    return_value=None,
)
@pytest.mark.asyncio
async def test_get_dashboard_layout_unknown_slug_keeps_not_found_error(
    mock_permalink, mock_find, mcp_server
):
    """A plain slug typo keeps its own not-found error instead of asking the
    user for a shared link they never mentioned.
    """
    mock_find.return_value = None

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": "sales-dashbord"}}
        )
        data = json.loads(result.content[0].text)

    assert data["error_type"] == "not_found"
    assert "sales-dashbord" in data["error"]
    assert "fresh shared dashboard link" not in data["error"]


def test_extract_layout_handles_invalid_json():
    tabs, charts = _extract_layout_from_position("{ not json")
    assert tabs == []
    assert charts == []


def test_extract_layout_handles_missing_root():
    tabs, charts = _extract_layout_from_position(json.dumps({"FOO": {"type": "ROW"}}))
    assert tabs == []
    assert charts == []


def test_extract_layout_lists_tabs_in_children_order_not_key_order() -> None:
    def tab(name: str, children: list[str]) -> dict[str, Any]:
        return {"type": "TAB", "children": children, "meta": {"text": name}}

    position = {
        "ROOT_ID": {"type": "ROOT", "children": ["TABS-1"]},
        "TAB-second": tab("Second", []),
        "TAB-inner": tab("Inner", []),
        "TAB-first": tab("First", ["TABS-2"]),
        "TABS-2": {"type": "TABS", "children": ["TAB-inner"]},
        "TABS-1": {"type": "TABS", "children": ["TAB-first", "TAB-second"]},
    }

    tabs, _ = _extract_layout_from_position(json.dumps(position))

    assert [tab.name for tab in tabs] == ["First", "Inner", "Second"]


def test_get_dashboard_info_omitted_fields_references_layout_tool():
    """The position_json omission message must point agents at get_dashboard_layout."""
    from superset.mcp_service.dashboard.schemas import _build_omitted_fields

    omitted = _build_omitted_fields(
        json_metadata_str=None, position_json_str='{"ROOT_ID": {}}'
    )
    assert "get_dashboard_layout" in omitted["position_json"]


@pytest.fixture
def large_tabbed_layout() -> str:
    """Generate 114 nested tabs and 404 charts without storing a large fixture."""
    position: dict[str, Any] = {
        "ROOT_ID": {"type": "ROOT", "children": ["TABS-root"]},
        "TABS-root": {
            "type": "TABS",
            "children": [f"TAB-group-{i}" for i in range(14)],
        },
    }
    for group in range(14):
        position[f"TAB-group-{group}"] = {
            "type": "TAB",
            "meta": {"text": f"Group {group}"},
            "children": [f"TABS-group-{group}"],
        }
        position[f"TABS-group-{group}"] = {
            "type": "TABS",
            "children": [f"TAB-leaf-{i}" for i in range(group, 100, 14)],
        }
    for leaf in range(100):
        position[f"TAB-leaf-{leaf}"] = {
            "type": "TAB",
            "meta": {"text": f"Detail {leaf}"},
            "children": [f"CHART-{i}" for i in range(leaf * 4, leaf * 4 + 4)],
        }
    position["ROW-shared"] = {
        "type": "ROW",
        "children": [f"CHART-{i}" for i in range(400, 404)],
    }
    position["ROOT_ID"]["children"].append("ROW-shared")
    for chart in range(404):
        position[f"CHART-{chart}"] = {
            "type": "CHART",
            "meta": {
                "chartId": chart,
                "sliceName": f"Chart {chart}: " + "Detailed metric description " * 12,
                "width": 6,
                "height": 40,
            },
        }
    return json.dumps(position)


@patch(
    "superset.mcp_service.dashboard.schemas.get_superset_base_url",
    return_value=BASE_URL,
)
@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_layout_tabs_only_large_tree(
    mock_find: Mock,
    mock_base_url: Mock,
    mcp_server: FastMCP,
    large_tabbed_layout: str,
) -> None:
    """All tabs fit comfortably under the guard without any chart positions."""
    from fastmcp.tools import ToolResult

    from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

    mock_find.return_value = _build_dashboard_mock(
        position_json=large_tabbed_layout, url="/superset/dashboard/sales/"
    )
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tabs_only": True}}
        )
    data = json.loads(result.content[0].text)
    assert len(data["tab_tree"]) == 114
    assert data["tabs"] == []
    assert data["charts"] == []
    assert data["untabbed_chart_count"] == 4
    assert data["scope"] == {"tabs_only": True, "tab_id": None, "untabbed_only": False}
    tabs = {tab["id"]: tab for tab in data["tab_tree"]}
    assert tabs["TAB-group-0"] == {
        "id": "TAB-group-0",
        "name": "Group 0",
        "parent_tab_id": None,
        "depth": 0,
        "chart_count": 32,
        "url_name": "group-0",
    }
    assert tabs["TAB-leaf-0"] == {
        "id": "TAB-leaf-0",
        "name": "Detail 0",
        "parent_tab_id": "TAB-group-0",
        "depth": 1,
        "chart_count": 4,
        "url_name": "group-0/detail-0",
    }
    assert all("chart_ids" not in tab for tab in data["tab_tree"])
    # Master guards exact UTF-8 bytes; also bound the legacy bytes/4 estimate.
    response_bytes = get_response_size_bytes(ToolResult(content=result.content))
    assert response_bytes < 25_000
    assert response_bytes / 4 < 20_000 / 3


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize(
    "tab, tab_id",
    [
        ("TAB-group-0", "TAB-group-0"),
        ("Group 0", "TAB-group-0"),
        ("TAB-leaf-0", "TAB-leaf-0"),
        ("Detail 0", "TAB-leaf-0"),
    ],
)
@pytest.mark.asyncio
async def test_layout_tab_filter_large_tree(
    mock_find: Mock,
    mcp_server: FastMCP,
    large_tabbed_layout: str,
    tab: str,
    tab_id: str,
) -> None:
    """IDs and exact titles select only a tab and its descendants."""
    mock_find.return_value = _build_dashboard_mock(position_json=large_tabbed_layout)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tab": tab}}
        )
    data = json.loads(result.content[0].text)
    leaves = range(0, 100, 14) if tab_id == "TAB-group-0" else [0]
    expected_chart_ids = {leaf * 4 + offset for leaf in leaves for offset in range(4)}
    assert {chart["chart_id"] for chart in data["charts"]} == expected_chart_ids
    assert len(data["tabs"]) == (9 if len(expected_chart_ids) == 32 else 1)
    assert all(
        chart["width"] == 6 and chart["height"] == 40 for chart in data["charts"]
    )
    assert data["charts"][0]["tab_path"] == ["Group 0", "Detail 0"]
    assert data["scope"] == {
        "tabs_only": False,
        "tab_id": tab_id,
        "untabbed_only": False,
    }
    assert data["tab_tree"] == []


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_layout_default_response_includes_component_identity(
    mock_find: Mock, mcp_server: FastMCP
) -> None:
    """Omitting scope options returns the full layout with chart move identities."""
    dashboard = _build_dashboard_mock(position_json=_tabbed_layout())
    mock_find.return_value = dashboard
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1}}
        )
    data = json.loads(result.content[0].text)
    assert data.pop("components") == []
    assert data.pop("components_total") == 0
    assert data.pop("components_next_offset") is None
    assert data == {
        "id": 1,
        "dashboard_title": "Test Dashboard",
        "uuid": "dashboard-uuid-1",
        "has_layout": True,
        "permalink_key": None,
        "filter_state": None,
        "is_permalink_state": False,
        "tab_tree": [],
        "untabbed_chart_count": 0,
        "scope": None,
        "tabs": [
            {
                "id": "TAB-1",
                "name": "Overview",
                "parent_tab_id": None,
                "chart_ids": [10],
                "url_name": "overview",
                "url": None,
            },
            {
                "id": "TAB-2",
                "name": "Details",
                "parent_tab_id": None,
                "chart_ids": [20],
                "url_name": "details",
                "url": None,
            },
        ],
        "charts": [
            {
                "component_id": "CHART-a",
                "chart_id": 10,
                "slice_name": "Top KPIs",
                "tab_id": "TAB-1",
                "tab_path": ["Overview"],
                "width": 6,
                "height": 40,
            },
            {
                "component_id": "CHART-b",
                "chart_id": 20,
                "slice_name": "Detail Chart",
                "tab_id": "TAB-2",
                "tab_path": ["Details"],
                "width": 12,
                "height": 60,
            },
        ],
    }


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_layout_tabs_only_with_filter(
    mock_find: Mock, mcp_server: FastMCP, large_tabbed_layout: str
) -> None:
    """Summary mode composes with tab scoping and keeps absolute depth."""
    mock_find.return_value = _build_dashboard_mock(position_json=large_tabbed_layout)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {"request": {"identifier": 1, "tabs_only": True, "tab": "Detail 0"}},
        )
    data = json.loads(result.content[0].text)
    assert data["charts"] == []
    assert data["tabs"] == []
    assert len(data["tab_tree"]) == 1
    assert data["tab_tree"][0]["depth"] == 1
    assert data["tab_tree"][0]["parent_tab_id"] == "TAB-group-0"
    assert data["scope"] == {
        "tabs_only": True,
        "tab_id": "TAB-leaf-0",
        "untabbed_only": False,
    }


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize(
    "tab, error_type", [("Missing", "tab_not_found"), ("Same", "ambiguous_tab")]
)
@pytest.mark.asyncio
async def test_layout_tab_filter_errors(
    mock_find: Mock, mcp_server: FastMCP, tab: str, error_type: str
) -> None:
    """Do not silently choose among duplicate titles or fall back to a full layout."""
    position = json.loads(_tabbed_layout())
    position["TAB-1"]["meta"]["text"] = "Same"
    position["TAB-2"]["meta"]["text"] = "Same"
    mock_find.return_value = _build_dashboard_mock(position_json=json.dumps(position))
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tab": tab}}
        )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == error_type
    assert "tabs_only" in data["error"]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_layout_tab_id_precedes_title_and_filters_placements(
    mock_find: Mock, mcp_server: FastMCP
) -> None:
    """A chart reused in another tab must not leak that tab's placement."""
    position = json.loads(_tabbed_layout())
    position["TAB-2"]["meta"]["text"] = "TAB-1"
    position["CHART-b"]["meta"]["chartId"] = 10
    mock_find.return_value = _build_dashboard_mock(position_json=json.dumps(position))
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tab": "TAB-1"}}
        )
    data = json.loads(result.content[0].text)
    assert [tab["id"] for tab in data["tabs"]] == ["TAB-1"]
    assert len(data["charts"]) == 1
    assert data["charts"][0]["tab_id"] == "TAB-1"


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize("position", [None, "{}", "invalid", _simple_layout()])
@pytest.mark.asyncio
async def test_layout_tabs_only_without_tabs(
    mock_find: Mock, mcp_server: FastMCP, position: str | None
) -> None:
    """Tab discovery without tabs offers recovery instead of an empty layout."""
    mock_find.return_value = _build_dashboard_mock(position_json=position)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tabs_only": True}}
        )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "tab_not_found"
    assert "no tabs" in data["error"]
    assert "untabbed_only=true" in data["error"]
    assert "full layout" in data["error"]
    assert "charts" not in data


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize("tab", ["", "   "])
@pytest.mark.asyncio
async def test_layout_rejects_blank_tab(
    mock_find: Mock, mcp_server: FastMCP, tab: str
) -> None:
    """Blank selectors return actionable errors through the MCP client."""
    mock_find.return_value = _build_dashboard_mock(position_json=_tabbed_layout())
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tab": tab}}
        )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "tab_not_found"
    assert "tab must not be blank" in data["error"]
    assert "tabs_only=true" in data["error"]
    assert "charts" not in data


def _mixed_layout() -> str:
    """A ROOT/GRID layout with one chart in a ROW above the tabs."""
    position = json.loads(_tabbed_layout())
    position["ROOT_ID"]["children"] = ["GRID_ID"]
    position["GRID_ID"] = {
        "type": "GRID",
        "id": "GRID_ID",
        "parents": ["ROOT_ID"],
        "children": ["ROW-top", "TABS-1"],
    }
    position["ROW-top"] = {
        "type": "ROW",
        "id": "ROW-top",
        "parents": ["ROOT_ID", "GRID_ID"],
        "children": ["CHART-u"],
        "meta": {},
    }
    position["CHART-u"] = {
        "type": "CHART",
        "id": "CHART-u",
        "parents": ["ROOT_ID", "GRID_ID", "ROW-top"],
        "children": [],
        "meta": {"chartId": 30, "sliceName": "Headline KPI", "width": 12},
    }
    return json.dumps(position)


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_layout_untabbed_charts_are_reachable(
    mock_find: Mock, mcp_server: FastMCP
) -> None:
    """Charts outside every tab are counted in every scope and selectable alone."""
    mock_find.return_value = _build_dashboard_mock(position_json=_mixed_layout())
    async with Client(mcp_server) as client:
        full = json.loads(
            (
                await client.call_tool(
                    "get_dashboard_layout", {"request": {"identifier": 1}}
                )
            )
            .content[0]
            .text
        )
        summary = json.loads(
            (
                await client.call_tool(
                    "get_dashboard_layout",
                    {"request": {"identifier": 1, "tabs_only": True}},
                )
            )
            .content[0]
            .text
        )
        untabbed = json.loads(
            (
                await client.call_tool(
                    "get_dashboard_layout",
                    {"request": {"identifier": 1, "untabbed_only": True}},
                )
            )
            .content[0]
            .text
        )

    assert {chart["chart_id"] for chart in full["charts"]} == {10, 20, 30}
    assert full["untabbed_chart_count"] == 1
    assert summary["untabbed_chart_count"] == 1
    assert [tab["id"] for tab in summary["tab_tree"]] == ["TAB-1", "TAB-2"]
    assert untabbed["untabbed_chart_count"] == 1
    assert untabbed["tabs"] == []
    assert untabbed["scope"] == {
        "tabs_only": False,
        "tab_id": None,
        "untabbed_only": True,
    }
    assert untabbed["charts"] == [
        {
            "component_id": "CHART-u",
            "chart_id": 30,
            "slice_name": "Headline KPI",
            "tab_path": [],
            "width": 12,
        }
    ]
    # Scoping only removes placements; it never adds one the full layout lacks.
    assert all(chart in full["charts"] for chart in untabbed["charts"])


def test_layout_untabbed_count_is_distinct_charts() -> None:
    """untabbed_chart_count counts distinct charts; untabbed_only lists placements."""
    from superset.mcp_service.utils.response_size_utils import (
        format_size_limit_error,
    )

    position = json.loads(_mixed_layout())
    position["ROW-top"]["children"] = ["CHART-u", "CHART-u2", "CHART-none"]
    position["CHART-u2"] = {
        **position["CHART-u"],
        "id": "CHART-u2",
    }
    position["CHART-none"] = {
        "type": "CHART",
        "id": "CHART-none",
        "parents": ["ROOT_ID", "GRID_ID", "ROW-top"],
        "children": [],
        "meta": {"sliceName": "Unsaved"},
    }
    position_json = json.dumps(position)

    full = _scoped_payload(position_json)
    untabbed = _scoped_payload(position_json, untabbed_only=True)
    assert full["untabbed_chart_count"] == 1
    assert [chart.get("chart_id") for chart in untabbed["charts"]] == [30, 30, None]

    message = format_size_limit_error(
        tool_name="get_dashboard_layout",
        params={"request": {"identifier": 1}},
        actual_bytes=200_000,
        max_bytes=100_000,
        response=full,
    )
    assert "outside every tab (1 distinct chart)." in message


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_layout_untabbed_only_on_untabbed_dashboard(
    mock_find: Mock, mcp_server: FastMCP
) -> None:
    """On a dashboard without tabs, untabbed_only is the full chart list."""
    mock_find.return_value = _build_dashboard_mock(position_json=_simple_layout())
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {"request": {"identifier": 1, "untabbed_only": True}},
        )
    data = json.loads(result.content[0].text)
    assert [chart["chart_id"] for chart in data["charts"]] == [42]
    assert data["untabbed_chart_count"] == 1


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_layout_tab_on_untabbed_dashboard_does_not_loop(
    mock_find: Mock, mcp_server: FastMCP
) -> None:
    """Selecting a tab on an untabbed dashboard must not point back at tabs_only."""
    mock_find.return_value = _build_dashboard_mock(position_json=_simple_layout())
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tab": "TAB-1"}}
        )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "tab_not_found"
    assert "no tabs" in data["error"]
    assert "tabs_only" not in data["error"]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize(
    "options", [{"tabs_only": True}, {"tab": "TAB-1"}, {"tab": "X", "tabs_only": True}]
)
@pytest.mark.asyncio
async def test_layout_rejects_untabbed_only_with_tab_options(
    mock_find: Mock, mcp_server: FastMCP, options: dict[str, Any]
) -> None:
    """Conflicting scopes reach the client as actionable errors, not validation text."""
    mock_find.return_value = _build_dashboard_mock(position_json=_mixed_layout())
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {"request": {"identifier": 1, "untabbed_only": True, **options}},
        )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "invalid_scope"
    assert "untabbed_only cannot be combined" in data["error"]
    assert "Drop tab and tabs_only" in data["error"]
    assert "drop untabbed_only" in data["error"]
    assert "charts" not in data


def _scoped_payload(position_json: str, **options: Any) -> dict[str, Any]:
    from superset.mcp_service.dashboard.schemas import (
        dashboard_layout_serializer,
        DashboardLayout,
        GetDashboardLayoutRequest,
    )
    from superset.mcp_service.dashboard.tool.get_dashboard_layout import (
        _scope_layout,
    )

    layout = _scope_layout(
        dashboard_layout_serializer(_build_dashboard_mock(position_json=position_json)),
        GetDashboardLayoutRequest(identifier=1, **options),
    )
    assert isinstance(layout, DashboardLayout)
    return layout.model_dump(mode="json")


def test_truncated_tab_continuation_reads_only_original_subtree(
    large_tabbed_layout: str,
) -> None:
    """Following a cut tab list must not discover sibling subtrees."""
    from superset.mcp_service.utils.response_size_utils import describe_truncated_lists

    original = _scoped_payload(large_tabbed_layout, tab="TAB-group-0")
    report = describe_truncated_lists(
        "get_dashboard_layout",
        original,
        {**original, "tabs": original["tabs"][:1]},
        {"request": {"identifier": 1, "tab": "TAB-group-0"}},
    )
    arguments = report["tabs"]["continuation"]["arguments"]["request"]
    arguments.pop("identifier")
    continued = _scoped_payload(large_tabbed_layout, **arguments)
    assert continued["scope"]["tab_id"] == "TAB-group-0"
    assert {tab["id"] for tab in continued["tab_tree"]} == {
        tab["id"] for tab in original["tabs"]
    }


@pytest.mark.parametrize(
    "layout_name, options, expected, unexpected",
    [
        (
            "large",
            {},
            [
                "tabs_only=true",
                'tab="<ID or title>"',
                "untabbed_only=true",
                "outside every tab (4 distinct charts)",
            ],
            [],
        ),
        (
            "tabbed",
            {},
            ["tabs_only=true", 'tab="<ID or title>"'],
            ["untabbed_only"],
        ),
        (
            "simple",
            {},
            ["no tabs", "list_charts", "'dashboards'", "value: 1"],
            ["tabs_only=true", "untabbed_only"],
        ),
        (
            "large",
            {"tabs_only": True},
            ["Keep tabs_only=true", '"TAB-group-0"', '"TAB-group-4", ...'],
            ["TAB-leaf"],
        ),
        (
            "large",
            {"tab": "TAB-group-0"},
            ['"TAB-leaf-0"', "nested tab ID", "Add tabs_only=true"],
            ["no nested tabs"],
        ),
        (
            "large",
            {"tab": "TAB-group-0", "tabs_only": True},
            ['"TAB-leaf-0"', "nested tab ID"],
            ["Add tabs_only=true", "no nested tabs"],
        ),
        (
            "large",
            {"tab": "TAB-leaf-0"},
            ["no nested tabs", "tab cannot narrow it", "list_charts"],
            ["Pass a nested tab ID", 'tab="<ID or title>"'],
        ),
        (
            "large",
            {"tab": "Detail 0", "tabs_only": True},
            ["no nested tabs", "cannot be narrowed further by tab"],
            ["Pass a nested tab ID", "Keep tabs_only=true"],
        ),
        (
            "mixed",
            {"untabbed_only": True},
            ["cannot be narrowed further", "list_charts"],
            ["tabs_only=true", "Pass a nested tab ID"],
        ),
    ],
)
def test_layout_oversized_hint_follows_scope(
    large_tabbed_layout: str,
    layout_name: str,
    options: dict[str, Any],
    expected: list[str],
    unexpected: list[str],
) -> None:
    """Each oversized scope suggests only a narrower scope that actually exists."""
    from superset.mcp_service.utils.response_size_utils import (
        format_size_limit_error,
    )

    position_json = {
        "large": large_tabbed_layout,
        "tabbed": _tabbed_layout(),
        "simple": _simple_layout(),
        "mixed": _mixed_layout(),
    }[layout_name]
    message = format_size_limit_error(
        tool_name="get_dashboard_layout",
        params={"request": {"identifier": 1, **options}},
        actual_bytes=200_000,
        max_bytes=100_000,
        response=_scoped_payload(position_json, **options),
    )
    for text in expected:
        assert text in message
    for text in unexpected:
        assert text not in message


@pytest.mark.parametrize(
    "options, expected",
    [
        ({}, ["tabs_only=true", "untabbed_only=true", "outside every tab."]),
        ({"tabs_only": True}, ['pass tab="<top-level tab ID>"']),
        ({"tab": "TAB-1"}, ["If this tab has nested tabs", "list_charts"]),
        ({"untabbed_only": True}, ["cannot be narrowed further"]),
    ],
)
def test_layout_oversized_hint_without_payload(
    options: dict[str, Any], expected: list[str]
) -> None:
    """When the payload is unavailable, the hint relies on the request alone."""
    from superset.mcp_service.utils.response_size_utils import (
        format_size_limit_error,
    )

    message = format_size_limit_error(
        tool_name="get_dashboard_layout",
        params={"request": {"identifier": 1, **options}},
        actual_bytes=200_000,
        max_bytes=100_000,
    )
    for text in expected:
        assert text in message


@pytest.mark.parametrize(
    "layout_name, expected, unexpected",
    [
        ("large", ["tabs_only=true", 'tab="<ID or title>"'], ["no tabs"]),
        ("simple", ["no tabs", "list_charts"], ["tabs_only=true"]),
    ],
)
@pytest.mark.asyncio
async def test_layout_oversized_guard_hint(
    large_tabbed_layout: str,
    layout_name: str,
    expected: list[str],
    unexpected: list[str],
) -> None:
    """The real guard hands the blocked layout to the hint, so it knows the tabs."""
    from unittest.mock import AsyncMock

    from fastmcp.exceptions import ToolError
    from fastmcp.tools import ToolResult
    from mcp.types import TextContent

    from superset.mcp_service.dashboard.schemas import dashboard_layout_serializer
    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware

    position_json = large_tabbed_layout if layout_name == "large" else _simple_layout()
    layout = dashboard_layout_serializer(
        _build_dashboard_mock(position_json=position_json)
    )
    response = ToolResult(
        content=[TextContent(type="text", text=layout.model_dump_json())]
    )
    middleware = ResponseSizeGuardMiddleware(max_bytes=100)
    context = Mock()
    context.message.name = "get_dashboard_layout"
    context.message.arguments = {"request": {"identifier": 1}}
    with (
        patch("superset.mcp_service.middleware.get_user_id", return_value=1),
        patch("superset.mcp_service.middleware.event_logger"),
        pytest.raises(ToolError) as exc_info,
    ):
        await middleware.on_call_tool(context, AsyncMock(return_value=response))
    message = str(exc_info.value)
    assert "Response too large" in message
    for text in expected:
        assert text in message
    for text in unexpected:
        assert text not in message


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_layout_logs_scoped_counts(
    mock_find: Mock, mcp_server: FastMCP, large_tabbed_layout: str
) -> None:
    """The retrieval log reports what was returned, not the unscoped layout."""
    mock_find.return_value = _build_dashboard_mock(position_json=large_tabbed_layout)
    messages: list[str] = []

    async def log_handler(message: Any) -> None:
        data = message.data
        messages.append(data.get("msg", "") if isinstance(data, dict) else str(data))

    async with Client(mcp_server, log_handler=log_handler) as client:
        await client.call_tool(
            "get_dashboard_layout",
            {"request": {"identifier": 1, "tab": "TAB-leaf-0"}},
        )
    retrieved = [m for m in messages if "Dashboard layout retrieved" in m]
    assert len(retrieved) == 1
    assert "tab_count=1," in retrieved[0]
    assert "chart_count=4," in retrieved[0]
    assert "'tab_id': 'TAB-leaf-0'" in retrieved[0]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize("tabs_only", [False, True])
@pytest.mark.asyncio
async def test_layout_empty_tab(
    mock_find: Mock, mcp_server: FastMCP, tabs_only: bool
) -> None:
    """A valid empty tab remains discoverable and can be selected."""
    position = json.loads(_tabbed_layout())
    position["TAB-1"]["children"] = []
    mock_find.return_value = _build_dashboard_mock(position_json=json.dumps(position))
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {"request": {"identifier": 1, "tab": "TAB-1", "tabs_only": tabs_only}},
        )
    data = json.loads(result.content[0].text)
    assert data["charts"] == []
    if tabs_only:
        assert len(data["tab_tree"]) == 1
        assert data["tab_tree"][0]["chart_count"] == 0
    else:
        assert len(data["tabs"]) == 1
        assert data["tabs"][0]["chart_ids"] == []


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_layout_failure_hides_exception_text(
    mock_find: Mock, mcp_server: FastMCP
) -> None:
    """Exception text goes to the server log, not to the response or ctx."""
    leak_marker = "password=hunter2 host=db.internal"
    mock_find.side_effect = RuntimeError(leak_marker)
    notifications: list[str] = []

    async def log_handler(message: Any) -> None:
        notifications.append(str(getattr(message, "data", message)))

    async with Client(mcp_server, log_handler=log_handler) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1}}
        )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "InternalError"
    assert data["error"].startswith("Failed to get dashboard layout: ")
    assert leak_marker not in result.content[0].text
    assert not any(leak_marker in text for text in notifications)
    assert any("Failed to get dashboard layout" in text for text in notifications)


@pytest.mark.parametrize("guest", [False, True])
@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_dashboard_layout_superset_error_reaches_signed_in_users_only(
    mock_find: Mock, mcp_server: FastMCP, guest: bool
) -> None:
    """A Superset exception's message reaches signed-in users, not guests."""
    from superset.commands.exceptions import CommandException
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    leak_marker = "password=hunter2 host=db.internal"
    mock_find.side_effect = CommandException(leak_marker)
    notifications: list[str] = []

    async def log_handler(message: object) -> None:
        notifications.append(str(getattr(message, "data", message)))

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=guest,
    ):
        async with Client(mcp_server, log_handler=log_handler) as client:
            result = await client.call_tool(
                "get_dashboard_layout", {"request": {"identifier": 1}}
            )
    data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["error_type"] == "InternalError"
    reported = [data["error"]] + [
        text for text in notifications if "Failed to get dashboard layout" in text
    ]
    assert len(reported) > 1
    if guest:
        expected = f"Failed to get dashboard layout: {GENERIC_ERROR_MESSAGE}"
        assert all(expected in text for text in reported)
        assert leak_marker not in result.content[0].text
        assert not any(leak_marker in text for text in notifications)
    else:
        expected = f"Failed to get dashboard layout: {leak_marker}"
        assert all(expected in text for text in reported)


def _nested_named_layout() -> str:
    """Two top-level tabs; the second holds nested tabs with stored URL names."""
    position = json.loads(_tabbed_layout())
    position["TAB-2"]["meta"] = {
        "text": "Régions & Markets",
        "urlName": "regions",
        "previousUrlNames": ["markets"],
    }
    position["TAB-2"]["children"] = ["TABS-2"]
    position["TABS-2"] = {"type": "TABS", "children": ["TAB-3", "TAB-4"]}
    position["TAB-3"] = {
        "type": "TAB",
        "meta": {"text": "EMEA", "previousUrlNames": ["europe"]},
        "children": ["ROW-2"],
    }
    position["TAB-4"] = {"type": "TAB", "meta": {"text": "Overview"}, "children": []}
    return json.dumps(position)


@patch(
    "superset.mcp_service.dashboard.schemas.get_superset_base_url",
    return_value=BASE_URL,
)
@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize("tabs_only", [False, True])
@pytest.mark.asyncio
async def test_layout_tabs_carry_readable_url_names_and_links(
    mock_find: Mock, mock_base_url: Mock, mcp_server: FastMCP, tabs_only: bool
) -> None:
    """Tabs give the active_tabs path and a link; the compact tree the path."""
    mock_find.return_value = _build_dashboard_mock(
        position_json=_nested_named_layout(), url="/superset/dashboard/sales/"
    )
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {"request": {"identifier": 1, "tabs_only": tabs_only}},
        )
    data = json.loads(result.content[0].text)
    tabs = data["tab_tree"] if tabs_only else data["tabs"]
    links = {tab["id"]: (tab["url_name"], tab.get("url")) for tab in tabs}
    expected: dict[str, tuple[str, str | None]] = {
        "TAB-1": ("overview", f"{DASHBOARD_URL}?active_tabs=overview"),
        "TAB-2": ("regions", f"{DASHBOARD_URL}?active_tabs=regions"),
        "TAB-3": ("regions/emea", f"{DASHBOARD_URL}?active_tabs=regions/emea"),
        # Same title as TAB-1, but in another enclosing tab: no suffix needed.
        "TAB-4": (
            "regions/overview",
            f"{DASHBOARD_URL}?active_tabs=regions/overview",
        ),
    }
    if tabs_only:
        expected = {tab_id: (path, None) for tab_id, (path, _) in expected.items()}
        assert all("url" not in tab for tab in tabs)
    assert links == expected


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize(
    "tab, tab_id",
    [
        ("TAB-3", "TAB-3"),
        ("regions/emea", "TAB-3"),
        ("markets/europe", "TAB-3"),
        ("regions", "TAB-2"),
        ("regions/overview", "TAB-4"),
        ("Regions/EMEA", "TAB-3"),
        ("REGIONS", "TAB-2"),
        ("Markets/Europe", "TAB-3"),
        ("overview", "TAB-1"),
        ("EMEA", "TAB-3"),
        ("Régions & Markets", "TAB-2"),
    ],
)
@pytest.mark.asyncio
async def test_layout_tab_selector_accepts_url_name_paths(
    mock_find: Mock, mcp_server: FastMCP, tab: str, tab_id: str
) -> None:
    """IDs, current or previous URL name paths, and exact titles select a tab."""
    mock_find.return_value = _build_dashboard_mock(position_json=_nested_named_layout())
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tab": tab}}
        )
    data = json.loads(result.content[0].text)
    assert data["scope"]["tab_id"] == tab_id
    assert data["tabs"][0]["id"] == tab_id


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize(
    "tab, error_type",
    [
        ("emea", "tab_not_found"),  # nested URL names need their enclosing path
        ("regions/missing", "tab_not_found"),
        ("Overview", "ambiguous_tab"),
    ],
)
@pytest.mark.asyncio
async def test_layout_tab_selector_url_name_errors(
    mock_find: Mock, mcp_server: FastMCP, tab: str, error_type: str
) -> None:
    """A partial path never falls back to its prefix; duplicate titles stay
    ambiguous even when one of them also reads as a URL name."""
    mock_find.return_value = _build_dashboard_mock(position_json=_nested_named_layout())
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tab": tab}}
        )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == error_type
    assert "tabs_only" in data["error"]


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@patch("superset.mcp_service.dashboard.permalink.get_dashboard_permalink")
@pytest.mark.asyncio
async def test_layout_permalink_keeps_url_name_selector(
    mock_permalink: Mock, mock_find: Mock, mcp_server: FastMCP
) -> None:
    """Applying permalink state keeps the layout able to resolve URL names."""
    mock_permalink.return_value = (
        "shared-key",
        {"dashboardId": "42", "state": {"activeTabs": ["TAB-1"]}},
    )
    mock_find.return_value = _build_dashboard_mock(
        dashboard_id=42, position_json=_nested_named_layout()
    )
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout",
            {"request": {"permalink_key": "shared-key", "tab": "markets/europe"}},
        )
    data = json.loads(result.content[0].text)
    assert data["is_permalink_state"] is True
    assert data["scope"]["tab_id"] == "TAB-3"


@patch("superset.daos.dashboard.DashboardDAO.find_by_id")
@pytest.mark.parametrize("selector", ["sales", "Sales"])
@pytest.mark.asyncio
async def test_layout_title_and_other_tabs_url_name_are_ambiguous(
    mock_find: Mock, mcp_server: FastMCP, selector: str
) -> None:
    """A renamed tab's URL name must not shadow another tab's exact title."""
    position = json.loads(_nested_named_layout())
    position["TAB-1"]["meta"].update(text="revenue", urlName="sales")
    position["TAB-2"]["meta"].update(text=selector, urlName="sales-2")
    mock_find.return_value = _build_dashboard_mock(position_json=json.dumps(position))
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_dashboard_layout", {"request": {"identifier": 1, "tab": selector}}
        )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ambiguous_tab"
    assert "Multiple tabs match this selector" in data["error"]
    assert "tabs_only" in data["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("chart_count,markdown_count", [(20, 20), (200, 0)])
@pytest.mark.parametrize("include_components", [False, True])
async def test_layout_component_discovery_size_guard(
    mcp_server: FastMCP, chart_count: int, markdown_count: int, include_components: bool
) -> None:
    """Default and opt-in discovery retain every move ID within the byte budget."""
    from superset.mcp_service.constants import DEFAULT_MAX_RESPONSE_BYTES
    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware
    from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

    position: dict[str, Any] = json.loads(_simple_layout())
    position["GRID_ID"]["children"] = []
    del position["ROW-1"], position["CHART-a"]
    for index in range(chart_count + markdown_count):
        row_id = f"ROW-{index}"
        component_id = f"CHART-{index}" if index < chart_count else f"MARKDOWN-{index}"
        position["GRID_ID"]["children"].append(row_id)
        position[row_id] = {"type": "ROW", "children": [component_id]}
        meta: dict[str, Any] = (
            {"chartId": index, "width": 4, "height": 50}
            if index < chart_count
            else {"code": "x" * 2500, "width": 12, "height": 50}
        )
        position[component_id] = {
            "type": "CHART" if index < chart_count else "MARKDOWN",
            "children": [],
            "meta": meta,
        }
    dashboard = _build_dashboard_mock(position_json=json.dumps(position))
    # This is the payload master returned: chart positions, without components.
    legacy = _scoped_payload(dashboard.position_json)
    legacy.pop("components")
    assert get_response_size_bytes(legacy) < DEFAULT_MAX_RESPONSE_BYTES

    guarded = FastMCP("layout-size-regression")
    guarded.mount(mcp_server)
    guarded.add_middleware(ResponseSizeGuardMiddleware())
    with patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    ):
        async with Client(guarded) as client:
            result = await client.call_tool(
                "get_dashboard_layout",
                {
                    "request": {
                        "identifier": 1,
                        "include_components": include_components,
                    }
                },
            )
    data = json.loads(result.content[0].text)
    assert len(data["charts"]) == chart_count
    assert [chart["component_id"] for chart in data["charts"]] == [
        f"CHART-{index}" for index in range(chart_count)
    ]
    if include_components:
        assert [component["id"] for component in data["components"]] == [
            f"CHART-{index}" if index < chart_count else f"MARKDOWN-{index}"
            for index in range(min(chart_count + markdown_count, 100))
        ]
        assert data["components_total"] == chart_count + markdown_count
        for component in data["components"][chart_count:]:
            assert component["text"] == "x" * 200
            assert component["text_truncated"] is True
    else:
        assert data["components"] == []
    assert get_response_size_bytes(data) < DEFAULT_MAX_RESPONSE_BYTES


@pytest.mark.asyncio
async def test_layout_named_chart_component_pages_size_guard(
    mcp_server: FastMCP,
) -> None:
    """Named charts fit the real guard and every placement is discoverable."""
    from fastmcp.tools import ToolResult

    from superset.mcp_service.constants import DEFAULT_MAX_RESPONSE_BYTES
    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware
    from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

    position = json.loads(_simple_layout())
    position["GRID_ID"]["children"] = []
    del position["ROW-1"], position["CHART-a"]
    for index in range(200):
        row_id = f"ROW-{index}"
        chart_id = f"CHART-{index}"
        position["GRID_ID"]["children"].append(row_id)
        position[row_id] = {"type": "ROW", "children": [chart_id]}
        position[chart_id] = {
            "type": "CHART",
            "children": [],
            "meta": {
                "chartId": index,
                "sliceName": f"Revenue Chart {index}",
                "width": 4,
                "height": 50,
            },
        }
    dashboard = _build_dashboard_mock(position_json=json.dumps(position))
    guarded = FastMCP("named-layout-size-regression")
    guarded.mount(mcp_server)
    guarded.add_middleware(ResponseSizeGuardMiddleware())
    discovered: list[str] = []
    with patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    ):
        async with Client(guarded) as client:
            for offset in (0, 100):
                result = await client.call_tool(
                    "get_dashboard_layout",
                    {
                        "request": {
                            "identifier": 1,
                            "include_components": True,
                            "components_offset": offset,
                        }
                    },
                )
                data = json.loads(result.content[0].text)
                assert len(data["charts"]) == 200
                assert data["charts"][199]["slice_name"] == "Revenue Chart 199"
                assert len(data["components"]) == 100
                assert data["components_total"] == 200
                assert data["components_next_offset"] == (100 if offset == 0 else None)
                discovered.extend(component["id"] for component in data["components"])
                assert get_response_size_bytes(data) < DEFAULT_MAX_RESPONSE_BYTES
                assert (
                    get_response_size_bytes(ToolResult(content=result.content))
                    < DEFAULT_MAX_RESPONSE_BYTES
                )
    assert discovered == [f"CHART-{index}" for index in range(200)]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [{}, {"untabbed_only": True}])
async def test_layout_component_overflow_names_include_components(
    mcp_server: FastMCP, scope: dict[str, bool]
) -> None:
    """An overflowing page is truncated and names how to read the cut lists.

    The ``_truncated_lists`` report is added after the cut, so the test also
    checks the reported page, metadata included, still fits the limit.
    """
    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware

    max_bytes = 1500
    position = json.loads(_simple_layout())
    for index in range(20):
        position["ROW-1"]["children"].append(f"MARKDOWN-{index}")
        position[f"MARKDOWN-{index}"] = {
            "type": "MARKDOWN",
            "children": [],
            "meta": {"code": "x" * 60},
        }
    dashboard = _build_dashboard_mock(position_json=json.dumps(position))
    guarded = FastMCP("component-overflow-regression")
    guarded.mount(mcp_server)
    guarded.add_middleware(ResponseSizeGuardMiddleware(max_bytes=max_bytes))
    with patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    ):
        async with Client(guarded) as client:
            baseline = await client.call_tool(
                "get_dashboard_layout", {"request": {"identifier": 1, **scope}}
            )
            assert len(json.loads(baseline.content[0].text)["charts"]) == 1
            result = await client.call_tool(
                "get_dashboard_layout",
                {"request": {"identifier": 1, "include_components": True, **scope}},
            )
    data = json.loads(result.content[0].text)
    assert len(result.content[0].text.encode("utf-8")) <= max_bytes
    assert result.structured_content == data
    assert data["_response_truncated"] is True
    assert data["components_total"] == 21
    components = data["_truncated_lists"]["components"]
    assert components["total"] == 21
    assert components["returned"] == len(data["components"])
    assert components["continuation"] == {
        "tool": "get_dashboard_layout",
        "arguments": {
            "request": {
                "identifier": 1,
                "include_components": True,
                **scope,
                "components_offset": len(data["components"]),
                "components_limit": len(data["components"]) or 10,
            }
        },
    }
    charts = data["_truncated_lists"]["charts"]
    assert charts["total"] == 1
    if scope.get("untabbed_only"):
        assert charts["continuation"] is None
    else:
        assert charts["continuation"]["tool"] == "list_charts"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope,expected_ids",
    [
        ({"tab": "TAB-1"}, ["CHART-a", "CHART-extra"]),
        ({"untabbed_only": True}, ["CHART-c"]),
        ({"tabs_only": True}, []),
    ],
)
async def test_layout_component_pagination_applies_after_scope(
    mcp_server: FastMCP, scope: dict[str, object], expected_ids: list[str]
) -> None:
    """Offsets and counts refer to the selected subtree, not the full layout."""
    position = json.loads(_tabbed_layout())
    position["ROW-1"]["children"].append("CHART-extra")
    position["CHART-extra"] = {"type": "CHART", "children": [], "meta": {"chartId": 30}}
    position["ROOT_ID"]["children"].append("CHART-c")
    position["CHART-c"] = {"type": "CHART", "children": [], "meta": {"chartId": 40}}
    dashboard = _build_dashboard_mock(position_json=json.dumps(position))
    with patch(
        "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
    ):
        async with Client(mcp_server) as client:
            for offset in range(len(expected_ids) + 1):
                result = await client.call_tool(
                    "get_dashboard_layout",
                    {
                        "request": {
                            "identifier": 1,
                            "include_components": True,
                            "components_limit": 1,
                            "components_offset": offset,
                            **scope,
                        }
                    },
                )
                data = json.loads(result.content[0].text)
                assert [item["id"] for item in data["components"]] == expected_ids[
                    offset : offset + 1
                ]
                assert data["components_total"] == len(expected_ids)
                assert data["components_next_offset"] == (
                    offset + 1 if offset + 1 < len(expected_ids) else None
                )


@pytest.mark.parametrize(
    "options",
    [
        {"components_limit": 0},
        {"components_limit": 101},
        {"components_offset": -1},
    ],
)
def test_layout_component_pagination_bounds(options: dict[str, int]) -> None:
    """Invalid page bounds cannot silently drop placements or bypass the cap."""
    from pydantic import ValidationError

    from superset.mcp_service.dashboard.schemas import GetDashboardLayoutRequest

    with pytest.raises(ValidationError):
        GetDashboardLayoutRequest.model_validate({"identifier": 1, **options})
