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

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch

import pytest
from flask.ctx import AppContext
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

from superset import db, security_manager
from superset.commands.database.exceptions import (
    DatabaseNotFoundError,
    DatabaseSchemaUploadNotAllowed,
    DatabaseUploadFailed,
    DatabaseUploadNotSupported,
)
from superset.commands.database.uploaders.base import UploadCommand
from superset.commands.database.uploaders.csv_reader import CSVReader
from superset.connectors.sqla.models import SqlaTable
from superset.db_engine_specs.mysql import MySQLEngineSpec
from superset.models.core import Database
from superset.sql.parse import Table
from superset.utils import json
from superset.utils.core import override_user
from superset.utils.database import get_or_create_db
from tests.integration_tests.base_tests import user_is_editor
from tests.integration_tests.conftest import only_mysql, only_postgresql
from tests.integration_tests.test_app import app
from tests.unit_tests.fixtures.common import create_csv_file

CSV_UPLOAD_DATABASE = "csv_explore_db"
CSV_UPLOAD_TABLE = "csv_upload"
CSV_UPLOAD_TABLE_W_SCHEMA = "csv_upload_w_schema"


CSV_FILE_1 = [
    ["Name", "Age", "City", "Birth"],
    ["name1", "30", "city1", "1-1-1980"],
    ["name2", "29", "city2", "1-1-1981"],
    ["name3", "28", "city3", "1-1-1982"],
]

CSV_FILE_WITH_NULLS = [
    ["Name", "Age", "City", "Birth"],
    ["name1", "N/A", "city1", "1-1-1980"],
    ["name2", "29", "None", "1-1-1981"],
    ["name3", "28", "city3", "1-1-1982"],
]


def _setup_csv_upload(allowed_schemas: list[str] | None = None):
    # Use main database URI for schema-related tests (PostgreSQL-specific)
    # Use examples URI for general upload tests
    if allowed_schemas:
        db_uri = app.config["SQLALCHEMY_DATABASE_URI"]
    else:
        db_uri = app.config["SQLALCHEMY_EXAMPLES_URI"]

    upload_db = get_or_create_db(CSV_UPLOAD_DATABASE, db_uri)
    upload_db.allow_file_upload = True
    extra = upload_db.get_extra()
    allowed_schemas = allowed_schemas or []
    extra["schemas_allowed_for_file_upload"] = allowed_schemas
    upload_db.extra = json.dumps(extra)

    db.session.commit()

    yield

    upload_db = get_upload_db()
    with upload_db.get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {CSV_UPLOAD_TABLE}"))
            conn.execute(text(f"DROP TABLE IF EXISTS {CSV_UPLOAD_TABLE_W_SCHEMA}"))
    db.session.delete(upload_db)
    db.session.commit()


def get_upload_db():
    return db.session.query(Database).filter_by(database_name=CSV_UPLOAD_DATABASE).one()


@pytest.fixture
def setup_csv_upload_with_context(app_context: AppContext):
    yield from _setup_csv_upload()


@pytest.fixture
def setup_csv_upload_with_context_schema(app_context: AppContext):
    yield from _setup_csv_upload(["public"])


@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_with_nulls():
    admin_user = security_manager.find_user(username="admin")
    upload_database = get_upload_db()

    with override_user(admin_user):
        UploadCommand(
            upload_database.id,
            CSV_UPLOAD_TABLE,
            create_csv_file(CSV_FILE_WITH_NULLS),
            None,
            CSVReader({"null_values": ["N/A", "None"]}),
        ).run()
    with upload_database.get_sqla_engine() as engine:
        with engine.connect() as conn:
            data = conn.execute(text(f"SELECT * from {CSV_UPLOAD_TABLE}")).fetchall()  # noqa: S608
            assert data == [
                ("name1", None, "city1", "1-1-1980"),
                ("name2", 29, None, "1-1-1981"),
                ("name3", 28, "city3", "1-1-1982"),
            ]


@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_dataset():
    admin_user = security_manager.find_user(username="admin")
    upload_database = get_upload_db()

    with override_user(admin_user):
        UploadCommand(
            upload_database.id,
            CSV_UPLOAD_TABLE,
            create_csv_file(),
            None,
            CSVReader({}),
        ).run()
    dataset = (
        db.session.query(SqlaTable)
        .filter_by(database_id=upload_database.id, table_name=CSV_UPLOAD_TABLE)
        .one_or_none()
    )
    assert dataset is not None
    assert user_is_editor(security_manager.find_user("admin"), dataset)


