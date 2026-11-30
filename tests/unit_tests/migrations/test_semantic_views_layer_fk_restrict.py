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
"""Exercise the restrictive semantic view to layer foreign key migration."""

from collections.abc import Iterator
from importlib import import_module
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

migration: ModuleType = import_module(
    "superset.migrations.versions."
    "2026-11-30_12-00_29d2428aef6c_semantic_views_layer_fk_restrict"
)


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Give each test an SQLite database that enforces foreign keys."""
    sqlite: Engine = sa.create_engine("sqlite://")
    sa.event.listen(
        sqlite,
        "connect",
        lambda dbapi_connection, _: dbapi_connection.execute("PRAGMA foreign_keys=ON"),
    )
    yield sqlite
    sqlite.dispose()


def _create_old_schema(connection: Connection) -> None:
    """Create the tables as 33d7e0e21daa left them on SQLite: an unnamed cascade."""
    connection.exec_driver_sql("CREATE TABLE ab_user (id INTEGER PRIMARY KEY)")
    connection.exec_driver_sql(
        "CREATE TABLE semantic_layers ("
        "uuid BLOB NOT NULL PRIMARY KEY, name VARCHAR(250) NOT NULL, "
        "type VARCHAR(250) NOT NULL, configuration_version INTEGER NOT NULL)"
    )
    connection.exec_driver_sql(
        "CREATE TABLE semantic_views ("
        "id INTEGER NOT NULL PRIMARY KEY, uuid BLOB NOT NULL UNIQUE, "
        "name VARCHAR(250) NOT NULL, configuration_version INTEGER NOT NULL, "
        "semantic_layer_uuid BLOB NOT NULL "
        "REFERENCES semantic_layers (uuid) ON DELETE CASCADE, "
        "created_by_fk INTEGER, changed_by_fk INTEGER, "
        "CONSTRAINT fk_semantic_views_created_by_fk_ab_user "
        "FOREIGN KEY(created_by_fk) REFERENCES ab_user (id), "
        "CONSTRAINT fk_semantic_views_changed_by_fk_ab_user "
        "FOREIGN KEY(changed_by_fk) REFERENCES ab_user (id))"
    )


def _layer_foreign_keys(connection: Connection) -> list[dict[str, Any]]:
    """Return the foreign keys from semantic_views to semantic_layers."""
    return [
        fk
        for fk in sa.inspect(connection).get_foreign_keys("semantic_views")
        if fk["referred_table"] == "semantic_layers"
    ]


def _assert_other_constraints_kept(connection: Connection) -> None:
    """The batch rebuild keeps the uuid unique constraint and the user FKs."""
    inspector: sa.engine.reflection.Inspector = sa.inspect(connection)
    assert [
        unique["column_names"]
        for unique in inspector.get_unique_constraints("semantic_views")
    ] == [["uuid"]]
    assert sorted(
        fk["constrained_columns"][0]
        for fk in inspector.get_foreign_keys("semantic_views")
        if fk["referred_table"] == "ab_user"
    ) == ["changed_by_fk", "created_by_fk"]


def _insert_layer_with_view(connection: Connection) -> UUID:
    """Insert one layer with one view and return the layer's uuid."""
    layer_uuid: UUID = uuid4()
    connection.execute(
        sa.text(
            "INSERT INTO semantic_layers (uuid, name, type, configuration_version) "
            "VALUES (:uuid, 'Source', 'test', 1)"
        ),
        {"uuid": layer_uuid.bytes},
    )
    connection.execute(
        sa.text(
            "INSERT INTO semantic_views "
            "(id, uuid, name, configuration_version, semantic_layer_uuid) "
            "VALUES (1, :view_uuid, 'View', 1, :layer_uuid)"
        ),
        {"view_uuid": uuid4().bytes, "layer_uuid": layer_uuid.bytes},
    )
    return layer_uuid


def _delete_layer(connection: Connection, layer_uuid: UUID) -> None:
    """Delete the layer row with plain SQL, as the database sees it."""
    connection.execute(
        sa.text("DELETE FROM semantic_layers WHERE uuid = :uuid"),
        {"uuid": layer_uuid.bytes},
    )


def _view_count(connection: Connection) -> int:
    """Count semantic view rows."""
    return connection.execute(
        sa.text("SELECT COUNT(*) FROM semantic_views")
    ).scalar_one()


def test_upgrade_makes_layer_foreign_key_restrictive(engine: Engine) -> None:
    """After upgrade one non-cascading layer FK remains and existing rows survive."""
    with engine.begin() as connection:
        _create_old_schema(connection)
        with Operations.context(MigrationContext.configure(connection)):
            layer_uuid: UUID = _insert_layer_with_view(connection)
            migration.upgrade()
        foreign_keys: list[dict[str, Any]] = _layer_foreign_keys(connection)
        assert len(foreign_keys) == 1
        assert foreign_keys[0]["constrained_columns"] == ["semantic_layer_uuid"]
        assert not foreign_keys[0]["options"].get("ondelete")
        assert _view_count(connection) == 1
        _assert_other_constraints_kept(connection)

    with pytest.raises(IntegrityError), engine.begin() as connection:
        _delete_layer(connection, layer_uuid)
    with engine.connect() as connection:
        assert _view_count(connection) == 1


def test_upgrade_is_rerunnable(engine: Engine) -> None:
    """Running the upgrade twice still leaves exactly one restrictive layer FK."""
    with engine.begin() as connection:
        _create_old_schema(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
        foreign_keys: list[dict[str, Any]] = _layer_foreign_keys(connection)
        assert len(foreign_keys) == 1
        assert not foreign_keys[0]["options"].get("ondelete")


def test_downgrade_restores_cascade(engine: Engine) -> None:
    """Downgrade brings back the cascading layer FK with rows intact."""
    with engine.begin() as connection:
        _create_old_schema(connection)
        with Operations.context(MigrationContext.configure(connection)):
            layer_uuid: UUID = _insert_layer_with_view(connection)
            migration.upgrade()
            migration.downgrade()
        foreign_keys: list[dict[str, Any]] = _layer_foreign_keys(connection)
        assert len(foreign_keys) == 1
        assert foreign_keys[0]["options"].get("ondelete") == "CASCADE"
        assert _view_count(connection) == 1
        _assert_other_constraints_kept(connection)
        _delete_layer(connection, layer_uuid)
        assert _view_count(connection) == 0
