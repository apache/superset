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
"""The database import step shared by the chart, dashboard, database and
dataset importers."""

from types import SimpleNamespace
from typing import Any

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.commands.importers.v1 import errors
from superset.commands.importers.v1.errors import import_databases, ImportAssetError
from superset.models.core import Database

FIRST_UUID = "b8a1ccd3-779d-4ab7-8ad8-9ab119d7fe89"
SECOND_UUID = "a2dc77af-e654-49bb-b321-40f6b559a1ee"


def _configs() -> dict[str, dict[str, Any]]:
    return {
        "databases/first.yaml": {
            "database_name": "first",
            "sqlalchemy_uri": "postgresql://user@first/db",
            "uuid": FIRST_UUID,
        },
        "datasets/first/table.yaml": {
            "table_name": "table",
            "uuid": "10808100-158b-42c4-842e-f32b99d88dfb",
            "database_uuid": FIRST_UUID,
        },
        "databases/second.yaml": {
            "database_name": "second",
            "sqlalchemy_uri": "mysql://user@second/db",
            "uuid": SECOND_UUID,
        },
    }


def _consume_config(config: dict[str, Any], **kwargs: Any) -> SimpleNamespace:
    """Stand in for ``import_database``, which pops fields from its config."""
    config.pop("sqlalchemy_uri")
    return SimpleNamespace(uuid=config["uuid"], id=int(config["uuid"][:1], 16))


@pytest.fixture
def import_database(mocker: MockerFixture, session: Session) -> Any:
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    return mocker.patch(
        "superset.commands.database.importers.v1.utils.import_database",
        side_effect=_consume_config,
    )


def test_import_databases_imports_every_database_file(import_database: Any) -> None:
    """Without a UUID filter, each ``databases/`` file is imported, in order."""
    configs = _configs()

    database_ids, database_configs = import_databases(configs)

    assert database_ids == {FIRST_UUID: 0xB, SECOND_UUID: 0xA}
    assert list(database_configs) == [FIRST_UUID, SECOND_UUID]
    assert [call.args[0] for call in import_database.call_args_list] == [
        configs["databases/first.yaml"],
        configs["databases/second.yaml"],
    ]
    import_database.assert_called_with(
        configs["databases/second.yaml"], overwrite=False, partial_secure_extra=False
    )


def test_import_databases_skips_databases_outside_the_filter(
    import_database: Any,
) -> None:
    """Only the databases named in ``database_uuids`` are imported."""
    configs = _configs()

    database_ids, database_configs = import_databases(configs, {SECOND_UUID})

    assert database_ids == {SECOND_UUID: 0xA}
    assert list(database_configs) == [SECOND_UUID]
    import_database.assert_called_once()
    assert "sqlalchemy_uri" in configs["databases/first.yaml"]

    assert import_databases(_configs(), set()) == ({}, {})


def test_import_databases_keeps_config_from_before_the_import(
    import_database: Any,
) -> None:
    """The returned config is the copy taken before the importer consumed it."""
    configs = _configs()

    _, database_configs = import_databases(configs, {FIRST_UUID})

    assert "sqlalchemy_uri" not in configs["databases/first.yaml"]
    assert database_configs[FIRST_UUID] == {
        "database_name": "first",
        "sqlalchemy_uri": "postgresql://user@first/db",
        "uuid": FIRST_UUID,
    }


@pytest.mark.parametrize("overwrite", [False, True])
def test_import_databases_passes_options_through(
    mocker: MockerFixture, import_database: Any, overwrite: bool
) -> None:
    """A stored connection describes a failure only when it is not overwritten."""
    context = mocker.spy(errors, "import_error_context")
    configs = _configs()

    import_databases(
        configs, {FIRST_UUID}, overwrite=overwrite, partial_secure_extra=True
    )

    import_database.assert_called_once_with(
        configs["databases/first.yaml"],
        overwrite=overwrite,
        partial_secure_extra=True,
    )
    context.assert_called_once_with(
        "databases/first.yaml",
        {
            "database_name": "first",
            "sqlalchemy_uri": "postgresql://user@first/db",
            "uuid": FIRST_UUID,
        },
        use_existing=not overwrite,
    )


def test_import_databases_reports_failure_against_the_database_file(
    import_database: Any,
) -> None:
    """A failed import names the database and its file, and stops the loop."""
    import_database.side_effect = ValidationError("internal-detail")

    with pytest.raises(ImportAssetError) as caught:
        import_databases(_configs())

    assert caught.value.status == 400
    assert 'database "first" (databases/first.yaml)' in caught.value.message
    assert "internal-detail" not in caught.value.message
    import_database.assert_called_once()
