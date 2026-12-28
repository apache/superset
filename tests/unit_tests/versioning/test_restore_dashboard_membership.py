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
"""Chart membership reconstruction for a dashboard version restore."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database
from superset.models.dashboard import Dashboard, dashboard_slices
from superset.models.slice import Slice
from superset.versioning.activity.kinds import Window
from superset.versioning.restore import _restore_dashboard_membership

_TARGET_TX = 5


def _stored_chart_ids(dashboard_id: int) -> set[int]:
    return set(
        db.session.scalars(
            select(dashboard_slices.c.slice_id).where(
                dashboard_slices.c.dashboard_id == dashboard_id
            )
        )
    )


def _restore(dashboard: Dashboard, snapshot_ids: list[int]) -> list[int]:
    windows: list[tuple[int, Window]] = [
        (chart_id, Window(1, None)) for chart_id in snapshot_ids
    ]
    with patch(
        "superset.versioning.membership.chart_attachment_windows_for_dashboard",
        return_value=windows,
    ):
        skipped, _ = _restore_dashboard_membership(dashboard, _TARGET_TX)
    db.session.flush()
    return skipped


def test_restore_checks_chart_access(session: Session) -> None:
    """A chart the restore would newly attach is checked with the same chart
    access rule as a dashboard update: one the caller cannot read is left
    unlinked and reported as skipped, like a chart that no longer exists.
    Charts that are already members are kept without a check."""
    Dashboard.metadata.create_all(session.get_bind())
    member: Slice = Slice(slice_name="member", datasource_type="table")
    readable: Slice = Slice(slice_name="readable", datasource_type="table")
    unreadable: Slice = Slice(slice_name="unreadable", datasource_type="table")
    dashboard: Dashboard = Dashboard(dashboard_title="dash", slices=[member])
    db.session.add_all([member, readable, unreadable, dashboard])
    db.session.commit()
    checked: list[int] = []

    def can_access_chart(chart: Slice) -> bool:
        checked.append(chart.id)
        return chart.id == readable.id

    with (
        patch.object(security_manager, "is_admin", return_value=False),
        patch.object(security_manager, "can_access_chart", can_access_chart),
    ):
        skipped: list[int] = _restore(
            dashboard, [member.id, readable.id, unreadable.id]
        )

    assert _stored_chart_ids(dashboard.id) == {member.id, readable.id}
    assert skipped == [unreadable.id]
    assert sorted(checked) == sorted([readable.id, unreadable.id])


def test_restore_attaches_all_snapshot_charts_for_admin(session: Session) -> None:
    """An admin restore reattaches every snapshot chart that still exists."""
    Dashboard.metadata.create_all(session.get_bind())
    member: Slice = Slice(slice_name="member", datasource_type="table")
    other: Slice = Slice(slice_name="other", datasource_type="table")
    dashboard: Dashboard = Dashboard(dashboard_title="dash", slices=[member])
    db.session.add_all([member, other, dashboard])
    db.session.commit()

    with patch.object(security_manager, "is_admin", return_value=True):
        skipped: list[int] = _restore(dashboard, [member.id, other.id])

    assert _stored_chart_ids(dashboard.id) == {member.id, other.id}
    assert skipped == []


def test_restore_checks_archived_dataset_charts_against_the_dataset(
    session: Session,
) -> None:
    """A chart whose dataset is archived stays a recoverable member: the real
    chart access check judges it on the archived dataset, so a caller with
    access to that dataset gets it back, and one without access does not."""
    Dashboard.metadata.create_all(session.get_bind())
    database = Database(database_name="restore_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        table_name="archived_orders",
        database=database,
        deleted_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    db.session.add_all([database, dataset])
    db.session.flush()
    member: Slice = Slice(slice_name="member", datasource_type="table")
    archived: Slice = Slice(
        slice_name="on archived dataset",
        datasource_type="table",
        datasource_id=dataset.id,
    )
    dashboard: Dashboard = Dashboard(dashboard_title="dash", slices=[member])
    db.session.add_all([member, archived, dashboard])
    db.session.flush()
    # Read the ids before the commit expires the charts: refreshing one
    # outside the restore would load its (archived) dataset through the
    # soft-delete filter first.
    member_id, archived_id, dataset_id = member.id, archived.id, dataset.id
    db.session.commit()
    checked: list[int | None] = []

    def can_access_datasource(datasource: SqlaTable) -> bool:
        checked.append(datasource.id)
        return datasource.id == dataset_id

    with (
        patch.object(security_manager, "is_admin", return_value=False),
        patch.object(security_manager, "is_editor", return_value=False),
        patch.object(security_manager, "can_view_all_charts", return_value=False),
        patch.object(security_manager, "can_access_datasource", can_access_datasource),
    ):
        skipped: list[int] = _restore(dashboard, [member_id, archived_id])

    assert checked == [dataset_id]
    assert _stored_chart_ids(dashboard.id) == {member_id, archived_id}
    assert skipped == []


def test_restore_skips_archived_dataset_chart_without_dataset_access(
    session: Session,
) -> None:
    """Bypassing the archive filter does not grant anything: without access to
    the archived dataset, its chart is still skipped."""
    Dashboard.metadata.create_all(session.get_bind())
    database = Database(database_name="restore_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        table_name="archived_orders",
        database=database,
        deleted_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    db.session.add_all([database, dataset])
    db.session.flush()
    archived: Slice = Slice(
        slice_name="on archived dataset",
        datasource_type="table",
        datasource_id=dataset.id,
    )
    dashboard: Dashboard = Dashboard(dashboard_title="dash", slices=[])
    db.session.add_all([archived, dashboard])
    db.session.flush()
    archived_id: int = archived.id
    db.session.commit()

    with (
        patch.object(security_manager, "is_admin", return_value=False),
        patch.object(security_manager, "is_editor", return_value=False),
        patch.object(security_manager, "can_view_all_charts", return_value=False),
        patch.object(security_manager, "can_access_datasource", return_value=False),
    ):
        skipped: list[int] = _restore(dashboard, [archived_id])

    assert _stored_chart_ids(dashboard.id) == set()
    assert skipped == [archived_id]
