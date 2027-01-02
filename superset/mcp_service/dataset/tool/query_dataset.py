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
MCP tool: query_dataset

Query a SQL dataset using its saved metrics, calculated columns and
dimensions without requiring a saved chart.
"""

import logging
import time
from collections.abc import Sequence
from typing import Any, cast, Literal

from fastmcp import Context
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import joinedload, subqueryload
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.chart.exceptions import (
    ChartDataQueryFailedError,
    TimeRangeAmbiguousError,
    TimeRangeParseFailError,
)
from superset.commands.exceptions import CommandException
from superset.common.tabular_query import (
    build_query_dict,
    execute_tabular_query,
    validate_query_names,
)
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    SupersetException,
)
from superset.extensions import event_logger
from superset.mcp_service.chart.query_result import (
    MAX_QUERY_RESULT_ROWS_PER_QUERY,
    validate_query_result_envelope,
)
from superset.mcp_service.chart.response_preflight import (
    finalize_query_dataset_response,
)
from superset.mcp_service.chart.schemas import DataColumn, PerformanceMetadata
from superset.mcp_service.chart.validation.dataset_validator import (
    is_temporal_filter_column,
    temporal_filter_storage_format,
)
from superset.mcp_service.common.temporal_filter_values import (
    invalid_temporal_filter_value,
)
from superset.mcp_service.dashboard_scope import (
    MCPDashboardScopeError,
    raise_for_unapplied_scope,
)
from superset.mcp_service.dataset.dataset_utils import (
    resolve_dataset,
    SQL_DATASET_SOURCE_GUIDANCE,
)
from superset.mcp_service.dataset.schemas import (
    DatasetError,
    FILTER_APPLIED,
    FILTER_REJECTED,
    FILTER_UNRESOLVED,
    QueryDatasetFilter,
    QueryDatasetFilterStatus,
    QueryDatasetRequest,
    QueryDatasetResponse,
)
from superset.mcp_service.middleware import _is_user_error_for_reporting
from superset.mcp_service.privacy import (
    DATA_MODEL_METADATA_ERROR_TYPE,
    requires_data_model_metadata_access,
    user_can_view_data_model_metadata,
)
from superset.mcp_service.semantic_layer.schemas import GetTableFilter
from superset.mcp_service.utils.cache_utils import get_cache_status_from_result
from superset.mcp_service.utils.oauth2_utils import build_oauth2_redirect_message
from superset.mcp_service.utils.response_utils import format_data_columns
from superset.mcp_service.utils.tool_errors import (
    invalid_input_detail,
    log_tool_exception,
    raised_by_host_validation,
    tool_error_message,
)
from superset.time_range_limits.policy import (
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
    UnparsableFilterRangeError,
)
from superset.time_range_limits.telemetry import limit_path
from superset.utils.core import apply_max_row_limit
from superset.utils.date_parser import is_no_time_range

logger = logging.getLogger(__name__)


_INVALID_QUERY_SUMMARY = (
    "The query request was rejected. Check that filter values match their column types"
)

_NO_SAVED_METRICS_HINT = (
    "This dataset has no saved metrics, and query_dataset accepts saved "
    "metric names only (not ad-hoc expressions). Use execute_sql for "
    "ad-hoc aggregates, or add a saved metric to the dataset."
)


_TEMPLATE_CONSUMED_REASON = (
    "consumed by the dataset's Jinja template; the engine does not report "
    "how the template used it"
)
_NOT_REPORTED_REASON = "the query engine did not report this filter as applied"


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _removed_template_filters(query_result: dict[str, Any]) -> list[str]:
    """Distinguish template reads from removal, failing closed for older caches."""
    removed = query_result.get("removed_filters")
    if removed is None:
        # Old query-cache entries cannot distinguish reads from removals.
        removed = query_result.get("applied_template_filters")
    return _string_list(removed)


_NON_DATETIME_TIME_COLUMN_REASON = (
    "the time column is not marked as a datetime column, so the engine compares "
    "the range bounds as the column's stored type and cannot confirm the rows "
    "were constrained"
)


def _time_range_status(
    column: str | None,
    query_result: dict[str, Any],
    datetime_columns: set[str],
) -> tuple[str, str | None]:
    """Status of the TEMPORAL_RANGE filter on the query's time column.

    The query context removes that filter and applies the range as the
    engine's primary time bounds instead, so it never appears in the engine's
    filter report. The engine also swaps a time column that is not a datetime
    column for the dataset's main datetime column (``get_sqla_query``); the
    tool normalizes that fallback before building the query and its statuses.
    The configured main column need not itself be marked as datetime.
    """
    if column is None:
        return FILTER_REJECTED, (
            "No effective time column is configured, so the engine does not "
            "apply the time range"
        )
    if column in _removed_template_filters(query_result):
        return FILTER_UNRESOLVED, _TEMPLATE_CONSUMED_REASON
    if column not in datetime_columns:
        # The bounds are rendered as datetime literals and compared with the
        # column's stored type (text sorts lexically), so a boundary row can
        # fall on the wrong side of the window.
        return FILTER_UNRESOLVED, _NON_DATETIME_TIME_COLUMN_REASON
    if query_result.get("from_dttm") is None and query_result.get("to_dttm") is None:
        return FILTER_UNRESOLVED, "the engine reported no time bounds for this range"
    return FILTER_APPLIED, None


def _filter_status(
    filters: Sequence[QueryDatasetFilter | GetTableFilter],
    query_result: dict[str, Any],
    *,
    time_column: str | None,
    effective_time_column: str | None,
    datetime_columns: set[str],
) -> list[QueryDatasetFilterStatus]:
    """Classify each requested filter from the engine's own filter report.

    The engine reports filter columns it put in the query (``applied_filters``),
    columns it dropped (``rejected_filters``) and columns a Jinja template
    removed from the outer query (``removed_filters``). Reading a value alone
    leaves its outer predicate intact. A removed column is not proof the rows
    were constrained, so it is unresolved, not applied. The time
    range on ``time_column`` is checked against the engine's time bounds.
    """
    applied = {
        entry["column"]
        for entry in query_result.get("applied_filters") or []
        if isinstance(entry, dict) and isinstance(entry.get("column"), str)
    }
    rejected = {
        entry["column"]: str(entry.get("reason") or "rejected")
        for entry in query_result.get("rejected_filters") or []
        if isinstance(entry, dict) and isinstance(entry.get("column"), str)
    }
    for column in _string_list(query_result.get("rejected_filter_columns")):
        rejected.setdefault(column, "not_in_datasource")
    template = set(_removed_template_filters(query_result))

    statuses = []
    for filter_ in filters:
        status, reason = FILTER_APPLIED, None
        if filter_.op == "TEMPORAL_RANGE" and filter_.col == time_column:
            # "No filter" is unbounded: there is no predicate to confirm.
            if not (isinstance(filter_.val, str) and is_no_time_range(filter_.val)):
                status, reason = _time_range_status(
                    effective_time_column, query_result, datetime_columns
                )
        elif filter_.col in rejected:
            status, reason = FILTER_REJECTED, rejected[filter_.col]
        elif filter_.col in template:
            status, reason = FILTER_UNRESOLVED, _TEMPLATE_CONSUMED_REASON
        elif filter_.col not in applied:
            status, reason = FILTER_UNRESOLVED, _NOT_REPORTED_REASON
        elif (
            filter_.op == "TEMPORAL_RANGE"
            and filter_.col not in datetime_columns
            and not (isinstance(filter_.val, str) and is_no_time_range(filter_.val))
        ):
            # Explicit ranges keep their own column instead of using the
            # primary time column's fallback or query-level bounds.
            status, reason = FILTER_UNRESOLVED, _NON_DATETIME_TIME_COLUMN_REASON
        statuses.append(
            QueryDatasetFilterStatus(
                col=filter_.col,
                op=filter_.op,
                status=cast(Literal["applied", "rejected", "unresolved"], status),
                reason=reason,
            )
        )
    return statuses


def _dttm_cols(dataset: Any) -> set[str]:
    """Datetime columns the engine accepts as a time column."""
    dttm_cols = getattr(dataset, "dttm_cols", None)
    if isinstance(dttm_cols, (list, tuple, set)):
        return set(dttm_cols)
    return {c.column_name for c in dataset.columns if c.is_dttm}


def _effective_time_column(column: str | None, dataset: Any) -> str | None:
    """Mirror get_sqla_query's fallback, even for an unmarked main column."""
    if column is not None and column not in _dttm_cols(dataset):
        return getattr(dataset, "main_dttm_col", None)
    return column


