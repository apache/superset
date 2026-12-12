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
MCP tool: list_dashboard_versions
"""

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.mcp_service.common.version_schemas import VersionListResponse
from superset.mcp_service.dashboard.schemas import ListDashboardVersionsRequest
from superset.mcp_service.version_history import (
    dashboard_versions,
    list_object_versions,
)


@tool(
    tags=["discovery"],
    class_permission_name="Dashboard",
    annotations=ToolAnnotations(
        title="List dashboard versions",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
async def list_dashboard_versions(
    request: ListDashboardVersionsRequest, ctx: Context
) -> VersionListResponse:
    """List a dashboard's saved versions, newest first: who changed what, and when.

    Identify the dashboard by numeric ID or UUID (not title or slug). Only
    editors of the dashboard (owners and Admins) can see its history, and
    only when version history is enabled. Pass a version's ``version_uuid``
    to restore_dashboard_version. A restore replaces the whole dashboard,
    so restoring a version's ``previous_version_uuid`` discards that version
    and every later one; to undo only the latest save, use the
    ``is_current`` version's ``previous_version_uuid``. A null
    ``changed_by`` is a system change.

    Example:
    ```json
    {"identifier": 42, "page": 1, "page_size": 20}
    ```

    Continue with ``offset=next_offset`` until it is null. The byte budget
    may return fewer versions; ``truncated`` flags a cut page or changes.
    If ``total_count`` changes, restart at page 1 without ``offset``.
    When ``permission_denied`` is true, do not retry; ask the user.
    """
    await ctx.info(
        "Listing dashboard versions: identifier=%s page=%s offset=%s"
        % (request.identifier, request.page, request.offset)
    )
    response: VersionListResponse = list_object_versions(
        dashboard_versions(),
        request.identifier,
        request.page,
        request.page_size,
        offset=request.offset,
    )
    if response.permission_denied:
        await ctx.warning(
            "Dashboard history refused: identifier=%s" % (request.identifier,)
        )
    return response
