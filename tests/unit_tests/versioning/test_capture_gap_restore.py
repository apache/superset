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
"""Restore snapshots captured after an uncaptured child or membership change."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
import sqlalchemy as sa
from flask_appbuilder import Model
from sqlalchemy.orm import Session
from sqlalchemy_continuum import version_class, versioning_manager
from sqlalchemy_continuum.operation import Operation

from superset import security_manager
from superset.app import SupersetApp
from superset.commands.dashboard.restore_version import RestoreDashboardVersionCommand
from superset.commands.dataset.restore_version import RestoreDatasetVersionCommand
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.extensions import db
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.versioning.queries import derive_version_uuid

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)


@pytest.fixture(autouse=True)
def _stub_restore_content_recheck() -> Iterator[None]:
    """Stub the restored-content access re-check.

    The restore commands re-run the create/update data-access check on the
    snapshot being restored: they resolve its data source and re-authorize it,
    the way the update command does. That needs an authenticated request
    context and a resolvable data source, neither of which these engine tests
    set up — they already stub ``raise_for_editorship`` for the same reason.
    Stubbing the single resolution hook the re-check relies on turns it into a
    no-op, leaving the restore engine itself fully exercised.
    """
    from superset.commands.version_restore import BaseRestoreVersionCommand

    with patch.object(
        BaseRestoreVersionCommand, "_resolve_target_version", return_value=None
    ):
        yield


@pytest.fixture
def capture_session(app: SupersetApp) -> Iterator[Session]:
    """Keep native listeners while all metadata lives in disposable SQLite."""
    assert db.engine.url.get_backend_name() == "sqlite"
    assert not db.engine.url.database
    Model.metadata.create_all(db.engine)
    session: Session = db.session()
    yield session
    db.session.remove()
    Model.metadata.drop_all(db.engine)


def history_counts(session: Session) -> dict[str, int]:
    """Count every shadow, association, transaction and semantic-change table."""
    return {
        table.name: session.scalar(sa.select(sa.func.count()).select_from(table))
        for table in Model.metadata.tables.values()
        if table.name.endswith("_version")
        or table.name
        in {"version_transaction", "version_changes", "version_chart_archive_scope"}
    }


def latest_version(session: Session, entity: Any) -> UUID:
    """Resolve the latest persisted parent snapshot through its public UUID."""
    shadow: Any = version_class(type(entity))
    transaction_id: int = session.scalar(
        sa.select(sa.func.max(shadow.transaction_id)).where(shadow.id == entity.id)
    )
    return derive_version_uuid(entity.uuid, transaction_id)


def test_no_gap_parent_save_does_not_add_child_history(
    capture_session: Session,
) -> None:
    """A parent-only save leaves UUID and currency child snapshots unchanged."""
    column: TableColumn = TableColumn(column_name="code", type="STRING")
    metric: SqlMetric = SqlMetric(
        metric_name="total",
        expression="SUM(amount)",
        currency={"symbol": "USD", "symbolPosition": "prefix"},
    )
    dataset: SqlaTable = SqlaTable(
        table_name="original",
        database=Database(database_name="private", sqlalchemy_uri="sqlite://"),
        columns=[column],
        metrics=[metric],
    )
    capture_session.add(dataset)
    capture_session.commit()
    assert column.uuid is not None
    assert metric.uuid is not None
    assert metric.currency == {"symbol": "USD", "symbolPosition": "prefix"}
    column_shadow: Any = version_class(TableColumn)
    metric_shadow: Any = version_class(SqlMetric)
    assert list(
        capture_session.scalars(
            sa.select(column_shadow.uuid).where(column_shadow.id == column.id)
        )
    ) == [column.uuid]
    assert list(
        capture_session.scalars(
            sa.select(metric_shadow.uuid).where(metric_shadow.id == metric.id)
        )
    ) == [metric.uuid]
    assert list(
        capture_session.scalars(
            sa.select(metric_shadow.currency).where(metric_shadow.id == metric.id)
        )
    ) == [metric.currency]

    dataset.table_name = "parent-only change"
    capture_session.commit()
    parent_shadow: Any = version_class(SqlaTable)
    transaction_id: int = capture_session.scalar(
        sa.select(sa.func.max(parent_shadow.transaction_id)).where(
            parent_shadow.id == dataset.id
        )
    )
    child_model: type[Model]
    for child_model in (TableColumn, SqlMetric):
        child_shadow: Any = version_class(child_model)
        assert (
            capture_session.scalar(
                sa.select(sa.func.count())
                .select_from(child_shadow)
                .where(child_shadow.transaction_id == transaction_id)
            )
            == 0
        )


@pytest.mark.parametrize("gap", ["add", "edit", "remove"])
def test_dataset_restores_complete_post_gap_snapshot(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
    gap: str,
) -> None:
    """A resumed parent snapshot includes the actual column and metric state."""
    policy: dict[str, bool] = {"enabled": True}
    monkeypatch.setitem(
        app.config, "VERSIONING_CAPTURE_PREDICATE", lambda s: policy["enabled"]
    )
    dataset: SqlaTable = SqlaTable(
        table_name="original",
        database=Database(database_name="private", sqlalchemy_uri="sqlite://"),
    )
    dataset.columns = [TableColumn(column_name="original", type="STRING")]
    dataset.metrics = [SqlMetric(metric_name="original", expression="COUNT(*)")]
    capture_session.add(dataset)
    capture_session.commit()
    policy["enabled"] = False
    if gap == "add":
        dataset.columns.append(TableColumn(column_name="gap", type="STRING"))
        dataset.metrics.append(SqlMetric(metric_name="gap", expression="SUM(1)"))
    elif gap == "edit":
        dataset.columns[0].verbose_name = "gap label"
        dataset.metrics[0].expression = "SUM(2)"
    else:
        dataset.columns = []
        dataset.metrics = []
    capture_session.commit()
    expected_columns: list[tuple[str, str | None]] = sorted(
        (column.column_name, column.verbose_name) for column in dataset.columns
    )
    expected_metrics: list[tuple[str, str]] = sorted(
        (metric.metric_name, metric.expression) for metric in dataset.metrics
    )
    policy["enabled"] = True
    dataset.table_name = "resumed snapshot"
    capture_session.commit()
    target: UUID = latest_version(capture_session, dataset)
    # Later captured edits must not make an earlier incomplete snapshot appear safe.
    dataset.columns.append(TableColumn(column_name="later", type="INT"))
    dataset.metrics.append(SqlMetric(metric_name="later", expression="SUM(3)"))
    dataset.table_name = "later"
    capture_session.commit()
    dataset_uuid = dataset.uuid
    assert dataset_uuid is not None
    with patch.object(security_manager, "raise_for_editorship"):
        RestoreDatasetVersionCommand(dataset_uuid, target).run()
    capture_session.expire_all()
    assert dataset.table_name == "resumed snapshot"
    assert (
        sorted((c.column_name, c.verbose_name) for c in dataset.columns)
        == expected_columns
    )
    assert (
        sorted((m.metric_name, m.expression) for m in dataset.metrics)
        == expected_metrics
    )
    transaction: Any = versioning_manager.transaction_cls
    assert (
        capture_session.scalar(
            sa.select(transaction.action_kind).order_by(transaction.id.desc()).limit(1)
        )
        == "restore"
    )


@pytest.mark.parametrize("gap", ["add", "remove"])
def test_dashboard_restores_complete_post_gap_membership(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
    gap: str,
) -> None:
    """Snapshot membership reflects denied attaches and detaches, not chart content."""
    policy: dict[str, bool] = {"enabled": True}
    monkeypatch.setitem(
        app.config, "VERSIONING_CAPTURE_PREDICATE", lambda s: policy["enabled"]
    )
    chart: Slice = Slice(slice_name="original", viz_type="table", params="{}")
    dashboard: Dashboard = Dashboard(dashboard_title="original")
    if gap == "remove":
        dashboard.slices = [chart]
    capture_session.add_all([chart, dashboard])
    capture_session.commit()
    policy["enabled"] = False
    dashboard.slices = [chart] if gap == "add" else []
    capture_session.commit()
    expected_ids: list[int] = [chart.id] if gap == "add" else []
    policy["enabled"] = True
    dashboard.dashboard_title = "resumed snapshot"
    capture_session.commit()
    target: UUID = latest_version(capture_session, dashboard)
    chart.slice_name = "later chart content"
    dashboard.dashboard_title = "later"
    capture_session.commit()
    dashboard_uuid = dashboard.uuid
    assert dashboard_uuid is not None
    with (
        patch.object(security_manager, "raise_for_editorship"),
        patch.object(security_manager, "is_admin", return_value=True),
    ):
        RestoreDashboardVersionCommand(dashboard_uuid, target).run()
    capture_session.expire_all()
    assert [c.id for c in dashboard.slices] == expected_ids
    assert chart.slice_name == "later chart content"


def test_restore_legitimately_removes_later_children(
    capture_session: Session,
) -> None:
    """A complete older snapshot must still remove children born after its target."""
    dataset: SqlaTable = SqlaTable(
        table_name="original",
        database=Database(database_name="private", sqlalchemy_uri="sqlite://"),
    )
    capture_session.add(dataset)
    capture_session.commit()
    target: UUID = latest_version(capture_session, dataset)
    dataset.columns.append(TableColumn(column_name="later", type="INT"))
    dataset.metrics.append(SqlMetric(metric_name="later", expression="COUNT(*)"))
    capture_session.commit()
    dataset_uuid = dataset.uuid
    assert dataset_uuid is not None
    with patch.object(security_manager, "raise_for_editorship"):
        RestoreDatasetVersionCommand(dataset_uuid, target).run()
    capture_session.expire_all()
    assert dataset.columns == []
    assert dataset.metrics == []


def test_resume_multiple_flushes_and_rollback(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Final snapshot sees the final child state; rollback leaves history intact."""
    from tests.unit_tests.versioning.test_runtime_capture import history_counts

    policy: dict[str, bool] = {"enabled": True}
    monkeypatch.setitem(
        app.config, "VERSIONING_CAPTURE_PREDICATE", lambda s: policy["enabled"]
    )
    dataset: SqlaTable = SqlaTable(
        table_name="original",
        database=Database(database_name="private", sqlalchemy_uri="sqlite://"),
    )
    capture_session.add(dataset)
    capture_session.commit()
    target_before_gap: UUID = latest_version(capture_session, dataset)
    policy["enabled"] = False
    column: TableColumn = TableColumn(column_name="gap", type="INT")
    dataset.columns.append(column)
    capture_session.commit()
    policy["enabled"] = True
    before: dict[str, int] = history_counts(capture_session)
    dataset.table_name = "rolled back"
    capture_session.flush()
    column.verbose_name = "rolled back label"
    capture_session.flush()
    capture_session.rollback()
    assert history_counts(capture_session) == before
    dataset.table_name = "resumed"
    capture_session.flush()
    column.verbose_name = "final label"
    capture_session.flush()
    capture_session.commit()
    target: UUID = latest_version(capture_session, dataset)
    before = history_counts(capture_session)
    capture_session.commit()
    assert history_counts(capture_session) == before
    dataset.table_name = "later"
    capture_session.commit()
    dataset_uuid = dataset.uuid
    assert dataset_uuid is not None
    with patch.object(security_manager, "raise_for_editorship"):
        RestoreDatasetVersionCommand(dataset_uuid, target).run()
    assert [(c.column_name, c.verbose_name) for c in dataset.columns] == [
        ("gap", "final label")
    ]
    with patch.object(security_manager, "raise_for_editorship"):
        RestoreDatasetVersionCommand(dataset_uuid, target_before_gap).run()
    assert dataset.columns == []


