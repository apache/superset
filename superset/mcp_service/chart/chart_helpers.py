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
Shared helper functions for MCP chart tools.

This module contains reusable utility functions for common operations
across chart tools: chart lookup, cached form data retrieval, and
URL parameter extraction. Config mapping logic lives in chart_utils.py.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from copy import deepcopy
from enum import Enum
from typing import Any, TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

from superset.common.utils.time_grain_utils import apply_time_grain_to_base_axis
from superset.constants import EXTRA_FORM_DATA_OVERRIDE_REGULAR_MAPPINGS
from superset.mcp_service.dashboard_scope import (
    merge_semantic_selection_sources,
    SEMANTIC_SELECTION_MEMBER_KEYS,
)
from superset.utils.core import DTTM_ALIAS, ExtraFiltersReasonType

if TYPE_CHECKING:
    from superset.mcp_service.chart.schemas import AppliedDashboardFilter, ChartInfo
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

logger = logging.getLogger(__name__)

# QueryContext and Jinja consumers treat these envelope values as mappings.
# Pydantic accepts an explicit null for the optional native fields, so remove
# that sentinel before form data crosses an operation boundary.
MAPPING_ENVELOPE_KEYS = frozenset(
    {"extra_form_data", "standardizedFormData", "url_params"}
)

# extra_form_data override targets that the query object actually reads. Note
# that ``time_grain`` is deliberately absent: the query object has no such field
# and nothing downstream consumes it, matching the REST path, where
# form_data_query_context reads only ``time_grain_sqla``. Listing it here would
# write a key that ChartDataQueryObjectSchema (``unknown = EXCLUDE``) discards.
QUERY_CONTEXT_EXTRA_FORM_DATA_OVERRIDE_KEYS = {
    "granularity",
    "time_grain_sqla",
    "time_range",
}

# Of the keys above, these are not query object fields: the query object carries
# the time grain inside ``extras`` (see ChartDataExtrasSchema), mirroring how
# form_data is translated in superset.common.form_data_query_context. Writing
# them at the top level instead means ChartDataQueryObjectSchema, which is
# configured with ``unknown = EXCLUDE``, silently drops the override.
QUERY_CONTEXT_EXTRA_FORM_DATA_EXTRAS_KEYS = {
    "time_grain_sqla",
}


class ChartNotOnDashboardError(ValueError):
    """Raised when a chart is not part of the given dashboard's slices."""


def canonicalize_operation_form_data(
    form_data: dict[str, Any],
    *,
    datasource_id: int | str | None,
    datasource_type: str = "table",
    chart_id: int | None = None,
) -> dict[str, Any]:
    """Bind chart and datasource identity to the active MCP operation.

    Explore form data can carry a saved ``slice_id`` and one of several
    datasource representations. Those values describe cached/native input;
    they do not select the chart or datasource affected by an MCP operation.
    Callers pass the already resolved datasource and, for saved-chart update
    operations, the already authorized target chart. Creation, compilation,
    and standalone preview callers leave ``chart_id`` unset so stale input
    identity cannot turn unsaved state into a chart update.
    """
    canonical = dict(form_data)
    for key in MAPPING_ENVELOPE_KEYS:
        if canonical.get(key) is None:
            canonical.pop(key, None)
    canonical.pop("datasource", None)
    canonical.pop("datasource_id", None)
    canonical.pop("datasource_type", None)
    if datasource_id is not None:
        resolved_type = (
            datasource_type
            if isinstance(datasource_type, str) and datasource_type
            else "table"
        )
        canonical["datasource"] = f"{datasource_id}__{resolved_type}"

    if isinstance(chart_id, int) and not isinstance(chart_id, bool):
        canonical["slice_id"] = chart_id
    else:
        canonical.pop("slice_id", None)
    return canonical


def requested_filter_columns(extra_form_data: dict[str, Any] | None) -> set[str]:
    """Return simple column names explicitly requested through extra form data."""
    if not extra_form_data:
        return set()

    columns: set[str] = set()
    for filter_ in extra_form_data.get("filters") or []:
        if isinstance(filter_, dict) and isinstance(column := filter_.get("col"), str):
            columns.add(column)
    for filter_ in extra_form_data.get("adhoc_filters") or []:
        if (
            isinstance(filter_, dict)
            and filter_.get("expressionType") == "SIMPLE"
            and isinstance(column := filter_.get("subject"), str)
        ):
            columns.add(column)
    return columns


def rejected_columns_in_query(query: Any) -> set[str]:
    """Return the rejected filter column names reported by one query payload.

    Query construction reports dropped filters as ``rejected_filters`` entries
    (``{"reason": ..., "column": ...}``), the shape every consumer of a
    chart-data or query payload sees. The raw ``rejected_filter_columns`` list
    is still accepted for payloads captured before that conversion.
    """
    if type(query) is not dict:
        return set()

    # QUERY results retain the datasource-only list so temporal pseudo-filter
    # rejections cannot be mistaken for ordinary filters with the same name.
    # Prefer it whenever present, including when it is empty.
    if "rejected_filter_columns" in query:
        return {
            column
            for column in query.get("rejected_filter_columns") or []
            if isinstance(column, str)
        }

    columns = {
        column
        for entry in query.get("rejected_filters") or []
        if isinstance(entry, dict)
        and entry.get("reason") != ExtraFiltersReasonType.NO_TEMPORAL_COLUMN
        and isinstance(column := entry.get("column"), str)
    }
    return columns


def rejected_requested_filter_columns(
    result: Any, extra_form_data: dict[str, Any] | None
) -> list[str]:
    """Find request filters rejected by datasource query construction.

    Only columns the caller asked for are reported, so a stale filter stored in
    an older chart configuration cannot fail the request.
    """
    if type(result) is not dict:
        return []
    requested = requested_filter_columns(extra_form_data)
    queries = dict.get(result, "queries", [])
    if type(queries) is not list:
        return []
    rejected = {
        column for query in queries for column in rejected_columns_in_query(query)
    }
    return sorted(requested & rejected)


def find_chart_by_identifier(
    identifier: int | str,
    query_options: list[Any] | None = None,
) -> Slice | None:
    """Find a chart by numeric ID or UUID string.

    Accepts an integer ID, a string that looks like a digit (e.g. "123"),
    or a UUID string. Returns the Slice model instance or None.

    ``query_options`` is forwarded to the DAO so callers can eager-load
    relationships needed after the request-scoped session is detached.
    """
    from superset.daos.chart import ChartDAO  # avoid circular import

    extra: dict[str, Any] = (
        {"query_options": query_options} if query_options is not None else {}
    )
    if isinstance(identifier, int) or (
        isinstance(identifier, str) and identifier.isdecimal()
    ):
        chart_id = int(identifier) if isinstance(identifier, str) else identifier
        return ChartDAO.find_by_id(chart_id, **extra)
    return ChartDAO.find_by_id(identifier, id_column="uuid", **extra)


def get_cached_form_data(form_data_key: str) -> str | None:
    """Retrieve form_data from cache using form_data_key.

    Returns the JSON string of form_data if found, None otherwise.
    """
    # avoid circular import — commands depend on app initialization
    from superset.commands.exceptions import CommandException
    from superset.commands.explore.form_data.get import GetFormDataCommand
    from superset.commands.explore.form_data.parameters import CommandParameters

    try:
        cmd_params = CommandParameters(key=form_data_key)
        return GetFormDataCommand(cmd_params).run()
    except (KeyError, ValueError, CommandException) as e:
        logger.warning("Failed to retrieve form_data from cache: %s", e)
        return None


