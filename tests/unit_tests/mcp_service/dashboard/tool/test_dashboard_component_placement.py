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

"""MCP boundary tests for shared chart/text discovery and placement."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock, patch

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from sqlalchemy.exc import SQLAlchemyError

from superset.exceptions import SupersetSecurityException
from superset.mcp_service.dashboard.layout_validation import validate_dashboard_layout
from superset.utils import json
from tests.unit_tests.mcp_service.dashboard.tool.test_manage_dashboard_markdown import (
    _grid_layout_with_existing_components,
    _mock_dashboard,
    _tabbed_layout,
)

DAO_GET = "superset.daos.dashboard.DashboardDAO.get_by_id_or_slug"
DAO_READ = "superset.daos.dashboard.DashboardDAO.find_by_id"


@pytest.fixture(autouse=True)
def mock_event_logging() -> Iterator[None]:
    """Keep the logger's audit transaction out of write assertions."""
    with patch("superset.extensions.event_logger.log_context"):
        yield


def _layout(*, tabs: bool = False) -> dict[str, Any]:
    """Build all four component types with deliberately stale parent chains."""
    layout = _grid_layout_with_existing_components()
    layout["ROW-chart"] = {
        "id": "ROW-chart",
        "type": "ROW",
        "children": ["CHART-1"],
        "meta": {},
    }
    layout["CHART-1"] = {
        "id": "CHART-1",
        "type": "CHART",
        "children": [],
        "meta": {"chartId": 10, "width": 4, "height": 50},
        "parents": ["stale"],
    }
    layout["GRID_ID"]["children"].append("ROW-chart")
    if tabs:
        tabbed = _tabbed_layout()
        tabbed["TAB-a"]["children"] = layout.pop("GRID_ID")["children"]
        layout.update(tabbed)
    return layout


async def _call(server: FastMCP, tool: str, request: dict[str, Any]) -> dict[str, Any]:
    """Exercise request validation, registration and serialization via MCP."""
    async with Client(server) as client:
        result = await client.call_tool(tool, {"request": request})
        return json.loads(result.content[0].text)


@pytest.mark.asyncio
@pytest.mark.parametrize("tabs", [False, True])
async def test_read_all_components(mcp_server: FastMCP, tabs: bool) -> None:
    """Discovery lists text, sizes and actual edge-derived coordinates."""
    dashboard = _mock_dashboard(layout=_layout(tabs=tabs))
    dashboard.uuid = None
    with patch(DAO_READ, return_value=dashboard):
        data = await _call(mcp_server, "get_dashboard_layout", {"identifier": 1})
    components = {component["type"]: component for component in data["components"]}
    assert set(components) == {"CHART", "MARKDOWN", "HEADER", "DIVIDER"}
    assert components["MARKDOWN"]["text"] == "Hello"
    assert components["HEADER"]["text"] == "Old header"
    assert components["DIVIDER"]["width"] is None
    assert components["CHART"] == {
        "id": "CHART-1",
        "type": "CHART",
        "tab_id": "TAB-a" if tabs else None,
        "tab_name": "Overview" if tabs else None,
        "row_id": "ROW-chart",
        "row_index": 3,
        "parent_id": "ROW-chart",
        "column_id": None,
        "column_index": 0,
        "width": 4,
        "height": 50,
        "text": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope,expected",
    [
        ({"tabs_only": True}, []),
        ({"tab": "Details"}, []),
        ({"untabbed_only": True}, []),
        ({"tab": "Overview"}, ["MARKDOWN", "HEADER", "DIVIDER", "CHART"]),
    ],
)
async def test_read_component_scope(
    mcp_server: FastMCP, scope: dict[str, Any], expected: list[str]
) -> None:
    """Tile discovery honors the same scopes as chart discovery."""
    dashboard = _mock_dashboard(layout=_layout(tabs=True))
    dashboard.uuid = None
    with patch(DAO_READ, return_value=dashboard):
        data = await _call(
            mcp_server, "get_dashboard_layout", {"identifier": 1, **scope}
        )
    assert [component["type"] for component in data["components"]] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "component_id",
    ["CHART-1", "MARKDOWN-existing1", "HEADER-existing1", "DIVIDER-existing1"],
)
@pytest.mark.parametrize("tab_move", [False, True])
async def test_move_components(
    mcp_server: FastMCP, component_id: str, tab_move: bool
) -> None:
    """Move every component kind to a new row/band, including across tabs."""
    original = _layout(tabs=tab_move)
    dashboard = _mock_dashboard(layout=original, chart_ids=[10, 99])
    charts = dashboard.slices
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": component_id,
                "placement": {"target_tab": "Details"} if tab_move else {},
            },
        )
    assert data["error"] is None
    assert data["component"]["tab_id"] == ("TAB-b" if tab_move else None)
    saved = json.loads(dashboard.position_json)
    assert validate_dashboard_layout(saved, {10}) is None
    assert saved[component_id]["meta"] == original[component_id]["meta"]
    assert dashboard.slices is charts  # Includes associated charts not yet laid out.
    assert saved[component_id]["parents"][-1] == data["component"]["parent_id"]
    session.commit.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "component_id", ["MARKDOWN-existing1", "HEADER-existing1", "DIVIDER-existing1"]
)
async def test_move_beside_chart(mcp_server: FastMCP, component_id: str) -> None:
    """Markdown shares the chart row; bands sit beside its containing row."""
    dashboard = _mock_dashboard(layout=_layout(tabs=True))
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session"),
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": component_id,
                "placement": {"beside": "CHART-1", "before": True},
            },
        )
    assert data["error"] is None
    saved = json.loads(dashboard.position_json)
    if component_id.startswith("MARKDOWN"):
        assert saved["ROW-chart"]["children"] == [component_id, "CHART-1"]
        assert "ROW-existing1" not in saved
    else:
        children = saved["TAB-a"]["children"]
        assert children.index(component_id) + 1 == children.index("ROW-chart")
    assert validate_dashboard_layout(saved, {10}) is None


