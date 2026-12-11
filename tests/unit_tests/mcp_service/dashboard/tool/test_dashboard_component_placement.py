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
        data = await _call(
            mcp_server,
            "get_dashboard_layout",
            {"identifier": 1, "include_components": True},
        )
    components = {component["type"]: component for component in data["components"]}
    assert set(components) == {"CHART", "MARKDOWN", "HEADER", "DIVIDER"}
    assert components["MARKDOWN"]["text"] == "Hello"
    assert components["HEADER"]["text"] == "Old header"
    assert components["DIVIDER"].get("width") is None
    assert components["CHART"] == {
        "id": "CHART-1",
        "type": "CHART",
        **({"tab_id": "TAB-a", "tab_name": "Overview"} if tabs else {}),
        "row_id": "ROW-chart",
        "row_index": 3,
        "parent_id": "ROW-chart",
        "column_index": 0,
        "width": 4,
        "height": 50,
    }


@pytest.mark.asyncio
async def test_read_integral_float_sizes(mcp_server: FastMCP) -> None:
    """Integral float and integer-string sizes are reported as whole units."""
    layout = _layout()
    layout["CHART-1"]["meta"].update(width=4.0, height="50")
    dashboard = _mock_dashboard(layout=layout)
    dashboard.uuid = None
    with patch(DAO_READ, return_value=dashboard):
        data = await _call(
            mcp_server,
            "get_dashboard_layout",
            {"identifier": 1, "include_components": True},
        )
    chart = next(c for c in data["components"] if c["id"] == "CHART-1")
    assert (chart["width"], chart["height"]) == (4, 50)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "width,height,expected",
    [
        (4.0, 50.0, (4, 50)),
        ("4", "50", (4, 50)),
        (8.5, 8.5, (None, None)),
        ("invalid", "invalid", (None, None)),
        (True, False, (None, None)),
    ],
)
async def test_read_chart_and_component_sizes_agree(
    mcp_server: FastMCP,
    width: object,
    height: object,
    expected: tuple[int | None, int | None],
) -> None:
    """Chart and component discovery share integral-size normalization."""
    layout = _layout()
    layout["CHART-1"]["meta"].update(width=width, height=height)
    dashboard = _mock_dashboard(layout=layout)
    dashboard.uuid = None
    with patch(DAO_READ, return_value=dashboard):
        data = await _call(
            mcp_server,
            "get_dashboard_layout",
            {"identifier": 1, "include_components": True},
        )
    component = next(c for c in data["components"] if c["id"] == "CHART-1")
    chart = next(c for c in data["charts"] if c["chart_id"] == 10)
    assert (component.get("width"), component.get("height")) == expected
    assert (chart.get("width"), chart.get("height")) == expected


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
            mcp_server,
            "get_dashboard_layout",
            {"identifier": 1, "include_components": True, **scope},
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
    assert data["component"].get("tab_id") == ("TAB-b" if tab_move else None)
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
        data = await _call(
            mcp_server,
            "get_dashboard_layout",
            {"identifier": 1, "include_components": True},
        )
    assert data["components"] == []


@pytest.mark.asyncio
async def test_read_unauthorized_does_not_disclose_tiles(mcp_server: FastMCP) -> None:
    """An access-filtered DAO lookup cannot disclose component text or IDs."""
    with patch(DAO_READ, return_value=None):
        data = await _call(
            mcp_server,
            "get_dashboard_layout",
            {"identifier": 1, "include_components": True},
        )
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
    assert data["component"].get("tab_id") is None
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
        data = await _call(
            mcp_server,
            "get_dashboard_layout",
            {"identifier": 1, "include_components": True},
        )
    assert len(data["components"]) == 4
    component = next(item for item in data["components"] if item["type"] == "MARKDOWN")
    assert component.get("text") is None
    assert component.get("width") is None
    assert component.get("height") is None
    assert component.get("tab_name") is None


