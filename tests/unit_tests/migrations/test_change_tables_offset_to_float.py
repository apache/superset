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
"""Tests for migration ``5a779852c303_change_tables_offset_to_float``.

Runs the migration's ``upgrade()`` and ``downgrade()`` against an in-memory
SQLite engine with a real Alembic ``Operations`` context. Both ``tables`` and
its Continuum shadow table ``tables_version`` must change type together.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import Engine

migration = import_module(
    "superset.migrations.versions.2026-12-07_12-00_5a779852c303_change_tables_offset_to_float"
)

TABLES = ["tables", "tables_version"]


@pytest.fixture
def engine() -> Engine:
    """In-memory SQLite seeded with minimal pre-migration tables and rows."""
    engine = sa.create_engine("sqlite:///:memory:")
    md = sa.MetaData()
    for table_name in TABLES:
        sa.Table(
            table_name,
            md,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("offset", sa.Integer, nullable=True),
        )
    md.create_all(engine)
    with engine.begin() as conn:
        for table_name in TABLES:
            conn.execute(
                sa.text(f'INSERT INTO {table_name} (id, "offset") VALUES (1, 3)')  # noqa: S608
            )
    return engine


def _run(engine: Engine, *steps: Callable[[], None]) -> None:
    """Run migration steps, in order, in one Alembic ``Operations`` context."""
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            for step in steps:
                step()


def _offset_type(engine: Engine, table_name: str) -> sa.types.TypeEngine:
    columns = sa.inspect(engine).get_columns(table_name)
    return next(col["type"] for col in columns if col["name"] == "offset")


@pytest.mark.parametrize("table_name", TABLES)
def test_upgrade_changes_offset_to_float(engine: Engine, table_name: str) -> None:
    assert isinstance(_offset_type(engine, table_name), sa.Integer)

    _run(engine, migration.upgrade)

    assert isinstance(_offset_type(engine, table_name), sa.Float)


@pytest.mark.parametrize("table_name", TABLES)
def test_upgrade_preserves_existing_offsets(engine: Engine, table_name: str) -> None:
    _run(engine, migration.upgrade)

    with engine.connect() as conn:
        value = conn.execute(
            sa.text(f'SELECT "offset" FROM {table_name} WHERE id = 1')  # noqa: S608
        ).scalar_one()
    assert value == 3


@pytest.mark.parametrize("table_name", TABLES)
def test_upgrade_stores_fractional_offsets(engine: Engine, table_name: str) -> None:
    _run(engine, migration.upgrade)

    with engine.begin() as conn:
        conn.execute(
            sa.text(f'UPDATE {table_name} SET "offset" = 3.5 WHERE id = 1')  # noqa: S608
        )
        value = conn.execute(
            sa.text(f'SELECT "offset" FROM {table_name} WHERE id = 1')  # noqa: S608
        ).scalar_one()
    assert value == 3.5


@pytest.mark.parametrize("table_name", TABLES)
def test_downgrade_changes_offset_back_to_integer(
    engine: Engine, table_name: str
) -> None:
    _run(engine, migration.upgrade, migration.downgrade)

    assert isinstance(_offset_type(engine, table_name), sa.Integer)


def test_upgrade_is_idempotent(engine: Engine) -> None:
    _run(engine, migration.upgrade, migration.upgrade)

    assert isinstance(_offset_type(engine, "tables"), sa.Float)


def test_upgrade_skips_missing_tables() -> None:
    """A database without the version table must not fail the migration."""
    engine = sa.create_engine("sqlite:///:memory:")
    md = sa.MetaData()
    sa.Table(
        "tables",
        md,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("offset", sa.Integer, nullable=True),
    )
    md.create_all(engine)

    _run(engine, migration.upgrade)

    assert isinstance(_offset_type(engine, "tables"), sa.Float)
