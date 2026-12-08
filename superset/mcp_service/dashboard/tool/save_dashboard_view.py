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
"""Save filter selections as one of the calling user's dashboard views."""

import logging
from typing import Any

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.dashboard.saved_view.base import (
    get_dashboard,
    native_filter_configs,
)
from superset.commands.dashboard.saved_view.create import (
    CreateDashboardSavedViewCommand,
)
from superset.dashboards.permalink.exceptions import DashboardPermalinkGetFailedError
from superset.extensions import event_logger
from superset.mcp_service.dashboard.permalink import (
    extract_dashboard_permalink_key,
    get_dashboard_permalink_data_mask,
)
from superset.mcp_service.dashboard.saved_views import known_error_message, view_info
from superset.mcp_service.dashboard.schemas import (
    SaveDashboardViewRequest,
    SaveDashboardViewResponse,
)
from superset.mcp_service.utils.tool_errors import report_tool_error

logger = logging.getLogger(__name__)

PERMALINK_REJECTED = (
    "The permalink was not found, has expired, or belongs to another dashboard."
)


@tool(
    tags=["mutate"],
    class_permission_name="Dashboard",
    method_permission_name="read",  # a personal view, not a dashboard change
    annotations=ToolAnnotations(
        title="Save a dashboard view",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def save_dashboard_view(
    request: SaveDashboardViewRequest, ctx: Context
) -> SaveDashboardViewResponse:
    """Save filter selections as a named view for the calling user.

    The view is personal: it never changes the dashboard for anyone else.
    Set the filters with apply_dashboard_filters first and pass its
    permalink_key; without one the dashboard's default selections are saved.
    is_default makes the dashboard open with this view for the user.
    Names are unique per user and dashboard.
    """
    await ctx.info(
        "Saving dashboard view: dashboard_id=%s, is_default=%s"
        % (request.dashboard_id, request.is_default)
    )
    try:
        with event_logger.log_context(action="mcp.save_dashboard_view.lookup"):
            dashboard = get_dashboard(request.dashboard_id)
        # Capture defaults as selections, not as a pointer to future dashboard
        # defaults. A permalink may contain only the filters it overrides.
        data_mask: dict[str, Any] = {
            filter_id: conf.get("defaultDataMask") or {}
            for filter_id, conf in native_filter_configs(dashboard).items()
        }
        if request.permalink_key:
            try:
                with event_logger.log_context(
                    action="mcp.save_dashboard_view.permalink"
                ):
                    overrides = get_dashboard_permalink_data_mask(
                        extract_dashboard_permalink_key(request.permalink_key),
                        dashboard.id,
                        str(dashboard.uuid),
                        dashboard.slug,
                    )
                    data_mask.update(overrides)
            except (ValueError, DashboardPermalinkGetFailedError):
                await ctx.warning(
                    "Permalink rejected: dashboard_id=%s" % (dashboard.id,)
                )
                return SaveDashboardViewResponse(error=PERMALINK_REJECTED)
        with event_logger.log_context(action="mcp.save_dashboard_view.db_write"):
            view = CreateDashboardSavedViewCommand(
                dashboard.id,
                {
                    "name": request.name,
                    "data_mask": data_mask,
                    "is_default": request.is_default,
                },
            ).run()
        return SaveDashboardViewResponse(
            dashboard_id=dashboard.id,
            view=view_info(view, native_filter_configs(dashboard)),
        )
    except Exception as exc:  # noqa: BLE001
        if (message := known_error_message(exc)) is None:
            message = await report_tool_error(
                ctx,
                "Saving the view failed",
                exc,
                dashboard_id=request.dashboard_id,
            )
        return SaveDashboardViewResponse(error=message)