@pytest.mark.parametrize("tabs", [False, True])
@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("anchor", ["HEADER-existing1", "DIVIDER-existing1"])
@pytest.mark.parametrize("component_id", ["CHART-1", "MARKDOWN-existing1"])
def test_tile_beside_band_has_row(
    tabs: bool, before: bool, anchor: str, component_id: str
) -> None:
    """Tiles beside grid/tab bands get their own row at the anchor position."""
    from superset.mcp_service.dashboard.layout_placement import (
        find_parent_key,
        place_layout_component,
    )
    from superset.mcp_service.dashboard.schemas import DashboardComponentPlacement

    layout = _layout(tabs=tabs)
    place_layout_component(
        layout, component_id, DashboardComponentPlacement(beside=anchor, before=before)
    )
    parent = find_parent_key(layout, component_id)
    assert parent is not None
    assert layout[parent]["type"] == "ROW"
    children = layout["TAB-a" if tabs else "GRID_ID"]["children"]
    assert children.index(parent) == children.index(anchor) + (-1 if before else 1)
    assert validate_dashboard_layout(layout, {10}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool", ["move_dashboard_component", "manage_dashboard_markdown"]
)
@pytest.mark.parametrize("tabs", [False, True])
@pytest.mark.parametrize("placement", [{"beside": "HEADER-existing1"}, {"row": 1}])
async def test_tool_inserts_tile_row(
    mcp_server: FastMCP, tool: str, tabs: bool, placement: dict[str, Any]
) -> None:
    """Move and add both wrap tiles and support new rows between existing bands."""
    layout = _layout(tabs=tabs)
    dashboard = _mock_dashboard(layout=layout)
    request: dict[str, Any] = {"dashboard_id": 1}
    if tool == "move_dashboard_component":
        request.update(component_id="CHART-1", placement=placement)
    else:
        request["add"] = [
            {"component_type": "markdown", "code": "Note", "placement": placement}
        ]
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(mcp_server, tool, request)
    assert data["error"] is None
    saved = json.loads(dashboard.position_json)
    component_id = (
        "CHART-1"
        if tool == "move_dashboard_component"
        else data["added_component_ids"][0]
    )
    parent = saved[component_id]["parents"][-1]
    assert saved[parent]["type"] == "ROW"
    assert saved[parent]["children"] == [component_id]
    children = saved["TAB-a" if tabs else "GRID_ID"]["children"]
    index = children.index("HEADER-existing1") + 1 if "beside" in placement else 1
    assert children[index] == parent
    assert validate_dashboard_layout(saved, {10}) is None
    session.commit.assert_called_once()


@pytest.mark.parametrize("component_id", ["CHART-1", "MARKDOWN-existing1"])
def test_integer_row_inserts_new_row(component_id: str) -> None:
    """Integer row inserts instead of joining the existing row at that index."""
    from superset.mcp_service.dashboard.layout_placement import (
        find_parent_key,
        place_layout_component,
    )
    from superset.mcp_service.dashboard.schemas import DashboardComponentPlacement

    layout = _layout(tabs=True)
    place_layout_component(layout, component_id, DashboardComponentPlacement(row=0))
    parent = find_parent_key(layout, component_id)
    assert parent is not None
    assert layout[parent]["children"] == [component_id]
    assert layout["TAB-a"]["children"][0] == parent
    assert parent not in {"ROW-existing1", "ROW-chart"}


@pytest.mark.parametrize("component_id", ["HEADER-existing1", "DIVIDER-existing1"])
def test_band_row_id_rejected_before_detachment(component_id: str) -> None:
    """Band-to-row refusal is actionable and precedes mutation or validation."""
    from copy import deepcopy

    from superset.mcp_service.dashboard.layout_placement import (
        ComponentPlacementError,
        place_layout_component,
    )
    from superset.mcp_service.dashboard.schemas import DashboardComponentPlacement

    layout = _layout()
    original = deepcopy(layout)
    with pytest.raises(
        ComponentPlacementError, match="Headers/dividers cannot be placed in a ROW"
    ):
        place_layout_component(
            layout, component_id, DashboardComponentPlacement(row="ROW-chart")
        )
    assert layout == original


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool", ["move_dashboard_component", "manage_dashboard_markdown"]
)
@pytest.mark.parametrize("component_type", ["header", "divider"])
async def test_tool_band_row_error(
    mcp_server: FastMCP, tool: str, component_type: str
) -> None:
    """Both placement tools expose the early band refusal without a write."""
    dashboard = _mock_dashboard(layout=_layout())
    original = dashboard.position_json
    request: dict[str, Any] = {"dashboard_id": 1}
    if tool == "move_dashboard_component":
        request.update(
            component_id=f"{component_type.upper()}-existing1",
            placement={"row": "ROW-chart"},
        )
    else:
        spec: dict[str, Any] = {
            "component_type": component_type,
            "placement": {"row": "ROW-chart"},
        }
        if component_type == "header":
            spec["text"] = "Section"
        request["add"] = [spec]
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(mcp_server, tool, request)
    assert "Headers/dividers cannot be placed in a ROW" in data["error"]
    assert dashboard.position_json == original
    session.commit.assert_not_called()


def _legacy_width_request(tool: str) -> dict[str, Any]:
    """Place a four-column markdown tile into ROW-chart via either tool."""
    request: dict[str, Any] = {"dashboard_id": 1}
    if tool == "move_dashboard_component":
        request.update(
            component_id="MARKDOWN-existing1", placement={"row": "ROW-chart"}
        )
    else:
        request["add"] = [
            {
                "component_type": "markdown",
                "code": "Note",
                "placement": {"row": "ROW-chart"},
            }
        ]
    return request


