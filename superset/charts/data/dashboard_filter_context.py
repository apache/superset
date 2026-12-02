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

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from flask_babel import gettext as _

from superset import db, security_manager
from superset.common.utils.time_grain_utils import apply_time_grain_to_base_axis
from superset.constants import (
    EXTRA_FORM_DATA_APPEND_KEYS,
    EXTRA_FORM_DATA_OVERRIDE_EXTRA_KEYS,
    EXTRA_FORM_DATA_OVERRIDE_REGULAR_MAPPINGS,
)
from superset.models.dashboard import Dashboard
from superset.utils import json
from superset.utils.core import QueryObjectFilterClause
from superset.utils.date_parser import is_no_time_range

logger = logging.getLogger(__name__)

CHART_TYPE = "CHART"


class DashboardFilterStatus(str, Enum):
    APPLIED = "applied"
    NOT_APPLIED = "not_applied"
    NOT_APPLIED_USES_DEFAULT_TO_FIRST_ITEM_PREQUERY = (
        "not_applied_uses_default_to_first_item_prequery"
    )


@dataclass
class DashboardFilterInfo:
    id: str
    name: str
    status: DashboardFilterStatus
    column: str | None = None


@dataclass
class DashboardFilterContext:
    extra_form_data: dict[str, Any] = field(default_factory=dict)
    filters: list[DashboardFilterInfo] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "filters": [
                {
                    "id": f.id,
                    "name": f.name,
                    "status": f.status.value,
                    **({"column": f.column} if f.column else {}),
                }
                for f in self.filters
            ],
        }


def _is_filter_in_scope_for_chart(
    filter_config: dict[str, Any],
    chart_id: int,
    position_json: dict[str, Any],
) -> bool:
    """
    Determines whether a native filter applies to a given chart.

    A chart is in scope when one of its layout ancestors is in ``rootPath`` and
    it's not excluded. The persisted ``chartsInScope`` is intentionally NOT used
    here (it's a denormalized cache that the frontend recomputes from ``scope``
    on every load, so it can be stale).
    """
    scope = filter_config.get("scope", {})
    root_path: list[str] = scope.get("rootPath", [])
    excluded: list[int] = scope.get("excluded", [])

    if chart_id in excluded:
        return False

    if chart_layout_item := _find_chart_layout_item(chart_id, position_json):
        parents: list[str] = chart_layout_item.get("parents", [])
        return any(parent in root_path for parent in parents)

    # If the chart doesn't exist in the dashboard layout, treat it as a
    # root-level chart.
    return "ROOT_ID" in root_path


def _find_chart_layout_item(
    chart_id: int,
    position_json: dict[str, Any],
) -> dict[str, Any] | None:
    """Find the layout item for a chart in the dashboard position JSON."""
    for item in position_json.values():
        if not isinstance(item, dict):
            continue
        if (
            item.get("type") == CHART_TYPE
            and item.get("meta", {}).get("chartId") == chart_id
        ):
            return item
    return None


def _merge_extra_form_data(
    base: dict[str, Any],
    new: dict[str, Any],
) -> dict[str, Any]:
    """
    Merge two extra_form_data dicts, appending list-type keys (like filters,
    adhoc_filters), merging dict-type keys (like custom_form_data), and overriding
    scalar keys (like granularity_sqla, time_range).
    """
    append_keys = EXTRA_FORM_DATA_APPEND_KEYS - {"custom_form_data"}
    override_keys = (
        set(EXTRA_FORM_DATA_OVERRIDE_REGULAR_MAPPINGS.keys())
        | EXTRA_FORM_DATA_OVERRIDE_EXTRA_KEYS
    )

    merged: dict[str, Any] = {}

    for key in append_keys:
        base_val = base.get(key, [])
        new_val = new.get(key, [])
        combined = list(base_val) + list(new_val)
        if combined:
            merged[key] = combined

    # Merge custom_form_data as dicts so multiple filters' contributions combine
    base_custom = base.get("custom_form_data") or {}
    new_custom = new.get("custom_form_data") or {}
    if isinstance(base_custom, dict) and isinstance(new_custom, dict):
        merged_custom = dict(base_custom)
        for key, value in new_custom.items():
            if (
                key in merged_custom
                and isinstance(merged_custom[key], list)
                and isinstance(value, list)
            ):
                merged_custom[key] = merged_custom[key] + value
            else:
                merged_custom[key] = value
        if merged_custom:
            merged["custom_form_data"] = merged_custom

    for key in override_keys:
        if key in new:
            merged[key] = new[key]
        elif key in base:
            merged[key] = base[key]

    return merged


