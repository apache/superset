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

"""Per-tool size and schema fidelity budgets for the entire registered inventory."""

from copy import deepcopy
from typing import Any

import pytest
from fastmcp.tools import Tool
from jsonschema import Draft202012Validator

from superset.mcp_service.app import mcp
from superset.mcp_service.chart.schemas import CHART_TYPE_VALUES
from superset.mcp_service.mcp_config import MCP_TOOL_SEARCH_CONFIG
from superset.mcp_service.server import _create_search_result_serializer, _strip_titles
from superset.utils import json

# Compact JSON including tool metadata, measured as UTF-8 bytes.
# Small-tool budgets are fixed snapshots: ceil(measured_bytes / 100) * 100 + 100,
# leaving 100-199 bytes for incidental description edits. Do not recompute limits
# at test time: they must catch schema growth. Chart tools advertise a compact
# config reference and follow the same rule, measured without the chart_type
# enum so adding chart types never needs a budget change; see
# test_chart_tool_inventory.py.
CHART_TYPE_ENUM = json.dumps(
    CHART_TYPE_VALUES, ensure_ascii=False, separators=(",", ":")
)


def budgeted_bytes(text: str) -> int:
    """Measure an entry excluding the registry-derived chart_type enum.

    The enum grows by one name per registered chart type; everything else,
    including any inlined per-type schema, counts against the budget.
    """
    enum_bytes = len(CHART_TYPE_ENUM.encode("utf-8")) * text.count(CHART_TYPE_ENUM)
    return len(text.encode("utf-8")) - enum_bytes


