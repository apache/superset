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
MCP tool: restore_dashboard_version
"""

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.mcp_service.common.version_schemas import RestoreVersionResponse
from superset.mcp_service.dashboard.schemas import RestoreDashboardVersionRequest
from superset.mcp_service.version_history import (
    dashboard_versions,
    restore_object_version,
)


@tool(
    tags=["mutate"],
    class_permission_name="Dashboard",
    annotations=ToolAnnotations(
        title="Restore dashboard version",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def restore_dashboard_version(
    request: RestoreDashboardVersionRequest, ctx: Context
) -> RestoreVersionResponse:
    """Restore a dashboard to one of its earlier versions.

    Get ``version_uuid`` from list_dashboard_versions; never restore the
    current version. Restores the dashboard's own settings and which charts
    are on it, not the charts' content. The restore is saved as a new
    version, so it can be undone too. Only editors of the dashboard can
    restore it, and only when version history is enabled. The result lists
    chart ids removed, re-attached, and skipped (no longer available).

    Example:
    ```json
    {"identifier": 42, "version_uuid": "<version_uuid from list_dashboard_versions>"}
    ```

    When ``permission_denied`` is true, do not retry; ask the user. When
    ``retryable`` is true, the same call can be retried.
    """
    await ctx.info(
        "Restoring dashboard version: identifier=%s version_uuid=%s"
        % (request.identifier, request.version_uuid)
    )
    response: RestoreVersionResponse = restore_object_version(
        dashboard_versions(), request.identifier, request.version_uuid
    )
    if response.permission_denied:
        await ctx.warning(
            "Dashboard version restore refused: identifier=%s" % (request.identifier,)
        )
    return response
