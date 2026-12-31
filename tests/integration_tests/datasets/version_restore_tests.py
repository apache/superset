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

import pytest
import sqlalchemy as sa
from sqlalchemy_continuum import version_class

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