def _drop_probe_row(result: Any, row_limit: int) -> bool:
    """Trim rows past ``row_limit`` before validation; True if any came back.

    The probe row is never returned, so its content must not fail the result.
    """
    if type(result) is not dict:
        return False
    queries = dict.get(result, "queries")
    if type(queries) is not list or not queries or type(queries[0]) is not dict:
        return False
    rows = dict.get(queries[0], "data")
    if type(rows) is not list or len(rows) <= row_limit:
        return False
    dict.__setitem__(queries[0], "data", rows[:row_limit])
    return True


def _describe_unapplied(statuses: list[QueryDatasetFilterStatus]) -> list[str]:
    return [
        f"Filter {status.col} {status.op} was {status.status}: {status.reason}."
        for status in statuses
        if status.status != FILTER_APPLIED
    ]


def _is_client_query_failure(exc: Exception) -> bool:
    """Whether a command failure is the caller's query rather than a system fault.

    ``ChartDataCommand.run`` reports a statement the warehouse rejected (bad
    SQL, e.g. "window functions are not allowed in GROUP BY") as a bare
    ``ChartDataQueryFailedError``, which inherits status 500 and so is not a
    user error by ``_is_user_error_for_reporting``. Treat it as client-caused,
    matching the chart-data API's 400, unless it wraps a database error other
    than ``ProgrammingError`` (e.g. ``OperationalError`` while connecting),
    which stays at ``error``.
    """
    if _is_user_error_for_reporting(exc):
        return True
    if isinstance(exc, ChartDataQueryFailedError):
        cause = exc.__cause__
        return not isinstance(cause, SQLAlchemyError) or isinstance(
            cause, ProgrammingError
        )
    return False