def resolve_datasource_engine(datasource_id: Any, datasource_type: str) -> str:
    """Return the datasource engine name, or ``"base"`` if it cannot be resolved."""
    if not isinstance(datasource_id, (int, str)):
        return "base"
    try:
        # avoid circular import
        from superset.daos.datasource import DatasourceDAO
        from superset.utils.core import DatasourceType

        datasource = DatasourceDAO.get_datasource(
            datasource_type=DatasourceType(datasource_type),
            database_id_or_uuid=datasource_id,
        )
        return datasource.database.db_engine_spec.engine
    except Exception:  # noqa: BLE001
        # Engine lookup is best-effort; fall back to generic filter normalization.
        logger.debug("Could not resolve engine for datasource %s", datasource_id)
        return "base"


def prepare_form_data_for_query(
    form_data: dict[str, Any],
    datasource_id: Any,
    datasource_type: str,
    extra_form_data: dict[str, Any] | None = None,
    datasource_engine: str | None = None,
    viz_type: str | None = None,
) -> None:
    """Normalize form_data filters before building a QueryObject payload.

    Explore and legacy viz query construction merge dashboard/native filter payloads
    and split adhoc filters into the concrete ``filters``/``where``/``having``
    fields consumed by QueryObject. MCP tools that build query payloads directly
    must perform the same normalization before calling QueryContextFactory.

    Mutates ``form_data`` in place.
    """
    # avoid circular import
    from superset.utils.core import (
        convert_legacy_filters_into_adhoc,
        form_data_to_adhoc,
        merge_extra_filters,
        simple_filter_to_adhoc,
        split_adhoc_filters_into_base_filters,
    )

    for key in MAPPING_ENVELOPE_KEYS:
        if form_data.get(key) is None:
            form_data.pop(key, None)

    if isinstance(form_data.get("adhoc_filters"), list):
        adhoc_filters = [
            *(
                form_data_to_adhoc(form_data, clause)
                for clause in ("having", "where")
                if form_data.get(clause)
            ),
            *(
                simple_filter_to_adhoc(filter_, "where")
                for filter_ in form_data.get("filters") or []
                if filter_ is not None
            ),
            *form_data["adhoc_filters"],
        ]
        form_data["adhoc_filters"] = adhoc_filters

    if extra_form_data:
        form_data["extra_form_data"] = merge_extra_form_data(
            form_data.get("extra_form_data"),
            extra_form_data,
        )
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    if plugin := plugin_for_viz_type(viz_type or form_data.get("viz_type")):
        plugin.prepare_query_form_data(form_data)
    convert_legacy_filters_into_adhoc(form_data)
    merge_extra_filters(form_data)
    split_adhoc_filters_into_base_filters(
        form_data,
        datasource_engine or resolve_datasource_engine(datasource_id, datasource_type),
    )


def merge_extra_form_data(
    existing: Any,
    incoming: dict[str, Any],
) -> dict[str, Any]:
    """Merge cached and request-level extra_form_data payloads.

    Null filter lists are treated as absent so the downstream extra-filter
    merge, which iterates them, never receives ``None``.
    """
    merged: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    sources: list[Any] = merge_semantic_selection_sources(merged, incoming)
    for key in ("adhoc_filters", "filters"):
        if key in merged and merged[key] is None:
            del merged[key]
    for key, value in incoming.items():
        if value is None and key in ("adhoc_filters", "filters"):
            continue
        current = merged.get(key)
        if isinstance(current, list) and isinstance(value, list):
            merged[key] = [*current, *value]
        elif isinstance(current, dict) and isinstance(value, dict):
            merged[key] = {**current, **value}
        else:
            merged[key] = value
    if sources:
        merged["semantic_selection_sources"] = sources
    return merged


def apply_form_data_filters_to_query(
    query: dict[str, Any],
    form_data: dict[str, Any],
) -> None:
    """Copy normalized form_data filter fields into a fresh query payload."""
    if filters := form_data.get("filters"):
        query["filters"] = filters
    else:
        query.setdefault("filters", [])

    if time_range := form_data.get("time_range"):
        query["time_range"] = time_range
    if where := form_data.get("where"):
        query["where"] = where
    if having := form_data.get("having"):
        query["having"] = having
    if extras := form_data.get("extras"):
        query["extras"] = {**(query.get("extras") or {}), **extras}


def _join_sql_clause(existing_clause: str, additional_clause: str) -> str:
    """AND two SQL filter clauses while preserving their original grouping."""
    return f"({existing_clause}) AND ({additional_clause})"


def _is_temporal_override_filter(
    filter_: dict[str, Any],
    form_data: dict[str, Any],
) -> bool:
    return (
        filter_.get("op") == "TEMPORAL_RANGE"
        and form_data.get("time_range") is not None
        and filter_.get("val") == form_data.get("time_range")
        and (
            form_data.get("granularity") is None
            or filter_.get("col") == form_data.get("granularity")
        )
    )


def merge_form_data_filters_into_query(
    query: dict[str, Any],
    form_data: dict[str, Any],
) -> None:
    """Merge normalized form_data filters into an existing query payload.

    Saved query contexts can contain query-specific filter, where, or having
    fields. This helper adds normalized predicates while applying request-level
    extra_form_data overrides for temporal query fields.
    """
    if filters := [
        filter_
        for filter_ in form_data.get("filters") or []
        if not _is_temporal_override_filter(filter_, form_data)
    ]:
        query["filters"] = [
            *(query.get("filters") or []),
            *filters,
        ]

    for key in EXTRA_FORM_DATA_OVERRIDE_REGULAR_MAPPINGS.values():
        if (
            key in QUERY_CONTEXT_EXTRA_FORM_DATA_OVERRIDE_KEYS
            and key in form_data
            and form_data[key] is not None
        ):
            if key in QUERY_CONTEXT_EXTRA_FORM_DATA_EXTRAS_KEYS:
                query["extras"] = {**(query.get("extras") or {}), key: form_data[key]}
                if key == "time_grain_sqla":
                    apply_time_grain_to_base_axis(query, form_data[key])
            else:
                query[key] = form_data[key]

    for clause in ("where", "having"):
        if additional_clause := form_data.get(clause):
            if existing_clause := query.get(clause):
                query[clause] = _join_sql_clause(existing_clause, additional_clause)
            else:
                query[clause] = additional_clause

    if extras := form_data.get("extras"):
        query["extras"] = {**(query.get("extras") or {}), **extras}


def merge_extra_form_data_filters_into_query(
    query: dict[str, Any],
    extra_form_data: dict[str, Any],
    datasource_id: Any,
    datasource_type: str,
) -> None:
    """Merge request extra_form_data predicates into an existing query payload."""
    selection_version: str | None = (
        _query_semantic_selection_version(
            {
                "datasource": f"{datasource_id}__{datasource_type}",
                "semantic_selection_version": (query.get("extras") or {}).get(
                    "semantic_selection_version"
                ),
            },
            extra_form_data,
        )
        if datasource_type == "semantic_view"
        else None
    )
    extra_query_form_data: dict[str, Any] = {"adhoc_filters": []}
    prepare_form_data_for_query(
        extra_query_form_data,
        datasource_id,
        datasource_type,
        extra_form_data,
    )
    merge_form_data_filters_into_query(query, extra_query_form_data)
    if selection_version is not None:
        query.setdefault("extras", {})["semantic_selection_version"] = selection_version
    if extra_form_data.get("time_range"):
        from superset.charts.data.dashboard_filter_context import (
            mark_dashboard_time_range_filters,
        )

        # Like a dashboard range, it is extra only over unbounded saved ranges.
        mark_dashboard_time_range_filters(query.get("filters") or [])
    record_applied_time_overrides(query, extra_form_data)


