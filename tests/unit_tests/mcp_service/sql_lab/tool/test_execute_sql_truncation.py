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

"""execute_sql reports whether an explicit limit cut the result.

The executor caps the SQL at the limit it is given, so the tool asks for one
row past the caller's limit. The fake ``Database.execute`` below applies the
executor's documented cap, ``min(QueryOptions.limit, SQL_MAX_ROW)``, to a
20-row table, so each test checks the wire response a client reads.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock, patch

import pandas as pd
import pytest
from fastmcp import Client
from flask import current_app
from superset_core.queries.types import QueryOptions, QueryResult, StatementResult

from superset.mcp_service.app import mcp

TABLE_ROWS = 20


@pytest.fixture(autouse=True)
def _mock_auth() -> Any:
    with patch("superset.mcp_service.auth.get_user_from_request") as get_user:
        get_user.return_value = Mock(id=1, username="admin")
        yield


def _database(seen: list[QueryOptions]) -> Mock:
    from superset_core.queries.types import QueryStatus

    def execute(sql: str, options: QueryOptions) -> QueryResult:
        seen.append(options)
        cap = TABLE_ROWS
        if options.limit is not None:
            cap = options.limit
            if sql_max_row := current_app.config.get("SQL_MAX_ROW"):
                cap = min(cap, sql_max_row)
        rows = [{"n": n} for n in range(min(cap, TABLE_ROWS))]
        return QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[
                StatementResult(
                    original_sql=sql,
                    executed_sql=sql,
                    data=pd.DataFrame(rows, columns=["n"]),
                    row_count=len(rows),
                )
            ],
        )

    database = Mock(id=1, database_name="numbers", allow_dml=False)
    database.execute.side_effect = execute
    return database


async def _call(limit: int | None, sql_max_row: int | None = None) -> Any:
    seen: list[QueryOptions] = []
    database = _database(seen)
    with (
        patch("superset.security_manager"),
        patch("superset.db") as db,
        patch.dict(current_app.config, {"SQL_MAX_ROW": sql_max_row}),
    ):
        db.session.query.return_value.filter_by.return_value.first.return_value = (
            database
        )
        request: dict[str, Any] = {"database_id": 1, "sql": "SELECT n FROM numbers"}
        if limit is not None:
            request["limit"] = limit
        async with Client(mcp) as client:
            result = await client.call_tool("execute_sql", {"request": request})
    return result.structured_content, seen


@pytest.mark.asyncio
async def test_more_rows_than_limit_is_truncated(app_context: None) -> None:
    data, seen = await _call(limit=5)

    assert seen[0].limit == 6
    assert data["truncated"] is True
    assert data["row_limit"] == 5
    assert data["row_count"] == len(data["rows"]) == 5
    assert [row["n"] for row in data["rows"]] == [0, 1, 2, 3, 4]
    assert data["statements"][0]["truncated"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [TABLE_ROWS, TABLE_ROWS + 5])
async def test_every_matching_row_is_complete(app_context: None, limit: int) -> None:
    """A result that exactly fills the limit is complete when no probe row came."""
    data, seen = await _call(limit=limit)

    assert seen[0].limit == limit + 1
    assert data["truncated"] is False
    assert data["row_count"] == TABLE_ROWS
    assert data["statements"][0]["truncated"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("limit,sql_max_row", [(10, 5), (5, 5)])
async def test_server_row_cap_without_room_to_probe_is_unknown(
    app_context: None, limit: int, sql_max_row: int
) -> None:
    data, _ = await _call(limit=limit, sql_max_row=sql_max_row)

    assert data["truncated"] is None
    assert data["row_limit"] == sql_max_row
    assert data["row_count"] == sql_max_row
    assert data["statements"][0]["truncated"] is None


@pytest.mark.asyncio
async def test_server_row_cap_above_limit_still_probes(app_context: None) -> None:
    data, _ = await _call(limit=5, sql_max_row=10)

    assert data["truncated"] is True
    assert data["row_count"] == 5


@pytest.mark.asyncio
async def test_no_explicit_limit_is_not_probed(app_context: None) -> None:
    data, seen = await _call(limit=None)

    assert seen[0].limit is None
    assert data["truncated"] is False
    assert data["row_limit"] is None
    assert data["row_count"] == TABLE_ROWS


@pytest.mark.parametrize("engine_cut", [False, True])
@pytest.mark.parametrize(
    "data",
    [
        pd.DataFrame({"n": [1, 2]}),
        {"data": [{"n": 1}, {"n": 2}]},
        b'[{"n":1},{"n":2}]',
        b'{"data":[{"n":1},{"n":2}]}',
    ],
)
def test_probe_trim_across_statement_shapes(
    app_context: None, data: Any, engine_cut: bool
) -> None:
    """The extra row must never reach the caller, even after an engine cut."""
    from superset_core.queries.types import QueryStatus

    from superset.mcp_service.sql_lab.tool.execute_sql import (
        _data_to_statement_data,
        _resolve_row_probe,
    )

    stmt = StatementResult(
        "SELECT n", "SELECT n", data=data, row_count=2, truncated=engine_cut
    )
    result = QueryResult(status=QueryStatus.SUCCESS, statements=[stmt])
    assert _resolve_row_probe(result, 1, True) is True
    assert stmt.row_count == 1
    assert _data_to_statement_data(stmt.data).rows == [{"n": 1}]


@pytest.mark.parametrize("trailing_dml", [False, True])
@pytest.mark.parametrize("as_dict", [False, True])
def test_size_guard_updates_promoted_statement(
    trailing_dml: bool, as_dict: bool
) -> None:
    """The promoted result's statement flag follows size cuts, not trailing DML."""
    from copy import deepcopy

    from superset_core.queries.types import QueryStatus

    from superset.mcp_service.sql_lab.tool.execute_sql import _convert_to_response
    from superset.mcp_service.utils.response_size_utils import truncate_query_result

    statements = [
        StatementResult(
            original_sql="SELECT 1",
            executed_sql="SELECT 1",
            data=pd.DataFrame([{"n": 1}]),
            row_count=1,
        ),
        StatementResult(
            original_sql="SELECT payload FROM numbers",
            executed_sql="SELECT payload FROM numbers",
            data=pd.DataFrame([{"payload": "x" * 500} for _ in range(20)]),
            row_count=20,
        ),
    ]
    if trailing_dml:
        statements.append(
            StatementResult(
                original_sql="UPDATE numbers SET n = 1",
                executed_sql="UPDATE numbers SET n = 1",
                row_count=20,
            )
        )
    response = _convert_to_response(
        QueryResult(
            status=QueryStatus.SUCCESS,
            statements=statements,
        )
    )
    original = deepcopy(response.model_dump())
    wire = response.model_dump() if as_dict else response
    result, cut, _ = truncate_query_result(wire, 2500, tool_name="execute_sql")
    assert cut
    assert isinstance(result, dict)
    assert result["truncated"] is True
    assert result["statements"][1]["truncated"] is True
    assert result["statements"][0] == original["statements"][0]
    if trailing_dml:
        assert result["statements"][2] == original["statements"][2]
    assert (wire if isinstance(wire, dict) else wire.model_dump()) == original
    assert result["row_count"] == len(result["rows"])
    assert result["result_statement_index"] == 1
