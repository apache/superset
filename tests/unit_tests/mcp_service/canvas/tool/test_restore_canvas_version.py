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

"""Unit tests for the restore_canvas_version MCP tool."""

from collections.abc import Iterator
from typing import Any, TYPE_CHECKING
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID

import pytest
from fastmcp import Client
from sqlalchemy.exc import OperationalError

from superset.canvas.definition.validation import Issue
from superset.canvas.definition.versions import DefinitionVersionError
from superset.commands.canvas.exceptions import (
    CanvasForbiddenError,
    CanvasNotFoundError,
    CanvasUpdateFailedError,
    CanvasVersionNotFoundError,
    DefinitionInvalidError,
)
from superset.commands.canvas.restore_version import RestoreResult
from superset.mcp_service.app import mcp
from superset.versioning.api_helpers import EntityVersionInfo
from tests.unit_tests.mcp_service.conftest import regular_user

if TYPE_CHECKING:
    from fastmcp.client.client import CallToolResult

_FIND: str = "superset.daos.canvas.CanvasDAO.find_by_id_or_uuid"
_FLAG: str = "superset.mcp_service.version_history.is_feature_enabled"
_IS_EDITOR: str = "superset.security_manager.is_editor"
_IS_GUEST: str = "superset.security_manager.is_guest_user"
_CAPTURE: str = "superset.versioning.utils.capture_enabled"
_RESOLVE: str = "superset.daos.version.VersionDAO.resolve_version"
_LIVE: str = "superset.daos.version.VersionDAO.current_live_transaction_id"
_COMMAND: str = "superset.commands.canvas.restore_version.RestoreCanvasVersionCommand"
_VERSION_INFO: str = "superset.versioning.api_helpers.current_entity_version_info"
_ROLLBACK: str = "superset.mcp_service.version_history._rollback"

_CANVAS_UUID: UUID = UUID("11111111-2222-3333-4444-555555555555")
_TARGET: UUID = UUID("aaaaaaaa-0000-0000-0000-000000000003")
_NEW: str = "bbbbbbbb-0000-0000-0000-000000000007"


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[Mock]:
    with patch("superset.mcp_service.auth.get_user_from_request") as get_user:
        get_user.return_value = regular_user(id=1, username="admin")
        yield get_user


def _canvas() -> Mock:
    canvas: Mock = Mock()
    canvas.id = 10
    canvas.uuid = _CANVAS_UUID
    canvas.title = "Exec overview"
    return canvas


def _command_cls() -> MagicMock:
    """The command class, keeping its real exception ClassVars."""
    command: MagicMock = MagicMock()
    command.not_found_exc = (CanvasNotFoundError, CanvasVersionNotFoundError)
    command.forbidden_exc = CanvasForbiddenError
    command.failed_exc = CanvasUpdateFailedError
    # The canvas command reports the new revision and any placements it
    # left out, not the entity.
    command.return_value.run.return_value = RestoreResult(
        revision=5, skipped_placements=["gone-widget"]
    )
    return command


@pytest.fixture
def env() -> Iterator[dict[str, Mock]]:
    """Flag on, editor, capture on, version 3 resolvable, live version 6."""
    command: MagicMock = _command_cls()
    with (
        patch(_FLAG, return_value=True) as flag,
        patch(_IS_GUEST, return_value=False) as guest,
        patch(_IS_EDITOR, return_value=True) as editor,
        patch(_FIND, return_value=_canvas()) as find,
        patch(_CAPTURE, return_value=True) as capture,
        patch(_RESOLVE, return_value=(3, 103)) as resolve,
        patch(_LIVE, return_value=106) as live,
        patch(_COMMAND, command),
        patch(
            _VERSION_INFO,
            return_value=EntityVersionInfo(
                version=7, transaction_id=107, version_uuid=_NEW
            ),
        ) as info,
        patch(_ROLLBACK) as rollback,
        patch("superset.db.session.get", return_value=_canvas()) as reread,
    ):
        yield {
            "flag": flag,
            "guest": guest,
            "editor": editor,
            "find": find,
            "capture": capture,
            "resolve": resolve,
            "live": live,
            "command": command,
            "info": info,
            "rollback": rollback,
            "reread": reread,
        }


async def _call(
    identifier: Any = 10, version_uuid: str = str(_TARGET)
) -> dict[str, Any]:
    async with Client(mcp) as client:
        result: CallToolResult = await client.call_tool(
            "restore_canvas_version",
            {"request": {"identifier": identifier, "version_uuid": version_uuid}},
        )
    return result.structured_content


@pytest.mark.asyncio
async def test_restore_runs_the_command_and_reports_the_new_version(
    env: dict[str, Mock],
) -> None:
    with patch("superset.extensions.event_logger.log_context") as log_context:
        content: dict[str, Any] = await _call()

    assert content["success"] is True
    assert content["object_id"] == 10
    assert content["object_name"] == "Exec overview"
    assert content["restored_to"] == {
        "version_uuid": str(_TARGET),
        "version_number": 3,
    }
    assert content["new_version"] == {"version_uuid": _NEW, "version_number": 7}
    assert content["removed_chart_ids"] is None
    assert content["skipped_chart_ids"] is None
    assert content["skipped_placements"] == ["gone-widget"]
    assert "skipped_placements" in content["message"]
    assert "version 3" in content["message"]
    env["command"].assert_called_once_with(_CANVAS_UUID, _TARGET)
    env["command"].return_value.run.assert_called_once()
    log_context.assert_called_once_with(
        action="mcp.restore_canvas_version", best_effort=True
    )