# Request-level temporal overrides the engine reports through
# ``applied_time_extras``, keyed by its pseudo-filter column.
TIME_OVERRIDE_REPORT_COLUMNS = (
    ("time_grain_sqla", "__time_grain"),
    ("granularity_sqla", "__time_col"),
)


def record_applied_time_overrides(
    query: dict[str, Any], extra_form_data: dict[str, Any] | None
) -> None:
    """Report a request's time grain or time column override to the engine.

    The engine builds ``__time_grain`` and ``__time_col`` filter status only
    from ``applied_time_extras``, which Explore fills from legacy extra filters
    alone. Legacy queries consume the extras grain through time grouping;
    modern axes consume their own ``BASE_AXIS.timeGrain`` instead.
    """
    if not extra_form_data:
        return
    carried = {
        "time_grain_sqla": (query.get("extras") or {}).get("time_grain_sqla"),
        "granularity_sqla": query.get("granularity"),
    }
    # ChartDataQueryObjectSchema renames legacy groupby to columns before the
    # engine decides whether metrics require grouping those columns.
    columns = query.get("groupby") or query.get("columns") or []
    is_timeseries = query.get("is_timeseries")
    if is_timeseries is None:
        is_timeseries = DTTM_ALIAS in columns
    legacy_grain_is_effective = bool(query.get("granularity")) and (
        is_timeseries
        or (query.get("metrics") is not None and query["granularity"] in columns)
    )
    applied = dict(query.get("applied_time_extras") or {})
    for key, column in TIME_OVERRIDE_REPORT_COLUMNS:
        value = extra_form_data.get(key)
        if key == "time_grain_sqla":
            # Match adhoc_column_to_sqla's grain carrier, not a dormant
            # extras value or an unrelated adhoc column's timeGrain.
            axis_consumes_grain = any(
                isinstance(col, dict)
                and col.get("columnType") == "BASE_AXIS"
                and col.get("timeGrain") == value
                for col in columns
            )
            if value and (
                axis_consumes_grain
                or (legacy_grain_is_effective and carried[key] == value)
            ):
                applied[column] = value
            else:
                applied.pop(column, None)
            continue
        if value and carried[key] == value:
            applied[column] = value
    if applied or "applied_time_extras" in query:
        query["applied_time_extras"] = applied


def _deck_gl_spatial_cols(spatial: dict[str, Any] | None) -> list[str]:
    """Return the column names referenced by a single Deck.gl spatial control."""
    if not isinstance(spatial, dict):
        return []
    spatial_type = spatial.get("type")
    if spatial_type == "latlong":
        return [c for c in [spatial.get("lonCol"), spatial.get("latCol")] if c]
    if spatial_type == "delimited":
        return [c for c in [spatial.get("lonlatCol")] if c]
    if spatial_type == "geohash":
        return [c for c in [spatial.get("geohashCol")] if c]
    return []


def _required_deck_spatial_cols(spatial: Any) -> list[str]:
    """Return a complete native Deck spatial configuration or fail closed."""
    if not isinstance(spatial, dict) or not spatial.get("type"):
        raise ValueError("Spatial configuration is required for this chart")
    spatial_type = spatial["type"]
    required = {
        "latlong": ("lonCol", "latCol"),
        "delimited": ("lonlatCol",),
        "geohash": ("geohashCol",),
    }.get(spatial_type)
    if required is None:
        raise ValueError(f"Unknown spatial type: {spatial_type}")
    if not all(isinstance(spatial.get(key), str) and spatial[key] for key in required):
        raise ValueError(f"Spatial configuration for {spatial_type} is incomplete")
    return [spatial[key] for key in required]


def _is_metric_ref(value: Any) -> bool:
    """Return whether the legacy Deck helper treats a value as a metric."""
    if isinstance(value, dict):
        return True
    if isinstance(value, str) and value:
        try:
            float(value)
        except ValueError:
            return True
    return False


def _deck_metric_label(value: Any) -> str:
    """Return the frontend-visible label for a Deck metric reference."""
    if isinstance(value, dict):
        return str(value.get("label") or value.get("sqlExpression") or value)
    return str(value)


def _is_deck_metric_value(value: Any) -> bool:
    """Mirror Deck's ``isMetricValue`` fixed-or-metric discriminator."""
    if not value:
        return False
    if type(value) is str:
        try:
            float(value)
        except ValueError:
            return True
        return False
    return isinstance(value, dict) and value.get("type") == "metric"


def _deck_tooltip_columns(value: Any) -> list[str]:
    """Extract physical tooltip columns from native Deck tooltip contents."""
    if not isinstance(value, list):
        return []
    columns: list[str] = []
    for item in value:
        if isinstance(item, str):
            columns.append(item)
        elif (
            isinstance(item, dict)
            and item.get("item_type") == "column"
            and isinstance(item.get("column_name"), str)
        ):
            columns.append(item["column_name"])
    return columns


def _add_deck_columns(columns: list[Any], additions: list[Any]) -> list[Any]:
    """Append Deck columns using the frontend column-label de-duplication."""
    result = list(columns)
    labels = {
        str(column.get("label") or column.get("sqlExpression") or column)
        if isinstance(column, dict)
        else str(column)
        for column in result
    }
    for column in additions:
        label = (
            str(column.get("label") or column.get("sqlExpression") or column)
            if isinstance(column, dict)
            else str(column)
        )
        if label not in labels:
            result.append(column)
            labels.add(label)
    return result


