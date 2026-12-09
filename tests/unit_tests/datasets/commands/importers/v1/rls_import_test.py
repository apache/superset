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
"""Export and import of the RLS rules linked to a dataset, by rule name."""

# pylint: disable=import-outside-toplevel, unused-argument

from __future__ import annotations

import uuid
from typing import Any

import pytest
import yaml
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.commands.dataset.export import ExportDatasetsCommand
from superset.commands.dataset.importers.v1.utils import import_dataset
from superset.commands.exceptions import ImportFailedError
from superset.commands.security.exceptions import RLSDatasourceForbiddenError
from superset.connectors.sqla.models import RowLevelSecurityFilter, SqlaTable
from superset.datasets.schemas import ImportV1DatasetSchema
from superset.models.core import Database
from superset.utils.core import RowLevelSecurityFilterType


@pytest.fixture
def database(mocker: MockerFixture, session: Session) -> Database:
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "raise_for_access")
    mocker.patch.object(security_manager, "can_access_datasource", return_value=True)
    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    return database


def add_rule(name: str, *tables: SqlaTable) -> RowLevelSecurityFilter:
    rule = RowLevelSecurityFilter(
        name=name,
        filter_type=RowLevelSecurityFilterType.REGULAR,
        clause="tenant_id = 1",
        tables=list(tables),
    )
    db.session.add(rule)
    db.session.flush()
    return rule


def add_dataset(database: Database, table_name: str) -> SqlaTable:
    dataset = SqlaTable(table_name=table_name, database=database, uuid=uuid.uuid4())
    db.session.add(dataset)
    db.session.flush()
    return dataset


def dataset_config(database: Database, **extra: Any) -> dict[str, Any]:
    return {
        "table_name": "orders",
        "uuid": str(uuid.uuid4()),
        "version": "1.0.0",
        "database_uuid": str(database.uuid),
        "database_id": database.id,
        "columns": [],
        "metrics": [],
        **extra,
    }


def test_export_names_the_linked_rules(database: Database) -> None:
    dataset = add_dataset(database, "orders")
    add_rule("TENANT_RLS", dataset)
    add_rule("REGION_RLS", dataset)
    add_rule("OTHER_RLS")

    content = yaml.safe_load(ExportDatasetsCommand._file_content(dataset))

    assert content["rls_filters"] == ["REGION_RLS", "TENANT_RLS"]


def test_export_without_rules_has_no_field(database: Database) -> None:
    content = yaml.safe_load(
        ExportDatasetsCommand._file_content(add_dataset(database, "orders"))
    )

    assert "rls_filters" not in content


def test_round_trip_keeps_the_link(database: Database) -> None:
    dataset = add_dataset(database, "orders")
    rule = add_rule("TENANT_RLS", dataset)
    content = yaml.safe_load(ExportDatasetsCommand._file_content(dataset))

    # Another instance: the rule exists there (created by hand), unlinked.
    rule.tables = []
    db.session.delete(dataset)
    db.session.flush()

    config = ImportV1DatasetSchema().load(content)
    config["database_id"] = database.id
    imported = import_dataset(config)
    db.session.flush()

    assert imported.id is not None
    assert rule.tables == [imported]
    assert imported.row_level_security_filters == [rule]


def test_missing_rule_fails_the_import(database: Database) -> None:
    config = dataset_config(database, rls_filters=["TENANT_RLS", "MISSING_RLS"])
    add_rule("TENANT_RLS")

    with pytest.raises(ImportFailedError, match="do not exist: MISSING_RLS"):
        import_dataset(config)

    assert db.session.query(SqlaTable).filter_by(table_name="orders").count() == 0


def test_reimport_keeps_other_links_without_duplicates(database: Database) -> None:
    other = add_dataset(database, "customers")
    rule = add_rule("TENANT_RLS", other)
    config = dataset_config(database, rls_filters=["TENANT_RLS"])

    first = import_dataset(dict(config))
    second = import_dataset(dict(config), overwrite=True)
    db.session.flush()

    assert first.id == second.id
    assert sorted(t.table_name for t in rule.tables) == ["customers", "orders"]
    assert db.session.query(RowLevelSecurityFilter).count() == 1


def test_linking_requires_rls_write_permission(
    database: Database, mocker: MockerFixture
) -> None:
    add_rule("TENANT_RLS")
    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda perm, view: view != "Row Level Security",
    )

    with pytest.raises(ImportFailedError, match="can_write on Row Level Security"):
        import_dataset(dataset_config(database, rls_filters=["TENANT_RLS"]))


def deny_datasource(mocker: MockerFixture, table_name: str) -> None:
    mocker.patch.object(
        security_manager,
        "can_access_datasource",
        side_effect=lambda datasource: datasource.table_name != table_name,
    )


def test_linking_an_existing_dataset_requires_access_to_it(
    database: Database, mocker: MockerFixture
) -> None:
    existing = add_dataset(database, "orders")
    rule = add_rule("TENANT_RLS")
    deny_datasource(mocker, "orders")
    config = dataset_config(
        database, uuid=str(existing.uuid), rls_filters=["TENANT_RLS"]
    )

    with pytest.raises(RLSDatasourceForbiddenError):
        import_dataset(config)

    assert rule.tables == []


def test_linking_requires_access_to_the_rule_tables(
    database: Database, mocker: MockerFixture
) -> None:
    other = add_dataset(database, "customers")
    rule = add_rule("TENANT_RLS", other)
    deny_datasource(mocker, "customers")

    with pytest.raises(RLSDatasourceForbiddenError):
        import_dataset(dataset_config(database, rls_filters=["TENANT_RLS"]))

    assert [t.table_name for t in rule.tables] == ["customers"]


def test_trusted_imports_skip_the_access_checks(
    database: Database, mocker: MockerFixture
) -> None:
    other = add_dataset(database, "customers")
    rule = add_rule("TENANT_RLS", other)
    deny_datasource(mocker, "customers")

    import_dataset(
        dataset_config(database, rls_filters=["TENANT_RLS"]), ignore_permissions=True
    )

    assert sorted(t.table_name for t in rule.tables) == ["customers", "orders"]


def test_bundle_without_rules_still_imports(database: Database) -> None:
    config = ImportV1DatasetSchema().load(
        {k: v for k, v in dataset_config(database).items() if k != "database_id"}
    )
    config["database_id"] = database.id

    dataset = import_dataset(config)

    assert dataset.table_name == "orders"
    assert dataset.row_level_security_filters == []
