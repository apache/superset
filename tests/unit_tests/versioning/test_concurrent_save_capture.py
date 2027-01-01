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
"""Versions of updated rows match the row, and writers lock before ordering.

The two-connection behaviour is proven on PostgreSQL in
tests/integration_tests/versioning/concurrent_save_tests.py. These tests pin
the pieces that run on SQLite: the version copies the written row rather than
the session's object, the lock is taken before the history transaction, and
the lock statement's dialect rendering.
"""

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from flask_appbuilder.security.sqla.models import ViewMenu
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.orm import Session
from sqlalchemy_continuum import version_class, versioning_manager

from superset.app import SupersetApp
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.daos.dataset import DatasetDAO
from superset.extensions import db
from superset.models.core import Database
from superset.models.slice import Slice
from superset.versioning.changes.table import version_changes_table
from superset.versioning.unit_of_work import (
    _table_rank,
    lock_statement,
    VersionOrderConflictError,
)

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)


def _field_changes(session: Session, transaction_id: int) -> list[dict[str, Any]]:
    """Return a transaction's change records, without its headline record."""
    return [
        dict(row)
        for row in session.connection()
        .execute(
            sa.select(version_changes_table)
            .where(
                version_changes_table.c.transaction_id == transaction_id,
                version_changes_table.c.kind != "__meta__",
            )
            .order_by(version_changes_table.c.sequence)
        )
        .mappings()
    ]


def _chart(session: Session) -> Slice:
    chart: Slice = Slice(slice_name="original", viz_type="table", params="{}")
    session.add(chart)
    session.commit()
    return chart


def test_update_version_copies_the_written_row(
    capture_session: Session, app: SupersetApp
) -> None:
    """A column changed behind the session's back is in the new version."""
    chart: Slice = _chart(capture_session)
    # Another writer's committed change, invisible to the loaded object.
    capture_session.connection().execute(
        sa.update(Slice.__table__)
        .where(Slice.__table__.c.id == chart.id)
        .values(slice_name="renamed elsewhere")
    )
    chart.description = "described here"
    capture_session.commit()

    latest: Any = (
        capture_session.query(version_class(Slice))
        .filter_by(id=chart.id)
        .order_by(version_class(Slice).transaction_id.desc())
        .first()
    )
    assert latest.slice_name == "renamed elsewhere"
    assert latest.description == "described here"


def test_change_records_diff_the_written_row(
    capture_session: Session, app: SupersetApp
) -> None:
    """Change records name only this save's edit, not the other writer's.

    A save that waited on another writer's lock reads its "before" state after
    that writer committed, so the "after" state must also be the row as
    written. Diffing against the session's stale object would record a
    rename back to the old name that this save never made.
    """
    chart: Slice = _chart(capture_session)
    _ = chart.slice_name
    capture_session.connection().execute(
        sa.update(Slice.__table__)
        .where(Slice.__table__.c.id == chart.id)
        .values(slice_name="renamed elsewhere")
    )
    chart.description = "described here"
    capture_session.commit()

    latest: Any = (
        capture_session.query(version_class(Slice))
        .filter_by(id=chart.id)
        .order_by(version_class(Slice).transaction_id.desc())
        .first()
    )
    changes: list[dict[str, Any]] = _field_changes(
        capture_session, latest.transaction_id
    )
    assert [change["path"] for change in changes] == [["description"]]
    assert changes[0]["from_value"] is None
    assert changes[0]["to_value"] == "described here"


def test_change_records_match_columns_whose_attribute_is_renamed(
    capture_session: Session, app: SupersetApp
) -> None:
    """An unchanged column mapped under another attribute name is not reported.

    ``SqlaTable.cache_timeout`` is stored under the ``_cache_timeout``
    attribute; both sides of the diff must use the column name.
    """
    dataset: SqlaTable = SqlaTable(
        table_name="cached",
        cache_timeout=60,
        database=Database(database_name="private", sqlalchemy_uri="sqlite://"),
    )
    capture_session.add(dataset)
    capture_session.commit()
    dataset.description = "described here"
    capture_session.commit()

    latest: Any = (
        capture_session.query(version_class(SqlaTable))
        .filter_by(id=dataset.id)
        .order_by(version_class(SqlaTable).transaction_id.desc())
        .first()
    )
    changes: list[dict[str, Any]] = _field_changes(
        capture_session, latest.transaction_id
    )
    assert [change["path"] for change in changes] == [["description"]]


def test_insert_version_keeps_the_object_values(
    capture_session: Session, app: SupersetApp
) -> None:
    """New rows are versioned from the object, as before."""
    chart: Slice = _chart(capture_session)
    first: Any = (
        capture_session.query(version_class(Slice)).filter_by(id=chart.id).one()
    )
    assert first.slice_name == "original"


