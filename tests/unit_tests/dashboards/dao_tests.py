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
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy.orm.session import Session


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


def test_add_favorite(session_with_data: Session) -> None:
    from superset.daos.dashboard import DashboardDAO

    dashboard = DashboardDAO.find_by_id(100, skip_base_filter=True)
    assert dashboard is not None
    assert len(DashboardDAO.favorited_ids([dashboard])) == 0

    DashboardDAO.add_favorite(dashboard)
    assert len(DashboardDAO.favorited_ids([dashboard])) == 1

    DashboardDAO.add_favorite(dashboard)
    assert len(DashboardDAO.favorited_ids([dashboard])) == 1


def test_remove_favorite(session_with_data: Session) -> None:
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


def test_managed_color_validation_uses_the_locked_metadata(
    session_with_data: Session,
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
    stale.is_managed_externally = True
    stale.json_metadata = json.dumps({"label_colors": {"East": "#111111"}})
    session_with_data.commit()
    assert json.loads(stale.json_metadata)["label_colors"] == {"East": "#111111"}
    with Session(session_with_data.get_bind()) as writer:
        current: Dashboard = writer.query(Dashboard).filter_by(id=100).one()
        current.json_metadata = json.dumps({"label_colors": {"East": "#222222"}})
        writer.commit()

    command: UpdateDashboardColorsConfigCommand = UpdateDashboardColorsConfigCommand(
        100, {"label_colors": {"East": "#111111"}}
    )
    command._model = stale  # noqa: SLF001
    with patch.object(UpdateDashboardCommand, "validate"):
        with pytest.raises(DashboardForbiddenError):
            command.validate()


def test_color_sync_does_not_update_a_concurrently_removed_dashboard(
    session_with_data: Session,
) -> None:
    """A vanished row is refused rather than written from its stale instance."""
    from superset.commands.dashboard.exceptions import DashboardNotFoundError
    from superset.daos.dashboard import DashboardDAO
    from superset.models.dashboard import Dashboard

    stale: Dashboard = session_with_data.query(Dashboard).filter_by(id=100).one()
    with Session(session_with_data.get_bind()) as writer:
        writer.execute(Dashboard.__table__.delete().where(Dashboard.id == 100))
        writer.commit()
    with pytest.raises(DashboardNotFoundError):
        DashboardDAO.update_colors_config(stale, {"color_scheme": "supersetColors"})
    assert session_with_data.query(Dashboard).filter_by(id=100).count() == 0
