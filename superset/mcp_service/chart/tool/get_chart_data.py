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
MCP tool: get_chart_data
"""

import datetime as dt
import logging
import math
import time
from typing import Any, NamedTuple
from uuid import UUID

import pandas as pd
from fastmcp import Context
from flask import current_app
from marshmallow import ValidationError as MarshmallowValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import subqueryload
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.charts.data.form_data import set_query_context_form_data
from superset.commands.chart.exceptions import (
    ChartDataQueryValidationError,
    TimeRangeAmbiguousError,
    TimeRangeParseFailError,
)
from superset.commands.exceptions import CommandException
from superset.common.utils.query_cache_manager import QueryCacheManager
from superset.constants import CacheRegion
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    QueryObjectValidationError,
    SupersetException,
    SupersetSecurityException,
)
from superset.extensions import event_logger
from superset.mcp_service import guest_scope
from superset.mcp_service.chart.big_number_headline import (
    compute_big_number_headline,
    executed_query_facts,
)
from superset.mcp_service.chart.chart_helpers import (
    build_query_context_from_form_data,
    build_query_dicts_from_form_data,
    canonicalize_operation_form_data,
    find_chart_by_identifier,
    get_cached_form_data,
    merge_extra_form_data_filters_into_query,
    rejected_requested_filter_columns,
    resolve_form_data_datasource,
)
from superset.mcp_service.chart.chart_utils import (
    DatasetValidationResult,
    validate_chart_dataset,
    validate_chart_semantic_view,
)
from superset.mcp_service.chart.permalink_helpers import (
    get_explore_permalink,
    permalink_chart_id,
    permalink_query_form_data,
)
from superset.mcp_service.chart.query_result import (
    normalize_chart_query_result,
    null_data_is_empty,
    query_result_failure,
    temporal_json_numbers,
    validate_query_result_envelope,
)
from superset.mcp_service.chart.response_preflight import (
    finalize_chart_data_response,
    time_range_limit_error,
)
from superset.mcp_service.chart.schemas import (
    BigNumberHeadline,
    ChartData,
    ChartError,
    ChartQueryResult,
    DataColumn,
    GetChartDataRequest,
    PerformanceMetadata,
)
from superset.mcp_service.common.evidence_schemas import FilterStatus
from superset.mcp_service.common.result_evidence import (
    chart_filter_statuses,
    combine_truncation,
    describe_unapplied,
    drop_probe_rows,
    exclusive_end_warning,
    probe_limits,
    resolve_truncation,
    strict_filter_error,
    time_bounds_timezone,
)
from superset.mcp_service.utils.cache_utils import get_cache_status_from_result
from superset.mcp_service.utils.oauth2_utils import (
    build_oauth2_redirect_message,
    OAUTH2_CONFIG_ERROR_MESSAGE,
)
from superset.mcp_service.utils.response_utils import (
    format_data_columns,
    format_data_quality,
)
from superset.mcp_service.utils.tool_errors import (
    contains_provider_fault,
    internal_error_response,
    invalid_input_detail,
    report_tool_error,
    safe_error,
)
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.semantic_layers.exceptions import SemanticLayerQueryRejectedError
from superset.time_range_limits.policy import (
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
)
from superset.time_range_limits.telemetry import limit_path
from superset.utils.core import DatasourceType, GenericDataType
from superset.utils.date_parser import DateArithmeticOutOfRangeError
from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE
from superset.utils.json import JSONDecodeError

logger = logging.getLogger(__name__)


class _ChartFacts(NamedTuple):
    """Chart values copied off the Slice while it is still session-attached.

    Downstream helpers run after several commits and await points, so they are
    handed these plain values rather than the ORM instance, whose attributes
    may be expired or detached by then. Field names match the Slice columns
    they come from, so helpers reading ``chart.viz_type`` or
    ``getattr(chart, "datasource_id", None)`` behave identically.
    """

    id: int
    slice_name: str | None
    viz_type: str | None
    # Unset for an unsaved chart, which carries only export metadata.
    datasource_id: Any = None
    datasource_type: str | None = None


def _is_expected_json_load_error(exc: Exception) -> bool:
    """Recognize only the exact exceptions emitted for ordinary JSON failures."""
    return type(exc) in {TypeError, ValueError, JSONDecodeError}


def _access_denied_error(exc: SupersetSecurityException) -> ChartError:
    """Report a query-time refusal in the category of the chart-data API's 403.

    Access-denied error types are in ``SAFE_ERROR_TYPES``, so the refusal text
    reaches embedded guests as well.
    """
    return ChartError(error=safe_error(exc).message, error_type="AccessDenied")


# Errors the chart-data API answers with 400, whether raised before or while
# the query runs.
_VALIDATION_ERRORS = (
    ChartDataQueryValidationError,
    QueryObjectValidationError,
    SemanticLayerQueryRejectedError,
)


def _validation_error(
    exc: ChartDataQueryValidationError
    | QueryObjectValidationError
    | SemanticLayerQueryRejectedError,
    *,
    semantic: bool,
) -> ChartError:
    """Report an invalid query in the category of the chart-data API's 400.

    Like the chart-data API, the message is the one Superset attached to the
    exception, redacted for embedded guests. A semantic-layer rejection carries
    fixed host guidance, never the provider's own text.
    """
    # A run-time failure carries its validation error as the cause, so both
    # stages report the same text.
    cause: BaseException = (
        exc.__cause__
        if isinstance(exc, ChartDataQueryValidationError) and exc.__cause__
        else exc
    )
    message = safe_error(cause, query=True, semantic=semantic).message
    return ChartError(error=message, error_type="ValidationError")


# The date parser's errors about a time range it cannot read or evaluate.
# Most are marshmallow ValidationErrors, which no other handler here
# recognises; a range past the representable dates is a ValueError, which the
# generic handler would report as a DataError.
_TIME_RANGE_ERRORS: tuple[type[Exception], ...] = (
    TimeRangeAmbiguousError,
    TimeRangeParseFailError,
    DateArithmeticOutOfRangeError,
)


def _query_context_validation_error(
    exc: MarshmallowValidationError | DateArithmeticOutOfRangeError,
    *,
    provenance_unknown: bool = False,
) -> ChartError:
    """Report a query context that failed validation, such as an unparsable
    time range, in the category of the chart-data API's 400.

    Embedded guests get the generic message. Provenance comes first, as in
    ``safe_error``: a semantic provider that calls the host's date parser
    must not have its text reported as the caller's guidance. Pass
    ``provenance_unknown`` when the error may come from a provider but its
    mark is lost, as when marshmallow replaces an error raised in post_load.
    """
    if provenance_unknown or contains_provider_fault(exc):
        return ChartError(
            error=str(GENERIC_ERROR_MESSAGE)
            if provenance_unknown
            else safe_error(exc, query=True, semantic=True).message,
            error_type="DataError",
        )
    return ChartError(
        error=f"Invalid chart query data: {invalid_input_detail(exc)}",
        error_type="ValidationError",
    )


def _is_semantic_view(datasource_type: object) -> bool:
    """Whether a chart-data query runs on a semantic view."""
    return datasource_type == DatasourceType.SEMANTIC_VIEW.value


_GENERIC_TYPE_MAP: dict[int, str] = {
    GenericDataType.NUMERIC: "numeric",
    GenericDataType.STRING: "string",
    GenericDataType.TEMPORAL: "temporal",
    GenericDataType.BOOLEAN: "boolean",
}


def _data_plugin(viz_type: str | None) -> Any:
    """Return the plugin that owns chart-data rows for ``viz_type``."""
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    return plugin_for_viz_type(viz_type)


def _normalizes_data_results(form_data: dict[str, Any]) -> bool:
    """Return whether the owning plugin validates get_chart_data rows/exports."""
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    plugin = plugin_for_viz_type(form_data.get("viz_type"))
    return plugin is not None and plugin.normalize_data_results


# Maps Superset viz_type strings to canonical categories so we can
# avoid recommending a chart type the user already has.

_VIZ_CATEGORY: dict[str, str] = {
    "echarts_timeseries_line": "line",
    "echarts_timeseries_smooth": "line",
    "echarts_timeseries_step": "line",
    "echarts_timeseries": "line",
    "echarts_timeseries_bar": "bar",
    "echarts_area": "area",
    "echarts_timeseries_scatter": "scatter",
    "mixed_timeseries": "line",
    "table": "table",
    "pie": "pie",
    "big_number": "kpi",
    "big_number_total": "kpi",
    "pop_kpi": "kpi",
    "dist_bar": "bar",
    "line": "line",
    "area": "area",
    "scatter": "scatter",
    "bubble": "bubble",
    "bubble_v2": "bubble",
    "bullet": "bullet",
    "treemap_v2": "treemap",
    "sunburst_v2": "sunburst",
    "heatmap_v2": "heatmap",
    "gauge_chart": "gauge",
    "funnel": "funnel",
    "histogram": "histogram",
    "histogram_v2": "histogram",
    "box_plot": "box_plot",
    "world_map": "world_map",
    "country_map": "country_map",
    "deck_scatter": "deck_scatter",
    "pivot_table_v2": "table",
    "ag-grid-pivot-table": "table",
    # Own category: cumulative-flow semantics differ from a plain bar, like
    # funnel/gauge carry distinct categories.
    "waterfall": "waterfall",
    "gantt_chart": "gantt",
}

_MAX_RECOMMENDATIONS = 4


def _build_data_columns(
    data: list[dict[str, Any]],
    raw_columns: list[str],
    coltypes: list[int | GenericDataType] | None = None,
    display_labels: dict[str, str] | None = None,
) -> list[DataColumn]:
    """Build chart metadata through the shared bounded coltype-aware profiler."""
    return format_data_columns(
        data, raw_columns, coltypes, display_labels=display_labels
    )


def _drop_rollup_levels(query_context: Any) -> None:
    """Query only the detail rows, without subtotal and total levels."""
    for query in getattr(query_context, "queries", None) or []:
        query.grouping_sets = []


def _compute_effective_force(request: GetChartDataRequest) -> bool:
    """use_cache=False must also bypass the cache, not just force_refresh=True."""
    return request.force_refresh or not request.use_cache


def _non_paginated_request_form_data(
    form_data: dict[str, Any], request: GetChartDataRequest, row_limit: int
) -> dict[str, Any]:
    """Mark MCP data retrieval as a download rather than an Explore page."""
    return {
        **form_data,
        "result_format": "xlsx" if request.format == "excel" else request.format,
        "result_type": "results",
        "row_limit": row_limit,
    }


def _coerce_row_limit(value: Any, default: int) -> int:
    """Coerce a row_limit (which may arrive as a str from chart.params) to int,
    falling back to ``default`` when it is missing, non-numeric, or non-positive.
    A non-positive limit would otherwise flow through apply_max_row_limit as-is
    and emit ``LIMIT -1`` (unbounded on some engines, an error on others)."""
    try:
        coerced = int(value)
    except (TypeError, ValueError):
        return default
    return coerced if coerced > 0 else default


def _recommend_visualizations(
    viz_type: str,
    columns: list[DataColumn],
    row_count: int,
) -> list[str]:
    """Suggest visualization types based on column types,
    cardinality, and the chart's current viz_type.
    """
    if not columns:
        return ["table"]

    current_category = _VIZ_CATEGORY.get(viz_type, viz_type)
    candidates = _build_candidates(columns, row_count)

    if not candidates:
        candidates = ["table", "bar chart"]

    return _filter_candidates(candidates, current_category)


def _build_candidates(
    columns: list[DataColumn],
    row_count: int,
) -> list[str]:
    """Build candidate visualization list from column metadata."""
    temporal = [c for c in columns if c.data_type == "temporal"]
    numeric = [c for c in columns if c.data_type == "numeric"]
    categorical = [c for c in columns if c.data_type in ("string", "boolean")]

    numeric_names = {c.name.lower() for c in numeric}
    categorical_names = {
        c.name.lower()
        for c in categorical
        if c.data_type == "string" and 1 < c.unique_count <= 250
    }
    has_coordinates = {"latitude", "longitude"} <= numeric_names
    if temporal and numeric:
        candidates = _candidates_temporal_numeric(numeric, row_count)
        # Time-spatial data plots on a map as readily as on a time series,
        # so the coordinates stay on offer instead of being shadowed. When the
        # row count is high enough to offer lines and the chart is not already
        # a line chart, the recommendation cap pays for the map by dropping the
        # trailing "multi-line chart", the closest variant of the "line chart"
        # that survives, so the suggestions still span every distinct shape the
        # dataset supports. Below that row threshold, and on a chart whose line
        # category is already filtered out, nothing is displaced.
        return ["geographic points", *candidates] if has_coordinates else candidates
    if has_coordinates:
        return ["geographic points", "table"]
    if numeric and categorical_names & {"country", "country_code"}:
        return ["world map", "bar chart", "table"]
    if numeric and categorical_names & {"state", "province"}:
        return ["country map", "bar chart", "table"]
    if categorical and numeric:
        return _candidates_categorical_numeric(numeric, categorical)
    if len(numeric) >= 2:
        return _candidates_multi_numeric(numeric, categorical)
    if len(numeric) == 1 and not temporal and not categorical:
        return _candidates_single_numeric(numeric[0], row_count)
    return []


def _candidates_temporal_numeric(
    numeric: list[DataColumn], row_count: int
) -> list[str]:
    # Few data points are better as a bar chart than a line
    if row_count < 5:
        candidates = ["bar chart", "table"]
    else:
        candidates = ["line chart", "area chart", "bar chart"]
        if len(numeric) > 1:
            candidates.append("multi-line chart")
    return candidates


def _candidates_categorical_numeric(
    numeric: list[DataColumn],
    categorical: list[DataColumn],
) -> list[str]:
    candidates = ["bar chart"]
    if len(numeric) == 1 and categorical[0].unique_count <= 10:
        candidates.append("pie chart")
    if len(numeric) >= 2:
        candidates.append("scatter plot")
        candidates.append("heatmap")
    if any(c.unique_count > 5 for c in categorical):
        candidates.append("treemap")
    if len(categorical) >= 2:
        candidates.append("sunburst chart")
    return candidates


def _candidates_single_numeric(col: DataColumn, row_count: int) -> list[str]:
    candidates = ["big number / KPI", "bullet chart", "gauge chart"]
    if row_count > 20 and col.unique_count > 10:
        candidates.insert(0, "histogram")
    return candidates


def _candidates_multi_numeric(
    numeric: list[DataColumn],
    categorical: list[DataColumn],
) -> list[str]:
    candidates = ["scatter plot"]
    if len(numeric) >= 3:
        candidates.append("bubble chart")
    if categorical:
        candidates.append("heatmap")
    return candidates


# Maps each candidate string to a canonical category for dedup
# against the current viz_type.
_CANDIDATE_CATEGORY: dict[str, str] = {
    "line chart": "line",
    "multi-line chart": "line",
    "area chart": "area",
    "bar chart": "bar",
    "scatter plot": "scatter",
    "bubble chart": "bubble",
    "bullet chart": "bullet",
    "pie chart": "pie",
    "treemap": "treemap",
    "sunburst chart": "sunburst",
    "heatmap": "heatmap",
    "big number / KPI": "kpi",
    "gauge chart": "gauge",
    "histogram": "histogram",
    "table": "table",
    "geographic points": "deck_scatter",
    "country map": "country_map",
    "world map": "world_map",
}


def _filter_candidates(
    candidates: list[str],
    current_category: str,
) -> list[str]:
    """Deduplicate, exclude the current viz category, and cap."""
    seen: set[str] = set()
    result: list[str] = []
    for c in candidates:
        if c in seen:
            continue
        if _CANDIDATE_CATEGORY.get(c) == current_category:
            continue
        seen.add(c)
        result.append(c)
        if len(result) >= _MAX_RECOMMENDATIONS:
            break
    return result


def _big_number_headline(
    viz_type: str | None,
    form_data: dict[str, Any],
    queries: list[dict[str, Any]],
    query_context: Any,
) -> BigNumberHeadline | None:
    """Headline for Big Number charts, from the full executed result set."""
    row_limit, operations = executed_query_facts(query_context)
    return compute_big_number_headline(
        viz_type,
        form_data,
        queries,
        row_limit=row_limit,
        post_processing_operations=operations,
    )


# Only these built-ins preserve input rows. Aggregate, boxplot,
# first_n_per_group, histogram, pivot, resample, rolling and tree_rows
# can reduce them; prophet rebuilds the time index.
# Unknown/custom operations are conservative by default, including future additions.
_ROW_PRESERVING_OPERATIONS = {
    "compare",
    "contribution",
    "cum",
    "diff",
    "flatten",
    "geodetic_parse",
    "geohash_decode",
    "geohash_encode",
    "rank",
    "rename",
    "select",
    "sort",
}


def _may_collapse_rows(operations: list[str]) -> bool:
    """Whether output counts cannot establish input retrieval coverage."""
    return any(operation not in _ROW_PRESERVING_OPERATIONS for operation in operations)


def _completeness(
    row_count: int,
    source_total: int | None,
    limit: int,
    operations: list[str] | None = None,
) -> tuple[int | None, bool]:
    """Resolve (total_rows, truncated) for a query result. A source total is only
    authoritative below the limit; a total that reaches the cap is just the cap
    (the upstream rowcount is the length of the already limited dataframe), so
    treat it as unknown (None). Truncated means fewer rows were returned than
    exist, or input coverage is unverified because executed post-processing can
    reduce rows before these counts are measured.
    """
    if _may_collapse_rows(operations or []):
        # Both counts describe post-processed output, not the capped input.
        return None, True
    if source_total is not None and source_total > row_count:
        return (None if source_total >= limit else source_total), True
    if row_count >= limit:
        return None, True
    return (source_total if source_total is not None else row_count), False


# extra_form_data keys the MCP query path applies; the rest is accepted but ignored.
_APPLIED_EXTRA_FORM_DATA_KEYS = frozenset(
    {
        "filters",
        "adhoc_filters",
        "time_range",
        "granularity_sqla",
        "time_grain_sqla",
        "relative_start",
        "relative_end",
        "semantic_selection_sources",
    }
)


def _with_query_post_processing(
    response: ChartData | ChartError,
    query_context: Any,
    query_results: list[dict[str, Any]] | None = None,
    slice_limit: int | None = None,
    probes: dict[int, "_RowProbe"] | None = None,
    evidence: "_RequestEvidence | None" = None,
) -> ChartData | ChartError:
    """Carry each executed query's operations to the composed dashboard summary.

    Use the context passed to the command, not the saved chart's viz type or
    form data: saved, rebuilt and mixed queries can run different pipelines.
    It also resolves whether each query's rows were cut at its row limit
    (``truncated`` true/false/null) and sets ``total_rows`` only when known.
    Private metadata survives response preflight without enlarging the wire
    payload.
    """
    if not isinstance(response, ChartData):
        return response
    probes = probes or {}
    if any(payload.get("_mcp_refresh_warning") for payload in query_results or []):
        response.insights.append(_INCOMPLETE_REFRESH_WARNING)
    if evidence is not None:
        response.filter_status = list(evidence.filter_status)
        response.insights.extend(describe_unapplied(evidence.filter_status))
        response.insights.extend(evidence.notes)
    if query_results and isinstance(query_results[0], dict):
        first = query_results[0]
        response.from_dttm = _as_bound(first.get("from_dttm"))
        response.to_dttm = _as_bound(first.get("to_dttm"))
        response.timezone, response.naive_time_bounds = time_bounds_timezone(
            first.get("from_dttm"),
            first.get("to_dttm"),
            semantic_view=_is_semantic_view(
                getattr(getattr(query_context, "datasource", None), "type", None)
            ),
        )
    queries = getattr(query_context, "queries", None) or []
    response._query_post_processing = [
        [
            str(step["operation"])
            for step in getattr(query, "post_processing", None) or []
            if isinstance(step, dict)
            and step.get("operation")
            # A pivot without groupby columns preserves one row per index value.
            and not (
                step["operation"] == "pivot"
                and not (step.get("options") or {}).get("columns")
            )
        ]
        for query in queries
    ]
    # Report the limit each query was asked for, not its one-row probe.
    response._query_row_limits = [
        probes[index].row_limit
        if index in probes
        else getattr(query, "row_limit", None)
        for index, query in enumerate(queries)
    ]
    response._query_time_offsets = [
        list(getattr(query, "time_offsets", None) or []) for query in queries
    ]
    limits = response._query_row_limits
    operations = response._query_post_processing
    verdicts: list[bool | None] = []
    reached: list[bool] = []
    insight_limits: list[int | None] = []
    effective_limits = [
        min(lim, slice_limit) if lim and slice_limit else lim or slice_limit
        for lim in limits
    ]
    for index, query_result in enumerate(query_results or []):
        total, truncated = _query_coverage(
            query_result,
            limits[index] if index < len(limits) else None,
            operations[index] if index < len(operations) else [],
            slice_limit,
            probes.get(index),
        )
        verdicts.append(truncated)
        reached.append(
            _query_limit_reached(
                query_result,
                limits[index] if index < len(limits) else None,
                operations[index] if index < len(operations) else [],
                truncated,
            )
        )
        # An output cap is evidence only when it actually cuts output rows.
        insight_limits.append(
            slice_limit
            if slice_limit and len(query_result.get("data") or []) > slice_limit
            else limits[index]
            if index < len(limits)
            else None
        )
        for layer in response.query_results or []:
            if layer.query_index == index:
                layer.truncated = truncated
                layer.limit_reached = reached[-1]
                layer.total_rows = total
        if index == 0:
            response.total_rows = total
    response.row_limit = effective_limits[0] if effective_limits else slice_limit
    if not verdicts:
        return response
    response.truncated = combine_truncation(verdicts)
    response.limit_reached = any(reached)
    response.insights.extend(_coverage_insights(verdicts, reached, insight_limits))
    return response


def _coverage_insights(
    verdicts: list[bool | None], reached: list[bool], limits: list[int | None]
) -> list[str]:
    """Keep each layer's confirmed cut separate from an unverified full page."""
    insights: list[str] = []
    for verdict in (True, None):
        hit_limits = sorted(
            {
                lim
                for lim, hit, truncated in zip(limits, reached, verdicts, strict=False)
                if hit and truncated is verdict and lim
            }
        )
        if any(
            hit and truncated is verdict
            for hit, truncated in zip(reached, verdicts, strict=False)
        ):
            shown = ", ".join(map(str, hit_limits)) or "unverified"
            insights.append(
                f"Result reached the row limit ({shown}); more rows may exist. "
                "Re-read with a higher limit before ranking or narrowing."
                if verdict is None
                else f"More rows matched than the row limit ({shown}); the result "
                "is cut. Re-read with a higher limit before ranking or narrowing."
            )
    if not any(reached) and None in verdicts:
        insights.append(
            "Result completeness is unknown: input row counts are unavailable "
            "after post-processing. Do not assume all matching rows were used."
        )
    return insights