@only_postgresql
@pytest.mark.usefixtures("setup_csv_upload_with_context_schema")
def test_csv_upload_dataset_catalog():
    admin_user = security_manager.find_user(username="admin")
    upload_database = get_upload_db()

    with override_user(admin_user):
        UploadCommand(
            upload_database.id,
            CSV_UPLOAD_TABLE_W_SCHEMA,
            create_csv_file(CSV_FILE_1),
            "public",
            CSVReader({}),
        ).run()

    dataset = (
        db.session.query(SqlaTable)
        .filter_by(
            database_id=upload_database.id,
            table_name=CSV_UPLOAD_TABLE_W_SCHEMA,
        )
        .one()
    )
    catalog = upload_database.get_default_catalog()
    assert dataset.catalog == catalog
    assert dataset.schema_perm == (
        f"[{upload_database.database_name}].[{catalog}].[public]"
    )


@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_with_index():
    admin_user = security_manager.find_user(username="admin")
    upload_database = get_upload_db()

    with override_user(admin_user):
        UploadCommand(
            upload_database.id,
            CSV_UPLOAD_TABLE,
            create_csv_file(CSV_FILE_1),
            None,
            CSVReader({"dataframe_index": True, "index_label": "id"}),
        ).run()
    with upload_database.get_sqla_engine() as engine:
        with engine.connect() as conn:
            data = conn.execute(text(f"SELECT * from {CSV_UPLOAD_TABLE}")).fetchall()  # noqa: S608
            assert data == [
                (0, "name1", 30, "city1", "1-1-1980"),
                (1, "name2", 29, "city2", "1-1-1981"),
                (2, "name3", 28, "city3", "1-1-1982"),
            ]
            # assert column names
            assert [  # noqa: C416
                col
                for col in conn.execute(
                    text(f"SELECT * from {CSV_UPLOAD_TABLE}")  # noqa: S608
                ).keys()  # noqa: S608
            ] == [
                "id",
                "Name",
                "Age",
                "City",
                "Birth",
            ]


@only_postgresql
@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_database_not_found():
    admin_user = security_manager.find_user(username="admin")

    with override_user(admin_user):
        with pytest.raises(DatabaseNotFoundError):
            UploadCommand(
                1000,
                CSV_UPLOAD_TABLE,
                create_csv_file(CSV_FILE_1),
                None,
                CSVReader({}),
            ).run()


@only_postgresql
@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_database_not_supported():
    admin_user = security_manager.find_user(username="admin")
    upload_db: Database = get_upload_db()
    upload_db.db_engine_spec.supports_file_upload = False
    with override_user(admin_user):
        with pytest.raises(DatabaseUploadNotSupported):
            UploadCommand(
                upload_db.id,
                CSV_UPLOAD_TABLE,
                create_csv_file(CSV_FILE_1),
                None,
                CSVReader({}),
            ).run()
    upload_db.db_engine_spec.supports_file_upload = True


@only_postgresql
@pytest.mark.usefixtures("setup_csv_upload_with_context_schema")
def test_csv_upload_schema_not_allowed():
    admin_user = security_manager.find_user(username="admin")
    upload_db_id = get_upload_db().id
    with override_user(admin_user):
        # an unset schema resolves to the database's default ("public"),
        # which is allow-listed, so the upload succeeds (see #36305)
        UploadCommand(
            upload_db_id,
            CSV_UPLOAD_TABLE,
            create_csv_file(CSV_FILE_1),
            None,
            CSVReader({}),
        ).run()
        with pytest.raises(DatabaseSchemaUploadNotAllowed):
            UploadCommand(
                upload_db_id,
                CSV_UPLOAD_TABLE,
                create_csv_file(CSV_FILE_1),
                "schema1",
                CSVReader({}),
            ).run()
        UploadCommand(
            upload_db_id,
            CSV_UPLOAD_TABLE_W_SCHEMA,
            create_csv_file(CSV_FILE_1),
            "public",
            CSVReader({}),
        ).run()


def _get_tables() -> dict[str, list[tuple[Any, ...]]]:
    """Return the rows of the upload table and of any temporary table."""
    with get_upload_db().get_sqla_engine() as engine:
        with engine.connect() as conn:
            return {
                name: [
                    tuple(row)
                    for row in conn.execute(text(f"SELECT * FROM {name}"))  # noqa: S608
                ]
                for name in inspect(engine).get_table_names()
                if name == CSV_UPLOAD_TABLE or name.startswith("_superset_")
            }


def _upload(data: list[list[str]], already_exists: str) -> None:
    with override_user(security_manager.find_user(username="admin")):
        UploadCommand(
            get_upload_db().id,
            CSV_UPLOAD_TABLE,
            create_csv_file(data),
            None,
            CSVReader({"already_exists": already_exists}),
        ).run()


@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_replace():
    _upload(CSV_FILE_1, "fail")
    _upload([["Product", "Price"], ["pen", "2"]], "replace")

    assert _get_tables() == {CSV_UPLOAD_TABLE: [("pen", 2)]}
    dataset = db.session.query(SqlaTable).filter_by(table_name=CSV_UPLOAD_TABLE).one()
    assert {column.column_name for column in dataset.columns} == {"Product", "Price"}


