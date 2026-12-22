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
"""Write-side: restore a versioned entity to an earlier state.

Companion to :mod:`superset.versioning.queries`. The
``BaseRestoreVersionCommand`` in :mod:`superset.commands.version_restore`
is the only intended caller; the backward-compat ``VersionDAO`` façade
in :mod:`superset.daos.version` re-exports ``restore_version``.

Restore semantics are strictly per-entity: a restore rewrites the target
entity's own fields (and, for datasets, its own columns/metrics — the
aggregate's internal parts), never the content of other entities. A
dashboard restore reattaches membership to charts that still exist;
charts that have been deleted since the snapshot stay deleted and are
reported as skipped rather than revived or dangling.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from flask_babel import gettext as _
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy_continuum import version_class

from superset.extensions import db
from superset.versioning.baseline import OPERATION_DELETE, OPERATION_INSERT
from superset.versioning.db_errors import is_foreign_key_violation
from superset.versioning.queries import find_active_by_uuid
from superset.versioning.utils import single_flush_scope

logger = logging.getLogger(__name__)

# A DELETE version row (``OPERATION_DELETE``) is never a valid restore
# target: Continuum's ``Reverter`` would delete the live entity and report
# success — the opposite of the non-destructive contract — so the engine
# treats it as not-found.


# Per-model relationships that Continuum's Reverter recurses into during a
# restore — deliberately limited to the entity's OWN aggregate parts
# (``TableColumn`` / ``SqlMetric`` on ``SqlaTable``). ``Dashboard`` is NOT
# given ``slices`` here: recursing into the M2M would run a full child
# revert on every member chart, overwriting live charts' content with
# historical values (charts are shared entities with their own restore),
# and re-creating hard-deleted charts. Dashboard membership is instead
# reconstructed by :func:`_restore_dashboard_membership`.
#
# Unknown models fail closed (``LookupError``) rather than defaulting to a
# relation-less restore — a silently partial restore is worse than a loud
# failure (mirrors ``_version_endpoint_models`` in ``api_helpers``).
_RESTORE_RELATIONS: dict[str, list[str]] = {
    "SqlaTable": ["columns", "metrics"],
    "Dashboard": [],
    "Slice": [],
}


class PrunedChildHistoryError(Exception):
    """The target version's child history is no longer fully recoverable.

    Version-history retention prunes closed child shadow rows (and their
    ``version_transaction`` rows) once they age out; a restore that
    proceeded anyway would persist an INCOMPLETE column/metric set for a
    ``SqlaTable`` — a durable partial write. Restore fails closed
    instead. The message is user-facing.
    """

    def __init__(self, model_name: str, detail: str) -> None:
        super().__init__(
            f"This {model_name} version can no longer be fully restored: "
            f"{detail} needed by the snapshot were pruned by "
            "version-history retention. The entity was left unchanged."
        )


def _reserve_sqlite_write_lock() -> None:
    """Take SQLite's write lock before a guard's reads, once per transaction.

    SQLite drops FOR UPDATE, and pysqlite's legacy mode starts no real
    transaction for SELECTs — a guard's reads and the reverter's re-reads
    could straddle a concurrent commit, and the write lock would otherwise
    arrive only at the deferred flush. Reserving it up front (BEGIN
    IMMEDIATE) means no other writer can commit between the checks and the
    restore's own commit; the read-to-write upgrade conflict cannot occur
    because the reservation precedes every read. Each guard calls this for
    itself, so none depends on running after another. No-op on other
    dialects and when the driver is already in a transaction.
    """
    if db.engine.dialect.name != "sqlite":
        return
    conn: sa.engine.Connection = db.session.connection()
    if not conn.connection.dbapi_connection.in_transaction:
        # Issued through the SQLAlchemy Connection (not the raw DBAPI
        # handle) so exception translation applies: reservation
        # contention surfaces as sqlalchemy.exc.OperationalError,
        # which the command's @transaction wraps into its failure
        # type and the endpoint maps to 422 — a raw sqlite3 error
        # would escape both as a 500.
        conn.exec_driver_sql("BEGIN IMMEDIATE")


class RecycledChildIdentityError(Exception):
    """A child id in the target version now identifies a different live child.

    Continuum's reverter resolves a column or metric by integer primary key
    alone, so if that id was freed by a hard delete and reused under another
    dataset (while capture was denied), reverting would overwrite that
    dataset's child in place. The restore refuses instead, so both datasets
    stay unchanged. The message is user-facing.
    """

    def __init__(self, model_name: str, detail: str) -> None:
        super().__init__(
            f"This {model_name} version cannot be restored: {detail} in the "
            "snapshot now identify different live columns or metrics, so the "
            "restore would overwrite them. The entity was left unchanged."
        )


class ChartPurgedDuringRestoreError(Exception):
    """A chart whose dashboard membership the restore was changing was
    permanently deleted before the restore could write the change.

    The purge commits between the restore's read of the dashboard's charts
    and its write. Reattaching the chart then fails on the foreign key, and
    unlinking it finds its ``dashboard_slices`` row already gone; either way
    the whole restore rolls back. Retrying is safe: the next attempt no
    longer finds the chart. ``chart_ids`` are the charts whose membership the
    restore was changing, so the caller can confirm, after the rollback,
    that one of them is gone. The message is user-facing.
    """

    def __init__(self, chart_ids: Sequence[int]) -> None:
        super().__init__(
            _(
                "A chart on this dashboard or in this version was permanently "
                "deleted while the dashboard was being restored, so nothing was "
                "changed. Please try again."
            )
        )
        self.chart_ids: list[int] = sorted(chart_ids)


class MissingDatasourceError(Exception):
    """The chart version's datasource no longer exists.

    A version snapshot records the chart's datasource by type and id, but
    restoring a snapshot does not restore the datasource itself. Restoring
    onto a deleted one would leave the chart resolving no datasource while
    reporting success, so the restore refuses instead. The message is
    user-facing.
    """

    def __init__(self, datasource_label: str) -> None:
        message: str = (
            _(
                "This chart version can't be restored because the semantic view "
                "it used has been permanently deleted. Restore a version that "
                "uses an existing semantic view or dataset, or recreate the chart."
            )
            if datasource_label == "semantic view"
            else _(
                "This chart version can't be restored because the dataset it "
                "used has been permanently deleted. Restore a version that uses "
                "an existing dataset, or recreate the chart."
            )
        )
        super().__init__(message)


def _lock_chart_datasource(model_cls: type, target_version: Any) -> Any | None:
    """Lock and return the datasource a chart snapshot names, or refuse.

    Restoring a snapshot does not restore its datasource, so the restore
    refuses when that datasource no longer exists. The row is locked in the
    restore's transaction, so it cannot be deleted between this check and
    the chart write; SQLite drops ``FOR UPDATE``, so its write lock is
    reserved before the lookup instead.

    A soft-deleted dataset still counts as existing: it is restorable from
    the trash with its permissions intact, so the restored chart works again
    once the dataset is restored. A snapshot without a datasource id has no
    dependency to check and returns ``None``, as does any non-chart model.
    """
    # pylint: disable=import-outside-toplevel
    from superset.daos.datasource import Datasource, DatasourceDAO
    from superset.models.helpers import skip_visibility_filter
    from superset.utils.core import DatasourceType

    if model_cls.__name__ != "Slice":
        return None
    datasource_id: int | None = target_version.datasource_id
    if not datasource_id:
        return None
    datasource_type: str = target_version.datasource_type
    label: str = (
        "semantic view"
        if datasource_type == DatasourceType.SEMANTIC_VIEW.value
        else "dataset"
    )
    src_class: type[Datasource] | None = DatasourceDAO.sources.get(datasource_type)
    if src_class is None:
        raise MissingDatasourceError(label)
    _reserve_sqlite_write_lock()
    with skip_visibility_filter(db.session, src_class):
        # ``populate_existing`` re-reads a row the session already holds, so a
        # rename committed before the lock is not hidden by a stale copy.
        datasource: Datasource | None = (
            db.session.query(src_class)
            .populate_existing()
            .enable_eagerloads(False)
            .filter_by(id=datasource_id)
            .with_for_update()
            .one_or_none()
        )
    if datasource is None:
        raise MissingDatasourceError(label)
    return datasource


def _sync_chart_perms(chart: Any, datasource: Any | None) -> None:
    """Copy the restored datasource's permission fields onto the chart.

    The chart's own listener resolves its datasource through the soft-delete
    visibility filter, so for a soft-deleted dataset it would keep the
    previous datasource's permission fields.
    """
    if datasource is None:
        return
    chart.perm = getattr(datasource, "perm", None)
    chart.catalog_perm = getattr(datasource, "catalog_perm", None)
    chart.schema_perm = getattr(datasource, "schema_perm", None)


def _chart_query_definition(model_cls: type, entity: Any) -> tuple[Any, ...] | None:
    """Return the fields a chart's saved query context is built from.

    ``None`` for any non-chart model.
    """
    if model_cls.__name__ != "Slice":
        return None
    return (
        entity.params,
        entity.viz_type,
        entity.datasource_type,
        entity.datasource_id,
    )


def _clear_stale_query_context(
    model_cls: type, entity: Any, query_definition_before: tuple[Any, ...] | None
) -> None:
    """Clear a chart's saved query context when the restore changed its query.

    ``query_context`` is not versioned, so a restore that rewrites the chart's
    params, viz type or datasource would otherwise keep the newer saved query.
    The saved-chart data API, report data exports, the chart cache warm-up
    command and the MCP chart data tools replay that query, so they would run
    the newer definition (or query the newer datasource). This mirrors the
    update path, which clears the context when the datasource is repointed
    without a replacement.

    Clearing fails closed: until the context is saved again, the data API
    returns an error asking for a re-save and warm-up skips the chart.
    Regeneration is best-effort: when a user with access to the chart opens
    it in Explore, Explore tries to save a missing context in the background,
    and report data exports try to trigger that through a screenshot before
    running.
    """
    if query_definition_before is None:
        return
    if _chart_query_definition(model_cls, entity) != query_definition_before:
        entity.query_context = None


def _verify_child_history_complete(entity: Any, target_tx: int) -> None:
    """Refuse the restore when a needed child shadow row was pruned.

    ``revert(relations=...)`` reconstructs a ``SqlaTable``'s columns and
    metrics from the child shadow rows valid at *target_tx*. Retention
    can have pruned exactly those rows while the parent's row at
    *target_tx* survives; the pruner also deletes the covering
    ``version_transaction`` rows (change records cascade with them), so
    the only surviving evidence is the validity chain itself. Per child
    (grouped by the child's own ``id``), the state at *target_tx* is
    PROVABLE when a surviving row's validity interval covers it (a
    non-DELETE covering row: present, restored; a DELETE covering row:
    provably absent). Without a covering interval, a last same-parent
    row at/before the target that is DELETE is accepted as absence.
    If no row is at/before the target, an earliest surviving INSERT
    is accepted as born-after evidence, not proof of the original birth. See
    :func:`_child_state_provable_at` for the interval semantics.

    Anything else means a pruned row MAY have covered ``target_tx`` —
    fail closed.

    Known limitation: the fail-closed guard refuses
    every DETECTABLE pruning of needed child history, including a pruned
    closed row whose successor survives, and protects all restores
    targeting versions within the retention window. Missing evidence can
    be indistinguishable from legitimate absence in three shapes:

    * a column/metric deleted AFTER the target version whose entire
      shadow chain — including its closing DELETE row — has aged out of
      retention leaves no surviving evidence anywhere;
    * an erased same-parent re-birth window leaves an earlier terminal
      DELETE, indistinguishable from a purged foreign incarnation;
    * erased birth and covering rows leave only a later re-insertion
      INSERT, indistinguishable from a child first born after the target;
    * a child id reassigned to another parent at ``E`` (the surviving
      foreign closer proves absence from ``E``) and later re-born under
      this parent in a window whose create-tx was pruned while ``E``'s
      rows survived: the re-birth is silently omitted, the same shape as
      the erased same-parent re-birth above.

    No read-side check can recover that erased evidence. The pruner
    deletes shadow rows by create-tx OR close-tx
    (``tasks/version_history_retention.py`` ``_delete_for_transactions``)
    and then the ``version_transaction`` rows themselves, cascading the
    change records (same module, transaction-delete step) — and change
    records are per-tx DIFFS (``versioning/changes/table.py`` path /
    from_value / to_value columns), never a full child set, so replay
    cannot reconstruct what pruning erased. Only reachable for targets
    older than the retention window (the closing DELETE row's own tx must
    itself have been prunable). Dependency-closure retention is a
    separate concern, not implemented by this guard.
    """
    # pylint: disable=import-outside-toplevel
    # Local imports: the models pull in the initialised-app graph (same
    # bootstrap-cycle rationale as the other deferred imports here).
    from superset.connectors.sqla.models import SqlMetric, TableColumn

    _reserve_sqlite_write_lock()

    missing: list[str] = []
    for label, child_cls in (("column", TableColumn), ("metric", SqlMetric)):
        shadow: sa.Table = version_class(child_cls).__table__
        # One locked read: EVERY surviving row the verdict depends on is
        # taken FOR UPDATE in the transaction that owns the restore —
        # covering non-DELETE rows (the reconstruction inputs) AND
        # covering DELETE witnesses. The witnesses are load-bearing for
        # the WRITE as well as the verdict: Continuum's one-to-many
        # reconstruction selects the latest surviving row at/before the
        # target and then excludes DELETEs, so a pruner deleting a
        # covering DELETE witness mid-restore would resurrect an older
        # incarnation the target never had. The row locks block the
        # pruner's DELETE until this transaction commits (its
        # SERIALIZABLE pass waits or retries). On SQLite the BEGIN
        # IMMEDIATE reservation above provides the equivalent.
        rows: Sequence[sa.engine.Row[Any]] = db.session.execute(
            sa.select(
                shadow.c.id,
                shadow.c.transaction_id,
                shadow.c.end_transaction_id,
                shadow.c.operation_type,
            )
            .where(shadow.c.table_id == entity.id)
            .order_by(shadow.c.id, shadow.c.transaction_id)
            .with_for_update()
        ).all()
        by_child: dict[int, list[Any]] = {}
        for row in rows:
            by_child.setdefault(row.id, []).append(row)
        # A child id recycled under ANOTHER parent closes this parent's open
        # row with its own INSERT at the same transaction (see
        # ``snapshot._reconcile_children``). Those foreign rows are the
        # surviving closers that prove this parent's absence, so they are
        # read under the same lock as the same-parent rows.
        foreign_closers: set[tuple[int, int]] = set()
        if by_child:
            foreign_closers = {
                (row.id, row.transaction_id)
                for row in db.session.execute(
                    sa.select(shadow.c.id, shadow.c.transaction_id)
                    .where(
                        shadow.c.id.in_(list(by_child)),
                        shadow.c.table_id != entity.id,
                    )
                    .with_for_update()
                ).all()
            }

        for child_id, child_rows in by_child.items():
            if not _child_state_provable_at(
                child_rows, target_tx, foreign_closers=foreign_closers
            ):
                missing.append(f"{label} id={child_id}")
                # The refusal is fail-closed by design; the chain dump is
                # what lets an operator (or CI) see WHY this child's state
                # at the target is unprovable from the surviving intervals.
                logger.warning(
                    "versioning: restore refused for %s id=%s at tx=%s — "
                    "%s id=%s surviving chain=%s",
                    type(entity).__name__,
                    entity.id,
                    target_tx,
                    label,
                    child_id,
                    [
                        (
                            row.transaction_id,
                            row.end_transaction_id,
                            row.operation_type,
                        )
                        for row in child_rows
                    ],
                )

    if missing:
        raise PrunedChildHistoryError(
            type(entity).__name__,
            f"{len(missing)} column/metric history row(s) ({', '.join(missing[:10])})",
        )


def _child_state_provable_at(
    rows: list[Any],
    target_tx: int,
    *,
    foreign_closers: frozenset[tuple[int, int]] | set[tuple[int, int]] = frozenset(),
) -> bool:
    """Whether *rows* (one child's surviving SAME-PARENT shadow rows,
    in any order) prove the child's state at *target_tx*.

    *foreign_closers* holds ``(id, transaction_id)`` of surviving rows of the
    same child ids under OTHER parents. A same-parent non-DELETE row whose
    interval expired at such a row's transaction was closed by the child's
    reassignment, not by a pruned same-parent successor: the shadow key is
    unique per transaction, so no same-parent row at that transaction can
    have existed. That is accepted as absence with exactly the strength of
    the terminal-DELETE branch: a later same-parent re-birth whose window
    was pruned is not excluded (see the known limitations above).

    Interval semantics: a row is valid over ``[transaction_id,
    end_transaction_id)`` (open end = unbounded). A covering interval
    proves the state (non-DELETE: present, restored; DELETE: provably
    absent). With no covering interval the verdict rests on the LAST
    same-parent row at/before the target:

    * none at all → born-after: provable only when the earliest
      surviving row is INSERT (original birth and re-insertion cannot
      be distinguished if earlier history was erased);
    * a DELETE → provably absent, UNCONDITIONALLY — even with a closed
      end whose closer row no longer survives. Two invariants make this
      sound: retention cannot erase the closer of
      a surviving closed DELETE (the pruner deletes rows whose CLOSE
      transaction is pruned, so this DELETE row would have gone with
      it), and purge never touches the live parent's own rows — so a
      missing closer is a purged FOREIGN incarnation of a recycled id,
      not this parent's history;
    * a non-DELETE whose interval expired before the target → its
      same-parent successor is missing (that row's close-tx was pruned
      while its own create-tx survived): the child may have existed at
      the target — fail closed. This is the classic pruned-history
      shape the guard exists for. The one exception is a closer that
      survives under ANOTHER parent (``foreign_closers``): the id was
      reassigned at that transaction, so absence is proved.

    Known limitation: a same-parent re-birth whose window
    ``[X, e)`` was retention-pruned via ``e`` while ``X`` survived is
    observationally identical to a purged foreign closer, and is
    accepted as absence. Only reachable for targets inside a
    retention-pruned window (older than the cutoff); the consequence is
    a silently omitted column that existed only in that window. Closing
    it would take dependency-closure retention, which is separate work.
    Similarly, if only a later re-insertion INSERT survives, the born-after
    branch cannot distinguish it from the child's original birth.
    """
    for row in rows:
        if row.transaction_id <= target_tx and (
            row.end_transaction_id is None or row.end_transaction_id > target_tx
        ):
            return True
    at_or_before: list[Any] = [row for row in rows if row.transaction_id <= target_tx]
    if not at_or_before:
        earliest: Any = min(rows, key=lambda row: row.transaction_id)
        return earliest.operation_type == OPERATION_INSERT
    last: Any = max(at_or_before, key=lambda row: row.transaction_id)
    if last.operation_type == OPERATION_DELETE:
        return True
    return (
        bool(foreign_closers) and (last.id, last.end_transaction_id) in foreign_closers
    )


def _verify_child_identities(entity: Any, target_tx: int) -> None:
    """Refuse the restore when a snapshot child id now names another child.

    The reverter applies, for each child id, the latest shadow row at or
    before *target_tx* when that row belongs to *entity* and is not a DELETE
    (Continuum's ``one_to_many_criteria``). It then writes that row's values
    onto whatever live row carries the id. A freed id reused under another
    dataset would be overwritten in place: that dataset silently loses its
    child. Refuse, before any write, when a live row the reverter would
    write belongs to a different parent, so both datasets stay unchanged.
    An id that is no longer live anywhere is fine: the reverter recreates
    it. A live row under this same parent is left to the reverter even when
    its ``uuid`` differs: import rewrites a name-matched child's ``uuid`` in
    place (``import_from_dict``), and a same-parent re-birth is rewritten to
    the snapshot's values, which is what the restore asks for.

    The live rows are read ``FOR UPDATE`` in the restore's transaction, so a
    concurrent write to a checked child waits for this restore. A reuse of a
    freed id that is not live at check time is serialized by the SQLite
    write reservation; PostgreSQL sequences and MySQL 8's persistent
    auto-increment never hand out a freed id.
    """
    # pylint: disable=import-outside-toplevel
    from superset.connectors.sqla.models import SqlMetric, TableColumn

    _reserve_sqlite_write_lock()

    mismatched: list[str] = []
    label: str
    child_cls: type[Any]
    row: sa.engine.Row[Any]
    for label, child_cls in (("column", TableColumn), ("metric", SqlMetric)):
        live: sa.Table = child_cls.__table__
        expected: dict[int, UUID] = _child_identities_at(child_cls, entity, target_tx)
        if not expected:
            continue
        for row in db.session.execute(
            sa.select(live.c.id, live.c.uuid, live.c.table_id)
            .where(live.c.id.in_(list(expected)))
            .with_for_update()
        ).all():
            if row.table_id != entity.id:
                mismatched.append(f"{label} id={row.id}")
                logger.warning(
                    "versioning: restore refused for %s id=%s at tx=%s — %s id=%s "
                    "is now uuid=%s under table_id=%s, snapshot uuid=%s",
                    type(entity).__name__,
                    entity.id,
                    target_tx,
                    label,
                    row.id,
                    row.uuid,
                    row.table_id,
                    expected[row.id],
                )
    if mismatched:
        raise RecycledChildIdentityError(
            type(entity).__name__,
            f"{len(mismatched)} column/metric id(s) ({', '.join(mismatched[:10])})",
        )


def _child_identities_at(
    child_cls: type[Any], entity: Any, target_tx: int
) -> dict[int, UUID]:
    """``{child id: uuid}`` of the rows the reverter applies for *entity*.

    Mirrors Continuum's ``one_to_many_criteria``: for every child id this
    parent ever owned, the latest shadow row at or before *target_tx*
    (across parents), kept when it belongs to *entity* and is not a DELETE.
    """
    shadow: sa.Table = version_class(child_cls).__table__
    ever_owned_ids: sa.sql.Select = sa.select(shadow.c.id).where(
        shadow.c.table_id == entity.id
    )
    latest_at_target: sa.sql.Subquery = (
        sa.select(
            shadow.c.id.label("id"),
            sa.func.max(shadow.c.transaction_id).label("transaction_id"),
        )
        .where(shadow.c.transaction_id <= target_tx, shadow.c.id.in_(ever_owned_ids))
        .group_by(shadow.c.id)
        .subquery()
    )
    return {
        row.id: row.uuid
        for row in db.session.execute(
            sa.select(shadow.c.id, shadow.c.uuid)
            .join(
                latest_at_target,
                sa.and_(
                    shadow.c.id == latest_at_target.c.id,
                    shadow.c.transaction_id == latest_at_target.c.transaction_id,
                ),
            )
            .where(
                shadow.c.table_id == entity.id,
                shadow.c.operation_type != OPERATION_DELETE,
            )
        ).all()
    }


@dataclass
class RestoreResult:
    """Outcome of a successful restore.

    ``skipped_slice_ids`` is only ever populated for dashboard restores:
    member charts referenced by the snapshot that no longer exist and were
    therefore not reattached (they stay deleted — restore never revives
    entities), or that the restoring user cannot access.
    """

    entity: Any
    skipped_slice_ids: list[int] = field(default_factory=list)


def _find_target_version(
    model_cls: type, entity: Any, transaction_id: int
) -> Any | None:
    """Return *entity*'s version row at *transaction_id*, unless it is absent
    or a DELETE row (never a valid restore target)."""
    ver_cls: type[Any] = version_class(model_cls)
    target_version: Any | None = (
        db.session.query(ver_cls)
        .filter(
            # Pin to (id, uuid): a hard delete frees the integer id, so
            # matching on it alone can resolve a *predecessor's* version row
            # and restore its content over the current entity.
            ver_cls.id == entity.id,
            ver_cls.uuid == entity.uuid,
            ver_cls.transaction_id == transaction_id,
        )
        .one_or_none()
    )
    if target_version is None or target_version.operation_type == OPERATION_DELETE:
        return None
    return target_version


def lock_snapshot_datasource(model_cls: type, entity: Any, transaction_id: int) -> None:
    """Lock a chart version's datasource before the caller locks the chart.

    A datasource rename updates the datasource row and then its charts, so
    the restore takes its locks in the same order to avoid a deadlock;
    ``restore_version`` re-checks under the same lock. A missing datasource
    is refused here already. No-op for other models and absent versions.
    """
    target_version: Any | None = _find_target_version(model_cls, entity, transaction_id)
    if target_version is not None:
        _lock_chart_datasource(model_cls, target_version)


def restore_version(  # noqa: C901
    model_cls: type,
    entity_uuid: UUID,
    transaction_id: int,
    *,
    entity: Any | None = None,
) -> RestoreResult | None:
    """Restore the entity identified by *entity_uuid* to the state captured
    at *transaction_id* (the stable identifier resolved from a
    ``version_uuid`` by :func:`superset.versioning.queries.resolve_version`).

    Returns a :class:`RestoreResult` wrapping the live entity, or ``None``
    when the UUID does not match an active entity, no version row exists at
    *transaction_id*, or the target row is a DELETE — callers should
    translate all three to a 404.

    Pass *entity* to skip the ``find_active_by_uuid`` lookup when the
    caller has already loaded the row (the command's ``validate()`` has).

    Uses SQLAlchemy-Continuum's native ``version_obj.revert(relations=...)``
    and delegates commit to the caller (expected to be a command decorated
    with ``@transaction()``). The ``relations`` list depends on the model
    type and is looked up in :data:`_RESTORE_RELATIONS`; unknown models
    raise ``LookupError`` rather than silently restoring without children.

    Within the same flush, ``changed_on`` / ``changed_by_fk`` are
    re-stamped with the current time and the restoring user's id so the
    new version row produced by the restoring commit reflects who clicked
    Restore, not the original author. ``created_on`` / ``created_by_fk``
    are left alone.
    """
    if entity is None:
        entity = find_active_by_uuid(model_cls, entity_uuid)
        if entity is None:
            return None
    elif entity.uuid != entity_uuid:
        # The caller-supplied shortcut must describe the same row as
        # *entity_uuid*: everything downstream (the version lookup, the
        # audit stamp, the caller's logging) trusts them to agree. Fail
        # loudly rather than restore one entity while reporting another.
        raise ValueError(
            f"entity.uuid ({entity.uuid!r}) does not match entity_uuid "
            f"({entity_uuid!r}); the preloaded entity must be the one "
            "identified by entity_uuid"
        )

    target_version: Any | None = _find_target_version(model_cls, entity, transaction_id)
    if target_version is None:
        return None

    from superset import is_feature_enabled

    policy_enabled = is_feature_enabled("AUTO_REFRESH_POLICY")
    old_policy = None
    if model_cls.__name__ == "Dashboard":
        from superset.commands.dashboard.exceptions import (
            DashboardRefreshPolicyInvalidError,
        )
        from superset.dashboards.refresh_policy import (
            check_refresh_policy_on_save,
            log_refresh_policy_change,
            POLICY_KEY,
            stored_metadata,
        )

        current_metadata = stored_metadata(entity.json_metadata)
        old_policy = current_metadata.get(POLICY_KEY)
        target_metadata = stored_metadata(target_version.json_metadata)
        if errors := check_refresh_policy_on_save(
            target_metadata, current_metadata, target_metadata
        ):
            raise DashboardRefreshPolicyInvalidError([], errors)

    relations = _RESTORE_RELATIONS.get(model_cls.__name__)
    if relations is None:
        raise LookupError(
            f"No restore relations registered for {model_cls.__name__!r}; "
            "register the model in _RESTORE_RELATIONS before wiring a "
            "restore command for it."
        )

    # Run the whole revert — including membership reconstruction and audit
    # stamping — inside a single flush scope so SQLAlchemy-Continuum's
    # ``Reverter`` can iterate relations without tripping its autoflush
    # race, and so the change-records listener sees the complete state in
    # one ``after_flush`` pass. See ``single_flush_scope`` for the full
    # rationale.
    # Fail closed: ``revert(relations=...)`` reconstructs
    # children from the child shadow rows valid at the target transaction,
    # and retention can have pruned exactly those rows while the parent's
    # row survives — proceeding would persist an incomplete column/metric
    # set. Verified BEFORE any write; refusal leaves the entity untouched.
    # The verification also row-locks the reconstruction inputs in this
    # same transaction, so a retention pass committing between the check
    # and the reverter's re-reads cannot delete them out from under the
    # restore (the pruner blocks on the locks until this commits).
    # Refuse when a live child belongs to a different dataset; same-parent
    # UUID rewrites are restored to the snapshot's values. Also verified
    # before any write; refusal leaves both datasets untouched.
    if model_cls.__name__ == "SqlaTable":
        _verify_child_history_complete(entity, transaction_id)
        _verify_child_identities(entity, transaction_id)
    chart_datasource: Any | None = _lock_chart_datasource(model_cls, target_version)

    skipped_slice_ids: list[int] = []
    changed_slice_ids: list[int] = []
    # Read before the flush: after a failed flush, touching an expired
    # attribute raises PendingRollbackError instead of the original error.
    entity_id: int = entity.id
    query_definition_before: tuple[Any, ...] | None = _chart_query_definition(
        model_cls, entity
    )
    try:
        with single_flush_scope(db.session):
            target_version.revert(relations=relations)
            _sync_chart_perms(entity, chart_datasource)
            _clear_stale_query_context(model_cls, entity, query_definition_before)
            if model_cls.__name__ == "Dashboard":
                skipped_slice_ids, changed_slice_ids = _restore_dashboard_membership(
                    entity, transaction_id
                )
                if policy_enabled:
                    log_refresh_policy_change(
                        entity.id,
                        old_policy,
                        stored_metadata(entity.json_metadata).get(POLICY_KEY),
                        "restore_version",
                    )
            _stamp_audit_fields_for_restore(entity)
    except Exception as ex:
        _raise_for_chart_purge_race(ex, changed_slice_ids)
        logger.exception(
            "Continuum revert() failed for %s id=%s tx=%s relations=%s",
            model_cls.__name__,
            entity_id,
            transaction_id,
            relations,
        )
        raise

    logger.info(
        "versioning: restored %s id=%s uuid=%s to tx=%s (skipped_slices=%s)",
        model_cls.__name__,
        entity.id,
        entity_uuid,
        transaction_id,
        skipped_slice_ids or None,
    )
    return RestoreResult(entity=entity, skipped_slice_ids=skipped_slice_ids)


#: ``dashboard_slices`` as a whole word, so ``dashboard_slices_version`` (the
#: association's history table) does not match.
_DASHBOARD_SLICES_PATTERN: re.Pattern[str] = re.compile(r"\bdashboard_slices\b")


def _raise_for_chart_purge_race(ex: Exception, changed_slice_ids: list[int]) -> None:
    """Raise :class:`ChartPurgedDuringRestoreError` when *ex* is the
    restore's write to ``dashboard_slices`` failing because a chart it was
    linking or unlinking has been purged.

    Linking a purged chart fails the row's foreign key; unlinking one finds
    its row already deleted by the purge, so the delete matches no row.
    Only failures of the ``dashboard_slices`` write itself are candidates,
    and the caller still confirms, once the transaction has rolled back,
    that one of the charts is gone. Any other failure returns, so it is
    logged and re-raised as before.
    """
    if not changed_slice_ids:
        return
    if isinstance(ex, IntegrityError):
        candidate: bool = is_foreign_key_violation(ex) and bool(
            _DASHBOARD_SLICES_PATTERN.search(ex.statement or "")
        )
    elif isinstance(ex, StaleDataError):
        candidate = _DASHBOARD_SLICES_PATTERN.search(str(ex)) is not None
    else:
        candidate = False
    if candidate:
        raise ChartPurgedDuringRestoreError(changed_slice_ids) from ex


def _restore_dashboard_membership(
    dashboard: Any, transaction_id: int
) -> tuple[list[int], list[int]]:
    """Reset *dashboard*'s chart membership to what it was at
    *transaction_id*, reattaching only charts that still exist.

    Membership is derived from the ``dashboard_slices_version`` shadow
    (Continuum's auto-generated M2M table) by pairing each slice's
    INSERT/DELETE rows into ``[attach, detach)`` windows: a slice was a
    member at tx T iff one of its attachment windows contains T. The
    ``shadow_rows_valid_at`` validity filter must **not** be used here —
    Continuum never closes an association shadow's ``end_transaction_id``,
    so that filter would re-attach a chart that had been removed before T
    (attached@1, removed@5, restore to tx10 → the chart wrongly returns).
    ``shadow_rows_valid_at`` stays correct for parent/child shadows, whose
    ``end_transaction_id`` the validity backfill does close.

    Returns the ids of snapshot members that are no longer available and
    were skipped, and the ids of charts whose membership the restore changes:
    those it attaches and those it unlinks. Live charts' content is never
    touched — restoring a chart's content is the chart's own restore
    endpoint's job.

    An archived (soft-deleted) chart still exists: it stays a recoverable
    member, so its membership follows the snapshot like any other chart's.

    A chart the restore would newly attach goes through the same chart access
    check as a dashboard update (``DashboardDAO.set_dash_metadata``): one the
    caller cannot read is left unlinked and reported as skipped, the same as a
    chart that no longer exists. A chart on an archived dataset is checked
    against that dataset's permissions. Current members are kept without a check.
    """
    # pylint: disable=import-outside-toplevel
    # Local imports: models.slice transitively imports models.core, which needs
    # the initialised app — a module-top import would recreate the bootstrap
    # cycle documented in changes/listener.py. chart_attachment_windows_for_dashboard is
    # imported lazily for the same reason: it pulls the window helpers, whose
    # package transitively imports the versioning.changes listener graph, so a
    # module-top import here would re-enter that same bootstrap cycle.
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.dashboard import DashboardDAO
    from superset.models.dashboard import dashboard_slices
    from superset.models.helpers import skip_visibility_filter
    from superset.models.slice import Slice
    from superset.versioning.membership import chart_attachment_windows_for_dashboard

    # chart_attachment_windows_for_dashboard owns the association-shadow read and the
    # attach/detach window pairing (the single place that must never filter the
    # M2M shadow by end_transaction_id — Continuum never closes it). A slice was
    # a member at transaction_id iff one of its windows contains it.
    member_ids = sorted(
        {
            slice_id
            for slice_id, window in chart_attachment_windows_for_dashboard(dashboard.id)
            if window.contains(transaction_id)
        }
    )
    # Archived charts must be visible both to the lookup and to the
    # assignment, which diffs against the current membership. A membership
    # loaded through ``dashboard.slices`` misses archived members, even inside
    # the bypass, because the dashboard's own load carried the filter, so the
    # flush would keep or re-insert their rows. Read it from the association
    # table instead and diff against that. Archived datasets are bypassed too,
    # so a chart on one is checked against the dataset it still points to
    # instead of being treated as having none.
    with skip_visibility_filter(db.session, Slice, SqlaTable):
        current_slices: list[Slice] = (
            db.session.query(Slice)
            .join(dashboard_slices, dashboard_slices.c.slice_id == Slice.id)
            .filter(dashboard_slices.c.dashboard_id == dashboard.id)
            .all()
        )
        live_slices: list[Slice] = (
            db.session.query(Slice).filter(Slice.id.in_(member_ids)).all()
            if member_ids
            else []
        )
        current_ids: set[int] = {slc.id for slc in current_slices}
        unreadable_ids: set[int] = DashboardDAO.unreadable_new_chart_ids(
            live_slices, current_ids
        )
        live_slices = [slc for slc in live_slices if slc.id not in unreadable_ids]
    # Installing the baseline drops any unflushed change to the collection.
    # There is none here: the dashboard revert restores no relationships, and
    # single_flush_scope holds back autoflush until the restore is done. Fail
    # loudly rather than silently discard one if that ever changes.
    if sa.inspect(dashboard).attrs.slices.history.has_changes():
        raise RuntimeError(
            "dashboard.slices has unflushed changes; the membership baseline "
            "would drop them"
        )
    set_committed_value(dashboard, "slices", current_slices)
    dashboard.slices = live_slices
    live_ids = {slc.id for slc in live_slices}
    skipped = sorted(set(member_ids) - live_ids)
    changed: list[int] = sorted(live_ids ^ current_ids)
    if skipped:
        logger.warning(
            "versioning: dashboard id=%s restore to tx=%s skipped %d "
            "member chart(s) that no longer exist or are not accessible: %s",
            dashboard.id,
            transaction_id,
            len(skipped),
            skipped,
        )
    return skipped, changed


def _stamp_audit_fields_for_restore(entity: Any) -> None:
    """Overwrite ``changed_on`` / ``changed_by_fk`` on *entity* with the
    current time and current user id, so that the restore is attributed
    to the restoring user rather than the version snapshot's original
    author. Runs inside the restore's single flush scope so the stamp
    rides the same Continuum transaction as the revert."""
    # pylint: disable=import-outside-toplevel
    # Local import: utils.core pulls in the feature-flag manager, which
    # needs the initialised app (same cycle as models.slice above).
    from superset.utils.core import get_user_id

    entity.changed_on = datetime.now()
    entity.changed_by_fk = get_user_id()
