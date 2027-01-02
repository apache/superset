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

"""MCP tool: get_table

Query a data source (built-in dataset or external semantic view) using
metric and dimension names, returning tabular results.
"""

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

from fastmcp import Context
from flask_babel import gettext as _
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations
from superset_core.semantic_layers.errors import SemanticQueryErrorCode
from superset_core.semantic_layers.types import Dimension
from superset_core.semantic_layers.view import SemanticView as SemanticViewABC

from superset.commands.chart.exceptions import ChartDataQueryFailedError
from superset.commands.exceptions import CommandException
from superset.common.tabular_query import (
    build_query_dict,
    execute_tabular_query,
    validate_query_names,
)
from superset.exceptions import OAuth2Error, OAuth2RedirectError, SupersetException
from superset.extensions import event_logger
from superset.mcp_service.chart.query_result import validate_query_result_envelope
from superset.mcp_service.chart.response_preflight import (
    bounded_exception_message,
    finalize_get_table_response,
)
from superset.mcp_service.chart.schemas import PerformanceMetadata
from superset.mcp_service.common.evidence_schemas import (
    FilterStatus,
    metric_definitions,
    MetricDefinition,
)
from superset.mcp_service.common.result_evidence import (
    capped_limit_warnings,
    describe_unapplied,
    drop_probe_row,
    exclusive_end_warning,
    filter_statuses,
    probe_limits,
    RequestedFilter,
    resolve_truncation,
    strict_filter_error,
    time_bounds_timezone,
    truncation_warning,
)
from superset.mcp_service.privacy import (
    DATA_MODEL_METADATA_ERROR_TYPE,
    requires_data_model_metadata_access,
    user_can_view_data_model_metadata,
)
from superset.mcp_service.semantic_layer.schemas import (
    GetTableFilter,
    GetTableRequest,
    GetTableResponse,
    SemanticLayerError,
)
from superset.mcp_service.utils.cache_utils import get_cache_status_from_result
from superset.mcp_service.utils.error_sanitization import sanitize_for_log
from superset.mcp_service.utils.oauth2_utils import build_oauth2_redirect_message
from superset.mcp_service.utils.response_utils import format_data_columns
from superset.mcp_service.utils.tool_errors import (
    contains_provider_fault,
    public_query_error,
)
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.semantic_layers.dimension_resolution import (
    grain_remedy,
    UnrelatedFieldsError,
)
from superset.semantic_layers.exceptions import (
    configuration_recovery_message,
    normalize_provider_request_errors,
    provider_code,
    SemanticLayerConfigurationError,
)
from superset.utils import json
from superset.utils.date_parser import is_no_time_range

if TYPE_CHECKING:
    from superset.semantic_layers.models import SemanticView
from superset.time_range_limits.policy import (
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
)
from superset.time_range_limits.telemetry import limit_path

logger = logging.getLogger(__name__)

# A refusal echoes the caller's grain; keep an oversized value out of the reply.
_MAX_GRAIN_ECHO: int = 32

# Range filters compare raw values whatever grain they carry, so a grain on
# them is ambiguous (whole bucket or raw instant?) and is refused up front.
# TEMPORAL_RANGE becomes >= and < leaves, so it is a range too.
_RANGE_OPERATORS: frozenset[str] = frozenset({">", ">=", "<", "<=", "TEMPORAL_RANGE"})


@dataclass
class _ResolvedDatasource:
    """Metadata needed to validate and query a resolved data source."""

    display_name: str
    time_col: str | None
    valid_columns: set[str]
    valid_metrics: set[str]
    warnings: list[str] = field(default_factory=list)
    view: "SemanticView | None" = None
    grain_column: str | None = None
    valid_grains: dict[str, dict[str, str]] | None = None
    temporal_columns: set[str] = field(default_factory=set)
    # Source metric objects, to report each requested metric's definition.
    metrics: list[Any] = field(default_factory=list)


def _time_column_error(
    time_col: str, valid_columns: set[str], display_name: str, kind: str
) -> str:
    if time_col in valid_columns:
        return (
            f"time_column '{time_col}' on {kind} '{display_name}' is "
            "not marked as a temporal column."
        )
    return f"Unknown time_column: '{time_col}' on {kind} '{display_name}'."


