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
"""Tools for the calling user's saved dashboard views."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID

import pytest
from fastmcp import Client
from pydantic import ValidationError

from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewDisabledError,
    DashboardSavedViewInvalidError,
    DashboardSavedViewNameExistsValidationError,
)
from superset.commands.dashboard.saved_view.resolve import (
    ResolvedDashboardSavedView,
)
from superset.mcp_service.dashboard.saved_views import chart_filters
from superset.mcp_service.dashboard.schemas import (
    CreateSavedViewRequest,
    DashboardData,
)
from superset.models.dashboard import Dashboard
from superset.utils import json

REGION = "NATIVE_FILTER-region"
QUARTER = "NATIVE_FILTER-quarter"
VIEW_UUID = UUID("44444444-4444-4444-4444-444444444444")
OTHER_UUID = UUID("55555555-5555-5555-5555-555555555555")

TOOLS = "superset.mcp_service.dashboard.tool"
HELPERS = "superset.mcp_service.dashboard.saved_views"


@pytest.mark.parametrize("name", [" ", "\t\n", "\u2003"])
def test_create_saved_view_rejects_blank_name(name: str) -> None:
    """MCP must reject names the REST schema and save dialog refuse."""
    with pytest.raises(ValidationError, match="Name cannot be blank"):
        CreateSavedViewRequest(dashboard_id=3, name=name)


CONFIGS: list[dict[str, Any]] = [
    {
        "id": REGION,
        "name": "Region",
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "chartsInScope": [10, 11],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": [11, 12]},
    },
    {
        "id": QUARTER,
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "name": "Quarter",
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "defaultDataMask": {
            "extraFormData": {
                "filters": [{"col": "quarter", "op": "IN", "val": ["Q4"]}]
            },
            "filterState": {"value": ["Q4"]},
        },
    },
]

REGION_MASK: dict[str, Any] = {
    "id": REGION,
    "extraFormData": {"filters": [{"col": "region", "op": "IN", "val": ["APAC"]}]},
    "filterState": {"value": ["APAC"]},
}


def _dashboard() -> SimpleNamespace:
    return SimpleNamespace(
        id=3,
        uuid=UUID("66666666-6666-6666-6666-666666666666"),
        slug="sales",
        json_metadata=json.dumps({"native_filter_configuration": CONFIGS}),
        slices=[SimpleNamespace(id=10), SimpleNamespace(id=11), SimpleNamespace(id=12)],
        position={
            f"chart{chart_id}": {
                "type": "CHART",
                "meta": {"chartId": chart_id},
                "parents": ["ROOT_ID"],
            }
            for chart_id in (10, 11, 12)
        },
    )


def _view(
    uuid: UUID = VIEW_UUID, name: str = "APAC weekly", is_default: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(
        uuid=uuid,
        name=name,
        is_default=is_default,
        dashboard_id=3,
        data_mask={REGION: REGION_MASK},
        filter_names={REGION: "Region"},
    )


def _list_command(views: list[Any]) -> Mock:
    command = Mock()
    command.return_value.run.return_value = (_dashboard(), views)
    return command


async def _call(mcp_server: object, name: str, request: dict[str, Any]) -> Any:
    async with Client(mcp_server) as client:
        result = await client.call_tool(name, {"request": request})
        return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_list_saved_views(mcp_server: object) -> None:
    command = _list_command([_view(is_default=True)])
    with patch(f"{TOOLS}.list_saved_views.ListDashboardSavedViewsCommand", command):
        result = await _call(mcp_server, "list_saved_views", {"dashboard_id": 3})

    command.assert_called_once_with(3)
    assert result["dashboard_id"] == 3
    assert result["views"] == [
        {
            "id": str(VIEW_UUID),
            "name": "APAC weekly",
            "is_default": True,
            "filters": "Region: APAC",
        }
    ]


@pytest.mark.asyncio
async def test_list_saved_views_when_disabled(mcp_server: object) -> None:
    command = Mock()
    command.return_value.run.side_effect = DashboardSavedViewDisabledError()
    with patch(f"{TOOLS}.list_saved_views.ListDashboardSavedViewsCommand", command):
        result = await _call(mcp_server, "list_saved_views", {"dashboard_id": 3})

    assert result["views"] == []
    assert "not enabled" in result["error"]


@pytest.mark.asyncio
async def test_create_saved_view_from_a_permalink(mcp_server: object) -> None:
    create = Mock()
    create.return_value.run.return_value = _view(name="APAC")
    with (
        patch(f"{TOOLS}.create_saved_view.get_dashboard", return_value=_dashboard()),
        patch(
            f"{TOOLS}.create_saved_view.get_dashboard_permalink_data_mask",
            return_value={REGION: REGION_MASK},
        ) as read_permalink,
        patch(f"{TOOLS}.create_saved_view.CreateDashboardSavedViewCommand", create),
    ):
        result = await _call(
            mcp_server,
            "create_saved_view",
            {
                "dashboard_id": "sales",
                "name": "APAC",
                "permalink_key": "http://localhost/dashboard/p/abc123/",
                "is_default": True,
            },
        )

    read_permalink.assert_called_once_with(
        "abc123", 3, "66666666-6666-6666-6666-666666666666", "sales"
    )
    create.assert_called_once_with(
        3,
        {
            "name": "APAC",
            "data_mask": {
                REGION: REGION_MASK,
                QUARTER: CONFIGS[1]["defaultDataMask"],
            },
            "is_default": True,
        },
    )
    assert result["view"]["name"] == "APAC"
    assert result["error"] is None


@pytest.mark.asyncio
async def test_create_saved_view_rejects_a_foreign_permalink(
    mcp_server: object,
) -> None:
    create = Mock()
    with (
        patch(f"{TOOLS}.create_saved_view.get_dashboard", return_value=_dashboard()),
        patch(
            f"{TOOLS}.create_saved_view.get_dashboard_permalink_data_mask",
            side_effect=ValueError("Base permalink does not belong to dashboard 3."),
        ),
        patch(f"{TOOLS}.create_saved_view.CreateDashboardSavedViewCommand", create),
    ):
        result = await _call(
            mcp_server,
            "create_saved_view",
            {"dashboard_id": 3, "name": "APAC", "permalink_key": "abc"},
        )

    create.assert_not_called()
    assert "belongs to another dashboard" in result["error"]


@pytest.mark.asyncio
async def test_create_saved_view_reports_a_taken_name(mcp_server: object) -> None:
    create = Mock()
    create.return_value.run.side_effect = DashboardSavedViewInvalidError(
        exceptions=[DashboardSavedViewNameExistsValidationError()]
    )
    with (
        patch(f"{TOOLS}.create_saved_view.get_dashboard", return_value=_dashboard()),
        patch(f"{TOOLS}.create_saved_view.CreateDashboardSavedViewCommand", create),
    ):
        result = await _call(
            mcp_server, "create_saved_view", {"dashboard_id": 3, "name": "APAC"}
        )

    # Without a permalink the dashboard's default selections are saved.
    assert create.call_args.args[1]["data_mask"] == {
        REGION: {},
        QUARTER: CONFIGS[1]["defaultDataMask"],
    }
    assert result["error"] == (
        "You already have a view with this name on this dashboard."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("clear_quarter", [False, True])
async def test_apply_saved_view_returns_the_filtered_data(
    mcp_server: object,
    clear_quarter: bool,
) -> None:
    view = _view()
    selections = {REGION: REGION_MASK}
    if clear_quarter:
        selections[QUARTER] = {
            "id": QUARTER,
            "extraFormData": {},
            "filterState": {"value": []},
        }
    resolved = ResolvedDashboardSavedView(
        view=view,  # type: ignore[arg-type]
        data_mask=selections,
        skipped=[
            {
                "filter_id": "NATIVE_FILTER-gone",
                "filter_name": "Product line",
                "reason": "filter_removed",
                "values": [],
            }
        ],
    )
    data = DashboardData(
        dashboard_id=3,
        dashboard_name="Sales",
        chart_count=3,
        charts_returned=0,
        charts_truncated=False,
        charts=[],
    )
    collect = MagicMock(return_value=data)

    async def collect_data(*args: Any) -> DashboardData:
        return collect(*args)

    with (
        patch(f"{HELPERS}.ListDashboardSavedViewsCommand", _list_command([view])),
        patch(
            f"{TOOLS}.apply_saved_view.resolve_view", return_value=resolved
        ) as resolve,
        patch(
            f"{TOOLS}.apply_saved_view.create_dashboard_permalink",
            return_value="perma",
        ) as create_permalink,
        patch(f"{TOOLS}.apply_saved_view.log_view_event") as log_event,
        patch(
            f"{TOOLS}.apply_saved_view.collect_dashboard_data",
            side_effect=collect_data,
        ),
    ):
        result = await _call(
            mcp_server,
            "apply_saved_view",
            {"dashboard_id": 3, "view_name": "apac WEEKLY", "max_charts": 5},
        )

    # Applying a view is explicit, so values missing from a cached list are
    # re-read rather than dropped.
    assert resolve.call_args.kwargs == {"refresh_missing": True}
    create_permalink.assert_called_once_with(3, {"dataMask": selections})
    assert result["permalink_key"] == "perma"
    assert result["dashboard_url"].endswith("/dashboard/p/perma/")
    assert result["skipped"][0]["filter_name"] == "Product line"
    assert result["data"]["dashboard_id"] == 3

    request = collect.call_args.args[1]
    assert request.max_charts == 5
    # Region applies to its scope minus the excluded chart; Quarter keeps its
    # default on every chart, as on the dashboard.
    quarter_filter = {"col": "quarter", "op": "IN", "val": ["Q4"]}
    assert request.applied_filters == {
        "10": {
            "filters": [
                {"col": "region", "op": "IN", "val": ["APAC"]},
                *([] if clear_quarter else [quarter_filter]),
            ]
        },
        **(
            {}
            if clear_quarter
            else {
                "11": {"filters": [quarter_filter]},
                "12": {"filters": [quarter_filter]},
            }
        ),
    }
    events = [(call.args[0], call.kwargs) for call in log_event.call_args_list]
    assert events == [
        ("dashboard_view_applied", {"apply_source": "mcp"}),
        ("dashboard_view_partial_apply", {"apply_source": "mcp", "skipped_count": 1}),
    ]


@pytest.mark.asyncio
async def test_apply_saved_view_without_data(mcp_server: object) -> None:
    view = _view()
    resolved = ResolvedDashboardSavedView(
        view=view,  # type: ignore[arg-type]
        data_mask={REGION: REGION_MASK},
    )
    with (
        patch(f"{HELPERS}.ListDashboardSavedViewsCommand", _list_command([view])),
        patch(f"{TOOLS}.apply_saved_view.resolve_view", return_value=resolved),
        patch(
            f"{TOOLS}.apply_saved_view.create_dashboard_permalink",
            return_value="perma",
        ),
        patch(f"{TOOLS}.apply_saved_view.log_view_event"),
        patch(f"{TOOLS}.apply_saved_view.collect_dashboard_data") as collect,
    ):
        result = await _call(
            mcp_server,
            "apply_saved_view",
            {"dashboard_id": 3, "view_id": str(VIEW_UUID), "include_data": False},
        )

    collect.assert_not_called()
    assert result["data"] is None
    assert result["view"]["id"] == str(VIEW_UUID)


@pytest.mark.asyncio
async def test_apply_saved_view_unknown_view(mcp_server: object) -> None:
    with patch(f"{HELPERS}.ListDashboardSavedViewsCommand", _list_command([_view()])):
        result = await _call(
            mcp_server,
            "apply_saved_view",
            {"dashboard_id": 3, "view_id": str(OTHER_UUID)},
        )

    assert result["error"] == "No such view on this dashboard."


@pytest.mark.asyncio
async def test_set_my_default_saved_view(mcp_server: object) -> None:
    update = Mock()
    update.return_value.run.return_value = _view(is_default=True)
    with (
        patch(f"{HELPERS}.ListDashboardSavedViewsCommand", _list_command([_view()])),
        patch(
            f"{TOOLS}.set_my_default_saved_view.UpdateDashboardSavedViewCommand",
            update,
        ),
    ):
        result = await _call(
            mcp_server,
            "set_my_default_saved_view",
            {"dashboard_id": 3, "view_name": "APAC weekly"},
        )

    update.assert_called_once_with(3, VIEW_UUID, {"is_default": True})
    assert result["default_view"]["is_default"] is True


@pytest.mark.asyncio
async def test_clear_dashboard_default_view(mcp_server: object) -> None:
    clear = Mock()
    clear.return_value.run.return_value = _dashboard()
    with patch(
        f"{TOOLS}.set_my_default_saved_view.ClearDashboardSavedViewDefaultCommand",
        clear,
    ):
        result = await _call(
            mcp_server, "set_my_default_saved_view", {"dashboard_id": 3}
        )

    clear.assert_called_once_with(3)
    assert result["default_view"] is None
    assert result["error"] is None


def test_chart_filters_ignore_unknown_filters_and_charts() -> None:
    configs = {conf["id"]: conf for conf in CONFIGS}
    assert chart_filters(
        _dashboard(),  # type: ignore[arg-type]
        {
            REGION: {**REGION_MASK},
            "NATIVE_FILTER-gone": {"extraFormData": {"time_range": "Last week"}},
            QUARTER: {"extraFormData": {}},
        },
        {**configs, REGION: {**configs[REGION], "chartsInScope": [10, 99]}},
    ) == {"10": {"filters": [{"col": "region", "op": "IN", "val": ["APAC"]}]}}


@pytest.mark.parametrize("wanted", ["été", "ÉTÉ", " Été "])
def test_find_view_matches_names_under_unicode_case_folding(wanted: str) -> None:
    """Looking a view up by name uses the same folding as the duplicate check."""
    from superset.mcp_service.dashboard.saved_views import find_view

    with patch(
        f"{HELPERS}.ListDashboardSavedViewsCommand",
        _list_command([_view(name="Straße"), _view(uuid=OTHER_UUID, name="Été")]),
    ):
        assert find_view(3, None, wanted)[1].uuid == OTHER_UUID
        assert find_view(3, None, "STRASSE")[1].uuid == VIEW_UUID


@pytest.mark.parametrize("stale", [None, [], [11, 99]])
def test_chart_filters_recompute_scope_from_layout(stale: list[int] | None) -> None:
    """A stored derived cache cannot override the dashboard's live tab scope."""
    dashboard = _dashboard()
    dashboard.position = {
        "chart10": {
            "type": "CHART",
            "meta": {"chartId": 10},
            "parents": ["ROOT_ID", "tab-a"],
        },
        "chart11": {
            "type": "CHART",
            "meta": {"chartId": 11},
            "parents": ["ROOT_ID", "tab-b"],
        },
        "chart12": {
            "type": "CHART",
            "meta": {"chartId": 12},
            "parents": ["ROOT_ID", "tab-a"],
        },
    }
    config = {
        **CONFIGS[0],
        "chartsInScope": stale,
        "scope": {"rootPath": ["tab-a"], "excluded": [12]},
    }
    assert chart_filters(
        cast(Dashboard, dashboard), {REGION: REGION_MASK}, {REGION: config}
    ) == {"10": REGION_MASK["extraFormData"]}


def test_saved_view_write_instructions_match_permissions() -> None:
    """Personal writes still require the saved-view write capability."""
    from superset.mcp_service.app import get_default_instructions

    instructions = get_default_instructions()
    for name in ("create_saved_view", "set_my_default_saved_view"):
        line = next(
            line for line in instructions.splitlines() if line.startswith(f"- {name}:")
        )
        assert "requires write access" in line
        assert "read access;" not in line


@pytest.mark.asyncio
async def test_apply_saved_view_description_keeps_unconfirmed_values(
    mcp_server: object,
) -> None:
    """Only values confirmed gone are skipped; unconfirmed ones stay applied."""
    async with Client(mcp_server) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
    description = " ".join((tools["apply_saved_view"].description or "").split())
    assert "the server confirms no longer exist" in description
    assert "a value whose absence cannot be confirmed is kept" in description
