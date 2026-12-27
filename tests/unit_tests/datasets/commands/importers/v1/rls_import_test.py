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

# pylint: disable=import-outside-toplevel, unused-argument, redefined-outer-name

from __future__ import annotations

import copy
import io
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from unittest.mock import MagicMock

import pytest
import yaml
from flask_appbuilder.security.sqla.models import Role, User
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.commands.database.export import ExportDatabasesCommand
from superset.commands.dataset.exceptions import DatasetRLSWriteRequiredError
from superset.commands.dataset.export import ExportDatasetsCommand
from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
from superset.commands.dataset.importers.v1.utils import import_dataset
from superset.commands.exceptions import (
    CommandException,
    ForbiddenError,
    ImportRefusedError,
)
from superset.commands.importers.v1.errors import ImportAssetError
from superset.commands.importers.v1.examples import ImportExamplesCommand
from superset.commands.security.exceptions import RLSDatasourceForbiddenError
from superset.connectors.sqla.models import RowLevelSecurityFilter, SqlaTable
from superset.daos.security import RLSDAO
from superset.datasets.schemas import ImportV1DatasetSchema
from superset.models.core import Database
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.utils.core import override_user, RowLevelSecurityFilterType
from tests.integration_tests.fixtures.importexport import (
    database_config,
    dataset_config as bundle_dataset_config,
    dataset_metadata_config,
)

UTILS = "superset.commands.dataset.importers.v1.utils"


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


@pytest.fixture
def subject(database: Database) -> Subject:
    role = Role(name="tenant_one")
    subject = Subject(label="tenant_one", type=SubjectType.ROLE, role=role)
    db.session.add_all([role, subject])
    db.session.flush()
    return subject


def add_rule(
    name: str,
    *tables: SqlaTable,
    subjects: list[Subject] | None = None,
    filter_type: RowLevelSecurityFilterType = RowLevelSecurityFilterType.REGULAR,
    group_key: str | None = None,
    clause: str = "tenant_id = 1",
) -> RowLevelSecurityFilter:
    if subjects is None and filter_type == RowLevelSecurityFilterType.REGULAR:
        # A Regular rule applies only to its subjects; give it one by default.
        subjects = [Subject(label=f"{name}_role", type=SubjectType.ROLE)]
    rule = RowLevelSecurityFilter(
        name=name,
        filter_type=filter_type,
        clause=clause,
        group_key=group_key,
        tables=list(tables),
        subjects=subjects or [],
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


def deny_rls_write(mocker: MockerFixture) -> None:
    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda perm, view: view != "Row Level Security",
    )


def deny_datasource(mocker: MockerFixture, table_name: str) -> None:
    mocker.patch.object(
        security_manager,
        "can_access_datasource",
        side_effect=lambda datasource: datasource.table_name != table_name,
    )


def linked_names(rule: RowLevelSecurityFilter) -> list[str]:
    """The rule's datasets, archived ones included, from the association table."""
    return sorted(table.table_name for table in RLSDAO.get_tables(rule))


def test_export_names_the_linked_rules(database: Database) -> None:
    dataset = add_dataset(database, "orders")
    add_rule("TENANT_RLS", dataset)
    add_rule("REGION_RLS", dataset)
    add_rule("OTHER_RLS")

    content = yaml.safe_load(ExportDatasetsCommand._file_content(dataset))

    assert content["rls_filters"] == ["REGION_RLS", "TENANT_RLS"]


def test_database_export_names_the_linked_rules(database: Database) -> None:
    linked = add_dataset(database, "orders")
    add_dataset(database, "customers")
    add_rule("TENANT_RLS", linked)
    db.session.expire(database, ["tables"])

    contents = {
        path: yaml.safe_load(content())
        for path, content in ExportDatabasesCommand._export(database)
        if path.startswith("datasets/")
    }

    by_name = {content["table_name"]: content for content in contents.values()}
    assert by_name["orders"]["rls_filters"] == ["TENANT_RLS"]
    assert "rls_filters" not in by_name["customers"]


