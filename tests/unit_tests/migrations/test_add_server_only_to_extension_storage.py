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

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

create_table: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-07-07_12-00_e5f6a7b8c9d0_add_extension_storage_table"
)
add_frontend_access: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-12-14_12-00_1f5e57f7e953_add_frontend_access_to_extension_storage"
)
migration: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-12-18_12-00_7c3e9a1f2b64_add_server_only_to_extension_storage"
)


def _insert(connection: Connection, row_id: int, server_only: bool | None) -> None:
    """Insert a fully scoped row (no NULL scope column, so the unique
    constraint applies to it) under the key 'k'."""
    columns = "id, uuid, extension_id, user_fk, resource_type, resource_uuid, "
    columns += "key, value, value_size"
    values = f"{row_id}, x'{row_id:032x}', 'ext', 1, 'dashboard', 'u', 'k', x'00', 1"
    if server_only is not None:
        columns += ", server_only"
        values += f", {int(server_only)}"
    connection.exec_driver_sql(
        f"INSERT INTO extension_storage ({columns}) VALUES ({values})"  # noqa: S608
    )


def _unique_constraints(connection: Connection) -> list[set[str]]:
    return [
        set(uq["column_names"])
        for uq in sa.inspect(connection).get_unique_constraints("extension_storage")
        if uq["name"] == "uq_extension_storage_scoped_key"
    ]


def test_upgrade_scopes_key_by_server_only_and_downgrade_drops_those_rows() -> None:
    """Upgrade lets a server-only row and a regular row share a key, and
    still rejects a duplicate. Downgrade deletes the server-only rows and
    restores the original constraint."""
    scoped_key = {"extension_id", "user_fk", "resource_type", "resource_uuid", "key"}
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        # The batch table rebuild on SQLite reflects the user_fk target.
        connection.exec_driver_sql("CREATE TABLE ab_user (id INTEGER PRIMARY KEY)")
        with Operations.context(MigrationContext.configure(connection)):
            create_table.upgrade()
            add_frontend_access.upgrade()
        _insert(connection, 1, None)

        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
        assert _unique_constraints(connection) == [scoped_key | {"server_only"}]
        assert connection.execute(
            sa.text("SELECT server_only FROM extension_storage")
        ).scalars().all() == [False]

        # The batch rebuild keeps the column and its server default.
        frontend_access = next(
            column
            for column in sa.inspect(connection).get_columns("extension_storage")
            if column["name"] == "frontend_access"
        )
        assert "none" in str(frontend_access["default"])
        assert connection.execute(
            sa.text("SELECT frontend_access FROM extension_storage")
        ).scalars().all() == ["none"]

        _insert(connection, 2, True)
        with pytest.raises(IntegrityError), connection.begin_nested():
            _insert(connection, 3, True)

        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
        assert _unique_constraints(connection) == [scoped_key]
        columns = {
            column["name"]
            for column in sa.inspect(connection).get_columns("extension_storage")
        }
        assert "server_only" not in columns
        assert "frontend_access" in columns
        assert connection.execute(
            sa.text("SELECT id FROM extension_storage")
        ).scalars().all() == [1]
    engine.dispose()
