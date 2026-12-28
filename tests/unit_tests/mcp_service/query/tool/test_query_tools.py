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


import logging
from unittest.mock import MagicMock, patch

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import TextContent
from pydantic import ValidationError

from superset.commands.exceptions import CommandException
from superset.mcp_service.app import mcp
from superset.mcp_service.middleware import ToolResultCompatibilityMiddleware
from superset.mcp_service.query.schemas import (
    ListQueriesRequest,
    QueryFilter,
    QueryInfo,
)
from superset.utils import json
from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)


class TestQueryFilterSchema:
    """Tests for QueryFilter schema — filterable columns."""

    def test_invalid_filter_column_rejected(self):
        """Columns not in the Literal set must be rejected."""
        with pytest.raises(ValidationError):
            QueryFilter(col="not_a_real_column", opr="eq", value="test")

    def test_valid_status_filter_accepted(self):
        """status is a valid filter column."""
        f = QueryFilter(col="status", opr="eq", value="success")
        assert f.col == "status"

    def test_valid_database_id_filter_accepted(self):
        """database_id is a valid filter column."""
        f = QueryFilter(col="database_id", opr="eq", value=1)
        assert f.col == "database_id"

    def test_valid_schema_filter_accepted(self):
        """schema is a valid filter column."""
        f = QueryFilter(col="schema", opr="eq", value="public")
        assert f.col == "schema"

    def test_valid_user_id_filter_accepted(self):
        """user_id filter enables admin-level filtering by user."""
        f = QueryFilter(col="user_id", opr="eq", value=42)
        assert f.col == "user_id"

    def test_valid_start_time_filter_accepted(self):
        """start_time filter enables time-range queries."""
        f = QueryFilter(col="start_time", opr="gt", value=1700000000.0)
        assert f.col == "start_time"

    def test_start_time_filter_rejects_iso_string(self):
        """start_time is numeric; ISO strings would raise a DB DataError."""
        with pytest.raises(ValidationError, match="must be numeric"):
            QueryFilter(col="start_time", opr="gte", value="2026-11-12T00:00:00")

    def test_start_time_filter_coerces_numeric_string(self):
        f = QueryFilter(col="start_time", opr="gt", value="1700000000")
        assert f.value == 1700000000.0

    def test_start_time_filter_validates_list_values(self):
        with pytest.raises(ValidationError):
            QueryFilter(col="start_time", opr="in", value=[1700000000, "yesterday"])

    @pytest.mark.parametrize("opr", ["is_null", "is_not_null"])
    @pytest.mark.parametrize("value", ["", True])
    def test_start_time_null_operators_skip_value_coercion(self, opr, value):
        """is_null/is_not_null ignore the value, so it is left as given."""
        f = QueryFilter(col="start_time", opr=opr, value=value)
        assert f.value == value
        assert isinstance(f.value, type(value))

    @pytest.mark.parametrize("col", ["database_id", "user_id"])
    @pytest.mark.parametrize("value", ["abc", "", "1.5", "1e3", "1_000", 1.5, True])
    def test_id_filter_rejects_non_integer(self, col, value):
        """Integer columns; PostgreSQL raises DataError/ProgrammingError on these."""
        with pytest.raises(ValidationError, match="filter_value_not_integer_id"):
            QueryFilter(col=col, opr="eq", value=value)

    @pytest.mark.parametrize("col", ["database_id", "user_id"])
    @pytest.mark.parametrize(
        ("value", "expected"), [(7, 7), ("7", 7), (" 7 ", 7), ("-1", -1), (7.0, 7)]
    )
    def test_id_filter_coerces_integer_values(self, col, value, expected):
        f = QueryFilter(col=col, opr="eq", value=value)
        assert f.value == expected
        assert type(f.value) is int

    @pytest.mark.parametrize("opr", ["in", "nin"])
    def test_id_filter_validates_list_values(self, opr):
        assert QueryFilter(col="database_id", opr=opr, value=["1", 2]).value == [1, 2]
        with pytest.raises(ValidationError, match="filter_value_not_integer_id"):
            QueryFilter(col="database_id", opr=opr, value=[1, "abc"])

    @pytest.mark.parametrize("opr", ["is_null", "is_not_null"])
    def test_id_null_operators_skip_value_coercion(self, opr):
        f = QueryFilter(col="user_id", opr=opr, value="")
        assert f.value == ""

    @pytest.mark.parametrize("opr", ["sw", "ew", "ct", "like", "ilike"])
    def test_id_pattern_operators_keep_text_values(self, opr):
        """Pattern operators match text, as they did before; values pass through."""
        f = QueryFilter(col="database_id", opr=opr, value="1")
        assert f.value == "1"


