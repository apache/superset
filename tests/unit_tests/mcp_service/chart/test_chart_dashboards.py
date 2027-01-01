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
"""Tests for the dashboards that MCP chart tools report for a chart."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastmcp import Client
from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from superset.connectors.sqla.models import SqlaTable
from superset.daos.chart import ChartDAO
from superset.mcp_service.app import mcp
from superset.mcp_service.chart.schemas import ChartInfo
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.embedded_dashboard import EmbeddedDashboard
from superset.models.slice import Slice
from superset.subjects.models import Subject
from superset.utils import json
from tests.unit_tests.mcp_service.conftest import regular_user

get_chart_info_module = import_module("superset.mcp_service.chart.tool.get_chart_info")
list_charts_module = import_module("superset.mcp_service.chart.tool.list_charts")


@dataclass(frozen=True)
class Persisted:
    shared_chart: int
    lonely_chart: int
    sales: int
    ops: int
    draft: int


@pytest.fixture
def session_engine() -> Engine:
    """Let the tool worker thread use the ``session`` built by this test."""
    return create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[None]:
    user = regular_user()
    user.id = 1
    with (
        patch("superset.mcp_service.auth.get_user_from_request", return_value=user),
        patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
    ):
        yield


@pytest.fixture(autouse=True)
def published_only_access() -> Iterator[None]:
    """Run the real access filter for a user who only sees published dashboards."""
    with (
        patch("superset.security_manager.is_admin", return_value=False),
        patch("superset.security_manager.can_view_all_dashboards", return_value=False),
        patch(
            "superset.security_manager.can_view_all_published_dashboards",
            return_value=True,
        ),
        patch(
            "superset.dashboards.filters._get_user_subject_id",
            return_value=select(Subject.id),
        ),
    ):
        yield


@pytest.fixture
def persisted(session: Session) -> Persisted:
    engine = session.get_bind()
    assert isinstance(engine, Engine)
    Slice.metadata.create_all(engine)

    database = Database(database_name="analytics", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="orders", database=database)
    session.add_all([database, table])
    session.flush()

    def chart(name: str) -> Slice:
        return Slice(
            slice_name=name,
            viz_type="table",
            datasource_type="table",
            datasource_id=table.id,
        )

    shared, lonely = chart("Orders by day"), chart("Not on a dashboard")
    sales = Dashboard(
        dashboard_title="Sales", slug="sales", published=True, slices=[shared]
    )
    ops = Dashboard(dashboard_title="Ops", published=True, slices=[shared])
    draft = Dashboard(dashboard_title="Draft", published=False, slices=[shared])
    trashed = Dashboard(
        dashboard_title="Trashed",
        published=True,
        slices=[shared],
        deleted_at=datetime(2026, 1, 1),
    )
    session.add_all([lonely, sales])
    session.flush()
    session.add_all([ops, draft, trashed])
    session.flush()
    result = Persisted(
        shared_chart=shared.id,
        lonely_chart=lonely.id,
        sales=sales.id,
        ops=ops.id,
        draft=draft.id,
    )
    session.expunge_all()
    return result


def _expected(persisted: Persisted) -> list[dict[str, Any]]:
    found = [
        {"id": persisted.sales, "dashboard_title": "Sales", "path": "sales"},
        {"id": persisted.ops, "dashboard_title": "Ops", "path": str(persisted.ops)},
    ]
    return sorted(found, key=lambda dashboard: dashboard["id"])


def _with_paths(dashboards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace each URL by its last segment, which is the slug or the id."""
    return [
        {
            "id": dashboard["id"],
            "dashboard_title": dashboard["dashboard_title"],
            "path": dashboard["url"].rstrip("/").split("/dashboard/")[1],
        }
        for dashboard in dashboards
    ]


def test_dao_skips_dashboards_the_user_cannot_access(
    session: Session, persisted: Persisted
) -> None:
    found = ChartDAO.get_accessible_dashboards(
        [persisted.shared_chart, persisted.lonely_chart]
    )

    # The unpublished and the trashed dashboard also contain the chart.
    assert list(found) == [persisted.shared_chart]
    assert [row.id for row in found[persisted.shared_chart]] == sorted(
        [persisted.sales, persisted.ops]
    )


