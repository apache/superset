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
"""Unit tests for the version-restore concurrency lock.

``BaseRestoreVersionCommand._do_restore`` re-reads the live entity with a
locking ``populate_existing`` query (``... FOR UPDATE WHERE id = ? AND
deleted_at IS NULL``) before reverting. The wiring asserted here — the
``with_for_update`` lock and the ``one_or_none`` miss → ``not_found_exc`` — is
what makes the concurrent-write, hard-delete, and soft-delete races safe; the
real-DB behaviour is exercised in the chart integration suite.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import call, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy_continuum import version_class

from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.commands.dashboard.restore_version import RestoreDashboardVersionCommand
from superset.commands.dataset.restore_version import RestoreDatasetVersionCommand
from superset.commands.version_restore import BaseRestoreVersionCommand

_COMMAND_CLASSES = [
    RestoreChartVersionCommand,
    RestoreDashboardVersionCommand,
    RestoreDatasetVersionCommand,
]


def _self_returning_query(
    mock_db: MagicMock, entity: MagicMock | None = None
) -> tuple[MagicMock, MagicMock]:
    """Wire ``db.session.query(...)`` so the ``populate_existing().filter_by()
    .with_for_update()`` chain returns the query object itself, and hand back
    that object so a test can set ``one_or_none`` and assert the calls.

    The base also fetches the target snapshot once through
    ``query(version_cls).filter(...).one_or_none()`` and hands it to the
    identity check and the engine. Give that snapshot the live entity's own
    identity so the check is a no-op here (the restore does not move the
    entity); the refusal itself is covered in
    test_base_restore_version_command. The snapshot is returned alongside
    the query so a test can assert it is what the engine received."""
    query = mock_db.session.query.return_value
    query.populate_existing.return_value = query
    query.enable_eagerloads.return_value = query
    query.filter_by.return_value = query
    query.with_for_update.return_value = query
    snapshot = MagicMock()
    snapshot.operation_type = 1
    if entity is not None:
        snapshot.slug = entity.slug
        snapshot.database_id = entity.database_id
        snapshot.catalog = entity.catalog
        snapshot.schema = entity.schema
        snapshot.table_name = entity.table_name
    query.filter.return_value.one_or_none.return_value = snapshot
    return query, snapshot


@pytest.mark.parametrize("command_cls", _COMMAND_CLASSES)
def test_do_restore_reads_the_entity_under_a_row_lock(
    command_cls: type[BaseRestoreVersionCommand], app_context: None
) -> None:
    """_do_restore re-reads the entity with a FOR UPDATE,
    populate_existing query before reverting — locking (serialises the revert)
    and reloading current committed state. Asserting with_for_update +
    populate_existing guards the MySQL-REPEATABLE-READ correctness."""
    entity = MagicMock()
    entity.id = 123
    cmd = command_cls(uuid4(), uuid4())

    with (
        patch.object(cmd, "validate", return_value=entity),
        patch("superset.commands.version_restore.db") as mock_db,
        patch(
            "superset.commands.version_restore.resolve_version",
            return_value=(0, 5),
        ),
        patch("superset.commands.version_restore.restore_version") as mock_restore,
    ):
        query, snapshot = _self_returning_query(mock_db, entity)
        query.one_or_none.return_value = entity
        result: Any = MagicMock()
        mock_restore.return_value = result
        assert cmd._do_restore() is result

    # Two queries: the locking read of the live row, then the single
    # snapshot fetch whose row is shared by the identity check and the
    # restore engine (neither re-queries it).
    assert mock_db.session.query.call_args_list == [
        call(cmd.model_cls),
        call(version_class(cmd.model_cls)),
    ]
    query.filter.assert_called_once()
    query.filter.return_value.one_or_none.assert_called_once_with()
    mock_restore.assert_called_once_with(
        cmd.model_cls, cmd._uuid, 5, entity=entity, target_version=snapshot
    )
    query.populate_existing.assert_called_once_with()
    # Eager loaders MUST be disabled before FOR UPDATE: a ``lazy="subquery"``
    # relationship (e.g. Slice.table) otherwise emits ``SELECT DISTINCT …
    # FOR UPDATE``, which Postgres rejects. This guards that regression (the
    # real SQL only compiles that way at execution against Postgres, so the
    # integration suite is the behavioural guard; this pins the call site).
    query.enable_eagerloads.assert_called_once_with(False)
    # The active-row predicate (deleted_at IS NULL) is what makes a concurrent
    # *soft* delete read as absent, and the uuid pin is what makes a hard
    # delete + integer-id REUSE read as absent (404) instead of locking the
    # stranger and failing restore_version's uuid check (500) — assert both
    # are part of the locking filter.
    query.filter_by.assert_called_once_with(
        id=entity.id, uuid=cmd._uuid, deleted_at=None
    )
    query.with_for_update.assert_called_once_with()
    query.one_or_none.assert_called_once_with()


def test_do_restore_reads_before_resolving_and_reverting(app_context: None) -> None:
    """The locking read must run after validate() and before the version is
    resolved and reverted — pins the full order validate → read → resolve →
    revert."""
    entity = MagicMock()
    entity.id = 7
    cmd = RestoreChartVersionCommand(uuid4(), uuid4())
    calls: list[str] = []

    def _validate() -> MagicMock:
        calls.append("validate")
        return entity

    def _read() -> MagicMock:
        calls.append("read")
        return entity

    def _resolve(*_args: Any, **_kwargs: Any) -> tuple[int, int]:
        calls.append("resolve")
        return (0, 5)

    def _restore(*_args: Any, **_kwargs: Any) -> Any:
        calls.append("restore")
        return MagicMock()

    with (
        patch.object(cmd, "validate", side_effect=_validate),
        patch("superset.commands.version_restore.db") as mock_db,
        patch(
            "superset.commands.version_restore.resolve_version",
            side_effect=_resolve,
        ),
        patch(
            "superset.commands.version_restore.restore_version",
            side_effect=_restore,
        ),
    ):
        query, _snapshot = _self_returning_query(mock_db, entity)
        query.one_or_none.side_effect = _read
        cmd._do_restore()

    assert calls == ["validate", "read", "resolve", "restore"], calls


def test_do_restore_maps_missing_row_to_not_found(app_context: None) -> None:
    """When the locking query finds no active row — the entity was hard-deleted
    or soft-deleted and committed between validate() and the lock — _do_restore
    raises the command's not_found_exc (HTTP 404), not the transaction
    wrapper's 422. The query's ``deleted_at IS NULL`` predicate makes a
    soft-deleted row read as absent too."""
    entity = MagicMock()
    entity.id = 5
    cmd = RestoreChartVersionCommand(uuid4(), uuid4())

    with (
        patch.object(cmd, "validate", return_value=entity),
        patch("superset.commands.version_restore.db") as mock_db,
    ):
        query, _snapshot = _self_returning_query(mock_db, entity)
        query.one_or_none.return_value = None
        with pytest.raises(cmd.not_found_exc):
            cmd._do_restore()


@pytest.mark.parametrize("command_cls", _COMMAND_CLASSES)
def test_do_restore_maps_missing_snapshot_to_not_found(
    command_cls: type[BaseRestoreVersionCommand], app_context: None
) -> None:
    """When the snapshot fetch finds no row — it was pruned between
    ``resolve_version`` matching it and this fetch — _do_restore raises
    not_found_exc instead of skipping the identity check and handing the
    engine a missing target. The engine must not be called at all."""
    entity = MagicMock()
    entity.id = 123
    cmd = command_cls(uuid4(), uuid4())

    with (
        patch.object(cmd, "validate", return_value=entity),
        patch("superset.commands.version_restore.db") as mock_db,
        patch(
            "superset.commands.version_restore.resolve_version",
            return_value=(0, 5),
        ),
        patch("superset.commands.version_restore.restore_version") as mock_restore,
        patch.object(cmd, "_validate_snapshot") as mock_validate_snapshot,
    ):
        query, _snapshot = _self_returning_query(mock_db, entity)
        query.one_or_none.return_value = entity
        query.filter.return_value.one_or_none.return_value = None
        with pytest.raises(cmd.not_found_exc):
            cmd._do_restore()

    mock_validate_snapshot.assert_not_called()
    mock_restore.assert_not_called()


@pytest.mark.parametrize("command_cls", _COMMAND_CLASSES)
def test_do_restore_pins_snapshot_fetch_to_entity_uuid(
    command_cls: type[BaseRestoreVersionCommand], app_context: None
) -> None:
    """The snapshot fetch is pinned to ``(id, uuid, transaction_id)``.

    The integer id alone is not enough: a hard delete frees it, so a
    predecessor's version row at the same transaction could otherwise be
    handed to the identity check and the engine. Assert the actual filter
    predicates, not just that ``filter`` was called.
    """
    entity = MagicMock()
    entity.id = 123
    cmd = command_cls(uuid4(), uuid4())

    with (
        patch.object(cmd, "validate", return_value=entity),
        patch("superset.commands.version_restore.db") as mock_db,
        patch(
            "superset.commands.version_restore.resolve_version",
            return_value=(0, 5),
        ),
        patch("superset.commands.version_restore.restore_version") as mock_restore,
    ):
        query, _snapshot = _self_returning_query(mock_db, entity)
        query.one_or_none.return_value = entity
        mock_restore.return_value = MagicMock()
        cmd._do_restore()

    ver_cls = version_class(cmd.model_cls)
    query.filter.assert_called_once()
    predicates = query.filter.call_args.args
    assert len(predicates) == 3
    assert predicates[0].compare(ver_cls.id == entity.id)
    assert predicates[1].compare(ver_cls.uuid == cmd._uuid)
    assert predicates[2].compare(ver_cls.transaction_id == 5)
