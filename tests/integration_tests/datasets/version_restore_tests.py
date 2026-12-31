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
"""Integration tests for Dataset (SqlaTable) version restore.

Covers POST /api/v1/dataset/<uuid>/versions/<version_uuid>/restore: the
non-destructive revert applies the target snapshot, reverts child
column/metric edits (re-adding removed children and dropping added ones)
in a single transaction, denies callers without write permission, and
returns the documented 400/404 errors.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy_continuum import version_class

from superset import security_manager
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.extensions import db
from superset.utils import json as _json
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.constants import ADMIN_USERNAME, GAMMA_USERNAME
from tests.integration_tests.fixtures.birth_names_dashboard import (  # noqa: F401
    load_birth_names_dashboard_with_slices,
    load_birth_names_data,
)


def _get_table_column_version_rows(column: TableColumn) -> list[Any]:
    ver_cls = version_class(TableColumn)
    return (
        db.session.query(ver_cls)
        .filter(ver_cls.id == column.id)
        .order_by(ver_cls.transaction_id.asc())
        .all()
    )


def _get_sql_metric_version_rows(metric: SqlMetric) -> list[Any]:
    ver_cls = version_class(SqlMetric)
    return (
        db.session.query(ver_cls)
        .filter(ver_cls.id == metric.id)
        .order_by(ver_cls.transaction_id.asc())
        .all()
    )


def _get_table_version_rows(table: SqlaTable) -> list[Any]:
    ver_cls = version_class(SqlaTable)
    return (
        db.session.query(ver_cls)
        .filter(ver_cls.id == table.id)
        .order_by(ver_cls.transaction_id.asc())
        .all()
    )


def _persist_fixture_state() -> None:
    """Force fixture's pending INSERTs to commit in their own transaction.

    The birth_names fixture stages charts and the dashboard via session.add()
    but does not commit. Without this, the test's first commit batches the
    INSERTs and UPDATEs into the same Continuum transaction, causing the
    existing version row to be updated in place instead of a new one being
    created.
    """
    db.session.commit()


class TestDatasetRestoreApi(SupersetTestCase):
    """T039 — POST /api/v1/dataset/<uuid>/versions/<version_uuid>/restore."""

    @pytest.fixture(autouse=True)
    def _load_data(self, load_birth_names_dashboard_with_slices):  # noqa: PT004, F811
        pass

    def _restore(self, dataset_uuid: str, version_uuid: str) -> Any:
        return self.client.post(
            f"/api/v1/dataset/{dataset_uuid}/versions/{version_uuid}/restore"
        )

    def test_restore_applies_scalar_field(self) -> None:
        """Restore a dataset's description edit."""
        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        table_uuid = str(table.uuid)
        entity_uuid = table.uuid
        assert entity_uuid is not None
        table_id = table.id
        original_description = table.description

        # Two more edits to produce a non-trivial history.
        table.description = "restore-test v1"
        db.session.commit()
        table.description = "restore-test v2"
        db.session.commit()

        ver_cls = version_class(SqlaTable)
        rows = (
            db.session.query(
                ver_cls.transaction_id,
                ver_cls.operation_type,
                ver_cls.description,
            )
            .filter(ver_cls.id == table_id)
            .order_by(ver_cls.transaction_id.asc())
            .all()
        )
        target_row = next(
            (row for row in rows if row.description == original_description),
            None,
        )
        assert target_row is not None, (
            f"No version with original description; rows={rows}"
        )
        target_uuid = str(derive_version_uuid(entity_uuid, target_row.transaction_id))

        self.login(ADMIN_USERNAME)
        rv = self._restore(table_uuid, target_uuid)
        assert rv.status_code == 200, rv.data

        db.session.expire_all()
        table = db.session.query(SqlaTable).filter(SqlaTable.id == table_id).one()
        assert table.description == original_description

        # Cleanup
        table.description = original_description
        db.session.commit()

    def test_restore_with_column_edits_reverts_columns(self) -> None:
        """After editing a column's description, restoring an earlier version
        reverts the column."""
        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        table_uuid = str(table.uuid)
        entity_uuid = table.uuid
        assert entity_uuid is not None
        table_id = table.id

        col = table.columns[0]
        col_name = col.column_name
        original_col_description = col.description

        # Snapshot target version before our column edit.
        ver_cls = version_class(SqlaTable)
        last_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == table_id)
            .order_by(ver_cls.transaction_id.desc())
            .limit(1)
            .scalar()
        )
        assert last_tx is not None
        target_uuid = str(derive_version_uuid(entity_uuid, last_tx))

        col.description = "restore-test column edit"
        db.session.commit()

        self.login(ADMIN_USERNAME)
        rv = self._restore(table_uuid, target_uuid)
        assert rv.status_code == 200, rv.data

        # JSON-snapshot restore reassigns child PKs, so look up by natural
        # key (column_name) rather than the old id.
        db.session.expire_all()
        col = (
            db.session.query(TableColumn)
            .filter(TableColumn.table_id == table_id)
            .filter(TableColumn.column_name == col_name)
            .one()
        )
        assert col.description == original_col_description

        # Cleanup
        col.description = original_col_description
        db.session.commit()

    def test_restore_adds_back_removed_column_and_drops_added_one(self) -> None:
        """After a snapshot is taken, removing an existing column and adding
        a new one, restoring the snapshot must undo both operations."""
        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        table_id = table.id
        table_uuid = str(table.uuid)
        entity_uuid = table.uuid
        assert entity_uuid is not None

        original_col_names = sorted(c.column_name for c in table.columns)
        removed_name = table.columns[0].column_name

        # Capture a snapshot tx point by touching the dataset.
        table.description = "snapshot before column-swap"
        db.session.commit()

        ver_cls = version_class(SqlaTable)
        target_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == table_id)
            .order_by(ver_cls.transaction_id.desc())
            .limit(1)
            .scalar()
        )
        assert target_tx is not None
        target_uuid = str(derive_version_uuid(entity_uuid, target_tx))

        # Remove a column, add a new one, commit (moves history forward).
        db.session.delete(table.columns[0])
        db.session.add(
            TableColumn(
                table_id=table_id,
                column_name="__restore_test_calc__",
                expression="1",
            )
        )
        db.session.commit()

        assert removed_name not in {c.column_name for c in table.columns}
        assert "__restore_test_calc__" in {c.column_name for c in table.columns}

        self.login(ADMIN_USERNAME)
        rv = self._restore(table_uuid, target_uuid)
        assert rv.status_code == 200, rv.data

        db.session.expire_all()
        table = db.session.query(SqlaTable).filter(SqlaTable.id == table_id).one()
        restored_names = sorted(c.column_name for c in table.columns)
        assert restored_names == original_col_names

    def test_restore_emits_full_child_diff_in_one_transaction(self) -> None:
        """A restore that re-adds one column and drops another MUST write
        *both* change records under the same transaction. Under the prior
        per-relation flush loop the first flush emitted only the
        easier-to-detect change (the modification of a surviving
        column), the listener's tx-dedup guard then suppressed the
        second pass, and the addition record was silently lost from
        ``version_changes`` — the dropdown rendered the restore as an
        empty "Baseline" entry. Locks in the single-flush restore
        behavior in ``VersionDAO.restore_version``.
        """
        from superset.daos.version import derive_version_uuid
        from superset.versioning.changes import version_changes_table

        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        table_id = table.id
        table_uuid = str(table.uuid)
        entity_uuid = table.uuid
        assert entity_uuid is not None
        removed_name = table.columns[0].column_name
        added_name = "__restore_full_diff_test__"

        # Snapshot point captures the baseline.
        table.description = "snapshot before full-diff column swap"
        db.session.commit()

        ver_cls = version_class(SqlaTable)
        target_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == table_id)
            .order_by(ver_cls.transaction_id.desc())
            .limit(1)
            .scalar()
        )
        assert target_tx is not None
        target_uuid = str(derive_version_uuid(entity_uuid, target_tx))

        db.session.delete(table.columns[0])
        db.session.add(
            TableColumn(table_id=table_id, column_name=added_name, expression="1")
        )
        db.session.commit()

        self.login(ADMIN_USERNAME)
        rv = self._restore(table_uuid, target_uuid)
        assert rv.status_code == 200, rv.data
        db.session.expire_all()

        restore_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == table_id)
            .order_by(ver_cls.transaction_id.desc())
            .limit(1)
            .scalar()
        )
        rows = (
            db.session.connection()
            .execute(
                sa.select(
                    version_changes_table.c.kind,
                    version_changes_table.c.path,
                ).where(
                    version_changes_table.c.transaction_id == restore_tx,
                    version_changes_table.c.entity_kind == "dataset",
                    version_changes_table.c.entity_id == table_id,
                )
            )
            .all()
        )
        paths = {tuple(row.path) for row in rows}
        assert ("columns", added_name) in paths, (
            f"restore tx {restore_tx} did not emit removal record for "
            f"the added-then-restored-away column {added_name!r}; "
            f"observed paths={paths}"
        )
        assert ("columns", removed_name) in paths, (
            f"restore tx {restore_tx} did not emit addition record for "
            f"the deleted-then-restored column {removed_name!r}; "
            f"observed paths={paths}"
        )

    def test_restore_returns_404_for_unknown_uuid(self) -> None:
        self.login(ADMIN_USERNAME)
        rv = self._restore(
            "00000000-0000-0000-0000-000000000000",
            "00000000-0000-0000-0000-000000000001",
        )
        assert rv.status_code == 404

    def test_restore_returns_404_for_unknown_version_uuid(self) -> None:
        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        self.login(ADMIN_USERNAME)
        rv = self._restore(str(table.uuid), "00000000-0000-0000-0000-000000000099")
        assert rv.status_code == 404

    def test_restore_returns_400_for_invalid_entity_uuid(self) -> None:
        self.login(ADMIN_USERNAME)
        rv = self._restore("not-a-uuid", "00000000-0000-0000-0000-000000000001")
        assert rv.status_code == 400

    def test_restore_returns_400_for_invalid_version_uuid(self) -> None:
        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        self.login(ADMIN_USERNAME)
        rv = self._restore(str(table.uuid), "not-a-uuid")
        assert rv.status_code == 400

    def test_get_version_returns_historical_snapshot_with_children(self) -> None:
        """GET /versions/<uuid>/ on a dataset returns scalar fields and
        reconstructed columns/metrics, without modifying live state."""
        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        table_id = table.id
        table_uuid = str(table.uuid)
        entity_uuid = table.uuid
        assert entity_uuid is not None
        original_description = table.description
        original_col_names = sorted(c.column_name for c in table.columns)

        # Capture a snapshot point now; make a change after.
        ver_cls = version_class(SqlaTable)
        target_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == table_id)
            .order_by(ver_cls.transaction_id.desc())
            .limit(1)
            .scalar()
        )
        assert target_tx is not None
        target_uuid = str(derive_version_uuid(entity_uuid, target_tx))

        table.description = "edited after snapshot"
        db.session.commit()

        self.login(ADMIN_USERNAME)
        rv = self.client.get(f"/api/v1/dataset/{table_uuid}/versions/{target_uuid}/")
        assert rv.status_code == 200, rv.data
        body = _json.loads(rv.data.decode("utf-8"))["result"]

        # Scalar fields reflect the snapshot, not the live edit.
        assert body["description"] == original_description
        assert body["_version"]["version_uuid"] == target_uuid

        # Columns list matches original set.
        snapshot_col_names = sorted(c["column_name"] for c in body["columns"])
        assert snapshot_col_names == original_col_names

        # Metrics reconstructed.
        assert isinstance(body["metrics"], list)
        assert all("metric_name" in m for m in body["metrics"])

        # Live row remains in its edited state.
        db.session.expire_all()
        live = db.session.query(SqlaTable).filter(SqlaTable.id == table_id).one()
        assert live.description == "edited after snapshot"

        # Cleanup
        live.description = original_description
        db.session.commit()

    def test_put_response_returns_old_and_new_version_numbers(self) -> None:
        """PUT /api/v1/dataset/<id> should include old_version and new_version
        fields that match the list-versions endpoint's version_number values."""
        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        table_id = table.id
        original_description = table.description

        ver_cls = version_class(SqlaTable)
        count_before = db.session.query(ver_cls).filter(ver_cls.id == table_id).count()
        expected_old = count_before - 1 if count_before > 0 else None

        self.login(ADMIN_USERNAME)
        rv = self.client.put(
            f"/api/v1/dataset/{table_id}",
            json={"description": "version-number response test"},
        )
        assert rv.status_code == 200, rv.data
        body = _json.loads(rv.data.decode("utf-8"))
        assert body["id"] == table_id
        assert "old_version" in body
        assert "new_version" in body
        assert "old_transaction_id" in body
        assert "new_transaction_id" in body
        assert body["old_version"] == expected_old
        # new_version points to the live row post-commit. It is usually
        # old_version + 1, but can equal old_version when retention pruning
        # removed an older closed row in the same commit.
        assert body["new_version"] is not None
        assert body["new_version"] >= 0
        # Transaction ids are stable identifiers, so a successful update
        # always produces a new_transaction_id distinct from the previous
        # one (when old_transaction_id is known).
        if body["old_transaction_id"] is not None:
            assert body["new_transaction_id"] != body["old_transaction_id"]

        # Cleanup
        table = db.session.query(SqlaTable).filter(SqlaTable.id == table_id).one()
        table.description = original_description
        db.session.commit()

    def test_restore_denies_without_write_permission(self) -> None:
        """Gamma is read-only on Dataset — 403 on restore."""
        _persist_fixture_state()
        table: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert table is not None
        table_uuid = str(table.uuid)

        self.login(GAMMA_USERNAME)
        rv = self._restore(table_uuid, "00000000-0000-0000-0000-000000000001")
        assert rv.status_code == 403
        db.session.refresh(table)
        assert table.table_name == "birth_names"

    def test_restore_refuses_physical_table_claimed_by_another_dataset(self) -> None:
        """Restoring a version whose physical table another active dataset
        has since claimed must be refused, not land a silent twin."""
        from uuid import uuid4

        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        suffix = uuid4().hex[:8]
        original_name = f"restore_twin_{suffix}"
        renamed_name = f"restore_twin_{suffix}_renamed"
        birth_names: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert birth_names is not None
        database = birth_names.database

        first = SqlaTable(table_name=original_name, database=database)
        db.session.add(first)
        db.session.commit()
        first_id = first.id
        first_uuid = first.uuid
        assert first_uuid is not None

        # The dataset moves to a different physical table; another active
        # dataset then claims the original one.
        first.table_name = renamed_name
        db.session.commit()
        second = SqlaTable(table_name=original_name, database=database)
        db.session.add(second)
        db.session.commit()
        second_id = second.id

        try:
            ver_cls = version_class(SqlaTable)
            target_row = (
                db.session.query(ver_cls)
                .filter(
                    ver_cls.id == first_id,
                    ver_cls.table_name == original_name,
                )
                .order_by(ver_cls.transaction_id.asc())
                .first()
            )
            assert target_row is not None
            target_uuid = str(
                derive_version_uuid(first_uuid, target_row.transaction_id)
            )

            self.login(ADMIN_USERNAME)
            rv = self._restore(str(first_uuid), target_uuid)
            assert rv.status_code == 422, rv.data
            assert (
                b"another dataset already references the same physical table" in rv.data
            )

            db.session.expire_all()
            first = db.session.query(SqlaTable).filter(SqlaTable.id == first_id).one()
            assert first.table_name == renamed_name
            twins = (
                db.session.query(SqlaTable)
                .filter(
                    SqlaTable.database_id == database.id,
                    SqlaTable.table_name == original_name,
                )
                .all()
            )
            assert [twin.id for twin in twins] == [second_id]
        finally:
            db.session.rollback()
            for dataset_id in (first_id, second_id):
                dataset = db.session.get(SqlaTable, dataset_id)
                if dataset is not None:
                    db.session.delete(dataset)
            db.session.commit()

    def test_restore_refuses_physical_table_claimed_by_soft_deleted_dataset(
        self,
    ) -> None:
        """A soft-deleted claimant blocks the reclaim too, matching the
        update path: moving onto its identity would permanently block
        its own restore from trash."""
        from datetime import datetime
        from uuid import uuid4

        from superset.daos.version import derive_version_uuid

        _persist_fixture_state()
        suffix = uuid4().hex[:8]
        original_name = f"restore_trash_twin_{suffix}"
        renamed_name = f"restore_trash_twin_{suffix}_renamed"
        birth_names: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert birth_names is not None
        database = birth_names.database

        first = SqlaTable(table_name=original_name, database=database)
        db.session.add(first)
        db.session.commit()
        first_id = first.id
        first_uuid = first.uuid
        assert first_uuid is not None

        first.table_name = renamed_name
        db.session.commit()
        second = SqlaTable(table_name=original_name, database=database)
        db.session.add(second)
        db.session.commit()
        second_id = second.id
        second.deleted_at = datetime(2026, 1, 1, 12, 0, 0)
        db.session.commit()

        try:
            ver_cls = version_class(SqlaTable)
            target_row = (
                db.session.query(ver_cls)
                .filter(
                    ver_cls.id == first_id,
                    ver_cls.table_name == original_name,
                )
                .order_by(ver_cls.transaction_id.asc())
                .first()
            )
            assert target_row is not None
            target_uuid = str(
                derive_version_uuid(first_uuid, target_row.transaction_id)
            )

            self.login(ADMIN_USERNAME)
            rv = self._restore(str(first_uuid), target_uuid)
            assert rv.status_code == 422, rv.data
            assert (
                b"another dataset already references the same physical table" in rv.data
            )

            db.session.expire_all()
            first = db.session.query(SqlaTable).filter(SqlaTable.id == first_id).one()
            assert first.table_name == renamed_name
        finally:
            db.session.rollback()
            for dataset_id in (first_id, second_id):
                dataset = db.session.get(SqlaTable, dataset_id)
                if dataset is not None:
                    db.session.delete(dataset)
            db.session.commit()


