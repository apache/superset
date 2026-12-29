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
Unit tests for dashboard generation MCP tools
"""

import logging
from collections.abc import Iterator
from datetime import datetime
from functools import partial
from importlib import import_module
from typing import Any
from unittest.mock import Mock, patch

import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.client import CallToolResult
from flask import current_app

from superset import security_manager
from superset.mcp_service.app import mcp
from superset.mcp_service.chart.chart_utils import DatasetValidationResult
from superset.mcp_service.dashboard.constants import generate_id
from superset.mcp_service.dashboard.layout_placement import (
    collect_available_tab_names,
    ensure_layout_structure,
    find_next_row_position,
    find_tab_insert_target,
)
from superset.mcp_service.dashboard.tool.add_chart_to_existing_dashboard import (
    _add_chart_to_layout,
)
from superset.mcp_service.dashboard.tool.generate_dashboard import (
    _generate_title_from_charts,
)
from superset.models.dashboard import Dashboard as _RealDashboard
from superset.security.manager import SupersetSecurityManager
from superset.utils import json
from tests.fixtures.time_range_policy import patch_limits_flag

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)
add_chart_to_existing_dashboard_module = import_module(
    "superset.mcp_service.dashboard.tool.add_chart_to_existing_dashboard"
)
generate_dashboard_module = import_module(
    "superset.mcp_service.dashboard.tool.generate_dashboard"
)


@pytest.mark.parametrize("variant", ["int", "string", "float", "nested", "detached"])
@pytest.mark.asyncio
async def test_generate_dashboard_refuses_unlisted_layout_chart(
    variant: str, mcp_server: FastMCP
) -> None:
    """Every persisted layout reference must belong to the checked chart list."""
    chart_ids: dict[str, int | str | float] = {"string": "999", "float": 999.0}
    chart_id: int | str | float = chart_ids.get(variant, 999)
    layout: dict[str, Any] = {
        "ROOT_ID": {"type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "children": ["ROW"]},
        "ROW": {"type": "ROW", "children": ["CHART-1", "CHART-extra"]},
        "CHART-1": {"type": "CHART", "meta": {"chartId": 1}},
        "CHART-extra": {"type": "CHART", "meta": {"chartId": chart_id}},
    }
    if variant == "nested":
        layout["GRID_ID"]["children"] = ["TABS"]
        layout["TABS"] = {"type": "TABS", "children": ["TAB"]}
        layout["TAB"] = {"type": "TAB", "children": ["ROW"]}
    elif variant == "detached":
        layout["ROW"]["children"] = ["CHART-1"]
    with (
        patch("superset.db.session") as session,
        patch("superset.daos.dashboard.DashboardDAO.find_by_id") as find,
        patch("superset.models.dashboard.Dashboard") as dashboard_cls,
    ):
        _setup_generate_dashboard_mocks(
            session, find, dashboard_cls, [_mock_chart(id=1)], _mock_dashboard()
        )
        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "generate_dashboard",
                {"request": {"chart_ids": [1], "position_json": layout}},
            )
        assert result.structured_content["error"] is not None
        assert "chart_ids" in result.structured_content["error"]
        assert result.structured_content["dashboard"] is None
        dashboard_cls.assert_not_called()
        session.add.assert_not_called()


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture(autouse=True)
def mock_auth():
    """Mock authentication for all tests."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        with patch("superset.security_manager.raise_for_editorship"):
            mock_user = Mock()
            mock_user.id = 1
            mock_user.username = "admin"
            mock_get_user.return_value = mock_user
            yield mock_get_user


@pytest.fixture(autouse=True)
def mock_chart_access() -> Iterator[None]:
    """Allow chart and data access by default for dashboard-focused tests."""
    with (
        patch(
            "superset.mcp_service.auth.check_chart_data_access",
            return_value=DatasetValidationResult(
                is_valid=True,
                dataset_id=1,
                dataset_name="test_dataset",
                warnings=[],
                error=None,
            ),
        ),
        patch("superset.security_manager.can_access_chart", return_value=True),
    ):
        yield


@pytest.fixture(autouse=True)
def stop_started_patches() -> Iterator[None]:
    """Stop the patches the setup helper starts, so they don't leak into other
    test files on the same worker."""
    yield
    patch.stopall()


def _mock_chart(id: int = 1, slice_name: str = "Test Chart") -> Mock:
    """Create a mock chart object."""
    chart = Mock()
    chart.id = id
    chart.slice_name = slice_name
    chart.uuid = f"chart-uuid-{id}"
    chart.tags = []
    chart.editors = []
    chart.viz_type = "table"
    chart.datasource_name = None
    chart.datasource_type = None
    chart.description = None
    chart.certified_by = None
    chart.certification_details = None
    chart.cache_timeout = None
    chart.changed_by = None
    chart.changed_by_name = None
    chart.changed_on = None
    chart.changed_on_humanized = None
    chart.created_by = None
    chart.created_by_name = None
    chart.created_on = None
    chart.created_on_humanized = None
    return chart


def _mock_dashboard(id: int = 1, title: str = "Test Dashboard") -> Mock:
    """Create a mock dashboard object."""
    dashboard = Mock()
    dashboard.id = id
    dashboard.is_managed_externally = False
    dashboard.dashboard_title = title
    dashboard.slug = f"test-dashboard-{id}"
    dashboard.description = "Test dashboard description"
    dashboard.published = True
    dashboard.created_on = datetime(2024, 1, 1)
    dashboard.changed_on = datetime(2024, 1, 1)
    dashboard.created_by = Mock()
    dashboard.created_by.username = "test_user"
    dashboard.changed_by = Mock()
    dashboard.changed_by.username = "test_user"
    dashboard.created_by_name = "test_user"
    dashboard.changed_by_name = "test_user"
    dashboard.uuid = f"dashboard-uuid-{id}"
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    return dashboard


def _setup_generate_dashboard_mocks(
    mock_db_session,
    mock_find_by_id,
    mock_dashboard_cls,
    charts,
    dashboard,
):
    """Set up common mocks for generate_dashboard tests.

    The tool creates dashboards directly via db.session (bypassing
    CreateDashboardCommand) and re-queries user/charts in the tool's
    own session.  This helper wires up the mock chain for that path.
    """
    mock_user = Mock()
    mock_user.id = 1
    mock_user.username = "admin"
    mock_user.first_name = "Admin"
    mock_user.last_name = "User"
    mock_user.email = "admin@example.com"
    mock_user.active = True

    mock_query = Mock()
    mock_filter = Mock()
    mock_query.options.return_value = mock_query
    mock_query.filter.return_value = mock_filter
    mock_query.filter_by.return_value = mock_filter
    mock_filter.order_by.return_value = mock_filter
    mock_filter.all.return_value = charts
    mock_filter.first.return_value = mock_user
    mock_db_session.query.return_value = mock_query

    mock_dashboard_cls.return_value = dashboard
    mock_find_by_id.return_value = dashboard

    # SQLAlchemy validates chained eager loads (Dashboard.slices → Slice.editors)
    # against mapped attributes. Use the relationships captured before patching
    # Dashboard so construction still returns the mock and loader options see the
    # real mappings.
    mock_dashboard_cls.slices = _RealDashboard.slices
    mock_dashboard_cls.editors = _RealDashboard.editors
    mock_dashboard_cls.tags = _RealDashboard.tags

    # Prevent Subject DB queries during dashboard creation.
    # Stopped after each test by ``stop_started_patches``.
    patch("superset.subjects.utils.get_user_subject", return_value=None).start()


