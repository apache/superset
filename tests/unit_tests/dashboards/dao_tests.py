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

from collections.abc import Iterator
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.utils import json

LIMITS = {
    "schema_version": 1,
    "max_span": {"quantity": 90, "time_grain": "P1D"},
    "max_look_back": {"quantity": 13, "time_grain": "P1M"},
    "max_look_forward": {"quantity": 0, "time_grain": "P1D"},
}


@pytest.fixture
def session_with_data(session: Session) -> Iterator[Session]:
    from superset.models.core import FavStar  # noqa: F401
    from superset.models.dashboard import Dashboard

    engine = session.get_bind()
    Dashboard.metadata.create_all(engine)  # pylint: disable=no-member

    dashboard_obj = Dashboard(
        id=100,
        dashboard_title="test_dashboard",
        slug="test_slug",
        slices=[],
        published=True,
    )

    session.add(dashboard_obj)
    session.commit()
    yield session
    session.rollback()


@pytest.fixture
def current_user_id(mocker: MockerFixture) -> int:
    """Patch the current user, since favorites belong to a user."""
    mocker.patch("superset.daos.dashboard.get_user_id", return_value=1)
    return 1


def test_add_favorite(session_with_data: Session, current_user_id: int) -> None:
    from superset.daos.dashboard import DashboardDAO

    dashboard = DashboardDAO.find_by_id(100, skip_base_filter=True)
    assert dashboard is not None
    assert len(DashboardDAO.favorited_ids([dashboard])) == 0

    DashboardDAO.add_favorite(dashboard)
    assert len(DashboardDAO.favorited_ids([dashboard])) == 1

    DashboardDAO.add_favorite(dashboard)
    assert len(DashboardDAO.favorited_ids([dashboard])) == 1


def test_remove_favorite(session_with_data: Session, current_user_id: int) -> None:
    from superset.daos.dashboard import DashboardDAO

    dashboard = DashboardDAO.find_by_id(100, skip_base_filter=True)
    assert dashboard is not None
    assert len(DashboardDAO.favorited_ids([dashboard])) == 0

    DashboardDAO.add_favorite(dashboard)
    assert len(DashboardDAO.favorited_ids([dashboard])) == 1

    DashboardDAO.remove_favorite(dashboard)
    assert len(DashboardDAO.favorited_ids([dashboard])) == 0

    DashboardDAO.remove_favorite(dashboard)
    assert len(DashboardDAO.favorited_ids([dashboard])) == 0


def _favstar_rows(session: Session) -> int:
    from superset.models.core import FavStar, FavStarClassName

    return (
        session.query(FavStar)
        .filter(FavStar.class_name == FavStarClassName.DASHBOARD)
        .count()
    )


def test_add_favorite_twice_keeps_one_row(
    session_with_data: Session, current_user_id: int
) -> None:
    """
    Favoriting twice stores one row, does not raise, and leaves the session
    usable with earlier pending changes intact.
    """
    from superset.daos.dashboard import DashboardDAO

    dashboard = DashboardDAO.find_by_id(100, skip_base_filter=True)
    assert dashboard is not None
    dashboard.dashboard_title = "renamed"

    DashboardDAO.add_favorite(dashboard)
    DashboardDAO.add_favorite(dashboard)
    session_with_data.commit()

    assert _favstar_rows(session_with_data) == 1
    reloaded = DashboardDAO.find_by_id(100, skip_base_filter=True)
    assert reloaded is not None
    assert reloaded.dashboard_title == "renamed"


def test_add_favorite_without_user_is_a_noop(session_with_data: Session) -> None:
    """
    With no user id nothing is stored: NULL user ids never collide in the
    unique constraint, so they would pile up.
    """
    from superset.daos.dashboard import DashboardDAO

    dashboard = DashboardDAO.find_by_id(100, skip_base_filter=True)
    assert dashboard is not None

    DashboardDAO.add_favorite(dashboard)
    DashboardDAO.add_favorite(dashboard)

    assert _favstar_rows(session_with_data) == 0


