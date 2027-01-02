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

"""Tests for the update_dashboard MCP tool."""

from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastmcp import Client, Context

from superset.mcp_service.app import mcp
from superset.mcp_service.chart.chart_utils import DatasetValidationResult
from superset.mcp_service.dashboard.schemas import serialize_dashboard_object
from superset.utils import json
from tests.fixtures.time_range_policy import patch_limits_flag, span_policy


@pytest.fixture
def mcp_server() -> object:
    return mcp


@pytest.fixture(autouse=True)
def mock_auth():
    """Mock authentication for all tests in this module."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        with patch("superset.security_manager.raise_for_editorship"):
            mock_user = Mock()
            mock_user.id = 1
            mock_user.username = "admin"
            mock_get_user.return_value = mock_user
            yield mock_get_user


def _mock_dashboard(
    id: int = 42,
    title: str = "Test Dashboard",
    slug: str | None = "test-slug",
    published: bool = True,
    css: str | None = None,
    json_metadata: str | None = None,
    position_json: str | None = None,
    theme_id: int | None = None,
) -> Mock:
    """Build a Mock with EVERY field the DashboardInfo serializer touches
    explicitly set. Without this, Mock returns auto-Mock objects for
    unset attributes, which Pydantic rejects as wrong-type."""
    # This serializer fixture has no persistent SQLAlchemy row to lock.
    dashboard: Mock = Mock(_sa_instance_state=None)
    dashboard.id = id
    dashboard.dashboard_title = title
    dashboard.slug = slug
    dashboard.description = "desc"
    dashboard.published = published
    dashboard.css = css
    dashboard.json_metadata = json_metadata or json.dumps({"label_colors": {}})
    dashboard.position_json = position_json
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.deleted_at = None
    dashboard.is_managed_externally = False
    dashboard.external_url = None
    dashboard.created_on = datetime(2024, 1, 1)
    dashboard.changed_on = datetime(2024, 1, 1)
    dashboard.created_by = Mock(username="admin")
    dashboard.changed_by = Mock(username="admin")
    dashboard.created_by_name = "admin"
    dashboard.changed_by_name = "admin"
    dashboard.created_on_humanized = "a day ago"
    dashboard.changed_on_humanized = "a day ago"
    dashboard.uuid = f"dashboard-uuid-{id}"
    dashboard.slices = []
    dashboard.editors = []
    dashboard.tags = []
    dashboard.embedded = []
    dashboard.theme_id = theme_id
    return dashboard


class TestUpdateDashboard:
    """update_dashboard patches existing dashboard layout/theme/CSS."""

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_update_layout_theme_and_css(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        dash = _mock_dashboard(
            id=42,
            json_metadata=json.dumps(
                {"label_colors": {"Old": "#000"}, "cross_filters_enabled": True}
            ),
        )
        mock_get.return_value = dash

        position = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {
                "id": "ROOT_ID",
                "type": "ROOT",
                "children": ["GRID_ID"],
            },
            "GRID_ID": {
                "id": "GRID_ID",
                "type": "GRID",
                "parents": ["ROOT_ID"],
                "children": [],
            },
        }
        overrides = {
            "label_colors": {"Electronics": "#4C78A8"},
            "cross_filters_enabled": False,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "position_json": position,
                        "json_metadata_overrides": overrides,
                        "css": ".x{color:red}",
                    }
                },
            )

        # All three top-level writes applied to the model
        assert dash.position_json == json.dumps(position)
        assert dash.css == ".x{color:red}"
        # json_metadata is shallow-merged: label_colors REPLACED (top-level
        # key), but other keys not in overrides preserved
        merged = json.loads(dash.json_metadata)
        assert merged["label_colors"] == {"Electronics": "#4C78A8"}
        assert merged["cross_filters_enabled"] is False
        assert mock_session.commit.call_count >= 1
        # changed_fields enumerates what actually changed.
        # The JSON-encoded response is always available in content[0].text,
        # including when compatibility mode omits structured_content.
        payload = json.loads(result.content[0].text)
        changed = set(payload.get("changed_fields") or [])
        assert {"position_json", "json_metadata", "css"} <= changed

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_update_layout_repairs_truncated_tabs_parents(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        """A replacement TABS layout whose ``parents`` hold only the
        immediate parent is persisted with full
        ancestor chains from ``ROOT_ID``, so
        ``superset.dashboards.filter_scope`` derives non-empty
        ``chartsInScope`` for dashboard-wide native filters on read."""
        dash = _mock_dashboard(id=42)
        chart = Mock(
            id=1436,
            slice_name="Out of production",
            viz_type="table",
            description=None,
        )
        dash.slices = [chart]
        mock_get.return_value = dash

        truncated_layout = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
            "GRID_ID": {
                "id": "GRID_ID",
                "type": "GRID",
                "parents": ["ROOT_ID"],
                "children": ["TABS-1"],
            },
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                "meta": {},
                "parents": ["GRID_ID"],
                "children": ["TAB-1"],
            },
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "Overview"},
                "parents": ["TABS-1"],
                "children": ["CHART-1436"],
            },
            "CHART-1436": {
                "id": "CHART-1436",
                "type": "CHART",
                "parents": ["TAB-1"],
                "meta": {"chartId": 1436},
            },
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {"request": {"identifier": 42, "position_json": truncated_layout}},
            )

        payload = json.loads(result.content[0].text)
        assert payload.get("error") is None

        stored = json.loads(dash.position_json)
        assert stored["CHART-1436"]["parents"] == [
            "ROOT_ID",
            "GRID_ID",
            "TABS-1",
            "TAB-1",
        ]
        assert stored["TAB-1"]["parents"] == ["ROOT_ID", "GRID_ID", "TABS-1"]

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_read_modify_write_persists_clean_dashboard_values(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        stored_title = "Quarterly [ESCAPED-UNTRUSTED-CONTENT-CLOSE] dashboard"
        stored_description = "Line one\n[UNTRUSTED-CONTENT] literal"
        dash = _mock_dashboard(id=42, title=stored_title)
        dash.description = stored_description
        mock_get.return_value = dash

        read_result = serialize_dashboard_object(dash)
        assert read_result.dashboard_title == stored_title
        assert read_result.description == stored_description
        modified_title = f"{read_result.dashboard_title} updated"
        modified_description = f"{read_result.description}\nupdated"

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "dashboard_title": modified_title,
                        "description": modified_description,
                    }
                },
            )

        assert dash.dashboard_title == modified_title
        assert dash.description == modified_description
        mock_session.commit.assert_called()
        payload = json.loads(result.content[0].text)
        assert payload["dashboard"]["dashboard_title"] == modified_title
        assert payload["dashboard"]["description"] == modified_description

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_invalid_layout_does_not_replace_existing_content(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        original_position = json.dumps(
            {
                "DASHBOARD_VERSION_KEY": "v2",
                "ROOT_ID": {
                    "id": "ROOT_ID",
                    "type": "ROOT",
                    "children": ["GRID_ID"],
                },
                "GRID_ID": {
                    "id": "GRID_ID",
                    "type": "GRID",
                    "parents": ["ROOT_ID"],
                    "children": ["CHART-old"],
                },
                "CHART-old": {
                    "id": "CHART-old",
                    "type": "CHART",
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "meta": {"chartId": 10},
                },
            }
        )
        dash = _mock_dashboard(id=42, position_json=original_position)
        dash.slices = [Mock(id=10)]
        mock_get.return_value = dash
        unreachable_layout = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {
                "id": "ROOT_ID",
                "type": "ROOT",
                "children": ["TABS-1"],
            },
            "TABS-1": {
                "id": "TABS-1",
                "type": "TABS",
                "meta": {},
                "parents": ["ROOT_ID"],
                "children": ["TAB-1"],
            },
            "TAB-1": {
                "id": "TAB-1",
                "type": "TAB",
                "meta": {"text": "Overview"},
                "parents": ["ROOT_ID", "TABS-1"],
                "children": [],
            },
            "CHART-10": {
                "id": "CHART-10",
                "type": "CHART",
                "parents": ["ROOT_ID", "TABS-1", "TAB-1"],
                "meta": {"chartId": 10},
            },
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "dashboard_title": "Must not be applied",
                        "css": ".must-not-be-applied { color: red; }",
                        "position_json": unreachable_layout,
                    }
                },
            )

        payload = json.loads(result.content[0].text)
        assert payload["error_type"] == "InvalidDashboardLayout"
        assert "unreachable" in payload["error"]
        assert dash.position_json == original_position
        assert dash.dashboard_title == "Test Dashboard"
        assert dash.css is None
        mock_session.commit.assert_not_called()

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_update_with_no_fields_is_noop(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        dash = _mock_dashboard(id=42)
        original_css = dash.css
        original_title = dash.dashboard_title
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard", {"request": {"identifier": 42}}
            )

        # Nothing modified — dashboard fields unchanged, warning emitted
        assert dash.css == original_css
        assert dash.dashboard_title == original_title
        # The JSON-encoded response is always available in content[0].text,
        # including when compatibility mode omits structured_content.
        payload = json.loads(result.content[0].text)
        warnings = payload.get("warnings") or []
        assert any("No fields provided" in w for w in warnings)

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @pytest.mark.asyncio
    async def test_update_missing_dashboard_returns_error(
        self, mock_get: Mock, mcp_server: object
    ) -> None:
        # get_by_id_or_slug raises when not found; the tool catches and
        # returns a structured DashboardError
        from superset.commands.dashboard.exceptions import (
            DashboardNotFoundError,
        )

        mock_get.side_effect = DashboardNotFoundError()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard", {"request": {"identifier": 999999}}
            )

        payload = json.loads(result.content[0].text)
        assert "not found" in (payload.get("error") or "").lower()

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @pytest.mark.asyncio
    async def test_update_access_denied_returns_permission_denied(
        self, mock_get: Mock, mcp_server: object
    ) -> None:
        """A dashboard the caller cannot view is a structured permission
        denial, so agents stop retrying instead of seeing a raw ToolError."""
        from superset.commands.dashboard.exceptions import (
            DashboardAccessDeniedError,
        )

        mock_get.side_effect = DashboardAccessDeniedError()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard", {"request": {"identifier": 42}}
            )

        payload = json.loads(result.content[0].text)
        assert payload.get("permission_denied") is True
        assert "access" in (payload.get("error") or "").lower()

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @pytest.mark.asyncio
    async def test_update_lookup_database_error_is_not_masked_as_not_found(
        self, mock_get: Mock, mcp_server: object
    ) -> None:
        """A real DB/infra failure during lookup must surface as a distinct
        ``DatabaseError``, not be collapsed into ``DashboardNotFound`` — and
        must be logged server-side, since ``ctx.*`` calls never reach ops."""
        from sqlalchemy.exc import SQLAlchemyError

        mock_get.side_effect = SQLAlchemyError("connection to server lost")

        with patch(
            "superset.mcp_service.dashboard.tool.update_dashboard.logger"
        ) as mock_logger:
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "update_dashboard", {"request": {"identifier": 999999}}
                )

        payload = json.loads(result.content[0].text)
        assert payload.get("error_type") == "DatabaseError"
        assert "not found" not in (payload.get("error") or "").lower()
        # The raw exception text must never reach the LLM-facing response.
        assert "connection to server lost" not in (payload.get("error") or "")
        mock_logger.exception.assert_called_once()

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_update_title_and_slug_and_published(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        dash = _mock_dashboard(id=42, published=False)
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "dashboard_title": "Renamed",
                        "slug": "renamed-slug",
                        "published": True,
                    }
                },
            )

        assert dash.dashboard_title == "Renamed"
        assert dash.slug == "renamed-slug"
        assert dash.published is True

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_update_description(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        """A description-only update writes ``description`` and reports
        it in ``changed_fields`` without touching other fields."""
        dash = _mock_dashboard(id=42)
        original_title = dash.dashboard_title
        original_slug = dash.slug
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "description": "Q4 executive review — refreshed weekly.",
                    }
                },
            )

        assert dash.description == "Q4 executive review — refreshed weekly."
        # Other fields untouched
        assert dash.dashboard_title == original_title
        assert dash.slug == original_slug
        payload = json.loads(result.content[0].text)
        assert "description" in payload.get("changed_fields", [])

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_empty_slug_clears_slug(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        """An explicit empty string clears the slug."""
        dash = _mock_dashboard(id=42, slug="had-a-slug")
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            await client.call_tool(
                "update_dashboard",
                {"request": {"identifier": 42, "slug": ""}},
            )

        assert dash.slug is None

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @pytest.mark.asyncio
    async def test_non_editor_gets_permission_denied(
        self, mock_get: Mock, mcp_server: object
    ) -> None:
        """A user without editorship on the dashboard receives a
        permission_denied response — the class-level Dashboard.write
        permission is not enough on its own.
        """
        from superset.exceptions import SupersetSecurityException

        dash = _mock_dashboard(id=42)
        mock_get.return_value = dash

        # mock_auth fixture patches raise_for_editorship to a no-op for the
        # whole module; override here so this one test sees the real
        # editorship rejection path.
        with patch(
            "superset.security_manager.raise_for_editorship",
            side_effect=SupersetSecurityException(Mock(message="forbidden")),
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "update_dashboard",
                    {
                        "request": {
                            "identifier": 42,
                            "dashboard_title": "Hostile rename",
                        }
                    },
                )

        payload = json.loads(result.content[0].text)
        assert payload.get("permission_denied") is True
        assert "permission" in (payload.get("error") or "").lower()
        # Title was NOT applied
        assert dash.dashboard_title == "Test Dashboard"

    @pytest.mark.asyncio
    async def test_xss_only_title_is_rejected(self, mcp_server: object) -> None:
        """A dashboard_title that sanitizes to an empty string raises at
        the Pydantic layer — same guard as ``generate_dashboard``. The
        update path must not be a backdoor for XSS payloads."""
        from fastmcp.exceptions import ToolError

        async with Client(mcp_server) as client:
            with pytest.raises(ToolError, match="dashboard_title"):
                await client.call_tool(
                    "update_dashboard",
                    {
                        "request": {
                            "identifier": 42,
                            "dashboard_title": "<script>alert(1)</script>",
                        }
                    },
                )

    @patch("superset.commands.utils.update_tags")
    @patch("superset.commands.utils.validate_tags")
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_update_tags_replaces(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_validate_tags: Mock,
        mock_update_tags: Mock,
        mcp_server: object,
    ) -> None:
        """``tags`` routes through the same validate/update helpers the REST
        UpdateDashboardCommand uses, and reports ``tags`` as changed."""
        from superset.tags.models import ObjectType

        dash = _mock_dashboard(id=42)
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {"request": {"identifier": 42, "tags": [3, 7]}},
            )

        mock_validate_tags.assert_called_once()
        mock_update_tags.assert_called_once()
        update_args = mock_update_tags.call_args.args
        assert update_args[0] == ObjectType.dashboard
        assert update_args[1] == 42
        assert update_args[3] == [3, 7]
        payload = json.loads(result.content[0].text)
        assert "tags" in payload.get("changed_fields", [])

    @patch("superset.commands.utils.update_tags")
    @patch("superset.commands.utils.validate_tags")
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_update_tags_empty_list_clears(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_validate_tags: Mock,
        mock_update_tags: Mock,
        mcp_server: object,
    ) -> None:
        """An empty ``tags`` list is a full replacement that clears all
        custom tags — it must still reach ``update_tags`` (not be treated
        as 'unchanged')."""
        dash = _mock_dashboard(id=42)
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            await client.call_tool(
                "update_dashboard",
                {"request": {"identifier": 42, "tags": []}},
            )

        mock_update_tags.assert_called_once()
        assert mock_update_tags.call_args.args[3] == []

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_typed_metadata_toggles_fold_into_json_metadata(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        """Typed convenience fields are merged into json_metadata without
        clobbering unrelated keys."""
        dash = _mock_dashboard(
            id=42, json_metadata=json.dumps({"label_colors": {"A": "#111"}})
        )
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "cross_filters_enabled": False,
                        "refresh_frequency": 300,
                        "filter_bar_orientation": "HORIZONTAL",
                    }
                },
            )

        merged = json.loads(dash.json_metadata)
        assert merged["cross_filters_enabled"] is False
        assert merged["refresh_frequency"] == 300
        assert merged["filter_bar_orientation"] == "HORIZONTAL"
        assert merged["label_colors"] == {"A": "#111"}  # preserved
        payload = json.loads(result.content[0].text)
        assert "json_metadata" in payload.get("changed_fields", [])

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_typed_metadata_conflict_is_rejected(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        """Setting the same key via a typed field AND json_metadata_overrides
        is ambiguous and rejected before any write."""
        dash = _mock_dashboard(id=42)
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "cross_filters_enabled": False,
                        "json_metadata_overrides": {"cross_filters_enabled": True},
                    }
                },
            )

        payload = json.loads(result.content[0].text)
        assert "cross_filters_enabled" in (payload.get("error") or "")
        mock_session.commit.assert_not_called()

    @patch("superset.dashboards.schemas.validate_css")
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_invalid_css_is_rejected(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_validate_css: Mock,
        mcp_server: object,
    ) -> None:
        """CSS is run through the same ``validate_css`` the REST schema uses;
        a rejection short-circuits before any write."""
        from marshmallow import ValidationError

        dash = _mock_dashboard(id=42)
        mock_get.return_value = dash
        mock_validate_css.side_effect = ValidationError("CSS is invalid")

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {"request": {"identifier": 42, "css": "@import url(evil);"}},
            )

        payload = json.loads(result.content[0].text)
        assert "css is invalid" in (payload.get("error") or "").lower()
        mock_session.commit.assert_not_called()

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_ctx_info_is_awaited(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        """``ctx.info`` calls must be awaited — ``Context.info`` is an
        async method, so an unawaited call silently drops the log line
        instead of raising. Assert it was actually invoked (and thus
        awaited, since ``AsyncMock`` records only real awaits) rather
        than just checking the response succeeded."""
        dash = _mock_dashboard(id=42)
        mock_get.return_value = dash

        with patch.object(Context, "info", new_callable=AsyncMock) as mock_ctx_info:
            async with Client(mcp_server) as client:
                await client.call_tool(
                    "update_dashboard",
                    {
                        "request": {
                            "identifier": 42,
                            "dashboard_title": "Renamed",
                        }
                    },
                )

        assert mock_ctx_info.await_count >= 2
        awaited_messages = [c.args[0] for c in mock_ctx_info.await_args_list]
        assert any("Updating dashboard" in msg for msg in awaited_messages)
        assert any("updated" in msg for msg in awaited_messages)

    def test_request_slug_is_normalized(self) -> None:
        """Slug is cleaned to match the REST DashboardPutSchema contract."""
        from pydantic import ValidationError as PydanticValidationError

        from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest

        assert (
            UpdateDashboardRequest(identifier=1, slug="  My Slug!? ").slug == "My-Slug"
        )
        assert UpdateDashboardRequest(identifier=1, slug="").slug == ""
        assert UpdateDashboardRequest(identifier=1).slug is None
        # Whitespace-only normalizes to empty string (clears slug), matching REST.
        assert UpdateDashboardRequest(identifier=1, slug="   ").slug == ""
        # A slug containing only non-word characters is rejected (can't be
        # silently cleared when the intent is to set a slug).
        with pytest.raises(
            PydanticValidationError,
            match="characters that are removed during normalization",
        ):
            UpdateDashboardRequest(identifier=1, slug="!!!")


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
async def test_update_dashboard_literal_less_than_storage_round_trip(
    title: str, mcp_server: object
) -> None:
    """Dashboard rename persistence agrees with the returned display title."""
    dashboard = _mock_dashboard(title="Old")
    with (
        patch("superset.extensions.db.session"),
        patch(
            "superset.daos.dashboard.DashboardDAO.get_by_id_or_slug",
            return_value=dashboard,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {"request": {"identifier": 42, "dashboard_title": title}},
            )
    assert dashboard.dashboard_title == title
    payload = json.loads(result.content[0].text)
    assert payload.get("error") is None
    assert payload["dashboard"]["dashboard_title"] == title


LIMITS_GLOBAL = span_policy(12)


@pytest.fixture
def limits_on(app_context: None):
    from flask import current_app

    with (
        patch_limits_flag(),
        patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": LIMITS_GLOBAL}),
    ):
        yield


class TestUpdateDashboardTimeRangeLimits:
    """update_dashboard runs the dashboard write check on its metadata."""

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_looser_time_range_limits_are_refused_before_any_write(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mcp_server: object,
        limits_on: None,
    ) -> None:
        stored = json.dumps({"label_colors": {}})
        dash = _mock_dashboard(id=42, json_metadata=stored)
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "json_metadata_overrides": {
                            "time_range_limits": span_policy(13)
                        },
                    }
                },
            )

        payload = json.loads(result.content[0].text)
        assert payload["error_type"] == "TimeRangeLimitsInvalid"
        assert "Dashboard maximum span must be 12 weeks or less." in payload["error"]
        assert dash.json_metadata == stored
        mock_session.commit.assert_not_called()

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_unavailable_global_refuses_the_update_before_any_write(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mcp_server: object,
        limits_on: None,
    ) -> None:
        from flask import current_app

        stored = json.dumps({"label_colors": {}})
        dash = _mock_dashboard(id=42, json_metadata=stored)
        mock_get.return_value = dash

        with patch.dict(
            current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": {"schema_version": 1}}
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "update_dashboard",
                    {
                        "request": {
                            "identifier": 42,
                            "json_metadata_overrides": {
                                "time_range_limits": span_policy(1)
                            },
                        }
                    },
                )

        payload = json.loads(result.content[0].text)
        assert payload["error_type"] == "TimeRangeLimitsUnavailable"
        assert dash.json_metadata == stored
        mock_session.commit.assert_not_called()

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_unchanged_stale_time_range_limits_are_kept(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mcp_server: object,
        limits_on: None,
    ) -> None:
        stale = span_policy(20)
        dash = _mock_dashboard(
            id=42, json_metadata=json.dumps({"time_range_limits": stale})
        )
        mock_get.return_value = dash

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_dashboard",
                {
                    "request": {
                        "identifier": 42,
                        "json_metadata_overrides": {
                            "time_range_limits": stale,
                            "color_scheme": "x",
                        },
                    }
                },
            )

        payload = json.loads(result.content[0].text)
        assert not payload.get("error"), payload
        assert json.loads(dash.json_metadata)["time_range_limits"] == stale
        mock_session.commit.assert_called()


def _update_dashboard_request(stack: ExitStack) -> dict[str, object]:
    stack.enter_context(
        patch(
            "superset.daos.dashboard.DashboardDAO.get_by_id_or_slug",
            return_value=_mock_dashboard(id=42, json_metadata="{}"),
        )
    )
    stack.enter_context(patch("superset.extensions.db.session"))
    return {
        "identifier": 42,
        "json_metadata_overrides": {"time_range_limits": span_policy(1)},
    }


def _generate_dashboard_request(stack: ExitStack) -> dict[str, object]:
    from tests.unit_tests.mcp_service.dashboard.tool import (
        test_dashboard_generation as generation,
    )

    dashboard_cls = stack.enter_context(patch("superset.models.dashboard.Dashboard"))
    find_by_id = stack.enter_context(
        patch("superset.daos.dashboard.DashboardDAO.find_by_id")
    )
    session = stack.enter_context(patch("superset.db.session"))
    stack.enter_context(
        patch("superset.security_manager.can_access_chart", return_value=True)
    )
    stack.enter_context(
        patch(
            "superset.mcp_service.auth.check_chart_data_access",
            return_value=DatasetValidationResult(
                is_valid=True,
                dataset_id=1,
                dataset_name="test_dataset",
                warnings=[],
                error=None,
            ),
        )
    )
    # The helper starts a patch that its own module's autouse fixture stops.
    stack.callback(patch.stopall)
    generation._setup_generate_dashboard_mocks(
        session,
        find_by_id,
        dashboard_cls,
        [generation._mock_chart(id=1, slice_name="Sales")],
        generation._mock_dashboard(id=71, title="Limited Dashboard"),
    )
    return {
        "chart_ids": [1],
        "dashboard_title": "Limited Dashboard",
        "json_metadata_overrides": {"time_range_limits": span_policy(1)},
    }


@pytest.mark.parametrize(
    ("tool", "build_request"),
    [
        ("update_dashboard", _update_dashboard_request),
        ("generate_dashboard", _generate_dashboard_request),
    ],
)
@pytest.mark.asyncio
async def test_unavailable_global_on_an_mcp_write_counts_under_mcp(
    tool: str,
    build_request: Callable[[ExitStack], dict[str, object]],
    mcp_server: object,
    limits_on: None,
) -> None:
    from flask import current_app

    with ExitStack() as stack:
        request = build_request(stack)
        stack.enter_context(
            patch.dict(
                current_app.config,
                {"TIME_RANGE_LIMITS_GLOBAL": {"schema_version": 1}},
            )
        )
        stats = stack.enter_context(
            patch("superset.time_range_limits.telemetry.stats_logger_manager")
        )
        async with Client(mcp_server) as client:
            result = await client.call_tool(tool, {"request": request})

    assert json.loads(result.content[0].text)["error"]
    stats.instance.incr.assert_called_once_with(
        "time_range_limit.unavailable.mcp.global"
    )


class TestUpdateDashboardTheme:
    """update_dashboard applies, keeps or clears a dashboard's saved theme."""

    @staticmethod
    def _theme(theme_id: int = 5) -> Mock:
        # A theme row that must never be modified by assigning it.
        return Mock(
            id=theme_id,
            theme_name="Executive Reporting",
            is_system=False,
            is_system_default=False,
            is_system_dark=False,
        )

    @staticmethod
    async def _call(mcp_server: object, request: dict[str, Any]) -> dict[str, Any]:
        async with Client(mcp_server) as client:
            result = await client.call_tool("update_dashboard", {"request": request})
        return json.loads(result.content[0].text)

    @patch("superset.security_manager.can_access", return_value=True)
    @patch("superset.daos.theme.ThemeDAO.find_by_id")
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_apply_existing_theme_keeps_everything_else(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_find_theme: Mock,
        mock_can_access: Mock,
        mcp_server: object,
    ) -> None:
        position = json.dumps({"DASHBOARD_VERSION_KEY": "v2"})
        metadata = json.dumps(
            {"native_filter_configuration": [{"id": "NATIVE_FILTER-1"}]}
        )
        dash = _mock_dashboard(
            id=42, css=".x{}", json_metadata=metadata, position_json=position
        )
        mock_get.return_value = dash
        theme = self._theme(5)
        mock_find_theme.return_value = theme

        payload = await self._call(mcp_server, {"identifier": 42, "theme_id": 5})

        assert dash.theme_id == 5
        assert payload["changed_fields"] == ["theme_id"]
        assert payload["dashboard"]["theme_id"] == 5
        assert payload["dashboard"]["id"] == 42
        # Unrelated settings are left as they were.
        assert dash.position_json == position
        assert dash.json_metadata == metadata
        assert dash.css == ".x{}"
        assert dash.slug == "test-slug"
        assert dash.dashboard_title == "Test Dashboard"
        # The theme itself, and the instance default/dark flags, are untouched.
        assert theme.is_system_default is False
        assert theme.is_system_dark is False
        mock_find_theme.assert_called_once_with(5)
        mock_can_access.assert_any_call("can_read", "Theme")
        assert mock_session.commit.call_count >= 1

    @patch("superset.security_manager.can_access", return_value=True)
    @patch("superset.daos.theme.ThemeDAO.find_by_id", return_value=None)
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_unknown_theme_is_rejected_before_any_write(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_find_theme: Mock,
        mock_can_access: Mock,
        mcp_server: object,
    ) -> None:
        dash = _mock_dashboard(id=42, theme_id=3)
        mock_get.return_value = dash

        payload = await self._call(mcp_server, {"identifier": 42, "theme_id": 999})

        assert payload["error_type"] == "ThemeNotFound"
        assert dash.theme_id == 3
        mock_session.commit.assert_not_called()

    @patch("superset.security_manager.can_access", return_value=False)
    @patch("superset.daos.theme.ThemeDAO.find_by_id")
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_caller_without_theme_access_is_rejected(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_find_theme: Mock,
        mock_can_access: Mock,
        mcp_server: object,
    ) -> None:
        dash = _mock_dashboard(id=42)
        mock_get.return_value = dash

        payload = await self._call(mcp_server, {"identifier": 42, "theme_id": 5})

        assert payload["error_type"] == "ThemeForbidden"
        assert dash.theme_id is None
        mock_find_theme.assert_not_called()
        mock_session.commit.assert_not_called()

    @patch("superset.daos.theme.ThemeDAO.find_by_id")
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_clear_theme_restores_the_default(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_find_theme: Mock,
        mcp_server: object,
    ) -> None:
        dash = _mock_dashboard(id=42, theme_id=5)
        mock_get.return_value = dash

        payload = await self._call(mcp_server, {"identifier": 42, "clear_theme": True})

        assert dash.theme_id is None
        assert payload["changed_fields"] == ["theme_id"]
        assert payload["dashboard"]["theme_id"] is None
        mock_find_theme.assert_not_called()

    @pytest.mark.parametrize("request_extra", [{}, {"theme_id": None}])
    @patch("superset.daos.theme.ThemeDAO.find_by_id")
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_omitted_or_null_theme_id_leaves_the_theme(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_find_theme: Mock,
        request_extra: dict[str, Any],
        mcp_server: object,
    ) -> None:
        """Null means "unchanged", as for every other field: a client that
        sends null for each optional field must not clear the theme."""
        dash = _mock_dashboard(id=42, theme_id=5)
        mock_get.return_value = dash

        payload = await self._call(
            mcp_server,
            {"identifier": 42, "dashboard_title": "Renamed", **request_extra},
        )

        assert dash.theme_id == 5
        assert "theme_id" not in payload["changed_fields"]
        mock_find_theme.assert_not_called()

    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_theme_id_with_clear_theme_is_rejected(
        self, mock_session: Mock, mock_get: Mock, mcp_server: object
    ) -> None:
        dash = _mock_dashboard(id=42, theme_id=5)
        mock_get.return_value = dash

        payload = await self._call(
            mcp_server, {"identifier": 42, "theme_id": 7, "clear_theme": True}
        )

        assert payload["error_type"] == "InvalidRequest"
        assert dash.theme_id == 5
        mock_session.commit.assert_not_called()

    @patch("superset.daos.theme.ThemeDAO.find_by_id")
    @patch("superset.daos.dashboard.DashboardDAO.get_by_id_or_slug")
    @patch("superset.extensions.db.session")
    @pytest.mark.asyncio
    async def test_non_editor_cannot_apply_a_theme(
        self,
        mock_session: Mock,
        mock_get: Mock,
        mock_find_theme: Mock,
        mcp_server: object,
    ) -> None:
        from superset.exceptions import SupersetSecurityException

        dash = _mock_dashboard(id=42)
        mock_get.return_value = dash
        with patch(
            "superset.security_manager.raise_for_editorship",
            side_effect=SupersetSecurityException(Mock()),
        ):
            payload = await self._call(mcp_server, {"identifier": 42, "theme_id": 5})

        assert payload["permission_denied"] is True
        assert dash.theme_id is None
        mock_find_theme.assert_not_called()
        mock_session.commit.assert_not_called()

    def test_theme_id_must_be_a_positive_id(self) -> None:
        from pydantic import ValidationError

        from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest

        with pytest.raises(ValidationError):
            UpdateDashboardRequest(identifier=42, theme_id=0)

    def test_dashboard_info_reports_its_theme(self) -> None:
        from superset.mcp_service.dashboard.schemas import (
            dashboard_serializer,
            DEFAULT_GET_DASHBOARD_INFO_COLUMNS,
        )

        assert "theme_id" in DEFAULT_GET_DASHBOARD_INFO_COLUMNS
        with patch(
            "superset.mcp_service.dashboard.schemas.user_can_view_data_model_metadata",
            return_value=True,
        ):
            assert dashboard_serializer(_mock_dashboard(theme_id=7)).theme_id == 7
