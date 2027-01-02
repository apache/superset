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
Execute SQL MCP Tool

Tool for executing SQL queries against databases using the unified
Database.execute() API with RLS, template rendering, and security validation.
"""

import logging
import re
from typing import Any, TYPE_CHECKING

import pandas as pd
from fastmcp import Context
from jinja2.exceptions import TemplateError
from superset_core.mcp.decorators import tool, ToolAnnotations
from superset_core.queries.types import (
    CacheOptions,
    QueryOptions,
    QueryResult,
    QueryStatus,
)

from superset.errors import SupersetErrorType
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    SupersetParseError,
    SupersetSecurityException,
    SupersetSyntaxErrorException,
    SupersetTemplateEngineException,
    SupersetTemplateException,
)
from superset.extensions import event_logger
from superset.mcp_service.common.result_evidence import combine_truncation
from superset.mcp_service.sql_lab.schemas import (
    ColumnInfo,
    ExecuteSqlRequest,
    ExecuteSqlResponse,
    StatementData,
    StatementInfo,
)
from superset.mcp_service.utils.oauth2_utils import (
    build_oauth2_redirect_message,
    OAUTH2_CONFIG_ERROR_MESSAGE,
)
from superset.mcp_service.utils.tool_errors import report_tool_error, safe_error
from superset.sql.parse import SQLScript, SQLStatement

if TYPE_CHECKING:
    from superset.models.core import Database

logger = logging.getLogger(__name__)


def _invalid_sql_response() -> ExecuteSqlResponse:
    """Response for SQL that could not be parsed for validation."""
    return ExecuteSqlResponse(
        success=False,
        error=(
            "SQL could not be parsed for security validation. "
            "Please check your SQL syntax and try again."
        ),
        error_type=SupersetErrorType.INVALID_SQL_ERROR.value,
    )


def _malformed_template_response() -> ExecuteSqlResponse:
    """Response for a template jinja2 could not render.

    The same fixed text SQL Lab returns for it, rather than jinja2's own.
    """
    return ExecuteSqlResponse(
        success=False,
        error=(
            "The query contains one or more malformed template parameters. "
            "Please check your query and confirm that all template "
            "parameters are surrounded by double braces, for example, "
            '"{{ ds }}". Then, try running your query again.'
        ),
        error_type=SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR.value,
    )


def _render_failure_response(ex: Exception) -> ExecuteSqlResponse:
    """Response for a query that could not be rendered or parsed.

    Separates the cases the way SQL Lab does
    (``superset/sqllab/query_render.py``). The query runs in none of them.
    """
    from superset.jinja_context import UndefinedTemplateFunctionException

    if isinstance(ex, SupersetTemplateEngineException):
        # The template engine itself failed: a server problem, so its details
        # stay in the server log. Checked before its parent class below.
        logger.error("Template engine failed while rendering query", exc_info=ex)
        return ExecuteSqlResponse(
            success=False,
            error=(
                "The query's template could not be rendered because of a server error."
            ),
            error_type=SupersetErrorType.GENERIC_BACKEND_ERROR.value,
        )
    if isinstance(ex, UndefinedTemplateFunctionException):
        # SQL Lab runs the unrendered SQL in this case. That text was never
        # checked here, so nothing runs.
        return _malformed_template_response()
    if isinstance(ex, SupersetTemplateException):
        # A macro or template expression failed while rendering (a missing
        # key, a value of the wrong type, a table name a macro can't use).
        # That is the query's problem, so the response carries the template
        # error's own message, as SQL Lab's does. The message can quote a value
        # from the template or a custom macro, so ``safe_error`` bounds it and
        # applies the guest rule.
        if not (message := safe_error(ex).message):
            return _malformed_template_response()
        return ExecuteSqlResponse(
            success=False,
            error=message,
            error_type=SupersetErrorType.INVALID_TEMPLATE_PARAMS_ERROR.value,
        )
    # The template processor reports a template that does not compile as a
    # SupersetSyntaxErrorException.
    if isinstance(ex, (TemplateError, SupersetSyntaxErrorException)):
        return _malformed_template_response()
    return _invalid_sql_response()


async def _validate_non_destructive_sql(
    ctx: Context,
    database: Any,
    rendered_sql: str,
    sql_preview: str,
) -> ExecuteSqlResponse | None:
    """Return an error response when SQL cannot safely be executed.

    :param rendered_sql: The rendered SQL that is executed, inspected as-is
    """
    with event_logger.log_context(action="mcp.execute_sql.ddl_check"):
        try:
            script = SQLScript(rendered_sql, database.db_engine_spec.engine)
            if script.has_destructive():
                await ctx.error("Destructive DDL blocked: sql_preview=%r" % sql_preview)
                return ExecuteSqlResponse(
                    success=False,
                    error=(
                        "Destructive DDL statements (DROP, TRUNCATE, ALTER) "
                        "are not allowed through MCP. Use the Superset SQL "
                        "Lab UI for administrative database operations."
                    ),
                    error_type=SupersetErrorType.DML_NOT_ALLOWED_ERROR.value,
                )
        except Exception as parse_err:
            await report_tool_error(
                ctx,
                "DDL pre-check failed to parse SQL, blocking query",
                parse_err,
            )
            return _invalid_sql_response()

    return None


def _round_retry_sql(database: "Database", sql: str, result: QueryResult) -> str | None:
    """Return a single read-only retry for a missing floating-point ROUND.

    Never change successful SQL, replay scripts, or infer which of multiple
    ROUND operands has the type reported by the server. Engine capability and
    the specific missing signature are both required, since a PostgreSQL URI
    can connect to a server whose unqualified DECIMAL defaults to scale zero.
    """
    if (
        result.status != QueryStatus.FAILED
        or database.db_engine_spec.supports_round_numeric_retry is not True
    ):
        return None
    message = result.error_message or ""
    # CONTEXT indicates a function body may have run before the error;
    # replaying the statement could repeat its side effects.
    if "\nCONTEXT:" in message or not (
        match := re.match(
            r"(?:\w+ error: )?function round\((double precision|real), integer\)"
            r" does not exist\b",
            message,
        )
    ):
        return None
    try:
        script = SQLScript(sql, database.db_engine_spec.engine)
        if len(script.statements) != 1 or script.has_mutation():
            return None
        statement = script.statements[0]
        if (
            not isinstance(statement, SQLStatement)
            or not statement.is_select()
            or not statement.cast_round_arguments_to_numeric(
                widen_real=match.group(1) == "real"
            )
        ):
            return None
        return script.format()
    except SupersetParseError:
        return None


def _execute_with_round_retry(
    database: "Database", sql: str, options: QueryOptions, original_sql: str
) -> tuple[QueryResult, str | None]:
    """Execute unchanged SQL first and disclose at most one numeric-cast retry."""
    result = database.execute(sql, options)
    rewritten_sql = None
    if not options.dry_run and (
        rewritten_sql := _round_retry_sql(database, sql, result)
    ):
        result = database.execute(rewritten_sql, options)
        # The retry is a single statement; preserve its actual executed SQL
        # (including RLS/limits) but label the original accurately.
        for statement in result.statements:
            statement.original_sql = original_sql
    return result, rewritten_sql


def _round_retry_warning(*, template_rendered: bool) -> str:
    """Explain retry provenance and the risk of saving rendered template values."""
    warning = (
        "The database rejected floating-point ROUND(value, n). "
        "A single read-only retry cast the value to NUMERIC. "
        "The original attempt and retry have separate query history "
        "entries. rewritten_sql excludes execution-time RLS and limits; "
        "executed_sql includes them."
    )
    if template_rendered:
        warning += (
            " rewritten_sql contains rendered SQL. For templated queries, "
            "saving it freezes template values; apply the numeric cast "
            "to the original template to keep it dynamic."
        )
    return warning


@tool(
    tags=["mutate"],
    class_permission_name="SQLLab",
    method_permission_name="execute_sql_query",
    annotations=ToolAnnotations(
        title="Execute SQL query",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def execute_sql(request: ExecuteSqlRequest, ctx: Context) -> ExecuteSqlResponse:
    """Execute a SQL query against a database with ``{"request": {"database_id": 1, "sql": "SELECT 1"}}``."""  # noqa: E501
    await ctx.info(
        "Starting SQL execution: database_id=%s, timeout=%s, limit=%s, schema=%s"
        % (request.database_id, request.timeout, request.limit, request.schema_name)
    )

    # Log SQL query details (truncated for security)
    sql_preview = request.sql[:100] + "..." if len(request.sql) > 100 else request.sql
    await ctx.debug(
        "SQL query details: sql_preview=%r, sql_length=%s, has_template_params=%s"
        % (
            sql_preview,
            len(request.sql),
            bool(request.template_params),
        )
    )

    logger.info("Executing SQL query on database ID: %s", request.database_id)

    try:
        # Import inside function to avoid initialization issues
        from superset import db, is_feature_enabled
        from superset.models.core import Database
        from superset.sqllab.utils import render_and_authorize_sql

        # Rendered once below; the access check, the DDL guard and execution
        # all use that one rendered text. SQL Lab's ``template_params``
        # defaults to ``{}`` as well, so templates always render.
        template_params = request.template_params or {}

        # 1. Get database and check access
        with event_logger.log_context(action="mcp.execute_sql.db_validation"):
            database = (
                db.session.query(Database).filter_by(id=request.database_id).first()
            )
            if not database:
                await ctx.warning(
                    "Database not found: database_id=%s" % request.database_id
                )
                return ExecuteSqlResponse(
                    success=False,
                    error=(
                        f"Database with ID {request.database_id} not found."
                        " Use list_databases to get valid database IDs."
                    ),
                    error_type=SupersetErrorType.DATABASE_NOT_FOUND_ERROR.value,
                )

            # Authorize through the same entry point as the SQL Lab
            # execution path (``superset/sqllab/validators.py``), so both
            # surfaces scope a query the same way: it covers database-level
            # access and, for a user without it, requires every table the
            # query references to resolve to a dataset they are granted.
            # The template is rendered once here, and the rendered text is
            # what gets checked, inspected and executed below.
            try:
                rendered_sql = render_and_authorize_sql(
                    database,
                    request.sql,
                    template_params,
                    catalog=request.catalog,
                    schema=request.schema_name,
                )
            except SupersetSecurityException as ex:
                await ctx.warning(
                    "Access denied for query on database: %s" % database.database_name
                )
                return ExecuteSqlResponse(
                    success=False,
                    error=ex.error.message,
                    error_type=ex.error.error_type.value,
                )
            except (
                SupersetParseError,
                SupersetSyntaxErrorException,
                SupersetTemplateException,
                TemplateError,
            ) as ex:
                # Rendering and checking the query parses it, so malformed
                # Jinja or SQL surfaces here.
                await ctx.error("Query could not be rendered or parsed for validation")
                return _render_failure_response(ex)

        # 2. Block destructive DDL (DROP, TRUNCATE, ALTER)
        # Fail-closed: if parsing fails, block the query rather than
        # allowing potentially destructive SQL to bypass the check.
        if validation_error := await _validate_non_destructive_sql(
            ctx, database, rendered_sql, sql_preview
        ):
            return validation_error

        # 3. Build QueryOptions and execute query
        cache_opts = CacheOptions(force_refresh=True) if request.force_refresh else None
        # Ask for one row past an explicit limit: the executor caps the SQL at
        # the limit it is given, so only a row past the caller's limit proves
        # the result was cut. A dry run shows the SQL at the caller's limit.
        probe = request.limit is not None and not request.dry_run
        options = QueryOptions(
            catalog=request.catalog,
            schema=request.schema_name,
            limit=request.limit + 1 if probe and request.limit else request.limit,
            timeout_seconds=request.timeout,
            # Already rendered above: ``None`` executes the text as-is.
            template_params=None,
            dry_run=request.dry_run,
            cache=cache_opts,
        )

        # 4. Execute query
        with event_logger.log_context(action="mcp.execute_sql.query_execution"):
            result, rewritten_sql = _execute_with_round_retry(
                database, rendered_sql, options, request.sql
            )

        # 5. Convert to MCP response format
        with event_logger.log_context(action="mcp.execute_sql.response_conversion"):
            last_truncated = _resolve_row_probe(result, request.limit, probe)
            response = _convert_to_response(
                result,
                last_truncated=last_truncated,
                row_limit=_effective_row_limit(request.limit),
            )
            if rewritten_sql:
                response.rewritten_sql = rewritten_sql
                response.sql_rewrite_warning = _round_retry_warning(
                    template_rendered=rendered_sql != request.sql
                )

        # Surface a warning when template_params is supplied but Jinja
        # rendering is disabled — otherwise the params are silently dropped.
        if request.template_params and not is_feature_enabled(
            "ENABLE_TEMPLATE_PROCESSING"
        ):
            response.template_warning = (
                "template_params was supplied but Jinja2 rendering is "
                "disabled on this Superset instance "
                "(ENABLE_TEMPLATE_PROCESSING feature flag is off). "
                "Template variables in the SQL were NOT substituted; "
                "the query was executed with literal '{{ var }}' placeholders."
            )
            await ctx.warning(
                "template_params supplied but ENABLE_TEMPLATE_PROCESSING is off"
            )

        await _log_execution_result(response, ctx)

        return response

    except OAuth2RedirectError as ex:
        await ctx.warning(
            "Database requires OAuth authentication: database_id=%s"
            % request.database_id
        )
        return ExecuteSqlResponse(
            success=False,
            query_id=ex.query_id,
            error=build_oauth2_redirect_message(ex),
            error_type=SupersetErrorType.OAUTH2_REDIRECT.value,
        )
    except OAuth2Error as ex:
        await ctx.error(
            "OAuth2 configuration/flow error: database_id=%s" % request.database_id
        )
        return ExecuteSqlResponse(
            success=False,
            query_id=ex.query_id,
            error=OAUTH2_CONFIG_ERROR_MESSAGE,
            error_type=SupersetErrorType.OAUTH2_REDIRECT_ERROR.value,
        )
    except Exception as e:
        await report_tool_error(
            ctx,
            "SQL execution failed",
            e,
            database_id=request.database_id,
        )
        raise


async def _log_execution_result(
    response: ExecuteSqlResponse,
    ctx: Context,
) -> None:
    """Log the outcome of an SQL execution."""
    if response.success:
        await ctx.info(
            "SQL execution completed successfully: rows_returned=%s, "
            "execution_time=%s"
            % (
                response.row_count,
                response.execution_time,
            )
        )
    else:
        await ctx.info(
            "SQL execution failed: error=%s, error_type=%s"
            % (response.error, response.error_type)
        )


def _cached_rows(data: Any) -> list[Any]:
    """Unwrap cached rows before probing or validating the response."""
    if isinstance(data, bytes):
        from superset.utils import json as json_utils

        try:
            data = json_utils.loads(data)
        except (ValueError, UnicodeDecodeError):
            data = []

    if isinstance(data, dict):
        data = data.get("data", [data])
    return data if isinstance(data, list) else [data]


def _data_to_statement_data(data: Any) -> StatementData:
    """Convert statement data (DataFrame, list, dict, bytes) to StatementData.

    When results come from cache, data may be a dict/list/bytes instead of
    a pandas DataFrame. This function handles all cases defensively.
    """
    if isinstance(data, pd.DataFrame):
        rows_data = data.to_dict(orient="records")
        return StatementData(
            rows=rows_data,
            columns=[
                ColumnInfo(name=col, type=str(data[col].dtype)) for col in data.columns
            ],
        )
    if isinstance(data, (dict, list, bytes)):
        rows_data = _cached_rows(data)
    else:
        rows_data = [{"value": str(data)}]

    col_names = list(rows_data[0].keys()) if rows_data else []
    return StatementData(
        rows=rows_data,
        columns=[ColumnInfo(name=col, type="object") for col in col_names],
    )


def _sql_max_row() -> int | None:
    """The server's cap on rows an explicit limit can return, if any."""
    from flask import current_app

    return current_app.config.get("SQL_MAX_ROW") or None