def _query_limit_reached(
    result: dict[str, Any],
    limit: int | None,
    operations: list[str],
    truncated: bool | None,
) -> bool:
    """Require observed counts, rather than uncertainty, to claim a limit hit."""
    raw = result.get("sql_rowcount")
    if type(raw) is not int and not _may_collapse_rows(operations):
        raw = len(result.get("data") or [])
    return truncated is True or (
        truncated is None
        and type(raw) is int
        and limit is not None
        and limit > 0
        and raw >= limit
    )


def _as_bound(value: Any) -> dt.datetime | None:
    """A time bound from the engine payload, which may arrive as ISO text."""
    if isinstance(value, dt.datetime):
        return value
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


class _RequestEvidence(NamedTuple):
    """Engine filter status and caveats for a chart request's extra filters."""

    filter_status: list[FilterStatus]
    notes: list[str]


def _request_evidence(request: GetChartDataRequest, result: Any) -> _RequestEvidence:
    queries = dict.get(result, "queries") if type(result) is dict else None
    extra = request.extra_form_data or {}
    time_range = extra.get("time_range")
    end_warning = exclusive_end_warning(
        time_range if isinstance(time_range, str) else None
    )
    return _RequestEvidence(
        chart_filter_statuses(
            request.extra_form_data, queries if type(queries) is list else []
        ),
        [end_warning] if end_warning else [],
    )