def test_dao_lists_unpublished_dashboards_for_admins(
    session: Session, persisted: Persisted
) -> None:
    with patch("superset.security_manager.is_admin", return_value=True):
        found = ChartDAO.get_accessible_dashboards([persisted.shared_chart])

    assert {row.id for row in found[persisted.shared_chart]} == {
        persisted.sales,
        persisted.ops,
        persisted.draft,
    }


@pytest.mark.parametrize("all_datasources", [True, False])
def test_dao_follows_datasource_access_without_explicit_viewers(
    session: Session, persisted: Persisted, all_datasources: bool
) -> None:
    with (
        patch(
            "superset.security_manager.can_view_all_published_dashboards",
            return_value=False,
        ),
        patch(
            "superset.security_manager.can_access_all_datasources",
            return_value=all_datasources,
        ),
        patch("superset.security_manager.get_accessible_databases", return_value=[]),
        patch("superset.security_manager.user_view_menu_names", return_value=set()),
    ):
        found = ChartDAO.get_accessible_dashboards([persisted.shared_chart])

    expected = {persisted.sales, persisted.ops} if all_datasources else set()
    assert {row.id for row in found.get(persisted.shared_chart, [])} == expected


def test_dao_limits_guests_to_the_dashboards_in_their_token(
    session: Session, persisted: Persisted
) -> None:
    embedded = EmbeddedDashboard(allow_domain_list="", dashboard_id=persisted.sales)
    session.add(embedded)
    session.flush()
    guest = SimpleNamespace(resources=[{"type": "dashboard", "id": str(embedded.uuid)}])

    with (
        patch("superset.is_feature_enabled", return_value=True),
        patch(
            "superset.security_manager.get_current_guest_user_if_guest",
            return_value=guest,
        ),
    ):
        found = ChartDAO.get_accessible_dashboards([persisted.shared_chart])

    assert [row.id for row in found[persisted.shared_chart]] == [persisted.sales]


def test_dao_without_charts_runs_no_query() -> None:
    with patch("superset.daos.chart.db.session.query") as query:
        assert ChartDAO.get_accessible_dashboards([]) == {}

    query.assert_not_called()


def test_chart_info_omits_dashboards_that_were_not_looked_up() -> None:
    assert "dashboards" not in ChartInfo(id=1).model_dump()
    assert ChartInfo(id=1, dashboards=[]).model_dump()["dashboards"] == []


def test_chart_info_keeps_a_set_unavailable_reason() -> None:
    chart = ChartInfo(id=1, unavailable_reason="Dataset was deleted")

    assert chart.model_dump()["unavailable_reason"] == "Dataset was deleted"
    assert chart.model_dump(context={"select_columns": ["id"]}) == {
        "id": 1,
        "unavailable_reason": "Dataset was deleted",
    }


def test_chart_info_ignores_a_context_without_select_columns() -> None:
    chart = ChartInfo(id=1, slice_name="Sales")

    assert chart.model_dump(context={"other": True}) == chart.model_dump()


async def _get_chart_info(session: Session, request: dict[str, Any]) -> dict[str, Any]:
    def find(identifier: int, **_: Any) -> Slice | None:
        return session.query(Slice).filter(Slice.id == identifier).one_or_none()

    with (
        patch.object(
            get_chart_info_module,
            "validate_chart_dataset",
            return_value=SimpleNamespace(is_valid=True, warnings=[]),
        ),
        patch("superset.daos.chart.ChartDAO.find_by_id", side_effect=find),
    ):
        async with Client(mcp) as client:
            response = await client.call_tool("get_chart_info", {"request": request})
    return json.loads(response.content[0].text)


@pytest.mark.asyncio
async def test_get_chart_info_returns_dashboards_by_default(
    session: Session, persisted: Persisted
) -> None:
    shared = await _get_chart_info(session, {"identifier": persisted.shared_chart})
    lonely = await _get_chart_info(session, {"identifier": persisted.lonely_chart})

    assert _with_paths(shared["dashboards"]) == _expected(persisted)
    assert lonely["dashboards"] == []


