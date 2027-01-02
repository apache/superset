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

"""Unit tests for the restore_dashboard_version MCP tool."""

from collections.abc import Iterator
from typing import Any, TYPE_CHECKING
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID

import pytest
from fastmcp import Client
from marshmallow import ValidationError
from sqlalchemy.exc import OperationalError

from superset.commands.dashboard.exceptions import (
    DashboardForbiddenError,
    DashboardInvalidError,
    DashboardLayoutInvalidError,
    DashboardNotFoundError,
    DashboardSlugConflictError,
    DashboardUpdateFailedError,
)
from superset.commands.exceptions import TimeRangeLimitsRestoreError
from superset.mcp_service.app import mcp
from superset.time_range_limits.policy import TimeRangeLimitsUnavailableError
from superset.versioning.api_helpers import EntityVersionInfo
from superset.versioning.restore import (
    ChartPurgedDuringRestoreError,
    RestoreResult,
)
from tests.unit_tests.mcp_service.conftest import regular_user

if TYPE_CHECKING:
    from fastmcp.client.client import CallToolResult

_FIND: str = "superset.daos.dashboard.DashboardDAO.find_by_id_or_uuid"
_FLAG: str = "superset.mcp_service.version_history.is_feature_enabled"
_IS_EDITOR: str = "superset.security_manager.is_editor"
_IS_GUEST: str = "superset.security_manager.is_guest_user"
_CAPTURE: str = "superset.versioning.utils.capture_enabled"
_RESOLVE: str = "superset.daos.version.VersionDAO.resolve_version"
_LIVE: str = "superset.daos.version.VersionDAO.current_live_transaction_id"
_COMMAND: str = (
    "superset.commands.dashboard.restore_version.RestoreDashboardVersionCommand"
)
_VERSION_INFO: str = "superset.versioning.api_helpers.current_entity_version_info"
_MEMBERS: str = "superset.mcp_service.version_history._chart_ids_on"
_ROLLBACK: str = "superset.mcp_service.version_history._rollback"

_DASHBOARD_UUID: UUID = UUID("11111111-2222-3333-4444-555555555555")
_TARGET: UUID = UUID("aaaaaaaa-0000-0000-0000-000000000003")
_NEW: str = "bbbbbbbb-0000-0000-0000-000000000007"


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[Mock]:
    with patch("superset.mcp_service.auth.get_user_from_request") as get_user:
        get_user.return_value = regular_user(id=1, username="admin")
        yield get_user


def _dashboard(title: str = "Sales overview") -> Mock:
    dashboard: Mock = Mock()
    dashboard.id = 42
    dashboard.uuid = _DASHBOARD_UUID
    dashboard.dashboard_title = title
    return dashboard


@pytest.fixture
def env() -> Iterator[dict[str, Mock]]:
    """Flag on, editor, capture on, version 3 resolvable, live version 6.

    Before the restore charts 12 and 41 are on the dashboard; after it, 12
    and 30 are (41 was added after version 3, 30 removed after it). Chart 9
    was in version 3 but no longer exists.
    """
    command: MagicMock = MagicMock()
    command.not_found_exc = DashboardNotFoundError
    command.forbidden_exc = DashboardForbiddenError
    command.failed_exc = DashboardUpdateFailedError
    command.conflict_exc = DashboardSlugConflictError
    command.invalid_exc = DashboardInvalidError
    command.return_value.run.return_value = RestoreResult(
        entity=_dashboard("Sales overview (Q3)"), skipped_slice_ids=[9]
    )
    with (
        patch(_FLAG, return_value=True) as flag,
        patch(_IS_GUEST, return_value=False) as guest,
        patch(_IS_EDITOR, return_value=True) as editor,
        patch(_FIND, return_value=_dashboard()) as find,
        patch(_CAPTURE, return_value=True),
        patch(_RESOLVE, return_value=(3, 103)),
        patch(_LIVE, return_value=106) as live,
        patch(_COMMAND, command),
        patch(
            _VERSION_INFO,
            return_value=EntityVersionInfo(
                version=7, transaction_id=107, version_uuid=_NEW
            ),
        ),
        patch(_MEMBERS, side_effect=[{12, 41}, {12, 30}]) as members,
        patch(_ROLLBACK) as rollback,
    ):
        yield {
            "flag": flag,
            "guest": guest,
            "editor": editor,
            "find": find,
            "live": live,
            "command": command,
            "members": members,
            "rollback": rollback,
        }


async def _call(identifier: Any = 42) -> dict[str, Any]:
    async with Client(mcp) as client:
        result: CallToolResult = await client.call_tool(
            "restore_dashboard_version",
            {"request": {"identifier": identifier, "version_uuid": str(_TARGET)}},
        )
    return result.structured_content


@pytest.mark.asyncio
async def test_restore_reports_chart_membership_changes(
    env: dict[str, Mock],
) -> None:
    with patch("superset.extensions.event_logger.log_context") as log_context:
        content: dict[str, Any] = await _call()

    assert content["success"] is True
    assert content["object_id"] == 42
    assert content["object_name"] == "Sales overview (Q3)"
    assert content["restored_to"]["version_number"] == 3
    assert content["new_version"] == {"version_uuid": _NEW, "version_number": 7}
    assert content["removed_chart_ids"] == [41]
    assert content["reattached_chart_ids"] == [30]
    assert content["skipped_chart_ids"] == [9]
    assert content["message"] == (
        "Restored dashboard 'Sales overview (Q3)' to version 3. 1 chart(s) "
        "removed, 1 re-attached; 1 chart(s) from that version no longer exist "
        "or are not available to you and were not re-attached."
    )
    env["command"].assert_called_once_with(_DASHBOARD_UUID, _TARGET)
    env["members"].assert_called_with(42)
    log_context.assert_called_once_with(
        action="mcp.restore_dashboard_version", best_effort=True
    )


