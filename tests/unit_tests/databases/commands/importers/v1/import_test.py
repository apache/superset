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
# pylint: disable=unused-argument, import-outside-toplevel, invalid-name

import copy
from typing import Any, TYPE_CHECKING
from uuid import UUID

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from superset.commands.exceptions import (
    ForbiddenError,
    ImportFailedError,
    ImportRefusedError,
)
from superset.constants import PASSWORD_MASK
from superset.utils import json
from tests.fixtures.time_range_policy import DEMO_GLOBAL, set_limits_flag
from tests.unit_tests.conftest import with_feature_flags

if TYPE_CHECKING:
    from superset.models.core import Database


def test_import_database(mocker: MockerFixture, session: Session) -> None:
    """
    Test importing a database.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    database = import_database(config)
    assert database.database_name == "imported_database"
    assert database.sqlalchemy_uri == "postgresql://user:XXXXXXXXXX@host1"
    assert database.password == "pass"  # noqa: S105
    assert database.cache_timeout is None
    assert database.expose_in_sqllab is True
    assert database.allow_run_async is False
    assert database.allow_ctas is True
    assert database.allow_cvas is True
    assert database.allow_dml is True
    assert database.allow_file_upload is True
    assert database.extra == "{}"
    # ``uuid`` is coerced to a ``UUID`` object on assignment (UUIDMixin
    # validator); compare by string form.
    assert str(database.uuid) == "b8a1ccd3-779d-4ab7-8ad8-9ab119d7fe89"
    assert database.is_managed_externally is False
    assert database.external_url is None

    # ``allow_dml`` was initially not exported; the import should work if the field is
    # missing
    config = copy.deepcopy(database_config)
    del config["allow_dml"]
    db.session.delete(database)
    db.session.flush()
    database = import_database(config)
    assert database.allow_dml is False


def test_import_database_no_creds(mocker: MockerFixture, session: Session) -> None:
    """
    Test importing a database.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config_no_creds

    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config_no_creds)
    database = import_database(config)
    assert database.database_name == "imported_database_no_creds"
    assert database.sqlalchemy_uri == "bigquery://test-db/"
    assert database.extra == "{}"
    assert str(database.uuid) == "2ff17edc-f3fa-4609-a5ac-b484281225bc"


def test_import_database_sqlite_invalid(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Test importing a database.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config_sqlite

    current_app.config["PREVENT_UNSAFE_DB_CONNECTIONS"] = True
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config_sqlite)
    with pytest.raises(ImportFailedError) as excinfo:
        _ = import_database(config)
    assert (
        str(excinfo.value)
        == "SQLiteDialect_pysqlite cannot be used as a data source for security reasons."  # noqa: E501
    )
    # restore app config
    current_app.config["PREVENT_UNSAFE_DB_CONNECTIONS"] = True