class _RowProbe(NamedTuple):
    """A query asked for one row past ``row_limit`` to detect a cut."""

    row_limit: int
    probe_limit: int
    hit: bool = False


# Operations that only change their own row and keep row order, so one probe
# row past the limit cannot alter the rows returned before it. Anything else
# (pivot, aggregate, rank, sort, contribution...) would let the probe row
# change the result, so those queries are not probed.
_PROBE_SAFE_OPERATIONS = frozenset(
    {
        "compare",
        "cum",
        "flatten",
        "geodetic_parse",
        "geohash_decode",
        "geohash_encode",
        "rename",
        "select",
    }
)


def _result_already_cached(query_context: Any, query: Any) -> bool:
    """Whether the query's own, unprobed result is in the result cache.

    A probe changes the row limit and with it the cache key (and the SQL the
    warehouse sees), so probing a cached result would turn a free read into a
    fresh provider query. Any failure to find out counts as not cached: the
    normal execution path then raises the same error itself.
    """
    try:
        return query_context.is_result_cached(query) is True
    except Exception:  # noqa: BLE001  pylint: disable=broad-except
        return False


def _install_row_probes(query_context: Any) -> dict[int, _RowProbe]:
    """Ask each eligible query for one row past its limit; return the probes.

    A query is eligible when its post-processing cannot be changed by a
    trailing extra row: no time comparison, no window totals, no row count
    query, and only probe-safe operations. The server row cap can leave no
    room for a probe row; such a query is left unprobed. So is a query whose
    result is already cached, which reads for free at its own limit; a full
    page from it is reported as unknown (``truncated: null``).
    """
    probes: dict[int, _RowProbe] = {}
    for index, query in enumerate(getattr(query_context, "queries", None) or []):
        limit = getattr(query, "row_limit", None)
        if type(limit) is not int or limit <= 0:
            continue
        if (
            getattr(query, "time_offsets", None)
            or getattr(query, "is_window_totals", False) is True
            or getattr(query, "is_rowcount", False) is True
        ):
            continue
        steps = getattr(query, "post_processing", None) or []
        if any(
            not isinstance(step, dict)
            or step.get("operation") not in _PROBE_SAFE_OPERATIONS
            for step in steps
        ):
            continue
        probe_limit, row_limit = probe_limits(limit)
        if probe_limit <= row_limit:
            continue
        if _result_already_cached(query_context, query):
            continue
        query.row_limit = probe_limit
        probes[index] = _RowProbe(row_limit, probe_limit)
    return probes


def _drop_chart_probe_rows(
    query_context: Any, result: Any, probes: dict[int, _RowProbe]
) -> dict[int, _RowProbe]:
    """Restore probed limits and trim probe rows, recording which came back."""
    queries = getattr(query_context, "queries", None) or []
    for index, probe in probes.items():
        if index < len(queries):
            queries[index].row_limit = probe.row_limit
    payloads = dict.get(result, "queries") if type(result) is dict else None
    if type(payloads) is not list:
        return probes
    return {
        index: probe._replace(
            hit=index < len(payloads)
            and drop_probe_rows(payloads[index], probe.row_limit)
        )
        for index, probe in probes.items()
    }


_INCOMPLETE_REFRESH_WARNING = (
    "Fresh rows returned, but cache invalidation was incomplete; "
    "later cached reads may be stale. Retry with force_refresh=True."
)


def _invalidate_refreshed_probe_caches(
    query_context: Any,
    probes: dict[int, _RowProbe],
    result: dict[str, Any] | None = None,
) -> bool:
    """Retire stale variants, retaining only processor-confirmed fresh writes.

    Keeping a persisted probe prevents fallback to stale semantic containment
    rows if the semantic store lease was missed. Missing persistence evidence
    instead requires retiring the probe, which may still hold an older result.
    Each deletion is best-effort so an outage cannot hide valid rows.
    """
    if getattr(query_context, "force", False) is not True:
        return True
    complete = True
    queries = getattr(query_context, "queries", None) or []
    payloads = (result or {}).get("queries", [])
    for index, probe in probes.items():
        if index >= len(queries):
            continue
        query = queries[index]
        persisted = (
            index < len(payloads) and payloads[index].get("result_persisted") is True
        )
        limits = (
            (probe.row_limit,) if persisted else (probe.row_limit, probe.probe_limit)
        )
        for limit in limits:
            try:
                query.row_limit = limit
                key = query_context.query_cache_key(query)
                deleted = QueryCacheManager.delete(key, region=CacheRegion.DATA)
                if deleted is False and QueryCacheManager.has(
                    key, region=CacheRegion.DATA
                ):
                    complete = False
            except Exception:  # noqa: BLE001  pylint: disable=broad-except
                complete = False
                # Backend exceptions can contain connection credentials.
                logger.warning("Chart refresh cache invalidation was incomplete")
            finally:
                query.row_limit = probe.row_limit
    if not complete:
        for payload in payloads:
            payload["_mcp_refresh_warning"] = _INCOMPLETE_REFRESH_WARNING
    return complete


def _query_coverage(
    query_result: dict[str, Any],
    limit: int | None,
    operations: list[str],
    slice_limit: int | None = None,
    probe: "_RowProbe | None" = None,
) -> tuple[int | None, bool | None]:
    """Resolve ``(total_rows, truncated)`` for one executed query.

    ``truncated`` is ``True`` when more rows matched than were returned, proved
    by the probe row, by output sliced to ``slice_limit``, or by an engine row
    count above the rows the payload carries; ``False`` when every matching
    row was used; ``None`` when input coverage cannot be established, including when
    the raw rows reached the limit and nothing could probe past it.
    ``total_rows`` is set only when the count is known.
    """
    output_rows = len(query_result.get("data") or [])
    rowcount = query_result.get("rowcount")
    rowcount = rowcount if type(rowcount) is int else None
    collapses = _may_collapse_rows(operations)
    # Post-processed output says nothing about how many input rows exist.
    dropped = not collapses and rowcount is not None and rowcount > output_rows
    if slice_limit and output_rows > slice_limit:
        total, _ = _query_coverage(query_result, limit, operations, probe=probe)
        return total, True
    if probe is not None:
        truncated = resolve_truncation(
            probe.hit, probe.probe_limit, probe.row_limit, output_rows
        )
        if truncated is False and dropped:
            return rowcount, True
        return (output_rows if truncated is False else None), truncated
    if not limit:
        if dropped:
            return rowcount, True
        return (rowcount if rowcount is not None else output_rows), False
    raw = query_result.get("sql_rowcount")
    if type(raw) is not int:
        if collapses:
            return None, None
        raw = max(output_rows, rowcount or 0)
    if raw >= limit:
        return None, True if dropped else None
    if dropped:
        return rowcount, True
    return (rowcount if rowcount is not None else output_rows), False


def _ignored_extra_form_data_keys(
    extra_form_data: dict[str, Any] | None,
    query_time_offsets: list[list[Any]],
) -> list[str]:
    """Keys the MCP query path accepts but does not apply."""
    ignored = set(extra_form_data or {}) - _APPLIED_EXTRA_FORM_DATA_KEYS
    # A Table query rebuilt from form data inherits time_compare as an offset.
    if (extra_form_data or {}).get("time_compare") in [
        offset for offsets in query_time_offsets for offset in offsets
    ]:
        ignored.discard("time_compare")
    return sorted(ignored)


def _build_query_results(
    query_results: list[dict[str, Any]], limit: int | None
) -> list[ChartQueryResult] | None:
    """Preserve every result when a chart executes more than one query."""
    if len(query_results) <= 1:
        return None

    results = []
    for index, query_result in enumerate(query_results):
        data = query_result.get("data", [])
        returned_data = data[:limit] if limit else data
        results.append(
            ChartQueryResult(
                query_index=index,
                columns=query_result.get("colnames", []),
                data=returned_data,
                row_count=len(returned_data),
                # Set from the truncation check; the engine rowcount counts
                # rows already cut at the limit.
                total_rows=None,
                # Each query is cached on its own key, so it has its own age.
                cache_status=get_cache_status_from_result(query_result),
            )
        )
    return results


def _unsaved_query_warning(request: GetChartDataRequest) -> str:
    """Identify the Explore state used to rebuild the query context."""
    source = "permalink_key" if request.permalink_key else "form_data_key"
    return (
        f"Querying unsaved form_data ({source}), which has no "
        "query_context. Data may not match the chart visualization exactly."
    )