def test_remove_favorite_removes_duplicate_rows(
    session_with_data: Session, current_user_id: int
) -> None:
    """
    remove_favorite deletes every matching row, so duplicates left on a
    database without the unique constraint do not make it raise.
    """
    from sqlalchemy import Column, MetaData, Table

    from superset.daos.dashboard import DashboardDAO
    from superset.models.core import FavStar, FavStarClassName

    # Rebuild favstar without the unique constraint, as on a database that has
    # not run the migration adding it.
    engine = session_with_data.get_bind()
    FavStar.__table__.drop(engine)  # pylint: disable=no-member
    unconstrained = MetaData()
    Table(
        "favstar",
        unconstrained,
        *(
            Column(c.name, c.type, primary_key=c.primary_key)
            for c in FavStar.__table__.columns  # pylint: disable=no-member
        ),
    )
    unconstrained.create_all(engine)

    dashboard = DashboardDAO.find_by_id(100, skip_base_filter=True)
    assert dashboard is not None
    for _ in range(2):
        session_with_data.add(
            FavStar(
                class_name=FavStarClassName.DASHBOARD,
                obj_id=dashboard.id,
                user_id=current_user_id,
            )
        )
    session_with_data.commit()
    assert _favstar_rows(session_with_data) == 2

    DashboardDAO.remove_favorite(dashboard)

    assert _favstar_rows(session_with_data) == 0


def dashboard_with_time_range_limits() -> Any:
    from superset.models.dashboard import Dashboard

    return Dashboard(
        json_metadata=json.dumps(
            {"time_range_limits": LIMITS, "native_filter_configuration": []}
        )
    )


def test_set_dash_metadata_keeps_time_range_limits() -> None:
    from superset.daos.dashboard import DashboardDAO

    dashboard = dashboard_with_time_range_limits()

    DashboardDAO.set_dash_metadata(dashboard, data={"color_scheme": "supersetColors"})

    metadata = json.loads(dashboard.json_metadata)
    assert metadata["time_range_limits"] == LIMITS
    assert metadata["color_scheme"] == "supersetColors"


def test_update_native_filters_config_keeps_time_range_limits() -> None:
    from superset.daos.dashboard import DashboardDAO

    dashboard = dashboard_with_time_range_limits()

    DashboardDAO.update_native_filters_config(
        dashboard, {"modified": [{"id": "NATIVE_FILTER-1", "name": "Filter"}]}
    )

    metadata = json.loads(dashboard.json_metadata)
    assert metadata["time_range_limits"] == LIMITS
    assert metadata["native_filter_configuration"] == [
        {"id": "NATIVE_FILTER-1", "name": "Filter"}
    ]


def test_update_chart_customizations_config_keeps_time_range_limits() -> None:
    from superset.daos.dashboard import DashboardDAO

    dashboard = dashboard_with_time_range_limits()

    DashboardDAO.update_chart_customizations_config(
        dashboard, {"modified": [{"id": "CHART_CUSTOMIZATION-1"}]}
    )

    metadata = json.loads(dashboard.json_metadata)
    assert metadata["time_range_limits"] == LIMITS
    assert metadata["chart_customization_config"] == [{"id": "CHART_CUSTOMIZATION-1"}]


def test_update_colors_config_keeps_time_range_limits() -> None:
    from superset.daos.dashboard import DashboardDAO

    dashboard = dashboard_with_time_range_limits()

    DashboardDAO.update_colors_config(dashboard, {"color_scheme": "supersetColors"})

    metadata = json.loads(dashboard.json_metadata)
    assert metadata["time_range_limits"] == LIMITS
    assert metadata["color_scheme"] == "supersetColors"


