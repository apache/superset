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
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast, TYPE_CHECKING

from flask import current_app

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_object import QueryObject
from superset.common.query_object_factory import QueryObjectFactory
from superset.common.utils.time_range_utils import (
    FROM_DATASOURCE,
    get_chart_time_scope,
    get_column_identifiers,
    get_column_types,
    get_own_filter_columns,
    get_query_column_types,
    get_time_column_filter,
    infers_main_time_column,
    select_time_range_filters,
)
from superset.constants import MCP_DASHBOARD_TIME_FILTER_SUBJECT
from superset.daos.chart import ChartDAO
from superset.daos.datasource import DatasourceDAO
from superset.explorables.base import Explorable
from superset.extensions import security_manager
from superset.models.slice import Slice
from superset.security.manager import STOCK_RAISE_FOR_ACCESS
from superset.superset_typing import Column
from superset.tasks.query_cancel import supports_chart_query_cancel
from superset.utils.core import (
    chart_scopes_x_axis,
    DatasourceDict,
    DatasourceType,
    is_adhoc_column,
    QueryObjectFilterClause,
)
from superset.utils.date_parser import is_no_time_range

if TYPE_CHECKING:
    from superset.connectors.sqla.models import BaseDatasource


def _uses_stock_raise_for_access() -> bool:
    """Check the resolved method against the original stock function.

    The semantic preflight passes empty queries. Instance wrappers and operator
    reassignment of the base-class method must keep the completed-context path.
    """
    return (
        getattr(security_manager.raise_for_access, "__func__", None)
        is STOCK_RAISE_FOR_ACCESS
    )


def authorize_semantic_view_before_metadata(
    datasource: BaseDatasource | Explorable,
    *,
    slice_: Slice | None = None,
    form_data: dict[str, Any] | None = None,
    result_type: ChartDataResultType = ChartDataResultType.FULL,
    result_format: ChartDataResultFormat = ChartDataResultFormat.JSON,
) -> bool:
    """
    Check access to a semantic view before its provider is asked for
    metadata, where that check doesn't need the completed query context.
    Returns whether it ran.

    Guest dashboard and payload checks need the completed query context, and
    an operator EXTRA_RAISE_FOR_ACCESS_BYPASS hook or a custom security
    manager's raise_for_access may read the request's queries; their
    authorization path and timing stay unchanged.
    """
    if (
        security_manager.is_guest_user()
        or current_app.config.get("EXTRA_RAISE_FOR_ACCESS_BYPASS")
        or not _uses_stock_raise_for_access()
    ):
        return False
    QueryContext(
        datasource=datasource,
        queries=[],
        slice_=slice_,
        form_data=form_data,
        result_type=result_type,
        result_format=result_format,
        cache_values={},
    ).raise_for_access()
    return True


def create_query_object_factory() -> QueryObjectFactory:
    return QueryObjectFactory(current_app.config, DatasourceDAO())


def _is_unbounded(value: object) -> bool:
    """Whether a temporal filter value sets no range."""
    return value is None or (isinstance(value, str) and is_no_time_range(value))


