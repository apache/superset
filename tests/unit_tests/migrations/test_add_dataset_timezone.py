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
"""The migration adds ``timezone`` to datasets and to their version history."""

from importlib import import_module
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import (
    Column,
    create_engine,
    inspect,
    Integer,
    MetaData,
    String,
    Table,
    Text,
)
from sqlalchemy.engine import Engine

from superset.utils import json

migration = import_module(
    "superset.migrations.versions.2026-12-18_00-00_b4e7a1c92d30_add_dataset_timezone"
)


@pytest.fixture
def engine() -> Engine:
    """``tables`` and ``tables_version`` as they are before the migration."""
    engine = create_engine("sqlite://")
    metadata = MetaData()
    for table in migration.TABLES:
        Table(
            table,
            metadata,
            Column("id", Integer, primary_key=True),
            Column("extra", Text),
        )
    metadata.create_all(engine)
    return engine


def _run(engine: Engine, step: str) -> None:
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, step)()


def _columns(engine: Engine) -> list[set[str]]:
    return [
        {column["name"] for column in inspect(engine).get_columns(table)}
        for table in ("tables", "tables_version")
    ]


def test_upgrade_and_downgrade(engine: Engine) -> None:
    _run(engine, "upgrade")
    assert _columns(engine) == [{"id", "extra", "timezone"}] * 2
    _run(engine, "downgrade")
    assert _columns(engine) == [{"id", "extra"}] * 2


@pytest.mark.parametrize(
    ("zone", "extra", "expected"),
    [
        ("Asia/Tokyo", None, {"timezone": "Asia/Tokyo"}),
        ("Asia/Tokyo", "", {"timezone": "Asia/Tokyo"}),
        ("Asia/Tokyo", "null", {"timezone": "Asia/Tokyo"}),
        ("Asia/Tokyo", '{"a": 1}', {"a": 1, "timezone": "Asia/Tokyo"}),
        ("Asia/Tokyo", '{"timezone": "UTC"}', {"timezone": "Asia/Tokyo"}),
        (None, '{"timezone": "UTC"}', {"timezone": "UTC"}),
        # An empty zone is a choice of no zone, also over an older one.
        ("", None, {"timezone": ""}),
        ("", '{"a": 1}', {"a": 1, "timezone": ""}),
        ("", '{"timezone": "UTC"}', {"timezone": ""}),
        # Nowhere to keep the zone: the downgrade still finishes.
        ("Asia/Tokyo", "[1]", [1]),
        ("Asia/Tokyo", "not json", "not json"),
    ],
)
def test_a_downgrade_keeps_the_zone_in_extra(
    engine: Engine, zone: str | None, extra: str | None, expected: Any
) -> None:
    _run(engine, "upgrade")
    tables = Table(
        "tables",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("extra", Text),
        Column("timezone", String(255)),
    )
    with engine.begin() as connection:
        connection.execute(tables.insert().values(id=1, timezone=zone, extra=extra))
    _run(engine, "downgrade")
    with engine.connect() as connection:
        stored = connection.exec_driver_sql("SELECT extra FROM tables").scalar_one()
    assert (stored if expected == "not json" else json.loads(stored)) == expected