def _legacy_width_layout(chart_width: Any) -> dict[str, Any]:
    """ROW-chart holds CHART-1 at ``chart_width`` and an unsized CHART-2."""
    layout = _layout()
    layout["CHART-1"]["meta"]["width"] = chart_width
    layout["CHART-2"] = {
        "id": "CHART-2",
        "type": "CHART",
        "children": [],
        "meta": {"chartId": 11},
    }
    layout["ROW-chart"]["children"].append("CHART-2")
    return layout


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool", ["move_dashboard_component", "manage_dashboard_markdown"]
)
@pytest.mark.parametrize("chart_width", [8, "8", 8.0])
async def test_tool_legacy_width_capacity(
    mcp_server: FastMCP, tool: str, chart_width: Any
) -> None:
    """Unsized tiles add 0 to a row, like the frontend's width sums;
    integer strings and integral floats are read as whole columns."""
    dashboard = _mock_dashboard(
        layout=_legacy_width_layout(chart_width), chart_ids=[10, 11]
    )
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(mcp_server, tool, _legacy_width_request(tool))
    assert data["error"] is None
    session.commit.assert_called_once()
    saved = json.loads(dashboard.position_json)
    assert saved["ROW-chart"]["children"][-1].startswith("MARKDOWN-")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool", ["move_dashboard_component", "manage_dashboard_markdown"]
)
@pytest.mark.parametrize(
    "chart_width,message",
    [(9, "exceed available width"), (8.5, "has invalid width"), ("x", "invalid")],
)
async def test_tool_legacy_width_rejected(
    mcp_server: FastMCP, tool: str, chart_width: Any, message: str
) -> None:
    """Overflow and non-integral widths fail without a write."""
    dashboard = _mock_dashboard(
        layout=_legacy_width_layout(chart_width), chart_ids=[10, 11]
    )
    original = dashboard.position_json
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(mcp_server, tool, _legacy_width_request(tool))
    assert data["error"] is not None
    assert message in data["error"]
    assert dashboard.position_json == original
    session.commit.assert_not_called()


def test_component_width_matches_frontend_fallback() -> None:
    """Missing/zero widths fall back like ``meta.width || default``."""
    from superset.mcp_service.dashboard.layout_placement import component_width

    layout = {
        "C": {"type": "CHART", "meta": {}},
        "Z": {"type": "COLUMN", "meta": {"width": 0}},
        "F": {"type": "CHART", "meta": {"width": 3.0}},
        "B": {"type": "CHART", "meta": {"width": True}},
    }
    assert component_width(layout, "C") == 0
    assert component_width(layout, "Z", 12) == 12
    assert component_width(layout, "F") == 3
    with pytest.raises(Exception, match="invalid width"):
        component_width(layout, "B")


def test_placement_coordinate_documentation() -> None:
    """Schema/tool documentation distinguishes nested read and write coordinates."""
    from superset.mcp_service.dashboard.schemas import (
        DashboardComponentPlacement,
        DashboardLayoutComponent,
    )
    from superset.mcp_service.dashboard.tool.move_dashboard_component import (
        move_dashboard_component,
    )

    row_description = DashboardLayoutComponent.model_fields["row_index"].description
    assert row_description is not None
    assert "within its parent's children" in row_description
    column_description = DashboardComponentPlacement.model_fields["column"].description
    assert column_description is not None
    assert "band index" in column_description
    assert "last-write-wins" in (move_dashboard_component.__doc__ or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chart_width,ok", [(None, True), ("8", True), (8.0, True), (9.0, False)]
)
async def test_markdown_resize_legacy_width_capacity(
    mcp_server: FastMCP, chart_width: Any, ok: bool
) -> None:
    """Markdown resize uses the same legacy width rules as placement."""
    layout = _layout()
    layout["CHART-1"]["meta"].pop("width")
    if chart_width is not None:
        layout["CHART-1"]["meta"]["width"] = chart_width
    layout["CHART-2"] = {
        "id": "CHART-2",
        "type": "CHART",
        "children": [],
        "meta": {"chartId": 11},
    }
    layout["ROW-chart"]["children"].extend(["CHART-2", "MARKDOWN-existing1"])
    layout["GRID_ID"]["children"].remove("ROW-existing1")
    del layout["ROW-existing1"]
    dashboard = _mock_dashboard(layout=layout, chart_ids=[10, 11])
    original = dashboard.position_json
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session") as session,
    ):
        data = await _call(
            mcp_server,
            "manage_dashboard_markdown",
            {"dashboard_id": 1, "update": [{"id": "MARKDOWN-existing1", "width": 4}]},
        )
    if ok:
        assert data["error"] is None
        session.commit.assert_called_once()
    else:
        assert data["error"] is not None
        assert "available width in row 'ROW-chart' is 3 columns" in data["error"]
        assert dashboard.position_json == original
        session.commit.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("placement", [{}, {"row": 0}])
