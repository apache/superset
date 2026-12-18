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
"""MCP tools that write a dashboard directly run the refresh-policy check."""

from collections.abc import Iterator
from contextlib import nullcontext
from typing import Any
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from fastmcp import Client

from superset.mcp_service.app import mcp
from superset.mcp_service.dashboard.tool.governance_utils import (
    refresh_policy_refusal,
)
from superset.utils import json

PROHIBITED = (
    "Auto-refresh isn't allowed on this dashboard. Set refresh frequency to "
    '"Don\'t refresh".'
)
FLAG = "superset.dashboards.refresh_policy.is_feature_enabled"


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[None]:
    with (
        patch("superset.mcp_service.auth.get_user_from_request") as mock_user,
        patch("superset.security_manager.raise_for_editorship"),
    ):
        mock_user.return_value = Mock(id=1, username="admin")
        yield


def _dashboard(metadata: dict[str, Any]) -> Mock:
    dashboard: Mock = Mock()
    dashboard.id = 42
    dashboard.dashboard_title = "Prohibited"
    dashboard.slug = None
    dashboard.uuid = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    dashboard.is_managed_externally = False
    dashboard.json_metadata = json.dumps(metadata)
    dashboard.position_json = "{}"
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.slices = []
    dashboard.editors = []
    dashboard.viewers = []
    return dashboard


REFUSED_METADATA = {
    "refresh_frequency": 30,
    "auto_refresh_policy": {"auto_refresh_allowed": False},
}


@pytest.mark.parametrize(
    ("tool_name", "tool_request"),
    [
        ("manage_dashboard_owners", {"identifier": 42, "add_owner_ids": [7]}),
        ("manage_dashboard_roles", {"identifier": 42, "add_role_ids": [5]}),
        ("manage_dashboard_certification", {"identifier": 42, "certified_by": "QA"}),
        (
            "manage_dashboard_markdown",
            {"dashboard_id": 42, "add": [{"component_type": "header", "text": "X"}]},
        ),
        (
            "move_dashboard_component",
            {
                "dashboard_id": 42,
                "component_id": "CHART-1",
                "placement": {"target_tab": "GRID_ID"},
            },
        ),
    ],
)
@pytest.mark.asyncio
async def test_direct_write_tool_refuses_prohibited_dashboard_with_interval(
    tool_name: str, tool_request: dict[str, Any]
) -> None:
    dashboard = _dashboard(REFUSED_METADATA)
    with (
        patch(FLAG, return_value=True),
        patch(
            "superset.daos.dashboard.DashboardDAO.get_by_id_or_slug",
            return_value=dashboard,
        ),
        patch(
            "superset.daos.dashboard.DashboardDAO.find_by_id", return_value=dashboard
        ),
        patch(
            "superset.extensions.event_logger.log_context", return_value=nullcontext()
        ),
        patch("superset.extensions.db.session") as session,
    ):
        async with Client(mcp) as client:
            result = await client.call_tool(tool_name, {"request": tool_request})

    response: dict[str, Any] = result.structured_content
    assert response["error"] == PROHIBITED
    assert response["managed_externally"] is False
    assert response["permission_denied"] is False
    session.commit.assert_not_called()


@pytest.mark.parametrize(
    ("enabled", "metadata"),
    [
        (False, REFUSED_METADATA),
        (
            True,
            {
                "auto_refresh_policy": {
                    "minimum_refresh_interval": 10,
                    "maximum_refresh_interval": 30,
                },
                "refresh_frequency": 30,
            },
        ),
    ],
)
@pytest.mark.asyncio
async def test_certification_preserves_refresh_settings(
    app: Any, enabled: bool, metadata: dict[str, Any]
) -> None:
    """Certification omits refresh settings even when stored values are low."""
    dashboard = _dashboard(metadata)
    with (
        patch.dict(app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}),
        patch(FLAG, return_value=enabled),
        patch(
            "superset.daos.dashboard.DashboardDAO.get_by_id_or_slug",
            return_value=dashboard,
        ),
        patch(
            "superset.extensions.event_logger.log_context", return_value=nullcontext()
        ),
        patch("superset.extensions.db.session") as session,
    ):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "manage_dashboard_certification",
                {"request": {"identifier": 42, "certified_by": "QA"}},
            )

    response: dict[str, Any] = result.structured_content
    assert response["error"] is None
    assert response["certified_by"] == "QA"
    session.commit.assert_called_once()
    assert json.loads(dashboard.json_metadata) == metadata


@pytest.mark.parametrize(
    ("flag", "metadata", "expected"),
    [
        (True, REFUSED_METADATA, PROHIBITED),
        (False, REFUSED_METADATA, None),
        (
            True,
            {
                "refresh_frequency": 0,
                "auto_refresh_policy": {"auto_refresh_allowed": False},
            },
            None,
        ),
        (
            True,
            {
                "refresh_frequency": 30,
                "auto_refresh_policy": {
                    "auto_refresh_allowed": True,
                    "minimum_refresh_interval": 60,
                },
            },
            None,
        ),
        (True, {"refresh_frequency": 30}, None),
        (
            True,
            {
                "refresh_frequency": 60,
                "auto_refresh_policy": {"auto_refresh_allowed": "false"},
            },
            PROHIBITED,
        ),
    ],
)
def test_refresh_policy_refusal(
    flag: bool, metadata: dict[str, Any], expected: str | None
) -> None:
    with patch(FLAG, return_value=flag):
        assert refresh_policy_refusal(_dashboard(metadata)) == expected


@pytest.mark.parametrize(
    ("flag", "metadata", "expected"),
    [
        (
            True,
            {
                "refresh_frequency": 60,
                "auto_refresh_policy": {"auto_refresh_allowed": True},
            },
            None,
        ),
        (
            False,
            {
                "refresh_frequency": 60,
                "auto_refresh_policy": {"auto_refresh_allowed": True},
            },
            None,
        ),
        (True, {"refresh_frequency": 60}, None),
        (
            True,
            {
                "refresh_frequency": 300,
                "auto_refresh_policy": {"auto_refresh_allowed": True},
            },
            None,
        ),
    ],
)
def test_refresh_policy_refusal_below_administrator_minimum(
    app: Any, flag: bool, metadata: dict[str, Any], expected: str | None
) -> None:
    with (
        patch.dict(app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 300}),
        patch(FLAG, return_value=flag),
    ):
        assert refresh_policy_refusal(_dashboard(metadata)) == expected
