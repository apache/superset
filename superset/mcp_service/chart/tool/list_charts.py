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
MCP tool: list_charts (advanced filtering with metadata cache control)
"""

import logging
from typing import Annotated, Any, cast, TYPE_CHECKING

from fastmcp import Context
from pydantic import Field
from sqlalchemy import case, select
from superset_core.mcp.decorators import tool, ToolAnnotations

if TYPE_CHECKING:
    from superset.models.slice import Slice

from superset.extensions import event_logger
from superset.mcp_service.chart.chart_helpers import (
    attach_accessible_dashboards,
    user_can_use_dashboard_context,
)
from superset.mcp_service.chart.schemas import (
    ChartError,
    ChartFilter,
    ChartInfo,
    ChartLike,
    ChartList,
    ListChartsRequest,
    serialize_chart_object,
)
from superset.mcp_service.mcp_core import ModelListCore
from superset.mcp_service.privacy import (
    DATA_MODEL_METADATA_ERROR_TYPE,
    remove_chart_data_model_columns,
    request_uses_chart_data_model_filter,
    user_can_view_data_model_metadata,
)
from superset.mcp_service.utils.tool_errors import report_tool_error

logger = logging.getLogger(__name__)

# Minimal defaults for reduced token usage - users can request more via select_columns
DEFAULT_CHART_COLUMNS = [
    "id",
    "slice_name",
    "viz_type",
    "description",
    "certified_by",
    "certification_details",
    "url",
    "changed_on",
    "changed_on_humanized",
]

_DEFAULT_LIST_CHARTS_REQUEST = ListChartsRequest()

# Relationships that resolve a chart's live datasource. ``datasource_name`` is
# read through them rather than from the stored ``Slice.datasource_name``
# column, which can be stale after a dataset rename or a chart re-point.
_LIVE_DATASOURCE_RELATIONSHIPS = ("table", "semantic_view")


class _LiveDatasourceNameFilter:
    """Apply name operators to the same type-guarded datasource as serialization."""

    def __init__(self, filters: list[ChartFilter]) -> None:
        """Bind the validated name filters for the DAO invocation."""
        self.filters = filters

    def apply(self, query: Any, value: Any) -> Any:
        """Filter in SQL so counts and pagination reflect the live names."""
        from superset.connectors.sqla.models import SqlaTable
        from superset.models.slice import Slice
        from superset.semantic_layers.models import SemanticView

        # Keep this SQL expression aligned with SqlaTable.name, which supplies
        # the table name used by resolve_chart_datasource_name during serialization.
        table_name = case(
            (
                (SqlaTable.schema.isnot(None)) & (SqlaTable.schema != ""),
                SqlaTable.schema + "." + SqlaTable.table_name,
            ),
            else_=SqlaTable.table_name,
        )
        live_name = case(
            (
                Slice.datasource_type == "table",
                select(table_name)
                .where(SqlaTable.id == Slice.datasource_id)
                .correlate(Slice)
                .scalar_subquery(),
            ),
            (
                Slice.datasource_type == "semantic_view",
                select(SemanticView.name)
                .where(SemanticView.id == Slice.datasource_id)
                .correlate(Slice)
                .scalar_subquery(),
            ),
            (
                Slice.datasource_type.in_(["query", "saved_query"]),
                Slice.datasource_name,
            ),
            else_=None,
        )
        for name_filter in self.filters:
            query = query.filter(name_filter.opr.apply(live_name, name_filter.value))
        return query


class _AccessibleDashboardsFilter:
    """Apply ``dashboards`` operators to the dashboards the caller can access.

    A dashboard the caller cannot access counts as absent for every operator,
    so it gives the same rows as an id that does not exist.
    """

    def __init__(self, filters: list[ChartFilter]) -> None:
        """Bind the validated dashboard filters for the DAO invocation."""
        self.filters = filters

    def apply(self, query: Any, value: Any) -> Any:
        """Filter in SQL so counts and pagination only reflect those dashboards."""
        from flask_appbuilder.models.sqla.interface import SQLAInterface

        from superset.daos.chart import ChartDAO
        from superset.dashboards.filters import DashboardAccessFilter
        from superset.extensions import db
        from superset.models.dashboard import Dashboard
        from superset.models.slice import Slice

        # A subquery, so the dashboards it reads are not correlated with the
        # ones of the relationship's own EXISTS clause.
        accessible = (
            DashboardAccessFilter("id", SQLAInterface(Dashboard, db.session))
            .apply(db.session.query(Dashboard.id), None)
            .subquery()
        )
        is_accessible = Dashboard.id.in_(select(accessible.c.id))
        for dashboard_filter in self.filters:
            query = ChartDAO._apply_relationship_filter(
                query,
                Slice.dashboards,
                dashboard_filter.col,
                dashboard_filter.opr,
                dashboard_filter.value,
                extra_criteria=(is_accessible,),
            )
        return query


class _ChartListCore(ModelListCore[ChartList]):
    """List core that loads the live datasource whenever its name is requested.

    Requesting only plain columns makes the DAO return row tuples, which cannot
    reach the ``table`` / ``semantic_view`` relationships. Adding them to the
    DAO load list switches it to full model instances with the relationships
    eager-loaded, so the live name costs no per-chart query.
    """

    def _call_dao_list(
        self,
        filters: Any,
        order_column: str,
        order_direction: str,
        page: int,
        page_size: int,
        search: str | None,
        columns_to_load: list[str],
        custom_filters: dict[str, Any] | None = None,
    ) -> tuple[list[Any], int]:
        if "datasource_type" not in columns_to_load:
            columns_to_load = [*columns_to_load, "datasource_type"]
        if "dashboards" in columns_to_load:
            # Looked up after the page is loaded, by chart id: the relationship
            # would load whole dashboards, including ones the user cannot access.
            columns_to_load = [
                "id",
                *(col for col in columns_to_load if col not in ("id", "dashboards")),
            ]
        name_filters = [
            item for item in (filters or []) if item.col == "datasource_name"
        ]
        if name_filters:
            filters = [item for item in filters if item.col != "datasource_name"]
            custom_filters = {
                **(custom_filters or {}),
                "live_datasource_name": _LiveDatasourceNameFilter(name_filters),
            }
        dashboard_filters = [
            item for item in (filters or []) if item.col == "dashboards"
        ]
        if dashboard_filters:
            filters = [item for item in filters if item.col != "dashboards"]
            custom_filters = {
                **(custom_filters or {}),
                "accessible_dashboards": _AccessibleDashboardsFilter(dashboard_filters),
            }
        if "datasource_name" in columns_to_load:
            columns_to_load = [
                *columns_to_load,
                *(
                    rel
                    for rel in _LIVE_DATASOURCE_RELATIONSHIPS
                    if rel not in columns_to_load
                ),
            ]
        return super()._call_dao_list(
            filters=filters,
            order_column=order_column,
            order_direction=order_direction,
            page=page,
            page_size=page_size,
            search=search,
            columns_to_load=columns_to_load,
            custom_filters=custom_filters,
        )


@tool(
    tags=["core"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(
        title="List charts",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
async def list_charts(
    request: Annotated[
        ListChartsRequest | None,
        Field(
            description=(
                'Wrap parameters as {"request": {"search": "sales"}}; omit request for defaults. '
                "Do NOT pass search, page, page_size or filters as top-level arguments. "
                "For people, resolve IDs with find_users and use filters, not search."
            )
        ),
    ] = None,
    ctx: Context = None,
) -> ChartList | ChartError:
    """List charts with filtering and search.

    Returns chart metadata including id, name, viz_type, URL, and last
    modified time. Set ``request.certified`` to true to return only governed
    charts; false returns only uncertified charts, while omitting it preserves
    the unfiltered behavior.

    **IMPORTANT**: All parameters must be wrapped in a ``request`` object.
    Do NOT pass ``search``, ``page``, ``page_size``, etc. as top-level
    keyword arguments — they will be rejected. Use the ``request`` wrapper::

        # Correct usage
        list_charts(request={"search": "revenue", "page": 1, "page_size": 10})
        list_charts(request={"filters": [{"col": "slice_name", "opr": "sw", "value": "sales"}]})
        list_charts()  # no arguments returns first page with defaults

        # Wrong — causes pydantic validation errors
        list_charts(search="revenue", page=1)  # DO NOT DO THIS

    Valid filter columns for ``filters[].col``:
        ``slice_name``, ``viz_type``, ``datasource_name``, ``datasource_id``, ``editor``,
        ``created_by_fk``, ``changed_by_fk``, ``dashboards``

    Sortable columns for ``order_column``:
        ``id``, ``slice_name``, ``viz_type``, ``description``,
        ``changed_on``, ``changed_on_delta_humanized`` (alias for ``changed_on``),
        ``created_on``

    To see which dashboards each chart is on, add ``dashboards`` to
    ``select_columns``. Only dashboards the current user can access are listed,
    and the ``dashboards`` filter only matches those. Both need read access to
    dashboards.

    To filter by a person, call find_users to resolve the name to a user ID,
    then pass it as a filter: filters=[{"col": "created_by_fk", "opr": "eq",
    "value": <id>}] (or "changed_by_fk"). Do not pass the name as search.
    """
    request = request or _DEFAULT_LIST_CHARTS_REQUEST.model_copy(deep=True)
    await ctx.info(
        "Listing charts: page=%s, page_size=%s, search=%s"
        % (
            request.page,
            request.page_size,
            request.search,
        )
    )
    await ctx.debug(
        "Chart listing filters: filters=%s, order_column=%s, order_direction=%s"
        % (
            len(request.filters),
            request.order_column,
            request.order_direction,
        )
    )

    from superset.charts.filters import ChartCertifiedFilter, ChartDeletedStateFilter
    from superset.daos.chart import ChartDAO
    from superset.mcp_service.common.schema_discovery import (
        CHART_SORTABLE_COLUMNS,
        get_all_column_names,
        get_chart_columns,
    )

    can_view_data_model_metadata = user_can_view_data_model_metadata()
    if not can_view_data_model_metadata and request_uses_chart_data_model_filter(
        request.filters
    ):
        return ChartError(
            error=(
                "You don't have permission to access underlying dataset or "
                "database details for your role."
            ),
            error_type=DATA_MODEL_METADATA_ERROR_TYPE,
        )

    if (
        any(item.col == "dashboards" for item in request.filters)
        and not user_can_use_dashboard_context()
    ):
        return ChartError(
            error=(
                "You don't have permission to read dashboards, so charts can't be "
                "filtered by dashboard."
            ),
            error_type="DashboardNotAccessible",
        )

    # Get all column names dynamically from the model
    all_columns = get_all_column_names(get_chart_columns())
    sortable_columns = CHART_SORTABLE_COLUMNS
    select_columns = request.select_columns
    if not can_view_data_model_metadata:
        all_columns = remove_chart_data_model_columns(all_columns)
        sortable_columns = remove_chart_data_model_columns(sortable_columns)
        select_columns = remove_chart_data_model_columns(select_columns)

    def _serialize_chart(
        obj: "Slice | None", cols: list[str] | None
    ) -> ChartInfo | None:
        """Serialize chart object (field filtering handled by model_serializer)."""
        return serialize_chart_object(cast(ChartLike | None, obj), select_columns=cols)

    tool = _ChartListCore(
        dao_class=ChartDAO,
        output_schema=ChartInfo,
        item_serializer=_serialize_chart,
        filter_type=ChartFilter,
        default_columns=DEFAULT_CHART_COLUMNS,
        search_columns=[
            "slice_name",
            "description",
        ],
        list_field_name="charts",
        output_list_schema=ChartList,
        all_columns=all_columns,
        sortable_columns=sortable_columns,
        logger=logger,
        deleted_state_filter=ChartDeletedStateFilter,
    )

    try:
        with event_logger.log_context(action="mcp.list_charts.query"):
            custom_filters = None
            if request.certified is not None:
                custom_filters = {
                    "certified": tool.build_bound_filter(
                        ChartCertifiedFilter, request.certified
                    )
                }
            result = tool.run_tool(
                filters=request.filters,
                search=request.search,
                select_columns=select_columns,
                order_column=request.order_column,
                order_direction=request.order_direction,
                page=max(request.page - 1, 0),
                page_size=request.page_size,
                created_by_me=request.created_by_me,
                edited_by_me=request.edited_by_me,
                deleted_state=request.deleted_state,
                custom_filters=custom_filters,
            )
        dashboards_attached = False
        if "dashboards" in result.columns_requested:
            with event_logger.log_context(action="mcp.list_charts.dashboards"):
                dashboards_attached = attach_accessible_dashboards(result.charts)
        count = len(result.charts) if hasattr(result, "charts") else 0
        total_pages = getattr(result, "total_pages", None)
        await ctx.info(
            "Charts listed successfully: count=%s, total_pages=%s"
            % (count, total_pages)
        )

        # Apply field filtering via serialization context
        # Always use columns_requested (either explicit select_columns or defaults)
        # This triggers ChartInfo._filter_fields_by_context for each chart
        columns_to_filter = result.columns_requested
        # Report only fields that the serialized charts actually carry: drop
        # model columns ChartInfo does not expose (e.g. params, perm) and
        # dependencies loaded solely to compute another field.
        result.columns_loaded = [
            column
            for column in result.columns_loaded
            if column in columns_to_filter
            and column in ChartInfo.model_fields
            and (column != "dashboards" or dashboards_attached)
        ]
        await ctx.debug(
            "Applying field filtering via serialization context: columns=%s"
            % (columns_to_filter,)
        )
        with event_logger.log_context(action="mcp.list_charts.serialization"):
            return result.model_dump(
                mode="json", context={"select_columns": columns_to_filter}
            )
    except Exception as e:
        await report_tool_error(ctx, "Failed to list charts", e)
        raise
