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
Import commands and keys the schemas do not declare (apache/superset#38779).

An export from another Superset version can carry keys this version does not
know (e.g. ``cluster`` in a database YAML). By default they still fail the
import; with ``ignore_unknown_fields`` they are dropped and reported as
warnings, while real validation errors keep failing.
"""

import copy
from typing import Any

import pytest
import yaml
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from tests.integration_tests.fixtures.importexport import (
    database_config,
    database_metadata_config,
    dataset_config,
    dataset_metadata_config,
)

DATABASE_FILE = "databases/imported_database.yaml"
DATASET_FILE = "datasets/imported_dataset.yaml"


def _database_contents(**extra_keys: Any) -> dict[str, str]:
    config = {**copy.deepcopy(database_config), **extra_keys}
    return {
        "metadata.yaml": yaml.safe_dump(database_metadata_config),
        DATABASE_FILE: yaml.safe_dump(config),
    }


@pytest.fixture
def database_tables(session: Session) -> Session:
    from superset.connectors.sqla.models import SqlaTable

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    return session


def test_unknown_field_fails_by_default(database_tables: Session) -> None:
    """(a) Default behaviour is unchanged: the 422 names the unknown field."""
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.exceptions import CommandInvalidError

    command = ImportDatabasesCommand(_database_contents(cluster="x"))
    with pytest.raises(CommandInvalidError) as excinfo:
        command.validate()

    assert excinfo.value.status == 422
    assert excinfo.value.normalized_messages() == {
        DATABASE_FILE: {"cluster": ["Unknown field."]}
    }
    assert "cluster" in excinfo.value.message
    assert command.warnings == []


def test_unknown_field_ignored_when_flag_set(
    mocker: MockerFixture, database_tables: Session
) -> None:
    """(b) With the flag the import succeeds and the dropped key is a warning."""
    from superset import db, security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)

    command = ImportDatabasesCommand(
        _database_contents(cluster="x"), ignore_unknown_fields=True
    )
    command.run()

    assert command.warnings == [f"{DATABASE_FILE}: cluster"]
    assert "cluster" not in command._configs[DATABASE_FILE]
    database = db.session.query(Database).one()
    assert str(database.uuid) == database_config["uuid"]


def test_unknown_field_with_real_error_fails_only_on_real_error(
    database_tables: Session,
) -> None:
    """(c) Dropping unknown fields never hides a real error."""
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.exceptions import CommandInvalidError

    command = ImportDatabasesCommand(
        _database_contents(cluster="x", uuid="not-a-uuid"),
        ignore_unknown_fields=True,
    )
    with pytest.raises(CommandInvalidError) as excinfo:
        command.validate()

    assert excinfo.value.normalized_messages() == {
        DATABASE_FILE: {"uuid": ["Not a valid UUID."]}
    }
    assert "cluster" not in excinfo.value.message
    assert command.warnings == [f"{DATABASE_FILE}: cluster"]


def test_unknown_field_in_dataset_column_is_stripped(
    database_tables: Session,
) -> None:
    """(d) Unknown keys inside a list of nested schemas are removed by index."""
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand

    config = copy.deepcopy(dataset_config)
    config["columns"].append(
        {"column_name": "other", "type": "STRING", "future_option": True}
    )
    contents = {
        "metadata.yaml": yaml.safe_dump(dataset_metadata_config),
        "databases/imported_database.yaml": yaml.safe_dump(database_config),
        DATASET_FILE: yaml.safe_dump(config),
    }

    command = ImportDatasetsCommand(contents, ignore_unknown_fields=True)
    command.validate()

    assert command.warnings == [f"{DATASET_FILE}: columns.1.future_option"]
    columns = command._configs[DATASET_FILE]["columns"]
    assert [column["column_name"] for column in columns] == ["cnt", "other"]
    assert "future_option" not in columns[1]


@pytest.mark.parametrize(
    "unknown_in",
    [
        pytest.param("databases/", id="unknown-in-database-file"),
        # The "already exists" check reads the dashboard's own config, which is
        # only available because an unknown-fields-only file is still kept.
        pytest.param("dashboards/", id="unknown-in-dashboard-file"),
    ],
)
def test_existing_dashboard_reports_unknown_field_and_overwrite_together(
    mocker: MockerFixture, session: Session, unknown_in: str
) -> None:
    """(e) Without the flag, the same 422 lists the unknown field *and* the
    "already exists" error, so the user can resolve both at once."""
    from superset import db, security_manager
    from superset.commands.dashboard.importers.v1 import ImportDashboardsCommand
    from superset.commands.exceptions import CommandInvalidError
    from superset.models.slice import Slice
    from tests.integration_tests.fixtures.importexport import (
        dashboard_metadata_config,
    )
    from tests.unit_tests.fixtures.assets_configs import (
        charts_config_1,
        dashboards_config_1,
        databases_config,
        datasets_config,
    )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    configs = {
        **copy.deepcopy(databases_config),
        **copy.deepcopy(datasets_config),
        **copy.deepcopy(charts_config_1),
        **copy.deepcopy(dashboards_config_1),
    }
    ImportDashboardsCommand._import(copy.deepcopy(configs), overwrite=True)
    db.session.commit()

    database_file = next(iter(databases_config))
    dashboard_file = next(iter(dashboards_config_1))
    unknown_file = database_file if unknown_in == "databases/" else dashboard_file
    configs[unknown_file]["cluster"] = "x"
    contents = {
        "metadata.yaml": yaml.safe_dump(dashboard_metadata_config),
        **{file_name: yaml.safe_dump(config) for file_name, config in configs.items()},
    }

    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDashboardsCommand(contents).validate()

    unknown_errors = [
        ex.messages[unknown_file]
        for ex in excinfo.value._exceptions
        if ex.messages.get(unknown_file) == {"cluster": ["Unknown field."]}
    ]
    overwrite_errors = [
        ex.messages[dashboard_file]
        for ex in excinfo.value._exceptions
        if "overwrite=true" in str(ex.messages.get(dashboard_file, ""))
    ]
    assert len(unknown_errors) == 1
    assert overwrite_errors == [
        "Dashboard already exists and `overwrite=true` was not passed"
    ]
    assert "Unknown field." in excinfo.value.message
    assert "overwrite=true" in excinfo.value.message


@pytest.mark.parametrize("ignore_unknown_fields", [False, True])
def test_assets_command_threads_ignore_unknown_fields(
    database_tables: Session, ignore_unknown_fields: bool
) -> None:
    """``ImportAssetsCommand`` honours the flag the same way."""
    from superset.commands.exceptions import CommandInvalidError
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    contents = {
        "metadata.yaml": yaml.safe_dump({**database_metadata_config, "type": "assets"}),
        DATABASE_FILE: yaml.safe_dump({**database_config, "cluster": "x"}),
    }
    command = ImportAssetsCommand(contents, ignore_unknown_fields=ignore_unknown_fields)

    if ignore_unknown_fields:
        command.validate()
        assert command.warnings == [f"{DATABASE_FILE}: cluster"]
        assert "cluster" not in command._configs[DATABASE_FILE]
    else:
        with pytest.raises(CommandInvalidError) as excinfo:
            command.validate()
        assert excinfo.value.normalized_messages() == {
            DATABASE_FILE: {"cluster": ["Unknown field."]}
        }
        assert command.warnings == []


def test_warnings_reset_between_validations(database_tables: Session) -> None:
    """Running validate() twice does not duplicate warnings."""
    from superset.commands.database.importers.v1 import ImportDatabasesCommand

    command = ImportDatabasesCommand(
        _database_contents(cluster="x"), ignore_unknown_fields=True
    )
    command.validate()
    command.validate()
    assert command.warnings == [f"{DATABASE_FILE}: cluster"]
