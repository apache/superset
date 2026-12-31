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
"""Runtime capture suppression at Continuum's transaction-scoped write boundary."""

from collections import defaultdict
from copy import copy
from dataclasses import dataclass
from itertools import chain
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import object_session, Session
from sqlalchemy.util import IdentitySet
from sqlalchemy_continuum import version_class, versioning_manager
from sqlalchemy_continuum.operation import Operation, Operations
from sqlalchemy_continuum.unit_of_work import UnitOfWork
from sqlalchemy_continuum.utils import is_modified, is_versioned

from superset.versioning.utils import capture_enabled
from superset.versioning.written_row import written_row

INITIAL_STATES_KEY: str = "_version_changes_initial_states"


def _has_versioned_work(session: Session) -> bool:
    """Recognize pending parents, children, deletes, or retained pre-flush state."""
    return bool(session.info.get(INITIAL_STATES_KEY)) or any(
        is_versioned(obj) for obj in chain(session.new, session.dirty, session.deleted)
    )


def capture_for_write(session: Session) -> bool:
    """Share the unit's frozen decision without evaluating unrelated writes."""
    connection: Connection | None = versioning_manager.session_connection_map.get(
        session
    )
    unit: CaptureUnitOfWork | None = versioning_manager.units_of_work.get(connection)
    if unit is None:
        if not _has_versioned_work(session):
            return False
        unit = versioning_manager.unit_of_work(session)
    return unit.capture_if_needed(session)


class VersionOrderConflictError(SQLAlchemyError):
    """A concurrent save versioned this row after this transaction's id.

    Continuum orders versions by transaction id. An id allocated in an earlier
    flush can predate a save another transaction committed to a row this
    transaction only now changes; writing would place this version before
    that one. The transaction is rolled back so the save can be retried.
    """


_TABLE_RANKS: dict[int, dict[str, float]] = {}

# Dependencies the foreign keys don't declare: a chart's datasource is a
# polymorphic reference, and chart restore locks the dataset before the chart.
_LOCK_AFTER: dict[str, str] = {"slices": "tables"}


def _table_rank(table: sa.Table) -> float:
    """Rank tables parents first: the order the ORM writes them and the order
    the existing explicit locks take (conditional dataset saves lock the
    dataset before its columns; chart restore locks the dataset before the
    chart)."""
    metadata: sa.MetaData = table.metadata
    ranks: dict[str, float] | None = _TABLE_RANKS.get(id(metadata))
    if ranks is None or table.name not in ranks:
        ranks = {
            sorted_table.name: float(rank)
            for rank, sorted_table in enumerate(metadata.sorted_tables)
        }
        for child, parent in _LOCK_AFTER.items():
            if child in ranks and parent in ranks:
                ranks[child] = max(ranks[child], ranks[parent] + 0.5)
        _TABLE_RANKS[id(metadata)] = ranks
    return ranks.get(table.name, float(len(ranks)))


def _lock_key(target: Any) -> tuple[float, str, tuple[Any, ...]]:
    """Order row locks by table dependency, then primary key."""
    state: Any = sa.inspect(target)
    table: sa.Table = state.mapper.local_table
    return (_table_rank(table), table.name, tuple(state.identity))


def _changed_versioned_rows(session: Session, operations: Operations) -> list[Any]:
    """Persistent versioned objects this flush will version: deletes, and
    updates of versioned columns or relationships (including parents the
    baseline listener queues for child changes). Objects that are merely
    in ``session.dirty`` with no versioned change are left alone.

    The session also holds unversioned objects, and not all of them are
    hashable (Flask-AppBuilder's ``ViewMenu`` is not), so collect by identity.
    """
    deleted: IdentitySet = session.deleted
    pending: IdentitySet = IdentitySet(
        operation.target
        for _, operation in operations.items()
        if not operation.processed
    )
    return sorted(
        (
            obj
            for obj in IdentitySet(chain(session.dirty, deleted, pending))
            if is_versioned(obj)
            and sa.inspect(obj).identity is not None
            and (obj in deleted or obj in pending or is_modified(obj))
        ),
        key=_lock_key,
    )


