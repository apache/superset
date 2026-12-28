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
"""Parent version promotion only applies to persistent dataset rows."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlalchemy_continuum import version_class

from superset.app import SupersetApp
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.models.core import Database

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)


@pytest.mark.parametrize("parent_id", [None, 73])
def test_transient_parent_is_not_versioned_until_added(
    capture_session: Session, app: SupersetApp, parent_id: int | None
) -> None:
    """A pending import child must not create a version for its transient parent."""
    parent: SqlaTable = SqlaTable(
        id=parent_id,
        table_name="import_candidate",
        database=Database(database_name="candidate", sqlalchemy_uri="sqlite://"),
    )
    column: TableColumn = TableColumn(column_name="amount", type="INTEGER")
    capture_session.add(column)
    parent.columns.append(column)
    assert sa.inspect(parent).transient

    capture_session.flush()
    assert capture_session.query(version_class(SqlaTable)).count() == 0

    capture_session.add(parent)
    capture_session.commit()
    versions: list[Any] = capture_session.query(version_class(SqlaTable)).all()
    assert len(versions) == 1
    assert versions[0].id == parent.id
    assert versions[0].operation_type == 0