def _effective_row_limit(limit: int | None) -> int | None:
    """The caller's limit after the server's SQL_MAX_ROW cap."""
    if limit is None:
        return None
    sql_max_row = _sql_max_row()
    return min(limit, sql_max_row) if sql_max_row else limit


def _resolve_row_probe(
    result: QueryResult, limit: int | None, probed: bool
) -> bool | None:
    """Trim the probe row from the limited statement and return its truncation.

    Only the last statement is limited. ``True``: a row past ``limit`` came
    back (it is dropped) or the engine's fetch cap omitted rows. ``False``:
    every row is returned. ``None``: the result filled a limit nothing could
    probe past (SQL_MAX_ROW at or below ``limit``), so it may be cut.
    """
    if result.status != QueryStatus.SUCCESS or not result.statements:
        return False
    statement = result.statements[-1]
    data: Any = statement.data
    if data is None or limit is None:
        return bool(statement.truncated)
    if isinstance(data, (dict, bytes)):
        data = _cached_rows(data)
    if not isinstance(data, (pd.DataFrame, list)):
        return bool(statement.truncated)
    rows = len(data)
    if probed and rows > limit:
        statement.data = (
            data.iloc[:limit] if isinstance(data, pd.DataFrame) else data[:limit]
        )
        statement.row_count = limit
        statement.truncated = True
        return True
    if statement.truncated:
        return True
    # The executor caps the SQL at min(probe limit, SQL_MAX_ROW). When the
    # server cap is at or below the caller's limit it absorbs the probe row.
    reachable = limit + 1 if probed else limit
    if (sql_max_row := _sql_max_row()) is not None:
        reachable = min(reachable, sql_max_row)
    if reachable <= limit and rows >= reachable:
        return None
    return False