@pytest.mark.asyncio
async def test_move_chart_beside_tile_and_resize(mcp_server: FastMCP) -> None:
    """Charts and tiles use the same placement path, preserving chart identity."""
    dashboard = _mock_dashboard(layout=_layout())
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session"),
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "CHART-1",
                "placement": {"beside": "MARKDOWN-existing1"},
                "width": 8,
                "height": 60,
            },
        )
    assert data["error"] is None
    saved = json.loads(dashboard.position_json)
    assert saved["ROW-existing1"]["children"] == ["MARKDOWN-existing1", "CHART-1"]
    assert saved["CHART-1"]["meta"] == {"chartId": 10, "width": 8, "height": 60}
    assert "ROW-chart" not in saved


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "placement", [{"row": "ROW-chart", "column": 0}, {"row": 3, "column": 0}]
)
async def test_move_row_index(mcp_server: FastMCP, placement: dict[str, Any]) -> None:
    """Preserve sole-child row IDs and interpret indices after detachment."""
    dashboard = _mock_dashboard(layout=_layout())
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session"),
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "CHART-1",
                "placement": placement,
            },
        )
    assert data["error"] is None
    assert data["component"]["column_index"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "component_id,placement,resize",
    [
        ("unknown", {}, {}),
        ("ROW-chart", {}, {}),
        ("CHART-1", {"beside": "unknown"}, {}),
        ("CHART-1", {"beside": "CHART-1"}, {}),
        ("CHART-1", {"row": "unknown"}, {}),
        ("CHART-1", {"row": 100}, {}),
        ("CHART-1", {"row": "ROW-chart", "column": 100}, {}),
        ("CHART-1", {"target_tab": "unknown"}, {}),
        ("CHART-1", {"target_tab": "Details", "beside": "MARKDOWN-existing1"}, {}),
        ("CHART-1", {"beside": "MARKDOWN-existing1"}, {"width": 12}),
        ("HEADER-existing1", {"row": "ROW-chart"}, {}),
        ("HEADER-existing1", {}, {"width": 4}),
    ],
)
async def test_invalid_move_does_not_write(
    mcp_server: FastMCP,
    component_id: str,
    placement: dict[str, Any],
    resize: dict[str, int],
) -> None:
    """Invalid IDs, destinations and sizes leave the persisted layout untouched."""
    dashboard = _mock_dashboard(layout=_layout(tabs=True))
    original = dashboard.position_json
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": component_id,
                "placement": placement,
                **resize,
            },
        )
    assert data["error"]
    assert dashboard.position_json == original
    session.commit.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "position",
    ["{", "[]", '{"ROOT_ID":{"id":"ROOT_ID","type":"ROOT","children":["missing"]}}'],
)
async def test_move_invalid_layout(mcp_server: FastMCP, position: str) -> None:
    """Malformed JSON and corrupt trees are refused without attempted repair."""
    dashboard = _mock_dashboard()
    dashboard.position_json = position
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "CHART-1",
                "placement": {},
            },
        )
    assert data["error"]
    assert dashboard.position_json == position
    session.commit.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [False, True])
