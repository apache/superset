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
"""Tests for migration ``2b6281b2a760_add_unique_constraint_to_favstar``.

Runs ``upgrade()`` and ``downgrade()`` against an in-memory SQLite engine
seeded with duplicate favorites, which nothing prevented before the
constraint existed.
"""

from __future__ import annotations

from datetime import datetime
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import (
    Column,
    create_engine,
    DateTime,
    ForeignKey,
    inspect,
    Integer,
    MetaData,
    select,
    String,
    Table,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

migration = import_module(
    "superset.migrations.versions."
    "2026-12-16_12-00_2b6281b2a760_add_unique_constraint_to_favstar"
)

TABLE_NAME: str = migration.TABLE_NAME
CONSTRAINT_NAME: str = migration.CONSTRAINT_NAME

Row = tuple[int, int | None, str | None, int | None]

SEED: list[Row] = [
    # Chart 10 favorited three times by user 1: only id 1 is kept.
    (1, 1, "slice", 10),
    (2, 1, "slice", 10),
    (3, 1, "slice", 10),
    # Same object id, but a dashboard: not a duplicate of the rows above.
    (4, 1, "Dashboard", 10),
    # Same chart, another user: not a duplicate.
    (5, 2, "slice", 10),
    # Dashboard 20 favorited twice by user 2, seeded out of id order: the
    # lowest id (6) is kept, not the first row inserted.
    (7, 2, "Dashboard", 20),
    (6, 2, "Dashboard", 20),
    # Rows with a NULL key column cannot violate the constraint and are kept.
    (8, None, "slice", 30),
    (9, None, "slice", 30),
]


@pytest.fixture
def engine() -> Engine:
    """In-memory SQLite with the pre-migration favstar schema and duplicates."""
    engine = create_engine("sqlite:///:memory:")
    md = MetaData()
    Table("ab_user", md, Column("id", Integer, primary_key=True))
    table = Table(
        TABLE_NAME,
        md,
        Column("id", Integer, primary_key=True),
        Column("user_id", Integer, ForeignKey("ab_user.id"), nullable=True),
        Column("class_name", String(50), nullable=True),
        Column("obj_id", Integer, nullable=True),
        Column("dttm", DateTime, nullable=True),
    )
    md.create_all(engine)

    with engine.begin() as conn:
        conn.execute(
            table.insert(),
            [
                {
                    "id": id_,
                    "user_id": user_id,
                    "class_name": class_name,
                    "obj_id": obj_id,
                    "dttm": datetime(2026, 1, 1),
                }
                for id_, user_id, class_name, obj_id in SEED
            ],
        )

    return engine


def _run(engine: Engine, *steps: str) -> None:
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            for step in steps:
                getattr(migration, step)()


def _rows(engine: Engine) -> list[Row]:
    with engine.begin() as conn:
        table = Table(TABLE_NAME, MetaData(), autoload_with=conn)
        return sorted(
            (r.id, r.user_id, r.class_name, r.obj_id)
            for r in conn.execute(select(table)).fetchall()
        )


def _unique_constraints(engine: Engine) -> list[tuple[str | None, list[str]]]:
    return [
        (uc["name"], uc["column_names"])
        for uc in inspect(engine).get_unique_constraints(TABLE_NAME)
    ]


def _insert(
    engine: Engine, id_: int, user_id: int, class_name: str, obj_id: int
) -> None:
    table = Table(TABLE_NAME, MetaData(), autoload_with=engine)
    with engine.begin() as conn:
        conn.execute(
            table.insert().values(
                id=id_, user_id=user_id, class_name=class_name, obj_id=obj_id
            )
        )


KEPT: list[Row] = [
    (1, 1, "slice", 10),
    (4, 1, "Dashboard", 10),
    (5, 2, "slice", 10),
    (6, 2, "Dashboard", 20),
    (8, None, "slice", 30),
    (9, None, "slice", 30),
]


def test_upgrade_deletes_duplicates_keeping_lowest_id(engine: Engine) -> None:
    """Only the lowest-id row survives per (user_id, class_name, obj_id);
    distinct favorites and rows with a NULL key column are untouched.
    """
    _run(engine, "upgrade")

    assert _rows(engine) == KEPT


def test_upgrade_adds_the_unique_constraint(engine: Engine) -> None:
    _run(engine, "upgrade")

    assert _unique_constraints(engine) == [
        (CONSTRAINT_NAME, ["user_id", "class_name", "obj_id"])
    ]
    with pytest.raises(IntegrityError):
        _insert(engine, 99, 1, "slice", 10)


def test_upgrade_keeps_the_user_id_foreign_key(engine: Engine) -> None:
    """The SQLite table rebuild must not lose the foreign key."""
    _run(engine, "upgrade")

    assert [
        (fk["constrained_columns"], fk["referred_table"])
        for fk in inspect(engine).get_foreign_keys(TABLE_NAME)
    ] == [(["user_id"], "ab_user")]


def test_upgrade_is_idempotent(engine: Engine) -> None:
    """A second run skips instead of failing on the existing constraint."""
    _run(engine, "upgrade", "upgrade")

    assert _rows(engine) == KEPT
    assert len(_unique_constraints(engine)) == 1


def test_downgrade_drops_the_constraint(engine: Engine) -> None:
    """downgrade() drops the constraint; deleted duplicates stay deleted."""
    _run(engine, "upgrade", "downgrade")

    assert _unique_constraints(engine) == []
    assert _rows(engine) == KEPT

    _insert(engine, 99, 1, "slice", 10)
    assert (99, 1, "slice", 10) in _rows(engine)


def test_downgrade_without_constraint_is_a_noop(engine: Engine) -> None:
    _run(engine, "downgrade")

    assert _rows(engine) == sorted(SEED)
