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
"""MCP tool: list_chart_types"""

from __future__ import annotations

from typing import Any

from superset_core.mcp.decorators import tool, ToolAnnotations
from typing_extensions import TypedDict

from superset.extensions import event_logger
from superset.mcp_service.chart.guidance import SELECTION_STEPS
from superset.mcp_service.chart.registry import get_registry


class ListChartTypesResponse(TypedDict):
    """Output fields returned by ``list_chart_types``."""

    selection_steps: list[str]
    chart_types: list[dict[str, Any]]


def _list_chart_types_impl() -> ListChartTypesResponse:
    """Pure logic: enabled chart types with their selection guidance."""
    registry = get_registry()
    chart_types: list[dict[str, Any]] = []
    for chart_type in registry.all_types():
        if (plugin := registry.get(chart_type)) is None:
            continue
        entry: dict[str, Any] = {"chart_type": chart_type, "name": plugin.display_name}
        if plugin.guidance is not None:
            entry.update(plugin.guidance.summary())
        chart_types.append(entry)
    return {"selection_steps": list(SELECTION_STEPS), "chart_types": chart_types}


@tool(
    tags=["discovery"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(
        title="List chart types",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
def list_chart_types() -> ListChartTypesResponse:
    """List the chart types you can create, with when to use and avoid each.

    Call this before choosing a chart_type for a question, a dataset or a
    dashboard, unless the user named the type. Each entry gives the goals the
    type serves, the question it answers, the data it needs and when it
    misleads. Then call get_chart_type_schema(chart_type) for the config
    fields, examples and how to read the result.
    """
    with event_logger.log_context(action="mcp.list_chart_types.lookup"):
        return _list_chart_types_impl()
