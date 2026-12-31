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
"""Dashboard version restore re-runs native filter target validation like update.
Restore reads unmergeable live metadata as holding no previous targets; update
refuses to merge into it before any side effect."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
import sqlalchemy as sa
from flask_appbuilder import Model
from sqlalchemy.orm import Session
from sqlalchemy_continuum import version_class

from superset import security_manager
from superset.app import SupersetApp
from superset.commands.dashboard.exceptions import (
    DashboardInvalidError,
    DashboardLayoutInvalidError,
)
from superset.commands.dashboard.restore_version import RestoreDashboardVersionCommand
from superset.commands.dashboard.update import UpdateDashboardCommand
from superset.connectors.sqla.models import SqlaTable
from superset.extensions import db
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.reports.models import ReportSchedule, ReportScheduleType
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


def _layout(*tab_ids: str) -> dict[str, Any]:
    """A dashboard layout holding one top-level tab per id."""
    return {
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["TABS-1"]},
        "TABS-1": {"id": "TABS-1", "type": "TABS", "children": list(tab_ids)},
        **{
            tab_id: {
                "id": tab_id,
                "type": "TAB",
                "meta": {"text": tab_id},
                "children": [],
            }
            for tab_id in tab_ids
        },
    }


def _dashboard_with_a_tab_report(
    session: Session, stored: str | None
) -> tuple[Dashboard, ReportSchedule]:
    """A two-tab dashboard storing *stored* as its metadata, and an active
    report anchored to its second tab."""
    dashboard: Dashboard = Dashboard(
        dashboard_title="live",
        position_json=json.dumps(_layout("TAB-1", "TAB-2")),
        json_metadata=stored,
    )
    report: ReportSchedule = ReportSchedule(
        type=ReportScheduleType.REPORT,
        name="tab report",
        crontab="0 9 * * *",
        active=True,
        dashboard=dashboard,
        extra_json=json.dumps({"dashboard": {"anchor": "TAB-2"}}),
    )
    session.add_all([dashboard, report])
    session.commit()
    return dashboard, report


def _update(dashboard: Dashboard, properties: dict[str, Any]) -> MagicMock:
    """Run a real update as a non-admin editor; returns the mocked sender of
    the deactivated-report notice, whether the update goes through or not."""
    send: MagicMock = MagicMock()
    with (
        patch.object(security_manager, "raise_for_editorship"),
        patch.object(security_manager, "is_admin", return_value=False),
        patch.object(security_manager, "can_view_all_dashboards", return_value=True),
        patch.object(security_manager, "can_access_datasource", return_value=True),
        patch.object(UpdateDashboardCommand, "_send_deactivated_report_email", send),
    ):
        UpdateDashboardCommand(dashboard.id, properties).run()
    return send


@pytest.mark.parametrize("stored", UNREADABLE_LIVE_METADATA)
@pytest.mark.parametrize(
    "extra_metadata", [{}, {"native_filter_configuration": []}], ids=["omitted", "sent"]
)
def test_update_refuses_unmergeable_stored_metadata_before_any_side_effect(
    capture_session: Session, stored: str, extra_metadata: dict[str, Any]
) -> None:
    """An update carrying ``json_metadata`` merges it into the stored metadata,
    so stored metadata that is malformed or not an object is refused during
    validation: no report is deactivated and no notice is sent, with or
    without ``native_filter_configuration`` in the payload."""
    dashboard, report = _dashboard_with_a_tab_report(capture_session, stored)
    position_json: str = dashboard.position_json
    send: MagicMock = MagicMock()
    properties: dict[str, Any] = {
        "json_metadata": json.dumps({"positions": _layout("TAB-1"), **extra_metadata})
    }

    with (
        patch.object(UpdateDashboardCommand, "_send_deactivated_report_email", send),
        pytest.raises(DashboardInvalidError) as refused,
    ):
        _update(dashboard, properties)

    assert refused.value.normalized_messages() == {
        "json_metadata": [
            "The dashboard's stored metadata is not a JSON object, so the "
            "update cannot be merged into it."
        ]
    }
    send.assert_not_called()
    capture_session.rollback()
    capture_session.expire_all()
    assert report.active is True
    assert dashboard.position_json == position_json
    assert dashboard.json_metadata == stored


@pytest.mark.parametrize("stored", [None, "", "{}"])
def test_update_merges_into_empty_stored_metadata(
    capture_session: Session, stored: str | None
) -> None:
    """Empty stored metadata merges as an empty object, so the update goes
    through and the report on the removed tab is deactivated and notified."""
    dashboard, report = _dashboard_with_a_tab_report(capture_session, stored)

    send: MagicMock = _update(
        dashboard,
        {
            "json_metadata": json.dumps(
                {"positions": _layout("TAB-1"), "native_filter_configuration": []}
            )
        },
    )

    send.assert_called_once()
    capture_session.expire_all()
    assert report.active is False
    assert "TAB-2" not in json.loads(dashboard.position_json)
    assert json.loads(dashboard.json_metadata)["native_filter_configuration"] == []


@pytest.mark.parametrize("stored", UNREADABLE_LIVE_METADATA)
@pytest.mark.parametrize(
    "properties",
    [
        {"dashboard_title": "renamed"},
        {"dashboard_title": "renamed", "json_metadata": ""},
        {"dashboard_title": "renamed", "json_metadata": None},
    ],
    ids=["omitted", "empty", "none"],
)
def test_update_without_metadata_to_merge_keeps_unmergeable_stored_metadata(
    capture_session: Session, stored: str, properties: dict[str, Any]
) -> None:
    """An update that merges no metadata never reads the stored metadata, so
    it goes through and leaves that metadata as it was."""
    dashboard, report = _dashboard_with_a_tab_report(capture_session, stored)

    send: MagicMock = _update(dashboard, properties)

    send.assert_not_called()
    capture_session.expire_all()
    assert dashboard.dashboard_title == "renamed"
    assert dashboard.json_metadata == stored
    assert report.active is True


@pytest.mark.parametrize("stored", UNREADABLE_LIVE_METADATA)
def test_update_of_the_layout_alone_keeps_unmergeable_stored_metadata(
    capture_session: Session, stored: str
) -> None:
    """A ``position_json`` update merges no metadata either: it goes through
    over unmergeable stored metadata, deactivating the removed tab's report."""
    dashboard, report = _dashboard_with_a_tab_report(capture_session, stored)

    send: MagicMock = _update(
        dashboard, {"position_json": json.dumps(_layout("TAB-1"))}
    )

    send.assert_called_once()
    capture_session.expire_all()
    assert "TAB-2" not in json.loads(dashboard.position_json)
    assert dashboard.json_metadata == stored
    assert report.active is False