def lock_statement(
    mapper: Any, identities: list[tuple[Any, ...]], *, deleting: bool = False
) -> sa.Select[Any]:
    """Lock rows by primary key in key order.

    Updates use ``key_share``, which renders ``FOR NO KEY UPDATE`` on
    PostgreSQL: it does not conflict with the ``FOR KEY SHARE`` lock a
    foreign-key check takes when another transaction inserts a membership
    row. Deletes take the full ``FOR UPDATE`` the DELETE itself needs, so the
    lock is not upgraded later. MySQL renders ``FOR UPDATE``; SQLite renders
    nothing.
    """
    primary_key: Any = mapper.primary_key
    match: Any = (
        primary_key[0].in_([identity[0] for identity in identities])
        if len(primary_key) == 1
        else sa.tuple_(*primary_key).in_(identities)
    )
    return (
        sa.select(*primary_key)
        .where(match)
        .order_by(*primary_key)
        .with_for_update(key_share=not deleting)
    )


def _association_version_tables(table: sa.Table) -> list[tuple[sa.Table, Any]]:
    """Versioned association tables with a foreign key to *table*."""
    found: list[tuple[sa.Table, Any]] = []
    association: sa.Table
    for association in versioning_manager.association_tables:
        version_table: sa.Table | None = association.metadata.tables.get(
            f"{association.name}_version"
        )
        if version_table is None:
            continue
        for foreign_key in association.foreign_keys:
            if foreign_key.column.table is table:
                found.append((version_table, version_table.c[foreign_key.parent.name]))
    return found


@dataclass
class CaptureCheckpoint:
    """Continuum state belonging to the work before a savepoint."""

    transaction: Any
    operations: Operations
    version_objs: dict[Any, Any]
    pending_statements: list[Any]