def _extract_filter_extra_form_data(
    filter_config: dict[str, Any],
) -> tuple[dict[str, Any] | None, DashboardFilterStatus]:
    """
    Extract extra_form_data from a native filter's defaultDataMask.

    Mirrors frontend dashboard behavior except for defaultToFirstItem
    filters: filters with a static default contribute their
    extraFormData to the query. Filters without a default or with
    defaultToFirstItem set to True are simply not applied.

    Returns (extra_form_data, status).
    """
    default_data_mask = filter_config.get("defaultDataMask", {})
    control_values = filter_config.get("controlValues", {})

    extra_form_data = default_data_mask.get("extraFormData")
    filter_state = default_data_mask.get("filterState", {})
    has_static_default = filter_state.get("value") is not None

    if control_values.get("defaultToFirstItem"):
        return (
            None,
            DashboardFilterStatus.NOT_APPLIED_USES_DEFAULT_TO_FIRST_ITEM_PREQUERY,
        )

    if has_static_default and extra_form_data:
        return extra_form_data, DashboardFilterStatus.APPLIED

    return None, DashboardFilterStatus.NOT_APPLIED


def _resolve_filter_extra_form_data(
    filter_config: dict[str, Any],
    active_data_mask: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, DashboardFilterStatus]:
    """
    Resolve a filter's extra_form_data and status, preferring an active value
    from ``active_data_mask`` over the filter's saved default.

    When ``active_data_mask`` provides an entry for this filter, its
    ``extraFormData`` is authoritative: a non-empty value is APPLIED, while an
    empty value means the user explicitly cleared the filter (NOT_APPLIED, with
    no fallback to the saved default). When no active entry exists, fall back to
    the saved-default behavior in ``_extract_filter_extra_form_data``.

    Returns (extra_form_data, status).
    """
    flt_id = filter_config.get("id", "")
    if active_data_mask is not None and flt_id in active_data_mask:
        active_efd = (active_data_mask[flt_id] or {}).get("extraFormData") or {}
        if active_efd:
            return active_efd, DashboardFilterStatus.APPLIED
        return None, DashboardFilterStatus.NOT_APPLIED
    return _extract_filter_extra_form_data(filter_config)


def _get_filter_target_column(filter_config: dict[str, Any]) -> str | None:
    """Extract the target column name from a native filter configuration."""
    if targets := filter_config.get("targets", []):
        column = targets[0].get("column", {})
        if isinstance(column, dict):
            return column.get("name")
        if isinstance(column, str):
            return column
    return None


def _validate_chart_on_dashboard(
    dashboard: Dashboard,
    chart_id: int,
) -> None:
    """
    Validate that a chart belongs to a dashboard.

    :raises ValueError: if the chart is not found on the dashboard
    """
    slice_ids = {slc.id for slc in dashboard.slices}
    if chart_id not in slice_ids:
        raise ValueError(
            _(
                "Chart %(chart_id)s is not on dashboard %(dashboard_id)s",
                chart_id=chart_id,
                dashboard_id=dashboard.id,
            )
        )


def _check_dashboard_access(dashboard: Dashboard) -> None:
    """
    Check that the user has access to the dashboard.
    Uses the security manager's raise_for_access which handles
    guest users, admins, editors, and viewer access.

    :raises SupersetSecurityException: if the user cannot access the dashboard
    """
    security_manager.raise_for_access(dashboard=dashboard)