def test_export_without_rules_has_no_field(database: Database) -> None:
    content = yaml.safe_load(
        ExportDatasetsCommand._file_content(add_dataset(database, "orders"))
    )

    assert "rls_filters" not in content


def test_round_trip_keeps_the_link_and_the_rule_applies(
    database: Database, subject: Subject, mocker: MockerFixture
) -> None:
    dataset = add_dataset(database, "orders")
    rule = add_rule("TENANT_RLS", dataset, subjects=[subject])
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

    # The rule applies to a user it names, which a Regular rule without subjects
    # would not.
    mocker.patch(
        "superset.subjects.utils.get_current_user_subject_ids",
        return_value=[subject.id],
    )
    with override_user(User(username="tenant_one_user", roles=[subject.role])):
        clauses = [str(clause) for clause in imported.get_sqla_row_level_filters()]
    assert clauses == ["(tenant_id = 1)"]


def test_missing_rule_is_refused(database: Database) -> None:
    config = dataset_config(database, rls_filters=["TENANT_RLS", "MISSING_RLS"])
    add_rule("TENANT_RLS")

    with pytest.raises(ImportRefusedError, match="do not exist on this instance: "):
        import_dataset(config)


def test_missing_rule_message_explains_the_fresh_instance_order(
    database: Database,
) -> None:
    with pytest.raises(ImportRefusedError) as excinfo:
        import_dataset(dataset_config(database, rls_filters=["MISSING_RLS"]))

    assert excinfo.value.status == 400
    assert "MISSING_RLS" in excinfo.value.message
    assert (
        "placeholder virtual dataset on any database (for example `SELECT 1`)"
        in excinfo.value.message
    )


def fake_collation(mocker: MockerFixture, stored_name: str) -> None:
    """Make the rule lookup return what a case-insensitive collation (MySQL) does."""
    query = db.session.query

    def fake_query(*entities: Any, **kwargs: Any) -> Any:
        if entities != (RowLevelSecurityFilter,):
            return query(*entities, **kwargs)
        rule_query = MagicMock()
        rule_query.filter.return_value.all.return_value = [
            RowLevelSecurityFilter(name=stored_name)
        ]
        return rule_query

    mocker.patch.object(db.session, "query", side_effect=fake_query)


def test_names_differing_only_in_case_are_reported(
    database: Database, mocker: MockerFixture
) -> None:
    fake_collation(mocker, "tenant_rls")

    with pytest.raises(ImportRefusedError) as excinfo:
        import_dataset(dataset_config(database, rls_filters=["TENANT_RLS"]))

    assert "do not exist on this instance: TENANT_RLS" in excinfo.value.message
    assert "differ only in case exist: tenant_rls" in excinfo.value.message


def test_reimport_keeps_other_links_without_duplicates(database: Database) -> None:
    other = add_dataset(database, "customers")
    rule = add_rule("TENANT_RLS", other)
    config = dataset_config(database, rls_filters=["TENANT_RLS"])

    first = import_dataset(dict(config))
    second = import_dataset(dict(config), overwrite=True)
    db.session.flush()

    assert first.id == second.id
    assert linked_names(rule) == ["customers", "orders"]
    assert db.session.query(RowLevelSecurityFilter).count() == 1


@pytest.mark.parametrize("overwrite", [False, True])
def test_already_linked_needs_no_rls_write_permission(
    database: Database, mocker: MockerFixture, overwrite: bool
) -> None:
    existing = add_dataset(database, "orders")
    rule = add_rule("TENANT_RLS", existing)
    deny_rls_write(mocker)
    config = dataset_config(
        database, uuid=str(existing.uuid), rls_filters=["TENANT_RLS"]
    )

    assert import_dataset(config, overwrite=overwrite) is existing
    assert linked_names(rule) == ["orders"]


