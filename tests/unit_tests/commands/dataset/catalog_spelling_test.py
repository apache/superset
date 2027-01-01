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
"""Create and update against datasets stored under an earlier catalog spelling."""

from typing import Any

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from superset.commands.dataset.create import CreateDatasetCommand
from superset.commands.dataset.exceptions import (
    DatasetExistsValidationError,
    DatasetInvalidError,
)
from superset.commands.dataset.update import _DatasetUpdate, UpdateDatasetCommand
from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database


def _snowflake_with_dataset(**kwargs: Any) -> tuple[Database, SqlaTable]:
    """A Snowflake connection whose default is ``MY_DB`` and a ``my_db`` dataset."""
    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    database = Database(
        database_name="snowflake",
        sqlalchemy_uri="snowflake://user:pass@account/my_db/public",
    )
    db.session.add(database)
    db.session.flush()
    dataset = SqlaTable(
        table_name="orders",
        schema="PUBLIC",
        catalog="my_db",
        database=database,
        **kwargs,
    )
    db.session.add(dataset)
    db.session.flush()
    return database, dataset


@pytest.mark.parametrize("catalog", ["my_db", "MY_DB"])
def test_create_refuses_twin_of_legacy_catalog_spelling(
    mocker: MockerFixture, session: Session, catalog: str
) -> None:
    """
    A dataset stored under an earlier spelling of the default catalog already
    claims the table, whichever spelling the new request uses.
    """
    database, _ = _snowflake_with_dataset()
    mocker.patch("superset.commands.dataset.create.security_manager.raise_for_access")
    mocker.patch(
        "superset.commands.dataset.create.DatasetDAO.validate_table_exists",
        return_value=True,
    )
    mocker.patch("superset.commands.dataset.create.populate_subjects")

    command = CreateDatasetCommand(
        {
            "database": database.id,
            "catalog": catalog,
            "schema": "PUBLIC",
            "table_name": "orders",
        }
    )
    with pytest.raises(DatasetInvalidError) as excinfo:
        command.validate()

    assert any(
        isinstance(ex, DatasetExistsValidationError)
        for ex in excinfo.value._exceptions  # pylint: disable=protected-access
    )


def test_update_folds_catalog_before_deriving_location_from_sql(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A submitted spelling of the default catalog is folded before the location
    is derived from the SQL, so the derived schema is applied instead of being
    skipped as a non-default catalog.
    """
    _, dataset = _snowflake_with_dataset(sql="SELECT * FROM MY_DB.public.t")
    mocker.patch.object(UpdateDatasetCommand, "_validate_sql_access")
    mocker.patch.object(UpdateDatasetCommand, "_validate_table_access")

    command = UpdateDatasetCommand(
        dataset.id, {"catalog": "my_db", "sql": "SELECT * FROM MY_DB.other.t"}
    )
    update = _DatasetUpdate(
        model=dataset,
        properties=dict(command._properties),  # pylint: disable=protected-access
    )
    exceptions: list[Any] = []
    command._validate_dataset_source(  # pylint: disable=protected-access
        update, exceptions
    )

    assert exceptions == []
    assert update.properties["catalog"] == "MY_DB"
    assert update.properties["schema"] == "other"
    assert command._properties["catalog"] == "my_db"  # pylint: disable=protected-access