TOOL_BUDGETS = {
    "add_chart_to_existing_dashboard": 1_500,
    # Includes the canonical Canvas operation grammar inlined in the input
    # schema: 6,336 bytes, rounded up plus the standard 100-byte headroom.
    # Grew by the `swap` operation, which exchanges two siblings' places.
    "apply_canvas_draft_ops": 6_800,
    "commit_canvas_draft": 800,
    "convert_dashboard_to_canvas": 1_600,
    "duplicate_canvas": 1_400,
    "create_canvas_draft": 800,
    "delete_canvas_draft": 600,
    "get_canvas_draft": 700,
    # Includes the same operation grammar for the optional initial operations:
    # 6,336 bytes, rounded up plus the standard 100-byte headroom.
    "create_canvas": 6_800,
    "get_canvas": 700,
    # Runtime filters carry the semantic view selection version their column
    # was picked under: 1,817 bytes, rounded up plus the standard headroom.
    "get_canvas_data": 2_000,
    "get_widget_control_schema": 1_100,
    "list_canvas_versions": 1_300,
    "list_canvases": 800,
    "list_widget_types": 700,
    # Same runtime filter shape as get_canvas_data, plus the include_outline
    # and include_image layer switches and what ``rendered: false`` means for
    # the caller: 2,016 bytes, rounded up plus the standard 100-byte headroom.
    "preview_widget": 2_200,
    "restore_canvas_version": 1_300,
    "update_canvas": 900,
    "apply_dashboard_filters": 4_100,
    "create_dataset": 1_800,
    "create_dataset_column": 2_400,
    "create_dataset_metric": 2_800,
    "create_theme": 1_200,
    "create_virtual_dataset": 4_000,
    "delete_chart": 1_100,
    "delete_dashboard": 1_100,
    "delete_dataset": 1_100,
    "delete_dataset_column": 1_200,
    "delete_dataset_metric": 1_300,
    "duplicate_dashboard": 1_900,
    "duplicate_chart": 4_800,
    # 2,130 bytes including the SQL search terms and request example.
    "execute_sql": 2_300,
    "find_users": 1_500,
    "generate_bug_report": 2_600,
    "generate_chart": 2_800,
    "generate_dashboard": 3_400,
    "generate_explore_link": 2_100,
    "get_annotation_layer_info": 1_000,
    "get_catalog": 1_600,
    "get_chart_data": 3_200,
    "get_chart_info": 3_600,
    "get_chart_performance": 2_100,
    # Includes strict_filters: 3,507 bytes, rounded up plus the standard
    # 100-byte headroom.
    "get_chart_preview": 3_700,
    "get_chart_sql": 2_100,
    "get_chart_type_schema": 900,
    "list_chart_types": 900,
    "get_compatible_dimensions": 1_500,
    # Includes dimension_grains: 1,591 bytes, rounded up plus the standard
    # 100-byte headroom.
    "get_compatible_metrics": 1_700,
    # Includes strict_filters: 2,537 bytes, rounded up plus the standard
    # 100-byte headroom.
    "get_dashboard_data": 2_700,
    "get_dashboard_datasets": 1_100,
    # Includes bounded dropdown discovery/proposal schemas: 4,926 bytes,
    # with an explicit 5,000-byte budget for the full snapshot guidance.
    "get_dashboard_info": 5_000,
    # Includes component page bounds and offsets.
    "get_dashboard_layout": 2_000,
    "get_database_info": 1_400,
    # Progressive discovery adds bounded summary/member request fields (2,935 bytes).
    "get_dataset_info": 3_100,
    "get_instance_info": 900,
    "get_layer_annotation_info": 1_100,
    "get_query_info": 1_100,
    "get_report_info": 1_400,
    "get_rls_filter_info": 1_000,
    "get_role_info": 900,
    "get_saved_query_info": 1_200,
    "get_schema": 1_100,
    # Includes semantic_selection_version, explicit-reselection guidance,
    # dimension_grains, filter grain, the inclusive start_date/end_date
    # pair and strict_filters: 4,719 bytes, rounded up plus the standard
    # 100-byte headroom.
    "get_table": 4_900,
    "get_tag_info": 1_000,
    "get_task_info": 1_100,
    "get_theme_info": 1_000,
    "get_user_info": 1_000,
    "get_widget_info": 1_100,
    "health_check": 700,
    "list_annotation_layers": 2_700,
    # Include the deleted_state edit/restore audience and under-enumeration
    # caveats from #44128: 5,149 and 4,626 bytes, plus the headroom above.
    # list_datasets states the same caveats for trashed datasets: 4,949 bytes.
    # Keep the complete-schema parity test below alongside these size limits.
    "list_chart_versions": 1_300,
    "list_charts": 5_300,
    "list_dashboard_versions": 1_300,
    "list_dashboards": 4_800,
    "list_databases": 3_500,
    "list_datasets": 5_100,
    "list_layer_annotations": 2_900,
    "list_metrics": 1_900,
    "list_queries": 3_000,
    "list_reports": 3_900,
    "list_rls_filters": 2_600,
    "list_roles": 2_700,
    "list_saved_queries": 3_000,
    "list_semantic_views": 1_200,  # Compact source index: 1,074 measured bytes.
    "list_tags": 3_100,
    "list_tasks": 2_700,
    "list_themes": 3_000,
    "list_users": 2_900,
    "list_widgets": 3_000,
    "manage_dashboard_certification": 1_900,
    # Including shared placement: 7,201 bytes total, plus standard headroom.
    "manage_dashboard_markdown": 7_400,
    "move_dashboard_component": 3_000,
    "manage_dashboard_owners": 2_200,
    "manage_dashboard_roles": 1_900,
    # Includes filter-bar dividers, select-filter default values and sort metric,
    # time-column filters, and filter dependencies: 12,805 bytes, rounded up plus
    # the standard 100-byte headroom.
    "manage_native_filters": 13_000,
    "open_sql_lab_with_context": 1_800,
    # Includes strict_filters and the inclusive start_date/end_date pair:
    # 4,367 bytes, rounded up plus the standard 100-byte headroom.
    "query_dataset": 4_500,
    "remove_chart_from_dashboard": 1_300,
    "restore_chart": 1_100,
    "restore_chart_version": 1_300,
    "restore_dashboard": 1_000,
    "restore_dashboard_version": 1_300,
    "restore_dataset": 1_100,
    "save_sql_query": 1_600,
    "update_chart": 5_500,
    "update_chart_preview": 2_200,
    "update_dashboard": 4_200,
    "update_dataset": 2_500,
    "update_dataset_column": 2_900,
    "update_dataset_metric": 3_100,
}


@pytest.mark.asyncio
async def test_inventory_budgets_cover_every_registered_tool() -> None:
    """New or renamed tools must get explicit budgets instead of escaping checks."""
    tools = await mcp.list_tools(run_middleware=False)
    assert {tool.name for tool in tools} == set(TOOL_BUDGETS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "list_datasets",
        "get_dataset_info",
        "create_dataset",
        "update_dataset",
        "query_dataset",
    ],
)
async def test_sql_dataset_inventory_routes_semantic_view_callers(name: str) -> None:
    """Keep SQL scope in compact discovery and routing in tool descriptions."""
    tool: Tool | None = await mcp.get_tool(name)
    assert tool is not None
    description: str = _create_search_result_serializer(MCP_TOOL_SEARCH_CONFIG)([tool])[
        0
    ]["description"]
    assert "SQL dataset" in description
    assert tool.description is not None
    assert "semantic view" in tool.description
    assert "list_metrics" in tool.description
    assert "get_table" in tool.description
    assert "semantic view" in description
    assert "list_metrics" in description
    assert "get_table" in description