def test_new_link_requires_rls_write_permission_before_the_import(
    database: Database, mocker: MockerFixture
) -> None:
    add_rule("TENANT_RLS")
    deny_rls_write(mocker)
    import_ = mocker.patch(f"{UTILS}._import_dataset")

    with pytest.raises(ForbiddenError, match="can_write on Row Level Security"):
        import_dataset(dataset_config(database, rls_filters=["TENANT_RLS"]))

    # Refused before this dataset is imported, so it loads no data outside the
    # metadata transaction.
    import_.assert_not_called()


def test_only_missing_links_need_rls_write_permission(
    database: Database, mocker: MockerFixture
) -> None:
    existing = add_dataset(database, "orders")
    add_rule("TENANT_RLS", existing)
    region = add_rule("REGION_RLS")
    deny_rls_write(mocker)
    config = dataset_config(
        database, uuid=str(existing.uuid), rls_filters=["TENANT_RLS", "REGION_RLS"]
    )

    with pytest.raises(ForbiddenError, match="rules REGION_RLS requires"):
        import_dataset(config)

    assert region.tables == []


def refusal_without_rls_write(
    database: Database,
    mocker: MockerFixture,
    existing: SqlaTable,
    names: list[str],
    match: Literal["uuid", "identity"] = "uuid",
    overwrite: bool = False,
) -> tuple[type[Exception], int, str]:
    """
    What a user without RLS write gets for importing ``existing``.

    ``match`` is ``"uuid"`` to match it by UUID, or ``"identity"`` to match it
    by database, schema and table name, as a Dataset writer can.
    """
    deny_rls_write(mocker)
    config = dataset_config(database, table_name=existing.table_name, rls_filters=names)
    if match == "uuid":
        config["uuid"] = str(existing.uuid)
    with pytest.raises((ForbiddenError, ImportRefusedError)) as excinfo:
        import_dataset(config, overwrite=overwrite)
    return type(excinfo.value), excinfo.value.status, excinfo.value.message


def test_without_rls_write_a_missing_rule_reads_like_one_to_link(
    database: Database, mocker: MockerFixture
) -> None:
    existing = add_dataset(database, "orders")
    add_rule("TENANT_RLS", existing)
    names = ["TENANT_RLS", "REGION_RLS"]

    missing = refusal_without_rls_write(database, mocker, existing, names)
    region = add_rule("REGION_RLS")
    to_link = refusal_without_rls_write(database, mocker, existing, names)

    assert missing == to_link
    assert missing[:2] == (DatasetRLSWriteRequiredError, 403)
    assert "rules REGION_RLS requires can_write" in missing[2]
    assert "Ask a user who can manage row level security rules" in missing[2]
    assert region.tables == []


def test_without_rls_write_a_new_dataset_names_every_rule_either_way(
    database: Database, mocker: MockerFixture
) -> None:
    deny_rls_write(mocker)
    config = dataset_config(database, rls_filters=["TENANT_RLS", "REGION_RLS"])

    with pytest.raises(ForbiddenError) as missing:
        import_dataset(dict(config))
    add_rule("TENANT_RLS")
    with pytest.raises(ForbiddenError) as one_exists:
        import_dataset(dict(config))

    assert missing.value.message == one_exists.value.message
    assert "rules REGION_RLS, TENANT_RLS requires" in missing.value.message


def test_without_rls_write_the_stored_spelling_is_not_revealed(
    database: Database, mocker: MockerFixture
) -> None:
    existing = add_dataset(database, "orders")
    expected = refusal_without_rls_write(database, mocker, existing, ["TENANT_RLS"])
    fake_collation(mocker, "tenant_rls")

    refusal = refusal_without_rls_write(database, mocker, existing, ["TENANT_RLS"])

    assert refusal == expected
    assert "tenant_rls" not in refusal[2]


