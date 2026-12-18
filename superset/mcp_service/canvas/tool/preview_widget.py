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

"""MCP tool: preview_widget"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from fastmcp.tools import ToolResult
from mcp.types import ImageContent, TextContent
from superset_core.canvas import WidgetResolver
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.canvas.data import run_binding, RuntimeFilter
from superset.canvas.definition.registry import get_widget_resolver
from superset.canvas.definition.versions import DefinitionVersionError
from superset.commands.canvas.draft import CanvasDraft, load_draft
from superset.commands.canvas.exceptions import (
    CanvasDraftNotFoundError,
    CanvasForbiddenError,
    CanvasNotFoundError,
)
from superset.daos.canvas import CanvasDAO
from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
from superset.mcp_service.canvas.tool.canvas_draft_common import draft_url, NOT_FOUND
from superset.mcp_service.canvas.tool.canvas_ops_common import (
    absolute_url,
    can_view_query,
    keeps_own_data,
    query_error,
    UNREAD_REASON,
)
from superset.mcp_service.canvas.widget_inspect import (
    describe_view,
    look_at_placement,
)
from superset.models.canvas import Canvas
from superset.utils import json
from superset.widgets.controls import FUNCTION_ALTERNATIVES, javascript_functions

logger = logging.getLogger(__name__)

SAMPLE_ROWS = 10


def _with_rows(
    result: dict[str, Any],
    props: dict[str, Any],
    runtime_filters: list[RuntimeFilter] | None = None,
) -> list[dict[str, Any]]:
    """Run the widget's query, if it has one, and record what came back."""
    binding = props.get("dataBinding")
    if not isinstance(binding, dict) or not binding.get("datasetId"):
        if keeps_own_data(result.get("widget_type")):
            result.setdefault("warnings", []).append(UNREAD_REASON)
        return []
    data = run_binding(binding, runtime_filters)
    rows = data.rows
    result["row_count"] = len(rows)
    result["columns"] = list(rows[0]) if rows else []
    result["sample_rows"] = rows[:SAMPLE_ROWS]
    if data.query and can_view_query():
        result["query"] = data.query
        result["query_language"] = data.language
    if not rows:
        result["warnings"] = ["The widget's query returned no rows"]
    return rows


def _draws_series(props: dict[str, Any]) -> bool:
    """Whether an echarts widget has anything to draw: series of its own, or
    the ones ``chartType`` generates."""
    if props.get("chartType"):
        return True
    options = props.get("echartsOptions")
    return bool(isinstance(options, dict) and options.get("series"))


@dataclass
class _PreviewSource:
    """One authorized definition and the resolver and URL that belong to it."""

    definition: dict[str, Any]
    canvas: Canvas
    resolver: WidgetResolver
    draft: CanvasDraft | None = None


def _definition(
    canvas_id: int | str, draft_token: str | None
) -> _PreviewSource | dict[str, Any]:
    """Resolve the preview once, using the draft's canvas when a token is given."""
    if draft_token:
        try:
            draft = load_draft(draft_token)
        except (CanvasDraftNotFoundError, CanvasNotFoundError, CanvasForbiddenError):
            return {"error": NOT_FOUND, "error_type": "DraftUnavailable"}
        # The draft's canvas and the one named have to agree, as the REST
        # route insists: a token must not read another canvas. Compared on
        # the draft's own canvas, so the lookup stays a single one.
        if str(canvas_id) not in {str(draft.canvas.id), str(draft.canvas.uuid)}:
            return {"error": NOT_FOUND, "error_type": "DraftUnavailable"}
        return _PreviewSource(draft.definition, draft.canvas, draft.resolver(), draft)
    canvas = CanvasDAO.find_by_id_or_uuid(str(canvas_id))
    if canvas is None:
        return {
            "error": f"Canvas {canvas_id} not found, or no access to it",
            "error_type": "CanvasNotFoundError",
        }
    try:
        definition = CanvasDAO.load(canvas)
    except DefinitionVersionError as ex:
        return {"error": str(ex), "error_type": "DefinitionVersionError"}
    return _PreviewSource(definition, canvas, get_widget_resolver())


