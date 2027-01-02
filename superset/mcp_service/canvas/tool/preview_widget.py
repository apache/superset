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
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import requests
from fastmcp.tools import ToolResult
from flask import current_app
from mcp.types import ImageContent, TextContent
from superset_core.canvas import WidgetResolver
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.canvas.data import PlacementData, run_binding, RuntimeFilter, source_of
from superset.canvas.definition.ops import current_props
from superset.canvas.definition.registry import (
    get_widget_resolver,
    get_widget_types,
    widget_type_available,
)
from superset.canvas.definition.render import render_context
from superset.canvas.definition.versions import DefinitionVersionError
from superset.canvas.field_metadata import FieldMetadata
from superset.commands.canvas.draft import CanvasDraft, load_draft
from superset.commands.canvas.exceptions import (
    CanvasDraftNotFoundError,
    CanvasForbiddenError,
    CanvasNotFoundError,
)
from superset.daos.canvas import CanvasDAO
from superset.mcp_service.canvas.preview_layers import checks_of, Layer, outline_of
from superset.mcp_service.canvas.schemas import PreviewWidgetResponse
from superset.mcp_service.canvas.tool.canvas_draft_common import (
    canvas_mismatch,
    draft_refusal,
    draft_url,
)
from superset.mcp_service.canvas.tool.canvas_ops_common import (
    absolute_url,
    can_view_query,
    keeps_own_data,
    query_error,
    UNREAD_REASON,
)
from superset.models.canvas import Canvas
from superset.utils import json
from superset.utils.urls import sanitize_url_for_logging
from superset.widgets.controls import FUNCTION_ALTERNATIVES, javascript_functions
from superset.widgets.format_validation import format_warnings

logger = logging.getLogger(__name__)

SAMPLE_ROWS = 10
RENDER_TIMEOUT_SECONDS = 15
MAX_RENDER_WARNINGS = 10
MAX_RENDER_WARNING_LENGTH = 500
# Why a widget wasn't drawn, beside ``rendered: false``. What that means for the
# caller is said once, in the tool's description.
RENDERER_FAILED_REASON = "The renderer failed."
ROWS_NOT_SENT_REASON = "The widget's rows couldn't be sent to the renderer."
RENDERER_ANSWERED_NOTHING_REASON = (
    "The renderer answered with nothing to check the widget by."
)
SAVED_CHART_REASON = (
    "A saved chart's rows come from its own query, which this preview doesn't "
    "run. Preview the chart itself by its chartId."
)
SAVED_CHART_ID_REASON = (
    "A saved chart's rows come from its own query, which this preview doesn't "
    "run. Preview chart {chart_id} itself."
)
# How a renderer says it doesn't draw a widget type.
UNSUPPORTED_STATUSES = frozenset({404, 501})
UNSUPPORTED_REASON = "The renderer doesn't draw {widget_type} widgets."
NO_RENDERER_MESSAGE = "No outline: this server has no widget renderer."
# What a caller that names no layers asks for, and all a renderer that
# doesn't read ``layers`` draws.
LEGACY_LAYERS: tuple[Layer, ...] = ("image",)
# The canvas page's content width and grid, for sizing a placement in pixels.
PAGE_WIDTH = 1360
GAP = 16


class UnsupportedWidgetTypeError(Exception):
    """The renderer doesn't draw this widget type."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


def _loggable_url(url: str) -> str:
    """``url`` without credentials, query string or fragment."""
    try:
        return sanitize_url_for_logging(url)
    except ValueError:
        return "(unparsable URL)"


def _render_url(url: str, widget_type: str) -> str:
    """``<url>/render/<widget type>``, keeping the URL's query string."""
    parts = urlsplit(url)
    path = f"{parts.path.rstrip('/')}/render/{quote(widget_type, safe='')}"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _is_pixels(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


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
    *,
    widget_type: str,
    layers: Sequence[Layer] = LEGACY_LAYERS,
    fields: dict[str, FieldMetadata] | None = None,
    coltypes: dict[str, int] | None = None,
) -> dict[str, Any]:
    theme = current_app.config["THEME_DARK"] if dark else None
    theme = theme or current_app.config["THEME_DEFAULT"]
    colors = definition.get("settings", {}).get("colors", {})
    body = {
        "props": props,
        "rows": rows,
        "fields": fields or {},
        "coltypes": coltypes or {},
        "theme": theme,
        "scheme": colors.get("scheme"),
        "labelColors": colors.get("labelColors", {}),
        "width": size[0],
        "height": size[1],
        "widgetType": widget_type,
        "layers": list(layers),
    }
    response = requests.post(
        _render_url(url, widget_type),
        # As the canvas page gets the rows: dates as epoch milliseconds.
        data=json.dumps(body, default=json.json_int_dttm_ser, ignore_nan=True),
        headers={"Content-Type": "application/json"},
        timeout=RENDER_TIMEOUT_SECONDS,
    )
    if response.status_code in UNSUPPORTED_STATUSES:
        raise UnsupportedWidgetTypeError(response.status_code)
    if not 200 <= response.status_code < 300:
        raise requests.HTTPError(response=response)
    return response.json()


