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
"""Master's time range rules, vendored from merge base 7819e820ac.

``test_time_scope_matrix`` runs these next to the current rules: every case
whose result differs must be explained by an entry of its whitelist, which
mirrors the #39681 entry in UPDATING.md. Do not edit them to match the
current rules.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from superset.common.query_object import QueryObject
from superset.constants import NO_TIME_RANGE
from superset.explorables.base import Explorable
from superset.superset_typing import Column
from superset.utils.core import FilterOperator, get_x_axis_label, is_adhoc_column
from superset.utils.date_parser import is_no_time_range


def get_time_range_from_filters(
    time_range: str | None,
    filters: Sequence[Mapping[str, object]] | None,
    columns: list[Column] | None,
) -> str:
    """Select the original range expression without evaluating relative dates."""
    if time_range is not None:
        return time_range
    temporal_filters: list[Mapping[str, object]] = [
        filter_
        for filter_ in filters or []
        if filter_.get("op") == FilterOperator.TEMPORAL_RANGE
        and isinstance(filter_.get("val"), str)
    ]
    if not temporal_filters:
        return NO_TIME_RANGE
    x_axis_label: str | None = get_x_axis_label(columns)
    selected: Mapping[str, object] = next(
        (filter_ for filter_ in temporal_filters if filter_.get("col") == x_axis_label),
        temporal_filters[0],
    )
    return cast(str, selected.get("val"))


def apply_granularity(  # noqa: C901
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
                filter_["op"] == "TEMPORAL_RANGE" and filter_["col"] == main_dttm_col
            )
        ]
        return

    if not x_axis and query_object.granularity is None and query_object.is_timeseries:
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
            candidate.get("sqlExpression") if isinstance(candidate, dict) else candidate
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
                    or (isinstance(column, dict) and column["sqlExpression"] == x_axis)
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


def apply_filters(
    query_object: QueryObject, form_data: dict[str, Any] | None = None
) -> None:
    """Apply the time range, retaining the source of dashboard overrides."""
    extra_form_data: object = (form_data or {}).get("extra_form_data")
    dashboard_time_override: bool = (
        isinstance(extra_form_data, dict)
        and "time_range" in extra_form_data
        and extra_form_data["time_range"] == query_object.time_range
    )
    if query_object.time_range:
        for filter_object in query_object.filter:
            if filter_object["op"] == "TEMPORAL_RANGE":
                saved: object = filter_object.get("val")
                was_unbounded: bool = saved is None or (
                    isinstance(saved, str) and is_no_time_range(saved)
                )
                filter_object["val"] = query_object.time_range
                if dashboard_time_override and was_unbounded:
                    filter_object["isExtra"] = True
