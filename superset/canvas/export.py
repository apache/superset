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
"""Host implementations of the `superset_core.canvas.export` functions.

Every function checks canvas read access itself and reads only the published
definition; each widget's query runs through `run_binding`, so dataset and
semantic view access and row-level security apply as on the canvas page.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin
from uuid import UUID

from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from superset_core.canvas import WidgetResolver
from superset_core.canvas.export_types import (
    AppliedFilter,
    CanvasExportInfo,
    CanvasWidgetResult,
    GenericDataType,
    SkipReason,
    WidgetQueryResult,
)
from superset_core.widgets import Widget

from superset import is_feature_enabled, security_manager
from superset.canvas.data import (
    PlacementData,
    run_binding,
    RuntimeFilter,
    source_of,
)
from superset.canvas.definition.placements import placement_types
from superset.canvas.definition.registry import get_widget_resolver, get_widget_types
from superset.canvas.definition.schemas import ROOT_ID
from superset.canvas.definition.scopes import reading_order, resolve_scopes
from superset.canvas.export_filters import reaching_values
from superset.commands.canvas.exceptions import (
    CanvasExportForbiddenError,
    CanvasNotFoundError,
    CanvasPlacementNotFoundError,
)
from superset.commands.canvas.placement_data import placement_in, StoredPlacement
from superset.daos.canvas import CanvasDAO
from superset.models.canvas import Canvas
from superset.utils.urls import get_url_host

logger = logging.getLogger(__name__)


def find_exportable_canvas(canvas_id: int | UUID) -> Canvas:
    """Return the canvas if the current user may read it.

    Raises CanvasNotFoundError with the CANVAS flag off, without `can_read` on
    Canvas, or when the row filter hides the canvas, as the REST API does.
    """
    if not is_feature_enabled("CANVAS"):
        raise CanvasNotFoundError()
    if not security_manager.can_access("can_read", "Canvas"):
        raise CanvasNotFoundError()
    canvas = CanvasDAO.find_by_id_or_uuid(str(canvas_id))
    if canvas is None:
        raise CanvasNotFoundError()
    return canvas


def can_export_canvas(canvas_id: int | UUID) -> bool:
    """Whether the current user may read the canvas; see `find_exportable_canvas`."""
    try:
        find_exportable_canvas(canvas_id)
    except CanvasNotFoundError:
        return False
    return True


def can_export_data() -> bool:
    """Whether the current user may export chart data as a file."""
    # Mirrors `ChartDataRestApi._has_export_permission`.
    if is_feature_enabled("GRANULAR_EXPORT_CONTROLS"):
        return security_manager.can_access("can_export_data", "Superset")
    return security_manager.can_access("can_csv", "Superset")


def _check_export_data() -> None:
    if not can_export_data():
        raise CanvasExportForbiddenError()


@dataclass(frozen=True)
class _ReadCanvas:
    canvas: Canvas
    definition: dict[str, Any]
    resolver: WidgetResolver
    types: dict[str, type[Widget]]
    scopes: dict[str, dict[str, list[str]]]


def _read(canvas_id: int | UUID) -> _ReadCanvas:
    canvas = find_exportable_canvas(canvas_id)
    definition = CanvasDAO.load(canvas)
    resolver = get_widget_resolver()
    return _ReadCanvas(
        canvas=canvas,
        definition=definition,
        resolver=resolver,
        types=placement_types(definition["nodes"], get_widget_types(), resolver),
        scopes=resolve_scopes(definition, resolver=resolver, events=False),
    )


@dataclass(frozen=True)
class _DataWidget:
    placement: StoredPlacement
    binding: dict[str, Any]


def _data_widget(read: _ReadCanvas, node_id: str) -> _DataWidget | None:
    """The node's placement and binding, or ``None`` when nothing binds it."""
    placement = placement_in(read.definition, node_id, read.resolver)
    binding = placement.props.get("dataBinding")
    if not isinstance(binding, dict) or source_of(binding) is None:
        return None
    return _DataWidget(placement, binding)


def _data_widgets(read: _ReadCanvas) -> dict[str, _DataWidget]:
    widgets: dict[str, _DataWidget] = {}
    for node_id in reading_order(read.definition, ROOT_ID):
        # A bound placement whose widget doesn't resolve shows as unavailable.
        if node_id not in read.types:
            continue
        if (widget := _data_widget(read, node_id)) is not None:
            widgets[node_id] = widget
    return widgets


def _widget_uuid(widget_id: str | None) -> UUID | None:
    # Stored ids that aren't UUIDs are kept as written by the definition schema.
    try:
        return UUID(widget_id) if widget_id else None
    except ValueError:
        return None


def _coltype(value: Any) -> GenericDataType:
    # Unknown host column types read as strings.
    try:
        return GenericDataType(value)
    except ValueError:
        return GenericDataType.STRING


