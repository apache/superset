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
# pylint: disable=import-outside-toplevel, unused-argument, unused-import, invalid-name

import copy
import io
import re
import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from urllib import request

import pytest
import yaml
from flask import current_app
from flask_appbuilder.security.sqla.models import Role, User
from jinja2.exceptions import TemplateError
from marshmallow import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.commands.dataset.exceptions import (
    DatasetAccessDeniedError,
    DatasetForbiddenDataURI,
    MultiCatalogDisabledValidationError,
)
from superset.commands.dataset.importers.v1.utils import (
    drop_unusable_partition_transforms,
    import_dataset,
    validate_data_uri,
)
from superset.commands.exceptions import ForbiddenError, ImportFailedError
from superset.commands.importers.exceptions import IncorrectFormatError
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.datasets.schemas import ImportV1ColumnSchema, ImportV1DatasetSchema
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetParseError, SupersetSecurityException
from superset.models.core import Database
from superset.utils import json
from superset.utils.core import override_user
from tests.fixtures.time_range_policy import DEMO_GLOBAL, set_limits_flag, span_policy
from tests.integration_tests.fixtures.importexport import (
    database_config,
    dataset_config as dataset_fixture,
)
from tests.unit_tests.conftest import with_feature_flags


@pytest.mark.parametrize("managed", [False, True])
@pytest.mark.parametrize(
    "overwrite,deleted", [(True, False), (False, False), (False, True)]
)
def test_import_dataset_changed_database(
    mocker: MockerFixture,
    session: Session,
    managed: bool,
    overwrite: bool,
    deleted: bool,
) -> None:
    """A database change preserves the dataset and its chart references."""
    from flask_appbuilder.security.sqla.models import ViewMenu

    from superset.models.slice import Slice

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "raise_for_access")
    SqlaTable.metadata.create_all(session.get_bind())
    source = Database(database_name="source", sqlalchemy_uri="sqlite://")
    target = Database(database_name="target", sqlalchemy_uri="sqlite://")
    session.add_all([source, target])
    session.flush()
    config = {
        "uuid": uuid.uuid4(),
        "table_name": "moving_dataset",
        "schema": "main",
        "catalog": "primary",
        "sql": "SELECT 1 AS id",
        "database_id": source.id,
        "is_managed_externally": managed,
        "columns": [
            {"column_name": "id", "type": "INTEGER", "uuid": str(uuid.uuid4())}
        ],
        "metrics": [
            {
                "metric_name": "count",
                "expression": "COUNT(*)",
                "uuid": str(uuid.uuid4()),
            }
        ],
    }
    original = import_dataset(copy.deepcopy(config))
    chart = Slice(
        slice_name="attached chart", datasource_id=original.id, datasource_type="table"
    )
    session.add(chart)
    if deleted:
        original.deleted_at = datetime(2026, 1, 1)
    session.flush()
    original_id = original.id
    column_identity = (original.columns[0].id, original.columns[0].uuid)
    metric_identity = (original.metrics[0].id, original.metrics[0].uuid)
    original_perm = original.perm
    assert original.database is source
    config["database_id"] = target.id

    imported = import_dataset(copy.deepcopy(config), overwrite=overwrite)
    assert imported.database is (target if overwrite or deleted else source)
    session.flush()
    session.expire_all()

    assert imported.id == original_id
    assert imported.uuid == config["uuid"]
    assert imported.database_id == (target.id if overwrite or deleted else source.id)
    assert imported.database.id == imported.database_id
    assert imported.is_managed_externally == managed
    assert imported.deleted_at is None
    assert chart.datasource_id == original_id
    assert imported.perm == imported.get_perm()
    assert chart.perm == imported.perm
    assert (imported.columns[0].id, imported.columns[0].uuid) == column_identity
    assert (imported.metrics[0].id, imported.metrics[0].uuid) == metric_identity
    assert imported.schema_perm == imported.get_schema_perm()
    assert imported.catalog_perm == security_manager.get_catalog_perm(
        imported.database.database_name, imported.catalog
    )
    assert chart.schema_perm == imported.schema_perm
    assert chart.catalog_perm == imported.catalog_perm
    assert session.query(ViewMenu).filter_by(name=imported.perm).count() == 1
    if overwrite or deleted:
        assert session.query(ViewMenu).filter_by(name=original_perm).count() == 0
    assert session.query(SqlaTable).filter_by(uuid=config["uuid"]).count() == 1


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("collision_deleted", [False, True])
@pytest.mark.parametrize("collision_on_target", [False, True])
def test_import_dataset_changed_database_collision(
    mocker: MockerFixture,
    session: Session,
    deleted: bool,
    collision_deleted: bool,
    collision_on_target: bool,
) -> None:
    """Check the destination database before moving or restoring a dataset."""
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "raise_for_access")
    SqlaTable.metadata.create_all(session.get_bind())
    source = Database(database_name="source", sqlalchemy_uri="sqlite://")
    target = Database(database_name="target", sqlalchemy_uri="sqlite://")
    session.add_all([source, target])
    session.flush()
    original = SqlaTable(table_name="moving_dataset", schema="main", database=source)
    collision = SqlaTable(
        table_name="target_name",
        schema="main",
        database=target if collision_on_target else source,
    )
    session.add_all([original, collision])
    if deleted:
        original.deleted_at = datetime(2026, 1, 1)
    if collision_deleted:
        collision.deleted_at = datetime(2026, 1, 1)
    session.flush()
    config = {
        "uuid": original.uuid,
        "table_name": "target_name",
        "schema": original.schema,
        "database_id": target.id,
    }

    if collision_on_target:
        with pytest.raises(ImportFailedError, match="another.*dataset"):
            import_dataset(config, overwrite=True)
        assert original.database_id == source.id
        assert (original.deleted_at is not None) == deleted
    else:
        imported = import_dataset(config, overwrite=True)
        assert imported.id == original.id
        assert imported.database_id == target.id
        assert imported.table_name == "target_name"
        assert imported.deleted_at is None


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("null_key", ["schema", "catalog"])
def test_import_dataset_changed_database_ambiguous_null_identity(
    mocker: MockerFixture, session: Session, deleted: bool, null_key: str
) -> None:
    """An ambiguous lookup must not report success without moving the dataset."""
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "raise_for_access")
    SqlaTable.metadata.create_all(session.get_bind())
    source = Database(database_name="source", sqlalchemy_uri="sqlite://")
    target = Database(database_name="target", sqlalchemy_uri="sqlite://")
    original = SqlaTable(
        table_name="moving_dataset", schema="main", catalog="primary", database=source
    )
    other = SqlaTable(
        table_name="moving_dataset", schema="main", catalog="primary", database=target
    )
    setattr(other, null_key, "other")
    if deleted:
        original.deleted_at = datetime(2026, 1, 1)
    session.add_all([source, target, original, other])
    session.flush()
    config = {
        "uuid": str(original.uuid),
        "table_name": original.table_name,
        "schema": "main",
        "catalog": "primary",
        "database_id": target.id,
        null_key: None,
    }

    with pytest.raises(ImportFailedError, match="cannot be moved.*ambiguous"):
        import_dataset(config, overwrite=True)

    assert original.database_id == source.id
    assert (original.deleted_at is not None) == deleted
    assert original.schema == "main"
    assert original.catalog == "primary"