@pytest.mark.parametrize(
    "subjects",
    [pytest.param([], id="subjectless"), pytest.param(None, id="grouped")],
)
def test_without_rls_write_rule_properties_are_not_revealed(
    database: Database, mocker: MockerFixture, subjects: list[Subject] | None
) -> None:
    existing = add_dataset(database, "orders")
    add_rule("REGION_A", existing, group_key="region")
    expected = refusal_without_rls_write(database, mocker, existing, ["REGION_B"])
    add_rule("REGION_B", subjects=subjects, group_key="region")

    # A writer would get a 400: for the missing subjects, or, for a rule that
    # has subjects, for the group the dataset already has.
    assert refusal_without_rls_write(database, mocker, existing, ["REGION_B"]) == (
        expected
    )


@pytest.mark.parametrize(
    "match, overwrite, deleted",
    [
        pytest.param("uuid", False, False, id="uuid"),
        pytest.param("identity", False, False, id="identity"),
        pytest.param("uuid", True, False, id="uuid-overwrite"),
        pytest.param("identity", True, False, id="identity-overwrite"),
        # A soft-deleted dataset is matched only by UUID, and restored either way.
        pytest.param("uuid", False, True, id="soft-deleted"),
    ],
)
def test_without_rls_write_links_of_an_inaccessible_match_are_not_revealed(
    database: Database,
    mocker: MockerFixture,
    match: Literal["uuid", "identity"],
    overwrite: bool,
    deleted: bool,
) -> None:
    def refusal(
        dataset: SqlaTable, names: list[str]
    ) -> tuple[type[Exception], int, str]:
        return refusal_without_rls_write(
            database, mocker, dataset, names, match, overwrite
        )

    both = ["TENANT_RLS", "REGION_RLS"]
    # Before the dataset exists, so nothing is matched. Never added to the
    # session, it only gives the bundle its table name and UUID.
    absent = SqlaTable(table_name="orders", uuid=uuid.uuid4())
    no_match = {
        "both": refusal(absent, both),
        "tenant": refusal(absent, ["TENANT_RLS"]),
        "region": refusal(absent, ["REGION_RLS"]),
    }

    existing = add_dataset(database, "orders")
    tenant = add_rule("TENANT_RLS", existing)
    deleted_at = existing.deleted_at = datetime.now() if deleted else None
    db.session.flush()
    deny_datasource(mocker, "orders")

    missing = refusal(existing, both)
    add_rule("REGION_RLS")

    # Without access, the match reads like no match at all: a missing rule, a
    # rule to link and the rule already linked to it all give the same refusal.
    assert missing == refusal(existing, both) == no_match["both"]
    assert refusal(existing, ["TENANT_RLS"]) == no_match["tenant"]
    assert refusal(existing, ["REGION_RLS"]) == no_match["region"]
    assert missing[:2] == (DatasetRLSWriteRequiredError, 403)
    assert "rules REGION_RLS, TENANT_RLS requires" in missing[2]
    assert linked_names(tenant) == ["orders"]
    # Refused before the import, so a soft-deleted match is not restored.
    assert existing.deleted_at == deleted_at


def test_rls_writer_keeps_an_inaccessible_match_already_linked(
    database: Database, mocker: MockerFixture
) -> None:
    existing = add_dataset(database, "orders")
    rule = add_rule("TENANT_RLS", existing)
    deny_datasource(mocker, "orders")
    config = dataset_config(
        database, uuid=str(existing.uuid), rls_filters=["TENANT_RLS"]
    )

    # The link exists, so no access check runs, as for any already-linked rule.
    assert import_dataset(config) is existing
    assert linked_names(rule) == ["orders"]


@pytest.mark.parametrize(
    "subjects",
    [pytest.param([], id="subjectless"), pytest.param(None, id="grouped")],
)
def test_rls_writer_without_access_is_refused_before_rule_properties(
    database: Database, mocker: MockerFixture, subjects: list[Subject] | None
) -> None:
    existing = add_dataset(database, "orders")
    add_rule("REGION_A", existing, group_key="region")
    region_b = add_rule("REGION_B", subjects=subjects, group_key="region")
    deny_datasource(mocker, "orders")
    config = dataset_config(database, uuid=str(existing.uuid), rls_filters=["REGION_B"])

    # With access, this would be a 400 for the missing subjects or for the group
    # the dataset already has, naming REGION_A.
    with pytest.raises(RLSDatasourceForbiddenError) as excinfo:
        import_dataset(config)

    assert "REGION_A" not in excinfo.value.message
    assert region_b.tables == []