async def _get_chart_data(  # noqa: C901
    request: GetChartDataRequest,
    ctx: Context,
    *,
    limit_dashboard_id: int | None = None,
) -> ChartData | ChartError:
    """Produce chart data for one request, without containment or preflight.

    Inner producer behind :func:`execute_chart_data`. Callers should use that
    entry point instead so failures stay bounded and every response is
    finalized.
    """
    await ctx.info(
        "Starting chart data retrieval: identifier=%s, format=%s, limit=%s, "
        "form_data_key=%s"
        % (
            request.identifier,
            request.format,
            request.limit,
            request.form_data_key,
        )
    )
    await ctx.debug(
        "Cache settings: use_cache=%s, force_refresh=%s, cache_timeout=%s"
        % (
            request.use_cache,
            request.force_refresh,
            request.cache_timeout,
        )
    )
    effective_force = _compute_effective_force(request)

    try:
        await ctx.report_progress(1, 4, "Looking up chart")
        from superset.utils import json as utils_json

        chart = None

        # An Explore permalink is resolved server-side to the form_data it
        # captured, then queried like unsaved state.
        permalink_state: dict[str, Any] | None = None
        permalink_chart_id_value: int | None = None
        if request.permalink_key:
            # The permalink store is not dashboard-scoped, so guests can't use it.
            if guest_scope.is_guest_read():
                return ChartError(
                    error="permalink_key is not supported for embedded guest access.",
                    error_type="PermalinkAccessDenied",
                )
            with event_logger.log_context(action="mcp.get_chart_data.permalink"):
                permalink = get_explore_permalink(request.permalink_key)
            if isinstance(permalink, ChartError):
                await ctx.warning(
                    "Explore permalink lookup failed: %s" % (permalink.error_type,)
                )
                return permalink
            permalink_state = permalink_query_form_data(permalink)
            permalink_chart_id_value = permalink_chart_id(permalink)
            if not request.identifier and permalink_chart_id_value:
                request = request.model_copy(
                    update={"identifier": permalink_chart_id_value}
                )

        # Handle unsaved chart (form_data_key or permalink only, no identifier)
        if not request.identifier and permalink_state is not None:
            with event_logger.log_context(
                action="mcp.get_chart_data.unsaved_chart_from_permalink"
            ):
                await ctx.info(
                    "No chart identifier - querying data from explore permalink"
                )
                return await _query_from_form_data(permalink_state, request, ctx)

        if not request.identifier and request.form_data_key:
            # The unsaved-chart cache is not dashboard-scoped, so guests can't
            # use it.
            if guest_scope.is_guest_read():
                return ChartError(
                    error="No accessible chart found for this request.",
                    error_type="NotFound",
                )
            with event_logger.log_context(
                action="mcp.get_chart_data.unsaved_chart_from_cache"
            ):
                await ctx.info(
                    "No chart identifier - querying data from unsaved chart cache: "
                    "form_data_key=%s" % (request.form_data_key,)
                )
                cached_form_data = get_cached_form_data(request.form_data_key)
                if not cached_form_data:
                    logger.warning(
                        "get_chart_data: no cached form_data for form_data_key=%s",
                        request.form_data_key,
                    )
                    return ChartError(
                        error="No cached chart data found for form_data_key. "
                        "The cache may have expired. For /explore/p/<key>/ "
                        "links, pass the key as permalink_key.",
                        error_type="NotFound",
                    )
                try:
                    cached_form_data_dict = utils_json.loads(cached_form_data)
                except (TypeError, ValueError) as exc:
                    if not _is_expected_json_load_error(exc):
                        raise
                    logger.warning(
                        "get_chart_data: failed to parse cached form_data "
                        "for form_data_key=%s",
                        request.form_data_key,
                    )
                    return ChartError(
                        error="Failed to parse cached form_data.",
                        error_type="ParseError",
                    )
                if not isinstance(cached_form_data_dict, dict):
                    logger.warning(
                        "get_chart_data: cached form_data is not a JSON object "
                        "for form_data_key=%s",
                        request.form_data_key,
                    )
                    return ChartError(
                        error="Cached form_data is not a valid JSON object.",
                        error_type="ParseError",
                    )

                # Build query context entirely from cached form_data
                return await _query_from_form_data(cached_form_data_dict, request, ctx)

        # Find the chart by identifier.
        # Eagerly load the dataset's metrics relationship so Excel export
        # (which may run after the request-scoped session is detached) can
        # access dataset.metrics without triggering a lazy load. See
        # apache/superset#39206 for the analogous database eager-load fix.
        from superset.connectors.sqla.models import SqlaTable
        from superset.models.dashboard import saved_chart_display_labels
        from superset.models.slice import Slice

        chart_query_options = [
            subqueryload(Slice.table).subqueryload(SqlaTable.metrics),
        ]

        # Guest-scoped by ChartFilter; guest_dashboard_id authorizes the data
        # query (None for non-guests).
        guest_dashboard_id: int | None = None
        with event_logger.log_context(action="mcp.get_chart_data.chart_lookup"):
            await ctx.debug("Looking up chart: identifier=%s" % (request.identifier,))
            if request.identifier is None:
                logger.warning("get_chart_data: called without a chart identifier")
                return ChartError(
                    error="Chart identifier is required",
                    error_type="ValidationError",
                )
            chart = find_chart_by_identifier(
                request.identifier, query_options=chart_query_options
            )
            if not chart:
                await ctx.warning(
                    "Chart not found: identifier=%s" % (request.identifier,)
                )
                logger.warning(
                    "get_chart_data: chart not found: identifier=%s", request.identifier
                )
                display_id = str(request.identifier)[:200]
                return ChartError(
                    error=(
                        f"No chart found with identifier: {display_id}."
                        " Use list_charts to get valid chart IDs."
                    ),
                    error_type="NotFound",
                )

            # Copy the values this function needs into plain locals while the
            # instance is freshly loaded and still attached.
            #
            # Reading them off the ORM object later is not safe: exiting an
            # event_logger.log_context() commits the session
            # (DBEventLogger.log -> db.session.commit), and a commit expires
            # every loaded attribute. If the instance is also detached before
            # the next read -- this tool is async and crosses many await
            # points -- that read raises DetachedInstanceError, which the
            # broad SQLAlchemyError handler below turns into a confusing
            # internal-session error instead of chart data. Plain locals are
            # immune to both expiry and detachment.
            chart_id = chart.id
            if permalink_state is not None and permalink_chart_id_value != chart_id:
                # Merging another chart's (or an unsaved session's) form_data
                # into this chart would describe a chart that does not exist.
                owner = (
                    f"chart {permalink_chart_id_value}"
                    if permalink_chart_id_value
                    else "an unsaved Explore session"
                )
                return ChartError(
                    error=(
                        f"The permalink belongs to {owner}, not chart {chart_id}. "
                        "Omit identifier to query the permalink."
                    ),
                    error_type="PermalinkChartMismatch",
                )
            chart_name = chart.slice_name
            chart_viz_type = chart.viz_type
            chart_datasource_id = chart.datasource_id
            chart_datasource_type = chart.datasource_type
            chart_params = chart.params
            chart_query_context = chart.query_context
            # Only saved charts on SQL datasets get labels; semantic views and
            # unsaved explore state keep the title-case fallback.
            datasource = getattr(chart, "datasource", None)
            display_labels = (
                saved_chart_display_labels(datasource, chart)
                if isinstance(datasource, SqlaTable)
                else {}
            )
            chart_facts = _ChartFacts(
                chart_id,
                chart_name,
                chart_viz_type,
                chart_datasource_id,
                chart_datasource_type,
            )

            guest_dashboard_id = guest_scope.guest_dashboard_id(chart)

        await ctx.info(
            "Chart found successfully: chart_id=%s, chart_name=%s, viz_type=%s"
            % (
                chart_id,
                chart_name,
                chart_viz_type,
            )
        )
        logger.info("Getting data for chart %s: %s", chart_id, chart_name)

        if (
            chart_datasource_type == "semantic_view"
            and not is_semantic_layers_enabled()
        ):
            return ChartError(
                error=SemanticLayersDisabledError.message,
                error_type="SemanticLayersDisabledError",
            )

        # Guests skip the RBAC check (authorize_query covers it) but keep the
        # existence check, so a deleted dataset or semantic view still returns
        # DatasetNotAccessible.
        check_access: bool = not guest_scope.is_guest_read()
        validation_result: DatasetValidationResult = (
            validate_chart_semantic_view(chart_datasource_id, check_access=check_access)
            if chart_datasource_type == DatasourceType.SEMANTIC_VIEW.value
            else validate_chart_dataset(chart_datasource_id, check_access=check_access)
        )
        if not validation_result.is_valid:
            await ctx.warning(
                "Chart found but dataset is not accessible: %s"
                % (validation_result.error,)
            )
            logger.warning(
                "get_chart_data: dataset not accessible for chart_id=%s: %s",
                chart_id,
                validation_result.error,
            )
            return ChartError(
                error=validation_result.error
                or "Chart's dataset is not accessible. Dataset may have been deleted.",
                error_type="DatasetNotAccessible",
            )
        # Log any warnings (e.g., virtual dataset warnings)
        for warning in validation_result.warnings:
            await ctx.warning("Dataset warning: %s" % (warning,))

        start_time = time.time()

        try:
            saved_form_data = utils_json.loads(chart_params) if chart_params else {}
        except (TypeError, ValueError) as exc:
            if not _is_expected_json_load_error(exc):
                raise
            saved_form_data = {}
        effective_form_data = (
            dict(saved_form_data) if isinstance(saved_form_data, dict) else {}
        )
        effective_form_data.setdefault("viz_type", chart_viz_type or "")

        # Track whether we're using unsaved state
        using_unsaved_state = False
        cached_form_data_dict = None
        # Explore form_data may point the query at another datasource.
        query_datasource_type = chart_datasource_type

        try:
            await ctx.report_progress(2, 4, "Preparing data query")
            from superset.charts.schemas import ChartDataQueryContextSchema
            from superset.commands.chart.data.get_data_command import ChartDataCommand

            # Guests always read the saved chart config: the cache isn't
            # dashboard-scoped and its payload could point the query at another
            # datasource.
            if permalink_state is not None:
                cached_form_data_dict = permalink_state
                using_unsaved_state = True
                await ctx.info("Using explore permalink form_data for data query")
            elif request.form_data_key and not guest_scope.is_guest_read():
                with event_logger.log_context(
                    action="mcp.get_chart_data.unsaved_state_override"
                ):
                    await ctx.info(
                        "Retrieving unsaved chart state from cache: form_data_key=%s"
                        % (request.form_data_key,)
                    )
                    if cached_form_data := get_cached_form_data(request.form_data_key):
                        try:
                            parsed_form_data = utils_json.loads(cached_form_data)
                            # Only use if it's actually a dict (not null, list, etc.)
                            if isinstance(parsed_form_data, dict):
                                cached_form_data_dict = parsed_form_data
                                using_unsaved_state = True
                                await ctx.info(
                                    "Using cached form_data from form_data_key "
                                    "for data query"
                                )
                            else:
                                await ctx.warning(
                                    "Cached form_data is not a JSON object. "
                                    "Falling back to saved chart configuration."
                                )
                        except (TypeError, ValueError) as exc:
                            if not _is_expected_json_load_error(exc):
                                raise
                            await ctx.warning(
                                "Failed to parse cached form_data. "
                                "Falling back to saved chart configuration."
                            )
                    else:
                        await ctx.warning(
                            "form_data_key provided but no cached data found. "
                            "The cache may have expired. Using saved chart "
                            "configuration. For /explore/p/<key>/ links, pass "
                            "the key as permalink_key."
                        )

            # Use the chart's saved query_context - this is the key!
            # The query_context contains all the information needed to reproduce
            # the chart's data exactly as shown in the visualization
            #
            # Without one, the fallback below builds a generic query from
            # form_data and skips the frontend's buildQuery logic, so the
            # numbers can diverge from the chart. That is surfaced in the
            # response's ``insights`` as well as via ctx.warning, which is an
            # MCP log notification and does not reach the client's tool result.
            query_context_accuracy_warning: str | None = None
            query_context_json = None
            if using_unsaved_state and cached_form_data_dict is not None:
                form_data = cached_form_data_dict
            else:
                try:
                    parsed_saved_form_data = (
                        utils_json.loads(chart_params) if chart_params else {}
                    )
                    form_data = (
                        parsed_saved_form_data
                        if isinstance(parsed_saved_form_data, dict)
                        else {}
                    )
                except (TypeError, ValueError):
                    form_data = {}

            if using_unsaved_state:
                # Cached state may query another dataset than the saved chart.
                display_labels = {}
                # JSON uses the local type; CSV and Excel read the chart snapshot.
                chart_viz_type = form_data.get("viz_type") or chart_viz_type
                chart_facts = chart_facts._replace(viz_type=chart_viz_type)
            else:
                form_data["viz_type"] = chart_viz_type or form_data.get("viz_type")
            query_datasource_id = chart_datasource_id
            query_datasource_type = chart_datasource_type

            # If using Explore form_data, we need to build query_context from it
            if using_unsaved_state and cached_form_data_dict is not None:
                cached_datasource_id, cached_datasource_type = (
                    resolve_form_data_datasource(cached_form_data_dict)
                )
                if not isinstance(cached_datasource_id, (int, str)):
                    return ChartError(
                        error=(
                            "Explore form_data does not contain datasource information."
                        ),
                        error_type="InvalidFormData",
                    )
                cached_form_data_dict = canonicalize_operation_form_data(
                    cached_form_data_dict,
                    datasource_id=cached_datasource_id,
                    datasource_type=cached_datasource_type,
                    chart_id=chart_id,
                )
                effective_form_data = cached_form_data_dict
                query_datasource_id = cached_datasource_id
                query_datasource_type = cached_datasource_type
                # row_limit may arrive as a str. The trailing fallback keeps a
                # falsy 0 resolving to ROW_LIMIT.
                row_limit = _coerce_row_limit(
                    request.limit
                    or cached_form_data_dict.get("row_limit")
                    or current_app.config["ROW_LIMIT"],
                    current_app.config["ROW_LIMIT"],
                )

                cached_form_data_dict = _non_paginated_request_form_data(
                    cached_form_data_dict, request, row_limit
                )
                effective_form_data = cached_form_data_dict
                query_context = build_query_context_from_form_data(
                    cached_form_data_dict,
                    chart=chart_facts,
                    extra_form_data=request.extra_form_data,
                    row_limit=row_limit,
                    order_desc=cached_form_data_dict.get("order_desc", True),
                    force=effective_force,
                    custom_cache_timeout=request.cache_timeout,
                )
                await ctx.debug(
                    "Built query_context from Explore form_data (unsaved state)"
                )
                # Explore (unsaved) form_data has no query_context of its own,
                # so this always goes through the same buildQuery-skipping
                # fallback as the no-saved-query_context case below.
                query_context_accuracy_warning = _unsaved_query_warning(request)
                await ctx.warning(query_context_accuracy_warning)
            elif chart_query_context:
                try:
                    query_context_json = utils_json.loads(chart_query_context)
                    query_datasource = query_context_json.get("datasource", {})
                    query_form_data = query_context_json.get("form_data")
                    if isinstance(query_form_data, dict):
                        effective_form_data = {**effective_form_data, **query_form_data}
                        effective_form_data.setdefault("viz_type", chart_viz_type or "")
                    query_datasource_id = query_datasource.get(
                        "id", chart_datasource_id
                    )
                    query_datasource_type = query_datasource.get(
                        "type", chart_datasource_type
                    )
                    await ctx.debug(
                        "Using chart's saved query_context for data retrieval"
                    )
                except (TypeError, ValueError) as exc:
                    if not _is_expected_json_load_error(exc):
                        raise
                    await ctx.warning("Failed to parse chart query_context.")

            if query_context_json is None and not using_unsaved_state:
                # Fallback: Chart has no saved query_context
                # This can happen with older charts that haven't been re-saved
                query_context_accuracy_warning = (
                    "Chart has no saved query_context. "
                    "Data may not match the chart visualization exactly. "
                    "Open and save the chart in Explore to enable full data "
                    "retrieval; saving it via an MCP tool does not store a "
                    "query_context."
                )
                await ctx.warning(query_context_accuracy_warning)
                # Try to construct from form_data as a fallback
                effective_form_data = canonicalize_operation_form_data(
                    effective_form_data,
                    datasource_id=chart_datasource_id,
                    datasource_type=chart_datasource_type,
                    chart_id=chart_id,
                )
                from superset.common.query_context_factory import QueryContextFactory

                factory = QueryContextFactory()
                # row_limit from chart_params may be a str; coerce for
                # apply_max_row_limit's int comparison.
                row_limit = _coerce_row_limit(
                    request.limit or effective_form_data.get("row_limit"),
                    current_app.config["ROW_LIMIT"],
                )

                # Handle different chart types that have different form_data
                # structures.  Chart types that exclusively use "metric"
                # (singular) with no groupby:
                #   big_number, big_number_total, pop_kpi
                # Chart types that use "metric" (singular) but may have
                # groupby-like fields (entity, series, columns):
                #   world_map, treemap_v2, sunburst_v2, gauge_chart
                # Bubble charts use x/y/size as separate metric fields.
                # Deck.gl charts (deck_arc, deck_scatter, etc.) use spatial
                # column configs (lat/lon, geohash, etc.) instead.
                viz_type = chart_viz_type or ""

                effective_form_data = _non_paginated_request_form_data(
                    effective_form_data, request, row_limit
                )
                fallback_queries = build_query_dicts_from_form_data(
                    effective_form_data,
                    chart_datasource_id,
                    chart_datasource_type,
                    chart=chart_facts,
                    extra_form_data=request.extra_form_data,
                    row_limit=row_limit,
                    order_desc=form_data.get("order_desc", True),
                )

                # Safety net: if we could not extract any metrics or
                # columns, return a clear error instead of the cryptic
                # "Empty query?" that comes from deeper in the stack.
                if all(
                    not query.get("metrics") and not query.get("columns")
                    for query in fallback_queries
                ):
                    await ctx.warning(
                        "Cannot construct fallback query for chart %s "
                        "(viz_type=%s): no metrics, columns, or groupby "
                        "could be extracted from form_data. "
                        "Re-save the chart to populate query_context."
                        % (chart_id, viz_type)
                    )
                    logger.warning(
                        "get_chart_data: cannot construct fallback query for "
                        "chart_id=%s (viz_type=%s): no metrics/columns found",
                        chart_id,
                        viz_type,
                    )
                    return ChartError(
                        error=(
                            f"Chart {chart_id} (type: {viz_type}) has no "
                            f"saved query_context and its form_data does "
                            f"not contain recognizable metrics or columns. "
                            f"Please open this chart in Superset and "
                            f"re-save it to generate a query_context."
                        ),
                        error_type="MissingQueryContext",
                    )

                query_context = factory.create(
                    datasource={
                        "id": chart_datasource_id,
                        "type": chart_datasource_type,
                    },
                    queries=fallback_queries,
                    form_data=effective_form_data,
                    force=effective_force,
                    custom_cache_timeout=request.cache_timeout,
                )
            elif query_context_json is not None:
                # Apply request overrides to the saved query_context
                query_context_json["force"] = effective_force
                if request.cache_timeout is not None:
                    query_context_json["custom_cache_timeout"] = request.cache_timeout

                # Ignore a non-positive limit so it can't emit LIMIT -1 downstream.
                if request.limit and request.limit > 0:
                    for query in query_context_json.get("queries", []):
                        query["row_limit"] = request.limit

                if request.extra_form_data:
                    for query in query_context_json.get("queries", []):
                        merge_extra_form_data_filters_into_query(
                            query,
                            request.extra_form_data,
                            query_context_json["datasource"]["id"],
                            query_context_json["datasource"]["type"],
                        )

                # Create QueryContext from the saved context using the schema
                # This is exactly how the API does it
                try:
                    query_context = ChartDataQueryContextSchema().load(
                        query_context_json
                    )
                except MarshmallowValidationError as ex:
                    # The schema's post_load builds the query context, and
                    # marshmallow re-raises a validation error from it, such
                    # as the date parser's, as a plain ValidationError.
                    logger.warning(
                        "Query context validation failed for chart %s: %s",
                        chart_id,
                        ex,
                    )
                    # marshmallow drops a provider's mark, so a semantic
                    # view's error gets the generic message.
                    return _query_context_validation_error(
                        ex,
                        provenance_unknown=_is_semantic_view(
                            (query_context_json.get("datasource") or {}).get("type")
                        ),
                    )

            await ctx.report_progress(3, 4, "Executing data query")
            await ctx.debug(
                "Query execution parameters: datasource_id=%s, datasource_type=%s, "
                "row_limit=%s, force_refresh=%s"
                % (
                    chart_datasource_id,
                    chart_datasource_type,
                    request.limit or 100,
                    request.force_refresh,
                )
            )

            # For an embedded guest, attach the dashboard context so
            # raise_for_access authorizes the data query.
            if guest_dashboard_id is not None:
                # Re-fetch rather than reusing the instance from the lookup:
                # the guest tamper guard (security_manager.query_context_modified)
                # follows query_context.slice_ into id, query_context and
                # params_dict, and the lookup's log context has since committed,
                # so that instance may be expired or detached. Snapshotted values
                # cannot stand in here -- the guard must read the stored chart
                # itself for the comparison to mean anything. Goes back through
                # the DAO so the guest's ChartFilter still applies.
                guest_chart = find_chart_by_identifier(chart_id)
                if guest_chart is None:
                    await ctx.warning(
                        "Chart no longer accessible: chart_id=%s" % (chart_id,)
                    )
                    logger.warning(
                        "get_chart_data: chart not accessible on re-fetch for "
                        "guest authorization: chart_id=%s",
                        chart_id,
                    )
                    return ChartError(
                        error="Chart is not accessible.",
                        error_type="NotFound",
                    )
                guest_scope.authorize_query(
                    query_context, guest_dashboard_id, guest_chart
                )

            _drop_rollup_levels(query_context)
            set_query_context_form_data(
                query_context,
                query_datasource_id,
                query_datasource_type,
            )

            if limit_dashboard_id is not None:
                query_context.limit_slice_id = chart_id
                query_context.limit_dashboard_id = limit_dashboard_id

            # Execute the query, asking for one row past each eligible limit.
            probes = _install_row_probes(query_context)
            with event_logger.log_context(action="mcp.get_chart_data.query_execution"):
                command = ChartDataCommand(query_context)
                command.validate()
                result = command.run()
            probes = _drop_chart_probe_rows(query_context, result, probes)

            if result_error := validate_query_result_envelope(
                result,
                none_as_empty=null_data_is_empty(effective_form_data.get("viz_type")),
                temporal_json_numbers=temporal_json_numbers(
                    effective_form_data.get("viz_type")
                ),
            ):
                return result_error
            if _normalizes_data_results(effective_form_data):
                result = normalize_chart_query_result(result, effective_form_data)
                if isinstance(result, ChartError):
                    return result
            if query_failure := query_result_failure(result):
                return query_failure
            if not _invalidate_refreshed_probe_caches(query_context, probes, result):
                await ctx.warning(_INCOMPLETE_REFRESH_WARNING)

            if rejected := rejected_requested_filter_columns(
                result, request.extra_form_data
            ):
                rejected_columns = ", ".join(rejected)
                await ctx.warning(
                    "Requested filters reference unknown dataset columns: %s"
                    % rejected_columns
                )
                return ChartError(
                    error=f"Unknown dataset column(s) in filters: {rejected_columns}",
                    error_type="ValidationError",
                )
            statuses = _request_evidence(request, result)
            if request.strict_filters and (
                refusal := strict_filter_error(statuses.filter_status)
            ):
                await ctx.warning("Strict filter check failed")
                return ChartError(error=refusal, error_type="FilterNotApplied")

            # Handle empty query results for certain chart types
            if not result or ("queries" not in result) or len(result["queries"]) == 0:
                await ctx.warning(
                    "Empty query results: chart_id=%s, chart_type=%s"
                    % (chart_id, chart_viz_type)
                )
                logger.warning(
                    "get_chart_data: empty query results for chart_id=%s, "
                    "chart_type=%s",
                    chart_id,
                    chart_viz_type,
                )
                return ChartError(
                    error=f"No query results returned for chart {chart_id}. "
                    f"This may occur with chart types like big_number.",
                    error_type="EmptyQuery",
                )

            # Extract data from result (we've already validated it exists above)
            query_result = result["queries"][0]
            data = query_result.get("data", [])
            raw_columns = query_result.get("colnames", [])
            data_plugin = _data_plugin(effective_form_data.get("viz_type"))
            if data_plugin is not None:
                data, rows_error = data_plugin.sanitize_data_rows(
                    data, effective_form_data
                )
                if rows_error is not None:
                    return rows_error

            await ctx.debug(
                "Query results received: row_count=%s, column_count=%s, "
                "has_cache_key=%s"
                % (
                    len(data),
                    len(raw_columns),
                    bool(query_result.get("cache_key")),
                )
            )

            # Check if we have data to work with
            if not (data_plugin and data_plugin.allows_empty_data_result) and not any(
                query.get("data") for query in result["queries"]
            ):
                await ctx.warning("No data in query results: chart_id=%s" % (chart_id,))
                logger.warning(
                    "get_chart_data: no data in query results for chart_id=%s",
                    chart_id,
                )
                return ChartError(
                    error=f"No data available for chart {chart_id}", error_type="NoData"
                )

            # Saved labels describe the chart's own dataset only.
            if (str(query_datasource_id), query_datasource_type) != (
                str(chart_datasource_id),
                chart_datasource_type,
            ):
                display_labels = {}
            # Create rich column metadata from a bounded cross-column sample.
            columns = _build_data_columns(
                data, raw_columns, query_result.get("coltypes", []), display_labels
            )

            # Cache status information using utility function
            cache_status = get_cache_status_from_result(
                query_result, force_refresh=request.force_refresh
            )

            # Generate insights and recommendations
            insights = []
            if query_context_accuracy_warning:
                insights.append(query_context_accuracy_warning)
            if len(data) > 100:
                insights.append(
                    "Large dataset - consider filtering for better performance"
                )
            if len(raw_columns) > 10:
                insights.append("Many columns available - focus on key metrics")

            # Add cache-specific insights
            if cache_status.cache_hit:
                if (
                    cache_status.cache_age_seconds
                    and cache_status.cache_age_seconds > 3600
                ):
                    hours_old = cache_status.cache_age_seconds // 3600
                    insights.append(
                        f"Data is from cache ({hours_old}h old) - "
                        "consider refreshing for latest data"
                    )
                else:
                    insights.append("Data served from cache for fast response")
            else:
                insights.append("Fresh data retrieved from database")

            recommended_visualizations = _recommend_visualizations(
                viz_type=chart_viz_type or "unknown",
                columns=columns,
                row_count=len(data),
            )

            # Performance metadata with cache awareness
            execution_time = int((time.time() - start_time) * 1000)
            performance_status = (
                "cache_hit" if cache_status.cache_hit else "fresh_query"
            )
            optimization_suggestions = []

            if not cache_status.cache_hit and execution_time > 5000:
                optimization_suggestions.append(
                    "Consider using cache for this slow query"
                )
            elif (
                cache_status.cache_hit
                and cache_status.cache_age_seconds
                and cache_status.cache_age_seconds > 86400
            ):
                optimization_suggestions.append("Cache is old - consider refreshing")

            performance = PerformanceMetadata(
                query_duration_ms=execution_time,
                cache_status=performance_status,
                optimization_suggestions=optimization_suggestions,
            )

            # Generate comprehensive summary with cache info
            cache_info = ""
            if cache_status.cache_hit:
                age_info = (
                    f" (cached {cache_status.cache_age_seconds // 60}m ago)"
                    if cache_status.cache_age_seconds
                    else " (cached)"
                )
                cache_info = age_info

            summary_parts = [
                f"Chart '{chart_name}' ({chart_viz_type})",
                f"Contains {len(data)} rows across {len(raw_columns)} columns"
                f"{cache_info}",
            ]

            if data and len(data) > 0:
                summary_parts.append(
                    f"Sample data includes: {', '.join(raw_columns[:3])}"
                )

            summary = ". ".join(summary_parts)

            # Handle different export formats
            if request.format == "csv":
                with event_logger.log_context(
                    action="mcp.get_chart_data.format_conversion"
                ):
                    return _with_query_post_processing(
                        _export_data_as_csv(
                            chart_facts,
                            data[: request.limit] if request.limit else data,
                            raw_columns,
                            cache_status,
                            performance,
                            query_context_accuracy_warning=query_context_accuracy_warning,
                        ),
                        query_context,
                        result["queries"],
                        request.limit,
                        probes,
                        statuses,
                    )
            elif request.format == "excel":
                with event_logger.log_context(
                    action="mcp.get_chart_data.format_conversion"
                ):
                    return _with_query_post_processing(
                        _export_data_as_excel(
                            chart_facts,
                            data[: request.limit] if request.limit else data,
                            raw_columns,
                            cache_status,
                            performance,
                            _temporal_result_columns(query_result),
                            query_context_accuracy_warning=query_context_accuracy_warning,
                        ),
                        query_context,
                        result["queries"],
                        request.limit,
                        probes,
                        statuses,
                    )

            await ctx.report_progress(4, 4, "Building response")

            # Calculate data quality metrics
            data_quality = format_data_quality(columns, len(data))
            data_completeness = data_quality["completeness"]

            await ctx.info(
                "Chart data retrieval completed successfully: chart_id=%s, "
                "rows_returned=%s, columns_returned=%s, execution_time_ms=%s, "
                "cache_hit=%s, data_completeness=%s"
                % (
                    chart_id,
                    len(data),
                    len(raw_columns),
                    execution_time,
                    cache_status.cache_hit,
                    round(data_completeness, 3),
                )
            )

            # Default JSON format
            returned_data = data[: request.limit] if request.limit else data
            response = ChartData(
                chart_id=chart_id,
                chart_name=chart_name or f"Chart {chart_id}",
                chart_type=chart_viz_type or "unknown",
                columns=columns,
                data=returned_data,
                query_results=_build_query_results(result["queries"], request.limit),
                headline=_big_number_headline(
                    form_data.get("viz_type") or chart_viz_type,
                    form_data,
                    result["queries"],
                    query_context,
                ),
                row_count=len(returned_data),
                total_rows=None,
                summary=summary,
                insights=insights,
                data_quality=data_quality,
                recommended_visualizations=recommended_visualizations,
                data_freshness=None,  # Add missing field
                performance=performance,
                cache_status=cache_status,
            )
            response._display_labels = display_labels
            return _with_query_post_processing(
                response,
                query_context,
                result["queries"],
                request.limit,
                probes,
                statuses,
            )

        except (OAuth2RedirectError, OAuth2Error):
            # OAuth errors subclass SupersetException and would otherwise be
            # swallowed by the generic handler below; re-raise so the
            # dedicated outer handlers return the OAuth redirect message
            # instead of a generic DataError.
            raise
        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as ex:
            return time_range_limit_error(ex)
        except _VALIDATION_ERRORS as ex:
            logger.warning(
                "Chart data validation failed for chart %s: %s", chart_id, ex
            )
            return _validation_error(
                ex, semantic=_is_semantic_view(query_datasource_type)
            )
        except SupersetSecurityException as ex:
            # The chart-data API answers 403; keep refusals out of DataError.
            logger.warning("Chart data access refused for chart %s", chart_id)
            return _access_denied_error(ex)
        except _TIME_RANGE_ERRORS as ex:
            logger.warning("Chart time range rejected for chart %s: %s", chart_id, ex)
            return _query_context_validation_error(ex)
        except (CommandException, SupersetException, ValueError) as data_error:
            # Same rule as the chart-data API: engine text for a signed-in
            # user, the generic message for an embedded guest.
            semantic = _is_semantic_view(query_datasource_type)
            await report_tool_error(
                ctx,
                "Error retrieving chart data",
                data_error,
                query=True,
                semantic=semantic,
                chart_id=chart_id,
            )
            return internal_error_response(
                ChartError,
                "Error retrieving chart data",
                data_error,
                log=False,
                query=True,
                semantic=semantic,
                error_type="DataError",
            )

    except OAuth2RedirectError as ex:
        await ctx.warning(
            "Chart data requires OAuth authentication: identifier=%s"
            % request.identifier
        )
        logger.info(
            "get_chart_data: OAuth authentication required for identifier=%s",
            request.identifier,
        )
        return ChartError(
            error=build_oauth2_redirect_message(ex),
            error_type="OAUTH2_REDIRECT",
        )
    except OAuth2Error:
        await ctx.error(
            "OAuth2 configuration error: identifier=%s" % request.identifier
        )
        logger.warning(
            "get_chart_data: OAuth2 configuration error for identifier=%s",
            request.identifier,
        )
        return ChartError(
            error=OAUTH2_CONFIG_ERROR_MESSAGE,
            error_type="OAUTH2_REDIRECT_ERROR",
        )
    except (
        SupersetException,
        CommandException,
        SQLAlchemyError,
    ) as e:
        await report_tool_error(
            ctx, "Failed to get chart data", e, identifier=request.identifier
        )
        return internal_error_response(
            ChartError,
            "Failed to get chart data",
            e,
            log=False,
            error_type="InternalError",
        )


