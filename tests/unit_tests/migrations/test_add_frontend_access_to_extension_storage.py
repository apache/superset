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
"""Tests for migration ``1f5e57f7e953_add_frontend_access_to_extension_storage``.

Rows written before the revision get ``none``, so they stay with the
extension's backend until it writes them again with a wider value.
"""

from __future__ import annotations

from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import (
    Column,
    create_engine,
    inspect,
    Integer,
    LargeBinary,
    MetaData,
    select,
    String,
    Table,
)
from sqlalchemy.engine import Engine

migration = import_module(
    "superset.migrations.versions."
    "2026-12-14_12-00_1f5e57f7e953_add_frontend_access_to_extension_storage"
)


@pytest.fixture
def engine() -> Engine:
    engine = create_engine("sqlite:///:memory:")
    md = MetaData()
    extension_storage = Table(
        "extension_storage",
        md,
        Column("id", Integer, primary_key=True),
        Column("extension_id", String(255), nullable=False),
        Column("user_fk", Integer, nullable=True),
        Column("key", String(255), nullable=False),
        Column("value", LargeBinary, nullable=False),
    )
    md.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            extension_storage.insert(),
            [
                {
                    "id": 1,
                    "extension_id": "acme.notes",
                    "user_fk": None,
                    "key": "a",
                    "value": b"1",
                },
                {
                    "id": 2,
                    "extension_id": "acme.notes",
                    "user_fk": 3,
                    "key": "b",
                    "value": b"2",
                },
            ],
        )
    return engine


def _columns(engine: Engine) -> set[str]:
    return {col["name"] for col in inspect(engine).get_columns("extension_storage")}


def _run(engine: Engine, fn) -> None:
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            fn()


def test_upgrade_defaults_existing_rows_to_none(engine: Engine) -> None:
    _run(engine, migration.upgrade)

    assert "frontend_access" in _columns(engine)
    table = Table("extension_storage", MetaData(), autoload_with=engine)
    with engine.connect() as conn:
        rows = conn.execute(
            select(table.c.user_fk, table.c.frontend_access).order_by(table.c.id)
        ).all()
    assert [tuple(row) for row in rows] == [(None, "none"), (3, "none")]


def test_upgrade_defaults_new_rows_to_none(engine: Engine) -> None:
    _run(engine, migration.upgrade)

    table = Table("extension_storage", MetaData(), autoload_with=engine)
    with engine.begin() as conn:
        conn.execute(
            table.insert(),
            {"id": 3, "extension_id": "acme.notes", "key": "c", "value": b"3"},
        )
        value = conn.execute(
            select(table.c.frontend_access).where(table.c.id == 3)
        ).scalar_one()
    assert value == "none"


def test_upgrade_is_idempotent(engine: Engine) -> None:
    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)

    assert "frontend_access" in _columns(engine)


def test_downgrade_drops_column_and_keeps_rows(engine: Engine) -> None:
    _run(engine, migration.upgrade)
    _run(engine, migration.downgrade)

    assert "frontend_access" not in _columns(engine)
    table = Table("extension_storage", MetaData(), autoload_with=engine)
    with engine.connect() as conn:
        rows = conn.execute(
            select(table.c.user_fk, table.c.key).order_by(table.c.id)
        ).all()
    assert [tuple(row) for row in rows] == [(None, "a"), (3, "b")]
