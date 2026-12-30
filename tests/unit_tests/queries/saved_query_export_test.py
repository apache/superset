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
# pylint: disable=import-outside-toplevel, unused-argument

import pytest
import yaml
from sqlalchemy.orm.session import Session

from superset import db


@pytest.mark.parametrize("template_parameters", ['{"region": "emea"}', None])
def test_saved_query_template_parameters_round_trip(
    session: Session, template_parameters: str | None
) -> None:
    """Export then import keeps a saved query's Jinja parameters."""
    from superset.commands.query.export import ExportSavedQueriesCommand
    from superset.models.core import Database
    from superset.models.sql_lab import SavedQuery
    from superset.queries.saved_queries.schemas import ImportV1SavedQuerySchema

    SavedQuery.metadata.create_all(db.session.get_bind())
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    saved_query = SavedQuery(
        database=database,
        label="by region",
        sql="SELECT * FROM t WHERE region = '{{ region }}'",
        template_parameters=template_parameters,
    )
    db.session.add(saved_query)
    db.session.flush()

    payload = yaml.safe_load(ExportSavedQueriesCommand._file_content(saved_query))
    # Unset parameters stay out of the file so older versions can import it.
    assert ("template_parameters" in payload) == (template_parameters is not None)

    config = ImportV1SavedQuerySchema().load(payload)
    db.session.delete(saved_query)
    db.session.flush()
    config["db_id"] = database.id
    del config["database_uuid"], config["version"]
    imported = SavedQuery.import_from_dict(config)

    assert imported.template_parameters == template_parameters


def test_overwrite_import_clears_template_parameters(session: Session) -> None:
    """Overwriting from a bundle without parameters clears the old ones."""
    from superset.commands.query.importers.v1.utils import import_saved_query
    from superset.models.core import Database
    from superset.models.sql_lab import SavedQuery

    SavedQuery.metadata.create_all(db.session.get_bind())
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    existing = SavedQuery(
        database=database,
        label="by region",
        sql="SELECT 1",
        template_parameters='{"region": "emea"}',
    )
    db.session.add(existing)
    db.session.flush()

    config = {
        "uuid": existing.uuid,
        "db_id": database.id,
        "label": "by region",
        "sql": "SELECT 1",
    }
    imported = import_saved_query(config, overwrite=True, ignore_permissions=True)

    assert imported.id == existing.id
    assert imported.template_parameters is None
