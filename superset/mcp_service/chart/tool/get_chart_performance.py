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
from typing import Any

from fastmcp import Context
from flask import current_app
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.extensions import event_logger
from superset.mcp_service.chart.chart_utils import (
    validate_chart_dataset,
    validate_chart_semantic_view,
)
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
from superset.utils import chart_cache_stats
from superset.utils.core import DatasourceType
from superset.utils.log import DBEventLogger

logger = logging.getLogger(__name__)

QUERY_MS_NOTE = (
    "query_ms is Superset's wall-clock time fetching from the datasource, not "
    "warehouse execution time."
)


def _stats_notes(stats: dict[str, Any], window_days: int) -> list[str]:
    """Caveats on how complete the request stats are."""
    notes = []
    if stats["id_capped"]:
        notes.append(
            f"Only the newest {chart_cache_stats.SCAN_CAP} log rows were scanned, "
            "so the window covered may be shorter than window_days; see "
            "covered_from."
        )
    if not stats["requests"]:
        notes.append(
            f"No {chart_cache_stats.CHART_DATA_ACTION} rows for this chart in the "
            f"last {window_days} days: it was not requested, or the logs table "
            "was pruned."
        )
    elif not stats["requests_with_query_details"]:
        notes.append(
            "The rows lack the optional query_ms/cache_age_s fields (from "
            "apache/superset PR #47121), so only request counts are available."
        )
    if stats["async_submitted_requests"]:
        notes.append(
            "Some requests ran async (GLOBAL_ASYNC_QUERIES): their queries have "
            "no query_ms, so cache_miss_query_ms_total undercounts. Without "
            "apache/superset PR #47176 their read-back rows count as hits, so "
            "the hit rate is approximate."
        )
    return notes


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
    """Get a chart's cache settings and recent request stats.

    Returns, first, the engine time spent on cache misses and the cache hit
    rate over recent chart data requests (admins only, from the event log,
    read within window_days, max_rows and the newest 200,000 log rows), then
    the effective data cache timeout and where it is set (chart, dataset or
    its database, DATA_CACHE_CONFIG or CACHE_DEFAULT_TIMEOUT), the cache
    backend type and caveats. Read-only; runs no chart query.

    Example usage:
    ```json
    {"identifier": 123, "window_days": 7}
    ```
    """
    from superset import security_manager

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
        validation = (
            validate_chart_semantic_view(chart.datasource_id)
            if is_semantic_view
            else validate_chart_dataset(chart.datasource_id, check_access=True)
        )
        if not validation.is_valid:
            return ChartError(
                error=validation.error or "Chart's dataset is not accessible.",
                error_type="DatasetNotAccessible",
            )

        config = current_app.config
        timeout, source = chart_cache_stats.effective_cache_timeout(
            chart,
            chart.semantic_view if is_semantic_view else chart.datasource,
            config,
        )
        backend = str(config["DATA_CACHE_CONFIG"].get("CACHE_TYPE", "NullCache"))
        notes = [QUERY_MS_NOTE]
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

        stats = None
        if not security_manager.is_admin():
            notes.append("Request stats are available to admins only.")
        elif not isinstance(event_logger, DBEventLogger):
            notes.append(
                "A custom EVENT_LOGGER is in use, so the logs table may not hold "
                "chart data requests; request stats were not read."
            )
        else:
            with event_logger.log_context(action="mcp.get_chart_performance.logs"):
                stats = chart_cache_stats.chart_request_stats(
                    chart.id, request.window_days, request.max_rows
                )
            notes.extend(_stats_notes(stats, request.window_days))

        return ChartPerformance(
            chart_id=chart.id,
            chart_name=chart.slice_name,
            request_stats=stats,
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