def _with_rows(
    result: dict[str, Any],
    props: dict[str, Any],
    runtime_filters: list[RuntimeFilter] | None = None,
) -> PlacementData:
    """Run the widget's query, if it has one, and record what came back."""
    binding = props.get("dataBinding")
    if not isinstance(binding, dict) or source_of(binding) is None:
        if keeps_own_data(result.get("widget_type")):
            result.setdefault("warnings", []).append(UNREAD_REASON)
        return PlacementData([], None, None)
    data = run_binding(binding, runtime_filters)
    rows = data.rows
    result["fields"] = data.fields
    result["coltypes"] = data.coltypes
    result["row_count"] = len(rows)
    result["columns"] = list(rows[0]) if rows else []
    result["sample_rows"] = rows[:SAMPLE_ROWS]
    if data.query and can_view_query():
        result["query"] = data.query
        result["query_language"] = data.language
    if not rows:
        result.setdefault("warnings", []).append("The widget's query returned no rows")
    return data


def _with_render(
    result: dict[str, Any],
    url: str,
    props: dict[str, Any],
    rows: list[dict[str, Any]],
    definition: dict[str, Any],
    size: tuple[int, int],
    dark: bool,
    *,
    widget_type: str,
    layers: Sequence[Layer] = LEGACY_LAYERS,
    fields: dict[str, FieldMetadata] | None = None,
    coltypes: dict[str, int] | None = None,
) -> str | None:
    """Render the widget, record what the renderer read and warned, return the
    PNG when the image was asked for."""
    warnings = result.setdefault("warnings", [])
    try:
        rendered = _render(
            url,
            props,
            rows,
            definition,
            size,
            dark,
            widget_type=widget_type,
            layers=layers,
            fields=fields,
            coltypes=coltypes,
        )
    except UnsupportedWidgetTypeError as ex:
        # A wrong base URL also answers 404, for every type, and the caller's
        # reason can't tell it apart from a type the renderer doesn't draw.
        logger.warning(
            "Canvas widget renderer %s answered %s for widget type %r, so the "
            "widget was not drawn. If every widget type gets a 404, check "
            "CANVAS_WIDGET_RENDERER_URL.",
            _loggable_url(url),
            ex.status,
            widget_type,
        )
        _not_rendered(result, UNSUPPORTED_REASON.format(widget_type=widget_type))
        return None
    except (requests.RequestException, ValueError, TypeError, RecursionError) as ex:
        # TypeError: rows the JSON encoder can't write, before any request.
        # RecursionError: an answer nested too deep to decode. Renderer URLs,
        # response bodies and exception strings are not public.
        logger.warning("Canvas widget renderer failed (%s)", type(ex).__name__)
        _not_rendered(
            result,
            ROWS_NOT_SENT_REASON
            if isinstance(ex, TypeError)
            else RENDERER_FAILED_REASON,
        )
        return None
    if not isinstance(rendered, dict):
        logger.warning("Canvas widget renderer returned an unsuccessful result")
        _not_rendered(result, RENDERER_FAILED_REASON)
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
            _not_rendered(result, RENDERER_FAILED_REASON)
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
    return _with_layers(result, rendered, layers)