@pytest.mark.asyncio
async def test_get_chart_info_skips_lookup_when_not_selected(
    session: Session, persisted: Persisted
) -> None:
    with patch.object(ChartDAO, "get_accessible_dashboards") as lookup:
        result = await _get_chart_info(
            session,
            {"identifier": persisted.shared_chart, "select_columns": ["id"]},
        )

    assert result == {"id": persisted.shared_chart}
    lookup.assert_not_called()


@pytest.fixture(params=["rbac", "token scope"])
def without_dashboard_read(request: pytest.FixtureRequest) -> Iterator[None]:
    """Let the caller read charts but not dashboards."""
    if request.param == "rbac":
        with (
            patch.dict("flask.current_app.config", {"MCP_RBAC_ENABLED": True}),
            patch(
                "superset.security_manager.can_access",
                side_effect=lambda _permission, view: view != "Dashboard",
            ),
        ):
            yield
    else:
        with patch(
            "superset.mcp_service.auth._get_token_scopes",
            return_value={"superset:chart:read"},
        ):
            yield


async def _list_charts(request: dict[str, Any]) -> dict[str, Any]:
    with (
        patch.object(ChartDAO, "base_filter", None),
        patch.object(
            list_charts_module, "user_can_view_data_model_metadata", return_value=True
        ),
    ):
        async with Client(mcp) as client:
            response = await client.call_tool("list_charts", {"request": request})
    return json.loads(response.content[0].text)


@pytest.mark.asyncio
@pytest.mark.parametrize("select_columns", [["dashboards"], ["id", "dashboards"]])
async def test_list_charts_returns_dashboards_with_one_query(
    session: Session, persisted: Persisted, select_columns: list[str]
) -> None:
    statements: list[str] = []
    engine = session.get_bind()

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if "dashboard_slices" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        data = await _list_charts(
            {
                "select_columns": select_columns,
                "order_column": "id",
                "order_direction": "asc",
            }
        )
    finally:
        event.remove(engine, "before_cursor_execute", record)

    by_count = sorted(data["charts"], key=lambda chart: len(chart["dashboards"]))
    assert by_count[0]["dashboards"] == []
    assert _with_paths(by_count[1]["dashboards"]) == _expected(persisted)
    assert all(set(chart) == set(select_columns) for chart in data["charts"])
    assert data["columns_loaded"] == select_columns
    # Neither one query per chart nor an eager load of the whole relationship.
    assert len(statements) == 1


@pytest.mark.asyncio
async def test_list_charts_does_not_look_up_dashboards_by_default(
    session: Session, persisted: Persisted
) -> None:
    with patch.object(ChartDAO, "get_accessible_dashboards") as lookup:
        data = await _list_charts({})

    lookup.assert_not_called()
    assert all("dashboards" not in chart for chart in data["charts"])
    assert "dashboards" in data["columns_available"]


@pytest.mark.asyncio
async def test_chart_tools_omit_dashboards_without_dashboard_read(
    session: Session, persisted: Persisted, without_dashboard_read: None
) -> None:
    with patch.object(ChartDAO, "get_accessible_dashboards") as lookup:
        info = await _get_chart_info(session, {"identifier": persisted.shared_chart})
        listed = await _list_charts({"select_columns": ["id", "dashboards"]})

    assert info["id"] == persisted.shared_chart
    assert "dashboards" not in info
    assert listed["charts"]
    assert all("dashboards" not in chart for chart in listed["charts"])
    assert listed["columns_loaded"] == ["id"]
    lookup.assert_not_called()


@pytest.mark.asyncio
async def test_list_charts_loads_a_selected_datasource_type_once(
    session: Session, persisted: Persisted
) -> None:
    with patch.object(ChartDAO, "list", wraps=ChartDAO.list) as dao_list:
        data = await _list_charts({"select_columns": ["id", "datasource_type"]})

    assert data["charts"]
    assert all(chart["datasource_type"] == "table" for chart in data["charts"])
    assert dao_list.call_args.kwargs["columns"] == ["id", "datasource_type"]


