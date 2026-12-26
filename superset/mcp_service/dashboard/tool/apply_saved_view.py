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
"""Apply one of the calling user's saved dashboard views."""

import logging
from typing import Any

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.dashboard.saved_view.base import (
    EVENT_APPLIED,
    EVENT_PARTIAL_APPLY,
    log_view_event,
    native_filter_configs,
)
from superset.commands.dashboard.saved_view.resolve import resolve_view
from superset.extensions import event_logger
from superset.mcp_service.dashboard.permalink import (
    build_dashboard_permalink_url,
    create_dashboard_permalink,
)
from superset.mcp_service.dashboard.saved_views import (
    chart_filters,
    find_view,
    known_error_message,
    view_info,
)
from superset.mcp_service.dashboard.schemas import (
    ApplySavedViewRequest,
    ApplySavedViewResponse,
    DashboardData,
    GetDashboardDataRequest,
    SkippedViewFilter,
)
from superset.mcp_service.dashboard.tool.get_dashboard_data import (
    collect_dashboard_data,
)
from superset.mcp_service.utils.tool_errors import report_tool_error

logger = logging.getLogger(__name__)


@tool(
    tags=["core"],
    class_permission_name="DashboardSavedView",
    method_permission_name="read",  # per-user state only
    annotations=ToolAnnotations(
        title="Apply a dashboard view",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def apply_saved_view(
    request: ApplySavedViewRequest, ctx: Context
) -> ApplySavedViewResponse:
    """Apply one of the calling user's saved views to a dashboard.

    Returns a permalink that opens the dashboard with the view, and (unless
    include_data is false) the charts' data with the view applied, exactly
    as the dashboard shows it: filters the view does not cover keep their
    default. Saved selections of removed filters, and select values the
    server confirms no longer exist in the filter's column, are skipped and
    listed in `skipped`; a value whose absence cannot be confirmed is kept
    and applied, as is the rest of the view.
    Charts run with the caller's own permissions and row level security.
    """
    await ctx.info(
        "Applying dashboard view: dashboard_id=%s, include_data=%s"
        % (request.dashboard_id, request.include_data)
    )
    try:
        with event_logger.log_context(action="mcp.apply_saved_view.lookup"):
            dashboard, view = find_view(
                request.dashboard_id, request.view_id, request.view_name
            )
            # An explicit apply: re-read values missing from a cached list.
            resolved = resolve_view(dashboard, view, refresh_missing=True)
            configs = native_filter_configs(dashboard)
        with event_logger.log_context(action="mcp.apply_saved_view.permalink"):
            key = create_dashboard_permalink(
                dashboard.id, {"dataMask": resolved.data_mask}
            )
        log_view_event(EVENT_APPLIED, dashboard.id, view.uuid, apply_source="mcp")
        if resolved.skipped:
            log_view_event(
                EVENT_PARTIAL_APPLY,
                dashboard.id,
                view.uuid,
                apply_source="mcp",
                skipped_count=len(resolved.skipped),
            )
    except Exception as exc:  # noqa: BLE001
        if (message := known_error_message(exc)) is None:
            message = await report_tool_error(
                ctx,
                "Applying the view failed",
                exc,
                dashboard_id=request.dashboard_id,
            )
        return ApplySavedViewResponse(error=message)

    data: DashboardData | None = None
    if request.include_data:
        # As on the dashboard, a filter the view leaves out keeps its default.
        selections: dict[str, dict[str, Any]] = {
            filter_id: resolved.data_mask.get(filter_id)
            or conf.get("defaultDataMask")
            or {}
            for filter_id, conf in configs.items()
        }
        result = await collect_dashboard_data(
            dashboard,
            GetDashboardDataRequest(
                identifier=dashboard.id,
                applied_filters=chart_filters(dashboard, selections, configs) or None,
                max_charts=request.max_charts,
                sample_rows=request.sample_rows,
            ),
            ctx,
        )
        if isinstance(result, DashboardData):
            data = result
        else:
            await ctx.warning("Chart data unavailable: %s" % (result.error,))

    return ApplySavedViewResponse(
        dashboard_id=dashboard.id,
        view=view_info(view, configs),
        dashboard_url=build_dashboard_permalink_url(key),
        permalink_key=key,
        skipped=[SkippedViewFilter(**skipped) for skipped in resolved.skipped],
        data=data,
    )
