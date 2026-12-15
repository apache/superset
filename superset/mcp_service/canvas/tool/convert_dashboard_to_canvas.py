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
"""MCP tool: convert_dashboard_to_canvas"""

from __future__ import annotations

from typing import Any

from marshmallow import ValidationError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.canvas.schemas import CanvasFromDashboardSchema
from superset.commands.canvas.convert_dashboard import (
    ConvertDashboardToCanvasCommand,
    report_payload,
)
from superset.commands.canvas.exceptions import (
    CanvasInvalidError,
    DefinitionInvalidError,
)
from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
)
from superset.mcp_service.canvas.schemas import ConvertDashboardResponse
from superset.mcp_service.canvas.tool.canvas_ops_common import absolute_url


def _convert_dashboard_to_canvas_impl(
    dashboard_id: int | str, title: str | None, slug: str | None
) -> dict[str, Any]:
    try:
        item = CanvasFromDashboardSchema().load(
            {k: v for k, v in {"title": title, "slug": slug}.items() if v is not None}
        )
    except ValidationError as ex:
        return {
            "error": "Invalid canvas",
            "error_type": "ValidationError",
            "errors": ex.messages,
        }
    try:
        converted = ConvertDashboardToCanvasCommand(
            dashboard_id, item.get("title"), item.get("slug")
        ).run()
    except (DashboardNotFoundError, DashboardAccessDeniedError):
        # One answer for both, as the dashboard API gives: a dashboard the
        # caller may not read must look like one that does not exist.
        return {
            "error": f"Dashboard {dashboard_id} not found, or no access to it",
            "error_type": "DashboardNotFoundError",
        }
    except CanvasInvalidError as ex:
        return {
            "error": "Invalid canvas",
            "error_type": "ValidationError",
            "errors": ex.normalized_messages(),
        }
    except DefinitionInvalidError as ex:
        return {
            "error": str(ex.message),
            "error_type": "ValidationError",
            "errors": [
                {"path": issue.path, "message": issue.message} for issue in ex.issues
            ],
        }
    canvas = converted.canvas
    return {
        "id": canvas.id,
        "url": absolute_url(canvas.url),
        "revision": canvas.revision,
        "report": report_payload(converted.report),
    }


@tool(
    tags=["mutate"],
    class_permission_name="Canvas",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Create a canvas from a dashboard",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
def convert_dashboard_to_canvas(
    dashboard_id: int | str,
    title: str | None = None,
    slug: str | None = None,
) -> ConvertDashboardResponse:
    """Copy a dashboard (by id or slug) into a new published canvas and return
    its id, URL, revision and a conversion report. The dashboard is not
    changed, and the canvas shows the same saved charts.

    The layout maps one to one: rows, columns and tabs keep their places,
    native select and time range filters become filter widgets, and
    cross-filter scopes and settings carry over. ``report`` lists what the
    canvas does not model and was left out, such as other filter types or
    charts the caller cannot read; tell the person about each entry. Pass
    ``title`` to name the canvas (the dashboard's title by default) and
    ``slug`` for a readable URL. Edit the result with ``create_canvas_draft``.
    The canvas is published as it is created, so this tool is available only
    where agents may publish (``MCP_CANVAS_AGENT_PUBLISH``).
    """
    return ConvertDashboardResponse.model_validate(
        _convert_dashboard_to_canvas_impl(dashboard_id, title, slug)
    )