@pytest.mark.parametrize("section", ["TAB-b", "GRID_ID", "TAB-nested"])
async def test_move_without_target_tab_keeps_source_section(
    mcp_server: FastMCP, placement: dict[str, Any], section: str
) -> None:
    """Implicit destinations retain second/nested tabs and untabbed content."""
    layout = _layout(tabs=True)
    layout["TAB-a"]["children"].remove("ROW-chart")
    if section == "GRID_ID":
        layout["ROOT_ID"]["children"] = ["GRID_ID"]
        layout["GRID_ID"] = {"id": "GRID_ID", "type": "GRID", "children": ["TABS-1"]}
    if section == "TAB-nested":
        layout["TAB-b"]["children"] = ["TABS-nested"]
        layout["TABS-nested"] = {
            "id": "TABS-nested",
            "type": "TABS",
            "children": [section],
            "meta": {},
        }
        layout[section] = {
            "id": section,
            "type": "TAB",
            "children": [],
            "meta": {"text": "Nested"},
        }
    layout[section]["children"].append("ROW-chart")
    dashboard = _mock_dashboard(layout=layout, chart_ids=[10])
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
                "placement": placement,
                "width": 5,
            },
        )
    assert data["error"] is None
    assert data["component"].get("tab_id") == (
        None if section == "GRID_ID" else section
    )
    assert data["component"]["width"] == 5
    saved = json.loads(dashboard.position_json)
    assert validate_dashboard_layout(saved, {10}) is None
    assert data["component"]["row_id"] in saved[section]["children"]
    session.commit.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name", ["manage_dashboard_markdown", "move_dashboard_component"]
)
@pytest.mark.parametrize("component_type", ["header", "divider"])
@pytest.mark.parametrize("tabs", [False, True])
async def test_bands_beside_column_chart_span_section(
    mcp_server: FastMCP, tool_name: str, component_type: str, tabs: bool
) -> None:
    """Bands beside nested charts belong outside both column and row wrappers."""
    layout = _layout(tabs=tabs)
    layout["ROW-chart"]["children"] = ["COLUMN-1"]
    layout["COLUMN-1"] = {
        "id": "COLUMN-1",
        "type": "COLUMN",
        "children": ["CHART-1"],
        "meta": {"width": 12},
    }
    dashboard = _mock_dashboard(layout=layout)
    placement = {"beside": "CHART-1", "before": True}
    request: dict[str, Any] = {"dashboard_id": 1}
    component_id = f"{component_type.upper()}-existing1"
    if tool_name == "manage_dashboard_markdown":
        spec: dict[str, Any] = {
            "component_type": component_type,
            "placement": placement,
        }
        if component_type == "header":
            spec["text"] = "Section"
        request["add"] = [spec]
    else:
        request.update(component_id=component_id, placement=placement)
    with (
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session"),
    ):
        data = await _call(mcp_server, tool_name, request)
    assert data["error"] is None
    if tool_name == "manage_dashboard_markdown":
        component_id = data["added_component_ids"][0]
    saved = json.loads(dashboard.position_json)
    section_id = "TAB-a" if tabs else "GRID_ID"
    children = saved[section_id]["children"]
    assert children.index(component_id) + 1 == children.index("ROW-chart")
    assert saved["COLUMN-1"]["children"] == ["CHART-1"]
    assert validate_dashboard_layout(saved, {10}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "component_type,meta_key", [("MARKDOWN", "code"), ("HEADER", "text")]
)
@pytest.mark.parametrize(
    "tool_name", ["get_dashboard_layout", "move_dashboard_component"]
)
async def test_component_text_preview_preserves_stored_source(
    mcp_server: FastMCP, component_type: str, meta_key: str, tool_name: str
) -> None:
    """Read and move receipts cap Unicode previews without rewriting source."""
    layout = _layout()
    component_id = f"{component_type}-existing1"
    source = "é" * 200 + "tail"
    layout[component_id]["meta"][meta_key] = source
    dashboard = _mock_dashboard(layout=layout)
    dashboard.uuid = None
    request: dict[str, Any] = (
        {"identifier": 1, "include_components": True}
        if tool_name == "get_dashboard_layout"
        else {"dashboard_id": 1, "component_id": component_id, "placement": {"row": 0}}
    )
    with (
        patch(DAO_READ, return_value=dashboard),
        patch(DAO_GET, return_value=dashboard),
        patch("superset.extensions.db.session"),
    ):
        data = await _call(mcp_server, tool_name, request)
    if tool_name == "get_dashboard_layout":
        component = next(
            item for item in data["components"] if item["id"] == component_id
        )
    else:
        assert data["error"] is None
        component = data["component"]
    assert component["text"] == source[:200]
    assert component["text_truncated"] is True
    assert json.loads(dashboard.position_json)[component_id]["meta"][meta_key] == source
