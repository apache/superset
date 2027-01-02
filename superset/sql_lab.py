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
# pylint: disable=consider-using-transaction
import dataclasses
import logging
import sys
import traceback
import uuid
from collections.abc import Callable
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from functools import cache, partial
from sys import getsizeof
from typing import Any, cast, Optional, TYPE_CHECKING, TypeVar, Union

import backoff
import msgpack
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app as app, has_app_context, has_request_context
from flask_babel import gettext as __
from sqlalchemy.exc import InvalidRequestError, PendingRollbackError

from superset import (
    db,
    is_feature_enabled,
    results_backend,
    results_backend_use_msgpack,
    security_manager,
)
from superset.common.db_query_status import FINISHED_QUERY_STATUSES, QueryStatus
from superset.constants import (
    QUERY_CANCEL_KEY,
    QUERY_DISPATCHED_KEY,
    QUERY_EARLY_CANCEL_KEY,
    QUERY_EXECUTED_SCRIPT_KEY,
    QUERY_EXECUTED_SCRIPT_MUTATE_AFTER_SPLIT_KEY,
    QUERY_EXECUTED_SCRIPT_SUBMITTED_KEY,
)
from superset.dataframe import df_to_records
from superset.db_engine_specs import BaseEngineSpec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2RedirectError,
    SupersetDisallowedClientFileTransferException,
    SupersetDisallowedSQLFunctionException,
    SupersetDisallowedSQLTableException,
    SupersetDMLNotAllowedException,
    SupersetErrorException,
    SupersetInvalidCTASException,
    SupersetInvalidCVASException,
    SupersetResultsBackendNotConfigureException,
)
from superset.extensions import celery_app, event_logger
from superset.models.sql_lab import Query
from superset.result_set import fetch_arrow_result, SupersetResultSet
from superset.sql.execution.executor import build_statement_blocks
from superset.sql.execution.utils import (
    _discard_stored_results as _discard_unpublished_results,
    _discard_unreferenced_results,
    _extract_errors,
    commit_query_unless_stopped,
    commit_target_transaction,
    executed_sql_has_mutation,
)
from superset.sql.parse import BaseSQLStatement, CTASMethod, SQLScript, Table
from superset.sqllab.limiting_factor import LimitingFactor
from superset.sqllab.utils import write_ipc_buffer
from superset.superset_typing import FetchedRows
from superset.utils import json
from superset.utils.core import (
    override_user,
    QuerySource,
    zlib_compress,
)
from superset.utils.database import warm_and_release_connection
from superset.utils.dates import now_as_float
from superset.utils.decorators import stats_timing
from superset.utils.rls import (
    apply_rls,
    get_disallowed_tables,
    get_unqualified_table_schemas,
    has_qualified_table_entry,
)

if TYPE_CHECKING:
    from superset.models.core import Database

logger = logging.getLogger(__name__)
BYTES_IN_MB = 1024 * 1024


class SqlLabException(Exception):  # noqa: N818
    pass


class SqlLabSecurityException(SqlLabException):
    pass


class SqlLabQueryStoppedException(SqlLabException):
    pass


def refresh_query_recovering_session(
    query: Query, attribute_names: Optional[list[str]] = None
) -> None:
    """
    Reload ``query`` from the database, recovering a session left unusable by an
    earlier connection failure.

    A dropped connection (e.g. an SSL error) mid-transaction leaves the ORM
    session waiting for a rollback, and the next ``refresh()`` raises
    ``PendingRollbackError``. That would hide the error being handled, so on
    ``PendingRollbackError`` only, roll back and retry once. A healthy session is
    never rolled back, which would discard a ``Query`` that is not yet committed.
    If the rollback itself fails, the original error is raised.
    """
    try:
        db.session.refresh(query, attribute_names=attribute_names)
    except PendingRollbackError:
        try:
            db.session.rollback()
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Failed to roll back session while refreshing query", exc_info=True
            )
            raise
        db.session.refresh(query, attribute_names=attribute_names)


