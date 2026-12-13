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

import requests
from fastmcp.tools import ToolResult
from flask import current_app
from mcp.types import ImageContent, TextContent
from superset_core.canvas import WidgetResolver
from superset_core.mcp.decorators import tool, ToolAnnotations
from superset_core.widgets import BindingRequest

from superset.canvas.data import PlacementData, run_binding, RuntimeFilter
from superset.canvas.definition.registry import (
    get_widget_resolver,
    widget_type_available,
)
from superset.canvas.definition.render import render_context
from superset.canvas.definition.versions import DefinitionVersionError
from superset.commands.canvas.draft import CanvasDraft, load_draft
from superset.commands.canvas.exceptions import (
    CanvasDraftNotFoundError,
    CanvasForbiddenError,
    CanvasNotFoundError,
)
from superset.commands.canvas.placement_data import widget_bindings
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
from superset.models.canvas import Canvas
from superset.utils import json
from superset.widgets.controls import FUNCTION_ALTERNATIVES, javascript_functions

logger = logging.getLogger(__name__)

SAMPLE_ROWS = 10
RENDER_TIMEOUT_SECONDS = 15
MAX_RENDER_WARNINGS = 10
MAX_RENDER_WARNING_LENGTH = 500
RENDERER_FAILURE_MESSAGE = (
    "No image: the renderer could not verify the chart. The chart was not checked "
    "visually; don't report it as verified."
)
# The canvas page's content width and grid, for sizing a placement in pixels.
PAGE_WIDTH = 1360
GAP = 16


