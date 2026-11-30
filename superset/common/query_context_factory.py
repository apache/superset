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

from typing import Any, cast, TYPE_CHECKING

from flask import current_app

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_object import QueryObject
from superset.common.query_object_factory import QueryObjectFactory
from superset.common.utils.time_range_utils import (
    get_column_identifiers,
    get_column_types,
    get_usable_axis_column,
)
from superset.daos.chart import ChartDAO
from superset.daos.datasource import DatasourceDAO
from superset.explorables.base import Explorable
from superset.extensions import security_manager
from superset.models.slice import Slice
from superset.security.manager import STOCK_RAISE_FOR_ACCESS
from superset.superset_typing import Column
from superset.utils.core import (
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


def create_query_object_factory() -> QueryObjectFactory:
    return QueryObjectFactory(current_app.config, DatasourceDAO())


def _is_unbounded(value: object) -> bool:
    """Whether a temporal filter value sets no range."""
    return value is None or (isinstance(value, str) and is_no_time_range(value))


class QueryContextFactory:  # pylint: disable=too-few-public-methods
    _query_object_factory: QueryObjectFactory
    _authorize_semantic_before_metadata: bool

    def __init__(self, authorize_semantic_before_metadata: bool = False) -> None:
        self._query_object_factory = create_query_object_factory()
        self._authorize_semantic_before_metadata = authorize_semantic_before_metadata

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
    ) -> QueryContext:
        datasource_model_instance = None
        if datasource:
            datasource_model_instance = self._convert_to_model(datasource)

        slice_ = None
        if isinstance(current_slice, Slice):
            slice_ = current_slice
        elif form_data and form_data.get("slice_id") is not None:
            slice_ = self._get_slice(form_data.get("slice_id"))

        result_type = result_type or ChartDataResultType.FULL
        result_format = result_format or ChartDataResultFormat.JSON

        if (
            self._authorize_semantic_before_metadata
            and datasource_model_instance is not None
            and DatasourceType(datasource["type"]) == DatasourceType.SEMANTIC_VIEW
        ):
            # Guest dashboard and payload checks need the completed query context,
            # and an operator EXTRA_RAISE_FOR_ACCESS_BYPASS hook or a custom
            # security manager's raise_for_access may read the request's queries;
            # keep their authorization path and timing unchanged.
            if (
                not security_manager.is_guest_user()
                and not current_app.config.get("EXTRA_RAISE_FOR_ACCESS_BYPASS")
                and _uses_stock_raise_for_access()
            ):
                QueryContext(
                    datasource=datasource_model_instance,
                    queries=[],
                    slice_=slice_,
                    form_data=form_data,
                    result_type=result_type,
                    result_format=result_format,
                    cache_values={},
                ).raise_for_access()

        # The server pagination var is extracted from form data as the
        # row limit for server pagination is more
        # This particular flag server_pagination only exists for table viz type
        server_pagination = (
            bool(form_data.get("server_pagination")) if form_data else False
        )

        queries_ = [
            self._process_query_object(
                datasource_model_instance,
                form_data,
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
                    **{
                        key: value
                        for key, value in query_obj.items()
                        if key not in ("x_axis", "x_axis_time_filter_declined")
                    },
                ),
            )
            for query_obj in queries
        ]
        cache_values = {
            "datasource": datasource,
            "queries": queries,
            "result_type": result_type,
            "result_format": result_format,
        }
        return QueryContext(
            datasource=datasource_model_instance,
            queries=queries_,
            slice_=slice_,
            form_data=form_data,
            result_type=result_type,
            result_format=result_format,
            force=force,
            force_nonce=force_nonce,
            client_id=client_id,
            custom_cache_timeout=custom_cache_timeout,
            cache_values=cache_values,
        )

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
    ) -> QueryObject:
        self._apply_granularity(query_object, form_data, datasource)
        self._apply_filters(query_object, form_data, datasource)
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
    ) -> None:
        temporal_columns = {
            column["column_name"] if isinstance(column, dict) else column.column_name
            for column in datasource.columns
            if (column["is_dttm"] if isinstance(column, dict) else column.is_dttm)
        }
        x_axis = form_data and form_data.get("x_axis")
        main_dttm_col = getattr(datasource, "main_dttm_col", None)
        # Filters that would be clobbered by inferring main_dttm_col below: a
        # TEMPORAL_RANGE filter already on main_dttm_col itself isn't
        # "independent", it's the same time subject inference would also
        # pick, and gets deduped once inference runs.
        other_temporal_filters = [
            filter_
            for filter_ in query_object.filter
            if filter_["op"] == "TEMPORAL_RANGE" and filter_["col"] != main_dttm_col
        ]

        should_infer_filter_granularity: bool = (
            is_adhoc_column(x_axis)  # type: ignore
            and query_object.granularity is None
            and bool(query_object.from_dttm or query_object.to_dttm)
            and (bool(query_object.time_range) or not other_temporal_filters)
            and main_dttm_col in temporal_columns
            # An expression reading one datetime column takes the range on it.
            and (
                get_usable_axis_column(
                    x_axis,
                    get_column_types(datasource),
                    (form_data or {}).get("x_axis_time_filter_declined"),
                )
                is None
                or bool(getattr(datasource, "always_filter_main_dttm", False))
            )
        )
        if should_infer_filter_granularity:
            # The inferred column supplies the time-filter subject. It must not be
            # treated as an explicitly selected granularity, which would rewrite
            # the x-axis or remove an independent temporal filter below.
            query_object.granularity = main_dttm_col
            # Drop any TEMPORAL_RANGE filter already targeting the same column
            # (e.g. left over from when it was the physical x-axis) so helpers.py
            # doesn't emit the same WHERE condition twice: once from this
            # inferred granularity's from_dttm/to_dttm, once from the filter.
            query_object.filter = [
                filter_
                for filter_ in query_object.filter
                if not (
                    filter_["op"] == "TEMPORAL_RANGE"
                    and filter_["col"] == main_dttm_col
                )
            ]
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
                    getattr(datasource, "main_dttm_col", None),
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
            # Inferring a legacy time column must not remove an independent
            # temporal filter as an explicit granularity override would.
            return

        if granularity := query_object.granularity:
            filter_to_remove = None
            if is_adhoc_column(x_axis):  # type: ignore
                x_axis = x_axis.get("sqlExpression")
            if isinstance(x_axis, dict) and "sqlExpression" in x_axis:
                x_axis = x_axis.get("sqlExpression")
            if x_axis and x_axis in temporal_columns:
                filter_to_remove = x_axis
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

            # If no temporal x-axis, then get the default temporal filter
            if not filter_to_remove:
                temporal_filters = [
                    filter["col"]
                    for filter in query_object.filter
                    if filter["op"] == "TEMPORAL_RANGE"
                ]
                if len(temporal_filters) > 0:
                    # Use granularity if it's already in the filters
                    if granularity in temporal_filters:
                        filter_to_remove = granularity
                    else:
                        # Use the first temporal filter
                        filter_to_remove = temporal_filters[0]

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
    ) -> None:
        """Apply the time range, retaining the source of dashboard overrides.

        A cross-filter's range replaces the ``TEMPORAL_RANGE`` filters on the
        column it was issued for. Any other range replaces those on the chart's
        time column (granularity) or x-axis, including a datetime column a
        Custom SQL x-axis reads, so other datetime columns keep their own
        ranges. Without such a filter and a time column, the range fills the
        chart's unbounded ``TEMPORAL_RANGE`` filters (or those already holding
        it), or else a filter added on a temporal x-axis. When no such column is
        known, every ``TEMPORAL_RANGE`` filter takes the range.
        """
        extra_form_data: object = (form_data or {}).get("extra_form_data")
        dashboard_time_override: bool = (
            isinstance(extra_form_data, dict)
            and "time_range" in extra_form_data
            and extra_form_data["time_range"] == query_object.time_range
        )
        if not query_object.time_range:
            return
        temporal_filters: list[QueryObjectFilterClause] = [
            filter_object
            for filter_object in query_object.filter
            if filter_object["op"] == "TEMPORAL_RANGE"
        ]
        cross_filter_columns: set[str] = {
            identifier
            for filter_object in (
                extra_form_data.get("filters") or []
                if isinstance(extra_form_data, dict)
                else []
            )
            if isinstance(filter_object, dict)
            and filter_object.get("op") == "TEMPORAL_RANGE"
            and filter_object.get("val") == query_object.time_range
            for identifier in get_column_identifiers(filter_object.get("col"))
        }
        granularity: object = getattr(query_object, "granularity", None)
        x_axis: object = (form_data or {}).get("x_axis")
        axis_column: str | None = get_usable_axis_column(
            x_axis,
            get_column_types(datasource),
            (form_data or {}).get("x_axis_time_filter_declined"),
        )
        axis_columns: tuple[str, ...] = (axis_column,) if axis_column else ()
        time_columns: set[str] = cross_filter_columns or {
            *get_column_identifiers(granularity),
            *get_column_identifiers(x_axis),
            *axis_columns,
        }
        targets: list[QueryObjectFilterClause] = [
            filter_object
            for filter_object in temporal_filters
            if time_columns.intersection(get_column_identifiers(filter_object["col"]))
        ]
        if (
            not targets
            and not cross_filter_columns
            and not isinstance(granularity, str)
        ):
            # An unbounded range is the chart's time filter awaiting a range. A
            # range it already holds marks it too, so that rebuilding the query
            # from its rewritten filters (as async tasks do) targets it again.
            if unbounded := [
                filter_object
                for filter_object in temporal_filters
                if _is_unbounded(filter_object.get("val"))
                or filter_object.get("val") == query_object.time_range
            ]:
                targets = unbounded
            elif axis_column is not None:
                axis_filter: QueryObjectFilterClause = {
                    "col": axis_column,
                    "op": "TEMPORAL_RANGE",
                    "val": None,
                }
                # The x-axis range is listed ahead of the chart's own filters.
                query_object.filter.insert(0, axis_filter)
                targets = [axis_filter]
            else:
                targets = temporal_filters
        for filter_object in targets:
            was_unbounded: bool = _is_unbounded(filter_object.get("val"))
            filter_object["val"] = query_object.time_range
            if dashboard_time_override and was_unbounded:
                filter_object["isExtra"] = True
