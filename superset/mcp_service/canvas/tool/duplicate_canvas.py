# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""MCP tool: duplicate_canvas"""

from __future__ import annotations

from typing import Any

from marshmallow import ValidationError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.canvas.schemas import CanvasDuplicateSchema
from superset.commands.canvas.duplicate import DuplicateCanvasCommand
from superset.commands.canvas.exceptions import (
    CanvasForbiddenError,
    CanvasInvalidError,
    CanvasNotFoundError,
)
from superset.mcp_service.canvas.schemas import CanvasWriteResponse
from superset.mcp_service.canvas.tool.canvas_ops_common import absolute_url


def _duplicate_canvas_impl(canvas_id: int | str, title: str | None) -> dict[str, Any]:
    try:
        item = CanvasDuplicateSchema().load(
            {k: v for k, v in {"title": title}.items() if v is not None}
        )
    except ValidationError as ex:
        return {
            "error": "Invalid canvas",
            "error_type": "ValidationError",
            "errors": ex.messages,
        }
    try:
        canvas = DuplicateCanvasCommand(canvas_id, item.get("title")).run()
    except CanvasNotFoundError:
        # A canvas the caller may not read must look like one that does
        # not exist, as it does in the canvas API.
        return {
            "error": f"Canvas {canvas_id} not found, or no access to it",
            "error_type": "CanvasNotFoundError",
        }
    except CanvasForbiddenError:
        return {
            "error": "Only the canvas' editors can duplicate it",
            "error_type": "CanvasForbiddenError",
        }
    except CanvasInvalidError as ex:
        return {
            "error": "Invalid canvas",
            "error_type": "ValidationError",
            "errors": ex.normalized_messages(),
        }
    return {
        "id": canvas.id,
        "url": absolute_url(canvas.url),
        "revision": canvas.revision,
    }


@tool(
    tags=["mutate"],
    class_permission_name="Canvas",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Duplicate a canvas",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
def duplicate_canvas(
    canvas_id: int | str,
    title: str | None = None,
) -> CanvasWriteResponse:
    """Duplicate a canvas (by id or UUID) into a new canvas you own and return
    its id, URL and revision. The source canvas is not changed.

    Only an editor of the canvas may duplicate it, as with dashboard
    copy; a viewer is refused. The copy carries the definition,
    description, CSS and theme, and placed widgets stay the same saved
    widgets. It does not carry the source's slug,
    certification, external management, editors or viewers, so nobody gains
    access through the copy; share it afterwards if needed. ``title`` names
    the copy ('Copy of <title>' by default). Edit the result with
    ``create_canvas_draft``. The copy is published as it is created, so this
    tool is available only where agents may publish
    (``MCP_CANVAS_AGENT_PUBLISH``).
    """
    return CanvasWriteResponse.model_validate(_duplicate_canvas_impl(canvas_id, title))