UNKNOWN_DASHBOARD = 999_999


@pytest.fixture
def draft_only_chart(session: Session, persisted: Persisted) -> int:
    """A chart whose only dashboard is the unpublished one."""
    draft = session.query(Dashboard).filter(Dashboard.id == persisted.draft).one()
    chart = Slice(
        slice_name="Only on the draft",
        viz_type="table",
        datasource_type="table",
        datasource_id=draft.slices[0].datasource_id,
    )
    draft.slices.append(chart)
    session.flush()
    chart_id = chart.id
    session.expunge_all()
    return chart_id


@pytest.fixture
def guest_of_sales(session: Session, persisted: Persisted) -> Iterator[None]:
    """An embedded guest whose token names only the Sales dashboard."""
    embedded = EmbeddedDashboard(allow_domain_list="", dashboard_id=persisted.sales)
    session.add(embedded)
    session.flush()
    guest = SimpleNamespace(resources=[{"type": "dashboard", "id": str(embedded.uuid)}])
    session.expunge_all()
    with (
        patch(
            "superset.is_feature_enabled",
            side_effect=lambda flag: flag == "EMBEDDED_SUPERSET",
        ),
        patch("superset.security_manager.is_guest_user", return_value=True),
        patch(
            "superset.security_manager.get_current_guest_user_if_guest",
            return_value=guest,
        ),
        # The guest role reads charts but not dashboards.
        patch.dict("flask.current_app.config", {"MCP_RBAC_ENABLED": True}),
        patch(
            "superset.security_manager.can_access",
            side_effect=lambda _permission, view: view != "Dashboard",
        ),
    ):
        yield


def _dashboards_filter(opr: str, value: Any) -> dict[str, Any]:
    return {
        "select_columns": ["id"],
        "filters": [{"col": "dashboards", "opr": opr, "value": value}],
    }


def _chart_ids(data: dict[str, Any]) -> set[int]:
    return {chart["id"] for chart in data["charts"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opr", "dashboards", "expected"),
    [
        ("eq", "sales", {"shared"}),
        ("eq", "draft", set()),
        ("eq", "unknown", set()),
        ("ne", "sales", {"lonely", "draft_only"}),
        ("ne", "draft", {"shared", "lonely", "draft_only"}),
        ("ne", "unknown", {"shared", "lonely", "draft_only"}),
        ("in", ["sales", "draft"], {"shared"}),
        ("in", ["draft"], set()),
        ("in", ["unknown"], set()),
        ("nin", ["sales", "draft"], {"lonely", "draft_only"}),
        ("nin", ["draft"], {"shared", "lonely", "draft_only"}),
        ("nin", ["unknown"], {"shared", "lonely", "draft_only"}),
        ("is_null", "unknown", {"lonely", "draft_only"}),
        ("is_not_null", "unknown", {"shared"}),
    ],
)
async def test_list_charts_dashboards_filter_only_matches_accessible_dashboards(
    session: Session,
    persisted: Persisted,
    draft_only_chart: int,
    opr: str,
    dashboards: str | list[str],
    expected: set[str],
) -> None:
    ids = {
        "sales": persisted.sales,
        "draft": persisted.draft,
        "unknown": UNKNOWN_DASHBOARD,
    }
    charts = {
        "shared": persisted.shared_chart,
        "lonely": persisted.lonely_chart,
        "draft_only": draft_only_chart,
    }
    value = (
        [ids[name] for name in dashboards]
        if isinstance(dashboards, list)
        else ids[dashboards]
    )

    data = await _list_charts(_dashboards_filter(opr, value))

    assert _chart_ids(data) == {charts[name] for name in expected}
    assert data["total_count"] == len(expected)


@pytest.mark.asyncio
async def test_list_charts_dashboards_filter_combines_with_other_filters(
    session: Session, persisted: Persisted, draft_only_chart: int
) -> None:
    data = await _list_charts(
        {
            "select_columns": ["id"],
            "filters": [
                {"col": "dashboards", "opr": "ne", "value": persisted.sales},
                {"col": "dashboards", "opr": "is_null", "value": True},
                {"col": "slice_name", "opr": "sw", "value": "Only"},
            ],
        }
    )

    assert _chart_ids(data) == {draft_only_chart}
    assert [item["col"] for item in data["filters_applied"]] == [
        "dashboards",
        "dashboards",
        "slice_name",
    ]


@pytest.mark.asyncio
async def test_list_charts_dashboards_filter_lists_unpublished_for_admins(
    session: Session, persisted: Persisted, draft_only_chart: int
) -> None:
    with patch("superset.security_manager.is_admin", return_value=True):
        data = await _list_charts(_dashboards_filter("eq", persisted.draft))

    assert _chart_ids(data) == {persisted.shared_chart, draft_only_chart}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opr", "value"),
    [("sw", "1"), ("like", "1"), ("gt", 1), ("eq", [1, 2]), ("ne", [1, 2])],
)
async def test_list_charts_dashboards_filter_still_rejects_other_shapes(
    session: Session, persisted: Persisted, opr: str, value: Any
) -> None:
    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="relationship column 'dashboards'"):
        await _list_charts(_dashboards_filter(opr, value))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opr", "value"),
    [
        ("eq", "sales"),
        ("eq", "draft"),
        ("eq", "unknown"),
        ("ne", "sales"),
        ("in", ["sales", "draft"]),
        ("nin", ["sales"]),
        ("is_null", "unknown"),
        ("is_not_null", "unknown"),
    ],
)
async def test_list_charts_dashboards_filter_needs_dashboard_read(
    session: Session,
    persisted: Persisted,
    without_dashboard_read: None,
    opr: str,
    value: str | list[str],
) -> None:
    ids = {
        "sales": persisted.sales,
        "draft": persisted.draft,
        "unknown": UNKNOWN_DASHBOARD,
    }
    resolved = [ids[name] for name in value] if isinstance(value, list) else ids[value]

    with patch.object(ChartDAO, "list", wraps=ChartDAO.list) as dao_list:
        data = await _list_charts(_dashboards_filter(opr, resolved))

    assert "charts" not in data
    assert data["error"] == (
        "You don't have permission to read dashboards, so charts can't be "
        "filtered by dashboard."
    )
    assert data["error_type"] == "DashboardNotAccessible"
    dao_list.assert_not_called()