def span(quantity: int) -> dict[str, Any]:
    return {**LIMITS, "max_span": {"quantity": quantity, "time_grain": "P1W"}}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"time_range_limits": span(5)}, span(5)),
        ({}, span(20)),
        ({"time_range_limits": None}, None),
    ],
    ids=["body-override", "no-key", "null"],
)
def test_copy_dashboard_takes_the_limits_from_the_body(
    session: Session, mocker: MockerFixture, body: dict[str, Any], expected: Any
) -> None:
    from superset.daos.dashboard import DashboardDAO
    from superset.models.dashboard import Dashboard

    Dashboard.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch("superset.daos.dashboard.g", user=None)
    mocker.patch(
        "superset.daos.dashboard.security_manager.is_editor", return_value=True
    )
    original = Dashboard(
        dashboard_title="original",
        json_metadata=json.dumps(
            {"time_range_limits": span(20), "color_scheme": "supersetColors"}
        ),
    )

    copied = DashboardDAO.copy_dashboard(
        original,
        {"dashboard_title": "copy", "json_metadata": json.dumps(body)},
    )

    metadata = json.loads(copied.json_metadata)
    assert metadata.get("time_range_limits") == expected
    assert ("time_range_limits" in metadata) is (expected is not None)
    assert json.loads(original.json_metadata)["time_range_limits"] == span(20)


@pytest.mark.parametrize(
    ("first_is_save", "second_is_save"), [(False, False), (True, False), (False, True)]
)
def test_color_sync_preserves_keys_committed_after_its_read(
    session_with_data: Session,
    first_is_save: bool,
    second_is_save: bool,
) -> None:
    """Two stale readers changing different color keys retain both updates."""
    from superset.daos.dashboard import DashboardDAO
    from superset.models.dashboard import Dashboard
    from superset.utils import json

    first: Dashboard = session_with_data.query(Dashboard).filter_by(id=100).one()
    first.json_metadata = json.dumps({"unrelated": "keep"})
    session_with_data.commit()
    second_session: Session
    with Session(session_with_data.get_bind()) as second_session:
        second: Dashboard = second_session.query(Dashboard).filter_by(id=100).one()
        assert json.loads(second.json_metadata) == {"unrelated": "keep"}
        if first_is_save:
            DashboardDAO.set_dash_metadata(first, {"label_colors": {"East": "#123456"}})
        else:
            DashboardDAO.update_colors_config(
                first, {"label_colors": {"East": "#123456"}}
            )
        session_with_data.commit()

        with patch("superset.daos.dashboard.db.session", second_session):
            if second_is_save:
                DashboardDAO.set_dash_metadata(
                    second, {"color_scheme": "supersetColors"}
                )
            else:
                DashboardDAO.update_colors_config(
                    second, {"color_scheme": "supersetColors"}
                )
        second_session.commit()

    session_with_data.expire_all()
    stored: dict[str, Any] = json.loads(
        session_with_data.query(Dashboard.json_metadata).filter_by(id=100).scalar()
    )
    assert (
        stored.items()
        >= {
            "unrelated": "keep",
            "label_colors": {"East": "#123456"},
            "color_scheme": "supersetColors",
        }.items()
    )


@pytest.mark.parametrize("initially_managed", [False, True])
def test_managed_color_validation_uses_the_locked_metadata(
    session_with_data: Session,
    initially_managed: bool,
) -> None:
    """A stale allowed color value cannot replace newer authoritative colors."""
    from superset.commands.dashboard.exceptions import DashboardForbiddenError
    from superset.commands.dashboard.update import (
        UpdateDashboardColorsConfigCommand,
        UpdateDashboardCommand,
    )
    from superset.models.dashboard import Dashboard
    from superset.utils import json

    stale: Dashboard = session_with_data.query(Dashboard).filter_by(id=100).one()
    stale.is_managed_externally = initially_managed
    stale.json_metadata = json.dumps({"label_colors": {"East": "#111111"}})
    session_with_data.commit()
    assert json.loads(stale.json_metadata)["label_colors"] == {"East": "#111111"}
    writer: Session
    with Session(session_with_data.get_bind()) as writer:
        current: Dashboard = writer.query(Dashboard).filter_by(id=100).one()
        current.is_managed_externally = True
        current.json_metadata = json.dumps({"label_colors": {"East": "#222222"}})
        writer.commit()

    command: UpdateDashboardColorsConfigCommand = UpdateDashboardColorsConfigCommand(
        100, {"label_colors": {"East": "#111111"}}
    )
    with patch.object(
        UpdateDashboardCommand,
        "_validated_model_and_properties",
        lambda self: (stale, self._properties),  # noqa: SLF001
    ):
        with pytest.raises(DashboardForbiddenError):
            command.validate()


