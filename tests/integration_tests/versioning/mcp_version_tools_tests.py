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
"""The MCP version tools against real version tables and restore commands.

The unit tests mock the DAO and the commands; these prove what mocks cannot:
a restore through the MCP flow commits and records a restore version, refusals
leave the object and its history unchanged, and a dashboard restore reports
the charts it removed, re-attached and skipped.

The suite runs with ``ENABLE_VERSIONING_CAPTURE`` and ``VERSION_HISTORY`` on
(``tests/integration_tests/superset_test_config.py``); ``conftest.py`` clears
the version tables around each test.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from flask_appbuilder.security.sqla.models import User

from superset import db, security_manager
from superset.connectors.sqla.models import SqlaTable
from superset.mcp_service.common.version_schemas import (
    RestoreVersionResponse,
    VersionListResponse,
    VersionSummary,
)
from superset.mcp_service.version_history import (
    chart_versions,
    dashboard_versions,
    list_object_versions,
    restore_object_version,
    VersionedObject,
)
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.utils.core import override_user
from tests.integration_tests.base_tests import SupersetTestCase

_PREFIX: str = "mcp_version_tools"


class TestMcpVersionTools(SupersetTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._created: list[object] = []

    def tearDown(self) -> None:
        db.session.rollback()
        for obj in reversed(self._created):
            merged: object = db.session.merge(obj)
            db.session.delete(merged)
        db.session.commit()
        super().tearDown()

    @contextmanager
    def _as_user(self, username: str) -> Iterator[None]:
        user: User | None = security_manager.find_user(username)
        assert user is not None
        with self.app.test_request_context(), override_user(user):
            yield

    @contextmanager
    def _as_admin(self) -> Iterator[None]:
        with self._as_user("admin"):
            yield

    def _add(self, obj: object) -> object:
        db.session.add(obj)
        db.session.commit()
        self._created.append(obj)
        return obj

    def _dataset(self) -> SqlaTable:
        database: object = self._add(
            Database(database_name=f"{_PREFIX}_db", sqlalchemy_uri="sqlite://")
        )
        return self._add(  # type: ignore[return-value]
            SqlaTable(table_name=f"{_PREFIX}_table", database=database)
        )

    def _chart(self, dataset: SqlaTable, name: str) -> Slice:
        return self._add(  # type: ignore[return-value]
            Slice(
                slice_name=name,
                datasource_type="table",
                datasource_id=dataset.id,
                viz_type="table",
                params="{}",
            )
        )

    def _list(
        self, obj_kind: Callable[[], VersionedObject], identifier: int
    ) -> VersionListResponse:
        with self._as_admin():
            return list_object_versions(obj_kind(), identifier, 1, 50)

    def _restore(
        self,
        obj_kind: Callable[[], VersionedObject],
        identifier: int,
        version_uuid: str,
    ) -> RestoreVersionResponse:
        with self._as_admin():
            return restore_object_version(obj_kind(), identifier, version_uuid)

    def _chart_with_two_edits(self) -> tuple[Slice, str]:
        """A chart saved as v1 then v2; returns it and the v1 version uuid."""
        chart: Slice = self._chart(self._dataset(), f"{_PREFIX} chart")
        chart.description = "v1"
        db.session.commit()
        chart.description = "v2"
        db.session.commit()
        history: VersionListResponse = self._list(chart_versions, chart.id)
        assert history.success, history.error
        assert history.versions[0].is_current
        target: VersionSummary = history.versions[1]
        return chart, target.version_uuid

    def test_chart_restore_records_a_restore_version(self) -> None:
        chart: Slice
        target_uuid: str
        chart, target_uuid = self._chart_with_two_edits()
        before: VersionListResponse = self._list(chart_versions, chart.id)
        target_number: int = next(
            v.version_number for v in before.versions if v.version_uuid == target_uuid
        )

        result: RestoreVersionResponse = self._restore(
            chart_versions, chart.id, target_uuid
        )

        assert result.success, result.error
        assert result.restored_to is not None
        assert result.restored_to.version_number == target_number
        db.session.expire_all()
        assert db.session.get(Slice, chart.id).description == "v1"
        after: VersionListResponse = self._list(chart_versions, chart.id)
        assert after.total_count == before.total_count + 1
        newest: VersionSummary = after.versions[0]
        assert newest.restored_from is not None
        assert newest.restored_from.version_uuid == target_uuid
        assert newest.restored_from.version_number == target_number
        assert result.new_version is not None
        assert result.new_version.version_uuid == newest.version_uuid

    def test_restoring_the_current_version_writes_nothing(self) -> None:
        chart: Slice
        chart, _ = self._chart_with_two_edits()
        before: VersionListResponse = self._list(chart_versions, chart.id)

        result: RestoreVersionResponse = self._restore(
            chart_versions, chart.id, before.versions[0].version_uuid
        )

        assert result.error_type == "AlreadyCurrent"
        assert self._list(chart_versions, chart.id).total_count == before.total_count

    def test_capture_off_refuses_the_restore(self) -> None:
        chart: Slice
        target_uuid: str
        chart, target_uuid = self._chart_with_two_edits()

        with patch("superset.versioning.utils.capture_enabled", return_value=False):
            result: RestoreVersionResponse = self._restore(
                chart_versions, chart.id, target_uuid
            )

        assert result.error_type == "CaptureDisabled"
        db.session.expire_all()
        assert db.session.get(Slice, chart.id).description == "v2"

    def test_missing_datasource_is_refused_and_nothing_changes(self) -> None:
        database: object = self._add(
            Database(database_name=f"{_PREFIX}_db", sqlalchemy_uri="sqlite://")
        )
        working: SqlaTable = self._add(  # type: ignore[assignment]
            SqlaTable(table_name=f"{_PREFIX}_working", database=database)
        )
        doomed: SqlaTable = SqlaTable(table_name=f"{_PREFIX}_doomed", database=database)
        db.session.add(doomed)
        db.session.commit()
        chart: Slice = self._chart(doomed, f"{_PREFIX} rebound")
        chart.description = "on the doomed dataset"
        db.session.commit()
        doomed_version: str = (
            self._list(chart_versions, chart.id).versions[0].version_uuid
        )
        chart.datasource_id = working.id
        chart.description = "working"
        db.session.commit()
        db.session.delete(doomed)
        db.session.commit()
        before: VersionListResponse = self._list(chart_versions, chart.id)

        result: RestoreVersionResponse = self._restore(
            chart_versions, chart.id, doomed_version
        )

        assert result.success is False
        assert result.error_type == "RestoreRefused"
        assert result.error
        db.session.expire_all()
        restored: Any = db.session.get(Slice, chart.id)
        assert (restored.datasource_type, restored.datasource_id) == (
            "table",
            working.id,
        )
        assert restored.description == "working"
        assert self._list(chart_versions, chart.id).total_count == before.total_count

    def test_dashboard_restore_reports_chart_membership(self) -> None:
        dataset: SqlaTable = self._dataset()
        kept: Slice = self._chart(dataset, f"{_PREFIX} kept")
        unlinked: Slice = self._chart(dataset, f"{_PREFIX} unlinked later")
        deleted: Slice = Slice(
            slice_name=f"{_PREFIX} deleted later",
            datasource_type="table",
            datasource_id=dataset.id,
            viz_type="table",
            params="{}",
        )
        db.session.add(deleted)
        db.session.commit()
        dashboard: Dashboard = self._add(  # type: ignore[assignment]
            Dashboard(dashboard_title=f"{_PREFIX} dashboard", slug=None)
        )
        dashboard.slices = [kept, unlinked, deleted]
        dashboard.dashboard_title = f"{_PREFIX} dashboard v1"
        db.session.commit()
        target_uuid: str = (
            self._list(dashboard_versions, dashboard.id).versions[0].version_uuid
        )

        added: Slice = self._chart(dataset, f"{_PREFIX} added later")
        dashboard.slices = [kept, added]
        dashboard.dashboard_title = f"{_PREFIX} dashboard v2"
        db.session.commit()
        deleted_id: int = deleted.id
        db.session.delete(deleted)
        db.session.commit()

        result: RestoreVersionResponse = self._restore(
            dashboard_versions, dashboard.id, target_uuid
        )

        assert result.success, result.error
        assert result.removed_chart_ids == [added.id]
        assert result.reattached_chart_ids == [unlinked.id]
        assert result.skipped_chart_ids == [deleted_id]
        assert result.object_name == f"{_PREFIX} dashboard v1"
        newest: VersionSummary = self._list(dashboard_versions, dashboard.id).versions[
            0
        ]
        assert newest.restored_from is not None
        assert newest.restored_from.version_uuid == target_uuid
        db.session.expire_all()
        restored: Any = db.session.get(Dashboard, dashboard.id)
        assert {c.id for c in restored.slices} == {kept.id, unlinked.id}
        restored.slices = []
        db.session.commit()

    def test_visible_chart_needs_editorship_and_hidden_chart_is_not_found(
        self,
    ) -> None:
        """The real RBAC filter and editorship check, not mocks: Alpha sees
        every chart but edits none it does not own; Gamma has no access to
        this dataset, so the chart reads exactly like a missing id."""
        chart: Slice
        target_uuid: str
        chart, target_uuid = self._chart_with_two_edits()

        with self._as_user("alpha"):
            listed: VersionListResponse = list_object_versions(
                chart_versions(), chart.id, 1, 20
            )
            restored: Any = restore_object_version(
                chart_versions(), chart.id, target_uuid
            )
        with self._as_user("gamma"):
            hidden: VersionListResponse = list_object_versions(
                chart_versions(), chart.id, 1, 20
            )
            missing: VersionListResponse = list_object_versions(
                chart_versions(), 987654321, 1, 20
            )

        for refused in (listed, restored):
            assert refused.error_type == "Forbidden"
            assert refused.permission_denied is True
            assert refused.object_name is None
            assert chart.slice_name not in (refused.error or "")
        assert listed.versions == []
        assert hidden.error_type == "NotFound"
        assert hidden.object_name is None
        assert (hidden.error or "").replace(str(chart.id), "N") == (
            missing.error or ""
        ).replace("987654321", "N")
        db.session.expire_all()
        assert db.session.get(Slice, chart.id).description == "v2"
