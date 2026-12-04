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
from sqlalchemy_continuum import version_class, versioning_manager
from sqlalchemy_continuum.operation import Operation, Operations
from sqlalchemy_continuum.unit_of_work import UnitOfWork
from sqlalchemy_continuum.utils import is_versioned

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


def _lock_key(target: Any) -> tuple[str, tuple[Any, ...]]:
    """Order row locks by table, then primary key, so writers cannot cycle."""
    state: Any = sa.inspect(target)
    return (state.mapper.local_table.name, tuple(state.identity))


def _changed_versioned_rows(session: Session) -> list[Any]:
    """Persistent versioned objects this flush will update or delete."""
    return sorted(
        (
            obj
            for obj in chain(session.dirty, session.deleted)
            if is_versioned(obj) and sa.inspect(obj).identity is not None
        ),
        key=_lock_key,
    )


def lock_statement(mapper: Any, identities: list[tuple[Any, ...]]) -> sa.Select[Any]:
    """Lock rows by primary key in key order, without blocking FK checks.

    ``key_share`` renders ``FOR NO KEY UPDATE`` on PostgreSQL, which does not
    conflict with the ``FOR KEY SHARE`` lock a foreign-key check takes when
    another transaction inserts a membership row. MySQL renders ``FOR
    UPDATE``; SQLite renders nothing.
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
        .with_for_update(key_share=True)
    )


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
        if self.is_modified(session):
            self._lock_changed_rows(session)
        if self.version_session is None and self.is_modified(session):
            self._ensure_version_session(session)
        super().process_before_flush(session)

    def _lock_changed_rows(self, session: Session) -> None:
        """Serialize writers of each versioned row before its version is ordered.

        Taking the row locks before Continuum allocates this transaction's id
        makes id order follow write order: a concurrent save of the same row
        waits here, then allocates a later id. PostgreSQL uses ``FOR NO KEY
        UPDATE``, which a foreign-key check from a membership insert does not
        block on; MySQL uses ``FOR UPDATE``; SQLite already serializes writers
        and renders no lock clause.

        A row first changed after this transaction's id exists cannot be
        ordered by the lock, so its newest version is checked instead.
        """
        targets: list[Any] = _changed_versioned_rows(session)
        if not targets:
            return
        connection: Connection = session.connection()
        by_table: dict[Any, list[Any]] = defaultdict(list)
        for target in targets:
            by_table[sa.inspect(target).mapper].append(target)
        for mapper in sorted(by_table, key=lambda item: item.local_table.name):
            identities: list[tuple[Any, ...]] = [
                tuple(sa.inspect(target).identity) for target in by_table[mapper]
            ]
            connection.execute(lock_statement(mapper, identities)).all()
        if self.current_transaction is not None:
            self._refuse_newer_versions(connection, targets)

    def _refuse_newer_versions(
        self, connection: Connection, targets: list[Any]
    ) -> None:
        """Fail closed when another save versioned a row after our id."""
        own_id: Any = self.current_transaction.id
        for target in targets:
            version_table: Any = version_class(type(target)).__table__
            tx_column: str = versioning_manager.option(
                target, "transaction_column_name"
            )
            mapper: Any = sa.inspect(target).mapper
            newest: Any = connection.execute(
                sa.select(sa.func.max(version_table.c[tx_column])).where(
                    # A baseline row (INSERT) minted later in this same
                    # transaction records the pre-existing state, not a
                    # concurrent save; a concurrent save always leaves an
                    # UPDATE or DELETE row.
                    version_table.c.operation_type != Operation.INSERT,
                    *(
                        version_table.c[column.key] == value
                        for column, value in zip(
                            mapper.primary_key,
                            sa.inspect(target).identity,
                            strict=True,
                        )
                    ),
                )
            ).scalar()
            if newest is not None and newest > own_id:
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
        row: dict[str, Any] | None = written_row(parent_obj, session.connection())
        if row is None:
            return
        key: str
        value: Any
        for key, value in row.items():
            setattr(version_obj, key, value)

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
        self.release_version_session()
        self.current_transaction = checkpoint.transaction if checkpoint else None
        self.operations = checkpoint.operations if checkpoint else Operations()
        self.version_objs = checkpoint.version_objs if checkpoint else {}
        self.pending_statements = checkpoint.pending_statements if checkpoint else []

    def process_after_flush(self, session: Session) -> None:
        """Discard denied operations, including relationship-table statements."""
        if session is self.version_session:
            return
        if not self.capture_if_needed(session):
            self.operations = Operations()
            self.pending_statements.clear()
            return
        if self.current_transaction is not None:
            self._ensure_version_session(session)
        super().process_after_flush(session)