@pytest.mark.asyncio
async def test_apply_dashboard_filters_delivers_rejection_policy() -> None:
    """Keep the rejected-value policy in compact discovery and the full docstring."""
    tool: Tool | None = await mcp.get_tool("apply_dashboard_filters")
    assert tool is not None
    assert tool.description is not None
    compact: str = _create_search_result_serializer(MCP_TOOL_SEARCH_CONFIG)([tool])[0][
        "description"
    ]
    # Collapse docstring line wrapping so phrases match across line breaks.
    full = " ".join(tool.description.split())
    description = " ".join(compact.split())
    assert "ask before applying it" in full
    assert "Never report a rejected filter as applied" in full
    assert "values to offer the user" not in full
    assert "If a value is rejected, propose the listed value" in description
    assert "permalink" in description


@pytest.mark.asyncio
@pytest.mark.parametrize("name", TOOL_BUDGETS)
async def test_tool_inventory_size(name: str) -> None:
    """Limit every real serialized entry, including non-chart tools and metadata."""
    tool = await mcp.get_tool(name)
    assert tool is not None
    entry = _create_search_result_serializer(MCP_TOOL_SEARCH_CONFIG)([tool])[0]
    assert "inputSchema" in entry  # Summary mode must not hide schema growth.
    text = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    byte_count = budgeted_bytes(text)
    byte_budget = TOOL_BUDGETS[name]
    assert byte_count <= byte_budget, (name, byte_count, byte_budget)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", TOOL_BUDGETS)
async def test_tool_inventory_preserves_complete_schema(name: str) -> None:
    """Size optimizations must not discard nullable unions, refs or constraints."""
    tool = await mcp.get_tool(name)
    assert tool is not None
    original = deepcopy(tool.parameters)
    entry = _create_search_result_serializer(MCP_TOOL_SEARCH_CONFIG)([tool])[0]
    schema = entry["inputSchema"]
    assert schema == _strip_titles(original)
    assert tool.parameters == original
    Draft202012Validator.check_schema(schema)


@pytest.mark.asyncio
async def test_inventory_budget_allows_incidental_description_edit() -> None:
    """A small wording change must not exhaust the chart preview byte budget."""
    tool = await mcp.get_tool("get_chart_preview")
    assert tool is not None
    entry = _create_search_result_serializer(MCP_TOOL_SEARCH_CONFIG)([tool])[0]
    entry["description"] += " A chart preview."
    text = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    assert len(text.encode("utf-8")) <= TOOL_BUDGETS["get_chart_preview"]


# Tool search results are delivered as one page. MCP gateways cap a page at
# 100 KB, so the largest ``max_results`` entries together must fit; with chart
# config schemas inlined, generate_chart and update_chart alone exceeded it.
SEARCH_PAGE_BYTE_LIMIT = 100_000


@pytest.mark.asyncio
async def test_worst_case_search_page_fits_gateway_limit() -> None:
    """The largest possible tool-search page stays under the gateway page cap."""
    serializer = _create_search_result_serializer(MCP_TOOL_SEARCH_CONFIG)
    tools = await mcp.list_tools(run_middleware=False)

    def entry_bytes(tool: Any) -> int:
        text = json.dumps(
            serializer([tool])[0], ensure_ascii=False, separators=(",", ":")
        )
        return len(text.encode("utf-8"))

    limit = MCP_TOOL_SEARCH_CONFIG["max_results"]
    largest = sorted(tools, key=entry_bytes, reverse=True)[:limit]
    page = json.dumps(serializer(largest), ensure_ascii=False, separators=(",", ":"))
    assert len(page.encode("utf-8")) <= SEARCH_PAGE_BYTE_LIMIT, [
        (tool.name, entry_bytes(tool)) for tool in largest
    ]
    # Every chart tool together also fits, whatever the configured limit.
    chart_tools = [
        tool
        for tool in tools
        if tool.name
        in {
            "generate_chart",
            "update_chart",
            "update_chart_preview",
            "generate_explore_link",
            "get_chart_type_schema",
        }
    ]
    chart_page = json.dumps(
        serializer(chart_tools), ensure_ascii=False, separators=(",", ":")
    )
    assert len(chart_page.encode("utf-8")) <= SEARCH_PAGE_BYTE_LIMIT