async def _query_dataset(  # noqa: C901
    request: QueryDatasetRequest, ctx: Context
) -> QueryDatasetResponse | DatasetError:
    """Query SQL datasets only using saved metrics, dimensions and filters.

    For semantic views, use list_metrics for discovery and get_table for queries.

    Returns tabular data without requiring a saved chart. Use this when you want
    to compute saved metrics, group by dimensions, or apply filters directly
    against a SQL dataset's curated metrics and columns.

    Metrics must be saved metric names from get_dataset_info; ad-hoc
    expressions such as "SUM(col)" are not accepted. When the dataset has no
    saved metric for the aggregate you need, use execute_sql instead.

    When reporting results, state the returned from_dttm (inclusive) and
    to_dttm (exclusive) primary bounds rather than guessing dates from the
    relative expression. Additional filters can further constrain the range.

    Workflow:
    1. list_datasets -> find a dataset
    2. get_dataset_info -> discover available columns and metrics
    3. query_dataset -> query using metric names and column names
    """
    await ctx.info(
        "Starting dataset query: dataset_id=%s, metrics=%s, columns=%s, "
        "row_limit=%s"
        % (
            request.dataset_id,
            request.metrics,
            request.columns,
            request.row_limit,
        )
    )

    try:
        from superset.connectors.sqla.models import SqlaTable

        # ------------------------------------------------------------------
        # Step 1: Check data-model metadata access BEFORE the dataset lookup.
        # Doing this first prevents leaking dataset existence — restricted
        # users always receive DataModelMetadataRestricted, never NotFound.
        # The decorator hides this tool from search; this check enforces
        # direct calls that bypass tool discovery.
        # ------------------------------------------------------------------
        if not user_can_view_data_model_metadata():
            await ctx.warning("Dataset metadata access blocked by privacy controls")
            return DatasetError.create(
                error=(
                    "You don't have permission to access dataset details for your role."
                ),
                error_type=DATA_MODEL_METADATA_ERROR_TYPE,
            )

        # ------------------------------------------------------------------
        # Step 2: Resolve dataset
        # ------------------------------------------------------------------
        await ctx.report_progress(1, 5, "Looking up dataset")
        eager_options = [
            subqueryload(SqlaTable.columns),
            subqueryload(SqlaTable.metrics),
            joinedload(SqlaTable.database),
        ]

        with event_logger.log_context(action="mcp.query_dataset.lookup"):
            dataset = resolve_dataset(request.dataset_id, eager_options)

        if dataset is None:
            await ctx.error("Dataset not found: identifier=%s" % (request.dataset_id,))
            return DatasetError.create(
                error=(
                    f"No dataset found with identifier: {request.dataset_id}."
                    " Use list_datasets to get valid dataset IDs."
                    f" {SQL_DATASET_SOURCE_GUIDANCE}"
                ),
                error_type="NotFound",
            )

        dataset_name = getattr(dataset, "table_name", None) or f"Dataset {dataset.id}"
        await ctx.info(
            "Dataset found: id=%s, name=%s, columns=%s, metrics=%s"
            % (
                dataset.id,
                dataset_name,
                len(dataset.columns),
                len(dataset.metrics),
            )
        )

        # ------------------------------------------------------------------
        # Step 2: Validate requested columns and metrics
        # ------------------------------------------------------------------
        await ctx.report_progress(2, 5, "Validating columns and metrics")
        valid_columns = {c.column_name for c in dataset.columns}
        valid_metrics = {m.metric_name for m in dataset.metrics}

        validation_errors: list[str] = validate_query_names(
            valid_metrics,
            valid_columns,
            metrics=request.metrics,
            dimensions=request.columns,
            filters=[{"col": f.col} for f in request.filters],
            order_names=request.order_by,
            metrics_empty_hint=_NO_SAVED_METRICS_HINT,
        )

        db_engine_spec = getattr(dataset.database, "db_engine_spec", None)
        temporal_columns = (
            {
                c.column_name: c
                for c in dataset.columns
                if is_temporal_filter_column(c, db_engine_spec)
            }
            if db_engine_spec is not None
            else {}
        )
        for filter_ in request.filters:
            if filter_.col in temporal_columns and (
                reason := invalid_temporal_filter_value(
                    filter_.op,
                    filter_.val,
                    python_date_format=temporal_filter_storage_format(
                        temporal_columns[filter_.col], db_engine_spec
                    ),
                )
            ):
                validation_errors.append(
                    f"Filter value for temporal column '{filter_.col}' is not a "
                    f"valid date: {reason}"
                )

        missing_dimensions = [
            name for name in request.columns if name not in valid_columns
        ]
        if missing_dimensions:
            available = ", ".join(sorted(valid_columns)[:10]) or "(none)"
            remaining = max(0, len(valid_columns) - 10)
            if remaining:
                available += f" (and {remaining} more)"
            validation_errors.append(
                f"Dataset '{dataset_name}' (id={dataset.id}). "
                f"Available columns: {available}. "
                "Use get_dataset_info with this dataset_id for the full column list."
            )
            dotted_missing = [name for name in missing_dimensions if "." in name]
            if dotted_missing:
                names = ", ".join(f"'{name}'" for name in dotted_missing)
                registration = (
                    "is not registered as a column"
                    if len(dotted_missing) == 1
                    else "are not registered as columns"
                )
                validation_errors.append(
                    f"{names} {registration} on this dataset. "
                    "query_dataset requires exact registered column names; "
                    "registering a parent struct does not expose its "
                    "nested fields. "
                    "Refresh the dataset columns if the database exposes "
                    "this field, "
                    "or add a calculated column using the warehouse's field-access "
                    "expression and query its registered name. "
                    "Use execute_sql if you need an ad-hoc nested-field expression."
                )

        if validation_errors:
            error_msg = "; ".join(validation_errors)
            await ctx.error("Validation failed: %s" % (error_msg,))
            return DatasetError.create(
                error=error_msg,
                error_type="ValidationError",
            )

        # ------------------------------------------------------------------
        # Step 3: Build filters and time range
        # ------------------------------------------------------------------
        warnings: list[str] = []
        query_filters: list[dict[str, Any]] = [
            {"col": f.col, "op": f.op, "val": f.val} for f in request.filters
        ]
        # Track all applied filters (including synthesized ones) for the response.
        effective_filters: list[QueryDatasetFilter] = list(request.filters)
        granularity: str | None = None

        if request.time_range:
            temporal_col = request.time_column or getattr(
                dataset, "main_dttm_col", None
            )
            if not temporal_col:
                await ctx.error("time_range provided but no temporal column available")
                return DatasetError.create(
                    error=(
                        "time_range was provided but no temporal column is available. "
                        "Either set time_column explicitly or ensure the dataset has "
                        "a main datetime column configured."
                    ),
                    error_type="ValidationError",
                )
            # Validate that the temporal column actually exists on the dataset
            if temporal_col not in valid_columns:
                await ctx.error("time_column '%s' not found on dataset" % temporal_col)
                return DatasetError.create(
                    error=(
                        f"time_column '{temporal_col}' does not exist on this dataset."
                    ),
                    error_type="ValidationError",
                )
            # Warn if the chosen temporal column isn't marked as datetime
            dttm_cols = _dttm_cols(dataset)
            if temporal_col not in dttm_cols:
                main_dttm_col = _effective_time_column(temporal_col, dataset)
                if main_dttm_col is None:
                    warnings.append(
                        f"Column '{temporal_col}' is not marked as a datetime "
                        "column and no main datetime column is configured."
                    )
                elif main_dttm_col != temporal_col:
                    warnings.append(
                        f"Column '{temporal_col}' is not marked as a datetime "
                        f"column. The engine uses the main datetime column "
                        f"'{main_dttm_col}' for time filtering instead."
                    )
                    temporal_col = main_dttm_col

            query_filters.append(
                {
                    "col": temporal_col,
                    "op": "TEMPORAL_RANGE",
                    "val": request.time_range,
                }
            )
            effective_filters.append(
                QueryDatasetFilter(
                    col=temporal_col,
                    op="TEMPORAL_RANGE",
                    val=request.time_range,
                )
            )
            granularity = temporal_col
            await ctx.debug(
                "Time filter: column=%s, range=%s" % (temporal_col, request.time_range)
            )

        # QueryContext extracts only one TEMPORAL_RANGE per column. Multiple
        # ranges would silently discard predicates while the column-level
        # engine report could claim all of them were applied. Refuse ambiguity
        # before executing, including in non-strict mode.
        temporal_columns_seen: set[str] = set()
        for filter_ in effective_filters:
            if filter_.op != "TEMPORAL_RANGE":
                continue
            if filter_.col in temporal_columns_seen:
                return DatasetError.create(
                    error=(
                        f"Multiple temporal ranges for column '{filter_.col}' "
                        "are not supported. Supply one TEMPORAL_RANGE filter "
                        "or time_range for that column, not both."
                    ),
                    error_type="ValidationError",
                )
            temporal_columns_seen.add(filter_.col)

        # QueryContext can promote another column's TEMPORAL_RANGE to the
        # primary bounds, replacing time_range on granularity. Its filter
        # report is column-level, so it cannot verify both requested ranges.
        # Refuse the combination before querying, even in non-strict mode.
        if request.time_range and len(temporal_columns_seen) > 1:
            return DatasetError.create(
                error=(
                    "time_range cannot be combined with a TEMPORAL_RANGE "
                    "filter on another column. Supply only one temporal range."
                ),
                error_type="ValidationError",
            )

        grain_column: str | None = None
        if request.time_grain:
            dttm_cols = _dttm_cols(dataset)
            if request.time_column:
                if request.time_column not in valid_columns:
                    return DatasetError.create(
                        error=(
                            f"time_column '{request.time_column}' does not "
                            "exist on this dataset."
                        ),
                        error_type="ValidationError",
                    )
                if request.time_column not in dttm_cols:
                    return DatasetError.create(
                        error=(
                            f"time_column '{request.time_column}' is not "
                            "marked as a datetime column on this dataset."
                        ),
                        error_type="ValidationError",
                    )
                grain_column = request.time_column
            else:
                grain_column = next(
                    (col for col in request.columns if col in dttm_cols),
                    None,
                )
                if grain_column is None:
                    main_col = getattr(dataset, "main_dttm_col", None)
                    if main_col and main_col in dttm_cols and main_col in valid_columns:
                        grain_column = main_col
            if grain_column is None:
                return DatasetError.create(
                    error=(
                        "time_grain requires a temporal column. Set "
                        "time_column, include a datetime column in columns, "
                        "or set a main_dttm_col that is marked as datetime."
                    ),
                    error_type="ValidationError",
                )
            if (
                granularity
                and granularity != grain_column
                and granularity in request.columns
            ):
                return DatasetError.create(
                    error=(
                        f"time_grain would bucket both '{grain_column}' and "
                        f"the time_range column '{granularity}'. Set "
                        "time_column to choose one."
                    ),
                    error_type="ValidationError",
                )
            supported_grains = {
                duration
                for grain in dataset.get_time_grains()
                if isinstance(grain, dict)
                and isinstance((duration := grain.get("duration")), str)
                and duration
            }
            if request.time_grain not in supported_grains:
                choices = ", ".join(sorted(supported_grains)) or "(none)"
                return DatasetError.create(
                    error=(
                        f"Unsupported time_grain: '{request.time_grain}'. "
                        f"Supported: {choices}."
                    ),
                    error_type="ValidationError",
                )

        # ------------------------------------------------------------------
        # Step 4: Build query dict
        # ------------------------------------------------------------------
        await ctx.report_progress(3, 5, "Building query")
        # Ask for one row more than requested: getting it back proves the
        # result was cut at row_limit. The server or response-validator cap can
        # absorb the probe row (or lower the limit), making completeness unknown.
        probe_limit = min(
            apply_max_row_limit(request.row_limit + 1), MAX_QUERY_RESULT_ROWS_PER_QUERY
        )
        row_limit = min(request.row_limit, probe_limit)
        if row_limit < request.row_limit:
            warnings.append(
                f"row_limit {request.row_limit} was capped to {row_limit} by the "
                "server's maximum row limit."
            )
        # TEMPORAL_RANGE is already in query_filters. Do not also set
        # QueryObject.time_range: relative ranges must keep from_dttm/to_dttm
        # in the cache key so rollovers re-execute. execute_tabular_query
        # passes the original range to set_query_context_form_data so Jinja
        # get_time_filter() still resolves after _apply_granularity strips
        # that filter from the processed QueryObject.
        query_dict: dict[str, Any] = build_query_dict(
            time_column=granularity,
            time_grain=request.time_grain,
            grain_column=grain_column,
            metrics=request.metrics,
            dimensions=request.columns,
            filters=query_filters,
            limit=probe_limit,
            order=[(name, request.order_desc) for name in (request.order_by or [])],
            order_desc=request.order_desc,
        )

        await ctx.debug("Query dict keys: %s" % (sorted(query_dict.keys()),))

        # ------------------------------------------------------------------
        # Step 5: Create QueryContext and execute
        # ------------------------------------------------------------------
        await ctx.report_progress(4, 5, "Executing query")
        start_time = time.time()

        with event_logger.log_context(action="mcp.query_dataset.execute"):
            result = execute_tabular_query(
                dataset.id,
                "table",
                query_dict,
                use_cache=request.use_cache,
                force=request.force_refresh,
                cache_timeout=request.cache_timeout,
                time_range=request.time_range,
            )

        query_duration_ms = int((time.time() - start_time) * 1000)

        more_rows_matched = _drop_probe_row(result, row_limit)
        if result_error := validate_query_result_envelope(result):
            await ctx.warning("Query returned an invalid result envelope")
            return DatasetError.create(
                error=result_error.error,
                error_type=result_error.error_type,
            )

        # ------------------------------------------------------------------
        # Step 6: Format response
        # ------------------------------------------------------------------
        await ctx.report_progress(5, 5, "Formatting results")
        query_result = result["queries"][0]

        filter_status = _filter_status(
            effective_filters,
            query_result,
            time_column=granularity,
            effective_time_column=_effective_time_column(granularity, dataset),
            datetime_columns=_dttm_cols(dataset),
        )
        # Derive this warning from the status so template-consumed and
        # unbounded ranges cannot claim that SQL compared the bounds.
        for status in filter_status:
            if status.reason == _NON_DATETIME_TIME_COLUMN_REASON:
                warnings.append(
                    f"Column '{status.col}' is not marked as a datetime "
                    "column, so the time range bounds are compared as the "
                    "column's stored type (for example as text). Values in "
                    "another format can fall outside the window, and the "
                    "range cannot be confirmed. Mark the column as datetime "
                    "in the dataset settings, and set its date format if it "
                    "is stored as text or a number."
                )
        main_dttm_col = getattr(dataset, "main_dttm_col", None)
        if (
            getattr(dataset, "always_filter_main_dttm", False) is True
            and granularity is not None
            and main_dttm_col in _dttm_cols(dataset)
            and main_dttm_col != granularity
            and (
                query_result.get("from_dttm") is not None
                or query_result.get("to_dttm") is not None
            )
        ):
            if main_dttm_col in _removed_template_filters(query_result):
                warnings.append(
                    "Dataset setting always_filter_main_dttm requests additional "
                    f"time bounds on main datetime column '{main_dttm_col}', but "
                    "its template consumed that column; application is unresolved."
                )
            else:
                warnings.append(
                    "Dataset setting always_filter_main_dttm also applies the "
                    f"primary time bounds to main datetime column '{main_dttm_col}'."
                )
        # Dashboard-scope filters are strict whatever the caller asked for.
        raise_for_unapplied_scope(
            effective_filters,
            filter_status,
            request=request,
            time_column=granularity,
        )
        unapplied = _describe_unapplied(filter_status)
        if unapplied and request.strict_filters:
            await ctx.warning("Strict filter check failed")
            return DatasetError.create(
                error=(
                    "No rows returned because strict_filters is set and the "
                    "query engine did not confirm every filter. " + " ".join(unapplied)
                ),
                error_type="FilterNotApplied",
            )
        warnings.extend(unapplied)

        data = query_result.get("data", [])
        truncated: bool | None = False
        if more_rows_matched:
            truncated = True
        elif probe_limit <= row_limit and len(data) >= row_limit:
            truncated = None
        if truncated:
            warnings.append(
                f"More rows matched than row_limit={row_limit}; only the first "
                f"{row_limit} are returned. Raise row_limit or add filters to "
                "see the rest."
            )
        elif truncated is None:
            warnings.append(
                f"The result has exactly row_limit={row_limit} rows and the "
                "server or response-validation row cap prevented checking for more, "
                "so it may be "
                "incomplete."
            )
        total_rows = len(data) if truncated is False else None
        raw_columns = query_result.get("colnames", [])
        coltypes = query_result.get("coltypes", [])
        columns_meta: list[DataColumn] = format_data_columns(
            data, raw_columns, coltypes
        )

        if not data:
            return QueryDatasetResponse(
                from_dttm=query_result.get("from_dttm"),
                to_dttm=query_result.get("to_dttm"),
                dataset_id=dataset.id,
                dataset_name=dataset_name,
                columns=columns_meta,
                data=[],
                row_count=0,
                total_rows=0,
                row_limit=row_limit,
                truncated=False,
                summary=f"Query on '{dataset_name}' returned no data.",
                performance=PerformanceMetadata(
                    estimated_cost=None,
                    query_duration_ms=query_duration_ms,
                    cache_status="no_data",
                ),
                cache_status=get_cache_status_from_result(
                    query_result, force_refresh=request.force_refresh
                ),
                applied_filters=effective_filters,
                filter_status=filter_status,
                warnings=warnings,
            )

        cache_status = get_cache_status_from_result(
            query_result, force_refresh=request.force_refresh
        )

        cache_label = "cached" if cache_status and cache_status.cache_hit else "fresh"
        completeness = {True: ", truncated", None: ", may be incomplete"}.get(
            truncated, ""
        )
        summary = (
            f"Dataset '{dataset_name}': {len(data)} rows{completeness}, "
            f"{len(raw_columns)} columns ({cache_label})."
        )

        await ctx.info(
            "Query complete: rows=%s, columns=%s, duration=%sms"
            % (len(data), len(raw_columns), query_duration_ms)
        )

        return QueryDatasetResponse(
            from_dttm=query_result.get("from_dttm"),
            to_dttm=query_result.get("to_dttm"),
            dataset_id=dataset.id,
            dataset_name=dataset_name,
            columns=columns_meta,
            data=data,
            row_count=len(data),
            total_rows=total_rows,
            row_limit=row_limit,
            truncated=truncated,
            summary=summary,
            performance=PerformanceMetadata(
                estimated_cost=None,
                query_duration_ms=query_duration_ms,
                cache_status=cache_label,
            ),
            cache_status=cache_status,
            applied_filters=effective_filters,
            filter_status=filter_status,
            warnings=warnings,
        )

    except OAuth2RedirectError as exc:
        redirect_msg = build_oauth2_redirect_message(exc)
        await ctx.error("OAuth2 redirect required: %s" % (redirect_msg,))
        return DatasetError.create(
            error=redirect_msg,
            error_type="OAuth2Redirect",
        )

    except OAuth2Error as exc:
        return await _query_failure(
            ctx, "OAuth2 authentication error", exc, "OAuth2Error", request.dataset_id
        )

    except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as exc:
        await ctx.error("Time range limits rejected the query")
        return DatasetError.create(
            error=exc.error.message,
            error_type=exc.error.error_type.value,
        )

    except UnparsableFilterRangeError as exc:
        # A reversed or unreadable time filter is the caller's input, raised
        # by the time range limits before the query runs.
        error_text = tool_error_message("Invalid request", exc)
        await ctx.warning(error_text)
        return DatasetError.create(
            error=error_text,
            error_type="ValidationError",
        )

    except (CommandException, SupersetException) as exc:
        return await _query_failure(
            ctx,
            "Query execution failed",
            exc,
            "QueryError",
            request.dataset_id,
            query=True,
        )

    except SQLAlchemyError as exc:
        return await _query_failure(
            ctx,
            "Database error",
            exc,
            "DatabaseError",
            request.dataset_id,
        )

    except (TimeRangeAmbiguousError, TimeRangeParseFailError) as exc:
        # The date parser's errors are marshmallow ValidationErrors, which
        # the handlers above and below do not recognise.
        logger.warning("Time range rejected: %s", exc)
        time_range_error = _time_range_error(exc)
        await ctx.warning(time_range_error.error)
        return time_range_error

    except ValueError as exc:
        if raised_by_host_validation(exc):
            # Expected caller-input guidance follows the principal's redaction rule.
            error_text = tool_error_message("Invalid request", exc)
            await ctx.warning(error_text)
            return DatasetError.create(
                error=error_text,
                error_type="ValidationError",
            )
        # Any other ValueError (a driver, pandas, the query pipeline) can
        # carry SQL or connection details, so its text stays in the log.
        return await _query_failure(
            ctx,
            _INVALID_QUERY_SUMMARY,
            exc,
            "ValidationError",
            request.dataset_id,
        )


