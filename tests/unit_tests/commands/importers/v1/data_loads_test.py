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
"""Deferred data loads are reported like loads that run during the import."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.commands.dataset.exceptions import DatasetForbiddenDataURI
from superset.commands.importers.v1.data_loads import (
    defer_data_load,
    deferred_data_loads,
)
from superset.commands.importers.v1.errors import (
    import_error_context,
    ImportAssetError,
)
from superset.databases.error_provenance import mark_database_engine_error
from superset.models.core import Database

DATABASE_UUID = "b8a1ccd3-779d-4ab7-8ad8-9ab119d7fe89"


def _database_config(name: str = "warehouse") -> dict[str, Any]:
    return {
        "database_name": name,
        "sqlalchemy_uri": f"postgresql://user@{name}/db",
        "uuid": DATABASE_UUID,
    }


def _engine_error() -> OperationalError:
    """An error raised by a Database connection's engine, which marks it."""
    error = OperationalError(None, None, Exception("hidden-driver-text"))
    mark_database_engine_error(SimpleNamespace(sqlalchemy_exception=error))
    return error


def _import_files(
    *files: tuple[str, dict[str, Any] | None, Callable[[], None]],
    undo: Callable[[], None] | None = None,
) -> None:
    """
    Import a bundle: defer one data load per file, each inside that file's
    error context, and run them once every file is imported.
    """
    with import_error_context("dataset bundle"), deferred_data_loads():
        for file_name, database_config, load in files:
            with import_error_context(file_name, database_config):
                defer_data_load(load, undo)


def test_failed_deferred_load_names_its_file_and_database() -> None:
    """
    A deferred load that fails is reported by the error context it was
    deferred in: the message names that file and database, and a database
    error is a 400 with connection text.
    """
    error = _engine_error()
    first = Mock()
    config = _database_config()
    del config["uuid"]

    with pytest.raises(ImportAssetError) as excinfo:
        _import_files(
            ("datasets/first.yaml", config, first),
            ("datasets/second.yaml", config, Mock(side_effect=error)),
        )

    first.assert_called_once()
    assert excinfo.value.__cause__ is error
    assert excinfo.value.status == 400
    assert 'datasets/second.yaml (database "warehouse")' in excinfo.value.message
    assert "A database operation failed." in excinfo.value.message
    assert "Reference: " in excinfo.value.message
    assert "datasets/first.yaml" not in excinfo.value.message
    assert "dataset bundle" not in excinfo.value.message
    assert "hidden-driver-text" not in excinfo.value.message


def test_failed_deferred_load_is_undone_after_it_is_reported() -> None:
    """The loads already run, and the failed one, are still undone."""
    undo = Mock()

    with pytest.raises(ImportAssetError):
        _import_files(
            ("datasets/first.yaml", None, Mock()),
            ("datasets/second.yaml", None, Mock(side_effect=ValueError("boom"))),
            undo=undo,
        )

    assert undo.call_count == 2


def test_deferred_load_keeps_its_own_command_error() -> None:
    """
    A deferred load's own command error, such as a refused data URI, reaches
    the caller unchanged, as it does during the import step.
    """
    error = DatasetForbiddenDataURI()

    with pytest.raises(DatasetForbiddenDataURI) as excinfo:
        _import_files(("datasets/first.yaml", None, Mock(side_effect=error)))

    assert excinfo.value is error


def test_deferred_load_outside_an_error_context_raises_unchanged() -> None:
    """A load deferred with no error context open keeps its own error."""
    error = ValueError("boom")

    with pytest.raises(ValueError, match="boom") as excinfo:
        with deferred_data_loads():
            defer_data_load(Mock(side_effect=error))

    assert excinfo.value is error


def test_error_context_does_not_outlive_its_block() -> None:
    """A load deferred after an error context closes isn't reported by it."""
    error = ValueError("boom")

    def defer_after_the_file() -> None:
        with deferred_data_loads():
            with import_error_context("datasets/first.yaml"):
                pass
            defer_data_load(Mock(side_effect=error))

    with pytest.raises(ValueError, match="boom") as excinfo:
        defer_after_the_file()

    assert excinfo.value is error


def test_failed_deferred_load_uses_the_connection_resolved_when_deferred(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The stored connection is looked up once, when the file's error context
    opens. A load that fails later is reported with that name and makes no
    further lookup, so it doesn't depend on the session's state by then.
    """
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    db.session.add(
        Database(
            database_name="stored name",
            sqlalchemy_uri="postgresql://user@stored/db",
            uuid=DATABASE_UUID,
        )
    )
    db.session.flush()
    can_access_database = mocker.patch.object(
        security_manager, "can_access_database", return_value=True
    )
    error = _engine_error()
    lookups: list[int] = []

    def fail() -> None:
        lookups.append(can_access_database.call_count)
        mocker.patch.object(
            db.session, "query", side_effect=AssertionError("no lookup expected")
        )
        raise error

    with pytest.raises(ImportAssetError) as excinfo:
        _import_files(("datasets/table.yaml", _database_config("bundle name"), fail))

    assert lookups == [1]
    assert can_access_database.call_count == 1
    assert excinfo.value.status == 400
    assert 'datasets/table.yaml (database "stored name")' in excinfo.value.message


def test_failed_deferred_load_keeps_bundle_name_for_inaccessible_connection(
    mocker: MockerFixture, session: Session
) -> None:
    """
    When the caller can't access the matched connection, a failed deferred
    load is described with the bundle's own database name, as during the
    import step.
    """
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    db.session.add(
        Database(
            database_name="stored name",
            sqlalchemy_uri="postgresql://user@stored/db",
            uuid=DATABASE_UUID,
        )
    )
    db.session.flush()
    mocker.patch.object(security_manager, "can_access_database", return_value=False)

    with pytest.raises(ImportAssetError) as excinfo:
        _import_files(
            (
                "datasets/table.yaml",
                _database_config("bundle name"),
                Mock(side_effect=_engine_error()),
            )
        )

    assert excinfo.value.status == 400
    assert 'datasets/table.yaml (database "bundle name")' in excinfo.value.message
    assert "stored name" not in excinfo.value.message
