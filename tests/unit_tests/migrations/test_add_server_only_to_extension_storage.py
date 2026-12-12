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
"""Exercise the extension_storage server_only column migration."""

from importlib import import_module
from types import ModuleType

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import Engine

migration: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-12-12_12-00_7c3e9a1f2b64_add_server_only_to_extension_storage"
)


def test_upgrade_defaults_existing_rows_to_false_and_downgrade_keeps_rows() -> None:
    """Upgrade adds a non-null column that is false for existing rows;
    downgrade drops it and keeps the rows."""
    engine: Engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE extension_storage (id INTEGER PRIMARY KEY, key VARCHAR(255))"
        )
        connection.exec_driver_sql("INSERT INTO extension_storage VALUES (1, 'k')")
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
        columns = {
            column["name"]: column
            for column in sa.inspect(connection).get_columns("extension_storage")
        }
        assert columns["server_only"]["nullable"] is False
        assert connection.execute(
            sa.text("SELECT server_only FROM extension_storage")
        ).scalars().all() == [False]

        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
        assert "server_only" not in {
            column["name"]
            for column in sa.inspect(connection).get_columns("extension_storage")
        }
        assert connection.execute(
            sa.text("SELECT key FROM extension_storage")
        ).scalars().all() == ["k"]
    engine.dispose()