def _time_range_error(
    exc: TimeRangeAmbiguousError | TimeRangeParseFailError,
) -> DatasetError:
    """Report a time range the date parser cannot read as the caller's error.

    Embedded guests get the generic message.
    """
    return DatasetError.create(
        error=f"Invalid request: {invalid_input_detail(exc)}",
        error_type="ValidationError",
    )


async def _query_failure(
    ctx: Context,
    summary: str,
    exc: Exception,
    error_type: str,
    dataset_id: int | str,
    *,
    query: bool = False,
) -> DatasetError:
    """Log ``exc`` server-side and return a DatasetError with its safe message.

    ``query=True`` marks a failed data query, which follows the chart-data
    API's rule: engine text for a signed-in user, the generic message for an
    embedded guest.
    """
    log_tool_exception(summary, exc, dataset_id=dataset_id)
    message = tool_error_message(summary, exc, query=query)
    log = ctx.warning if query and _is_client_query_failure(exc) else ctx.error
    notification = (
        tool_error_message("Query failed", exc, query=True) if query else message
    )
    await log("%s (dataset_id=%s)" % (notification, dataset_id))
    return DatasetError.create(error=message, error_type=error_type)


def _dataset_internal_error() -> DatasetError:
    """Build the static public fallback for unexpected dataset failures."""
    return DatasetError.create(
        error="An internal error occurred while querying the dataset.",
        error_type="InternalError",
    )


