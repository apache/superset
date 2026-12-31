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
# pylint: disable=import-outside-toplevel, unused-argument, unused-import

from uuid import UUID

import pytest
import yaml
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from superset.utils import json


def test_export(session: Session) -> None:
    """
    Test exporting a dataset.
    """
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    columns = [
        TableColumn(
            column_name="ds",
            is_dttm=1,
            type="TIMESTAMP",
            uuid=UUID("00000000-0000-0000-0000-000000000006"),
        ),
        TableColumn(
            column_name="user_id",
            type="INTEGER",
            uuid=UUID("00000000-0000-0000-0000-000000000007"),
        ),
        TableColumn(
            column_name="revenue",
            type="INTEGER",
            uuid=UUID("00000000-0000-0000-0000-000000000008"),
        ),
        TableColumn(
            column_name="expenses",
            type="INTEGER",
            uuid=UUID("00000000-0000-0000-0000-000000000009"),
        ),
        TableColumn(
            column_name="profit",
            type="INTEGER",
            expression="revenue-expenses",
            extra=json.dumps({"certified_by": "User"}),
            uuid=UUID("00000000-0000-0000-0000-000000000005"),
        ),
    ]
    metrics = [
        SqlMetric(
            metric_name="cnt",
            expression="COUNT(*)",
            extra=json.dumps({"warning_markdown": None}),
            uuid=UUID("00000000-0000-0000-0000-000000000004"),
        ),
    ]

    sqla_table = SqlaTable(
        table_name="my_table",
        columns=columns,
        metrics=metrics,
        folders=[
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
        main_dttm_col="ds",
        database=database,
        offset=-8,
        description="This is the description",
        is_featured=1,
        cache_timeout=3600,
        catalog="public",
        schema="my_schema",
        sql=None,
        params=json.dumps(
            {
                "remote_id": 64,
                "database_name": "examples",
                "import_time": 1606677834,
            }
        ),
        perm=None,
        filter_select_enabled=1,
        fetch_values_predicate="foo IN (1, 2)",
        is_sqllab_view=0,  # no longer used?
        template_params=json.dumps({"answer": "42"}),
        schema_perm=None,
        normalize_columns=False,
        always_filter_main_dttm=False,
        extra=json.dumps({"warning_markdown": "*WARNING*"}),
    )

    # Add the table to the session and flush to get an ID
    db.session.add(sqla_table)
    db.session.flush()

    export = [
        (file[0], file[1]())
        for file in list(
            ExportDatasetsCommand._export(sqla_table)  # pylint: disable=protected-access
        )
    ]

    payload = sqla_table.export_to_dict(
        recursive=True,
        include_parent_ref=False,
        include_defaults=True,
        export_uuids=True,
    )

    assert export == [
        (
            f"datasets/my_database_{database.id}/my_table_{sqla_table.id}.yaml",
            f"""table_name: my_table
main_dttm_col: ds
currency_code_column: null
description: This is the description
default_endpoint: null
offset: -8
cache_timeout: 3600
catalog: public
schema: my_schema
sql: null
params:
  remote_id: 64
  database_name: examples
  import_time: 1606677834
template_params:
  answer: '42'
filter_select_enabled: 1
fetch_values_predicate: foo IN (1, 2)
extra:
  warning_markdown: '*WARNING*'
normalize_columns: false
always_filter_main_dttm: false
folders:
- uuid: 00000000-0000-0000-0000-000000000000
  type: folder
  name: Engineering
  children:
  - uuid: 00000000-0000-0000-0000-000000000001
    type: folder
    name: Core
    children:
    - uuid: 00000000-0000-0000-0000-000000000004
      type: metric
      name: cnt
- uuid: 00000000-0000-0000-0000-000000000002
  type: folder
  name: Sales
  children:
  - uuid: 00000000-0000-0000-0000-000000000003
    type: folder
    name: Core
    children:
    - uuid: 00000000-0000-0000-0000-000000000005
      type: column
      name: profit
uuid: {payload["uuid"]}
metrics:
- metric_name: cnt
  verbose_name: null
  metric_type: null
  expression: COUNT(*)
  description: null
  d3format: null
  currency: null
  extra:
    warning_markdown: null
  warning_text: null
  uuid: 00000000-0000-0000-0000-000000000004
columns:
- column_name: profit
  verbose_name: null
  is_dttm: false
  is_active: true
  type: INTEGER
  advanced_data_type: null
  groupby: true
  filterable: true
  expression: revenue-expenses
  description: null
  python_date_format: null
  datetime_format: null
  extra:
    certified_by: User
  uuid: 00000000-0000-0000-0000-000000000005
- column_name: ds
  verbose_name: null
  is_dttm: 1
  is_active: true
  type: TIMESTAMP
  advanced_data_type: null
  groupby: true
  filterable: true
  expression: null
  description: null
  python_date_format: null
  datetime_format: null
  extra: null
  uuid: 00000000-0000-0000-0000-000000000006
- column_name: user_id
  verbose_name: null
  is_dttm: false
  is_active: true
  type: INTEGER
  advanced_data_type: null
  groupby: true
  filterable: true
  expression: null
  description: null
  python_date_format: null
  datetime_format: null
  extra: null
  uuid: 00000000-0000-0000-0000-000000000007
- column_name: revenue
  verbose_name: null
  is_dttm: false
  is_active: true
  type: INTEGER
  advanced_data_type: null
  groupby: true
  filterable: true
  expression: null
  description: null
  python_date_format: null
  datetime_format: null
  extra: null
  uuid: 00000000-0000-0000-0000-000000000008
- column_name: expenses
  verbose_name: null
  is_dttm: false
  is_active: true
  type: INTEGER
  advanced_data_type: null
  groupby: true
  filterable: true
  expression: null
  description: null
  python_date_format: null
  datetime_format: null
  extra: null
  uuid: 00000000-0000-0000-0000-000000000009
version: 1.0.0
database_uuid: {database.uuid}
""",
        ),
        (
            f"databases/my_database_{database.id}.yaml",
            f"""database_name: my_database
sqlalchemy_uri: sqlite://
cache_timeout: null
expose_in_sqllab: true
allow_run_async: false
allow_ctas: false
allow_cvas: false
allow_dml: false
allow_file_upload: false
extra:
  metadata_params: {{}}
  engine_params: {{}}
  metadata_cache_timeout: {{}}
  schemas_allowed_for_file_upload: []
impersonate_user: false
configuration_method: sqlalchemy_form
uuid: {database.uuid}
version: 1.0.0
""",
        ),
    ]


def test_export_database_bundle_includes_child_uuids(session: Session) -> None:
    """
    Datasets embedded in a *database* export must carry metric/column UUIDs.

    Pins that ``ExportDatabasesCommand`` forwards recursive UUID export for
    datasets and children inside ``datasets/`` files so custom folder
    assignments stay valid.
    """
    from superset.commands.database.export import ExportDatabasesCommand
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    metric_uuid = UUID("00000000-0000-0000-0000-0000000000f1")
    column_uuid = UUID("00000000-0000-0000-0000-0000000000f2")
    sqla_table = SqlaTable(
        table_name="my_table",
        database=database,
        metrics=[
            SqlMetric(metric_name="cnt", expression="COUNT(*)", uuid=metric_uuid),
        ],
        columns=[
            TableColumn(column_name="profit", type="INTEGER", uuid=column_uuid),
        ],
    )
    db.session.add(sqla_table)
    db.session.flush()

    contents = {
        path: content_fn()
        for path, content_fn in ExportDatabasesCommand._export(database)  # pylint: disable=protected-access
    }
    dataset_paths = [path for path in contents if path.startswith("datasets/")]
    assert len(dataset_paths) == 1

    payload = yaml.safe_load(contents[dataset_paths[0]])
    assert [metric["uuid"] for metric in payload["metrics"]] == [str(metric_uuid)]
    assert [column["uuid"] for column in payload["columns"]] == [str(column_uuid)]


def test_export_two_datasets_same_table_name_different_schema(
    session: Session,
) -> None:
    """
    Regression coverage for GitHub issue #16141.

    Exporting two datasets that share a `table_name` but live in
    different schemas (e.g. prod.users + dev.users) must produce two
    distinct entries in the export. Historically the pair could collide
    onto a single filename — the export filename is now disambiguated by
    dataset id, so this test pins that behavior so it can't silently
    regress.
    """
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    prod = SqlaTable(table_name="users", schema="prod", database=database)
    dev = SqlaTable(table_name="users", schema="dev", database=database)
    db.session.add_all([prod, dev])
    db.session.flush()

    paths: list[str] = []
    contents: list[str] = []
    for ds in (prod, dev):
        for path, content_fn in ExportDatasetsCommand._export(  # pylint: disable=protected-access
            ds, export_related=False
        ):
            paths.append(path)
            contents.append(content_fn())

    # Both datasets must produce distinct export paths — no collision.
    assert len(paths) == len(set(paths)), (
        f"Export filenames collided for same-table-name datasets: {paths}"
    )

    # And both YAML payloads must reflect their own schema, not be
    # silently merged or overwritten.
    schemas_in_yaml = {yaml.safe_load(c)["schema"] for c in contents}
    assert schemas_in_yaml == {"prod", "dev"}, (
        f"Expected both prod and dev schemas in export, got {schemas_in_yaml}"
    )


def test_export_writes_the_partition_mapping_only_when_set(session: Session) -> None:
    """
    An older Superset's import schemas refuse a field they do not know, so the
    mapping fields stay out of the bundle while they hold their defaults -- and
    only then. The importer reads an omitted field as its default.
    """
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    table = SqlaTable(
        table_name="web_events",
        database=database,
        columns=[
            TableColumn(
                column_name="event_time",
                partition_value_transform="unix_timestamp(:value)",
                partition_transform_is_monotonic=True,
            ),
            TableColumn(column_name="dt_epoch"),
        ],
        partition_column="dt_epoch",
        partition_mapped_column="event_time",
    )
    db.session.add(table)
    db.session.flush()

    payload = yaml.safe_load(ExportDatasetsCommand._file_content(table))

    assert payload["partition_column"] == "dt_epoch"
    assert payload["partition_mapped_column"] == "event_time"
    keys = list(payload)
    assert keys.index("partition_column") + 1 == keys.index("partition_mapped_column")
    assert keys.index("folders") < keys.index("partition_column") < keys.index("uuid")
    columns = {column["column_name"]: column for column in payload["columns"]}
    assert columns["event_time"]["partition_value_transform"] == (
        "unix_timestamp(:value)"
    )
    assert columns["event_time"]["partition_transform_is_monotonic"] is True
    assert "partition_value_transform" not in columns["dt_epoch"]
    assert "partition_transform_is_monotonic" not in columns["dt_epoch"]


@pytest.mark.parametrize("force_ctas_schema", ["ctas_schema", None])
@pytest.mark.parametrize("asset", ["dataset", "saved_query"])
def test_related_database_export_force_ctas_schema(
    mocker: MockerFixture,
    session: Session,
    asset: str,
    force_ctas_schema: str | None,
) -> None:
    """
    The database file bundled with a dataset (and so chart and dashboard) or
    saved query export leaves ``force_ctas_schema`` out when it is unset, so
    older versions can import the bundle, and carries it through an import when
    it is set.
    """
    from superset import security_manager
    from superset.commands.database.importers.v1.utils import import_database
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.commands.query.export import ExportSavedQueriesCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.databases.schemas import ImportV1DatabaseSchema
    from superset.models.core import Database
    from superset.models.sql_lab import SavedQuery

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(
        database_name="ctas_db",
        sqlalchemy_uri="sqlite://",
        allow_ctas=True,
        force_ctas_schema=force_ctas_schema,
    )
    db.session.add(database)
    db.session.flush()

    if asset == "dataset":
        table = SqlaTable(table_name="my_table", database=database)
        db.session.add(table)
        db.session.flush()
        files = dict(ExportDatasetsCommand._export(table))  # pylint: disable=protected-access
    else:
        query = SavedQuery(label="my_query", sql="SELECT 1", database=database)
        db.session.add(query)
        db.session.flush()
        files = dict(ExportSavedQueriesCommand._export(query))  # pylint: disable=protected-access

    exported = yaml.safe_load(files[f"databases/ctas_db_{database.id}.yaml"]())
    if force_ctas_schema is None:
        assert "force_ctas_schema" not in exported
    else:
        assert exported["force_ctas_schema"] == force_ctas_schema

    config = ImportV1DatabaseSchema().load(exported)
    db.session.delete(database)
    db.session.flush()

    imported = import_database(config)
    assert imported.force_ctas_schema == force_ctas_schema


def test_export_database_same_table_name_in_two_schemas(
    session: Session, mocker: MockerFixture
) -> None:
    """Same-named datasets in different schemas must both be exported."""
    from superset.commands.database.export import ExportDatabasesCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(database_name="warehouse", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    for schema in ("public", "archive"):
        db.session.add(SqlaTable(table_name="orders", schema=schema, database=database))
    db.session.flush()

    mocker.patch.object(
        ExportDatabasesCommand.dao, "find_by_ids", return_value=[database]
    )
    files = dict(ExportDatabasesCommand([database.id]).run())
    dataset_files = [name for name in files if name.startswith("datasets/")]
    assert len(dataset_files) == 2


def test_export_slug_colliding_database_names(
    session: Session, mocker: MockerFixture
) -> None:
    """Databases whose names slugify alike must both be exported."""
    from superset.commands.database.export import ExportDatabasesCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    databases = [
        Database(database_name=name, sqlalchemy_uri="sqlite://")
        for name in ("Prod EU", "Prod_EU")
    ]
    db.session.add_all(databases)
    db.session.flush()

    mocker.patch.object(
        ExportDatabasesCommand.dao, "find_by_ids", return_value=databases
    )
    files = dict(ExportDatabasesCommand([database.id for database in databases]).run())
    database_files = [name for name in files if name.startswith("databases/")]
    assert len(database_files) == 2


def test_export_database_round_trips_dataset_json_fields(
    session: Session, mocker: MockerFixture
) -> None:
    """
    Datasets inside a database export bundle must parse JSON fields so
    round-trip import via ``ImportDatabasesCommand`` succeeds.
    """
    from superset import security_manager
    from superset.commands.database.export import ExportDatabasesCommand
    from superset.commands.database.importers.v1 import ImportDatabasesCommand
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    mocker.patch.object(security_manager, "can_access", return_value=True)
    mocker.patch("superset.commands.database.importers.v1.utils.add_permissions")

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="analytics_db",
        sqlalchemy_uri="sqlite://",
        cache_timeout=300,
    )
    db.session.add(database)
    db.session.flush()

    orders = SqlaTable(
        table_name="orders",
        database=database,
        params=json.dumps({"remote_id": 42}),
        template_params=json.dumps({"env": "prod"}),
        extra=json.dumps({"certification": {"certified_by": "Data Team"}}),
        columns=[
            TableColumn(
                column_name="order_id",
                type="INTEGER",
                extra=json.dumps({"warning_markdown": "Internal key"}),
            )
        ],
        metrics=[
            SqlMetric(
                metric_name="cnt",
                expression="COUNT(*)",
                extra=json.dumps({"warning_markdown": "Approximate"}),
            )
        ],
    )
    events = SqlaTable(
        table_name="events",
        database=database,
        params=json.dumps({}),
        template_params="",
        extra=json.dumps({"description": "raw"}),
        columns=[
            TableColumn(
                column_name="event_time",
                is_dttm=True,
                partition_value_transform="unix_timestamp(:value)",
                partition_transform_is_monotonic=True,
            ),
            TableColumn(column_name="dt_epoch"),
        ],
        partition_column="dt_epoch",
        partition_mapped_column="event_time",
    )
    db.session.add_all([orders, events])
    db.session.flush()

    mocker.patch.object(
        ExportDatabasesCommand.dao, "find_by_ids", return_value=[database]
    )
    exported_contents = {
        path: content_fn()
        for path, content_fn in ExportDatabasesCommand([int(database.id)]).run()
    }

    database_paths = [
        path for path in exported_contents if path.startswith("databases/")
    ]
    dataset_paths = [path for path in exported_contents if path.startswith("datasets/")]
    assert len(database_paths) == 1
    assert len(dataset_paths) == 2

    payloads_by_table = {
        payload["table_name"]: payload
        for payload in (yaml.safe_load(exported_contents[p]) for p in dataset_paths)
    }
    orders_payload = payloads_by_table["orders"]
    assert orders_payload["database_uuid"] == str(database.uuid)
    assert orders_payload["params"] == {"remote_id": 42}
    assert orders_payload["template_params"] == {"env": "prod"}
    assert orders_payload["extra"] == {"certification": {"certified_by": "Data Team"}}
    assert orders_payload["columns"][0]["extra"] == {"warning_markdown": "Internal key"}
    assert orders_payload["metrics"][0]["extra"] == {"warning_markdown": "Approximate"}
    assert orders_payload["cache_timeout"] == 300
    assert "partition_column" not in orders_payload
    assert "partition_mapped_column" not in orders_payload
    assert "partition_value_transform" not in orders_payload["columns"][0]
    assert "partition_transform_is_monotonic" not in orders_payload["columns"][0]

    events_payload = payloads_by_table["events"]
    assert events_payload["params"] == {}
    assert events_payload["partition_column"] == "dt_epoch"
    assert events_payload["partition_mapped_column"] == "event_time"

    db.session.delete(orders)
    db.session.delete(events)
    db.session.delete(database)
    db.session.flush()

    ImportDatabasesCommand(exported_contents, overwrite=True).run()

    imported_orders = db.session.query(SqlaTable).filter_by(table_name="orders").one()
    assert imported_orders.cache_timeout == 300
    assert json.loads(imported_orders.params) == {"remote_id": 42}
    assert json.loads(imported_orders.template_params) == {"env": "prod"}
    assert json.loads(imported_orders.extra) == {
        "certification": {"certified_by": "Data Team"}
    }
    assert json.loads(imported_orders.columns[0].extra) == {
        "warning_markdown": "Internal key"
    }
    assert json.loads(imported_orders.metrics[0].extra) == {
        "warning_markdown": "Approximate"
    }
    imported_events = db.session.query(SqlaTable).filter_by(table_name="events").one()
    assert json.loads(imported_events.params) == {}
    assert imported_events.template_params is None
    assert imported_events.partition_column == "dt_epoch"
    assert imported_events.partition_mapped_column == "event_time"


def test_export_database_dataset_entries_match_export_datasets_command(
    session: Session,
) -> None:
    """
    Database export must emit the exact same path and YAML payload for each
    dataset as ``ExportDatasetsCommand``.
    """
    from superset.commands.database.export import ExportDatabasesCommand
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    database = Database(
        database_name="warehouse",
        sqlalchemy_uri="sqlite://",
        cache_timeout=600,
    )
    db.session.add(database)
    db.session.flush()

    metric_uuid = UUID("00000000-0000-0000-0000-0000000000a1")
    column_uuid = UUID("00000000-0000-0000-0000-0000000000a2")
    dataset = SqlaTable(
        table_name="events",
        database=database,
        params=json.dumps({"remote_id": 7}),
        template_params=json.dumps({"schema": "prod"}),
        extra=json.dumps({"description": "raw"}),
        folders=[
            {
                "uuid": "00000000-0000-0000-0000-0000000000a0",
                "type": "folder",
                "name": "Core",
                "children": [{"uuid": str(column_uuid), "type": "column"}],
            }
        ],
        columns=[
            TableColumn(
                column_name="ds",
                is_dttm=True,
                extra=json.dumps({"certified_by": "Analytics"}),
                uuid=column_uuid,
            )
        ],
        metrics=[
            SqlMetric(
                metric_name="cnt",
                expression="COUNT(*)",
                extra=json.dumps({"warning_markdown": "Sampled"}),
                uuid=metric_uuid,
            )
        ],
    )
    db.session.add(dataset)
    db.session.flush()

    db_dataset_entries = {
        path: content_fn()
        for path, content_fn in ExportDatabasesCommand._export(database)  # pylint: disable=protected-access
        if path.startswith("datasets/")
    }
    direct_dataset_entries = {
        path: content_fn()
        for path, content_fn in ExportDatasetsCommand._export(  # pylint: disable=protected-access
            dataset, export_related=False
        )
    }
    assert len(db_dataset_entries) == 1
    assert db_dataset_entries == direct_dataset_entries
    assert [
        path
        for path, _ in ExportDatabasesCommand._export(  # pylint: disable=protected-access
            database, export_related=False
        )
    ] == [ExportDatabasesCommand._file_name(database)]  # pylint: disable=protected-access