def test_export_import_round_trip_keeps_a_cleared_default_datetime_column(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The marker for a cleared default datetime column lives in ``extra``, so it
    travels with the bundle like any other key, and the imported dataset keeps
    no default.
    """
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.connectors.sqla.models import MAIN_DTTM_COL_CLEARED_KEY

    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    extra = {MAIN_DTTM_COL_CLEARED_KEY: True, "warning_markdown": "careful"}
    sqla_table = SqlaTable(
        table_name="my_table",
        database=database,
        columns=[TableColumn(column_name="ds", type="TIMESTAMP", is_dttm=True)],
        main_dttm_col=None,
        extra=json.dumps(extra),
    )
    db.session.add(sqla_table)
    db.session.flush()

    config = yaml.safe_load(ExportDatasetsCommand._file_content(sqla_table))  # pylint: disable=protected-access
    assert config["extra"] == extra

    config = ImportV1DatasetSchema().load(config)
    db.session.delete(sqla_table)
    db.session.flush()
    config["database_id"] = database.id

    imported = import_dataset(config)

    assert imported.main_dttm_col is None
    assert imported.extra_dict == extra


def test_import_dataset(mocker: MockerFixture, session: Session) -> None:
    """
    Test importing a dataset.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    dataset_uuid = uuid.uuid4()
    config = {
        "table_name": "my_table",
        "main_dttm_col": "ds",
        "description": "This is the description",
        "default_endpoint": None,
        "offset": -8,
        "cache_timeout": 3600,
        "catalog": "public",
        "schema": "my_schema",
        "sql": None,
        "params": {
            "remote_id": 64,
            "database_name": "examples",
            "import_time": 1606677834,
        },
        "template_params": {
            "answer": "42",
        },
        "filter_select_enabled": True,
        "fetch_values_predicate": "foo IN (1, 2)",
        "extra": {"warning_markdown": "*WARNING*"},
        "uuid": dataset_uuid,
        "metrics": [
            {
                "metric_name": "cnt",
                "verbose_name": None,
                "metric_type": None,
                "expression": "COUNT(*)",
                "description": None,
                "d3format": None,
                "extra": {"warning_markdown": None},
                "warning_text": None,
                "uuid": "00000000-0000-0000-0000-000000000001",
            }
        ],
        "columns": [
            {
                "column_name": "profit",
                "verbose_name": None,
                "is_dttm": None,
                "is_active": None,
                "type": "INTEGER",
                "groupby": None,
                "filterable": None,
                "expression": "revenue-expenses",
                "description": None,
                "python_date_format": None,
                "extra": {
                    "certified_by": "User",
                },
                "uuid": "00000000-0000-0000-0000-000000000002",
            }
        ],
        "folders": [
            {
                "uuid": "00000000-0000-0000-0000-000000000000",
                "type": "folder",
                "name": "Engineering",
                "children": [
                    {
                        "uuid": "00000000-0000-0000-0000-000000000001",
                        "type": "folder",
                        "name": "Core",
                        "children": [
                            {
                                "uuid": "00000000-0000-0000-0000-000000000004",
                                "type": "metric",
                                "name": "cnt",
                            },
                        ],
                    },
                ],
            },
            {
                "uuid": "00000000-0000-0000-0000-000000000002",
                "type": "folder",
                "name": "Sales",
                "children": [
                    {
                        "uuid": "00000000-0000-0000-0000-000000000003",
                        "type": "folder",
                        "name": "Core",
                        "children": [
                            {
                                "uuid": "00000000-0000-0000-0000-000000000005",
                                "type": "column",
                                "name": "profit",
                            },
                        ],
                    },
                ],
            },
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    sqla_table = import_dataset(config)
    assert sqla_table.table_name == "my_table"
    assert sqla_table.main_dttm_col == "ds"
    assert sqla_table.description == "This is the description"
    assert sqla_table.default_endpoint is None
    assert sqla_table.offset == -8
    assert sqla_table.cache_timeout == 3600
    assert sqla_table.catalog == "public"
    assert sqla_table.schema == "my_schema"
    assert sqla_table.sql is None
    assert sqla_table.params == json.dumps(
        {"remote_id": 64, "database_name": "examples", "import_time": 1606677834}
    )
    assert sqla_table.template_params == json.dumps({"answer": "42"})
    assert sqla_table.filter_select_enabled is True
    assert sqla_table.fetch_values_predicate == "foo IN (1, 2)"
    assert sqla_table.extra == '{"warning_markdown": "*WARNING*"}'
    assert sqla_table.uuid == dataset_uuid
    assert len(sqla_table.metrics) == 1
    assert sqla_table.metrics[0].metric_name == "cnt"
    assert sqla_table.metrics[0].verbose_name is None
    assert sqla_table.metrics[0].metric_type is None
    assert sqla_table.metrics[0].expression == "COUNT(*)"
    assert sqla_table.metrics[0].description is None
    assert sqla_table.metrics[0].d3format is None
    assert sqla_table.metrics[0].extra == '{"warning_markdown": null}'
    assert sqla_table.metrics[0].warning_text is None
    assert sqla_table.metrics[0].uuid == uuid.UUID(
        "00000000-0000-0000-0000-000000000001"
    )
    assert len(sqla_table.columns) == 1
    assert sqla_table.columns[0].column_name == "profit"
    assert sqla_table.columns[0].verbose_name is None
    assert sqla_table.columns[0].is_dttm is False
    assert sqla_table.columns[0].is_active is True
    assert sqla_table.columns[0].type == "INTEGER"
    assert sqla_table.columns[0].groupby is True
    assert sqla_table.columns[0].filterable is True
    assert sqla_table.columns[0].expression == "revenue-expenses"
    assert sqla_table.columns[0].description is None
    assert sqla_table.columns[0].python_date_format is None
    assert sqla_table.columns[0].extra == '{"certified_by": "User"}'
    assert sqla_table.columns[0].uuid == uuid.UUID(
        "00000000-0000-0000-0000-000000000002"
    )
    assert sqla_table.folders == [
        {
            "uuid": "00000000-0000-0000-0000-000000000000",
            "type": "folder",
            "name": "Engineering",
            "children": [
                {
                    "uuid": "00000000-0000-0000-0000-000000000001",
                    "type": "folder",
                    "name": "Core",
                    "children": [
                        {
                            "uuid": "00000000-0000-0000-0000-000000000004",
                            "type": "metric",
                            "name": "cnt",
                        },
                    ],
                },
            ],
        },
        {
            "uuid": "00000000-0000-0000-0000-000000000002",
            "type": "folder",
            "name": "Sales",
            "children": [
                {
                    "uuid": "00000000-0000-0000-0000-000000000003",
                    "type": "folder",
                    "name": "Core",
                    "children": [
                        {
                            "uuid": "00000000-0000-0000-0000-000000000005",
                            "type": "column",
                            "name": "profit",
                        },
                    ],
                },
            ],
        },
    ]
    assert sqla_table.database.uuid == database.uuid
    assert sqla_table.database.id == database.id


def test_export_import_round_trip_preserves_metric_folder_membership(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A metric (or column) assigned to a custom folder must stay in that folder
    after the dataset is exported and imported into another workspace.

    Folder leaves reference metrics/columns by UUID. If the export drops the
    metric/column UUIDs, the importer recreates them with fresh random UUIDs
    while the ``folders`` JSON still points at the originals — so the metric can
    no longer be matched to its folder and is re-homed to the default folder.
    This exercises the full export -> import round trip and asserts the
    imported metric/column keep the UUIDs the folder leaves reference.
    """
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.connectors.sqla.models import SqlMetric

    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    # --- source workspace: a dataset with a metric + column pinned to a custom
    # folder, referenced by UUID ---
    source_db = Database(database_name="source_db", sqlalchemy_uri="sqlite://")
    db.session.add(source_db)
    db.session.flush()

    metric_uuid = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
    column_uuid = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
    folder_uuid = uuid.UUID("00000000-0000-0000-0000-0000000000c3")

    sqla_table = SqlaTable(
        table_name="my_table",
        database=source_db,
        columns=[
            TableColumn(column_name="profit", type="INTEGER", uuid=column_uuid),
        ],
        metrics=[
            SqlMetric(metric_name="cnt", expression="COUNT(*)", uuid=metric_uuid),
        ],
        folders=[
            {
                "uuid": str(folder_uuid),
                "type": "folder",
                "name": "Custom",
                "children": [
                    {"uuid": str(metric_uuid), "type": "metric"},
                    {"uuid": str(column_uuid), "type": "column"},
                ],
            },
        ],
    )
    db.session.add(sqla_table)
    db.session.flush()

    # --- export (command-level YAML payload) ---
    config = yaml.safe_load(ExportDatasetsCommand._file_content(sqla_table))  # pylint: disable=protected-access

    # The exported metric/column must carry their UUIDs so the folder
    # references survive the round trip.
    assert config["metrics"][0].get("uuid") == str(metric_uuid)
    assert any(col.get("uuid") == str(column_uuid) for col in config["columns"])

    # The import schema must accept and preserve those UUIDs; without the schema
    # fields it would reject them as unknown and the round trip would break.
    loaded = ImportV1DatasetSchema().load(config)
    assert loaded["metrics"][0]["uuid"] == metric_uuid
    assert any(col["uuid"] == column_uuid for col in loaded["columns"])

    # --- import into another workspace ---
    # Model a separate workspace: drop the source dataset so its UUIDs are free
    # (a fresh workspace has never seen them), then import against a fresh
    # database and a brand-new dataset UUID so the importer creates the
    # metric/column anew from the exported payload.
    db.session.delete(sqla_table)
    db.session.flush()

    target_db = Database(database_name="target_db", sqlalchemy_uri="sqlite://")
    db.session.add(target_db)
    db.session.flush()
    config["database_id"] = target_db.id
    config["uuid"] = str(uuid.uuid4())

    imported = import_dataset(config)

    # The metric/column must be recreated with their original UUIDs so the
    # typed folder leaves still resolve to them — i.e. they stay in the custom
    # folder rather than being re-homed to the default one.
    imported_metric = next(m for m in imported.metrics if m.metric_name == "cnt")
    assert imported_metric.uuid == metric_uuid
    imported_column = next(c for c in imported.columns if c.column_name == "profit")
    assert imported_column.uuid == column_uuid

    # The folders JSON is stored verbatim (it round-trips with or without the
    # fix); the uuid assertions above are the real gate that its leaves still
    # resolve to the imported children. This just documents the expected shape.
    assert imported.folders == [
        {
            "uuid": str(folder_uuid),
            "type": "folder",
            "name": "Custom",
            "children": [
                {"uuid": str(metric_uuid), "type": "metric"},
                {"uuid": str(column_uuid), "type": "column"},
            ],
        },
    ]


def _export_and_load_non_iso_dataset(
    python_date_format: str = "%d/%m/%Y",
) -> dict[str, Any]:
    """Export a ``%d/%m/%Y`` dataset, load it with the import schema, delete it."""
    from superset.commands.dataset.export import ExportDatasetsCommand

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    source_db = Database(
        database_name="source_db", sqlalchemy_uri="postgresql://u:p@host/source"
    )
    db.session.add(source_db)
    db.session.flush()

    sqla_table = SqlaTable(
        table_name="my_table",
        database=source_db,
        columns=[
            TableColumn(
                column_name="ds",
                type="VARCHAR(10)",
                is_dttm=True,
                python_date_format=python_date_format,
            ),
        ],
    )
    db.session.add(sqla_table)
    db.session.flush()

    config = yaml.safe_load(ExportDatasetsCommand._file_content(sqla_table))  # pylint: disable=protected-access
    assert config["columns"][0]["python_date_format"] == python_date_format

    loaded = ImportV1DatasetSchema().load(config)
    assert loaded["columns"][0]["python_date_format"] == python_date_format

    db.session.delete(sqla_table)
    db.session.flush()
    loaded["uuid"] = uuid.uuid4()
    return loaded


def test_export_import_round_trip_keeps_non_iso_python_date_format(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A PostgreSQL dataset whose temporal string column uses a non-ISO
    ``python_date_format`` (``%d/%m/%Y``, which PostgreSQL parses with
    ``TO_TIMESTAMP``) can be exported and imported again: the import schema
    accepts the exported value and the imported column keeps it.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    loaded = _export_and_load_non_iso_dataset()

    target_db = Database(
        database_name="target_db", sqlalchemy_uri="postgresql://u:p@host/target"
    )
    db.session.add(target_db)
    db.session.flush()
    loaded["database_id"] = target_db.id

    imported = import_dataset(loaded)

    imported_column = next(c for c in imported.columns if c.column_name == "ds")
    assert imported_column.python_date_format == "%d/%m/%Y"
    assert imported_column.is_dttm is True


def test_export_import_round_trip_keeps_a_tz_name_date_format(
    mocker: MockerFixture, session: Session
) -> None:
    """
    ``%Y-%m-%dT%H:%M:%S%Z`` passed the earlier rule, where a naive date renders
    ``%Z`` empty, so a dataset storing it still re-imports on any engine.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    loaded = _export_and_load_non_iso_dataset("%Y-%m-%dT%H:%M:%S%Z")

    target_db = Database(database_name="target_db", sqlalchemy_uri="sqlite://")
    db.session.add(target_db)
    db.session.flush()
    loaded["database_id"] = target_db.id

    imported = import_dataset(loaded)

    imported_column = next(c for c in imported.columns if c.column_name == "ds")
    assert imported_column.python_date_format == "%Y-%m-%dT%H:%M:%S%Z"


def test_import_rejects_non_iso_python_date_format_on_other_engines(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Importing that dataset into an engine that can't parse ``%d/%m/%Y`` fails,
    as it did before non-ISO formats were accepted anywhere.
    """
    from superset.commands.importers.exceptions import IncorrectFormatError

    mocker.patch.object(security_manager, "can_access", return_value=True)
    loaded = _export_and_load_non_iso_dataset()

    target_db = Database(database_name="target_db", sqlalchemy_uri="sqlite://")
    db.session.add(target_db)
    db.session.flush()
    loaded["database_id"] = target_db.id

    with pytest.raises(IncorrectFormatError, match="python_date_format"):
        import_dataset(loaded)


def test_import_reusing_an_existing_dataset_skips_the_date_format_check(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A chart import reuses an existing dataset (``overwrite=False``) without
    applying the bundle's columns, so their formats aren't checked against it.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    loaded = _export_and_load_non_iso_dataset()

    target_db = Database(database_name="target_db", sqlalchemy_uri="sqlite://")
    db.session.add(target_db)
    db.session.flush()
    existing = SqlaTable(table_name="my_table", database=target_db, uuid=loaded["uuid"])
    db.session.add(existing)
    db.session.flush()
    loaded["database_id"] = target_db.id

    assert import_dataset(loaded, overwrite=False) is existing


def test_import_overwrite_checks_the_stored_column_type(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite keeps the stored column type the bundle omits, so a
    ``%d/%m/%Y`` format landing on a stored INTEGER column is rejected.
    """
    from superset.commands.importers.exceptions import IncorrectFormatError

    mocker.patch.object(security_manager, "can_access", return_value=True)
    loaded = _export_and_load_non_iso_dataset()
    del loaded["columns"][0]["type"]

    target_db = Database(
        database_name="target_db", sqlalchemy_uri="postgresql://u:p@host/target"
    )
    db.session.add(target_db)
    db.session.flush()
    existing = SqlaTable(
        table_name="my_table",
        database=target_db,
        uuid=loaded["uuid"],
        columns=[TableColumn(column_name="ds", type="INTEGER")],
    )
    db.session.add(existing)
    db.session.flush()
    loaded["database_id"] = target_db.id

    with pytest.raises(IncorrectFormatError, match="python_date_format"):
        import_dataset(loaded, overwrite=True)


def test_import_overwrite_accepts_a_format_on_the_stored_string_column(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The type an overwrite keeps comes from the stored column: ``%d/%m/%Y``
    imports onto a stored ``VARCHAR(10)`` the bundle doesn't type.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    loaded = _export_and_load_non_iso_dataset()
    del loaded["columns"][0]["type"]

    target_db = Database(
        database_name="target_db", sqlalchemy_uri="postgresql://u:p@host/target"
    )
    db.session.add(target_db)
    db.session.flush()
    existing = SqlaTable(
        table_name="my_table",
        database=target_db,
        uuid=loaded["uuid"],
        columns=[TableColumn(column_name="ds", type="VARCHAR(10)")],
    )
    db.session.add(existing)
    db.session.flush()
    loaded["database_id"] = target_db.id

    imported = import_dataset(loaded, overwrite=True)

    imported_column = next(c for c in imported.columns if c.column_name == "ds")
    assert imported_column.python_date_format == "%d/%m/%Y"


def test_import_dataset_clone_with_duplicate_child_uuid_gets_fresh_uuid(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Cloning a dataset by importing its config under a new dataset UUID must not
    fail when the original — and its metric/column UUIDs — still exist.

    Metric/column UUIDs are globally unique but matched only within their parent
    on import, so an unchanged child UUID under a *new* dataset would otherwise
    violate the unique constraint on INSERT. The importer drops the colliding
    UUID and lets a fresh one be assigned, so the clone imports cleanly (the
    pre-uuid-export behavior for that workflow).
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    metric_uuid = "00000000-0000-0000-0000-0000000000d4"
    column_uuid = "00000000-0000-0000-0000-0000000000e5"
    config = {
        "table_name": "my_table",
        "uuid": str(uuid.uuid4()),
        "metrics": [
            {"metric_name": "cnt", "expression": "COUNT(*)", "uuid": metric_uuid},
        ],
        "columns": [
            {"column_name": "profit", "type": "INTEGER", "uuid": column_uuid},
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    original = import_dataset(copy.deepcopy(config))
    assert str(original.metrics[0].uuid) == metric_uuid
    assert str(original.columns[0].uuid) == column_uuid

    # Clone: same child UUIDs, but a new dataset UUID and name (as a user editing
    # the exported config to duplicate the dataset would produce).
    clone_config = copy.deepcopy(config)
    clone_config["table_name"] = "my_table_clone"
    clone_config["uuid"] = str(uuid.uuid4())

    clone = import_dataset(clone_config)

    # The clone imports without hitting the unique constraint, and its children
    # receive fresh UUIDs while the original keeps its own.
    assert clone.id != original.id
    assert [m.metric_name for m in clone.metrics] == ["cnt"]
    assert [c.column_name for c in clone.columns] == ["profit"]
    assert str(clone.metrics[0].uuid) != metric_uuid
    assert str(clone.columns[0].uuid) != column_uuid
    assert str(original.metrics[0].uuid) == metric_uuid
    assert str(original.columns[0].uuid) == column_uuid


def test_import_dataset_clone_overwrite_reimport_keeps_fresh_child_uuid(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Overwriting a cloned dataset with its own bundle must not resurrect the
    original's child UUIDs.

    On the overwrite path children sync with ``sync=["columns", "metrics"]`` and
    are matched within the parent by name, so re-importing the clone bundle
    (which still carries the original's metric/column UUIDs) would otherwise
    ``setattr`` those UUIDs onto the clone's children and violate the global
    unique constraint at flush. The importer drops any incoming child UUID owned
    by a different row on the UPDATE branch too, so the overwrite succeeds and
    the clone's children keep the fresh UUIDs assigned on first import.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    metric_uuid = "00000000-0000-0000-0000-0000000000d6"
    column_uuid = "00000000-0000-0000-0000-0000000000e7"
    config = {
        "table_name": "my_table",
        "uuid": str(uuid.uuid4()),
        "metrics": [
            {"metric_name": "cnt", "expression": "COUNT(*)", "uuid": metric_uuid},
        ],
        "columns": [
            {"column_name": "profit", "type": "INTEGER", "uuid": column_uuid},
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    original = import_dataset(copy.deepcopy(config))

    # Clone under a new dataset UUID and name; its children get fresh UUIDs
    # because the originals still exist.
    clone_config = copy.deepcopy(config)
    clone_config["table_name"] = "my_table_clone"
    clone_config["uuid"] = str(uuid.uuid4())
    clone = import_dataset(copy.deepcopy(clone_config))
    fresh_metric_uuid = str(clone.metrics[0].uuid)
    fresh_column_uuid = str(clone.columns[0].uuid)
    assert fresh_metric_uuid != metric_uuid
    assert fresh_column_uuid != column_uuid

    # Re-import the same clone bundle with overwrite=True. The children match by
    # (table_id, name), and the bundle still carries the original's UUIDs; the
    # guard must keep this from writing them onto the clone's children.
    reimported = import_dataset(copy.deepcopy(clone_config), overwrite=True)

    assert reimported.id == clone.id
    assert [m.metric_name for m in reimported.metrics] == ["cnt"]
    assert [c.column_name for c in reimported.columns] == ["profit"]
    # The clone keeps its fresh child UUIDs and the original is untouched.
    assert str(reimported.metrics[0].uuid) == fresh_metric_uuid
    assert str(reimported.columns[0].uuid) == fresh_column_uuid
    assert str(original.metrics[0].uuid) == metric_uuid
    assert str(original.columns[0].uuid) == column_uuid


def test_import_dataset_null_child_uuid_keeps_existing(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An explicit ``uuid: null`` must not wipe an existing child's UUID.

    The child import schemas accept ``uuid=None``. Without the guard the
    overwrite path would ``setattr`` that ``None`` onto the matched child and
    persist a literal NULL — the column is nullable and ``unique`` permits
    repeated NULLs, so it would fail silently and orphan every folder leaf
    pointing at that child.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    metric_uuid = "00000000-0000-0000-0000-0000000000f8"
    config: dict[str, Any] = {
        "table_name": "my_table",
        "uuid": str(uuid.uuid4()),
        "metrics": [
            {"metric_name": "cnt", "expression": "COUNT(*)", "uuid": metric_uuid},
        ],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }
    dataset = import_dataset(copy.deepcopy(config))
    assert str(dataset.metrics[0].uuid) == metric_uuid

    # Re-import the same bundle with the child uuid explicitly nulled.
    nulled = copy.deepcopy(config)
    nulled["metrics"][0]["uuid"] = None
    reimported = import_dataset(nulled, overwrite=True)

    assert reimported.id == dataset.id
    assert reimported.metrics[0].uuid is not None
    assert str(reimported.metrics[0].uuid) == metric_uuid


def test_import_dataset_ambiguous_child_aborts_instead_of_half_applying(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An ambiguous metric/column match must abort the import, not half-apply it.

    Children are matched within their parent by name *or* UUID, so a payload
    metric can match one existing metric by name and a *different* one by UUID.
    That raises ``MultipleResultsFound`` from inside the child import — after
    the dataset's own fields were already updated and after earlier siblings
    were already imported. Swallowing it (the legacy dataset-level contract)
    would report success over a partially-applied import, so the importer must
    raise ``ImportFailedError`` and let the transaction roll everything back.
    """
    from superset.connectors.sqla.models import SqlMetric

    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    a_uuid = "00000000-0000-0000-0000-0000000000a1"
    cnt_uuid = "00000000-0000-0000-0000-0000000000a2"
    dataset_uuid = str(uuid.uuid4())
    config: dict[str, Any] = {
        "table_name": "my_table",
        "description": "as exported",
        "uuid": dataset_uuid,
        "metrics": [
            {"metric_name": "a", "expression": "COUNT(*)", "uuid": a_uuid},
            {"metric_name": "cnt", "expression": "COUNT(*)", "uuid": cnt_uuid},
        ],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }
    dataset = import_dataset(copy.deepcopy(config))

    # Simulate the target instance drifting: ``cnt`` is renamed to ``cnt_old``
    # (keeping its UUID) and a brand-new metric takes the name ``cnt``. The
    # dataset itself is edited too.
    renamed = next(m for m in dataset.metrics if m.metric_name == "cnt")
    renamed.metric_name = "cnt_old"
    new_cnt_uuid = str(uuid.uuid4())
    dataset.metrics.append(
        SqlMetric(metric_name="cnt", expression="COUNT(1)", uuid=new_cnt_uuid)
    )
    dataset.description = "edited in the UI"
    db.session.flush()
    db.session.commit()

    # Re-import the *original* bundle: its ``cnt``/``cnt_uuid`` metric matches
    # the new ``cnt`` by name and ``cnt_old`` by UUID.
    with pytest.raises(ImportFailedError) as excinfo:
        import_dataset(copy.deepcopy(config), overwrite=True)

    assert "matches two different existing" in str(excinfo.value)
    assert "my_table" in str(excinfo.value)

    # Because it raised, the caller's transaction can undo everything; nothing
    # from the aborted import is visible afterwards.
    db.session.rollback()

    reloaded = db.session.query(SqlaTable).filter_by(uuid=dataset_uuid).one()
    # The parent's scalar fields were NOT overwritten by the aborted payload.
    assert reloaded.description == "edited in the UI"
    # No metric was added, renamed, or deleted by the aborted import.
    assert sorted(m.metric_name for m in reloaded.metrics) == ["a", "cnt", "cnt_old"]
    assert {m.metric_name: str(m.uuid) for m in reloaded.metrics} == {
        "a": a_uuid,
        "cnt_old": cnt_uuid,
        "cnt": new_cnt_uuid,
    }


def _dataset_config_with_children(
    metrics: list[dict[str, Any]],
    columns: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "version": "1.0.0",
        "table_name": "my_table",
        "uuid": str(uuid.uuid4()),
        "database_uuid": str(uuid.uuid4()),
        "metrics": metrics,
        "columns": columns,
    }


def test_import_dataset_virtual_checks_sql_table_access(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A virtual dataset import validates access to the tables its SQL
    references, not only access to the dataset object itself.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    mocker.patch.object(security_manager, "can_access", return_value=True)

    def raise_for_access(**kwargs: object) -> None:
        # Deny only the SQL/table-level check; the datasource-level check passes.
        if kwargs.get("sql"):
            raise SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
                    message="You need access to the following tables",
                    level=ErrorLevel.ERROR,
                )
            )

    mocker.patch.object(
        security_manager, "raise_for_access", side_effect=raise_for_access
    )

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id
    config["sql"] = "SELECT * FROM secret_table"

    with pytest.raises(DatasetAccessDeniedError):
        import_dataset(config)


def test_import_dataset_virtual_sql_check_receives_template_params(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Jinja-templated SQL only resolves its real table references once the
    template params are applied, so they must reach the access check.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    mocker.patch.object(security_manager, "can_access", return_value=True)
    raise_for_access = mocker.patch.object(security_manager, "raise_for_access")

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id
    config["sql"] = (
        "{% if flag %}SELECT * FROM secret_table{% else %}SELECT 1{% endif %}"  # noqa: E501
    )
    config["template_params"] = {"flag": True}

    import_dataset(config)

    sql_call = next(
        call for call in raise_for_access.call_args_list if call.kwargs.get("sql")
    )
    assert sql_call.kwargs["template_params"] == {"flag": True}
    # Empty strings in the export payload must not be forwarded verbatim.
    assert sql_call.kwargs["schema"] is None


@pytest.mark.parametrize(
    "error",
    [
        SupersetParseError("SELECT", message="Could not parse SQL"),
        TemplateError("Could not render SQL"),
    ],
)
def test_import_dataset_virtual_invalid_sql_is_rejected_as_bad_payload(
    error: Exception, mocker: MockerFixture, session: Session
) -> None:
    """
    SQL that cannot be parsed or rendered can't be access-checked, so the
    import fails closed as an invalid payload rather than an access denial.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    mocker.patch.object(security_manager, "can_access", return_value=True)

    def raise_for_access(**kwargs: object) -> None:
        # Only the SQL/table-level check fails, so the test still fails if the
        # datasource-level call is the one that raises.
        if kwargs.get("sql"):
            raise error

    mocker.patch.object(
        security_manager, "raise_for_access", side_effect=raise_for_access
    )

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id
    config["sql"] = "SELECT +/"

    with pytest.raises(IncorrectFormatError, match="Invalid SQL"):
        import_dataset(config)


def test_import_dataset_repoint_authorizes_requested_binding_pre_mutation(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Regression guard (schema-swap): an overwrite that repoints a dataset to a
    new schema must authorize the REQUESTED binding with allow_editorship=False
    and do so BEFORE the row is mutated -- otherwise the per-table lookup
    resolves the dataset itself (whose perm omits the schema) and a
    datasource_access holder could repoint it to a schema they can't read.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    ds_uuid = str(uuid.uuid4())
    existing = SqlaTable(
        table_name="orders",
        schema="public",
        catalog=None,
        database=database,
        uuid=ds_uuid,
    )
    db.session.add(existing)
    db.session.flush()

    mocker.patch.object(security_manager, "can_access", return_value=True)
    seen: dict[str, Any] = {}

    def record(**kwargs: Any) -> None:
        if kwargs.get("table") is not None or kwargs.get("sql") is not None:
            seen["kwargs"] = kwargs
            seen["stored_schema"] = db.session.get(SqlaTable, existing.id).schema

    mocker.patch.object(security_manager, "raise_for_access", side_effect=record)

    config = copy.deepcopy(dataset_fixture)
    config.update(
        {
            "uuid": ds_uuid,
            "table_name": "orders",
            "schema": "private",
            "catalog": None,
            "sql": "",
            "database_id": database.id,
            "metrics": [],
            "columns": [],
        }
    )
    import_dataset(config, overwrite=True)

    assert seen["kwargs"].get("allow_editorship") is False
    assert seen["kwargs"]["table"].schema == "private"  # requested, not stored
    assert seen["stored_schema"] == "public"  # check ran before import_from_dict


def test_import_dataset_metadata_only_skips_binding_check(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Regression guard (over-restriction): a metadata-only re-import (unchanged
    table binding) must NOT run the table/SQL access check, so an editor
    without separate data access can still re-import non-binding changes --
    matching UpdateDatasetCommand, which only revalidates on a source change.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    ds_uuid = str(uuid.uuid4())
    existing = SqlaTable(
        table_name="orders",
        schema="public",
        catalog=None,
        database=database,
        uuid=ds_uuid,
        description="old",
    )
    db.session.add(existing)
    db.session.flush()

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)
    binding_checks: list[dict[str, Any]] = []

    def record(**kwargs: Any) -> None:
        if kwargs.get("table") is not None or kwargs.get("sql") is not None:
            binding_checks.append(kwargs)

    mocker.patch.object(security_manager, "raise_for_access", side_effect=record)

    config = copy.deepcopy(dataset_fixture)
    config.update(
        {
            "uuid": ds_uuid,
            "table_name": "orders",
            "schema": "public",
            "catalog": None,
            "sql": "",
            "database_id": database.id,
            "description": "new description",
            "metrics": [],
            "columns": [],
        }
    )
    import_dataset(config, overwrite=True)

    assert binding_checks == []  # unchanged binding -> no table/SQL access check


def test_import_dataset_database_repoint_runs_binding_check(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Regression guard: an overwrite that keeps table/schema/catalog/sql but
    points at a DIFFERENT database still repoints the dataset, so the binding
    check must run against the new database with allow_editorship=False -- the
    database is part of the binding (matching UpdateDatasetCommand's repoint).
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    db_a = Database(database_name="db_a", sqlalchemy_uri="sqlite://")
    db_b = Database(database_name="db_b", sqlalchemy_uri="sqlite://")
    db.session.add_all([db_a, db_b])
    db.session.flush()
    ds_uuid = str(uuid.uuid4())
    existing = SqlaTable(
        table_name="orders",
        schema="public",
        catalog=None,
        database=db_a,
        uuid=ds_uuid,
    )
    db.session.add(existing)
    db.session.flush()

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)
    binding_checks: list[dict[str, Any]] = []

    def record(**kwargs: Any) -> None:
        if kwargs.get("table") is not None or kwargs.get("sql") is not None:
            binding_checks.append(kwargs)

    mocker.patch.object(security_manager, "raise_for_access", side_effect=record)

    config = copy.deepcopy(dataset_fixture)
    config.update(
        {
            "uuid": ds_uuid,
            "table_name": "orders",
            "schema": "public",
            "catalog": None,
            "sql": "",
            "database_id": db_b.id,  # repoint to a different database
            "metrics": [],
            "columns": [],
        }
    )
    imported = import_dataset(config, overwrite=True)

    assert len(binding_checks) == 1
    # Authorized against the REQUESTED connection, not the stored one.
    assert binding_checks[0]["database"] is db_b
    assert binding_checks[0]["table"].table == "orders"
    assert binding_checks[0].get("allow_editorship") is False
    assert imported.id == existing.id
    assert imported.database_id == db_b.id


def test_import_dataset_template_params_only_change_runs_binding_check(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Regression guard (templated repoint): an overwrite that keeps the SQL text
    but changes only ``template_params`` still repoints where a Jinja ``FROM``
    resolves, so the binding check must run against the NEW params with
    allow_editorship=False -- the stored params are not what the overwrite
    executes.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    ds_uuid = str(uuid.uuid4())
    existing = SqlaTable(
        table_name="orders",
        schema="public",
        catalog=None,
        database=database,
        sql="SELECT * FROM {{ t }}",
        template_params=json.dumps({"t": "public.ok"}),
        uuid=ds_uuid,
    )
    db.session.add(existing)
    db.session.flush()

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)
    binding_checks: list[dict[str, Any]] = []

    def record(**kwargs: Any) -> None:
        if kwargs.get("sql") is not None:
            binding_checks.append(kwargs)

    mocker.patch.object(security_manager, "raise_for_access", side_effect=record)

    config = copy.deepcopy(dataset_fixture)
    config.update(
        {
            "uuid": ds_uuid,
            "table_name": "orders",
            "schema": "public",
            "catalog": None,
            "sql": "SELECT * FROM {{ t }}",  # unchanged SQL text
            "database_id": database.id,
            "template_params": {"t": "private.secret"},  # repoints the FROM
            "metrics": [],
            "columns": [],
        }
    )
    import_dataset(config, overwrite=True)

    assert len(binding_checks) == 1
    assert binding_checks[0]["template_params"] == {"t": "private.secret"}
    assert binding_checks[0].get("allow_editorship") is False


def _existing_dataset(**overrides: Any) -> tuple[SqlaTable, Database]:
    """
    Persist a dataset to overwrite-import -- by default a virtual one reading
    ``SELECT * FROM orders`` in ``private``.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    existing = SqlaTable(
        **{
            "table_name": "orders_report",
            "schema": "private",
            "catalog": None,
            "database": database,
            "sql": "SELECT * FROM orders",
            "uuid": str(uuid.uuid4()),
            **overrides,
        }
    )
    db.session.add(existing)
    db.session.flush()
    return existing, database


def _overwrite_config(existing: SqlaTable, **overrides: Any) -> dict[str, Any]:
    """An overwrite config for ``existing`` repeating its stored binding."""
    config = copy.deepcopy(dataset_fixture)
    config.update(
        {
            "uuid": str(existing.uuid),
            "table_name": existing.table_name,
            "schema": existing.schema,
            "catalog": existing.catalog,
            "sql": existing.sql,
            "database_id": existing.database_id,
            "template_params": None,
            "metrics": [],
            "columns": [],
            **overrides,
        }
    )
    return config


def _record_binding_checks(mocker: MockerFixture) -> list[dict[str, Any]]:
    """Allow every access check, recording the table/SQL binding ones."""
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)
    binding_checks: list[dict[str, Any]] = []

    def record(**kwargs: Any) -> None:
        if kwargs.get("table") is not None or kwargs.get("sql") is not None:
            binding_checks.append(kwargs)

    mocker.patch.object(security_manager, "raise_for_access", side_effect=record)
    return binding_checks


def test_import_dataset_template_params_type_change_runs_binding_check(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite that changes only a param's JSON type (``1`` -> ``true``)
    still repoints a templated ``FROM``, so it re-runs the binding check
    rather than being judged unchanged by Python dict equality.
    """
    existing, _ = _existing_dataset(
        sql="SELECT * FROM {{ t }}", template_params=json.dumps({"t": 1})
    )
    binding_checks = _record_binding_checks(mocker)

    import_dataset(_overwrite_config(existing, template_params={"t": True}), True)

    assert len(binding_checks) == 1
    assert binding_checks[0]["template_params"] == {"t": True}


def test_import_dataset_reimport_keeps_legacy_nonobject_params(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Re-importing a bundle whose dataset carries a legacy non-object (but
    executable) ``template_params`` must be treated as an unchanged binding,
    not rejected -- the stored value is unchanged, so this is a metadata-only
    re-import, matching UpdateDatasetCommand's echo handling.
    """
    existing, _ = _existing_dataset(
        sql="SELECT * FROM {{ t }}",
        template_params=json.dumps([["t", "public.ok"]]),
    )
    binding_checks = _record_binding_checks(mocker)

    # The export carries the params as their parsed (list) form.
    import_dataset(
        _overwrite_config(existing, template_params=[["t", "public.ok"]]),
        overwrite=True,
    )

    assert binding_checks == []


def test_import_dataset_binding_check_drops_reserved_params(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The import binding check renders with the submitted params minus the names
    the processor takes as its own keyword arguments, matching execution.
    """
    existing, _ = _existing_dataset(sql="SELECT * FROM {{ t }}")
    binding_checks = _record_binding_checks(mocker)

    import_dataset(
        _overwrite_config(
            existing, template_params={"t": "public.ok", "extra_cache_keys": []}
        ),
        True,
    )

    assert len(binding_checks) == 1
    assert binding_checks[0]["template_params"] == {"t": "public.ok"}


def test_import_dataset_virtual_rename_skips_binding_check(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A virtual dataset's ``table_name`` is only a label, so an overwrite that
    renames it (same SQL, connection, catalog, schema and params) is not a
    repoint -- as with PUT and ``/datasource/save/`` -- and stays open to an
    editor without a grant on the underlying tables.
    """
    existing, _ = _existing_dataset()
    binding_checks = _record_binding_checks(mocker)

    import_dataset(
        _overwrite_config(existing, table_name="orders_report_renamed"),
        overwrite=True,
    )

    assert binding_checks == []


def test_import_dataset_omitted_sql_authorizes_stored_sql_at_requested_schema(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite only applies the keys it carries, so omitting ``sql`` keeps
    the stored SQL. Moving the schema must then authorize that stored SQL as
    it will resolve under the requested schema -- not take the physical
    branch and check ``<schema>.<table_name>``.
    """
    existing, database = _existing_dataset()
    binding_checks = _record_binding_checks(mocker)
    config = _overwrite_config(existing, schema="public")
    del config["sql"]

    import_dataset(config, overwrite=True)

    assert len(binding_checks) == 1
    assert binding_checks[0]["database"] is database
    assert binding_checks[0]["sql"] == "SELECT * FROM orders"
    assert binding_checks[0]["schema"] == "public"
    assert "table" not in binding_checks[0]
    assert binding_checks[0].get("allow_editorship") is False


def test_import_dataset_unreadable_stored_params_fail_closed(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Params stored on a physical dataset are never parsed, and execution would
    still apply a list of pairs (via ``dict.update``). Converting it to a
    templated virtual dataset while omitting ``template_params`` keeps those
    params, so the import refuses to authorize the SQL against a guess.
    """
    existing, _ = _existing_dataset(
        sql=None,
        table_name="orders",
        template_params='[["t", "private.secret"]]',
    )
    binding_checks = _record_binding_checks(mocker)
    config = _overwrite_config(existing, sql="SELECT * FROM {{ t }}")
    del config["template_params"]

    with pytest.raises(IncorrectFormatError, match="template_params"):
        import_dataset(config, overwrite=True)

    assert binding_checks == []


@pytest.mark.parametrize(
    "template_params", ["{bad", '"t"', '["t"]', '[["t", "private.secret"]]']
)
def test_import_dataset_unreadable_config_params_fail_closed(
    mocker: MockerFixture, session: Session, template_params: str
) -> None:
    """
    Params that aren't a JSON object can't be read the way execution reads
    them, so a virtual import carrying them is refused as a bad payload rather
    than authorized against ``{}``.
    """
    existing, _ = _existing_dataset()
    binding_checks = _record_binding_checks(mocker)

    with pytest.raises(IncorrectFormatError, match="template_params"):
        import_dataset(
            _overwrite_config(existing, template_params=template_params),
            overwrite=True,
        )

    assert binding_checks == []


def test_import_dataset_params_checked_as_execution_reads_them(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The import stores a config's params as ``json.dumps(params)`` and
    execution reads them back with ``json_to_dict``. A string value holding
    ``", }"`` must reach the check exactly as execution will read it, or it
    authorizes a branch of the template that never runs.
    """
    existing, _ = _existing_dataset()
    binding_checks = _record_binding_checks(mocker)

    import_dataset(
        _overwrite_config(
            existing,
            sql="SELECT * FROM {{ 'secret_t' if p == 'x, }' else 'ok_t' }}",
            template_params={"p": "x, }"},
        ),
        overwrite=True,
    )

    assert len(binding_checks) == 1
    assert binding_checks[0]["template_params"] == {"p": "x, }"}


@pytest.mark.parametrize(
    "overrides, expected",
    [
        # SQL replaced: the new SQL is authorized at the stored location.
        ({"sql": "SELECT * FROM salaries"}, {"sql": "SELECT * FROM salaries"}),
        # Catalog moved: unqualified names resolve elsewhere.
        ({"catalog": "other"}, {"sql": "SELECT * FROM orders", "catalog": "other"}),
    ],
)
def test_import_dataset_virtual_binding_change_runs_check(
    mocker: MockerFixture,
    session: Session,
    overrides: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """
    Each part of a virtual dataset's binding other than its label is
    re-authorized when an overwrite changes it, at the requested values.
    """
    existing, database = _existing_dataset()
    binding_checks = _record_binding_checks(mocker)

    import_dataset(_overwrite_config(existing, **overrides), overwrite=True)

    assert len(binding_checks) == 1
    assert binding_checks[0]["database"] is database
    assert binding_checks[0].get("allow_editorship") is False
    for key, value in expected.items():
        assert binding_checks[0][key] == value


def test_import_dataset_physical_rename_runs_binding_check(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A physical dataset's ``table_name`` *is* its binding, so an overwrite that
    only renames it points the dataset at another table and is authorized
    against that table.
    """
    existing, _ = _existing_dataset(sql=None, table_name="orders", schema="public")
    binding_checks = _record_binding_checks(mocker)

    import_dataset(_overwrite_config(existing, table_name="salaries"), overwrite=True)

    assert len(binding_checks) == 1
    table = binding_checks[0]["table"]
    assert (table.table, table.schema, table.catalog) == ("salaries", "public", None)
    assert binding_checks[0].get("allow_editorship") is False


def test_import_dataset_omitted_fields_keep_stored_values(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An overwrite only applies the keys it carries: replacing the SQL while
    omitting ``schema`` and ``template_params`` keeps the stored ones, so the
    new SQL is authorized as it will run -- at the stored schema, rendered
    with the stored params.
    """
    existing, _ = _existing_dataset(
        sql="SELECT * FROM {{ t }}",
        template_params=json.dumps({"t": "public.ok"}),
    )
    binding_checks = _record_binding_checks(mocker)
    config = _overwrite_config(existing, sql="SELECT * FROM {{ t }} LIMIT 1")
    del config["schema"]
    del config["template_params"]

    import_dataset(config, overwrite=True)

    assert len(binding_checks) == 1
    assert binding_checks[0]["schema"] == "private"
    assert binding_checks[0]["template_params"] == {"t": "public.ok"}


def test_import_dataset_render_error_is_bad_payload(
    mocker: MockerFixture, session: Session
) -> None:
    """
    SQL that can't be rendered with its params (e.g. ``{{ p + 1 }}`` with
    ``p = "a"``) can't be authorized: the import fails as a bad payload
    rather than surfacing a 500.
    """
    existing, _ = _existing_dataset()
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)

    def render_fails(**kwargs: Any) -> None:
        if kwargs.get("sql"):
            raise TypeError('can only concatenate str (not "int") to str')

    mocker.patch.object(security_manager, "raise_for_access", side_effect=render_fails)

    with pytest.raises(IncorrectFormatError, match="Invalid SQL"):
        import_dataset(
            _overwrite_config(
                existing, sql="SELECT {{ p + 1 }}", template_params={"p": "a"}
            ),
            overwrite=True,
        )


def test_import_dataset_schema_rejects_duplicate_metric_uuids() -> None:
    """
    Two metrics sharing a UUID must be rejected by the import schema.

    UUIDs are globally unique, so such a payload cannot be imported faithfully:
    the second metric would match the first one by UUID and overwrite it in
    place, silently collapsing two metrics into one.
    """
    duplicate = str(uuid.uuid4())
    config = _dataset_config_with_children(
        metrics=[
            {"metric_name": "cnt", "expression": "COUNT(*)", "uuid": duplicate},
            {"metric_name": "cnt2", "expression": "COUNT(1)", "uuid": duplicate},
        ],
        columns=[],
    )

    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatasetSchema().load(config)

    assert "metrics" in excinfo.value.messages
    assert duplicate in str(excinfo.value.messages["metrics"])


def test_import_dataset_schema_rejects_duplicate_column_uuids() -> None:
    """
    Two columns sharing a UUID must be rejected by the import schema.
    """
    duplicate = str(uuid.uuid4())
    config = _dataset_config_with_children(
        metrics=[],
        columns=[
            {"column_name": "profit", "type": "INTEGER", "uuid": duplicate},
            {"column_name": "revenue", "type": "INTEGER", "uuid": duplicate},
        ],
    )

    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatasetSchema().load(config)

    assert "columns" in excinfo.value.messages
    assert duplicate in str(excinfo.value.messages["columns"])


@pytest.mark.parametrize(
    "extra", [{"default_time_filter": "Last dya"}, '{"default_time_filter": "foo"}']
)
def test_import_dataset_schema_rejects_an_invalid_default_time_filter(
    extra: Any,
) -> None:
    """An import with a default time filter the parser rejects fails."""
    config = {**_dataset_config_with_children(metrics=[], columns=[]), "extra": extra}

    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatasetSchema().load(config)

    assert "extra" in excinfo.value.messages


def test_import_dataset_schema_accepts_a_valid_default_time_filter() -> None:
    """A valid default time filter is imported unchanged."""
    config = {
        **_dataset_config_with_children(metrics=[], columns=[]),
        "extra": {"default_time_filter": "Last week"},
    }

    assert ImportV1DatasetSchema().load(config)["extra"] == {
        "default_time_filter": "Last week"
    }


@pytest.mark.parametrize("offset", ["3.5", 3.5])
def test_import_dataset_schema_accepts_fractional_offset(offset: str | float) -> None:
    """A fractional Hours offset is loaded as a float, not rejected or rounded."""
    config = {
        **_dataset_config_with_children(metrics=[], columns=[]),
        "offset": offset,
    }

    assert ImportV1DatasetSchema().load(config)["offset"] == 3.5


def test_import_dataset_keeps_fractional_offset(
    mocker: MockerFixture, session: Session
) -> None:
    """Importing a dataset with a fractional Hours offset stores it unchanged."""
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = {
        "table_name": "my_table",
        "offset": 3.5,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_id": database.id,
    }

    sqla_table = import_dataset(config)

    assert sqla_table.offset == 3.5


def test_import_dataset_schema_allows_distinct_and_missing_child_uuids() -> None:
    """
    Distinct UUIDs — and children with no UUID at all — remain valid.

    Only the ``null``/absent case may repeat: a pre-uuid-export bundle has no
    child UUIDs whatsoever and must keep importing.
    """
    config = _dataset_config_with_children(
        metrics=[
            {"metric_name": "cnt", "expression": "COUNT(*)", "uuid": str(uuid.uuid4())},
            {"metric_name": "cnt2", "expression": "COUNT(1)"},
            {"metric_name": "cnt3", "expression": "COUNT(2)", "uuid": None},
        ],
        columns=[
            {"column_name": "profit", "type": "INTEGER", "uuid": str(uuid.uuid4())},
            {"column_name": "revenue", "type": "INTEGER"},
            {"column_name": "expenses", "type": "INTEGER", "uuid": None},
        ],
    )

    loaded = ImportV1DatasetSchema().load(config)

    assert len(loaded["metrics"]) == 3
    assert len(loaded["columns"]) == 3


def test_import_dataset_no_folder(mocker: MockerFixture, session: Session) -> None:
    """
    Test importing a dataset that was exported without folders.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    dataset_uuid = uuid.uuid4()
    config = {
        "table_name": "my_table",
        "main_dttm_col": "ds",
        "description": "This is the description",
        "default_endpoint": None,
        "offset": -8,
        "cache_timeout": 3600,
        "catalog": "public",
        "schema": "my_schema",
        "sql": None,
        "params": {
            "remote_id": 64,
            "database_name": "examples",
            "import_time": 1606677834,
        },
        "template_params": {
            "answer": "42",
        },
        "filter_select_enabled": True,
        "fetch_values_predicate": "foo IN (1, 2)",
        "extra": {"warning_markdown": "*WARNING*"},
        "uuid": dataset_uuid,
        "metrics": [
            {
                "metric_name": "cnt",
                "verbose_name": None,
                "metric_type": None,
                "expression": "COUNT(*)",
                "description": None,
                "d3format": None,
                "extra": {"warning_markdown": None},
                "warning_text": None,
            }
        ],
        "columns": [
            {
                "column_name": "profit",
                "verbose_name": None,
                "is_dttm": None,
                "is_active": None,
                "type": "INTEGER",
                "groupby": None,
                "filterable": None,
                "expression": "revenue-expenses",
                "description": None,
                "python_date_format": None,
                "extra": {
                    "certified_by": "User",
                },
            }
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    sqla_table = import_dataset(config)
    assert sqla_table.folders is None


def test_import_dataset_skips_has_table_check_without_data_uri(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Importing a dataset with no ``data`` URI should never call
    ``Database.has_table`` - its result only ever gates ``load_data``, which
    is already a no-op when there's no data URI to load. Skipping the call
    avoids an unnecessary round trip to the target database on every
    imported dataset, which is what made bulk imports of many datasets slow
    enough to hit the gunicorn worker timeout.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    has_table = mocker.patch.object(Database, "has_table")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = {
        "table_name": "no_data_table",
        "main_dttm_col": None,
        "description": None,
        "default_endpoint": None,
        "offset": 0,
        "cache_timeout": None,
        "schema": None,
        "sql": None,
        "params": None,
        "template_params": None,
        "filter_select_enabled": False,
        "fetch_values_predicate": None,
        "extra": None,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    import_dataset(config)

    has_table.assert_not_called()


def test_import_dataset_checks_has_table_with_data_uri(
    mocker: MockerFixture, session: Session
) -> None:
    """
    When a ``data`` URI is present, ``Database.has_table`` should still be
    consulted to decide whether the data needs to be (re-)loaded. A table that
    already exists means the data is there, so it must not be re-loaded.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_database", return_value=True)
    has_table = mocker.patch.object(Database, "has_table", return_value=True)
    load_data = mocker.patch("superset.commands.dataset.importers.v1.utils.load_data")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="sqlite://",
        allow_file_upload=True,
    )
    db.session.add(database)
    db.session.flush()

    config = {
        "table_name": "has_data_table",
        "main_dttm_col": None,
        "description": None,
        "default_endpoint": None,
        "offset": 0,
        "cache_timeout": None,
        "schema": None,
        "sql": None,
        "params": None,
        "template_params": None,
        "filter_select_enabled": False,
        "fetch_values_predicate": None,
        "extra": None,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
        "data": "https://example.com/data.csv",
    }

    import_dataset(config)

    has_table.assert_called_once()
    load_data.assert_not_called()


def test_import_dataset_loads_data_when_table_is_missing(
    mocker: MockerFixture, session: Session
) -> None:
    """
    When a ``data`` URI is present and the target table doesn't exist yet, the
    data must actually be loaded. This is the case ``has_table`` exists to
    detect, and the one an inverted or misindented condition would silently
    skip while still satisfying the checks above.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_database", return_value=True)
    has_table = mocker.patch.object(Database, "has_table", return_value=False)
    load_data = mocker.patch("superset.commands.dataset.importers.v1.utils.load_data")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="sqlite://",
        allow_file_upload=True,
    )
    db.session.add(database)
    db.session.flush()

    config = {
        "table_name": "missing_data_table",
        "main_dttm_col": None,
        "description": None,
        "default_endpoint": None,
        "offset": 0,
        "cache_timeout": None,
        "schema": None,
        "sql": None,
        "params": None,
        "template_params": None,
        "filter_select_enabled": False,
        "fetch_values_predicate": None,
        "extra": None,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
        "data": "https://example.com/data.csv",
    }

    import_dataset(config)

    has_table.assert_called_once()
    load_data.assert_called_once()


def test_import_dataset_rejects_non_default_catalog_when_multi_catalog_disabled(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Importing a non-default catalog must fail when the target database has
    multi-catalog disabled, matching the dataset update validation so an import
    can't silently bind a dataset to an unintended catalog.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    # the connection supports catalogs, defaults to "primary", multi-catalog off
    engine_spec = database.db_engine_spec
    mocker.patch.object(engine_spec, "supports_catalog", True)
    mocker.patch.object(engine_spec, "get_default_catalog", return_value="primary")

    config = {
        "table_name": "my_table",
        "schema": "my_schema",
        "catalog": "other_catalog",
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    with pytest.raises(MultiCatalogDisabledValidationError):
        import_dataset(config)


def test_import_dataset_skips_catalog_validation_for_trusted_imports(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Trusted imports (ignore_permissions=True, e.g. example loading) bypass
    catalog validation, so a non-default catalog does not abort the import even
    when the target database has multi-catalog disabled.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    # the connection supports catalogs, defaults to "primary", multi-catalog off
    engine_spec = database.db_engine_spec
    mocker.patch.object(engine_spec, "supports_catalog", True)
    mocker.patch.object(engine_spec, "get_default_catalog", return_value="primary")

    config = {
        "table_name": "my_table",
        "schema": "my_schema",
        "catalog": "other_catalog",
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    sqla_table = import_dataset(config, ignore_permissions=True)
    assert sqla_table.catalog == "other_catalog"


def test_import_command_surfaces_non_default_catalog_as_validation_error(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The dataset import command surfaces a disallowed catalog as a 422
    CommandInvalidError carrying the catalog message, instead of a generic 500.
    """
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.exceptions import CommandInvalidError

    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    db_config = copy.deepcopy(database_config)
    # a URI with a database gives PostgresEngineSpec a non-None default catalog
    db_config["sqlalchemy_uri"] = "postgresql://user:pass@host1/primary"

    ds_config = copy.deepcopy(dataset_fixture)
    ds_config["catalog"] = "other_catalog"

    configs = {
        "databases/imported_database.yaml": db_config,
        "datasets/imported_dataset.yaml": ds_config,
    }

    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDatasetsCommand._import(configs, overwrite=False)

    assert "Only the default catalog is supported for this connection" in str(
        excinfo.value
    )


def test_import_dataset_overwrite_cannot_flip_to_non_default_catalog(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Overwriting an existing dataset with a non-default catalog must fail when
    multi-catalog is disabled, so a UUID-matched import can't flip a
    correctly-bound dataset onto an unintended catalog.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    engine_spec = database.db_engine_spec
    mocker.patch.object(engine_spec, "supports_catalog", True)
    mocker.patch.object(engine_spec, "get_default_catalog", return_value="primary")

    dataset_uuid = uuid.uuid4()
    existing = SqlaTable(
        uuid=dataset_uuid,
        table_name="my_table",
        catalog="primary",
        database_id=database.id,
    )
    db.session.add(existing)
    db.session.flush()

    config = {
        "table_name": "my_table",
        "schema": "my_schema",
        "catalog": "other_catalog",
        "uuid": dataset_uuid,
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    with pytest.raises(MultiCatalogDisabledValidationError):
        import_dataset(config, overwrite=True)

    assert existing.catalog == "primary"


def test_import_dataset_allows_non_default_catalog_when_multi_catalog_enabled(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A non-default catalog imports cleanly when the target database has
    multi-catalog enabled.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="sqlite://",
        extra=json.dumps({"allow_multi_catalog": True}),
    )
    db.session.add(database)
    db.session.flush()

    engine_spec = database.db_engine_spec
    mocker.patch.object(engine_spec, "supports_catalog", True)
    mocker.patch.object(engine_spec, "get_default_catalog", return_value="primary")

    config = {
        "table_name": "my_table",
        "schema": "my_schema",
        "catalog": "other_catalog",
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    sqla_table = import_dataset(config)
    assert sqla_table.catalog == "other_catalog"


def test_import_dataset_allows_default_catalog_when_multi_catalog_disabled(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Re-importing the connection's default catalog is allowed even with
    multi-catalog disabled.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    engine_spec = database.db_engine_spec
    mocker.patch.object(engine_spec, "supports_catalog", True)
    mocker.patch.object(engine_spec, "get_default_catalog", return_value="primary")

    config = {
        "table_name": "my_table",
        "schema": "my_schema",
        "catalog": "primary",
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    sqla_table = import_dataset(config)
    assert sqla_table.catalog == "primary"


@pytest.mark.parametrize(
    "uri_catalog,bundle_catalog",
    [
        ("my_db", "MY_DB"),
        ("MY_DB", "my_db"),
        ("My_Db", "MY_DB"),
    ],
)
def test_import_dataset_folds_default_catalog_spelling(
    mocker: MockerFixture, session: Session, uri_catalog: str, bundle_catalog: str
) -> None:
    """
    A bundle exported from a deployment that spells a Snowflake catalog in one
    case imports into one whose connection spells it in another: the catalog
    is stored under the target's name instead of being refused as non-default.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri=f"snowflake://user:pass@account/{uri_catalog}/public",
    )
    db.session.add(database)
    db.session.flush()
    assert not database.allow_multi_catalog

    config = {
        "table_name": "my_table",
        "schema": "PUBLIC",
        "catalog": bundle_catalog,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    sqla_table = import_dataset(config)
    assert sqla_table.catalog == "MY_DB"


def test_import_dataset_keeps_catalog_spelling_when_multi_catalog_enabled(
    mocker: MockerFixture, session: Session
) -> None:
    """
    With multi-catalog enabled another spelling may be a distinct, quoted
    catalog, so the bundle's value is stored as given.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="snowflake://user:pass@account/MY_DB/public",
        extra=json.dumps({"allow_multi_catalog": True}),
    )
    db.session.add(database)
    db.session.flush()

    config = {
        "table_name": "my_table",
        "schema": "PUBLIC",
        "catalog": "my_db",
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    sqla_table = import_dataset(config)
    assert sqla_table.catalog == "my_db"


def test_import_dataset_keeps_quoted_catalog_case(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A quoted Snowflake catalog is case-sensitive, so another casing is a
    different catalog and is still refused with multi-catalog disabled.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="snowflake://user:pass@account/%22my_db%22/public",
    )
    db.session.add(database)
    db.session.flush()

    config = {
        "table_name": "my_table",
        "schema": "PUBLIC",
        "catalog": "MY_DB",
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    with pytest.raises(MultiCatalogDisabledValidationError):
        import_dataset(config)


def test_import_dataset_duplicate_column(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Test importing a dataset with a column that already exists.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    dataset_uuid = uuid.uuid4()

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")

    db.session.add(database)
    db.session.flush()

    dataset = SqlaTable(
        uuid=dataset_uuid, table_name="existing_dataset", database_id=database.id
    )
    column = TableColumn(column_name="existing_column")
    db.session.add(dataset)
    db.session.add(column)
    db.session.flush()

    config = {
        "table_name": dataset.table_name,
        "main_dttm_col": "ds",
        "description": "This is the description",
        "default_endpoint": None,
        "offset": -8,
        "cache_timeout": 3600,
        "schema": "my_schema",
        "sql": None,
        "params": {
            "remote_id": 64,
            "database_name": "examples",
            "import_time": 1606677834,
        },
        "template_params": {
            "answer": "42",
        },
        "filter_select_enabled": True,
        "fetch_values_predicate": "foo IN (1, 2)",
        "extra": {"warning_markdown": "*WARNING*"},
        "uuid": dataset_uuid,
        "metrics": [
            {
                "metric_name": "cnt",
                "verbose_name": None,
                "metric_type": None,
                "expression": "COUNT(*)",
                "description": None,
                "d3format": None,
                "extra": {"warning_markdown": None},
                "warning_text": None,
            }
        ],
        "columns": [
            {
                "column_name": column.column_name,
                "verbose_name": None,
                "is_dttm": None,
                "is_active": None,
                "type": "INTEGER",
                "groupby": None,
                "filterable": None,
                "expression": "revenue-expenses",
                "description": None,
                "python_date_format": None,
                "extra": {
                    "certified_by": "User",
                },
            }
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    sqla_table = import_dataset(config, overwrite=True)
    assert sqla_table.table_name == dataset.table_name
    assert sqla_table.main_dttm_col == "ds"
    assert sqla_table.description == "This is the description"
    assert sqla_table.default_endpoint is None
    assert sqla_table.offset == -8
    assert sqla_table.cache_timeout == 3600
    assert sqla_table.schema == "my_schema"
    assert sqla_table.sql is None
    assert sqla_table.params == json.dumps(
        {"remote_id": 64, "database_name": "examples", "import_time": 1606677834}
    )
    assert sqla_table.template_params == json.dumps({"answer": "42"})
    assert sqla_table.filter_select_enabled is True
    assert sqla_table.fetch_values_predicate == "foo IN (1, 2)"
    assert sqla_table.extra == '{"warning_markdown": "*WARNING*"}'
    assert sqla_table.uuid == dataset_uuid
    assert len(sqla_table.metrics) == 1
    assert sqla_table.metrics[0].metric_name == "cnt"
    assert sqla_table.metrics[0].verbose_name is None
    assert sqla_table.metrics[0].metric_type is None
    assert sqla_table.metrics[0].expression == "COUNT(*)"
    assert sqla_table.metrics[0].description is None
    assert sqla_table.metrics[0].d3format is None
    assert sqla_table.metrics[0].extra == '{"warning_markdown": null}'
    assert sqla_table.metrics[0].warning_text is None
    assert len(sqla_table.columns) == 1
    assert sqla_table.columns[0].column_name == column.column_name
    assert sqla_table.columns[0].verbose_name is None
    assert sqla_table.columns[0].is_dttm is False
    assert sqla_table.columns[0].is_active is True
    assert sqla_table.columns[0].type == "INTEGER"
    assert sqla_table.columns[0].groupby is True
    assert sqla_table.columns[0].filterable is True
    assert sqla_table.columns[0].expression == "revenue-expenses"
    assert sqla_table.columns[0].description is None
    assert sqla_table.columns[0].python_date_format is None
    assert sqla_table.columns[0].extra == '{"certified_by": "User"}'
    assert sqla_table.database.uuid == database.uuid
    assert sqla_table.database.id == database.id


def test_import_column_extra_is_string(mocker: MockerFixture, session: Session) -> None:
    """
    Test importing a dataset when the column extra is a string.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    dataset_uuid = uuid.uuid4()
    yaml_config: dict[str, Any] = {
        "version": "1.0.0",
        "table_name": "my_table",
        "main_dttm_col": "ds",
        "description": "This is the description",
        "default_endpoint": None,
        "offset": -8,
        "cache_timeout": 3600,
        "schema": "my_schema",
        "sql": None,
        "params": {
            "remote_id": 64,
            "database_name": "examples",
            "import_time": 1606677834,
        },
        "template_params": {
            "answer": "42",
        },
        "filter_select_enabled": True,
        "fetch_values_predicate": "foo IN (1, 2)",
        "extra": '{"warning_markdown": "*WARNING*"}',
        "uuid": dataset_uuid,
        "metrics": [
            {
                "metric_name": "cnt",
                "verbose_name": None,
                "metric_type": None,
                "expression": "COUNT(*)",
                "description": None,
                "d3format": None,
                "extra": '{"warning_markdown": null}',
                "warning_text": None,
            }
        ],
        "columns": [
            {
                "column_name": "profit",
                "verbose_name": None,
                "is_dttm": False,
                "is_active": True,
                "type": "INTEGER",
                "groupby": False,
                "filterable": False,
                "expression": "revenue-expenses",
                "description": None,
                "python_date_format": None,
                "extra": '{"certified_by": "User"}',
            }
        ],
        "database_uuid": database.uuid,
    }

    # the Marshmallow schema should convert strings to objects
    schema = ImportV1DatasetSchema()
    dataset_config = schema.load(yaml_config)
    dataset_config["database_id"] = database.id
    sqla_table = import_dataset(dataset_config)

    assert sqla_table.metrics[0].extra == '{"warning_markdown": null}'
    assert sqla_table.columns[0].extra == '{"certified_by": "User"}'
    assert sqla_table.extra == '{"warning_markdown": "*WARNING*"}'


def test_import_dataset_extra_empty_string(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Test importing a dataset when the extra field is an empty string.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    dataset_uuid = uuid.uuid4()
    yaml_config: dict[str, Any] = {
        "version": "1.0.0",
        "table_name": "my_table",
        "main_dttm_col": "ds",
        "schema": "my_schema",
        "sql": None,
        "params": {
            "remote_id": 64,
            "database_name": "examples",
            "import_time": 1606677834,
        },
        "extra": " ",
        "uuid": dataset_uuid,
        "metrics": [
            {
                "metric_name": "cnt",
                "expression": "COUNT(*)",
            }
        ],
        "columns": [
            {
                "column_name": "profit",
                "is_dttm": False,
                "is_active": True,
                "type": "INTEGER",
                "groupby": False,
                "filterable": False,
                "expression": "revenue-expenses",
            }
        ],
        "database_uuid": database.uuid,
    }

    schema = ImportV1DatasetSchema()
    dataset_config = schema.load(yaml_config)
    dataset_config["database_id"] = database.id
    sqla_table = import_dataset(dataset_config)

    assert sqla_table.extra is None  # noqa: E711


def test_import_dataset_template_params_is_empty_string(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Test importing a dataset when the template_params field is an empty string.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    dataset_uuid = uuid.uuid4()
    yaml_config: dict[str, Any] = {
        "version": "1.0.0",
        "table_name": "my_table",
        "main_dttm_col": "ds",
        "schema": "my_schema",
        "sql": None,
        "params": {
            "remote_id": 64,
            "database_name": "examples",
            "import_time": 1606677834,
        },
        "template_params": "",
        "extra": None,
        "uuid": dataset_uuid,
        "metrics": [
            {
                "metric_name": "cnt",
                "expression": "COUNT(*)",
            }
        ],
        "columns": [
            {
                "column_name": "profit",
                "is_dttm": False,
                "is_active": True,
                "type": "INTEGER",
                "groupby": False,
                "filterable": False,
                "expression": "revenue-expenses",
            }
        ],
        "database_uuid": database.uuid,
    }

    schema = ImportV1DatasetSchema()
    dataset_config = schema.load(yaml_config)
    dataset_config["database_id"] = database.id
    sqla_table = import_dataset(dataset_config)

    assert sqla_table.template_params is None  # noqa: E711


@patch("superset.commands.dataset.importers.v1.utils.is_safe_host", return_value=True)
@patch("superset.commands.dataset.importers.v1.utils.request.build_opener")
def test_import_column_allowed_data_url(
    mock_build_opener: Mock,
    mock_is_safe_host: Mock,
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test importing a dataset when using data key to fetch data from a URL.
    """
    mock_opener = Mock()
    mock_opener.open.return_value = io.StringIO("col1\nvalue1\nvalue2\n")
    mock_build_opener.return_value = mock_opener

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_database", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="sqlite://",
        allow_file_upload=True,
    )
    db.session.add(database)
    db.session.flush()

    dataset_uuid = uuid.uuid4()
    yaml_config: dict[str, Any] = {
        "version": "1.0.0",
        "table_name": "my_table",
        "main_dttm_col": "ds",
        "description": "This is the description",
        "default_endpoint": None,
        "offset": -8,
        "cache_timeout": 3600,
        "schema": None,
        "sql": None,
        "params": {
            "remote_id": 64,
            "database_name": "examples",
            "import_time": 1606677834,
        },
        "template_params": None,
        "filter_select_enabled": True,
        "fetch_values_predicate": None,
        "extra": None,
        "uuid": dataset_uuid,
        "metrics": [],
        "columns": [
            {
                "column_name": "col1",
                "verbose_name": None,
                "is_dttm": False,
                "is_active": True,
                "type": "TEXT",
                "groupby": False,
                "filterable": False,
                "expression": None,
                "description": None,
                "python_date_format": None,
                "extra": None,
            }
        ],
        "database_uuid": database.uuid,
        "data": "https://some-external-url.com/data.csv",
    }

    # the Marshmallow schema should convert strings to objects
    schema = ImportV1DatasetSchema()
    dataset_config = schema.load(yaml_config)
    dataset_config["database_id"] = database.id
    import_dataset(dataset_config, force_data=True)


def test_import_dataset_managed_externally(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test importing a dataset that is managed externally.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["is_managed_externally"] = True
    config["external_url"] = "https://example.org/my_table"
    config["database_id"] = database.id

    sqla_table = import_dataset(config)
    assert sqla_table.is_managed_externally is True
    assert sqla_table.external_url == "https://example.org/my_table"


def test_import_dataset_column_datetime_format(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test importing a dataset with a column including a datetime format.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    for column in config["columns"]:
        column["datetime_format"] = "%Y-%m-%d"

    schema = ImportV1DatasetSchema()
    dataset_config = schema.load(config)

    dataset_config["database_id"] = database.id

    sqla_table = import_dataset(dataset_config)
    for column in sqla_table.columns:
        assert column.datetime_format == "%Y-%m-%d"


def test_import_dataset_without_editor_permission(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test overwriting a dataset without editorship.
    """
    mock_can_access = mocker.patch.object(
        security_manager, "can_access", return_value=True
    )
    mock_is_editor = mocker.patch.object(
        security_manager, "is_editor", return_value=False
    )

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    import_dataset(config)
    user = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Gamma")],
    )

    with override_user(user):
        with pytest.raises(ForbiddenError) as excinfo:
            import_dataset(config, overwrite=True)

        assert (
            str(excinfo.value)
            == "Dataset 'imported_dataset' (uuid 10808100-158b-42c4-842e-f32b99d88dfb) "
            "already exists and user doesn't have permissions to overwrite it"  # noqa: E501
        )

    # Assert that the can write to dataset was checked and editorship was enforced.
    mock_can_access.assert_called_with("can_write", "Dataset")
    mock_is_editor.assert_called_once()


def test_import_dataset_access_check(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test that import_dataset raises DatasetAccessDeniedError when the user does not
    have datasource-level access to the target dataset.

    Only the dataset-level (``datasource=``) gate denies: the table binding
    check that runs first is allowed, so this fails if that gate is removed
    instead of passing on the earlier check.
    """
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    def deny_dataset_access(**kwargs: Any) -> None:
        if kwargs.get("datasource") is not None:
            raise SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                    message="User does not have access to this datasource",
                    level=ErrorLevel.ERROR,
                )
            )

    mocker.patch.object(security_manager, "can_access", return_value=True)
    raise_for_access = mocker.patch.object(
        security_manager, "raise_for_access", side_effect=deny_dataset_access
    )

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    with pytest.raises(DatasetAccessDeniedError):
        import_dataset(config)

    gates = [
        call.kwargs["datasource"]
        for call in raise_for_access.call_args_list
        if call.kwargs.get("datasource") is not None
    ]
    assert len(gates) == 1
    assert gates[0].uuid == uuid.UUID(config["uuid"])


def test_import_soft_deleted_dataset_overwrite_restores_in_place(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Overwrite-importing a soft-deleted dataset must restore the row in
    place rather than hard-delete-and-replace. A hard delete would
    cascade through the chart back-reference and table_columns /
    sql_metrics rows; in-place restore preserves them.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    initial = import_dataset(config)
    original_id = initial.id

    existing = db.session.query(SqlaTable).filter_by(uuid=config["uuid"]).one()
    existing.deleted_at = datetime(2026, 1, 1, 12, 0, 0)
    db.session.flush()

    admin = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Admin")],
    )

    with override_user(admin):
        restored = import_dataset(config, overwrite=True)

    assert restored.id == original_id
    assert restored.deleted_at is None


def test_import_soft_deleted_dataset_non_overwrite_restores_for_editor(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Non-overwrite re-import of a soft-deleted UUID is implicitly a
    restore-and-update: the user is bringing the dataset back by
    uploading it again. The same editorship rule as the overwrite path
    applies, so an editor (or admin) succeeds without setting
    overwrite=True.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "raise_for_access", return_value=None)
    mock_is_editor = mocker.patch.object(
        security_manager, "is_editor", return_value=True
    )

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    initial = import_dataset(config)
    original_id = initial.id

    existing = db.session.query(SqlaTable).filter_by(uuid=config["uuid"]).one()
    existing.deleted_at = datetime(2026, 1, 1, 12, 0, 0)
    db.session.flush()

    editor = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="editor",
        roles=[Role(name="Gamma")],
    )

    with override_user(editor):
        restored = import_dataset(config, overwrite=False)

    assert restored.id == original_id
    assert restored.deleted_at is None
    mock_is_editor.assert_called_once_with(existing)


def test_import_soft_deleted_dataset_non_overwrite_raises_for_non_editor(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Non-overwrite re-import that would resurrect a soft-deleted dataset
    must respect editorship: a non-editor without admin role cannot
    restore-via-import. Mirrors the explicit /restore endpoint's check.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mock_is_editor = mocker.patch.object(
        security_manager, "is_editor", return_value=False
    )

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    import_dataset(config)
    existing = db.session.query(SqlaTable).filter_by(uuid=config["uuid"]).one()
    existing.deleted_at = datetime(2026, 1, 1, 12, 0, 0)
    db.session.flush()

    non_editor = User(
        first_name="Bob",
        last_name="Roe",
        email="bob@example.org",
        username="bob",
        roles=[Role(name="Gamma")],
    )

    with override_user(non_editor):
        with pytest.raises(ForbiddenError) as excinfo:
            import_dataset(config, overwrite=False)
    assert "permissions to restore" in str(excinfo.value)
    mock_is_editor.assert_called_once_with(existing)
    # Verify the permission check fired before any mutation: if a regression
    # cleared ``deleted_at`` before raising, this would silently produce a
    # half-restored row and the test would still pass on the message check
    # alone.
    db.session.refresh(existing)
    assert existing.deleted_at is not None, (
        "deleted_at was cleared before the exception — restore mutation "
        "happened before the editorship check"
    )


def test_import_soft_deleted_dataset_raises_when_caller_lacks_can_write(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Case B: re-import of a soft-deleted UUID by a caller without
    can_write must raise, not silently return the soft-deleted row.

    Real-world scenario: a user has can_write Dashboard but not
    can_write Dataset, and they import a dashboard zip that references
    a soft-deleted dataset. Silently returning the row would let the
    dashboard importer wire the dashboard's charts to a deleted dataset
    and produce broken chart loads.
    """
    mocker.patch.object(security_manager, "can_access", return_value=False)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    # Seed a soft-deleted dataset with the matching UUID directly, so the
    # test doesn't need to flip permissions mid-test.
    existing = SqlaTable(
        table_name="soft_deleted_dataset",
        database_id=database.id,
        uuid=config["uuid"],
        deleted_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    db.session.add(existing)
    db.session.flush()

    with pytest.raises(ForbiddenError) as excinfo:
        import_dataset(config, overwrite=False)
    assert "can_write" in str(excinfo.value)
    # Case B contract: deleted_at must remain set after the exception. A
    # regression that clears deleted_at before the can_write check would
    # leave the row in a half-restored state and silently pass the message
    # assertion above.
    db.session.refresh(existing)
    assert existing.deleted_at is not None, (
        "Case B: deleted_at was cleared before raising — mutation happened "
        "before the can_write check"
    )


def test_import_existing_active_dataset_overwrite_without_can_write_returns_existing(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    An *active* (not soft-deleted) dataset re-imported with overwrite=True by a
    caller without can_write must fall through to returning the existing row,
    not raise the restore error. Case B is keyed on ``is_soft_deleted``, so the
    fused ``needs_mutation`` condition must not pull active rows into the
    restore-without-permission branch (pre-soft-delete overwrite behaviour).
    """
    mocker.patch.object(security_manager, "can_access", return_value=False)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    existing = SqlaTable(
        table_name=config["table_name"],
        schema=config.get("schema"),
        catalog=config.get("catalog"),
        database_id=database.id,
        uuid=config["uuid"],
    )
    db.session.add(existing)
    db.session.flush()
    assert existing.deleted_at is None

    result = import_dataset(config, overwrite=True)

    assert result.id == existing.id
    assert result.deleted_at is None


def test_import_blocked_by_soft_deleted_logical_duplicate_with_new_uuid(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Importing a dataset with a fresh UUID but the same physical table as a
    soft-deleted dataset must raise. ``import_from_dict`` can't see the hidden
    row (the visibility filter hides soft-deleted rows), so creating would
    produce an active twin of a soft-deleted dataset. This mirrors the REST
    create path's ``validate_uniqueness`` block.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    # A soft-deleted dataset with a DIFFERENT UUID but the same physical table.
    twin = SqlaTable(
        table_name=config["table_name"],
        schema=config.get("schema"),
        catalog=config.get("catalog"),
        database_id=database.id,
        uuid="ffffffff-ffff-ffff-ffff-ffffffffffff",
        deleted_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    db.session.add(twin)
    db.session.flush()

    with pytest.raises(ImportFailedError) as excinfo:
        import_dataset(config)
    assert "same physical table" in str(excinfo.value)
    assert excinfo.value.status == 409


def test_import_soft_deleted_dataset_restore_removes_orphan_children(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Restoring a soft-deleted dataset via re-import (non-overwrite,
    Option C) syncs columns and metrics — children present in the live
    row but absent from the uploaded config are removed, not silently
    merged.

    Without forcing sync on the implicit-restore path, ``sync=[]``
    would mean "upsert by UUID, leave non-matching children alone",
    so the restored dataset would carry stale columns from before the
    soft-delete. That's a surprising merge of two states; treating
    re-import as a clean replacement is what an explicit ``overwrite``
    would do anyway.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    initial = import_dataset(config)
    original_id = initial.id

    existing = db.session.query(SqlaTable).filter_by(uuid=config["uuid"]).one()
    # Add an orphan column that the upload doesn't know about.
    orphan = TableColumn(
        column_name="orphan_col",
        type="STRING",
        table=existing,
    )
    db.session.add(orphan)
    existing.deleted_at = datetime(2026, 1, 1, 12, 0, 0)
    db.session.flush()
    orphan_uuid = orphan.uuid

    admin = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="admin",
        roles=[Role(name="Admin")],
    )

    with override_user(admin):
        restored = import_dataset(config, overwrite=False)

    assert restored.id == original_id
    assert restored.deleted_at is None
    assert orphan_uuid not in {c.uuid for c in restored.columns}, (
        "orphan column survived restore-via-import; the implicit-restore "
        "path must force sync so re-import is a clean replacement"
    )


def test_import_dataset_multiple_results_on_soft_delete_match_raises_and_rolls_back(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    When ``find_existing_for_import`` resolves a soft-deleted row by UUID
    and the subsequent ``import_from_dict`` hits the legacy NULL-schema
    ambiguity (``MultipleResultsFound``), the importer must:

      1. Roll back the ``deleted_at`` clear it just applied — without
         the rollback the dataset would be left half-restored
         (``deleted_at = None`` but no upload content applied).
      2. Raise ``ImportFailedError`` with the legacy-duplicate message
         so the operator resolves the duplicate manually before retrying.

    Reproduce: seed a soft-deleted row with the target UUID and monkey-
    patch ``import_from_dict`` to raise ``MultipleResultsFound``. The
    importer must surface the guard exception, and the row's
    ``deleted_at`` must still be set after the call returns.
    """
    from sqlalchemy.exc import MultipleResultsFound

    from superset.commands.exceptions import ImportFailedError
    from superset.constants import SKIP_VISIBILITY_FILTER_CLASSES

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(
        SqlaTable,
        "import_from_dict",
        side_effect=MultipleResultsFound("simulated duplicate"),
    )

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    original_deleted_at = datetime(2026, 1, 1, 12, 0, 0)
    soft_deleted = SqlaTable(
        table_name="ambiguous_dataset",
        database_id=database.id,
        uuid=config["uuid"],
        deleted_at=original_deleted_at,
    )
    db.session.add(soft_deleted)
    db.session.flush()

    with pytest.raises(ImportFailedError, match="matches more than one existing row"):
        import_dataset(config)

    reloaded = (
        db.session.query(SqlaTable)
        .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {SqlaTable}})
        .filter_by(uuid=config["uuid"])
        .one()
    )
    assert reloaded.deleted_at == original_deleted_at, (
        "deleted_at was not rolled back after MultipleResultsFound on "
        "the soft-delete-match path; the row is left half-restored"
    )


def test_import_soft_deleted_dataset_ignore_permissions_restores_in_place(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    The example loader path: ignore_permissions=True with no logged-in
    user. Previously the rewrite gated id-preservation on `user`, so this
    path skipped both branches and INSERT collided on the UUID unique
    index. The fix restores master's behavior: id is preserved on the
    fallthrough overwrite path regardless of whether `user` is set.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id

    initial = import_dataset(config, ignore_permissions=True)
    original_id = initial.id

    existing = db.session.query(SqlaTable).filter_by(uuid=config["uuid"]).one()
    existing.deleted_at = datetime(2026, 1, 1, 12, 0, 0)
    db.session.flush()

    restored = import_dataset(config, overwrite=True, ignore_permissions=True)
    assert restored.id == original_id
    assert restored.deleted_at is None


@pytest.mark.parametrize(
    "allowed_urls, data_uri, expected, exception_class",
    [
        ([r".*"], "https://some-url/data.csv", True, None),
        (
            [r"^https://.+\.domain1\.com\/?.*", r"^https://.+\.domain2\.com\/?.*"],
            "https://host1.domain1.com/data.csv",
            True,
            None,
        ),
        (
            [r"^https://.+\.domain1\.com\/?.*", r"^https://.+\.domain2\.com\/?.*"],
            "https://host2.domain1.com/data.csv",
            True,
            None,
        ),
        (
            [r"^https://.+\.domain1\.com\/?.*", r"^https://.+\.domain2\.com\/?.*"],
            "https://host1.domain2.com/data.csv",
            True,
            None,
        ),
        (
            [r"^https://.+\.domain1\.com\/?.*", r"^https://.+\.domain2\.com\/?.*"],
            "https://host1.domain3.com/data.csv",
            False,
            DatasetForbiddenDataURI,
        ),
        ([], "https://host1.domain3.com/data.csv", False, DatasetForbiddenDataURI),
        (["*"], "https://host1.domain3.com/data.csv", False, re.error),
    ],
)
def test_validate_data_uri(
    allowed_urls: list[str],
    data_uri: str,
    expected: bool,
    exception_class: type[Exception] | None,
) -> None:
    """Tests allowlist pattern matching. is_safe_host is stubbed out so that
    fake/unresolvable test hostnames do not interfere with DNS-based checks
    (those are covered by the dedicated is_safe_host tests below)."""
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = allowed_urls
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False
    with patch(
        "superset.commands.dataset.importers.v1.utils.is_safe_host",
        return_value=True,
    ):
        if expected:
            validate_data_uri(data_uri)
        else:
            with pytest.raises(exception_class):
                validate_data_uri(data_uri)


def test_validate_data_uri_file_scheme_examples_allowed() -> None:
    """file:// URIs pointing inside the examples folder are permitted."""
    import os

    from superset.examples.helpers import get_examples_folder

    examples_folder = get_examples_folder()
    uri_in_examples = (
        f"file://{os.path.join(examples_folder, 'birth_names', 'data.parquet')}"
    )
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = []
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False
    # Should not raise
    validate_data_uri(uri_in_examples)


def test_dataset_forbidden_data_uri_is_a_client_error_not_500() -> None:
    """``DatasetForbiddenDataURI`` is raised when the forbidden-data-URI
    security control correctly rejects a payload during dataset import.
    That rejection must surface to the REST client as a 400 (bad/forbidden
    input), not escape as an unhandled 500 — it inherits from
    ``ImportRefusedError`` (not the base ``ImportFailedError``, whose
    default ``status`` is 500) precisely so the REST layer's generic
    ``CommandException``-to-response handling picks the right status."""
    from superset.commands.exceptions import ImportRefusedError

    exc = DatasetForbiddenDataURI()
    assert isinstance(exc, ImportRefusedError)
    assert exc.status == 400


def test_validate_data_uri_file_scheme_outside_examples_blocked() -> None:
    """file:// URIs outside the examples folder are blocked."""
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = []
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False
    with pytest.raises(DatasetForbiddenDataURI):
        validate_data_uri("file:///etc/passwd")


@pytest.mark.parametrize(
    "data_uri",
    ["FiLe:///etc/passwd", "FILE:///etc/passwd", "file:/etc/passwd"],
)
def test_validate_data_uri_file_scheme_case_insensitive(data_uri: str) -> None:
    """Mixed-case / single-slash file URIs still go through the sandbox check
    and are blocked when outside the examples folder, so they cannot skip the
    local-file check via a case-sensitive scheme gate."""
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = []
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False
    with pytest.raises(DatasetForbiddenDataURI):
        validate_data_uri(data_uri)


@pytest.mark.parametrize(
    "data_uri",
    [
        # Userinfo-injection: allowlist matches the trusted hostname in the
        # authority but urlparse().hostname resolves to the actual target.
        "https://allowed.example.com@169.254.169.254/latest/meta-data/",
        "https://allowed.example.com@10.0.0.1/internal",
        "https://allowed.example.com@127.0.0.1/admin",
    ],
)
def test_validate_data_uri_blocks_userinfo_ssrf_injection(data_uri: str) -> None:
    """Userinfo-injected private IPs must be rejected even when the leading
    hostname matches an allowlist pattern."""
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = [r".*"]
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False
    with patch(
        "superset.commands.dataset.importers.v1.utils.is_safe_host",
        return_value=False,
    ):
        with pytest.raises(DatasetForbiddenDataURI):
            validate_data_uri(data_uri)


def test_validate_data_uri_allow_internal_flag_bypasses_host_check() -> None:
    """When DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS is True, internal hosts
    must be permitted to support air-gapped / on-premises deployments."""
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = [r".*"]
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = True
    with patch(
        "superset.commands.dataset.importers.v1.utils.is_safe_host",
        return_value=False,
    ) as mock_check:
        validate_data_uri("http://10.0.0.5/data.csv")
        mock_check.assert_not_called()


def test_validate_data_uri_no_hostname_raises() -> None:
    """A URI that produces no parseable hostname (e.g. opaque data: URIs) must
    be rejected — fail-closed: no hostname means no safe host confirmation."""
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = [r".*"]
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False
    # urlparse("data:text/csv,...").hostname is None, which fails the
    # "not hostname or not is_safe_host(hostname)" guard.
    with pytest.raises(DatasetForbiddenDataURI):
        validate_data_uri("data:text/csv,col1,col2")


@pytest.mark.parametrize(
    "data_uri",
    [
        "ftp://files.example.com/data.csv",
        "ftps://files.example.com/data.csv",
        "gopher://files.example.com/data.csv",
    ],
)
def test_validate_data_uri_rejects_non_http_schemes(data_uri: str) -> None:
    """Remote fetches are constrained to http and https; other schemes are
    rejected even when the host would pass the allowlist and host checks, so
    the fetch always goes through the http/https openers."""
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = [r".*"]
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False
    with patch(
        "superset.commands.dataset.importers.v1.utils.is_safe_host",
        return_value=True,
    ):
        with pytest.raises(DatasetForbiddenDataURI):
            validate_data_uri(data_uri)


@pytest.mark.parametrize(
    "data_uri",
    [
        "http://files.example.com/data.csv",
        "https://files.example.com/data.csv",
    ],
)
def test_validate_data_uri_allows_http_and_https_schemes(data_uri: str) -> None:
    """http and https URLs that pass the allowlist and host checks remain
    permitted after the scheme constraint is applied."""
    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = [r".*"]
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False
    with patch(
        "superset.commands.dataset.importers.v1.utils.is_safe_host",
        return_value=True,
    ):
        # Should not raise.
        validate_data_uri(data_uri)


def test_redirect_handler_rejects_non_http_scheme_target() -> None:
    """A redirect pointing at a non-http(s) scheme is rejected by re-running
    validate_data_uri() on the new URL before it is followed."""
    from superset.commands.dataset.importers.v1.utils import (
        _ValidatingRedirectHandler,
    )

    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = [r".*"]
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False

    handler = _ValidatingRedirectHandler()
    with patch(
        "superset.commands.dataset.importers.v1.utils.is_safe_host",
        return_value=True,
    ):
        req = request.Request("http://files.example.com/data.csv")
        with pytest.raises(DatasetForbiddenDataURI):
            handler.redirect_request(
                req,
                io.BytesIO(b""),
                302,
                "Found",
                {},
                "ftp://files.example.com/data.csv",
            )


def test_import_dataset_schema_rejects_non_http_data_url() -> None:
    """The import schema's ``data`` URL field accepts http/https only; ftp and
    ftps URLs (admitted by the marshmallow default) are rejected."""
    schema = ImportV1DatasetSchema()
    for scheme in ("ftp", "ftps"):
        with pytest.raises(ValidationError):
            schema.load(
                {"data": f"{scheme}://files.example.com/data.csv"},
                partial=True,
            )
    # http/https stay valid.
    for scheme in ("http", "https"):
        loaded = schema.load(
            {"data": f"{scheme}://files.example.com/data.csv"},
            partial=True,
        )
        assert loaded["data"] == f"{scheme}://files.example.com/data.csv"


def test_redirect_handler_blocks_disallowed_redirect_target() -> None:
    """The redirect handler must reject a redirect to a disallowed host by
    re-running validate_data_uri() on the new URL before following it."""
    from superset.commands.dataset.importers.v1.utils import (
        _ValidatingRedirectHandler,
    )

    current_app.config["DATASET_IMPORT_ALLOWED_DATA_URLS"] = [r".*"]
    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False

    handler = _ValidatingRedirectHandler()
    with patch(
        "superset.commands.dataset.importers.v1.utils.is_safe_host",
        return_value=False,
    ):
        with pytest.raises(DatasetForbiddenDataURI):
            handler.redirect_request(
                request.Request("http://public.example.com/data.csv"),
                None,
                302,
                "Found",
                {},
                "http://169.254.169.254/latest/meta-data/",
            )


def test_import_overwrite_rename_onto_soft_deleted_twin_blocked(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """Overwriting an alive dataset must not rename it onto a hidden twin's
    physical identity.

    ``import_from_dict``'s lookup cannot see the soft-deleted row (visibility
    filter), so without the identity re-validation the update would land
    cleanly and the live row would silently squat the trash row's identity —
    permanently blocking its restore. Mirrors ``UpdateDatasetCommand``'s
    ``validate_update_uniqueness`` contract.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id
    config["table_name"] = "squatted_tbl"  # rename onto the twin's identity

    # The alive dataset being overwritten (matches the config's UUID).
    existing = SqlaTable(
        table_name="original_tbl",
        schema=config.get("schema"),
        catalog=config.get("catalog"),
        database_id=database.id,
        uuid=config["uuid"],
    )
    # The hidden twin holding the target identity.
    twin = SqlaTable(
        table_name="squatted_tbl",
        schema=config.get("schema"),
        catalog=config.get("catalog"),
        database_id=database.id,
        uuid="ffffffff-ffff-ffff-ffff-fffffffffff0",
        deleted_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    db.session.add_all([existing, twin])
    db.session.flush()

    with pytest.raises(ImportFailedError) as excinfo:
        import_dataset(config, overwrite=True)
    assert "cannot be overwritten" in str(excinfo.value)
    assert config["uuid"] in str(excinfo.value)
    # A client-caused naming conflict must surface as 409, not a 500 that
    # looks like a server bug to Sentry.
    assert excinfo.value.status == 409
    # The alive row keeps its original identity.
    assert existing.table_name == "original_tbl"


def test_import_restore_blocked_by_active_twin_at_incoming_identity(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """The restore-via-import duplicate check probes the POST-update identity.

    An uploaded config that renames the soft-deleted dataset onto an ACTIVE
    dataset's identity must be refused up front (check-before-mutate: the row
    stays soft-deleted), not fall through to a downstream
    ``MultipleResultsFound`` with a misdiagnosing message.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = copy.deepcopy(dataset_fixture)
    config["database_id"] = database.id
    config["table_name"] = "claimed_tbl"  # rename onto the active row's identity

    # The soft-deleted dataset being restored (matches the config's UUID).
    existing = SqlaTable(
        table_name="old_tbl",
        schema=config.get("schema"),
        catalog=config.get("catalog"),
        database_id=database.id,
        uuid=config["uuid"],
        deleted_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    # An unrelated ACTIVE dataset already holding the target identity.
    active = SqlaTable(
        table_name="claimed_tbl",
        schema=config.get("schema"),
        catalog=config.get("catalog"),
        database_id=database.id,
        uuid="ffffffff-ffff-ffff-ffff-fffffffffff1",
    )
    db.session.add_all([existing, active])
    db.session.flush()

    with pytest.raises(ImportFailedError) as excinfo:
        import_dataset(config)
    assert "another active dataset" in str(excinfo.value)
    # Check-before-mutate: the failed import leaves the row soft-deleted.
    assert existing.deleted_at is not None


@pytest.mark.parametrize("config_catalog", ["public", None])
def test_import_dataset_identity_collision_requires_overwrite_permission(
    mocker: MockerFixture, session: Session, config_catalog: str | None
) -> None:
    """
    A config with a fresh UUID but the physical identity of an existing ACTIVE
    dataset must go through the same overwrite permission gate as a UUID match.

    The ``None`` case matters on its own: ``import_from_dict`` drops null keys
    from its uniqueness predicate, so a catalog-less config still reaches a
    dataset stored under a catalog.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=False)
    mocker.patch.object(security_manager, "is_admin", return_value=False)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    victim = SqlaTable(
        table_name="salaries",
        schema="finance",
        catalog="public",
        database_id=database.id,
        uuid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        sql="SELECT * FROM finance.salaries",
    )
    db.session.add(victim)
    db.session.flush()

    importer_user = User(
        username="importer",
        first_name="at",
        last_name="tacker",
        email="importer@example.com",
    )

    # Fresh UUID, but the same physical identity as ``victim``.
    config = {
        "table_name": "salaries",
        "schema": "finance",
        "catalog": config_catalog,
        "sql": "SELECT * FROM finance.salaries -- clobbered",
        "uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    with override_user(importer_user):
        with pytest.raises(ForbiddenError) as excinfo:
            import_dataset(copy.deepcopy(config), overwrite=True)
    assert "overwrite" in str(excinfo.value).lower()

    # The victim dataset must not have been clobbered.
    assert victim.sql == "SELECT * FROM finance.salaries"


def test_import_dataset_identity_collision_overwrites_in_place_for_editor(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Once the gate passes, an identity collision updates the existing dataset in
    place rather than creating a twin, and the caller's config is left alone so
    a bundle importer that re-reads or retries it still sees its own UUID.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    existing = SqlaTable(
        table_name="salaries",
        schema="finance",
        catalog="public",
        database_id=database.id,
        uuid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        sql="SELECT * FROM finance.salaries",
    )
    db.session.add(existing)
    db.session.flush()

    config = {
        "table_name": "salaries",
        "schema": "finance",
        "catalog": "public",
        "sql": "SELECT * FROM finance.salaries -- updated",
        "uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    imported = import_dataset(config, overwrite=True)

    assert imported.id == existing.id
    assert imported.sql == "SELECT * FROM finance.salaries -- updated"
    assert db.session.query(SqlaTable).count() == 1
    assert config["uuid"] == "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


def test_import_dataset_identity_collision_with_duplicate_rows_returns_existing(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A config that omits the catalog matches every row sharing its (database,
    schema, table), so it can be ambiguous. ``import_from_dict`` then raises
    ``MultipleResultsFound`` and the legacy fallback returns the existing row
    unmodified. It must not look the incoming UUID up again: on an identity
    match that UUID belongs to no row, and the lookup would raise.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    for dataset_uuid, catalog in (
        ("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "public"),
        ("cccccccc-cccc-cccc-cccc-cccccccccccc", "private"),
    ):
        db.session.add(
            SqlaTable(
                table_name="salaries",
                schema="finance",
                catalog=catalog,
                database_id=database.id,
                uuid=dataset_uuid,
                sql="SELECT * FROM finance.salaries",
            )
        )
    db.session.flush()

    config = {
        "table_name": "salaries",
        "schema": "finance",
        "sql": "SELECT * FROM finance.salaries -- updated",
        "uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    dataset = import_dataset(copy.deepcopy(config), overwrite=True)

    assert str(dataset.uuid) == "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    assert dataset.sql == "SELECT * FROM finance.salaries"


def test_peer_validating_connection_blocks_rebound_peer() -> None:
    """
    The import fetch validates the connected peer address, so a hostname that
    passes ``is_safe_host`` and then re-resolves to an internal address (DNS
    rebinding) is rejected before any request bytes are sent.
    """
    from http.client import HTTPConnection
    from unittest.mock import MagicMock, patch

    from superset.commands.dataset.exceptions import DatasetForbiddenDataURI
    from superset.commands.dataset.importers.v1.utils import (
        _PeerValidatingHTTPConnection,
    )

    sock = MagicMock()
    sock.getpeername.return_value = ("169.254.169.254", 80)

    with patch.object(
        HTTPConnection, "connect", lambda self: setattr(self, "sock", sock)
    ):
        conn = _PeerValidatingHTTPConnection("rebinder.example.com")
        with pytest.raises(DatasetForbiddenDataURI):
            conn.connect()


def test_load_data_disables_proxy_when_internal_urls_disallowed(
    mocker: MockerFixture,
) -> None:
    """
    ``load_data`` builds its opener with an explicit no-proxy handler when
    internal data URLs are disallowed, so a configured HTTP(S) proxy can't
    intercept the connection the peer check validates.
    """
    from superset.commands.dataset.importers.v1.utils import load_data

    current_app.config["DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS"] = False

    mocker.patch("superset.commands.dataset.importers.v1.utils.validate_data_uri")
    mocker.patch(
        "superset.examples.helpers.normalize_example_data_url",
        side_effect=lambda uri: uri,
    )
    mocker.patch(
        "superset.commands.dataset.importers.v1.utils._convert_temporal_columns"
    )
    mocker.patch("superset.commands.dataset.importers.v1.utils.db.session.connection")
    mock_df = Mock()
    mock_df.keys.return_value = []
    mocker.patch(
        "superset.commands.dataset.importers.v1.utils.pd.read_csv",
        return_value=mock_df,
    )
    mock_opener = Mock()
    mock_opener.open.return_value = io.BytesIO(b"")
    mock_build_opener = mocker.patch(
        "superset.commands.dataset.importers.v1.utils.request.build_opener",
        return_value=mock_opener,
    )

    dataset = Mock(spec=SqlaTable)
    dataset.columns = []
    dataset.table_name = "my_table"
    dataset.schema = None

    database = Mock(spec=Database)
    database.sqlalchemy_uri = current_app.config["SQLALCHEMY_DATABASE_URI"]

    load_data("https://example.org/data.csv", dataset, database)

    handlers = mock_build_opener.call_args.args
    assert any(
        isinstance(handler, request.ProxyHandler) and not handler.proxies  # type: ignore[attr-defined]
        for handler in handlers
    )


def test_load_data_bounds_gzip_download_before_decompression(
    mocker: MockerFixture,
) -> None:
    """
    For a ``.gz`` data URI, ``load_data`` must bound the raw (compressed)
    download before decompressing it, not just the decompressed output --
    otherwise an oversized or malformed compressed response could be read
    in full before any size check applies.
    """
    from superset.commands.dataset.importers.v1.utils import load_data

    mocker.patch("superset.commands.dataset.importers.v1.utils.validate_data_uri")
    mocker.patch(
        "superset.examples.helpers.normalize_example_data_url",
        side_effect=lambda uri: uri,
    )
    mocker.patch(
        "superset.commands.dataset.importers.v1.utils._convert_temporal_columns"
    )
    mocker.patch("superset.commands.dataset.importers.v1.utils.db.session.connection")
    mock_df = Mock()
    mock_df.keys.return_value = []
    mocker.patch(
        "superset.commands.dataset.importers.v1.utils.pd.read_csv",
        return_value=mock_df,
    )

    raw_response = Mock()
    mock_opener = Mock()
    mock_opener.open.return_value = raw_response
    mocker.patch(
        "superset.commands.dataset.importers.v1.utils.request.build_opener",
        return_value=mock_opener,
    )

    bounded_raw = io.BytesIO(b"")
    decompressed = Mock()
    mock_read_bounded = mocker.patch(
        "superset.commands.dataset.importers.v1.utils._read_bounded",
        side_effect=[bounded_raw, io.BytesIO(b"")],
    )
    mock_gzip_open = mocker.patch(
        "superset.commands.dataset.importers.v1.utils.gzip.open",
        return_value=decompressed,
    )

    dataset = Mock(spec=SqlaTable)
    dataset.columns = []
    dataset.table_name = "my_table"
    dataset.schema = None

    database = Mock(spec=Database)
    database.sqlalchemy_uri = current_app.config["SQLALCHEMY_DATABASE_URI"]

    load_data("https://example.org/data.csv.gz", dataset, database)

    # the raw (still compressed) response is bounded first...
    assert mock_read_bounded.call_args_list[0].args[0] is raw_response
    # ...then gzip.open() decompresses the bounded buffer...
    mock_gzip_open.assert_called_once_with(bounded_raw)
    # ...and the decompressed output is bounded again before parsing.
    assert mock_read_bounded.call_args_list[1].args[0] is decompressed


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_import_drops_a_transform_the_mapping_does_not_mirror(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An import is a writer like any other, and it bypasses the editor entirely.

    A bundle carrying a transform on a column the mapping does not mirror would
    otherwise land a value nothing renders and nothing can edit, waiting for the
    mapped column to resolve back to it.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="pfm_import_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config: dict[str, Any] = {
        "table_name": "pfm_import_table",
        "main_dttm_col": "event_time",
        "schema": "main",
        "sql": None,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "partition_column": "dt_epoch",
        "partition_mapped_column": "event_time2",
        "columns": [
            {
                "column_name": "event_time",
                "is_dttm": True,
                "partition_value_transform": "unix_timestamp(:value)",
                "partition_transform_is_monotonic": True,
            },
            {
                "column_name": "event_time2",
                "is_dttm": True,
                "partition_value_transform": "to_unixtime(:value)",
                "partition_transform_is_monotonic": True,
            },
            {"column_name": "dt_epoch"},
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    dataset = import_dataset(config)
    db.session.flush()

    transforms = {c.column_name: c.partition_value_transform for c in dataset.columns}
    assert transforms == {
        "event_time": None,
        "event_time2": "to_unixtime(:value)",
        "dt_epoch": None,
    }


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
def test_import_with_the_flag_off_drops_a_transform_it_cannot_mirror(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The flag-off half of its sibling above, and the window the leftover
    actually arrives through.

    `DatasetDAO.clear_unmapped_partition_transforms` runs on both sides of the
    import, but it is gated on the feature flag -- rightly, since it discards
    stored configuration and with the feature off that is pure loss. So a
    bundle imported while the flag was off parked its transform in the metadata
    database fully armed, waiting for an operator to turn the flag on, and then
    a filter on the newly-resolved mapped column started mirroring an
    expression nobody authored.

    What is dropped here is a value this bundle is asking to write, which is a
    different question from the flag's.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="pfm_import_off_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config: dict[str, Any] = {
        "table_name": "pfm_import_off_table",
        "main_dttm_col": "event_time",
        "schema": "main",
        "sql": None,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "partition_column": "dt_epoch",
        "partition_mapped_column": None,
        "columns": [
            {
                "column_name": "event_time",
                "is_dttm": True,
                "partition_value_transform": "unix_timestamp(:value)",
                "partition_transform_is_monotonic": True,
            },
            {
                "column_name": "event_time2",
                "is_dttm": True,
                "partition_value_transform": "to_unixtime(:value)",
                "partition_transform_is_monotonic": True,
            },
            {"column_name": "dt_epoch"},
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    dataset = import_dataset(config)
    db.session.flush()

    transforms = {c.column_name: c.partition_value_transform for c in dataset.columns}
    # The mapped column is `main_dttm_col`, there being no override, so
    # `event_time` keeps what the bundle wrote for it and `event_time2` -- one
    # re-pointing of the default datetime column away from being live -- does
    # not.
    assert transforms == {
        "event_time": "unix_timestamp(:value)",
        "event_time2": None,
        "dt_epoch": None,
    }


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_overwrite_import_disarms_a_transform_parked_on_the_old_mapping(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Omitted column fields keep their stored values, so a bundle that clears the
    mapped-column override makes whatever `main_dttm_col` names the effective
    column. A cleanup that only runs *after* the new references land resolves
    the new mapping, finds that column effective and skips it -- so a transform
    parked on it, invisible until now, goes live under a mapping nobody in the
    bundle authored.

    `DatasetDAO.update` is immune because it clears under the old resolution
    too, before applying the request.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="pfm_parked_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    dataset_uuid = uuid.uuid4()
    base: dict[str, Any] = {
        "table_name": "pfm_parked",
        "main_dttm_col": "event_time",
        "schema": "main",
        "sql": None,
        "uuid": dataset_uuid,
        "metrics": [],
        "partition_column": "dt_epoch",
        "partition_mapped_column": "event_time2",
        "columns": [
            {"column_name": "event_time", "is_dttm": True},
            {
                "column_name": "event_time2",
                "is_dttm": True,
                "partition_value_transform": "to_unixtime(:value)",
                "partition_transform_is_monotonic": True,
            },
            {"column_name": "dt_epoch"},
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }
    dataset = import_dataset(copy.deepcopy(base))
    db.session.flush()

    # Park a transform on the default datetime column, which the override
    # currently hides. This is the state the editor can produce and the state
    # the post-import cleanup is meant to leave unreachable.
    for column in dataset.columns:
        if column.column_name == "event_time":
            column.partition_value_transform = "unix_timestamp(:value)"
            column.partition_transform_is_monotonic = True
    db.session.flush()

    # Now clear the override, so `main_dttm_col` -- and the parked transform --
    # becomes the effective mapping. The bundle says nothing about either
    # column's transform.
    overwrite = copy.deepcopy(base)
    overwrite["partition_mapped_column"] = None
    for column in overwrite["columns"]:
        column.pop("partition_value_transform", None)
        column.pop("partition_transform_is_monotonic", None)

    dataset = import_dataset(overwrite, overwrite=True)
    db.session.flush()

    transforms = {c.column_name: c.partition_value_transform for c in dataset.columns}
    assert transforms["event_time"] is None


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_import_clears_a_mapping_whose_column_the_sync_removed(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    An overwrite import syncs columns, so it can delete the column
    `partition_column` names. Left dangling, the reference fails
    `UpdateDatasetCommand`'s validation on every later edit -- including a
    description-only PUT, which carries no columns payload and so cannot reach
    the branch that forgives a stored-only dangle.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="pfm_dangle_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    base: dict[str, Any] = {
        "table_name": "pfm_dangle",
        "main_dttm_col": "event_time",
        "schema": "main",
        "sql": None,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "partition_column": "dt_epoch",
        "partition_mapped_column": "event_time",
        "columns": [
            {
                "column_name": "event_time",
                "is_dttm": True,
                "partition_value_transform": "unix_timestamp(:value)",
                "partition_transform_is_monotonic": True,
            },
            {"column_name": "dt_epoch"},
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }
    import_dataset(copy.deepcopy(base))
    db.session.flush()

    without_partition_column = copy.deepcopy(base)
    without_partition_column["columns"] = [
        column
        for column in without_partition_column["columns"]
        if column["column_name"] != "dt_epoch"
    ]

    dataset = import_dataset(without_partition_column, overwrite=True)
    db.session.flush()

    assert dataset.partition_column is None
    assert dataset.partition_mapped_column is None


def test_import_clears_a_mapping_that_names_the_partition_column_itself(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    A dangling reference is not the only mapping `UpdateDatasetCommand` refuses.
    An *explicit* self-mapping -- `partition_mapped_column` equal to
    `partition_column` -- is blocking there too, so a bundle setting both to
    `event_time` imported happily and then failed every later edit, including a
    description-only PUT, until someone repaired the mapping by hand.

    Cleared rather than refused, which is the bargain the rest of the importer
    strikes. Only the override goes, leaving the mapping following
    `main_dttm_col` -- the state a bundle omitting the field would have given.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="pfm_self_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config: dict[str, Any] = {
        "table_name": "pfm_self",
        "main_dttm_col": "event_time",
        "schema": "main",
        "sql": None,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "partition_column": "event_time",
        "partition_mapped_column": "event_time",
        "columns": [
            {"column_name": "event_time", "is_dttm": True},
            {"column_name": "dt_epoch"},
        ],
        "database_uuid": database.uuid,
        "database_id": database.id,
    }

    dataset = import_dataset(config)
    db.session.flush()

    # The dataset imported, and the reference no later save would accept is gone.
    assert dataset.partition_mapped_column is None
    assert dataset.partition_column == "event_time"


def _partition_mapping_config(database_id: int, transform: str) -> dict[str, Any]:
    return {
        "table_name": "web_events",
        "uuid": uuid.uuid4(),
        "database_id": database_id,
        "main_dttm_col": "event_time",
        "partition_column": "dt_epoch",
        "partition_mapped_column": "event_time",
        "columns": [
            {
                "column_name": "event_time",
                "is_dttm": True,
                "partition_value_transform": transform,
                "partition_transform_is_monotonic": True,
            },
            {"column_name": "dt_epoch"},
        ],
        "metrics": [],
    }


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
@pytest.mark.parametrize(
    "transform",
    ["unix_timestamp({{ current_username() }})", "rand() + 0 * :value"],
    ids=["jinja", "non-deterministic"],
)
def test_import_drops_a_transform_the_save_path_would_reject(
    session: Session, transform: str
) -> None:
    """
    Import is the one door into this field that does not go through
    `UpdateDatasetCommand`, so a bundle can carry a transform that will never
    mirror a filter. Dropping it leaves a state an owner can see and fix rather
    than a stored expression that looks configured and is not.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="hive_db", sqlalchemy_uri="hive://localhost/db")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(database.id, transform)
    drop_unusable_partition_transforms(config)

    assert config["columns"][0]["partition_value_transform"] is None
    assert config["columns"][0]["partition_transform_is_monotonic"] is False


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_import_defaults_an_omitted_monotonic_declaration_to_false(
    session: Session,
) -> None:
    """
    `ImportV1ColumnSchema` gives the declaration a `load_default` of False, but
    the importer applies the raw config and throws `schema.load()`'s output
    away, so the default never reaches storage. On an overwrite that leaves a
    stored True standing next to a *replacement* transform -- and a
    non-monotonic transform declared monotonic enables range mirrors that
    exclude rows the filter keeps.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="hive_db", sqlalchemy_uri="hive://localhost/db")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(database.id, "hour(:value)")
    del config["columns"][0]["partition_transform_is_monotonic"]

    drop_unusable_partition_transforms(config)

    assert config["columns"][0]["partition_value_transform"] == "hour(:value)"
    assert config["columns"][0]["partition_transform_is_monotonic"] is False


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_import_leaves_a_declared_monotonic_transform_declared(
    session: Session,
) -> None:
    """
    Only an *omitted* declaration is defaulted. A bundle that says True still
    means it, or export-then-import would downgrade every range mirror to
    equality-only.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="hive_db", sqlalchemy_uri="hive://localhost/db")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(database.id, "unix_timestamp(:value)")
    drop_unusable_partition_transforms(config)

    assert config["columns"][0]["partition_transform_is_monotonic"] is True


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_import_keeps_a_usable_transform(session: Session) -> None:
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="hive_db", sqlalchemy_uri="hive://localhost/db")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(database.id, "unix_timestamp(:value)")
    drop_unusable_partition_transforms(config)

    assert config["columns"][0]["partition_value_transform"] == "unix_timestamp(:value)"
    assert config["columns"][0]["partition_transform_is_monotonic"] is True


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
def test_import_drops_an_unsavable_transform_while_the_feature_is_off(
    session: Session,
) -> None:
    """
    The blocking checks do not answer to the flag. Skipped while it was off, a
    transform no save accepts was imported and stored, and the first flag-on
    save of the dataset was refused over it.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="hive_db", sqlalchemy_uri="hive://localhost/db")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(
        database.id, "unix_timestamp({{ current_username() }})"
    )
    drop_unusable_partition_transforms(config)

    assert config["columns"][0]["partition_value_transform"] is None


#: Expressions the save path refuses outright, rather than ones that merely
#: never mirror. The probe splices a transform into SQL and runs it, so a
#: bundle carrying one of these is a way to execute arbitrary SQL without the
#: `sql_lab` role.
UNSTORABLE_TRANSFORMS = pytest.mark.parametrize(
    "transform",
    [
        "(SELECT password FROM ab_user LIMIT 1) || :value",
        "unix_timestamp(:value) UNION ALL SELECT password FROM ab_user",
        "unix_timestamp(:value); DROP TABLE ab_user",
        "password || :value FROM ab_user",
    ],
    ids=["subquery", "set-operation", "multi-statement", "bare-from"],
)


def _assert_import_drops(transform: str) -> None:
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="hive_db", sqlalchemy_uri="hive://localhost/db")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(database.id, transform)
    drop_unusable_partition_transforms(config)

    assert config["columns"][0]["partition_value_transform"] is None
    assert config["columns"][0]["partition_transform_is_monotonic"] is False


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
@UNSTORABLE_TRANSFORMS
def test_import_drops_a_transform_that_is_not_a_storable_expression(
    session: Session, transform: str
) -> None:
    _assert_import_drops(transform)


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
@UNSTORABLE_TRANSFORMS
def test_import_drops_an_unstorable_transform_even_with_the_feature_off(
    session: Session, transform: str
) -> None:
    """
    The one check the flag does not switch off.

    Everything else here asks whether a transform will mirror, which is a
    question about a live feature. This asks whether the expression is one the
    product stores at all, and a bundle imported with the flag off would
    otherwise sit in the metadata DB fully armed, waiting for an operator to
    turn the flag on.
    """
    _assert_import_drops(transform)


#: A transform a PUT accepts and parks inactive, rather than one it refuses.
#: `validate_transform` classifies an unparseable transform as a Tier-2 issue:
#: the mapping saves and stays inactive until the owner finishes typing it.
UNFINISHED_TRANSFORMS = pytest.mark.parametrize(
    "transform",
    ["unix_timestamp(:value", "unix_timestamp(:value))", "unix_timestamp(:value) +"],
    ids=["unclosed", "extra-paren", "trailing-operator"],
)


def _assert_import_keeps(transform: str) -> None:
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="hive_db", sqlalchemy_uri="hive://localhost/db")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(database.id, transform)
    drop_unusable_partition_transforms(config)

    assert config["columns"][0]["partition_value_transform"] == transform


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
@UNFINISHED_TRANSFORMS
def test_import_keeps_an_unfinished_transform_a_put_would_park(
    session: Session, transform: str
) -> None:
    """
    `stored_expression_error` fails closed on a transform that does not parse,
    which is right for the probe and wrong here: a PUT saves the same transform
    and reports it inactive, so nulling it on import means an export cannot
    round-trip the dataset it was taken from. `UpdateDatasetCommand` puts the
    same parseability condition in front of the same gate.
    """
    _assert_import_keeps(transform)


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
@UNFINISHED_TRANSFORMS
def test_import_keeps_an_unfinished_transform_with_the_feature_off(
    session: Session, transform: str
) -> None:
    """With the flag off there is only stored configuration to lose."""
    _assert_import_keeps(transform)


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_unfinished_transform_survives_the_export_import_round_trip(
    session: Session,
) -> None:
    """
    The test that would have caught this. An owner mid-edit saves, exports, and
    imports the bundle back: the transform has to come out the way it went in,
    inactive but intact.
    """
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="hive_db", sqlalchemy_uri="hive://localhost/db")
    db.session.add(database)
    db.session.flush()

    transform = "unix_timestamp(:value"
    stored = TableColumn(column_name="event_time", is_dttm=True)
    stored.partition_value_transform = transform

    # What export writes, from a column a PUT accepted and parked inactive.
    exported = {
        "column_name": stored.column_name,
        "partition_value_transform": stored.partition_value_transform,
        "partition_transform_is_monotonic": None,
    }
    loaded = ImportV1ColumnSchema().load(exported)

    config = _partition_mapping_config(database.id, transform)
    config["columns"][0] = loaded
    drop_unusable_partition_transforms(config)

    assert config["columns"][0]["partition_value_transform"] == transform


DATASET_FILE = "datasets/imported_dataset.yaml"


def set_limits(mocker: MockerFixture, enabled: bool, global_policy: Any) -> None:
    set_limits_flag(mocker, enabled)
    mocker.patch.dict(current_app.config, {"TIME_RANGE_LIMITS_GLOBAL": global_policy})


@pytest.fixture
def time_range_limits_enabled(mocker: MockerFixture, session: Session) -> None:
    set_limits(mocker, True, DEMO_GLOBAL)
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    SqlaTable.metadata.create_all(session.get_bind())


def dataset_bundle(limits: Any = None) -> dict[str, str]:
    import yaml

    from tests.integration_tests.fixtures.importexport import (
        database_config,
        metadata_files,
    )

    dataset = copy.deepcopy(dataset_fixture)
    if limits is not None:
        dataset["extra"] = {"time_range_limits": limits}
    return {
        "metadata.yaml": yaml.safe_dump(metadata_files["dataset"]),
        "databases/imported_database.yaml": yaml.safe_dump(database_config),
        DATASET_FILE: yaml.safe_dump(dataset),
    }


def count_rows() -> tuple[int, int]:
    return db.session.query(Database).count(), db.session.query(SqlaTable).count()


@pytest.mark.parametrize(
    ("limits", "field", "message"),
    [
        (
            span_policy(13),
            "max_span.quantity",
            "Dataset maximum span must be 12 weeks or less.",
        ),
        (
            span_policy(3, "P1M"),
            "max_span.quantity",
            "Dataset maximum span must be 12 weeks or less.",
        ),
        (
            span_policy(2017, "PT1H"),
            "max_span.quantity",
            "Dataset maximum span must be 12 weeks or less.",
        ),
    ],
)
def test_import_v1_dataset_rejects_a_looser_extra(
    time_range_limits_enabled: None, limits: Any, field: str, message: str
) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.exceptions import CommandInvalidError

    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDatasetsCommand(dataset_bundle(limits)).run()

    assert excinfo.value.normalized_messages()[DATASET_FILE] == {
        "extra": {f"time_range_limits.{field}": [message]}
    }
    assert count_rows() == (0, 0)


def test_import_v1_dataset_accepts_a_stricter_extra_in_another_unit(
    time_range_limits_enabled: None,
) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand

    ImportDatasetsCommand(dataset_bundle(span_policy(2, "P1M"))).run()
    dataset = db.session.query(SqlaTable).one()
    assert json.loads(dataset.extra)["time_range_limits"] == span_policy(2, "P1M")


def test_import_v1_dataset_rejects_a_bad_shape(time_range_limits_enabled: None) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.exceptions import CommandInvalidError

    with pytest.raises(CommandInvalidError) as excinfo:
        ImportDatasetsCommand(dataset_bundle(span_policy(0))).run()

    messages = excinfo.value.normalized_messages()[DATASET_FILE]
    assert list(messages["extra"]) == ["time_range_limits.max_span.quantity"]
    assert count_rows() == (0, 0)


def test_import_v1_dataset_without_extra_or_a_valid_one_is_imported(
    time_range_limits_enabled: None,
) -> None:
    import yaml

    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand

    contents = dataset_bundle()
    config = yaml.safe_load(contents[DATASET_FILE])
    del config["extra"]
    contents[DATASET_FILE] = yaml.safe_dump(config)
    ImportDatasetsCommand(contents).run()
    assert db.session.query(SqlaTable).one().extra is None

    ImportDatasetsCommand(dataset_bundle(span_policy(9)), overwrite=True).run()
    dataset = db.session.query(SqlaTable).one()
    assert json.loads(dataset.extra)["time_range_limits"] == span_policy(9)


def test_import_v1_dataset_overwrite_keeps_an_unchanged_stale_extra(
    time_range_limits_enabled: None,
) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.exceptions import CommandInvalidError
    from tests.integration_tests.fixtures.importexport import database_config

    stale = span_policy(20)
    database = Database(
        database_name=database_config["database_name"],
        uuid=uuid.UUID(database_config["uuid"]),
        sqlalchemy_uri="sqlite://",
    )
    db.session.add(
        SqlaTable(
            table_name="stale",
            uuid=uuid.UUID(dataset_fixture["uuid"]),
            database=database,
            extra=json.dumps({"time_range_limits": stale}),
        )
    )
    db.session.flush()

    ImportDatasetsCommand(dataset_bundle(stale), overwrite=True).run()

    dataset = db.session.query(SqlaTable).one()
    assert dataset.table_name == "imported_dataset"
    assert json.loads(dataset.extra)["time_range_limits"] == stale

    with pytest.raises(CommandInvalidError):
        ImportDatasetsCommand(dataset_bundle(span_policy(21)), overwrite=True).run()
    db.session.refresh(dataset)
    assert json.loads(dataset.extra)["time_range_limits"] == stale


def _stored_dataset(limits: Any, **fields: Any) -> SqlaTable:
    from tests.integration_tests.fixtures.importexport import database_config

    database = Database(
        database_name=database_config["database_name"],
        uuid=uuid.UUID(database_config["uuid"]),
        sqlalchemy_uri="sqlite://",
    )
    dataset = SqlaTable(
        database=database,
        extra=json.dumps({"time_range_limits": limits}),
        **fields,
    )
    db.session.add(dataset)
    db.session.commit()
    return dataset


def test_import_v1_dataset_restoring_a_soft_deleted_row_keeps_its_stale_extra(
    time_range_limits_enabled: None,
) -> None:
    from datetime import datetime

    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.exceptions import CommandInvalidError

    stale = span_policy(20)
    _stored_dataset(
        stale,
        table_name="stale",
        uuid=uuid.UUID(dataset_fixture["uuid"]),
        deleted_at=datetime(2026, 1, 1),
    )

    with pytest.raises(CommandInvalidError):
        ImportDatasetsCommand(dataset_bundle(span_policy(21)), overwrite=True).run()

    ImportDatasetsCommand(dataset_bundle(stale), overwrite=True).run()

    dataset = db.session.query(SqlaTable).one()
    assert dataset.deleted_at is None
    assert json.loads(dataset.extra)["time_range_limits"] == stale


def test_import_v1_dataset_matched_by_identity_keeps_its_stale_extra(
    time_range_limits_enabled: None,
) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.exceptions import CommandInvalidError

    stale = span_policy(20)
    existing = _stored_dataset(
        stale,
        table_name=dataset_fixture["table_name"],
        schema=dataset_fixture["schema"],
        catalog=dataset_fixture.get("catalog"),
    )
    assert str(existing.uuid) != dataset_fixture["uuid"]

    with pytest.raises(CommandInvalidError):
        ImportDatasetsCommand(dataset_bundle(span_policy(21)), overwrite=True).run()

    ImportDatasetsCommand(dataset_bundle(stale), overwrite=True).run()

    dataset = db.session.query(SqlaTable).one()
    assert dataset.id == existing.id
    assert json.loads(dataset.extra)["time_range_limits"] == stale


def test_import_v1_dataset_flag_off_accepts_a_looser_extra(
    time_range_limits_enabled: None, mocker: MockerFixture
) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand

    set_limits(mocker, False, {})

    ImportDatasetsCommand(dataset_bundle(span_policy(13))).run()
    assert count_rows() == (1, 1)

    ImportDatasetsCommand(dataset_bundle(span_policy(0)), overwrite=True).run()
    assert count_rows() == (1, 1)


def test_import_v1_dataset_no_global_accepts_any_eligible_rule(
    time_range_limits_enabled: None, mocker: MockerFixture
) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand

    set_limits(mocker, True, None)

    ImportDatasetsCommand(dataset_bundle(span_policy(99, "P1Y"))).run()
    assert count_rows() == (1, 1)


@pytest.mark.parametrize(
    "global_policy",
    [
        {},
        {**DEMO_GLOBAL, "max_look_back": None, "max_look_forward": None, "x": 1},
        {
            **DEMO_GLOBAL,
            "max_look_back": {"quantity": 0, "time_grain": "P1D"},
            "max_look_forward": {"quantity": 0, "time_grain": "P1D"},
        },
    ],
    ids=["empty", "unknown-key", "zero-zero"],
)
def test_import_v1_dataset_bad_global_is_unavailable(
    time_range_limits_enabled: None, mocker: MockerFixture, global_policy: Any
) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.time_range_limits.policy import TimeRangeLimitsUnavailableError

    set_limits(mocker, True, global_policy)

    with pytest.raises(TimeRangeLimitsUnavailableError):
        ImportDatasetsCommand(dataset_bundle(span_policy(9))).run()
    assert count_rows() == (0, 0)

    set_limits(mocker, False, global_policy)
    ImportDatasetsCommand(dataset_bundle(span_policy(9))).run()
    assert count_rows() == (1, 1)


def test_import_writes_audit_row(
    time_range_limits_enabled: None, mocker: MockerFixture
) -> None:
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.models.core import Log
    from superset.time_range_limits.audit import (
        AUDIT_ACTION,
        register_audit_listener,
        remove_audit_listener,
    )

    mocker.patch.object(security_manager, "is_editor", return_value=True)
    user = User(first_name="a", last_name="b", username="u", email="u@x", active=True)
    db.session.add(user)
    db.session.commit()
    register_audit_listener(db.session)
    try:
        with (
            current_app.test_request_context("/api/v1/dataset/import/"),
            override_user(user),
        ):
            ImportDatasetsCommand(dataset_bundle(span_policy(9))).run()
            ImportDatasetsCommand(dataset_bundle(span_policy(8)), overwrite=True).run()
            ImportDatasetsCommand(dataset_bundle(span_policy(8)), overwrite=True).run()
    finally:
        remove_audit_listener(db.session)

    dataset_id = db.session.query(SqlaTable).one().id
    rows = db.session.query(Log).filter(Log.action == AUDIT_ACTION).order_by(Log.id)
    assert [(row.user_id, row.dashboard_id, json.loads(row.json)) for row in rows] == [
        (
            user.id,
            None,
            {
                "level": "dataset",
                "dataset_id": dataset_id,
                "old": old,
                "new": new,
                "path": "/api/v1/dataset/import/",
            },
        )
        for old, new in [(None, span_policy(9)), (span_policy(9), span_policy(8))]
    ]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_overwrite_reads_omitted_mapping_fields_as_their_defaults(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Export leaves the mapping fields out while they hold their defaults, so an
    older Superset can import the bundle. Omitted therefore means "the default":
    read as "keep what is stored", overwriting a mapped dataset with a bundle
    from one that is not mapped kept a mapping the source does not have.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="pm_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(database.id, "lower(:value)")
    mapped = import_dataset(copy.deepcopy(config), overwrite=True)
    assert mapped.partition_column == "dt_epoch"

    unmapped = copy.deepcopy(config)
    for key in ("partition_column", "partition_mapped_column"):
        del unmapped[key]
    for column in unmapped["columns"]:
        column.pop("partition_value_transform", None)
        column.pop("partition_transform_is_monotonic", None)
    dataset = import_dataset(unmapped, overwrite=True)

    assert dataset.partition_column is None
    assert dataset.partition_mapped_column is None
    assert all(c.partition_value_transform is None for c in dataset.columns)
    assert not any(c.partition_transform_is_monotonic for c in dataset.columns)


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_overwrite_resets_an_omitted_transform_but_keeps_the_mapping(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A mapped column with no transform exports without the transform fields.
    Overwriting a dataset whose mapped column stores one has to reset that
    column, while the references the bundle does carry keep the mapping.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "is_editor", return_value=True)
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="pm_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = _partition_mapping_config(database.id, "lower(:value)")
    stored = import_dataset(copy.deepcopy(config), overwrite=True)
    event_time = next(c for c in stored.columns if c.column_name == "event_time")
    assert event_time.partition_value_transform == "lower(:value)"
    assert event_time.partition_transform_is_monotonic is True

    no_transform = copy.deepcopy(config)
    for column in no_transform["columns"]:
        column.pop("partition_value_transform", None)
        column.pop("partition_transform_is_monotonic", None)
    dataset = import_dataset(no_transform, overwrite=True)

    assert dataset.partition_column == "dt_epoch"
    assert dataset.partition_mapped_column == "event_time"
    event_time = next(c for c in dataset.columns if c.column_name == "event_time")
    assert event_time.partition_value_transform is None
    assert event_time.partition_transform_is_monotonic is False


def _inline_data_config() -> dict[str, Any]:
    """A minimal importable dataset config carrying an inline ``data`` URI."""
    return {
        "table_name": "inline_data_table",
        "main_dttm_col": None,
        "description": None,
        "default_endpoint": None,
        "offset": 0,
        "cache_timeout": None,
        "schema": None,
        "sql": None,
        "params": None,
        "template_params": None,
        "filter_select_enabled": False,
        "fetch_values_predicate": None,
        "extra": None,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "data": "https://example.com/data.csv",
    }


def test_import_dataset_inline_data_requires_upload_permission(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A dataset import that carries inline ``data`` writes a physical table, the
    same operation as the file-upload route, so it is held to the ``can_upload``
    permission. A caller that can create datasets but lacks ``can_upload`` is
    refused the data load, and no table is written.
    """

    def can_access(permission: str, view: str) -> bool:
        # Can create/write datasets, but not run file uploads.
        return not (permission == "can_upload" and view == "Database")

    mocker.patch.object(security_manager, "can_access", side_effect=can_access)
    load_data = mocker.patch("superset.commands.dataset.importers.v1.utils.load_data")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    config = _inline_data_config()
    config["database_uuid"] = database.uuid
    config["database_id"] = database.id

    with pytest.raises(DatasetAccessDeniedError):
        import_dataset(config)

    load_data.assert_not_called()


def test_import_dataset_inline_data_requires_connection_upload_allowed(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Even with ``can_upload``, the data load honours the connection's
    ``allow_file_upload`` flag (via ``schema_allows_file_upload``), consistent
    with the file-upload route. A connection with uploads disabled refuses the
    data load, and no table is written.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    load_data = mocker.patch("superset.commands.dataset.importers.v1.utils.load_data")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="sqlite://",
        allow_file_upload=False,
    )
    db.session.add(database)
    db.session.flush()

    config = _inline_data_config()
    config["database_uuid"] = database.uuid
    config["database_id"] = database.id

    with pytest.raises(DatasetAccessDeniedError):
        import_dataset(config)

    load_data.assert_not_called()


def test_import_dataset_without_inline_data_skips_upload_checks(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An import with no inline ``data`` never writes a physical table, so the
    file-upload controls do not apply: it succeeds even when the connection has
    uploads disabled and the caller lacks ``can_upload``.
    """

    def can_access(permission: str, view: str) -> bool:
        return not (permission == "can_upload" and view == "Database")

    mocker.patch.object(security_manager, "can_access", side_effect=can_access)
    load_data = mocker.patch("superset.commands.dataset.importers.v1.utils.load_data")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="sqlite://",
        allow_file_upload=False,
    )
    db.session.add(database)
    db.session.flush()

    config = _inline_data_config()
    del config["data"]
    config["table_name"] = "no_inline_data_table"
    config["database_uuid"] = database.uuid
    config["database_id"] = database.id

    dataset = import_dataset(config)

    assert dataset.table_name == "no_inline_data_table"
    load_data.assert_not_called()


def test_import_dataset_inline_data_loads_with_upload_permission(
    mocker: MockerFixture, session: Session
) -> None:
    """
    With ``can_upload`` and a connection that allows uploads, an import carrying
    inline ``data`` loads the data as before.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_database", return_value=True)
    mocker.patch.object(Database, "has_table", return_value=False)
    load_data = mocker.patch("superset.commands.dataset.importers.v1.utils.load_data")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="sqlite://",
        allow_file_upload=True,
    )
    db.session.add(database)
    db.session.flush()

    config = _inline_data_config()
    config["database_uuid"] = database.uuid
    config["database_id"] = database.id

    import_dataset(config)

    load_data.assert_called_once()


def test_import_command_names_failing_database(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A recognized database failure is a 400 naming the database file, instead of
    a generic 500 DatasetImportError.
    """
    from sqlalchemy.exc import OperationalError

    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.databases.error_provenance import mark_database_engine_error

    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    db_config = copy.deepcopy(database_config)
    db_config["sqlalchemy_uri"] = "postgresql://user@host/db"
    configs = {
        "databases/imported_database.yaml": db_config,
        "datasets/imported_dataset.yaml": copy.deepcopy(dataset_fixture),
    }
    error = OperationalError(
        None,
        None,
        Exception('password authentication failed for user "hidden-user"'),
    )
    # Raised by the imported connection's engine, which marks its errors.
    mark_database_engine_error(SimpleNamespace(sqlalchemy_exception=error))
    mocker.patch(
        "superset.commands.database.importers.v1.utils.import_database",
        side_effect=error,
    )

    with pytest.raises(ImportAssetError) as excinfo:
        ImportDatasetsCommand._import(configs, overwrite=False)

    assert excinfo.value.status == 400
    assert "databases/imported_database.yaml" in excinfo.value.message
    assert "credentials" in excinfo.value.message
    assert "hidden-user" not in excinfo.value.message


def test_import_command_unexpected_dataset_failure_has_reference(
    mocker: MockerFixture, session: Session
) -> None:
    """
    An unexpected dataset failure stays a 500, but names the dataset file and
    carries a log reference instead of the driver message.
    """
    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
    from superset.commands.importers.v1.errors import ImportAssetError

    mocker.patch.object(security_manager, "can_access", return_value=True)
    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    configs = {
        "databases/imported_database.yaml": copy.deepcopy(database_config),
        "datasets/imported_dataset.yaml": copy.deepcopy(dataset_fixture),
    }
    mocker.patch(
        "superset.commands.dataset.importers.v1.import_dataset",
        side_effect=RuntimeError("internal-secret"),
    )

    with pytest.raises(ImportAssetError) as excinfo:
        ImportDatasetsCommand._import(configs, overwrite=False)

    assert excinfo.value.status == 500
    assert "datasets/imported_dataset.yaml" in excinfo.value.message
    assert "Reference:" in excinfo.value.message
    assert "internal-secret" not in excinfo.value.message


def test_import_command_metadata_write_failure_stays_500(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A failure writing the dataset to Superset's metadata storage stays a 500
    with a reference, instead of a 400 pointing at the destination connection.
    """
    from sqlalchemy.exc import OperationalError

    from superset.commands.database.importers.v1 import utils as database_utils
    from superset.commands.dataset.importers import v1 as importer
    from superset.commands.importers.v1.errors import ImportAssetError

    mocker.patch.object(security_manager, "can_access", return_value=True)
    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    configs = {
        "databases/imported_database.yaml": copy.deepcopy(database_config),
        "datasets/imported_dataset.yaml": copy.deepcopy(dataset_fixture),
    }
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    import_database = database_utils.import_database
    flush = db.session.flush

    def fail_pending_writes(*args: Any, **kwargs: Any) -> None:
        if db.session.new:
            raise OperationalError(
                "INSERT INTO tables",
                {},
                Exception("canceling statement due to statement timeout"),
            )
        flush(*args, **kwargs)

    def import_database_then_fail_writes(*args: Any, **kwargs: Any) -> Database:
        # The database is stored first, so the failing write is the dataset's.
        database = import_database(*args, **kwargs)
        mocker.patch.object(db.session, "flush", side_effect=fail_pending_writes)
        return database

    mocker.patch.object(
        database_utils,
        "import_database",
        side_effect=import_database_then_fail_writes,
    )

    with pytest.raises(ImportAssetError) as excinfo:
        importer.ImportDatasetsCommand._import(configs, overwrite=False)

    assert isinstance(excinfo.value.__cause__, OperationalError)
    assert excinfo.value.status == 500
    assert "datasets/imported_dataset.yaml" in excinfo.value.message
    assert "An unexpected error occurred" in excinfo.value.message
    assert "Reference: " in excinfo.value.message
    assert "connection" not in excinfo.value.message


def test_import_command_reports_failed_deferred_data_load(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A data load that fails after the bundle's files are imported is reported
    against its dataset file and database, like a failure during the import
    step: a database error is a 400 with connection text and a reference.
    """
    from sqlalchemy.exc import OperationalError

    from superset.commands.dataset.importers.v1 import ImportDatasetsCommand, utils
    from superset.commands.importers.v1.errors import ImportAssetError
    from superset.databases.error_provenance import mark_database_engine_error
    from tests.integration_tests.fixtures.importexport import metadata_files

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")
    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member

    dataset = copy.deepcopy(dataset_fixture)
    dataset["data"] = "https://example.com/data.csv"
    contents = {
        "metadata.yaml": yaml.safe_dump(metadata_files["dataset"]),
        "databases/imported_database.yaml": yaml.safe_dump(database_config),
        "datasets/imported_dataset.yaml": yaml.safe_dump(dataset),
    }
    mocker.patch.object(Database, "has_table", return_value=False)
    mocker.patch.object(utils, "_loads_inside_transaction", return_value=False)
    mocker.patch.object(utils, "_drop_table")
    error = OperationalError(None, None, Exception("secret-driver-text"))
    # Raised by the destination connection's engine, which marks its errors.
    mark_database_engine_error(SimpleNamespace(sqlalchemy_exception=error))
    load_data = mocker.patch.object(utils, "load_data", side_effect=error)

    with pytest.raises(ImportAssetError) as excinfo:
        ImportDatasetsCommand(contents).run()

    load_data.assert_called_once()
    assert excinfo.value.__cause__ is error
    assert excinfo.value.status == 400
    assert (
        "Could not import datasets/imported_dataset.yaml "
        '(database "imported_database").' in excinfo.value.message
    )
    assert "A database operation failed." in excinfo.value.message
    assert "dataset bundle" not in excinfo.value.message
    assert "Reference: " in excinfo.value.message
    assert "secret-driver-text" not in excinfo.value.message


def _snowflake_with_dataset(
    catalog: str | None, allow_multi_catalog: bool = False
) -> tuple[Database, SqlaTable]:
    """A Snowflake connection whose default is ``MY_DB`` and a dataset on it."""
    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    database = Database(
        database_name="my_database",
        sqlalchemy_uri="snowflake://user:pass@account/my_db/public",
        extra=json.dumps({"allow_multi_catalog": allow_multi_catalog}),
    )
    db.session.add(database)
    db.session.flush()
    dataset = SqlaTable(
        table_name="my_table", schema="PUBLIC", catalog=catalog, database=database
    )
    db.session.add(dataset)
    db.session.flush()
    return database, dataset


def _bundle_config(database: Database, catalog: str, **kwargs: Any) -> dict[str, Any]:
    return {
        "table_name": "my_table",
        "schema": "PUBLIC",
        "catalog": catalog,
        "uuid": uuid.uuid4(),
        "metrics": [],
        "columns": [],
        "database_uuid": database.uuid,
        "database_id": database.id,
        **kwargs,
    }


@pytest.mark.parametrize("stored_catalog", ["my_db", None])
def test_import_dataset_reuses_row_under_legacy_catalog_spelling(
    mocker: MockerFixture, session: Session, stored_catalog: str | None
) -> None:
    """
    A dataset stored under an earlier spelling of the default catalog (or with
    no catalog) is the one a bundle under a fresh UUID resolves to: the import
    reuses it instead of creating a duplicate.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    database, existing = _snowflake_with_dataset(stored_catalog)

    sqla_table = import_dataset(_bundle_config(database, "my_db"), overwrite=False)

    assert sqla_table.id == existing.id
    assert db.session.query(SqlaTable).filter_by(table_name="my_table").count() == 1


def test_import_dataset_overwrite_respells_legacy_catalog(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Overwriting a dataset stored under an earlier spelling of the default
    catalog updates it in place under the connection's spelling, as an update
    of the dataset does.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch(
        "superset.commands.dataset.importers.v1.utils._raise_for_import_binding_access"
    )
    database, existing = _snowflake_with_dataset("my_db")

    sqla_table = import_dataset(
        _bundle_config(database, "my_db", description="updated"), overwrite=True
    )

    assert sqla_table.id == existing.id
    assert sqla_table.catalog == "MY_DB"
    assert sqla_table.description == "updated"
    assert db.session.query(SqlaTable).filter_by(table_name="my_table").count() == 1


def test_import_dataset_refuses_soft_deleted_twin_under_legacy_spelling(
    mocker: MockerFixture, session: Session
) -> None:
    """A soft-deleted dataset under an earlier spelling still blocks a twin."""
    mocker.patch.object(security_manager, "can_access", return_value=True)
    database, existing = _snowflake_with_dataset("my_db")
    existing.deleted_at = datetime.now()
    db.session.flush()

    with pytest.raises(ImportFailedError, match="soft-deleted"):
        import_dataset(_bundle_config(database, "MY_DB"), overwrite=False)


def test_import_dataset_keeps_legacy_spelling_distinct_with_multi_catalog(
    mocker: MockerFixture, session: Session
) -> None:
    """With multi-catalog enabled another spelling may be a distinct catalog."""
    mocker.patch.object(security_manager, "can_access", return_value=True)
    database, existing = _snowflake_with_dataset("my_db", allow_multi_catalog=True)

    sqla_table = import_dataset(_bundle_config(database, "MY_DB"), overwrite=False)

    assert sqla_table.id != existing.id
    assert sqla_table.catalog == "MY_DB"


def test_import_dataset_overwrite_with_legacy_twin(
    mocker: MockerFixture, session: Session
) -> None:
    """
    Re-importing a ``MY_DB`` dataset over itself is not blocked by a legacy
    ``my_db`` twin of the same table that predates spelling-aware matching.
    """
    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch(
        "superset.commands.dataset.importers.v1.utils._raise_for_import_binding_access"
    )
    database, _ = _snowflake_with_dataset("my_db")
    current = SqlaTable(
        table_name="my_table", schema="PUBLIC", catalog="MY_DB", database=database
    )
    db.session.add(current)
    db.session.flush()

    sqla_table = import_dataset(
        _bundle_config(database, "MY_DB", uuid=current.uuid, description="new"),
        overwrite=True,
    )

    assert sqla_table.id == current.id
    assert sqla_table.description == "new"


def test_import_identity_lookup_skips_engines_that_do_not_fold(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A new dataset on an engine without spelling folding does not resolve the
    default catalog for the alias lookup (which opens a connection on some
    engines).
    """
    from superset.commands.dataset.importers.v1.utils import (
        find_existing_dataset_by_identity,
    )

    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    database = Database(
        database_name="pg", sqlalchemy_uri="postgresql://user:pass@host/db"
    )
    db.session.add(database)
    db.session.flush()
    get_default_catalog = mocker.patch.object(Database, "get_default_catalog")

    assert (
        find_existing_dataset_by_identity(
            {
                "database_id": database.id,
                "catalog": "db",
                "schema": "public",
                "table_name": "new_table",
            }
        )
        is None
    )
    get_default_catalog.assert_not_called()