async def test_move_governance(mcp_server: FastMCP, managed: bool) -> None:
    """Editorship and external-management refusals match other dashboard mutations."""
    dashboard = _mock_dashboard(layout=_layout())
    dashboard.is_managed_externally = managed
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
        patch(
            "superset.security_manager.raise_for_editorship",
            side_effect=None if managed else SupersetSecurityException(Mock()),
        ),
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "CHART-1",
                "placement": {},
            },
        )
    assert data["error"]
    assert data["managed_externally" if managed else "permission_denied"] is True
    session.commit.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "component_type,content",
    [("markdown", {"code": "Note"}), ("header", {"text": "Section"}), ("divider", {})],
)
@pytest.mark.parametrize(
    "placement", [{"beside": "CHART-1"}, {"target_tab": "Details", "row": 0}]
)
async def test_add_placement(
    mcp_server: FastMCP,
    component_type: str,
    content: dict[str, str],
    placement: dict[str, Any],
) -> None:
    """Tile additions use the shared placement mechanism, including beside charts."""
    dashboard = _mock_dashboard(layout=_layout(tabs=True))
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session"),
    ):
        data = await _call(
            mcp_server,
            "manage_dashboard_markdown",
            {
                "dashboard_id": 1,
                "add": [
                    {
                        "component_type": component_type,
                        **content,
                        "placement": placement,
                    }
                ],
            },
        )
    assert data["error"] is None
    saved = json.loads(dashboard.position_json)
    assert validate_dashboard_layout(saved, {10}) is None
    component_id = data["added_component_ids"][0]
    if "target_tab" in placement:
        assert "TAB-b" in saved[component_id]["parents"]
    elif component_type == "markdown":
        assert saved["ROW-chart"]["children"] == ["CHART-1", component_id]
    else:
        assert saved["TAB-a"]["children"][-1] == component_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "placement",
    [
        {"beside": "unknown"},
        {"row": "unknown"},
        {"row": 100},
        {"target_tab": "unknown"},
    ],
)
async def test_add_invalid_placement(
    mcp_server: FastMCP, placement: dict[str, Any]
) -> None:
    """Invalid additions return an error and do not partially save a tile."""
    dashboard = _mock_dashboard(layout=_layout())
    original = dashboard.position_json
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(
            mcp_server,
            "manage_dashboard_markdown",
            {
                "dashboard_id": 1,
                "add": [
                    {
                        "component_type": "markdown",
                        "code": "Note",
                        "placement": placement,
                    }
                ],
            },
        )
    assert data["error"]
    assert dashboard.position_json == original
    session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_move_database_failure(mcp_server: FastMCP) -> None:
    """Commit errors roll back and return the shared database-error contract."""
    dashboard = _mock_dashboard(layout=_layout())
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        session.commit.side_effect = SQLAlchemyError("write failed")
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "CHART-1",
                "placement": {},
            },
        )
    assert "database error" in data["error"]
    session.rollback.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "placement",
    [{"beside": "CHART-1", "row": 0}, {"before": True}, {"column": -1}, {"row": True}],
)
async def test_placement_schema_validation(
    mcp_server: FastMCP, placement: dict[str, Any]
) -> None:
    """Contradictory selectors and invalid indices fail at the tool boundary."""
    with pytest.raises(ToolError):
        await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "CHART-1",
                "placement": placement,
            },
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("position", ["{", "[]", "null"])
async def test_read_invalid_layout(mcp_server: FastMCP, position: str) -> None:
    """Legacy discovery remains tolerant of unparseable layout JSON."""
    dashboard = _mock_dashboard()
    dashboard.position_json = position
    dashboard.uuid = None
    with patch(DAO_READ, return_value=dashboard):
        data = await _call(mcp_server, "get_dashboard_layout", {"identifier": 1})
    assert data["components"] == []


