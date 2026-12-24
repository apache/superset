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

"""
SIP-99C (#47688): ``validate()`` must not mutate command state.

Each database command used to load its model (and, for some, extra resolved
values) onto ``self`` inside ``validate()``, so ``run()`` depended on
``validate()`` having run first. ``validate()`` now delegates to a helper that
returns what it loads, and ``run()`` calls that helper directly. These tests
pin the invariant: calling ``validate()`` on a passing path leaves the
instance ``__dict__`` unchanged.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session


def test_delete_validate_is_stateless(
    app_context: None, session: Session, mocker: MockerFixture
) -> None:
    from superset import db
    from superset.commands.database.delete import DeleteDatabaseCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.database import DatabaseDAO
    from superset.daos.report import ReportScheduleDAO
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="stateless_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    mocker.patch.object(DatabaseDAO, "find_by_id", return_value=database)
    mocker.patch.object(ReportScheduleDAO, "find_by_database_id", return_value=[])

    command = DeleteDatabaseCommand(database.id)
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    assert "_model" not in command.__dict__


def test_encrypted_extra_hints_validate_is_stateless(
    app_context: None, mocker: MockerFixture
) -> None:
    from superset.commands.database.encrypted_extra_hints import (
        GetEncryptedExtraHintsCommand,
    )

    mocker.patch(
        "superset.commands.database.encrypted_extra_hints.DatabaseDAO.find_by_id",
        return_value=MagicMock(),
    )
    command = GetEncryptedExtraHintsCommand(1)
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    assert "_model" not in command.__dict__


def test_validate_sql_validate_is_stateless(
    app_context: None, mocker: MockerFixture
) -> None:
    from superset.commands.database.validate_sql import ValidateSQLCommand

    model = MagicMock()
    model.db_engine_spec.engine = "postgresql"
    mocker.patch(
        "superset.commands.database.validate_sql.DatabaseDAO.find_by_id",
        return_value=model,
    )
    mocker.patch.dict(
        "superset.commands.database.validate_sql.app.config",
        {"SQL_VALIDATORS_BY_ENGINE": {"postgresql": "PostgreSQLValidator"}},
    )
    mocker.patch(
        "superset.commands.database.validate_sql.get_validator_by_name",
        return_value=MagicMock(),
    )

    command = ValidateSQLCommand(1, {"sql": "SELECT 1"})
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    assert "_model" not in command.__dict__
    assert "_validator" not in command.__dict__


def test_tables_validate_is_stateless(app_context: None, mocker: MockerFixture) -> None:
    from superset.commands.database.tables import TablesDatabaseCommand

    mocker.patch(
        "superset.commands.database.tables.DatabaseDAO.find_by_id",
        return_value=MagicMock(),
    )
    # schema_name=None short-circuits the schema access check, so validate()
    # only resolves the catalog/schema (into locals) without touching self.
    command = TablesDatabaseCommand(1, "catalog1", None, False)
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    assert "_model" not in command.__dict__


def test_oauth2_store_validate_is_stateless(
    app_context: None, mocker: MockerFixture
) -> None:
    from superset.commands.database.oauth2 import OAuth2StoreTokenCommand
    from superset.extensions import security_manager

    mocker.patch(
        "superset.commands.database.oauth2.decode_oauth2_state",
        return_value={"user_id": 1, "database_id": 1, "tab_id": "t"},
    )
    mocker.patch("superset.commands.database.oauth2.get_user_id", return_value=1)
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    mocker.patch(
        "superset.commands.database.oauth2.DatabaseUserOAuth2TokensDAO.get_database",
        return_value=MagicMock(),
    )

    command = OAuth2StoreTokenCommand({"state": "encoded"})  # type: ignore[arg-type]
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    assert "_state" not in command.__dict__
    assert "_database" not in command.__dict__


def test_oauth2_delete_validate_is_stateless(
    app_context: None, mocker: MockerFixture
) -> None:
    from superset.commands.database.oauth2 import OAuth2DeleteTokensCommand

    mocker.patch(
        "superset.commands.database.oauth2.DatabaseDAO.find_by_id",
        return_value=MagicMock(),
    )
    mocker.patch(
        "superset.commands.database.oauth2.DatabaseUserOAuth2TokensDAO"
        ".find_by_database_and_ids",
        return_value=[MagicMock()],
    )

    command = OAuth2DeleteTokensCommand(1, token_ids=[7])
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    assert "_database" not in command.__dict__
    assert "_tokens" not in command.__dict__


def test_sync_permissions_validate_is_stateless(
    app_context: None, mocker: MockerFixture
) -> None:
    from superset.commands.database.sync_permissions import SyncPermissionsCommand
    from superset.extensions import security_manager

    db_connection = MagicMock()
    mocker.patch.object(
        security_manager, "get_user_by_username", return_value=MagicMock(id=101)
    )
    mocker.patch("superset.commands.database.sync_permissions.ping", return_value=True)

    command = SyncPermissionsCommand(1, "admin", db_connection=db_connection)
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    # the resolved user id is returned, never stashed
    assert "_user_id" not in command.__dict__


def test_sync_permissions_validate_is_stateless_without_injected_connection(
    app_context: None, mocker: MockerFixture
) -> None:
    # The dedicated endpoint (and the update command) build this command
    # without a db_connection, so validate() must resolve it into a local and
    # leave self untouched, rather than caching it onto self via the
    # db_connection property.
    from superset.commands.database.sync_permissions import SyncPermissionsCommand
    from superset.extensions import security_manager

    mocker.patch(
        "superset.commands.database.sync_permissions.DatabaseDAO.find_by_id",
        return_value=MagicMock(),
    )
    mocker.patch.object(
        security_manager, "get_user_by_username", return_value=MagicMock(id=101)
    )
    mocker.patch("superset.commands.database.sync_permissions.ping", return_value=True)

    command = SyncPermissionsCommand(1, "admin")
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    # the connection is resolved into a local, not cached onto self
    assert command._db_connection is None
    assert "_user_id" not in command.__dict__


def test_upload_validate_is_stateless(app_context: None, mocker: MockerFixture) -> None:
    from superset.commands.database.uploaders.base import UploadCommand

    model = MagicMock()
    model.db_engine_spec.supports_file_upload = True
    model.get_default_catalog.return_value = None
    model.get_default_schema.return_value = None
    mocker.patch(
        "superset.commands.database.uploaders.base.DatabaseDAO.find_by_id",
        return_value=model,
    )
    mocker.patch(
        "superset.commands.database.uploaders.base.schema_allows_file_upload",
        return_value=True,
    )

    command = UploadCommand(
        model_id=1, table_name="t", file=None, schema="s", reader=MagicMock()
    )
    before = dict(command.__dict__)
    command.validate()
    assert command.__dict__ == before
    assert "_model" not in command.__dict__


def test_tables_validate_resolves_default_catalog_without_mutation(
    app_context: None, mocker: MockerFixture
) -> None:
    # The stateless test above passes catalog_name="catalog1", so resolution is
    # a no-op and a write-back onto self._catalog_name would not change
    # __dict__. Here catalog_name=None forces validate() to resolve the model's
    # default catalog to a different value, so that regression would fail this.
    from superset.commands.database.tables import TablesDatabaseCommand
    from superset.extensions import security_manager

    model = MagicMock()
    model.get_default_catalog.return_value = "default_cat"
    model.db_engine_spec.supports_schemas = True
    model.get_all_schema_names.return_value = {"myschema"}
    mocker.patch(
        "superset.commands.database.tables.DatabaseDAO.find_by_id",
        return_value=model,
    )
    accessible = mocker.patch.object(
        security_manager, "get_schemas_accessible_by_user", return_value={"myschema"}
    )

    command = TablesDatabaseCommand(1, None, "myschema", False)
    before = dict(command.__dict__)
    command.validate()

    assert command.__dict__ == before
    assert "_model" not in command.__dict__
    # the resolved default catalog reaches the collaborator, not the input None
    accessible.assert_called_once_with(model, "default_cat", {"myschema"})


def test_upload_validate_resolves_default_schema_without_mutation(
    app_context: None, mocker: MockerFixture
) -> None:
    # The stateless test above passes schema="s", so the default-schema branch
    # never runs and a write-back onto self._schema would not change __dict__.
    # Here schema=None forces validate() to resolve the default schema, so that
    # regression would fail this and _resolve_default_schema is exercised.
    from superset.commands.database.uploaders.base import UploadCommand

    model = MagicMock()
    model.db_engine_spec.supports_file_upload = True
    model.get_default_catalog.return_value = None
    model.get_default_schema.return_value = "public"
    mocker.patch(
        "superset.commands.database.uploaders.base.DatabaseDAO.find_by_id",
        return_value=model,
    )
    allows = mocker.patch(
        "superset.commands.database.uploaders.base.schema_allows_file_upload",
        return_value=True,
    )

    command = UploadCommand(
        model_id=1, table_name="t", file=None, schema=None, reader=MagicMock()
    )
    before = dict(command.__dict__)
    command.validate()

    assert command.__dict__ == before
    assert "_model" not in command.__dict__
    # the resolved default schema flows to the collaborator with engine_resolved
    allows.assert_called_once_with(model, "public", engine_resolved=True)