def test_rls_writer_without_access_to_the_rule_tables_is_refused_before_subjects(
    database: Database, mocker: MockerFixture
) -> None:
    other = add_dataset(database, "customers")
    rule = add_rule("REGION_B", other, subjects=[])
    deny_datasource(mocker, "customers")
    import_ = mocker.patch(f"{UTILS}._import_dataset")

    # A new dataset, so only the rule's other tables are checked. With access to
    # them, this would be a 400 for the missing subjects.
    with pytest.raises(RLSDatasourceForbiddenError):
        import_dataset(dataset_config(database, rls_filters=["REGION_B"]))

    import_.assert_not_called()
    assert linked_names(rule) == ["customers"]


def test_already_linked_to_an_accessible_match_by_identity_needs_no_rls_write(
    database: Database, mocker: MockerFixture
) -> None:
    existing = add_dataset(database, "orders")
    add_rule("TENANT_RLS", existing)
    deny_rls_write(mocker)

    # Matched by database, schema and table name, which a Dataset writer can.
    config = dataset_config(database, rls_filters=["TENANT_RLS"])
    assert import_dataset(config) is existing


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


def test_linking_requires_access_to_the_rule_tables_before_the_import(
    database: Database, mocker: MockerFixture
) -> None:
    other = add_dataset(database, "customers")
    rule = add_rule("TENANT_RLS", other)
    deny_datasource(mocker, "customers")
    import_ = mocker.patch(f"{UTILS}._import_dataset")

    with pytest.raises(RLSDatasourceForbiddenError):
        import_dataset(dataset_config(database, rls_filters=["TENANT_RLS"]))

    import_.assert_not_called()
    assert linked_names(rule) == ["customers"]


def test_trusted_imports_skip_the_access_checks(
    database: Database, mocker: MockerFixture
) -> None:
    other = add_dataset(database, "customers")
    rule = add_rule("TENANT_RLS", other)
    deny_rls_write(mocker)
    deny_datasource(mocker, "customers")

    import_dataset(
        dataset_config(database, rls_filters=["TENANT_RLS"]), ignore_permissions=True
    )

    assert linked_names(rule) == ["customers", "orders"]


def test_trusted_import_of_a_missing_rule_gets_the_writer_refusal(
    database: Database, mocker: MockerFixture
) -> None:
    deny_rls_write(mocker)

    with pytest.raises(ImportRefusedError) as excinfo:
        import_dataset(
            dataset_config(database, rls_filters=["MISSING_RLS"]),
            ignore_permissions=True,
        )

    assert excinfo.value.status == 400
    assert "do not exist on this instance: MISSING_RLS" in excinfo.value.message


def test_regular_rule_without_subjects_is_refused(database: Database) -> None:
    rule = add_rule("TENANT_RLS", subjects=[])

    with pytest.raises(ImportRefusedError, match="Regular rule without subjects"):
        import_dataset(dataset_config(database, rls_filters=["TENANT_RLS"]))

    assert rule.tables == []


def test_base_rule_without_subjects_is_linked(database: Database) -> None:
    rule = add_rule("TENANT_RLS", filter_type=RowLevelSecurityFilterType.BASE)

    dataset = import_dataset(dataset_config(database, rls_filters=["TENANT_RLS"]))

    assert rule.tables == [dataset]


def test_rule_in_a_group_the_dataset_has_but_bundle_does_not_name_is_refused(
    database: Database,
) -> None:
    existing = add_dataset(database, "orders")
    add_rule("REGION_A", existing, group_key="region")
    region_b = add_rule("REGION_B", group_key="region")
    config = dataset_config(database, uuid=str(existing.uuid), rls_filters=["REGION_B"])

    with pytest.raises(ImportRefusedError, match="group 'region': REGION_A"):
        import_dataset(config)

    assert region_b.tables == []