class CaptureUnitOfWork(UnitOfWork):
    """Keep denied mapper/association operations out of later captured flushes."""

    version_session: Session | None
    current_transaction: Any
    operations: Operations
    version_objs: dict[Any, Any]
    pending_statements: list[Any]

    def reset(self, session: Session | None = None) -> None:
        """Clear the transaction's capture decision with Continuum's state."""
        super().reset(session)
        self._capture_allowed: bool | None = None
        self._written_rows: dict[tuple[Any, ...], dict[str, Any] | None] = {}
        self._locked: set[tuple[Any, ...]] = set()
        self._checked: set[tuple[Any, ...]] = set()

    def queue_parent_version(self, target: Any) -> None:
        """Anchor child edits without replacing this transaction's parent operation.

        A parent inserted in an earlier flush must keep its creation version.
        An earlier UPDATE may have been skipped as a no-op, so reconsider it
        when children change. Continuum reuses any existing version in this
        transaction; the operation's type and identity remain intact.
        """
        if target not in self.operations:
            self.operations.add(Operation(target, Operation.UPDATE))
        else:
            operation: Operation = self.operations[self.operations.format_key(target)]
            if operation.type == Operation.UPDATE:
                operation.processed = False

    def is_modified(self, session: Session) -> bool:
        """Whether the session holds a versioned insert, delete or change.

        Continuum's ``is_session_modified`` iterates every object in the
        session, clean ones included, and reads the history of each one. It
        runs several times per flush and on every autoflush, so a long unit of
        work whose session keeps growing (an import of many datasets with
        their columns and metrics) costs O(objects) per flush and O(objects²)
        in total. An object with a versioned change is always in
        ``session.new``, ``session.dirty`` or ``session.deleted``: setting an
        attribute or editing a collection marks the object modified, and the
        identity map tracks modified objects. Checking only those gives the
        same answer at a cost proportional to the pending work.
        """
        if any(is_versioned(obj) for obj in chain(session.new, session.deleted)):
            return True
        return any(
            is_versioned(obj) and is_modified(obj) for obj in session.dirty
        ) or any(self.manager.plugins.is_session_modified(session))

    def _capture_enabled(self, session: Session) -> bool:
        """Use one decision for every session sharing this connection's unit."""
        if self._capture_allowed is None:
            self._capture_allowed = capture_enabled(session)
        return self._capture_allowed

    def capture_if_needed(self, session: Session) -> bool:
        """Leave unrelated work undecided until the first versioned flush."""
        if session is self.version_session:
            return False
        if (
            self._capture_allowed is None
            and not self.has_changes
            and not _has_versioned_work(session)
        ):
            return False
        return self._capture_enabled(session)

    def process_before_flush(self, session: Session) -> None:
        """Decide before Continuum creates its transaction or version session."""
        if not self.capture_if_needed(session):
            return
        self._written_rows = {}
        self.lock_changed_rows(session)
        if self.version_session is None and self.is_modified(session):
            self._ensure_version_session(session)
        super().process_before_flush(session)

    def lock_changed_rows(self, session: Session) -> None:
        """Serialize writers of each versioned row before its version is ordered.

        Taking the row locks before Continuum allocates this transaction's id
        makes id order follow write order: a concurrent save of the same row
        waits here, then allocates a later id. PostgreSQL uses ``FOR NO KEY
        UPDATE``, which a foreign-key check from a membership insert does not
        block on; MySQL uses ``FOR UPDATE``; SQLite already serializes writers
        and renders no lock clause.

        A row first changed after this transaction's id exists cannot be
        ordered by the lock, so its newest version is checked instead.

        The ordering guarantee assumes READ COMMITTED, which Superset
        configures for PostgreSQL and MySQL by default. Under REPEATABLE READ,
        baseline counting and Continuum's predecessor lookup are plain
        snapshot reads that a waiting writer can see stale.
        """
        targets: list[Any] = _changed_versioned_rows(session, self.operations)
        if not targets:
            return
        connection: Connection = session.connection()
        deleted: IdentitySet = session.deleted
        # One statement per table, rows in key order, so every writer takes
        # locks in the same global order. A table with any delete takes the
        # full lock for all its rows rather than splitting the key order.
        groups: dict[Any, list[Any]] = defaultdict(list)
        unchecked: list[Any] = []
        for target in targets:
            lock_id: tuple[Any, ...] = (_lock_key(target), target in deleted)
            if lock_id not in self._checked:
                unchecked.append(target)
            if lock_id in self._locked:
                continue
            self._locked.add(lock_id)
            groups[sa.inspect(target).mapper].append(target)
        for mapper in sorted(groups, key=lambda item: _lock_key(groups[item][0])[:2]):
            rows: list[Any] = groups[mapper]
            identities: list[tuple[Any, ...]] = [
                tuple(sa.inspect(target).identity) for target in rows
            ]
            connection.execute(
                lock_statement(
                    mapper,
                    identities,
                    deleting=any(target in deleted for target in rows),
                )
            ).all()
        # Checked once per flush: both before_flush passes share the result,
        # and a row not versioned by this flush is checked again next flush.
        if self.current_transaction is not None and unchecked:
            self._refuse_newer_versions(connection, unchecked)
            self._checked.update(
                (_lock_key(target), target in deleted) for target in unchecked
            )

    def _refuse_newer_versions(
        self, connection: Connection, targets: list[Any]
    ) -> None:
        """Fail closed when another save versioned a row after our id.

        Rows already versioned under this transaction were ordered when they
        were first locked. The history reads are locking reads, so they see
        committed versions even under MySQL REPEATABLE READ. Baseline rows that
        the baseline listener mints in this transaction (``action_kind =
        'baseline'``) record pre-existing state, not a concurrent save; any
        other later version, including a creation or a membership change,
        refuses the save.
        """
        own_id: Any = self.current_transaction.id
        tx_table: sa.Table = versioning_manager.transaction_cls.__table__
        # pylint: disable=import-outside-toplevel
        from superset.versioning.changes import ACTION_KIND_BASELINE

        for target in targets:
            identity: tuple[Any, ...] = tuple(sa.inspect(target).identity)
            version_cls: Any = version_class(type(target))
            if (version_cls, identity + (own_id,)) in self.version_objs:
                continue
            tx_column: str = versioning_manager.option(
                target, "transaction_column_name"
            )
            mapper: Any = sa.inspect(target).mapper
            version_table: sa.Table = version_cls.__table__
            checks: list[tuple[sa.Table, list[Any]]] = [
                (
                    version_table,
                    [
                        version_table.c[column.key] == value
                        for column, value in zip(
                            mapper.primary_key, identity, strict=True
                        )
                    ],
                )
            ]
            if len(mapper.primary_key) == 1:
                checks.extend(
                    (association, [column == identity[0]])
                    for association, column in _association_version_tables(
                        mapper.local_table
                    )
                )
            for table, match in checks:
                newest: Any = connection.execute(
                    sa.select(table.c[tx_column])
                    .join(tx_table, tx_table.c.id == table.c[tx_column])
                    .where(
                        *match,
                        table.c[tx_column] > own_id,
                        sa.or_(
                            tx_table.c.action_kind.is_(None),
                            tx_table.c.action_kind != ACTION_KIND_BASELINE,
                        ),
                    )
                    .limit(1)
                    .with_for_update(read=True, of=table)
                ).first()
                if newest is not None:
                    raise VersionOrderConflictError(
                        "This object was saved concurrently; retry the save."
                    )

    def assign_attributes(self, parent_obj: Any, version_obj: Any) -> None:
        """Copy an updated row's version from the row the flush wrote."""
        super().assign_attributes(parent_obj, version_obj)
        if version_obj.operation_type != Operation.UPDATE:
            return
        session: Session | None = object_session(parent_obj)
        if session is None:
            return
        row: dict[str, Any] | None = self.written_row(parent_obj, session)
        if row is None:
            return
        key: str
        value: Any
        for key, value in row.items():
            setattr(version_obj, key, value)

    def written_row(self, target: Any, session: Session) -> dict[str, Any] | None:
        """Read *target*'s written row once per flush, for every caller."""
        cache: dict[tuple[Any, ...], dict[str, Any] | None] = self._written_rows
        key: tuple[Any, ...] = (type(target), tuple(sa.inspect(target).identity or ()))
        if key not in cache:
            cache[key] = written_row(target, session.connection())
        return cache[key]

    def _ensure_version_session(self, session: Session) -> None:
        """Join caller-owned work and reattach surviving cached versions."""
        if self.version_session is None:
            # The application session owns savepoints. Continuum's default
            # conditional_savepoint creates an extra savepoint that outlives
            # its parent when the application rolls that parent back.
            # rollback_only prevents auxiliary commit/close from ending caller
            # work; an auxiliary rollback still rolls back the caller boundary,
            # consistent with the application flush failing as well.
            self.version_session = Session(
                bind=session.connection(), join_transaction_mode="rollback_only"
            )
            self.version_session.add_all(self.version_objs.values())

    def checkpoint(self) -> CaptureCheckpoint:
        """Retain processed operations and identities, not rolled-back values."""
        operations: Operations = Operations()
        key: Any
        operation: Operation
        for key, operation in self.operations.items():
            operations[key] = copy(operation)
        return CaptureCheckpoint(
            self.current_transaction,
            operations,
            dict(self.version_objs),
            list(self.pending_statements),
        )

    def release_version_session(self) -> None:
        """Detach cached versions without committing or rolling back caller work."""
        if self.version_session is not None:
            self.version_session.expire_all()
            self.version_session.close()
            self.version_session = None

    def restore_checkpoint(self, checkpoint: CaptureCheckpoint | None) -> None:
        """Discard savepoint-local state while preserving the capture decision."""
        # Rolling back a savepoint releases row locks taken after it.
        self._locked = set()
        self._checked = set()
        self.release_version_session()
        self.current_transaction = checkpoint.transaction if checkpoint else None
        self.operations = checkpoint.operations if checkpoint else Operations()
        self.version_objs = checkpoint.version_objs if checkpoint else {}
        self.pending_statements = checkpoint.pending_statements if checkpoint else []

    def process_after_flush(self, session: Session) -> None:
        """Discard denied operations, including relationship-table statements."""
        if session is self.version_session:
            return
        self._checked = set()
        if not self.capture_if_needed(session):
            self.operations = Operations()
            self.pending_statements.clear()
            return
        if self.current_transaction is not None:
            self._ensure_version_session(session)
        super().process_after_flush(session)
