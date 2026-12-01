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

"""The OAuth migration adds private tables without changing browser storage."""

from importlib import import_module
from uuid import uuid4

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy_utils import UUIDType

migration = import_module(
    "superset.migrations.versions.2026-11-30_00-00_4c8f2a1d9b73_add_extension_secrets"
)


def test_private_storage_migration_round_trip() -> None:
    """Upgrade seeds unique generations; downgrade preserves persistent rows."""
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    sa.Table("ab_user", metadata, sa.Column("id", sa.Integer, primary_key=True))
    layers = sa.Table(
        "semantic_layers",
        metadata,
        sa.Column("uuid", UUIDType(binary=True), primary_key=True),
    )
    storage = sa.Table(
        "extension_storage",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("value", sa.LargeBinary),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(storage.insert().values(id=1, value=b"unchanged"))
        connection.execute(layers.insert(), [{"uuid": uuid4()}, {"uuid": uuid4()}])
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            upgraded = sa.Table(
                "semantic_layers", sa.MetaData(), autoload_with=connection
            )
            upgraded.c.credential_generation.type = UUIDType(binary=True)
            generations = (
                connection.execute(sa.select(upgraded.c.credential_generation))
                .scalars()
                .all()
            )
            assert len(set(generations)) == 2
            assert None not in generations
            assert "extension_secrets" in sa.inspect(connection).get_table_names()
            assert "store" not in {
                col["name"]
                for col in sa.inspect(connection).get_columns("extension_storage")
            }
            migration.downgrade()
            assert connection.scalar(sa.select(storage.c.value)) == b"unchanged"
            assert "extension_secrets" not in sa.inspect(connection).get_table_names()
    engine.dispose()
