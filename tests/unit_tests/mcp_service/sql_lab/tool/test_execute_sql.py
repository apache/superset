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

"""
Unit tests for execute_sql MCP tool

These tests mock Database.execute() to test the MCP tool's parameter mapping
and response conversion logic.
"""

import asyncio
import base64
import logging
import threading
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pandas as pd
import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from jinja2.exceptions import TemplateSyntaxError, UndefinedError
from superset_core.queries.types import QueryResult, QueryStatus, StatementResult

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetParseError,
    SupersetSecurityException,
    SupersetTemplateEngineException,
    SupersetTemplateException,
)
from superset.jinja_context import UndefinedTemplateFunctionException
from superset.mcp_service.app import mcp
from superset.mcp_service.sql_lab.schemas import ColumnInfo
from superset.mcp_service.sql_lab.tool.execute_sql import (
    _malformed_template_response,
    _render_failure_response,
)
from superset.mcp_service.utils.serialization import BINARY_PREFIX
from superset.mcp_service.utils.tool_errors import MAX_MESSAGE_BYTES
from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture(autouse=True)
def mock_auth():
    """Mock authentication for all tests."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_user = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


def _create_select_result(
    rows: list[dict[str, Any]],
    columns: list[str],
    original_sql: str = "SELECT * FROM users",
    executed_sql: str | None = None,
    execution_time_ms: float = 10.0,
) -> QueryResult:
    """Create a mock QueryResult for SELECT queries."""
    df = pd.DataFrame(rows) if rows else pd.DataFrame(columns=columns)
    return QueryResult(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql=original_sql,
                executed_sql=executed_sql or original_sql,
                data=df,
                row_count=len(df),
                execution_time_ms=execution_time_ms,
            )
        ],
        query_id=None,
        total_execution_time_ms=execution_time_ms,
        is_cached=False,
    )


def _create_dml_result(
    affected_rows: int,
    original_sql: str = "UPDATE users SET active = true",
    executed_sql: str | None = None,
    execution_time_ms: float = 5.0,
) -> QueryResult:
    """Create a mock QueryResult for DML queries."""
    return QueryResult(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql=original_sql,
                executed_sql=executed_sql or original_sql,
                data=None,
                row_count=affected_rows,
                execution_time_ms=execution_time_ms,
            )
        ],
        query_id=None,
        total_execution_time_ms=execution_time_ms,
        is_cached=False,
    )


def _create_error_result(
    error_message: str,
    status: QueryStatus = QueryStatus.FAILED,
) -> QueryResult:
    """Create a mock QueryResult for failed queries."""
    return QueryResult(
        status=status,
        statements=[],
        query_id=None,
        total_execution_time_ms=0,
        is_cached=False,
        error_message=error_message,
    )


def _mock_database(
    id: int = 1,
    database_name: str = "test_db",
    allow_dml: bool = False,
) -> Mock:
    """Create a mock database object."""
    database = Mock()
    database.id = id
    database.database_name = database_name
    database.allow_dml = allow_dml
    return database


@pytest.mark.asyncio
async def test_execute_sql_limit_schema_is_a_safety_cap(mcp_server: FastMCP) -> None:
    """The published MCP schema must describe a cap, not a SQL LIMIT override."""
    async with Client(mcp_server) as client:
        tools = await client.list_tools()
    tool = next(tool for tool in tools if tool.name == "execute_sql")
    request_schema = tool.inputSchema["properties"]["request"]
    limit_schema = request_schema["properties"]["limit"]
    assert limit_schema["default"] is None
    description = limit_schema["description"]
    assert "Maximum rows returned by the last statement." in description
    assert "caps its outer LIMIT at min(SQL LIMIT, this value)" in description
    assert "Never raises stricter SQL limits" in description
    assert "Omitted: respects SQL LIMIT" in description
    assert "overrides any SQL LIMIT" not in description


@patch("superset.security_manager")
@patch("superset.db")
@pytest.mark.asyncio
async def test_execute_sql_concurrent_calls_do_not_block_event_loop(
    mock_db: Mock, mock_security_manager: Mock, mcp_server: FastMCP
) -> None:
    """A blocking ``Database.execute()`` must not hold the server's event loop.

    Both calls must be inside ``Database.execute()`` at once (a barrier), and
    the transport loop must keep running while they block there (#47714).
    Neither check reads a clock; the timeouts only stop a regression hanging.
    """
    loop_thread = threading.get_ident()
    execute_threads: list[int] = []
    both_executing = threading.Barrier(2)
    loop_ran_during_execute = threading.Event()

    def slow_execute(sql: str, options: Any) -> QueryResult:
        execute_threads.append(threading.get_ident())
        # Breaks (and fails the call) unless the other call is executing too.
        both_executing.wait(timeout=5)
        # Fails the call if the loop never ran while both calls were blocked here.
        assert loop_ran_during_execute.wait(timeout=5)
        return _create_select_result(rows=[{"id": 1}], columns=["id"])

    mock_database = _mock_database()
    mock_database.execute.side_effect = slow_execute
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        mock_database
    )

    async def ticker() -> None:
        while True:
            await asyncio.sleep(0.01)
            if both_executing.n_waiting == 0 and len(execute_threads) == 2:
                loop_ran_during_execute.set()

    request = {"database_id": 1, "sql": "SELECT 1", "timeout": 5}
    async with Client(mcp_server) as client:
        ticking = asyncio.create_task(ticker())
        try:
            results = await asyncio.gather(
                client.call_tool("execute_sql", {"request": request}),
                client.call_tool("execute_sql", {"request": request}),
            )
        finally:
            ticking.cancel()

    assert all(result.structured_content["success"] for result in results)
    assert len(execute_threads) == 2
    assert loop_thread not in execute_threads
    assert not both_executing.broken
    assert loop_ran_during_execute.is_set()


class TestExecuteSql:
    """Tests for execute_sql MCP tool."""

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_basic_select(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test basic SELECT query execution."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[{"id": 1, "name": "test_name"}],
            columns=["id", "name"],
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT id, name FROM users LIMIT 10",
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            # Use structured_content for dictionary access (Pydantic model responses)
            data = result.structured_content
            assert data["success"] is True
            assert data["error"] is None
            assert data["row_count"] == 1
            assert len(data["rows"]) == 1
            assert data["rows"][0]["id"] == 1
            assert data["rows"][0]["name"] == "test_name"
            assert len(data["columns"]) == 2
            assert data["columns"][0]["name"] == "id"
            assert data["execution_time"] > 0
            assert data["statements"][0]["data"] is None
            assert data["statements"][0]["executed_sql"] is None

            mock_database.execute.assert_called_once()
            call_args = mock_database.execute.call_args
            assert call_args[0][0] == request["sql"]
            options = call_args[0][1]
            assert options.limit == 10
            # Caching is enabled by default (force_refresh=False means cache=None)
            assert options.cache is None

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_with_template_params(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test SQL execution with Jinja2 template parameters."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[{"order_id": 1, "status": "active"}],
            columns=["order_id", "status"],
            original_sql="SELECT * FROM {{ table }} WHERE status = '{{ status }}'",
            executed_sql="SELECT * FROM orders WHERE status = 'active'",
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM {{ table }} WHERE status = '{{ status }}'",
            "template_params": {"table": "orders", "status": "active"},
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            # Use structured_content for dictionary access (Pydantic model responses)
            data = result.structured_content
            assert data["success"] is True
            assert data["error"] is None

            # The template is rendered once with template_params and the
            # executor runs that rendered text as-is.
            executed_sql, options = mock_database.execute.call_args[0]
            assert options.template_params is None
            check_kwargs = mock_security_manager.raise_for_access.call_args.kwargs
            assert check_kwargs["template_params"] == {
                "table": "orders",
                "status": "active",
            }
            assert check_kwargs["rendered_sql"] == executed_sql

            # Verify statements contain both original and executed SQL
            assert data["statements"] is not None
            assert len(data["statements"]) == 1
            assert "{{ table }}" in data["statements"][0]["original_sql"]
            assert "orders" in data["statements"][0]["executed_sql"]

    @patch("superset.is_feature_enabled")
    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_template_warning_when_flag_disabled(
        self, mock_db, mock_security_manager, mock_is_feature_enabled, mcp_server
    ):
        """Warn when template_params is set but ENABLE_TEMPLATE_PROCESSING is off."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[],
            columns=["id"],
            original_sql="SELECT * FROM users WHERE id = '{{ user_id }}'",
            executed_sql="SELECT * FROM users WHERE id = '{{ user_id }}'",
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_is_feature_enabled.return_value = False

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM users WHERE id = '{{ user_id }}'",
            "template_params": {"user_id": "42"},
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content

            assert data["success"] is True
            assert data["template_warning"] is not None
            assert "ENABLE_TEMPLATE_PROCESSING" in data["template_warning"]
            mock_is_feature_enabled.assert_called_with("ENABLE_TEMPLATE_PROCESSING")

    @patch("superset.is_feature_enabled")
    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_no_template_warning_when_flag_enabled(
        self, mock_db, mock_security_manager, mock_is_feature_enabled, mcp_server
    ):
        """No warning when ENABLE_TEMPLATE_PROCESSING is on."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[{"id": 42}],
            columns=["id"],
            original_sql="SELECT * FROM users WHERE id = '42'",
            executed_sql="SELECT * FROM users WHERE id = '42'",
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_is_feature_enabled.return_value = True

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM users WHERE id = '{{ user_id }}'",
            "template_params": {"user_id": "42"},
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content

            assert data["success"] is True
            assert data["template_warning"] is None

    @patch("superset.is_feature_enabled")
    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_no_template_warning_without_template_params(
        self, mock_db, mock_security_manager, mock_is_feature_enabled, mcp_server
    ):
        """No warning when template_params is not supplied, even with flag off."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[{"id": 1}],
            columns=["id"],
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_is_feature_enabled.return_value = False

        request = {"database_id": 1, "sql": "SELECT id FROM users"}

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content

            assert data["success"] is True
            assert data["template_warning"] is None
            mock_is_feature_enabled.assert_not_called()

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_database_not_found(
        self,
        mock_db,
        mock_security_manager,  # noqa: PT019
        mcp_server,
    ):
        """Test graceful error when database is not found."""
        # mock_security_manager is patched but not used (error happens first)
        del mock_security_manager  # Silence unused variable warning
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            None
        )

        request = {
            "database_id": 999,
            "sql": "SELECT 1",
            "limit": 1,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content
            assert data["success"] is False
            assert "Database with ID 999 not found" in data["error"]

    # ``new_callable=MagicMock`` is required here: ``security_manager`` is a
    # LocalProxy, which a bare ``patch`` replaces with an AsyncMock whose
    # ``side_effect`` fires only when awaited. ``raise_for_access`` is called
    # synchronously, so the deny path would never be exercised.
    @patch("superset.security_manager", new_callable=MagicMock)
    @patch("superset.db")
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error_type, message",
        [
            (
                SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR,
                "You need access to the following database: examples",
            ),
            (
                SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
                "You need access to the following tables: secret_table",
            ),
        ],
    )
    async def test_execute_sql_access_denied(
        self, mock_db, mock_security_manager, mcp_server, error_type, message
    ):
        """A query the user is not authorized to run, at either the database or
        the table level, is rejected and never executed."""
        mock_database = _mock_database()
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_security_manager.raise_for_access.side_effect = SupersetSecurityException(
            SupersetError(
                message=message,
                error_type=error_type,
                level=ErrorLevel.ERROR,
            )
        )

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM secret_table",
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content
            assert data["success"] is False
            assert data["error"] == message
            assert data["error_type"] == error_type.value

        mock_security_manager.raise_for_access.assert_called_once_with(
            database=mock_database,
            sql="SELECT * FROM secret_table",
            catalog=None,
            schema=None,
            template_params={},
            force_dataset_match=True,
            rendered_sql="SELECT * FROM secret_table",
        )
        mock_database.execute.assert_not_called()

    @patch("superset.security_manager", new_callable=MagicMock)
    @patch("superset.db")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("template_params", [None, {}, {"a": 1}])
    async def test_execute_sql_authorizes_the_sql_that_executes(
        self, mock_db, mock_security_manager, mcp_server, template_params
    ):
        """The access check is handed the rendered text along with the
        template it came from, and the executor runs that same text as-is,
        with no template_params, so it is not rendered a second time.

        ``None`` is normalized to ``{}``: the template is always rendered,
        as in SQL Lab.
        """
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[{"id": 1}],
            columns=["id"],
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request: dict[str, Any] = {
            "database_id": 1,
            "sql": "SELECT id FROM users",
            "limit": 10,
        }
        if template_params is not None:
            request["template_params"] = template_params

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            assert result.structured_content["success"] is True

        check_kwargs = mock_security_manager.raise_for_access.call_args.kwargs
        executed_sql, options = mock_database.execute.call_args[0]
        assert check_kwargs["rendered_sql"] == executed_sql
        assert check_kwargs["template_params"] == (template_params or {})
        assert options.template_params is None

    @patch("superset.security_manager", new_callable=MagicMock)
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_parse_error_keeps_invalid_sql_response(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """SQL the access check cannot parse is reported as invalid SQL, with
        the generic text and without the parser's own message."""
        mock_database = _mock_database()
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_security_manager.raise_for_access.side_effect = SupersetParseError(
            "SELECT", "postgresql", message="cannot parse"
        )

        request = {"database_id": 1, "sql": "SELECT FROM WHERE", "limit": 10}

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content
            assert data["success"] is False
            assert data["error_type"] == SupersetErrorType.INVALID_SQL_ERROR.value
            assert data["error"] == (
                "SQL could not be parsed for security validation. "
                "Please check your SQL syntax and try again."
            )

        mock_database.execute.assert_not_called()

    @patch("superset.security_manager", new_callable=MagicMock)
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_template_error_returns_its_message(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """A template error raised while rendering (by a macro such as
        ``metric()``, or by an expression given the wrong kind of value) is
        answered with its own message, as SQL Lab answers it, and the query
        does not run."""
        mock_database = _mock_database()
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_security_manager.raise_for_access.side_effect = SupersetTemplateException(
            "Please specify the Dataset ID"
        )
        mock_security_manager.is_guest_user.return_value = False

        request = {"database_id": 1, "sql": "SELECT 1", "limit": 10}

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content
            assert data["success"] is False
            assert data["error"] == "Please specify the Dataset ID"
            assert (
                data["error_type"]
                == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR.value
            )

        mock_database.execute.assert_not_called()

    @patch("superset.security_manager", new_callable=MagicMock)
    @patch("superset.db")
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "side_effect",
        [
            TemplateSyntaxError("unexpected end of template", 1),
            UndefinedError("'secret_internal_name' is undefined"),
            # SQL Lab does not return this one's message either: it runs the
            # unrendered SQL instead, which this tool has not authorized
            UndefinedTemplateFunctionException("'my_macro' is undefined"),
        ],
    )
    async def test_execute_sql_jinja_error_returns_malformed_template_message(
        self, mock_db, mock_security_manager, mcp_server, side_effect
    ):
        """A jinja2 error gets the same fixed message SQL Lab gives it, not
        jinja2's own text, and the query does not run."""
        mock_database = _mock_database()
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_security_manager.raise_for_access.side_effect = side_effect

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM {{ table",
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content
            assert data["success"] is False
            assert data["error"].startswith(
                "The query contains one or more malformed template parameters."
            )
            assert "undefined" not in data["error"]
            assert "unexpected end" not in data["error"]
            assert (
                data["error_type"]
                == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR.value
            )

        mock_database.execute.assert_not_called()

    @patch("superset.jinja_context.feature_flag_manager")
    @patch("superset.security_manager", new_callable=MagicMock)
    @patch("superset.db")
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("sql", "expected"),
        [
            (
                "SELECT * FROM {{ table",
                "The query contains one or more malformed template parameters.",
            ),
            (
                "SELECT {{ 1 / 0 }}",
                "Jinja2 template error (ZeroDivisionError): division by zero",
            ),
        ],
        ids=["does_not_compile", "fails_while_rendering"],
    )
    async def test_execute_sql_renders_real_template_errors(
        self,
        mock_db,
        mock_security_manager,
        mock_feature_flags,
        mcp_server,
        sql,
        expected,
    ):
        """Templates that fail in the template processor itself are answered as
        template errors, not as SQL that could not be parsed."""
        mock_database = _mock_database()
        mock_database.backend = "sqlite"
        mock_feature_flags.is_feature_enabled.return_value = True
        mock_security_manager.is_guest_user.return_value = False
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {"database_id": 1, "sql": sql, "limit": 10}

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content
            assert data["success"] is False
            assert data["error"].startswith(expected)
            assert (
                data["error_type"]
                == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR.value
            )

        mock_database.execute.assert_not_called()

    @pytest.mark.parametrize(
        ("guest", "message", "expected"),
        [
            (False, "x" * 100_000, "x" * MAX_MESSAGE_BYTES + "..."),
            (True, "'secret_key' is not in list", str(GENERIC_ERROR_MESSAGE)),
            (False, "", _malformed_template_response().error),
        ],
        ids=["bounded", "guest", "empty"],
    )
    def test_template_error_message_is_safe_to_return(
        self, guest: bool, message: str, expected: str
    ) -> None:
        """The template error's message is cut to the MCP limit, is generic for
        an embedded guest, and is never empty."""
        with patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ):
            response = _render_failure_response(SupersetTemplateException(message))

        assert response.error == expected
        assert (
            response.error_type == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR.value
        )

    @patch("superset.security_manager", new_callable=MagicMock)
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_template_engine_failure_omits_details(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """A failure inside the template engine is the server's, so the
        response says so without the engine's message, and the query does not
        run."""
        mock_database = _mock_database()
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_security_manager.raise_for_access.side_effect = (
            SupersetTemplateEngineException(
                "Internal Jinja2 template error (RuntimeError): /srv/app/x.py"
            )
        )

        request = {"database_id": 1, "sql": "SELECT {{ 1 }}", "limit": 10}

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content
            assert data["success"] is False
            assert data["error"] == (
                "The query's template could not be rendered because of a server error."
            )
            assert data["error_type"] == SupersetErrorType.GENERIC_BACKEND_ERROR.value

        mock_database.execute.assert_not_called()

    @patch("superset.jinja_context.feature_flag_manager")
    @patch("superset.security_manager", new_callable=MagicMock)
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_template_syntax_error_with_database_access(
        self, mock_db, mock_security_manager, mock_feature_flags, mcp_server
    ):
        """A user with database access passes the access checks, so a Jinja
        syntax error first surfaces when the template renders. It is
        reported as a malformed template rather than raised as a tool error."""
        mock_database = _mock_database()
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )
        mock_security_manager.can_access_database.return_value = True
        mock_feature_flags.is_feature_enabled.return_value = True

        request = {
            "database_id": 1,
            "sql": "SELECT '{{'",
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})
            data = result.structured_content
            assert data["success"] is False
            assert (
                data["error_type"]
                == SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR.value
            )

        mock_database.execute.assert_not_called()

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_dml_success(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test successful DML execution."""
        mock_database = _mock_database(allow_dml=True)
        dml_sql = "UPDATE users SET active = true WHERE last_login > '2024-01-01'"
        mock_database.execute.return_value = _create_dml_result(
            affected_rows=3,
            original_sql=dml_sql,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "UPDATE users SET active = true WHERE last_login > '2024-01-01'",
            "limit": 1,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            # Use structured_content for dictionary access (Pydantic model responses)
            data = result.structured_content
            assert data["success"] is True
            assert data["error"] is None
            assert data["affected_rows"] == 3
            assert data["rows"] is None  # None for DML
            assert data["row_count"] is None

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_empty_results(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test query that returns no results."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[],
            columns=["id", "name"],
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM users WHERE id = 999999",
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            # Use structured_content for dictionary access (Pydantic model responses)
            data = result.structured_content
            assert data["success"] is True
            assert data["error"] is None
            assert data["row_count"] == 0
            assert len(data["rows"]) == 0
            assert len(data["columns"]) == 2  # Column metadata still returned

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_with_schema_and_catalog(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test SQL execution with schema and catalog specification."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[{"total": 100}],
            columns=["total"],
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT COUNT(*) as total FROM orders",
            "schema": "sales",
            "catalog": "prod_catalog",
            "limit": 1,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            # Use structured_content for dictionary access (Pydantic model responses)
            data = result.structured_content
            assert data["success"] is True

            call_args = mock_database.execute.call_args
            options = call_args[0][1]
            assert options.schema == "sales"
            assert options.catalog == "prod_catalog"

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_dry_run(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test dry_run mode returns transformed SQL without executing."""
        mock_database = _mock_database()
        executed_sql = "SELECT * FROM users WHERE user_id IN (SELECT ...) LIMIT 100"
        mock_database.execute.return_value = QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[
                StatementResult(
                    original_sql="SELECT * FROM {{ table }}",
                    executed_sql=executed_sql,
                    data=None,
                    row_count=0,
                    execution_time_ms=0,
                )
            ],
            query_id=None,
            total_execution_time_ms=0,
            is_cached=False,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM {{ table }}",
            "template_params": {"table": "users"},
            "dry_run": True,
            "limit": 100,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            # Use structured_content for dictionary access (Pydantic model responses)
            data = result.structured_content
            assert data["success"] is True
            call_args = mock_database.execute.call_args
            options = call_args[0][1]
            assert options.dry_run is True

            # Verify statements show transformed SQL
            assert data["statements"] is not None
            assert "{{ table }}" in data["statements"][0]["original_sql"]
            assert "users" in data["statements"][0]["executed_sql"]

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_timeout_error(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test that SQL injection attempts are handled safely.

        SQLScript detects the DROP TABLE as a mutation and blocks it
        before execution when DML is not allowed on the database.
        """
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_error_result(
            error_message="Query exceeded the timeout limit",
            status=QueryStatus.TIMED_OUT,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM large_table",
            "timeout": 5,
            "limit": 100,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            # Use structured_content for dictionary access (Pydantic model responses)
            data = result.structured_content
            assert data["success"] is False
            assert data["error"] == "Query exceeded the timeout limit"
            assert data["error_type"] == "timed_out"

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_programming_error_is_handled(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """A ProgrammingError raised by Database.execute() must be returned
        as a typed tool error rather than escaping as an unhandled exception.
        """
        from sqlalchemy.exc import ProgrammingError

        mock_database = _mock_database()
        orig_error = Exception(
            "Received ClickHouse exception, code: 184, server response: "
            "Code: 184. DB::Exception: Aggregate function countIf(cc_chg) "
            "AS cc_chg is found inside another aggregate function in "
            "query. (ILLEGAL_AGGREGATION)"
        )
        mock_database.execute.side_effect = ProgrammingError(
            "SELECT countIf(countIf(cc_chg)) FROM t", {}, orig_error
        )
        mock_database.db_engine_spec.extract_error_message.return_value = (
            "clickhouse error: " + str(orig_error)
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 5,
            "sql": "SELECT countIf(countIf(cc_chg)) FROM t",
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is False
            assert "clickhouse error" in data["error"]
            assert data["error_type"] == "GENERIC_DB_ENGINE_ERROR"

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_operational_error_not_swallowed(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Connection-level errors are not converted to a tool response."""
        from sqlalchemy.exc import OperationalError

        mock_database = _mock_database()
        mock_database.execute.side_effect = OperationalError(
            "SELECT 1", {}, Exception("connection refused")
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        async with Client(mcp_server) as client:
            with pytest.raises(Exception):  # noqa: PT011
                await client.call_tool(
                    "execute_sql",
                    {"request": {"database_id": 5, "sql": "SELECT 1"}},
                )

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_multi_statement(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test multi-statement SQL execution."""
        mock_database = _mock_database()
        mock_database.execute.return_value = QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[
                StatementResult(
                    original_sql="SELECT 1 as a",
                    executed_sql="SELECT 1 as a",
                    data=pd.DataFrame([{"a": 1}]),
                    row_count=1,
                    execution_time_ms=5.0,
                ),
                StatementResult(
                    original_sql="SELECT 2 as b",
                    executed_sql="SELECT 2 as b",
                    data=pd.DataFrame([{"b": 2}]),
                    row_count=1,
                    execution_time_ms=3.0,
                ),
            ],
            query_id=None,
            total_execution_time_ms=8.0,
            is_cached=False,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT 1 as a; SELECT 2 as b;",
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            # Use structured_content for dictionary access (Pydantic model responses)
            data = result.structured_content
            assert data["success"] is True
            # Statements should contain both
            assert data["statements"] is not None
            assert len(data["statements"]) == 2
            assert data["statements"][0]["original_sql"] == "SELECT 1 as a"
            assert data["statements"][1]["original_sql"] == "SELECT 2 as b"

            # rows/columns should be from last data-bearing statement
            assert data["rows"] == [{"b": 2}]
            assert data["row_count"] == 1

            # Earlier results remain nested; the last result is only at the top level
            assert data["statements"][0]["data"] is not None
            assert data["statements"][0]["data"]["rows"] == [{"a": 1}]
            assert len(data["statements"][0]["data"]["columns"]) == 1
            assert data["statements"][0]["data"]["columns"][0]["name"] == "a"

            assert data["statements"][1]["data"] is None
            assert data["columns"][0]["name"] == "b"
            assert all(stmt["executed_sql"] is None for stmt in data["statements"])

            # Warning should be present for multi-data-bearing queries
            assert data["multi_statement_warning"] is not None
            assert "2 data-bearing statements" in data["multi_statement_warning"]

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_multi_statement_set_then_select(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test multi-statement where first stmt is SET (no data) and second is SELECT.

        This covers the edge case where a SET command (e.g., SET search_path)
        precedes the actual query. The response should contain the SELECT
        results, not the SET's affected_rows.
        """
        mock_database = _mock_database()
        mock_database.execute.return_value = QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[
                StatementResult(
                    original_sql="SET search_path TO sales",
                    executed_sql="SET search_path TO sales",
                    data=None,
                    row_count=0,
                    execution_time_ms=1.0,
                ),
                StatementResult(
                    original_sql=(
                        "WITH cte AS (SELECT id, amount FROM orders) SELECT * FROM cte"
                    ),
                    executed_sql=(
                        "WITH cte AS (SELECT id, amount FROM orders) SELECT * FROM cte"
                    ),
                    data=pd.DataFrame(
                        [{"id": 1, "amount": 99.99}, {"id": 2, "amount": 150.00}]
                    ),
                    row_count=2,
                    execution_time_ms=12.0,
                ),
            ],
            query_id=None,
            total_execution_time_ms=13.0,
            is_cached=False,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": (
                "SET search_path TO sales;"
                " WITH cte AS (SELECT id, amount FROM orders)"
                " SELECT * FROM cte"
            ),
            "limit": 100,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is True
            assert data["statements"] is not None
            assert len(data["statements"]) == 2

            # The response should contain the SELECT results, not affected_rows
            assert data["rows"] is not None
            assert len(data["rows"]) == 2
            assert data["rows"][0]["id"] == 1
            assert data["rows"][0]["amount"] == 99.99
            assert data["row_count"] == 2
            assert data["affected_rows"] is None

            # Verify columns come from the SELECT statement
            assert data["columns"] is not None
            assert len(data["columns"]) == 2
            column_names = [c["name"] for c in data["columns"]]
            assert "id" in column_names
            assert "amount" in column_names

            # SET has no data; SELECT data is only at the top level
            assert data["statements"][0]["data"] is None
            assert data["statements"][1]["data"] is None

            # No warning since only one data-bearing statement
            assert data["multi_statement_warning"] is None

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_multi_statement_all_dml(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test multi-statement where all statements are DML (no data).

        When no statement has data, the response should use affected_rows
        from the last statement.
        """
        mock_database = _mock_database(allow_dml=True)
        mock_database.execute.return_value = QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[
                StatementResult(
                    original_sql="SET search_path TO sales",
                    executed_sql="SET search_path TO sales",
                    data=None,
                    row_count=0,
                    execution_time_ms=1.0,
                ),
                StatementResult(
                    original_sql="UPDATE orders SET status = 'shipped'",
                    executed_sql="UPDATE orders SET status = 'shipped'",
                    data=None,
                    row_count=5,
                    execution_time_ms=8.0,
                ),
            ],
            query_id=None,
            total_execution_time_ms=9.0,
            is_cached=False,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SET search_path TO sales; UPDATE orders SET status = 'shipped'",
            "limit": 100,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is True
            assert data["rows"] is None
            assert data["row_count"] is None
            # affected_rows should come from the last statement
            assert data["affected_rows"] == 5

            # DML statements should have no per-statement data
            assert data["statements"][0]["data"] is None
            assert data["statements"][1]["data"] is None

            # No warning for DML-only queries
            assert data["multi_statement_warning"] is None

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_multi_statement_preserves_all_data(
        self, mock_db, mock_security_manager, mcp_server
    ) -> None:
        """Test that multi-statement SQL returns per-statement data for ALL results.

        Regression test: previously, running two SELECT statements would only
        return the last statement's rows in the top-level response and
        completely lose the first statement's row data.
        """
        mock_database = _mock_database()
        mock_database.execute.return_value = QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[
                StatementResult(
                    original_sql="SELECT COUNT(*) AS order_count FROM orders",
                    executed_sql="SELECT COUNT(*) AS order_count FROM orders",
                    data=pd.DataFrame([{"order_count": 42}]),
                    row_count=1,
                    execution_time_ms=5.0,
                ),
                StatementResult(
                    original_sql="SELECT SUM(revenue) AS total_revenue FROM orders",
                    executed_sql="SELECT SUM(revenue) AS total_revenue FROM orders",
                    data=pd.DataFrame([{"total_revenue": 12345.67}]),
                    row_count=1,
                    execution_time_ms=7.0,
                    truncated=True,
                ),
            ],
            query_id=None,
            total_execution_time_ms=12.0,
            is_cached=False,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": (
                "SELECT COUNT(*) AS order_count FROM orders;"
                " SELECT SUM(revenue) AS total_revenue FROM orders"
            ),
            "limit": 100,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is True

            # Top-level rows/columns should be from the LAST data-bearing stmt
            assert data["rows"] == [{"total_revenue": 12345.67}]
            assert data["row_count"] == 1

            # Both statements retain metadata
            assert len(data["statements"]) == 2

            # First statement's data is accessible
            first_stmt = data["statements"][0]
            assert first_stmt["truncated"] is False
            assert first_stmt["data"] is not None
            assert first_stmt["data"]["rows"] == [{"order_count": 42}]
            assert len(first_stmt["data"]["columns"]) == 1
            assert first_stmt["data"]["columns"][0]["name"] == "order_count"

            # Second statement's data is only at the top level
            second_stmt = data["statements"][1]
            assert second_stmt["truncated"] is True
            assert second_stmt["data"] is None
            assert len(data["columns"]) == 1
            assert data["columns"][0]["name"] == "total_revenue"

            # Warning should tell LLM to check statements array
            assert data["multi_statement_warning"] is not None
            assert "2 data-bearing statements" in data["multi_statement_warning"]
            assert "statements" in data["multi_statement_warning"]

    @pytest.mark.asyncio
    async def test_execute_sql_empty_query_validation(self, mcp_server):
        """Test validation of empty SQL query."""
        request = {
            "database_id": 1,
            "sql": "   ",  # Empty/whitespace only
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            with pytest.raises(ToolError, match="SQL query cannot be empty"):
                await client.call_tool("execute_sql", {"request": request})

    @pytest.mark.asyncio
    async def test_execute_sql_invalid_limit(self, mcp_server):
        """Test validation of invalid limit values."""
        request = {
            "database_id": 1,
            "sql": "SELECT 1",
            "limit": 0,
        }

        async with Client(mcp_server) as client:
            with pytest.raises(ToolError, match="greater than or equal to 1"):
                await client.call_tool("execute_sql", {"request": request})

        request = {
            "database_id": 1,
            "sql": "SELECT 1",
            "limit": 20000,
        }

        async with Client(mcp_server) as client:
            with pytest.raises(ToolError, match="less than or equal to 10000"):
                await client.call_tool("execute_sql", {"request": request})

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_no_limit_respects_sql(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test that omitting limit lets the SQL LIMIT clause be respected."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[{"id": i} for i in range(5)],
            columns=["id"],
            original_sql="SELECT id FROM users LIMIT 5",
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        # No 'limit' key — should default to None (no override)
        request = {
            "database_id": 1,
            "sql": "SELECT id FROM users LIMIT 5",
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is True

            # Verify limit=None was passed to QueryOptions (no override)
            call_args = mock_database.execute.call_args
            options = call_args[0][1]
            assert options.limit is None

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_force_refresh(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test force_refresh bypasses cache."""
        mock_database = _mock_database()
        mock_database.execute.return_value = _create_select_result(
            rows=[{"id": 1}],
            columns=["id"],
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT id FROM users",
            "limit": 10,
            "force_refresh": True,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is True

            call_args = mock_database.execute.call_args
            options = call_args[0][1]
            assert options.cache is not None
            assert options.cache.force_refresh is True

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_bytes_in_dataframe(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test that bytes/memoryview values in DataFrame are sanitized for JSON.

        Regression test: execute_sql fails with 'encoding without a string
        argument' when queries return binary/bytea data.
        """
        mock_database = _mock_database()
        df = pd.DataFrame(
            [
                {
                    "id": 1,
                    "name": "test",
                    "utf8_data": b"hello world",
                    "binary_data": b"\x00\x01\x02\xff",
                },
            ]
        )
        mock_database.execute.return_value = QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[
                StatementResult(
                    original_sql="SELECT * FROM files",
                    executed_sql="SELECT * FROM files",
                    data=df,
                    row_count=1,
                    execution_time_ms=5.0,
                )
            ],
            query_id=None,
            total_execution_time_ms=5.0,
            is_cached=False,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM files",
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is True
            assert data["row_count"] == 1
            row = data["rows"][0]
            # UTF-8 decodable bytes should become string
            assert row["utf8_data"] == "hello world"
            # Non-UTF-8 bytes are base64-encoded rather than failing the call
            assert (
                row["binary_data"]
                == BINARY_PREFIX + base64.b64encode(b"\x00\x01\x02\xff").decode()
            )

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_decimal_in_dataframe(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test that Decimal values in DataFrame are converted to float for JSON.

        Regression test: execute_sql fails with 'encoding without a string
        argument' when queries return Decimal types (common with SUM/AVG).
        """
        mock_database = _mock_database()
        df = pd.DataFrame(
            [
                {
                    "id": 1,
                    "price": Decimal("19.99"),
                    "total": Decimal("1234567.89"),
                },
            ]
        )
        mock_database.execute.return_value = QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[
                StatementResult(
                    original_sql="SELECT * FROM orders",
                    executed_sql="SELECT * FROM orders",
                    data=df,
                    row_count=1,
                    execution_time_ms=5.0,
                )
            ],
            query_id=None,
            total_execution_time_ms=5.0,
            is_cached=False,
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT * FROM orders",
            "limit": 10,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is True
            assert data["row_count"] == 1
            row = data["rows"][0]
            assert row["price"] == 19.99
            assert row["total"] == 1234567.89
            assert isinstance(row["price"], float)


class TestStatementRowSanitization:
    """Row values are made JSON-safe by the response schema itself, so every
    tool that returns rows gets the same treatment."""

    @staticmethod
    def _rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        from superset.mcp_service.sql_lab.tool.execute_sql import (
            _data_to_statement_data,
        )

        return _data_to_statement_data(rows).rows

    def test_utf8_bytes_decode_to_text(self):
        assert self._rows([{"data": b"hello"}])[0]["data"] == "hello"

    def test_non_utf8_bytes_are_base64_encoded(self):
        value = self._rows([{"data": b"\x00\xff"}])[0]["data"]
        assert value == BINARY_PREFIX + base64.b64encode(b"\x00\xff").decode()

    def test_memoryview_is_handled(self):
        assert self._rows([{"data": memoryview(b"test")}])[0]["data"] == "test"

    def test_decimal_becomes_float(self):
        row = self._rows([{"price": Decimal("19.99"), "count": Decimal("42")}])[0]
        assert row["price"] == 19.99
        assert isinstance(row["price"], float)
        assert row["count"] == 42.0

    def test_missing_values_become_none(self):
        """The old tool-level helper stringified NaT to "NaT"."""
        row = self._rows([{"ts": pd.NaT, "ratio": float("nan")}])[0]
        assert row["ts"] is None
        assert row["ratio"] is None

    def test_nested_containers_are_sanitized(self):
        """The old tool-level helper skipped list and dict values, which is how
        binary data still reached the serializer."""
        row = self._rows([{"payload": {"blob": b"\xff"}, "items": [b"\xff"]}])[0]
        assert row["payload"]["blob"].startswith(BINARY_PREFIX)
        assert row["items"][0].startswith(BINARY_PREFIX)

    def test_custom_type_uses_str(self):
        class CustomType:
            def __str__(self):
                return "custom_value"

        assert self._rows([{"data": CustomType()}])[0]["data"] == "custom_value"

    def test_preserves_json_serializable_types(self):
        rows = [
            {
                "str_val": "hello",
                "int_val": 42,
                "float_val": 3.14,
                "bool_val": True,
                "none_val": None,
                "list_val": [1, 2],
                "dict_val": {"a": 1},
            }
        ]
        assert self._rows(rows) == rows

    def test_empty_rows(self):
        assert self._rows([]) == []


class TestExecuteSqlOAuth2:
    """Tests for OAuth2 error handling in execute_sql."""

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_oauth2_redirect_error(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test that OAuth2RedirectError is caught and returns a clear message."""
        from superset.exceptions import OAuth2RedirectError

        mock_database = _mock_database()
        mock_database.execute.side_effect = OAuth2RedirectError(
            url="https://oauth.example.com/authorize",
            tab_id="test-tab-id",
            redirect_uri="https://superset.example.com/callback",
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT 1",
            "limit": 100,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is False
            assert "OAuth" in data["error"]
            assert "https://oauth.example.com/authorize" in data["error"]
            assert data["error_type"] == "OAUTH2_REDIRECT"

    @patch("superset.security_manager")
    @patch("superset.db")
    @pytest.mark.asyncio
    async def test_execute_sql_oauth2_error(
        self, mock_db, mock_security_manager, mcp_server
    ):
        """Test that OAuth2Error is caught and returns a clear message."""
        from superset.exceptions import OAuth2Error

        mock_database = _mock_database()
        mock_database.execute.side_effect = OAuth2Error(
            "Unable to determine the OAuth2 redirect URI."
        )
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
            mock_database
        )

        request = {
            "database_id": 1,
            "sql": "SELECT 1",
            "limit": 100,
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool("execute_sql", {"request": request})

            data = result.structured_content
            assert data["success"] is False
            assert "configuration" in data["error"]
            assert data["error_type"] == "OAUTH2_REDIRECT_ERROR"


class TestColumnInfoIsNullable:
    """Tests for ColumnInfo.is_nullable coercion (Athena returns 'UNKNOWN')."""

    def test_unknown_string_becomes_none(self):
        assert (
            ColumnInfo(name="c", type="int", is_nullable="UNKNOWN").is_nullable is None
        )

    def test_arbitrary_string_becomes_none(self):
        assert ColumnInfo(name="c", type="int", is_nullable="maybe").is_nullable is None

    def test_true_bool(self):
        assert ColumnInfo(name="c", type="int", is_nullable=True).is_nullable is True

    def test_false_bool(self):
        assert ColumnInfo(name="c", type="int", is_nullable=False).is_nullable is False

    def test_none(self):
        assert ColumnInfo(name="c", type="int", is_nullable=None).is_nullable is None

    def test_default_is_none(self):
        assert ColumnInfo(name="c", type="int").is_nullable is None

    def test_true_string(self):
        assert ColumnInfo(name="c", type="int", is_nullable="true").is_nullable is True

    def test_false_string(self):
        assert (
            ColumnInfo(name="c", type="int", is_nullable="false").is_nullable is False
        )

    def test_one_string(self):
        assert ColumnInfo(name="c", type="int", is_nullable="1").is_nullable is True

    def test_zero_string(self):
        assert ColumnInfo(name="c", type="int", is_nullable="0").is_nullable is False

    def test_integer_one(self):
        assert ColumnInfo(name="c", type="int", is_nullable=1).is_nullable is True

    def test_integer_zero(self):
        assert ColumnInfo(name="c", type="int", is_nullable=0).is_nullable is False

    def test_integer_two_becomes_none(self):
        assert ColumnInfo(name="c", type="int", is_nullable=2).is_nullable is None

    def test_model_validate_unknown(self):
        col = ColumnInfo.model_validate(
            {"name": "c", "type": "int", "is_nullable": "UNKNOWN"}
        )
        assert col.is_nullable is None


class TestDestructiveDDLBlocking:
    """Tests for destructive DDL blocking in execute_sql."""

    @pytest.fixture
    def ddl_mocks(self):
        """Common mock wiring for DDL blocking tests."""
        with (
            patch("superset.db") as mock_db,
            patch("superset.security_manager"),
        ):
            mock_database = _mock_database()
            mock_database.db_engine_spec.engine = "postgresql"
            query_chain = mock_db.session.query.return_value
            query_chain.filter_by.return_value.first.return_value = mock_database
            yield mock_database

    @pytest.mark.asyncio
    async def test_drop_table_blocked(self, ddl_mocks, mcp_server):
        """DROP TABLE is blocked before reaching the executor."""
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {"request": {"database_id": 1, "sql": "DROP TABLE birth_names"}},
            )
            data = result.structured_content
            assert data["success"] is False
            assert "Destructive DDL" in data["error"]
            assert "DROP" in data["error"]
            ddl_mocks.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_truncate_blocked(self, ddl_mocks, mcp_server):
        """TRUNCATE TABLE is blocked before reaching the executor."""
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {"request": {"database_id": 1, "sql": "TRUNCATE TABLE birth_names"}},
            )
            data = result.structured_content
            assert data["success"] is False
            assert "Destructive DDL" in data["error"]
            ddl_mocks.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_alter_table_blocked(self, ddl_mocks, mcp_server):
        """ALTER TABLE is blocked before reaching the executor."""
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {
                    "request": {
                        "database_id": 1,
                        "sql": "ALTER TABLE birth_names ADD COLUMN x INT",
                    }
                },
            )
            data = result.structured_content
            assert data["success"] is False
            assert "Destructive DDL" in data["error"]
            ddl_mocks.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_drop_in_multi_statement_blocked(self, ddl_mocks, mcp_server):
        """DROP TABLE hidden in a multi-statement query is blocked."""
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {
                    "request": {
                        "database_id": 1,
                        "sql": "DROP TABLE birth_names; SELECT 1",
                    }
                },
            )
            data = result.structured_content
            assert data["success"] is False
            assert "Destructive DDL" in data["error"]
            ddl_mocks.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_template_params_rendered_before_ddl_check(
        self, ddl_mocks, mcp_server
    ):
        """template_params={} must not skip Jinja rendering in the DDL guard.

        The executor renders templates whenever template_params is not None
        (including {}), so the guard must parse the same rendered SQL. With a
        truthiness check, SQL whose destructive statement is hidden inside a
        Jinja expression in a comment passes the guard unrendered and then
        renders and executes.
        """
        ddl_mocks.execute.return_value = _create_select_result(
            rows=[{"x": 1}], columns=["x"], original_sql="SELECT 1"
        )
        mock_tp = MagicMock()
        # The raw (unrendered) SQL below parses as a single, non-destructive
        # SELECT -- the Jinja expression sits inside a `--` comment. Only
        # after rendering does it become a second, destructive statement.
        mock_tp.process_template.return_value = (
            "SELECT 1;\n-- \nDROP TABLE important_table;"
        )

        with patch(
            "superset.jinja_context.get_template_processor",
            return_value=mock_tp,
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "execute_sql",
                    {
                        "request": {
                            "database_id": 1,
                            "sql": (
                                'SELECT 1 -- {{ "\\nDROP TABLE important_table; --" }}'
                            ),
                            "template_params": {},
                        }
                    },
                )
                data = result.structured_content
                assert data["success"] is False
                assert "Destructive DDL" in data["error"]
                mock_tp.process_template.assert_called_once()
                ddl_mocks.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_template_params_still_renders(self, ddl_mocks, mcp_server):
        """Omitting template_params must not skip rendering. The template is
        rendered once, and the guard and the executor use that rendered text.
        """
        sql = "SELECT * FROM logs WHERE msg = 'x'"
        ddl_mocks.execute.return_value = _create_select_result(
            rows=[{"msg": "x"}], columns=["msg"], original_sql=sql
        )

        with patch("superset.jinja_context.get_template_processor") as mock_get_tp:
            mock_get_tp.return_value.process_template.return_value = sql
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "execute_sql",
                    {"request": {"database_id": 1, "sql": sql}},
                )

        data = result.structured_content
        assert data["success"] is True
        mock_get_tp.return_value.process_template.assert_called_once_with(sql)
        # the executor runs the rendered text as-is instead of rendering again
        executed_sql, options = ddl_mocks.execute.call_args[0]
        assert executed_sql == sql
        assert options.template_params is None

    @pytest.mark.asyncio
    async def test_select_allowed(self, ddl_mocks, mcp_server):
        """SELECT queries pass through the DDL check."""
        ddl_mocks.execute.return_value = _create_select_result(
            rows=[{"x": 1}], columns=["x"], original_sql="SELECT 1"
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {"request": {"database_id": 1, "sql": "SELECT 1"}},
            )
            data = result.structured_content
            assert data["success"] is True
            ddl_mocks.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_insert_allowed(self, ddl_mocks, mcp_server):
        """INSERT queries pass through the DDL check (DML is allowed)."""
        ddl_mocks.execute.return_value = _create_dml_result(
            affected_rows=1,
            original_sql="INSERT INTO t VALUES (1)",
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {"request": {"database_id": 1, "sql": "INSERT INTO t VALUES (1)"}},
            )
            data = result.structured_content
            assert data["success"] is True
            ddl_mocks.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_parse_failure_blocks_query(self, ddl_mocks, mcp_server):
        """When SQL parsing fails, the query is blocked (fail-closed)."""
        import sys

        execute_sql_mod = sys.modules["superset.mcp_service.sql_lab.tool.execute_sql"]
        with patch.object(
            execute_sql_mod,
            "SQLScript",
            side_effect=Exception("parse error"),
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "execute_sql",
                    {"request": {"database_id": 1, "sql": "DROP TABLE birth_names"}},
                )
                data = result.structured_content
                assert data["success"] is False
                assert "could not be parsed" in data["error"]
                ddl_mocks.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_drop_table_blocked_mysql(self, ddl_mocks, mcp_server):
        """DROP TABLE is blocked for non-PostgreSQL dialects too."""
        ddl_mocks.db_engine_spec.engine = "mysql"

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {"request": {"database_id": 1, "sql": "DROP TABLE users"}},
            )
            data = result.structured_content
            assert data["success"] is False
            assert "Destructive DDL" in data["error"]
            ddl_mocks.execute.assert_not_called()

    @staticmethod
    def _notification_collector() -> tuple[list[str], Any]:
        notifications: list[str] = []

        async def log_handler(message: object) -> None:
            notifications.append(str(getattr(message, "data", message)))

        return notifications, log_handler

    @pytest.mark.asyncio
    async def test_parse_failure_hides_exception_text(self, ddl_mocks, mcp_server):
        """The DDL pre-check never sends the parser's exception text to ctx."""
        import sys

        leak_marker = "password=hunter2 host=db.internal"
        execute_sql_mod = sys.modules["superset.mcp_service.sql_lab.tool.execute_sql"]
        notifications, log_handler = self._notification_collector()
        with patch.object(
            execute_sql_mod,
            "SQLScript",
            side_effect=Exception(f"parse error {leak_marker}"),
        ):
            async with Client(mcp_server, log_handler=log_handler) as client:
                result = await client.call_tool(
                    "execute_sql",
                    {"request": {"database_id": 1, "sql": "SELECT 1"}},
                )
        data = result.structured_content
        assert data["success"] is False
        assert "could not be parsed" in data["error"]
        assert leak_marker not in str(data)
        assert not any(leak_marker in text for text in notifications)
        assert any(
            "DDL pre-check failed to parse SQL, blocking query" in text
            for text in notifications
        )
        ddl_mocks.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_execution_failure_hides_exception_text(self, ddl_mocks, mcp_server):
        """An unexpected execution failure is re-raised without ctx leaking it."""
        leak_marker = "password=hunter2 host=db.internal"
        ddl_mocks.execute.side_effect = RuntimeError(f"driver failure {leak_marker}")
        notifications, log_handler = self._notification_collector()
        async with Client(mcp_server, log_handler=log_handler) as client:
            # The raised error is rendered by the error-handling middleware.
            with pytest.raises(ToolError):
                await client.call_tool(
                    "execute_sql",
                    {"request": {"database_id": 1, "sql": "SELECT 1"}},
                )
        assert not any(leak_marker in text for text in notifications)
        assert any(
            "SQL execution failed" in text and "database_id=1" in text
            for text in notifications
        )

    @pytest.mark.parametrize("guest", [False, True])
    @pytest.mark.asyncio
    async def test_engine_error_reaches_signed_in_users_only(
        self, ddl_mocks, mcp_server, guest
    ):
        """The engine error of a failed query reaches signed-in users only.

        Embedded guests get the generic message, as from the HTTP API.
        """
        from superset.exceptions import SupersetGenericDBErrorException
        from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

        engine_error = "relation does not exist password=hunter2 host=db.internal"
        ddl_mocks.execute.side_effect = SupersetGenericDBErrorException(engine_error)
        notifications, log_handler = self._notification_collector()
        with patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ):
            async with Client(mcp_server, log_handler=log_handler) as client:
                with pytest.raises(ToolError):
                    await client.call_tool(
                        "execute_sql",
                        {"request": {"database_id": 1, "sql": "SELECT 1"}},
                    )
        reported = [text for text in notifications if "SQL execution failed" in text]
        assert reported
        if guest:
            assert not any(engine_error in text for text in notifications)
            assert all(str(GENERIC_ERROR_MESSAGE) in text for text in reported)
        else:
            assert all(
                f"SQL execution failed: {engine_error}" in text for text in reported
            )


def test_render_reads_partitions_in_the_selected_schema(app_context) -> None:
    """
    The one render MCP ``execute_sql`` checks and runs (``render_and_authorize_sql``)
    runs partition macros against the table in the request's catalog and
    schema, the one the access check qualified, not the table of the same name
    in the default schema.
    """
    from superset.db_engine_specs.presto import PrestoEngineSpec
    from superset.extensions import feature_flag_manager
    from superset.models.core import Database
    from superset.sql.parse import Table
    from superset.sqllab.utils import render_and_authorize_sql

    database = Database(database_name="presto_db", sqlalchemy_uri="presto://host/hive")
    sql = "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('t') }}'"
    with (
        patch("superset.security_manager", new_callable=MagicMock),
        patch("superset.jinja_context.security_manager", new_callable=MagicMock),
        patch.object(
            PrestoEngineSpec,
            "latest_partition",
            return_value=(["ds"], ["2024-01-01"]),
        ) as latest_partition,
        patch.object(
            feature_flag_manager,
            "get_feature_flags",
            return_value={"ENABLE_TEMPLATE_PROCESSING": True},
        ),
    ):
        rendered = render_and_authorize_sql(
            database, sql, {}, catalog="hive", schema="selected"
        )

    assert rendered == "SELECT * FROM t WHERE ds = '2024-01-01'"
    assert latest_partition.call_args.kwargs["table"] == Table("t", "selected", "hive")


class TestPostgresRound:
    """Only a missing floating-point ROUND signature permits a read-only retry."""

    @pytest.fixture
    def round_mocks(self) -> Iterator[Mock]:
        """Use the real engine spec with a deterministic execution result."""
        from superset.db_engine_specs.postgres import PostgresEngineSpec

        with patch("superset.db") as mock_db, patch("superset.security_manager"):
            database = _mock_database()
            database.backend = "postgresql"
            database.db_engine_spec = PostgresEngineSpec
            database.execute.return_value = _create_select_result(
                rows=[{"s": 1.5}], columns=["s"]
            )
            query_chain = mock_db.session.query.return_value
            query_chain.filter_by.return_value.first.return_value = database
            yield database

    def test_round_retry_schema_explains_rendered_values(self) -> None:
        """The saving guidance in the response schema must preserve templates."""
        from superset.mcp_service.sql_lab.schemas import ExecuteSqlResponse

        description = ExecuteSqlResponse.model_fields["rewritten_sql"].description
        assert description is not None
        assert "Saving freezes template values" in description
        assert "original template" in description

    @pytest.mark.parametrize("engine", ["postgresql", "greenplum"])
    async def test_missing_round_retries_postgres_and_greenplum(
        self, round_mocks: Mock, mcp_server: FastMCP, engine: str
    ) -> None:
        """The original query runs first, including on a Greenplum URI."""
        from superset.db_engine_specs.greenplum import GreenplumEngineSpec

        if engine == "greenplum":
            round_mocks.backend = engine
            round_mocks.db_engine_spec = GreenplumEngineSpec
        sql = "SELECT ROUND(SUM(sales), 2) AS s FROM t"
        round_mocks.execute.side_effect = [
            _create_error_result(
                "function round(double precision, integer) does not exist"
            ),
            _create_select_result(rows=[{"s": 1.5}], columns=["s"]),
        ]
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql", {"request": {"database_id": 1, "sql": sql}}
            )
        assert result.structured_content["success"] is True
        assert round_mocks.execute.call_count == 2
        assert round_mocks.execute.call_args_list[0].args[0] == sql
        assert (
            "ROUND(CAST(SUM(sales) AS DECIMAL), 2)"
            in round_mocks.execute.call_args_list[1].args[0]
        )
        assert (
            round_mocks.execute.call_args_list[0].args[1]
            == round_mocks.execute.call_args_list[1].args[1]
        )

    @pytest.mark.parametrize(
        "expression",
        [
            "SUM(sales)",
            "(sales::numeric(10,4))",
            "sales::numeric * 100",
        ],
    )
    async def test_successful_round_is_never_rewritten(
        self, round_mocks: Mock, mcp_server: FastMCP, expression: str
    ) -> None:
        """A scale-zero server reached through PostgreSQL keeps valid SQL."""
        sql = f"SELECT ROUND({expression}, 2) AS s FROM t"  # noqa: S608
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql", {"request": {"database_id": 1, "sql": sql}}
            )
        assert result.structured_content["success"] is True
        round_mocks.execute.assert_called_once()
        assert round_mocks.execute.call_args.args[0] == sql

    async def test_real_round_retry_widens_before_numeric(
        self, round_mocks: Mock, mcp_server: FastMCP
    ) -> None:
        """A real value must not lose digits in a direct real-to-numeric cast."""
        sql = "SELECT ROUND(SUM(sales), 2) AS s FROM t"
        round_mocks.execute.side_effect = [
            _create_error_result("function round(real, integer) does not exist"),
            _create_select_result(rows=[{"s": 1234567.88}], columns=["s"]),
        ]
        async with Client(mcp_server) as client:
            await client.call_tool(
                "execute_sql", {"request": {"database_id": 1, "sql": sql}}
            )
        assert round_mocks.execute.call_count == 2
        assert (
            "CAST(CAST(SUM(sales) AS DOUBLE PRECISION) AS DECIMAL)"
            in round_mocks.execute.call_args.args[0]
        )

    async def test_round_retry_discloses_original_and_reusable_sql(
        self, round_mocks: Mock, mcp_server: FastMCP
    ) -> None:
        """Keep the submitted SQL and disclose the retry separately from RLS/limits."""
        sql = "SELECT ROUND(SUM(sales), 2) AS s FROM t"
        calls = 0

        def execute(query: str, options: Any) -> QueryResult:
            """Return the SQL that execution received, like the real executor."""
            nonlocal calls
            calls += 1
            if calls == 1:
                return _create_error_result(
                    "function round(double precision, integer) does not exist"
                )
            return _create_select_result(
                rows=[{"s": 1.5}],
                columns=["s"],
                original_sql=query,
                executed_sql=query + " LIMIT 10",
            )

        round_mocks.execute.side_effect = execute
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql", {"request": {"database_id": 1, "sql": sql}}
            )
        response = result.structured_content
        assert calls == 2
        assert response["statements"][0]["original_sql"] == sql
        assert "CAST" in response["statements"][0]["executed_sql"]
        assert response["rewritten_sql"] == round_mocks.execute.call_args.args[0]
        assert "LIMIT 10" not in response["rewritten_sql"]
        assert "retry" in response["sql_rewrite_warning"].lower()
        assert "query history" in response["sql_rewrite_warning"]
        assert "freezes" not in response["sql_rewrite_warning"]

    @pytest.mark.parametrize(
        "sql",
        [
            "UPDATE t SET sales = ROUND(sales, 2)",
            "INSERT INTO t SELECT ROUND(sales, 2) FROM t",
            "SELECT ROUND(sales, 2) INTO new_t FROM t",
            "WITH changed AS (DELETE FROM t RETURNING sales) "
            "SELECT ROUND(sales, 2) FROM changed",
            "SELECT ROUND(sales, 2) FROM t; UPDATE t SET sales = 1",
            "SELECT 1; SELECT ROUND(sales, 2) FROM t",
            "SELECT nextval('seq'), ROUND(sales, 2) FROM t",
            "SELECT ROUND(sales, 2), ROUND(other, 2) FROM t",
        ],
    )
    async def test_round_retry_never_replays_mutations_or_ambiguous_scripts(
        self, round_mocks: Mock, mcp_server: FastMCP, sql: str
    ) -> None:
        """A retry must not replay a write, a script, or guess an operand's type."""
        round_mocks.allow_dml = True
        round_mocks.execute.return_value = _create_error_result(
            "function round(real, integer) does not exist"
        )
        async with Client(mcp_server) as client:
            await client.call_tool(
                "execute_sql", {"request": {"database_id": 1, "sql": sql}}
            )
        round_mocks.execute.assert_called_once()
        assert round_mocks.execute.call_args.args[0] == sql

    @pytest.mark.parametrize(
        "error",
        [
            "permission denied",
            "function round(numeric, text) does not exist",
            "function other(double precision, integer) does not exist",
        ],
    )
    async def test_other_errors_do_not_retry(
        self, round_mocks: Mock, mcp_server: FastMCP, error: str
    ) -> None:
        """Unrelated errors are returned without executing another query."""
        sql = "SELECT ROUND(SUM(sales), 2) FROM t"
        round_mocks.execute.return_value = _create_error_result(error)
        async with Client(mcp_server) as client:
            await client.call_tool(
                "execute_sql", {"request": {"database_id": 1, "sql": sql}}
            )
        round_mocks.execute.assert_called_once()
        assert round_mocks.execute.call_args.args[0] == sql

    @pytest.mark.parametrize("operand_type", ["double precision", "real"])
    @pytest.mark.parametrize("source", ["function_body", "quoted_error"])
    async def test_round_error_from_elsewhere_does_not_retry(
        self, round_mocks: Mock, mcp_server: FastMCP, operand_type: str, source: str
    ) -> None:
        """Only a missing signature in the submitted statement permits a retry."""
        signature = f"function round({operand_type}, integer) does not exist"
        error = (
            f"postgresql error: {signature}\n"
            "QUERY: SELECT round(1.5::float8, 2)\n"
            "CONTEXT: PL/pgSQL function f() line 2 at PERFORM\n"
            if source == "function_body"
            else "postgresql error: invalid input syntax for type integer: "
            f'"{signature}"'
        )
        sql = "SELECT ROUND(amount, 2), f() FROM t"
        round_mocks.execute.return_value = _create_error_result(error)
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql", {"request": {"database_id": 1, "sql": sql}}
            )
        round_mocks.execute.assert_called_once()
        assert result.structured_content["success"] is False
        assert result.structured_content["rewritten_sql"] is None

    @pytest.mark.parametrize(
        "sql, template_params",
        [
            ("SELECT ROUND({{ amount }}::float8, 2)", {"amount": 1.234}),
            ("SELECT ROUND({{ 1.234 }}::float8, 2)", None),
            ("{% set amount = 1.234 %}SELECT ROUND({{ amount }}::float8, 2)", None),
        ],
    )
    async def test_round_retry_warns_before_saving_rendered_templates(
        self,
        round_mocks: Mock,
        mcp_server: FastMCP,
        sql: str,
        template_params: dict[str, float] | None,
    ) -> None:
        """Saving a retry must disclose that rendered template values are frozen."""
        round_mocks.execute.side_effect = [
            _create_error_result(
                "postgresql error: function round(double precision, integer) "
                "does not exist"
            ),
            _create_select_result(rows=[{"s": 1.23}], columns=["s"]),
        ]
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {
                    "request": {
                        "database_id": 1,
                        "sql": sql,
                        "template_params": template_params,
                    }
                },
            )
        response = result.structured_content
        assert response["success"] is True
        assert round_mocks.execute.call_count == 2
        assert "1.234" in round_mocks.execute.call_args_list[0].args[0]
        assert "{{" not in response["rewritten_sql"]
        assert "1.234" in response["rewritten_sql"]
        assert response["statements"][0]["original_sql"] == sql
        warning = response["sql_rewrite_warning"]
        assert "rendered" in warning
        assert "freezes" in warning
        assert "original template" in warning

    async def test_round_retry_failure_is_not_retried_again(
        self, round_mocks: Mock, mcp_server: FastMCP
    ) -> None:
        """The retry is bounded even when the database repeats the same error."""
        round_mocks.execute.return_value = _create_error_result(
            "function round(double precision, integer) does not exist"
        )
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "execute_sql",
                {"request": {"database_id": 1, "sql": "SELECT ROUND(sales, 2) FROM t"}},
            )
        assert result.structured_content["success"] is False
        assert round_mocks.execute.call_count == 2
        assert result.structured_content["rewritten_sql"] is not None

    async def test_engine_capability_controls_round_retry(
        self, round_mocks: Mock, mcp_server: FastMCP
    ) -> None:
        """A PostgreSQL URI alone must not enable rewriting for another spec."""
        from superset.db_engine_specs.redshift import RedshiftEngineSpec

        round_mocks.db_engine_spec = RedshiftEngineSpec
        round_mocks.execute.return_value = _create_error_result(
            "function round(double precision, integer) does not exist"
        )
        sql = "SELECT ROUND(SUM(sales), 2) FROM t"
        async with Client(mcp_server) as client:
            await client.call_tool(
                "execute_sql", {"request": {"database_id": 1, "sql": sql}}
            )
        round_mocks.execute.assert_called_once()
        assert round_mocks.execute.call_args.args[0] == sql