@pytest.mark.asyncio
async def test_message_omits_skipped_clause_when_none_skipped(
    env: dict[str, Mock],
) -> None:
    env["command"].return_value.run.return_value = RestoreResult(
        entity=_dashboard(), skipped_slice_ids=[]
    )
    env["members"].side_effect = [{12}, {12}]

    content: dict[str, Any] = await _call()

    assert content["skipped_chart_ids"] == []
    assert content["message"] == (
        "Restored dashboard 'Sales overview' to version 3. 0 chart(s) removed, "
        "0 re-attached."
    )


@pytest.mark.asyncio
async def test_viewer_who_is_not_editor_is_refused(env: dict[str, Mock]) -> None:
    env["editor"].return_value = False

    content: dict[str, Any] = await _call()

    assert content["error_type"] == "Forbidden"
    assert content["permission_denied"] is True
    assert "Sales" not in content["error"]
    env["members"].assert_not_called()
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_hidden_dashboard_is_not_found(env: dict[str, Mock]) -> None:
    env["find"].return_value = None

    content: dict[str, Any] = await _call(identifier=str(_DASHBOARD_UUID))

    assert content["error_type"] == "NotFound"
    env["find"].assert_called_once_with(str(_DASHBOARD_UUID))
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_guest_and_flag_off_are_refused_before_lookup(
    env: dict[str, Mock],
) -> None:
    env["guest"].return_value = True
    assert (await _call())["error_type"] == "GuestNotAllowed"
    env["flag"].return_value = False
    assert (await _call())["error_type"] == "VersionHistoryDisabled"
    env["find"].assert_not_called()


@pytest.mark.asyncio
async def test_current_version_is_refused_without_writing(
    env: dict[str, Mock],
) -> None:
    env["live"].return_value = 103

    content: dict[str, Any] = await _call()

    assert content["error_type"] == "AlreadyCurrent"
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_purge_race_is_retryable(env: dict[str, Mock]) -> None:
    env["command"].return_value.run.side_effect = ChartPurgedDuringRestoreError([5])

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "RetryableConflict"
    assert content["retryable"] is True
    assert content["removed_chart_ids"] is None


@pytest.mark.asyncio
async def test_restore_refused_by_time_range_limits_names_the_rules(
    env: dict[str, Mock],
) -> None:
    env["command"].return_value.run.side_effect = TimeRangeLimitsRestoreError(
        exceptions=[
            ValidationError(
                {
                    "json_metadata.time_range_limits.max_span": [
                        "Can't be looser than the admin limit (3 months)."
                    ]
                }
            )
        ]
    )

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "TimeRangeLimitsInvalid"
    assert content["error"] == (
        "json_metadata.time_range_limits.max_span: "
        "Can't be looser than the admin limit (3 months)."
    )
    assert content["retryable"] is False


@pytest.mark.asyncio
async def test_restore_with_unverifiable_time_range_limits_is_retryable(
    env: dict[str, Mock],
) -> None:
    env["command"].return_value.run.side_effect = TimeRangeLimitsUnavailableError()

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "TimeRangeLimitsUnavailable"
    assert content["error"] == (
        "Time range limits could not be verified. Retry the request."
    )
    assert content["retryable"] is True


@pytest.mark.asyncio
async def test_externally_managed_dashboard_is_forbidden(
    env: dict[str, Mock],
) -> None:
    env["command"].return_value.run.side_effect = DashboardForbiddenError()

    content: dict[str, Any] = await _call()

    assert content["error_type"] == "Forbidden"
    assert content["permission_denied"] is True


@pytest.mark.asyncio
async def test_claimed_slug_is_a_restore_conflict(env: dict[str, Mock]) -> None:
    """The snapshot's slug has been claimed by another dashboard since:
    the command's conflict error surfaces as RestoreConflict carrying the
    domain message (which names the slug), and retrying as-is cannot
    help, so it is not retryable."""
    env["command"].return_value.run.side_effect = DashboardSlugConflictError(
        "claimed-slug"
    )

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "RestoreConflict"
    assert "claimed-slug" in content["error"]
    assert content["retryable"] is False


@pytest.mark.asyncio
async def test_version_failing_update_validation_is_refused(
    env: dict[str, Mock],
) -> None:
    """A version that fails a check the dashboard update also runs surfaces as
    RestoreRefused with the field-keyed message, not as an internal error."""
    env["command"].return_value.run.side_effect = DashboardLayoutInvalidError(
        exceptions=[
            ValidationError(
                "The native filters reference datasets that are not available: 7",
                field_name="native_filter_configuration",
            )
        ]
    )

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "RestoreRefused"
    assert content["error"] == (
        "native_filter_configuration: The native filters reference datasets "
        "that are not available: 7"
    )
    assert content["retryable"] is False


@pytest.mark.asyncio
async def test_membership_read_failure_before_restore_rolls_back(
    env: dict[str, Mock],
) -> None:
    env["members"].side_effect = OperationalError("x", {}, Exception("boom"))

    content: dict[str, Any] = await _call()

    assert content["error_type"] == "LookupFailed"
    env["rollback"].assert_called_once()
    env["command"].assert_not_called()
