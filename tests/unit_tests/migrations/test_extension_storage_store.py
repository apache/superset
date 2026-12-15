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

import os
from importlib import import_module
from uuid import uuid4

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy_utils import UUIDType

migration = import_module(
    "superset.migrations.versions.2026-12-03_00-00_4c8f2a1d9b73_add_extension_secrets"
)


def test_private_storage_migration_round_trip() -> None:
    """Upgrade seeds unique generations; downgrade preserves persistent rows."""
    engine = sa.create_engine(os.environ.get("SL_OAUTH_TEST_DATABASE_URI", "sqlite://"))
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
            upgraded.c.uuid.type = UUIDType(binary=True)
            generations = (
                connection.execute(sa.select(upgraded.c.credential_generation))
                .scalars()
                .all()
            )
            assert len(set(generations)) == 2
            assert None not in generations
            # An older application omits the newly added column entirely.
            legacy_uuid = uuid4()
            connection.execute(layers.insert().values(uuid=legacy_uuid))
            assert (
                connection.scalar(
                    sa.select(upgraded.c.credential_generation).where(
                        upgraded.c.uuid == legacy_uuid
                    )
                )
                is None
            )
            # A partially applied upgrade can leave both initialized and NULL rows.
            migration.upgrade()
            assert set(
                connection.execute(
                    sa.select(upgraded.c.credential_generation).where(
                        upgraded.c.uuid != legacy_uuid
                    )
                ).scalars()
            ) == set(generations)
            legacy_generation = connection.scalar(
                sa.select(upgraded.c.credential_generation).where(
                    upgraded.c.uuid == legacy_uuid
                )
            )
            assert legacy_generation is not None
            assert legacy_generation not in generations
            for table, index in [
                ("extension_secrets", "ix_extension_secrets_resource"),
                ("semantic_layer_drafts", "ix_semantic_layer_drafts_expires_on"),
                ("semantic_oauth2_attempts", "ix_semantic_oauth2_attempts_expires_on"),
            ]:
                assert index in {
                    item["name"] for item in sa.inspect(connection).get_indexes(table)
                }
            assert "extension_secrets" in sa.inspect(connection).get_table_names()
            assert "store" not in {
                col["name"]
                for col in sa.inspect(connection).get_columns("extension_storage")
            }
            migration.downgrade()
            migration.downgrade()
            assert connection.scalar(sa.select(storage.c.value)) == b"unchanged"
            assert "extension_secrets" not in sa.inspect(connection).get_table_names()
    metadata.drop_all(engine)
    engine.dispose()
