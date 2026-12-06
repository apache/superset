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
"""Exercise the semantic_views soft-delete column migration."""

from datetime import datetime
from importlib import import_module
from types import ModuleType

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import Engine

migration: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-11-30_14-00_e399e0f6519e_add_deleted_at_to_semantic_views"
)


def _engine_with_views() -> Engine:
    """Create SQLite with a minimal semantic_views table and one row."""
    engine: Engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE semantic_views (id INTEGER PRIMARY KEY, name VARCHAR(250))"
        )
        connection.exec_driver_sql("INSERT INTO semantic_views VALUES (1, 'View')")
    return engine


def test_upgrade_adds_indexed_deleted_at_and_downgrade_keeps_rows() -> None:
    """Upgrade adds a nullable indexed column; downgrade drops it and keeps rows."""
    engine: Engine = _engine_with_views()
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
        inspector: sa.engine.reflection.Inspector = sa.inspect(connection)
        columns: dict[str, dict[str, object]] = {
            column["name"]: column for column in inspector.get_columns("semantic_views")
        }
        assert columns["deleted_at"]["nullable"] is True
        assert {index["name"] for index in inspector.get_indexes("semantic_views")} == {
            "ix_semantic_views_deleted_at"
        }
        connection.execute(
            sa.text("UPDATE semantic_views SET deleted_at = :at"),
            {"at": datetime(2026, 1, 1)},
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
        assert "deleted_at" not in {
            column["name"]
            for column in sa.inspect(connection).get_columns("semantic_views")
        }
        assert connection.execute(
            sa.text("SELECT name FROM semantic_views")
        ).scalars().all() == ["View"]
    engine.dispose()
