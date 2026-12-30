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

"""Dashboard-scope filters are strict: the engine must report them applied.

A dataset Jinja template that reads a filter value can drop it from the query.
The scope header is invisible to the model, so it cannot opt into
``strict_filters``; the scope's own filters are strict by construction.
"""

import importlib
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastmcp import Client, FastMCP

from superset.mcp_service.app import mcp
from superset.mcp_service.dashboard_scope import (
    MCPDashboardFilterNotAppliedError,
    MCPDashboardScopeError,
    raise_for_unapplied_scope,
)
from superset.mcp_service.dataset.schemas import (
    QueryDatasetFilter,
    QueryDatasetFilterStatus,
    QueryDatasetRequest,
)
from superset.mcp_service.semantic_layer.schemas import GetTableRequest
from superset.utils import json
from tests.unit_tests.mcp_service.test_dashboard_scope import (
    _dataset,
    _rewrite,
    CHART_SCOPE,
    CLIENT_A,
    dashboard,
    encode,
    mock_auth,  # noqa: F401
    scope_header,
)

query_dataset_module = importlib.import_module(
    "superset.mcp_service.dataset.tool.query_dataset"
)
get_table_module = importlib.import_module(
    "superset.mcp_service.semantic_layer.tool.get_table"
)

ROWS = [{"count": 4242}]
TIME_BOUNDS = {"from_dttm": 1, "to_dttm": 2}
# What the engine reports for each way a dataset can treat the scope filter.
APPLIED = {"applied_filters": [{"column": "client"}], **TIME_BOUNDS}
TEMPLATE_DROPS_FILTER = {"applied_template_filters": ["client"], **TIME_BOUNDS}
TEMPLATE_NOT_REPORTED: dict[str, Any] = {**TIME_BOUNDS}
TIME_RANGE_ONLY_SCOPE = {
    "version": 1,
    "dashboard_id": 7,
    "chart_filters": {"11": {"time_range": "Last week"}},
}


@pytest.fixture
def mcp_server() -> FastMCP:
    """Expose the real MCP tool registry."""
    return mcp


def _engine_result(report: dict[str, Any]) -> dict[str, Any]:
    """Build a warehouse result with explicit filter evidence."""
    return {
        "queries": [
            {
                "data": ROWS,
                "colnames": ["count"],
                "coltypes": [0],
                "rowcount": 1,
                **report,
            }
        ]
    }