def _deck_gl_null_filters(form_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Build IS NOT NULL simple filters for Deck.gl spatial and data columns.

    Mirrors BaseDeckGLViz.add_null_filters() behavior: spatial control columns,
    line_column, and the geojson column are filtered for non-null values by
    default.
    """
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for key in ("spatial", "start_spatial", "end_spatial"):
        for col in _deck_gl_spatial_cols(form_data.get(key)):
            if col not in seen:
                seen.add(col)
                result.append({"col": col, "op": "IS NOT NULL", "val": ""})
    for field in ("line_column", "geojson"):
        data_col = form_data.get(field)
        if isinstance(data_col, str) and data_col and data_col not in seen:
            seen.add(data_col)
            result.append({"col": data_col, "op": "IS NOT NULL", "val": ""})
    return result


def _resolve_deck_gl_metrics(
    form_data: dict[str, Any], viz_type: str = ""
) -> list[Any]:
    """Extract metrics for Deck.gl chart types.

    deck_geojson.query_obj() forces metrics=[] regardless of form_data.
    For other types, size/metric values are included when they are metric
    references (dicts or non-numeric strings); numeric scalars like "100"
    are fixed display settings and are excluded.
    deck_scatter and deck_polygon can additionally store metric-backed
    values in point_radius_fixed (radius for scatter, elevation for polygon).
    """
    if viz_type == "deck_geojson":
        return []
    metrics: list[Any] = []
    for field in ("size", "metric"):
        m = form_data.get(field)
        if _is_metric_ref(m):
            metrics.append(m)
    prf = form_data.get("point_radius_fixed")
    if isinstance(prf, dict) and prf.get("type") == "metric":
        value = prf.get("value")
        if value:
            metrics.append(value)
    elif isinstance(prf, str) and _is_metric_ref(prf):
        metrics.append(prf)
    return metrics


def _deck_query_adapter(  # noqa: C901
    form_data: dict[str, Any], query: dict[str, Any], viz_type: str
) -> dict[str, Any]:
    """Apply the native frontend builder for a single Deck.gl layer."""
    base_columns = list(query.get("columns") or [])
    base_metrics = list(query.get("metrics") or [])
    filters = list(query.get("filters") or [])
    tooltips = _deck_tooltip_columns(form_data.get("tooltip_contents"))

    def add_null(column: str, *, value: Any = ...) -> None:
        clause: dict[str, Any] = {"col": column, "op": "IS NOT NULL"}
        if value is not ...:
            clause["val"] = value
        filters.append(clause)

    if viz_type == "deck_geojson":
        geometry = form_data.get("geojson")
        if not isinstance(geometry, str) or not geometry:
            raise ValueError("GeoJSON column is required for GeoJSON charts")
        columns = _add_deck_columns(base_columns, [geometry] if geometry else [])
        cross_filter = form_data.get("cross_filter_column")
        if cross_filter:
            columns = _add_deck_columns(columns, [cross_filter])
        columns = _add_deck_columns(columns, tooltips)
        if form_data.get("filter_nulls", True) and isinstance(geometry, str):
            add_null(geometry)
        query.update(
            columns=columns,
            metrics=[],
            groupby=[],
            filters=filters,
            is_timeseries=False,
        )
        return query

    if viz_type == "deck_polygon":
        line_column = form_data.get("line_column")
        if not isinstance(line_column, str) or not line_column:
            raise ValueError("Polygon column is required for Polygon charts")
        columns = _add_deck_columns(base_columns, [line_column] if line_column else [])
        cross_filter = form_data.get("cross_filter_column")
        if cross_filter:
            columns = _add_deck_columns(columns, [cross_filter])
        columns = _add_deck_columns(columns, tooltips)
        metrics: list[Any] = []
        if metric := form_data.get("metric"):
            metrics.append(metric)
        radius = form_data.get("point_radius_fixed")
        if (
            isinstance(radius, dict)
            and radius.get("type") == "metric"
            and radius.get("value") is not None
        ):
            metrics.append(radius["value"])
        if form_data.get("filter_nulls", True) and isinstance(line_column, str):
            add_null(line_column)
            if metric:
                add_null(_deck_metric_label(metric))
        query.update(
            columns=columns,
            metrics=metrics,
            filters=filters,
            is_timeseries=False,
        )
        return query

    if viz_type == "deck_path":
        line_column = form_data.get("line_column")
        if not isinstance(line_column, str) or not line_column:
            raise ValueError("Line column is required for Path charts")
        columns = list(base_columns)
        metrics = [metric for metric in base_metrics if _is_deck_metric_value(metric)]
        columns = _add_deck_columns(columns, list(query.pop("groupby", None) or []))
        metric = form_data.get("metric")
        if metric and metric not in metrics:
            metrics.append(metric)
        columns = _add_deck_columns(columns, [line_column])
        if dimension := form_data.get("dimension"):
            columns = _add_deck_columns(columns, [dimension])

        line_width = form_data.get("line_width")
        raw_width = (
            line_width
            if isinstance(line_width, str)
            else line_width.get("value")
            if isinstance(line_width, dict)
            else None
        )
        width_metric = (
            raw_width
            if _is_deck_metric_value(line_width)
            and raw_width is not None
            and not isinstance(raw_width, (int, float))
            else None
        )
        for extra_metric in (width_metric, form_data.get("breakpoint_metric")):
            if extra_metric is None:
                continue
            labels = {_deck_metric_label(item) for item in metrics}
            if _deck_metric_label(extra_metric) not in labels:
                metrics.append(extra_metric)
        columns = _add_deck_columns(columns, tooltips)
        if not any(
            filter_.get("col") == line_column and filter_.get("op") == "IS NOT NULL"
            for filter_ in filters
            if isinstance(filter_, dict)
        ):
            add_null(line_column)
        query.update(
            columns=columns,
            metrics=metrics,
            filters=filters,
            is_timeseries=bool(form_data.get("time_grain_sqla")),
        )
        return query

    if viz_type == "deck_arc":
        spatial_columns = [
            *(_required_deck_spatial_cols(form_data.get("start_spatial"))),
            *(_required_deck_spatial_cols(form_data.get("end_spatial"))),
        ]
        columns = _add_deck_columns(base_columns, spatial_columns)
        if dimension := form_data.get("dimension"):
            columns = _add_deck_columns(columns, [dimension])
        columns = _add_deck_columns(columns, tooltips)
        for column in spatial_columns:
            add_null(column, value=None)
        query.update(
            columns=columns,
            filters=filters,
            is_timeseries=bool(form_data.get("time_grain_sqla")),
        )
        return query

    spatial_columns = _required_deck_spatial_cols(form_data.get("spatial"))
    columns = _add_deck_columns(base_columns, spatial_columns)
    if viz_type == "deck_scatter" and (dimension := form_data.get("dimension")):
        columns = _add_deck_columns(columns, [dimension])
    columns = _add_deck_columns(columns, tooltips)
    for column in spatial_columns:
        add_null(column, value=None)

    if viz_type == "deck_scatter":
        metrics = list(base_metrics)
        radius = form_data.get("point_radius_fixed")
        raw_radius = (
            radius
            if isinstance(radius, str)
            else radius.get("value")
            if isinstance(radius, dict)
            else None
        )
        radius_metric = (
            raw_radius
            if _is_deck_metric_value(radius)
            and raw_radius is not None
            and not isinstance(raw_radius, (int, float))
            else None
        )
        if radius_metric is not None and _deck_metric_label(radius_metric) not in {
            _deck_metric_label(item) for item in metrics
        }:
            metrics.append(radius_metric)
        query["orderby"] = (
            [[_deck_metric_label(radius_metric), False]]
            if radius_metric is not None
            else list(query.get("orderby") or [])
        )
    else:
        metric = form_data.get("size")
        metrics = [metric] if metric else []
        if metric:
            query["orderby"] = [[metric, False]]
    query.update(
        columns=columns,
        metrics=metrics,
        filters=filters,
        is_timeseries=False,
    )
    return query


def resolve_deck_gl_columns(form_data: dict[str, Any]) -> list[str]:
    """Extract SQL column names for Deck.gl chart types from form_data.

    Deck.gl charts use spatial controls (lat/lon pairs, geohash, etc.)
    rather than the standard metrics/groupby structure. This function
    maps those spatial control configs to the actual column names
    needed by the SQL query.
    """
    seen: set[str] = set()
    columns: list[str] = []

    def _add(col: str | None) -> None:
        if col and isinstance(col, str) and col not in seen:
            seen.add(col)
            columns.append(col)

    # Most Deck.gl types use "spatial"; arc charts use start/end spatial
    for key in ("spatial", "start_spatial", "end_spatial"):
        for col in _deck_gl_spatial_cols(form_data.get(key)):
            _add(col)

    # deck_path / deck_polygon use a line column; deck_geojson uses geojson.
    for field in ("line_column", "geojson", "dimension"):
        _add(form_data.get(field))

    # GeoJSON and Polygon surface this value from each result row when emitting
    # cross-filters. Their frontend builders therefore SELECT it alongside the
    # geometry column. Other Deck layers do not consume it in their builders.
    if form_data.get("viz_type") in {"deck_geojson", "deck_polygon"}:
        _add(form_data.get("cross_filter_column"))

    return columns


def _plugin_query_fields(
    form_data: dict[str, Any], viz_type: str
) -> tuple[list[Any], list[Any]] | None:
    """Return the owning plugin's (metrics, columns) roles, if it defines them."""
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    plugin = plugin_for_viz_type(viz_type)
    if plugin is None:
        return None
    return plugin.resolve_query_fields(form_data, viz_type)


def resolve_metrics(form_data: dict[str, Any], viz_type: str) -> list[Any]:
    """Extract metrics from form_data, handling chart-type-specific fields."""
    if (fields := _plugin_query_fields(form_data, viz_type)) is not None:
        return fields[0]
    return resolve_shared_metrics(form_data)


def resolve_shared_metrics(form_data: Mapping[str, Any]) -> list[Any]:
    """Extract metrics from the shared ``metrics``/``metric`` roles."""
    metrics = form_data.get("metrics") or []
    if not metrics and (metric := form_data.get("metric")):
        metrics = [metric]
    return metrics


def normalize_groupby(form_data: Mapping[str, Any]) -> list[Any]:
    """Normalize native scalar groupby without applying query-role aliases."""
    raw_groupby = form_data.get("groupby") or []
    return [raw_groupby] if isinstance(raw_groupby, str) else list(raw_groupby)


def resolve_groupby(form_data: dict[str, Any]) -> list[Any]:
    """Extract groupby columns from form_data with fallback aliases."""
    raw_columns = form_data.get("all_columns")
    if form_data.get("query_mode") == "raw" and isinstance(raw_columns, list):
        return list(raw_columns)

    groupby = normalize_groupby(form_data)

    if groupby:
        return groupby

    for field in ("entity", "series"):
        value = form_data.get(field)
        if isinstance(value, str) and value not in groupby:
            groupby.append(value)

    form_columns = form_data.get("columns")
    if isinstance(form_columns, list):
        for col in form_columns:
            if isinstance(col, str) and col not in groupby:
                groupby.append(col)

    if not groupby and isinstance(raw_columns, list):
        groupby.extend(raw_columns)

    return groupby


def resolve_metrics_and_groupby(
    form_data: dict[str, Any],
    chart: Any | None = None,
) -> tuple[list[Any], list[Any]]:
    """Resolve metrics and groupby columns from form_data."""
    viz_type = (
        form_data.get("viz_type", getattr(chart, "viz_type", "") if chart else "") or ""
    )
    if (fields := _plugin_query_fields(form_data, viz_type)) is not None:
        return fields
    return resolve_shared_metrics(form_data), resolve_groupby(form_data)


def resolve_big_number_columns(form_data: dict[str, Any]) -> list[Any]:
    """Resolve the temporal column used by Big Number with Trendline.

    The frontend accepts the temporal binding through either ``x_axis`` or the
    legacy ``granularity_sqla`` control. MCP preview and compile historically
    used the physical granularity column when ``x_axis`` was absent; preserve
    that contract rather than reducing every Big Number query to a total.

    ``big_number_total`` intentionally does not use this helper because its
    frontend query has no temporal dimension.
    """
    x_axis = form_data.get("x_axis")
    if isinstance(x_axis, str) and x_axis:
        return [x_axis]
    if isinstance(x_axis, dict):
        if (
            isinstance(x_axis.get("sqlExpression"), str)
            and x_axis.get("sqlExpression")
            and isinstance(x_axis.get("label"), str)
            and x_axis.get("label")
            and x_axis.get("expressionType") in (None, "SQL")
        ):
            return [x_axis]
        column_name = x_axis.get("column_name")
        if isinstance(column_name, str) and column_name:
            return [column_name]

    granularity = form_data.get("granularity_sqla")
    return [granularity] if isinstance(granularity, str) and granularity else []


def resolve_gantt_query_fields(  # noqa: C901
    form_data: dict[str, Any],
) -> tuple[list[Any], list[Any], list[list[Any]], list[Any]]:
    """Mirror the ECharts Gantt ``buildQuery`` field extraction contract.

    Returns ``(columns, metrics, orderby, series_columns)``. Saved form data is
    user-editable, so malformed or oversized native ordering is rejected rather
    than silently dropped or passed into ``QueryContextFactory``.
    """
    from superset.utils import json as utils_json

    def require_column(value: Any, field_name: str) -> Any:
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict) and 0 < len(value) <= 20:
            # Saved QueryFormColumn objects need names in semantic queries;
            # ad-hoc expressions retain their dictionary representation.
            column_name: object = value.get("column_name")
            if (
                isinstance(column_name, str)
                and column_name
                and value.get("expressionType") in (None, "SIMPLE")
                and not value.get("sqlExpression")
            ):
                return column_name
            if value.get("column_name") or (
                value.get("expressionType") and value.get("label")
            ):
                return value
        raise ValueError(f"Gantt {field_name} must be a column reference")

    start_time = require_column(form_data.get("start_time"), "start_time")
    end_time = require_column(form_data.get("end_time"), "end_time")
    category = require_column(form_data.get("y_axis"), "y_axis")

    raw_series = form_data.get("series")
    if isinstance(raw_series, list):
        if len(raw_series) > 50:
            raise ValueError("Gantt series must contain at most 50 entries")
        series_columns = [
            require_column(column, f"series[{index}]")
            for index, column in enumerate(raw_series)
        ]
    else:
        series_columns = (
            [require_column(raw_series, "series")] if raw_series is not None else []
        )

    raw_tooltip_columns = form_data.get("tooltip_columns") or []
    raw_tooltip_metrics = form_data.get("tooltip_metrics") or []
    if not isinstance(raw_tooltip_columns, list) or len(raw_tooltip_columns) > 50:
        raise ValueError("Gantt tooltip_columns must contain at most 50 entries")
    if not isinstance(raw_tooltip_metrics, list) or len(raw_tooltip_metrics) > 50:
        raise ValueError("Gantt tooltip_metrics must contain at most 50 entries")
    tooltip_columns = [
        require_column(column, f"tooltip_columns[{index}]")
        for index, column in enumerate(raw_tooltip_columns)
    ]

    raw_order = form_data.get("order_by_cols") or []
    if not isinstance(raw_order, list) or len(raw_order) > 100:
        raise ValueError("Gantt order_by_cols must contain at most 100 entries")
    orderby: list[list[Any]] = []
    for index, entry in enumerate(raw_order):
        if isinstance(entry, str):
            if len(entry) > 1000:
                raise ValueError(f"Gantt order_by_cols[{index}] is too long")
            try:
                entry = utils_json.loads(entry)
            except (TypeError, ValueError) as ex:
                raise ValueError(
                    f"Gantt order_by_cols[{index}] is not valid JSON"
                ) from ex
        if (
            not isinstance(entry, (list, tuple))
            or len(entry) != 2
            or not isinstance(entry[0], str)
            or not entry[0]
            or not isinstance(entry[1], bool)
        ):
            raise ValueError(
                f"Gantt order_by_cols[{index}] must be [column, ascending_boolean]"
            )
        orderby.append([entry[0], entry[1]])

    columns: list[Any] = []
    seen: set[str] = set()
    for column in (
        start_time,
        end_time,
        category,
        *series_columns,
        *tooltip_columns,
        *(entry[0] for entry in orderby),
    ):
        key = utils_json.dumps(column, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            columns.append(column)
    return columns, list(raw_tooltip_metrics), orderby, series_columns


def extract_x_axis_col(form_data: dict[str, Any]) -> str | None:
    """Return the x_axis column name from form_data, or None if not set."""
    x_axis = form_data.get("x_axis")
    if isinstance(x_axis, str) and x_axis:
        return x_axis
    if isinstance(x_axis, dict):
        col_name = x_axis.get("column_name")
        return col_name if isinstance(col_name, str) and col_name else None
    return None


def _resolve_x_axis_sort_target(sort_col: str, metrics: list[Any]) -> Any:
    """Resolve x_axis_sort string against metrics to preserve metric dict/label."""
    sort_lower = sort_col.lower()
    for m in metrics:
        if isinstance(m, str) and m.lower() == sort_lower:
            return m
        if isinstance(m, dict):
            col_info = m.get("column")
            col_name = (
                col_info.get("column_name") if isinstance(col_info, dict) else None
            )
            label = m.get("label")
            sql_expr = m.get("sqlExpression")
            if (
                (label and label.lower() == sort_lower)
                or (col_name and col_name.lower() == sort_lower)
                or (sql_expr and sql_expr.lower() == sort_lower)
            ):
                return m
    return sort_col


# Viz types whose buildQuery reads a single "Sort query by" metric from
# form_data['orderby'] (the dndSortByControl) rather than a sort flag.
_SORT_METRIC_VIZ_TYPES: frozenset[str] = frozenset({"bubble", "bubble_v2"})


def resolve_sort_metric(form_data: dict[str, Any]) -> Any | None:
    """Extract the "Sort query by" metric for viz types that carry one."""
    if form_data.get("viz_type") not in _SORT_METRIC_VIZ_TYPES:
        return None
    raw = form_data.get("orderby")
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else None
    return raw or None


def apply_treemap_query_fields(
    qd: dict[str, Any],
    form_data: dict[str, Any],
    columns: list[Any],
    effective_row_limit: int | None,
) -> None:
    """Apply Treemap temporal binding and bounded hierarchy ordering."""
    # extractExtras maps the selected SQL time column to QueryObject granularity.
    # A normalized dashboard override takes precedence, including a clear.
    granularity = form_data.get("granularity", form_data.get("granularity_sqla"))
    if granularity is not None:
        qd["granularity"] = granularity
    # Match Treemap buildQuery/applyOrderBy, including hierarchy tie-breakers.
    ordering = qd.pop("orderby", [])
    ordering.extend(
        (column, True) for column in columns if isinstance(column, str) and column
    )
    try:
        bounded = float(effective_row_limit or 0) != 0
    except (ValueError, TypeError):
        bounded = True
    if bounded and ordering:
        qd["orderby"] = ordering


def build_single_query_dict(
    form_data: dict[str, Any],
    columns: list[Any],
    metrics: list[Any],
    row_limit: int | None = None,
    order_desc: bool | None = None,
    is_timeseries: bool = False,
) -> dict[str, Any]:
    """Build one query entry for QueryContextFactory from form_data fields."""
    qd: dict[str, Any] = {"columns": columns, "metrics": metrics}
    # Saved query-shaped ordering is distinct from typed sort_by/order_by_cols.
    if form_data.get("orderby"):
        qd["orderby"] = form_data["orderby"]
    effective_row_limit = row_limit
    if effective_row_limit is None:
        effective_row_limit = form_data.get("row_limit")
    if effective_row_limit is not None:
        qd["row_limit"] = effective_row_limit
    if order_desc is not None:
        qd["order_desc"] = order_desc
    # sort_by_metric charts (pie/funnel/treemap/sankey/gauge/radar) order by
    # the metric descending. buildQuery derives this on the frontend; translate
    # the flag here when there is no explicit ordering or a row_limit truncates
    # an unordered result (dropping the heaviest rows rather than the top-N).
    is_temporal = is_timeseries or bool(form_data.get("granularity_sqla"))
    if form_data.get("sort_by_metric") and metrics and not qd.get("orderby"):
        qd["orderby"] = [(metrics[0], False)]
    elif sort_metric := resolve_sort_metric(form_data):
        # Bubble's buildQuery pairs its "Sort query by" metric with the
        # negated order_desc flag; order_desc defaults to True (descending).
        # An explicit argument wins, or qd["order_desc"] set above would
        # contradict the direction emitted here.
        descending = (
            order_desc if order_desc is not None else form_data.get("order_desc", True)
        )
        qd["orderby"] = [(sort_metric, not descending)]
    elif (
        not is_temporal
        and form_data.get("x_axis_sort")
        and not form_data.get("groupby")
        and not qd.get("orderby")
    ):
        sort_col = form_data["x_axis_sort"]
        sort_asc = bool(form_data.get("x_axis_sort_asc", False))
        sort_target = _resolve_x_axis_sort_target(sort_col, metrics)
        col_labels = [
            c if isinstance(c, str) else (c.get("label") or c.get("column_name"))
            for c in columns
            if isinstance(c, (str, dict))
        ]
        if sort_target in metrics or sort_target in col_labels:
            qd["orderby"] = [(sort_target, sort_asc)]
    apply_form_data_filters_to_query(qd, form_data)
    granularity = form_data.get("granularity", form_data.get("granularity_sqla"))
    if granularity is not None:
        qd["granularity"] = granularity
    return qd


def coerce_enum_values(value: Any) -> Any:
    """Replace enum members with their values, in place for dicts and lists."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        for key, item in value.items():
            value[key] = coerce_enum_values(item)
    elif isinstance(value, list):
        value[:] = [coerce_enum_values(item) for item in value]
    elif isinstance(value, tuple):
        return tuple(coerce_enum_values(item) for item in value)
    return value


def _query_semantic_selection_version(
    form_data: dict[str, Any], extra_form_data: dict[str, Any] | None
) -> str | None:
    """Mirror Explore's version transport without certifying external selections."""
    version: object = form_data.get("semantic_selection_version")
    if not isinstance(version, str):
        return None
    unverified: str = "unverified-external-selections"
    sources: list[Any] = list(form_data.get("semantic_selection_sources") or [])
    extra: dict[str, Any]
    for extra in (form_data.get("extra_form_data") or {}, extra_form_data or {}):
        if extra.get("semantic_selection_sources"):
            sources.extend(extra["semantic_selection_sources"])
        elif any(extra.get(key) for key in SEMANTIC_SELECTION_MEMBER_KEYS):
            return unverified
    if any(
        not isinstance(source, dict)
        or source.get("datasource") != form_data.get("datasource")
        or source.get("version") != version
        for source in sources
    ):
        return unverified
    if any(
        filter_.get("col") not in {"__time_range", "__time_grain", "__time_compare"}
        for filter_ in form_data.get("extra_filters") or []
    ):
        return unverified
    return version


def build_query_dicts_from_form_data(
    form_data: dict[str, Any],
    datasource_id: Any,
    datasource_type: str,
    chart: Any | None = None,
    extra_form_data: dict[str, Any] | None = None,
    row_limit: int | None = None,
    order_desc: bool | None = None,
) -> list[dict[str, Any]]:
    """Build chart-type-aware query dicts from Explore form_data.

    The field extraction and registered-viz adapters live in
    ``superset.common.form_data_query_context``. This production entry point
    only performs server filter normalization and the legacy Deck.gl spatial
    augmentation before delegating to that shared frontend-equivalent contract.
    Normalization uses deep copies to preserve caller-owned form data.
    """
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    # Typed chart configs carry enums such as TimeGrain. Every MCP query is
    # built here, so unwrap them once: template rendering rejects non-primitive
    # context values.
    form_data = coerce_enum_values(deepcopy(form_data))
    if extra_form_data is not None:
        extra_form_data = coerce_enum_values(deepcopy(extra_form_data))
    selection_version: str | None = (
        _query_semantic_selection_version(form_data, extra_form_data)
        if datasource_type == "semantic_view"
        else None
    )
    viz_type: str = (
        form_data.get("viz_type")
        or (getattr(chart, "viz_type", "") if chart else "")
        or ""
    )
    engine = resolve_datasource_engine(datasource_id, datasource_type)
    plugin = plugin_for_viz_type(viz_type)
    secondary_form_data = (
        plugin.secondary_query_form_data(form_data) if plugin is not None else None
    )
    prepare_form_data_for_query(
        form_data,
        datasource_id,
        datasource_type,
        extra_form_data,
        datasource_engine=engine,
        viz_type=viz_type,
    )
    if secondary_form_data is not None:
        prepare_form_data_for_query(
            secondary_form_data,
            datasource_id,
            datasource_type,
            extra_form_data,
            datasource_engine=engine,
        )

    # Plugins see (and may validate) the complete reconstructed state, including
    # legacy clauses and request-level extra_form_data merged above.
    queries: list[dict[str, Any]] | None = None
    if plugin is not None:
        queries = plugin.build_query_dicts(
            form_data,
            viz_type=viz_type,
            engine=engine,
            row_limit=row_limit,
            order_desc=order_desc,
        )

    # Deck.gl charts use spatial column configs rather than the standard
    # metrics / groupby fields. Extract columns from the spatial controls.
    if queries is None and viz_type.startswith("deck_"):
        queries = [
            build_deck_gl_query_dict(
                form_data, viz_type, row_limit=row_limit, order_desc=order_desc
            )
        ]
    if queries is None:
        queries = build_query_objects_from_form_data(
            form_data,
            viz_type=viz_type,
            row_limit=row_limit,
            order_desc=order_desc,
            filters_prepared=True,
            secondary_form_data=secondary_form_data,
        )
    if selection_version is not None:
        for query in queries:
            query.setdefault("extras", {})["semantic_selection_version"] = (
                selection_version
            )
    for query in queries:
        record_applied_time_overrides(query, extra_form_data)
    return queries


def build_deck_gl_query_dict(
    form_data: dict[str, Any],
    viz_type: str,
    *,
    row_limit: int | None = None,
    order_desc: bool | None = None,
) -> dict[str, Any]:
    """Build the single query a Deck.gl layer issues from its spatial controls.

    ``form_data`` must already be prepared for querying (filters normalized).
    """
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
        normalize_time_column,
    )

    qd = build_query_objects_from_form_data(
        form_data,
        viz_type=viz_type,
        row_limit=row_limit,
        order_desc=order_desc,
        filters_prepared=True,
    )[0]
    qd = _deck_query_adapter(form_data, qd, viz_type)
    return normalize_time_column(form_data, qd)