def _resolve_builtin_dataset(
    request: GetTableRequest,
) -> _ResolvedDatasource | SemanticLayerError:
    """Resolve metadata for a built-in dataset."""
    from sqlalchemy.orm import subqueryload

    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.dataset import DatasetDAO

    dataset_id = request.dataset_id
    assert dataset_id is not None
    unsupported: list[str] = []
    if request.time_grain:
        unsupported.append("time_grain")
    if request.dimension_grains:
        unsupported.append("dimension_grains")
    if any("grain" in item.model_fields_set for item in request.filters):
        unsupported.append("filters.grain")
    if unsupported:
        return SemanticLayerError.create(
            error=(
                f"{', '.join(unsupported)} applies to semantic views only, "
                "not built-in datasets."
            ),
            error_type="ValidationError",
        )

    with event_logger.log_context(action="mcp.get_table.resolve_dataset"):
        dataset = DatasetDAO.find_by_id(
            dataset_id,
            query_options=[
                subqueryload(SqlaTable.columns),
                subqueryload(SqlaTable.metrics),
            ],
        )
    if dataset is None:
        return SemanticLayerError.create(
            error=f"No dataset found with id: {dataset_id}.",
            error_type="NotFound",
        )

    display_name = dataset.table_name
    valid_columns = {c.column_name for c in dataset.columns}
    valid_dttm_columns = {c.column_name for c in dataset.columns if c.is_dttm}
    valid_metrics = {m.metric_name for m in dataset.metrics}

    time_col = request.time_column
    if time_col is None and request.time_range:
        time_col = getattr(dataset, "main_dttm_col", None)
        if not time_col:
            return SemanticLayerError.create(
                error=(
                    "A time range (time_range or start_date/end_date) was "
                    "provided but no temporal column is configured. Set "
                    "time_column explicitly."
                ),
                error_type="ValidationError",
            )
    if time_col is not None and time_col not in valid_dttm_columns:
        return SemanticLayerError.create(
            error=_time_column_error(time_col, valid_columns, display_name, "dataset"),
            error_type="ValidationError",
        )

    return _ResolvedDatasource(
        display_name,
        time_col,
        valid_columns,
        valid_metrics,
        temporal_columns=valid_dttm_columns,
        metrics=list(dataset.metrics or []),
    )


def _grains_by_column(dimensions: Iterable[Dimension]) -> dict[str, dict[str, str]]:
    """Index explicit grain support on each stable catalog member."""
    return {
        dimension.name: {grain.representation: grain.name for grain in dimension.grains}
        for dimension in dimensions
    }


@normalize_provider_request_errors()
def _resolve_external_view(
    request: GetTableRequest,
) -> _ResolvedDatasource | SemanticLayerError:
    """Resolve metadata for an external semantic view."""
    from superset.daos.semantic_layer import SemanticViewDAO
    from superset.exceptions import SupersetSecurityException

    view_id = request.view_id
    assert view_id is not None

    with event_logger.log_context(action="mcp.get_table.resolve_view"):
        view = SemanticViewDAO.find_by_id(view_id)
    if view is None:
        return SemanticLayerError.create(
            error=f"No semantic view found with id: {view_id}.",
            error_type="NotFound",
        )
    try:
        view.raise_for_access()
    except SupersetSecurityException as ex:
        return SemanticLayerError.create(
            error=bounded_exception_message(ex),
            error_type="AccessDenied",
        )

    try:
        implementation: SemanticViewABC = view.implementation
    except json.JSONDecodeError:
        return SemanticLayerError.create(
            error="The semantic view configuration is invalid.",
            error_type="ConfigurationError",
        )
    try:
        with provider_code():
            implementation.validate_selection_version(
                request.semantic_selection_version
            )
    except ValueError:
        return SemanticLayerError.create(
            error=_(
                "Saved semantic selections use a different identity format. "
                "Reset the chart selections, explicitly reselect its metrics "
                "and dimensions, and save the chart. Display titles cannot be "
                "automatically mapped to member IDs."
            ),
            error_type="ValidationError",
            error_code=SemanticQueryErrorCode.INVALID_QUERY.value,
        )

    return _resolve_external_view_metadata(request, view)


def _incompatible_dimensions_error(
    incompatible: list[str], metrics: list[str], display_name: str
) -> SemanticLayerError:
    """Name the dimensions the selected metrics can't reach, and the remedy."""
    return SemanticLayerError.create(
        error=(
            f"Dimension(s) {incompatible} are not compatible with the selected "
            f"metric(s) {sorted(metrics)} "
            f"for view '{display_name}'. "
            "Call get_compatible_dimensions for the valid combinations."
        ),
        error_type="ValidationError",
        # The code the query path reports for the same refusal.
        error_code=UnrelatedFieldsError.code,
    )


def _validate_time_grain(
    request: GetTableRequest,
    grain_column: str,
    column_grains: dict[str, str],
    *,
    reachable: bool,
    display_name: str,
) -> SemanticLayerError | None:
    """Check ``time_grain`` against the selected metrics' support for its column.

    Explicit buckets use the same selected-metric support as the mapper.
    """
    if not reachable and request.metrics:
        # The selected metrics exclude the column: the grain is not the problem.
        return _incompatible_dimensions_error(
            [grain_column], request.metrics, display_name
        )
    if request.time_grain in column_grains:
        return None
    choices: str = ", ".join(
        f"{duration} ({name})" for duration, name in sorted(column_grains.items())
    )
    return SemanticLayerError.create(
        error="Unsupported time_grain "
        f"'{(request.time_grain or '')[:_MAX_GRAIN_ECHO]}' on view "
        f"'{display_name}', column '{grain_column}'. "
        f"Queryable grains: {choices or 'none'}.",
        error_type="ValidationError",
        error_code=SemanticQueryErrorCode.INVALID_QUERY.value,
    )


