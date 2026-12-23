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
"""execute_sql answers the same for a missing and an out-of-scope database.

These run against a real metadata database, a real caller and the real
``DatabaseFilter``, so a database the caller holds no grant on is hidden the
way SQL Lab's database dropdown hides it.
"""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from fastmcp import Client
from flask import g
from flask_appbuilder.security.sqla.models import User
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from superset.mcp_service.app import mcp
from superset.mcp_service.dashboard_scope import DashboardConstraints
from superset.mcp_service.dashboard_scope_sql import scope_execute_sql_request
from superset.mcp_service.sql_lab.schemas import ExecuteSqlRequest
from superset.mcp_service.utils.database_utils import find_database_for_sql
from superset.models.core import Database
from superset.models.sql_lab import Query
from superset.utils import json

HIDDEN_NAME = "hidden_finance_warehouse"
MISSING_ID = 987_654


@pytest.fixture
def session_engine() -> Engine:
    """Let the tool worker thread use the ``session`` built by this test."""
    return create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )


@pytest.fixture
def user(session: Session) -> User:
    """Persist a caller that holds no database, catalog, schema or table grant."""
    Query.metadata.create_all(session.get_bind())
    user = User(
        first_name="MCP", last_name="Caller", username="mcp", email="mcp@example.com"
    )
    session.add(user)
    session.commit()
    return user


@pytest.fixture
def database(session: Session, user: User) -> Database:
    """Register a database the caller has no grant on."""
    database = Database(database_name=HIDDEN_NAME, sqlalchemy_uri="sqlite://")
    session.add(database)
    session.commit()
    return database


@pytest.fixture
def as_caller(app_context: None, user: User) -> Iterator[None]:
    """Make ``user`` the current user outside an MCP call."""
    g.user = user
    yield
    del g.user


async def call_execute_sql(user: User, database_id: int) -> tuple[Any, list[str]]:
    """Run execute_sql as ``user`` and return its response and log messages."""
    logs: list[str] = []

    async def log_handler(message: object) -> None:
        logs.append(str(getattr(message, "data", message)))

    with patch("superset.mcp_service.auth.get_user_from_request", return_value=user):
        async with Client(mcp, log_handler=log_handler) as client:
            result = await client.call_tool(
                "execute_sql",
                {"request": {"database_id": database_id, "sql": "SELECT 1"}},
            )
    return json.loads(result.content[0].text), logs


@pytest.mark.asyncio
async def test_out_of_scope_database_looks_missing(
    user: User, database: Database
) -> None:
    """A caller cannot tell an existing database it has no grant on from a
    missing one, and never sees the database's name."""
    hidden, hidden_logs = await call_execute_sql(user, database.id)
    missing, _ = await call_execute_sql(user, MISSING_ID)

    assert hidden["success"] is False
    assert hidden["error_type"] == "DATABASE_NOT_FOUND_ERROR"
    assert hidden == {
        **missing,
        "error": missing["error"].replace(str(MISSING_ID), str(database.id)),
    }
    assert HIDDEN_NAME not in json.dumps(hidden)
    assert not [line for line in hidden_logs if HIDDEN_NAME in line]


def test_resolver_hides_out_of_scope_database(
    as_caller: None, database: Database
) -> None:
    """``DatabaseFilter`` applies: no grant resolves to ``None``."""
    assert find_database_for_sql(database.id) is None
    assert find_database_for_sql(MISSING_ID) is None


def test_resolver_returns_database_for_all_datasource_access(
    as_caller: None, database: Database
) -> None:
    """``all_datasource_access`` (Alpha) lets SQL Lab query dataset-backed
    tables in any database, so the database still resolves for it."""
    with patch(
        "superset.security_manager.can_access_all_datasources", return_value=True
    ):
        assert find_database_for_sql(database.id) == database


def test_resolver_counts_schema_grants(as_caller: None, database: Database) -> None:
    """A schema grant is enough, as in SQL Lab's database dropdown."""

    def view_menu_names(permission: str) -> set[str]:
        if permission == "schema_access":
            return {f"[{HIDDEN_NAME}].[main]"}
        return set()

    with patch(
        "superset.security_manager.user_view_menu_names",
        side_effect=view_menu_names,
    ):
        assert find_database_for_sql(database.id) == database


def test_dashboard_scope_leaves_out_of_scope_database_to_the_tool(
    as_caller: None, database: Database
) -> None:
    """The dashboard-scope rewrite must not answer "access denied" for an
    out-of-scope database when a missing one is passed through untouched."""
    constraints = DashboardConstraints(
        ({"col": "client", "op": "IN", "val": ["A"]},), None, None
    )
    request = ExecuteSqlRequest(database_id=database.id, sql="SELECT * FROM orders")
    with patch("superset.security_manager.raise_for_access") as raise_for_access:
        assert scope_execute_sql_request(request, constraints) is request
    raise_for_access.assert_not_called()