@pytest.mark.parametrize("col", ["database_id", "user_id"])
async def test_id_filter_error_names_reason_on_the_wire(col):
    """The middleware exposes the server-owned reason, not the generic text."""
    server = FastMCP("id-filter-validation")
    server.add_middleware(ToolResultCompatibilityMiddleware())

    def validate(request: ListQueriesRequest) -> str:
        """Validate a request without executing a tool."""
        return "ok"

    server.tool(validate)
    bad_value = "not-an-id-xyz"
    async with Client(server) as client:
        result = await client.call_tool_mcp(
            "validate",
            {"request": {"filters": [{"col": col, "opr": "eq", "value": bad_value}]}},
        )
    assert result.isError is True
    message = " ".join(
        block.text for block in result.content if isinstance(block, TextContent)
    )
    assert "Filter value must be an integer ID for this column" in message
    assert "Invalid value; check the field schema" not in message
    assert bad_value not in message


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_rejects_non_integer_database_id(mock_list, mcp_server):
    """A non-numeric ID is refused before the DAO builds any SQL."""
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError):
            await client.call_tool(
                "list_queries",
                {
                    "request": {
                        "filters": [{"col": "database_id", "opr": "eq", "value": "abc"}]
                    }
                },
            )
    mock_list.assert_not_called()


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_passes_integer_ids_to_dao(mock_list, mcp_server):
    """Integer strings reach the DAO as ints, so PostgreSQL compares integers."""
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:
        await client.call_tool(
            "list_queries",
            {
                "request": {
                    "filters": [
                        {"col": "database_id", "opr": "eq", "value": "3"},
                        {"col": "user_id", "opr": "in", "value": ["4", 5]},
                    ]
                }
            },
        )
    filters = mock_list.call_args.kwargs["column_operators"]
    values = {f.col: f.value for f in filters}
    assert values["database_id"] == 3
    assert values["user_id"] == [4, 5]


async def test_start_time_filter_error_names_reason_on_the_wire():
    """The middleware exposes the server-owned reason, not the generic text."""
    server = FastMCP("start-time-validation")
    server.add_middleware(ToolResultCompatibilityMiddleware())

    def validate(request: ListQueriesRequest) -> str:
        """Validate a request without executing a tool."""
        return "ok"

    server.tool(validate)
    iso_value = "2026-11-12T00:00:00"
    async with Client(server) as client:
        result = await client.call_tool_mcp(
            "validate",
            {
                "request": {
                    "filters": [{"col": "start_time", "opr": "gte", "value": iso_value}]
                }
            },
        )
    assert result.isError is True
    message = " ".join(
        block.text for block in result.content if isinstance(block, TextContent)
    )
    assert "start_time must be a numeric epoch timestamp in milliseconds" in message
    assert "Invalid value; check the field schema" not in message
    assert iso_value not in message


def create_mock_query(
    query_id: int = 1,
    sql: str = "SELECT * FROM table",
    executed_sql: str | None = None,
    status: str = "success",
    start_time: float = 1700000000.0,
    end_time: float = 1700000001.0,
    rows: int = 100,
    database_id: int = 1,
    schema: str = "public",
    catalog: str | None = None,
    tab_name: str = "SQL Lab 1",
    error_message: str | None = None,
    client_id: str = "abc123",
    user_id: int | None = 1,
) -> MagicMock:
    """Factory function to create mock query objects with sensible defaults."""
    query = MagicMock()
    query.id = query_id
    query.sql = sql
    query.executed_sql = executed_sql
    query.status = status
    query.start_time = start_time
    query.end_time = end_time
    query.rows = rows
    query.database_id = database_id
    query.schema = schema
    query.catalog = catalog
    query.tab_name = tab_name
    query.error_message = error_message
    query.client_id = client_id
    query.limit = 1000
    query.progress = 100
    query.changed_on = None
    query.user_id = user_id
    return query


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture(autouse=True)
def mock_auth():
    """Mock authentication for all tests."""
    from unittest.mock import Mock, patch

    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_user = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_basic(mock_list, mcp_server):
    """Test basic query listing functionality."""
    query = create_mock_query()
    query._mapping = {
        "id": query.id,
        "sql": query.sql,
        "status": query.status,
        "start_time": query.start_time,
        "database_id": query.database_id,
        "schema": query.schema,
    }
    mock_list.return_value = ([query], 1)
    async with Client(mcp_server) as client:
        request = ListQueriesRequest(page=1, page_size=10)
        result = await client.call_tool(
            "list_queries", {"request": request.model_dump()}
        )
        assert result.content is not None
        data = json.loads(result.content[0].text)
        assert data["queries"] is not None
        assert len(data["queries"]) == 1
        assert data["queries"][0]["id"] == 1
        assert data["queries"][0]["status"] == "success"


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_with_status_filter(mock_list, mcp_server):
    """Test query listing with status filter."""
    query = create_mock_query(status="failed", error_message="Syntax error")
    query._mapping = {
        "id": query.id,
        "sql": query.sql,
        "status": query.status,
        "error_message": query.error_message,
    }
    mock_list.return_value = ([query], 1)
    async with Client(mcp_server) as client:
        request = ListQueriesRequest(
            page=1,
            page_size=10,
            filters=[
                {"col": "status", "opr": "eq", "value": "failed"},
            ],
        )
        result = await client.call_tool(
            "list_queries", {"request": request.model_dump()}
        )
        assert result.content is not None
        data = json.loads(result.content[0].text)
        assert data["queries"] is not None
        assert len(data["queries"]) == 1
        assert data["queries"][0]["status"] == "failed"


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_default_page_size(mock_list, mcp_server):
    """Test that default page size is 25 for query history."""
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:
        result = await client.call_tool("list_queries", {})
        assert result.content is not None
        data = json.loads(result.content[0].text)
        assert data["page_size"] == 25


