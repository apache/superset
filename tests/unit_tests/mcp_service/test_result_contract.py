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
"""The opt-in result contract: classification table, wiring and client rules."""

from __future__ import annotations

from typing import Any

import mcp.types as mt
import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from pydantic import BaseModel, ConfigDict

from superset.mcp_service.middleware import (
    GlobalErrorHandlerMiddleware,
    LoggingMiddleware,
    ResponseSizeGuardMiddleware,
    ToolResultCompatibilityMiddleware,
)
from superset.mcp_service.result_contract import (
    advertise_result_contract,
    apply_result_contract,
    build_result_status,
    client_action,
    CLIENT_RULES,
    error_code_for,
    RESULT_CONTRACT_CAPABILITY,
    RESULT_CONTRACT_INSTRUCTIONS,
    RESULT_STATUS_META_KEY,
    ResultContractExceptionMiddleware,
    ResultContractMiddleware,
    schema_forbids_extra_properties,
)
from superset.mcp_service.semantic_layer.schemas import GetTableRequest
from superset.mcp_service.server import build_middleware_list
from superset.utils import json

ROWS = [{"region": "east", "count": 3}, {"region": "west", "count": 4}]
FILTERED = {"request": {"filters": [{"col": "region", "op": "==", "val": "east"}]}}


def _tool_result(payload: Any) -> ToolResult:
    return ToolResult(content=[mt.TextContent(type="text", text=json.dumps(payload))])