class QueryContextFactory:  # pylint: disable=too-few-public-methods
    _query_object_factory: QueryObjectFactory
    _authorize_semantic_before_metadata: bool
    _dashboard_render: bool

    def __init__(
        self,
        authorize_semantic_before_metadata: bool = False,
        dashboard_render: bool = False,
    ) -> None:
        self._query_object_factory = create_query_object_factory()
        self._authorize_semantic_before_metadata = authorize_semantic_before_metadata
        # Whether the context renders a chart on a dashboard, as opposed to
        # Explore; decides where the run's cancel bookkeeping is kept.
        self._dashboard_render = dashboard_render

    def create(  # pylint: disable=too-many-arguments
        self,
        *,
        current_slice: Slice | None = None,
        datasource: DatasourceDict,
        queries: list[dict[str, Any]],
        form_data: dict[str, Any] | None = None,
        result_type: ChartDataResultType | None = None,
        result_format: ChartDataResultFormat | None = None,
        force: bool = False,
        force_nonce: str | None = None,
        client_id: str | None = None,
        custom_cache_timeout: int | None = None,
        preserve_null_row_limit: bool = False,
        drill_detail: bool = False,
        chart_has_base_axis: bool | None = None,
    ) -> QueryContext:
        """Create the query context of a chart data request.

        :param chart_has_base_axis: whether any query of the chart has a base
            axis column, when decided over all its queries (a rebuild of a
            single serialized query cannot see the others); read from
            ``queries`` when omitted

        :param drill_detail: the queries are a Drill to Detail request's, as
            with ``result_type`` ``DRILL_DETAIL``; its row count runs as a
            ``FULL`` query and must bound the same columns as its rows
        """
        datasource_model_instance = None
        if datasource:
            datasource_model_instance = self._convert_to_model(datasource)

        slice_ = None
        if isinstance(current_slice, Slice):
            slice_ = current_slice
        elif form_data and form_data.get("slice_id") is not None:
            slice_ = self._get_slice(form_data.get("slice_id"))

        result_type = result_type or ChartDataResultType.FULL
        drill_detail = drill_detail or result_type == ChartDataResultType.DRILL_DETAIL
        result_format = result_format or ChartDataResultFormat.JSON

        if (
            self._authorize_semantic_before_metadata
            and datasource_model_instance is not None
            and DatasourceType(datasource["type"]) == DatasourceType.SEMANTIC_VIEW
        ):
            authorize_semantic_view_before_metadata(
                datasource_model_instance,
                slice_=slice_,
                form_data=form_data,
                result_type=result_type,
                result_format=result_format,
            )

        # The server pagination var is extracted from form data as the
        # row limit for server pagination is more
        # This particular flag server_pagination only exists for table viz type
        server_pagination = (
            bool(form_data.get("server_pagination")) if form_data else False
        )

        # Read once for every query: on a semantic view, each read of its
        # columns asks the provider for its dimensions.
        column_types = (
            get_column_types(datasource_model_instance)
            if datasource_model_instance is not None
            else None
        )
        query_objects = [
            self._query_object_factory.create(
                result_type,
                datasource=datasource,
                datasource_model_instance=cast(
                    "BaseDatasource", datasource_model_instance
                ),
                force_query=force,
                server_pagination=server_pagination,
                preserve_null_row_limit=preserve_null_row_limit,
                # The chart's x-axis is read from the form data; an
                # ``x_axis`` key in a stored query dict is ignored.
                x_axis=(form_data or {}).get("x_axis"),
                x_axis_time_filter_declined=(form_data or {}).get(
                    "x_axis_time_filter_declined"
                ),
                column_types=column_types,
                **{
                    key: value
                    for key, value in query_obj.items()
                    if key not in ("x_axis", "x_axis_time_filter_declined")
                },
            )
            for query_obj in queries
        ]
        # Decided once for the chart: its queries share one time scope even
        # when only some carry the base axis column.
        chart_has_base_axis = (
            chart_has_base_axis
            if chart_has_base_axis is not None
            else chart_scopes_x_axis(query_objects)
        )
        queries_ = [
            self._process_query_object(
                datasource_model_instance,
                form_data,
                query_object,
                drill_detail=drill_detail,
                chart_has_base_axis=chart_has_base_axis,
            )
            for query_object in query_objects
        ]
        if (
            result_format in ChartDataResultFormat.table_like()
            and result_type != ChartDataResultType.POST_PROCESSED
        ):
            # Plain tabular exports hold the detail rows only, without rollups,
            # and apply the query's row_limit, which grouping-sets queries skip.
            for query_object in queries_:
                query_object.grouping_sets = []
        cache_values = {
            "datasource": datasource,
            "queries": queries,
            "result_type": result_type,
            "result_format": result_format,
        }
        query_context = QueryContext(
            datasource=datasource_model_instance,
            queries=queries_,
            slice_=slice_,
            form_data=form_data,
            result_type=result_type,
            result_format=result_format,
            force=force,
            force_nonce=force_nonce,
            client_id=self._cancel_client_id(client_id, datasource_model_instance),
            custom_cache_timeout=custom_cache_timeout,
            cache_values=cache_values,
            honor_stop_intent=not self._dashboard_render,
        )
        query_context.chart_has_base_axis = chart_has_base_axis
        return query_context

    def _cancel_client_id(
        self, client_id: str | None, datasource: Explorable | None
    ) -> str | None:
        """The run's ``client_id``, kept only where its cancel bookkeeping pays.

        The id makes every statement of the run check the cancel registry
        (see ``superset.tasks.query_cancel``). Explore keeps it on every engine:
        its Stop skips the statements a run has not started yet even when the
        engine cannot kill the one executing. Dashboard renders, far more
        numerous and stopped only when the viewer leaves, keep it only on
        engines that can cancel a running query.
        """
        if not client_id or not self._dashboard_render:
            return client_id
        database = getattr(datasource, "database", None)
        return client_id if supports_chart_query_cancel(database) else None

    def _convert_to_model(self, datasource: DatasourceDict) -> Explorable:
        return DatasourceDAO.get_datasource(
            datasource_type=DatasourceType(datasource["type"]),
            database_id_or_uuid=datasource["id"],
        )

    def _get_slice(self, slice_id: Any) -> Slice | None:
        return ChartDAO.find_by_id(slice_id)

    def _process_query_object(
        self,
        datasource: Explorable,
        form_data: dict[str, Any] | None,
        query_object: QueryObject,
        *,
        drill_detail: bool = False,
        chart_has_base_axis: bool | None = None,
    ) -> QueryObject:
        main_dttm_col: object = getattr(datasource, "main_dttm_col", None)
        if chart_has_base_axis is None:
            chart_has_base_axis = chart_scopes_x_axis([query_object])
        if not drill_detail and not chart_has_base_axis:
            # A form data ``x_axis`` the chart's queries don't carry scopes
            # neither the granularity nor the filters.
            form_data = {
                key: value
                for key, value in (form_data or {}).items()
                if key not in ("x_axis", "x_axis_time_filter_declined")
            }
        self._apply_granularity(
            query_object, form_data, datasource, main_dttm_col=main_dttm_col
        )
        self._apply_filters(
            query_object,
            form_data,
            datasource,
            main_dttm_col=main_dttm_col,
            drill_detail=drill_detail,
            chart_has_base_axis=chart_has_base_axis,
        )
        self._add_tooltip_columns(query_object, form_data)
        self._add_currency_column(query_object, form_data, datasource)
        return query_object

    def _add_tooltip_columns(
        self,
        query_object: QueryObject,
        form_data: dict[str, Any] | None,
    ) -> None:
        """Add tooltip columns to the query object."""
        if not form_data:
            return

        tooltip_columns = self._extract_tooltip_columns(form_data)
        if not tooltip_columns:
            return

        existing_columns = self._get_existing_column_names(query_object.columns)
        self._append_missing_tooltip_columns(
            query_object, tooltip_columns, existing_columns
        )

    def _get_existing_column_names(self, columns: list[Column]) -> set[str]:
        """Extract column names from existing columns."""
        column_names: set[str] = set()
        for col in columns:
            if isinstance(col, dict):
                column_name = col.get("column_name")
                if column_name and isinstance(column_name, str):
                    column_names.add(column_name)
            elif isinstance(col, str):
                column_names.add(col)
        return column_names

    def _append_missing_tooltip_columns(
        self,
        query_object: QueryObject,
        tooltip_columns: list[str],
        existing_columns: set[str],
    ) -> None:
        """Append missing tooltip columns to query object."""
        for col in tooltip_columns:
            if col not in existing_columns:
                column_def = self._find_column_definition(query_object, col)
                query_object.columns.append(column_def or col)

    def _find_column_definition(
        self, query_object: QueryObject, column_name: str
    ) -> Any | None:
        """Find column definition from datasource."""
        if not (
            query_object.datasource and hasattr(query_object.datasource, "columns")
        ):
            return None

        return next(
            (
                c
                for c in query_object.datasource.columns
                if c.column_name == column_name
            ),
            None,
        )

    def _extract_tooltip_columns(self, form_data: dict[str, Any]) -> list[str]:
        """Extract column names from tooltip_contents configuration."""
        tooltip_columns = []
        if tooltip_contents := form_data.get("tooltip_contents", []):
            for item in tooltip_contents:
                if isinstance(item, str):
                    tooltip_columns.append(item)
                elif isinstance(item, dict) and item.get("item_type") == "column":
                    column_name = item.get("column_name")
                    if column_name:
                        tooltip_columns.append(column_name)
        return tooltip_columns

    def _add_currency_column(
        self,
        query_object: QueryObject,
        form_data: dict[str, Any] | None,
        datasource: Explorable,
    ) -> None:
        """
        Add currency_code_column to the query for pivot_table_v2 cell-level formatting.

        When currency_format.symbol is 'AUTO', injects the datasource's
        currency_code_column into query columns for per-cell currency formatting.
        """
        if not form_data or not query_object.columns:
            return

        if form_data.get("viz_type") != "pivot_table_v2":
            return

        currency_format = form_data.get("currency_format", {})
        if not (
            isinstance(currency_format, dict)
            and currency_format.get("symbol") == "AUTO"
        ):
            return

        currency_column = getattr(datasource, "currency_code_column", None)
        if not currency_column:
            return

        existing_columns = self._get_existing_column_names(query_object.columns)
        if currency_column not in existing_columns:
            query_object.columns.append(currency_column)

    def _apply_granularity(  # noqa: C901
        self,
        query_object: QueryObject,
        form_data: dict[str, Any] | None,
        datasource: Explorable,
        *,
        main_dttm_col: object = FROM_DATASOURCE,
    ) -> None:
        column_types: Mapping[str, bool] = get_query_column_types(
            query_object, datasource
        )
        temporal_columns = {name for name, is_dttm in column_types.items() if is_dttm}
        x_axis = form_data and form_data.get("x_axis")
        main_column: str | None = cast(
            str | None,
            getattr(datasource, "main_dttm_col", None)
            if main_dttm_col is FROM_DATASOURCE
            else main_dttm_col,
        )
        # Filters that would be clobbered by inferring main_column below: a
        # TEMPORAL_RANGE filter already on main_column itself isn't
        # "independent", it's the same time subject inference would also
        # pick, and gets deduped once inference runs.
        other_temporal_filters = [
            filter_
            for filter_ in query_object.filter
            if filter_["op"] == "TEMPORAL_RANGE" and filter_["col"] != main_column
        ]

        should_infer_filter_granularity: bool = (
            is_adhoc_column(x_axis)  # type: ignore
            and query_object.granularity is None
            and bool(query_object.from_dttm or query_object.to_dttm)
            and (bool(query_object.time_range) or not other_temporal_filters)
            # An expression reading one datetime column takes the range on it.
            and infers_main_time_column(
                x_axis,
                column_types,
                main_column,
                (form_data or {}).get("x_axis_time_filter_declined"),
                get_own_filter_columns(
                    (
                        (filter_["col"], bool(filter_.get("isExtra")))
                        for filter_ in query_object.filter
                        if filter_["op"] == "TEMPORAL_RANGE"
                    ),
                    (form_data or {}).get("extra_form_data"),
                ),
            )
        )
        if should_infer_filter_granularity:
            # The inferred column supplies the time-filter subject. It must not be
            # treated as an explicitly selected granularity, which would rewrite
            # the x-axis or remove an independent temporal filter below.
            query_object.granularity = main_column
            query_object.granularity_inferred = True
            # Drop any TEMPORAL_RANGE filter already targeting the same column
            # (e.g. left over from when it was the physical x-axis) so helpers.py
            # doesn't emit the same WHERE condition twice: once from this
            # inferred granularity's from_dttm/to_dttm, once from the filter.
            dropped_filters = [
                filter_
                for filter_ in query_object.filter
                if filter_["op"] == "TEMPORAL_RANGE" and filter_["col"] == main_column
            ]
            dropped_ranges: list[str] = [
                val
                for filter_ in dropped_filters
                if isinstance(val := filter_.get("val"), str) and val
            ]
            query_object.filter = [
                filter_
                for filter_ in query_object.filter
                if not (
                    filter_["op"] == "TEMPORAL_RANGE" and filter_["col"] == main_column
                )
            ]
            # The range now lives only in ``from_dttm``/``to_dttm`` unless it is
            # kept as ``time_range``. Consumers that resolve the range from
            # ``time_range`` or a temporal filter, such as time comparison, would
            # otherwise find none. An explicit ``time_range`` takes precedence,
            # and the expression is carried verbatim so relative dates are
            # resolved by the consumer, as for any other query.
            if not query_object.time_range and dropped_ranges:
                query_object.time_range = dropped_ranges[0]
                # The request carried no time range, only the filter. Keep it
                # for the Jinja form data (``charts.data.form_data``), so
                # ``get_time_filter()`` renders the same on every path.
                query_object.folded_time_range_filters = dropped_filters
            return

        if (
            not x_axis
            and query_object.granularity is None
            and query_object.is_timeseries
        ):
            # A chart saved before the x-axis control existed keeps its time
            # column in ``form_data`` under the legacy ``granularity_sqla`` key
            # and never wrote it into the stored query object. The paths that
            # rebuild a query from form data resolve that key
            # (``extractExtras.ts`` for Explore, ``form_data_query_context`` for
            # the Excel export and MCP tools), but anything that replays the
            # stored ``query_context`` verbatim reaches the
            # ``not granularity and is_timeseries`` guard in ``models/helpers``
            # and fails with "Datetime column not provided as part table
            # configuration". Prefer ``granularity`` over ``granularity_sqla``,
            # then the dataset's main datetime column, to match those consumers.
            # Candidates are matched against the dataset's
            # temporal columns so one that has since been dropped, or is no
            # longer temporal, is ignored. ``granularity_sqla`` can also hold an
            # adhoc column (the viz migrations in ``migrate_viz/base.py`` handle
            # that shape). It is matched by its ``sqlExpression``, since a dict
            # cannot be looked up in the ``temporal_columns`` set.
            candidates = (
                candidate.get("sqlExpression")
                if isinstance(candidate, dict)
                else candidate
                for candidate in (
                    (form_data or {}).get("granularity"),
                    (form_data or {}).get("granularity_sqla"),
                )
            )
            query_object.granularity = next(
                (
                    candidate
                    for candidate in candidates
                    if isinstance(candidate, str) and candidate in temporal_columns
                ),
                None,
            )
            if query_object.granularity is None and main_column in temporal_columns:
                # The main datetime column is a fallback, not the chart's choice.
                query_object.granularity = main_column
                query_object.granularity_inferred = True
            # Inferring a legacy time column must not remove an independent
            # temporal filter as an explicit granularity override would.
            return

        if granularity := query_object.granularity:
            # The x-axis filter, else the granularity's, else the first temporal
            # filter: the Time Column override replaces it.
            filter_to_remove = get_time_column_filter(
                x_axis,
                granularity,
                temporal_columns,
                [f["col"] for f in query_object.filter if f["op"] == "TEMPORAL_RANGE"],
            )
            if is_adhoc_column(x_axis):  # type: ignore
                x_axis = x_axis.get("sqlExpression")
            if isinstance(x_axis, dict) and "sqlExpression" in x_axis:
                x_axis = x_axis.get("sqlExpression")
            if x_axis and x_axis in temporal_columns:
                x_axis_column = next(
                    (
                        column
                        for column in query_object.columns
                        if column == x_axis
                        or (
                            isinstance(column, dict)
                            and column["sqlExpression"] == x_axis
                        )
                    ),
                    None,
                )
                # Point the x-axis at the overridden Time Column (granularity).
                if x_axis_column:
                    if isinstance(x_axis_column, dict):
                        # Only swap the underlying expression, keeping the
                        # column's original label. The temporal offset join
                        # (``processing_time_offsets``), the post-processing
                        # pivot ``index`` and the frontend all reference this
                        # column by its label; renaming it to the granularity
                        # here desynchronizes those consumers from the label
                        # the saved chart still advertises, which — with a Time
                        # Comparison offset — collapses the series into a single
                        # point.
                        x_axis_column["sqlExpression"] = granularity
                    else:
                        # A bare string x-axis has no distinct label, so it is
                        # replaced wholesale and the pivot ``index`` must be
                        # realigned to the overridden column.
                        query_object.columns = [
                            granularity if column == x_axis_column else column
                            for column in query_object.columns
                        ]
                        for post_processing in query_object.post_processing:
                            if post_processing.get("operation") == "pivot":
                                post_processing["options"]["index"] = [granularity]

            # Removes the temporal filter which may be an x-axis or
            # another temporal filter. A new filter based on the value of
            # the granularity will be added later in the code.
            # In practice, this is replacing the previous default temporal filter.
            # Keep independent predicates when the Time Column is unchanged.
            # A swapped x-axis drill can carry the overriding column's bucket.
            # Sunburst levels are independent of the Time Column, so their
            # non-dashboard predicates remain valid when that column changes.
            if filter_to_remove and is_adhoc_column(filter_to_remove):  # type: ignore
                filter_to_remove = filter_to_remove.get("sqlExpression")

            if filter_to_remove:
                query_object.filter = [
                    filter
                    for filter in query_object.filter
                    if filter["col"] != filter_to_remove
                    or (
                        filter["op"] != "TEMPORAL_RANGE"
                        and filter.get("grain")
                        and any(
                            isinstance(column, dict)
                            and column.get("columnType") == "BASE_AXIS"
                            and column.get("label") == filter["col"]
                            and column.get("timeGrain") == filter["grain"]
                            for column in query_object.columns
                        )
                    )
                    or (
                        filter["op"] != "TEMPORAL_RANGE"
                        and (
                            filter_to_remove == granularity
                            or (
                                (form_data or {}).get("viz_type") == "sunburst_v2"
                                # Dashboard filters can come from a swapped x-axis.
                                and not filter.get("isExtra")
                            )
                        )
                    )
                ]

    def _apply_filters(
        self,
        query_object: QueryObject,
        form_data: dict[str, Any] | None = None,
        datasource: Explorable | None = None,
        *,
        main_dttm_col: object = FROM_DATASOURCE,
        drill_detail: bool = False,
        chart_has_base_axis: bool | None = None,
    ) -> None:
        """Apply the time range to the chart's time columns (see ``TimeScope``).

        The targets are chosen by column identity from inputs this rewrite never
        changes, so applying it again to its own output (as rebuilding a query
        from ``cache_values`` does) selects the same filters. With a known scope
        they are recorded on the query object for the time comparison. A
        dashboard range marks the unbounded targets it fills as extra, retaining
        their provenance.

        The form data ``x_axis`` scopes the range only for a chart with a
        base axis column in any query (``chart_has_base_axis``), as in
        ``get_time_range_filter``, or for Drill to Detail (``drill_detail``),
        whose query drops the chart's columns but bounds what the chart bounds.
        A chart without one, such as a table whose form data still carries an
        ``x_axis`` from another chart type, gets no filter on that column.
        """
        query_object.time_range_targets = None
        if not (time_range := query_object.time_range):
            return
        form_data = form_data or {}
        if chart_has_base_axis is None:
            chart_has_base_axis = chart_scopes_x_axis([query_object])
        if not drill_detail and not chart_has_base_axis:
            form_data = {
                key: value
                for key, value in form_data.items()
                if key not in ("x_axis", "x_axis_time_filter_declined")
            }
        extra_form_data: object = form_data.get("extra_form_data")
        extra: dict[str, Any] = (
            extra_form_data if isinstance(extra_form_data, dict) else {}
        )
        dashboard_time_override: bool = extra.get("time_range", object()) == time_range
        # getattr: tests pass spec mocks, which lack attributes set in __init__.
        granularity: object = getattr(query_object, "granularity", None)
        temporal_filters: list[QueryObjectFilterClause] = [
            filter_object
            for filter_object in query_object.filter
            if filter_object["op"] == "TEMPORAL_RANGE"
        ]
        identifiers: list[tuple[str, ...]] = [
            get_column_identifiers(f["col"]) for f in temporal_filters
        ]
        # Recorded for the time comparison, which sees the rewritten filters.
        query_object.time_range_filter_columns = frozenset(
            get_own_filter_columns(
                ((f["col"], bool(f.get("isExtra"))) for f in temporal_filters),
                extra,
            )
        )
        scope = get_chart_time_scope(
            form_data,
            time_range,
            granularity
            if isinstance(granularity, str)
            and not getattr(query_object, "granularity_inferred", False)
            else None,
            datasource,
            form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT),
            query_object.time_range_filter_columns,
            column_types=get_query_column_types(query_object, datasource),
            main_dttm_col=main_dttm_col,
        )
        indices, inserts = select_time_range_filters(identifiers, scope, time_range)
        if getattr(query_object, "granularity_inferred", False):
            # The inferred granularity bounds its column (a Custom SQL x-axis
            # reading the main datetime column); a filter on it would bound it
            # twice.
            inserts = [column for column in inserts if column != granularity]
        targets: list[QueryObjectFilterClause] = [temporal_filters[i] for i in indices]
        for position, column in enumerate(inserts):
            added: QueryObjectFilterClause = {
                "col": column,
                "op": "TEMPORAL_RANGE",
                "val": None,
            }
            # Listed first, ahead of the chart's own filters.
            query_object.filter.insert(position, added)
            targets.append(added)
        for filter_object in targets:
            was_unbounded: bool = _is_unbounded(filter_object.get("val"))
            filter_object["val"] = time_range
            if dashboard_time_override and was_unbounded:
                filter_object["isExtra"] = True
        # Recorded for a known scope only: without one, the time comparison
        # treats the filters as it did before.
        query_object.time_range_targets = (
            frozenset(
                identifier
                for filter_object in targets
                for identifier in get_column_identifiers(filter_object["col"])
            )
            if scope.columns is not None
            else None
        )