def test_rules_of_one_group_named_together_are_linked(database: Database) -> None:
    existing = add_dataset(database, "orders")
    add_rule("REGION_A", existing, group_key="region")
    region_b = add_rule("REGION_B", group_key="region")
    config = dataset_config(
        database, uuid=str(existing.uuid), rls_filters=["REGION_A", "REGION_B"]
    )

    import_dataset(config)

    assert region_b.tables == [existing]


def test_rules_of_other_groups_do_not_block_the_link(database: Database) -> None:
    existing = add_dataset(database, "orders")
    add_rule("REGION_A", existing, group_key="region")
    add_rule("UNGROUPED", existing)
    tenant = add_rule("TENANT_RLS", group_key="tenant")
    config = dataset_config(
        database, uuid=str(existing.uuid), rls_filters=["TENANT_RLS"]
    )

    import_dataset(config)

    assert tenant.tables == [existing]


def test_bundle_without_rules_still_imports(database: Database) -> None:
    config = ImportV1DatasetSchema().load(
        {k: v for k, v in dataset_config(database).items() if k != "database_id"}
    )
    config["database_id"] = database.id

    dataset = import_dataset(config)

    assert dataset.table_name == "orders"
    assert dataset.row_level_security_filters == []


# Command-level tests: the bundle loop, the shared session and the rollback.


def bundle(*datasets: dict[str, Any]) -> dict[str, str]:
    contents = {
        "metadata.yaml": yaml.safe_dump(dataset_metadata_config),
        "databases/imported_database.yaml": yaml.safe_dump(database_config),
    }
    for config in datasets:
        contents[f"datasets/{config['table_name']}.yaml"] = yaml.safe_dump(config)
    return contents


def bundle_dataset(table_name: str, **extra: Any) -> dict[str, Any]:
    return {
        **copy.deepcopy(bundle_dataset_config),
        "table_name": table_name,
        "uuid": str(uuid.uuid4()),
        **extra,
    }


def imported_dataset(table_name: str) -> SqlaTable:
    return db.session.query(SqlaTable).filter_by(table_name=table_name).one()


def test_bundle_restores_a_linked_soft_deleted_dataset(database: Database) -> None:
    first = bundle_dataset("first")
    second = bundle_dataset("second")
    ImportDatasetsCommand(bundle(first, second)).run()
    first["rls_filters"] = second["rls_filters"] = ["TENANT_RLS"]
    rule = add_rule("TENANT_RLS", imported_dataset("first"), imported_dataset("second"))
    imported_dataset("second").deleted_at = datetime.now()
    db.session.flush()
    db.session.expire_all()

    ImportDatasetsCommand(bundle(first, second), overwrite=True).run()

    assert imported_dataset("second").deleted_at is None
    assert linked_names(rule) == ["first", "second"]


def test_bundle_reimport_without_rls_write_permission(
    database: Database, mocker: MockerFixture
) -> None:
    config = bundle_dataset("orders", rls_filters=["TENANT_RLS"])
    rule = add_rule("TENANT_RLS")
    ImportDatasetsCommand(bundle(config)).run()
    assert linked_names(rule) == ["orders"]

    # A user without RLS write permission (e.g. Alpha) re-imports the export.
    deny_rls_write(mocker)
    ImportDatasetsCommand(bundle(config), overwrite=True).run()

    assert linked_names(rule) == ["orders"]


def test_bundle_rolls_back_when_a_later_dataset_is_refused(
    database: Database,
) -> None:
    rule = add_rule("TENANT_RLS")
    first = bundle_dataset("first", rls_filters=["TENANT_RLS"])
    second = bundle_dataset("second", rls_filters=["MISSING_RLS"])

    with pytest.raises(ImportRefusedError, match="MISSING_RLS"):
        ImportDatasetsCommand(bundle(first, second)).run()

    # The metadata and the RLS links roll back.
    assert db.session.query(SqlaTable).filter_by(table_name="first").count() == 0
    assert RLSDAO.get_tables(rule) == []


