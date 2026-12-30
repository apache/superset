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
"""Tests for the seed step of migration ``b1c2d3e4f5a6_add_subjects_tables``.

``ab_user.email`` (FAB width 320) and ``ab_group.description`` (width 512) are
copied into ``String(255)`` subject columns. SQLite does not enforce VARCHAR
length, so the assertions check the seeded lengths directly. Set
``SUBJECTS_SEED_PG_URL`` to also run against a real PostgreSQL database, where
an untruncated seed fails with "value too long for type character varying(255)".
That run happens in a throwaway schema, so existing tables are never touched.
"""

from __future__ import annotations

import os
from importlib import import_module
from typing import Iterator
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import (
    Boolean,
    Column,
    create_engine,
    Integer,
    MetaData,
    select,
    String,
    Table,
    text,
)
from sqlalchemy.engine import Engine

migration = import_module(
    "superset.migrations.versions.2026-03-23_10-00_b1c2d3e4f5a6_add_subjects_tables"
)

WIDTH = 255
LONG_EMAIL = "x" * 300 + "@example.com"  # 312 chars, within FAB's 320
LONG_DESCRIPTION = "d" * 500  # within FAB's 512


def _engine_urls() -> list[str]:
    urls = ["sqlite://"]
    if pg_url := os.environ.get("SUBJECTS_SEED_PG_URL"):
        urls.append(pg_url)
    return urls


@pytest.fixture(params=_engine_urls(), ids=lambda url: url.split(":")[0])
def engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    if request.param.startswith("sqlite"):
        engine = create_engine(request.param)
        _create_tables(engine)
        yield engine
        engine.dispose()
        return

    schema = f"subjects_seed_{uuid4().hex}"
    admin_engine = create_engine(request.param)
    with admin_engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(
        request.param, connect_args={"options": f"-csearch_path={schema}"}
    )
    try:
        _create_tables(engine)
        yield engine
    finally:
        engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin_engine.dispose()


def _create_tables(engine: Engine) -> None:
    metadata = MetaData()
    Table(
        "ab_user",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("first_name", String(64)),
        Column("last_name", String(64)),
        Column("username", String(64)),
        Column("email", String(320)),
        Column("active", Boolean),
    )
    Table(
        "ab_role",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(64)),
    )
    Table(
        "ab_group",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(100)),
        Column("label", String(150)),
        Column("description", String(512)),
    )
    Table(
        "subjects",
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("uuid", String(36)),
        Column("label", String(WIDTH), nullable=False),
        Column("secondary_label", String(WIDTH)),
        Column("active", Boolean),
        Column("extra_search", String(WIDTH)),
        Column("type", Integer, nullable=False),
        Column("user_id", Integer),
        Column("role_id", Integer),
        Column("group_id", Integer),
    )
    for name, resource_col in [
        ("dashboard_editors", "dashboard_id"),
        ("dashboard_viewers", "dashboard_id"),
        ("chart_editors", "chart_id"),
        ("sqlatable_editors", "table_id"),
        ("report_schedule_editors", "report_schedule_id"),
        ("rls_filter_subjects", "rls_filter_id"),
    ]:
        Table(
            name,
            metadata,
            Column("id", Integer, primary_key=True),
            Column("subject_id", Integer),
            Column(resource_col, Integer),
        )
    for name, owner_col, resource_col in [
        ("dashboard_user", "user_id", "dashboard_id"),
        ("slice_user", "user_id", "slice_id"),
        ("sqlatable_user", "user_id", "table_id"),
        ("report_schedule_user", "user_id", "report_schedule_id"),
        ("dashboard_roles", "role_id", "dashboard_id"),
        ("rls_filter_roles", "role_id", "rls_filter_id"),
    ]:
        Table(
            name,
            metadata,
            Column("id", Integer, primary_key=True),
            Column(owner_col, Integer),
            Column(resource_col, Integer),
        )
    metadata.create_all(engine)


def test_seed_fits_subject_column_widths(engine: Engine) -> None:
    with engine.begin() as conn:
        metadata = MetaData()
        metadata.reflect(conn)
        conn.execute(
            metadata.tables["ab_user"]
            .insert()
            .values(
                id=1,
                first_name="Long",
                last_name="Email",
                username="longemail",
                email=LONG_EMAIL,
                active=True,
            )
        )
        conn.execute(
            metadata.tables["ab_group"]
            .insert()
            .values(id=1, name="g", label="Group", description=LONG_DESCRIPTION)
        )
        with Operations.context(MigrationContext.configure(conn)):
            migration._seed_subjects()

        subjects = metadata.tables["subjects"]
        user = conn.execute(select(subjects).where(subjects.c.type == 1)).one()
        group = conn.execute(select(subjects).where(subjects.c.type == 3)).one()

    assert user.secondary_label == LONG_EMAIL[:WIDTH]
    assert user.extra_search == LONG_EMAIL[:WIDTH]
    assert group.secondary_label == LONG_DESCRIPTION[:WIDTH]