def resolve_form_data_datasource(
    form_data: dict[str, Any],
    chart: Any | None = None,
) -> tuple[int | str | None, str]:
    """Resolve datasource id/type from form_data with chart fallbacks."""
    datasource_id = form_data.get("datasource_id")
    datasource_type = form_data.get("datasource_type")

    if not datasource_id and (combined := form_data.get("datasource")):
        if isinstance(combined, str) and "__" in combined:
            parts = combined.split("__", 1)
            datasource_id = int(parts[0]) if parts[0].isdecimal() else parts[0]
            datasource_type = parts[1] if len(parts) > 1 else None

    if not datasource_id and chart:
        datasource_id = getattr(chart, "datasource_id", None)
    if not datasource_type and chart:
        datasource_type = getattr(chart, "datasource_type", None)

    return datasource_id, datasource_type if isinstance(
        datasource_type, str
    ) else "table"


def build_query_context_from_form_data(
    form_data: dict[str, Any],
    chart: Any | None = None,
    extra_form_data: dict[str, Any] | None = None,
    row_limit: int | None = None,
    order_desc: bool | None = None,
    result_type: Any = None,
    force: bool = False,
    custom_cache_timeout: int | None = None,
) -> Any:
    """Build a QueryContext from chart-type-aware Explore form_data."""
    # avoid circular import
    from superset.common.query_context_factory import QueryContextFactory

    datasource_id, datasource_type = resolve_form_data_datasource(form_data, chart)
    if not isinstance(datasource_id, (int, str)):
        raise ValueError(
            "Cannot determine datasource ID from form_data. "
            "Provide a chart identifier or ensure form_data contains "
            "'datasource_id' or 'datasource'."
        )

    queries = build_query_dicts_from_form_data(
        form_data,
        datasource_id,
        datasource_type,
        chart=chart,
        extra_form_data=extra_form_data,
        row_limit=row_limit,
        order_desc=order_desc,
    )
    return QueryContextFactory().create(
        datasource={"id": datasource_id, "type": datasource_type},
        queries=queries,
        form_data=form_data,
        result_type=result_type,
        force=force,
        custom_cache_timeout=custom_cache_timeout,
    )