@pytest.mark.asyncio
async def test_list_charts_other_filters_work_without_dashboard_read(
    session: Session, persisted: Persisted, without_dashboard_read: None
) -> None:
    data = await _list_charts(
        {
            "select_columns": ["id"],
            "filters": [{"col": "slice_name", "opr": "sw", "value": "Orders"}],
        }
    )

    assert _chart_ids(data) == {persisted.shared_chart}


@pytest.mark.asyncio
async def test_list_charts_dashboards_filter_keeps_a_guests_own_dashboards(
    session: Session, persisted: Persisted, guest_of_sales: None
) -> None:
    own = await _list_charts(_dashboards_filter("eq", persisted.sales))
    other = await _list_charts(_dashboards_filter("eq", persisted.ops))
    unknown = await _list_charts(_dashboards_filter("eq", UNKNOWN_DASHBOARD))

    assert _chart_ids(own) == {persisted.shared_chart}
    assert other["charts"] == unknown["charts"] == []


def _dashboard_error(result: dict[str, Any], dashboard_id: int) -> dict[str, Any]:
    """The error with the requested id masked, to compare across dashboards."""
    return {
        "error": result["error"].replace(str(dashboard_id), "<id>"),
        "error_type": result["error_type"],
    }


@pytest.mark.asyncio
async def test_get_chart_info_dashboard_id_resolves_an_accessible_dashboard(
    session: Session, persisted: Persisted
) -> None:
    result = await _get_chart_info(
        session,
        {"identifier": persisted.shared_chart, "dashboard_id": persisted.sales},
    )
    not_on_it = await _get_chart_info(
        session,
        {"identifier": persisted.lonely_chart, "dashboard_id": persisted.sales},
    )

    assert result["id"] == persisted.shared_chart
    assert "error" not in result
    assert not_on_it["error_type"] == "ChartNotOnDashboard"


