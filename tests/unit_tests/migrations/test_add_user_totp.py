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
"""Tests for the user_totp table migration."""

from importlib import import_module
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, create_engine, inspect, Integer, MetaData, Table

migration: ModuleType = import_module(
    "superset.migrations.versions.2026-12-13_12-00_f1c3a9d27b64_add_user_totp"
)


def test_upgrade_and_downgrade(app_context: None) -> None:
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    Table("ab_user", metadata, Column("id", Integer, primary_key=True))
    metadata.create_all(engine)

    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
    inspector = inspect(engine)
    assert {column["name"] for column in inspector.get_columns("user_totp")} == {
        "id",
        "user_id",
        "secret",
        "last_step",
        "recovery_codes",
        "pending_secret",
        "pending_expires_on",
    }
    assert [
        constraint["column_names"]
        for constraint in inspector.get_unique_constraints("user_totp")
    ] == [["user_id"]]

    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
    assert not inspect(engine).has_table("user_totp")