async def _query_from_form_data(  # noqa: C901
    form_data: dict[str, Any],
    request: GetChartDataRequest,
    ctx: Context,
) -> ChartData | ChartError:
    """Query an unsaved chart from cached or permalink form_data."""
    from superset.commands.chart.data.get_data_command import ChartDataCommand

    state_source = "permalink_key" if request.permalink_key else "form_data_key"
    datasource_id, datasource_type = resolve_form_data_datasource(form_data)

    if not datasource_id:
        logger.warning(
            "get_chart_data: Explore form_data has no datasource information "
            "(source=%s)",
            state_source,
        )
        return ChartError(
            error="Explore form_data does not contain datasource information.",
            error_type="InvalidFormData",
        )

    form_data = canonicalize_operation_form_data(
        form_data,
        datasource_id=datasource_id,
        datasource_type=datasource_type,
    )

    # row_limit may arrive as a str. The trailing fallback keeps a falsy 0
    # resolving to ROW_LIMIT.
    row_limit = _coerce_row_limit(
        request.limit or form_data.get("row_limit") or current_app.config["ROW_LIMIT"],
        current_app.config["ROW_LIMIT"],
    )
    form_data = _non_paginated_request_form_data(form_data, request, row_limit)
    viz_type = form_data.get("viz_type", "unknown")
    effective_force = _compute_effective_force(request)
    # Explore form_data has no query_context of its own, so this path always
    # goes through the buildQuery-skipping fallback.
    query_context_accuracy_warning = _unsaved_query_warning(request)

    try:
        query_context = build_query_context_from_form_data(
            form_data,
            extra_form_data=request.extra_form_data,
            row_limit=row_limit,
            order_desc=form_data.get("order_desc", True),
            force=effective_force,
            custom_cache_timeout=request.cache_timeout,
        )
        await ctx.warning(query_context_accuracy_warning)

        await ctx.report_progress(3, 4, "Executing data query")
        _drop_rollup_levels(query_context)
        set_query_context_form_data(query_context, datasource_id, datasource_type)
        probes = _install_row_probes(query_context)
        with event_logger.log_context(action="mcp.get_chart_data.query_execution"):
            command = ChartDataCommand(query_context)
            command.validate()
            result = command.run()
        probes = _drop_chart_probe_rows(query_context, result, probes)

        if result_error := validate_query_result_envelope(
            result,
            none_as_empty=null_data_is_empty(viz_type),
            temporal_json_numbers=temporal_json_numbers(viz_type),
        ):
            return result_error
        if _normalizes_data_results(form_data):
            result = normalize_chart_query_result(result, form_data)
            if isinstance(result, ChartError):
                return result
        if query_failure := query_result_failure(result):
            return query_failure
        if not _invalidate_refreshed_probe_caches(query_context, probes, result):
            await ctx.warning(_INCOMPLETE_REFRESH_WARNING)

        if rejected := rejected_requested_filter_columns(
            result, request.extra_form_data
        ):
            rejected_columns = ", ".join(rejected)
            await ctx.warning(
                "Requested filters reference unknown dataset columns: %s"
                % rejected_columns
            )
            return ChartError(
                error=f"Unknown dataset column(s) in filters: {rejected_columns}",
                error_type="ValidationError",
            )
        statuses = _request_evidence(request, result)
        if request.strict_filters and (
            refusal := strict_filter_error(statuses.filter_status)
        ):
            await ctx.warning("Strict filter check failed")
            return ChartError(error=refusal, error_type="FilterNotApplied")

        if not result or "queries" not in result or len(result["queries"]) == 0:
            logger.warning(
                "get_chart_data: empty query results for unsaved chart (source=%s)",
                state_source,
            )
            return ChartError(
                error="No query results returned for unsaved chart.",
                error_type="EmptyQuery",
            )

        query_result = result["queries"][0]
        data = query_result.get("data", [])
        raw_columns = query_result.get("colnames", [])
        data_plugin = _data_plugin(viz_type)
        if data_plugin is not None:
            data, rows_error = data_plugin.sanitize_data_rows(data, form_data)
            if rows_error is not None:
                return rows_error

        if not (data_plugin and data_plugin.allows_empty_data_result) and not any(
            query.get("data") for query in result["queries"]
        ):
            logger.warning(
                "get_chart_data: no data for unsaved chart (source=%s)",
                state_source,
            )
            return ChartError(
                error="No data available for unsaved chart.",
                error_type="NoData",
            )

        columns = _build_data_columns(
            data, raw_columns, query_result.get("coltypes", [])
        )

        cache_status = get_cache_status_from_result(
            query_result, force_refresh=request.force_refresh
        )

        chart_name = form_data.get("slice_name", "Unsaved chart")
        summary = (
            f"Unsaved chart ({viz_type}). "
            f"Contains {len(data)} rows across {len(raw_columns)} columns."
        )

        limited_data = data[: request.limit] if request.limit else data
        performance = PerformanceMetadata(
            query_duration_ms=0,
            cache_status="fresh_query",
        )
        unsaved_chart = _ChartFacts(0, chart_name, viz_type)
        if request.format == "csv":
            return _with_query_post_processing(
                _export_data_as_csv(
                    unsaved_chart,
                    limited_data,
                    raw_columns,
                    cache_status,
                    performance,
                    query_context_accuracy_warning=query_context_accuracy_warning,
                ),
                query_context,
                result["queries"],
                request.limit,
                probes,
                statuses,
            )
        if request.format == "excel":
            return _with_query_post_processing(
                _export_data_as_excel(
                    unsaved_chart,
                    limited_data,
                    raw_columns,
                    cache_status,
                    performance,
                    _temporal_result_columns(query_result),
                    query_context_accuracy_warning=query_context_accuracy_warning,
                ),
                query_context,
                result["queries"],
                request.limit,
                probes,
                statuses,
            )

        await ctx.report_progress(4, 4, "Building response")
        response = ChartData(
            chart_id=0,
            chart_name=chart_name,
            chart_type=viz_type,
            columns=columns,
            data=limited_data,
            query_results=_build_query_results(result["queries"], request.limit),
            headline=_big_number_headline(
                viz_type, form_data, result["queries"], query_context
            ),
            row_count=len(limited_data),
            total_rows=None,
            summary=summary,
            insights=[
                query_context_accuracy_warning,
                "This is an unsaved chart queried from an Explore permalink."
                if request.permalink_key
                else "This is an unsaved chart queried from cached form_data.",
            ],
            data_quality=format_data_quality(columns, len(data)),
            recommended_visualizations=[],
            data_freshness=None,
            performance=performance,
            cache_status=cache_status,
        )
        return _with_query_post_processing(
            response, query_context, result["queries"], request.limit, probes, statuses
        )

    except (OAuth2RedirectError, OAuth2Error):
        # OAuth errors subclass SupersetException; re-raise so the caller's
        # outer OAuth handlers return the redirect instead of a generic
        # DataError.
        raise
    except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as ex:
        return time_range_limit_error(ex)
    except _VALIDATION_ERRORS as ex:
        logger.warning("Unsaved chart data validation failed: %s", ex)
        return _validation_error(ex, semantic=_is_semantic_view(datasource_type))
    except SupersetSecurityException as ex:
        logger.warning("Unsaved chart data access refused")
        return _access_denied_error(ex)
    except _TIME_RANGE_ERRORS as ex:
        logger.warning("Unsaved chart time range rejected: %s", ex)
        return _query_context_validation_error(ex)
    except (CommandException, SupersetException, ValueError) as e:
        return internal_error_response(
            ChartError,
            "Error querying unsaved chart data",
            e,
            query=True,
            semantic=_is_semantic_view(datasource_type),
            error_type="DataError",
        )