def extract_form_data_key_from_url(url: str | None) -> str | None:
    """Extract the form_data_key query parameter from an explore URL.

    Returns the form_data_key value or None if not found or URL is empty.
    """
    if not url:
        return None
    parsed = urlparse(url)
    values = parse_qs(parsed.query).get("form_data_key", [])
    return values[0] if values else None


def _match_adhoc_by_subject(
    adhoc_filters: Any, column: str | None
) -> tuple[str | None, Any] | None:
    if not column or not isinstance(adhoc_filters, list):
        return None
    for af in adhoc_filters:
        if isinstance(af, dict) and af.get("subject") == column:
            return af.get("operator"), af.get("comparator")
    return None


def _match_legacy_by_col(
    legacy_filters: Any, column: str | None
) -> tuple[str | None, Any] | None:
    if not column or not isinstance(legacy_filters, list):
        return None
    for f in legacy_filters:
        if isinstance(f, dict) and f.get("col") == column:
            return f.get("op"), f.get("val")
    return None


def _resolve_filter_operator_and_value(
    extra_form_data: dict[str, Any] | None,
    column: str | None,
) -> tuple[str | None, Any]:
    """Pull operator and value for a dashboard filter from its
    default extra_form_data, matching on target column where applicable."""
    if not extra_form_data:
        return None, None

    if match := _match_adhoc_by_subject(extra_form_data.get("adhoc_filters"), column):
        return match
    if match := _match_legacy_by_col(extra_form_data.get("filters"), column):
        return match
    # Temporal filters contribute time_range with no target column
    if time_range := extra_form_data.get("time_range"):
        return "TIME_RANGE", time_range
    return None, None