def test_rows_are_locked_before_the_history_transaction(
    capture_session: Session, app: SupersetApp
) -> None:
    """The lock query runs before Continuum inserts the transaction row."""
    chart: Slice = _chart(capture_session)
    statements: list[str] = []

    def record(
        conn: Any, cursor: Any, statement: str, *args: Any, **kwargs: Any
    ) -> None:
        statements.append(" ".join(statement.split()).lower())

    engine: Any = capture_session.get_bind()
    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        chart.description = "locked first"
        capture_session.commit()
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)

    lock: int = next(
        index
        for index, statement in enumerate(statements)
        if statement.startswith("select slices.id from slices where slices.id in")
    )
    transaction: int = next(
        index
        for index, statement in enumerate(statements)
        if statement.startswith("insert into version_transaction")
    )
    assert lock < transaction


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_versioned_save_flushes_with_a_permission_change(
    capture_session: Session, app: SupersetApp, operation: str
) -> None:
    """A database rename changes view menus while versioning is active.

    ``ViewMenu`` defines ``__eq__`` without ``__hash__``, so it can't be put
    in a plain set.
    """
    chart: Slice = _chart(capture_session)
    view_menu: ViewMenu = ViewMenu(name="[old].[public]")
    capture_session.add(view_menu)
    capture_session.commit()

    chart.slice_name = "renamed"
    if operation == "delete":
        capture_session.delete(view_menu)
    else:
        view_menu.name = "[new].[public]"
    capture_session.commit()

    names: list[str] = [name for (name,) in capture_session.query(ViewMenu.name)]
    assert names == ([] if operation == "delete" else ["[new].[public]"])
    versions: Any = capture_session.query(version_class(Slice)).filter_by(id=chart.id)
    assert versions.count() == 2


def test_newer_version_refusal_runs_once_per_row_per_flush(
    capture_session: Session, app: SupersetApp
) -> None:
    """A second lock pass in the same flush checks only unchecked rows."""
    first: Slice = _chart(capture_session)
    second: Slice = _chart(capture_session)
    # Load both rows so a later attribute write does not autoflush.
    capture_session.refresh(first)
    capture_session.refresh(second)
    unit: Any = versioning_manager.unit_of_work(capture_session)
    connection: Any = capture_session.connection()

    with (
        patch.object(unit, "current_transaction", SimpleNamespace(id=1)),
        patch.object(unit, "_refuse_newer_versions") as refuse,
    ):
        first.description = "changed once"
        unit.lock_changed_rows(capture_session)
        refuse.assert_called_once_with(connection, [first])

        refuse.reset_mock()
        unit.lock_changed_rows(capture_session)
        refuse.assert_not_called()

        second.description = "first changed in a later pass"
        unit.lock_changed_rows(capture_session)
        refuse.assert_called_once_with(connection, [second])


def test_refused_rows_are_checked_again_on_the_next_lock_pass(
    capture_session: Session, app: SupersetApp
) -> None:
    """A caught refusal does not let a retried flush skip the check."""
    chart: Slice = _chart(capture_session)
    capture_session.refresh(chart)
    unit: Any = versioning_manager.unit_of_work(capture_session)
    connection: Any = capture_session.connection()

    with (
        patch.object(unit, "current_transaction", SimpleNamespace(id=1)),
        patch.object(
            unit,
            "_refuse_newer_versions",
            side_effect=[VersionOrderConflictError("concurrent"), None],
        ) as refuse,
    ):
        chart.description = "refused"
        with pytest.raises(VersionOrderConflictError):
            unit.lock_changed_rows(capture_session)
        unit.lock_changed_rows(capture_session)

    assert refuse.call_count == 2
    refuse.assert_called_with(connection, [chart])


@pytest.mark.parametrize(
    ("dialect", "deleting", "clause"),
    [
        (postgresql.dialect(), False, "FOR NO KEY UPDATE"),
        (postgresql.dialect(), True, "FOR UPDATE"),
        (mysql.dialect(), False, "FOR UPDATE"),
        (sqlite.dialect(), False, None),
    ],
    ids=["postgresql", "postgresql-delete", "mysql", "sqlite"],
)
def test_lock_statement_rendering(
    app: SupersetApp, dialect: Any, deleting: bool, clause: Any
) -> None:
    """Updates use the weaker PostgreSQL lock; deletes take the full lock."""
    sql: str = str(
        lock_statement(sa.inspect(Slice), [(2,), (1,)], deleting=deleting).compile(
            dialect=dialect
        )
    )
    if clause == "FOR UPDATE":
        assert "NO KEY" not in sql
    assert "ORDER BY slices.id" in sql
    if clause is None:
        assert "FOR " not in sql
    else:
        assert sql.rstrip().endswith(clause)


