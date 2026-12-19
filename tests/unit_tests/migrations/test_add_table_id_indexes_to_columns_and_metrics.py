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
"""Tests for the table_columns / sql_metrics table_id index migration."""

from importlib import import_module
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from pytest_mock import MockerFixture
from sqlalchemy import Column, create_engine, inspect, Integer, MetaData, Table
from sqlalchemy.dialects.mysql.base import MySQLDialect
from sqlalchemy.engine import Engine

from superset.connectors.sqla.models import SqlMetric, TableColumn

migration: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-12-17_00-00_5cbb7533c185_add_table_id_indexes_to_columns_and_metrics"
)

CREATE = "CREATE INDEX {how}IF NOT EXISTS {index} ON {table} (table_id)"
DROP = "DROP INDEX {how}IF EXISTS {index}"


def _statements(template: str, how: str) -> list[str]:
    return [
        template.format(how=how, index=index, table=table)
        for table, index in migration.INDEXES.items()
    ]


@pytest.fixture
def engine() -> Engine:
    """Create minimal pre-migration table_columns and sql_metrics tables."""
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    for table_name in migration.INDEXES:
        Table(
            table_name,
            metadata,
            Column("id", Integer, primary_key=True),
            Column("table_id", Integer),
        )
    metadata.create_all(engine)
    return engine


def _run(engine: Engine, *directions: str) -> dict[str, list[str]]:
    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            for direction in directions:
                getattr(migration, direction)()
    return {
        index["name"]: index["column_names"]
        for table_name in migration.INDEXES
        for index in inspect(engine).get_indexes(table_name)
    }


def _postgres(
    mocker: MockerFixture, *, as_sql: bool, invalid: list[int | None]
) -> tuple[MagicMock, MagicMock]:
    context = MagicMock()
    context.dialect.name = "postgresql"
    context.as_sql = as_sql
    mocker.patch.object(migration.op, "get_context", return_value=context)
    get_bind = mocker.patch.object(migration.op, "get_bind")
    get_bind.return_value.scalar.side_effect = invalid
    return context, mocker.patch.object(migration.op, "execute")


def test_upgrade_creates_table_id_indexes(engine: Engine) -> None:
    indexes = _run(engine, "upgrade")

    assert indexes["ix_table_columns_table_id"] == ["table_id"]
    assert indexes["ix_sql_metrics_table_id"] == ["table_id"]


def test_downgrade_drops_table_id_indexes(engine: Engine) -> None:
    indexes = _run(engine, "upgrade", "downgrade")

    assert not set(migration.INDEXES.values()) & set(indexes)


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_mysql_skips_index_ddl(mocker: MockerFixture, direction: str) -> None:
    bind = MagicMock()
    bind.dialect = MySQLDialect()
    mocker.patch("superset.migrations.shared.utils.op.get_bind", return_value=bind)
    create = mocker.patch.object(migration, "create_index")
    drop = mocker.patch.object(migration, "drop_index")
    execute = mocker.patch.object(migration.op, "execute")

    getattr(migration, direction)()

    create.assert_not_called()
    drop.assert_not_called()
    execute.assert_not_called()


@pytest.mark.parametrize(
    "direction,template", [("upgrade", CREATE), ("downgrade", DROP)]
)
@pytest.mark.parametrize("as_sql,how", [(False, "CONCURRENTLY "), (True, "")])
def test_postgres_index_ddl(
    mocker: MockerFixture, direction: str, template: str, as_sql: bool, how: str
) -> None:
    # Online builds run CONCURRENTLY in autocommit; offline SQL can't.
    context, execute = _postgres(mocker, as_sql=as_sql, invalid=[None, None])

    getattr(migration, direction)()

    assert context.autocommit_block.call_count == (0 if as_sql else 2)
    assert execute.call_args_list == [
        mocker.call(stmt) for stmt in _statements(template, how)
    ]


def test_postgres_rebuilds_invalid_index(mocker: MockerFixture) -> None:
    # Only the table_columns index was left INVALID by an interrupted build.
    _, execute = _postgres(mocker, as_sql=False, invalid=[1, None])

    migration.upgrade()

    assert execute.call_args_list == [
        mocker.call("DROP INDEX CONCURRENTLY IF EXISTS ix_table_columns_table_id"),
        mocker.call(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_table_columns_table_id "
            "ON table_columns (table_id)"
        ),
        mocker.call(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_sql_metrics_table_id "
            "ON sql_metrics (table_id)"
        ),
    ]


@pytest.mark.parametrize("model", [TableColumn, SqlMetric])
def test_model_declares_table_id_index(
    model: type[TableColumn] | type[SqlMetric],
) -> None:
    table = model.__table__
    indexes = {index.name: index for index in table.indexes}
    index = indexes[migration.INDEXES[table.name]]

    assert [column.name for column in index.columns] == ["table_id"]