def _log_dataset_failure(message: str) -> None:
    """Write a fixed best-effort log record without exception formatting."""
    try:
        logger.exception(message, exc_info=False)
    except Exception:  # noqa: S110 - containment logging is best effort
        pass


async def _finalized_query_dataset(
    request: QueryDatasetRequest, ctx: Context
) -> QueryDatasetResponse | DatasetError:
    """Contain and preflight one dataset producer invocation."""
    try:
        with limit_path("mcp"):
            response = await _query_dataset(request, ctx)
    except MCPDashboardScopeError:
        # A deliberate refusal reaches the caller as an error result.
        raise
    except Exception:
        _log_dataset_failure("Unhandled exception while querying a dataset")
        response = _dataset_internal_error()
    try:
        return finalize_query_dataset_response(response)
    except Exception:
        _log_dataset_failure("Unhandled exception while finalizing a dataset response")
        return _dataset_internal_error()


@tool(
    tags=["data"],
    class_permission_name="Dataset",
    annotations=ToolAnnotations(
        title="Query dataset",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
@requires_data_model_metadata_access
async def query_dataset(
    request: QueryDatasetRequest, ctx: Context
) -> QueryDatasetResponse | DatasetError:
    """Query SQL datasets only using saved metrics, dimensions and filters.

    For semantic views, use list_metrics for discovery and get_table for queries.

    Preflight every public response branch.

    Returns tabular data without requiring a saved chart. Use this when you want
    to compute saved metrics, group by dimensions, or apply filters directly
    against a SQL dataset's curated metrics and columns.

    Metrics must be saved metric names from get_dataset_info; ad-hoc
    expressions such as "SUM(col)" are not accepted. When the dataset has no
    saved metric for the aggregate you need, use execute_sql instead.

    When reporting results, state the returned from_dttm (inclusive) and
    to_dttm (exclusive) primary bounds rather than guessing dates from the
    relative expression. Additional filters can further constrain the range.

    Workflow:
    1. list_datasets -> find a dataset
    2. get_dataset_info -> discover available columns and metrics
    3. query_dataset -> query using metric names and column names

    For an inclusive numeric range, use two filters on the same column.
    ```json
    {"request": {
        "dataset_id": 123,
        "metrics": ["count"],
        "columns": ["product_category"],
        "filters": [
            {"col": "amount", "op": ">=", "val": 10},
            {"col": "amount", "op": "<=", "val": 20}
        ]
    }}
    ```
    """
    return await _finalized_query_dataset(request, ctx)
