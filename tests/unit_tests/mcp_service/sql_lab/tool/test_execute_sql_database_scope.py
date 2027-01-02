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
from unittest.mock import Mock, patch

import pytest
from fastmcp import Client
from flask import current_app, g
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_appbuilder.security.sqla.models import Role, User
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from superset import security_manager
from superset.connectors.sqla.models import SqlaTable
from superset.databases.filters import can_access_databases, DatabaseUploadEnabledFilter
from superset.mcp_service.app import mcp
from superset.mcp_service.dashboard_scope import (
    DashboardConstraints,
    MCPDashboardScopeError,
)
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


async def call_execute_sql(
    user: User, database_id: int, sql: str = "SELECT 1"
) -> tuple[Any, list[str]]:
    """Run execute_sql as ``user`` and return its response and log messages."""
    logs: list[str] = []

    async def log_handler(message: object) -> None:
        logs.append(str(getattr(message, "data", message)))

    with patch("superset.mcp_service.auth.get_user_from_request", return_value=user):
        async with Client(mcp, log_handler=log_handler) as client:
            result = await client.call_tool(
                "execute_sql",
                {"request": {"database_id": database_id, "sql": sql}},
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


def test_resolver_counts_grants_on_a_dotted_database_name(
    as_caller: None, session: Session
) -> None:
    """A dataset grant counts when the database name contains a dot."""
    dotted = Database(database_name="sales.eu", sqlalchemy_uri="sqlite://")
    # Splitting at the first dot and stripping both ends yields "sale".
    unrelated = Database(database_name="sale", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(database=dotted, table_name="orders")
    session.add_all([dotted, unrelated, dataset])
    session.flush()
    dataset.perm = dataset.get_perm()
    session.commit()

    def view_menu_names(permission: str) -> set[str]:
        """Grant only the orders dataset."""
        if permission == "datasource_access":
            return {dataset.perm}
        return set()

    with patch(
        "superset.security_manager.user_view_menu_names",
        side_effect=view_menu_names,
    ):
        assert find_database_for_sql(dotted.id) == dotted
        assert find_database_for_sql(unrelated.id) is None


@pytest.mark.parametrize(
    "permission", ["datasource_access", "schema_access", "catalog_access"]
)
@pytest.mark.parametrize(
    "database_name",
    [
        "warehouse",
        "warehouse [prod].eu",
        "warehouse [prod].[eu]",
        "q]",
        "a[b",
        "warehouse [prod].[eu",
        "warehouse [prod].eu]",
    ],
)
def test_resolver_preserves_bracket_dot_database_name(
    as_caller: None, session: Session, permission: str, database_name: str
) -> None:
    """A bracket-dot inside a database name must not redirect its grants."""
    database = Database(database_name=database_name, sqlalchemy_uri="sqlite://")
    truncated = Database(database_name="warehouse [prod", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(database=database, table_name="orders")
    session.add_all([database, truncated, dataset])
    session.flush()
    dataset.perm = dataset.get_perm()
    session.commit()

    def view_menu_names(permission_name: str) -> set[str]:
        """Grant only a resource in the full database name."""
        if permission_name == permission:
            if permission == "datasource_access":
                return {dataset.perm}
            return {f"[{database.database_name}].[orders]"}
        return set()

    with patch(
        "superset.security_manager.user_view_menu_names",
        side_effect=view_menu_names,
    ):
        assert find_database_for_sql(database.id) == database
        assert find_database_for_sql(truncated.id) is None


def test_resolver_applies_dynamic_filter_for_all_datasource_access(
    as_caller: None, database: Database
) -> None:
    """Broad grants cannot override a deployment's database filter."""
    with (
        patch(
            "superset.security_manager.can_access_all_datasources", return_value=True
        ),
        patch.dict(
            current_app.config,
            EXTRA_DYNAMIC_QUERY_FILTERS={
                "databases": lambda query: query.filter(Database.id != database.id)
            },
        ),
    ):
        assert find_database_for_sql(database.id) is None


def test_dashboard_scope_refuses_out_of_scope_and_missing_databases(
    as_caller: None, database: Database
) -> None:
    """Never forward unfiltered SQL to a second lookup that might succeed."""
    constraints = DashboardConstraints(
        ({"col": "client", "op": "IN", "val": ["A"]},), None, None
    )
    with patch("superset.security_manager.raise_for_access") as raise_for_access:
        errors = []
        for database_id in (database.id, MISSING_ID):
            request = ExecuteSqlRequest(
                database_id=database_id, sql="SELECT * FROM orders"
            )
            with pytest.raises(MCPDashboardScopeError) as exc:
                scope_execute_sql_request(request, constraints)
            errors.append(str(exc.value))
    assert errors[0] == errors[1]
    assert HIDDEN_NAME not in errors[0]
    raise_for_access.assert_not_called()


@pytest.mark.asyncio
async def test_dataset_only_caller_with_verbose_database_name(
    as_caller: None, session: Session, user: User, database: Database
) -> None:
    """A legacy display name must not hide or redirect a dataset's database."""
    database.verbose_name = "legacy warehouse"
    unrelated = Database(database_name="legacy warehouse", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(database=database, table_name="orders", schema="main")
    session.add_all([unrelated, dataset])
    session.flush()
    dataset.perm = dataset.get_perm()
    grant = security_manager.add_permission_view_menu("datasource_access", dataset.perm)
    user.roles = [Role(name="dataset_only", permissions=[grant])]
    session.commit()

    assert can_access_databases("datasource_access") == {database.database_name}
    assert find_database_for_sql(database.id) == database
    assert find_database_for_sql(unrelated.id) is None
    database.allow_file_upload = True
    allowed_schemas = Mock(return_value=["main"])
    with patch.dict(current_app.config, ALLOWED_USER_CSV_SCHEMA_FUNC=allowed_schemas):
        upload_filter = DatabaseUploadEnabledFilter("id", SQLAInterface(Database))
        assert upload_filter.apply(session.query(Database), None).all() == [database]
    allowed_schemas.assert_called_once_with(database.database_name, user)
    # Reuse the in-memory engine across the tool's execution connections.
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE orders (amount INTEGER)")
            connection.exec_driver_sql("INSERT INTO orders VALUES (7)")
        with patch.object(Database, "get_sqla_engine") as get_engine:
            get_engine.return_value.__enter__.return_value = engine
            result, _ = await call_execute_sql(
                user, database.id, "SELECT * FROM main.orders"
            )
        assert result["success"] is True
        assert result["rows"] == [{"amount": 7}]
    finally:
        engine.dispose()