def test_locks_parents_before_children(app: SupersetApp) -> None:
    """Datasets lock before their columns and metrics, as the ORM writes them
    and as conditional dataset saves and restore lock them; charts lock after
    datasets, as chart restore does."""
    parent: float = _table_rank(SqlaTable.__table__)
    assert parent < _table_rank(TableColumn.__table__)
    assert parent < _table_rank(SqlMetric.__table__)
    assert parent < _table_rank(Slice.__table__)


@pytest.mark.parametrize("child_kind", ["metric", "column"])
@pytest.mark.parametrize("operation", ["update", "insert", "delete"])
def test_child_save_preserves_concurrent_parent_edit(
    capture_session: Session, app: SupersetApp, child_kind: str, operation: str
) -> None:
    """A stale child editor must not replay the parent's description or audit data."""
    dataset: SqlaTable = SqlaTable(
        table_name="concurrent_children",
        database=Database(database_name="children", sqlalchemy_uri="sqlite://"),
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
        columns=[TableColumn(column_name="amount", type="INTEGER")],
    )
    capture_session.add(dataset)
    capture_session.commit()
    dataset_id: int = dataset.id
    child: SqlMetric | TableColumn = (
        dataset.metrics[0] if child_kind == "metric" else dataset.columns[0]
    )
    assert dataset.description is None

    other: Session
    with db.session.session_factory() as other:
        edited: SqlaTable = other.query(SqlaTable).filter_by(id=dataset_id).one()
        edited.description = "Net regional sales"
        other.commit()
        saved_changed_on: datetime = edited.changed_on
        previous_transaction: int = (
            other.query(version_class(SqlaTable))
            .filter_by(id=dataset_id)
            .order_by(version_class(SqlaTable).transaction_id.desc())
            .first()
            .transaction_id
        )
    assert dataset.description is None

    if operation == "update":
        child.description = "child edited"
    elif operation == "delete":
        capture_session.delete(child)
    elif child_kind == "metric":
        capture_session.add(
            SqlMetric(table_id=dataset_id, metric_name="sum", expression="SUM(amount)")
        )
    else:
        capture_session.add(
            TableColumn(table_id=dataset_id, column_name="added", type="INTEGER")
        )
    statements: list[str] = []

    def record(
        conn: Any, cursor: Any, statement: str, *args: Any, **kwargs: Any
    ) -> None:
        """Capture writes and lock queries for the stale editor's flush."""
        statements.append(" ".join(statement.split()).lower())

    engine: Any = capture_session.get_bind()
    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        capture_session.commit()
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)
    capture_session.expire_all()

    assert not any(
        statement.startswith("update tables set") for statement in statements
    )
    lock: int = next(
        index
        for index, statement in enumerate(statements)
        if statement.startswith("select tables.id from tables where tables.id in")
    )
    transaction: int = next(
        index
        for index, statement in enumerate(statements)
        if statement.startswith("insert into version_transaction")
    )
    assert lock < transaction
    assert dataset.description == "Net regional sales"
    assert dataset.changed_on == saved_changed_on
    latest: Any = (
        capture_session.query(version_class(SqlaTable))
        .filter_by(id=dataset_id)
        .order_by(version_class(SqlaTable).transaction_id.desc())
        .first()
    )
    assert latest.transaction_id > previous_transaction
    assert latest.description == "Net regional sales"
    changes: list[dict[str, Any]] = _field_changes(
        capture_session, latest.transaction_id
    )
    assert changes
    assert all(change["path"][0] == f"{child_kind}s" for change in changes)


def test_dataset_dao_does_not_replay_unchanged_parent_fields(
    capture_session: Session, app: SupersetApp
) -> None:
    """The PUT's DAO preserves another save even if it echoes a loaded scalar."""
    dataset: SqlaTable = SqlaTable(
        table_name="concurrent_dao",
        database=Database(database_name="dao", sqlalchemy_uri="sqlite://"),
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )
    capture_session.add(dataset)
    capture_session.commit()
    dataset_id: int = dataset.id
    metric_id: int = dataset.metrics[0].id
    assert dataset.description is None
    other: Session
    with db.session.session_factory() as other:
        edited: SqlaTable = other.query(SqlaTable).filter_by(id=dataset_id).one()
        edited.description = "Net regional sales"
        other.commit()
    assert dataset.description is None

    DatasetDAO.update(
        dataset,
        {
            "description": None,
            "metrics": [
                {"id": metric_id, "metric_name": "count", "expression": "COUNT(amount)"}
            ],
        },
    )
    capture_session.commit()
    capture_session.expire_all()
    assert dataset.description == "Net regional sales"
    assert dataset.metrics[0].expression == "COUNT(amount)"
    latest: Any = (
        capture_session.query(version_class(SqlaTable))
        .filter_by(id=dataset_id)
        .order_by(version_class(SqlaTable).transaction_id.desc())
        .first()
    )
    assert latest.description == "Net regional sales"
    changes: list[dict[str, Any]] = _field_changes(
        capture_session, latest.transaction_id
    )
    assert [change["path"] for change in changes] == [["metrics", "count"]]