class TestDatasetRestoreDataAccess(SupersetTestCase):
    """Restore re-runs the data-access check on the content being restored,
    consistent with the create/update path.

    An editor of a virtual dataset whose stored SQL reads a table the editor
    currently cannot reach must be refused the restore, exactly as the update
    PUT of that same content is refused. Granting the editor access to the
    source lets the restore proceed, and no-op restores for an editor who
    holds access are unaffected.
    """

    PROBE = "restore_access_probe"
    ROLE = "restore_dataaccess_editor"

    @pytest.fixture(autouse=True)
    def _load_data(self, load_birth_names_dashboard_with_slices):  # noqa: PT004, F811
        pass

    def tearDown(self) -> None:  # noqa: N802
        self._drop_probe_and_role()
        super().tearDown()

    def _drop_probe_and_role(self) -> None:
        db.session.rollback()
        for dataset in (
            db.session.query(SqlaTable).filter_by(table_name=self.PROBE).all()
        ):
            dataset.editors = []
            db.session.delete(dataset)
        if (user := security_manager.find_user(self.ROLE)) is not None:
            user.roles = []
            db.session.delete(user)
        db.session.commit()
        if (role := security_manager.find_role(self.ROLE)) is not None:
            db.session.delete(role)
            db.session.commit()

    def _build_virtual_history(
        self,
        template_params: str | None = None,
        later_edit: dict[str, Any] | None = None,
    ) -> tuple[Any, str]:
        """Create a virtual dataset reading ``birth_names`` and one later edit.

        Returns the dataset's uuid and the version_uuid of its first (insert)
        version, the target to restore to. By default every version carries
        the same source-reading SQL, so restoring any of them re-binds that
        SQL. ``template_params`` is stored on the first version, and
        ``later_edit`` (attribute name to value) is applied as the later edit,
        so the live dataset can differ from the version being restored.
        """
        from superset.daos.version import derive_version_uuid

        self._drop_probe_and_role()  # defensive: clear any leftover from a prior run
        _persist_fixture_state()
        source: SqlaTable = (
            db.session.query(SqlaTable)
            .filter(SqlaTable.table_name == "birth_names")
            .first()
        )
        assert source is not None

        virtual = SqlaTable(
            table_name=self.PROBE,
            database=source.database,
            schema=source.schema,
            sql="SELECT * FROM birth_names",
            template_params=template_params,
        )
        db.session.add(virtual)
        db.session.commit()  # insert version (op=0)
        entity_uuid = virtual.uuid
        entity_id = virtual.id

        virtual.description = "a later edit, to give the history a second row"
        for attribute, value in (later_edit or {}).items():
            setattr(virtual, attribute, value)
        db.session.commit()

        ver_cls = version_class(SqlaTable)
        # Filter by (id, uuid): the integer id is reused across test-created
        # entities, so a predecessor's version rows share this id; only the
        # uuid pins the rows that belong to this dataset.
        earliest_tx = (
            db.session.query(ver_cls.transaction_id)
            .filter(ver_cls.id == entity_id, ver_cls.uuid == entity_uuid)
            .order_by(ver_cls.transaction_id.asc())
            .first()
        )
        assert earliest_tx is not None
        return entity_uuid, str(derive_version_uuid(entity_uuid, earliest_tx[0]))

    def _make_editor_without_access(self, entity_uuid: Any) -> Any:
        """A non-admin editor of the probe that holds no data-source grant."""
        from superset.subjects.utils import get_user_subject

        user = self.create_user_with_roles(
            self.ROLE,
            [self.ROLE],
            should_create_roles=True,  # Gamma copy WITHOUT data permissions
        )
        subject = get_user_subject(user.id)
        assert subject is not None
        dataset = db.session.query(SqlaTable).filter_by(uuid=entity_uuid).one()
        dataset.editors = [subject]
        db.session.commit()
        return user

    def test_restore_refused_for_editor_without_source_access(self) -> None:
        """Mirror the update PUT: an editor lacking access to the restored
        SQL's table is refused the restore; granting access lets it proceed."""
        from superset.commands.dataset.exceptions import DatasetForbiddenError
        from superset.commands.dataset.restore_version import (
            RestoreDatasetVersionCommand,
        )
        from superset.utils.core import override_user

        entity_uuid, version_uuid = self._build_virtual_history()
        editor = self._make_editor_without_access(entity_uuid)

        # Sanity: the editor really is an editor (editorship alone passes).
        with override_user(editor):
            security_manager.raise_for_editorship(
                db.session.query(SqlaTable).filter_by(uuid=entity_uuid).one()
            )

        with override_user(editor):
            with pytest.raises(DatasetForbiddenError):
                RestoreDatasetVersionCommand(entity_uuid, UUID(version_uuid)).run()
        db.session.rollback()

        # Grant the same editor access to any data source: the restore now
        # proceeds, confirming it was the data-access gate (not editorship)
        # that refused it and that legitimate editors are unaffected.
        role = security_manager.find_role(self.ROLE)
        security_manager.add_permission_role(
            role,
            security_manager.find_permission_view_menu(
                "all_datasource_access", "all_datasource_access"
            ),
        )
        db.session.commit()
        with override_user(editor):
            result = RestoreDatasetVersionCommand(entity_uuid, UUID(version_uuid)).run()
        assert result.entity.uuid == entity_uuid

    def test_restore_succeeds_for_admin_editor(self) -> None:
        """An admin (editor with full access) restores the same version; the
        data-access re-check is a no-op for a holder of the grant."""
        from superset.commands.dataset.restore_version import (
            RestoreDatasetVersionCommand,
        )
        from superset.utils.core import override_user

        entity_uuid, version_uuid = self._build_virtual_history()
        admin = self.get_user(ADMIN_USERNAME)

        with override_user(admin):
            result = RestoreDatasetVersionCommand(entity_uuid, UUID(version_uuid)).run()
        assert result.entity.uuid == entity_uuid

    def test_restore_of_physical_dataset_to_virtual_version_checks_its_sql(
        self,
    ) -> None:
        """The live dataset is physical and the version being restored is
        virtual, so the restore is authorized against the version's SQL."""
        from superset.commands.dataset.exceptions import DatasetForbiddenError
        from superset.commands.dataset.restore_version import (
            RestoreDatasetVersionCommand,
        )
        from superset.sql.parse import Table
        from superset.utils.core import override_user

        entity_uuid, version_uuid = self._build_virtual_history(
            later_edit={"sql": None}
        )
        editor = self._make_editor_without_access(entity_uuid)

        # The editor may read the live dataset's own physical table, and
        # nothing else: a check made against the live (physical) definition
        # would pass, so only one made against the version's SQL refuses.
        live = db.session.query(SqlaTable).filter_by(uuid=entity_uuid).one()
        assert not live.sql
        role = security_manager.find_role(self.ROLE)
        security_manager.add_permission_role(
            role,
            security_manager.add_permission_view_menu(
                "datasource_access", live.get_perm()
            ),
        )
        db.session.commit()
        with override_user(editor):
            security_manager.raise_for_access(
                database=live.database,
                table=Table(live.table_name, live.schema, live.catalog),
                allow_editorship=False,
            )

        with override_user(editor):
            with pytest.raises(DatasetForbiddenError):
                RestoreDatasetVersionCommand(entity_uuid, UUID(version_uuid)).run()
        db.session.rollback()
        db.session.expire_all()
        live = db.session.query(SqlaTable).filter_by(uuid=entity_uuid).one()
        assert not live.sql

        # With access to the tables the version's SQL reads, the same
        # restore goes through and the dataset is virtual again.
        security_manager.add_permission_role(
            security_manager.find_role(self.ROLE),
            security_manager.find_permission_view_menu(
                "all_datasource_access", "all_datasource_access"
            ),
        )
        db.session.commit()
        with override_user(editor):
            result = RestoreDatasetVersionCommand(entity_uuid, UUID(version_uuid)).run()
        assert result.entity.sql == "SELECT * FROM birth_names"

    def test_restore_access_check_receives_the_version_values(self) -> None:
        """``raise_for_access`` is called with the catalog, schema, SQL and
        parsed template params of the version being restored, not with the
        live dataset's."""
        from unittest.mock import patch

        from superset.commands.dataset.restore_version import (
            RestoreDatasetVersionCommand,
        )
        from superset.utils.core import override_user

        entity_uuid, version_uuid = self._build_virtual_history(
            # ``applied_filters`` is a name the template processor keeps for
            # itself, so the check is expected to receive the params without it.
            template_params='{"version_param": "version", "applied_filters": []}',
            later_edit={
                "catalog": "live_catalog",
                "schema": "live_schema",
                "sql": "SELECT 1 AS live_only",
                "template_params": '{"live_param": "live"}',
            },
        )
        live = db.session.query(SqlaTable).filter_by(uuid=entity_uuid).one()
        database_id = live.database_id
        version = (
            db.session.query(version_class(SqlaTable))
            .filter_by(id=live.id, uuid=entity_uuid)
            .order_by(version_class(SqlaTable).transaction_id.asc())
            .first()
        )
        version_catalog, version_schema = version.catalog, version.schema
        assert (live.catalog, live.schema) == ("live_catalog", "live_schema")
        assert (version_catalog, version_schema) != (live.catalog, live.schema)
        admin = self.get_user(ADMIN_USERNAME)

        with (
            override_user(admin),
            patch(
                "superset.commands.dataset.restore_version"
                ".security_manager.raise_for_access"
            ) as raise_for_access,
        ):
            result = RestoreDatasetVersionCommand(entity_uuid, UUID(version_uuid)).run()

        raise_for_access.assert_called_once()
        assert raise_for_access.call_args.args == ()
        kwargs = raise_for_access.call_args.kwargs
        assert kwargs.pop("database").id == database_id
        assert kwargs == {
            "sql": "SELECT * FROM birth_names",
            "catalog": version_catalog,
            "schema": version_schema,
            "template_params": {"version_param": "version"},
            "allow_editorship": False,
        }
        assert result.entity.sql == "SELECT * FROM birth_names"