def handle_query_error(
    ex: Exception,
    query: Query,
    payload: Optional[dict[str, Any]] = None,
    prefix_message: str = "",
    unpublished_results_key: Optional[str] = None,
) -> dict[str, Any]:
    """
    Local method handling error while processing the SQL

    :param unpublished_results_key: key of results stored in the results
        backend that no committed query row references; the failed row keeps
        it, or it is deleted if a stop wins
    """
    payload = payload or {}

    with db.session.no_autoflush:
        # The initial read avoids processing an error for an observed stop. The
        # conditional terminal write below also covers stops committed after it.
        refresh_query_recovering_session(query, attribute_names=["status"])
        if query.status == QueryStatus.STOPPED:
            db.session.refresh(query)
            _discard_unreferenced_results(
                query.id, unpublished_results_key, results_backend
            )
            payload.update({"status": QueryStatus.STOPPED})
            return payload

        msg = f"{prefix_message} {str(ex)}".strip()
        query.error_message = msg
        query.tmp_table_name = None
        query.status = QueryStatus.FAILED
        if unpublished_results_key:
            # A rollback after a failed flush drops the pending key.
            query.results_key = unpublished_results_key
        # TODO: re-enable this after updating the frontend to properly display timeout status  # noqa: E501
        # if query.status != QueryStatus.TIMED_OUT:
        #   query.status = QueryStatus.FAILED
        query.end_time = query.end_time or now_as_float()

        errors = _extract_errors(ex, query)
        errors_payload = [dataclasses.asdict(error) for error in errors]
        if errors:
            query.set_extra_json_key("errors", errors_payload)

        payload.update(
            {"status": QueryStatus.FAILED, "error": msg, "errors": errors_payload}
        )
        if app.config.get("SHOW_STACKTRACE"):
            if stacktrace := traceback.format_exc():
                payload["stacktrace"] = stacktrace
        if troubleshooting_link := app.config["TROUBLESHOOTING_LINK"]:
            payload["link"] = troubleshooting_link
        # Acquire the row lock before flushing any failure metadata.
        if not commit_query_unless_stopped(query):
            _discard_unreferenced_results(
                query.id, unpublished_results_key, results_backend
            )
            db.session.commit()
            return {"query_id": query.id, "status": QueryStatus.STOPPED}
        return payload


def get_query_backoff_handler(details: dict[Any, Any]) -> None:
    stats_logger = app.config["STATS_LOGGER"]
    query_id = details["kwargs"]["query_id"]
    stats_logger.incr(f"error_attempting_orm_query_{details['tries'] - 1}")
    logger.warning(
        "Query with id `%s` could not be retrieved, sleeping for a sec before retrying",
        str(query_id),
        exc_info=True,
    )


def get_query_giveup_handler(_: Any) -> None:
    stats_logger = app.config["STATS_LOGGER"]
    stats_logger.incr("error_failed_at_getting_orm_query")


@backoff.on_exception(
    backoff.constant,
    SqlLabException,
    interval=1,
    on_backoff=get_query_backoff_handler,
    on_giveup=get_query_giveup_handler,
    max_tries=5,
)
def get_query(query_id: int) -> Query:
    """attempts to get the query and retry if it cannot"""
    try:
        return db.session.query(Query).filter_by(id=query_id).one()
    except Exception as ex:
        # roll back so a poisoned session (e.g. PendingRollbackError after a
        # failed flush) doesn't fail every subsequent backoff retry identically.
        # Swallow rollback failures so a session/connection too broken to roll
        # back doesn't replace the original exception with one the backoff
        # decorator won't retry on.
        try:
            db.session.rollback()
        except Exception:  # pylint: disable=broad-except
            logger.warning("Failed to roll back session in get_query", exc_info=True)
        raise SqlLabException("Failed at getting query") from ex