def _safe_json_loads_dict(
    raw: str | None, field_name: str, dashboard_id: int
) -> dict[str, Any] | None:
    """Parse a JSON string expected to be an object.

    Returns *None* and logs a warning when the value is not valid JSON or does
    not decode to an object.
    """
    from superset.utils import json

    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        value = None
    if isinstance(value, dict):
        return value
    logger.warning("Ignoring malformed %s for dashboard %s.", field_name, dashboard_id)
    return None


def _load_native_filters_and_layout(
    dashboard: Dashboard, dashboard_id: int
) -> tuple[list[Any], dict[str, Any]] | None:
    """Parse a dashboard's native filter configuration and layout.

    Returns *None* and logs a warning when either cannot be read.
    """
    metadata = _safe_json_loads_dict(
        dashboard.json_metadata, "json_metadata", dashboard_id
    )
    if metadata is None:
        return None
    native_filter_config = metadata.get("native_filter_configuration")
    if native_filter_config is None:
        native_filter_config = []
    if not isinstance(native_filter_config, list):
        logger.warning(
            "Ignoring malformed native_filter_configuration for dashboard %s.",
            dashboard_id,
        )
        return None
    position_json = _safe_json_loads_dict(
        dashboard.position_json, "position_json", dashboard_id
    )
    if position_json is None:
        return None
    return native_filter_config, position_json