def test_gap_state_not_misattributed_as_new_child_edit(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconciliation follows audit construction instead of inventing gap events."""
    from superset.versioning.changes.table import version_changes_table

    policy: dict[str, bool] = {"enabled": True}
    monkeypatch.setitem(
        app.config, "VERSIONING_CAPTURE_PREDICATE", lambda s: policy["enabled"]
    )
    dataset: SqlaTable = SqlaTable(
        table_name="original",
        database=Database(database_name="private", sqlalchemy_uri="sqlite://"),
    )
    capture_session.add(dataset)
    capture_session.commit()
    policy["enabled"] = False
    dataset.columns.append(TableColumn(column_name="gap", type="INT"))
    capture_session.commit()
    policy["enabled"] = True
    dataset.table_name = "resumed"
    capture_session.commit()
    shadow: Any = version_class(SqlaTable)
    transaction_id: int = capture_session.scalar(
        sa.select(sa.func.max(shadow.transaction_id)).where(shadow.id == dataset.id)
    )
    kinds: list[str] = list(
        capture_session.scalars(
            sa.select(version_changes_table.c.kind).where(
                version_changes_table.c.transaction_id == transaction_id
            )
        )
    )
    assert kinds
    assert all("column" not in kind for kind in kinds)
    child_shadow: Any = version_class(TableColumn)
    assert (
        capture_session.scalar(
            sa.select(sa.func.count())
            .select_from(child_shadow)
            .where(child_shadow.transaction_id == transaction_id)
        )
        == 1
    )


def test_reconciliation_failure_rolls_back_parent_save(
    capture_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed completeness write cannot commit a misleading parent snapshot."""
    from tests.unit_tests.versioning.test_runtime_capture import history_counts

    dashboard: Dashboard = Dashboard(dashboard_title="original")
    capture_session.add(dashboard)
    capture_session.commit()
    before: dict[str, int] = history_counts(capture_session)
    dashboard.dashboard_title = "must roll back"
    with patch(
        "superset.versioning.snapshot._reconcile_membership",
        side_effect=RuntimeError("injected reconciliation failure"),
    ):
        with pytest.raises(RuntimeError, match="injected reconciliation failure"):
            capture_session.commit()
    capture_session.rollback()
    assert dashboard.dashboard_title == "original"
    assert history_counts(capture_session) == before


def test_post_gap_reattach_across_flushes(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resumed save records a gap-detached chart reattached after a flush."""
    policy: dict[str, bool] = {"enabled": True}
    monkeypatch.setitem(
        app.config, "VERSIONING_CAPTURE_PREDICATE", lambda s: policy["enabled"]
    )
    chart: Slice = Slice(slice_name="original", viz_type="table", params="{}")
    dashboard: Dashboard = Dashboard(dashboard_title="original", slices=[chart])
    capture_session.add(dashboard)
    capture_session.commit()
    policy["enabled"] = False
    dashboard.slices = []
    capture_session.commit()
    policy["enabled"] = True
    dashboard.dashboard_title = "resumed"
    capture_session.flush()
    dashboard.slices = [chart]
    capture_session.flush()
    capture_session.commit()
    target: UUID = latest_version(capture_session, dashboard)
    dashboard.dashboard_title = "later"
    dashboard.slices = []
    capture_session.commit()
    capture_session.expire(dashboard, ["slices"])
    assert dashboard.slices == []
    dashboard_uuid = dashboard.uuid
    assert dashboard_uuid is not None
    with (
        patch.object(security_manager, "raise_for_editorship"),
        patch.object(security_manager, "is_admin", return_value=True),
    ):
        RestoreDashboardVersionCommand(dashboard_uuid, target).run()
    capture_session.expire(dashboard, ["slices"])
    assert dashboard.slices == [chart]


def test_commit_reconciles_native_detach_with_same_transaction_reattach(
    capture_session: Session,
) -> None:
    """Commit reconciliation replaces a native DELETE when the final link exists."""
    chart: Slice = Slice(slice_name="original", viz_type="table", params="{}")
    dashboard: Dashboard = Dashboard(dashboard_title="original", slices=[chart])
    capture_session.add(dashboard)
    capture_session.commit()

    dashboard.dashboard_title = "target"
    capture_session.flush()
    dashboard.slices = []
    capture_session.flush()
    parent_shadow: Any = version_class(Dashboard)
    transaction_id: int = capture_session.scalar(
        sa.select(sa.func.max(parent_shadow.transaction_id)).where(
            parent_shadow.id == dashboard.id
        )
    )
    membership_shadow: sa.Table = parent_shadow.__table__.metadata.tables[
        "dashboard_slices_version"
    ]
    membership_rows: list[int] = list(
        capture_session.scalars(
            sa.select(membership_shadow.c.operation_type).where(
                membership_shadow.c.dashboard_id == dashboard.id,
                membership_shadow.c.slice_id == chart.id,
                membership_shadow.c.transaction_id == transaction_id,
            )
        )
    )
    assert membership_rows == [Operation.DELETE]
    # SQLite create_all uses (dashboard_id, slice_id, transaction_id) as this
    # shadow's PK, so a second native association version collides on flush.
    # Alembic-migrated PostgreSQL uses (dashboard_id, slice_id, transaction_id,
    # operation_type); a native detach/reattach probe passed there. Use Core
    # here to exercise reconciliation's existing-row replacement at commit.
    membership_live: sa.Table = parent_shadow.__table__.metadata.tables[
        "dashboard_slices"
    ]
    capture_session.execute(
        membership_live.insert().values(dashboard_id=dashboard.id, slice_id=chart.id)
    )
    # Core association tracking leaves a pending Continuum operation, but the
    # final ORM flush is clean, so it does not write a second shadow row.
    assert not capture_session.dirty
    assert not capture_session.new
    capture_session.commit()
    assert list(
        capture_session.scalars(
            sa.select(membership_shadow.c.operation_type).where(
                membership_shadow.c.dashboard_id == dashboard.id,
                membership_shadow.c.slice_id == chart.id,
                membership_shadow.c.transaction_id == transaction_id,
            )
        )
    ) == [Operation.INSERT]

    target: UUID = latest_version(capture_session, dashboard)
    capture_session.expire(dashboard, ["slices"])
    assert dashboard.slices == [chart]
    dashboard.dashboard_title = "later"
    dashboard.slices = []
    capture_session.commit()
    capture_session.expire(dashboard, ["slices"])
    assert dashboard.slices == []
    dashboard_uuid = dashboard.uuid
    assert dashboard_uuid is not None
    with (
        patch.object(security_manager, "raise_for_editorship"),
        patch.object(security_manager, "is_admin", return_value=True),
    ):
        RestoreDashboardVersionCommand(dashboard_uuid, target).run()
    capture_session.expire(dashboard, ["slices"])
    assert dashboard.slices == [chart]


@pytest.mark.parametrize("native_edit", [False, True])
@pytest.mark.parametrize("first_captured", ["old_parent", "new_parent"])
@pytest.mark.parametrize("child", ["column", "metric"])
def test_recycled_child_id_reconciles_across_parents_in_any_order(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
    child: str,
    first_captured: str,
    native_edit: bool,
) -> None:
    """A child id reused under another parent during a gap yields one shadow row.

    Old-parent absence and new-parent presence both hold at the resumed
    transaction, whichever parent reconciliation processes first, and each
    resulting parent snapshot restores. With ``native_edit`` the reborn child
    is itself edited in the resuming save, so Continuum writes its row first
    and reconciliation must still record it as the new parent's first
    captured presence (INSERT), not an UPDATE of the old parent's chain.
    """
    policy: dict[str, bool] = {"enabled": True}
    monkeypatch.setitem(
        app.config, "VERSIONING_CAPTURE_PREDICATE", lambda s: policy["enabled"]
    )
    database: Database = Database(database_name="private", sqlalchemy_uri="sqlite://")
    child_model: type[Model] = TableColumn if child == "column" else SqlMetric

    def make_child(name: str, **extra: Any) -> Any:
        if child == "column":
            return TableColumn(column_name=name, type="STRING", **extra)
        return SqlMetric(metric_name=name, expression="COUNT(*)", **extra)

    def names(dataset: SqlaTable) -> list[str]:
        if child == "column":
            return sorted(c.column_name for c in dataset.columns)
        return sorted(m.metric_name for m in dataset.metrics)

    def attach(dataset: SqlaTable, item: Any) -> None:
        (dataset.columns if child == "column" else dataset.metrics).append(item)

    def detach_all(dataset: SqlaTable) -> None:
        if child == "column":
            dataset.columns = []
        else:
            dataset.metrics = []

    # Creation order decides which parent's rows reconciliation meets first;
    # the outcome must not depend on it.
    old_parent: SqlaTable = SqlaTable(table_name="old parent", database=database)
    new_parent: SqlaTable = SqlaTable(table_name="new parent", database=database)
    ordered: list[SqlaTable] = (
        [old_parent, new_parent]
        if first_captured == "old_parent"
        else [new_parent, old_parent]
    )
    attach(old_parent, make_child("captured under old parent"))
    capture_session.add_all(ordered)
    capture_session.commit()
    recycled_id: int = (
        old_parent.columns[0].id if child == "column" else old_parent.metrics[0].id
    )
    shadow: Any = version_class(child_model)
    birth_tx: int = capture_session.scalar(
        sa.select(shadow.transaction_id).where(shadow.id == recycled_id)
    )
    policy["enabled"] = False
    detach_all(old_parent)
    capture_session.commit()
    attach(new_parent, make_child("reborn under new parent", id=recycled_id))
    capture_session.commit()
    policy["enabled"] = True
    old_parent.table_name = "old parent resumed"
    new_parent.table_name = "new parent resumed"
    if native_edit:
        reborn: Any = (new_parent.columns if child == "column" else new_parent.metrics)[
            0
        ]
        if child == "column":
            reborn.verbose_name = "edited in the resuming save"
        else:
            reborn.expression = "COUNT(1)"
    capture_session.commit()  # must not raise on the recycled shadow key

    parent_shadow: Any = version_class(SqlaTable)
    resumed_tx: int = capture_session.scalar(
        sa.select(sa.func.max(parent_shadow.transaction_id)).where(
            parent_shadow.id == new_parent.id
        )
    )
    rows: list[Any] = list(
        capture_session.execute(
            sa.select(
                shadow.table_id,
                shadow.transaction_id,
                shadow.end_transaction_id,
                shadow.operation_type,
            )
            .where(shadow.id == recycled_id)
            .order_by(shadow.transaction_id)
        )
    )
    assert [tuple(row) for row in rows] == [
        (old_parent.id, birth_tx, resumed_tx, Operation.INSERT),
        (new_parent.id, resumed_tx, None, Operation.INSERT),
    ]

    old_target: UUID = latest_version(capture_session, old_parent)
    new_target: UUID = latest_version(capture_session, new_parent)
    # Diverge both parents so each restore has something to undo.
    attach(old_parent, make_child("later under old parent"))
    detach_all(new_parent)
    old_parent.table_name = "old parent later"
    new_parent.table_name = "new parent later"
    capture_session.commit()
    old_parent_uuid = old_parent.uuid
    new_parent_uuid = new_parent.uuid
    assert old_parent_uuid is not None
    assert new_parent_uuid is not None
    with patch.object(security_manager, "raise_for_editorship"):
        RestoreDatasetVersionCommand(old_parent_uuid, old_target).run()
        RestoreDatasetVersionCommand(new_parent_uuid, new_target).run()
    capture_session.expire_all()
    assert old_parent.table_name == "old parent resumed"
    assert names(old_parent) == []
    assert new_parent.table_name == "new parent resumed"
    assert names(new_parent) == ["reborn under new parent"]


@dataclass
class _RecycledIdScenario:
    """Dataset A's child id freed during a gap and reborn under dataset B."""

    old_parent: SqlaTable
    new_parent: SqlaTable
    child_model: type[Model]
    recycled_id: int
    old_uuid: UUID
    pre_recycle_target: UUID

    def children(self, dataset: SqlaTable) -> list[Any]:
        return dataset.columns if self.child_model is TableColumn else dataset.metrics

    def names(self, dataset: SqlaTable) -> list[str]:
        if self.child_model is TableColumn:
            return sorted(c.column_name for c in dataset.columns)
        return sorted(m.metric_name for m in dataset.metrics)


def _recycle_child_id_across_datasets(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
    child: str,
    captured: str,
    reborn_under: str = "new_parent",
) -> _RecycledIdScenario:
    """Build the scenario through the native listeners and resume capture."""
    policy: dict[str, bool] = {"enabled": True}
    monkeypatch.setitem(
        app.config, "VERSIONING_CAPTURE_PREDICATE", lambda s: policy["enabled"]
    )
    database: Database = Database(database_name="private", sqlalchemy_uri="sqlite://")

    def make_child(name: str, **extra: Any) -> Any:
        if child == "column":
            return TableColumn(column_name=name, type="STRING", **extra)
        return SqlMetric(metric_name=name, expression="COUNT(*)", **extra)

    old_parent: SqlaTable = SqlaTable(table_name="old parent", database=database)
    new_parent: SqlaTable = SqlaTable(table_name="new parent", database=database)
    scenario: _RecycledIdScenario = _RecycledIdScenario(
        old_parent=old_parent,
        new_parent=new_parent,
        child_model=TableColumn if child == "column" else SqlMetric,
        recycled_id=0,
        old_uuid=UUID(int=0),
        pre_recycle_target=UUID(int=0),
    )
    scenario.children(old_parent).append(make_child("captured under old parent"))
    capture_session.add_all([old_parent, new_parent])
    capture_session.commit()
    scenario.recycled_id = scenario.children(old_parent)[0].id
    scenario.old_uuid = scenario.children(old_parent)[0].uuid
    scenario.pre_recycle_target = latest_version(capture_session, old_parent)
    policy["enabled"] = False
    scenario.children(old_parent).clear()
    capture_session.commit()
    reborn_parent: SqlaTable = (
        new_parent if reborn_under == "new_parent" else old_parent
    )
    scenario.children(reborn_parent).append(
        make_child(
            f"reborn under {reborn_under.replace('_', ' ')}", id=scenario.recycled_id
        )
    )
    capture_session.commit()
    policy["enabled"] = True
    old_parent.table_name = "old parent resumed"
    if captured == "both_parents":
        new_parent.table_name = "new parent resumed"
    capture_session.commit()
    return scenario


@pytest.mark.parametrize("captured", ["both_parents", "old_parent_only"])
@pytest.mark.parametrize("child", ["column", "metric"])
def test_pre_recycle_restore_refuses_when_child_id_now_names_another_child(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
    child: str,
    captured: str,
) -> None:
    """Restoring the old parent before the recycle must not steal the new
    parent's live child: the live child belongs to a different dataset, so
    both datasets, the live child and the history stay untouched."""
    from superset.versioning.restore import RecycledChildIdentityError

    scenario: _RecycledIdScenario = _recycle_child_id_across_datasets(
        capture_session, app, monkeypatch, child, captured
    )
    before: dict[str, int] = history_counts(capture_session)
    transaction: Any = versioning_manager.transaction_cls
    last_tx: int = capture_session.scalar(sa.select(sa.func.max(transaction.id)))

    excinfo: pytest.ExceptionInfo[RecycledChildIdentityError]
    old_parent_uuid = scenario.old_parent.uuid
    assert old_parent_uuid is not None
    with (
        patch.object(security_manager, "raise_for_editorship"),
        pytest.raises(RecycledChildIdentityError) as excinfo,
    ):
        RestoreDatasetVersionCommand(old_parent_uuid, scenario.pre_recycle_target).run()
    assert "left unchanged" in str(excinfo.value)
    capture_session.expire_all()
    assert scenario.old_parent.table_name == "old parent resumed"
    assert scenario.names(scenario.old_parent) == []
    assert scenario.names(scenario.new_parent) == ["reborn under new parent"]
    live: Any = capture_session.get(scenario.child_model, scenario.recycled_id)
    assert live.table_id == scenario.new_parent.id
    assert live.uuid != scenario.old_uuid
    assert history_counts(capture_session) == before
    assert capture_session.scalar(sa.select(sa.func.max(transaction.id))) == last_tx


@pytest.mark.parametrize("captured", ["both_parents", "old_parent_only"])
@pytest.mark.parametrize("child", ["column", "metric"])
def test_pre_recycle_restore_recreates_a_child_whose_id_is_no_longer_live(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
    child: str,
    captured: str,
) -> None:
    """Once the recycled id is retired everywhere, the same restore recreates
    the old child with its historical id and uuid."""
    scenario: _RecycledIdScenario = _recycle_child_id_across_datasets(
        capture_session, app, monkeypatch, child, captured
    )
    scenario.children(scenario.new_parent).clear()  # captured native delete
    capture_session.commit()

    old_parent_uuid = scenario.old_parent.uuid
    assert old_parent_uuid is not None
    with patch.object(security_manager, "raise_for_editorship"):
        RestoreDatasetVersionCommand(old_parent_uuid, scenario.pre_recycle_target).run()
    capture_session.expire_all()
    assert scenario.old_parent.table_name == "old parent"
    assert scenario.names(scenario.old_parent) == ["captured under old parent"]
    restored: Any = scenario.children(scenario.old_parent)[0]
    assert (restored.id, restored.uuid) == (scenario.recycled_id, scenario.old_uuid)
    assert scenario.names(scenario.new_parent) == []


@pytest.mark.parametrize("child", ["column", "metric"])
def test_pre_recycle_restore_rewrites_a_same_parent_reborn_child(
    capture_session: Session,
    app: SupersetApp,
    monkeypatch: pytest.MonkeyPatch,
    child: str,
) -> None:
    """A recycled id that stayed under the same dataset is not a refusal: the
    reverter rewrites that row to the snapshot's values, uuid included, which
    is also what keeps pre-import versions restorable after an in-place uuid
    rewrite."""
    scenario: _RecycledIdScenario = _recycle_child_id_across_datasets(
        capture_session,
        app,
        monkeypatch,
        child,
        "both_parents",
        reborn_under="old_parent",
    )
    assert scenario.names(scenario.old_parent) == ["reborn under old parent"]

    old_parent_uuid = scenario.old_parent.uuid
    assert old_parent_uuid is not None
    with patch.object(security_manager, "raise_for_editorship"):
        RestoreDatasetVersionCommand(old_parent_uuid, scenario.pre_recycle_target).run()
    capture_session.expire_all()
    assert scenario.old_parent.table_name == "old parent"
    assert scenario.names(scenario.old_parent) == ["captured under old parent"]
    restored: Any = scenario.children(scenario.old_parent)[0]
    assert (restored.id, restored.uuid) == (scenario.recycled_id, scenario.old_uuid)
    assert scenario.names(scenario.new_parent) == []