# Default timeouts from config.py:
# SQLLAB_TIMEOUT = 30 seconds
# SQLLAB_ASYNC_TIME_LIMIT_SEC = 6 hours
# SQLLAB_HARD_TIMEOUT = SQLLAB_ASYNC_TIME_LIMIT_SEC + 60
@celery_app.task(
    name="sql_lab.get_sql_results",
    time_limit=21660,  # 6 hours + 60 seconds
    soft_time_limit=21600,  # 6 hours
)
def get_sql_results(  # pylint: disable=too-many-arguments
    query_id: int,
    rendered_query: str,
    return_results: bool = True,
    store_results: bool = False,
    username: Optional[str] = None,
    start_time: Optional[float] = None,
    expand_data: bool = False,
    log_params: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Executes the sql query returns the results."""
    # A Celery worker has no originating request, and one is needed to build the
    # OAuth2 redirect URI, so fabricate a request context there. SQL Lab's
    # synchronous executor calls this task directly from inside the authenticated
    # request, where a nested context would replace the real Flask session with an
    # empty one -- breaking RLS clauses whose Jinja macros read ``flask.session``.
    with nullcontext() if has_request_context() else app.test_request_context():
        with (
            override_user(security_manager.find_user(username)),
            db.session.no_autoflush,
        ):
            unpublished_results_key: Optional[str] = None

            def track_results_key(key: Optional[str]) -> None:
                nonlocal unpublished_results_key
                unpublished_results_key = key

            try:
                return execute_sql_statements(
                    query_id,
                    rendered_query,
                    return_results,
                    store_results,
                    start_time=start_time,
                    expand_data=expand_data,
                    log_params=log_params,
                    on_results_key=track_results_key,
                )
            except Exception as ex:  # pylint: disable=broad-except
                if isinstance(ex, OAuth2RedirectError):
                    logger.debug("Query %d: OAuth2 authorization required", query_id)
                else:
                    logger.exception("Query %d: %s", query_id, ex)
                stats_logger = app.config["STATS_LOGGER"]
                stats_logger.incr("error_sqllab_unhandled")
                try:
                    query = get_query(query_id=query_id)
                    return handle_query_error(
                        ex,
                        query,
                        unpublished_results_key=unpublished_results_key,
                    )
                except Exception:
                    # handle_query_error commits last, so the failure was most
                    # likely not recorded. A commit can still apply and raise.
                    _discard_unreferenced_results(
                        query_id, unpublished_results_key, results_backend
                    )
                    raise


S = TypeVar("S", bound=BaseSQLStatement[Any])


def apply_ctas(query: Query, parsed_statement: S) -> S:
    """
    Apply CTAS/CVAS.
    """
    if not query.tmp_table_name:
        # ``start_time`` holds epoch milliseconds, read back as a ``Decimal``.
        start_dttm = datetime.fromtimestamp(
            float(query.start_time) / 1000, tz=timezone.utc
        )
        prefix = f"tmp_{query.user_id}_table"
        query.tmp_table_name = start_dttm.strftime(f"{prefix}_%Y_%m_%d_%H_%M_%S")

    catalog = (
        query.catalog
        if query.database.db_engine_spec.supports_cross_catalog_queries
        else None
    )
    table = Table(query.tmp_table_name, query.tmp_schema_name, catalog)
    method = CTASMethod[query.ctas_method.upper()]

    return parsed_statement.as_create_table(table, method)  # type: ignore[return-value]


def apply_limit(query: Query, parsed_statement: BaseSQLStatement[Any]) -> None:
    """
    Apply limit to the SQL statement.
    """
    sqllab_ctas_no_limit = app.config["SQLLAB_CTAS_NO_LIMIT"]
    sql_max_row = app.config["SQL_MAX_ROW"]

    # Do not apply limit to the CTA queries when SQLLAB_CTAS_NO_LIMIT is set to true
    if parsed_statement.is_mutating() or (
        query.select_as_cta_used and sqllab_ctas_no_limit
    ):
        return

    if sql_max_row and (not query.limit or query.limit > sql_max_row):
        query.limit = sql_max_row

    if query.limit:
        # fetch an extra row to inform user if there are more rows
        cap = query.limit + 1
        method = query.database.db_engine_spec.get_limit_method(query.database)
        current_limit = parsed_statement.get_limit_value()
        if current_limit == query.limit:
            # The statement's own fixed limit is the binding one
            # (``query.limit`` is the smaller of it and the dropdown), so
            # raise it by the probe row instead of capping it away.
            parsed_statement.set_limit_value(cap, method)
        elif query.database.db_engine_spec.engine == "mssql" and current_limit is None:
            # SQL Server cannot wrap a ``TOP ... PERCENT`` / ``WITH TIES``
            # query in a derived table (unnamed or duplicate output
            # columns), and its fetch path loads every row before
            # trimming, so preserving the clause would send the query out
            # uncapped. Keep the old replacement with the fixed cap here,
            # as ``Database.apply_limit_to_sql`` does.
            parsed_statement.set_limit_value(cap, method)
        else:
            # Cap, never enlarge: a smaller fixed limit stays as written,
            # and a non-fixed limit (``WITH TIES``, an expression,
            # ``LIMIT ALL``) is preserved under the cap rather than
            # replaced by it, which would silently change the result set
            # the query asks for. This matches the unified SQL executor
            # and ``Database.apply_limit_to_sql``.
            parsed_statement.cap_limit_value(cap, method)


def _read_sqllab_payload(
    query: Query,
    cursor: Any,
    db_engine_spec: type[BaseEngineSpec],
) -> tuple[Any, Any, bool]:
    """
    Fetch one statement's result as ``(table, None, truncated)`` from Arrow, or
    ``(None, rows, truncated)`` from ``fetch_data``, trimmed to ``query.limit``.

    A limit of 0 means no limit, as on the row path.
    """
    table, truncated = fetch_arrow_result(db_engine_spec, cursor, query.limit or None)
    if table is not None:
        if not truncated:
            query.limiting_factor = LimitingFactor.NOT_LIMITED
        return table, None, truncated

    increased_limit = query.limit + 1 if query.limit else None
    data = db_engine_spec.fetch_data(cursor, increased_limit)
    if query.limit and (
        len(data) > query.limit
        or (
            len(data) == query.limit
            and isinstance(data, FetchedRows)
            and data.truncated
        )
    ):
        # All rows up to the limit are present, even if the engine
        # dropped the extra probe row to stay within its memory cap.
        data = data[: query.limit]
        truncated = True
    elif isinstance(data, FetchedRows) and data.truncated:
        # the engine dropped rows below the limit to save memory
        query.limiting_factor = LimitingFactor.MEMORY
        truncated = True
    else:
        query.limiting_factor = LimitingFactor.NOT_LIMITED
        truncated = False
    return None, data, truncated


def execute_query(  # pylint: disable=too-many-statements, too-many-locals  # noqa: C901
    query: Query,
    cursor: Any,
    log_params: Optional[dict[str, Any]] = None,
) -> SupersetResultSet:
    """Executes a single SQL statement"""
    database: Database = query.database
    db_engine_spec = database.db_engine_spec

    with db_engine_spec.cursor_context(cursor):
        return _execute_query(query, cursor, log_params)


def _execute_query(
    query: Query, cursor: Any, log_params: Optional[dict[str, Any]] = None
) -> SupersetResultSet:
    """Run a statement inside the engine's interruption-safe cursor scope."""
    database = query.database
    db_engine_spec = database.db_engine_spec
    arrow_table = None
    data = None
    truncated = False
    # Read now: once the row is deleted, even `query.id` can't be loaded.
    query_id = query.id
    try:
        log_query = app.config["QUERY_LOGGER"]
        if log_query:
            log_query(
                query.database.sqlalchemy_uri,
                query.executed_sql,
                query.schema,
                __name__,
                security_manager,
                log_params,
            )
        db.session.commit()
        # Eagerly reload query attributes so no lazy-load triggers a new
        # metadata DB connection during the (potentially long) cursor
        # execution. With NullPool each lazy-load opens a fresh connection
        # that stays idle for the query duration; if the query runs longer
        # than the DB's idle_in_transaction_session_timeout the connection
        # is killed, leaving the query stuck in "running" state forever.
        db.session.refresh(query)
        warm_and_release_connection(query, "database")
        with event_logger.log_context(
            action="execute_sql",
            database=database,
            object_ref=__name__,
        ):
            stats_logger = app.config["STATS_LOGGER"]
            with stats_timing("sqllab.query.time_executing_query", stats_logger):
                db_engine_spec.execute_with_cursor(cursor, query.executed_sql, query)

            with stats_timing("sqllab.query.time_fetching_results", stats_logger):
                logger.debug(
                    "Query %d: Fetching data for query object: %s",
                    query.id,
                    str(query.to_dict()),
                )
                arrow_table, data, truncated = _read_sqllab_payload(
                    query, cursor, db_engine_spec
                )
    except SoftTimeLimitExceeded as ex:
        query.status = QueryStatus.TIMED_OUT

        logger.warning("Query %d: Time limit exceeded", query.id)
        logger.debug("Query %d: %s", query.id, ex)
        raise SupersetErrorException(
            SupersetError(
                message=__(
                    "The query was killed after %(sqllab_timeout)s seconds. It might "
                    "be too complex, or the database might be under heavy load.",
                    sqllab_timeout=app.config["SQLLAB_ASYNC_TIME_LIMIT_SEC"],
                ),
                error_type=SupersetErrorType.SQLLAB_TIMEOUT_ERROR,
                level=ErrorLevel.ERROR,
            )
        ) from ex
    except OAuth2RedirectError:
        # user needs to authenticate with OAuth2 in order to run query
        raise
    except Exception as ex:
        # query is stopped in another thread/worker
        # stopping raises expected exceptions which we should skip
        try:
            refresh_query_recovering_session(query)
        except InvalidRequestError:
            # Removing a running query from SQL Lab stops it, then deletes the
            # row, so a row that's gone was stopped too.
            if (
                db.session.query(Query.id).filter_by(id=query_id).one_or_none()
                is not None
            ):
                raise
            raise SqlLabQueryStoppedException() from ex
        if query.status == QueryStatus.STOPPED:
            raise SqlLabQueryStoppedException() from ex

        logger.debug("Query %d: %s", query.id, ex)
        raise SqlLabException(db_engine_spec.extract_error_message(ex)) from ex

    logger.debug("Query %d: Fetching cursor description", query.id)
    if arrow_table is not None:
        return SupersetResultSet.from_arrow(
            arrow_table, db_engine_spec, truncated=truncated
        )
    cursor_description = cursor.description
    return SupersetResultSet(
        data, cursor_description, db_engine_spec, truncated=truncated
    )


def _serialize_payload(
    payload: dict[Any, Any], use_msgpack: Optional[bool] = False
) -> Union[bytes, str]:
    logger.debug("Serializing to msgpack: %r", use_msgpack)
    if use_msgpack:
        return msgpack.dumps(payload, default=json.json_iso_dttm_ser, use_bin_type=True)

    return json.dumps(payload, default=json.json_iso_dttm_ser, ignore_nan=True)


def _serialize_and_expand_data(
    result_set: SupersetResultSet,
    db_engine_spec: BaseEngineSpec,
    use_msgpack: Optional[bool] = False,
    expand_data: bool = False,
) -> tuple[Union[bytes, str], list[Any], list[Any], list[Any]]:
    selected_columns = result_set.columns
    all_columns: list[Any]
    expanded_columns: list[Any]

    if use_msgpack:
        if has_app_context():
            stats_logger = app.config["STATS_LOGGER"]
            with stats_timing(
                "sqllab.query.results_backend_pa_serialization", stats_logger
            ):
                data = write_ipc_buffer(result_set.pa_table).to_pybytes()
        else:
            # No app context, skip stats timing
            data = write_ipc_buffer(result_set.pa_table).to_pybytes()

        # expand when loading data from results backend
        all_columns, expanded_columns = (selected_columns, [])
    else:
        df = result_set.to_pandas_df()
        data = df_to_records(df, convert_decimals=True) or []

        if expand_data:
            all_columns, data, expanded_columns = db_engine_spec.expand_data(
                selected_columns, data
            )
        else:
            all_columns = selected_columns
            expanded_columns = []

    return (data, selected_columns, all_columns, expanded_columns)


def execute_sql_statements(  # noqa: C901
    # pylint: disable=too-many-arguments, too-many-locals, too-many-statements, too-many-branches
    query_id: int,
    rendered_query: str,
    return_results: bool,
    store_results: bool,
    start_time: Optional[float],
    expand_data: bool,
    log_params: Optional[dict[str, Any]],
    on_results_key: Optional[Callable[[Optional[str]], None]] = None,
) -> Optional[dict[str, Any]]:
    """
    Executes the sql query returns the results.

    :param on_results_key: called with the key of results written to the
        results backend, then with None once the query row commits that key
    """
    if store_results and start_time:
        # only asynchronous queries
        stats_logger = app.config["STATS_LOGGER"]
        stats_logger.timing("sqllab.query.time_pending", now_as_float() - start_time)

    query = get_query(query_id=query_id)
    payload: dict[str, Any] = {"query_id": query_id}

    # A stop request may have landed before this worker even started (e.g.
    # the request was queued and the user clicked Stop before a worker
    # picked it up). Honor it here, mirroring the per-block stopped-check
    # further down, instead of unconditionally overwriting it back to
    # RUNNING and dispatching the statement anyway.
    # The guarded RUNNING write below also honors a stop committed after
    # this preliminary read.
    if query.status == QueryStatus.STOPPED:
        payload.update({"status": query.status})
        return payload

    database = query.database
    db_engine_spec = database.db_engine_spec
    db_engine_spec.patch()

    if database.allow_run_async and not results_backend:
        raise SupersetResultsBackendNotConfigureException()

    logger.info("Query %s: Set query to 'running'", str(query_id))
    query.status = QueryStatus.RUNNING
    query.start_running_time = now_as_float()
    if not commit_query_unless_stopped(query):
        db.session.commit()
        return {"query_id": query_id, "status": QueryStatus.STOPPED}

    parsed_script = SQLScript(rendered_query, engine=db_engine_spec.engine)

    disallowed_functions = db_engine_spec.get_disallowed_sql_functions()
    if disallowed_functions and parsed_script.check_functions_present(
        disallowed_functions
    ):
        raise SupersetDisallowedSQLFunctionException(disallowed_functions)

    disallowed_tables = app.config["DISALLOWED_SQL_TABLES"].get(
        db_engine_spec.engine,
        set(),
    )
    rls_enabled = is_feature_enabled("RLS_IN_SQLLAB")

    # Resolve the effective per-query schema once and share it between the
    # denylist check and RLS injection, but only when a control below needs it.
    # Going through the query-aware ``resolve_query_default_schema`` (rather
    # than the static ``get_default_schema``) resolves an unqualified reference
    # to the schema the engine actually uses at runtime -- engines without
    # dynamic-schema support ignore the request's selected schema -- so both
    # controls match the execution path instead of a schema that may never
    # apply.
    #
    # The resolution reads ``rendered_query`` (the text that runs) as-is rather
    # than the query's Jinja source, so the template is not rendered again here.
    effective_schema: str | None = ""
    if disallowed_tables or rls_enabled:
        effective_schema = database.resolve_query_default_schema(
            rendered_query,
            query.schema,
            query.catalog,
            rendered=True,
        )

    # A query without a schema still reads unqualified tables through the
    # connection's search path, so RLS and schema-qualified denylist entries
    # match each against the schema it's read from there. Looking that up connects
    # to the database, so it runs at most once and only when a control needs it.
    table_schemas = cache(
        partial(
            get_unqualified_table_schemas,
            database,
            query.catalog,
            effective_schema,
            parsed_script.statements,
        )
    )

    if disallowed_tables:
        # Report only the denylisted tables actually referenced in the query,
        # honoring schema-qualified entries (e.g. ``information_schema.tables``).
        found_tables = get_disallowed_tables(
            database,
            parsed_script,
            disallowed_tables,
            table_schemas()
            if has_qualified_table_entry(disallowed_tables)
            else effective_schema,
        )
        if found_tables:
            raise SupersetDisallowedSQLTableException(found_tables)

    # Rejected regardless of `allow_dml`: these do host file I/O, not DML.
    if file_transfer_commands := parsed_script.get_client_file_transfer_commands():
        raise SupersetDisallowedClientFileTransferException(file_transfer_commands)

    if parsed_script.has_mutation() and not database.allow_dml:
        raise SupersetDMLNotAllowedException()

    if rls_enabled:
        for statement in parsed_script.statements:
            apply_rls(query.database, query.catalog, table_schemas(), statement)

    if query.select_as_cta:
        # CTAS is valid when the last statement is a SELECT, while CVAS is valid when
        # there is only a single statement which must be a SELECT.
        if (
            query.ctas_method == CTASMethod.TABLE.name
            and not parsed_script.is_valid_ctas()
        ):
            raise SupersetInvalidCTASException()
        if (
            query.ctas_method == CTASMethod.VIEW.name
            and not parsed_script.is_valid_cvas()
        ):
            raise SupersetInvalidCVASException()

        parsed_script.statements[-1] = apply_ctas(  # type: ignore
            query,
            parsed_script.statements[-1],
        )
        query.select_as_cta_used = True

    for statement in parsed_script.statements:
        apply_limit(query, statement)

    # Build the execution blocks, applying `SQL_QUERY_MUTATOR` per
    # `MUTATE_AFTER_SPLIT` (shared with the async path in `celery_task` so the
    # `run_multiple_statements_as_one` × `MUTATE_AFTER_SPLIT` matrix behaves
    # identically in both).
    # Store the script only when the submitted query has several statements, so a
    # statement the mutator adds does not turn a single query into a script. With
    # `MUTATE_AFTER_SPLIT` the export replay applies the mutator to each statement
    # again, so the statements are stored as submitted; otherwise the replay does
    # not mutate, so the effective (already mutated) blocks are stored. Joined on
    # its own line so a trailing `--` comment on a statement cannot swallow the
    # separator.
    statements = [
        statement.format(comments=db_engine_spec.allows_sql_comments)
        for statement in parsed_script.statements
    ]
    parsed_script, blocks = build_statement_blocks(
        parsed_script, db_engine_spec, database
    )
    if len(blocks) > 1 and len(statements) > 1:
        mutate_after_split = bool(app.config["MUTATE_AFTER_SPLIT"])
        replay = statements if mutate_after_split else blocks
        query.set_extra_json_key(QUERY_EXECUTED_SCRIPT_KEY, "\n;\n".join(replay))
        query.set_extra_json_key(
            QUERY_EXECUTED_SCRIPT_SUBMITTED_KEY, "\n;\n".join(statements)
        )
        query.set_extra_json_key(
            QUERY_EXECUTED_SCRIPT_MUTATE_AFTER_SPLIT_KEY, mutate_after_split
        )

    with database.get_raw_connection(
        catalog=query.catalog,
        schema=query.schema,
        source=QuerySource.SQL_LAB,
    ) as conn:
        # Sharing a single connection and cursor across the
        # execution of all statements (if many)
        cursor = conn.cursor()

        cancel_query_id = db_engine_spec.get_cancel_query_id(cursor, query)
        # Record dispatch even without a cancel ID so cancel_query() can
        # distinguish early stop intent from unavailable engine cancellation.
        query.set_extra_json_key(QUERY_DISPATCHED_KEY, True)
        if cancel_query_id is not None:
            query.set_extra_json_key(QUERY_CANCEL_KEY, cancel_query_id)
        db.session.commit()

        block_count = len(blocks)
        executed_blocks: list[str] = []
        for i, block in enumerate(blocks):
            # Check if stopped
            refresh_query_recovering_session(query)
            if query.status == QueryStatus.STOPPED:
                payload.update({"status": query.status})
                return payload

            # Run statement
            msg = __(
                "Running block %(block_num)s out of %(block_count)s",
                block_num=i + 1,
                block_count=block_count,
            )
            logger.info("Query %s: %s", str(query_id), msg)
            query.set_extra_json_key("progress", msg)
            db.session.commit()

            # Hook to allow environment-specific mutation (usually comments) to the SQL.
            # `is_split` reflects whether this block is an individual statement: when
            # the engine runs everything as one block the SQL is not split, otherwise
            # each block is a single split-out statement. This lets `MUTATE_AFTER_SPLIT`
            # decide correctly whether the mutator fires here.
            query.executed_sql = database.mutate_sql_based_on_config(
                block,
                is_split=not db_engine_spec.run_multiple_statements_as_one,
            )
            executed_blocks.append(query.executed_sql)

            try:
                result_set = execute_query(query, cursor, log_params)
            except SqlLabQueryStoppedException:
                payload.update({"status": QueryStatus.STOPPED})
                return payload
            except Exception as ex:  # pylint: disable=broad-except
                msg = str(ex)
                prefix_message = (
                    __(
                        "Block %(block_num)s out of %(block_count)s",
                        block_num=i + 1,
                        block_count=block_count,
                    )
                    if block_count > 1
                    else ""
                )
                payload = handle_query_error(ex, query, payload, prefix_message)
                return payload

        # A recorded Stop discards results even when an autocommit statement
        # has already changed the target database. It cannot undo those effects.
        # The executed text counts too: a per-statement `SQL_QUERY_MUTATOR`
        # can turn a read into a write after the script was classified.
        if (
            parsed_script.has_mutation()
            or query.select_as_cta
            or executed_sql_has_mutation(executed_blocks, db_engine_spec.engine)
        ):
            if not commit_target_transaction(query, conn.commit):
                payload.update({"status": QueryStatus.STOPPED})
                return payload

    # Preserve pending execution metadata without flushing it over a stop.
    # Publication below acquires the row lock before any terminal ORM flush.
    with db.session.no_autoflush:
        db.session.refresh(query, attribute_names=["status"])
        if query.status == QueryStatus.STOPPED:
            db.session.refresh(query)
            payload.update({"status": query.status})
            return payload

    query.rows = result_set.size
    query.progress = 100
    query.set_extra_json_key("progress", None)
    query.set_extra_json_key("columns", result_set.columns)
    if query.select_as_cta:
        query.select_sql = database.select_star(
            Table(query.tmp_table_name, query.tmp_schema_name),
            limit=query.limit,
            show_cols=False,
            latest_partition=False,
        )
    query.end_time = now_as_float()

    use_arrow_data = store_results and cast(bool, results_backend_use_msgpack)
    data, selected_columns, all_columns, expanded_columns = _serialize_and_expand_data(
        result_set, db_engine_spec, use_arrow_data, expand_data
    )

    # TODO: data should be saved separately from metadata (likely in Parquet)
    payload.update(
        {
            "status": QueryStatus.SUCCESS,
            "data": data,
            "columns": all_columns,
            "selected_columns": selected_columns,
            "expanded_columns": expanded_columns,
            "query": query.to_dict(),
        }
    )
    payload["query"]["state"] = QueryStatus.SUCCESS

    stored_key: Optional[str] = None
    if store_results and results_backend:
        key = str(uuid.uuid4())
        payload["query"]["resultsKey"] = key
        logger.info(
            "Query %s: Storing results in results backend, key: %s", str(query_id), key
        )
        stats_logger = app.config["STATS_LOGGER"]
        with stats_timing("sqllab.query.results_backend_write", stats_logger):
            with stats_timing(
                "sqllab.query.results_backend_write_serialization", stats_logger
            ):
                serialized_payload = _serialize_payload(
                    payload, cast(bool, results_backend_use_msgpack)
                )

                # Check the size of the serialized payload
                if sql_lab_payload_max_mb := app.config.get("SQLLAB_PAYLOAD_MAX_MB"):
                    serialized_payload_size = sys.getsizeof(serialized_payload)
                    max_bytes = sql_lab_payload_max_mb * BYTES_IN_MB

                    if serialized_payload_size > max_bytes:
                        logger.info("Result size exceeds the allowed limit.")
                        raise SupersetErrorException(
                            SupersetError(
                                message=f"Result size ({serialized_payload_size / BYTES_IN_MB:.2f} MB) exceeds the allowed limit of {sql_lab_payload_max_mb} MB.",  # noqa: E501
                                error_type=SupersetErrorType.RESULT_TOO_LARGE_ERROR,
                                level=ErrorLevel.ERROR,
                            )
                        )

            cache_timeout = database.cache_timeout
            if cache_timeout is None:
                cache_timeout = app.config["CACHE_DEFAULT_TIMEOUT"]

            compressed = zlib_compress(serialized_payload)
            logger.debug(
                "*** serialized payload size: %i", getsizeof(serialized_payload)
            )
            logger.debug("*** compressed payload size: %i", getsizeof(compressed))

            # Store results in backend and check if write succeeded
            write_success = results_backend.set(key, compressed, cache_timeout)
            if not write_success:
                # Backend write failed - log error and don't set results_key
                logger.error(
                    "Query %s: Failed to store results in backend, key: %s",
                    str(query_id),
                    key,
                )
                stats_logger.incr("sqllab.results_backend.write_failure")
                # Don't set results_key to prevent 410 errors when fetching
                query.results_key = None

                # For async queries (not returning results inline), mark as FAILED
                # because results are inaccessible to the user
                if not return_results:
                    query.status = QueryStatus.FAILED
                    query.error_message = (
                        "Failed to store query results in the results backend. "
                        "Please try again or contact your administrator."
                    )
                    if not commit_query_unless_stopped(query):
                        db.session.commit()
                        return {"query_id": query_id, "status": QueryStatus.STOPPED}
                    raise SupersetErrorException(
                        SupersetError(
                            message=__(
                                "Failed to store query results. Please try again."
                            ),
                            error_type=SupersetErrorType.RESULTS_BACKEND_ERROR,
                            level=ErrorLevel.ERROR,
                        )
                    )
            else:
                # Write succeeded - set results_key in database
                query.results_key = key
                stored_key = key
                if on_results_key:
                    on_results_key(key)
                logger.info(
                    "Query %s: Successfully stored results in backend, key: %s",
                    str(query_id),
                    key,
                )

    if return_results:
        # since we're returning results we need to create non-arrow data
        if use_arrow_data:
            (
                data,
                selected_columns,
                all_columns,
                expanded_columns,
            ) = _serialize_and_expand_data(
                result_set, db_engine_spec, False, expand_data
            )
            payload.update(
                {
                    "data": data,
                    "columns": all_columns,
                    "selected_columns": selected_columns,
                    "expanded_columns": expanded_columns,
                }
            )
        # Check the size of the serialized payload (opt-in logic for return_results)
        if sql_lab_payload_max_mb := app.config.get("SQLLAB_PAYLOAD_MAX_MB"):
            serialized_payload = _serialize_payload(
                payload, cast(bool, results_backend_use_msgpack)
            )
            serialized_payload_size = sys.getsizeof(serialized_payload)
            max_bytes = sql_lab_payload_max_mb * BYTES_IN_MB

            if serialized_payload_size > max_bytes:
                logger.info("Result size exceeds the allowed limit.")
                raise SupersetErrorException(
                    SupersetError(
                        message=f"Result size ({serialized_payload_size / BYTES_IN_MB:.2f} MB) exceeds the allowed limit of {sql_lab_payload_max_mb} MB.",  # noqa: E501
                        error_type=SupersetErrorType.RESULT_TOO_LARGE_ERROR,
                        level=ErrorLevel.ERROR,
                    )
                )

    # A stop that landed during serialization or the results backend write
    # wins unless the target-commit boundary already rejected Stop. The payload
    # must say STOPPED too rather than carry the SUCCESS built above.
    # Reload only the status, without flushing, so the result fields set on
    # the success path above (rows, progress, extra "columns", select_sql,
    # end_time, results_key) stay pending for the commit below.
    with db.session.no_autoflush:
        db.session.refresh(query, attribute_names=["status"])
    if query.status == QueryStatus.STOPPED:
        # Discard the pending success fields, keeping the stop's end time, and
        # delete stored results the stopped row will not reference.
        with db.session.no_autoflush:
            db.session.refresh(query)
        _discard_unpublished_results(query_id, stored_key, results_backend)
        if on_results_key:
            on_results_key(None)
        db.session.commit()
        return {"query_id": query_id, "status": QueryStatus.STOPPED}
    if query.status != QueryStatus.FAILED:
        query.status = QueryStatus.SUCCESS
    if not commit_query_unless_stopped(query):
        _discard_unpublished_results(query_id, stored_key, results_backend)
        if on_results_key:
            on_results_key(None)
        db.session.commit()
        return {"query_id": query_id, "status": QueryStatus.STOPPED}
    if on_results_key:
        on_results_key(None)

    if return_results:
        return payload

    return None


def cancel_query(query: Query) -> bool:
    """
    Cancel a running query.

    Note some engines implicitly handle the cancellation of a query and thus no explicit
    action is required.

    :param query: Query to cancel
    :return: True if query cancelled successfully, False otherwise, including
        when the query finished while the stop was being prepared
    """

    if query.database.db_engine_spec.has_implicit_cancel():
        return True

    # Some databases may need to make preparations for query cancellation
    query.database.db_engine_spec.prepare_cancel_query(query)

    if query.status in FINISHED_QUERY_STATUSES:
        # The query finished while the stop was being prepared, so there is
        # nothing left to cancel and its terminal status must be kept.
        return False

    if query.extra.get(QUERY_EARLY_CANCEL_KEY):
        # Query has been cancelled prior to being able to set the cancel key.
        # This can happen if the query cancellation key can only be acquired after the
        # query has been executed
        return True

    cancel_query_id = query.extra.get(QUERY_CANCEL_KEY)
    if cancel_query_id is None:
        if query.extra.get(QUERY_DISPATCHED_KEY):
            # No engine cancellation is available. This reports only the
            # engine outcome; the caller's committed STOPPED remains accepted.
            return False
        # QueryDAO commits STOPPED before calling this helper. The worker
        # refreshes the row after its dispatch commit and before executing each
        # block, so a stop preceding that refresh prevents dispatch. A stop
        # after the final check can still race with execution; without an engine
        # cancel handle, the statement can finish and its results are discarded.
        # Stage early intent as well, preserving the guarded Trino/Impala path.
        # The caller merges this flag into the stopped row with a guarded write.
        query.set_extra_json_key(QUERY_EARLY_CANCEL_KEY, True)
        return True

    with query.database.get_sqla_engine(
        catalog=query.catalog,
        schema=query.schema,
        source=QuerySource.SQL_LAB,
    ) as engine:
        with closing(engine.raw_connection()) as conn:
            query.database.db_engine_spec.prepare_connection(conn.dbapi_connection)
            with closing(conn.cursor()) as cursor:
                return query.database.db_engine_spec.cancel_query(
                    cursor, query, cancel_query_id
                )
