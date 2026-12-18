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

"""Move charts and text tiles through the shared dashboard layout mechanism."""

import logging

from fastmcp import Context
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.extensions import db, event_logger
from superset.mcp_service.dashboard.layout_placement import (
    ComponentPlacementError,
    describe_layout_components,
    place_layout_component,
)
from superset.mcp_service.dashboard.layout_validation import (
    layout_chart_ids,
    rebuild_parent_chains,
    validate_dashboard_layout,
)
from superset.mcp_service.dashboard.schemas import (
    DashboardLayoutComponent,
    MoveDashboardComponentRequest,
    MoveDashboardComponentResponse,
)
from superset.mcp_service.dashboard.tool.governance_utils import (
    dashboard_url,
    find_and_authorize_dashboard,
    managed_dashboard_refusal,
    refresh_policy_refusal,
)
from superset.utils import json

logger = logging.getLogger(__name__)


@tool(
    tags=["mutate"],
    class_permission_name="Dashboard",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Move dashboard component",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
def move_dashboard_component(  # noqa: C901
    request: MoveDashboardComponentRequest, ctx: Context
) -> MoveDashboardComponentResponse:
    """Move a CHART, MARKDOWN, HEADER or DIVIDER by its layout component ID.

    Discover IDs and coordinates with get_dashboard_layout(include_components=true).
    Supply placement with target_tab (tab ID/name, or GRID_ID for untabbed content),
    row (an existing ROW/COLUMN ID or zero-based tab/grid child index), and column
    (zero-based child insertion index). Indices refer to the destination after
    removing the component. An integer row always inserts a new ROW for charts
    or markdown at that tab/grid child index; use an ID to join an existing
    ROW/COLUMN. Without target_tab, retain the component's section unless row
    or beside selects another section. Omit row to append a new row/band. For bands,
    row inserts a band, or column alone selects the band index in the tab/grid.
    Discovery row_index is local to the nearest ROW's parent (possibly COLUMN),
    not necessarily the tab/grid; use row_id to address a nested row.

    Alternatively supply placement.beside with a chart or tile component ID;
    insert after it, or before it with before=true. A supplied target_tab must
    agree with that component's tab. Headers/dividers remain bands beside the
    chart's containing row, not children of that row. Tiles beside a band in a
    TAB/GRID get a new ROW beside that band. Bands cannot be resized.
    Optional width/height resize charts or markdown tiles without modifying
    chart definitions or dashboard chart associations. Overflow is refused.

    Requires dashboard write permission and editorship. Externally managed
    dashboards refuse mutations with managed_externally=True; do not retry.
    Malformed trees and invalid destinations produce an error without a write.
    Concurrent layout edits are last-write-wins, with no optimistic locking;
    avoid simultaneous edits from the UI and MCP clients.

    Example: {"dashboard_id": 42, "component_id": "MARKDOWN-note",
              "placement": {"beside": "CHART-sales"}, "width": 4}
    """
    dashboard, error = find_and_authorize_dashboard(
        request.dashboard_id, MoveDashboardComponentResponse
    )
    if error is not None:
        return error
    assert dashboard is not None
    if refusal := managed_dashboard_refusal(dashboard):
        return MoveDashboardComponentResponse(
            dashboard_id=request.dashboard_id, managed_externally=True, error=refusal
        )
    if policy_refusal := refresh_policy_refusal(dashboard):
        return MoveDashboardComponentResponse(
            dashboard_id=request.dashboard_id, error=policy_refusal
        )
    try:
        with event_logger.log_context(action="mcp.move_dashboard_component.validation"):
            try:
                layout = json.loads(dashboard.position_json or "{}")
            except (ValueError, TypeError):
                return MoveDashboardComponentResponse(
                    dashboard_id=request.dashboard_id,
                    error="Dashboard has malformed position_json.",
                )
            if not isinstance(layout, dict):
                return MoveDashboardComponentResponse(
                    dashboard_id=request.dashboard_id,
                    error="Dashboard layout must be a JSON object.",
                )
            if layout and (layout_error := validate_dashboard_layout(layout, None)):
                return MoveDashboardComponentResponse(
                    dashboard_id=request.dashboard_id,
                    error=f"Dashboard has a malformed layout: {layout_error}",
                )
            original_chart_ids = layout_chart_ids(layout)
            component = layout.get(request.component_id)
            if not isinstance(component, dict):
                return MoveDashboardComponentResponse(
                    dashboard_id=request.dashboard_id,
                    error=f"Unknown component ID: '{request.component_id}'.",
                )
            if request.width is not None or request.height is not None:
                if component.get("type") not in {"CHART", "MARKDOWN"}:
                    return MoveDashboardComponentResponse(
                        dashboard_id=request.dashboard_id,
                        error="Only CHART and MARKDOWN components can be resized.",
                    )
                for field in ("width", "height"):
                    if (value := getattr(request, field)) is not None:
                        component.setdefault("meta", {})[field] = value
            try:
                place_layout_component(layout, request.component_id, request.placement)
            except ComponentPlacementError as exc:
                return MoveDashboardComponentResponse(
                    dashboard_id=request.dashboard_id, error=str(exc)
                )
            layout = rebuild_parent_chains(layout)
            if layout_error := validate_dashboard_layout(layout, original_chart_ids):
                return MoveDashboardComponentResponse(
                    dashboard_id=request.dashboard_id,
                    error=f"Resulting dashboard layout is invalid: {layout_error}",
                )
            summary = next(
                item
                for item in describe_layout_components(layout)
                if item["id"] == request.component_id
            )
            result = MoveDashboardComponentResponse(
                dashboard_id=dashboard.id,
                dashboard_url=dashboard_url(dashboard),
                component=DashboardLayoutComponent(**summary),
            )
        with event_logger.log_context(action="mcp.move_dashboard_component.db_write"):
            dashboard.position_json = json.dumps(layout)
            db.session.commit()  # pylint: disable=consider-using-transaction
            try:
                db.session.refresh(dashboard)
            except SQLAlchemyError:
                logger.warning("Dashboard updated but refresh failed", exc_info=True)
        return result
    except SQLAlchemyError:
        try:
            db.session.rollback()  # pylint: disable=consider-using-transaction
        except SQLAlchemyError:
            logger.warning("Database rollback failed", exc_info=True)
        logger.exception("Dashboard component move failed")
        return MoveDashboardComponentResponse(
            dashboard_id=request.dashboard_id,
            error="Failed to update dashboard due to a database error.",
        )