@contextmanager
def engine(report: dict[str, Any]) -> Iterator[None]:
    """Run the real tool and scope hook; stand in only for the warehouse."""
    dataset = _dataset()
    with (
        patch(
            "superset.mcp_service.dataset.dataset_utils.resolve_dataset",
            return_value=dataset,
        ),
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch.object(
            query_dataset_module, "user_can_view_data_model_metadata", return_value=True
        ),
        patch.object(
            get_table_module, "user_can_view_data_model_metadata", return_value=True
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=_engine_result(report),
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        yield


async def _call(
    server: FastMCP, tool: str, request: dict[str, Any], scope: Any = CHART_SCOPE
) -> Any:
    """Invoke a public tool with a dashboard scope header."""
    request = {"dataset_id": 3, "metrics": ["count"], **request}
    with scope_header(encode(scope)), dashboard([11]):
        async with Client(server) as client:
            return await client.call_tool(
                tool, {"request": request}, raise_on_error=False
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["query_dataset", "get_table"])
@pytest.mark.parametrize(
    "report",
    [
        TEMPLATE_DROPS_FILTER,
        TEMPLATE_NOT_REPORTED,
        {"rejected_filters": [{"column": "client", "reason": "not_in_datasource"}]},
    ],
)
async def test_scope_filter_the_engine_did_not_apply_is_refused(
    mcp_server: FastMCP,
    mock_auth: MagicMock,  # noqa: F811
    tool: str,
    report: dict[str, Any],
) -> None:
    """A template that drops the filter returns no rows, as an error result."""
    with engine(report):
        result = await _call(mcp_server, tool, {}, scope=_client_only_scope())

    text = result.content[0].text
    assert result.is_error
    assert "filter_not_applied" in text
    assert "client IN was" in text
    assert "get_chart_data" in text
    # The rows the engine returned never reach the caller.
    assert "4242" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["query_dataset", "get_table"])
async def test_scope_filter_the_engine_applied_returns_scoped_rows(
    mcp_server: FastMCP,
    mock_auth: MagicMock,  # noqa: F811
    tool: str,
) -> None:
    """Confirmed dashboard filters allow rows through both dataset tools."""
    with engine(APPLIED):
        result = await _call(mcp_server, tool, {}, scope=_client_only_scope())

    assert not result.is_error
    payload = json.loads(result.content[0].text)
    assert payload["data"] == ROWS
    if tool == "query_dataset":
        statuses = {(f["col"], f["status"]) for f in payload["filter_status"]}
        assert statuses == {("client", "applied")}


@pytest.mark.asyncio
async def test_template_consumption_cannot_prove_filter_applied(
    mcp_server: FastMCP,
    mock_auth: MagicMock,  # noqa: F811
) -> None:
    """A template that reads the value is reported consumed, so it is refused.

    The engine reports a template-consumed column as unresolved whether or not
    the template used it, and the call is refused with guidance. This is a
    known false block.
    """
    with engine(TEMPLATE_DROPS_FILTER):
        result = await _call(
            mcp_server, "query_dataset", {}, scope=_client_only_scope()
        )

    assert result.is_error
    assert "template" in result.content[0].text
    assert "Use the dashboard's charts" in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["query_dataset", "get_table"])
@pytest.mark.parametrize(
    "report", [{"applied_template_filters": ["ds"], **TIME_BOUNDS}, {}]
)
async def test_scope_time_range_the_engine_did_not_apply_is_refused(
    mcp_server: FastMCP,
    mock_auth: MagicMock,  # noqa: F811
    tool: str,
    report: dict[str, Any],
) -> None:
    """Consumed or absent time bounds cannot prove dashboard scope application."""
    with engine(report):
        result = await _call(mcp_server, tool, {}, scope=TIME_RANGE_ONLY_SCOPE)

    assert result.is_error
    assert "filter_not_applied" in result.content[0].text
    assert "ds TEMPORAL_RANGE was unresolved" in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["query_dataset", "get_table"])
async def test_scope_time_range_the_engine_applied_returns_rows(
    mcp_server: FastMCP,
    mock_auth: MagicMock,  # noqa: F811
    tool: str,
) -> None:
    """Confirmed time bounds allow time-scoped dataset results."""
    with engine(TIME_BOUNDS):
        result = await _call(mcp_server, tool, {}, scope=TIME_RANGE_ONLY_SCOPE)

    assert not result.is_error
    assert json.loads(result.content[0].text)["data"] == ROWS


@pytest.mark.asyncio
async def test_caller_filter_stays_opt_in_strict(
    mcp_server: FastMCP,
    mock_auth: MagicMock,  # noqa: F811
) -> None:
    """Only the scope's filters are strict; the caller's own still warn."""
    caller_filter = {"col": "region", "op": "==", "val": "EU"}
    report = {"applied_filters": [{"column": "client"}], **TIME_BOUNDS}
    with engine(report):
        result = await _call(
            mcp_server,
            "query_dataset",
            {"filters": [caller_filter]},
            scope=_client_only_scope(),
        )

    assert not result.is_error
    payload = json.loads(result.content[0].text)
    statuses = {f["col"]: f["status"] for f in payload["filter_status"]}
    assert statuses == {"region": "unresolved", "client": "applied"}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["query_dataset", "get_table"])
