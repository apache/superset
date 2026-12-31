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

import yaml
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from superset.utils import json


def test_parse_extra_drops_malformed_schemas_allowed_for_csv_upload() -> None:
    from superset.commands.database.export import parse_extra

    extra = json.dumps(
        {
            "schemas_allowed_for_csv_upload": "[not-valid-json",
            "metadata_cache_timeout": {},
        }
    )

    assert parse_extra(extra) == {"metadata_cache_timeout": {}}


def test_parse_extra_decodes_schemas_allowed_for_csv_upload_string() -> None:
    from superset.commands.database.export import parse_extra

    extra = json.dumps({"schemas_allowed_for_csv_upload": '["a", "b"]'})

    assert parse_extra(extra) == {"schemas_allowed_for_csv_upload": ["a", "b"]}


def test_parse_extra_keeps_schemas_allowed_for_csv_upload_list() -> None:
    from superset.commands.database.export import parse_extra

    extra = json.dumps({"schemas_allowed_for_csv_upload": ["a"]})

    assert parse_extra(extra) == {"schemas_allowed_for_csv_upload": ["a"]}


def test_parse_extra_invalid_extra() -> None:
    from superset.commands.database.export import parse_extra

    assert parse_extra("{not-valid-json") == {}


def test_export_malformed_schemas_allowed_for_csv_upload_can_be_imported(
    mocker: MockerFixture, session: Session
) -> None:
    from superset import security_manager
    from superset.commands.database.export import ExportDatabasesCommand
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.models.core import Database
    from tests.integration_tests.fixtures.importexport import metadata_files

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    Database.metadata.create_all(engine)

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="sqlite://",
        extra=json.dumps(
            {
                "schemas_allowed_for_csv_upload": "[not-valid-json",
                "metadata_cache_timeout": {"schema_cache_timeout": 60},
            }
        ),
    )
    db.session.add(database)
    db.session.flush()

    exported = ExportDatabasesCommand._file_content(database)
    assert yaml.safe_load(exported)["extra"] == {
        "metadata_cache_timeout": {"schema_cache_timeout": 60}
    }

    contents = {
        "metadata.yaml": yaml.safe_dump(metadata_files["database"]),
        "databases/my_database.yaml": exported,
    }
    ImportDatabasesCommand(contents, overwrite=True).run()

    imported = db.session.query(Database).one()
    assert json.loads(imported.extra) == {
        "metadata_cache_timeout": {"schema_cache_timeout": 60}
    }
