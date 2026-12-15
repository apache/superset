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
"""Deleting a theme records a version of every dashboard it clears.

The theme delete sets ``theme_id`` to NULL on the dashboards that use the
theme. ``theme_id`` is versioned, so each of those dashboards needs a new
version holding the cleared theme. Otherwise the latest version still names
the deleted theme, and history and restore disagree with the live row.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from flask import current_app

from superset import db, security_manager
from superset.commands.dashboard.restore_version import (
    RestoreDashboardVersionCommand,
)
from superset.commands.theme.delete import DeleteThemeCommand
from superset.models.core import Theme
from superset.models.dashboard import Dashboard
from superset.subjects.utils import get_user_subject
from superset.utils.core import override_user
from superset.versioning.queries import derive_version_uuid
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.conftest import with_feature_flags


def _dashboard_versions(dashboard_id: int) -> list[dict[str, Any]]:
    """Return the dashboard's version rows with the acting user, oldest first."""
    metadata = sa.MetaData()
    versions = sa.Table("dashboards_version", metadata, autoload_with=db.engine)
    transactions = sa.Table("version_transaction", metadata, autoload_with=db.engine)
    query = (
        sa.select(
            versions.c.transaction_id,
            versions.c.theme_id,
            transactions.c.user_id,
        )
        .join(transactions, transactions.c.id == versions.c.transaction_id)
        .where(versions.c.id == dashboard_id)
        .order_by(versions.c.transaction_id)
    )
    with db.engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]


def _backend_pid(connection: sa.engine.Connection) -> int:
    """Return the PostgreSQL backend pid serving ``connection``."""
    return connection.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()


def _wait_for_lock_waiter(holder_pid: int, timeout: float = 10.0) -> bool:
    """Wait until some session is blocked by a lock ``holder_pid`` holds."""
    query = sa.text(
        "SELECT count(*) FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))"
    )
    deadline = time.monotonic() + timeout
    with db.engine.connect() as probe:
        while time.monotonic() < deadline:
            if probe.execute(query, {"pid": holder_pid}).scalar_one():
                return True
            time.sleep(0.05)
    return False