def _pixel_size(definition: dict[str, Any], placement_id: str) -> tuple[int, int]:
    root_layout = definition["root"].get("layout", {})
    columns = root_layout.get("columns", 24)
    row_unit = root_layout.get("rowUnit", 40)
    gap = root_layout.get("gap", GAP)
    placement = render_context(definition)["placements"].get(placement_id, {})
    col_span = placement.get("colSpan", columns // 2)
    row_span = placement.get("rowSpan", 8)
    column_width = (PAGE_WIDTH - gap * (columns - 1)) / columns
    width = col_span * column_width + gap * (col_span - 1)
    height = row_span * row_unit + gap * (row_span - 1)
    return round(width), round(height)


def _render(
    url: str,
    props: dict[str, Any],
    rows: list[dict[str, Any]],
    definition: dict[str, Any],
    size: tuple[int, int],
    dark: bool,
) -> dict[str, Any]:
    theme = current_app.config["THEME_DARK"] if dark else None
    theme = theme or current_app.config["THEME_DEFAULT"]
    colors = definition.get("settings", {}).get("colors", {})
    response = requests.post(
        f"{url.rstrip('/')}/render/echarts",
        json={
            "props": props,
            "rows": rows,
            "theme": theme,
            "scheme": colors.get("scheme"),
            "labelColors": colors.get("labelColors", {}),
            "width": size[0],
            "height": size[1],
        },
        timeout=RENDER_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()


def _sample(data: PlacementData) -> dict[str, Any]:
    rows = data.rows
    sample: dict[str, Any] = {
        "row_count": len(rows),
        "columns": list(rows[0]) if rows else [],
        "sample_rows": rows[:SAMPLE_ROWS],
    }
    if data.query and can_view_query():
        sample["query"] = data.query
        sample["query_language"] = data.language
    return sample


def _with_rows(
    result: dict[str, Any],
    queries: dict[str, dict[str, Any]],
    runtime_filters: list[RuntimeFilter] | None = None,
) -> list[dict[str, Any]]:
    """
    Run the widget's queries, if it has any, and record what came back.
    Returns the rows of a widget whose only query is ``main``, which the
    renderer draws.
    """
    if not queries:
        if keeps_own_data(result.get("widget_type")):
            result.setdefault("warnings", []).append(UNREAD_REASON)
        return []
    datasets = {
        name: run_binding(binding, runtime_filters) for name, binding in queries.items()
    }
    if list(datasets) == ["main"]:
        result.update(_sample(datasets["main"]))
        if not datasets["main"].rows:
            result["warnings"] = ["The widget's query returned no rows"]
        return datasets["main"].rows
    result["datasets"] = [
        {"name": name, **_sample(data)} for name, data in datasets.items()
    ]
    if empty := [name for name, data in datasets.items() if not data.rows]:
        result["warnings"] = [
            f"The widget's {name!r} query returned no rows" for name in empty
        ]
    return []


def _with_render(
    result: dict[str, Any],
    url: str,
    props: dict[str, Any],
    rows: list[dict[str, Any]],
    definition: dict[str, Any],
    size: tuple[int, int],
    dark: bool,
) -> str | None:
    """Render the widget, record the option and warnings, return the PNG."""
    warnings = result.setdefault("warnings", [])
    try:
        rendered = _render(url, props, rows, definition, size, dark)
    except (requests.RequestException, ValueError) as ex:
        # Renderer URLs, response bodies and exception strings are not public.
        logger.warning("Canvas widget renderer failed (%s)", type(ex).__name__)
        result["rendered"] = False
        warnings.append(RENDERER_FAILURE_MESSAGE)
        return None
    if not isinstance(rendered, dict):
        logger.warning("Canvas widget renderer returned an unsuccessful result")
        result["rendered"] = False
        warnings.append(RENDERER_FAILURE_MESSAGE)
        return None
    if error := rendered.get("error"):
        result["rendered"] = False
        if isinstance(error, str) and error.strip():
            # The operator's renderer supplies application diagnostics for
            # repairing the chart, even when no image could be produced.
            result["error"] = error[:MAX_RENDER_WARNING_LENGTH]
            result["error_type"] = "RendererError"
            if isinstance(rendered.get("option"), dict):
                result["option"] = rendered["option"]
        else:
            logger.warning("Canvas widget renderer returned a malformed error")
            warnings.append(RENDERER_FAILURE_MESSAGE)
        return None
    result["rendered"] = True
    if isinstance(rendered.get("option"), dict):
        result["option"] = rendered["option"]
    # The operator's renderer may return repair hints with a valid render.
    # Bound their size and accept strings only, never stringify arbitrary data.
    render_warnings = rendered.get("warnings")
    if isinstance(render_warnings, list):
        warnings.extend(
            warning[:MAX_RENDER_WARNING_LENGTH]
            for warning in [
                warning
                for warning in render_warnings
                if isinstance(warning, str) and warning
            ][:MAX_RENDER_WARNINGS]
        )
    image = rendered.get("png")
    if image:
        width, height = rendered.get("width"), rendered.get("height")
        result["image"] = f"attached, {width}x{height} PNG"
    return image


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
    if widget_type is None or not widget_type_available(widget_type):
        return {
            **result,
            "placement_id": placement_id,
            "error": "This widget is unavailable: its type isn't registered "
            "here, or isn't available to you",
            "error_type": "WidgetTypeUnavailableError",
        }, None
    result.update(placement_id=placement_id, widget_type=widget_type)
    if widget_type == "echarts" and (
        found := javascript_functions(props.get("echartsOptions"))
    ):
        return {
            **result,
            "error": (
                f"echartsOptions.{found[0]} is a JavaScript function, which the "
                f"widget shows as text instead of running; {FUNCTION_ALTERNATIVES}"
            ),
            "error_type": "WidgetContentError",
        }, None
    request = BindingRequest(
        str(source.canvas.id),
        placement_id,
        props,
        widget_id=widget_id or None,
    )
    try:
        rows = _with_rows(
            result, widget_bindings(widget_type, request), runtime_filters
        )
    except Exception as ex:  # pylint: disable=broad-except
        result.update(query_error(ex))
        return result, None
    if widget_type == "echarts" and not _draws_series(props):
        result.setdefault("warnings", []).append(
            "The ECharts option has no series, so the chart draws only its "
            "axes. Add series to echartsOptions, or set chartType."
        )
    url = current_app.config.get("CANVAS_WIDGET_RENDERER_URL")
    if widget_type != "echarts" or not url:
        return result, None
    size = _pixel_size(definition, placement_id)
    image = _with_render(result, url, props, rows, definition, size, dark)
    return result, image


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
) -> PreviewWidgetResponse:
    """Check a widget the way a viewer will see it, after adding or changing it.

    Runs the placement's queries as you and returns the row count and sample
    rows. For ``echarts`` widgets, when the deployment has a renderer, also
    returns the option as rendered, warnings (unbound fields, empty data,
    tooltips or labels that would print raw objects) and a PNG at the
    placement's size; ``dark`` renders it with the dark theme. Fix what it
    reports with ``apply_canvas_draft_ops`` and preview again. With
    ``draft_token``, previews the placement as it is in that draft.

    Also returns ``query``, the query that ran, when the user can view
    queries: use it when asked what a chart computes. The queries are the
    ones the widget's type builds; a type that builds several has each one's
    results in ``datasets``. ``filters`` narrows the queries the way the
    canvas's filters do, one ``{datasetId, column, values}`` per select filter
    value or ``{datasetId, column, timeRange}`` per time range filter value;
    filters on other datasets don't apply.
    """
    result, image = _preview_widget_impl(
        canvas_id, placement_id, dark, draft_token, filters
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
