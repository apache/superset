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
"""Set or clear the calling user's default view of a dashboard."""

import logging

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.dashboard.saved_view.base import native_filter_configs
from superset.commands.dashboard.saved_view.resolve import (
    ListDashboardSavedViewsCommand,
)
from superset.commands.dashboard.saved_view.update import (
    UpdateDashboardSavedViewCommand,
)
from superset.extensions import event_logger
from superset.mcp_service.dashboard.saved_views import (
    find_view,
    known_error_message,
    view_info,
)
from superset.mcp_service.dashboard.schemas import (
    SetDashboardDefaultViewRequest,
    SetDashboardDefaultViewResponse,
)
from superset.mcp_service.utils.tool_errors import report_tool_error

logger = logging.getLogger(__name__)


@tool(
    tags=["mutate"],
    class_permission_name="DashboardSavedViewRestApi",
    method_permission_name="write",  # a personal setting, not a dashboard change
    annotations=ToolAnnotations(
        title="Set my default dashboard view",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def set_dashboard_default_view(
    request: SetDashboardDefaultViewRequest, ctx: Context
) -> SetDashboardDefaultViewResponse:
    """Choose the saved view a dashboard opens with for the calling user.

    Pass view_id or view_name to make that view the default (replacing any
    previous default), or neither to clear the default so the dashboard
    opens with its own default filters. Only affects the calling user;
    shared links still open exactly as sent.
    """
    await ctx.info("Setting default view: dashboard_id=%s" % (request.dashboard_id,))
    try:
        with event_logger.log_context(action="mcp.set_dashboard_default_view.db_write"):
            if request.view_id or request.view_name:
                dashboard, view = find_view(
                    request.dashboard_id, request.view_id, request.view_name
                )
                view = UpdateDashboardSavedViewCommand(
                    dashboard.id, view.uuid, {"is_default": True}
                ).run()
                default = view_info(view, native_filter_configs(dashboard))
            else:
                dashboard, views = ListDashboardSavedViewsCommand(
                    request.dashboard_id
                ).run()
                for current in views:
                    if current.is_default:
                        UpdateDashboardSavedViewCommand(
                            dashboard.id, current.uuid, {"is_default": False}
                        ).run()
                default = None
        return SetDashboardDefaultViewResponse(
            dashboard_id=dashboard.id, default_view=default
        )
    except Exception as exc:  # noqa: BLE001
        if (message := known_error_message(exc)) is None:
            message = await report_tool_error(
                ctx,
                "Setting the default view failed",
                exc,
                dashboard_id=request.dashboard_id,
            )
        return SetDashboardDefaultViewResponse(error=message)