@pytest.mark.asyncio
async def test_viewer_who_is_not_editor_is_refused(env: dict[str, Mock]) -> None:
    env["editor"].return_value = False

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "Forbidden"
    assert content["permission_denied"] is True
    assert content["object_name"] is None
    assert "Exec overview" not in content["error"]
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_hidden_canvas_is_not_found(env: dict[str, Mock]) -> None:
    env["find"].return_value = None

    content: dict[str, Any] = await _call(identifier=999)

    assert content["success"] is False
    assert content["error_type"] == "NotFound"
    env["find"].assert_called_once_with("999")
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_guest_is_refused_before_lookup(env: dict[str, Mock]) -> None:
    env["guest"].return_value = True

    content: dict[str, Any] = await _call()

    assert content["error_type"] == "GuestNotAllowed"
    env["find"].assert_not_called()
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_flag_off_is_refused_before_lookup(env: dict[str, Mock]) -> None:
    env["flag"].return_value = False

    content: dict[str, Any] = await _call()

    assert content["error_type"] == "VersionHistoryDisabled"
    env["find"].assert_not_called()
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_capture_off_is_reported_explicitly(env: dict[str, Mock]) -> None:
    env["capture"].return_value = False

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "CaptureDisabled"
    assert "read-only" in content["error"]
    env["command"].assert_not_called()


@pytest.mark.parametrize("version_uuid", ["not-a-uuid", str(UUID(int=99))])
@pytest.mark.asyncio
async def test_malformed_or_foreign_version_is_not_found(
    version_uuid: str, env: dict[str, Mock]
) -> None:
    env["resolve"].return_value = None

    content: dict[str, Any] = await _call(version_uuid=version_uuid)

    assert content["success"] is False
    assert content["error_type"] == "VersionNotFound"
    assert "list_canvas_versions" in content["error"]
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_current_version_is_refused_without_writing(
    env: dict[str, Mock],
) -> None:
    env["live"].return_value = 103

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "AlreadyCurrent"
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_externally_managed_canvas_is_forbidden(env: dict[str, Mock]) -> None:
    env["command"].return_value.run.side_effect = CanvasForbiddenError()

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == "Forbidden"
    assert content["permission_denied"] is True
    assert "do not retry" in content["error"].lower()


@pytest.mark.parametrize(
    ("raised", "error_type", "retryable", "passes_text"),
    [
        (CanvasVersionNotFoundError(), "VersionNotFound", False, False),
        (CanvasNotFoundError(), "VersionNotFound", False, False),
        (
            DefinitionVersionError(99, 1),
            "RestoreRefused",
            False,
            True,
        ),
        (
            DefinitionInvalidError(
                "invalid",
                issues=[Issue("/nodes/chart", "Unknown placement")],
            ),
            "RestoreRefused",
            False,
            False,
        ),
        (CanvasUpdateFailedError(), "InternalError", False, False),
        # The real command wraps SQLAlchemy errors in failed_exc; this case
        # guards the fallback for any exception it does not wrap.
        (
            OperationalError("x", {}, Exception("secret dsn")),
            "InternalError",
            False,
            False,
        ),
    ],
)
@pytest.mark.asyncio
async def test_command_failures_map_to_stable_error_types(
    raised: Exception,
    error_type: str,
    retryable: bool,
    passes_text: bool,
    env: dict[str, Mock],
) -> None:
    env["command"].return_value.run.side_effect = raised

    content: dict[str, Any] = await _call()

    assert content["success"] is False
    assert content["error_type"] == error_type
    assert content["retryable"] is retryable
    assert content["new_version"] is None
    if passes_text:
        assert content["error"] == str(raised)
    if isinstance(raised, DefinitionInvalidError):
        assert content["error"] == (
            "That version's definition is no longer valid: "
            "/nodes/chart: Unknown placement"
        )
    assert "secret dsn" not in content["error"]
    if error_type == "InternalError":
        env["rollback"].assert_called()


@pytest.mark.asyncio
async def test_database_error_before_restore_rolls_back(
    env: dict[str, Mock],
) -> None:
    env["resolve"].side_effect = OperationalError("x", {}, Exception("boom"))

    content: dict[str, Any] = await _call()

    assert content["error_type"] == "LookupFailed"
    assert "boom" not in content["error"]
    env["rollback"].assert_called_once()
    env["command"].assert_not_called()


@pytest.mark.asyncio
async def test_failed_read_after_commit_still_reports_success(
    env: dict[str, Mock],
) -> None:
    env["info"].side_effect = OperationalError("x", {}, Exception("boom"))

    content: dict[str, Any] = await _call()

    assert content["success"] is True
    assert content["new_version"] is None
    assert "saved" in content["message"]


@pytest.mark.asyncio
async def test_event_log_failure_after_commit_still_reports_success(
    env: dict[str, Mock],
) -> None:
    with patch(
        "superset.extensions.event_logger.log_with_context",
        side_effect=RuntimeError("log sink down"),
    ):
        content: dict[str, Any] = await _call()

    assert content["success"] is True
    env["command"].return_value.run.assert_called_once()


@pytest.mark.asyncio
async def test_restored_title_is_read_back(env: dict[str, Mock]) -> None:
    """The canvas result carries no entity, so the name after a restore
    that also reverted the title comes from re-reading the row."""
    restored: Mock = _canvas()
    restored.title = "Old title"
    env["reread"].return_value = restored
    env["command"].return_value.run.return_value = RestoreResult(revision=5)

    content: dict[str, Any] = await _call()

    assert content["success"] is True
    assert content["object_name"] == "Old title"
    assert content["skipped_placements"] == []
    assert "skipped_placements" not in content["message"]
