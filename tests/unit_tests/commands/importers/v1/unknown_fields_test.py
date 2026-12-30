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
Import commands and keys the schemas do not declare, e.g. from an export made by
another Superset version.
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


def test_unknown_fields_fail_by_default(database_tables: Session) -> None:
    """The 422 lists the unknown fields of every file under one key."""
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.exceptions import CommandInvalidError

    other_file = "databases/other.yaml"
    other_config = {
        **database_config,
        "uuid": "7ff1d5b3-4b0f-4c6a-9d2f-9c8b7a6e5d4c",
        "extra": {"region": "y"},
    }
    command = ImportDatabasesCommand(
        {**_database_contents(cluster="x"), other_file: yaml.safe_dump(other_config)}
    )
    with pytest.raises(CommandInvalidError) as excinfo:
        command.validate()

    assert excinfo.value.status == 422
    assert excinfo.value.normalized_messages() == {
        "unknown_fields": [f"{DATABASE_FILE}: cluster", f"{other_file}: extra.region"]
    }
    assert "cluster" in excinfo.value.message
    assert command.warnings == []


@pytest.mark.parametrize("ignore_unknown_fields", [False, True])
@pytest.mark.parametrize(
    "invalid, file_error",
    [
        pytest.param(
            {"uuid": "not-a-uuid"},
            {"uuid": ["Not a valid UUID."]},
            id="field-error",
        ),
        # marshmallow skips schema-level validators while any field error
        # exists, so they must run once the unknown field is out of the way
        pytest.param(
            {"sqlalchemy_uri": "postgresql://user:XXXXXXXXXX@host1"},
            {"_schema": ["Must provide a password for the database"]},
            id="schema-error",
        ),
    ],
)
def test_real_errors_are_reported_alongside_unknown_fields(
    database_tables: Session,
    ignore_unknown_fields: bool,
    invalid: dict[str, Any],
    file_error: dict[str, list[str]],
) -> None:
    """A real error keeps the file's slot, with or without the flag; the
    unknown field is reported apart (flag off) or as a warning (flag on)."""
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.commands.exceptions import CommandInvalidError

    command = ImportDatabasesCommand(
        _database_contents(cluster="x", **invalid),
        ignore_unknown_fields=ignore_unknown_fields,
    )
    with pytest.raises(CommandInvalidError) as excinfo:
        command.validate()

    unknown = [f"{DATABASE_FILE}: cluster"]
    expected: dict[str, Any] = {DATABASE_FILE: file_error}
    if not ignore_unknown_fields:
        expected["unknown_fields"] = unknown
    assert excinfo.value.normalized_messages() == expected
    assert command.warnings == []


def test_unknown_fields_ignored_when_flag_set(
    mocker: MockerFixture, database_tables: Session
) -> None:
    """With the flag the import succeeds and the dropped keys are warnings."""
    from superset import db, security_manager
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)

    command = ImportDatabasesCommand(
        _database_contents(cluster="x", extra={"region": "y"}),
        ignore_unknown_fields=True,
    )
    configs, warnings = command._validated_configs()
    command.run()

    assert sorted(command.warnings) == [
        f"{DATABASE_FILE}: cluster",
        f"{DATABASE_FILE}: extra.region",
    ]
    assert sorted(warnings) == sorted(command.warnings)
    config = configs[DATABASE_FILE]
    assert "cluster" not in config
    assert "region" not in config["extra"]
    database = db.session.query(Database).one()
    assert str(database.uuid) == database_config["uuid"]


def test_ignore_unknown_fields_keeps_keys_renamed_by_pre_load(
    database_tables: Session,
) -> None:
    """Legacy keys that ``@pre_load`` renames are not unknown and survive."""
    from superset.commands.database.importers.v1 import ImportDatabasesCommand

    config = {**database_config, "allow_file_upload": True, "cluster": "x"}
    del config["allow_csv_upload"]
    config["extra"] = {"schemas_allowed_for_file_upload": ["public"]}
    contents = {
        "metadata.yaml": yaml.safe_dump(database_metadata_config),
        DATABASE_FILE: yaml.safe_dump(config),
    }

    command = ImportDatabasesCommand(contents, ignore_unknown_fields=True)
    configs, warnings = command._validated_configs()
    command.validate()

    assert command.warnings == []
    assert warnings == [f"{DATABASE_FILE}: cluster"]
    loaded = configs[DATABASE_FILE]
    assert loaded["allow_csv_upload"] is True
    assert loaded["extra"] == {"schemas_allowed_for_csv_upload": ["public"]}


def test_unknown_field_in_dataset_column_is_stripped(
    database_tables: Session,
) -> None:
    """Unknown keys inside a list of nested schemas are removed by index."""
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
    configs, warnings = command._validated_configs()
    command.validate()

    assert command.warnings == []
    assert warnings == [f"{DATASET_FILE}: columns.1.future_option"]
    columns = configs[DATASET_FILE]["columns"]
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
    """The same 422 lists the unknown field and the "already exists" error."""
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

    messages = excinfo.value.normalized_messages()
    assert messages["unknown_fields"] == [f"{unknown_file}: cluster"]
    assert messages[dashboard_file] == (
        "Dashboard already exists and `overwrite=true` was not passed"
    )
    assert "cluster" in excinfo.value.message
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
        configs, warnings = command._validated_configs()
        command.validate()
        assert command.warnings == []
        assert warnings == [f"{DATABASE_FILE}: cluster"]
        assert "cluster" not in configs[DATABASE_FILE]
    else:
        with pytest.raises(CommandInvalidError) as excinfo:
            command.validate()
        assert excinfo.value.normalized_messages() == {
            "unknown_fields": [f"{DATABASE_FILE}: cluster"]
        }
        assert command.warnings == []


def test_warnings_reset_between_validations(database_tables: Session) -> None:
    """Parsing the same bundle twice does not duplicate warnings."""
    from superset.commands.database.importers.v1 import ImportDatabasesCommand

    command = ImportDatabasesCommand(
        _database_contents(cluster="x"), ignore_unknown_fields=True
    )
    _, first = command._validated_configs()
    _, second = command._validated_configs()
    command.validate()
    command.validate()
    assert first == [f"{DATABASE_FILE}: cluster"]
    assert second == first
    assert command.warnings == []
