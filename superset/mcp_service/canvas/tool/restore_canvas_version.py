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
MCP tool: restore_canvas_version
"""

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.mcp_service.canvas.schemas import RestoreCanvasVersionRequest
from superset.mcp_service.common.version_schemas import RestoreVersionResponse
from superset.mcp_service.version_history import (
    canvas_versions,
    restore_object_version,
)


@tool(
    tags=["mutate"],
    class_permission_name="Canvas",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Restore canvas version",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def restore_canvas_version(
    request: RestoreCanvasVersionRequest, ctx: Context
) -> RestoreVersionResponse:
    """Restore a canvas to one of its earlier versions.

    This publishes right away, without a draft, so call it only when the
    user asks to restore. Get ``version_uuid`` from
    list_canvas_versions; never restore the current version. The restore
    replaces the canvas' definition, title and settings with that
    version's (sharing stays as it is, and saved widgets keep their
    current content) and is saved as a new version, so it can be undone
    too. Placements whose
    widgets no longer exist or cannot be placed by you are left out and
    listed in ``skipped_placements``. Only editors of the canvas can
    restore it, and only when version history is enabled. A
    RestoreRefused error explains why that version cannot be restored.

    Example:
    ```json
    {"identifier": 123, "version_uuid": "<version_uuid from list_canvas_versions>"}
    ```

    When ``permission_denied`` is true, do not retry; ask the user.
    """
    await ctx.info(
        "Restoring canvas version: identifier=%s version_uuid=%s"
        % (request.identifier, request.version_uuid)
    )
    response: RestoreVersionResponse = restore_object_version(
        canvas_versions(), request.identifier, request.version_uuid
    )
    if response.permission_denied:
        await ctx.warning(
            "Canvas version restore refused: identifier=%s" % (request.identifier,)
        )
    return response