def _export_data_as_csv(
    chart: "_ChartFacts",
    data: list[dict[str, Any]],
    columns: list[str],
    cache_status: Any,
    performance: Any,
    *,
    query_context_accuracy_warning: str | None = None,
) -> "ChartData | ChartError":
    """Export chart data as CSV format."""
    import csv
    import io

    # Create CSV content
    output = io.StringIO()

    # An empty result still exports its header row (for example a Bullet
    # chart, whose empty result is valid).
    if columns:
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()

        # Write data rows
        for row in data:
            # Ensure all values are properly formatted for CSV
            csv_row = {}
            for col in columns:
                csv_row[col] = _export_scalar(row.get(col, ""))
            writer.writerow(csv_row)

    csv_content = output.getvalue()

    # Return as ChartData with CSV content in a special field
    from superset.mcp_service.chart.schemas import ChartData

    insights = [f"Data exported as CSV format ({len(csv_content)} characters)"]
    if query_context_accuracy_warning:
        insights.insert(0, query_context_accuracy_warning)

    response = ChartData(
        chart_id=chart.id,
        chart_name=chart.slice_name or f"Chart {chart.id}",
        chart_type=chart.viz_type or "unknown",
        columns=[],  # Column names are embedded in CSV content
        data=[],  # CSV content is in csv_data field
        row_count=len(data),
        total_rows=len(data),
        summary=f"CSV export of chart '{chart.slice_name}' with {len(data)} rows",
        insights=insights,
        data_quality={},
        recommended_visualizations=[],
        data_freshness=None,
        performance=performance,
        cache_status=cache_status,
        # Store CSV content in data field as string for the response
        csv_data=csv_content,
        format="csv",
    )
    return response


