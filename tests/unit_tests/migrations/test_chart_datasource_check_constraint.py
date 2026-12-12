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
"""Exercise the migrations that redefine ``slices.ck_chart_datasource``.

Metadata databases first created on MySQL before 8.0.16 never got the check
constraint, so both migrations must cope with it being absent.
"""

from collections.abc import Iterator
from importlib import import_module
from types import ModuleType
from typing import Optional

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import Connection, Engine

add_semantic_layers: ModuleType = import_module(
    "superset.migrations.versions."
    "2025-11-04_11-26_33d7e0e21daa_add_semantic_layers_and_views"
)
allow_saved_query: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-10-13_00-00_dfa683969f48_allow_saved_query_chart_datasource"
)

UPGRADES = [
    pytest.param(
        add_semantic_layers,
        "datasource_type in ('table', 'semantic_view')",
        id="33d7e0e21daa",
    ),
    pytest.param(
        allow_saved_query,
        "datasource_type in ('table', 'semantic_view', 'saved_query')",
        id="dfa683969f48",
    ),
]

DOWNGRADES = [
    pytest.param(
        add_semantic_layers,
        "datasource_type in ('table')",
        id="33d7e0e21daa",
    ),
    pytest.param(
        allow_saved_query,
        "datasource_type in ('table', 'semantic_view')",
        id="dfa683969f48",
    ),
]


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Give each test its own in-memory SQLite database."""
    sqlite: Engine = sa.create_engine("sqlite://")
    yield sqlite
    sqlite.dispose()


def _create_slices(connection: Connection, with_constraint: bool) -> None:
    """Create a minimal slices table, with or without ``ck_chart_datasource``."""
    connection.exec_driver_sql("CREATE TABLE ab_user (id INTEGER PRIMARY KEY)")
    constraint = (
        ", CONSTRAINT ck_chart_datasource CHECK (datasource_type in ('table'))"
        if with_constraint
        else ""
    )
    connection.exec_driver_sql(
        "CREATE TABLE slices ("
        "id INTEGER NOT NULL PRIMARY KEY, datasource_type VARCHAR(200)"
        f"{constraint})"
    )


def _chart_datasource_check(connection: Connection) -> Optional[str]:
    """Return the SQL text of ``ck_chart_datasource``, if it exists."""
    for check in sa.inspect(connection).get_check_constraints("slices"):
        if check["name"] == "ck_chart_datasource":
            return check["sqltext"]
    return None


@pytest.mark.parametrize("with_constraint", [True, False])
@pytest.mark.parametrize("migration,expected", UPGRADES)
def test_upgrade_recreates_check_constraint(
    engine: Engine,
    migration: ModuleType,
    expected: str,
    with_constraint: bool,
) -> None:
    """Upgrade leaves the widened constraint whether or not it existed before."""
    with engine.begin() as connection:
        _create_slices(connection, with_constraint)
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        assert _chart_datasource_check(connection) == expected


@pytest.mark.parametrize("with_constraint", [True, False])
@pytest.mark.parametrize("migration,expected", DOWNGRADES)
def test_downgrade_recreates_check_constraint(
    engine: Engine,
    migration: ModuleType,
    expected: str,
    with_constraint: bool,
) -> None:
    """Downgrade restores the narrower constraint whether or not it existed."""
    with engine.begin() as connection:
        _create_slices(connection, with_constraint)
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
        assert _chart_datasource_check(connection) == expected
