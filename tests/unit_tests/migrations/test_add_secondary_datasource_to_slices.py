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
"""Tests for the trusted secondary datasource columns migration."""

from __future__ import annotations

from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, create_engine, inspect, Integer, MetaData, String, Table
from sqlalchemy.engine import Engine

migration = import_module(
    "superset.migrations.versions."
    "2026-12-06_18-00_5c1e8a94d2f7_add_secondary_datasource_to_slices"
)

TABLE_NAME = migration.TABLE_NAME
VERSION_TABLE_NAME = migration.VERSION_TABLE_NAME
TABLE_NAMES = (TABLE_NAME, VERSION_TABLE_NAME)
SECONDARY_COLUMNS = {
    "secondary_datasource_id",
    "secondary_datasource_type",
}


@pytest.fixture
def engine() -> Engine:
    """Create minimal pre-migration live and version chart tables."""
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    for table_name in TABLE_NAMES:
        Table(
            table_name,
            metadata,
            Column("id", Integer, primary_key=True),
            Column("slice_name", String(250), nullable=False),
        )
    metadata.create_all(engine)
    return engine


def _columns(engine: Engine, table_name: str) -> dict[str, dict[str, object]]:
    return {
        str(column["name"]): column
        for column in inspect(engine).get_columns(table_name)
    }


def test_revision_chain() -> None:
    """The migration extends the head it was authored against."""
    assert migration.revision == "5c1e8a94d2f7"
    assert migration.down_revision == "e399e0f6519e"


@pytest.mark.parametrize("table_name", TABLE_NAMES)
def test_upgrade_adds_nullable_secondary_datasource_columns(
    engine: Engine, table_name: str
) -> None:
    """upgrade() adds the trusted reference without changing existing rows."""
    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()

    columns = _columns(engine, table_name)
    assert SECONDARY_COLUMNS <= columns.keys()
    assert columns["secondary_datasource_id"]["nullable"] is True
    assert isinstance(columns["secondary_datasource_id"]["type"], Integer)
    assert columns["secondary_datasource_type"]["nullable"] is True
    secondary_type = columns["secondary_datasource_type"]["type"]
    assert isinstance(secondary_type, String)
    assert secondary_type.length == 200


@pytest.mark.parametrize("table_name", TABLE_NAMES)
def test_downgrade_removes_secondary_datasource_columns(
    engine: Engine, table_name: str
) -> None:
    """downgrade() restores the primary-only slices schema."""
    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()
            migration.downgrade()

    assert SECONDARY_COLUMNS.isdisjoint(_columns(engine, table_name))


def test_upgrade_and_downgrade_are_idempotent(engine: Engine) -> None:
    """Shared migration helpers safely skip existing or absent columns."""
    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()
            migration.upgrade()
            migration.downgrade()
            migration.downgrade()

    for table_name in TABLE_NAMES:
        assert SECONDARY_COLUMNS.isdisjoint(_columns(engine, table_name))
