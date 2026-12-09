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
from typing import Any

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
    SupersetTemplateException,
)
from superset.extensions import event_logger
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
from superset.mcp_service.utils.tool_errors import report_tool_error
from superset.sql.parse import SQLScript

logger = logging.getLogger(__name__)


def _invalid_sql_response() -> ExecuteSqlResponse:
    """Response for SQL that could not be rendered or parsed for validation."""
    return ExecuteSqlResponse(
        success=False,
        error=(
            "SQL could not be parsed for security validation. "
            "Please check your SQL syntax and try again."
        ),
        error_type=SupersetErrorType.INVALID_SQL_ERROR.value,
    )


async def _validate_non_destructive_sql(
    ctx: Context,
    database: Any,
    sql_preview: str,
    sql: str,
) -> ExecuteSqlResponse | None:
    """Return an error response when the SQL about to run is destructive.

    ``sql`` is already rendered. Rendering again could inspect a different
    string than the one execution will use.
    """
    with event_logger.log_context(action="mcp.execute_sql.ddl_check"):
        try:
            # ``sql`` is the text execution will run. Parsing it here, rather
            # than rendering again, keeps the guard on that same string.
            script = SQLScript(sql, database.db_engine_spec.engine)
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


async def _authorize_rendered_sql(
    ctx: Context,
    database: Any,
    request: ExecuteSqlRequest,
    template_params: dict[str, Any],
    security_manager: Any,
) -> str | ExecuteSqlResponse:
    """Render once and authorize that SQL.

    The source check renders independently. A template that does not always
    produce the same SQL can name a table that check never saw. The check
    parses the rendered text with ``already_rendered`` and does not render
    Jinja again. ``database.execute`` then runs that same text with
    ``template_params=None``, which also skips rendering.
    """
    from superset.jinja_context import get_template_processor
    from superset.sqllab.utils import requires_dataset_match

    try:
        template_processor = get_template_processor(database=database)
        # Partition macros resolve unqualified names against the request's
        # catalog and schema, the same way ``SQLExecutor._render_sql_template``
        # does. Execution below skips rendering, so this is the only render.
        template_processor.set_default_location(request.catalog, request.schema_name)
        rendered_sql = template_processor.process_template(
            request.sql, **template_params
        )
    except (TemplateError, SupersetTemplateException):
        await ctx.error("Query could not be rendered")
        return _invalid_sql_response()

    try:
        security_manager.raise_for_access(
            database=database,
            sql=rendered_sql,
            catalog=request.catalog,
            schema=request.schema_name,
            template_params=None,
            force_dataset_match=requires_dataset_match(),
            allow_editorship=False,
            reject_unscoped_sql=True,
            already_rendered=True,
        )
    except SupersetSecurityException as ex:
        await ctx.warning(
            "Access denied for rendered query on database: %s" % database.database_name
        )
        return ExecuteSqlResponse(
            success=False,
            error=ex.error.message,
            error_type=ex.error.error_type.value,
        )
    except (SupersetParseError, SupersetTemplateException, TemplateError):
        await ctx.error("Rendered query could not be parsed for access")
        return _invalid_sql_response()

    return rendered_sql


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
    """Execute SQL query against database using the unified Database.execute() API."""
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
        from superset import db, is_feature_enabled, security_manager
        from superset.models.core import Database
        from superset.sqllab.utils import requires_dataset_match

        # Normalize None to {} so a template is always rendered before
        # execution. An omitted param must not skip rendering: a template
        # that hides a table from one renderer would otherwise be authorized
        # in its rendered form and executed raw.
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
            # surfaces scope a query the same way, including
            # ``SQLLAB_REQUIRE_DATASET_MATCH``.
            try:
                security_manager.raise_for_access(
                    database=database,
                    sql=request.sql,
                    catalog=request.catalog,
                    schema=request.schema_name,
                    template_params=template_params,
                    force_dataset_match=requires_dataset_match(),
                    allow_editorship=False,
                    reject_unscoped_sql=True,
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
            except (SupersetParseError, SupersetTemplateException, TemplateError):
                # Authorising a query the user has no database-wide grant on
                # means rendering and parsing it, so malformed Jinja or SQL can
                # surface here rather than in the DDL pre-check below.
                await ctx.error("Query could not be parsed for access validation")
                return _invalid_sql_response()

            rendered_sql = await _authorize_rendered_sql(
                ctx, database, request, template_params, security_manager
            )
            if isinstance(rendered_sql, ExecuteSqlResponse):
                return rendered_sql

        # 2. Block destructive DDL (DROP, TRUNCATE, ALTER)
        # Fail-closed: if parsing fails, block the query rather than
        # allowing potentially destructive SQL to bypass the check.
        if validation_error := await _validate_non_destructive_sql(
            ctx, database, sql_preview, rendered_sql
        ):
            return validation_error

        # 3. Build QueryOptions and execute query
        cache_opts = CacheOptions(force_refresh=True) if request.force_refresh else None
        options = QueryOptions(
            catalog=request.catalog,
            schema=request.schema_name,
            limit=request.limit,
            timeout_seconds=request.timeout,
            template_params=None,
            dry_run=request.dry_run,
            cache=cache_opts,
        )

        # 4. Execute the SQL authorized above, without rendering again.
        with event_logger.log_context(action="mcp.execute_sql.query_execution"):
            result = database.execute(rendered_sql, options)

        # 5. Convert to MCP response format
        with event_logger.log_context(action="mcp.execute_sql.response_conversion"):
            response = _convert_to_response(result)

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


def _data_to_statement_data(data: Any) -> StatementData:
    """Convert statement data (DataFrame, list, dict, bytes) to StatementData.

    When results come from cache, data may be a dict/list/bytes instead of
    a pandas DataFrame. This function handles all cases defensively.
    """
    from superset.utils import json as json_utils

    if isinstance(data, list):
        rows_data = data
    elif isinstance(data, dict):
        rows_data = data.get("data", [data])
        if not isinstance(rows_data, list):
            rows_data = [rows_data]
    elif isinstance(data, pd.DataFrame):
        rows_data = data.to_dict(orient="records")
        return StatementData(
            rows=rows_data,
            columns=[
                ColumnInfo(name=col, type=str(data[col].dtype)) for col in data.columns
            ],
        )
    elif isinstance(data, bytes):
        try:
            decoded = json_utils.loads(data)
            rows_data = decoded if isinstance(decoded, list) else [decoded]
        except (ValueError, UnicodeDecodeError):
            rows_data = []
    else:
        rows_data = [{"value": str(data)}]

    col_names = list(rows_data[0].keys()) if rows_data else []
    return StatementData(
        rows=rows_data,
        columns=[ColumnInfo(name=col, type="object") for col in col_names],
    )


def _convert_to_response(result: QueryResult) -> ExecuteSqlResponse:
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

    for stmt in result.statements:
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
                truncated=stmt.truncated,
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

    last_data_stmt = None
    for stmt in reversed(statements):
        if stmt.data is not None:
            last_data_stmt = stmt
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
        affected_rows=affected_rows,
        execution_time=(
            result.total_execution_time_ms / 1000
            if result.total_execution_time_ms is not None
            else None
        ),
        statements=statements,
        multi_statement_warning=multi_statement_warning,
    )
