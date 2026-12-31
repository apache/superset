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

"""Unit tests for the list_*_versions MCP tools.

The chart, dashboard and canvas tools share one implementation
(``list_object_versions``) and one response shape, so their behaviour is
tested once here, parametrized over the object type. Only the lookup
(the DAO and the attribute carrying the display name) and the example
change differ per type. Restore behaviour that genuinely differs per
type (dashboard chart membership, canvas skipped placements and
definition errors) stays in the per-type restore test files.
"""

from collections.abc import Iterator
from datetime import datetime
from typing import Any, NamedTuple, TYPE_CHECKING
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from fastmcp import Client

from superset.mcp_service.app import mcp
from tests.unit_tests.mcp_service.conftest import regular_user

if TYPE_CHECKING:
    from fastmcp.client.client import CallToolResult

_LIST: str = "superset.daos.version.VersionDAO.list_versions"
_FLAG: str = "superset.mcp_service.version_history.is_feature_enabled"
_IS_EDITOR: str = "superset.security_manager.is_editor"
_IS_GUEST: str = "superset.security_manager.is_guest_user"
_DATA_MODEL: str = "superset.mcp_service.privacy.user_can_view_data_model_metadata"

_UUID: UUID = UUID("11111111-2222-3333-4444-555555555555")


class _Spec(NamedTuple):
    """What differs between the versioned object types."""

    tool: str
    find: str
    name_attr: str
    name: str
    # A name/slug is not an identifier for any of the tools.
    slug: str
    # An example recorded change, and a word from it that must not leak
    # to a caller without data-model access.
    change_path: list[str]
    hidden_word: str


_SPECS: list[Any] = [
    pytest.param(
        _Spec(
            tool="list_chart_versions",
            find="superset.daos.chart.ChartDAO.find_by_id_or_uuid",
            name_attr="slice_name",
            name="Revenue by region",
            slug="a-chart-name",
            change_path=["params", "adhoc_filters", "country"],
            hidden_word="country",
        ),
        id="chart",
    ),
    pytest.param(
        _Spec(
            tool="list_dashboard_versions",
            find="superset.daos.dashboard.DashboardDAO.find_by_id_or_uuid",
            name_attr="dashboard_title",
            name="Revenue by region",
            slug="a-dashboard-slug",
            change_path=["params", "adhoc_filters", "country"],
            hidden_word="country",
        ),
        id="dashboard",
    ),
    pytest.param(
        _Spec(
            tool="list_canvas_versions",
            find="superset.daos.canvas.CanvasDAO.find_by_id_or_uuid",
            name_attr="title",
            name="Exec overview",
            slug="exec-overview",
            change_path=["nodes", "revenue-trend", "layout"],
            hidden_word="revenue-trend",
        ),
        id="canvas",
    ),
]


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[Mock]:
    with patch("superset.mcp_service.auth.get_user_from_request") as get_user:
        get_user.return_value = regular_user(id=1, username="admin")
        yield get_user


@pytest.fixture(params=_SPECS)
def spec(request: pytest.FixtureRequest) -> _Spec:
    return request.param


@pytest.fixture
def gates() -> Iterator[dict[str, Mock]]:
    """Flag on, caller signed in (not a guest) and an editor."""
    with (
        patch(_FLAG, return_value=True) as flag,
        patch(_IS_GUEST, return_value=False) as guest,
        patch(_IS_EDITOR, return_value=True) as editor,
        patch(_DATA_MODEL, return_value=True) as data_model,
    ):
        yield {
            "flag": flag,
            "guest": guest,
            "editor": editor,
            "data_model": data_model,
        }


def _obj(spec: _Spec) -> Mock:
    obj: Mock = Mock()
    obj.id = 10
    obj.uuid = _UUID
    setattr(obj, spec.name_attr, spec.name)
    return obj


def _row(spec: _Spec, n: int) -> dict[str, Any]:
    return {
        "version_uuid": UUID(int=n),
        "version_number": n,
        "transaction_id": 100 + n,
        "operation_type": "update",
        "issued_at": datetime(2026, 12, 5, 14, n),
        "changed_by": {"id": 7, "first_name": "Jane", "last_name": "Doe"},
        "changes": [
            {
                "kind": "filter",
                "operation": "edit",
                "path": spec.change_path,
                "from_value": "CA",
                "to_value": "US",
            }
        ],
    }


async def _call(spec: _Spec, request: dict[str, Any]) -> dict[str, Any]:
    async with Client(mcp) as client:
        result: CallToolResult = await client.call_tool(spec.tool, {"request": request})
    return result.structured_content