def _export_data_as_excel(
    chart: "_ChartFacts",
    data: list[dict[str, Any]],
    columns: list[str],
    cache_status: Any,
    performance: Any,
    temporal_columns: frozenset[str] = frozenset(),
    *,
    query_context_accuracy_warning: str | None = None,
) -> "ChartData | ChartError":
    """Export chart data as Excel format.

    ``temporal_columns`` names result columns whose canonical ISO text is
    written back as typed Excel date/time cells.
    """
    try:
        excel_b64 = _create_excel_with_openpyxl(chart, data, columns, temporal_columns)
        return _create_excel_chart_data(
            chart,
            data,
            excel_b64,
            performance,
            cache_status,
            query_context_accuracy_warning=query_context_accuracy_warning,
        )
    except ImportError:
        return _try_xlsxwriter_fallback(
            chart,
            data,
            columns,
            cache_status,
            performance,
            temporal_columns,
            query_context_accuracy_warning=query_context_accuracy_warning,
        )


def _create_excel_with_openpyxl(
    chart: "_ChartFacts",
    data: list[dict[str, Any]],
    columns: list[str],
    temporal_columns: frozenset[str] = frozenset(),
) -> str:
    """Create Excel file using openpyxl."""
    import base64
    import io

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = chart.slice_name[:31] if chart.slice_name else "Chart Data"

    # An empty result still exports its header row (for example a Bullet
    # chart, whose empty result is valid).
    if columns:
        _write_excel_headers(ws, columns)
        _write_excel_data(ws, data, columns, temporal_columns)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return base64.b64encode(output.read()).decode()


def _write_excel_headers(ws: Any, columns: list[str]) -> None:
    """Write headers to Excel worksheet."""
    for idx, col in enumerate(columns, 1):
        _set_openpyxl_cell(ws, 1, idx, col)


def _set_openpyxl_cell(ws: Any, row: int, column: int, value: Any) -> None:
    """
    Write one openpyxl cell, keeping a string as text.

    openpyxl stores a string that starts with ``=`` as a formula, so its text
    is lost: pandas reads the cell back as empty. Marking the cell as a string
    keeps the text as the query returned it.
    """
    cell = ws.cell(row=row, column=column, value=value)
    if isinstance(value, str):
        cell.data_type = "s"


def _export_scalar(value: Any) -> Any:
    """Project a validated result scalar to CSV/Excel writer-safe values."""
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    if type(value) is UUID:
        return UUID.__str__(value)
    if type(value) is list or type(value) is dict:
        return str(value)
    return value


_EXCEL_MIN_DATE = dt.date(1900, 1, 1)
_EXCEL_MIN_DATETIME = dt.datetime.combine(_EXCEL_MIN_DATE, dt.time.min)
# Leave room for XLSX writers' and readers' millisecond rounding so the final
# supported day or time cannot roll over past Excel's range.
_EXCEL_MAX_TIME = dt.time(23, 59, 59, 999000)
_EXCEL_MAX_DATETIME = dt.datetime.combine(dt.date.max, _EXCEL_MAX_TIME)
_EXCEL_EPOCH = dt.datetime(1970, 1, 1)


def _temporal_result_columns(query_result: Any) -> frozenset[str]:
    """Return the validated result columns whose generic type is temporal."""
    colnames = query_result.get("colnames") or []
    coltypes = query_result.get("coltypes") or []
    return frozenset(
        name
        for name, coltype in zip(colnames, coltypes, strict=False)
        if coltype == GenericDataType.TEMPORAL
    )