def _with_layers(
    result: dict[str, Any], rendered: dict[str, Any], layers: Sequence[Layer]
) -> str | None:
    """Record what the renderer read of the widget; return the PNG when the
    image was asked for. An image nobody asked for is dropped."""
    if "outline" in layers and (outline := outline_of(rendered.get("outline"))):
        result["outline"] = outline
    if (checks := checks_of(rendered.get("checks"))) is not None:
        result["checks"] = checks
    image = rendered.get("png")
    if isinstance(image, str) and image and "image" in layers:
        width, height = rendered.get("width"), rendered.get("height")
        size = f"{width}x{height} " if _is_pixels(width) and _is_pixels(height) else ""
        result["image"] = f"attached, {size}PNG"
        return image
    if not {"outline", "checks", "option"} & result.keys():
        logger.warning("Canvas widget renderer answered with no layer asked for")
        _not_rendered(result, RENDERER_ANSWERED_NOTHING_REASON)
    return None


def _not_rendered(result: dict[str, Any], reason: str) -> None:
    """Record that the widget wasn't drawn, and why."""
    result["rendered"] = False
    result["not_rendered_reason"] = reason


def _saved_chart_reason(chart_id: Any) -> str:
    """Why a saved chart isn't drawn, naming it when its id is usable."""
    if isinstance(chart_id, int) and not isinstance(chart_id, bool) and chart_id > 0:
        return SAVED_CHART_ID_REASON.format(chart_id=chart_id)
    return SAVED_CHART_REASON


def _not_drawn(result: dict[str, Any], props: dict[str, Any], outline: bool) -> None:
    """Say why the widget wasn't sent to the renderer."""
    if result.get("widget_type") == "chart":
        # Its rows come from the chart's own query, which the preview doesn't
        # run: without this, an answer with no rows and no renderer reads as
        # that query having run.
        _not_rendered(result, _saved_chart_reason(props.get("chartId")))
    elif outline:
        result.setdefault("warnings", []).append(NO_RENDERER_MESSAGE)


def _layers(outline: bool, image: bool) -> list[Layer]:
    """What to ask a renderer for: checks always, being text."""
    asked: list[Layer] = ["outline"] if outline else []
    asked.append("checks")
    if image:
        asked.append("image")
    return asked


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


def _viewed_props(
    widget_type: str | None, props: dict[str, Any], version: int | None
) -> dict[str, Any]:
    """Props as the canvas page renders them, at the type's current version.

    Stored props from an older version are upgraded, so compatibility pins a
    migrator adds reach the renderer. Props that can't be upgraded (a newer
    version or a failing migrator) are previewed as stored, as the page keeps
    them.
    """
    widget = get_widget_types().get(widget_type or "")
    if widget is None:
        return props
    try:
        return current_props(widget, props, version)
    except ValueError:
        return props


def _definition(
    canvas_id: int | str, draft_token: str | None
) -> _PreviewSource | dict[str, Any]:
    """Resolve the preview once, using the draft's canvas when a token is given."""
    if draft_token:
        try:
            draft = load_draft(draft_token)
        except (
            CanvasDraftNotFoundError,
            CanvasNotFoundError,
            CanvasForbiddenError,
        ) as ex:
            return draft_refusal(ex)
        if mismatch := canvas_mismatch(draft, canvas_id):
            return {"error": mismatch, "error_type": "ValidationError"}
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


