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
"""Saved-view migration schema and parent-chain regression coverage."""

from importlib import import_module

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

migration = import_module(
    "superset.migrations.versions.2026-12-08_12-00_1cff7a42f8c9_add_dashboard_saved_views"
)


def test_saved_views_follow_favstar_migration() -> None:
    """Saved views must extend master's favstar migration, not branch beside it."""
    assert migration.revision == "1cff7a42f8c9"
    assert migration.down_revision == "2b6281b2a760"


def test_saved_views_schema_round_trip() -> None:
    """Upgrade creates ownership constraints; downgrade removes only views."""
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    for name in ("dashboards", "ab_user"):
        sa.Table(name, metadata, sa.Column("id", sa.Integer, primary_key=True))
    metadata.create_all(engine)
    try:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                inspector = sa.inspect(conn)
                assert inspector.has_table("dashboard_saved_views")
                assert {
                    fk["referred_table"]
                    for fk in inspector.get_foreign_keys("dashboard_saved_views")
                } == {"dashboards", "ab_user"}
                assert len(inspector.get_foreign_keys("dashboard_saved_views")) == 4
                migration.downgrade()
                assert not sa.inspect(conn).has_table("dashboard_saved_views")
                assert sa.inspect(conn).has_table("dashboards")
                assert sa.inspect(conn).has_table("ab_user")
                migration.upgrade()
                assert sa.inspect(conn).has_table("dashboard_saved_views")
    finally:
        engine.dispose()
