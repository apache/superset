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
"""Unit tests for ``BaseRestoreVersionCommand.validate`` (version restore).

Exercises the shared ``validate()`` through each of the three concrete
commands so the contract is pinned against the real subclasses (and their real
``forbidden_exc`` types), guarding against a subclass overriding it. This is
the *version* restore command (revert to a past version), distinct from the
soft-delete recovery command covered in ``test_base_restore_command.py``. The
real-model / real-endpoint 403 is exercised end-to-end in the per-entity
``version_restore_tests.py`` integration suites (e.g.
``tests/integration_tests/charts/version_restore_tests.py``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.commands.dashboard.restore_version import RestoreDashboardVersionCommand
from superset.commands.dataset.restore_version import RestoreDatasetVersionCommand
from superset.commands.version_restore import BaseRestoreVersionCommand
from tests.fixtures.time_range_policy import patch_limits_flag, span_policy

_COMMAND_CLASSES = [
    RestoreChartVersionCommand,
    RestoreDashboardVersionCommand,
    RestoreDatasetVersionCommand,
]


@contextmanager
def _validate_context(entity: MagicMock) -> Iterator[None]:
    """Patch the base command's collaborators so ``validate()`` reaches the
    is_managed_externally guard: capture is on, the entity is found, and the
    editorship check passes. What varies between tests is only the entity's
    ``is_managed_externally`` value.
    """
    with (
        patch("superset.commands.version_restore.capture_enabled", return_value=True),
        patch(
            "superset.commands.version_restore.find_active_by_uuid",
            return_value=entity,
        ),
        patch("superset.commands.version_restore.security_manager") as mock_sec,
        # The chart/dataset commands re-run the create/update data-access check
        # on the restored snapshot, resolving its data source first. That hook
        # is not what these base-command tests exercise (and the MagicMock
        # entity has no resolvable version), so stub its resolution to a no-op.
        patch.object(
            BaseRestoreVersionCommand, "_resolve_target_version", return_value=None
        ),
    ):
        mock_sec.raise_for_editorship = MagicMock(return_value=None)
        yield


@pytest.mark.parametrize("command_cls", _COMMAND_CLASSES)
def test_validate_refuses_externally_managed_entity(
    command_cls: type[BaseRestoreVersionCommand], app_context: None
) -> None:
    """Version restore is withheld server-side from externally
    managed entities — an otherwise-authorized editor must not be able to
    bypass the browser gate by calling the endpoint directly. Each concrete
    command raises its own ``forbidden_exc`` (mapped to HTTP 403)."""
    entity = MagicMock()
    entity.is_managed_externally = True
    cmd = command_cls(uuid4(), uuid4())

    with _validate_context(entity):
        with pytest.raises(command_cls.forbidden_exc):
            cmd.validate()


@pytest.mark.parametrize("command_cls", _COMMAND_CLASSES)
def test_validate_returns_entity_when_not_managed_externally(
    command_cls: type[BaseRestoreVersionCommand], app_context: None
) -> None:
    """The reverted-fix control: an editable, non-externally-managed entity
    passes validation and is returned to ``run()``. Removing the guard would
    make the refusal test above pass here too, so this pins that the guard is
    what rejects the managed case."""
    entity = MagicMock()
    entity.is_managed_externally = False
    cmd = command_cls(uuid4(), uuid4())

    with _validate_context(entity):
        assert cmd.validate() is entity


@contextmanager
def _restore_context(entity: MagicMock) -> Iterator[None]:
    """Supply the validated entity through the locking read as well.

    Keep the transaction/error wrapper real so these tests exercise exception
    translation from the restore engine, not a database binding failure.
    Lock ordering and predicates are covered in test_restore_version_concurrency.
    """
    query: MagicMock = MagicMock()
    query.populate_existing.return_value = query
    query.enable_eagerloads.return_value = query
    query.filter_by.return_value = query
    query.with_for_update.return_value = query
    query.one_or_none.return_value = entity
    # The base fetches the target snapshot once through
    # filter(...).one_or_none() and hands it to the identity check and
    # the engine. Give it the live entity's own identity so the check
    # is a no-op here (the restore does not move the entity); the
    # refusal itself is covered by the dedicated tests below.
    snapshot = MagicMock()
    snapshot.operation_type = 1
    snapshot.slug = entity.slug
    snapshot.database_id = entity.database_id
    snapshot.catalog = entity.catalog
    snapshot.schema = entity.schema
    snapshot.table_name = entity.table_name
    query.filter.return_value.one_or_none.return_value = snapshot
    entity._snapshot = snapshot
    with (
        _validate_context(entity),
        patch("superset.commands.version_restore.db.session.query", return_value=query),
    ):
        yield


@pytest.mark.parametrize("command_cls", _COMMAND_CLASSES)
def test_registry_lookup_error_maps_to_failed_exc(
    command_cls: type[BaseRestoreVersionCommand],
) -> None:
    """The engine's fail-closed registry LookupError maps to failed_exc.

    ``restore_version`` raises LookupError for a model missing from
    ``_RESTORE_RELATIONS``; without ``catches`` widened past the
    SQLAlchemyError default that surfaced as a raw 500 instead of the
    intended fail-closed 422.
    """
    entity: MagicMock = MagicMock(id=123, is_managed_externally=False)
    lookup: LookupError = LookupError("No restore relations registered for 'Widget'")
    cmd: BaseRestoreVersionCommand = command_cls(uuid4(), uuid4())
    restore: MagicMock
    excinfo: pytest.ExceptionInfo[Exception]
    with (
        _restore_context(entity),
        patch(
            "superset.commands.version_restore.resolve_version",
            return_value=(0, 123),
        ),
        patch(
            "superset.commands.version_restore.restore_version",
            side_effect=lookup,
        ) as restore,
    ):
        with pytest.raises(command_cls.failed_exc) as excinfo:
            cmd.run()

    assert excinfo.value.__cause__ is lookup
    restore.assert_called_once_with(
        cmd.model_cls, cmd._uuid, 123, entity=entity, target_version=entity._snapshot
    )


@pytest.mark.parametrize("command_cls", _COMMAND_CLASSES)
def test_other_exceptions_still_pass_through_untranslated(
    command_cls: type[BaseRestoreVersionCommand],
) -> None:
    """The catches tuple stays narrow: an arbitrary non-SQLAlchemy error
    propagates as itself — the endpoint maps such types explicitly."""
    entity: MagicMock = MagicMock(id=123, is_managed_externally=False)
    error: RuntimeError = RuntimeError("boom")
    cmd: BaseRestoreVersionCommand = command_cls(uuid4(), uuid4())
    restore: MagicMock
    excinfo: pytest.ExceptionInfo[RuntimeError]
    with (
        _restore_context(entity),
        patch(
            "superset.commands.version_restore.resolve_version",
            return_value=(0, 123),
        ),
        patch(
            "superset.commands.version_restore.restore_version",
            side_effect=error,
        ) as restore,
    ):
        with pytest.raises(RuntimeError) as excinfo:
            cmd.run()

    assert excinfo.value is error
    restore.assert_called_once_with(
        cmd.model_cls, cmd._uuid, 123, entity=entity, target_version=entity._snapshot
    )


_LIMITS_GLOBAL = span_policy(12)
_LIMITS_COLUMNS = {
    RestoreDashboardVersionCommand: "json_metadata",
    RestoreDatasetVersionCommand: "extra",
}


def _limits_text(quantity: int) -> str:
    from superset.utils import json

    return json.dumps(
        {
            "time_range_limits": {
                **_LIMITS_GLOBAL,
                "max_span": {"quantity": quantity, "time_grain": "P1W"},
            }
        }
    )


@contextmanager
def _limits_on() -> Iterator[None]:
    from flask import current_app

    with (
        patch_limits_flag(),
        patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": _LIMITS_GLOBAL}),
    ):
        yield


def _restore_to(
    command_cls: type[BaseRestoreVersionCommand], live: str, restored: str
) -> MagicMock:
    """Run the restore command on an entity whose limits column holds
    ``live`` under the lock and ``restored`` after the revert."""
    column = _LIMITS_COLUMNS[command_cls]
    entity = MagicMock(id=123, is_managed_externally=False)
    setattr(entity, column, live)

    def revert(*args: object, **kwargs: object) -> MagicMock:
        setattr(entity, column, restored)
        return MagicMock(entity=entity, skipped_slice_ids=[])

    with (
        _restore_context(entity),
        patch(
            "superset.commands.version_restore.resolve_version",
            return_value=(0, 123),
        ),
        patch("superset.commands.version_restore.restore_version", side_effect=revert),
    ):
        command_cls(uuid4(), uuid4()).run()
    return entity


@pytest.mark.parametrize("command_cls", list(_LIMITS_COLUMNS))
def test_restore_of_looser_time_range_limits_is_refused(
    command_cls: type[BaseRestoreVersionCommand], app_context: None
) -> None:
    from superset.commands.exceptions import TimeRangeLimitsRestoreError

    with _limits_on():
        with pytest.raises(TimeRangeLimitsRestoreError) as excinfo:
            _restore_to(command_cls, _limits_text(9), _limits_text(13))

    prefix = f"{_LIMITS_COLUMNS[command_cls]}.time_range_limits"
    assert list(excinfo.value.normalized_messages()) == [f"{prefix}.max_span.quantity"]


@pytest.mark.parametrize("command_cls", list(_LIMITS_COLUMNS))
def test_restore_keeping_the_live_time_range_limits_is_accepted(
    command_cls: type[BaseRestoreVersionCommand], app_context: None
) -> None:
    with _limits_on():
        _restore_to(command_cls, _limits_text(13), _limits_text(13))
        _restore_to(command_cls, _limits_text(13), _limits_text(9))


@pytest.mark.parametrize(
    "command_cls, accepted",
    [(RestoreDashboardVersionCommand, True), (RestoreDatasetVersionCommand, False)],
    ids=["dashboard", "dataset"],
)
def test_restore_keeping_a_live_rule_whose_unit_is_denylisted_since(
    command_cls: type[BaseRestoreVersionCommand], accepted: bool, app_context: None
) -> None:
    from flask import current_app

    from superset.commands.exceptions import TimeRangeLimitsRestoreError
    from superset.utils import json

    daily = json.dumps(
        {
            "time_range_limits": {
                **_LIMITS_GLOBAL,
                "max_span": {"quantity": 30, "time_grain": "P1D"},
            }
        }
    )
    with (
        _limits_on(),
        patch.dict(current_app.config, {"TIME_GRAIN_DENYLIST": ["P1D"]}),
    ):
        if accepted:
            _restore_to(command_cls, daily, daily)
        else:
            with pytest.raises(TimeRangeLimitsRestoreError):
                _restore_to(command_cls, daily, daily)


@pytest.mark.parametrize("command_cls", list(_LIMITS_COLUMNS))
def test_restore_checks_no_time_range_limits_while_the_flag_is_off(
    command_cls: type[BaseRestoreVersionCommand], app_context: None
) -> None:
    _restore_to(command_cls, _limits_text(9), _limits_text(13))


@pytest.mark.parametrize(
    "command_cls, module, dao_name, dao_method, claimed, message_fragment",
    [
        (
            RestoreDashboardVersionCommand,
            "superset.commands.dashboard.restore_version",
            "DashboardDAO",
            "validate_update_slug_uniqueness",
            False,
            "slug 'claimed-slug' is already in use",
        ),
        (
            RestoreDatasetVersionCommand,
            "superset.commands.dataset.restore_version",
            "DatasetDAO",
            "validate_update_uniqueness",
            False,
            "table 'claimed_table' is already in use",
        ),
    ],
    ids=["dashboard", "dataset"],
)
def test_validate_snapshot_refuses_claimed_identity(
    command_cls: type[BaseRestoreVersionCommand],
    module: str,
    dao_name: str,
    dao_method: str,
    claimed: bool,
    message_fragment: str,
    app_context: None,
) -> None:
    """A snapshot whose identity another row has since claimed is refused
    with the command's conflict error — the check must actually run, not
    merely be skippable. The message names the claimed field and value, so
    the API response tells the user exactly what to rename."""
    snapshot = MagicMock()
    snapshot.slug = "claimed-slug"
    snapshot.database_id = 1
    snapshot.catalog = None
    snapshot.schema = None
    snapshot.table_name = "claimed_table"

    entity = MagicMock()
    entity.id = 1
    entity.slug = "live-slug"
    entity.database_id = 1
    entity.catalog = None
    entity.schema = None
    entity.table_name = "live_table"

    with (
        patch(f"{module}.db") as mock_db,
        patch(f"{module}.{dao_name}") as mock_dao,
    ):
        mock_db.session.get.return_value = MagicMock()
        getattr(mock_dao, dao_method).return_value = claimed

        with pytest.raises(command_cls.conflict_exc) as excinfo:
            command_cls(uuid4(), uuid4())._validate_snapshot(entity, snapshot)

        assert message_fragment in str(excinfo.value)
        getattr(mock_dao, dao_method).assert_called_once()


def test_identity_conflict_errors_without_a_value_keep_generic_message() -> None:
    """A missing slug/table name cannot be named in the message, so the
    conflict errors fall back to their generic wording instead of
    rendering ``None``."""
    from superset.commands.dashboard.exceptions import DashboardSlugConflictError
    from superset.commands.dataset.exceptions import (
        DatasetLogicalDuplicateError,
        DatasetVersionRestoreDuplicateError,
    )

    assert "slug is now used" in str(DashboardSlugConflictError())
    assert "slug is now used" in str(DashboardSlugConflictError(None))
    # The base error keeps its original active-only wording for the trash
    # restore; the version-restore subclass carries the archived-aware
    # wording, generic when no table name is known.
    assert "another active dataset" in str(DatasetLogicalDuplicateError())
    assert "archived dataset still holds" in str(DatasetVersionRestoreDuplicateError())
    assert "archived dataset still holds" in str(
        DatasetVersionRestoreDuplicateError(None)
    )
    assert isinstance(
        DatasetVersionRestoreDuplicateError("t"), DatasetLogicalDuplicateError
    )
    assert "None" not in str(DashboardSlugConflictError(None))
    assert "None" not in str(DatasetVersionRestoreDuplicateError(None))


@pytest.mark.parametrize(
    "command_cls, module, dao_name, dao_method",
    [
        (
            RestoreDashboardVersionCommand,
            "superset.commands.dashboard.restore_version",
            "DashboardDAO",
            "validate_update_slug_uniqueness",
        ),
        (
            RestoreDatasetVersionCommand,
            "superset.commands.dataset.restore_version",
            "DatasetDAO",
            "validate_update_uniqueness",
        ),
    ],
    ids=["dashboard", "dataset"],
)
def test_validate_snapshot_skips_identity_unchanged_restore(
    command_cls: type[BaseRestoreVersionCommand],
    module: str,
    dao_name: str,
    dao_method: str,
    app_context: None,
) -> None:
    """When the snapshot identity equals the live one the restore moves
    nothing, so it cannot reclaim anything: the probe is skipped even
    if a twin already shares the identity, keeping content-only
    reverts possible."""
    snapshot = MagicMock()
    snapshot.slug = "same-slug"
    snapshot.database_id = 1
    snapshot.catalog = None
    snapshot.schema = None
    snapshot.table_name = "same_table"

    entity = MagicMock()
    entity.id = 1
    entity.slug = "same-slug"
    entity.database_id = 1
    entity.catalog = None
    entity.schema = None
    entity.table_name = "same_table"

    with (
        patch(f"{module}.db") as mock_db,
        patch(f"{module}.{dao_name}") as mock_dao,
    ):
        mock_db.session.get.return_value = MagicMock()
        # The identity is claimed, so the check would refuse if it ran.
        getattr(mock_dao, dao_method).return_value = False

        command_cls(uuid4(), uuid4())._validate_snapshot(entity, snapshot)

        getattr(mock_dao, dao_method).assert_not_called()


@pytest.mark.parametrize(
    "command_cls", [RestoreDashboardVersionCommand, RestoreDatasetVersionCommand]
)
@pytest.mark.parametrize("operation_type, checked", [(1, True), (2, False)])
def test_run_checks_identity_except_for_delete_versions(
    command_cls: type[BaseRestoreVersionCommand],
    operation_type: int,
    checked: bool,
    app_context: None,
) -> None:
    """run() refuses a claimed identity, but a DELETE version stays not-found."""
    entity = MagicMock(is_managed_externally=False)
    cmd = command_cls(uuid4(), uuid4())
    assert command_cls.conflict_exc is not None
    expected = command_cls.conflict_exc if checked else command_cls.not_found_exc
    with (
        _restore_context(entity),
        patch(
            "superset.commands.version_restore.resolve_version", return_value=(0, 123)
        ),
        patch("superset.commands.version_restore.restore_version", return_value=None),
        patch.object(cmd, "_validate_snapshot", side_effect=command_cls.conflict_exc()),
    ):
        entity._snapshot.operation_type = operation_type
        with pytest.raises(expected):
            cmd.run()