@pytest.mark.asyncio
async def test_editor_gets_newest_first_history(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    with (
        patch(spec.find, return_value=_obj(spec)),
        patch(_LIST, return_value=[_row(spec, 0), _row(spec, 1)]) as list_versions,
    ):
        content: dict[str, Any] = await _call(spec, {"identifier": 10})

    assert content["success"] is True
    assert content["object_id"] == 10
    assert content["object_uuid"] == str(_UUID)
    assert content["object_name"] == spec.name
    assert content["total_count"] == 2
    newest: dict[str, Any] = content["versions"][0]
    assert newest["version_number"] == 1
    assert newest["is_current"] is True
    assert newest["changed_by"] == "Jane Doe"
    assert newest["previous_version_uuid"] == str(UUID(int=0))
    assert newest["changes"][0]["to_value"] == '"US"'
    assert "id" not in str(newest["changed_by"])
    list_versions.assert_called_once()
    assert list_versions.call_args.args[1] == _UUID


@pytest.mark.asyncio
async def test_lookup_by_uuid_uses_rbac_filtered_dao(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    with (
        patch(spec.find, return_value=_obj(spec)) as find,
        patch(_LIST, return_value=[_row(spec, 0)]),
    ):
        content: dict[str, Any] = await _call(spec, {"identifier": str(_UUID)})

    assert content["success"] is True
    # No bypass flags: soft-deleted and RBAC-hidden objects are out of scope.
    find.assert_called_once_with(str(_UUID))


@pytest.mark.asyncio
async def test_empty_history_explains_when_versions_appear(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    with patch(spec.find, return_value=_obj(spec)), patch(_LIST, return_value=[]):
        content: dict[str, Any] = await _call(spec, {"identifier": 10})

    assert content["success"] is True
    assert content["total_count"] == 0
    assert content["versions"] == []
    assert "next save" in content["message"]


@pytest.mark.asyncio
async def test_viewer_who_is_not_editor_is_refused_without_history(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    gates["editor"].return_value = False
    with (
        patch(spec.find, return_value=_obj(spec)),
        patch(_LIST) as list_versions,
    ):
        content: dict[str, Any] = await _call(spec, {"identifier": 10})

    assert content["success"] is False
    assert content["error_type"] == "Forbidden"
    assert content["permission_denied"] is True
    assert content["versions"] == []
    assert content["object_name"] is None
    assert spec.name not in content["error"]
    list_versions.assert_not_called()


@pytest.mark.asyncio
async def test_hidden_or_missing_object_is_not_found(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    with patch(spec.find, return_value=None) as find, patch(_LIST) as list_versions:
        content: dict[str, Any] = await _call(spec, {"identifier": 999})

    assert content["success"] is False
    assert content["error_type"] == "NotFound"
    assert content["permission_denied"] is False
    assert "999" in content["error"]
    find.assert_called_once_with("999")
    list_versions.assert_not_called()


@pytest.mark.asyncio
async def test_guest_is_refused_before_any_lookup(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    gates["guest"].return_value = True
    with patch(spec.find) as find:
        content: dict[str, Any] = await _call(spec, {"identifier": 10})

    assert content["success"] is False
    assert content["error_type"] == "GuestNotAllowed"
    find.assert_not_called()


@pytest.mark.asyncio
async def test_flag_off_is_refused_before_any_lookup(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    gates["flag"].return_value = False
    with patch(spec.find) as find:
        content: dict[str, Any] = await _call(spec, {"identifier": 10})

    assert content["success"] is False
    assert content["error_type"] == "VersionHistoryDisabled"
    gates["flag"].assert_called_with("VERSION_HISTORY")
    gates["guest"].assert_not_called()
    find.assert_not_called()


@pytest.mark.asyncio
async def test_database_error_during_lookup_is_reported(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    from sqlalchemy.exc import OperationalError

    with (
        patch(spec.find, side_effect=OperationalError("x", {}, Exception("boom"))),
        patch("superset.db.session.rollback") as rollback,
    ):
        content: dict[str, Any] = await _call(spec, {"identifier": 10})

    assert content["success"] is False
    assert content["error_type"] == "LookupFailed"
    assert "boom" not in content["error"]
    rollback.assert_called_once()


@pytest.mark.asyncio
async def test_paging_is_passed_through(spec: _Spec, gates: dict[str, Mock]) -> None:
    rows: list[dict[str, Any]] = [_row(spec, n) for n in range(5)]
    with patch(spec.find, return_value=_obj(spec)), patch(_LIST, return_value=rows):
        content: dict[str, Any] = await _call(
            spec, {"identifier": 10, "page": 2, "page_size": 2}
        )

    assert [v["version_number"] for v in content["versions"]] == [2, 1]
    assert content["page"] == 2
    assert content["page_size"] == 2
    assert content["has_more"] is True


@pytest.mark.parametrize("identifier_kind", ["bool", "slug"])
@pytest.mark.asyncio
async def test_identifier_must_be_an_id_or_uuid(
    identifier_kind: str, spec: _Spec, gates: dict[str, Mock]
) -> None:
    from fastmcp.exceptions import ToolError

    identifier: Any = True if identifier_kind == "bool" else spec.slug
    with patch(spec.find) as find, pytest.raises(ToolError):
        await _call(spec, {"identifier": identifier})
    find.assert_not_called()


@pytest.mark.asyncio
async def test_values_are_hidden_without_data_model_access(
    spec: _Spec, gates: dict[str, Mock]
) -> None:
    gates["data_model"].return_value = False
    with (
        patch(spec.find, return_value=_obj(spec)),
        patch(_LIST, return_value=[_row(spec, 0)]),
    ):
        content: dict[str, Any] = await _call(spec, {"identifier": 10})

    change: dict[str, Any] = content["versions"][0]["changes"][0]
    assert content["success"] is True
    assert change["path"] == []
    assert change["from_value"] is None
    assert change["to_value"] is None
    assert spec.hidden_word not in str(content)
    assert "hidden" in content["message"]