CSV = b"tenant_id,amount\n1,10\n2,20\n"


def bundle_with_data(
    mocker: MockerFixture,
    target_uri: str,
    *datasets: dict[str, Any],
    fail_on: str | None = None,
) -> dict[str, str]:
    """A bundle whose database is ``target_uri``, with data URIs served locally."""

    def open_uri(uri: str) -> io.BytesIO:
        if fail_on and uri.endswith(fail_on):
            raise OSError(f"cannot download {uri}")
        return io.BytesIO(CSV)

    mocker.patch(f"{UTILS}.validate_data_uri")
    mocker.patch(f"{UTILS}.request.build_opener", return_value=MagicMock(open=open_uri))
    contents = bundle(*datasets)
    contents["databases/imported_database.yaml"] = yaml.safe_dump(
        {**database_config, "sqlalchemy_uri": target_uri}
    )
    return contents


def dataset_with_data(table_name: str, **extra: Any) -> dict[str, Any]:
    return bundle_dataset(
        table_name,
        schema=None,
        catalog=None,
        columns=[],
        metrics=[],
        main_dttm_col=None,
        currency_code_column=None,
        data=f"https://example.org/{table_name}.csv",
        **extra,
    )


def target_tables(target_uri: str) -> list[str]:
    return sorted(inspect(create_engine(target_uri)).get_table_names())


def test_bundle_rolls_back_data_loaded_into_another_database(
    database: Database, mocker: MockerFixture, tmp_path: Path
) -> None:
    """
    A dataset with ``data`` loads its table into the target database, which is
    not the metadata database here, so the load runs on its own connection
    outside the import transaction. A later dataset of the same bundle being
    refused must not leave that table behind.
    """
    target_uri = f"sqlite:///{tmp_path / 'target.db'}"
    add_rule("TENANT_RLS")
    first = dataset_with_data("first", rls_filters=["TENANT_RLS"])
    second = bundle_dataset("second", rls_filters=["MISSING_RLS"])

    with pytest.raises(ImportRefusedError, match="MISSING_RLS"):
        ImportDatasetsCommand(bundle_with_data(mocker, target_uri, first, second)).run()

    assert db.session.query(SqlaTable).filter_by(table_name="first").count() == 0
    assert target_tables(target_uri) == []


def test_bundle_loads_data_into_another_database(
    database: Database, mocker: MockerFixture, tmp_path: Path
) -> None:
    target_uri = f"sqlite:///{tmp_path / 'target.db'}"
    contents = bundle_with_data(
        mocker, target_uri, dataset_with_data("first"), dataset_with_data("second")
    )

    ImportDatasetsCommand(contents).run()
    # Once the metadata is committed, a later rollback leaves the tables alone.
    db.session.rollback()

    assert target_tables(target_uri) == ["first", "second"]
    with create_engine(target_uri).connect() as connection:
        rows = connection.exec_driver_sql("SELECT * FROM first").fetchall()
    assert [tuple(row) for row in rows] == [(1, 10), (2, 20)]


def test_bundle_drops_loaded_tables_when_a_later_load_fails(
    database: Database, mocker: MockerFixture, tmp_path: Path
) -> None:
    target_uri = f"sqlite:///{tmp_path / 'target.db'}"
    with create_engine(target_uri).begin() as connection:
        connection.exec_driver_sql("CREATE TABLE existing (id INTEGER)")
    contents = bundle_with_data(
        mocker,
        target_uri,
        dataset_with_data("first"),
        dataset_with_data("existing"),
        dataset_with_data("third"),
        fail_on="third.csv",
    )

    # The failed load is reported against its own dataset file.
    with pytest.raises(
        ImportAssetError,
        match=r'Could not import datasets/third\.yaml \(database "imported_database"\)',
    ):
        ImportDatasetsCommand(contents).run()

    # The table the import created is dropped; one that was already there
    # stays (no force_data, so it was not reloaded either).
    assert target_tables(target_uri) == ["existing"]
    assert db.session.query(SqlaTable).filter_by(table_name="first").count() == 0