@pytest.mark.parametrize(
    "autoflush", [False, True], ids=["explicit-flush", "autoflush"]
)
def test_dataset_creation_remains_insert_when_children_follow_first_flush(
    capture_session: Session, app: SupersetApp, autoflush: bool
) -> None:
    """Metadata discovery after the first flush must retain the creation version."""
    dataset: SqlaTable = SqlaTable(
        table_name="created_with_columns",
        database=Database(database_name="creation", sqlalchemy_uri="sqlite://"),
    )
    capture_session.add(dataset)
    if autoflush:
        capture_session.query(SqlaTable).filter_by(table_name=dataset.table_name).one()
        dataset.columns.append(TableColumn(column_name="amount", type="INTEGER"))
    else:
        capture_session.flush()
        capture_session.add(
            TableColumn(table_id=dataset.id, column_name="amount", type="INTEGER")
        )
    capture_session.commit()

    versions: list[Any] = (
        capture_session.query(version_class(SqlaTable)).filter_by(id=dataset.id).all()
    )
    assert len(versions) == 1
    assert versions[0].operation_type == 0
    assert [column.column_name for column in dataset.columns] == ["amount"]


def test_child_edit_after_skipped_parent_update_still_advances_dataset_version(
    capture_session: Session, app: SupersetApp
) -> None:
    """A duplicate concurrent edit must not consume a later child's version anchor."""
    dataset: SqlaTable = SqlaTable(
        table_name="skipped_parent_update",
        database=Database(database_name="skipped", sqlalchemy_uri="sqlite://"),
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )
    capture_session.add(dataset)
    capture_session.commit()
    dataset_id: int = dataset.id
    metric: SqlMetric = dataset.metrics[0]
    assert dataset.description is None
    other: Session
    with db.session.session_factory() as other:
        concurrent: SqlaTable | None = other.get(SqlaTable, dataset_id)
        assert concurrent is not None
        concurrent.description = "Shared edit"
        other.commit()

    dataset.description = "Shared edit"
    capture_session.flush()
    metric.expression = "COUNT(amount)"
    capture_session.commit()

    versions: list[Any] = (
        capture_session.query(version_class(SqlaTable))
        .filter_by(id=dataset_id)
        .order_by(version_class(SqlaTable).transaction_id)
        .all()
    )
    assert len(versions) == 3
    assert versions[-1].description == "Shared edit"
    latest_metric: Any = (
        capture_session.query(version_class(SqlMetric))
        .filter_by(id=metric.id)
        .order_by(version_class(SqlMetric).transaction_id.desc())
        .first()
    )
    assert latest_metric.expression == "COUNT(amount)"
    assert latest_metric.transaction_id == versions[-1].transaction_id
    changes: list[dict[str, Any]] = _field_changes(
        capture_session, versions[-1].transaction_id
    )
    assert [change["path"] for change in changes] == [["metrics", "count"]]


def test_row_skipped_as_a_no_op_is_checked_again_in_a_later_flush(
    capture_session: Session, app: SupersetApp
) -> None:
    """A locked row whose UPDATE version was skipped is checked again when a
    later flush versions it: its lock does not stop a membership version."""
    chart: Slice = _chart(capture_session)
    first: Slice = _chart(capture_session)
    other: Session
    with db.session.session_factory() as other:
        concurrent: Slice | None = other.get(Slice, chart.id)
        assert concurrent is not None
        concurrent.description = "Shared edit"
        other.commit()
    first.description = "Allocates this transaction's id"
    capture_session.flush()
    unit: Any = versioning_manager.unit_of_work(capture_session)
    own_id: Any = unit.current_transaction.id

    with patch.object(
        unit, "_refuse_newer_versions", wraps=unit._refuse_newer_versions
    ) as refuse:
        chart.description = "Shared edit"
        capture_session.flush()
        assert not any(
            key[0] is version_class(Slice) and key[1] == (chart.id, own_id)
            for key in unit.version_objs
        )
        chart.description = "Real change"
        capture_session.flush()

    checked: list[list[Any]] = [
        targets for (_connection, targets), _ in refuse.call_args_list
    ]
    assert checked == [[chart], [chart]]