async def test_request_without_scope_is_unchanged(
    mcp_server: FastMCP,
    mock_auth: MagicMock,  # noqa: F811
    tool: str,
) -> None:
    """An unscoped caller retains the non-strict filter behavior."""
    caller_filter = {"col": "region", "op": "==", "val": "EU"}
    with engine(TEMPLATE_DROPS_FILTER):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                tool,
                {
                    "request": {
                        "dataset_id": 3,
                        "metrics": ["count"],
                        "filters": [caller_filter],
                    }
                },
                raise_on_error=False,
            )

    assert not result.is_error
    assert json.loads(result.content[0].text)["data"] == ROWS


@pytest.mark.parametrize(
    ("tool", "request_model"),
    [
        ("query_dataset", QueryDatasetRequest(dataset_id=3, metrics=["count"])),
        ("get_table", GetTableRequest(dataset_id=3, metrics=["count"])),
    ],
)
def test_rewrite_marks_only_the_scope_filters(tool: str, request_model: Any) -> None:
    """Scope markers are internal and do not mutate the original request."""
    with (
        scope_header(encode(_client_only_scope())),
        dashboard([11]),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=_dataset()),
        patch(
            "superset.mcp_service.dataset.dataset_utils.resolve_dataset",
            return_value=_dataset(),
        ),
    ):
        rewritten = _rewrite(tool, request_model)

    assert [f._from_dashboard_scope for f in rewritten.filters] == [True]
    assert rewritten._dashboard_scope_time_range is False
    # The original request is not mutated.
    assert request_model.filters == []


def test_markers_are_not_part_of_the_tool_schema() -> None:
    """Internal enforcement markers are absent from public tool schemas."""
    schema = json.dumps(QueryDatasetRequest.model_json_schema())
    assert "_from_dashboard_scope" not in schema
    assert "_dashboard_scope_time_range" not in schema
    assert "from_dashboard_scope" not in json.dumps(GetTableRequest.model_json_schema())


def test_caller_cannot_set_the_scope_marker() -> None:
    """User input cannot manufacture an internal scope marker."""
    request = QueryDatasetRequest.model_validate(
        {
            "dataset_id": 3,
            "metrics": ["count"],
            "filters": [{"col": "a", "op": "==", "val": 1, "_from_dashboard_scope": 1}],
            "_dashboard_scope_time_range": True,
        }
    )
    assert request.filters[0]._from_dashboard_scope is False
    assert request._dashboard_scope_time_range is False


def test_raise_for_unapplied_scope_ignores_caller_filters() -> None:
    """The scope refusal checks only filters added by the dashboard."""
    caller = QueryDatasetFilter(col="region", op="==", val="EU")
    scoped = QueryDatasetFilter(col="client", op="IN", val=["A"])
    scoped._from_dashboard_scope = True
    statuses = [
        QueryDatasetFilterStatus(col="region", op="==", status="unresolved"),
        QueryDatasetFilterStatus(col="client", op="IN", status="applied"),
    ]
    request = QueryDatasetRequest(dataset_id=3, metrics=["count"])

    raise_for_unapplied_scope(
        [caller, scoped], statuses, request=request, time_column=None
    )

    statuses[1] = QueryDatasetFilterStatus(
        col="client", op="IN", status="rejected", reason="not_in_datasource"
    )
    with pytest.raises(MCPDashboardFilterNotAppliedError) as excinfo:
        raise_for_unapplied_scope(
            [caller, scoped], statuses, request=request, time_column=None
        )
    assert isinstance(excinfo.value, MCPDashboardScopeError)
    assert "client IN was rejected (not_in_datasource)" in str(excinfo.value)
    assert "region" not in str(excinfo.value)


def _client_only_scope() -> dict[str, Any]:
    """Scope a dataset by one non-temporal dashboard filter."""
    return {
        "version": 1,
        "dashboard_id": 7,
        "chart_filters": {"11": {"filters": [CLIENT_A]}},
    }
