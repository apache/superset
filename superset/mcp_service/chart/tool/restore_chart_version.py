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
MCP tool: restore_chart_version
"""

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.mcp_service.chart.schemas import RestoreChartVersionRequest
from superset.mcp_service.common.version_schemas import RestoreVersionResponse
from superset.mcp_service.version_history import (
    chart_versions,
    restore_object_version,
)


@tool(
    tags=["mutate"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(
        title="Restore chart version",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def restore_chart_version(
    request: RestoreChartVersionRequest, ctx: Context
) -> RestoreVersionResponse:
    """Restore a chart to one of its earlier versions.

    Get ``version_uuid`` from list_chart_versions; never restore the current
    version. The restore is saved as a new version, so it can be undone too.
    Only editors of the chart can restore it, and only when version history
    is enabled. A RestoreRefused error explains why that version cannot be
    restored (for example, its dataset no longer exists).

    Example:
    ```json
    {"identifier": 123, "version_uuid": "<version_uuid from list_chart_versions>"}
    ```

    When ``permission_denied`` is true, do not retry; ask the user.
    """
    await ctx.info(
        "Restoring chart version: identifier=%s version_uuid=%s"
        % (request.identifier, request.version_uuid)
    )
    response: RestoreVersionResponse = restore_object_version(
        chart_versions(), request.identifier, request.version_uuid
    )
    if response.permission_denied:
        await ctx.warning(
            "Chart version restore refused: identifier=%s" % (request.identifier,)
        )
    return response