def test_list_queries_request_rejects_both_search_and_filters():
    """Cannot use search and filters simultaneously."""
    with pytest.raises(ValidationError):
        ListQueriesRequest(
            search="test",
            filters=[{"col": "status", "opr": "eq", "value": "success"}],
        )


@patch("superset.daos.query.QueryDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_query_info_basic(mock_find, mcp_server):
    """Test basic get query info functionality."""
    query = create_mock_query()
    mock_find.return_value = query
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_query_info", {"request": {"identifier": 1}}
        )
        assert result.content is not None
        data = json.loads(result.content[0].text)
        assert data["id"] == 1
        assert data["status"] == "success"
        assert data["database_id"] == 1


@patch("superset.daos.query.QueryDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_query_info_not_found(mock_find, mcp_server):
    """Test get query info when query does not exist."""
    mock_find.return_value = None
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_query_info", {"request": {"identifier": 999}}
        )
        assert result.structured_content["error_type"] == "not_found"


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_empty(mock_list, mcp_server):
    """Test query listing returns empty list when no results."""
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:
        request = ListQueriesRequest(page=1, page_size=10)
        result = await client.call_tool(
            "list_queries", {"request": request.model_dump()}
        )
        assert result.content is not None
        data = json.loads(result.content[0].text)
        assert data["queries"] == []
        assert data["count"] == 0
        assert data["total_count"] == 0


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_pagination_info(mock_list, mcp_server):
    """Test that pagination info is correctly returned."""
    queries = [create_mock_query(query_id=i) for i in range(1, 4)]
    for q in queries:
        q._mapping = {"id": q.id, "sql": q.sql, "status": q.status}
    mock_list.return_value = (queries, 100)
    async with Client(mcp_server) as client:
        request = ListQueriesRequest(page=1, page_size=3)
        result = await client.call_tool(
            "list_queries", {"request": request.model_dump()}
        )
        data = json.loads(result.content[0].text)
        assert data["total_count"] == 100
        assert data["page_size"] == 3
        assert data["has_next"] is True
        assert data["has_previous"] is False


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_default_order_is_changed_on_desc(mock_list, mcp_server):
    """Test that default ordering is changed_on descending."""
    mock_list.return_value = ([], 0)
    async with Client(mcp_server) as client:
        result = await client.call_tool("list_queries", {})
        assert result.content is not None
        mock_list.assert_called_once()
        call_kwargs = mock_list.call_args
        assert call_kwargs.kwargs.get("order_column") == "changed_on"
        assert call_kwargs.kwargs.get("order_direction") == "desc"


@patch("superset.daos.query.QueryDAO.list")
@pytest.mark.asyncio
async def test_list_queries_select_columns_projects_fields(mock_list, mcp_server):
    """select_columns limits which fields appear in each query result."""
    query = create_mock_query()
    query._mapping = {"id": query.id, "status": query.status}
    mock_list.return_value = ([query], 1)
    async with Client(mcp_server) as client:
        request = ListQueriesRequest(
            page=1, page_size=10, select_columns=["id", "status"]
        )
        result = await client.call_tool(
            "list_queries", {"request": request.model_dump()}
        )
        data = json.loads(result.content[0].text)
        assert data["queries"] is not None
        q = data["queries"][0]
        assert set(q.keys()) == {"id", "status"}
        assert q["id"] == 1
        assert q["status"] == "success"