@pytest.mark.parametrize("soft_delete", [False, True])
def test_color_sync_does_not_update_a_concurrently_removed_dashboard(
    session_with_data: Session,
    soft_delete: bool,
) -> None:
    """A vanished row is refused rather than written from its stale instance."""
    from superset.commands.dashboard.exceptions import DashboardNotFoundError
    from superset.daos.dashboard import DashboardDAO
    from superset.models.dashboard import Dashboard

    stale: Dashboard = session_with_data.query(Dashboard).filter_by(id=100).one()
    writer: Session
    with Session(session_with_data.get_bind()) as writer:
        if soft_delete:
            writer.execute(
                Dashboard.__table__.update()
                .where(Dashboard.id == 100)
                .values(deleted_at=datetime(2025, 1, 1))
            )
        else:
            writer.execute(Dashboard.__table__.delete().where(Dashboard.id == 100))
        writer.commit()
    with pytest.raises(DashboardNotFoundError):
        DashboardDAO.update_colors_config(stale, {"color_scheme": "supersetColors"})
    assert session_with_data.query(Dashboard).filter_by(id=100).count() == 0


def test_mcp_metadata_merge_preserves_concurrent_color_sync(
    session_with_data: Session,
) -> None:
    """MCP metadata overrides merge with colors committed after its initial read."""
    from superset.daos.dashboard import DashboardDAO
    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _apply_field_updates,
    )
    from superset.models.dashboard import Dashboard
    from superset.utils import json

    stale: Dashboard = session_with_data.query(Dashboard).filter_by(id=100).one()
    stale.json_metadata = json.dumps({"unrelated": "keep"})
    session_with_data.commit()
    assert json.loads(stale.json_metadata) == {"unrelated": "keep"}
    writer: Session
    with Session(session_with_data.get_bind()) as writer:
        current: Dashboard = writer.query(Dashboard).filter_by(id=100).one()
        with patch("superset.daos.dashboard.db.session", writer):
            DashboardDAO.update_colors_config(
                current, {"label_colors": {"East": "#123456"}}
            )
        writer.commit()

    request: UpdateDashboardRequest = UpdateDashboardRequest(
        identifier=100,
        json_metadata_overrides={"color_scheme": "supersetColors"},
        dashboard_title="Updated title",
    )
    assert _apply_field_updates(stale, request) == ["dashboard_title", "json_metadata"]
    session_with_data.commit()
    session_with_data.refresh(stale)
    assert stale.dashboard_title == "Updated title"
    assert json.loads(stale.json_metadata) == {
        "unrelated": "keep",
        "label_colors": {"East": "#123456"},
        "color_scheme": "supersetColors",
    }


def test_color_command_takes_one_metadata_lock(session_with_data: Session) -> None:
    """Validation and the merge share one lock while direct DAO calls stay fenced."""
    from superset.commands.dashboard.update import (
        UpdateDashboardColorsConfigCommand,
        UpdateDashboardCommand,
    )
    from superset.daos.dashboard import DashboardDAO
    from superset.models.dashboard import Dashboard

    dashboard: Dashboard = session_with_data.query(Dashboard).filter_by(id=100).one()
    command: UpdateDashboardColorsConfigCommand = UpdateDashboardColorsConfigCommand(
        100, {"color_scheme": "supersetColors"}
    )
    lock: MagicMock
    with (
        patch.object(
            UpdateDashboardCommand,
            "_validated_model_and_properties",
            lambda self: (dashboard, self._properties),  # noqa: SLF001
        ),
        patch.object(
            DashboardDAO, "lock_metadata", wraps=DashboardDAO.lock_metadata
        ) as lock,
    ):
        command.run.__wrapped__(command)
    lock.assert_called_once_with(dashboard)