def _validate_explicit_grains(
    request: GetTableRequest,
    catalog: dict[str, Dimension],
    valid_columns: set[str],
    display_name: str,
) -> SemanticLayerError | None:
    """Validate explicit grouping and filter operands against metric support."""
    explicit: list[tuple[str, str | None]] = list(request.dimension_grains.items())
    if set(request.dimension_grains) - set(request.dimensions):
        return SemanticLayerError.create(
            error="dimension_grains requires selected dimensions.",
            error_type="ValidationError",
        )
    for item in request.filters:
        if item.grain is not None and item.op.strip().upper() in _RANGE_OPERATORS:
            return SemanticLayerError.create(
                error=(
                    f"A grain can't be combined with the '{item.op.strip()}' "
                    f"filter on '{item.col}': range filters compare raw values. "
                    "Remove the grain, or select whole buckets with bucket-aligned "
                    "bounds (for example >= 2024-03-01 and < 2024-04-01 for March) "
                    "or with == / IN and the grain."
                ),
                error_type="QueryValidationError",
                error_code=SemanticQueryErrorCode.INVALID_QUERY.value,
            )
    explicit.extend(
        (item.col, item.grain)
        for item in request.filters
        if "grain" in item.model_fields_set
    )
    name: str
    grain: str | None
    for name, grain in explicit:
        dimension: Dimension | None = catalog.get(name)
        if dimension is None or (
            not dimension.allows_default_grain
            if grain is None
            else grain not in {value.representation for value in dimension.grains}
        ):
            if dimension is None and name in valid_columns:
                # The view has the field; the selected metrics exclude it. The
                # grain is not the problem, so report the field.
                return _incompatible_dimensions_error(
                    [name], request.metrics, display_name
                )
            if dimension is None:
                return SemanticLayerError.create(
                    error=f"Unsupported grain selection for '{name}'.",
                    error_type="ValidationError",
                    error_code=SemanticQueryErrorCode.INVALID_QUERY.value,
                )
            # Say what to ask for instead, in the values the request accepts.
            problem: str = (
                f"'{name}' needs a grain with the selected metrics."
                if grain is None
                else f"Unsupported grain '{grain[:_MAX_GRAIN_ECHO]}' for '{name}'."
            )
            remedy: str = grain_remedy(dimension, grain_requested=grain is not None)
            return SemanticLayerError.create(
                error=f"{problem} {remedy}",
                error_type="ValidationError",
                error_code=SemanticQueryErrorCode.INVALID_QUERY.value,
            )
    return None


def _time_range_error(
    problem: str, error_code: str = SemanticQueryErrorCode.INVALID_QUERY.value
) -> SemanticLayerError:
    return SemanticLayerError.create(
        error=f"A time range (time_range or start_date/end_date) was {problem}",
        error_type="ValidationError",
        error_code=error_code,
    )


def _time_range_candidates(
    request: GetTableRequest,
    view: "SemanticView",
    catalog: dict[str, Dimension],
) -> set[str]:
    """Names of the dimensions the time range could be placed on.

    The query mapper narrows support by the grouped dimensions as well as the
    metrics, so a date they rule out is not a candidate either.
    """
    if not request.dimensions:
        return set(catalog)
    return {
        dimension.name
        for dimension in view.get_compatible_dimension_metadata(
            request.metrics, request.dimensions, request.dimension_grains
        )
    }


def _default_time_column(
    view: "SemanticView",
    temporal: set[str],
    supported: set[str],
    selected: set[str],
    metrics: list[str],
    display_name: str,
) -> str | SemanticLayerError:
    """Choose the dimension a time range applies to when none was named.

    A single selected temporal dimension comes first, as it does for
    time_grain. Then the view's declared default, then the only temporal
    dimension the selected metrics and dimensions can reach (``supported``).
    Anything else is refused, so a range is never placed on a dimension the
    metrics are not measured by.
    """
    if not temporal:
        return _time_range_error(
            f"provided but view '{display_name}' has no temporal dimension. "
            "Omit the time range."
        )
    reachable: list[str] = sorted(temporal & supported)
    grouped: list[str] = sorted(temporal & selected)
    if len(grouped) == 1 and grouped[0] in reachable:
        return grouped[0]
    if len(grouped) == 1:
        return _incompatible_dimensions_error(grouped, metrics, display_name)
    selection: str = f"metric(s) {sorted(metrics)}" + (
        f" and dimension(s) {sorted(selected)}" if selected else ""
    )
    declared: str | None = view.main_dttm_col
    if declared is not None and declared in reachable:
        return declared
    if len(reachable) == 1:
        return reachable[0]
    if not reachable:
        return _time_range_error(
            f"provided, but no temporal dimension on view '{display_name}' "
            f"can be reached from the selected {selection}. "
            "Remove the time range, or call get_compatible_dimensions for "
            "the valid combinations.",
            # The code the query path reports for the same refusal.
            error_code=UnrelatedFieldsError.code,
        )
    choices: str = ", ".join(f"'{name}'" for name in reachable)
    return _time_range_error(
        f"provided, but view '{display_name}' has more than one temporal "
        f"dimension for the selected {selection}: {choices}. Set time_column "
        "to the one the range applies to."
    )