@only_mysql
@pytest.mark.parametrize(
    "data",
    [
        [["id", "x" * 65], ["1", "a"]],
        [["Name", "name"], ["a", "b"]],
        [["id", "notes"], ["1", "x" * 70_000]],
    ],
    ids=["long column name", "same column name in another case", "long value"],
)
@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_failed_replace_keeps_table(data: list[list[str]]):
    _upload([["id", "amount"], ["1", "10"], ["2", "20"]], "fail")

    with pytest.raises(DatabaseUploadFailed):
        _upload(data, "replace")

    assert _get_tables() == {CSV_UPLOAD_TABLE: [(1, 10), (2, 20)]}


@only_mysql
@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_replace_table_with_foreign_key():
    """
    A table that a foreign key points at can't be replaced. It has to stay as it
    was, with the foreign key still pointing at it.
    """
    _upload([["id", "amount"], ["1", "10"]], "fail")
    child = f"{CSV_UPLOAD_TABLE}_child"
    with get_upload_db().get_sqla_engine() as engine:
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(f"ALTER TABLE {CSV_UPLOAD_TABLE} ADD PRIMARY KEY (id)")
                )
                conn.execute(
                    text(
                        f"CREATE TABLE {child} (id BIGINT, "
                        f"FOREIGN KEY (id) REFERENCES {CSV_UPLOAD_TABLE} (id))"
                    )
                )

            with pytest.raises(DatabaseUploadFailed):
                _upload([["id", "amount"], ["2", "20"]], "replace")

            assert _get_tables() == {CSV_UPLOAD_TABLE: [(1, 10)]}
            [foreign_key] = inspect(engine).get_foreign_keys(child)
            assert foreign_key["referred_table"] == CSV_UPLOAD_TABLE
        finally:
            with engine.begin() as conn:
                conn.execute(text(f"DROP TABLE IF EXISTS {child}"))


@only_mysql
@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_replace_view():
    """A view can't be replaced either, and has to stay as it was."""
    source = f"{CSV_UPLOAD_TABLE}_source"
    with get_upload_db().get_sqla_engine() as engine:
        try:
            with engine.begin() as conn:
                conn.execute(text(f"CREATE TABLE {source} (id BIGINT)"))
                conn.execute(text(f"INSERT INTO {source} VALUES (1)"))  # noqa: S608
                view = f"CREATE VIEW {CSV_UPLOAD_TABLE} AS SELECT * FROM {source}"  # noqa: S608
                conn.execute(text(view))

            with pytest.raises(DatabaseUploadFailed):
                _upload([["id"], ["2"]], "replace")

            with engine.connect() as conn:
                rows = conn.execute(text(f"SELECT id FROM {CSV_UPLOAD_TABLE}"))  # noqa: S608
                assert rows.scalars().all() == [1]
            assert _get_tables() == {}
        finally:
            with engine.begin() as conn:
                conn.execute(text(f"DROP VIEW IF EXISTS {CSV_UPLOAD_TABLE}"))
                conn.execute(text(f"DROP TABLE IF EXISTS {source}"))


@only_mysql
@pytest.mark.parametrize(
    "already_exists,expected", [("append", [(3,), (4,)]), ("replace", [(4,)])]
)
@pytest.mark.usefixtures("setup_csv_upload_with_context")
def test_csv_upload_replace_keeps_data_of_other_upload(
    already_exists: str, expected: list[tuple[int]]
):
    """
    Another upload can write to the new table before the old one is dropped. If that
    drop then fails, the data of the other upload must stay.
    """
    _upload([["id"], ["1"], ["2"]], "fail")
    drop_table = MySQLEngineSpec._drop_table
    old_tables: list[str] = []

    def _other_upload() -> None:
        with app.app_context():
            _upload([["id"], ["4"]], already_exists)

    def _drop(conn: Connection, table: Table) -> None:
        if table.table.startswith("_superset_old_") and not old_tables:
            old_tables.append(table.table)
            with ThreadPoolExecutor(max_workers=1) as executor:
                executor.submit(_other_upload).result()
            raise OperationalError("DROP TABLE", None, Exception(1205, "timeout"))
        drop_table(conn, table)

    try:
        with patch.object(MySQLEngineSpec, "_drop_table", side_effect=_drop):
            _upload([["id"], ["3"]], "replace")

        [old_table] = old_tables
        assert _get_tables() == {CSV_UPLOAD_TABLE: expected, old_table: [(1,), (2,)]}
    finally:
        with get_upload_db().get_sqla_engine() as engine, engine.begin() as conn:
            for old_table in old_tables:
                conn.execute(text(f"DROP TABLE IF EXISTS {old_table}"))