_FROM_RESULT: Any = object()


def _convert_to_response(
    result: QueryResult,
    *,
    last_truncated: Any = _FROM_RESULT,
    row_limit: int | None = None,
) -> ExecuteSqlResponse:
    """Convert QueryResult to ExecuteSqlResponse."""
    if result.status != QueryStatus.SUCCESS:
        return ExecuteSqlResponse(
            success=False,
            query_id=result.query_id,
            error=(
                "Query was stopped"
                if result.status == QueryStatus.STOPPED
                else result.error_message
            ),
            error_type=result.status.value,
        )

    # Build statement info list, including per-statement row data
    # for data-bearing statements (e.g., SELECT).
    statements: list[StatementInfo] = []
    data_bearing_count = 0

    last_index = len(result.statements) - 1
    for index, stmt in enumerate(result.statements):
        stmt_data: StatementData | None = None
        if stmt.data is not None:
            stmt_data = _data_to_statement_data(stmt.data)
            data_bearing_count += 1

        statements.append(
            StatementInfo(
                original_sql=stmt.original_sql,
                executed_sql=(
                    stmt.executed_sql
                    if stmt.executed_sql != stmt.original_sql
                    else None
                ),
                row_count=stmt.row_count,
                truncated=(
                    last_truncated
                    if index == last_index
                    and stmt.data is not None
                    and last_truncated is not _FROM_RESULT
                    else stmt.truncated
                ),
                execution_time_ms=stmt.execution_time_ms,
                data=stmt_data,
            )
        )

    # Top-level rows/columns come from the last data-bearing statement
    # for backward compatibility.
    rows: list[dict[str, Any]] | None = None
    columns: list[ColumnInfo] | None = None
    row_count: int | None = None
    affected_rows: int | None = None

    data_truncation = [stmt.truncated for stmt in statements if stmt.data is not None]
    last_data_stmt = None
    result_statement_index = None
    for index in range(len(statements) - 1, -1, -1):
        stmt = statements[index]
        if stmt.data is not None:
            last_data_stmt = stmt
            result_statement_index = index
            break

    if last_data_stmt is not None and last_data_stmt.data is not None:
        rows = last_data_stmt.data.rows
        columns = last_data_stmt.data.columns
        row_count = len(last_data_stmt.data.rows)
        # Keep the promoted result only at the top level, not in both places.
        last_data_stmt.data = None
    elif result.statements:
        # DML-only query
        last_stmt = result.statements[-1]
        affected_rows = last_stmt.row_count

    # Warn when multiple data-bearing statements exist so the LLM
    # knows to inspect the statements array for all results.
    multi_statement_warning: str | None = None
    if data_bearing_count > 1:
        multi_statement_warning = (
            f"This query contained {data_bearing_count} "
            "data-bearing statements. "
            "The top-level rows/columns contain only the "
            "last data-bearing statement's results. "
            "Earlier results are in the 'data' field of the "
            "'statements' array; the last data-bearing statement's "
            "'data' is null to avoid duplicating the top-level result."
        )

    return ExecuteSqlResponse(
        success=True,
        query_id=result.query_id,
        rows=rows,
        columns=columns,
        row_count=row_count,
        row_limit=row_limit,
        # Only row-returning statements can be cut; DML returns no rows.
        truncated=combine_truncation(data_truncation) if data_truncation else False,
        affected_rows=affected_rows,
        execution_time=(
            result.total_execution_time_ms / 1000
            if result.total_execution_time_ms is not None
            else None
        ),
        statements=statements,
        result_statement_index=result_statement_index,
        multi_statement_warning=multi_statement_warning,
    )
