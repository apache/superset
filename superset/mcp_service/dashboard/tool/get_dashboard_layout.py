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
Get dashboard layout FastMCP tool

Companion to get_dashboard_info: returns the parsed dashboard layout
(tabs, charts and text components) extracted from position_json. Use this
when get_dashboard_info's omitted_fields hint indicates position_json
was stripped and structured layout data is needed for analysis.
"""

import logging
from datetime import datetime, timezone
from functools import partial

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.extensions import event_logger
from superset.mcp_service.dashboard.permalink import (
    get_matching_dashboard_permalink_state,
    lookup_dashboard_reference,
)
from superset.mcp_service.dashboard.schemas import (
    dashboard_layout_serializer,
    DashboardError,
    DashboardLayout,
    DashboardLayoutScope,
    DashboardTab,
    DashboardTabSummary,
    GetDashboardLayoutRequest,
)
from superset.mcp_service.mcp_core import ModelGetInfoCore
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    report_tool_error,
)

logger = logging.getLogger(__name__)


def _resolve_tab(
    layout: DashboardLayout, selector: str
) -> DashboardTab | DashboardError:
    """Match an ID, or an unambiguous URL name path and exact title."""
    tabs = layout.tabs
    if not selector.strip():
        return DashboardError.create(
            "tab must not be blank. Omit tab for the full layout or use "
            "tabs_only=true to discover tab IDs and titles.",
            "tab_not_found",
        )
    if not tabs:
        return DashboardError.create(
            "This dashboard has no tabs. Omit tab to get the full layout.",
            "tab_not_found",
        )
    match_ids = layout.find_tab_ids(selector)
    matches = [tab for tab in tabs if tab.id in match_ids]
    if not matches:
        return DashboardError.create(
            "Tab not found. Use tabs_only=true to discover tab IDs, URL names "
            "and titles.",
            "tab_not_found",
        )
    if len(matches) > 1:
        return DashboardError.create(
            "Multiple tabs match this selector. Use tabs_only=true to discover "
            "their IDs, then pass a unique tab ID.",
            "ambiguous_tab",
        )
    return matches[0]


def _subtree_ids(tab_id: str, children: dict[str | None, list[str]]) -> set[str]:
    """Return a tab ID and the IDs of every tab nested under it."""
    selected_ids: set[str] = set()
    pending = [tab_id]
    while pending:
        current = pending.pop()
        if current not in selected_ids:
            selected_ids.add(current)
            pending.extend(children.get(current, []))
    return selected_ids


def _tab_summaries(
    tabs: list[DashboardTab], children: dict[str | None, list[str]]
) -> list[DashboardTabSummary]:
    """Summarize tabs with absolute depths from the full dashboard tree."""
    # The parser only emits reachable tabs and assigns each tab a single
    # enclosing parent, so walking from the top-level tabs reaches every tab.
    depths: dict[str, int] = {}
    stack = [(tab_id, 0) for tab_id in children.get(None, [])]
    while stack:
        tab_id, depth = stack.pop()
        depths[tab_id] = depth
        stack.extend((child, depth + 1) for child in children.get(tab_id, []))
    return [
        DashboardTabSummary(
            id=tab.id,
            name=tab.name,
            parent_tab_id=tab.parent_tab_id,
            depth=depths[tab.id],
            chart_count=len(tab.chart_ids),
            url_name=tab.url_name,
        )
        for tab in tabs
    ]


def _scope_layout(
    layout: DashboardLayout, request: GetDashboardLayoutRequest
) -> DashboardLayout | DashboardError:
    """Project the parsed layout without changing permalink or ancestry context.

    Scoping only ever removes tabs and component placements from the parsed layout,
    so a scoped response never contains a chart the full layout would not.
    """
    if request.untabbed_only and (request.tabs_only or request.tab is not None):
        return DashboardError.create(
            "untabbed_only cannot be combined with tab or tabs_only. "
            "Drop tab and tabs_only to retrieve charts outside every tab, "
            "or drop untabbed_only to use a tab scope.",
            "invalid_scope",
        )

    if not request.tabs_only and request.tab is None and not request.untabbed_only:
        return layout

    if request.untabbed_only:
        return layout.model_copy(
            update={
                "tabs": [],
                "charts": [chart for chart in layout.charts if chart.tab_id is None],
                "components": [
                    component
                    for component in layout.components
                    if component.tab_id is None
                ],
                "scope": DashboardLayoutScope(untabbed_only=True),
            }
        )

    tabs = layout.tabs
    if request.tabs_only and not tabs:
        return DashboardError.create(
            "This dashboard has no tabs. Use untabbed_only=true without tab "
            "or tabs_only to get charts outside every tab, or omit the scope "
            "options to get the full layout.",
            "tab_not_found",
        )
    children: dict[str | None, list[str]] = {}
    for tab in tabs:
        children.setdefault(tab.parent_tab_id, []).append(tab.id)

    selected_tab_id: str | None = None
    if request.tab is not None:
        selected = _resolve_tab(layout, request.tab)
        if isinstance(selected, DashboardError):
            return selected
        selected_tab_id = selected.id
        subtree_ids = _subtree_ids(selected.id, children)
        tabs = [tab for tab in tabs if tab.id in subtree_ids]

    scope = DashboardLayoutScope(tabs_only=request.tabs_only, tab_id=selected_tab_id)
    if request.tabs_only:
        return layout.model_copy(
            update={
                "tabs": [],
                "tab_tree": _tab_summaries(tabs, children),
                "charts": [],
                "components": [],
                "scope": scope,
            }
        )

    selected_ids: set[str] = {tab.id for tab in tabs}
    return layout.model_copy(
        update={
            "tabs": tabs,
            "charts": [
                chart for chart in layout.charts if chart.tab_id in selected_ids
            ],
            "components": [
                component
                for component in layout.components
                if component.tab_id in selected_ids
            ],
            "scope": scope,
        }
    )


@tool(
    tags=["discovery"],
    class_permission_name="Dashboard",
    annotations=ToolAnnotations(
        title="Get dashboard layout",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
async def get_dashboard_layout(
    request: GetDashboardLayoutRequest, ctx: Context
) -> DashboardLayout | DashboardError:
    """
    Get parsed dashboard layout by ID, UUID, slug, or dashboard permalink.

    Returns tabs and chart positions extracted from position_json. Pass
    include_components=true for a page of rendered CHART/MARKDOWN/HEADER/DIVIDER
    components (200-character text previews, sizes and row/column coordinates).
    components_limit (1-100, default 100) and components_offset (default 0)
    page placements within the selected scope. components_total counts them;
    pass components_next_offset to retrieve the next page until it is null.
    Chart positions are not paginated by these controls.
    text_truncated marks longer content. Chart positions always include layout
    component_id. Absent optional placement fields are omitted. Components are
    opt-in to preserve the default response size. get_dashboard_info omits
    position_json to keep responses small; call this tool for structured layout
    (e.g. to explain which charts live under which tab, or locate a chart by
    its parent tab).

    For large dashboards, pass ``tabs_only=true`` to discover the complete tab
    tree with nesting depths and descendant chart counts, without chart positions.
    Then pass ``tab="<ID, URL name path or exact title>"`` to retrieve only that
    tab's subtree and chart positions, in that precedence; duplicate titles
    require an ID. Tabs give url_name and, except with tabs_only, a url
    opening the dashboard on that tab.
    Combine both options to summarize a subtree. Pass ``untabbed_only=true``
    for charts outside every tab.
    ``components`` uses layout component IDs (not chart database IDs). Pass
    those IDs to move_dashboard_component; column_index is the zero-based
    index in parent_id's children. Unsized bands have null width/height.
    The reserved dashboard title HEADER_ID is metadata, not a layout tile.
    Parent IDs and tab paths remain relative to the full dashboard, and
    permalink state is preserved unchanged.

    If the user gives you a shared URL containing ``/dashboard/p/<key>/``, pass
    the URL or bare key as ``identifier`` (or use ``permalink_key`` alone). The
    response identifies the active tab and includes the shared filter state.

    Example usage:
    ```json
    {
        "identifier": 123
    }
    ```
    """
    await ctx.info("Retrieving dashboard layout: identifier=%s" % (request.identifier,))

    try:
        from superset.daos.dashboard import DashboardDAO

        # No eager loading: the layout serializer only reads position_json
        # (plus id/title/uuid), so Dashboard.slices is never accessed.
        with event_logger.log_context(action="mcp.get_dashboard_layout.lookup"):
            core = ModelGetInfoCore(
                dao_class=DashboardDAO,
                output_schema=DashboardLayout,
                error_schema=DashboardError,
                serializer=partial(
                    dashboard_layout_serializer,
                    include_components=request.include_components
                    and not request.tabs_only,
                ),
                supports_slug=True,
                logger=logger,
            )
            lookup_result = lookup_dashboard_reference(
                identifier=request.identifier,
                permalink_key=request.permalink_key,
                lookup=core.run_tool,
                is_found=lambda value: isinstance(value, DashboardLayout),
            )
            result = lookup_result.result
            if result is None:
                # Only reachable when the dashboard had to come from a permalink,
                # so an identifier's own "not found" error is preserved below.
                return DashboardError.create(
                    "Dashboard permalink could not be resolved. It may be invalid "
                    "or expired; ask for a fresh shared dashboard link.",
                    "permalink_not_found",
                )

        if isinstance(result, DashboardLayout):
            if lookup_result.permalink_value:
                permalink_state = get_matching_dashboard_permalink_state(
                    lookup_result, result.id, result.uuid
                )
                if permalink_state:
                    payload = result.model_dump(mode="python")
                    payload.update(
                        permalink_key=permalink_state.key,
                        filter_state=permalink_state.state,
                        is_permalink_state=True,
                    )
                    result = DashboardLayout.model_validate(payload).with_position_of(
                        result
                    )
                else:
                    await ctx.warning(
                        "permalink_key belongs to a different dashboard; ignoring "
                        "its active-tab and filter state."
                    )
            result = _scope_layout(result, request)
            if (
                isinstance(result, DashboardLayout)
                and request.include_components
                and not request.tabs_only
            ):
                total = len(result.components)
                end = request.components_offset + request.components_limit
                result = result.model_copy(
                    update={
                        "components": result.components[
                            request.components_offset : end
                        ],
                        "components_total": total,
                        "components_next_offset": end if end < total else None,
                    }
                )

        if isinstance(result, DashboardLayout):
            await ctx.info(
                "Dashboard layout retrieved: id=%s, tab_count=%s, chart_count=%s, "
                "untabbed_chart_count=%s, has_layout=%s, scope=%s"
                % (
                    result.id,
                    len(result.tab_tree) if request.tabs_only else len(result.tabs),
                    len(result.charts),
                    result.untabbed_chart_count,
                    result.has_layout,
                    result.scope.model_dump() if result.scope else None,
                )
            )
        else:
            await ctx.warning(
                "Dashboard layout retrieval failed: error_type=%s, error=%s"
                % (result.error_type, result.error)
            )

        return result

    except Exception as e:
        await report_tool_error(
            ctx, "Failed to get dashboard layout", e, identifier=request.identifier
        )
        return internal_error_response(
            DashboardError,
            "Failed to get dashboard layout",
            e,
            log=False,
            error_type="InternalError",
            timestamp=datetime.now(timezone.utc),
        )