class TestGenerateDashboard:
    """Tests for generate_dashboard MCP tool."""

    @pytest.mark.parametrize(
        ("restricted", "datasource_granted"),
        [(True, False), (True, True), (False, True)],
    )
    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_requires_chart_access(
        self,
        mock_session: Mock,
        mock_find: Mock,
        mock_dashboard_cls: Mock,
        mcp_server: object,
        restricted: bool,
        datasource_granted: bool,
    ) -> None:
        """Datasource-only readers cannot link viewer-restricted charts."""
        chart: Mock = _mock_chart()
        chart.configure_mock(
            viewers=[Mock(id=99)] if restricted else [],
            resolved_datasource=Mock(),
            dashboards=[],
        )
        _setup_generate_dashboard_mocks(
            mock_session, mock_find, mock_dashboard_cls, [chart], _mock_dashboard()
        )
        with (
            patch.object(security_manager, "is_admin", return_value=False),
            patch.object(security_manager, "is_editor", return_value=False),
            patch.object(security_manager, "is_viewer", return_value=False),
            patch.object(security_manager, "is_guest_user", return_value=False),
            patch.object(
                security_manager,
                "can_access_datasource",
                return_value=datasource_granted,
            ),
            patch.object(
                security_manager,
                "can_access_chart",
                side_effect=partial(
                    SupersetSecurityManager.can_access_chart, security_manager
                ),
            ),
        ):
            async with Client(mcp_server) as client:
                result: CallToolResult = await client.call_tool(
                    "generate_dashboard", {"request": {"chart_ids": [1]}}
                )
        if restricted:
            assert result.structured_content["error"] == (
                "You don't have permission to access chart 1."
            )
            assert result.structured_content["dashboard"] is None
            mock_session.add.assert_not_called()
            mock_dashboard_cls.assert_not_called()
        else:
            assert result.structured_content["error"] is None
            mock_session.commit.assert_called()

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_basic(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        """Test basic dashboard generation with valid charts."""
        charts = [
            _mock_chart(id=1, slice_name="Sales Chart"),
            _mock_chart(id=2, slice_name="Revenue Chart"),
        ]
        mock_dashboard = _mock_dashboard(id=10, title="Analytics Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, mock_dashboard
        )

        request = {
            "chart_ids": [1, 2],
            "dashboard_title": "Analytics Dashboard",
            "description": "Dashboard for analytics",
            "published": True,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            assert result.structured_content["dashboard"] is not None
            assert result.structured_content["dashboard"]["id"] == 10
            assert (
                result.structured_content["dashboard"]["dashboard_title"]
                == "Analytics Dashboard"
            )
            assert result.structured_content["dashboard"]["chart_count"] == 2
            # URL prefers the slug over the id (matching update_dashboard) and
            # is prefix-free under route_base="": the single app-root prefix is
            # supplied by get_superset_base_url(), never doubled.
            assert result.structured_content["dashboard_url"].endswith(
                "/dashboard/test-dashboard-10/"
            )
            assert (
                "/superset/superset/dashboard/"
                not in result.structured_content["dashboard_url"]
            )

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_restricted_user_redacts_chart_datasource_name(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        chart = _mock_chart(id=1, slice_name="Sales Chart")
        chart.datasource_name = "Vehicle Sales"
        dashboard = _mock_dashboard(id=10, title="Analytics Dashboard")
        dashboard.slices = [chart]
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, [chart], dashboard
        )

        request = {"chart_ids": [1], "dashboard_title": "Analytics Dashboard"}

        with patch.object(
            generate_dashboard_module,
            "user_can_view_data_model_metadata",
            return_value=False,
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "generate_dashboard", {"request": request}
                )

        assert result.structured_content["error"] is None
        assert (
            result.structured_content["dashboard"]["charts"][0]["datasource_name"]
            is None
        )

    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_missing_charts(self, mock_db_session, mcp_server):
        """Test error handling when some charts don't exist."""
        mock_query = Mock()
        mock_filter = Mock()
        mock_query.options.return_value = mock_query
        mock_query.filter.return_value = mock_filter
        mock_filter.order_by.return_value = mock_filter
        mock_filter.all.return_value = [_mock_chart(id=1)]
        mock_db_session.query.return_value = mock_query

        request = {"chart_ids": [1, 2], "dashboard_title": "Test Dashboard"}

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is not None
            assert "Charts not found: [2]" in result.structured_content["error"]
            assert result.structured_content["dashboard"] is None
            assert result.structured_content["dashboard_url"] is None

    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_inaccessible_charts(
        self, mock_db_session, mock_chart_access, mcp_server
    ):
        """Test error when user lacks access to some charts."""
        charts = [
            _mock_chart(id=1, slice_name="Accessible"),
            _mock_chart(id=2, slice_name="Restricted"),
            _mock_chart(id=3, slice_name="Also Restricted"),
        ]

        mock_query = Mock()
        mock_filter = Mock()
        mock_query.options.return_value = mock_query
        mock_query.filter.return_value = mock_filter
        mock_filter.order_by.return_value = mock_filter
        mock_filter.all.return_value = charts
        mock_db_session.query.return_value = mock_query

        # Override the autouse fixture: chart 2 has inaccessible dataset
        def mock_validate(chart, check_access=False):
            if chart.id == 2:
                return DatasetValidationResult(
                    is_valid=False,
                    dataset_id=10,
                    dataset_name="restricted_dataset",
                    warnings=[],
                    error=(
                        "Access denied to dataset 'restricted_dataset' "
                        "(ID: 10). You do not have permission to view "
                        "this dataset."
                    ),
                )
            return DatasetValidationResult(
                is_valid=True,
                dataset_id=chart.id,
                dataset_name=f"dataset_{chart.id}",
                warnings=[],
                error=None,
            )

        with patch(
            "superset.mcp_service.auth.check_chart_data_access",
            side_effect=mock_validate,
        ):
            request = {
                "chart_ids": [1, 2, 3],
                "dashboard_title": "Test Dashboard",
            }

            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "generate_dashboard", {"request": request}
                )

                assert result.structured_content["error"] is not None
                assert "not accessible" in result.structured_content["error"]
                assert "2" in result.structured_content["error"]
                assert result.structured_content["dashboard"] is None
                assert result.structured_content["dashboard_url"] is None

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_single_chart(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        """Test dashboard generation with a single chart."""
        charts = [_mock_chart(id=5, slice_name="Single Chart")]
        mock_dashboard = _mock_dashboard(id=20, title="Single Chart Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, mock_dashboard
        )

        request = {
            "chart_ids": [5],
            "dashboard_title": "Single Chart Dashboard",
            "published": False,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            assert result.structured_content["dashboard"]["chart_count"] == 1
            assert result.structured_content["dashboard"]["published"] is False

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_many_charts(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        """Test dashboard generation with many charts (grid layout)."""
        chart_ids = list(range(1, 7))
        charts = [_mock_chart(id=i, slice_name=f"Chart {i}") for i in chart_ids]
        mock_dashboard = _mock_dashboard(id=30, title="Multi Chart Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, mock_dashboard
        )

        request = {"chart_ids": chart_ids, "dashboard_title": "Multi Chart Dashboard"}

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            assert result.structured_content["dashboard"]["chart_count"] == 6

            # Verify db.session.add and commit were called
            # (commit is called multiple times: once by tool + event_logger contexts)
            mock_db_session.add.assert_called_once()
            assert mock_db_session.commit.call_count >= 1

            # Verify layout was set on the dashboard object
            created_dashboard = mock_dashboard_cls.return_value
            position_json = json.loads(created_dashboard.position_json)
            assert "ROOT_ID" in position_json
            assert "GRID_ID" in position_json
            assert "DASHBOARD_VERSION_KEY" in position_json
            assert position_json["DASHBOARD_VERSION_KEY"] == "v2"

            assert position_json["ROOT_ID"]["children"] == ["GRID_ID"]

            grid_children = position_json["GRID_ID"]["children"]
            assert len(grid_children) == 3

            for row_id in grid_children:
                assert row_id.startswith("ROW-")

            for chart_id in chart_ids:
                chart_key = f"CHART-{chart_id}"

                assert chart_key in position_json
                chart_data = position_json[chart_key]
                assert chart_data["type"] == "CHART"
                assert "meta" in chart_data
                assert chart_data["meta"]["chartId"] == chart_id
                assert chart_data["meta"]["width"] == 4

                chart_parents = chart_data["parents"]
                column_key = chart_parents[-1]
                assert column_key.startswith("COLUMN-")
                assert column_key in position_json
                column_data = position_json[column_key]
                assert column_data["type"] == "COLUMN"
                assert chart_key in column_data["children"]

                column_parents = column_data["parents"]
                row_key = column_parents[-1]
                assert row_key.startswith("ROW-")
                assert row_key in position_json
                row_data = position_json[row_key]
                assert row_data["type"] == "ROW"
                assert column_key in row_data["children"]

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_creation_failure(
        self, mock_db_session, mock_dashboard_cls, mcp_server
    ):
        """Test error handling when dashboard creation fails."""
        from sqlalchemy.exc import SQLAlchemyError

        mock_query = Mock()
        mock_filter = Mock()
        mock_query.options.return_value = mock_query
        mock_query.filter.return_value = mock_filter
        mock_query.filter_by.return_value = mock_filter
        mock_filter.order_by.return_value = mock_filter
        mock_filter.all.return_value = [_mock_chart(id=1)]
        mock_filter.first.return_value = Mock(
            id=1,
            username="admin",
            first_name="Admin",
            last_name="User",
            email="admin@example.com",
            active=True,
        )
        mock_db_session.query.return_value = mock_query
        mock_db_session.commit.side_effect = SQLAlchemyError("Creation failed")

        mock_dashboard_cls.return_value = _mock_dashboard(id=99)

        request = {"chart_ids": [1], "dashboard_title": "Failed Dashboard"}

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is not None
            assert "Failed to create dashboard" in result.structured_content["error"]
            assert result.structured_content["dashboard"] is None
            # rollback called by tool + event_logger error handling
            assert mock_db_session.rollback.call_count >= 1

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_duplicate_slug_returns_actionable_error(
        self,
        mock_db_session,
        mock_dashboard_cls,
        mcp_server,
    ) -> None:
        """When the supplied slug collides with an existing dashboard,
        ``commit()`` raises ``IntegrityError``. The tool catches it,
        recognises the slug-uniqueness violation, and returns a
        structured error naming the offending slug so the LLM can
        propose a different one — instead of the generic
        "internal error" message used for other DB failures."""
        from sqlalchemy.exc import IntegrityError

        mock_query = Mock()
        mock_filter = Mock()
        mock_query.options.return_value = mock_query
        mock_query.filter.return_value = mock_filter
        mock_query.filter_by.return_value = mock_filter
        mock_filter.order_by.return_value = mock_filter
        mock_filter.all.return_value = [_mock_chart(id=1)]
        mock_filter.first.return_value = Mock(
            id=1,
            username="admin",
            first_name="Admin",
            last_name="User",
            email="admin@example.com",
            active=True,
        )
        mock_db_session.query.return_value = mock_query
        # Postgres-shaped IntegrityError naming the slug constraint.
        mock_db_session.commit.side_effect = IntegrityError(
            statement="INSERT INTO dashboards ...",
            params={},
            orig=Exception(
                "duplicate key value violates unique constraint "
                '"dashboards_slug_key"\n'
                "DETAIL:  Key (slug)=(my-slug) already exists."
            ),
        )
        mock_dashboard_cls.return_value = _mock_dashboard(id=100)

        request = {
            "chart_ids": [1],
            "dashboard_title": "Q4 Review",
            "slug": "my-slug",
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            err = result.structured_content["error"]
            assert err is not None
            assert "my-slug" in err
            assert "already in use" in err
            assert "different slug" in err or "Choose a different" in err
            assert "dashboards_slug_key" not in err
            assert "DETAIL" not in err
            assert result.structured_content["dashboard"] is None
            assert mock_db_session.rollback.call_count >= 1

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_integrity_error_unrelated_to_slug(
        self,
        mock_db_session,
        mock_dashboard_cls,
        mcp_server,
    ) -> None:
        """An IntegrityError that is NOT about the slug (e.g. an FK
        violation on chart_id) gets the generic constraint message
        rather than the slug-specific one — slug detection must not
        match every IntegrityError indiscriminately."""
        from sqlalchemy.exc import IntegrityError

        mock_query = Mock()
        mock_filter = Mock()
        mock_query.options.return_value = mock_query
        mock_query.filter.return_value = mock_filter
        mock_query.filter_by.return_value = mock_filter
        mock_filter.order_by.return_value = mock_filter
        mock_filter.all.return_value = [_mock_chart(id=1)]
        mock_filter.first.return_value = Mock(
            id=1,
            username="admin",
            first_name="Admin",
            last_name="User",
            email="admin@example.com",
            active=True,
        )
        mock_db_session.query.return_value = mock_query
        mock_db_session.commit.side_effect = IntegrityError(
            statement="INSERT INTO dashboard_slices ...",
            params={},
            orig=Exception(
                'violates foreign key constraint "dashboard_slices_slice_id_fkey"'
            ),
        )
        mock_dashboard_cls.return_value = _mock_dashboard(id=101)

        # No slug → the slug-detection branch must not match.
        request = {"chart_ids": [1], "dashboard_title": "No Slug Dashboard"}

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            err = result.structured_content["error"]
            assert err is not None
            assert "constraint" in err
            assert "slug" not in err.lower()
            assert "dashboard_slices_slice_id_fkey" not in err
            assert "INSERT INTO" not in err

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_minimal_request(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        """Test dashboard generation with minimal required parameters."""
        charts = [_mock_chart(id=3)]
        mock_dashboard = _mock_dashboard(id=40, title="Minimal Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, mock_dashboard
        )

        request = {
            "chart_ids": [3],
            "dashboard_title": "Minimal Dashboard",
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            assert (
                result.structured_content["dashboard"]["dashboard_title"]
                == "Minimal Dashboard"
            )

            # Verify dashboard was created with default published=False
            created = mock_dashboard_cls.return_value
            assert created.published is False

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_explicit_published(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        """Test dashboard generation with published explicitly set to True."""
        charts = [_mock_chart(id=3)]
        mock_dashboard = _mock_dashboard(id=41, title="Published Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, mock_dashboard
        )

        request = {
            "chart_ids": [3],
            "dashboard_title": "Published Dashboard",
            "published": True,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            created = mock_dashboard_cls.return_value
            assert created.published is True

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_auto_title_from_charts(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        """Test that omitting dashboard_title generates a title from chart names."""
        charts = [
            _mock_chart(id=1, slice_name="Sales Revenue"),
            _mock_chart(id=2, slice_name="Customer Count"),
        ]
        mock_dashboard = _mock_dashboard(id=50, title="Sales Revenue & Customer Count")
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, mock_dashboard
        )

        # No dashboard_title provided
        request = {"chart_ids": [1, 2]}

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None

            # Verify auto-generated title was set on dashboard
            created = mock_dashboard_cls.return_value
            assert created.dashboard_title == "Sales Revenue & Customer Count"

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("blank_title", ["", " ", "\t\n"])
    async def test_generate_dashboard_blank_title_auto_generated(
        self,
        mock_db_session: Mock,
        mock_find_by_id: Mock,
        mock_dashboard_cls: Mock,
        mcp_server: FastMCP,
        blank_title: str,
    ) -> None:
        """Blank titles use the same chart-derived title as an omitted title."""
        charts = [_mock_chart(id=1, slice_name="Sales Revenue")]
        mock_dashboard = _mock_dashboard(id=60, title="Sales Revenue")
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, mock_dashboard
        )

        request = {"chart_ids": [1], "dashboard_title": blank_title}

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None

            created = mock_dashboard_cls.return_value
            assert created.dashboard_title == "Sales Revenue"
            assert (
                result.structured_content["dashboard"]["dashboard_title"]
                == "Sales Revenue"
            )

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_position_json_override(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_dashboard_cls,
        mcp_server,
    ) -> None:
        """An explicit ``position_json`` replaces the auto-generated layout
        in full — the tool uses the caller's structure (children, meta) as
        given rather than calling the layout-builder helper, but rebuilds
        every component's ``parents`` as the full ancestor chain from
        ``ROOT_ID`` rather than persisting the caller's ``parents`` (here,
        omitted entirely) verbatim."""
        from superset.utils import json

        charts = [_mock_chart(id=1, slice_name="Sales")]
        mock_dashboard = _mock_dashboard(id=70, title="Custom Layout Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session,
            mock_find_by_id,
            mock_dashboard_cls,
            charts,
            mock_dashboard,
        )

        custom_layout = {
            "ROOT_ID": {"type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"type": "GRID", "children": ["ROW-custom"]},
            "ROW-custom": {
                "type": "ROW",
                "children": ["CHART-1"],
                "meta": {"background": "BACKGROUND_TRANSPARENT"},
            },
            "CHART-1": {
                "type": "CHART",
                "children": [],
                "meta": {"chartId": 1, "width": 12, "height": 100},
            },
        }
        request = {
            "chart_ids": [1],
            "dashboard_title": "Custom Layout Dashboard",
            "position_json": custom_layout,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            created = mock_dashboard_cls.return_value
            # position_json on the model is a JSON string; round-trip it
            # and verify the caller's layout — not the auto-generated 2-col
            # grid — was written.
            stored = json.loads(created.position_json)
            # The auto-generated layout's HEADER/ROW ids wouldn't match
            # `ROW-custom`; this sanity-check guards against regressions
            # where the override silently merges with the default.
            assert "ROW-custom" in stored
            # children/meta pass through unchanged; only `parents` is
            # (re)computed from the children edges.
            assert stored["ROW-custom"]["children"] == ["CHART-1"]
            assert stored["ROW-custom"]["meta"] == {
                "background": "BACKGROUND_TRANSPARENT"
            }
            assert stored["CHART-1"]["meta"] == {
                "chartId": 1,
                "width": 12,
                "height": 100,
            }
            assert "parents" not in stored["ROOT_ID"]
            assert stored["GRID_ID"]["parents"] == ["ROOT_ID"]
            assert stored["ROW-custom"]["parents"] == ["ROOT_ID", "GRID_ID"]
            assert stored["CHART-1"]["parents"] == [
                "ROOT_ID",
                "GRID_ID",
                "ROW-custom",
            ]

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_position_json_override_repairs_truncated_tabs(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_dashboard_cls,
        mcp_server,
    ) -> None:
        """A caller-supplied TABS layout whose ``parents`` hold only the
        immediate parent (the shape a dashboard export can carry) is persisted
        with full ancestor chains from ``ROOT_ID``, so
        ``superset.dashboards.filter_scope`` derives non-empty
        ``chartsInScope`` for a dashboard-wide native filter on read."""
        from superset.utils import json

        charts = [_mock_chart(id=1436, slice_name="Out of production")]
        mock_dashboard = _mock_dashboard(id=71, title="Tabbed Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session,
            mock_find_by_id,
            mock_dashboard_cls,
            charts,
            mock_dashboard,
        )

        # Each node's `parents` is truncated to only its immediate parent
        # instead of the full ROOT_ID-rooted chain.
        truncated_layout = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {"type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {
                "type": "GRID",
                "children": ["TABS-lthree"],
                "parents": ["ROOT_ID"],
            },
            "TABS-lthree": {
                "type": "TABS",
                "children": ["TAB-out-quarter"],
                "meta": {},
                "parents": ["GRID_ID"],
            },
            "TAB-out-quarter": {
                "type": "TAB",
                "children": ["ROW-out-prod"],
                "meta": {"text": "Q4"},
                "parents": ["TABS-lthree"],
            },
            "ROW-out-prod": {
                "type": "ROW",
                "children": ["CHART-1436"],
                "meta": {},
                "parents": ["TAB-out-quarter"],
            },
            "CHART-1436": {
                "type": "CHART",
                "children": [],
                "meta": {"chartId": 1436},
                "parents": ["ROW-out-prod"],
            },
        }
        request = {
            "chart_ids": [1436],
            "dashboard_title": "Tabbed Dashboard",
            "position_json": truncated_layout,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            created = mock_dashboard_cls.return_value
            stored = json.loads(created.position_json)
            assert stored["CHART-1436"]["parents"] == [
                "ROOT_ID",
                "GRID_ID",
                "TABS-lthree",
                "TAB-out-quarter",
                "ROW-out-prod",
            ]
            assert stored["ROW-out-prod"]["parents"] == [
                "ROOT_ID",
                "GRID_ID",
                "TABS-lthree",
                "TAB-out-quarter",
            ]

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_position_json_repairs_detached_cycle(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_dashboard_cls,
        mcp_server,
    ) -> None:
        """A caller-supplied layout with a detached COLUMN/ROW cycle is
        repaired like the other write paths: the cycle is dropped and the
        chart trapped in it is reattached under the grid."""
        from superset.utils import json

        charts = [_mock_chart(id=1, slice_name="Sales")]
        mock_dashboard = _mock_dashboard(id=73, title="Detached Cycle")
        _setup_generate_dashboard_mocks(
            mock_db_session,
            mock_find_by_id,
            mock_dashboard_cls,
            charts,
            mock_dashboard,
        )

        layout = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": []},
            "COLUMN-orphan": {
                "id": "COLUMN-orphan",
                "type": "COLUMN",
                "children": ["CHART-1", "ROW-orphan"],
            },
            "ROW-orphan": {
                "id": "ROW-orphan",
                "type": "ROW",
                "children": ["COLUMN-orphan"],
            },
            "CHART-1": {
                "id": "CHART-1",
                "type": "CHART",
                "children": [],
                "meta": {"chartId": 1},
            },
        }
        request = {
            "chart_ids": [1],
            "dashboard_title": "Detached Cycle",
            "position_json": layout,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            stored = json.loads(mock_dashboard_cls.return_value.position_json)
            assert "COLUMN-orphan" not in stored
            assert "ROW-orphan" not in stored
            [new_row_id] = stored["GRID_ID"]["children"]
            assert stored["CHART-1"]["parents"] == ["ROOT_ID", "GRID_ID", new_row_id]

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_position_json_root_children_not_a_list(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_dashboard_cls,
        mcp_server,
    ) -> None:
        """``generate_dashboard`` has no layout pre-flight, so a caller can
        hand it a ``ROOT_ID`` whose ``children`` is not a list. The rebuild
        skips the malformed entry instead of raising, leaving the rest of the
        layout untouched."""
        from superset.utils import json

        charts = [_mock_chart(id=1436, slice_name="Out of production")]
        mock_dashboard = _mock_dashboard(id=72, title="Malformed Root")
        _setup_generate_dashboard_mocks(
            mock_db_session,
            mock_find_by_id,
            mock_dashboard_cls,
            charts,
            mock_dashboard,
        )

        malformed_layout = {
            "DASHBOARD_VERSION_KEY": "v2",
            # `children` is an int rather than a list of component ids.
            "ROOT_ID": {"type": "ROOT", "children": 1},
            "GRID_ID": {
                "type": "GRID",
                "children": ["CHART-1436"],
                "parents": ["ROOT_ID"],
            },
            "CHART-1436": {
                "type": "CHART",
                "children": [],
                "meta": {"chartId": 1436},
                "parents": ["GRID_ID"],
            },
        }
        request = {
            "chart_ids": [1436],
            "dashboard_title": "Malformed Root",
            "position_json": malformed_layout,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            created = mock_dashboard_cls.return_value
            stored = json.loads(created.position_json)
            # Nothing is reachable from a malformed root, so every component
            # keeps the `parents` it came in with.
            assert stored["ROOT_ID"]["children"] == 1
            assert stored["GRID_ID"]["parents"] == ["ROOT_ID"]
            assert stored["CHART-1436"]["parents"] == ["GRID_ID"]

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_json_metadata_overrides_shallow_merged(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_dashboard_cls,
        mcp_server,
    ) -> None:
        """``json_metadata_overrides`` is shallow-merged on top of the
        defaults: caller-supplied keys win, defaults for keys the caller
        didn't touch survive."""
        from superset.utils import json

        charts = [_mock_chart(id=1, slice_name="Sales")]
        mock_dashboard = _mock_dashboard(id=71, title="Themed Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session,
            mock_find_by_id,
            mock_dashboard_cls,
            charts,
            mock_dashboard,
        )

        overrides = {
            "label_colors": {"Electronics": "#4C78A8"},
            "cross_filters_enabled": True,
        }
        request = {
            "chart_ids": [1],
            "dashboard_title": "Themed Dashboard",
            "json_metadata_overrides": overrides,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            created = mock_dashboard_cls.return_value
            merged = json.loads(created.json_metadata)
            # Caller overrides land verbatim
            assert merged["label_colors"] == {"Electronics": "#4C78A8"}
            assert merged["cross_filters_enabled"] is True
            # Defaults for keys the caller did NOT supply must still be
            # present — this is what makes it a *shallow merge* rather
            # than a full replace.
            assert "timed_refresh_immune_slices" in merged
            assert "refresh_frequency" in merged

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_refuses_looser_time_range_limits(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_dashboard_cls,
        mcp_server,
        app_context,
    ) -> None:
        """Time range limits in ``json_metadata_overrides`` get the dashboard
        create check: looser than the global ones, nothing is written."""
        from flask import current_app

        charts = [_mock_chart(id=1, slice_name="Sales")]
        mock_dashboard = _mock_dashboard(id=71, title="Limited Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session,
            mock_find_by_id,
            mock_dashboard_cls,
            charts,
            mock_dashboard,
        )
        rule = {"quantity": 12, "time_grain": "P1W"}
        policy = {
            "schema_version": 1,
            "max_span": rule,
            "max_look_back": None,
            "max_look_forward": None,
        }
        request = {
            "chart_ids": [1],
            "dashboard_title": "Limited Dashboard",
            "json_metadata_overrides": {
                "time_range_limits": {
                    **policy,
                    "max_span": {"quantity": 13, "time_grain": "P1W"},
                }
            },
        }
        with (
            patch_limits_flag(),
            patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": policy}),
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "generate_dashboard", {"request": request}
                )

        assert (
            "Dashboard maximum span must be 12 weeks or less."
            in (result.structured_content["error"])
        )
        assert result.structured_content["dashboard"] is None
        mock_dashboard_cls.assert_not_called()
        mock_db_session.add.assert_not_called()

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_slug_and_css_applied(
        self,
        mock_db_session,
        mock_find_by_id,
        mock_dashboard_cls,
        mcp_server,
    ) -> None:
        """Both ``slug`` and ``css`` land on the created dashboard model
        when supplied. Verifying via the model directly — not just the
        response — confirms the tool wrote the fields, not merely echoed
        them back."""
        charts = [_mock_chart(id=1, slice_name="Sales")]
        mock_dashboard = _mock_dashboard(id=72, title="Branded Dashboard")
        _setup_generate_dashboard_mocks(
            mock_db_session,
            mock_find_by_id,
            mock_dashboard_cls,
            charts,
            mock_dashboard,
        )

        css_value = ".header-controls { display: none; }"
        request = {
            "chart_ids": [1],
            "dashboard_title": "Branded Dashboard",
            "slug": "branded-q4",
            "css": css_value,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            created = mock_dashboard_cls.return_value
            assert created.slug == "branded-q4"
            assert created.css == css_value


class TestAddChartToExistingDashboard:
    """Tests for add_chart_to_existing_dashboard MCP tool."""

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_to_dashboard_basic(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """Test adding a chart to an existing dashboard."""
        mock_dashboard = _mock_dashboard(id=1, title="Existing Dashboard")
        mock_dashboard.slices = [_mock_chart(id=10), _mock_chart(id=20)]
        mock_dashboard.position_json = json.dumps(
            {
                "ROOT_ID": {
                    "children": ["GRID_ID"],
                    "id": "ROOT_ID",
                    "type": "ROOT",
                },
                "GRID_ID": {
                    "children": ["ROW-abc123"],
                    "id": "GRID_ID",
                    "parents": ["ROOT_ID"],
                    "type": "GRID",
                },
                "ROW-abc123": {
                    "children": ["CHART-10", "CHART-20"],
                    "id": "ROW-abc123",
                    "meta": {"background": "BACKGROUND_TRANSPARENT"},
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "type": "ROW",
                },
                "CHART-10": {
                    "id": "CHART-10",
                    "type": "CHART",
                    "parents": ["ROOT_ID", "GRID_ID", "ROW-abc123"],
                },
                "CHART-20": {
                    "id": "CHART-20",
                    "type": "CHART",
                    "parents": ["ROOT_ID", "GRID_ID", "ROW-abc123"],
                },
                "DASHBOARD_VERSION_KEY": "v2",
            }
        )
        updated_dashboard = _mock_dashboard(id=1, title="Existing Dashboard")
        updated_dashboard.slices = [
            _mock_chart(id=10),
            _mock_chart(id=20),
            _mock_chart(id=30),
        ]
        # First call: initial validation returns original dashboard
        # Second call: re-fetch after update returns updated dashboard
        mock_find_dashboard.side_effect = [mock_dashboard, updated_dashboard]

        mock_chart = _mock_chart(id=30, slice_name="New Chart")
        mock_db_session.get.return_value = mock_chart

        mock_update_command.return_value.run.return_value = updated_dashboard

        request = {"dashboard_id": 1, "chart_id": 30}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is None
            assert result.structured_content["dashboard"] is not None
            assert result.structured_content["dashboard"]["chart_count"] == 3
            assert result.structured_content["position"] is not None
            assert "row" in result.structured_content["position"]
            assert "chart_key" in result.structured_content["position"]
            row_key = result.structured_content["position"]["row_key"]
            assert row_key.startswith("ROW-")
            assert result.structured_content["dashboard_url"].endswith("/dashboard/1/")
            assert (
                "/superset/superset/dashboard/"
                not in result.structured_content["dashboard_url"]
            )

            call_args = mock_update_command.call_args[0][1]
            layout = json.loads(call_args["position_json"])
            assert "CHART-30" in layout
            chart_data = layout["CHART-30"]
            assert chart_data["type"] == "CHART"
            chart_parents = chart_data["parents"]
            column_key = chart_parents[-1]
            assert column_key.startswith("COLUMN-")
            assert column_key in layout
            assert layout[column_key]["type"] == "COLUMN"

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_restricted_user_redacts_chart_datasource_name(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        mock_dashboard = _mock_dashboard(id=1, title="Existing Dashboard")
        mock_dashboard.slices = []
        mock_dashboard.position_json = "{}"

        chart = _mock_chart(id=30, slice_name="New Chart")
        chart.datasource_name = "Vehicle Sales"
        mock_db_session.get.return_value = chart

        updated_dashboard = _mock_dashboard(id=1, title="Existing Dashboard")
        updated_dashboard.slices = [chart]
        mock_update_command.return_value.run.return_value = updated_dashboard
        mock_find_dashboard.side_effect = [mock_dashboard, updated_dashboard]

        request = {"dashboard_id": 1, "chart_id": 30}

        with patch.object(
            add_chart_to_existing_dashboard_module,
            "user_can_view_data_model_metadata",
            return_value=False,
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "add_chart_to_existing_dashboard", {"request": request}
                )

        assert result.structured_content["error"] is None
        assert (
            result.structured_content["dashboard"]["charts"][0]["datasource_name"]
            is None
        )

    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @pytest.mark.asyncio
    async def test_add_chart_dashboard_not_found(self, mock_find_dashboard, mcp_server):
        """Test error when dashboard doesn't exist."""
        mock_find_dashboard.return_value = None
        request = {"dashboard_id": 999, "chart_id": 1}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )
            assert result.structured_content["error"] is not None
            assert (
                "Dashboard with ID 999 not found" in result.structured_content["error"]
            )

    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_chart_not_found(
        self, mock_db_session, mock_find_dashboard, mcp_server
    ):
        """Test error when chart doesn't exist."""
        mock_find_dashboard.return_value = _mock_dashboard()
        mock_db_session.get.return_value = None
        request = {"dashboard_id": 1, "chart_id": 999}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )
            assert result.structured_content["error"] is not None
            assert "Chart with ID 999 not found" in result.structured_content["error"]

    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_dataset_not_accessible(
        self, mock_db_session, mock_find_dashboard, mcp_server
    ):
        """Test error when chart's dataset is not accessible."""
        mock_find_dashboard.return_value = _mock_dashboard()
        mock_chart = _mock_chart(id=7)
        mock_db_session.get.return_value = mock_chart

        # Override autouse fixture: chart 7 has inaccessible dataset
        with patch(
            "superset.mcp_service.auth.check_chart_data_access",
            return_value=DatasetValidationResult(
                is_valid=False,
                dataset_id=10,
                dataset_name="restricted_dataset",
                warnings=[],
                error=(
                    "Access denied to dataset 'restricted_dataset' "
                    "(ID: 10). You do not have permission to view "
                    "this dataset."
                ),
            ),
        ):
            request = {"dashboard_id": 1, "chart_id": 7}

            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "add_chart_to_existing_dashboard", {"request": request}
                )
                assert result.structured_content["error"] is not None
                assert "not accessible" in result.structured_content["error"]
                assert "7" in result.structured_content["error"]
                assert result.structured_content["dashboard"] is None

    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_already_in_dashboard(
        self, mock_db_session, mock_find_dashboard, mcp_server
    ):
        """Test error when chart is already in dashboard."""
        mock_dashboard = _mock_dashboard()
        mock_dashboard.slices = [_mock_chart(id=5)]
        mock_find_dashboard.return_value = mock_dashboard
        mock_db_session.get.return_value = _mock_chart(id=5)
        request = {"dashboard_id": 1, "chart_id": 5}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )
            assert result.structured_content["error"] is not None
            assert (
                "Chart 5 is already in dashboard 1"
                in result.structured_content["error"]
            )

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_empty_dashboard(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """Test adding chart to dashboard with no existing layout."""
        mock_dashboard = _mock_dashboard(id=2)
        mock_dashboard.slices = []
        mock_dashboard.position_json = "{}"
        mock_find_dashboard.return_value = mock_dashboard

        mock_chart = _mock_chart(id=15)
        mock_db_session.get.return_value = mock_chart

        updated_dashboard = _mock_dashboard(id=2)
        updated_dashboard.slices = [_mock_chart(id=15)]
        mock_update_command.return_value.run.return_value = updated_dashboard

        request = {"dashboard_id": 2, "chart_id": 15}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is None
            assert "row" in result.structured_content["position"]
            row_key = result.structured_content["position"]["row"]
            assert isinstance(row_key, str)
            assert row_key.startswith("ROW-")

            call_args = mock_update_command.call_args[0][1]
            layout = json.loads(call_args["position_json"])
            assert "ROOT_ID" in layout
            assert "GRID_ID" in layout
            assert "CHART-15" in layout

            assert row_key in layout
            row_data = layout[row_key]
            assert row_data["type"] == "ROW"
            assert len(row_data["children"]) == 1

            column_key = row_data["children"][0]
            assert column_key.startswith("COLUMN-")
            assert column_key in layout
            column_data = layout[column_key]
            assert column_data["type"] == "COLUMN"
            assert "CHART-15" in column_data["children"]

            # Verify ROOT_ID is in parents chain even for empty layouts
            chart_parents = layout["CHART-15"]["parents"]
            assert "ROOT_ID" in chart_parents
            assert "GRID_ID" in chart_parents

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_to_tabbed_dashboard(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """Test adding chart to a dashboard that uses tabs."""
        mock_dashboard = _mock_dashboard(id=3, title="Tabbed Dashboard")
        mock_dashboard.slices = [_mock_chart(id=10)]
        mock_dashboard.position_json = json.dumps(
            {
                "ROOT_ID": {
                    "children": ["GRID_ID"],
                    "id": "ROOT_ID",
                    "type": "ROOT",
                },
                "GRID_ID": {
                    "children": ["TABS-abc123"],
                    "id": "GRID_ID",
                    "parents": ["ROOT_ID"],
                    "type": "GRID",
                },
                "TABS-abc123": {
                    "children": ["TAB-tab1", "TAB-tab2"],
                    "id": "TABS-abc123",
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "type": "TABS",
                },
                "TAB-tab1": {
                    "children": ["ROW-existing"],
                    "id": "TAB-tab1",
                    "meta": {"text": "Tab 1"},
                    "parents": ["ROOT_ID", "GRID_ID", "TABS-abc123"],
                    "type": "TAB",
                },
                "TAB-tab2": {
                    "children": [],
                    "id": "TAB-tab2",
                    "meta": {"text": "Tab 2"},
                    "parents": ["ROOT_ID", "GRID_ID", "TABS-abc123"],
                    "type": "TAB",
                },
                "ROW-existing": {
                    "children": ["CHART-10"],
                    "id": "ROW-existing",
                    "meta": {"background": "BACKGROUND_TRANSPARENT"},
                    "parents": ["ROOT_ID", "GRID_ID", "TABS-abc123", "TAB-tab1"],
                    "type": "ROW",
                },
                "CHART-10": {
                    "id": "CHART-10",
                    "type": "CHART",
                    "parents": [
                        "ROOT_ID",
                        "GRID_ID",
                        "TABS-abc123",
                        "TAB-tab1",
                        "ROW-existing",
                    ],
                },
                "DASHBOARD_VERSION_KEY": "v2",
            }
        )
        mock_chart = _mock_chart(id=25, slice_name="Tab Chart")
        mock_db_session.get.return_value = mock_chart

        updated_dashboard = _mock_dashboard(id=3, title="Tabbed Dashboard")
        updated_dashboard.slices = [_mock_chart(id=10), _mock_chart(id=25)]
        mock_update_command.return_value.run.return_value = updated_dashboard

        # side_effect: first call returns initial dashboard (validation),
        # second call returns updated dashboard (re-fetch after update)
        mock_find_dashboard.side_effect = [mock_dashboard, updated_dashboard]

        request = {"dashboard_id": 3, "chart_id": 25}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is None

            call_args = mock_update_command.call_args[0][1]
            layout = json.loads(call_args["position_json"])

            row_key = result.structured_content["position"]["row_key"]
            assert row_key in layout
            assert row_key in layout["TAB-tab1"]["children"]
            assert layout["GRID_ID"]["children"] == ["TABS-abc123"]

            row_data = layout[row_key]
            assert row_data["type"] == "ROW"
            column_key = row_data["children"][0]
            assert layout[column_key]["type"] == "COLUMN"
            assert "CHART-25" in layout[column_key]["children"]

            chart_parents = layout["CHART-25"]["parents"]
            assert "TABS-abc123" in chart_parents
            assert "TAB-tab1" in chart_parents

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_to_specific_tab_by_name(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """Test adding chart to a specific tab using target_tab name."""
        mock_dashboard = _mock_dashboard(id=3, title="Tabbed Dashboard")
        mock_dashboard.slices = [_mock_chart(id=10)]
        mock_dashboard.position_json = json.dumps(
            {
                "ROOT_ID": {
                    "children": ["GRID_ID"],
                    "id": "ROOT_ID",
                    "type": "ROOT",
                },
                "GRID_ID": {
                    "children": ["TABS-abc123"],
                    "id": "GRID_ID",
                    "parents": ["ROOT_ID"],
                    "type": "GRID",
                },
                "TABS-abc123": {
                    "children": ["TAB-tab1", "TAB-tab2"],
                    "id": "TABS-abc123",
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "type": "TABS",
                },
                "TAB-tab1": {
                    "children": ["ROW-existing"],
                    "id": "TAB-tab1",
                    "meta": {"text": "Activity Metrics"},
                    "parents": ["ROOT_ID", "GRID_ID", "TABS-abc123"],
                    "type": "TAB",
                },
                "TAB-tab2": {
                    "children": [],
                    "id": "TAB-tab2",
                    "meta": {"text": "Customers"},
                    "parents": ["ROOT_ID", "GRID_ID", "TABS-abc123"],
                    "type": "TAB",
                },
                "ROW-existing": {
                    "children": ["CHART-10"],
                    "id": "ROW-existing",
                    "meta": {"background": "BACKGROUND_TRANSPARENT"},
                    "parents": ["ROOT_ID", "GRID_ID", "TABS-abc123", "TAB-tab1"],
                    "type": "ROW",
                },
                "CHART-10": {
                    "id": "CHART-10",
                    "type": "CHART",
                    "parents": [
                        "ROOT_ID",
                        "GRID_ID",
                        "TABS-abc123",
                        "TAB-tab1",
                        "ROW-existing",
                    ],
                },
                "DASHBOARD_VERSION_KEY": "v2",
            }
        )
        mock_chart = _mock_chart(id=30, slice_name="Customer Chart")
        mock_db_session.get.return_value = mock_chart

        updated_dashboard = _mock_dashboard(id=3, title="Tabbed Dashboard")
        updated_dashboard.slices = [_mock_chart(id=10), _mock_chart(id=30)]
        mock_update_command.return_value.run.return_value = updated_dashboard

        # side_effect: first call returns initial dashboard (validation),
        # second call returns updated dashboard (re-fetch after update)
        mock_find_dashboard.side_effect = [mock_dashboard, updated_dashboard]

        request = {"dashboard_id": 3, "chart_id": 30, "target_tab": "Customers"}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is None

            call_args = mock_update_command.call_args[0][1]
            layout = json.loads(call_args["position_json"])

            row_key = result.structured_content["position"]["row_key"]
            assert row_key in layout

            # Chart should be in TAB-tab2 (Customers), NOT TAB-tab1
            assert row_key in layout["TAB-tab2"]["children"]
            assert row_key not in layout["TAB-tab1"]["children"]

            # GRID_ID should still only have TABS, not the new row
            assert layout["GRID_ID"]["children"] == ["TABS-abc123"]

            # Verify correct parent chain includes TAB-tab2
            chart_parents = layout["CHART-30"]["parents"]
            assert "TABS-abc123" in chart_parents
            assert "TAB-tab2" in chart_parents
            assert "TAB-tab1" not in chart_parents

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_target_tab_not_found(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ) -> None:
        """target_tab specified but no matching tab → descriptive error listing
        available tabs, not a silent fallback to the first tab."""
        mock_dashboard = _mock_dashboard(id=3, title="Tabbed Dashboard")
        mock_dashboard.slices = [_mock_chart(id=10)]
        mock_dashboard.position_json = json.dumps(
            {
                "ROOT_ID": {"children": ["GRID_ID"], "id": "ROOT_ID", "type": "ROOT"},
                "GRID_ID": {
                    "children": ["TABS-abc123"],
                    "id": "GRID_ID",
                    "parents": ["ROOT_ID"],
                    "type": "GRID",
                },
                "TABS-abc123": {
                    "children": ["TAB-tab1", "TAB-tab2"],
                    "id": "TABS-abc123",
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "type": "TABS",
                },
                "TAB-tab1": {
                    "children": [],
                    "id": "TAB-tab1",
                    "meta": {"text": "Overview"},
                    "parents": ["ROOT_ID", "GRID_ID", "TABS-abc123"],
                    "type": "TAB",
                },
                "TAB-tab2": {
                    "children": [],
                    "id": "TAB-tab2",
                    "meta": {"text": "Details"},
                    "parents": ["ROOT_ID", "GRID_ID", "TABS-abc123"],
                    "type": "TAB",
                },
                "DASHBOARD_VERSION_KEY": "v2",
            }
        )
        mock_chart = _mock_chart(id=30)
        mock_db_session.get.return_value = mock_chart
        mock_find_dashboard.return_value = mock_dashboard

        request = {"dashboard_id": 3, "chart_id": 30, "target_tab": "Nonexistent Tab"}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is not None
            error = result.structured_content["error"]
            assert "Nonexistent Tab" in error
            assert "not found" in error
            # Available tabs listed with both label and component ID
            assert "Overview" in error
            assert "Details" in error
            assert "TAB-tab1" in error
            assert "TAB-tab2" in error
            # No layout mutation should have been persisted
            mock_update_command.assert_not_called()

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_target_tab_on_non_tabbed_dashboard(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ) -> None:
        """target_tab on a dashboard with no tabs → descriptive error."""
        mock_dashboard = _mock_dashboard(id=5, title="Flat Dashboard")
        mock_dashboard.slices = []
        mock_dashboard.position_json = json.dumps(
            {
                "ROOT_ID": {"children": ["GRID_ID"], "id": "ROOT_ID", "type": "ROOT"},
                "GRID_ID": {
                    "children": [],
                    "id": "GRID_ID",
                    "parents": ["ROOT_ID"],
                    "type": "GRID",
                },
                "DASHBOARD_VERSION_KEY": "v2",
            }
        )
        mock_chart = _mock_chart(id=99)
        mock_db_session.get.return_value = mock_chart
        mock_find_dashboard.return_value = mock_dashboard

        request = {"dashboard_id": 5, "chart_id": 99, "target_tab": "Sales"}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is not None
            error = result.structured_content["error"]
            assert "no tabs" in error.lower()
            assert "target_tab" in error
            # No layout mutation should have been persisted
            mock_update_command.assert_not_called()

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_to_tabbed_dashboard_tabs_under_root(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """Test adding chart when TABS are under ROOT_ID (real-world layout).

        Real Superset dashboards place TABS directly under ROOT_ID with an
        empty GRID_ID, unlike test fixtures that place TABS under GRID_ID.
        The tool must NOT inject GRID_ID into ROOT_ID.children alongside
        TABS, as the frontend hides non-TABS content when a TABS container
        is a ROOT_ID child.
        """
        mock_dashboard = _mock_dashboard(id=7, title="COVID Vaccine Dashboard")
        mock_dashboard.slices = [_mock_chart(id=10)]
        mock_dashboard.position_json = json.dumps(
            {
                "ROOT_ID": {
                    "children": ["TABS-wUKya7eQ0Z"],
                    "id": "ROOT_ID",
                    "type": "ROOT",
                },
                "GRID_ID": {
                    "children": [],
                    "id": "GRID_ID",
                    "parents": ["ROOT_ID"],
                    "type": "GRID",
                },
                "TABS-wUKya7eQ0Z": {
                    "children": ["TAB-BCIJF4NvgQ", "TAB-kl2Hkh2IR"],
                    "id": "TABS-wUKya7eQ0Z",
                    "parents": ["ROOT_ID"],
                    "type": "TABS",
                },
                "TAB-BCIJF4NvgQ": {
                    "children": ["ROW-existing"],
                    "id": "TAB-BCIJF4NvgQ",
                    "meta": {"text": "Vaccine Candidates"},
                    "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z"],
                    "type": "TAB",
                },
                "TAB-kl2Hkh2IR": {
                    "children": [],
                    "id": "TAB-kl2Hkh2IR",
                    "meta": {"text": "Doses Administered"},
                    "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z"],
                    "type": "TAB",
                },
                "ROW-existing": {
                    "children": ["CHART-10"],
                    "id": "ROW-existing",
                    "meta": {"background": "BACKGROUND_TRANSPARENT"},
                    "parents": [
                        "ROOT_ID",
                        "TABS-wUKya7eQ0Z",
                        "TAB-BCIJF4NvgQ",
                    ],
                    "type": "ROW",
                },
                "CHART-10": {
                    "id": "CHART-10",
                    "type": "CHART",
                    "parents": [
                        "ROOT_ID",
                        "TABS-wUKya7eQ0Z",
                        "TAB-BCIJF4NvgQ",
                        "ROW-existing",
                    ],
                },
                "DASHBOARD_VERSION_KEY": "v2",
            }
        )
        mock_chart = _mock_chart(id=91, slice_name="Vaccines by Stage")
        mock_db_session.get.return_value = mock_chart

        updated_dashboard = _mock_dashboard(id=7, title="COVID Vaccine Dashboard")
        updated_dashboard.slices = [_mock_chart(id=10), _mock_chart(id=91)]
        mock_update_command.return_value.run.return_value = updated_dashboard

        mock_find_dashboard.side_effect = [mock_dashboard, updated_dashboard]

        request = {"dashboard_id": 7, "chart_id": 91}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is None

            call_args = mock_update_command.call_args[0][1]
            layout = json.loads(call_args["position_json"])

            row_key = result.structured_content["position"]["row_key"]
            assert row_key in layout

            # Chart must be inside the first tab, not GRID_ID
            assert row_key in layout["TAB-BCIJF4NvgQ"]["children"]
            assert row_key not in layout["GRID_ID"]["children"]

            # GRID_ID must NOT be added to ROOT_ID.children alongside TABS
            assert "GRID_ID" not in layout["ROOT_ID"]["children"]
            assert layout["ROOT_ID"]["children"] == ["TABS-wUKya7eQ0Z"]

            # Parent chain must include the tab hierarchy, not GRID_ID
            chart_parents = layout["CHART-91"]["parents"]
            assert "TABS-wUKya7eQ0Z" in chart_parents
            assert "TAB-BCIJF4NvgQ" in chart_parents
            assert "GRID_ID" not in chart_parents

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_dashboard_with_nanoid_rows(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """Test adding chart to dashboard that has nanoid-style ROW IDs."""
        mock_dashboard = _mock_dashboard(id=4, title="Nanoid Dashboard")
        mock_dashboard.slices = [_mock_chart(id=10)]
        mock_dashboard.position_json = json.dumps(
            {
                "ROOT_ID": {
                    "children": ["GRID_ID"],
                    "id": "ROOT_ID",
                    "type": "ROOT",
                },
                "GRID_ID": {
                    "children": ["ROW-46632bc2"],
                    "id": "GRID_ID",
                    "parents": ["ROOT_ID"],
                    "type": "GRID",
                },
                "ROW-46632bc2": {
                    "children": ["CHART-10"],
                    "id": "ROW-46632bc2",
                    "meta": {"background": "BACKGROUND_TRANSPARENT"},
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "type": "ROW",
                },
                "CHART-10": {
                    "id": "CHART-10",
                    "type": "CHART",
                    "parents": ["ROOT_ID", "GRID_ID", "ROW-46632bc2"],
                },
                "DASHBOARD_VERSION_KEY": "v2",
            }
        )
        mock_find_dashboard.return_value = mock_dashboard

        mock_chart = _mock_chart(id=50, slice_name="New Nanoid Chart")
        mock_db_session.get.return_value = mock_chart

        updated_dashboard = _mock_dashboard(id=4, title="Nanoid Dashboard")
        updated_dashboard.slices = [_mock_chart(id=10), _mock_chart(id=50)]
        mock_update_command.return_value.run.return_value = updated_dashboard

        request = {"dashboard_id": 4, "chart_id": 50}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is None

            call_args = mock_update_command.call_args[0][1]
            layout = json.loads(call_args["position_json"])

            row_key = result.structured_content["position"]["row_key"]
            assert row_key != "ROW-46632bc2"
            assert row_key.startswith("ROW-")
            assert row_key in layout


class TestLayoutHelpers:
    """Tests for layout helper functions."""

    def test_generate_id_format(self):
        """Test that _generate_id produces correct format."""
        row_id = generate_id("ROW")
        assert row_id.startswith("ROW-")
        assert len(row_id) == 12

        col_id = generate_id("COLUMN")
        assert col_id.startswith("COLUMN-")
        assert len(col_id) == 15

    def test_generate_id_uniqueness(self):
        """Test that _generate_id produces unique IDs."""
        ids = {generate_id("ROW") for _ in range(100)}
        assert len(ids) == 100

    def test_find_next_row_position_empty_layout(self):
        """Test find_next_row_position with empty layout."""
        result = find_next_row_position({})
        assert isinstance(result, str)
        assert result.startswith("ROW-")

    def test_find_tab_insert_target_no_tabs(self):
        """Test find_tab_insert_target with no tabs."""
        layout = {"GRID_ID": {"children": ["ROW-1"], "type": "GRID"}}
        assert find_tab_insert_target(layout) is None

    def test_find_tab_insert_target_with_tabs(self):
        """Test find_tab_insert_target with tabbed dashboard."""
        layout = {
            "GRID_ID": {"children": ["TABS-main"], "type": "GRID"},
            "TABS-main": {"children": ["TAB-first", "TAB-second"], "type": "TABS"},
            "TAB-first": {"children": [], "type": "TAB"},
            "TAB-second": {"children": [], "type": "TAB"},
        }
        assert find_tab_insert_target(layout) == "TAB-first"

    def test_find_tab_insert_target_by_tab_name(self):
        """Test find_tab_insert_target resolves target_tab by display name."""
        layout = {
            "GRID_ID": {"children": ["TABS-main"], "type": "GRID"},
            "TABS-main": {"children": ["TAB-first", "TAB-second"], "type": "TABS"},
            "TAB-first": {
                "children": [],
                "type": "TAB",
                "meta": {"text": "Activity Metrics"},
            },
            "TAB-second": {
                "children": [],
                "type": "TAB",
                "meta": {"text": "Customers"},
            },
        }
        assert find_tab_insert_target(layout, target_tab="Customers") == "TAB-second"

    def test_find_tab_insert_target_by_tab_id(self):
        """Test find_tab_insert_target resolves target_tab by component ID."""
        layout = {
            "GRID_ID": {"children": ["TABS-main"], "type": "GRID"},
            "TABS-main": {"children": ["TAB-first", "TAB-second"], "type": "TABS"},
            "TAB-first": {
                "children": [],
                "type": "TAB",
                "meta": {"text": "Tab 1"},
            },
            "TAB-second": {
                "children": [],
                "type": "TAB",
                "meta": {"text": "Tab 2"},
            },
        }
        assert find_tab_insert_target(layout, target_tab="TAB-second") == "TAB-second"

    def test_find_tab_insert_target_unmatched_returns_none(self):
        """Test find_tab_insert_target returns None when target_tab doesn't
        match any tab name or ID, so the caller can return a descriptive error."""
        layout = {
            "GRID_ID": {"children": ["TABS-main"], "type": "GRID"},
            "TABS-main": {"children": ["TAB-first", "TAB-second"], "type": "TABS"},
            "TAB-first": {
                "children": [],
                "type": "TAB",
                "meta": {"text": "Tab 1"},
            },
            "TAB-second": {
                "children": [],
                "type": "TAB",
                "meta": {"text": "Tab 2"},
            },
        }
        assert find_tab_insert_target(layout, target_tab="Nonexistent Tab") is None

    def test_find_tab_insert_target_empty_string_returns_none(self) -> None:
        """An empty-string target_tab is treated as specified-but-not-found,
        not as 'no tab requested', so it returns None rather than first tab."""
        layout = {
            "GRID_ID": {"children": ["TABS-main"], "type": "GRID"},
            "TABS-main": {"children": ["TAB-first"], "type": "TABS"},
            "TAB-first": {"children": [], "type": "TAB", "meta": {"text": "Tab 1"}},
        }
        assert find_tab_insert_target(layout, target_tab="") is None

    def test_find_tab_insert_target_tabs_under_root(self) -> None:
        """Test find_tab_insert_target when TABS are under ROOT_ID (real layout)."""
        layout = {
            "ROOT_ID": {"children": ["TABS-xxx"], "type": "ROOT"},
            "GRID_ID": {"children": [], "type": "GRID", "parents": ["ROOT_ID"]},
            "TABS-xxx": {"children": ["TAB-a", "TAB-b"], "type": "TABS"},
            "TAB-a": {"children": [], "type": "TAB", "meta": {"text": "Overview"}},
            "TAB-b": {"children": [], "type": "TAB", "meta": {"text": "Details"}},
        }
        assert find_tab_insert_target(layout) == "TAB-a"

    def test_find_tab_insert_target_tabs_under_root_by_name(self) -> None:
        """Test find_tab_insert_target matches tab name when TABS under ROOT_ID."""
        layout = {
            "ROOT_ID": {"children": ["TABS-xxx"], "type": "ROOT"},
            "GRID_ID": {"children": [], "type": "GRID", "parents": ["ROOT_ID"]},
            "TABS-xxx": {"children": ["TAB-a", "TAB-b"], "type": "TABS"},
            "TAB-a": {"children": [], "type": "TAB", "meta": {"text": "Overview"}},
            "TAB-b": {"children": [], "type": "TAB", "meta": {"text": "Details"}},
        }
        assert find_tab_insert_target(layout, target_tab="Details") == "TAB-b"

    def test_find_tab_insert_target_no_grid(self) -> None:
        """Test find_tab_insert_target with missing GRID_ID."""
        assert find_tab_insert_target({"ROOT_ID": {"type": "ROOT"}}) is None

    def test_collect_available_tab_names_returns_display_names(self) -> None:
        """collect_available_tab_names returns label + component ID for each tab."""
        layout = {
            "GRID_ID": {"children": ["TABS-x"], "type": "GRID"},
            "TABS-x": {"children": ["TAB-a", "TAB-b"], "type": "TABS"},
            "TAB-a": {"children": [], "type": "TAB", "meta": {"text": "Overview"}},
            "TAB-b": {"children": [], "type": "TAB", "meta": {"text": "Details"}},
        }
        names = collect_available_tab_names(layout)
        assert names == ["Overview (TAB-a)", "Details (TAB-b)"]

    def test_collect_available_tab_names_falls_back_to_id(self) -> None:
        """collect_available_tab_names uses component ID only when text is empty."""
        layout = {
            "GRID_ID": {"children": ["TABS-x"], "type": "GRID"},
            "TABS-x": {"children": ["TAB-a"], "type": "TABS"},
            "TAB-a": {"children": [], "type": "TAB", "meta": {}},
        }
        names = collect_available_tab_names(layout)
        assert names == ["TAB-a"]

    def test_collect_available_tab_names_duplicate_names(self) -> None:
        """Duplicate display names are disambiguated by component ID in the entry."""
        layout = {
            "GRID_ID": {"children": ["TABS-x"], "type": "GRID"},
            "TABS-x": {"children": ["TAB-a", "TAB-b"], "type": "TABS"},
            "TAB-a": {"children": [], "type": "TAB", "meta": {"text": "Sales"}},
            "TAB-b": {"children": [], "type": "TAB", "meta": {"text": "Sales"}},
        }
        names = collect_available_tab_names(layout)
        assert names == ["Sales (TAB-a)", "Sales (TAB-b)"]
        assert names[0] != names[1]

    def test_collect_available_tab_names_no_tabs(self) -> None:
        """collect_available_tab_names returns empty list for non-tabbed dashboards."""
        layout = {
            "GRID_ID": {"children": ["ROW-1"], "type": "GRID"},
            "ROW-1": {"children": [], "type": "ROW"},
        }
        assert collect_available_tab_names(layout) == []

    def test_add_chart_to_layout_creates_column(self):
        """Test that _add_chart_to_layout creates ROW > COLUMN > CHART."""
        layout = {
            "GRID_ID": {"children": [], "parents": ["ROOT_ID"], "type": "GRID"},
        }
        chart = Mock()
        chart.slice_name = "Test Chart"
        chart.uuid = "test-uuid"

        chart_key, column_key, row_key = _add_chart_to_layout(
            layout, chart, 42, "ROW-test123", "GRID_ID"
        )

        assert chart_key == "CHART-42"
        assert column_key.startswith("COLUMN-")
        assert row_key == "ROW-test123"

        assert layout[row_key]["type"] == "ROW"
        assert layout[row_key]["children"] == [column_key]
        assert layout[column_key]["type"] == "COLUMN"
        assert layout[column_key]["children"] == [chart_key]
        assert layout[column_key]["meta"]["width"] == 12
        assert layout[chart_key]["type"] == "CHART"
        assert layout[chart_key]["meta"]["width"] == 4
        assert layout[chart_key]["meta"]["chartId"] == 42

    def test_ensure_layout_structure_creates_missing(self):
        """Test ensure_layout_structure creates GRID and ROOT if missing."""
        layout: dict = {}
        ensure_layout_structure(layout, "ROW-test", "GRID_ID")

        assert "ROOT_ID" in layout
        assert "GRID_ID" in layout
        assert "GRID_ID" in layout["ROOT_ID"]["children"]
        assert "ROW-test" in layout["GRID_ID"]["children"]
        assert layout["DASHBOARD_VERSION_KEY"] == "v2"

    def test_ensure_layout_structure_adds_to_tab(self):
        """Test ensure_layout_structure adds row to tab parent."""
        layout = {
            "ROOT_ID": {"children": ["GRID_ID"], "type": "ROOT"},
            "GRID_ID": {
                "children": ["TABS-main"],
                "parents": ["ROOT_ID"],
                "type": "GRID",
            },
            "TAB-first": {"children": ["ROW-existing"], "type": "TAB"},
        }
        ensure_layout_structure(layout, "ROW-new", "TAB-first")

        assert "ROW-new" in layout["TAB-first"]["children"]
        assert "ROW-new" not in layout["GRID_ID"]["children"]

    def test_ensure_layout_structure_tabs_under_root_no_grid_added(self):
        """Test ensure_layout_structure does NOT add GRID_ID to ROOT_ID
        when TABS already exists as a ROOT_ID child.

        Real Superset tabbed dashboards place TABS under ROOT_ID, not
        GRID_ID.  Adding GRID_ID as a sibling of TABS confuses the
        frontend and makes charts invisible.
        """
        layout = {
            "ROOT_ID": {"children": ["TABS-xxx"], "type": "ROOT"},
            "GRID_ID": {"children": [], "type": "GRID", "parents": ["ROOT_ID"]},
            "TABS-xxx": {
                "children": ["TAB-a", "TAB-b"],
                "type": "TABS",
                "parents": ["ROOT_ID"],
            },
            "TAB-a": {
                "children": ["ROW-existing"],
                "type": "TAB",
                "meta": {"text": "Overview"},
                "parents": ["ROOT_ID", "TABS-xxx"],
            },
            "TAB-b": {
                "children": [],
                "type": "TAB",
                "meta": {"text": "Details"},
                "parents": ["ROOT_ID", "TABS-xxx"],
            },
        }
        ensure_layout_structure(layout, "ROW-new", "TAB-a")

        # Row added to the correct tab
        assert "ROW-new" in layout["TAB-a"]["children"]
        # GRID_ID must NOT be injected into ROOT_ID alongside TABS
        assert "GRID_ID" not in layout["ROOT_ID"]["children"]
        assert layout["ROOT_ID"]["children"] == ["TABS-xxx"]

    def test_ensure_layout_structure_no_tabs_adds_grid_to_root(self):
        """Test ensure_layout_structure still adds GRID_ID to ROOT_ID
        when the dashboard has no tabs (non-tabbed dashboard regression check).
        """
        layout = {
            "ROOT_ID": {"children": [], "type": "ROOT"},
            "GRID_ID": {"children": [], "type": "GRID", "parents": ["ROOT_ID"]},
        }
        ensure_layout_structure(layout, "ROW-new", "GRID_ID")

        assert "GRID_ID" in layout["ROOT_ID"]["children"]
        assert "ROW-new" in layout["GRID_ID"]["children"]


class TestGenerateTitleFromCharts:
    """Tests for _generate_title_from_charts helper."""

    def test_empty_list_returns_dashboard(self):
        assert _generate_title_from_charts([]) == "Dashboard"

    def test_single_chart(self):
        charts = [_mock_chart(id=1, slice_name="Revenue")]
        assert _generate_title_from_charts(charts) == "Revenue"

    def test_two_charts_joined_with_ampersand(self):
        charts = [
            _mock_chart(id=1, slice_name="Revenue"),
            _mock_chart(id=2, slice_name="Costs"),
        ]
        assert _generate_title_from_charts(charts) == "Revenue & Costs"

    def test_three_charts_joined_with_commas(self):
        charts = [
            _mock_chart(id=1, slice_name="Revenue"),
            _mock_chart(id=2, slice_name="Costs"),
            _mock_chart(id=3, slice_name="Profit"),
        ]
        assert _generate_title_from_charts(charts) == "Revenue, Costs, Profit"

    def test_four_charts_shows_plus_more(self):
        charts = [_mock_chart(id=i, slice_name=f"Chart {i}") for i in range(1, 5)]
        assert (
            _generate_title_from_charts(charts) == "Chart 1, Chart 2, Chart 3 + 1 more"
        )

    def test_many_charts_shows_plus_more(self):
        charts = [_mock_chart(id=i, slice_name=f"Chart {i}") for i in range(1, 8)]
        assert (
            _generate_title_from_charts(charts) == "Chart 1, Chart 2, Chart 3 + 4 more"
        )

    def test_charts_without_names_returns_dashboard(self):
        chart = Mock()
        chart.slice_name = None
        assert _generate_title_from_charts([chart]) == "Dashboard"

    def test_long_title_is_truncated(self):
        charts = [
            _mock_chart(id=1, slice_name="A" * 100),
            _mock_chart(id=2, slice_name="B" * 100),
        ]
        title = _generate_title_from_charts(charts)
        assert len(title) <= 150
        assert title.endswith("\u2026")


class TestDashboardSerializationEagerLoading:
    """Tests for eager loading fix in dashboard serialization paths."""

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_refetches_via_dao(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        """generate_dashboard re-fetches dashboard via DashboardDAO.find_by_id
        with eager-loaded slice relationships before serialization."""
        charts = [_mock_chart(id=1, slice_name="Refetched Chart")]
        refetched_dashboard = _mock_dashboard(id=10)
        refetched_dashboard.slices = charts

        _setup_generate_dashboard_mocks(
            mock_db_session,
            mock_find_by_id,
            mock_dashboard_cls,
            charts,
            refetched_dashboard,
        )

        request = {"chart_ids": [1]}

        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            assert result.structured_content["error"] is None
            # Verify DashboardDAO.find_by_id was called for re-fetch
            mock_find_by_id.assert_called()

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generate_dashboard_refetch_sqlalchemy_error_rollback(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        """When the DAO re-fetch raises SQLAlchemyError, the session is
        rolled back and a minimal response is returned with only scalar
        attributes (no editors/tags/charts that would trigger lazy-loading)."""
        from sqlalchemy.exc import SQLAlchemyError

        charts = [_mock_chart(id=1, slice_name="Chart 1")]
        dashboard = _mock_dashboard(id=10, title="Rollback Test")
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, dashboard
        )
        # Make the DAO re-fetch raise SQLAlchemyError
        mock_find_by_id.side_effect = SQLAlchemyError("session error")

        request = {"chart_ids": [1], "dashboard_title": "Rollback Test"}
        async with Client(mcp_server) as client:
            result = await client.call_tool("generate_dashboard", {"request": request})

            data = result.structured_content
            assert data["error"] is None
            mock_db_session.rollback.assert_called()
            # Minimal response should have scalar fields
            dash = data["dashboard"]
            assert dash["id"] == 10
            assert dash["dashboard_title"] == "Rollback Test"
            assert data["dashboard_url"].endswith("/dashboard/test-dashboard-10/")
            assert "/superset/superset/dashboard/" not in data["dashboard_url"]
            # Access-list fields should not be returned.
            assert "editors" not in dash
            assert dash["tags"] == []
            assert dash["charts"] == []

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_refetches_dashboard_via_dao(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """add_chart_to_existing_dashboard re-fetches dashboard via
        DashboardDAO.find_by_id with eager-loaded slice relationships."""
        mock_dashboard = _mock_dashboard(id=1)
        mock_dashboard.slices = []
        mock_dashboard.position_json = "{}"

        mock_chart = _mock_chart(id=5, slice_name="New Chart")
        mock_db_session.get.return_value = mock_chart

        updated_dashboard = _mock_dashboard(id=1)
        updated_dashboard.slices = [mock_chart]
        mock_update_command.return_value.run.return_value = updated_dashboard

        # side_effect: first call returns initial dashboard (validation),
        # second call returns updated dashboard (re-fetch with eager loading)
        mock_find_dashboard.side_effect = [mock_dashboard, updated_dashboard]

        request = {"dashboard_id": 1, "chart_id": 5}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            assert result.structured_content["error"] is None
            # DashboardDAO.find_by_id called twice: validation + re-fetch
            assert mock_find_dashboard.call_count == 2

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_falls_back_on_refetch_failure(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """add_chart_to_existing_dashboard falls back to original dashboard
        if DashboardDAO.find_by_id returns None on re-fetch."""
        mock_dashboard = _mock_dashboard(id=1)
        mock_dashboard.slices = []
        mock_dashboard.position_json = "{}"

        mock_chart = _mock_chart(id=5, slice_name="New Chart")
        mock_db_session.get.return_value = mock_chart

        updated_dashboard = _mock_dashboard(id=1)
        updated_dashboard.slices = [mock_chart]
        mock_update_command.return_value.run.return_value = updated_dashboard

        # side_effect: first call returns dashboard (validation),
        # second call returns None (re-fetch fails, should fall back)
        mock_find_dashboard.side_effect = [mock_dashboard, None]

        request = {"dashboard_id": 1, "chart_id": 5}

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            # Tool should still succeed using fallback dashboard
            assert result.structured_content["error"] is None

    @patch("superset.commands.dashboard.update.UpdateDashboardCommand")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_add_chart_refetch_sqlalchemy_error_rollback(
        self, mock_db_session, mock_find_dashboard, mock_update_command, mcp_server
    ):
        """When the DAO re-fetch raises SQLAlchemyError after adding a chart,
        the session is rolled back and a minimal response is returned with
        only scalar attributes and position info."""
        from sqlalchemy.exc import SQLAlchemyError

        mock_dashboard = _mock_dashboard(id=1, title="Dashboard")
        mock_dashboard.slices = []
        mock_dashboard.position_json = "{}"

        mock_chart = _mock_chart(id=15)
        mock_db_session.get.return_value = mock_chart

        updated = _mock_dashboard(id=1, title="Dashboard")
        updated.slices = [_mock_chart(id=15)]
        mock_update_command.return_value.run.return_value = updated

        # First call returns dashboard (validation), second raises (re-fetch)
        mock_find_dashboard.side_effect = [
            mock_dashboard,
            SQLAlchemyError("session error"),
        ]

        request = {"dashboard_id": 1, "chart_id": 15}
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "add_chart_to_existing_dashboard", {"request": request}
            )

            data = result.structured_content
            assert data["error"] is None
            mock_db_session.rollback.assert_called()
            # Minimal response should have scalar fields
            dash = data["dashboard"]
            assert dash["id"] == 1
            assert dash["dashboard_title"] == "Dashboard"
            assert data["dashboard_url"].endswith("/dashboard/1/")
            assert "/superset/superset/dashboard/" not in data["dashboard_url"]
            # Position info should still be returned
            assert data["position"] is not None
            assert "chart_key" in data["position"]
            # Access-list fields should not be returned.
            assert "editors" not in dash
            assert dash["tags"] == []
            assert dash["charts"] == []


class TestGenerateDashboardCreatorGroups:
    """The tool creates dashboards outside CreateDashboardCommand, so it has to
    apply the creator's default viewers itself."""

    @patch("superset.models.dashboard.Dashboard")
    @patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    @patch("superset.db.session")
    @pytest.mark.asyncio
    async def test_generated_dashboard_gets_the_creators_default_viewers(
        self, mock_db_session, mock_find_by_id, mock_dashboard_cls, mcp_server
    ):
        charts = [_mock_chart(id=1, slice_name="Sales Chart")]
        mock_dashboard = _mock_dashboard(id=10, title="Analytics Dashboard")
        mock_dashboard.viewers = []
        _setup_generate_dashboard_mocks(
            mock_db_session, mock_find_by_id, mock_dashboard_cls, charts, mock_dashboard
        )
        viewer = Mock()

        with patch(
            "superset.subjects.utils.get_default_viewers_for_new_asset",
            return_value=[viewer],
        ):
            async with Client(mcp_server) as client:
                await client.call_tool(
                    "generate_dashboard",
                    {"request": {"chart_ids": [1], "dashboard_title": "Analytics"}},
                )

        assert mock_dashboard.viewers == [viewer]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [
        "Users aged <30",
        "Revenue <$1M",
        "Love <3 charts",
        "Users aged >30",
        "Revenue\u00a0>\u00a0$1M",
    ],
)
async def test_generate_dashboard_literal_less_than_storage_round_trip(
    title: str, mcp_server: object
) -> None:
    """Dashboard creation and readback preserve non-tag less-than text."""
    dashboard = _mock_dashboard(id=10, title="Old")
    with (
        patch("superset.models.dashboard.Dashboard") as model,
        patch("superset.daos.dashboard.DashboardDAO.find_by_id") as find,
        patch("superset.db.session") as session,
    ):
        _setup_generate_dashboard_mocks(
            session, find, model, [_mock_chart()], dashboard
        )
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "generate_dashboard",
                {"request": {"chart_ids": [1], "dashboard_title": title}},
            )
    assert dashboard.dashboard_title == title
    assert result.structured_content["error"] is None
    assert result.structured_content["dashboard"]["dashboard_title"] == title


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limit, metadata, field",
    [
        (
            0,
            {
                "auto_refresh_policy": {"auto_refresh_allowed": False},
                "refresh_frequency": 60,
            },
            "refresh_frequency",
        ),
        (
            300,
            {"auto_refresh_policy": {"minimum_refresh_interval": 60}},
            "auto_refresh_policy.minimum_refresh_interval",
        ),
    ],
)
async def test_generate_dashboard_rejects_invalid_refresh_policy(
    mcp_server: FastMCP, limit: int, metadata: dict[str, Any], field: str
) -> None:
    """Invalid policy metadata is rejected before creating the dashboard."""
    from superset.extensions import feature_flag_manager

    with (
        patch.dict(
            current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": limit}
        ),
        patch.dict(feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}),
        patch("superset.db.session") as session,
        patch("superset.daos.dashboard.DashboardDAO.find_by_id") as find,
        patch("superset.models.dashboard.Dashboard") as dashboard_cls,
    ):
        _setup_generate_dashboard_mocks(
            session, find, dashboard_cls, [_mock_chart(id=1)], _mock_dashboard()
        )
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "generate_dashboard",
                {
                    "request": {
                        "chart_ids": [1],
                        "json_metadata_overrides": metadata,
                    }
                },
            )
        assert field in result.structured_content["error"]
        dashboard_cls.assert_not_called()
        session.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy",
    [
        "invalid",
        {"auto_refresh_allowed": False},
        {"minimum_refresh_interval": 45},
        {"minimum_refresh_interval": {"value": 30, "unit": "seconds"}},
    ],
)
async def test_generate_dashboard_flag_off_skips_policy_validation(
    mcp_server: FastMCP, policy: Any
) -> None:
    """With the flag off any policy can be stored."""
    from superset.extensions import feature_flag_manager

    with (
        patch.dict(feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": False}),
        patch("superset.db.session") as session,
        patch("superset.daos.dashboard.DashboardDAO.find_by_id") as find,
        patch("superset.models.dashboard.Dashboard") as dashboard_cls,
    ):
        _setup_generate_dashboard_mocks(
            session, find, dashboard_cls, [_mock_chart(id=1)], _mock_dashboard()
        )
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "generate_dashboard",
                {
                    "request": {
                        "chart_ids": [1],
                        "json_metadata_overrides": {
                            "auto_refresh_policy": policy,
                            "refresh_frequency": 60,
                        },
                    }
                },
            )
        assert result.structured_content["error"] is None
        dashboard_cls.assert_called_once()