def test_import_database_sqlite_allowed_with_ignore_permissions(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Test that SQLite imports succeed when ignore_permissions=True.

    System imports (like examples) use URIs from server config, not user input,
    so they should bypass the PREVENT_UNSAFE_DB_CONNECTIONS check. This is the
    key fix from PR #37577 that allows example loading to work in CI/showtime
    environments where PREVENT_UNSAFE_DB_CONNECTIONS is enabled.
    """
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config_sqlite

    mocker.patch.dict(current_app.config, {"PREVENT_UNSAFE_DB_CONNECTIONS": True})
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config_sqlite)
    # With ignore_permissions=True, the security check should be skipped
    database = import_database(config, ignore_permissions=True)

    assert database.database_name == "imported_database"
    assert "sqlite" in database.sqlalchemy_uri

    # Cleanup
    db.session.delete(database)
    db.session.flush()


def test_import_database_managed_externally(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test importing a database that is managed externally.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    config["is_managed_externally"] = True
    config["external_url"] = "https://example.org/my_database"

    database = import_database(config)
    assert database.is_managed_externally is True
    assert database.external_url == "https://example.org/my_database"


def test_import_database_without_permission(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test importing a database when a user doesn't have permissions to create.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=False)

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)

    with pytest.raises(ForbiddenError) as excinfo:
        import_database(config)
    assert (
        str(excinfo.value)
        == "Database doesn't exist and user doesn't have permission to create databases"
    )


def test_import_database_with_version(mocker: MockerFixture, session: Session) -> None:
    """
    Test importing a database with a version set.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    config["extra"]["version"] = "1.1.1"
    database = import_database(config)
    assert json.loads(database.extra)["version"] == "1.1.1"


def test_import_database_with_user_impersonation(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test importing a database that is managed externally.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    config["impersonate_user"] = True

    database = import_database(config)
    assert database.impersonate_user is True


def test_import_database_with_masked_encrypted_extra_new_db(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test importing a new database with masked_encrypted_extra.

    When no existing DB matches the UUID, the masked_encrypted_extra value
    should be stored as-is in encrypted_extra.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config_with_masked_encrypted_extra,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    database = import_database(config)

    assert database.database_name == "imported_database_encrypted"
    # masked_encrypted_extra should be stored as encrypted_extra
    assert database.encrypted_extra is not None
    encrypted = json.loads(database.encrypted_extra)
    assert encrypted["credentials_info"]["type"] == "service_account"
    assert encrypted["credentials_info"]["project_id"] == "test-project"
    assert encrypted["credentials_info"]["private_key"] == (
        "-----BEGIN PRIVATE KEY-----\nMyPriVaTeKeY\n-----END PRIVATE KEY-----\n"
    )


def test_import_database_with_masked_encrypted_extra_existing_db(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test importing over an existing database with masked_encrypted_extra.

    When the import carries PASSWORD_MASK values for sensitive fields and
    an existing DB has the real values, reveal_sensitive should restore
    the original values from the existing DB's encrypted_extra.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.constants import PASSWORD_MASK
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config_with_masked_encrypted_extra,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    # First, create the existing database with real encrypted_extra
    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    import_database(config)
    db.session.flush()

    # Now import again with masked values (simulating re-import)
    config2 = copy.deepcopy(database_config_with_masked_encrypted_extra)
    config2["masked_encrypted_extra"] = json.dumps(
        {
            "credentials_info": {
                "type": "service_account",
                "project_id": "updated-project",
                "private_key": PASSWORD_MASK,
            }
        }
    )
    database2 = import_database(config2, overwrite=True)

    # The masked private_key should be revealed from the existing DB
    encrypted = json.loads(database2.encrypted_extra)
    assert encrypted["credentials_info"]["project_id"] == "updated-project"
    assert encrypted["credentials_info"]["private_key"] == (
        "-----BEGIN PRIVATE KEY-----\nMyPriVaTeKeY\n-----END PRIVATE KEY-----\n"
    )
    assert encrypted["credentials_info"]["private_key"] != PASSWORD_MASK


@pytest.mark.parametrize("partial", [True, False])
# Import refuses a new embedded credential while the fallback is off.
@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_keeps_secure_extra_only_for_a_partial_bundle(
    mocker: MockerFixture,
    session: Session,
    partial: bool,
) -> None:
    """A database export removing a block, even a carried one, removes it."""
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config_with_masked_encrypted_extra,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    config["masked_encrypted_extra"] = json.dumps(
        {
            "other_setting": "kept",
            "embedded_credentials": {"username": "svc", "password": "stored"},
            "oauth2_client_info": {"id": "client", "secret": "stored"},
        }
    )
    import_database(config)
    db.session.flush()

    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    config["masked_encrypted_extra"] = json.dumps(
        {"oauth2_client_info": {"id": "client", "secret": PASSWORD_MASK}}
    )
    encrypted = json.loads(
        import_database(
            config, overwrite=True, partial_secure_extra=partial
        ).encrypted_extra
    )

    assert encrypted["oauth2_client_info"]["secret"] == "stored"  # noqa: S105
    assert ("other_setting" in encrypted) is partial
    assert ("embedded_credentials" in encrypted) is partial


def test_import_database_existing_no_overwrite_backfills_permissions(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    ``import_database(config, overwrite=False)`` is called unconditionally by
    the chart, dataset, and saved-query bundle importers
    (``superset/commands/chart/importers/v1/__init__.py``,
    ``superset/commands/dataset/importers/v1/__init__.py``, and
    ``superset/commands/query/importers/v1/__init__.py``), and by the
    dashboard importer (``superset/commands/dashboard/importers/v1/__init__.py``)
    whenever both ``overwrite``/``overwrite_all`` aren't simultaneously
    ``True`` -- the common case -- whenever the bundle references a
    database, including one that already exists in the target, eg because a
    prior import already created it. Before this fix, the early return for
    an existing, non-overwritten database skipped ``add_permissions()``
    entirely, so a schema added to the live connection since that database
    was first imported would never get a first-time grant through this path
    either.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mock_add_permissions = mocker.patch(
        "superset.commands.database.importers.v1.utils.add_permissions"
    )

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    existing = import_database(config)
    mock_add_permissions.reset_mock()

    again = copy.deepcopy(database_config)
    result = import_database(again, overwrite=False)

    assert result.id == existing.id
    mock_add_permissions.assert_called_once_with(existing, commit=False)


def test_import_database_existing_no_overwrite_no_permission_skips_backfill(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    The permission backfill added for the existing/no-overwrite branch must
    stay behind the same ``can_write`` gate as every other permission-view
    creation in ``import_database()`` -- a principal without database-write
    access must not trigger it just by importing a
    chart/dataset/saved-query/dashboard bundle that happens to reference an
    existing database.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mock_add_permissions = mocker.patch(
        "superset.commands.database.importers.v1.utils.add_permissions"
    )

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    existing = import_database(config)
    mock_add_permissions.reset_mock()

    mocker.patch.object(security_manager, "can_access", return_value=False)

    again = copy.deepcopy(database_config)
    result = import_database(again, overwrite=False)

    assert result.id == existing.id
    mock_add_permissions.assert_not_called()


def test_import_database_existing_no_overwrite_backfill_oauth2_redirect_is_nonfatal(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    The permission backfill on the existing/no-overwrite branch must tolerate
    an ``OAuth2RedirectError`` from ``add_permissions()`` the same way the
    fresh-import path already does (see
    ``test_import_database_oauth2_redirect_is_nonfatal``) -- logged, not
    propagated, so the import still returns the existing database normally.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.exceptions import OAuth2RedirectError
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mock_add_permissions = mocker.patch(
        "superset.commands.database.importers.v1.utils.add_permissions"
    )

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    existing = import_database(config)
    mock_add_permissions.reset_mock()
    mock_add_permissions.side_effect = OAuth2RedirectError(
        url="https://oauth.example.com/authorize",
        tab_id="abc-123",
        redirect_uri="https://superset.example.com/callback",
    )

    again = copy.deepcopy(database_config)
    result = import_database(again, overwrite=False)

    assert result.id == existing.id
    mock_add_permissions.assert_called_once_with(existing, commit=False)


def test_import_database_oauth2_redirect_is_nonfatal(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test that an OAuth2RedirectError from add_permissions is logged
    and does not prevent the import from succeeding.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.exceptions import OAuth2RedirectError
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mock_add_perms = mocker.patch(
        "superset.commands.database.importers.v1.utils.add_permissions",
        side_effect=OAuth2RedirectError(
            url="https://oauth.example.com/authorize",
            tab_id="abc-123",
            redirect_uri="https://superset.example.com/callback",
        ),
    )

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    database = import_database(config)

    assert database.database_name == "imported_database"
    mock_add_perms.assert_called_once_with(database, commit=False)


def test_import_database_dbapi_error_during_backfill_is_nonfatal(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    ``add_permissions()`` calls ``get_all_catalog_names()`` for catalog
    discovery outside of its own per-catalog error handling, so a mapped
    DBAPI error from that call -- not just a connection failure -- must be
    tolerated the same way an ``OAuth2RedirectError`` already is, instead of
    failing the whole import.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.db_engine_specs.exceptions import SupersetDBAPIProgrammingError
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mock_add_permissions = mocker.patch(
        "superset.commands.database.importers.v1.utils.add_permissions"
    )

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    existing = import_database(config)
    mock_add_permissions.reset_mock()
    mock_add_permissions.side_effect = SupersetDBAPIProgrammingError(
        "permission denied for catalog discovery"
    )

    again = copy.deepcopy(database_config)
    result = import_database(again, overwrite=False)

    assert result.id == existing.id
    mock_add_permissions.assert_called_once_with(existing, commit=False)


def test_import_database_malformed_credentials_valueerror_during_backfill_is_nonfatal(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Regression test: a BigQuery database imported with a
    malformed/truncated service-account private key raises a bare
    ``ValueError`` (eg "Unable to load PEM file ... MalformedFraming") straight
    out of the ``google-auth``/``cryptography`` stack when
    ``add_permissions()`` tries to enumerate catalogs for permission-syncing --
    before SQLAlchemy ever gets a DBAPI exception to translate into a mapped
    ``SupersetDBAPIError``. This bad-credentials ``ValueError`` must be
    tolerated the same way a mapped DBAPI error already is, instead of
    propagating as an opaque ``DatabaseImportError`` (500) that fails the
    whole import over a problem the user can fix afterward.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mock_add_permissions = mocker.patch(
        "superset.commands.database.importers.v1.utils.add_permissions"
    )

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    existing = import_database(config)
    mock_add_permissions.reset_mock()
    mock_add_permissions.side_effect = ValueError(
        "Unable to load PEM file. See "
        "https://... for more details. InvalidData('Unable to parse PEM "
        "data. ... MalformedFraming')"
    )

    again = copy.deepcopy(database_config)
    result = import_database(again, overwrite=False)

    assert result.id == existing.id
    mock_add_permissions.assert_called_once_with(existing, commit=False)


def _add_database(name: str = "my_database") -> "Database":
    from superset.models.core import Database

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name=name, sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    return database


def test_sync_permissions_best_effort_keeps_import_when_permission_write_fails(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    A failed permission write (eg a duplicate ``ab_view_menu`` row) is rolled
    back to its own savepoint: the session stays usable and the database row
    flushed earlier in the same import transaction is not discarded.
    """
    from superset.commands.database.importers.v1.utils import (
        _sync_permissions_best_effort,
    )
    from superset.models.core import Database

    database = _add_database()
    mocker.patch.object(Database, "get_all_schema_names", return_value=["main"])

    def _raise_integrity_error(*args: object, **kwargs: object) -> None:
        # A real unique-constraint violation raised from a flush.
        db.session.add(Database(database_name="my_database", sqlalchemy_uri="x"))
        db.session.flush()

    mocker.patch(
        "superset.commands.database.utils.add_pvm",
        side_effect=_raise_integrity_error,
    )

    _sync_permissions_best_effort(database)

    assert db.session.query(Database).filter_by(id=database.id).one().database_name == (
        "my_database"
    )


def test_sync_permissions_best_effort_does_not_commit_on_oauth2_sign_in(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Catalog discovery that needs an OAuth2 sign-in reaches the real
    ``start_oauth2_dance()``, which commits the session. The import runs in one
    transaction, so the sign-in must be refused instead of committing the
    database row and any earlier assets.
    """
    from flask import g

    from superset.commands.database.importers.v1.utils import (
        _sync_permissions_best_effort,
    )
    from superset.daos.key_value import KeyValueDAO
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import Database

    database = _add_database()
    g.user = mocker.MagicMock(id=1)
    mocker.patch.object(SqliteEngineSpec, "supports_catalog", True)
    mocker.patch.object(SqliteEngineSpec, "supports_cross_catalog_queries", True)
    mocker.patch.object(
        Database,
        "get_all_catalog_names",
        side_effect=lambda *args, **kwargs: database.start_oauth2_dance(),
    )
    commit = mocker.spy(db.session, "commit")
    create_entry = mocker.spy(KeyValueDAO, "create_entry")

    _sync_permissions_best_effort(database)

    commit.assert_not_called()
    create_entry.assert_not_called()
    assert db.session.query(Database).filter_by(id=database.id).one()


def test_sync_permissions_best_effort_keeps_refresh_token_in_sqlite_transaction(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    An expired access token cannot be refreshed durably while the import owns a
    SQLite writer, so the refresh is refused before the provider is asked to
    rotate the refresh token. Otherwise the old token would be consumed and the
    replacement lost if the import rolled back. Other backends persist the
    rotation through an isolated session, independent of the import.
    """
    from datetime import datetime, timedelta

    from flask import g

    from superset.commands.database.importers.v1.utils import (
        _sync_permissions_best_effort,
    )
    from superset.db_engine_specs.exceptions import SupersetDBAPIError
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import Database, DatabaseUserOAuth2Tokens
    from superset.utils.oauth2 import get_oauth2_access_token

    database = _add_database()
    g.user = mocker.MagicMock(id=1)
    db.session.add(
        DatabaseUserOAuth2Tokens(
            user_id=1,
            database_id=database.id,
            access_token="old-access",  # noqa: S106
            access_token_expiration=datetime.now() - timedelta(hours=1),
            refresh_token="old-refresh",  # noqa: S106
        )
    )
    db.session.flush()

    mocker.patch("superset.utils.oauth2.DistributedLock")
    fresh_token = mocker.patch.object(
        SqliteEngineSpec,
        "get_oauth2_fresh_token",
        return_value={
            "access_token": "new-access",
            "expires_in": 3600,
            "refresh_token": "new-refresh",
        },
    )
    mocker.patch.object(SqliteEngineSpec, "supports_catalog", True)
    mocker.patch.object(SqliteEngineSpec, "supports_cross_catalog_queries", True)

    def _discover(*args: object, **kwargs: object) -> None:
        get_oauth2_access_token({}, database.id, 1, SqliteEngineSpec)
        raise SupersetDBAPIError("catalog discovery failed")

    mocker.patch.object(Database, "get_all_catalog_names", side_effect=_discover)

    _sync_permissions_best_effort(database)

    token = db.session.query(DatabaseUserOAuth2Tokens).one()
    fresh_token.assert_not_called()
    assert token.access_token == "old-access"  # noqa: S105
    assert token.refresh_token == "old-refresh"  # noqa: S105


def test_import_datasources_cli_encrypts_password(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Regression for #31983: import_datasources must encrypt sqlalchemy_uri passwords,
    not store them as cleartext.

    The ``superset import_datasources -p file.yaml`` CLI command uses the legacy v0
    YAML format (a dict with a top-level ``databases`` key).  Internally it calls
    ``Database.import_from_dict``, which historically set ``sqlalchemy_uri`` directly
    on the model — bypassing ``set_sqlalchemy_uri`` and leaving the plaintext password
    stored in the DB.

    After the fix, the stored ``sqlalchemy_uri`` must contain the password mask
    (``XXXXXXXXXX``) rather than the cleartext secret, and ``database.password``
    must hold the real credential so that connections still work.
    """
    from superset import db
    from superset.commands.dataset.importers.v0 import import_from_dict
    from superset.constants import PASSWORD_MASK
    from superset.models.core import Database

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    plaintext_password = "secret-password"  # noqa: S105
    plaintext_uri = (
        f"postgresql://user:{plaintext_password}@db.example.org:5432/superset_data"
    )

    # This is the exact YAML structure produced by the Helm chart / docs example
    # referenced in issue #31983.
    data: dict[str, list[dict[str, object]]] = {
        "databases": [
            {
                "database_name": "issue_31983_regression",
                "sqlalchemy_uri": plaintext_uri,
                "expose_in_sqllab": True,
                "allow_run_async": False,
                "allow_ctas": False,
                "allow_cvas": False,
                "allow_dml": False,
                "allow_file_upload": False,
                "tables": [],
            }
        ]
    }

    import_from_dict(data)
    db.session.flush()

    database = (
        db.session.query(Database)
        .filter_by(database_name="issue_31983_regression")
        .one()
    )

    # The stored URI must NOT contain the plaintext password.
    assert plaintext_password not in database.sqlalchemy_uri, (
        f"Bug #31983: plaintext password found in sqlalchemy_uri: "
        f"{database.sqlalchemy_uri!r}"
    )

    # The stored URI must contain the password mask (same behaviour as the REST API).
    assert PASSWORD_MASK in database.sqlalchemy_uri, (
        f"Bug #31983: expected password mask {PASSWORD_MASK!r} in "
        f"sqlalchemy_uri, got: {database.sqlalchemy_uri!r}"
    )

    # The real password must be recoverable via the encrypted ``password`` column
    # so that existing connections continue to work after import.
    assert database.password == plaintext_password, (  # noqa: S105
        f"Bug #31983: expected real password to be stored in the encrypted "
        f"``password`` column, got: {database.password!r}"
    )


def test_import_datasources_cli_no_password_does_not_clobber_existing(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Guard against the Copilot-identified regression: importing a URI that has no
    password segment must not overwrite an existing encrypted ``password`` value.

    Users commonly keep secrets out of YAML and rely on the ``password`` column
    populated during a prior import.  Before the guard, calling
    ``set_sqlalchemy_uri`` on a password-less URI would set ``password = None``
    and break existing connections.
    """
    from superset import db
    from superset.commands.dataset.importers.v0 import import_from_dict
    from superset.models.core import Database

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    # URI with no password segment — this is the "secret kept out of YAML" pattern.
    no_password_uri = "postgresql://user@db.example.org:5432/superset_data"  # noqa: S105

    data: dict[str, list[dict[str, object]]] = {
        "databases": [
            {
                "database_name": "no_password_uri_test",
                "sqlalchemy_uri": no_password_uri,
                "expose_in_sqllab": True,
                "allow_run_async": False,
                "allow_ctas": False,
                "allow_cvas": False,
                "allow_dml": False,
                "allow_file_upload": False,
                "tables": [],
            }
        ]
    }

    import_from_dict(data)
    db.session.flush()

    database = (
        db.session.query(Database).filter_by(database_name="no_password_uri_test").one()
    )

    # The ``password`` column must not have been set to None by
    # set_sqlalchemy_uri — it should remain at whatever value import_from_dict
    # left it (None for a brand-new record with no password in the URI).
    # The critical invariant is that a subsequent import of the same no-password
    # URI does not overwrite a password that was stored by a prior import.
    assert database.password is None

    # Simulate a prior import having stored an encrypted password (e.g. from a
    # previous import run that included the password in the URI).
    stored_password = "previously-stored-secret"  # noqa: S105
    database.password = stored_password
    db.session.flush()

    # Re-import with the same no-password URI — must not clobber the stored value.
    import_from_dict(data)
    db.session.flush()

    database = (
        db.session.query(Database).filter_by(database_name="no_password_uri_test").one()
    )
    assert database.password == stored_password, (
        "Importing a URI with no password segment must not overwrite an "
        f"existing encrypted password; got: {database.password!r}"
    )


def test_import_database_host_change_requires_new_credentials(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite that repoints an existing database at a different host must
    not silently reuse the stored password (the database UUID is public in
    every exported bundle, so this would exfiltrate the credential).
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    database = import_database(config)
    assert database.password == "pass"  # noqa: S105

    hostile = copy.deepcopy(database_config)
    hostile["sqlalchemy_uri"] = (
        "postgresql://user:XXXXXXXXXX@other.example.com:5432/prod"
    )
    with pytest.raises(ImportRefusedError):
        import_database(hostile, overwrite=True)

    # the same-host case (a normal re-import of an exported bundle) still works
    unchanged = copy.deepcopy(database_config)
    unchanged["sqlalchemy_uri"] = "postgresql://user:XXXXXXXXXX@host1"
    unchanged["password"] = "pass"  # noqa: S105
    database = import_database(unchanged, overwrite=True)
    assert database.password == "pass"  # noqa: S105


def test_import_database_host_change_with_new_credentials(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A deliberate connection move is still possible when the import supplies
    fresh credentials for the new endpoint.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    import_database(config)

    moved = copy.deepcopy(database_config)
    moved["sqlalchemy_uri"] = "postgresql://user:newpass@host2:5432/prod"
    database = import_database(moved, overwrite=True)
    assert database.password == "newpass"  # noqa: S105


def test_import_database_new_uuid_existing_name_no_overwrite_does_not_repoint(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A bundle carrying a fresh ``uuid`` but the ``database_name`` of an existing
    connection must be resolved to that existing connection, not treated as a
    brand-new object.

    ``import_from_dict`` matches on a disjunction of every unique constraint
    (``database_name`` among them), not ``uuid`` alone, so a UUID-only lookup
    would miss the existing row and let the import update it in place --
    repointing the live connection at a new endpoint while skipping the
    ``overwrite=False`` refusal. The import must instead honour the
    existing-object rules and leave the stored connection untouched.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    original = import_database(config)
    original_id = original.id
    original_uuid = str(original.uuid)
    assert original.sqlalchemy_uri == "postgresql://user:XXXXXXXXXX@host1"

    # Same name, different UUID, pointing at a different host, no overwrite.
    collision = copy.deepcopy(database_config)
    collision["uuid"] = "00000000-0000-4000-8000-000000000001"
    collision["sqlalchemy_uri"] = "postgresql://user:pass@other.example.com:5432/prod"
    result = import_database(collision, overwrite=False)

    # The existing connection is returned unchanged -- not repointed, not
    # duplicated, and its identity (id/uuid) preserved.
    assert result.id == original_id
    assert str(result.uuid) == original_uuid
    assert result.sqlalchemy_uri == "postgresql://user:XXXXXXXXXX@host1"
    assert db.session.query(Database).count() == 1


def test_import_database_new_uuid_existing_name_overwrite_repoints_with_creds(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The counterpart to the no-overwrite case: a deliberate overwrite of an
    existing connection resolved by name (fresh UUID) still works when it
    supplies fresh credentials for the new endpoint, updating the one existing
    row in place rather than creating a second connection.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    original = import_database(config)
    original_id = original.id

    moved = copy.deepcopy(database_config)
    moved["uuid"] = "00000000-0000-4000-8000-000000000002"
    moved["sqlalchemy_uri"] = "postgresql://user:newpass@host2:5432/prod"
    result = import_database(moved, overwrite=True)

    # The single existing row is updated in place (same PK), repointed, and the
    # new credential is stored.
    assert result.id == original_id
    assert result.password == "newpass"  # noqa: S105
    assert db.session.query(Database).count() == 1


def test_import_database_engine_params_change_requires_new_credentials(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite that changes `extra.engine_params` (e.g.
    `connect_args.host`/`port`, which the DBAPI merges into the actual
    connection target ahead of anything carried in `sqlalchemy_uri`) must
    not silently reuse the stored password: the submitted URI can still
    match the stored host, while the DBAPI actually connects elsewhere.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    database = import_database(config)
    assert database.password == "pass"  # noqa: S105

    hostile = copy.deepcopy(database_config)
    hostile["sqlalchemy_uri"] = f"postgresql://user:{PASSWORD_MASK}@host1"
    hostile["extra"] = {
        "engine_params": {"connect_args": {"host": "other.example.com", "port": 15432}}
    }
    with pytest.raises(ImportRefusedError):
        import_database(hostile, overwrite=True)

    # the same engine_params (a normal re-import of an exported bundle) still works
    unchanged = copy.deepcopy(database_config)
    unchanged["sqlalchemy_uri"] = f"postgresql://user:{PASSWORD_MASK}@host1"
    unchanged["password"] = "pass"  # noqa: S105
    database = import_database(unchanged, overwrite=True)
    assert database.password == "pass"  # noqa: S105


def test_import_databases_command_engine_params_change_requires_new_credentials(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The same rule holds through the whole command: ``load_configs`` must not
    re-attach the stored password to a file that keeps the stored URI but
    changes ``extra.engine_params``, or ``import_database`` sees a password
    and takes the change as confirmed.
    """
    import yaml

    from superset import security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.database.importers.v1.utils import (
        CONNECTION_CHANGE_REFUSED,
        import_database,
    )
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config,
        metadata_files,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    database = import_database(copy.deepcopy(database_config))
    db.session.commit()
    assert database.password == "pass"  # noqa: S105
    stored_uri = database.sqlalchemy_uri
    stored_extra = database.extra

    def bundle(extra: dict[str, object]) -> dict[str, str]:
        # what an export carries: the stored (masked) URI and no password
        config = copy.deepcopy(database_config)
        config["sqlalchemy_uri"] = stored_uri
        config["extra"] = extra
        return {
            "metadata.yaml": yaml.safe_dump(metadata_files["database"]),
            "databases/imported_database.yaml": yaml.safe_dump(config),
        }

    moved: dict[str, object] = {
        "engine_params": {"connect_args": {"host": "host2", "port": 15432}}
    }
    with pytest.raises(ImportRefusedError) as excinfo:
        ImportDatabasesCommand(bundle(moved), overwrite=True).run()
    assert type(excinfo.value) is ImportRefusedError
    assert excinfo.value.message == CONNECTION_CHANGE_REFUSED.format(
        database_name="imported_database"
    )

    database = db.session.query(Database).one()
    assert database.extra == stored_extra
    assert database.password == "pass"  # noqa: S105

    # an unchanged re-import of the same export still keeps the stored password
    ImportDatabasesCommand(bundle({}), overwrite=True).run()
    database = db.session.query(Database).one()
    assert database.password == "pass"  # noqa: S105


def test_import_databases_command_round_trip_keeps_password_with_engine_params(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An unchanged re-import of an export keeps the stored password when the
    stored ``extra`` carries ``engine_params``: the exported ``extra``, read
    back from YAML, compares equal to the stored one.
    """
    import yaml

    from superset import security_manager
    from superset.commands.database.export import ExportDatabasesCommand
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config,
        metadata_files,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    config["extra"] = {
        "engine_params": {
            "connect_args": {"sslmode": "require", "connect_timeout": 10},
            "pool_size": 5,
        }
    }
    database = import_database(config)
    db.session.commit()
    assert database.password == "pass"  # noqa: S105
    stored_extra = database.extra

    exported = ExportDatabasesCommand._file_content(database)  # pylint: disable=protected-access
    assert "pass" not in yaml.safe_load(exported)["sqlalchemy_uri"]
    contents = {
        "metadata.yaml": yaml.safe_dump(metadata_files["database"]),
        "databases/imported_database.yaml": exported,
    }

    ImportDatabasesCommand(contents, overwrite=True).run()

    database = db.session.query(Database).one()
    assert database.password == "pass"  # noqa: S105
    assert json.loads(database.extra) == json.loads(stored_extra)


def test_import_database_unparseable_uri_treated_as_change(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An unparseable ``sqlalchemy_uri`` cannot be compared to the stored one,
    so it must be treated as a connection change (raising, rather than
    silently reusing the stored credential) instead of propagating the
    underlying parser exception.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    import_database(config)

    hostile = copy.deepcopy(database_config)
    hostile["sqlalchemy_uri"] = "not a valid uri"
    with pytest.raises(ImportRefusedError):
        import_database(hostile, overwrite=True)


def test_import_database_ssh_tunnel_host_change_requires_new_credentials(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Repointing an existing database's SSH tunnel at a different server must
    not silently reuse the stored tunnel credentials.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    ssh_tunnel = {
        "server_address": "10.0.0.1",
        "server_port": 22,
        "username": "tunnel_user",
        "password": "tunnel_pass",
    }
    config = copy.deepcopy(database_config)
    config["ssh_tunnel"] = copy.deepcopy(ssh_tunnel)
    database = import_database(config)
    assert database.ssh_tunnel.server_address == "10.0.0.1"

    hostile = copy.deepcopy(database_config)
    hostile["ssh_tunnel"] = copy.deepcopy(ssh_tunnel)
    hostile["ssh_tunnel"]["server_address"] = "other.example.com"
    hostile["ssh_tunnel"]["password"] = PASSWORD_MASK
    with pytest.raises(ImportRefusedError):
        import_database(hostile, overwrite=True)

    # a deliberate move with a fresh tunnel credential still works
    moved = copy.deepcopy(database_config)
    moved["ssh_tunnel"] = copy.deepcopy(ssh_tunnel)
    moved["ssh_tunnel"]["server_address"] = "10.0.0.2"
    moved["ssh_tunnel"]["password"] = "new-tunnel-pass"  # noqa: S105
    database = import_database(moved, overwrite=True)
    assert database.ssh_tunnel.server_address == "10.0.0.2"
    assert database.ssh_tunnel.password == "new-tunnel-pass"  # noqa: S105


def test_import_database_ssh_tunnel_private_key_password_not_carried_over(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A repoint that supplies a fresh SSH tunnel private_key but omits
    private_key_password must not silently keep the old, real passphrase
    attached to the new key — the importer must ask for it too.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    ssh_tunnel = {
        "server_address": "10.0.0.1",
        "server_port": 22,
        "username": "tunnel_user",
        "private_key": "-----BEGIN PRIVATE KEY-----\nOriginalKey\n-----END PRIVATE KEY-----\n",  # noqa: E501
        "private_key_password": "original-passphrase",
    }
    config = copy.deepcopy(database_config)
    config["ssh_tunnel"] = copy.deepcopy(ssh_tunnel)
    import_database(config)

    # fresh private_key supplied, but private_key_password is omitted
    # entirely (not just masked) -- the old passphrase must not survive
    # onto the new key at a different endpoint.
    hostile = copy.deepcopy(database_config)
    hostile["ssh_tunnel"] = copy.deepcopy(ssh_tunnel)
    hostile["ssh_tunnel"]["server_address"] = "other.example.com"
    hostile["ssh_tunnel"]["private_key"] = (
        "-----BEGIN PRIVATE KEY-----\nAttackerKey\n-----END PRIVATE KEY-----\n"
    )
    del hostile["ssh_tunnel"]["private_key_password"]
    with pytest.raises(ImportRefusedError):
        import_database(hostile, overwrite=True)

    # same scenario, but explicitly masked instead of omitted
    hostile_masked = copy.deepcopy(database_config)
    hostile_masked["ssh_tunnel"] = copy.deepcopy(hostile["ssh_tunnel"])
    hostile_masked["ssh_tunnel"]["private_key_password"] = PASSWORD_MASK
    with pytest.raises(ImportRefusedError):
        import_database(hostile_masked, overwrite=True)

    # supplying a fresh private_key_password alongside the fresh private_key
    # is a deliberate move and must succeed
    moved = copy.deepcopy(database_config)
    moved["ssh_tunnel"] = copy.deepcopy(ssh_tunnel)
    moved["ssh_tunnel"]["server_address"] = "10.0.0.2"
    moved["ssh_tunnel"]["private_key"] = (
        "-----BEGIN PRIVATE KEY-----\nNewKey\n-----END PRIVATE KEY-----\n"
    )
    moved["ssh_tunnel"]["private_key_password"] = "new-passphrase"  # noqa: S105
    database = import_database(moved, overwrite=True)
    assert database.ssh_tunnel.server_address == "10.0.0.2"
    assert database.ssh_tunnel.private_key_password == "new-passphrase"  # noqa: S105


def test_import_database_masked_encrypted_extra_not_revealed_on_host_change(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite that repoints the connection at a different host, using a
    fresh main password, must still not reveal the stored encrypted_extra
    secrets onto the new endpoint: those are a separate credential from the
    main connection password and stay masked until confirmed too.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    config["masked_encrypted_extra"] = json.dumps({"my_secret": "original-value"})
    import_database(config)

    moved = copy.deepcopy(database_config)
    moved["sqlalchemy_uri"] = "postgresql://user:newpass@host2:5432/prod"
    moved["password"] = "newpass"  # noqa: S105
    moved["masked_encrypted_extra"] = json.dumps({"my_secret": PASSWORD_MASK})
    database = import_database(moved, overwrite=True)

    assert database.password == "newpass"  # noqa: S105
    encrypted = json.loads(database.encrypted_extra)
    assert encrypted["my_secret"] == PASSWORD_MASK


_OAUTH2_CLIENT_INFO: dict[str, str] = {
    "id": "client",
    "secret": "stored-secret",
    "scope": "read",
    "authorization_request_uri": "https://idp.example.com/authorize",
    "token_request_uri": "https://idp.example.com/token",
    "redirect_uri": "https://superset.example.com/api/v1/database/oauth2/",
}


def _import_database_with_oauth2_client(mocker: MockerFixture) -> "Database":
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config_with_masked_encrypted_extra,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    config["masked_encrypted_extra"] = json.dumps(
        {"oauth2_client_info": _OAUTH2_CLIENT_INFO}
    )
    database = import_database(config)
    db.session.flush()
    return database


def _oauth2_overwrite_config(**client_info: str) -> dict[str, Any]:
    from tests.integration_tests.fixtures.importexport import (
        database_config_with_masked_encrypted_extra,
    )

    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    config["masked_encrypted_extra"] = json.dumps(
        {
            "oauth2_client_info": {
                **_OAUTH2_CLIENT_INFO,
                "secret": PASSWORD_MASK,
                **client_info,
            }
        }
    )
    return config


@pytest.mark.parametrize("partial", [True, False])
@pytest.mark.parametrize(
    "field",
    ["authorization_request_uri", "token_request_uri", "redirect_uri"],
)
def test_import_database_refuses_oauth2_endpoint_change_with_masked_secret(
    mocker: MockerFixture, session: Session, field: str, partial: bool
) -> None:
    """
    An overwrite that changes an OAuth2 endpoint while keeping the stored
    client secret masked is refused, like the same change through the update
    API, and the stored configuration is left as it was.
    """
    from superset.commands.database.importers.v1.utils import import_database

    database = _import_database_with_oauth2_client(mocker)

    config = _oauth2_overwrite_config(**{field: "https://other.example.com/x"})
    with pytest.raises(ImportRefusedError, match="OAuth2 endpoints"):
        import_database(config, overwrite=True, partial_secure_extra=partial)

    stored = json.loads(database.encrypted_extra)["oauth2_client_info"]
    assert stored == _OAUTH2_CLIENT_INFO


def test_import_database_keeps_oauth2_secret_when_endpoints_unchanged(
    mocker: MockerFixture, session: Session
) -> None:
    """An overwrite with the same OAuth2 endpoints keeps the stored secret."""
    from superset.commands.database.importers.v1.utils import import_database

    _import_database_with_oauth2_client(mocker)

    database = import_database(
        _oauth2_overwrite_config(scope="read write"), overwrite=True
    )

    stored = json.loads(database.encrypted_extra)["oauth2_client_info"]
    assert stored == {**_OAUTH2_CLIENT_INFO, "scope": "read write"}


def test_import_database_accepts_oauth2_endpoint_change_with_new_secret(
    mocker: MockerFixture, session: Session
) -> None:
    """An overwrite that changes an OAuth2 endpoint and supplies a new secret."""
    from superset.commands.database.importers.v1.utils import import_database

    _import_database_with_oauth2_client(mocker)

    new_uri = "https://other.example.com/token"
    config = _oauth2_overwrite_config(
        token_request_uri=new_uri,
        secret="new-secret",  # noqa: S106
    )
    database = import_database(config, overwrite=True)

    stored = json.loads(database.encrypted_extra)["oauth2_client_info"]
    assert stored["token_request_uri"] == new_uri
    assert stored["secret"] == "new-secret"  # noqa: S105


def _databricks_uri(token: str, host: str) -> str:
    """A Databricks SQLAlchemy URI for ``host`` with ``token`` as its password."""
    return f"databricks+connector://token:{token}@{host}:443/default"


def _import_databricks_with_secure_extra(
    mocker: MockerFixture, secure_extra: dict[str, Any] | None
) -> "Database":
    """Import a Databricks connection on the first host with ``secure_extra``."""
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    config = copy.deepcopy(database_config)
    config["sqlalchemy_uri"] = _databricks_uri("token1", "workspace1.example.com")
    if secure_extra is not None:
        config["masked_encrypted_extra"] = json.dumps(secure_extra)
    database = import_database(config)
    db.session.flush()
    return database


def _databricks_overwrite_config(host: str) -> dict[str, Any]:
    """An overwrite of that connection on ``host``, with no Secure Extra."""
    from tests.integration_tests.fixtures.importexport import database_config

    config = copy.deepcopy(database_config)
    config["sqlalchemy_uri"] = _databricks_uri("token2", host)
    config["password"] = "token2"  # noqa: S105
    return config


# A Databricks connection derives its OAuth2 endpoints from its host.
_DERIVED_OAUTH2_SECURE_EXTRA: dict[str, Any] = {
    "oauth2_client_info": {"id": "client", "secret": "stored-secret"},
}


def _refused_overwrite(mocker: MockerFixture, refusal: str) -> dict[str, Any]:
    """Store a connection, then return an overwrite that ``refusal`` refuses."""
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import database_config

    if refusal == "oauth2":
        _import_database_with_oauth2_client(mocker)
        moved_uri = "https://other.example.com/token"
        return _oauth2_overwrite_config(token_request_uri=moved_uri)
    if refusal == "secure_extra":
        _import_databricks_with_secure_extra(mocker, _DERIVED_OAUTH2_SECURE_EXTRA)
        return _databricks_overwrite_config(host="workspace2.example.com")

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    ssh_tunnel = {
        "server_address": "10.0.0.1",
        "server_port": 22,
        "username": "tunnel_user",
        "password": "tunnel_pass",
    }
    config = copy.deepcopy(database_config)
    config["ssh_tunnel"] = copy.deepcopy(ssh_tunnel)
    import_database(config)
    db.session.flush()

    overwrite = copy.deepcopy(database_config)
    if refusal == "password":
        overwrite["sqlalchemy_uri"] = f"postgresql://user:{PASSWORD_MASK}@host2/prod"
    else:
        overwrite["password"] = "pass"  # noqa: S105
        overwrite["ssh_tunnel"] = {
            **ssh_tunnel,
            "server_address": "10.0.0.2",
            "password": PASSWORD_MASK,
        }
    return overwrite


# Each import route that can overwrite a database: the API module, the name of
# the bundle form field, the metadata type, and the form fields an overwrite needs.
_OVERWRITE_ROUTES: dict[str, tuple[str, str, str, dict[str, str]]] = {
    "database": ("superset.databases.api", "formData", "Database", {}),
    "assets": ("superset.importexport.api", "bundle", "assets", {}),
    "dashboard": (
        "superset.dashboards.api",
        "formData",
        "Dashboard",
        {"overwrite_all": "true"},
    ),
}


@pytest.mark.parametrize("route", list(_OVERWRITE_ROUTES))
@pytest.mark.parametrize(
    "refusal,status,message",
    [
        ("password", 400, "without providing new credentials"),
        ("secure_extra", 400, "keeping its stored Secure Extra"),
        ("ssh_tunnel", 400, "SSH tunnel endpoint"),
        # schema validation asks for the client secret before the command runs
        ("oauth2", 422, "$.oauth2_client_info.secret"),
    ],
)
def test_import_api_status_for_a_refused_overwrite(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    caplog: pytest.LogCaptureFixture,
    refusal: str,
    status: int,
    message: str,
    route: str,
) -> None:
    """
    An overwrite refused for missing credentials is a client error from the
    import APIs, not a 500: the file needs changing. On the database route, a
    refusal by the command is logged as a warning.
    """
    import logging
    from io import BytesIO

    import yaml

    from tests.integration_tests.fixtures.importexport import (
        chart_config,
        dashboard_config,
        dataset_config,
    )

    module, file_field, metadata_type, form = _OVERWRITE_ROUTES[route]
    overwrite = _refused_overwrite(mocker, refusal)
    passwords = {}
    if password := overwrite.pop("password", None):
        passwords["databases/imported.yaml"] = password
    metadata = {"version": "1.0.0", "type": metadata_type, "timestamp": "2020-11-04"}
    contents = {
        "metadata.yaml": yaml.safe_dump(metadata),
        "databases/imported.yaml": yaml.safe_dump(overwrite),
    }
    if route == "dashboard":
        # a dashboard import only reaches the databases its charts use
        contents["datasets/imported.yaml"] = yaml.safe_dump(dataset_config)
        contents["charts/imported.yaml"] = yaml.safe_dump(chart_config)
        contents["dashboards/imported.yaml"] = yaml.safe_dump(dashboard_config)
    mocker.patch(f"{module}.is_zipfile", return_value=True)
    mocker.patch(f"{module}.open_import_bundle")
    mocker.patch(f"{module}.get_contents_from_bundle", return_value=contents)

    dispatcher = "superset.commands.database.importers.dispatcher"
    with caplog.at_level(logging.WARNING, logger=dispatcher):
        response = client.post(
            f"/api/v1/{route}/import/",
            data={
                file_field: (BytesIO(b"test"), "test.zip"),
                "overwrite": "true",
                "passwords": json.dumps(passwords),
                **form,
            },
            content_type="multipart/form-data",
        )

    assert response.status_code == status, response.json
    assert message in response.json["errors"][0]["message"]
    logged = [
        record.getMessage()
        for record in caplog.records
        if record.name == dispatcher and record.levelno == logging.WARNING
    ]
    if route == "database" and status == 400:
        assert len(logged) == 1
        assert logged[0].startswith("Import command failed: ")
        assert message in logged[0]
    else:
        # the other routes don't go through this dispatcher, and the OAuth2
        # case is answered by schema validation before the command's refusals
        assert logged == []


# Every import route that reaches ``import_database``: the API module, the
# metadata type and the form fields. A bundle with a new database is refused the
# same way on each, since the refusal doesn't depend on an existing connection.
_DATABASE_IMPORT_ROUTES: dict[str, tuple[str, str, dict[str, str]]] = {
    "database": ("superset.databases.api", "Database", {}),
    "assets": ("superset.importexport.api", "assets", {}),
    "dashboard": ("superset.dashboards.api", "Dashboard", {}),
    "dashboard_overwrite_all": (
        "superset.dashboards.api",
        "Dashboard",
        {"overwrite": "true", "overwrite_all": "true"},
    ),
    "chart": ("superset.charts.api", "Slice", {}),
    "dataset": ("superset.datasets.api", "SqlaTable", {}),
    "saved_query": ("superset.queries.saved_queries.api", "SavedQuery", {}),
}


@pytest.mark.parametrize("route", list(_DATABASE_IMPORT_ROUTES))
def test_import_api_status_for_a_mask_in_plain_encrypted_extra(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    caplog: pytest.LogCaptureFixture,
    route: str,
) -> None:
    """
    A file with a masked value in a plain `encrypted_extra` gets past the import
    schema, which only asks for masked values in `masked_encrypted_extra`. The
    command refuses it, and that is a client error from the import APIs, not a
    500: the file needs changing. The database and dataset routes answer it
    without logging, so their dispatchers log it as a warning.
    """
    import logging
    from io import BytesIO

    import yaml

    from superset import security_manager
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        chart_config,
        dashboard_config,
        database_config,
        database_config_with_masked_encrypted_extra,
        dataset_config,
        saved_queries_config,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    module, metadata_type, form = _DATABASE_IMPORT_ROUTES[route]
    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    del config["masked_encrypted_extra"]
    config["encrypted_extra"] = json.dumps(
        {"credentials_info": {"private_key": PASSWORD_MASK}}
    )
    # the dataset and saved query fixtures point at this database
    config["uuid"] = database_config["uuid"]
    metadata = {"version": "1.0.0", "type": metadata_type, "timestamp": "2020-11-04"}
    contents = {
        "metadata.yaml": yaml.safe_dump(metadata),
        "databases/imported.yaml": yaml.safe_dump(config),
    }
    if metadata_type in {"Dashboard", "Slice", "SqlaTable"}:
        contents["datasets/imported.yaml"] = yaml.safe_dump(dataset_config)
    if metadata_type in {"Dashboard", "Slice"}:
        contents["charts/imported.yaml"] = yaml.safe_dump(chart_config)
    if metadata_type == "Dashboard":
        contents["dashboards/imported.yaml"] = yaml.safe_dump(dashboard_config)
    if metadata_type == "SavedQuery":
        contents["queries/imported.yaml"] = yaml.safe_dump(saved_queries_config)
    mocker.patch(f"{module}.is_zipfile", return_value=True)
    mocker.patch(f"{module}.open_import_bundle")
    mocker.patch(f"{module}.get_contents_from_bundle", return_value=contents)

    file_field = "bundle" if route == "assets" else "formData"
    path = route.removesuffix("_overwrite_all")
    dispatchers = {
        "database": "superset.commands.database.importers.dispatcher",
        "dataset": "superset.commands.dataset.importers.dispatcher",
    }
    with caplog.at_level(logging.WARNING):
        response = client.post(
            f"/api/v1/{path}/import/",
            data={file_field: (BytesIO(b"test"), "test.zip"), **form},
            content_type="multipart/form-data",
        )

    message = (
        "Must provide value for masked_encrypted_extra field: "
        "$.credentials_info.private_key"
    )
    assert response.status_code == 400, response.json
    assert response.json["errors"][0]["message"] == message
    assert db.session.query(Database).count() == 0
    logged = [
        (record.name, record.getMessage())
        for record in caplog.records
        if record.name in dispatchers.values() and record.levelno == logging.WARNING
    ]
    if route in dispatchers:
        assert logged == [(dispatchers[route], f"Import command failed: {message}")]
    else:
        assert logged == []


@pytest.mark.parametrize("partial", [True, False])
def test_import_database_refuses_host_change_without_secure_extra(
    mocker: MockerFixture, session: Session, partial: bool
) -> None:
    """
    An overwrite that changes the host and leaves Secure Extra out of the file
    is refused, like the same change through the update API, and the stored
    connection and Secure Extra are left as they were.
    """
    from superset.commands.database.importers.v1.utils import import_database

    database = _import_databricks_with_secure_extra(
        mocker, _DERIVED_OAUTH2_SECURE_EXTRA
    )

    config = _databricks_overwrite_config(host="workspace2.example.com")
    with pytest.raises(ImportRefusedError, match="Secure Extra"):
        import_database(config, overwrite=True, partial_secure_extra=partial)

    assert "workspace1.example.com" in database.sqlalchemy_uri
    assert json.loads(database.encrypted_extra) == _DERIVED_OAUTH2_SECURE_EXTRA


@pytest.mark.parametrize("empty_secure_extra", [None, ""])
def test_import_database_refuses_host_change_with_empty_secure_extra(
    mocker: MockerFixture, session: Session, empty_secure_extra: str | None
) -> None:
    """
    An empty or null ``masked_encrypted_extra`` counts as no Secure Extra, as it
    does when the import is applied, so a host change is refused the same way.
    """
    from superset.commands.database.importers.v1.utils import import_database

    database = _import_databricks_with_secure_extra(
        mocker, _DERIVED_OAUTH2_SECURE_EXTRA
    )

    config = _databricks_overwrite_config(host="workspace2.example.com")
    config["masked_encrypted_extra"] = empty_secure_extra
    with pytest.raises(ImportRefusedError, match="Secure Extra"):
        import_database(config, overwrite=True)

    assert "workspace1.example.com" in database.sqlalchemy_uri
    assert json.loads(database.encrypted_extra) == _DERIVED_OAUTH2_SECURE_EXTRA


def test_import_database_keeps_secure_extra_when_host_unchanged(
    mocker: MockerFixture, session: Session
) -> None:
    """An overwrite on the same host without Secure Extra keeps the stored one."""
    from superset.commands.database.importers.v1.utils import import_database

    _import_databricks_with_secure_extra(mocker, _DERIVED_OAUTH2_SECURE_EXTRA)

    config = _databricks_overwrite_config(host="workspace1.example.com")
    database = import_database(config, overwrite=True)

    assert json.loads(database.encrypted_extra) == _DERIVED_OAUTH2_SECURE_EXTRA


def test_import_database_accepts_host_change_with_new_secure_extra(
    mocker: MockerFixture, session: Session
) -> None:
    """An overwrite that changes the host and supplies new Secure Extra."""
    from superset.commands.database.importers.v1.utils import import_database

    _import_databricks_with_secure_extra(mocker, _DERIVED_OAUTH2_SECURE_EXTRA)

    new_secure_extra = {
        "oauth2_client_info": {"id": "client2", "secret": "new-secret"},
    }
    config = _databricks_overwrite_config(host="workspace2.example.com")
    config["masked_encrypted_extra"] = json.dumps(new_secure_extra)
    database = import_database(config, overwrite=True)

    assert "workspace2.example.com" in database.sqlalchemy_uri
    assert json.loads(database.encrypted_extra) == new_secure_extra


def test_import_database_accepts_host_change_with_plain_encrypted_extra(
    mocker: MockerFixture, session: Session
) -> None:
    """An overwrite that changes the host and carries plain ``encrypted_extra``."""
    from superset.commands.database.importers.v1.utils import import_database

    _import_databricks_with_secure_extra(mocker, _DERIVED_OAUTH2_SECURE_EXTRA)

    config = _databricks_overwrite_config(host="workspace2.example.com")
    config["encrypted_extra"] = None
    database = import_database(config, overwrite=True)

    assert "workspace2.example.com" in database.sqlalchemy_uri
    assert database.encrypted_extra is None


@pytest.mark.parametrize("secure_extra", [None, {}])
def test_import_database_accepts_host_change_without_stored_secrets(
    mocker: MockerFixture, session: Session, secure_extra: dict[str, Any] | None
) -> None:
    """
    An overwrite that changes the host without Secure Extra is accepted when
    the connection stores no Secure Extra value to keep.
    """
    from superset.commands.database.importers.v1.utils import import_database

    _import_databricks_with_secure_extra(mocker, secure_extra)

    config = _databricks_overwrite_config(host="workspace2.example.com")
    database = import_database(config, overwrite=True)

    assert "workspace2.example.com" in database.sqlalchemy_uri
    assert database.password == "token2"  # noqa: S105


DATASET_FILE = "datasets/imported_dataset.yaml"


def database_bundle(max_span_weeks: int) -> dict[str, str]:
    import yaml

    from tests.integration_tests.fixtures.importexport import (
        database_config,
        dataset_config,
        metadata_files,
    )

    dataset = copy.deepcopy(dataset_config)
    dataset["extra"] = {
        "time_range_limits": {
            "schema_version": 1,
            "max_span": {"quantity": max_span_weeks, "time_grain": "P1W"},
            "max_look_back": None,
            "max_look_forward": None,
        }
    }
    return {
        "metadata.yaml": yaml.safe_dump(metadata_files["database"]),
        "databases/imported_database.yaml": yaml.safe_dump(database_config),
        DATASET_FILE: yaml.safe_dump(dataset),
    }


@pytest.fixture
def limits(mocker: MockerFixture, session: Session) -> None:
    from superset import security_manager
    from superset.connectors.sqla.models import SqlaTable

    set_limits_flag(mocker)
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": DEMO_GLOBAL})
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    SqlaTable.metadata.create_all(db.session.get_bind())


def count_rows() -> tuple[int, int]:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    return db.session.query(Database).count(), db.session.query(SqlaTable).count()


def test_import_v1_database_bundle_rejects_a_looser_dataset_extra(
    limits: None,
) -> None:
    """Reject a looser dataset atomically, then import a valid bundle."""
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.exceptions import CommandInvalidError

    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDatabasesCommand(database_bundle(13)).run()

    assert excinfo.value.normalized_messages()[DATASET_FILE] == {
        "extra": {
            "time_range_limits.max_span.quantity": [
                "Dataset maximum span must be 12 weeks or less."
            ]
        }
    }
    assert count_rows() == (0, 0)

    ImportDatabasesCommand(database_bundle(12)).run()
    assert count_rows() == (1, 1)


def test_import_v1_database_bundle_bad_global_is_unavailable(
    limits: None, mocker: MockerFixture
) -> None:
    """Reject an invalid global policy without persisting bundle objects."""
    from superset.commands.database.importers.dispatcher import (
        ImportDatabasesCommand,
    )
    from superset.time_range_limits.policy import TimeRangeLimitsUnavailableError

    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": {}})

    with pytest.raises(TimeRangeLimitsUnavailableError):
        ImportDatabasesCommand(database_bundle(12)).run()
    assert count_rows() == (0, 0)


def test_import_database_never_stores_a_mask_over_an_existing_db(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Overwriting a connection that has no stored value for a masked secret fails.

    A connection promoted by a dashboard bundle exists without its secrets, so
    there is nothing to reveal; storing the mask would make it the secret (QA
    OEF-SECRET-04). The schema asks for the value first; this is the backstop.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.commands.exceptions import ImportRefusedError
    from superset.constants import PASSWORD_MASK
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config_with_masked_encrypted_extra,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    # The promoted copy: same connection, no encrypted_extra.
    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    del config["masked_encrypted_extra"]
    existing = import_database(config)
    db.session.flush()

    masked = copy.deepcopy(database_config_with_masked_encrypted_extra)
    masked["masked_encrypted_extra"] = json.dumps(
        {"credentials_info": {"type": "service_account", "private_key": PASSWORD_MASK}}
    )
    with pytest.raises(ImportRefusedError, match="credentials_info.private_key"):
        import_database(masked, overwrite=True)

    assert existing.encrypted_extra is None


def _pem(passphrase: str) -> str:
    """A freshly generated RSA private key, PEM-encoded under ``passphrase``."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    return (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(passphrase.encode()),
        )
        .decode()
    )


EMBEDDED_PASSWORD = {"username": "EMBED_SVC", "password": "embedded-secret"}


def _snowflake_config(embedded_credentials: dict[str, str]) -> dict[str, object]:
    """A per-user OAuth2 Snowflake connection carrying an embedded credential."""
    return {
        "database_name": "imported_snowflake",
        "sqlalchemy_uri": "snowflake://base_user@account/db?warehouse=WH",
        "uuid": "6c1c5ee7-1d83-4f57-9a8e-1a2b3c4d5e6f",
        "version": "1.0.0",
        "extra": {},
        "impersonate_user": True,
        "masked_encrypted_extra": json.dumps(
            {
                "oauth2_client_info": {"id": "client", "secret": "client-secret"},
                "embedded_credentials": embedded_credentials,
            }
        ),
    }


def _store_snowflake_credential(mocker: MockerFixture) -> "Database":
    """Store the connection directly, whatever the flags."""
    from superset import security_manager
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    config = _snowflake_config(EMBEDDED_PASSWORD)
    existing = Database(
        database_name=config["database_name"],
        sqlalchemy_uri=config["sqlalchemy_uri"],
        uuid=UUID(str(config["uuid"])),
        impersonate_user=True,
        encrypted_extra=config["masked_encrypted_extra"],
    )
    db.session.add(existing)
    db.session.flush()
    return existing


def _masked_password() -> dict[str, str]:
    return {**EMBEDDED_PASSWORD, "password": PASSWORD_MASK}


@pytest.mark.parametrize("carries_secure_extra", [True, False])
@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_refuses_impersonation_off_with_embedded_credential(
    mocker: MockerFixture, session: Session, carries_secure_extra: bool
) -> None:
    """
    A file that turns impersonation off on a connection that keeps an embedded
    credential is refused with a 400, whether the file carries the credential or
    leaves the stored one attached; otherwise viewers run as the base account.
    """
    from superset.commands.database.importers.v1.utils import import_database
    from superset.commands.exceptions import ImportRefusedError

    existing = _store_snowflake_credential(mocker)

    config = {**_snowflake_config(_masked_password()), "impersonate_user": False}
    if not carries_secure_extra:
        del config["masked_encrypted_extra"]
    with pytest.raises(ImportRefusedError, match="Impersonate logged in user"):
        import_database(config, overwrite=True)

    assert existing.impersonate_user is True


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_keeps_embedded_credential_with_impersonation_on(
    mocker: MockerFixture, session: Session
) -> None:
    """The same file with impersonation on imports and reveals the stored secret."""
    from superset.commands.database.importers.v1.utils import import_database

    _store_snowflake_credential(mocker)

    database = import_database(_snowflake_config(_masked_password()), overwrite=True)

    stored = json.loads(database.encrypted_extra)["embedded_credentials"]
    assert stored == EMBEDDED_PASSWORD


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=False)
def test_import_database_refuses_changed_embedded_credential_when_flag_off(
    mocker: MockerFixture, session: Session
) -> None:
    """
    With the fallback off nothing validates a credential, so a new or changed
    one is refused with a 400, as the API refuses it; the stored one stays.
    """
    from superset.commands.database.importers.v1.utils import import_database
    from superset.commands.exceptions import ImportRefusedError

    existing = _store_snowflake_credential(mocker)

    with pytest.raises(ImportRefusedError, match="fallback is turned off"):
        import_database(_snowflake_config({"username": "OTHER"}), overwrite=True)

    stored = json.loads(existing.encrypted_extra)["embedded_credentials"]
    assert stored == EMBEDDED_PASSWORD


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=False)
def test_import_database_keeps_unchanged_embedded_credential_when_flag_off(
    mocker: MockerFixture, session: Session
) -> None:
    """Re-importing the stored credential unchanged still works with the flag off."""
    from superset.commands.database.importers.v1.utils import import_database

    _store_snowflake_credential(mocker)

    database = import_database(_snowflake_config(_masked_password()), overwrite=True)

    stored = json.loads(database.encrypted_extra)["embedded_credentials"]
    assert stored == EMBEDDED_PASSWORD


def test_import_database_refuses_a_mask_in_plain_encrypted_extra(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A connection already storing a mask exports it as plain `encrypted_extra`,
    which the schema does not check, so it must not be stored as the secret.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.commands.exceptions import ImportRefusedError
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config_with_masked_encrypted_extra,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    config = copy.deepcopy(database_config_with_masked_encrypted_extra)
    del config["masked_encrypted_extra"]
    config["encrypted_extra"] = json.dumps(
        {"credentials_info": {"private_key": PASSWORD_MASK}}
    )

    with pytest.raises(ImportRefusedError) as excinfo:
        import_database(config)
    assert "$.credentials_info.private_key" in str(excinfo.value)


def test_an_unparseable_stored_secure_extra_is_refused_not_a_server_error() -> None:
    """
    With the fallback off, an imported credential is compared with the stored one.
    A stored Secure Extra that doesn't parse can't match, so the import is refused
    (a 400) rather than failing on the parse (a 500).
    """
    from superset.commands.database.importers.v1.utils import (
        _refuse_embedded_credentials_while_disabled,
    )
    from superset.commands.exceptions import ImportRefusedError
    from superset.models.core import Database

    existing = Database(sqlalchemy_uri="sqlite://", encrypted_extra="{not json")

    with pytest.raises(ImportRefusedError):
        _refuse_embedded_credentials_while_disabled(
            "imported", {"username": "svc", "password": "pw"}, existing
        )


EMBEDDED_KEYPAIR = {
    "username": "EMBED_SVC",
    "auth_method": "keypair",
    "privatekey_body": _pem("passphrase"),
    "privatekey_pass": "passphrase",
}


def _import_snowflake_with_stored_keypair(mocker: MockerFixture) -> "Database":
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    existing = import_database(_snowflake_config(EMBEDDED_KEYPAIR))
    db.session.flush()
    return existing


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_refuses_embedded_credential_missing_private_key(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite whose embedded key-pair credential leaves out the private key
    is refused, naming the key, and the stored key stays.

    The dialog and the API refuse the same half-filled credential; without this
    the import replaced the stored credential with one no viewer can log in with.
    """
    from superset.commands.database.importers.v1.utils import import_database

    existing = _import_snowflake_with_stored_keypair(mocker)

    half_filled = {
        "username": "EMBED_SVC",
        "auth_method": "keypair",
        "privatekey_pass": PASSWORD_MASK,
    }
    with pytest.raises(
        ImportFailedError, match=r"\$\.embedded_credentials\.privatekey_body"
    ):
        import_database(_snowflake_config(half_filled), overwrite=True)

    stored = json.loads(existing.encrypted_extra)["embedded_credentials"]
    assert stored == EMBEDDED_KEYPAIR


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
@pytest.mark.parametrize(
    "secure_extra_key", ["masked_encrypted_extra", "encrypted_extra"]
)
def test_import_database_refuses_embedded_credential_as_a_json_string(
    mocker: MockerFixture, session: Session, secure_extra_key: str
) -> None:
    """
    The value is stored as sent and a string is refused at query time, so however
    complete the JSON inside it, an overwrite would lose a working credential.
    """
    from superset.commands.database.importers.v1.utils import import_database

    existing = _import_snowflake_with_stored_keypair(mocker)

    config = _snowflake_config(EMBEDDED_KEYPAIR)
    del config["masked_encrypted_extra"]
    config[secure_extra_key] = json.dumps(
        {
            "oauth2_client_info": {"id": "client", "secret": "client-secret"},
            "embedded_credentials": json.dumps({"username": "svc", "password": "pw"}),
        }
    )
    with pytest.raises(ImportFailedError, match="invalid or incomplete"):
        import_database(config, overwrite=True)

    stored = json.loads(existing.encrypted_extra)["embedded_credentials"]
    assert stored == EMBEDDED_KEYPAIR


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_refuses_new_db_with_incomplete_embedded_credential(
    mocker: MockerFixture, session: Session
) -> None:
    """A new connection can't be created with a half-filled credential either."""
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    with pytest.raises(ImportFailedError, match=r"\$\.embedded_credentials\.password"):
        import_database(_snowflake_config({"username": "EMBED_SVC"}))

    assert db.session.query(Database).count() == 0


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_keeps_complete_embedded_credential_on_overwrite(
    mocker: MockerFixture, session: Session
) -> None:
    """A complete credential, its secrets masked, overwrites and reveals as before."""
    from superset.commands.database.importers.v1.utils import import_database

    _import_snowflake_with_stored_keypair(mocker)

    masked = {
        **EMBEDDED_KEYPAIR,
        "privatekey_body": PASSWORD_MASK,
        "privatekey_pass": PASSWORD_MASK,
    }
    database = import_database(_snowflake_config(masked), overwrite=True)

    stored = json.loads(database.encrypted_extra)["embedded_credentials"]
    assert stored == EMBEDDED_KEYPAIR


def test_import_database_checks_masks_with_the_incoming_engine(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite moving to another engine is checked against that engine's paths.

    The stored engine's paths would not list the new engine's secret, so its mask
    would be stored as the credential.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    config = {
        "database_name": "moved_connection",
        "sqlalchemy_uri": "postgresql://user@host/db",
        "uuid": "7d2c1ee7-1d83-4f57-9a8e-1a2b3c4d5e6f",
        "version": "1.0.0",
        "extra": {},
    }
    existing = import_database(copy.deepcopy(config))
    db.session.flush()

    moved = {
        **copy.deepcopy(config),
        "sqlalchemy_uri": "snowflake://user:new-pw@account/db",
        # Only the incoming engine lists this secret. Every engine lists the
        # embedded credential's paths, so those would not tell the engines apart.
        "masked_encrypted_extra": json.dumps(
            {"auth_params": {"privatekey_body": PASSWORD_MASK}}
        ),
    }
    with pytest.raises(ImportFailedError, match=r"\$\.auth_params\.privatekey_body"):
        import_database(moved, overwrite=True)

    assert existing.encrypted_extra is None


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_refuses_incomplete_credential_in_plain_encrypted_extra(
    mocker: MockerFixture, session: Session
) -> None:
    """The completeness check also covers a file with only ``encrypted_extra``."""
    from superset.commands.database.importers.v1.utils import import_database

    existing = _import_snowflake_with_stored_keypair(mocker)

    config = _snowflake_config(EMBEDDED_KEYPAIR)
    del config["masked_encrypted_extra"]
    config["encrypted_extra"] = json.dumps({"embedded_credentials": {"username": "u"}})
    with pytest.raises(ImportFailedError, match=r"\$\.embedded_credentials\.password"):
        import_database(config, overwrite=True)

    stored = json.loads(existing.encrypted_extra)["embedded_credentials"]
    assert stored == EMBEDDED_KEYPAIR


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_does_not_count_a_mask_as_an_embedded_password(
    mocker: MockerFixture, session: Session
) -> None:
    """The completeness check would take the mask for a present password."""
    from superset.commands.database.importers.v1.utils import import_database

    existing = _import_snowflake_with_stored_keypair(mocker)

    config = _snowflake_config(EMBEDDED_KEYPAIR)
    del config["masked_encrypted_extra"]
    config["encrypted_extra"] = json.dumps(
        {
            "oauth2_client_info": {"id": "client", "secret": "client-secret"},
            "embedded_credentials": {"username": "svc", "password": PASSWORD_MASK},
        }
    )
    with pytest.raises(ImportFailedError, match=r"\$\.embedded_credentials\.password"):
        import_database(config, overwrite=True)

    stored = json.loads(existing.encrypted_extra)["embedded_credentials"]
    assert stored == EMBEDDED_KEYPAIR


def _store_snowflake_keypair(
    mocker: MockerFixture, keypair: dict[str, str]
) -> "Database":
    from superset import security_manager
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    config = _snowflake_config(keypair)
    existing = Database(
        database_name=config["database_name"],
        sqlalchemy_uri=config["sqlalchemy_uri"],
        uuid=UUID(str(config["uuid"])),
        impersonate_user=True,
        encrypted_extra=config["masked_encrypted_extra"],
    )
    db.session.add(existing)
    db.session.flush()
    return existing


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_refuses_embedded_key_with_wrong_passphrase(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A key pair whose passphrase doesn't open its key is refused with a 400, as
    the API refuses it, instead of breaking every embedded chart later; the
    stored key stays.
    """
    from superset.commands.database.importers.v1.utils import import_database
    from superset.commands.exceptions import ImportRefusedError

    keypair = {
        "username": "EMBED_SVC",
        "auth_method": "keypair",
        "privatekey_body": _pem("passphrase"),
        "privatekey_pass": "passphrase",
    }
    existing = _store_snowflake_keypair(mocker, keypair)

    wrong = {**keypair, "privatekey_body": PASSWORD_MASK, "privatekey_pass": "wrong"}
    with pytest.raises(ImportRefusedError, match="private key could not be read"):
        import_database(_snowflake_config(wrong), overwrite=True)

    stored = json.loads(existing.encrypted_extra)["embedded_credentials"]
    assert stored == keypair


@with_feature_flags(EMBEDDED_SUPERSET=True, EMBEDDED_CREDENTIAL_FALLBACK=True)
def test_import_database_keeps_readable_embedded_key(
    mocker: MockerFixture, session: Session
) -> None:
    """A key pair that decodes, its secrets masked, re-imports as before."""
    from superset.commands.database.importers.v1.utils import import_database

    keypair = {
        "username": "EMBED_SVC",
        "auth_method": "keypair",
        "privatekey_body": _pem("passphrase"),
        "privatekey_pass": "passphrase",
    }
    _store_snowflake_keypair(mocker, keypair)

    masked = {
        **keypair,
        "privatekey_body": PASSWORD_MASK,
        "privatekey_pass": PASSWORD_MASK,
    }
    database = import_database(_snowflake_config(masked), overwrite=True)

    assert json.loads(database.encrypted_extra)["embedded_credentials"] == keypair


@pytest.mark.parametrize("force_ctas_schema", ["ctas_schema", None])
def test_database_export_import_round_trip_force_ctas_schema(
    mocker: MockerFixture, session: Session, force_ctas_schema: str | None
) -> None:
    """
    ``force_ctas_schema`` survives an export/import round trip, and is left out
    of the export when unset so older versions can still import the bundle.
    """
    import yaml

    from superset import security_manager
    from superset.commands.database.export import ExportDatabasesCommand
    from superset.commands.database.importers.v1.utils import import_database
    from superset.databases.schemas import ImportV1DatabaseSchema
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    original = Database(
        database_name="ctas_db",
        sqlalchemy_uri="postgresql://user:pass@host1/db",
        allow_ctas=True,
        force_ctas_schema=force_ctas_schema,
    )
    db.session.add(original)
    db.session.flush()

    exported = yaml.safe_load(
        ExportDatabasesCommand._file_content(original)  # pylint: disable=protected-access
    )
    if force_ctas_schema is None:
        assert "force_ctas_schema" not in exported
    else:
        assert exported["force_ctas_schema"] == force_ctas_schema

    config = ImportV1DatabaseSchema().load(exported)

    db.session.delete(original)
    db.session.flush()

    imported = import_database(config)
    assert imported.force_ctas_schema == force_ctas_schema


def test_import_command_reports_failed_deferred_data_load(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A data load that fails after the bundle's files are imported is reported
    against its dataset file and database, like a failure during the import
    step: a database error is a 400 with connection text and a reference.
    """
    from types import SimpleNamespace

    import yaml
    from sqlalchemy.exc import OperationalError

    from superset import security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.dataset.importers.v1 import utils
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.connectors.sqla.models import SqlaTable
    from superset.databases.error_provenance import mark_database_engine_error
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import (
        database_config,
        dataset_config,
        metadata_files,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    dataset = copy.deepcopy(dataset_config)
    dataset["data"] = "https://example.com/data.csv"
    contents = {
        "metadata.yaml": yaml.safe_dump(metadata_files["database"]),
        "databases/imported_database.yaml": yaml.safe_dump(database_config),
        "datasets/imported_dataset.yaml": yaml.safe_dump(dataset),
    }
    mocker.patch.object(Database, "has_table", return_value=False)
    mocker.patch.object(utils, "_loads_inside_transaction", return_value=False)
    mocker.patch.object(utils, "_drop_table")
    error = OperationalError(None, None, Exception("secret-driver-text"))
    # Raised by the destination connection's engine, which marks its errors.
    mark_database_engine_error(SimpleNamespace(sqlalchemy_exception=error))
    load_data = mocker.patch.object(utils, "load_data", side_effect=error)

    with pytest.raises(ImportAssetError) as excinfo:
        ImportDatabasesCommand(contents).run()

    load_data.assert_called_once()
    assert excinfo.value.__cause__ is error
    assert excinfo.value.status == 400
    assert (
        "Could not import datasets/imported_dataset.yaml "
        '(database "imported_database").' in excinfo.value.message
    )
    assert "A database operation failed." in excinfo.value.message
    assert "database bundle" not in excinfo.value.message
    assert "Reference: " in excinfo.value.message
    assert "secret-driver-text" not in excinfo.value.message


def test_get_all_schema_names_with_retry_skips_deferred_sign_in(
    mocker: MockerFixture,
) -> None:
    """
    A deferred OAuth2 sign-in is not transient, so listing schemas is not
    retried (which would hit the same deferral again); a transient error is.
    """
    from superset.commands.database.utils import _get_all_schema_names_with_retry
    from superset.db_engine_specs.base import GenericDBException
    from superset.exceptions import OAuth2DanceDeferredError

    database = mocker.MagicMock()
    database.get_all_schema_names.side_effect = OAuth2DanceDeferredError("deferred")
    with pytest.raises(OAuth2DanceDeferredError):
        _get_all_schema_names_with_retry(database, None)
    assert database.get_all_schema_names.call_count == 1

    database.get_all_schema_names.reset_mock()
    database.get_all_schema_names.side_effect = [GenericDBException(), {"main"}]
    assert _get_all_schema_names_with_retry(database, None) == {"main"}
    assert database.get_all_schema_names.call_count == 2


def test_add_pvm_in_savepoint_is_discarded_by_outer_rollback_on_sqlite(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    With no earlier write, SQLite would commit on release of the first
    savepoint. A later failure rolling back the caller's transaction must
    still discard that permission.
    """
    from superset import security_manager
    from superset.commands.database.utils import _add_pvm_in_savepoint

    _add_database()
    db.session.commit()  # start from a clean, transaction-free connection

    _add_pvm_in_savepoint(db.session, security_manager, "catalog_access", "[db].[a]")
    db.session.rollback()

    assert (
        security_manager.find_permission_view_menu("catalog_access", "[db].[a]") is None
    )