def _query_result(data: PlacementData) -> WidgetQueryResult:
    colnames = list(data.rows[0]) if data.rows else list(data.coltypes)
    return WidgetQueryResult(
        colnames=colnames,
        coltypes=[_coltype(data.coltypes.get(name)) for name in colnames],
        data=data.rows,
    )


def _run(
    read: _ReadCanvas,
    node_id: str,
    widget: _DataWidget,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> CanvasWidgetResult:
    reaching = reaching_values(read.scopes, node_id, filters, cross_filters)
    data = run_binding(widget.binding, [item.runtime_filter for item in reaching])
    return CanvasWidgetResult(
        node_id=node_id,
        widget_id=_widget_uuid(widget.placement.widget_id),
        title=_title(node_id, widget.placement),
        queries=[_query_result(data)],
        skipped_reason=None,
    )


def _title(node_id: str, placement: StoredPlacement) -> str:
    return placement.widget.name if placement.widget is not None else node_id


def run_canvas_widget(
    canvas_id: int | UUID,
    node_id: str,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> CanvasWidgetResult:
    """Run one data widget with the filter values that reach it.

    Raises CanvasNotFoundError without read access, CanvasExportForbiddenError
    without the data export permission, CanvasPlacementNotFoundError for a
    missing node or one whose widget doesn't resolve, ValueError for a node
    that is not a data widget, and whatever the query raises.
    """
    read = _read(canvas_id)
    _check_export_data()
    if node_id not in read.types:
        raise CanvasPlacementNotFoundError()
    if (widget := _data_widget(read, node_id)) is None:
        raise ValueError(f"Canvas node {node_id} is not a data widget")
    return _run(read, node_id, widget, filters, cross_filters)


def iter_canvas_widget_results(
    canvas_id: int | UUID,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> Iterator[CanvasWidgetResult]:
    """Yield each data widget's result in reading order; nothing without access.

    Raises CanvasExportForbiddenError without the data export permission, at
    the call rather than on the first result. A failing widget yields a
    `SkipReason.GENERAL` result instead of raising; a Celery soft time limit
    stops the whole export.
    """
    try:
        read = _read(canvas_id)
    except CanvasNotFoundError:
        return iter(())
    _check_export_data()
    return _iter_results(read, filters, cross_filters)


def _iter_results(
    read: _ReadCanvas,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> Iterator[CanvasWidgetResult]:
    widgets = _data_widgets(read)
    for node_id, widget in widgets.items():
        try:
            result = _run(read, node_id, widget, filters, cross_filters)
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # pylint: disable=broad-except
            logger.exception("Skipping canvas widget %s in export", node_id)
            result = CanvasWidgetResult(
                node_id=node_id,
                widget_id=_widget_uuid(widget.placement.widget_id),
                title=_title(node_id, widget.placement),
                queries=[],
                skipped_reason=SkipReason.GENERAL,
            )
        yield result


def _display_value(runtime_filter: RuntimeFilter) -> str:
    if runtime_filter.time_range:
        return runtime_filter.time_range
    return ", ".join(str(value) for value in runtime_filter.values)


def describe_canvas_export(
    canvas_id: int | UUID,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> CanvasExportInfo:
    """Return the canvas title, absolute URL and the filters actually applied.

    A filter is listed when it reaches a data widget bound to its own dataset or
    semantic view; one source is listed once. Raises CanvasNotFoundError without
    read access.
    """
    read = _read(canvas_id)
    widgets = _data_widgets(read)
    applied: dict[str, RuntimeFilter] = {}
    for node_id, widget in widgets.items():
        try:
            reaching = reaching_values(read.scopes, node_id, filters, cross_filters)
        except ValidationError:
            continue
        for item in reaching:
            if item.runtime_filter.source == source_of(widget.binding):
                applied.setdefault(item.source_node_id, item.runtime_filter)

    order = {
        node_id: i for i, node_id in enumerate(reading_order(read.definition, ROOT_ID))
    }
    sources = sorted(applied, key=lambda source: order.get(source, len(order)))
    widget_ids = {
        source: read.definition["nodes"][source]["widgetId"]
        for source in sources
        if read.definition["nodes"].get(source, {}).get("widgetId")
    }
    entities = read.resolver.widgets(set(widget_ids.values()))
    return CanvasExportInfo(
        title=read.canvas.title,
        url=urljoin(get_url_host(user_friendly=True), read.canvas.url.lstrip("/")),
        applied_filters=[
            AppliedFilter(
                name=_source_name(source, widget_ids, entities),
                display_value=_display_value(applied[source]),
            )
            for source in sources
        ],
    )


def _source_name(
    source: str, widget_ids: Mapping[str, str], entities: Mapping[str, Any]
) -> str:
    entity = entities.get(widget_ids.get(source, ""))
    return entity.name if entity is not None else source