def get_dashboard_filter_context(
    dashboard_id: int,
    chart_id: int,
    *,
    active_data_mask: dict[str, Any] | None = None,
) -> DashboardFilterContext:
    """
    Build a DashboardFilterContext for a chart on a dashboard.

    Loads the dashboard's native filter configuration, determines which
    filters are in scope for the given chart, resolves each filter's value,
    and returns the merged extra_form_data along with metadata about each filter.

    When ``active_data_mask`` is provided (e.g. the live filter state from a
    dashboard view), each in-scope filter present in the mask uses its active
    ``extraFormData`` instead of the saved default; an empty active value means
    the filter was cleared. Filters absent from the mask fall back to their
    saved defaults, so omitting ``active_data_mask`` reproduces the dashboard's
    initial-load behavior.

    :param dashboard_id: The ID of the dashboard
    :param chart_id: The ID of the chart
    :param active_data_mask: Optional live filter state keyed by native filter id
    :returns: DashboardFilterContext with merged extra_form_data and filter metadata
    :raises ValueError: if dashboard not found or chart not on dashboard
    :raises SupersetSecurityException: if the user cannot access the dashboard
    """
    dashboard = db.session.query(Dashboard).filter_by(id=dashboard_id).one_or_none()
    if not dashboard:
        raise ValueError(
            _("Dashboard %(dashboard_id)s not found", dashboard_id=dashboard_id)
        )

    _check_dashboard_access(dashboard)
    _validate_chart_on_dashboard(dashboard, chart_id)

    metadata = json.loads(dashboard.json_metadata or "{}")
    native_filter_config: list[dict[str, Any]] = metadata.get(
        "native_filter_configuration", []
    )

    position_json: dict[str, Any] = json.loads(dashboard.position_json or "{}")

    context = DashboardFilterContext()

    for flt in native_filter_config:
        flt_type = flt.get("type", "")
        if flt_type == "DIVIDER":
            continue

        if not _is_filter_in_scope_for_chart(flt, chart_id, position_json):
            continue

        flt_id = flt.get("id", "")
        flt_name = flt.get("name", "")
        target_column = _get_filter_target_column(flt)
        extra_form_data, status = _resolve_filter_extra_form_data(flt, active_data_mask)

        if extra_form_data and status == DashboardFilterStatus.APPLIED:
            context.extra_form_data = _merge_extra_form_data(
                context.extra_form_data, extra_form_data
            )

        context.filters.append(
            DashboardFilterInfo(
                id=flt_id,
                name=flt_name,
                status=status,
                column=target_column,
            )
        )

    return context


def mark_dashboard_time_range_filters(
    filters: list[QueryObjectFilterClause],
) -> None:
    """Give a dashboard time range provenance over saved unbounded predicates.

    The query factory rewrites temporal predicates with the dashboard range; a
    saved range with bounds stays the chart's own.
    """
    for filter_ in filters:
        if not isinstance(filter_, dict):
            continue  # Malformed saved filters are left to schema validation.
        saved: object = filter_.get("val")
        if filter_.get("op") == "TEMPORAL_RANGE" and (
            saved is None or (isinstance(saved, str) and is_no_time_range(saved))
        ):
            filter_["isExtra"] = True


def apply_dashboard_filter_context(  # noqa: C901
    query_context: dict[str, Any],
    extra_form_data: dict[str, Any],
) -> None:
    """
    Apply dashboard filter context.

    Filters are removed from ``extra_form_data`` to avoid duplicated values when
    using ``filter_values()`` macro.

    :param query_context: The chart's query context (mutated in place)
    :param extra_form_data: The dashboard's merged extra_form_data to apply. It's
    also mutated in place.
    """
    extra_filters = extra_form_data.pop("filters", [])
    for query in query_context.get("queries", []):
        if extra_filters:
            existing_filters = query.get("filters") or []
            query["filters"] = existing_filters + [
                {**flt, "isExtra": True} for flt in extra_filters
            ]

        extras = query.get("extras") or {}
        for key in EXTRA_FORM_DATA_OVERRIDE_EXTRA_KEYS:
            if key in extra_form_data:
                extras[key] = extra_form_data[key]

        # EXTRA_FORM_DATA_OVERRIDE_EXTRA_KEYS is originally used with form_data objects,
        # not query_context objects. form_data objects expect time_grain_sqla as a
        # top-level key, but query_context objects expect it as an extra key.
        if custom_time_grain := extra_form_data.get("time_grain_sqla"):
            extras["time_grain_sqla"] = custom_time_grain
            apply_time_grain_to_base_axis(query, custom_time_grain)

        if extras:
            query["extras"] = extras

        for src_key, target_key in EXTRA_FORM_DATA_OVERRIDE_REGULAR_MAPPINGS.items():
            if src_key in extra_form_data:
                query[target_key] = extra_form_data[src_key]
                if src_key == "time_range" and extra_form_data[src_key]:
                    mark_dashboard_time_range_filters(query.get("filters") or [])

        query["extra_form_data"] = extra_form_data