def test_bundle_drops_loaded_tables_when_the_metadata_commit_fails(
    database: Database, mocker: MockerFixture, tmp_path: Path
) -> None:
    """
    The deferred loads run before the command commits the metadata. When that
    commit fails, the tables the loads created are dropped too.
    """
    target_uri = f"sqlite:///{tmp_path / 'target.db'}"
    with create_engine(target_uri).begin() as connection:
        connection.exec_driver_sql("CREATE TABLE existing (id INTEGER)")
    contents = bundle_with_data(
        mocker, target_uri, dataset_with_data("first"), dataset_with_data("existing")
    )
    mocker.patch.object(db.session, "commit", side_effect=RuntimeError("commit failed"))

    with pytest.raises(RuntimeError, match="commit failed"):
        ImportDatasetsCommand(contents).run()

    assert target_tables(target_uri) == ["existing"]


def examples_bundle_with_data(
    mocker: MockerFixture,
    target_uri: str,
    *datasets: dict[str, Any],
    fail_on: str | None = None,
) -> dict[str, str]:
    """``bundle_with_data`` in the form the examples importer takes."""
    contents = bundle_with_data(mocker, target_uri, *datasets, fail_on=fail_on)
    # Without a ``type`` the metadata fits any model, as ``import-directory``
    # does for an exported bundle.
    metadata = {**dataset_metadata_config}
    del metadata["type"]
    contents["metadata.yaml"] = yaml.safe_dump(metadata)
    return contents


def target_rows(target_uri: str, table_name: str) -> list[tuple[Any, ...]]:
    with create_engine(target_uri).connect() as connection:
        rows = connection.exec_driver_sql(
            f"SELECT * FROM {table_name}"  # noqa: S608
        ).fetchall()
    return [tuple(row) for row in rows]


@pytest.mark.parametrize("force_data", [False, True])
def test_examples_import_reloads_an_existing_table_only_with_force_data(
    database: Database, mocker: MockerFixture, tmp_path: Path, force_data: bool
) -> None:
    """
    ``force_data`` (``load-examples --force``, ``import-directory --force``)
    reloads the data of a table that is already there. Without it the table is
    left as it is.
    """
    target_uri = f"sqlite:///{tmp_path / 'target.db'}"
    with create_engine(target_uri).begin() as connection:
        connection.exec_driver_sql("CREATE TABLE existing (id INTEGER)")
        connection.exec_driver_sql("INSERT INTO existing VALUES (7)")
    contents = examples_bundle_with_data(
        mocker, target_uri, dataset_with_data("existing")
    )

    ImportExamplesCommand(contents, overwrite=True, force_data=force_data).run()

    expected: list[tuple[Any, ...]] = [(1, 10), (2, 20)] if force_data else [(7,)]
    assert target_rows(target_uri, "existing") == expected


def test_examples_import_with_force_data_keeps_an_existing_table_on_failure(
    database: Database, mocker: MockerFixture, tmp_path: Path
) -> None:
    """
    With ``force_data`` a table that was already there is reloaded. When a
    later load of the bundle fails, the tables the import created are dropped,
    but a reloaded one was not created by the import, so it stays.
    """
    target_uri = f"sqlite:///{tmp_path / 'target.db'}"
    with create_engine(target_uri).begin() as connection:
        connection.exec_driver_sql("CREATE TABLE existing (id INTEGER)")
    contents = examples_bundle_with_data(
        mocker,
        target_uri,
        dataset_with_data("first"),
        dataset_with_data("existing"),
        dataset_with_data("third"),
        fail_on="third.csv",
    )

    with pytest.raises(CommandException):
        ImportExamplesCommand(contents, overwrite=True, force_data=True).run()

    assert target_tables(target_uri) == ["existing"]
    assert target_rows(target_uri, "existing") == [(1, 10), (2, 20)]