@pytest.mark.asyncio
@pytest.mark.parametrize("chart", ["shared_chart", "lonely_chart"])
async def test_get_chart_info_dashboard_id_treats_inaccessible_as_missing(
    session: Session, persisted: Persisted, chart: str
) -> None:
    identifier = getattr(persisted, chart)
    draft = await _get_chart_info(
        session, {"identifier": identifier, "dashboard_id": persisted.draft}
    )
    unknown = await _get_chart_info(
        session, {"identifier": identifier, "dashboard_id": UNKNOWN_DASHBOARD}
    )

    assert unknown["error_type"] == "DashboardNotFound"
    assert str(UNKNOWN_DASHBOARD) in unknown["error"]
    assert _dashboard_error(draft, persisted.draft) == _dashboard_error(
        unknown, UNKNOWN_DASHBOARD
    )


@pytest.mark.asyncio
async def test_get_chart_info_dashboard_id_applies_the_dashboard_access_filter(
    session: Session, persisted: Persisted
) -> None:
    """The list filter decides on its own, before ``raise_for_access`` runs."""
    with patch("superset.security_manager.raise_for_access") as raise_for_access:
        draft = await _get_chart_info(
            session,
            {"identifier": persisted.shared_chart, "dashboard_id": persisted.draft},
        )
        unknown = await _get_chart_info(
            session,
            {"identifier": persisted.shared_chart, "dashboard_id": UNKNOWN_DASHBOARD},
        )

    assert _dashboard_error(draft, persisted.draft) == _dashboard_error(
        unknown, UNKNOWN_DASHBOARD
    )
    assert all(
        "dashboard" not in call.kwargs for call in raise_for_access.call_args_list
    )


@pytest.mark.asyncio
async def test_get_chart_info_dashboard_id_honors_raise_for_access(
    session: Session, persisted: Persisted
) -> None:
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    denied = SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.DASHBOARD_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )
    with patch("superset.security_manager.raise_for_access", side_effect=denied):
        refused = await _get_chart_info(
            session,
            {"identifier": persisted.shared_chart, "dashboard_id": persisted.sales},
        )
    unknown = await _get_chart_info(
        session,
        {"identifier": persisted.shared_chart, "dashboard_id": UNKNOWN_DASHBOARD},
    )

    assert _dashboard_error(refused, persisted.sales) == _dashboard_error(
        unknown, UNKNOWN_DASHBOARD
    )


@pytest.mark.asyncio
async def test_get_chart_info_dashboard_id_needs_dashboard_read(
    session: Session, persisted: Persisted, without_dashboard_read: None
) -> None:
    results = [
        await _get_chart_info(
            session, {"identifier": persisted.shared_chart, "dashboard_id": dashboard}
        )
        for dashboard in (persisted.sales, persisted.draft, UNKNOWN_DASHBOARD)
    ]
    plain = await _get_chart_info(session, {"identifier": persisted.shared_chart})

    assert [(result["error"], result["error_type"]) for result in results] == [
        (
            "You don't have permission to read dashboards, so dashboard_id "
            "can't be used.",
            "DashboardNotAccessible",
        )
    ] * 3
    assert all("id" not in result for result in results)
    assert plain["id"] == persisted.shared_chart


@pytest.mark.asyncio
async def test_get_chart_info_dashboard_id_keeps_a_guests_own_dashboards(
    session: Session, persisted: Persisted, guest_of_sales: None
) -> None:
    with patch.object(ChartDAO, "base_filter", None):
        own = await _get_chart_info(
            session,
            {"identifier": persisted.shared_chart, "dashboard_id": persisted.sales},
        )
        other = await _get_chart_info(
            session,
            {"identifier": persisted.shared_chart, "dashboard_id": persisted.ops},
        )
        unknown = await _get_chart_info(
            session,
            {"identifier": persisted.shared_chart, "dashboard_id": UNKNOWN_DASHBOARD},
        )

    assert own["id"] == persisted.shared_chart
    assert "error" not in own
    assert _dashboard_error(other, persisted.ops) == _dashboard_error(
        unknown, UNKNOWN_DASHBOARD
    )
