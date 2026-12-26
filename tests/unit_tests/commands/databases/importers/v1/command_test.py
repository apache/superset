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

import copy
import json  # noqa: TID251
from typing import Any

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from tests.unit_tests.fixtures.assets_configs import databases_config


def test_import_database_with_encrypted_extra(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test that databases are imported with their encrypted extra info when available.
    """
    from superset import db, security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member
    configs = copy.deepcopy(databases_config)
    configs["databases/examples.yaml"]["encrypted_extra"] = json.dumps(
        {"secret": "info"},
    )

    ImportDatabasesCommand._import(configs)
    uuid = configs["databases/examples.yaml"]["uuid"]
    database = db.session.query(Database).filter_by(uuid=uuid).one()
    assert database.encrypted_extra == '{"secret": "info"}'


def test_import_mask_password(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test that passwords are masked when importing databases.
    """
    from superset import db, security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.models.core import Database

    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    mocker.patch.object(security_manager, "can_access", return_value=True)

    configs: dict[str, dict[str, Any]] = {
        "databases/examples.yaml": {
            "database_name": "examples",
            "sqlalchemy_uri": "postgresql://user:password@localhost:5432/superset",
            "cache_timeout": None,
            "expose_in_sqllab": True,
            "allow_run_async": False,
            "allow_ctas": False,
            "allow_cvas": False,
            "extra": {},
            "uuid": "a2dc77af-e654-49bb-b321-40f6b559a1ee",
            "version": "1.0.0",
            "password": None,
            "allow_csv_upload": False,
        },
    }

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    ImportDatabasesCommand._import(configs)
    uuid = configs["databases/examples.yaml"]["uuid"]
    database = db.session.query(Database).filter_by(uuid=uuid).one()
    assert (
        database.sqlalchemy_uri
        == "postgresql://user:XXXXXXXXXX@localhost:5432/superset"
    )
    assert database.password == "password"  # noqa: S105


def test_import_database_with_password_in_config(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test that passwords in the YAML config are used when importing databases.
    """
    from superset import db, security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.models.core import Database

    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    mocker.patch.object(security_manager, "can_access", return_value=True)

    configs: dict[str, dict[str, Any]] = {
        "databases/examples.yaml": {
            "database_name": "examples_with_password",
            "sqlalchemy_uri": "postgresql://user:XXXXXXXXXX@localhost:5432/superset",
            "cache_timeout": None,
            "expose_in_sqllab": True,
            "allow_run_async": False,
            "allow_ctas": False,
            "allow_cvas": False,
            "extra": {},
            "uuid": "b3dc77af-e654-49bb-b321-40f6b559a1ee",
            "version": "1.0.0",
            "password": "yaml_password",  # Password provided in YAML config
            "allow_csv_upload": False,
        },
    }

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    ImportDatabasesCommand._import(configs)
    uuid = configs["databases/examples.yaml"]["uuid"]
    database = db.session.query(Database).filter_by(uuid=uuid).one()
    assert database.password == "yaml_password"  # noqa: S105


def test_transient_schema_listing_failure_is_recovered_by_retry(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    A single transient failure while listing schemas for a connection must
    not permanently discard the schema_access grant for a schema that
    appeared on the live connection since the last successful sync. Before
    this fix, ``add_permissions()`` gave up on a catalog after one failed
    attempt at ``get_all_schema_names()`` -- even though the exception
    caught (``GenericDBException``, a bare alias for the built-in
    ``Exception``) does not distinguish a genuinely unlistable catalog from
    a one-off connector hiccup -- so a schema that needed a first-time grant
    during the failing attempt was never granted, silently, while the
    import still reported success.
    """
    from superset import db, security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)
    from superset.commands.database import utils

    add_permission_view_menu = mocker.spy(utils, "add_pvm")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)  # pylint: disable=no-member

    configs = copy.deepcopy(databases_config)

    # First import (existing=None): only "old_schema" exists on the live
    # target connection.
    mocker.patch.object(
        SqliteEngineSpec, "get_schema_names", return_value={"old_schema"}
    )
    ImportDatabasesCommand._import(copy.deepcopy(configs))
    add_permission_view_menu.reset_mock()

    # A new schema now exists, but the first attempt to list schemas for
    # this connection hits a transient failure (e.g. a driver hiccup right
    # after the schema was created). Re-importing with overwrite=True --
    # the only way to legitimately re-import an existing connection -- must
    # still end up granting the new schema once the retry succeeds.
    mocker.patch.object(
        SqliteEngineSpec,
        "get_schema_names",
        side_effect=[Exception("transient driver error"), {"old_schema", "new_schema"}],
    )
    ImportDatabasesCommand._import(copy.deepcopy(configs), overwrite=True)

    add_permission_view_menu.assert_any_call(
        db.session, security_manager, "schema_access", "[examples].[new_schema]"
    )


def test_import_database_security_failure_is_403(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    A security failure importing a database is a 403 naming the database,
    instead of a generic 500 DatabaseImportError.
    """

    from superset import db
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException
    from superset.models.core import Database

    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    mocker.patch(
        "superset.commands.database.importers.v1.utils.import_database",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="internal-detail",
                error_type=SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportDatabasesCommand._import(copy.deepcopy(databases_config), overwrite=True)

    assert caught.value.status == 403
    assert 'database "examples" (databases/examples.yaml)' in caught.value.message
    assert "internal-detail" not in caught.value.message


def test_import_database_invalid_dataset_is_400(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    An invalid related dataset is a 400 naming the dataset file and its
    database, instead of a generic 500 DatabaseImportError.
    """
    from marshmallow import ValidationError

    from superset import db, security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.models.core import Database
    from tests.unit_tests.fixtures.assets_configs import datasets_config

    mocker.patch.object(security_manager, "can_access", return_value=True)
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
    }
    mocker.patch(
        "superset.commands.database.importers.v1.import_dataset",
        side_effect=ValidationError("internal-detail"),
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportDatabasesCommand._import(configs)

    assert caught.value.status == 400
    assert "datasets/examples/video_game_sales.yaml" in caught.value.message
    assert 'database "examples"' in caught.value.message
    assert "internal-detail" not in caught.value.message


def test_import_database_metadata_write_failure_stays_500(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    A failure writing the database to Superset's metadata storage stays a 500
    with a reference, instead of a 400 pointing at the destination connection.
    """
    from sqlalchemy.exc import OperationalError

    from superset import db, security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.models.core import Database

    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    mocker.patch.object(security_manager, "can_access", return_value=True)
    Database.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    configs = copy.deepcopy(databases_config)
    configs["databases/examples.yaml"]["sqlalchemy_uri"] = "postgresql://user@host/db"
    flush = db.session.flush

    def fail_pending_writes(*args: Any, **kwargs: Any) -> None:
        if db.session.new:
            raise OperationalError(
                "INSERT INTO dbs",
                {},
                Exception("canceling statement due to statement timeout"),
            )
        flush(*args, **kwargs)

    mocker.patch.object(db.session, "flush", side_effect=fail_pending_writes)

    with pytest.raises(ImportAssetError) as caught:
        ImportDatabasesCommand._import(configs)

    assert isinstance(caught.value.__cause__, OperationalError)
    assert caught.value.status == 500
    assert 'database "examples" (databases/examples.yaml)' in caught.value.message
    assert "An unexpected error occurred" in caught.value.message
    assert "Reference: " in caught.value.message
    assert "connection" not in caught.value.message