@pytest.mark.asyncio
async def test_list_queries_invalid_order_column_raises(mcp_server):
    """order_column not in SORTABLE_QUERY_COLUMNS must be rejected."""
    request = ListQueriesRequest(page=1, page_size=10, order_column="tab_name")
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError, match="Invalid order_column"):
            await client.call_tool("list_queries", {"request": request.model_dump()})


@patch("superset.daos.query.QueryDAO.find_by_id")
@pytest.mark.asyncio
async def test_get_query_info_internal_error(mock_find, mcp_server):
    """When an unexpected exception is raised, get_query_info returns InternalError."""
    mock_find.side_effect = RuntimeError("unexpected db failure")
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_query_info", {"request": {"identifier": 1}}
        )
        data = json.loads(result.content[0].text)
        assert data["error_type"] == "InternalError"
        assert "unexpected db failure" not in data["error"]
        assert data["error"].startswith("Failed to get query info: ")


_LEAK_MARKER = "password=hunter2 host=db.internal"


_TOOL_ERROR_CASES = pytest.mark.parametrize(
    ("dao_target", "tool_name", "arguments", "summary", "raises"),
    [
        (
            "superset.daos.query.QueryDAO.find_by_id",
            "get_query_info",
            {"request": {"identifier": 1}},
            "Failed to get query info",
            False,
        ),
        (
            "superset.daos.query.QueryDAO.list",
            "list_queries",
            {},
            "Failed to list queries",
            True,
        ),
    ],
)


@_TOOL_ERROR_CASES
@pytest.mark.asyncio
async def test_tool_errors_hide_exception_text(
    mcp_server, dao_target, tool_name, arguments, summary, raises
):
    """Exception text goes to the server log, never to the client."""
    notifications: list[str] = []

    async def log_handler(message: object) -> None:
        notifications.append(str(getattr(message, "data", message)))

    with patch(dao_target, side_effect=RuntimeError(_LEAK_MARKER)):
        async with Client(mcp_server, log_handler=log_handler) as client:
            if raises:
                # The tool re-raises; rendering the raised error is the job
                # of the error-handling middleware, not of the tool.
                with pytest.raises(ToolError):
                    await client.call_tool(tool_name, arguments)
            else:
                result = await client.call_tool(tool_name, arguments)
                response = result.content[0].text
                assert _LEAK_MARKER not in response
                data = json.loads(response)
                assert data["error_type"] == "InternalError"
                assert data["error"].startswith(f"{summary}: ")
                assert "logged on the server" in data["error"]

    assert not any(_LEAK_MARKER in text for text in notifications)
    assert any(
        summary in text and "logged on the server" in text for text in notifications
    )


@pytest.mark.parametrize("guest", [False, True])
@_TOOL_ERROR_CASES
@pytest.mark.asyncio
async def test_tool_errors_report_superset_message_to_signed_in_users_only(
    mcp_server, dao_target, tool_name, arguments, summary, raises, guest
):
    """A Superset exception's message reaches signed-in users, not guests."""
    notifications: list[str] = []

    async def log_handler(message: object) -> None:
        notifications.append(str(getattr(message, "data", message)))

    with (
        patch(dao_target, side_effect=CommandException(_LEAK_MARKER)),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
    ):
        async with Client(mcp_server, log_handler=log_handler) as client:
            if raises:
                with pytest.raises(ToolError):
                    await client.call_tool(tool_name, arguments)
                texts = list(notifications)
            else:
                result = await client.call_tool(tool_name, arguments)
                data = json.loads(result.content[0].text)
                assert data["error_type"] == "InternalError"
                texts = [*notifications, data["error"]]

    reported = [text for text in texts if summary in text]
    assert reported
    if guest:
        assert not any(_LEAK_MARKER in text for text in texts)
        assert all(str(GENERIC_ERROR_MESSAGE) in text for text in reported)
    else:
        assert all(f"{summary}: {_LEAK_MARKER}" in text for text in reported)


@pytest.mark.parametrize("field", ["start_time", "end_time"])
def test_query_info_time_fields_are_described_in_milliseconds(field):
    """Query stores epoch milliseconds (now_as_float); the schema must say so."""
    description = QueryInfo.model_fields[field].description
    assert "milliseconds" in description
    assert "(seconds since epoch)" not in description
