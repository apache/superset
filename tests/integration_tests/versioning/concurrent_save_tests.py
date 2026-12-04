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
"""Concurrent saves of one object keep its latest version equal to the row.

Two editors change different fields of the same chart or dashboard. The live
row keeps both changes, because each UPDATE carries only its own columns. The
version written by the second save must hold both changes too: a version that
keeps the other field's pre-save value would undo that change on restore.

SQLite is skipped: it serializes writers, so a second connection cannot commit
while this session's transaction is open.
"""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from superset import db
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.dashboard.update import UpdateDashboardCommand
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.subjects.utils import get_user_subject
from superset.utils.core import override_user
from superset.versioning.unit_of_work import VersionOrderConflictError
from tests.integration_tests.base_tests import SupersetTestCase


def _commit_out_of_band(table: sa.Table, row_id: int, **values: Any) -> None:
    """Commit a change through a second connection, as a concurrent request.

    Core UPDATE, so the change is invisible to this test's session until
    something reads the row again.
    """
    with db.engine.begin() as connection:
        connection.execute(
            sa.update(table).where(table.c.id == row_id).values(**values)
        )


def _versions(model: type[Any], row_id: int) -> list[dict[str, Any]]:
    """Return the object's version rows, oldest transaction first."""
    table: sa.Table = sa.Table(
        f"{model.__tablename__}_version", sa.MetaData(), autoload_with=db.engine
    )
    with db.engine.connect() as connection:
        return [
            dict(row)
            for row in connection.execute(
                sa.select(table)
                .where(table.c.id == row_id)
                .order_by(table.c.transaction_id)
            ).mappings()
        ]


class TestConcurrentSaveVersions(SupersetTestCase):
    """The latest version of a concurrently saved object equals its row."""

    def setUp(self) -> None:
        super().setUp()
        if db.session.get_bind().dialect.name == "sqlite":
            pytest.skip("SQLite serializes writers; no concurrent commit is possible")
        admin: Any = self.get_user("admin")
        self.admin = admin
        chart: Slice = Slice(
            slice_name="Concurrent save chart",
            viz_type="table",
            datasource_type="table",
            datasource_id=None,
            params="{}",
            editors=[get_user_subject(admin.id)],
        )
        other: Slice = Slice(
            slice_name="Concurrent save other chart",
            viz_type="table",
            datasource_type="table",
            datasource_id=None,
            params="{}",
            editors=[get_user_subject(admin.id)],
        )
        dashboard: Dashboard = Dashboard(
            dashboard_title="Concurrent save dashboard",
            slug="concurrent-save-dashboard",
            editors=[get_user_subject(admin.id)],
        )
        with override_user(admin):
            db.session.add_all([chart, other, dashboard])
            db.session.commit()
        self.chart_id: int = chart.id
        self.other_id: int = other.id
        self.dashboard_id: int = dashboard.id

    def tearDown(self) -> None:
        db.session.rollback()
        for model, row_id in (
            (Slice, self.chart_id),
            (Slice, self.other_id),
            (Dashboard, self.dashboard_id),
        ):
            row: Any = db.session.get(model, row_id)
            if row is not None:
                db.session.delete(row)
        db.session.commit()
        super().tearDown()

    def test_chart_version_holds_a_concurrent_rename(self) -> None:
        """Editor B's description save records editor A's committed rename."""
        db.session.expire_all()
        loaded: Slice | None = db.session.get(Slice, self.chart_id)
        assert loaded is not None
        _commit_out_of_band(
            Slice.__table__, self.chart_id, slice_name="Concurrent save renamed"
        )
        with override_user(self.admin):
            UpdateChartCommand(self.chart_id, {"description": "Net of returns"}).run()

        live: Any = (
            db.session.execute(
                sa.select(Slice.__table__).where(Slice.__table__.c.id == self.chart_id)
            )
            .mappings()
            .one()
        )
        assert live["slice_name"] == "Concurrent save renamed"
        assert live["description"] == "Net of returns"
        latest: dict[str, Any] = _versions(Slice, self.chart_id)[-1]
        assert latest["slice_name"] == "Concurrent save renamed"
        assert latest["description"] == "Net of returns"
        assert latest["end_transaction_id"] is None

    def test_dashboard_version_holds_a_concurrent_retitle(self) -> None:
        """A dashboard CSS save records a title committed after the load."""
        db.session.expire_all()
        loaded: Dashboard | None = db.session.get(Dashboard, self.dashboard_id)
        assert loaded is not None
        _commit_out_of_band(
            Dashboard.__table__,
            self.dashboard_id,
            dashboard_title="Concurrent save retitled",
        )
        with override_user(self.admin):
            UpdateDashboardCommand(
                self.dashboard_id, {"css": ".chart { color: red; }"}
            ).run()

        latest: dict[str, Any] = _versions(Dashboard, self.dashboard_id)[-1]
        assert latest["dashboard_title"] == "Concurrent save retitled"
        assert latest["css"] == ".chart { color: red; }"

    def test_save_after_a_newer_concurrent_version_is_refused(self) -> None:
        """A row first changed after this transaction's id cannot go behind a
        version another save committed meanwhile, so the save fails closed."""
        db.session.expire_all()
        chart: Slice | None = db.session.get(Slice, self.chart_id)
        other: Slice | None = db.session.get(Slice, self.other_id)
        assert chart is not None
        assert other is not None
        with override_user(self.admin):
            # Allocate this transaction's history id on another object first.
            other.description = "First flush"
            db.session.flush()

            # A concurrent request versions the chart with a later id.
            concurrent: Session = Session(bind=db.engine)
            try:
                concurrent_chart: Slice | None = concurrent.get(Slice, self.chart_id)
                assert concurrent_chart is not None
                concurrent_chart.slice_name = "Concurrent save renamed"
                concurrent.commit()
            finally:
                concurrent.close()

            chart.description = "Second flush"
            with pytest.raises(VersionOrderConflictError):
                db.session.flush()
        db.session.rollback()

        versions: list[dict[str, Any]] = _versions(Slice, self.chart_id)
        assert [v for v in versions if v["end_transaction_id"] is None] == [
            versions[-1]
        ]
        assert versions[-1]["slice_name"] == "Concurrent save renamed"