class TestThemeDeleteVersions(SupersetTestCase):
    """Theme deletion writes dashboard versions for the cleared theme."""

    def setUp(self) -> None:
        super().setUp()
        admin: Any = self.get_user("admin")
        creator: Any = self.get_user("gamma")
        self.admin = admin
        self.creator_id: int = creator.id
        theme = Theme(theme_name="Theme delete versions", json_data="{}")
        other_theme = Theme(theme_name="Theme delete versions other", json_data="{}")
        with override_user(admin):
            db.session.add_all([theme, other_theme])
            db.session.commit()
        # Another user creates the dashboards, so the version written by the
        # theme delete can be told apart from the creating one.
        with override_user(creator):
            dashboard = Dashboard(
                dashboard_title="Theme delete versions dashboard",
                slug="theme-delete-versions-dashboard",
                theme_id=theme.id,
                editors=[get_user_subject(admin.id)],
            )
            trashed = Dashboard(
                dashboard_title="Theme delete versions trashed dashboard",
                slug="theme-delete-versions-trashed",
                theme_id=theme.id,
                editors=[get_user_subject(admin.id)],
                deleted_at=datetime.now(),
            )
            db.session.add_all([dashboard, trashed])
            db.session.commit()
        self.theme_id: int = theme.id
        self.other_theme_id: int = other_theme.id
        self.dashboard_id: int = dashboard.id
        assert dashboard.uuid is not None
        self.dashboard_uuid: UUID = dashboard.uuid
        self.trashed_id: int = trashed.id

    def tearDown(self) -> None:
        db.session.rollback()
        for model, row_id in (
            (Dashboard, self.dashboard_id),
            (Dashboard, self.trashed_id),
            (Theme, self.theme_id),
            (Theme, self.other_theme_id),
        ):
            table: sa.Table = model.__table__
            db.session.execute(sa.delete(table).where(table.c.id == row_id))
        db.session.commit()
        super().tearDown()

    def _delete_theme(self) -> None:
        with override_user(self.admin):
            DeleteThemeCommand([self.theme_id]).run()

    def test_theme_delete_records_dashboard_version(self) -> None:
        """The deleting user's version of the dashboard has no theme."""
        self._delete_theme()

        versions = _dashboard_versions(self.dashboard_id)
        assert [version["theme_id"] for version in versions] == [self.theme_id, None]
        assert [version["user_id"] for version in versions] == [
            self.creator_id,
            self.admin.id,
        ]

    def test_theme_delete_keeps_concurrently_chosen_theme(self) -> None:
        """A dashboard switched to another theme mid-delete keeps that theme.

        A second transaction moves the dashboard to the other theme and holds
        its row lock while the delete starts. The delete must wait for it and
        then leave the dashboard alone, because it no longer uses the deleted
        theme.
        """
        if db.engine.dialect.name != "postgresql":
            self.skipTest("needs row locks that block across connections")
        app = current_app._get_current_object()  # pylint: disable=protected-access
        errors: list[BaseException] = []

        def delete_in_own_session() -> None:
            with app.app_context():
                try:
                    with override_user(security_manager.find_user("admin")):
                        DeleteThemeCommand([self.theme_id]).run()
                except BaseException as ex:  # pylint: disable=broad-except
                    errors.append(ex)
                finally:
                    db.session.remove()

        table = Dashboard.__table__
        worker = threading.Thread(target=delete_in_own_session, daemon=True)
        # Closing ``other`` without a commit rolls the switch back, which
        # releases the worker if an assertion fails before the commit; the
        # join then lets it finish before tearDown removes the fixtures.
        try:
            with db.engine.connect() as other:
                switch = other.begin()
                other.execute(
                    sa.update(table)
                    .where(table.c.id == self.dashboard_id)
                    .values(theme_id=self.other_theme_id)
                )
                worker.start()
                # The delete reaches the dashboard row and waits on the lock
                # held by ``other``.
                assert _wait_for_lock_waiter(_backend_pid(other))
                switch.commit()
        finally:
            if worker.ident is not None:
                worker.join(timeout=30)

        assert not worker.is_alive()
        assert errors == []
        theme_id = db.session.execute(
            sa.select(table.c.theme_id).where(table.c.id == self.dashboard_id)
        ).scalar_one()
        assert theme_id == self.other_theme_id

    @with_feature_flags(SOFT_DELETE=True)
    def test_theme_delete_clears_and_versions_soft_deleted_dashboard(self) -> None:
        """A dashboard in the trash still loses the theme, with a version."""
        self._delete_theme()

        assert db.session.get(Theme, self.theme_id) is None
        live_theme_id = db.session.execute(
            sa.select(Dashboard.__table__.c.theme_id).where(
                Dashboard.__table__.c.id == self.trashed_id
            )
        ).scalar_one()
        assert live_theme_id is None
        versions = _dashboard_versions(self.trashed_id)
        assert [version["theme_id"] for version in versions] == [self.theme_id, None]

    def test_restore_returns_dashboard_to_no_theme(self) -> None:
        """Restoring the version written by the theme delete clears the theme."""
        self._delete_theme()
        cleared_tx = _dashboard_versions(self.dashboard_id)[-1]["transaction_id"]
        with override_user(self.admin):
            dashboard = db.session.get(Dashboard, self.dashboard_id)
            dashboard.theme_id = self.other_theme_id
            db.session.commit()

            RestoreDashboardVersionCommand(
                self.dashboard_uuid,
                derive_version_uuid(self.dashboard_uuid, cleared_tx),
            ).run()

        db.session.expire_all()
        assert db.session.get(Dashboard, self.dashboard_id).theme_id is None