def _excel_temporal_value(value: Any) -> Any:
    """Project a canonical ISO temporal string back to an Excel-native value.

    Result validation canonicalizes temporal cells to ISO text for the JSON
    projection. Excel stores dates as typed serial values, so temporal columns
    are restored here. Excel cannot store offsets; like the Superset Excel
    export, aware values keep their wall-clock time and drop the offset.
    Plugins that read temporals as Chart Data numbers (for example Bullet)
    carry epoch milliseconds instead; those are restored as naive UTC
    datetimes. Unparseable text, and values outside Excel's 1900 date system
    (before 1900-01-01, or rounding past its final supported day or time), are
    written unchanged.
    """
    if type(value) is int or type(value) is float:
        return _excel_epoch_ms_value(value)
    if type(value) is not str:
        return value
    try:
        if len(value) == 10:
            day = dt.date.fromisoformat(value)
            return day if day >= _EXCEL_MIN_DATE else value
        if "T" not in value and " " not in value and ":" in value:
            at = dt.time.fromisoformat(value).replace(tzinfo=None)
            return at if at <= _EXCEL_MAX_TIME else value
        timestamp = pd.Timestamp(value)
    except (OverflowError, TypeError, ValueError):
        return value
    if timestamp is pd.NaT:
        return value
    if timestamp.tzinfo is not None:
        timestamp = timestamp.tz_localize(None)
    moment = timestamp.to_pydatetime(warn=False)
    if not _EXCEL_MIN_DATETIME <= moment <= _EXCEL_MAX_DATETIME:
        return value
    return moment


def _excel_epoch_ms_value(value: int | float) -> Any:
    """Restore an epoch-millisecond temporal cell as an Excel datetime."""
    if not math.isfinite(value):
        return value
    try:
        moment = _EXCEL_EPOCH + dt.timedelta(milliseconds=value)
    except OverflowError:
        return value
    if not _EXCEL_MIN_DATETIME <= moment <= _EXCEL_MAX_DATETIME:
        return value
    return moment


def _excel_scalar(value: Any, temporal: bool) -> Any:
    """Project one validated cell for an Excel writer."""
    projected = _export_scalar(value)
    return _excel_temporal_value(projected) if temporal else projected


def _write_excel_data(
    ws: Any,
    data: list[dict[str, Any]],
    columns: list[str],
    temporal_columns: frozenset[str] = frozenset(),
) -> None:
    """Write data to Excel worksheet."""
    for row_idx, row in enumerate(data, 2):
        for col_idx, col in enumerate(columns, 1):
            _set_openpyxl_cell(
                ws,
                row_idx,
                col_idx,
                _excel_scalar(row.get(col, ""), col in temporal_columns),
            )


def _try_xlsxwriter_fallback(
    chart: "_ChartFacts",
    data: list[dict[str, Any]],
    columns: list[str],
    cache_status: Any,
    performance: Any,
    temporal_columns: frozenset[str] = frozenset(),
    *,
    query_context_accuracy_warning: str | None = None,
) -> "ChartData | ChartError":
    """Try xlsxwriter as fallback for Excel export."""
    try:
        excel_b64 = _create_excel_with_xlsxwriter(
            chart, data, columns, temporal_columns
        )
        return _create_excel_chart_data_xlsxwriter(
            chart,
            data,
            excel_b64,
            performance,
            cache_status,
            query_context_accuracy_warning=query_context_accuracy_warning,
        )
    except ImportError:
        from superset.mcp_service.chart.schemas import ChartError

        logger.warning(
            "get_chart_data: Excel export failed for chart_id=%s — "
            "neither openpyxl nor xlsxwriter is installed",
            chart.id,
        )
        return ChartError(
            error="Excel export requires openpyxl or xlsxwriter package",
            error_type="ExportError",
        )


def _create_excel_with_xlsxwriter(
    chart: "_ChartFacts",
    data: list[dict[str, Any]],
    columns: list[str],
    temporal_columns: frozenset[str] = frozenset(),
) -> str:
    """Create Excel file using xlsxwriter."""
    import base64
    import io

    import xlsxwriter

    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {"in_memory": True})
    sheet_name = chart.slice_name[:31] if chart.slice_name else "Chart Data"
    worksheet = workbook.add_worksheet(sheet_name)

    # An empty result still exports its header row (for example a Bullet
    # chart, whose empty result is valid).
    if columns:
        # xlsxwriter writes unformatted serial numbers for temporal values, so
        # give each Python temporal type the date format openpyxl applies.
        temporal_formats = {
            dt.datetime: workbook.add_format({"num_format": "yyyy-mm-dd h:mm:ss"}),
            dt.date: workbook.add_format({"num_format": "yyyy-mm-dd"}),
            dt.time: workbook.add_format({"num_format": "h:mm:ss"}),
        }
        _write_xlsxwriter_data(
            worksheet, data, columns, temporal_columns, temporal_formats
        )

    workbook.close()
    output.seek(0)
    return base64.b64encode(output.read()).decode()


def _write_xlsxwriter_data(
    worksheet: Any,
    data: list[dict[str, Any]],
    columns: list[str],
    temporal_columns: frozenset[str] = frozenset(),
    temporal_formats: dict[type, Any] | None = None,
) -> None:
    """Write data to xlsxwriter worksheet."""
    # Write headers
    for idx, col in enumerate(columns):
        _write_xlsxwriter_cell(worksheet, 0, idx, col)

    # Write data
    for row_idx, row in enumerate(data):
        for col_idx, col in enumerate(columns):
            value = _excel_scalar(row.get(col, ""), col in temporal_columns)
            cell_format = (temporal_formats or {}).get(type(value))
            if cell_format is not None:
                worksheet.write_datetime(row_idx + 1, col_idx, value, cell_format)
            else:
                _write_xlsxwriter_cell(worksheet, row_idx + 1, col_idx, value)


def _write_xlsxwriter_cell(worksheet: Any, row: int, col: int, value: Any) -> None:
    """
    Write one xlsxwriter cell, keeping a non-empty string as text.

    ``write`` turns a string that starts with ``=``, or one wrapped in ``{=``
    and ``}``, into a formula, and a URL into a link. ``write_string`` stores
    the text as it is, as the openpyxl writer does. An empty string still goes
    through ``write``, which leaves the cell blank.
    """
    if isinstance(value, str) and value:
        worksheet.write_string(row, col, value)
    else:
        worksheet.write(row, col, value)


def _create_excel_chart_data(
    chart: "_ChartFacts",
    data: list[dict[str, Any]],
    excel_b64: str,
    performance: Any,
    cache_status: Any,
    *,
    query_context_accuracy_warning: str | None = None,
) -> "ChartData | ChartError":
    """Create ChartData response for Excel export (openpyxl)."""
    from superset.mcp_service.chart.schemas import ChartData

    chart_name = chart.slice_name or f"Chart {chart.id}"
    summary = f"Excel export of chart '{chart.slice_name}' with {len(data)} rows"

    insights = ["Data exported as Excel format (base64 encoded)"]
    if query_context_accuracy_warning:
        insights.insert(0, query_context_accuracy_warning)

    response = ChartData(
        chart_id=chart.id,
        chart_name=chart_name,
        chart_type=chart.viz_type or "unknown",
        columns=[],  # Column names are embedded in the Excel file
        data=[],
        row_count=len(data),
        total_rows=len(data),
        summary=summary,
        insights=insights,
        data_quality={},
        recommended_visualizations=[],
        data_freshness=None,
        performance=performance,
        cache_status=cache_status,
        excel_data=excel_b64,
        format="excel",
    )
    return response


def _create_excel_chart_data_xlsxwriter(
    chart: "_ChartFacts",
    data: list[dict[str, Any]],
    excel_b64: str,
    performance: Any,
    cache_status: Any,
    *,
    query_context_accuracy_warning: str | None = None,
) -> "ChartData | ChartError":
    """Create ChartData response for Excel export (xlsxwriter)."""
    from superset.mcp_service.chart.schemas import ChartData

    chart_name = chart.slice_name or f"Chart {chart.id}"
    summary = f"Excel export of chart '{chart.slice_name}' with {len(data)} rows"

    insights = ["Data exported as Excel format (base64 encoded, xlsxwriter)"]
    if query_context_accuracy_warning:
        insights.insert(0, query_context_accuracy_warning)

    response = ChartData(
        chart_id=chart.id,
        chart_name=chart_name,
        chart_type=chart.viz_type or "unknown",
        columns=[],  # Column names are embedded in the Excel file
        data=[],
        row_count=len(data),
        total_rows=len(data),
        summary=summary,
        insights=insights,
        data_quality={},
        recommended_visualizations=[],
        data_freshness=None,
        performance=performance,
        cache_status=cache_status,
        excel_data=excel_b64,
        format="excel",
    )
    return response


def _chart_data_internal_error() -> ChartError:
    """Build the static public fallback for unexpected chart-data failures."""
    return ChartError(
        error="An internal error occurred while retrieving chart data.",
        error_type="InternalError",
    )


def _log_chart_data_failure(message: str) -> None:
    """Write a fixed best-effort log record without exception formatting."""
    try:
        logger.exception(message, exc_info=False)
    except Exception:  # noqa: S110 - containment logging is best effort
        pass


async def execute_chart_data(
    request: GetChartDataRequest,
    ctx: Context,
    *,
    limit_dashboard_id: int | None = None,
) -> ChartData | ChartError:
    """Shared core behind get_chart_data.

    Undecorated entry point so other tools (e.g. get_dashboard_data) reuse the
    same query and guest-authorization path without re-entering the auth-wrapped
    tool. Contains and preflights one chart-data producer invocation, so callers
    receive a finalized response instead of an unbounded exception.
    """
    try:
        with limit_path("mcp"):
            response = await _get_chart_data(
                request, ctx, limit_dashboard_id=limit_dashboard_id
            )
        if isinstance(response, ChartData) and (
            ignored := _ignored_extra_form_data_keys(
                request.extra_form_data, response._query_time_offsets
            )
        ):
            response.ignored_extra_form_data_keys = ignored
            response.insights.append(
                f"Ignored extra_form_data keys: {', '.join(ignored)}. To filter, "
                "use filters or time_range."
            )
    except Exception:
        _log_chart_data_failure("Unhandled exception while retrieving chart data")
        response = _chart_data_internal_error()
    try:
        return finalize_chart_data_response(response)
    except Exception:
        _log_chart_data_failure("Unhandled exception while finalizing chart data")
        return _chart_data_internal_error()


@tool(
    tags=["data"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(
        title="Get chart data",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
async def get_chart_data(
    request: GetChartDataRequest, ctx: Context
) -> ChartData | ChartError:
    """Get chart data by ID, UUID, Explore cache key or permalink.

    Returns the actual data behind a chart for LLM analysis without image rendering.

    Supports:
    - Numeric ID or UUID lookup
    - Multiple formats: json, csv, excel
    - Cache control: use_cache, force_refresh, cache_timeout
    - Optional row limit override (respects chart's configured limits)
    - form_data_key: retrieves data using unsaved chart configuration from Explore
    - permalink_key: retrieves data using the state captured in an Explore permalink

    When form_data_key is provided, the tool uses the cached (unsaved) chart
    configuration to query data, allowing you to get data for what the user
    actually sees in the Explore view (not the saved version).

    Returns underlying data in requested format with cache status.

    For Big Number charts (big_number, big_number_total) the result also carries
    `headline`: the number the chart displays, computed from the full result
    (for big_number, by the chart's aggregation over the whole trend series).
    The data rows alone are not that number, so report `headline.value`; when it
    is null, `headline.reason` says why and the chart's value is unknown. The
    "Overall value" (raw) aggregation needs the chart's saved query context, so
    it has no headline with `form_data_key` or `permalink_key`.
    """
    return await execute_chart_data(request, ctx)