def _preview_widget_impl(
    canvas_id: int | str,
    placement_id: str,
    dark: bool,
    draft_token: str | None = None,
    runtime_filters: list[RuntimeFilter] | None = None,
    include_outline: bool = False,
    include_image: bool = False,
) -> tuple[dict[str, Any], str | None]:
    source = _definition(canvas_id, draft_token)
    if isinstance(source, dict):
        return source, None
    definition = source.definition
    result: dict[str, Any] = {
        "canvas_id": source.canvas.id,
        "url": draft_url(source.draft)
        if source.draft
        else absolute_url(source.canvas.url),
    }
    node = definition["nodes"].get(placement_id)
    if node is None:
        return {
            **result,
            "error": f"No placement {placement_id!r} on this canvas",
            "error_type": "CanvasPlacementNotFoundError",
        }, None
    widget_type = node.get("widgetType")
    props = node.get("props") or {}
    if widget_id := node.get("widgetId"):
        widget = source.resolver.widgets({widget_id}).get(widget_id)
        if widget is None:
            return {
                **result,
                "error": f"The widget {placement_id!r} holds no longer exists",
                "error_type": "WidgetNotFoundError",
            }, None
        widget_type, props = widget.widget_type, widget.props
    result.update(placement_id=placement_id, widget_type=widget_type)
    if widget_type == "echarts" and (
        found := javascript_functions(props.get("echartsOptions"))
    ):
        return {
            **result,
            "error": (
                f"echartsOptions.{found[0]} is a JavaScript function, which a "
                f"JSON option cannot carry; {FUNCTION_ALTERNATIVES}"
            ),
            "error_type": "WidgetContentError",
        }, None
    try:
        _with_rows(result, props, runtime_filters)
    except Exception as ex:  # pylint: disable=broad-except
        result.update(query_error(ex))
        return result, None
    if widget_type == "echarts" and not _draws_series(props):
        result.setdefault("warnings", []).append(
            "The ECharts option has no series, so the chart draws only its "
            "axes. Add series to echartsOptions, or set chartType."
        )
    if not (include_outline or include_image):
        return result, None
    view = look_at_placement(
        source.canvas,
        source.draft,
        placement_id,
        outline=include_outline,
        image=include_image,
        dark=dark,
    )
    return result, describe_view(result, view, filtered=bool(runtime_filters))


@tool(
    tags=["discovery"],
    class_permission_name="Canvas",
    annotations=ToolAnnotations(
        title="Preview a canvas widget",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
def preview_widget(
    canvas_id: int | str,
    placement_id: str,
    dark: bool = False,
    draft_token: str | None = None,
    filters: list[RuntimeFilter] | None = None,
    include_outline: bool = False,
    include_image: bool = False,
) -> PreviewWidgetResponse:
    """Check a widget the way a viewer will see it, after adding or changing it.

    Runs the placement's query as you: row count, columns, sample rows, and
    warnings for what shows without looking. With ``draft_token``, previews
    the placement as it is in that draft. ``include_outline`` also reads the
    widget in the canvas page, opened as you in a headless browser:
    ``outline`` gives its roles, names, values and states as text, ``checks``
    the problems it shows (nothing drawn, content cut off, an error).
    ``include_image`` adds a PNG; ask for it only when a picture is needed.
    ``dark`` opens the page in dark mode. If ``rendered`` is false the page
    wasn't seen: don't report the widget as seen. Fix what it reports with
    ``apply_canvas_draft_ops`` and preview again.

    Also returns ``query``, the query that ran, when the user can view
    queries: use it when asked what a chart computes. ``filters`` narrows the
    query the way the canvas's filters do, one ``{datasetId, column, values}``
    per select filter value or ``{datasetId, column, timeRange}`` per time
    range filter value; filters on other datasets don't apply.
    """
    result, image = _preview_widget_impl(
        canvas_id,
        placement_id,
        dark,
        draft_token,
        filters,
        include_outline=include_outline,
        include_image=include_image,
    )
    response = PreviewWidgetResponse.model_validate(result)
    if image is None:
        return response
    payload = response.model_dump(exclude_none=True)
    return ToolResult(
        content=[
            TextContent(type="text", text=json.dumps(payload)),
            ImageContent(type="image", data=image, mimeType="image/png"),
        ],
        structured_content=payload,
    )
