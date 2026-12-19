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

import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from superset import db
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.dashboard.update import (
    UpdateDashboardColorsConfigCommand,
    UpdateDashboardCommand,
)
from superset.connectors.sqla.models import SqlaTable, SqlMetric
from superset.daos.dashboard import DashboardDAO
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.subjects.utils import get_user_subject
from superset.utils import json
from superset.utils.core import override_user
from superset.versioning.changes.table import version_changes_table
from superset.versioning.unit_of_work import VersionOrderConflictError
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.test_app import app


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


def _open_versions(model: type[Any], row_id: int) -> list[dict[str, Any]]:
    """Return the object's version rows whose validity is still open."""
    return [v for v in _versions(model, row_id) if v["end_transaction_id"] is None]


_BACKEND_ID: dict[str, str] = {
    "postgresql": "SELECT pg_backend_pid()",
    "mysql": "SELECT CONNECTION_ID()",
}
_IS_LOCK_WAITING: dict[str, str] = {
    "postgresql": (
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE pid = :backend AND wait_event_type = 'Lock'"
    ),
    "mysql": (
        "SELECT count(*) FROM information_schema.innodb_trx "
        "WHERE trx_mysql_thread_id = :backend AND trx_state = 'LOCK WAIT'"
    ),
}


class _Worker:
    """A save running in its own thread, as another request would."""

    def __init__(
        self,
        username: str,
        change: Callable[[Session], None],
        *,
        isolation_level: str | None = None,
    ) -> None:
        self.errors: list[BaseException] = []
        self.backend: int | None = None
        self._started: threading.Event = threading.Event()
        self.thread: threading.Thread = threading.Thread(
            target=self._run, args=(username, change, isolation_level), daemon=True
        )
        self.thread.start()
        self._started.wait(timeout=30)

    def _run(
        self,
        username: str,
        change: Callable[[Session], None],
        isolation_level: str | None,
    ) -> None:
        # ``db.session`` is scoped per thread, so the worker gets its own
        # session and transaction with the same listeners as a request: the
        # baseline listener, change records and Continuum.
        try:
            with app.app_context():
                # pylint: disable=import-outside-toplevel
                from superset import security_manager

                session: Session = db.session()
                if isolation_level is not None:
                    session.connection(
                        execution_options={"isolation_level": isolation_level}
                    )
                user: Any = security_manager.find_user(username)
                try:
                    with override_user(user):
                        dialect: str = session.get_bind().dialect.name
                        if dialect in _BACKEND_ID:
                            self.backend = session.execute(
                                sa.text(_BACKEND_ID[dialect])
                            ).scalar_one()
                        self._started.set()
                        change(session)
                        db.session.commit()
                finally:
                    db.session.remove()
        except BaseException as error:  # pylint: disable=broad-except
            self.errors.append(error)
        finally:
            self._started.set()

    def join(self) -> None:
        """Wait for the worker. If it is stuck behind this test's own lock,
        release that lock and let it finish before failing, so it never
        commits while teardown deletes the fixtures."""
        self.thread.join(timeout=30)
        if self.thread.is_alive():
            db.session.rollback()
            self.thread.join(timeout=30)
            raise AssertionError("the worker's save did not finish")
        assert self.errors == []

    def wait_until_blocked_on_a_lock(self) -> None:
        """Fail unless this worker's own connection waits on a lock."""
        dialect: str = db.engine.dialect.name
        if dialect not in _IS_LOCK_WAITING:
            pytest.skip(f"no lock-wait probe for {dialect}")
        assert self.errors == [], "the worker failed before its save"
        assert self.backend is not None, "the worker never started its save"
        deadline: float = time.monotonic() + 10
        while time.monotonic() < deadline and self.thread.is_alive():
            with db.engine.connect() as connection:
                waiting: int = connection.execute(
                    sa.text(_IS_LOCK_WAITING[dialect]), {"backend": self.backend}
                ).scalar_one()
            if waiting:
                return
            time.sleep(0.1)
        raise AssertionError("the second save never waited on a row lock")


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
        self.created_chart_ids: list[int] = []

    def tearDown(self) -> None:
        db.session.rollback()
        for model, row_id in (
            (Slice, self.chart_id),
            (Slice, self.other_id),
            (Dashboard, self.dashboard_id),
            *((Slice, created) for created in self.created_chart_ids),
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
            def rename(session: Session) -> None:
                concurrent_chart: Slice | None = session.get(Slice, self.chart_id)
                assert concurrent_chart is not None
                concurrent_chart.slice_name = "Concurrent save renamed"

            _Worker("admin", rename).join()

            chart.description = "Second flush"
            with pytest.raises(VersionOrderConflictError):
                db.session.flush()
        db.session.rollback()

        versions: list[dict[str, Any]] = _versions(Slice, self.chart_id)
        assert [v for v in versions if v["end_transaction_id"] is None] == [
            versions[-1]
        ]
        assert versions[-1]["slice_name"] == "Concurrent save renamed"

    def _waiting_save_merges_both_changes(self, *, unversioned: bool) -> None:
        if unversioned:
            # A chart saved before version tracking began has no history; the
            # first save mints its baseline.
            with db.engine.begin() as connection:
                connection.execute(
                    sa.text("DELETE FROM slices_version WHERE id = :id"),
                    {"id": self.chart_id},
                )
        db.session.expire_all()
        chart: Slice | None = db.session.get(Slice, self.chart_id)
        assert chart is not None
        with override_user(self.admin):
            chart.description = "First editor"
            db.session.flush()  # holds the row lock until commit

            def rename(session: Session) -> None:
                other: Slice | None = session.get(Slice, self.chart_id)
                assert other is not None
                other.slice_name = "Second editor"

            worker: _Worker = _Worker("admin", rename)
            try:
                worker.wait_until_blocked_on_a_lock()
                db.session.commit()
            finally:
                # Release this session's lock and let the worker finish before
                # anything, teardown included, touches the fixtures.
                db.session.rollback()
                worker.thread.join(timeout=30)
        worker.join()

        versions: list[dict[str, Any]] = _versions(Slice, self.chart_id)
        assert _open_versions(Slice, self.chart_id) == [versions[-1]]
        if unversioned:
            assert [v["operation_type"] for v in versions].count(0) == 1
        latest: dict[str, Any] = versions[-1]
        assert latest["slice_name"] == "Second editor"
        assert latest["description"] == "First editor"
        # The waiting save's change records name only its own edit; its object
        # still held the old description, which it never changed.
        with db.engine.connect() as connection:
            paths: list[Any] = list(
                connection.execute(
                    sa.select(version_changes_table.c.path).where(
                        version_changes_table.c.transaction_id
                        == latest["transaction_id"],
                        version_changes_table.c.entity_id == self.chart_id,
                        version_changes_table.c.kind != "__meta__",
                    )
                ).scalars()
            )
        assert paths == [["slice_name"]]
        first: dict[str, Any] = next(
            v
            for v in versions
            if v["description"] == "First editor" and v["slice_name"] != "Second editor"
        )
        assert first["transaction_id"] < latest["transaction_id"]

    def test_waiting_save_is_ordered_after_and_merges_both_changes(self) -> None:
        """A second save of the same chart waits for the first, takes a later
        history id, and its version holds both editors' changes."""
        self._waiting_save_merges_both_changes(unversioned=False)

    def test_waiting_first_saves_of_an_unversioned_chart_mint_one_baseline(
        self,
    ) -> None:
        """Two first saves of a chart with no history leave one open version."""
        self._waiting_save_merges_both_changes(unversioned=True)

    def test_waiting_metric_save_preserves_concurrent_dataset_description(self) -> None:
        """A child save waits for the parent writer without replaying stale fields."""
        database: Database = Database(
            database_name="concurrent_dataset", sqlalchemy_uri="sqlite://"
        )
        dataset: SqlaTable = SqlaTable(
            table_name="concurrent_dataset",
            database=database,
            metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
        )
        with override_user(self.admin):
            db.session.add(dataset)
            db.session.commit()
        dataset_id: int = dataset.id
        try:
            with override_user(self.admin):
                dataset.description = "Net regional sales"
                db.session.flush()

                def edit_metric(session: Session) -> None:
                    """Load the stale parent while the other save holds its lock."""
                    other: SqlaTable | None = session.get(SqlaTable, dataset_id)
                    assert other is not None
                    assert other.description is None
                    other.metrics[0].expression = "COUNT(amount)"

                worker: _Worker = _Worker("admin", edit_metric)
                try:
                    worker.wait_until_blocked_on_a_lock()
                    db.session.commit()
                finally:
                    db.session.rollback()
                    worker.thread.join(timeout=30)
                worker.join()

            db.session.expire_all()
            assert dataset.description == "Net regional sales"
            assert dataset.metrics[0].expression == "COUNT(amount)"
            versions: list[dict[str, Any]] = _versions(SqlaTable, dataset_id)
            assert len(versions) == 3
            assert _open_versions(SqlaTable, dataset_id) == [versions[-1]]
            assert versions[-1]["description"] == "Net regional sales"
            assert versions[-2]["transaction_id"] < versions[-1]["transaction_id"]
            connection: Connection
            with db.engine.connect() as connection:
                paths: list[Any] = list(
                    connection.execute(
                        sa.select(version_changes_table.c.path).where(
                            version_changes_table.c.transaction_id
                            == versions[-1]["transaction_id"],
                            version_changes_table.c.entity_id == dataset_id,
                            version_changes_table.c.entity_kind == "dataset",
                            version_changes_table.c.kind != "__meta__",
                        )
                    ).scalars()
                )
            assert paths == [["metrics", "count"]]
        finally:
            db.session.rollback()
            db.session.delete(dataset)
            db.session.delete(database)
            db.session.commit()

    def test_edit_after_a_concurrent_creation_is_refused(self) -> None:
        """A chart created by another save after this transaction's id cannot
        get an earlier version from this transaction."""
        other: Slice | None = db.session.get(Slice, self.other_id)
        assert other is not None
        created: dict[str, int] = {}
        with override_user(self.admin):
            other.description = "First flush"
            db.session.flush()

            def create(session: Session) -> None:
                chart: Slice = Slice(
                    slice_name="Concurrent save created",
                    viz_type="table",
                    datasource_type="table",
                    params="{}",
                )
                session.add(chart)
                session.flush()
                created["id"] = chart.id
                self.created_chart_ids.append(chart.id)

            _Worker("admin", create).join()
            new_chart: Slice | None = db.session.get(Slice, created["id"])
            assert new_chart is not None
            new_chart.description = "Edited after creation"
            with pytest.raises(VersionOrderConflictError):
                db.session.flush()
        db.session.rollback()

    def test_membership_change_after_a_concurrent_one_is_refused(self) -> None:
        """Membership history is checked too: a detach cannot be recorded
        before an attach another save committed after this transaction's id."""
        other: Slice | None = db.session.get(Slice, self.other_id)
        assert other is not None
        with override_user(self.admin):
            other.description = "First flush"
            db.session.flush()

            def attach(session: Session) -> None:
                dashboard: Dashboard | None = session.get(Dashboard, self.dashboard_id)
                chart: Slice | None = session.get(Slice, self.chart_id)
                assert dashboard is not None
                assert chart is not None
                dashboard.slices.append(chart)

            _Worker("admin", attach).join()
            dashboard: Dashboard | None = db.session.get(Dashboard, self.dashboard_id)
            assert dashboard is not None
            db.session.refresh(dashboard)
            dashboard.slices = []
            with pytest.raises(VersionOrderConflictError):
                db.session.flush()
        db.session.rollback()

    def test_unchanged_assignment_does_not_refuse(self) -> None:
        """An object assigned its current value is not versioned, so a newer
        concurrent version of it does not refuse this save."""
        chart: Slice | None = db.session.get(Slice, self.chart_id)
        other: Slice | None = db.session.get(Slice, self.other_id)
        assert chart is not None
        assert other is not None
        with override_user(self.admin):
            other.description = "First flush"
            db.session.flush()

            def rename(session: Session) -> None:
                concurrent: Slice | None = session.get(Slice, self.chart_id)
                assert concurrent is not None
                concurrent.slice_name = "Concurrent save renamed"

            _Worker("admin", rename).join()
            chart.viz_type = chart.viz_type
            other.description = "Second flush"
            db.session.commit()
        assert _versions(Slice, self.other_id)[-1]["description"] == "Second flush"

    def _waiting_color_merge(
        self,
        *,
        first_is_save: bool,
        second_is_save: bool,
        repeatable_read: bool = False,
        mark_updated: bool = True,
    ) -> None:
        """Two real commands serialize their JSON merges and version the result."""
        with override_user(self.admin):
            dashboard: Dashboard | None = db.session.get(Dashboard, self.dashboard_id)
            assert dashboard is not None
            dashboard.json_metadata = json.dumps({"unrelated": "keep"})
            db.session.commit()
            changed_on: datetime = dashboard.changed_on
            before: int = len(_versions(Dashboard, self.dashboard_id))
            first_data: dict[str, Any] = {"label_colors": {"East": "#123456"}}
            first: UpdateDashboardCommand = (
                UpdateDashboardCommand(
                    self.dashboard_id, {"json_metadata": json.dumps(first_data)}
                )
                if first_is_save
                else UpdateDashboardColorsConfigCommand(
                    self.dashboard_id, first_data, mark_updated=mark_updated
                )
            )
            # Execute the command body, retaining its transaction to observe the wait.
            first.run.__wrapped__(first)

            def save(session: Session) -> None:
                if repeatable_read:
                    assert (
                        session.connection().get_isolation_level() == "REPEATABLE READ"
                    )
                stale: Dashboard | None = session.get(Dashboard, self.dashboard_id)
                assert stale is not None
                assert json.loads(stale.json_metadata) == {"unrelated": "keep"}
                if second_is_save:
                    UpdateDashboardCommand(
                        self.dashboard_id,
                        {
                            "json_metadata": json.dumps(
                                {"color_scheme": "supersetColors"}
                            )
                        },
                    ).run()
                else:
                    UpdateDashboardColorsConfigCommand(
                        self.dashboard_id,
                        {"color_scheme": "supersetColors"},
                        mark_updated=mark_updated,
                    ).run()

            worker: _Worker = _Worker(
                "admin",
                save,
                isolation_level="REPEATABLE READ" if repeatable_read else None,
            )
            try:
                worker.wait_until_blocked_on_a_lock()
                db.session.commit()
            finally:
                db.session.rollback()
                worker.thread.join(timeout=30)
            worker.join()

        connection: Connection
        with db.engine.connect() as connection:
            stored: dict[str, Any] = json.loads(
                connection.execute(
                    sa.select(Dashboard.json_metadata).where(
                        Dashboard.id == self.dashboard_id
                    )
                ).scalar_one()
            )
        assert stored["unrelated"] == "keep"
        assert stored["label_colors"] == {"East": "#123456"}
        assert stored["color_scheme"] == "supersetColors"
        if not mark_updated:
            db.session.refresh(dashboard)
            assert dashboard.changed_on == changed_on
        versions: list[dict[str, Any]] = _versions(Dashboard, self.dashboard_id)
        assert len(versions) == before + 2
        assert json.loads(versions[-1]["json_metadata"]) == stored
        if not repeatable_read:
            # Version validity ordering requires READ COMMITTED; the MySQL
            # repeatable-read case checks the metadata current-read only.
            assert _open_versions(Dashboard, self.dashboard_id) == [versions[-1]]

    def test_waiting_color_sync_keeps_both_color_keys(self) -> None:
        """A second color sync waits before reading the metadata it merges."""
        self._waiting_color_merge(first_is_save=False, second_is_save=False)

    def test_waiting_unmarked_color_sync_preserves_audit_time(self) -> None:
        """Unmarked syncs keep the lock and audit time through their only commit."""
        self._waiting_color_merge(
            first_is_save=False, second_is_save=False, mark_updated=False
        )

    def test_waiting_color_sync_keeps_dashboard_save(self) -> None:
        """Color sync retains metadata committed by a dashboard save."""
        self._waiting_color_merge(first_is_save=True, second_is_save=False)

    def test_waiting_dashboard_save_keeps_color_sync(self) -> None:
        """A dashboard save retains color keys absent from its own payload."""
        self._waiting_color_merge(first_is_save=False, second_is_save=True)

    def test_metadata_lock_alone_does_not_change_audit_or_history(self) -> None:
        """The fence is not an edit and produces no phantom version."""
        dashboard: Dashboard | None = db.session.get(Dashboard, self.dashboard_id)
        assert dashboard is not None
        changed_on: datetime = dashboard.changed_on
        changed_by: int | None = dashboard.changed_by_fk
        before: list[dict[str, Any]] = _versions(Dashboard, self.dashboard_id)
        assert self.get_user("gamma").id != changed_by
        with override_user(self.get_user("gamma")):
            DashboardDAO.lock_metadata(dashboard)
            db.session.commit()
        db.session.refresh(dashboard)
        assert dashboard.changed_on == changed_on
        assert dashboard.changed_by_fk == changed_by
        assert _versions(Dashboard, self.dashboard_id) == before

    def test_color_sync_refreshes_mysql_repeatable_read_snapshot(self) -> None:
        """MySQL's locking read escapes the waiting editor's old snapshot."""
        if db.engine.dialect.name != "mysql":
            pytest.skip("MySQL repeatable-read current-read behavior")
        self._waiting_color_merge(
            first_is_save=False, second_is_save=False, repeatable_read=True
        )

    def test_unchanged_unmarked_color_sync_does_not_change_audit_or_history(
        self,
    ) -> None:
        """Repeating the same background sync produces no audit or history edit."""
        dashboard: Dashboard | None = db.session.get(Dashboard, self.dashboard_id)
        assert dashboard is not None
        with override_user(self.admin):
            UpdateDashboardColorsConfigCommand(
                self.dashboard_id,
                {"color_scheme": "supersetColors"},
                mark_updated=False,
            ).run()
            changed_on: datetime = dashboard.changed_on
            before: list[dict[str, Any]] = _versions(Dashboard, self.dashboard_id)
            UpdateDashboardColorsConfigCommand(
                self.dashboard_id,
                {"color_scheme": "supersetColors"},
                mark_updated=False,
            ).run()
        db.session.refresh(dashboard)
        assert dashboard.changed_on == changed_on
        assert _versions(Dashboard, self.dashboard_id) == before

    def test_color_sync_preserves_committed_audit_time_when_not_marking_updated(
        self,
    ) -> None:
        """An unmarked sync must not restore a stale pre-lock audit timestamp."""
        dashboard: Dashboard | None = db.session.get(Dashboard, self.dashboard_id)
        assert dashboard is not None
        committed_time: datetime = datetime(2025, 5, 5, 12, 0)
        _commit_out_of_band(
            Dashboard.__table__,
            self.dashboard_id,
            changed_on=committed_time,
            json_metadata=json.dumps({"unrelated": "keep"}),
        )
        with override_user(self.admin):
            UpdateDashboardColorsConfigCommand(
                self.dashboard_id,
                {"color_scheme": "supersetColors"},
                mark_updated=False,
            ).run()
        db.session.refresh(dashboard)
        assert dashboard.changed_on == committed_time
        assert json.loads(dashboard.json_metadata) == {
            "unrelated": "keep",
            "color_scheme": "supersetColors",
        }
