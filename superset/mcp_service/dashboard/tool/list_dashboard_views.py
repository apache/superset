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
"""List the calling user's saved views of a dashboard."""

import logging

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.dashboard.saved_view.base import (
    max_views_per_user,
    native_filter_configs,
)
from superset.commands.dashboard.saved_view.resolve import (
    ListDashboardSavedViewsCommand,
)
from superset.extensions import event_logger
from superset.mcp_service.dashboard.saved_views import known_error_message, view_info
from superset.mcp_service.dashboard.schemas import (
    ListDashboardViewsRequest,
    ListDashboardViewsResponse,
)
from superset.mcp_service.utils.tool_errors import report_tool_error

logger = logging.getLogger(__name__)


@tool(
    tags=["discovery"],
    class_permission_name="DashboardSavedViewRestApi",
    annotations=ToolAnnotations(
        title="List my dashboard views",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
async def list_dashboard_views(
    request: ListDashboardViewsRequest, ctx: Context
) -> ListDashboardViewsResponse:
    """List the calling user's saved views of a dashboard.

    A view is a named set of native filter selections that only its owner
    sees. One view can be the user's default: the dashboard then opens with
    it. Apply one with apply_dashboard_view.
    """
    await ctx.info("Listing saved views: dashboard_id=%s" % (request.dashboard_id,))
    try:
        with event_logger.log_context(action="mcp.list_dashboard_views.query"):
            dashboard, views = ListDashboardSavedViewsCommand(
                request.dashboard_id
            ).run()
            configs = native_filter_configs(dashboard)
            return ListDashboardViewsResponse(
                dashboard_id=dashboard.id,
                views=[view_info(view, configs) for view in views],
                max_count=max_views_per_user(),
            )
    except Exception as exc:  # noqa: BLE001
        if (message := known_error_message(exc)) is None:
            message = await report_tool_error(
                ctx,
                "Listing saved views failed",
                exc,
                dashboard_id=request.dashboard_id,
            )
        return ListDashboardViewsResponse(error=message)