def _resolve_external_view_metadata(
    request: GetTableRequest, view: "SemanticView"
) -> _ResolvedDatasource | SemanticLayerError:
    """Validate query fields on an accessible view with current selections."""
    display_name: str = view.name
    valid_columns: set[str] = {c.column_name for c in view.columns}
    valid_dttm_columns: set[str] = {c.column_name for c in view.columns if c.is_dttm}
    valid_metrics: set[str] = {m.metric_name for m in view.metrics}

    warnings: list[str] = []
    time_col: str | None = request.time_column
    if time_col is not None and time_col not in valid_dttm_columns:
        return SemanticLayerError.create(
            error=_time_column_error(time_col, valid_columns, display_name, "view"),
            error_type="ValidationError",
        )

    support: set[Dimension] = view.get_compatible_dimension_metadata(
        request.metrics, []
    )
    valid_grains: dict[str, dict[str, str]] = _grains_by_column(support)
    catalog: dict[str, Dimension] = {dimension.name: dimension for dimension in support}
    error: SemanticLayerError | None = _validate_explicit_grains(
        request, catalog, valid_columns, display_name
    )
    if error is not None:
        return error
    grain_column: str | None = request.time_column
    if request.time_grain:
        selected: list[str] = sorted(set(request.dimensions) & valid_dttm_columns)
        if grain_column is None:
            if len(selected) != 1:
                return SemanticLayerError.create(
                    error=f"time_grain on view '{display_name}' requires one temporal "
                    f"dimension; selected: {selected}. Set time_column explicitly.",
                    error_type="ValidationError",
                )
            grain_column = selected[0]
        if (
            grain_column in request.dimension_grains
            and request.dimension_grains[grain_column] != request.time_grain
        ):
            return SemanticLayerError.create(
                error="time_grain conflicts with dimension_grains.",
                error_type="ValidationError",
            )
        error = _validate_time_grain(
            request,
            grain_column,
            valid_grains.get(grain_column, {}),
            reachable=grain_column in catalog,
            display_name=display_name,
        )
        if error is not None:
            return error
        # time_column controls both filtering and the grain axis in the mapper.
        time_col = grain_column
    # "No filter" restricts nothing, so it needs no time dimension.
    if (
        request.time_column is None
        and request.time_range
        and not is_no_time_range(request.time_range)
        # Unknown names (metrics, dimensions, filters, order_by) are reported
        # by _run_get_table_query, with their "Did you mean" hints.
        and not _validate_request_names(request, valid_columns, valid_metrics)
    ):
        default_or_error: str | SemanticLayerError = time_col or (
            _default_time_column(
                view,
                valid_dttm_columns,
                _time_range_candidates(request, view, catalog),
                set(request.dimensions),
                request.metrics,
                display_name,
            )
        )
        if isinstance(default_or_error, SemanticLayerError):
            return default_or_error
        time_col = default_or_error
        warnings.append(
            f"time_range was applied to '{time_col}'. Set time_column to "
            "filter on a different temporal dimension."
        )

    return _ResolvedDatasource(
        display_name,
        time_col,
        valid_columns,
        valid_metrics,
        warnings,
        view=view,
        grain_column=grain_column,
        valid_grains=valid_grains,
        temporal_columns=valid_dttm_columns,
        metrics=list(view.metrics or []),
    )


_NO_METRICS_HINT = (
    "This data source has no metrics defined. Use list_metrics to "
    "discover data sources that expose metrics."
)


def _validate_request_names(
    request: GetTableRequest,
    valid_columns: set[str],
    valid_metrics: set[str],
    valid_grains: dict[str, dict[str, str]] | None = None,
) -> list[str]:
    """Validate requested dimensions, metrics, filters, and order_by names."""
    errors: list[str] = validate_query_names(
        valid_metrics,
        valid_columns,
        metrics=request.metrics,
        dimensions=request.dimensions,
        filters=[{"col": f.col} for f in request.filters],
        order_names=request.order_by,
        metrics_empty_hint=_NO_METRICS_HINT,
        # get_table also serves semantic views, which get_dataset_info
        # cannot resolve.
        metrics_full_list_hint="call list_metrics for the full list",
    )
    base: str
    separator: str
    suffix: str
    for dimension in request.dimensions:
        base, separator, suffix = dimension.rpartition("__")
        if dimension not in valid_columns and base in valid_columns:
            for duration, name in (valid_grains or {}).get(base, {}).items():
                if suffix.casefold() == name.casefold():
                    errors.append(
                        f"For '{dimension}', request dimension '{base}' and pass "
                        f"time_grain='{duration}' instead."
                    )
    return errors


