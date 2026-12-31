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
"""Dashboard version restore re-runs native filter target validation like update,
and both read the live dashboard's metadata the same way."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
import sqlalchemy as sa
from flask_appbuilder import Model
from sqlalchemy.orm import Session
from sqlalchemy_continuum import version_class

from superset import security_manager
from superset.app import SupersetApp
from superset.commands.dashboard.exceptions import DashboardLayoutInvalidError
from superset.commands.dashboard.restore_version import RestoreDashboardVersionCommand
from superset.commands.dashboard.update import UpdateDashboardCommand
from superset.connectors.sqla.models import SqlaTable
from superset.extensions import db
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.utils import json
from superset.versioning.queries import derive_version_uuid

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)


@pytest.fixture
def capture_session(app: SupersetApp) -> Iterator[Session]:
    """Run real restores, with version capture, in disposable SQLite."""
    assert db.engine.url.get_backend_name() == "sqlite"
    assert not db.engine.url.database
    Model.metadata.create_all(db.engine)
    session: Session = db.session()
    yield session
    db.session.remove()
    Model.metadata.drop_all(db.engine)


def _metadata(*dataset_ids: int) -> str:
    """Dashboard metadata with one native filter per dataset id."""
    return json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": f"NATIVE_FILTER-{dataset_id}",
                    "targets": [{"datasetId": dataset_id, "column": {"name": "x"}}],
                }
                for dataset_id in dataset_ids
            ]
        }
    )


def _latest_version(session: Session, dashboard: Dashboard) -> UUID:
    shadow: Any = version_class(Dashboard)
    transaction_id: int = session.scalar(
        sa.select(sa.func.max(shadow.transaction_id)).where(shadow.id == dashboard.id)
    )
    assert dashboard.uuid is not None
    return derive_version_uuid(dashboard.uuid, transaction_id)


def _datasets(session: Session) -> tuple[SqlaTable, SqlaTable]:
    database: Database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    kept: SqlaTable = SqlaTable(table_name="kept", database=database)
    earlier: SqlaTable = SqlaTable(table_name="earlier", database=database)
    session.add_all([kept, earlier])
    session.commit()
    return kept, earlier


def _restore(dashboard: Dashboard, target: UUID, readable: bool) -> None:
    dashboard_uuid: UUID | None = dashboard.uuid
    assert dashboard_uuid is not None
    with (
        patch.object(security_manager, "raise_for_editorship"),
        patch.object(security_manager, "is_admin", return_value=False),
        patch.object(security_manager, "can_access_datasource", return_value=readable),
    ):
        RestoreDashboardVersionCommand(dashboard_uuid, target).run()


def test_restore_validates_filter_targets_the_live_dashboard_lacks(
    capture_session: Session,
) -> None:
    """A version whose native filters target a dataset the live dashboard no
    longer targets gets the update path's target validation, and a refusal
    leaves the dashboard as it was."""
    kept, earlier = _datasets(capture_session)
    dashboard: Dashboard = Dashboard(
        dashboard_title="earlier", json_metadata=_metadata(kept.id, earlier.id)
    )
    capture_session.add(dashboard)
    capture_session.commit()
    target: UUID = _latest_version(capture_session, dashboard)
    live: str = _metadata(kept.id)
    dashboard.dashboard_title = "live"
    dashboard.json_metadata = live
    capture_session.commit()

    with pytest.raises(DashboardLayoutInvalidError) as refused:
        _restore(dashboard, target, readable=False)

    assert refused.value.normalized_messages() == {
        "native_filter_configuration": [
            f"The native filters reference datasets that are not available: "
            f"{earlier.id}"
        ]
    }
    capture_session.rollback()
    capture_session.expire_all()
    assert dashboard.dashboard_title == "live"
    assert dashboard.json_metadata == live


def test_restore_accepts_filter_targets_that_pass_validation(
    capture_session: Session,
) -> None:
    """The same restore goes through when the validation accepts the target."""
    kept, earlier = _datasets(capture_session)
    earlier_metadata: str = _metadata(kept.id, earlier.id)
    dashboard: Dashboard = Dashboard(
        dashboard_title="earlier", json_metadata=earlier_metadata
    )
    capture_session.add(dashboard)
    capture_session.commit()
    target: UUID = _latest_version(capture_session, dashboard)
    dashboard.dashboard_title = "live"
    dashboard.json_metadata = _metadata(kept.id)
    capture_session.commit()

    _restore(dashboard, target, readable=True)

    capture_session.expire_all()
    assert dashboard.dashboard_title == "earlier"
    assert dashboard.json_metadata == earlier_metadata


def test_restore_accepts_filter_targets_the_live_dashboard_already_has(
    capture_session: Session,
) -> None:
    """As on update, targets the live dashboard already has are not re-checked,
    so a restore that changes no filter target never fails over them."""
    kept, _ = _datasets(capture_session)
    metadata: str = _metadata(kept.id)
    dashboard: Dashboard = Dashboard(dashboard_title="earlier", json_metadata=metadata)
    capture_session.add(dashboard)
    capture_session.commit()
    target: UUID = _latest_version(capture_session, dashboard)
    dashboard.dashboard_title = "live"
    capture_session.commit()

    _restore(dashboard, target, readable=False)

    capture_session.expire_all()
    assert dashboard.dashboard_title == "earlier"
    assert dashboard.json_metadata == metadata


@pytest.mark.parametrize("stored", [None, "", "{invalid", "[]", '{"other": 1}'])
def test_restore_skips_filter_validation_without_a_filter_configuration(
    capture_session: Session, stored: str | None
) -> None:
    """A version with no readable native filter configuration has no targets
    to validate, so the restore is left to the engine."""
    dashboard: Dashboard = Dashboard(dashboard_title="earlier", json_metadata=stored)
    capture_session.add(dashboard)
    capture_session.commit()
    target: UUID = _latest_version(capture_session, dashboard)
    dashboard.dashboard_title = "live"
    capture_session.commit()

    _restore(dashboard, target, readable=False)

    capture_session.expire_all()
    assert dashboard.dashboard_title == "earlier"
    assert dashboard.json_metadata == stored


UNREADABLE_LIVE_METADATA: list[str] = ["{invalid", "[]", "null", '"text"', "7"]


@pytest.mark.parametrize("live", UNREADABLE_LIVE_METADATA)
def test_restore_validates_every_target_over_unreadable_live_metadata(
    capture_session: Session, live: str
) -> None:
    """Live metadata that is malformed or not an object holds no previous
    targets, so every target of the version is validated and a refusal leaves
    the dashboard as it was."""
    kept, earlier = _datasets(capture_session)
    dashboard: Dashboard = Dashboard(
        dashboard_title="earlier", json_metadata=_metadata(kept.id, earlier.id)
    )
    capture_session.add(dashboard)
    capture_session.commit()
    target: UUID = _latest_version(capture_session, dashboard)
    dashboard.dashboard_title = "live"
    dashboard.json_metadata = live
    capture_session.commit()

    with pytest.raises(DashboardLayoutInvalidError) as refused:
        _restore(dashboard, target, readable=False)

    assert refused.value.normalized_messages() == {
        "native_filter_configuration": [
            f"The native filters reference datasets that are not available: "
            f"{kept.id}, {earlier.id}"
        ]
    }
    capture_session.rollback()
    capture_session.expire_all()
    assert dashboard.dashboard_title == "live"
    assert dashboard.json_metadata == live


@pytest.mark.parametrize("live", UNREADABLE_LIVE_METADATA)
def test_restore_over_unreadable_live_metadata_passes_validation(
    capture_session: Session, live: str
) -> None:
    """The same restore goes through when the validation accepts every target."""
    kept, earlier = _datasets(capture_session)
    earlier_metadata: str = _metadata(kept.id, earlier.id)
    dashboard: Dashboard = Dashboard(
        dashboard_title="earlier", json_metadata=earlier_metadata
    )
    capture_session.add(dashboard)
    capture_session.commit()
    target: UUID = _latest_version(capture_session, dashboard)
    dashboard.dashboard_title = "live"
    dashboard.json_metadata = live
    capture_session.commit()

    _restore(dashboard, target, readable=True)

    capture_session.expire_all()
    assert dashboard.dashboard_title == "earlier"
    assert dashboard.json_metadata == earlier_metadata


@pytest.mark.parametrize("live", UNREADABLE_LIVE_METADATA)
def test_update_validates_every_target_over_unreadable_live_metadata(
    capture_session: Session, live: str
) -> None:
    """The update command's pre-write check reads the live metadata the same
    way: unreadable or non-object metadata holds no previous targets, so every
    incoming target is validated."""
    kept, earlier = _datasets(capture_session)
    dashboard: Dashboard = Dashboard(dashboard_title="live", json_metadata=live)
    capture_session.add(dashboard)
    capture_session.commit()
    incoming: dict[str, Any] = {"json_metadata": _metadata(kept.id, earlier.id)}
    command: UpdateDashboardCommand = UpdateDashboardCommand(dashboard.id, incoming)

    with (
        patch.object(security_manager, "is_admin", return_value=False),
        patch.object(security_manager, "can_access_datasource", return_value=False),
        pytest.raises(DashboardLayoutInvalidError) as refused,
    ):
        command._validate_layout_chart_nodes(dashboard, incoming)  # noqa: SLF001

    assert refused.value.normalized_messages() == {
        "native_filter_configuration": [
            f"The native filters reference datasets that are not available: "
            f"{kept.id}, {earlier.id}"
        ]
    }

    with (
        patch.object(security_manager, "is_admin", return_value=False),
        patch.object(security_manager, "can_access_datasource", return_value=True),
    ):
        command._validate_layout_chart_nodes(dashboard, incoming)  # noqa: SLF001