def _preview_widget_unbounded(
    canvas_id: int | str,
    placement_id: str,
    dark: bool,
    draft_token: str | None = None,
    runtime_filters: list[RuntimeFilter] | None = None,
    include_outline: bool = False,
    include_image: bool = True,
) -> tuple[dict[str, Any], str | None, list[str]]:
    """The preview, its image, and the widget's advisory format warnings."""
    source = _definition(canvas_id, draft_token)
    if isinstance(source, dict):
        return source, None, []
    definition = source.definition
    result: dict[str, Any] = {
        "canvas_id": source.canvas.id,
        "url": draft_url(source.draft)
        if source.draft
        else absolute_url(source.canvas.url),
    }
    node = definition["nodes"].get(placement_id)
    if node is None:
        return (
            {
                **result,
                "error": f"No placement {placement_id!r} on this canvas",
                "error_type": "CanvasPlacementNotFoundError",
            },
            None,
            [],
        )
    widget_type = node.get("widgetType")
    props = node.get("props") or {}
    version = node.get("schemaVersion")
    if widget_id := node.get("widgetId"):
        widget = source.resolver.widgets({widget_id}).get(widget_id)
        if widget is None:
            return (
                {
                    **result,
                    "error": f"The widget {placement_id!r} holds no longer exists",
                    "error_type": "WidgetNotFoundError",
                },
                None,
                [],
            )
        widget_type, props = widget.widget_type, widget.props
        version = widget.schema_version
    if widget_type is None or not widget_type_available(widget_type):
        return (
            {
                **result,
                "placement_id": placement_id,
                "error": "This widget is unavailable: its type isn't registered "
                "here, or isn't available to you",
                "error_type": "WidgetTypeUnavailableError",
            },
            None,
            [],
        )
    props = _viewed_props(widget_type, props, version)
    result.update(placement_id=placement_id, widget_type=widget_type)
    advisory = format_warnings(widget_type, props)
    if widget_type == "echarts" and (
        found := javascript_functions(props.get("echartsOptions"))
    ):
        return (
            {
                **result,
                "error": (
                    f"echartsOptions.{found[0]} is a JavaScript function, which a "
                    f"JSON option cannot carry; {FUNCTION_ALTERNATIVES}"
                ),
                "error_type": "WidgetContentError",
            },
            None,
            advisory,
        )
    try:
        data = _with_rows(result, props, runtime_filters)
    except Exception as ex:  # pylint: disable=broad-except
        result.update(query_error(ex))
        return result, None, advisory
    if widget_type == "echarts" and not _draws_series(props):
        result.setdefault("warnings", []).append(
            "The ECharts option has no series, so the chart draws only its "
            "axes. Add series to echartsOptions, or set chartType."
        )
    url = current_app.config.get("CANVAS_WIDGET_RENDERER_URL")
    if not url or not widget_type or widget_type == "chart":
        _not_drawn(result, props, include_outline)
        return result, None, advisory
    size = _pixel_size(definition, placement_id)
    image = _with_render(
        result,
        url,
        props,
        data.rows,
        definition,
        size,
        dark,
        widget_type=widget_type,
        layers=_layers(include_outline, include_image),
        fields=data.fields,
        coltypes=data.coltypes,
    )
    return result, image, advisory


def _preview_widget_impl(
    canvas_id: int | str,
    placement_id: str,
    dark: bool,
    draft_token: str | None = None,
    runtime_filters: list[RuntimeFilter] | None = None,
    include_outline: bool = False,
    include_image: bool = True,
) -> tuple[dict[str, Any], str | None]:
    """Bound the combined query, renderer and format warning payload."""
    result, image, advisory = _preview_widget_unbounded(
        canvas_id,
        placement_id,
        dark,
        draft_token,
        runtime_filters,
        include_outline=include_outline,
        include_image=include_image,
    )
    # The format warnings are advisory, so they come last: what the query and
    # the renderer report (no rows, no series) must survive the cap.
    if warnings := [*result.get("warnings", []), *advisory]:
        result["warnings"] = [
            warning[:MAX_RENDER_WARNING_LENGTH]
            for warning in warnings[:MAX_RENDER_WARNINGS]
        ]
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
    include_outline: bool = False,
    include_image: bool = True,
) -> PreviewWidgetResponse:
    """Check a widget the way a viewer will see it, after adding or changing it.

    Runs the placement's query as you and returns the row count and sample
    rows. ``rendered: false`` means the widget wasn't drawn, for the reason in
    ``not_rendered_reason`` or ``error``: don't present it as checked. When the
    deployment has a widget renderer, it also draws the widget: a PNG at the
    placement's size (skip it with ``include_image=False``), ``checks`` of what
    it shows and, with ``include_outline``, the widget as text. A ``chart``
    widget, which places a saved chart, is never drawn and its query doesn't
    run here: preview the chart itself by its chartId. For ``echarts`` widgets
    it also returns the option as rendered and warnings (unbound fields,
    empty data, raw objects in tooltips or labels).
    ``dark`` renders with the dark theme. Fix what it reports with
    ``apply_canvas_draft_ops`` and preview again. ECharts and bound Markdown
    widgets also get advisory warnings for a literal dollar before a currency
    format, which add/set_props don't return. With ``draft_token``, previews
    the placement as it is in that draft.

    Also returns ``query``, the query that ran, when the user can view
    queries: use it when asked what a chart computes. ``filters`` narrows the
    query the way the canvas's filters do, one ``{datasetId, column, values}``
    per select filter value or ``{datasetId, column, timeRange}`` per time
    range filter value (``semanticViewId`` and its ``semanticSelectionVersion``
    for a semantic view); filters on other sources don't apply.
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