@pytest.mark.asyncio
async def test_read_unauthorized_does_not_disclose_tiles(mcp_server: FastMCP) -> None:
    """An access-filtered DAO lookup cannot disclose component text or IDs."""
    with patch(DAO_READ, return_value=None):
        data = await _call(mcp_server, "get_dashboard_layout", {"identifier": 1})
    assert data["error"]
    assert not data.get("components")


@pytest.mark.asyncio
async def test_move_unknown_dashboard(mcp_server: FastMCP) -> None:
    """An unknown or access-filtered dashboard fails before reading its layout."""
    with (
        patch(DAO_GET, return_value=None),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "CHART-1",
                "placement": {},
            },
        )
    assert "not found" in data["error"]
    session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_add_legacy_tab_with_placement(mcp_server: FastMCP) -> None:
    """The legacy target_tab selector also applies to the new placement option."""
    dashboard = _mock_dashboard(layout=_layout(tabs=True))
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session"),
    ):
        data = await _call(
            mcp_server,
            "manage_dashboard_markdown",
            {
                "dashboard_id": 1,
                "add": [
                    {
                        "component_type": "markdown",
                        "code": "Note",
                        "target_tab": "Details",
                        "placement": {"row": 0, "column": 0},
                    }
                ],
            },
        )
    assert data["error"] is None
    saved = json.loads(dashboard.position_json)
    assert "TAB-b" in saved[data["added_component_ids"][0]]["parents"]


@pytest.mark.asyncio
async def test_move_nested_column(mcp_server: FastMCP) -> None:
    """Moving into columns preserves wrapper IDs and enforces column capacity."""
    layout = _layout()
    layout["ROW-chart"]["children"] = ["COLUMN-1"]
    layout["COLUMN-1"] = {
        "id": "COLUMN-1",
        "type": "COLUMN",
        "children": ["CHART-1"],
        "meta": {"width": 6},
    }
    dashboard = _mock_dashboard(layout=layout)
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "MARKDOWN-existing1",
                "placement": {"row": "COLUMN-1", "column": 0},
                "width": 6,
            },
        )
        assert data["error"] is None
        assert data["component"]["column_id"] == "COLUMN-1"
        saved = dashboard.position_json
        session.commit.reset_mock()
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "MARKDOWN-existing1",
                "placement": {"row": "COLUMN-1", "column": 1},
                "width": 7,
            },
        )
        assert "width" in data["error"]
        assert dashboard.position_json == saved
        session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_move_chart_to_untabbed_grid(mcp_server: FastMCP) -> None:
    """GRID_ID explicitly targets untabbed content on mixed grid/tab layouts."""
    layout = _layout()
    layout["GRID_ID"]["children"].append("TABS-1")
    tabbed = _tabbed_layout()
    layout.update(
        {
            key: value
            for key, value in tabbed.items()
            if key.startswith(("TAB-", "TABS-"))
        }
    )
    layout["TAB-a"]["children"] = ["ROW-chart"]
    layout["GRID_ID"]["children"].remove("ROW-chart")
    dashboard = _mock_dashboard(layout=layout)
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session"),
    ):
        data = await _call(
            mcp_server,
            "move_dashboard_component",
            {
                "dashboard_id": 1,
                "component_id": "CHART-1",
                "placement": {"target_tab": "GRID_ID"},
            },
        )
    assert data["error"] is None
    assert data["component"]["tab_id"] is None
    assert json.loads(dashboard.position_json)["TAB-a"]["children"] == []


@pytest.mark.asyncio
async def test_read_malformed_component_metadata(mcp_server: FastMCP) -> None:
    """Component discovery retains the read tool's tolerant legacy parsing."""
    layout = _layout(tabs=True)
    layout["ROOT_ID"]["type"] = []
    layout["TAB-a"]["meta"] = []
    layout["MARKDOWN-existing1"]["meta"] = {"code": [], "width": [], "height": {}}
    layout["TAB-a"]["children"].append("TAB-a")
    dashboard = _mock_dashboard(layout=layout)
    dashboard.uuid = None
    with patch(DAO_READ, return_value=dashboard):
        data = await _call(mcp_server, "get_dashboard_layout", {"identifier": 1})
    assert len(data["components"]) == 4
    component = next(item for item in data["components"] if item["type"] == "MARKDOWN")
    assert component["text"] is None
    assert component["width"] is None
    assert component["height"] is None
    assert component["tab_name"] is None
