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
from typing import Any

from fastmcp import Context
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import joinedload, subqueryload
from superset_core.mcp.decorators import tool, ToolAnnotations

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
from superset.mcp_service.dataset.dataset_utils import (
    resolve_dataset,
    SQL_DATASET_SOURCE_GUIDANCE,
)
from superset.mcp_service.dataset.schemas import (
    DatasetError,
    QueryDatasetFilter,
    QueryDatasetRequest,
    QueryDatasetResponse,
)
from superset.mcp_service.middleware import _is_user_error_for_reporting
from superset.mcp_service.privacy import (
    DATA_MODEL_METADATA_ERROR_TYPE,
    requires_data_model_metadata_access,
    user_can_view_data_model_metadata,
)
from superset.mcp_service.utils.cache_utils import get_cache_status_from_result
from superset.mcp_service.utils.oauth2_utils import build_oauth2_redirect_message
from superset.mcp_service.utils.response_utils import format_data_columns
from superset.mcp_service.utils.tool_errors import (
    log_tool_exception,
    tool_error_message,
)
from superset.utils import date_parser

logger = logging.getLogger(__name__)


_INVALID_QUERY_SUMMARY = (
    "The query request was rejected. Check that filter values match their column types"
)

_NO_SAVED_METRICS_HINT = (
    "This dataset has no saved metrics, and query_dataset accepts saved "
    "metric names only (not ad-hoc expressions). Use execute_sql for "
    "ad-hoc aggregates, or add a saved metric to the dataset."
)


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

    Example:
    ```json
    {
        "dataset_id": 123,
        "metrics": ["count", "avg_revenue"],
        "columns": ["product_category"],
        "time_range": "Last 7 days",
        "row_limit": 100
    }
    ```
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
            dttm_cols = {c.column_name for c in dataset.columns if c.is_dttm}
            if temporal_col not in dttm_cols:
                warnings.append(
                    f"Column '{temporal_col}' is not marked as a datetime "
                    f"column on this dataset. Time filtering may not work "
                    f"as expected."
                )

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

        # ------------------------------------------------------------------
        # Step 4: Build query dict
        # ------------------------------------------------------------------
        await ctx.report_progress(3, 5, "Building query")
        # time_range is not passed through: the TEMPORAL_RANGE clause is already
        # in query_filters above, alongside the effective_filters bookkeeping.
        query_dict: dict[str, Any] = build_query_dict(
            time_column=granularity,
            metrics=request.metrics,
            dimensions=request.columns,
            filters=query_filters,
            limit=request.row_limit,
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
            )

        query_duration_ms = int((time.time() - start_time) * 1000)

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
        data = query_result.get("data", [])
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
                summary=f"Query on '{dataset_name}' returned no data.",
                performance=PerformanceMetadata(
                    query_duration_ms=query_duration_ms,
                    cache_status="no_data",
                ),
                cache_status=get_cache_status_from_result(
                    query_result, force_refresh=request.force_refresh
                ),
                applied_filters=effective_filters,
                warnings=warnings,
            )

        cache_status = get_cache_status_from_result(
            query_result, force_refresh=request.force_refresh
        )

        cache_label = "cached" if cache_status and cache_status.cache_hit else "fresh"
        summary = (
            f"Dataset '{dataset_name}': {len(data)} rows, "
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
            total_rows=query_result.get("rowcount"),
            summary=summary,
            performance=PerformanceMetadata(
                query_duration_ms=query_duration_ms,
                cache_status=cache_label,
            ),
            cache_status=cache_status,
            applied_filters=effective_filters,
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

    except ValueError as exc:
        if _raised_by_date_parser(exc):
            # Expected caller-input validation (e.g. a reversed time_range,
            # where date_parser.get_since_until raises "From date cannot be
            # larger than to date"). Superset wrote the text about the
            # caller's own time_range, so it is returned as-is, without a
            # traceback log: this is not a bug.
            error_text = str(exc)
            await ctx.error("Invalid request: %s" % (error_text,))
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


def _raised_by_date_parser(exc: BaseException) -> bool:
    """Return whether ``exc`` was raised inside ``superset.utils.date_parser``.

    The date parser raises ``ValueError`` with text it writes about the
    caller's time range; the innermost traceback frame is where it was raised.
    """
    tb = exc.__traceback__
    if tb is None:
        return False
    while tb.tb_next is not None:
        tb = tb.tb_next
    return tb.tb_frame.f_globals.get("__name__") == date_parser.__name__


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
        response = await _query_dataset(request, ctx)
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

    Example:
    ```json
    {
        "dataset_id": 123,
        "metrics": ["count", "avg_revenue"],
        "columns": ["product_category"],
        "time_range": "Last 7 days",
        "row_limit": 100
    }
    ```
    """
    return await _finalized_query_dataset(request, ctx)