# Charts whose query builder keeps the saved Time Grain control on its temporal
# axis columns, rather than the dashboard's Time Grain override (see the Box Plot
# ``buildQuery``).
SAVED_AXIS_GRAIN_VIZ_TYPES = frozenset({"box_plot"})


def apply_warm_up_time_grain(
    query_context: dict[str, Any],
    time_grain: str,
    viz_type: str | None = None,
) -> None:
    """
    Apply a dashboard's native Time Grain default to a chart's saved raw query
    context where the dashboard's first load places it.

    Chart query builders decide where a grain goes, and the saved query records
    those placements for the saved grain. The default is written only to the
    slots the saved grain already fills:

    - ``extras.time_grain_sqla``, only on queries saved with one. Builders drop a
      grain the query cannot use (a Sunburst without a temporal level, a table
      through ``omitDormantTimeGrain``), and drop the dashboard's default the
      same way.
    - ``BASE_AXIS`` columns, except for charts whose builder keeps the saved
      grain on the axis.
    - ``prophet`` post-processing steps, unless the x-axis column carries its own
      grain, matching ``prophetOperator``.

    Queries saved without a grain are left as saved: the placements a builder
    derives for a new grain, such as a table turning a plain temporal column
    into a ``BASE_AXIS`` column, cannot be reproduced from the saved query.

    :param query_context: The chart's raw query context (mutated in place)
    :param time_grain: The dashboard's in-scope native Time Grain default
    :param viz_type: The chart's viz type, defaulting to the saved form data's
    """
    form_data = query_context.get("form_data")
    if not isinstance(form_data, dict):
        form_data = {}
    viz_type = viz_type or form_data.get("viz_type")
    x_axis = form_data.get("x_axis")
    axis_has_own_grain = isinstance(x_axis, dict) and bool(x_axis.get("timeGrain"))

    for query in query_context.get("queries") or []:
        if not isinstance(query, dict):
            continue  # Malformed saved queries are left to the query factory.
        extras = query.get("extras")
        if not isinstance(extras, dict) or not extras.get("time_grain_sqla"):
            continue
        extras["time_grain_sqla"] = time_grain
        if viz_type not in SAVED_AXIS_GRAIN_VIZ_TYPES:
            apply_time_grain_to_base_axis(query, time_grain)
        if axis_has_own_grain:
            continue
        for step in query.get("post_processing") or []:
            if (
                isinstance(step, dict)
                and step.get("operation") == "prophet"
                and isinstance(step.get("options"), dict)
            ):
                step["options"]["time_grain"] = time_grain


def apply_dashboard_warm_up_context(
    query_context: dict[str, Any],
    filters: list[Any],
    overrides: Mapping[str, Any],
    viz_type: str | None = None,
) -> None:
    """
    Apply a dashboard's default filter clauses and native overrides to a chart's
    saved raw query context, as the dashboard's first load sends them.

    Runs before ``QueryContextFactory``, which derives each query's bounds and
    time column from them. ``_apply_granularity`` can remove dashboard clauses
    on the x-axis column when a Time Column default swaps the axis, so the
    clauses must be in the payload the factory receives, ahead of the chart's
    saved filters and marked ``isExtra`` as the dashboard sends them.

    :param query_context: The chart's raw query context (mutated in place)
    :param filters: The dashboard's default filter clauses
    :param overrides: The dashboard's in-scope native override defaults, such as
        its Time Range, Time Grain and Time Column defaults (not mutated)
    :param viz_type: The chart's viz type
    """
    regular_overrides = dict(overrides)
    time_grain = regular_overrides.pop("time_grain_sqla", None)
    if regular_overrides:
        apply_dashboard_filter_context(query_context, regular_overrides)
    if isinstance(time_grain, str) and time_grain:
        apply_warm_up_time_grain(query_context, time_grain, viz_type)
    if not isinstance(filters, (list, tuple)) or not filters:
        return

    for query in query_context.get("queries") or []:
        if not isinstance(query, dict):
            continue  # Malformed saved queries are left to the query factory.
        # Each query gets its own copies; ``is_literal`` is a private discovery
        # flag that dashboard metadata must not reintroduce.
        clauses = [
            {
                **{key: value for key, value in clause.items() if key != "is_literal"},
                "isExtra": True,
            }
            if isinstance(clause, Mapping)
            else clause
            for clause in filters
        ]
        query["filters"] = [*clauses, *(query.get("filters") or [])]
