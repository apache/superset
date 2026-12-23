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
MCP tool: get_chart_performance
"""

import logging

from fastmcp import Context
from flask import current_app
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.extensions import event_logger
from superset.mcp_service.auth import check_chart_data_access
from superset.mcp_service.chart.schemas import (
    ChartError,
    ChartPerformance,
    GetChartPerformanceRequest,
)
from superset.mcp_service.chart.tool.get_chart_sql import _find_chart_by_identifier
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    report_tool_error,
)
from superset.utils.cache import effective_cache_timeout
from superset.utils.core import DatasourceType

logger = logging.getLogger(__name__)


@tool(
    tags=["core"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(
        title="Get chart performance",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
async def get_chart_performance(
    request: GetChartPerformanceRequest, ctx: Context
) -> ChartPerformance | ChartError:
    """Get a chart's data cache settings.

    Returns the effective data cache timeout and where it is set (chart,
    dataset or its database, DATA_CACHE_CONFIG or CACHE_DEFAULT_TIMEOUT), the
    cache backend type and caveats. Read-only; runs no chart query.

    Example usage:
    ```json
    {"identifier": 123}
    ```
    """
    await ctx.info("Chart performance: identifier=%s" % (request.identifier,))
    try:
        with event_logger.log_context(action="mcp.get_chart_performance.lookup"):
            chart = _find_chart_by_identifier(request.identifier)
        if not chart:
            return ChartError(
                error=f"No chart found with identifier: {request.identifier}",
                error_type="NotFound",
            )
        # datasource_id is only unique within a datasource_type, and
        # chart.datasource resolves SQL datasets only.
        is_semantic_view = chart.datasource_type == DatasourceType.SEMANTIC_VIEW.value
        validation = check_chart_data_access(chart)
        if not validation.is_valid:
            return ChartError(
                error=validation.error or "Chart's dataset is not accessible.",
                error_type="DatasetNotAccessible",
            )

        config = current_app.config
        timeout, source = effective_cache_timeout(
            chart,
            chart.semantic_view if is_semantic_view else chart.datasource,
            config,
        )
        backend = str(config["DATA_CACHE_CONFIG"].get("CACHE_TYPE", "NullCache"))
        notes: list[str] = []
        if backend == "NullCache":
            notes.append(
                "DATA_CACHE_CONFIG uses NullCache: chart results are not cached, "
                "so every request runs its queries."
            )
        notes.append(
            "Native filter option queries can use NATIVE_FILTER_OPTIONS_CACHE_TIMEOUT "
            "and async queries are floored to GLOBAL_ASYNC_QUERIES_MIN_CACHE_TTL; "
            "a forced refresh bypasses the cache."
        )

        return ChartPerformance(
            chart_id=chart.id,
            chart_name=chart.slice_name,
            cache_timeout=timeout,
            cache_timeout_source=source,
            cache_backend=backend,
            notes=notes,
        )
    except SQLAlchemyError as e:
        summary = "Chart performance lookup failed due to a database session error"
        await report_tool_error(ctx, summary, e, identifier=request.identifier)
        return internal_error_response(
            ChartError, summary, e, log=False, error_type="DatabaseError"
        )