def _status(
    payload: dict[str, Any],
    tool: str = "query_dataset",
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return build_result_status(
        tool, arguments or {}, _tool_result(payload), json.loads(json.dumps(payload))
    )


# --- Classification table ----------------------------------------------------


@pytest.mark.parametrize(
    ("error_type", "code"),
    [
        ("QueryError", "query_failed"),
        ("DatabaseError", "query_failed"),
        ("ValidationError", "invalid_request"),
        ("ValueError", "invalid_request"),
        ("EmptyQuery", "invalid_request"),
        ("NotFound", "not_found"),
        ("TableNotFoundError", "not_found"),
        ("DataModelMetadataRestricted", "permission_denied"),
        ("PermissionDenied", "permission_denied"),
        ("OAuth2Redirect", "auth_required"),
        ("OAuth2Error", "auth_required"),
        ("InvalidQueryResult", "invalid_result"),
        ("InvalidGaugeResult", "invalid_result"),
        ("llm_rate_limit", "rate_limited"),
        ("time_budget", "timeout"),
        ("FilterNotApplied", "filter_not_applied"),
        ("InternalError", "internal_error"),
        ("DatasetExistsError", "invalid_request"),
        ("MetadataError", "tool_error"),
        ("InvalidDataError", "invalid_request"),
        (None, "tool_error"),
    ],
)
def test_error_codes_are_stable(error_type: Any, code: str) -> None:
    assert error_code_for(error_type) == code


@pytest.mark.parametrize(
    ("label", "tool", "arguments", "payload", "expected"),
    [
        (
            "rows-without-proof",
            "query_dataset",
            {},
            {"data": ROWS, "row_count": 2},
            {
                "status": "success",
                "error_code": None,
                "completeness": {
                    "status": "unknown",
                    "row_count": 2,
                    "row_limit": None,
                    "reasons": [],
                },
                "filters": {"status": "none_requested"},
            },
        ),
        (
            "verified-complete",
            "query_dataset",
            FILTERED,
            {
                "data": ROWS,
                "row_count": 2,
                "truncated": False,
                "filter_status": [{"col": "region", "op": "==", "status": "applied"}],
            },
            {
                "status": "success",
                "error_code": None,
                "completeness": {
                    "status": "complete",
                    "row_count": 2,
                    "row_limit": None,
                    "reasons": [],
                },
                "filters": {
                    "status": "verified",
                    "applied": ["region"],
                    "rejected": [],
                    "unresolved": [],
                },
            },
        ),
        (
            "no-rows",
            "query_dataset",
            {},
            {"data": [], "row_count": 0},
            {"status": "empty", "error_code": None},
        ),
        (
            "no-data-error",
            "get_chart_data",
            {},
            {"error": "No data", "error_type": "NoData"},
            {"status": "empty", "error_code": None},
        ),
        (
            "row-cut",
            "query_dataset",
            {"request": {"row_limit": 2}},
            {"data": ROWS, "row_count": 2, "truncated": True},
            {"status": "partial", "error_code": None},
        ),
        (
            "rejected-filter",
            "query_dataset",
            FILTERED,
            {
                "data": ROWS,
                "row_count": 2,
                "truncated": False,
                "filter_status": [{"col": "region", "op": "==", "status": "rejected"}],
            },
            {"status": "partial", "error_code": None},
        ),
        (
            "echoed-filter-is-unverified",
            "query_dataset",
            FILTERED,
            {"data": ROWS, "row_count": 2, "applied_filters": ["region"]},
            {"status": "success", "error_code": None},
        ),
        (
            "size-guard-cut",
            "get_dataset_info",
            {},
            {"id": 7, "_response_truncated": True},
            {
                "status": "partial",
                "error_code": None,
                "completeness": {
                    "status": "truncated",
                    "reasons": ["response_size_limit"],
                },
            },
        ),
        (
            "returned-query-error",
            "query_dataset",
            {},
            {"error": "boom", "error_type": "QueryError"},
            {"status": "failure", "error_code": "query_failed"},
        ),
        (
            "mutation-error",
            "update_chart",
            {},
            {"success": False, "error": {"error_type": "PermissionDenied"}},
            {"status": "failure", "error_code": "permission_denied"},
        ),
        (
            "sql-earlier-rows",
            "execute_sql",
            {},
            {
                "success": True,
                "rows": [],
                "row_count": 0,
                "statements": [{"data": {"rows": ROWS}}, {"data": None}],
            },
            {"status": "success", "error_code": None},
        ),
        (
            "sql-earlier-cut",
            "execute_sql",
            {},
            {
                "success": True,
                "rows": [],
                "row_count": 0,
                "statements": [{"data": {"rows": ROWS}, "truncated": True}],
            },
            {"status": "partial", "error_code": None},
        ),
        (
            "sql-no-row-result",
            "execute_sql",
            {},
            {"success": True, "rows": None, "affected_rows": 0},
            {"status": "success", "error_code": None},
        ),
        (
            "dashboard-secondary-cut",
            "get_dashboard_data",
            {},
            {
                "charts": [
                    {
                        "chart_id": 1,
                        "row_count": 1,
                        "total_rows": 1,
                        "queries": [{"row_count": 1, "total_rows": 2}],
                    }
                ]
            },
            {"status": "partial", "error_code": None},
        ),
        (
            "metadata-success",
            "get_dataset_info",
            {},
            {"id": 7, "table_name": "orders"},
            {"status": "success", "error_code": None},
        ),
        (
            "dashboard-partial",
            "get_dashboard_data",
            {},
            {
                "dashboard_id": 1,
                "row_count": 2,
                "charts": [
                    {"chart_id": 1, "error": "No data", "error_type": "NoData"},
                    {"chart_id": 2, "error": "failed", "error_type": "DataError"},
                ],
            },
            {"status": "partial", "error_code": None},
        ),
        (
            "dashboard-all-failed",
            "get_dashboard_data",
            {},
            {
                "dashboard_id": 1,
                "charts": [
                    {"chart_id": 2, "error": "failed", "error_type": "DataError"},
                ],
            },
            {"status": "failure", "error_code": "query_failed"},
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_classification_table(
    label: str,
    tool: str,
    arguments: dict[str, Any],
    payload: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    envelope = _status(payload, tool, arguments)
    assert envelope["contract_version"] == "1"
    for key, value in expected.items():
        assert envelope[key] == value, (label, key, envelope)


# --- Middleware wiring ---------------------------------------------------------


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int


def _server(
    *, search: bool = False, max_bytes: int = 50_000, structured: bool = False
) -> FastMCP:
    """Tools behind the stack ``build_middleware_list`` builds when enabled."""
    server = FastMCP("result-contract")

    @server.tool(output_schema=None)
    def query_dataset() -> dict[str, Any]:
        return {"data": ROWS, "row_count": 2}

    @server.tool(output_schema=None)
    def get_chart_data() -> dict[str, Any]:
        return {"error": "Query failed", "error_type": "QueryError"}

    @server.tool(output_schema=None)
    def generate_chart() -> dict[str, Any]:
        raise ToolError("chart could not be saved")

    @server.tool(output_schema=None)
    def get_dataset_info() -> dict[str, Any]:
        return {
            "id": 7,
            "columns": [{"column_name": f"c{i}", "x": "y" * 200} for i in range(400)],
        }

    @server.tool
    def get_catalog() -> _Closed:
        return _Closed(id=1)

    @server.tool
    def get_instance_info() -> str:
        return "plain text"

    middleware = build_middleware_list(
        result_contract_enabled=True, structured_output_enabled=structured
    )
    # The size guard is appended innermost, as run_server does.
    middleware.append(ResponseSizeGuardMiddleware(max_bytes=max_bytes))
    for item in middleware:
        server.add_middleware(item)
    if search:
        from superset.mcp_service.server import _apply_tool_search_transform

        _apply_tool_search_transform(server, {"strategy": "regex"})
    return server


async def _call(
    server: FastMCP, tool: str, search: bool = False
) -> tuple[Any, dict[str, Any] | None]:
    async with Client(server) as client:
        result = await client.call_tool(
            "call_tool" if search else tool,
            {"name": tool, "arguments": {}} if search else {},
            raise_on_error=False,
        )
    try:
        payload = json.loads(result.content[0].text)
    except ValueError:
        payload = None
    return result, payload


def test_disabled_by_default() -> None:
    from superset.mcp_service.mcp_config import MCP_RESULT_CONTRACT_ENABLED

    assert MCP_RESULT_CONTRACT_ENABLED is False
    assert not any(
        isinstance(item, (ResultContractMiddleware, ResultContractExceptionMiddleware))
        for item in build_middleware_list()
    )


def test_enabled_contract_wraps_the_stack() -> None:
    middleware = build_middleware_list(result_contract_enabled=True)
    assert isinstance(middleware[0], ResultContractMiddleware)
    assert isinstance(middleware[1], ToolResultCompatibilityMiddleware)
    assert isinstance(middleware[-1], ResultContractExceptionMiddleware)
    assert any(isinstance(item, LoggingMiddleware) for item in middleware)
    assert any(isinstance(item, GlobalErrorHandlerMiddleware) for item in middleware)


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_success_carries_one_envelope(search: bool) -> None:
    result, payload = await _call(_server(search=search), "query_dataset", search)
    assert result.is_error is False
    assert payload is not None
    assert payload["result_status"] == {
        "contract_version": "1",
        "status": "success",
        "error_code": None,
        "completeness": {
            "status": "unknown",
            "row_count": 2,
            "row_limit": None,
            "reasons": [],
        },
        "filters": {"status": "none_requested"},
    }
    assert result.meta[RESULT_STATUS_META_KEY] == payload["result_status"]
    # Added once even though a proxy call runs the chain twice.
    assert result.content[0].text.count('"result_status"') == 1


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_returned_error_is_an_mcp_tool_error(search: bool) -> None:
    result, payload = await _call(_server(search=search), "get_chart_data", search)
    assert result.is_error is True
    assert payload is not None
    assert payload["result_status"]["status"] == "failure"
    assert payload["result_status"]["error_code"] == "query_failed"


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_raised_error_keeps_text_and_reports_status_in_meta(
    search: bool,
) -> None:
    result, payload = await _call(_server(search=search), "generate_chart", search)
    assert result.is_error is True
    assert payload is None
    assert "chart could not be saved" in result.content[0].text
    assert result.meta[RESULT_STATUS_META_KEY]["status"] == "failure"


async def test_size_guard_cut_is_partial() -> None:
    result, payload = await _call(_server(max_bytes=5_000), "get_dataset_info")
    status = result.meta[RESULT_STATUS_META_KEY]
    if payload is not None and payload.get("_response_truncated"):
        assert status["status"] == "partial"
        assert status["completeness"]["reasons"] == ["response_size_limit"]
    else:
        # The guard refused instead of trimming: a failure with its own code.
        assert status == {
            "contract_version": "1",
            "status": "failure",
            "error_code": "response_size_limit",
        }


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_closed_output_schema_keeps_envelope_out_of_structured_content(
    search: bool,
) -> None:
    result, payload = await _call(
        _server(search=search, structured=True), "get_catalog", search
    )
    assert result.structured_content == {"id": 1}
    assert payload is not None
    assert payload["result_status"] == {
        "contract_version": "1",
        "status": "success",
        "error_code": None,
    }
    assert result.meta[RESULT_STATUS_META_KEY] == payload["result_status"]
    assert "result_status" not in (result.structured_content or {})
    assert schema_forbids_extra_properties(_Closed.model_json_schema())


async def test_plain_text_result_is_unchanged() -> None:
    result, payload = await _call(_server(), "get_instance_info")
    assert payload is None
    assert result.content[0].text == "plain text"
    assert result.meta[RESULT_STATUS_META_KEY]["status"] == "success"


# --- Client discovery and rules ------------------------------------------------


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_client_detects_the_contract_at_initialize(mode: str) -> None:
    server = _server()
    advertise_result_contract(server)
    advertise_result_contract(server)
    async with Client(server, mode=mode) as client:
        capabilities = client.server_capabilities
        instructions = client.instructions
    assert capabilities is not None
    capability = (capabilities.experimental or {})[RESULT_CONTRACT_CAPABILITY]
    assert capability["contract_version"] == "1"
    assert capability["result_key"] == "result_status"
    assert capability["meta_key"] == RESULT_STATUS_META_KEY
    assert capability["statuses"] == ["success", "empty", "partial", "failure"]
    assert "query_failed" in capability["error_codes"]
    assert capability["client_rules"] == CLIENT_RULES
    assert (instructions or "").count(RESULT_CONTRACT_INSTRUCTIONS) == 1


def _env(status: str, **fields: Any) -> dict[str, Any]:
    return {"contract_version": "1", "status": status, "error_code": None, **fields}


UNKNOWN = {"status": "unknown", "row_count": 2, "row_limit": 10, "reasons": []}
COMPLETE = {"status": "complete", "row_count": 2, "row_limit": 10, "reasons": []}
CUT = {**UNKNOWN, "status": "truncated", "reasons": ["row_limit"]}
NO_FILTERS = {"status": "none_requested"}
UNVERIFIED = {"status": "unverified", "applied": [], "rejected": [], "unresolved": []}


@pytest.mark.parametrize(
    ("envelope", "strict", "action", "reasons"),
    [
        (_env("success", completeness=COMPLETE), False, "continue", []),
        ({**_env("failure"), "error_code": "query_failed"}, False, "block",
         ["query_failed"]),
        (_env("failure"), True, "block", ["tool_error"]),
        (_env("partial", completeness=CUT), False, "warn", ["row_limit"]),
        (_env("partial", completeness=CUT), True, "block", ["row_limit"]),
        (_env("partial", filters={**UNVERIFIED, "status": "verified",
                                  "rejected": ["x"]}),
         False, "warn", ["filters_rejected"]),
        (_env("partial"), False, "warn", ["partial"]),
        (_env("success", completeness=UNKNOWN), False, "warn",
         ["completeness_unknown"]),
        (_env("success", completeness=UNKNOWN), True, "block",
         ["completeness_unknown"]),
        (_env("success", filters=UNVERIFIED), False, "warn", ["filters_unverified"]),
        (_env("success", filters=UNVERIFIED), True, "block", ["filters_unverified"]),
        (_env("empty", completeness=COMPLETE, filters=NO_FILTERS), False,
         "continue", ["no_rows"]),
        (None, False, "warn", ["no_result_status"]),
        (None, True, "block", ["no_result_status"]),
        ({**_env("success"), "contract_version": "2"}, True, "block",
         ["no_result_status"]),
    ],
)  # fmt: skip
def test_client_rules_are_deterministic(
    envelope: Any, strict: bool, action: str, reasons: list[str]
) -> None:
    assert client_action(envelope, strict=strict) == (action, reasons)


def test_client_rules_over_the_fixture_corpus() -> None:
    """No missed failure and no false block in reporting mode; strict mode
    never lets a failure through."""
    corpus: list[tuple[dict[str, Any], dict[str, Any], bool]] = [
        ({}, {"data": ROWS, "row_count": 2}, False),
        (
            FILTERED,
            {
                "data": ROWS,
                "row_count": 2,
                "truncated": False,
                "filter_status": [{"col": "region", "op": "==", "status": "applied"}],
            },
            False,
        ),
        ({}, {"data": [], "row_count": 0}, False),
        ({}, {"error": "No data", "error_type": "NoData"}, False),
        ({}, {"data": ROWS, "row_count": 2, "truncated": True}, False),
        (FILTERED, {"data": ROWS, "row_count": 2}, False),
        ({}, {"data": ROWS, "row_count": 2, "_response_truncated": True}, False),
        ({}, {"success": False, "error": "x"}, True),
        *(
            ({}, {"error": "failed", "error_type": error_type}, True)
            for error_type in (
                "QueryError",
                "DatabaseError",
                "ValidationError",
                "PermissionDenied",
                "OAuth2Redirect",
                "time_budget",
                "NotFound",
                "InternalError",
                "InvalidQueryResult",
                "FilterNotApplied",
                None,
            )
        ),
    ]
    missed, false_blocks, strict_missed = [], [], []
    for index, (arguments, payload, failed) in enumerate(corpus):
        envelope = _status(payload, "query_dataset", arguments)
        action, _ = client_action(envelope)
        strict_action, _ = client_action(envelope, strict=True)
        if failed and action != "block":
            missed.append(index)
        if not failed and action == "block":
            false_blocks.append(index)
        if failed and strict_action != "block":
            strict_missed.append(index)
    assert (missed, false_blocks, strict_missed) == ([], [], [])


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_calendar_date_filters_are_not_reported_as_absent(search: bool) -> None:
    """Raw date aliases must count as filters before model normalization."""
    from superset.mcp_service.server import _apply_tool_search_transform

    server = FastMCP("calendar-filter-contract")

    @server.tool(output_schema=None)
    def get_table(request: GetTableRequest) -> dict[str, Any]:
        assert request.time_range
        return {"data": ROWS, "row_count": 2}

    for middleware in build_middleware_list(result_contract_enabled=True):
        server.add_middleware(middleware)
    if search:
        _apply_tool_search_transform(server, {"strategy": "regex"})
    arguments = {
        "request": {
            "dataset_id": 1,
            "start_date": "2025-01-01",
            "end_date": "2025-01-02",
        }
    }
    async with Client(server) as client:
        result = await client.call_tool(
            "call_tool" if search else "get_table",
            {"name": "get_table", "arguments": arguments} if search else arguments,
        )
    envelope = result.meta[RESULT_STATUS_META_KEY]
    assert envelope["filters"]["status"] == "unverified"
    assert "filters_unverified" in client_action(envelope, strict=True)[1]


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_secondary_chart_query_truncation_is_partial(search: bool) -> None:
    """A complete primary query cannot hide rows cut from another query."""
    from superset.mcp_service.chart.tool.get_chart_data import _build_query_results
    from superset.mcp_service.server import _apply_tool_search_transform

    queries = _build_query_results(
        [
            {"colnames": ["count"], "data": [{"count": 1}], "rowcount": 1},
            {
                "colnames": ["count"],
                "data": [{"count": 2}, {"count": 3}],
                "rowcount": 2,
            },
        ],
        limit=1,
    )
    assert queries is not None
    server = FastMCP("multi-query-contract")

    @server.tool(output_schema=None)
    def get_chart_data() -> dict[str, Any]:
        return {
            "data": [{"count": 1}],
            "row_count": 1,
            "total_rows": 1,
            "query_results": [query.model_dump() for query in queries],
        }

    for middleware in build_middleware_list(result_contract_enabled=True):
        server.add_middleware(middleware)
    if search:
        _apply_tool_search_transform(server, {"strategy": "regex"})
    result, payload = await _call(server, "get_chart_data", search)
    assert result.is_error is False
    assert payload is not None
    envelope = payload["result_status"]
    assert envelope["status"] == "partial"
    assert envelope["completeness"]["status"] == "truncated"
    assert envelope["completeness"]["reasons"] == ["row_limit"]
    assert client_action(envelope) == ("warn", ["row_limit"])


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_nonempty_secondary_chart_query_is_not_empty(search: bool) -> None:
    """The primary query is an alias, not the whole multi-query result."""
    from superset.mcp_service.chart.tool.get_chart_data import _build_query_results
    from superset.mcp_service.server import _apply_tool_search_transform

    queries = _build_query_results(
        [
            {"colnames": ["count"], "data": [], "rowcount": 0},
            {"colnames": ["count"], "data": [{"count": 2}], "rowcount": 1},
        ],
        limit=None,
    )
    assert queries is not None
    server = FastMCP("multi-query-empty-contract")

    @server.tool(output_schema=None)
    def get_chart_data() -> dict[str, Any]:
        return {
            "data": [],
            "row_count": 0,
            "total_rows": 0,
            "query_results": [query.model_dump() for query in queries],
        }

    for middleware in build_middleware_list(result_contract_enabled=True):
        server.add_middleware(middleware)
    if search:
        _apply_tool_search_transform(server, {"strategy": "regex"})
    result, payload = await _call(server, "get_chart_data", search)
    assert result.is_error is False
    assert payload is not None
    envelope = payload["result_status"]
    assert envelope["status"] == "success"
    assert "no_rows" not in client_action(envelope)[1]


@pytest.mark.parametrize("structured_status", [True, False])
def test_existing_text_envelope_is_reclassified(structured_status: bool) -> None:
    """Replace stale text status while respecting closed structured schemas."""
    payload = {
        "error": "query failed",
        "error_type": "QueryError",
        "result_status": {"contract_version": "1", "status": "success"},
    }
    original = ToolResult(
        content=[mt.TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload,
    )
    result = apply_result_contract(
        "query_dataset", {}, original, structured_status=structured_status
    )
    envelope = result.meta[RESULT_STATUS_META_KEY]
    assert envelope["status"] == "failure"
    assert json.loads(result.content[0].text)["result_status"] == envelope
    assert result.is_error
    if structured_status:
        assert result.structured_content["result_status"] == envelope
    else:
        assert result.structured_content == {
            key: value for key, value in payload.items() if key != "result_status"
        }
    assert original.structured_content == payload
    assert payload["result_status"] == {"contract_version": "1", "status": "success"}
    repeated = apply_result_contract(
        "query_dataset", {}, result, structured_status=structured_status
    )
    assert repeated.content == result.content
    assert repeated.meta == result.meta
    assert repeated.structured_content == result.structured_content


@pytest.mark.parametrize("strict, action", [(False, "warn"), (True, "block")])
def test_empty_result_retains_uncertainty_rules(strict: bool, action: str) -> None:
    """No rows does not establish completeness or prove filter enforcement."""
    envelope = _env("empty", completeness=UNKNOWN, filters=UNVERIFIED)
    assert client_action(envelope, strict=strict) == (
        action,
        ["completeness_unknown", "filters_unverified", "no_rows"],
    )


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (
            {"widgets": [{"row_count": 2, "rows": ROWS[:1], "truncated": True}]},
            "rows_not_returned",
        ),
        ({"widgets": [], "skipped_count": 2}, "widgets_skipped"),
        ({"widgets": [], "unread_count": 1}, "widgets_unread"),
        ({"widgets": [{"error": "Query failed"}, {"rows": ROWS}]}, "widget_failed"),
    ],
)
@pytest.mark.parametrize("strict", [False, True])
def test_canvas_partial_data_warns_reporting_client(
    payload: dict[str, Any], reason: str, strict: bool
) -> None:
    """Known missing Canvas data must not be silently usable for reporting."""
    envelope = _status(payload, "get_canvas_data", {"max_rows": 1})

    assert envelope["status"] == "partial"
    assert envelope["completeness"]["status"] == "truncated"
    assert reason in envelope["completeness"]["reasons"]
    assert client_action(envelope, strict=strict) == (
        "block" if strict else "warn",
        [reason],
    )


def test_canvas_without_coverage_evidence_remains_unknown() -> None:
    """Returned widget rows do not establish source-query completeness."""
    envelope = _status({"widgets": [{"row_count": 2, "rows": ROWS}]}, "get_canvas_data")

    assert envelope["status"] == "success"
    assert envelope["completeness"]["status"] == "unknown"
    assert client_action(envelope, strict=True) == ("block", ["completeness_unknown"])


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("count", [1, 2])
def test_all_failed_canvas_blocks_reporting(strict: bool, count: int) -> None:
    """No usable widget result must block, just like an all-failed dashboard."""
    payload = {"widgets": [{"error": "Query failed"} for _ in range(count)]}
    result = apply_result_contract("get_canvas_data", {}, _tool_result(payload))
    envelope = result.meta[RESULT_STATUS_META_KEY]
    assert result.is_error
    assert envelope["status"] == "failure"
    assert client_action(envelope, strict=strict) == ("block", ["tool_error"])


@pytest.mark.parametrize("tool", ["get_chart_data", "get_dashboard_data"])
@pytest.mark.parametrize("reported", [False, True])
def test_ignored_filter_keys_are_partial(tool: str, reported: bool) -> None:
    """Known ignored keys remain rejected alongside engine filter outcomes."""
    chart = {
        "ignored_extra_form_data_keys": ["time_range", "adhoc_filters", "time_range"]
    }
    payload: dict[str, Any] = (
        {"charts": [chart]} if tool == "get_dashboard_data" else chart
    )
    if reported:
        payload["filter_status"] = [{"col": "region", "status": "applied"}]
    envelope = _status(payload, tool, {"extra_form_data": {"time_range": "Last week"}})
    assert envelope["status"] == "partial"
    assert envelope["filters"] == {
        "status": "unverified",
        "applied": ["region"] if reported else [],
        "rejected": ["adhoc_filters", "time_range"],
        "unresolved": [],
    }
    assert "filters_rejected" in client_action(envelope)[1]
    assert client_action(envelope, strict=True)[0] == "block"


@pytest.mark.parametrize(
    ("chart", "charts_truncated", "expected"),
    [
        ({"truncated": False}, False, "complete"),
        ({"truncated": False, "queries": [{"truncated": False}]}, False, "complete"),
        ({"truncated": False, "queries": [{"truncated": True}]}, False, "unknown"),
        ({"truncated": False, "queries": [{}]}, False, "unknown"),
        ({}, False, "unknown"),
        ({"truncated": True}, False, "unknown"),
        ({"truncated": False}, None, "unknown"),
        ({"truncated": False}, True, "truncated"),
    ],
)
def test_dashboard_completeness_requires_every_query(
    chart: dict[str, Any], charts_truncated: bool | None, expected: str
) -> None:
    """Only explicit coverage for every returned chart/query proves completeness."""
    payload = {"charts": [chart], "charts_truncated": charts_truncated}
    envelope = _status(payload, "get_dashboard_data")
    assert envelope["completeness"]["status"] == expected
    assert (
        client_action(envelope, strict=True)[0]
        == {
            "complete": "continue",
            "unknown": "block",
            "truncated": "block",
        }[expected]
    )


@pytest.mark.parametrize(
    ("error_type", "code"),
    [("ServerBusy", "rate_limited"), ("TIME_RANGE_LIMIT_ERROR", "invalid_request")],
)
def test_returned_capacity_and_time_range_errors(error_type: str, code: str) -> None:
    """Returned preview capacity and query validation errors use stable codes."""
    envelope = _status({"error_type": error_type, "error": "Request failed"})
    assert envelope["error_code"] == code
    assert client_action(envelope, strict=True) == ("block", [code])


@pytest.mark.parametrize(
    "tool, key",
    [
        ("get_chart_data", None),
        ("get_dashboard_data", "charts"),
        ("get_canvas_data", "widgets"),
    ],
)
@pytest.mark.parametrize("transport", ["text", "structured", "union"])
@pytest.mark.parametrize(
    "payload, failed",
    [
        ({"error_type": "NoData", "error": "No rows"}, False),
        ({"error_type": "NoDataError", "error": "No rows"}, False),
        ({"permission_denied": True}, True),
        ({"success": False, "error_type": None}, True),
        ({"error": "Query failed"}, True),
        ({"data": [], "warnings": ["No preview"]}, False),
    ],
)
def test_cache_and_contract_share_failure_semantics(
    tool: str, key: str | None, transport: str, payload: dict[str, Any], failed: bool
) -> None:
    """Caching and reporting agree for returned errors, no rows and warnings."""
    from superset.mcp_service.caching import is_failed_tool_result

    payload = {key: [payload]} if key else payload
    result = _tool_result(payload)
    if transport != "text":
        result.structured_content = (
            {"result": payload} if transport == "union" else payload
        )
    assert is_failed_tool_result(result) is failed
    assert (_status(payload, tool)["status"] == "failure") is failed


@pytest.mark.parametrize(
    "tool, key", [("get_dashboard_data", "charts"), ("get_canvas_data", "widgets")]
)
@pytest.mark.parametrize("no_rows_type", ["NoData", "NoDataError"])
@pytest.mark.parametrize("transport", ["text", "structured", "union"])
def test_empty_and_failed_children_are_partial(
    tool: str, key: str, no_rows_type: str, transport: str
) -> None:
    """An empty query is a usable outcome beside a failed query, not total failure."""
    from superset.mcp_service.caching import is_failed_tool_result

    payload = {
        key: [
            {"error": "No rows", "error_type": no_rows_type},
            {"error": "Query failed", "error_type": "QueryError"},
        ]
    }
    result = _tool_result(payload)
    if transport != "text":
        result.structured_content = (
            {"result": payload} if transport == "union" else payload
        )
    # Partial for the client, but still retried rather than cached.
    assert is_failed_tool_result(result)
    assert _status(payload, tool)["status"] == "partial"


@pytest.mark.parametrize("completeness", ["truncated", "unknown"])
@pytest.mark.parametrize("strict", [False, True])
def test_reporting_consistently_handles_incomplete_coverage(
    completeness: str, strict: bool
) -> None:
    """Known and possible cuts both block strict reporting, but warn otherwise."""
    envelope = (
        _status({"data": ROWS, "truncated": True})
        if completeness == "truncated"
        else _status({"data": ROWS})
    )
    assert client_action(envelope, strict=strict)[0] == ("block" if strict else "warn")


def test_advertised_truncation_rule_matches_strict_client_action() -> None:
    """Initialize must advertise the same truncation policy as the client."""
    rules = CLIENT_RULES["completeness"]
    assert (
        rules["truncated"]
        == rules["unknown"]
        == {"reporting": "warn", "strict": "block"}
    )


def test_documented_filter_shapes_match_contract() -> None:
    """Examples cover optional filter lists without teaching direct key access."""
    import re
    from pathlib import Path

    docs = (
        Path(__file__).parents[3] / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text()
    section = docs.split("### Result status contract", 1)[1].split(
        "### Error Sanitization", 1
    )[0]
    examples = [
        json.loads(block)
        for block in re.findall(r"```json\n(.*?)\n```", section, re.DOTALL)
    ]
    minimal = [example for example in examples if set(example) == {"filters"}]
    assert minimal == [
        {"filters": _status({"data": ROWS})["filters"]},
        {"filters": _status({"data": ROWS}, arguments=FILTERED)["filters"]},
    ]


@pytest.mark.parametrize(
    "tool", ["get_dataset_info", "get_chart_info", "get_dashboard_info"]
)
def test_documented_truncated_info_shape_matches_contract(tool: str) -> None:
    """Non-data truncation examples must match the reduced completeness shape."""
    import re
    from pathlib import Path

    docs = (
        Path(__file__).parents[3] / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text()
    section = docs.split("### Result status contract", 1)[1].split(
        "### Error Sanitization", 1
    )[0]
    examples = [
        json.loads(block)
        for block in re.findall(r"```json\n(.*?)\n```", section, re.DOTALL)
    ]
    envelope = _status({"_response_truncated": True}, tool=tool)
    assert {"result_status": envelope} in examples
    assert "row_count" not in envelope["completeness"]
    assert "row_limit" not in envelope["completeness"]
    assert "filters" not in envelope
    assert client_action(envelope, strict=True) == ("block", ["response_size_limit"])
    assert "`completeness` and `filters` are present for data tools only" not in section


@pytest.mark.parametrize("requirement", ["dependency", "cache", "middleware-table"])
def test_result_contract_rollout_documentation(requirement: str) -> None:
    """Keep rollout prerequisites and default-off cache semantics visible."""
    from pathlib import Path

    docs = (
        Path(__file__).parents[3] / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text()
    if requirement == "dependency":
        section = docs.split("### Result status contract", 1)[1].split(
            "### Error Sanitization", 1
        )[0]
        assert "https://github.com/apache/superset/pull/48351" in section
        assert "must land first" in section
        assert "strict reporting mode blocks" in section
    elif requirement == "cache":
        row = next(
            line
            for line in docs.splitlines()
            if line.startswith("| `MCP_RESULT_CONTRACT_ENABLED`")
        )
        assert "Even when disabled" in row
        assert "all-empty" in row
        assert "failed-plus-empty chart, dashboard, and Canvas" in row
        assert "bypass caching" in row
    else:
        section = docs.split("### Middleware Pipeline", 1)[1]
        rows = section.split("\n\n", 3)[2].splitlines()
        assert len(rows) > 2
        widths = {tuple(map(len, row.split("|"))) for row in rows}
        assert len(widths) == 1


def test_result_contract_is_documented_as_experimental() -> None:
    """Warn adopters that the opt-in contract is not a stable client API."""
    from pathlib import Path

    docs = (
        Path(__file__).parents[3] / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text()
    section = docs.split("### Result status contract", 1)[1].split(
        "### Error Sanitization", 1
    )[0]
    assert "This opt-in contract is experimental" in section
    assert "not a stable client API" in section


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
@pytest.mark.parametrize(
    "message,code",
    [
        ("The tool declined this request", "tool_error"),
        ("MCP tool timed out after 30 seconds", "timeout"),
    ],
)
async def test_tool_authored_chained_error_keeps_its_contract_code(
    search: bool, message: str, code: str
) -> None:
    """A deliberate ToolError must not inherit its implementation cause's code."""
    server = FastMCP("chained-error-contract")

    @server.tool(output_schema=None)
    def get_instance_info() -> dict[str, Any]:
        """Raise a client-facing error from an unrelated implementation error."""
        raise ToolError(message) from ValueError("internal conversion failure")

    for middleware in build_middleware_list(result_contract_enabled=True):
        server.add_middleware(middleware)
    if search:
        from superset.mcp_service.server import _apply_tool_search_transform

        _apply_tool_search_transform(server, {"strategy": "regex"})
    result, _ = await _call(server, "get_instance_info", search)
    assert result.is_error
    assert message in result.content[0].text
    assert result.meta[RESULT_STATUS_META_KEY]["error_code"] == code


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize(
    "tool,payload",
    [
        ("query_dataset", {"data": [{"value": ""}], "row_count": 1}),
        ("get_dataset_info", {"id": 7, "description": ""}),
        ("get_chart_sql", {"sql": ""}),
        ("get_chart_preview", {"content": {"type": "png", "data": ""}}),
        ("update_chart", {"chart": {"id": 7}, "success": True, "message": ""}),
    ],
)
async def test_size_guard_budgets_the_result_contract(
    search: bool, structured: bool, tool: str, payload: dict[str, Any]
) -> None:
    """A payload below the limit must still fit after contract decoration."""
    from copy import deepcopy

    from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

    payload = deepcopy(payload)
    padding = "x" * (4_950 - get_response_size_bytes(payload))
    if tool == "query_dataset":
        payload["data"][0]["value"] = padding
    elif tool == "get_chart_preview":
        payload["content"]["data"] = padding
    else:
        payload[
            {
                "get_dataset_info": "description",
                "get_chart_sql": "sql",
                "update_chart": "message",
            }[tool]
        ] = padding
    assert get_response_size_bytes(payload) == 4_950
    server = FastMCP("contract-size-budget")

    @server.tool(name=tool, output_schema=None)
    def near_limit_result() -> dict[str, Any]:
        """Return a result that fits only before adding its contract."""
        return payload

    for middleware in build_middleware_list(
        result_contract_enabled=True, structured_output_enabled=structured
    ):
        server.add_middleware(middleware)
    server.add_middleware(
        ResponseSizeGuardMiddleware(max_bytes=5_000, png_max_bytes=5_000)
    )
    if search:
        from superset.mcp_service.server import _apply_tool_search_transform

        _apply_tool_search_transform(server, {"strategy": "regex"})
    result, returned = await _call(server, tool, search)
    assert len(result.content[0].text.encode("utf-8")) <= 5_000
    status = result.meta[RESULT_STATUS_META_KEY]
    if result.is_error:
        assert tool != "update_chart"
        assert status["error_code"] == "response_size_limit"
    else:
        assert returned is not None
        assert get_response_size_bytes(returned) <= 5_000
        assert status["status"] == "partial"
        assert returned["result_status"] == status
        if tool == "update_chart":
            assert returned["chart"]["id"] == 7
            assert returned["success"] is True


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_discovery_size_budget_includes_result_contract(search: bool) -> None:
    """The separate discovery serializer must budget the final envelope too."""
    payload: dict[str, Any] = {
        "native_filters": [
            {
                "id": "filter",
                "available_values": {
                    "status": "complete",
                    "values": [""],
                    "reason": None,
                },
            }
        ],
        "filter_value_discovery": {"scope": "filter_selection"},
    }
    values = payload["native_filters"][0]["available_values"]["values"]
    values[0] = "x" * (4_950 - len(json.dumps(payload).encode("utf-8")))
    server = FastMCP("discovery-contract-budget")

    @server.tool(output_schema=None)
    def get_dashboard_info() -> dict[str, Any]:
        """Return one exact value that cannot be shortened to make it fit."""
        return payload

    for middleware in build_middleware_list(result_contract_enabled=True):
        server.add_middleware(middleware)
    server.add_middleware(ResponseSizeGuardMiddleware(max_bytes=5_000))
    if search:
        from superset.mcp_service.server import _apply_tool_search_transform

        _apply_tool_search_transform(server, {"strategy": "regex"})
    result, returned = await _call(server, "get_dashboard_info", search)
    assert not result.is_error
    assert len(result.content[0].text.encode("utf-8")) <= 5_000
    assert returned is not None
    choices = returned["native_filters"][0]["available_values"]
    assert choices["values"] == []
    assert choices["status"] == "truncated"
    assert choices["reason"] == "response_limit"
    assert values[0]  # The tool's original exact value was not mutated.


@pytest.mark.parametrize("enabled,excluded", [(False, False), (True, True)])
async def test_contract_size_budget_preserves_disabled_and_excluded_tools(
    enabled: bool, excluded: bool
) -> None:
    """Decoration must not introduce a size guard where one is disabled."""
    from superset.mcp_service.utils.response_size_utils import (
        response_size_payload_transform,
    )

    payload = {"data": [{"value": "x" * 4_900}], "row_count": 1}
    server = FastMCP("optional-contract-budget")

    @server.tool(output_schema=None)
    def query_dataset() -> dict[str, Any]:
        """Return near-limit data without trimming in either opt-out mode."""
        return payload

    for middleware in build_middleware_list(result_contract_enabled=enabled):
        server.add_middleware(middleware)
    server.add_middleware(
        ResponseSizeGuardMiddleware(
            max_bytes=5_000, excluded_tools=["query_dataset"] if excluded else []
        )
    )
    result, returned = await _call(server, "query_dataset")
    assert not result.is_error
    assert returned is not None
    assert returned["data"] == payload["data"]
    assert ("result_status" in returned) is enabled
    assert "result_status" not in payload
    assert response_size_payload_transform.get() is None


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_contract_still_classifies_fastmcp_wrapped_causes(search: bool) -> None:
    """Only the framework's wrapper is transparent to the result contract."""
    server = FastMCP("framework-error-contract")

    @server.tool(output_schema=None)
    def get_instance_info() -> dict[str, Any]:
        """Raise an ordinary exception that FastMCP wraps before middleware."""
        raise ValueError("invalid input")

    for middleware in build_middleware_list(result_contract_enabled=True):
        server.add_middleware(middleware)
    if search:
        from superset.mcp_service.server import _apply_tool_search_transform

        _apply_tool_search_transform(server, {"strategy": "regex"})
    result, _ = await _call(server, "get_instance_info", search)
    assert result.is_error
    assert result.meta[RESULT_STATUS_META_KEY]["error_code"] == "invalid_request"


@pytest.mark.parametrize("search", [False, True], ids=["direct", "call-tool"])
async def test_size_guard_budgets_data_dependent_filter_evidence(search: bool) -> None:
    """Filter names make envelope overhead variable, not a fixed reservation."""
    from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

    column = "filter_column_" * 100
    payload: dict[str, Any] = {
        "data": [{"value": ""}],
        "row_count": 1,
        "filter_status": [{"col": column, "status": "applied"}],
    }
    payload["data"][0]["value"] = "x" * (4_726 - get_response_size_bytes(payload))
    assert get_response_size_bytes(payload) == 4_726
    server = FastMCP("filter-evidence-budget")

    @server.tool(output_schema=None)
    def query_dataset() -> dict[str, Any]:
        """Return a small payload with a large filter-evidence envelope."""
        return payload

    for middleware in build_middleware_list(result_contract_enabled=True):
        server.add_middleware(middleware)
    server.add_middleware(ResponseSizeGuardMiddleware(max_bytes=5_000))
    if search:
        from superset.mcp_service.server import _apply_tool_search_transform

        _apply_tool_search_transform(server, {"strategy": "regex"})
    result, returned = await _call(server, "query_dataset", search)
    assert not result.is_error
    assert len(result.content[0].text.encode("utf-8")) <= 5_000
    assert returned is not None
    assert returned["result_status"]["filters"]["applied"] == [column]
    assert returned["result_status"]["status"] == "partial"
    assert "result_status" not in payload


@pytest.mark.parametrize("arguments", [{}, {"request": {}}])
@pytest.mark.parametrize("filtered", [True, False])
def test_dashboard_scope_filters_require_evidence(
    arguments: dict[str, Any], filtered: bool
) -> None:
    """Implicit dashboard filters need evidence just like explicit filters."""
    envelope = _status(
        {
            "charts": [
                {"filtered": False, "row_count": 1, "truncated": False},
                {"filtered": filtered, "row_count": 1, "truncated": False},
            ],
            "charts_truncated": False,
        },
        "get_dashboard_data",
        arguments,
    )
    assert envelope["filters"]["status"] == (
        "unverified" if filtered else "none_requested"
    )
    assert client_action(envelope, strict=True)[0] == (
        "block" if filtered else "continue"
    )


@pytest.mark.parametrize("structured", [False, True])
async def test_documented_classification_fallback_matches_client_rules(
    structured: bool,
) -> None:
    """Preserved unclassified results require an explicit client warning or block."""
    from pathlib import Path
    from unittest.mock import patch

    server = FastMCP("classification-fallback")
    payload = {"data": ROWS}
    original = _tool_result(payload)
    if structured:
        original.structured_content = payload

    @server.tool(output_schema=None)
    def query_dataset() -> ToolResult:
        """Return data even when envelope classification is unavailable."""
        return original

    server.add_middleware(ResultContractMiddleware())
    with patch(
        "superset.mcp_service.result_contract.apply_result_contract",
        side_effect=RuntimeError("classification unavailable"),
    ):
        async with Client(server) as client:
            result = await client.call_tool("query_dataset", {}, raise_on_error=False)

    assert json.loads(result.content[0].text) == payload
    assert result.structured_content == (payload if structured else None)
    assert RESULT_STATUS_META_KEY not in (result.meta or {})
    assert client_action(None) == ("warn", ["no_result_status"])
    assert client_action(None, strict=True) == ("block", ["no_result_status"])

    docs = (
        Path(__file__).parents[3] / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text()
    section = docs.split("### Result status contract", 1)[1].split(
        "### Error Sanitization", 1
    )[0]
    for description in (section, RESULT_CONTRACT_INSTRUCTIONS):
        assert "classification fails" in description
        assert "without an envelope" in description
        assert "warn" in description
        assert "block" in description
        assert "every json tool result" not in description.lower()


@pytest.mark.parametrize(
    "entry",
    [
        None,
        {},
        {"col": "region"},
        {"col": "region", "status": "other"},
        {"col": 1, "status": "applied"},
        {"col": "region", "status": []},
    ],
)
@pytest.mark.parametrize("include_valid", [False, True])
def test_malformed_filter_evidence_is_unverified(
    entry: Any, include_valid: bool
) -> None:
    """Malformed evidence cannot verify either all or part of a filter report."""
    statuses = [{"col": "region", "status": "applied"}] if include_valid else []
    statuses.append(entry)
    envelope = _status(
        {"data": ROWS, "truncated": False, "filter_status": statuses},
        arguments=FILTERED,
    )
    assert envelope["filters"]["status"] == "unverified"
    assert client_action(envelope, strict=True) == ("block", ["filters_unverified"])


@pytest.mark.parametrize(
    "widgets",
    [
        [],
        [{}],
        [{"row_count": 2, "rows": ROWS}],
        [{"row_count": 2, "rows": ROWS, "truncated": False}],
    ],
)
def test_canvas_top_level_false_does_not_prove_source_coverage(
    widgets: list[dict[str, Any]],
) -> None:
    """Canvas response and widget row caps do not measure source-query coverage."""
    envelope = _status({"widgets": widgets, "truncated": False}, "get_canvas_data")
    assert envelope["completeness"]["status"] == "unknown"
    assert client_action(envelope, strict=True)[0] == "block"
