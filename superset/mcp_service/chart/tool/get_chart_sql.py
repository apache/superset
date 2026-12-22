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
MCP tool: get_chart_sql
"""

import logging
from typing import Any, TYPE_CHECKING

from fastmcp import Context
from flask_babel.speaklater import LazyString
from marshmallow import ValidationError as MarshmallowValidationError
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations

if TYPE_CHECKING:
    from superset.models.slice import Slice

from superset.charts.data.form_data import set_query_context_form_data
from superset.commands.exceptions import CommandException
from superset.commands.explore.form_data.parameters import CommandParameters
from superset.dashboards.excel_export.multi_dataset import (
    form_data_queries_two_datasets,
    TWO_DATASET_SINGLE_RESULT_ERROR,
)
from superset.exceptions import SupersetException, SupersetSecurityException
from superset.extensions import event_logger
from superset.mcp_service.chart.chart_helpers import (
    build_query_context_from_form_data,
    extract_x_axis_col,
    merge_extra_form_data_filters_into_query,
    rejected_requested_filter_columns,
    resolve_form_data_datasource,
    resolve_groupby,
    resolve_metrics,
    resolve_metrics_and_groupby,
)
from superset.mcp_service.chart.chart_utils import validate_chart_dataset
from superset.mcp_service.chart.query_result import (
    _bounded_utf8_length,
    MAX_QUERY_RESULT_VALUE_BYTES,
    MAX_QUERY_RESULTS,
    response_json_failure,
)
from superset.mcp_service.chart.response_preflight import time_range_limit_error
from superset.mcp_service.chart.schemas import (
    ChartError,
    ChartSql,
    GetChartSqlRequest,
    resolve_chart_datasource_name,
)
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    report_tool_error,
)
from superset.time_range_limits.policy import (
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
)
from superset.time_range_limits.telemetry import limit_path
from superset.utils.error_sanitization import sanitize_error_message

logger = logging.getLogger(__name__)

_SEMANTIC_VIEW_SQL_UNSUPPORTED: str = (
    "SQL is not available for semantic-layer charts; the query is "
    "compiled by the semantic layer."
)

_MAX_EXCEPTION_PARTS = 3
_MAX_EXCEPTION_TEXT_BYTES = 2_000


def _safe_exception_message(exception: BaseException) -> str:  # noqa: C901
    """Describe an exception without invoking custom conversion hooks."""
    try:
        args = object.__getattribute__(exception, "args")
    except Exception:  # pragma: no cover - BaseException provides args
        args = ()
    parts: list[str] = []
    used = 0
    if type(args) is tuple:
        for index in range(min(tuple.__len__(args), _MAX_EXCEPTION_PARTS)):
            value = tuple.__getitem__(args, index)
            if type(value) is str:
                text = value
            elif type(value) is int and int.bit_length(value) <= 4_096:
                text = int.__str__(value)
            elif type(value) is float:
                text = float.__repr__(value)
            elif type(value) is bool:
                text = "True" if value else "False"
            elif value is None:
                text = "None"
            else:
                continue
            remaining = _MAX_EXCEPTION_TEXT_BYTES - used - (2 if parts else 0)
            if remaining <= 0:
                break
            encoded = str.encode(text[:remaining], "utf-8", errors="replace")[
                :remaining
            ]
            bounded = bytes.decode(encoded, "utf-8", errors="ignore")
            if bounded:
                parts.append(bounded)
                used += bytes.__len__(encoded) + (2 if len(parts) > 1 else 0)
    if parts:
        return "; ".join(parts)
    exception_type = type(exception)
    try:
        type_name = type.__getattribute__(exception_type, "__name__")
    except (AttributeError, TypeError):  # pragma: no cover - defensive metaclass
        type_name = "exception"
    return type_name if type(type_name) is str else "exception"


def _get_cached_form_data(form_data_key: str) -> str | None:
    """Retrieve form_data from cache using form_data_key.

    Returns the JSON string of form_data if found, None otherwise.
    """
    from superset.commands.explore.form_data.get import GetFormDataCommand

    try:
        cmd_params = CommandParameters(key=form_data_key)
        return GetFormDataCommand(cmd_params).run()
    except (KeyError, ValueError, CommandException) as e:
        logger.warning(
            "Failed to retrieve form_data from cache: %s",
            _safe_exception_message(e),
        )
        return None


def _resolve_metrics(form_data: dict[str, Any], viz_type: str) -> list[Any]:
    """Extract metrics from form_data, handling chart-type-specific fields."""
    return resolve_metrics(form_data, viz_type)


def _resolve_groupby(form_data: dict[str, Any]) -> list[Any]:
    """Extract groupby columns from form_data with fallback aliases."""
    return resolve_groupby(form_data)


def _resolve_metrics_and_groupby(
    form_data: dict[str, Any],
    chart: "Slice | None",
) -> tuple[list[Any], list[Any]]:
    """Resolve metrics and groupby columns from form_data."""
    return resolve_metrics_and_groupby(form_data, chart)


def _extract_x_axis_col(form_data: dict[str, Any]) -> str | None:
    """Return the x_axis column name from form_data, or None if not set."""
    return extract_x_axis_col(form_data)


def _build_query_context_from_form_data(
    form_data: dict[str, Any],
    chart: "Slice | None" = None,
    extra_form_data: dict[str, Any] | None = None,
) -> Any:
    """Build a QueryContext from form_data with result_type=QUERY.

    This constructs a query context that will return the rendered SQL
    instead of executing the query.
    """
    from superset.common.chart_data import ChartDataResultType

    return build_query_context_from_form_data(
        form_data,
        chart=chart,
        extra_form_data=extra_form_data,
        result_type=ChartDataResultType.QUERY,
        force=False,
    )


def _find_chart_by_identifier(
    identifier: int | str,
) -> "Slice | None":
    """Look up a chart by numeric ID or UUID string."""
    from superset.daos.chart import ChartDAO

    if isinstance(identifier, int) or (
        isinstance(identifier, str) and identifier.isdecimal()
    ):
        chart_id = int(identifier) if isinstance(identifier, str) else identifier
        return ChartDAO.find_by_id(chart_id)
    if isinstance(identifier, str):
        return ChartDAO.find_by_id(identifier, id_column="uuid")
    return None


def _resolve_effective_form_data(
    chart: "Slice",
    form_data_key: str | None,
) -> tuple[dict[str, Any], bool]:
    """Resolve the effective form_data for a chart.

    Returns (form_data_dict, using_unsaved_state).
    """
    from superset.utils import json as utils_json

    if form_data_key:
        if cached_raw := _get_cached_form_data(form_data_key):
            try:
                parsed = utils_json.loads(cached_raw)
                if isinstance(parsed, dict):
                    return parsed, True
            except (TypeError, ValueError):
                pass

    try:
        saved = utils_json.loads(chart.params) if chart.params else {}
    except (TypeError, ValueError):
        saved = {}
    return saved if isinstance(saved, dict) else {}, False


def _sql_from_saved_query_context(
    chart: "Slice",
    extra_form_data: dict[str, Any] | None = None,
) -> ChartSql | ChartError | None:
    """Try to extract SQL from a chart's saved query_context.

    Returns None if the chart has no query_context or parsing fails.
    """
    from superset.charts.schemas import ChartDataQueryContextSchema
    from superset.commands.chart.data.get_data_command import ChartDataCommand
    from superset.common.chart_data import ChartDataResultType
    from superset.utils import json as utils_json

    if not chart.query_context:
        return None

    try:
        qc_json = utils_json.loads(chart.query_context)
        qc_json["result_type"] = ChartDataResultType.QUERY
        qc_json["force"] = False

        if extra_form_data:
            # Resolve the pieces of the saved context the merge depends on first.
            # Failures here mean the context itself is stale, not that the
            # request's filters are bad, so the caller should rebuild it from
            # form_data rather than surfacing a validation error.
            try:
                datasource_id = qc_json["datasource"]["id"]
                datasource_type = qc_json["datasource"]["type"]
                queries = qc_json.get("queries", [])
                if not isinstance(queries, list):
                    raise TypeError("queries must be a list")
            except (AttributeError, KeyError, TypeError) as ex:
                logger.warning(
                    "Saved query context is unusable for chart %s; "
                    "falling back to form_data: %s",
                    chart.id,
                    _safe_exception_message(ex),
                )
                return None

            try:
                for query in queries:
                    merge_extra_form_data_filters_into_query(
                        query,
                        extra_form_data,
                        datasource_id,
                        datasource_type,
                    )
            except (AttributeError, KeyError, TypeError) as ex:
                return internal_error_response(
                    ChartError,
                    "Invalid extra_form_data filter",
                    ex,
                    error_type="ValidationError",
                )

        try:
            query_context = ChartDataQueryContextSchema().load(qc_json)
        except MarshmallowValidationError as ex:
            # A saved query context can become stale as schemas evolve. Let the
            # caller rebuild it from form_data; malformed request filters will
            # still produce a ValidationError from that fallback path.
            logger.warning(
                "Saved query context validation failed for chart %s; "
                "falling back to form_data: %s",
                chart.id,
                _safe_exception_message(ex),
            )
            return None
        query_context.result_type = ChartDataResultType.QUERY
        datasource_json = qc_json["datasource"]
        set_query_context_form_data(
            query_context,
            datasource_json["id"],
            datasource_json["type"],
        )

        command = ChartDataCommand(query_context)
        command.validate()
        result = command.run()

        return _extract_sql_from_result(
            result,
            chart.id,
            chart.slice_name,
            resolve_chart_datasource_name(chart),
            extra_form_data=extra_form_data,
        )
    except (
        SupersetSecurityException,
        TimeRangeLimitError,
        TimeRangeLimitsUnavailableError,
    ):
        raise  # Let access denials propagate for consistent error handling
    except (SupersetException, CommandException, TypeError, ValueError):
        return None


def _resolve_datasource_name(
    form_data: dict[str, Any],
    chart: "Slice | None",
) -> str | None:
    """Resolve datasource name from form_data or chart.

    For unsaved charts (chart=None), looks up the datasource by ID
    from form_data so that the response includes a meaningful name.
    """
    if chart:
        return resolve_chart_datasource_name(chart)

    # Unsaved chart — resolve from form_data
    datasource_id = form_data.get("datasource_id")
    datasource_type = form_data.get("datasource_type", "table")

    if not datasource_id and (combined := form_data.get("datasource")):
        if isinstance(combined, str) and "__" in combined:
            parts = combined.split("__", 1)
            datasource_id = int(parts[0]) if parts[0].isdecimal() else parts[0]
            datasource_type = parts[1] if len(parts) > 1 else "table"

    if not datasource_id:
        return None

    try:
        from superset.daos.datasource import DatasourceDAO
        from superset.daos.exceptions import (
            DatasourceNotFound,
            DatasourceTypeNotSupportedError,
            DatasourceValueIsIncorrect,
        )
        from superset.utils.core import DatasourceType

        datasource = DatasourceDAO.get_datasource(
            datasource_type=DatasourceType(datasource_type),
            database_id_or_uuid=datasource_id,
        )
        return getattr(datasource, "name", None)
    except (
        ValueError,
        DatasourceNotFound,
        DatasourceTypeNotSupportedError,
        DatasourceValueIsIncorrect,
    ):
        return None


def _sql_from_form_data(
    form_data: dict[str, Any],
    chart: "Slice | None",
    extra_form_data: dict[str, Any] | None = None,
) -> ChartSql | ChartError:
    """Build SQL from form_data (fallback path)."""
    from superset.commands.chart.data.get_data_command import ChartDataCommand

    try:
        _, datasource_type = resolve_form_data_datasource(form_data, chart)
        query_context = _build_query_context_from_form_data(
            form_data, chart, extra_form_data=extra_form_data
        )
    except MarshmallowValidationError as ex:
        logger.warning("Invalid chart query data: %s", _safe_exception_message(ex))
        detail = sanitize_error_message(str(ex.normalized_messages()))
        return ChartError(
            error=f"Invalid chart query data: {detail}",
            error_type="ValidationError",
        )
    except (AttributeError, KeyError, TypeError) as ex:
        return internal_error_response(
            ChartError,
            "Invalid chart query data",
            ex,
            error_type="ValidationError",
        )
    set_query_context_form_data(
        query_context,
        query_context.datasource.id,
        datasource_type,
    )
    command = ChartDataCommand(query_context)
    command.validate()
    result = command.run()

    return _extract_sql_from_result(
        result,
        chart_id=getattr(chart, "id", None),
        chart_name=getattr(chart, "slice_name", None),
        datasource_name=_resolve_datasource_name(form_data, chart),
        extra_form_data=extra_form_data,
    )


def _extract_sql_from_result(  # noqa: C901
    result: Any,
    chart_id: int | None,
    chart_name: str | None,
    datasource_name: str | None,
    extra_form_data: dict[str, Any] | None = None,
) -> ChartSql | ChartError:
    """Extract SQL query string(s) from the ChartDataCommand result.

    Charts with multiple queries (e.g. mixed timeseries) produce multiple
    query entries.  This collects SQL from all of them so that composite
    visualisations do not silently lose part of their SQL.
    """
    if type(result) is not dict:
        return ChartError(
            error="Malformed chart SQL result: expected an exact object.",
            error_type="MalformedQueryResult",
        )
    queries = dict.get(result, "queries", [])
    if type(queries) is not list:
        return ChartError(
            error="Malformed chart SQL result: queries must be an exact array.",
            error_type="MalformedQueryResult",
        )
    query_count = list.__len__(queries)
    if not query_count:
        return ChartError(
            error=(
                "No query results returned. The chart may have an empty configuration."
            ),
            error_type="EmptyQuery",
        )
    if query_count > MAX_QUERY_RESULTS:
        return ChartError(
            error="Malformed chart SQL result: queries exceeds the item limit.",
            error_type="MalformedQueryResult",
        )

    # A filter naming a column the dataset does not have is dropped during query
    # construction. Returning the resulting unfiltered SQL as a success would
    # misrepresent it as the SQL for the filters that were asked for.
    if rejected := rejected_requested_filter_columns(result, extra_form_data):
        rejected_columns = ", ".join(rejected)
        return ChartError(
            error=f"Unknown dataset column(s) in filters: {rejected_columns}",
            error_type="ValidationError",
        )

    sql_parts: list[str] = []
    errors: list[str] = []
    language = "sql"

    source_bytes = 0
    for offset in range(query_count):
        idx = offset + 1
        query_result = list.__getitem__(queries, offset)
        if type(query_result) is not dict:
            return ChartError(
                error=f"Malformed chart SQL result: query {idx} must be an object.",
                error_type="MalformedQueryResult",
            )
        query_language = dict.get(query_result, "language")
        if query_language is not None:
            if (
                type(query_language) is not str
                or _bounded_utf8_length(query_language, 256) is None
            ):
                return ChartError(
                    error=(
                        f"Malformed chart SQL result: query {idx} language must be "
                        "a bounded exact string."
                    ),
                    error_type="MalformedQueryResult",
                )
            language = query_language
        query_sql = dict.get(query_result, "query", "")
        query_error = dict.get(query_result, "error")
        # QueryObjectValidationError carries Flask-Babel lazy translations.
        # Resolve only the concrete library type, not arbitrary string hooks.
        if type(query_error) is LazyString:
            try:
                query_error = str(query_error)
            except Exception:
                return ChartError(
                    error=(
                        f"Malformed chart SQL result: query {idx} error could not "
                        "be resolved."
                    ),
                    error_type="MalformedQueryResult",
                )
        for label, value in (("query", query_sql), ("error", query_error)):
            if value is None:
                continue
            if type(value) is not str:
                return ChartError(
                    error=(
                        f"Malformed chart SQL result: query {idx} {label} must be "
                        "an exact string."
                    ),
                    error_type="MalformedQueryResult",
                )
            remaining = MAX_QUERY_RESULT_VALUE_BYTES - source_bytes
            size = _bounded_utf8_length(value, remaining)
            if size is None:
                return ChartError(
                    error="Chart SQL result exceeds the total byte limit.",
                    error_type="MalformedQueryResult",
                )
            source_bytes += size

        if query_sql:
            sql_parts.append(
                query_sql if query_count == 1 else f"-- Query {idx}\n{query_sql}"
            )
        if query_error:
            errors.append(f"Query {idx}: {query_error}")

    if not sql_parts and errors:
        response = ChartError(
            error="SQL generation failed: " + "; ".join(errors),
            error_type="QueryGenerationFailed",
        )
        return response_json_failure(response) or response

    response = ChartSql(
        chart_id=chart_id,
        chart_name=chart_name,
        sql="\n\n".join(sql_parts),
        language=language,
        datasource_name=datasource_name,
        error="; ".join(errors) if errors else None,
    )
    return response_json_failure(response) or response


@tool(
    tags=["data"],
    class_permission_name="SQLLab",
    method_permission_name="execute_sql_query",
    annotations=ToolAnnotations(
        title="Get chart SQL",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
async def get_chart_sql(
    request: GetChartSqlRequest, ctx: Context
) -> ChartSql | ChartError:
    """Get the rendered SQL query for a chart without executing it.

    Returns the SQL that a chart would execute, similar to the "View Query"
    feature in the Superset UI. Useful for understanding, debugging, or
    auditing the SQL generated by a chart's configuration.

    Note: The returned SQL is RLS-scoped to the caller and contains
    table/schema names. Same disclosure surface as the Superset UI
    "View Query" modal, and like it requires the "can view query on
    Dashboard" permission. Consumers should not log or share the output
    without considering data-access implications.

    Supports:
    - Numeric ID or UUID lookup
    - form_data_key: get SQL for unsaved chart state from Explore view
    - extra_form_data: preview SQL with dashboard-filter-style predicates merged
      in, same format accepted by get_chart_data

    Example usage:
    ```json
    {
        "identifier": 123
    }
    ```

    Returns the SQL query string and metadata about the chart.
    """
    await ctx.info(
        "Starting chart SQL retrieval: identifier=%s, form_data_key=%s"
        % (request.identifier, request.form_data_key)
    )

    try:
        with limit_path("mcp"):
            response = await _handle_chart_sql_request(request, ctx)
    except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as e:
        response = time_range_limit_error(e)
    except SQLAlchemyError as e:
        summary = "Chart SQL retrieval failed due to a database session error"
        await report_tool_error(ctx, summary, e, identifier=request.identifier)
        response = internal_error_response(
            ChartError, summary, e, log=False, error_type="DatabaseError"
        )
    except SupersetException as e:
        response = internal_error_response(
            ChartError,
            "Superset error",
            e,
            error_type="SupersetError",
        )
    except (ValueError, TypeError) as e:
        response = internal_error_response(
            ChartError,
            "Failed to generate chart SQL",
            e,
            error_type="QueryGenerationFailed",
        )
    return response_json_failure(response) or response


def _chart_sql_access_error() -> ChartError | None:
    """The refusal for a caller who may not see chart SQL, or None."""
    from superset import security_manager

    # A chart's SQL exposes tables/columns/joins; deny guests (like get_dataset_info)
    # explicitly so it holds even with MCP_RBAC_ENABLED off.
    if security_manager.is_guest_user():
        return ChartError(
            error="Chart SQL is not available to embedded guests.",
            error_type="Forbidden",
        )

    # The chart-data API and the "View query" action return a chart's generated
    # SQL only to roles with "can view query on Dashboard"; apply the same rule.
    if not security_manager.can_access("can_view_query", "Dashboard"):
        return ChartError(
            error="Chart SQL requires the 'can view query on Dashboard' permission.",
            error_type="Forbidden",
        )
    return None


def _two_dataset_sql_error(form_data: dict[str, Any]) -> ChartError | None:
    """Refuse SQL for a chart whose Query A and Query B use different datasets."""
    if form_data_queries_two_datasets(form_data):
        return ChartError(
            error=TWO_DATASET_SINGLE_RESULT_ERROR,
            error_type="Unsupported",
        )
    return None


async def _chart_sql_form_data(
    chart: "Slice",
    form_data_key: str | None,
    ctx: Context,
) -> tuple[dict[str, Any], bool] | ChartError:
    """Validate dataset access and return form data that SQL can be built from."""
    validation_result = validate_chart_dataset(chart.datasource_id, check_access=True)
    if not validation_result.is_valid:
        await ctx.warning(
            "Chart found but dataset is not accessible: %s" % (validation_result.error,)
        )
        return ChartError(
            error=validation_result.error or "Chart's dataset is not accessible.",
            error_type="DatasetNotAccessible",
        )
    for warning in validation_result.warnings:
        await ctx.warning("Dataset warning: %s" % (warning,))

    effective_form_data, using_unsaved_state = _resolve_effective_form_data(
        chart, form_data_key
    )
    if two_dataset_error := _two_dataset_sql_error(effective_form_data):
        return two_dataset_error
    return effective_form_data, using_unsaved_state


async def _handle_chart_sql_request(
    request: GetChartSqlRequest, ctx: Context
) -> ChartSql | ChartError:
    """Core logic for get_chart_sql, extracted for complexity."""
    if access_error := _chart_sql_access_error():
        return access_error

    # Handle unsaved chart (form_data_key only, no identifier)
    if not request.identifier and request.form_data_key:
        return await _handle_unsaved_chart_sql(
            request.form_data_key, ctx, request.extra_form_data
        )

    # Find the chart by identifier
    if request.identifier is None:
        return ChartError(
            error="Chart identifier is required.",
            error_type="ValidationError",
        )
    with event_logger.log_context(action="mcp.get_chart_sql.chart_lookup"):
        chart = _find_chart_by_identifier(request.identifier)

    if not chart:
        return ChartError(
            error=f"No chart found with identifier: {request.identifier}",
            error_type="NotFound",
        )

    if chart.datasource_type == "semantic_view":
        return ChartError(
            error=_SEMANTIC_VIEW_SQL_UNSUPPORTED,
            error_type="Unsupported",
        )

    await ctx.info(
        "Chart found: chart_id=%s, chart_name=%s, viz_type=%s"
        % (chart.id, chart.slice_name, chart.viz_type)
    )

    resolved = await _chart_sql_form_data(chart, request.form_data_key, ctx)
    if isinstance(resolved, ChartError):
        return resolved
    effective_form_data, using_unsaved_state = resolved

    # Try saved query_context first (faster, more accurate)
    with event_logger.log_context(action="mcp.get_chart_sql.build_query"):
        if not using_unsaved_state:
            saved_result = _sql_from_saved_query_context(chart, request.extra_form_data)
            if saved_result is not None:
                return saved_result
            await ctx.warning(
                "Could not extract SQL from saved query_context. "
                "Falling back to form_data."
            )

        # Fallback: build query context from form_data
        return await _sql_from_chart_form_data(
            effective_form_data, chart, request.extra_form_data, ctx
        )


async def _sql_from_chart_form_data(
    form_data: dict[str, Any],
    chart: "Slice",
    extra_form_data: dict[str, Any] | None,
    ctx: Context,
) -> ChartSql | ChartError:
    """Build saved-chart fallback SQL with its existing error response mapping."""
    try:
        datasource_type: str
        _, datasource_type = resolve_form_data_datasource(form_data, chart)
        if datasource_type == "semantic_view":
            return ChartError(
                error=_SEMANTIC_VIEW_SQL_UNSUPPORTED,
                error_type="Unsupported",
            )
        return _sql_from_form_data(form_data, chart, extra_form_data)
    except (TimeRangeLimitError, TimeRangeLimitsUnavailableError):
        raise
    except (SupersetException, CommandException, ValueError) as e:
        await report_tool_error(
            ctx,
            "Failed to build SQL from form_data",
            e,
            level="warning",
            chart_id=chart.id,
        )
        return internal_error_response(
            ChartError,
            f"Failed to generate SQL for chart {chart.id}",
            e,
            log=False,
            error_type="QueryGenerationFailed",
        )


async def _handle_unsaved_chart_sql(
    form_data_key: str,
    ctx: Context,
    extra_form_data: dict[str, Any] | None = None,
) -> ChartSql | ChartError:
    """Handle SQL retrieval for unsaved charts (form_data_key only)."""
    from superset.utils import json as utils_json

    with event_logger.log_context(action="mcp.get_chart_sql.unsaved_chart_from_cache"):
        await ctx.info(
            "No chart identifier - getting SQL from unsaved chart cache: "
            "form_data_key=%s" % (form_data_key,)
        )
        cached_form_data = _get_cached_form_data(form_data_key)
        if not cached_form_data:
            return ChartError(
                error="No cached chart data found for form_data_key. "
                "The cache may have expired.",
                error_type="NotFound",
            )
        try:
            form_data = utils_json.loads(cached_form_data)
        except (TypeError, ValueError) as e:
            return internal_error_response(
                ChartError,
                "Failed to parse cached form_data",
                e,
                error_type="ParseError",
            )
        if not isinstance(form_data, dict):
            return ChartError(
                error="Cached form_data is not a valid JSON object.",
                error_type="ParseError",
            )
        if two_dataset_error := _two_dataset_sql_error(form_data):
            return two_dataset_error

        try:
            datasource_type: str
            _, datasource_type = resolve_form_data_datasource(form_data, chart=None)
            if datasource_type == "semantic_view":
                return ChartError(
                    error=_SEMANTIC_VIEW_SQL_UNSUPPORTED,
                    error_type="Unsupported",
                )
            return _sql_from_form_data(
                form_data, chart=None, extra_form_data=extra_form_data
            )
        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError):
            raise
        except (SupersetException, CommandException, ValueError) as e:
            await report_tool_error(
                ctx,
                "Failed to generate SQL from form_data",
                e,
                level="warning",
                form_data_key=form_data_key,
            )
            return internal_error_response(
                ChartError,
                "Failed to generate SQL from cached form_data",
                e,
                log=False,
                error_type="QueryGenerationFailed",
            )