def _build_query_dict(
    request: GetTableRequest,
    time_col: str | None,
    grain_column: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Assemble the query dict for QueryContextFactory."""
    query: dict[str, Any] = build_query_dict(
        time_column=time_col,
        time_grain=request.time_grain,
        grain_column=grain_column,
        metrics=request.metrics,
        dimensions=request.dimensions,
        filters=[
            {
                "col": item.col,
                "op": item.op,
                "val": item.val,
                **({"grain": item.grain} if "grain" in item.model_fields_set else {}),
            }
            for item in request.filters
        ],
        time_range=request.time_range,
        semantic_selection_version=request.semantic_selection_version,
        limit=limit or request.row_limit,
        order=[(name, request.order_desc) for name in request.order_by],
        order_desc=request.order_desc,
        rewrite_one_sided_time_range=request.view_id is not None,
    )

    # Preserve explicit null separately from Explore's cleared BASE_AXIS grain.
    if request.dimension_grains:
        query.setdefault("extras", {})["dimension_grains"] = request.dimension_grains
    return query


def _is_temporal_result_column(
    column: str,
    temporal_columns: set[str],
    valid_grains: dict[str, dict[str, str]],
) -> bool:
    """Match temporal identities or a declared grain suffix on the same column."""
    if column in temporal_columns:
        return True
    base: str
    separator: str
    suffix: str
    base, separator, suffix = column.rpartition("__")
    if base not in temporal_columns or not suffix:
        return False
    return any(
        suffix.casefold() in (duration.casefold(), name.casefold())
        for duration, name in valid_grains.get(base, {}).items()
    )


@dataclass
class _Completeness:
    """Row, filter and metric evidence for one get_table result."""

    row_limit: int
    truncated: bool | None
    filter_status: list[FilterStatus] = field(default_factory=list)
    applied_filters: list[GetTableFilter] = field(default_factory=list)
    metric_definitions: list[MetricDefinition] = field(default_factory=list)


def _requested_filters(
    request: GetTableRequest, time_col: str | None
) -> list[RequestedFilter]:
    """The caller's filters, plus time_range as a TEMPORAL_RANGE on time_col."""
    requested = [
        RequestedFilter(item.col, item.op, item.val) for item in request.filters
    ]
    if request.time_range and time_col:
        requested.append(
            RequestedFilter(time_col, "TEMPORAL_RANGE", request.time_range)
        )
    return requested


def _build_response(
    request: GetTableRequest,
    is_builtin: bool,
    display_name: str,
    query_result: dict[str, Any],
    query_duration_ms: int,
    warnings: list[str],
    temporal_columns: set[str] | None = None,
    valid_grains: dict[str, dict[str, str]] | None = None,
    completeness: _Completeness | None = None,
) -> GetTableResponse:
    """Format the query result into a GetTableResponse."""
    query_warning: str | None = query_result.get("warning")
    if query_warning and query_warning not in warnings:
        warnings = [*warnings, query_warning]
    data = query_result.get("data", [])
    zone, naive = time_bounds_timezone(
        query_result.get("from_dttm"),
        query_result.get("to_dttm"),
        semantic_view=not is_builtin,
    )
    bounds: dict[str, Any] = {"timezone": zone, "naive_time_bounds": naive}
    evidence: dict[str, Any] = {}
    if completeness is not None:
        evidence = {
            "row_limit": completeness.row_limit,
            "truncated": completeness.truncated,
            "filter_status": completeness.filter_status,
            "applied_filters": completeness.applied_filters,
            "metric_definitions": completeness.metric_definitions,
        }
    raw_columns = query_result.get("colnames", [])
    coltypes = query_result.get("coltypes", [])
    cache_status = get_cache_status_from_result(
        query_result, force_refresh=request.force_refresh
    )
    # Semantic views return grain variants as <temporal dimension>__<grain>.
    result_temporal_columns: set[str] = {
        name
        for name in raw_columns
        if _is_temporal_result_column(
            name, temporal_columns or set(), valid_grains or {}
        )
    }
    columns_meta = format_data_columns(
        data, raw_columns, coltypes, temporal_columns=result_temporal_columns
    )

    if not data:
        return GetTableResponse(
            from_dttm=query_result.get("from_dttm"),
            to_dttm=query_result.get("to_dttm"),
            **bounds,
            columns=columns_meta,
            data=[],
            row_count=0,
            total_rows=0,
            **{**evidence, "truncated": False} if evidence else {},
            summary=f"'{display_name}': query returned no data.",
            source="builtin" if is_builtin else "external",
            dataset_id=request.dataset_id,
            dataset_name=display_name if is_builtin else None,
            view_id=request.view_id,
            view_name=display_name if not is_builtin else None,
            performance=PerformanceMetadata(
                query_duration_ms=query_duration_ms,
                cache_status="no_data",
            ),
            cache_status=cache_status,
            warnings=warnings,
        )

    cache_label = "cached" if cache_status and cache_status.cache_hit else "fresh"
    truncated = completeness.truncated if completeness is not None else None
    cut = {True: ", truncated", None: ", may be incomplete"}.get(truncated, "")
    summary = (
        f"'{display_name}': {len(data)} rows{cut}, "
        f"{len(raw_columns)} columns ({cache_label})."
    )

    return GetTableResponse(
        from_dttm=query_result.get("from_dttm"),
        to_dttm=query_result.get("to_dttm"),
        **bounds,
        columns=columns_meta,
        data=data,
        row_count=len(data),
        # The engine rowcount counts rows already cut at the limit.
        total_rows=len(data) if truncated is False else None,
        **evidence,
        summary=summary,
        source="builtin" if is_builtin else "external",
        dataset_id=request.dataset_id,
        dataset_name=display_name if is_builtin else None,
        view_id=request.view_id,
        view_name=display_name if not is_builtin else None,
        performance=PerformanceMetadata(
            query_duration_ms=query_duration_ms,
            cache_status=cache_label,
        ),
        cache_status=cache_status,
        warnings=warnings,
    )


def _completeness(
    request: GetTableRequest,
    resolved: _ResolvedDatasource,
    is_builtin: bool,
    query_result: dict[str, Any],
    more_rows_matched: bool,
    probe_limit: int,
) -> _Completeness:
    """Truncation and engine filter status of one executed get_table query."""
    row_limit = min(request.row_limit, probe_limit)
    statuses = filter_statuses(
        _requested_filters(request, resolved.time_col),
        [query_result],
        time_column=resolved.time_col,
        effective_time_column=resolved.time_col,
        column_report_suffices=not is_builtin,
    )
    truncated = resolve_truncation(
        more_rows_matched,
        probe_limit,
        row_limit,
        len(query_result.get("data") or []),
    )
    applied = list(request.filters)
    if request.time_range and resolved.time_col:
        applied.append(
            GetTableFilter(
                col=resolved.time_col, op="TEMPORAL_RANGE", val=request.time_range
            )
        )
    return _Completeness(
        row_limit,
        truncated,
        statuses,
        applied,
        metric_definitions(resolved.metrics, request.metrics),
    )


def _request_warnings(
    request: GetTableRequest, resolved: _ResolvedDatasource, row_limit: int
) -> list[str]:
    """Caveats known before the query runs: a capped limit, an excluded end."""
    warnings = list(resolved.warnings) + capped_limit_warnings(
        request.row_limit, row_limit
    )
    # A range derived from the inclusive end_date ends the day after it.
    if request.end_date is None and (
        end_warning := exclusive_end_warning(request.time_range)
    ):
        warnings.append(end_warning)
    return warnings


async def _run_get_table_query(
    request: GetTableRequest,
    ctx: Context,
    is_builtin: bool,
    datasource_id: int,
    datasource_type: str,
) -> GetTableResponse | SemanticLayerError:
    """Resolve, validate, execute, and format a get_table request."""
    await ctx.report_progress(1, 5, "Resolving data source")
    resolved = (
        _resolve_builtin_dataset(request)
        if is_builtin
        else _resolve_external_view(request)
    )
    if isinstance(resolved, SemanticLayerError):
        return resolved

    await ctx.report_progress(2, 5, "Validating metrics and dimensions")
    validation_errors = _validate_request_names(
        request, resolved.valid_columns, resolved.valid_metrics, resolved.valid_grains
    )
    if validation_errors:
        error_msg = "; ".join(validation_errors)
        await ctx.error("Validation failed: %s" % (error_msg,))
        return SemanticLayerError.create(
            error=error_msg,
            error_type="ValidationError",
        )

    required_dimensions: set[str] = (
        set(request.dimensions)
        | {query_filter.col for query_filter in request.filters}
        | (set(request.order_by) & resolved.valid_columns)
    ) - resolved.temporal_columns
    if (
        not is_builtin
        and resolved.view is not None
        and request.metrics
        and required_dimensions
    ):
        with normalize_provider_request_errors():
            compatible: set[str] = set(
                resolved.view.get_compatible_dimensions(request.metrics, [])
            )
        incompatible: list[str] = sorted(required_dimensions - compatible)
        if incompatible:
            return _incompatible_dimensions_error(
                incompatible, request.metrics, resolved.display_name
            )

    await ctx.report_progress(3, 5, "Building query")
    probe_limit, row_limit = probe_limits(request.row_limit)
    warnings: list[str] = _request_warnings(request, resolved, row_limit)
    query_dict = _build_query_dict(
        request, resolved.time_col, resolved.grain_column, limit=probe_limit
    )

    await ctx.debug("Query dict: %s" % (sorted(query_dict.keys()),))
    await ctx.report_progress(4, 5, "Executing query")
    start_time = time.time()

    with event_logger.log_context(action="mcp.get_table.execute"):
        result = execute_tabular_query(
            datasource_id,
            datasource_type,
            query_dict,
            use_cache=request.use_cache,
            force=request.force_refresh,
            time_range=request.time_range,
        )
    query_duration_ms = int((time.time() - start_time) * 1000)

    more_rows_matched = drop_probe_row(result, row_limit)
    if result_error := validate_query_result_envelope(result):
        if result_error.error_type == "InvalidQueryResult":
            logger.warning(
                "get_table query failed error_code=%s exc=%s",
                "INVALID_QUERY_RESULT",
                "InvalidQueryResult",
            )
            return SemanticLayerError.create(
                error=result_error.error,
                error_type="InvalidQueryResult",
                error_code="INVALID_QUERY_RESULT",
            )
        error: ChartDataQueryFailedError = ChartDataQueryFailedError(result_error.error)
        error_code, public_message, error_type = public_query_error(
            error, semantic=not is_builtin
        )
        logger.warning(
            "get_table query failed error_code=%s exc=%s",
            error_code,
            type(error).__name__,
        )
        if is_builtin:
            logger.debug(
                "get_table query detail: %s", sanitize_for_log(result_error.error)
            )
        else:
            logger.debug("get_table semantic query detail: %s", type(error).__name__)
        return SemanticLayerError.create(
            error=public_message,
            error_type=error_type,
            error_code=error_code,
        )

    await ctx.report_progress(5, 5, "Formatting results")
    query_result = result["queries"][0]
    completeness = _completeness(
        request, resolved, is_builtin, query_result, more_rows_matched, probe_limit
    )
    if request.strict_filters and (
        refusal := strict_filter_error(completeness.filter_status)
    ):
        await ctx.warning("Strict filter check failed")
        return SemanticLayerError.create(error=refusal, error_type="FilterNotApplied")
    warnings.extend(describe_unapplied(completeness.filter_status))
    if warning := truncation_warning(completeness.truncated, row_limit):
        warnings.append(warning)
    response = _build_response(
        request,
        is_builtin,
        resolved.display_name,
        query_result,
        query_duration_ms,
        warnings,
        resolved.temporal_columns,
        resolved.valid_grains,
        completeness,
    )
    await ctx.info(
        "get_table complete: rows=%d, columns=%d, duration=%dms"
        % (
            response.row_count,
            len(query_result.get("colnames", [])),
            query_duration_ms,
        )
    )
    return response


def _validate_datasource_selection(
    request: GetTableRequest,
) -> SemanticLayerError | None:
    """Validate that exactly one of dataset_id/view_id was provided."""
    if request.dataset_id is None and request.view_id is None:
        return SemanticLayerError.create(
            error=(
                "Provide either dataset_id (built-in dataset) or view_id "
                "(external semantic view). Both are in the list_metrics response."
            ),
            error_type="ValidationError",
        )
    if request.dataset_id is not None and request.view_id is not None:
        return SemanticLayerError.create(
            error="Provide only one of dataset_id or view_id, not both.",
            error_type="ValidationError",
        )
    return None


async def _get_table(  # noqa: C901
    request: GetTableRequest,
    ctx: Context,
) -> GetTableResponse | SemanticLayerError:
    """Query a data source using metrics and dimensions, returning tabular results.

    Works with both built-in datasets and external semantic views. The
    ``dataset_id`` or ``view_id`` comes from the ``list_metrics`` response.

    Semantic views accept dimension_grains for per-field buckets (null = native),
    and filters accept a grain with the same explicit-null/omitted distinction.
    The time_grain shortcut accepts an ISO duration or grain name, applied
    to time_column or the single selected temporal dimension. For example:
    {"view_id": 1, "metrics": ["revenue"], "dimensions": ["metric_time"],
     "time_grain": "P1M"}.

    For calendar dates pass start_date/end_date (both inclusive), not a
    time_range, whose end is excluded.

    When reporting results, state the returned from_dttm (inclusive) and
    to_dttm (exclusive) primary bounds rather than guessing dates from the
    relative expression. Additional filters can further constrain the range.

    Workflow:
    1. list_metrics -> discover metrics
    2. get_compatible_dimensions -> discover dimensions for the chosen metrics
    3. Explicitly select current member IDs from those discovery responses.
    4. get_table -> query with those IDs and, for a versioned external view,
       its semantic_selection_version from list_metrics. Never upgrade old
       saved title keys automatically, even if a title looks like an ID.

    Example (built-in):
    ```json
    {
        "dataset_id": 42,
        "metrics": ["revenue"],
        "dimensions": ["region", "product_category"],
        "time_range": "Last 30 days",
        "row_limit": 500
    }
    ```

    Example (versioned external view; use the discovered version and IDs):
    ```json
    {
        "view_id": 5,
        "metrics": ["Orders.bookings"],
        "dimensions": ["Orders.country"],
        "semantic_selection_version": "cube-member-id-v1",
        "row_limit": 100
    }
    ```
    """
    await ctx.info(
        "Starting get_table: dataset_id=%s, view_id=%s, metrics=%s, "
        "dimensions=%s, row_limit=%s"
        % (
            request.dataset_id,
            request.view_id,
            request.metrics,
            request.dimensions,
            request.row_limit,
        )
    )

    if request.view_id is not None and not is_semantic_layers_enabled():
        return SemanticLayerError.create(
            error=SemanticLayersDisabledError.message,
            error_type="SemanticLayersDisabledError",
        )

    if not user_can_view_data_model_metadata():
        return SemanticLayerError.create(
            error="You don't have permission to access dataset details for your role.",
            error_type=DATA_MODEL_METADATA_ERROR_TYPE,
        )

    selection_error = _validate_datasource_selection(request)
    if selection_error is not None:
        return selection_error

    is_builtin = request.dataset_id is not None
    datasource_type = "table" if is_builtin else "semantic_view"
    if is_builtin:
        assert request.dataset_id is not None
        datasource_id = request.dataset_id
    else:
        assert request.view_id is not None
        datasource_id = request.view_id

    try:
        return await _run_get_table_query(
            request, ctx, is_builtin, datasource_id, datasource_type
        )

    except OAuth2RedirectError as exc:
        redirect_msg = build_oauth2_redirect_message(exc)
        error_code: str = exc.error.error_type.value
        logger.warning(
            "get_table query failed error_code=%s exc=%s",
            error_code,
            type(exc).__name__,
        )
        await ctx.error("OAuth2 redirect required")
        return SemanticLayerError.create(
            error=redirect_msg,
            error_type="OAuth2Redirect",
            error_code=error_code,
        )

    except OAuth2Error as exc:
        error_code, error_text, _error_type = public_query_error(
            exc, semantic=not is_builtin
        )
        logger.warning(
            "get_table query failed error_code=%s exc=%s",
            error_code,
            type(exc).__name__,
        )
        logger.debug("get_table query detail: %s", sanitize_for_log(error_text))
        await ctx.error("OAuth2 error: %s" % error_code)
        return SemanticLayerError.create(
            error=f"OAuth2 authentication error: {error_text}",
            error_type="OAuth2Error",
            error_code=error_code,
        )

    except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as exc:
        await ctx.error("Time range limits rejected the query")
        return SemanticLayerError.create(
            error=exc.error.message,
            error_type=exc.error.error_type.value,
        )

    except SemanticLayerConfigurationError:
        return SemanticLayerError.create(
            error=configuration_recovery_message(),
            error_type="SemanticViewConfigurationError",
            error_code=SemanticQueryErrorCode.INVALID_QUERY.value,
        )
    except (CommandException, SupersetException, SQLAlchemyError) as exc:
        error_code, public_message, error_type = public_query_error(
            exc, semantic=not is_builtin
        )
        logger.warning(
            "get_table query failed error_code=%s exc=%s",
            error_code,
            type(exc).__name__,
        )
        if contains_provider_fault(exc):
            logger.debug("get_table provider failure: %s", type(exc).__name__)
        else:
            logger.debug(
                "get_table query detail: %s",
                sanitize_for_log(bounded_exception_message(exc)),
            )
        await ctx.error("Query failed: %s" % error_code)
        return SemanticLayerError.create(
            error=public_message,
            error_type=error_type,
            error_code=error_code,
        )


def _semantic_table_internal_error() -> SemanticLayerError:
    """Build the static public fallback for unexpected semantic-table failures."""
    return SemanticLayerError.create(
        error="An internal error occurred while querying the semantic table.",
        error_type="InternalError",
        error_code="GENERIC_BACKEND_ERROR",
    )


def _log_semantic_table_failure(message: str) -> None:
    """Write a fixed best-effort log record without exception formatting."""
    try:
        logger.exception(message, exc_info=False)
    except Exception:  # noqa: S110 - containment logging is best effort
        pass


async def _finalized_get_table(
    request: GetTableRequest,
    ctx: Context,
) -> GetTableResponse | SemanticLayerError:
    """Contain and preflight one semantic-table producer invocation."""
    try:
        with limit_path("mcp"):
            response = await _get_table(request, ctx)
    except Exception:
        _log_semantic_table_failure(
            "Unhandled exception while querying a semantic table"
        )
        response = _semantic_table_internal_error()
    try:
        return finalize_get_table_response(response)
    except Exception:
        _log_semantic_table_failure(
            "Unhandled exception while finalizing a semantic table response"
        )
        return _semantic_table_internal_error()


@tool(
    tags=["data", "semantic"],
    class_permission_name="Dataset",
    annotations=ToolAnnotations(
        title="Get table",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
@requires_data_model_metadata_access
async def get_table(
    request: GetTableRequest,
    ctx: Context,
) -> GetTableResponse | SemanticLayerError:
    """Query a data source and preflight every public response branch."""
    return await _finalized_get_table(request, ctx)