def build_applied_dashboard_filters(
    dashboard_id: int, chart_id: int
) -> list[AppliedDashboardFilter] | None:
    """Resolve dashboard-level native filters in scope for a chart.

    Validates that the dashboard exists, the caller can access it, and the
    chart is on the dashboard. Returns one AppliedDashboardFilter per non-DIVIDER
    native filter whose scope includes the chart, populated with the filter's
    default operator and value. Returns None when the dashboard's native filter
    configuration or layout cannot be read, so callers can distinguish that
    from a dashboard with no filters in scope.

    Raises DashboardNotFoundError if the dashboard is missing or the caller
    cannot access it, so the two cases cannot be told apart, and
    ChartNotOnDashboardError if the chart is not on it.
    """
    # Local imports avoid circular deps at module load
    from flask_appbuilder.models.sqla.interface import SQLAInterface

    from superset import db, security_manager
    from superset.charts.data.dashboard_filter_context import (
        _extract_filter_extra_form_data,
        _get_filter_target_column,
        _is_filter_in_scope_for_chart,
    )
    from superset.commands.dashboard.exceptions import DashboardNotFoundError
    from superset.dashboards.filters import DashboardAccessFilter
    from superset.exceptions import SupersetSecurityException
    from superset.mcp_service.chart.schemas import AppliedDashboardFilter
    from superset.models.dashboard import Dashboard

    dashboard = (
        DashboardAccessFilter("id", SQLAInterface(Dashboard, db.session))
        .apply(db.session.query(Dashboard).filter_by(id=dashboard_id), None)
        .one_or_none()
    )
    if not dashboard:
        raise DashboardNotFoundError(dashboard_id=str(dashboard_id))

    try:
        security_manager.raise_for_access(dashboard=dashboard)
    except SupersetSecurityException:
        # Same answer as for a dashboard that does not exist.
        raise DashboardNotFoundError(dashboard_id=str(dashboard_id)) from None

    slice_ids = {slc.id for slc in dashboard.slices}
    if chart_id not in slice_ids:
        raise ChartNotOnDashboardError(
            f"Chart {chart_id} is not on dashboard {dashboard_id}"
        )

    parsed = _load_native_filters_and_layout(dashboard, dashboard_id)
    if parsed is None:
        return None
    native_filter_config, position_json = parsed

    applied: list[AppliedDashboardFilter] = []
    for flt in native_filter_config:
        if not isinstance(flt, dict):
            continue
        if flt.get("type", "") == "DIVIDER":
            continue
        try:
            if not _is_filter_in_scope_for_chart(flt, chart_id, position_json):
                continue
            extra_form_data, status = _extract_filter_extra_form_data(flt)
            column = _get_filter_target_column(flt)
        except (AttributeError, TypeError):
            logger.warning(
                "Ignoring malformed native filter %s for dashboard %s.",
                flt.get("id"),
                dashboard_id,
                exc_info=True,
            )
            return None
        operator, value = _resolve_filter_operator_and_value(extra_form_data, column)

        applied.append(
            AppliedDashboardFilter(
                id=flt.get("id"),
                name=flt.get("name"),
                filter_type=flt.get("filterType"),
                column=column,
                operator=operator,
                value=value,
                status=status.value,
            )
        )

    return applied


def _parse_orderby(values: Any) -> list[list[Any]]:
    """Parse bounded native ``order_by_cols`` without coercing malformed input."""
    if values is not None and not isinstance(values, list):
        raise ValueError("order_by_cols must be a list")
    if isinstance(values, list) and len(values) > 100:
        raise ValueError("order_by_cols must contain at most 100 entries")
    from superset.utils import json as utils_json

    result: list[list[Any]] = []
    for index, value in enumerate(values or []):
        if isinstance(value, str):
            if len(value) > 1000:
                raise ValueError(f"order_by_cols[{index}] is too long")
            try:
                value = utils_json.loads(value)
            except (TypeError, ValueError) as ex:
                raise ValueError(f"order_by_cols[{index}] is not valid JSON") from ex
        if (
            isinstance(value, (list, tuple))
            and len(value) == 2
            and isinstance(value[0], str)
            and bool(value[0])
            and isinstance(value[1], bool)
        ):
            result.append(list(value))
        else:
            raise ValueError(
                f"order_by_cols[{index}] must be [column, ascending_boolean]"
            )
    return result


def _column_label(column: Any) -> str | None:
    """Return the frontend ``getColumnLabel`` value for a query column."""
    if isinstance(column, str):
        return column
    if not isinstance(column, dict):
        return None
    return (
        column.get("label") or column.get("sqlExpression") or column.get("column_name")
    )


def _metric_label(metric: Any) -> str | None:
    """Return the frontend ``getMetricLabel`` value for a query metric."""
    if isinstance(metric, str):
        return metric
    if not isinstance(metric, dict):
        return None
    if label := metric.get("label"):
        return label
    if metric.get("expressionType") == "SIMPLE":
        column = metric.get("column") or {}
        name = (
            column.get("columnName") or column.get("column_name")
            if isinstance(column, dict)
            else None
        )
        if name and metric.get("aggregate"):
            return f"{metric['aggregate']}({name})"
    return metric.get("sqlExpression")


def user_can_use_dashboard_context() -> bool:
    """Whether the caller may name a dashboard in a chart tool request.

    It takes what ``list_dashboards`` takes: ``can_read`` on ``Dashboard`` and
    the matching token scope. An embedded guest reads through the dashboards
    named in its token instead, and the dashboard access filter keeps it to
    those.
    """
    from superset.mcp_service import guest_scope
    from superset.mcp_service.auth import user_can_read

    return guest_scope.is_guest_read() or user_can_read("Dashboard")


def attach_accessible_dashboards(charts: list[ChartInfo]) -> bool:
    """Set ``dashboards`` on each chart with a single query for all of them.

    A chart without an ID or on no accessible dashboard gets an empty list.
    ``dashboards`` stays unset, and ``False`` is returned, for a caller who may
    not read dashboards.
    """
    from superset.daos.chart import ChartDAO
    from superset.mcp_service.auth import user_can_read
    from superset.mcp_service.chart.schemas import ChartDashboardInfo
    from superset.mcp_service.utils.url_utils import get_superset_base_url

    if not user_can_read("Dashboard"):
        return False
    dashboards = ChartDAO.get_accessible_dashboards(
        [chart.id for chart in charts if chart.id is not None]
    )
    base_url = get_superset_base_url()
    for chart in charts:
        rows = dashboards.get(chart.id, []) if chart.id is not None else []
        chart.dashboards = [
            ChartDashboardInfo(
                id=row.id,
                dashboard_title=row.dashboard_title,
                url=f"{base_url}/dashboard/{row.slug or row.id}/",
            )
            for row in rows
        ]
    return True
