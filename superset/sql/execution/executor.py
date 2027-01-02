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
SQL Executor implementation for Database.execute() and execute_async().

This module provides the SQLExecutor class that implements the query execution
methods defined in superset_core.api.models.Database.

Implementation Features
-----------------------

Query Preparation (applies to both sync and async):
- Jinja2 template rendering (via template_params in QueryOptions)
- SQL mutation via SQL_QUERY_MUTATOR config hook
- DML permission checking (requires database.allow_dml=True for DML)
- Disallowed functions checking via DISALLOWED_SQL_FUNCTIONS config
- Row-level security (RLS) via AST transformation (always applied)
- Result limit application via SQL_MAX_ROW config
- Catalog/schema resolution and validation

Synchronous Execution (execute):
- Multi-statement SQL parsing and execution
- Progress tracking via Query model
- Result caching via cache_manager.data_cache
- Query logging via QUERY_LOGGER config hook
- Timeout protection via SQLLAB_TIMEOUT config
- Dry run mode (returns transformed SQL without execution)

Asynchronous Execution (execute_async):
- Celery task submission for background execution
- Security validation before submission
- Query model creation with PENDING status
- Result caching check (returns cached if available)
- Background execution with timeout via SQLLAB_ASYNC_TIME_LIMIT_SEC
- Results stored in results backend for retrieval
- Handle-based progress tracking and cancellation

See Database.execute() and Database.execute_async() docstrings in
superset_core.api.models for the public API contract.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import time
import uuid
from datetime import datetime
from decimal import DecimalException
from typing import Any, cast, NoReturn, TYPE_CHECKING

import msgpack
import pandas as pd
import pyarrow as pa
from flask import current_app as app, g, has_app_context
from flask_babel import gettext as __
from flask_caching.backends import NullCache
from jinja2.exceptions import TemplateError

from superset import db
from superset.db_engine_specs.base import TIME_LIMIT_EXCEPTIONS
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    QueryStoppedException,
    SupersetDMLNotAllowedException,
    SupersetErrorException,
    SupersetParseError,
    SupersetSecurityException,
    SupersetTemplateException,
    SupersetTimeoutException,
)
from superset.extensions import cache_manager
from superset.sql.execution.serialization import deserialize_nested_columns
from superset.sql.parse import SQLScript
from superset.superset_typing import FetchedRows
from superset.utils import core as utils, json
from superset.utils.dates import now_as_float
from superset.utils.hashing import hash_from_str

if TYPE_CHECKING:
    from superset_core.queries.types import (
        AsyncQueryHandle,
        QueryOptions,
        QueryResult,
        QueryStatus,
        StatementResult,
    )

    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.models.core import Database
    from superset.models.sql_lab import Query
    from superset.result_set import SupersetResultSet
    from superset.utils.rls import RLSSchema

logger = logging.getLogger(__name__)


def _raise_all_statements_stripped() -> NoReturn:
    """Raise a clean error for a mutator that stripped a query down to nothing."""
    raise SupersetErrorException(
        SupersetError(
            message=__(
                "The SQL query mutator removed all executable "
                "statements from this query."
            ),
            error_type=SupersetErrorType.INVALID_SQL_ERROR,
            level=ErrorLevel.ERROR,
        )
    )


def _raise_no_executable_statements() -> NoReturn:
    """Raise a clean error for a query that has no executable statements."""
    raise SupersetErrorException(
        SupersetError(
            message=__("The query contains no executable statements."),
            error_type=SupersetErrorType.INVALID_SQL_ERROR,
            level=ErrorLevel.ERROR,
        )
    )


def _has_executable_statements(sql: str, engine: str) -> bool:
    """Best-effort check that mutated SQL still contains executable statements."""
    try:
        return bool(SQLScript(sql, engine=engine).statements)
    except SupersetParseError:
        # A mutator may emit engine-specific SQL our parser can't handle; the
        # database itself is the authority on validity in that case.
        return True


def _check_regenerated_blocks(
    blocks: list[str],
    engine: str,
    validated_mutation_count: int,
) -> None:
    """
    Reject blocks that re-parse into more mutating statements than validated.

    The blocks are always text Superset itself regenerated with ``format()``
    (never raw ``SQL_QUERY_MUTATOR`` output), so a block that cannot be
    re-parsed is a real problem and fails closed, surfaced as the parse error
    it is.

    :raises SupersetDMLNotAllowedException: if the blocks hold more mutating
        statements than ``validated_mutation_count``
    :raises SupersetParseError: if a block cannot be re-parsed (fail closed)
    """
    regenerated_mutation_count = 0
    for block in blocks:
        # Text we regenerated ourselves must re-parse; fail closed if it does not.
        reparsed = SQLScript(block, engine=engine)
        regenerated_mutation_count += reparsed.mutation_count()
    if regenerated_mutation_count > validated_mutation_count:
        raise SupersetDMLNotAllowedException()


def build_statement_blocks(
    parsed_script: SQLScript,
    db_engine_spec: type[BaseEngineSpec],
    database: Database,
    validated_mutation_count: int | None = None,
) -> tuple[SQLScript, list[str]]:
    """
    Build the SQL blocks to execute from a parsed script, applying
    ``SQL_QUERY_MUTATOR`` according to ``MUTATE_AFTER_SPLIT``.

    Some databases (like BigQuery and Kusto) do not persist state across multiple
    statements if they're run separately (especially when using `NullPool`), so the
    query runs as a single joined block when the engine spec requires it; otherwise
    each statement becomes its own block. Shared by the sync (``sql_lab``) and
    async (``celery_task``) SQL Lab paths so the
    ``run_multiple_statements_as_one`` × ``MUTATE_AFTER_SPLIT`` matrix behaves
    identically in both.

    Returns the (possibly re-parsed) script and the blocks to execute.

    :param validated_mutation_count: how many mutating statements the up-front
        gate actually validated. The async path parses this function's
        ``parsed_script`` from text it already regenerated with ``format()``,
        so a statement that regeneration surfaced is already in
        ``parsed_script`` and recomputing the baseline here would miss it.
        Callers that ran the gate on the pre-regeneration script pass the count
        it saw so the re-check compares against that honest baseline; when
        ``None`` the baseline is taken from ``parsed_script`` (the caller parsed
        it straight from the rendered query, with no regeneration in between).
    :raises SupersetErrorException: if the query has no executable
        statements, or if the mutator strips the query down to nothing
        executable (e.g. only comments/whitespace)
    :raises SupersetDMLNotAllowedException: if regenerating the parsed script
        into the text that will actually be executed introduces a mutating
        statement that the up-front statement-type gate never saw, while the
        database does not allow DML
    :raises SupersetParseError: if a regenerated block cannot be re-parsed for
        that check (fail closed)
    """
    if not parsed_script.statements:
        _raise_no_executable_statements()

    # The caller's statement-type gate validated the pre-regeneration script,
    # but the engine executes the regenerated blocks built below. Record how
    # many statements were validated as mutating (an approved CTAS legitimately
    # has one) so the re-check only rejects regeneration that *adds* a mutating
    # statement.
    if validated_mutation_count is None:
        validated_mutation_count = parsed_script.mutation_count()

    # Re-check the text Superset itself regenerates, before `SQL_QUERY_MUTATOR`
    # is applied below: `format()` can turn a validated statement into text that
    # re-parses into additional mutating statements (e.g. `SELECT ... INTO t`
    # round-tripping into `CREATE TABLE t AS ...`, or a collapsed doubled quote
    # re-opening a literal). Checking our own per-statement regeneration keeps
    # this strict and gives the same result across the whole
    # `run_multiple_statements_as_one` x `MUTATE_AFTER_SPLIT` matrix, and leaves
    # statements the mutator legitimately adds (e.g. a prepended `SET ROLE`,
    # #47339) untouched. Skipped when the database allows DML.
    if not database.allow_dml:
        _check_regenerated_blocks(
            [
                statement.format(comments=db_engine_spec.allows_sql_comments)
                for statement in parsed_script.statements
            ],
            db_engine_spec.engine,
            validated_mutation_count,
        )

    blocks: list[str]
    if db_engine_spec.run_multiple_statements_as_one:
        if app.config["MUTATE_AFTER_SPLIT"]:
            # These engines never actually execute statements individually, so
            # the per-block mutation call at execution time (whose `is_split` is
            # always `False` here) would never fire. Mutate each statement here,
            # before joining them into the single block this engine requires, so
            # `MUTATE_AFTER_SPLIT=True` still applies the mutator per statement.
            joined_block = ";\n".join(
                database.mutate_sql_based_on_config(
                    statement.format(comments=db_engine_spec.allows_sql_comments),
                    is_split=True,
                )
                for statement in parsed_script.statements
            )
            if not _has_executable_statements(joined_block, db_engine_spec.engine):
                _raise_all_statements_stripped()
            blocks = [joined_block]
        else:
            blocks = [parsed_script.format(comments=db_engine_spec.allows_sql_comments)]
    else:
        if not app.config["MUTATE_AFTER_SPLIT"]:
            # `MUTATE_AFTER_SPLIT=False` means the mutator should see the whole,
            # un-split query, but this engine executes statements individually.
            # Mutate the whole block up front and re-parse it, so the
            # per-statement split below (and the per-block mutation call at
            # execution time, which is a no-op here since its `is_split=True` no
            # longer matches the config) operate on the already-mutated SQL.
            mutated_sql: str = database.mutate_sql_based_on_config(
                parsed_script.format(comments=db_engine_spec.allows_sql_comments),
                is_split=False,
            )
            parsed_script = SQLScript(mutated_sql, engine=db_engine_spec.engine)
            if not parsed_script.statements:
                _raise_all_statements_stripped()
        blocks = [
            statement.format(comments=db_engine_spec.allows_sql_comments)
            for statement in parsed_script.statements
        ]

    return parsed_script, blocks


class _LimitedCursor:
    """Bound cumulative cursor reads without bypassing engine fetch processing."""

    def __init__(self, cursor: Any, limit: int) -> None:
        """Wrap a cursor with a shared budget for all row-reading methods."""
        self._cursor = cursor
        self._remaining = limit

    def __getattr__(self, name: str) -> Any:
        """Delegate metadata and driver-specific methods to the real cursor."""
        return getattr(self._cursor, name)

    def __setattr__(self, name: str, value: Any) -> None:
        """
        Write driver state, such as a closed flag, to the real cursor.

        A flag left on the wrapper would be invisible to the driver when the
        caller closes the real cursor.
        """
        if name in {"_cursor", "_remaining"}:
            object.__setattr__(self, name, value)
        else:
            setattr(self._cursor, name, value)

    def fetchmany(self, size: int | None = None) -> list[Any]:
        """Read no more than the remaining budget, including across batches."""
        size = self.arraysize if size is None else size
        size = max(0, min(size, self._remaining))
        # Some drivers interpret zero as unbounded, so do not call them at all.
        if not size:
            return []
        rows = self._cursor.fetchmany(size)
        self._remaining -= len(rows)
        return rows

    def check_truncated(self, db_engine_spec: type[BaseEngineSpec]) -> bool:
        """
        Probe one extra row using the engine's fetch and error handling.

        The rows within the budget are already materialized, so a failed probe
        reports the result as possibly partial instead of discarding them.
        Time limits and an engine's stop signal must propagate instead of
        becoming a partial result.
        """
        if self._remaining != 0:
            return False
        try:
            return bool(db_engine_spec.fetch_data(_LimitedCursor(self._cursor, 1)))
        except (*TIME_LIMIT_EXCEPTIONS, QueryStoppedException):
            raise
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Truncation probe failed; reporting the result as partial",
                exc_info=True,
            )
            return True

    def fetchall(self) -> list[Any]:
        """
        Translate an unbounded read into bounded driver fetches.

        PEP 249 lets `fetchmany` return fewer rows than requested before the
        result is exhausted, so keep reading until the budget is spent or a
        batch comes back empty.
        """
        rows: list[Any] = []
        while batch := self.fetchmany(self._remaining):
            rows.extend(batch)
        return rows

    def fetchone(self) -> Any:
        """Read one row only if budget remains."""
        rows = self.fetchmany(1)
        return rows[0] if rows else None

    def __iter__(self) -> _LimitedCursor:
        """Iterate through the same bounded read path."""
        return self

    def __next__(self) -> Any:
        """Stop iteration when the result or row budget is exhausted."""
        if (row := self.fetchone()) is None:
            raise StopIteration
        return row


def _mutate_statement(database: Database, statement: str, is_split: bool) -> str:
    """
    Apply the SQL mutator and reject a statement it emptied.

    :param database: Database model to execute against
    :param statement: Statement to mutate
    :param is_split: Whether `statement` is an individual split-out statement
    :returns: The SQL to execute
    :raises SupersetErrorException: If nothing executable remains
    """
    stmt_sql = database.mutate_sql_based_on_config(statement, is_split=is_split)
    if not _has_executable_statements(stmt_sql, database.db_engine_spec.engine):
        # A `SQL_QUERY_MUTATOR` that strips a statement down to nothing
        # executable (whitespace or comments only) would otherwise be sent
        # to the database engine as an empty query, surfacing a confusing
        # engine-specific error instead of a clean one.
        raise SupersetErrorException(
            SupersetError(
                message=__(
                    "The SQL query mutator removed all executable "
                    "statements from this query."
                ),
                error_type=SupersetErrorType.INVALID_SQL_ERROR,
                level=ErrorLevel.ERROR,
            )
        )
    return stmt_sql


def publish_cancel_handle(database: Database, cursor: Any, query: Any) -> bool:
    """
    Record the engine's cancel handle on the run's ``Query`` row.

    SQL Lab does this before it executes (``superset/sql_lab.py``), and Stop
    (``QueryDAO.stop_query``) reads the handle back to cancel the statement on
    the warehouse. Without it a Stop only marks the row while the statement
    keeps running. A lookup that fails leaves the run without a handle, as for
    an engine that has none.

    :param database: Database the cursor belongs to
    :param cursor: Live cursor the statements will run on
    :param query: Query model recording the run
    :returns: False, with the recorded row reloaded, if a Stop already won it
    """
    from superset.constants import QUERY_CANCEL_KEY, QUERY_DISPATCHED_KEY
    from superset.sql.execution.utils import commit_query_unless_stopped

    # OAuth retries reuse the row, but the handle belongs to this cursor only.
    extra = query.extra
    extra.pop(QUERY_CANCEL_KEY, None)
    query.extra = extra
    cancel_query_id = None
    try:
        cancel_query_id = database.db_engine_spec.get_cancel_query_id(cursor, query)
    except (*TIME_LIMIT_EXCEPTIONS, QueryStoppedException):
        raise
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not read the engine cancel handle", exc_info=True)
    # Record dispatch even without a handle so a Stop can tell early intent
    # from an engine that offers no cancellation.
    query.set_extra_json_key(QUERY_DISPATCHED_KEY, True)
    if cancel_query_id is not None:
        query.set_extra_json_key(QUERY_CANCEL_KEY, cancel_query_id)
    return commit_query_unless_stopped(query)


def execute_sql_with_cursor(
    database: Database,
    cursor: Any,
    statements: list[str],
    query: Any,
    log_query_fn: Any | None = None,
    check_stopped_fn: Any | None = None,
    execute_fn: Any | None = None,
    is_split: bool = True,
) -> list[tuple[str, SupersetResultSet | None, float, int]]:
    """
    Execute SQL statements with a cursor and return all result sets.

    This is the shared execution logic used by both sync (SQLExecutor) and
    async (celery_task) execution paths. It handles multi-statement execution
    with progress tracking via the Query model.

    :param database: Database model to execute against
    :param cursor: Database cursor to use for execution
    :param statements: List of SQL statements to execute
    :param query: Query model for progress tracking
    :param log_query_fn: Optional function to log queries, called as fn(sql, schema)
    :param check_stopped_fn: Optional function to check if query was stopped.
        Should return True if stopped. Used by async execution for cancellation.
    :param execute_fn: Optional custom execute function. If not provided, uses
        database.db_engine_spec.execute_sync_with_cursor(cursor, sql, query).
        Custom function should accept (cursor, sql) and handle execution.
    :param is_split: Whether `statements` are individual split-out statements (True)
        or a single un-split block (False, e.g. when the engine spec runs multiple
        statements as one). Passed to the SQL mutator so `MUTATE_AFTER_SPLIT` can
        decide whether to fire.
    :returns: List of (statement_sql, result_set, execution_time_ms, rowcount) tuples
        Returns empty list if stopped. Raises exception on error (fail-fast).
    """
    from superset.result_set import SupersetResultSet
    from superset.sql.execution.cancellation import (
        check_query_deadline,
        query_executed,
    )
    from superset.sql.execution.utils import commit_query_unless_stopped

    total = len(statements)
    if total == 0:
        return []

    results: list[tuple[str, SupersetResultSet | None, float, int]] = []

    for i, statement in enumerate(statements):
        check_query_deadline()
        # Check if query was stopped (async cancellation)
        if check_stopped_fn and check_stopped_fn():
            return results

        stmt_start_time = time.time()

        stmt_sql = _mutate_statement(database, statement, is_split)

        # Log query
        if log_query_fn:
            log_query_fn(stmt_sql, query.schema)

        query.executed_sql = stmt_sql
        # Publish before the warehouse call. A staged write is flushed by the
        # next metadata read and then holds the row lock for the whole call,
        # which would make a concurrent Stop wait for the statement to finish.
        if not commit_query_unless_stopped(query):
            db.session.commit()  # pylint: disable=consider-using-transaction
            return results

        # Execute - use custom function or default
        if execute_fn:
            execute_fn(cursor, stmt_sql)
        else:
            database.db_engine_spec.execute_sync_with_cursor(cursor, stmt_sql, query)

        query_executed()
        stmt_execution_time = (time.time() - stmt_start_time) * 1000

        # Fetch results from ALL statements
        description = cursor.description
        if description:
            fetch_cursor = cursor
            limited_cursor = None
            # SQL restrictions cannot always be safely wrapped or replaced.
            # Cap returned rows from the last statement, including RETURNING,
            # not affected rows. Only explicit limits also honor SQL_MAX_ROW.
            if i == total - 1 and query.limit is not None:
                row_limit: int = query.limit
                if sql_max_row := app.config.get("SQL_MAX_ROW"):
                    row_limit = min(row_limit, sql_max_row)
                limited_cursor = _LimitedCursor(cursor, row_limit)
                fetch_cursor = limited_cursor
            # Keep each spec's conversion/error handling. Even specs that ignore
            # a fetch_data limit can only consume the bounded cursor's budget.
            rows = database.db_engine_spec.fetch_data(fetch_cursor)
            truncated = (isinstance(rows, FetchedRows) and rows.truncated) or (
                limited_cursor is not None
                and limited_cursor.check_truncated(database.db_engine_spec)
            )
            check_query_deadline()
            result_set = SupersetResultSet(
                rows,
                description,
                database.db_engine_spec,
                truncated=truncated,
            )
        else:
            # DML statement - no result set
            result_set = None

        # Get row count for DML statements
        rowcount = cursor.rowcount if hasattr(cursor, "rowcount") else 0

        results.append((stmt_sql, result_set, stmt_execution_time, rowcount))

        # Update progress on Query model
        progress_pct = int(((i + 1) / total) * 100)
        query.progress = progress_pct
        query.set_extra_json_key(
            "progress",
            f"Running statement {i + 1} of {total}",
        )
        db.session.commit()  # pylint: disable=consider-using-transaction

    return results


def _decode_async_results_payload(blob: bytes) -> dict[str, Any]:
    """
    Decode a results backend blob written by the async SQL execution task.

    The task stores a zlib-compressed payload serialized either as MessagePack
    or as UTF-8 JSON, depending on ``RESULTS_BACKEND_USE_MSGPACK``. The format
    is detected from the payload itself (a JSON object starts with ``{``, which
    is never the first byte of a MessagePack map), so results stay readable if
    the setting differs between the writing worker and the reading process.

    :param blob: Compressed payload read from the results backend
    :returns: The deserialized payload
    """
    decompressed = cast(bytes, utils.zlib_decompress(blob, decode=False))
    if decompressed.lstrip()[:1] == b"{":
        return json.loads(decompressed)
    return msgpack.loads(decompressed, raw=False)


def _decode_async_statement_data(stmt_data: dict[str, Any]) -> pd.DataFrame | None:
    """
    Convert one stored statement's data into a DataFrame.

    SELECT results are Arrow IPC bytes (MessagePack) or Base64 strings (JSON).
    Older JSON payloads contain records; DML statements store ``None``. A
    SELECT returning no rows yields an empty DataFrame that keeps its columns,
    matching the synchronous execution path.

    :param stmt_data: Statement entry from the stored payload
    :returns: DataFrame of the statement rows, or ``None`` for DML
    """
    data = stmt_data.get("data")
    if data is None:
        return None

    if isinstance(data, str):
        data = base64.b64decode(data)
    if isinstance(data, (bytes, bytearray, memoryview)):
        from superset.result_set import SupersetResultSet

        table = pa.ipc.open_stream(pa.BufferReader(data)).read_all()
        df = SupersetResultSet.convert_table_to_df(table)
        sidecars = stmt_data.get("nested_columns_msgpack")
        for name, sidecar in (sidecars if isinstance(sidecars, dict) else {}).items():
            try:
                values = deserialize_nested_columns({name: sidecar})[name]
                if name not in df.columns:
                    raise ValueError("Nested sidecar has no Arrow column")
                if not isinstance(values, list) or len(values) != len(df):
                    raise ValueError("Nested sidecar does not match Arrow row count")
                df[name] = values
            except (
                ValueError,
                TypeError,
                DecimalException,
                msgpack.UnpackException,
                OverflowError,
                RecursionError,
            ):
                # Readers in a rolling deployment may not know newer type tags.
                logger.warning(
                    "Unable to decode nested SQL column %s; using Arrow strings",
                    name,
                    exc_info=True,
                )
        return df

    columns = [
        column.get("column_name", column.get("name", ""))
        for column in stmt_data.get("columns", [])
    ]
    return _records_to_dataframe(data, columns)


def _records_to_dataframe(
    records: list[Any],
    columns: list[Any],
    dtypes: list[str] | None = None,
) -> pd.DataFrame:
    """
    Build a DataFrame from JSON-style records.

    Values are converted through Arrow, as SELECT results are on the
    synchronous path, so integer columns with nulls keep ``None`` instead of
    becoming ``NaN`` floats; mixed or nested values are kept as Python
    objects. The given columns are kept even when there are no records.

    :param records: Rows as dicts keyed by column name
    :param columns: Column names, in order; inferred from record keys if absent
    :param dtypes: Original pandas dtypes for cached DataFrames
    :returns: DataFrame of the records
    """
    if not all(isinstance(row, dict) for row in records):
        return pd.DataFrame(records, columns=columns or None)

    if not columns:
        columns = utils.remove_duplicates(name for row in records for name in row)
        if not columns:
            return pd.DataFrame(records)

    column_dtypes = dict(zip(columns, dtypes, strict=True)) if dtypes else {}

    def to_series(name: str, values: list[Any]) -> pd.Series:
        # DataFrame.to_dict keeps pandas' missing timestamp sentinel on cache hits.
        values = [None if value is pd.NaT else value for value in values]
        if name in column_dtypes:
            try:
                return pd.Series(values, dtype=column_dtypes[name])
            except (TypeError, ValueError):
                # pandas cannot parse some of its own fixed-offset dtype strings.
                # Without a non-null value, inference cannot retain the timezone.
                if not any(value is not None for value in values):
                    raise
                return pd.Series(values)

        try:
            array = pa.array(values)
        except (pa.ArrowInvalid, pa.ArrowTypeError, OverflowError):
            return pd.Series(values, dtype=object)
        if pa.types.is_nested(array.type):
            return pd.Series(values, dtype=object)
        return array.to_pandas(integer_object_nulls=True)

    return pd.DataFrame(
        {name: to_series(name, [row.get(name) for row in records]) for name in columns},
        columns=columns,
    )


class SQLExecutor:
    """
    SQL query executor implementation.

    Implements Database.execute() and execute_async() methods.
    See superset_core.api.models.Database for the full public API documentation.
    """

    def __init__(self, database: Database) -> None:
        """
        Initialize the executor with a database.

        :param database: Database model instance to execute queries against
        """
        self.database = database

    def execute(
        self,
        sql: str,
        options: QueryOptions | None = None,
    ) -> QueryResult:
        """
        Execute SQL synchronously.

        If options.dry_run=True, returns the transformed SQL without execution.
        All transformations (RLS, templates, limits) are still applied.

        See superset_core.api.models.Database.execute() for full documentation.
        """
        from superset_core.queries.types import (
            QueryOptions as QueryOptionsType,
            QueryStatus,
        )

        from superset.sql.execution.cancellation import report_query_recorded
        from superset.sql.execution.utils import (
            commit_query_unless_stopped,
            executed_sql_has_mutation,
        )

        opts: QueryOptionsType = options or QueryOptionsType()
        start_time = time.time()
        # Set once the run is recorded, so a failure is recorded on it too.
        query = None
        query_id = None

        try:
            # 1. Prepare SQL (assembly only, no security checks)
            (
                original_script,
                transformed_script,
                catalog,
                schema,
                table_schemas,
            ) = self._prepare_sql(sql, opts)

            # 2. Security checks on transformed script
            self._check_security(transformed_script, schema, table_schemas)

            # 3. Get mutation status and format SQL
            has_mutation = transformed_script.has_mutation()
            final_sql = transformed_script.format()

            # 3b. Re-check the regenerated text that is actually executed.
            self._reject_added_mutations(transformed_script, final_sql)

            # DRY RUN: Return transformed SQL without execution
            if opts.dry_run:
                return self._dry_run_result(
                    original_script, transformed_script, start_time
                )

            # 4. Check cache
            if cached := self._try_get_cached_result(has_mutation, final_sql, opts):
                # A cached answer is still a query the user ran: record it.
                cached_result, executed_sql = cached
                return self._record_cached_result(
                    cached_result, executed_sql, final_sql, opts, catalog, schema
                )

            # 5. Create Query model for audit
            query = self._create_query_record(
                final_sql, opts, catalog, schema, status=QueryStatus.RUNNING
            )
            query_id = query.id
            report_query_recorded(query_id)
            query.start_running_time = now_as_float()
            # Publish it before executing, as SQL Lab does: left staged, the
            # next metadata read flushes it and holds the row lock for the run.
            if not commit_query_unless_stopped(query):
                db.session.commit()  # pylint: disable=consider-using-transaction
                stopped = self._create_error_result(
                    QueryStatus.STOPPED, None, start_time
                )
                stopped.query_id = query_id
                return stopped

            # 6. Execute with timeout
            timeout = opts.timeout_seconds or app.config.get("SQLLAB_TIMEOUT", 30)
            timeout_msg = f"Query exceeded the {timeout} seconds timeout."

            from superset.sql.execution.cancellation import cursor_scope

            # MCP's owner enforces a per-call deadline off the transport loop.
            # A process-wide SIGALRM is neither thread-safe nor cancellable.
            timeout_context = (
                contextlib.nullcontext()
                if cursor_scope.get() is not None
                else utils.timeout(seconds=timeout, error_message=timeout_msg)
            )
            with timeout_context:
                statement_results = self._execute_statements(
                    original_script,
                    transformed_script,
                    catalog,
                    schema,
                    query,
                )

            total_execution_time_ms = (time.time() - start_time) * 1000

            result = self._record_success(
                query, statement_results, total_execution_time_ms
            )
            # The outcome is committed: a later interruption must not rewrite it.
            query = None

            # Store in cache (if SELECT and caching enabled). The executed
            # text decides too: a mutator may have turned the read into a write.
            if not has_mutation and not executed_sql_has_mutation(
                (statement.executed_sql for statement in result.statements),
                self.database.db_engine_spec.engine,
            ):
                self._try_store_in_cache(result, final_sql, opts)

            return result

        except SupersetTimeoutException:
            return self._record_failure(
                query,
                query_id,
                QueryStatus.TIMED_OUT,
                "Query exceeded the timeout limit",
                start_time,
            )
        except SupersetSecurityException as ex:
            return self._record_failure(
                query, query_id, QueryStatus.FAILED, str(ex), start_time
            )
        except (OAuth2RedirectError, OAuth2Error) as ex:
            # Let OAuth2 exceptions propagate so callers (MCP, API) can
            # handle them with context-appropriate responses.
            return self._record_oauth2_failure(ex, query, query_id, start_time)
        except Exception as ex:
            # A failed metadata flush expires Database as well as Query.
            # Do not load engine configuration before the failure helper rolls back.
            error_msg = (
                self.database.db_engine_spec.extract_error_message(ex)
                if db.session.is_active
                else str(getattr(ex, "orig", None) or ex)
            )
            return self._record_failure(
                query, query_id, QueryStatus.FAILED, error_msg, start_time
            )
        except BaseException:
            # Execution-owner deadlines and disconnects must propagate, but
            # must not leave their recorded run in a nonterminal state.
            self._mark_query_failed(
                query,
                query_id,
                QueryStatus.TIMED_OUT,
                "Query exceeded the timeout limit",
            )
            raise

    def _dry_run_result(
        self,
        original_script: SQLScript,
        transformed_script: SQLScript,
        start_time: float,
    ) -> QueryResult:
        """
        Build the result of a dry run: the transformed SQL, without execution.

        :param original_script: SQLScript with original SQL
        :param transformed_script: SQLScript with transformed SQL
        :param start_time: Start time for calculating duration
        :returns: Successful QueryResult with one StatementResult per statement
        """
        from superset_core.queries.types import (
            QueryResult as QueryResultType,
            QueryStatus,
            StatementResult,
        )

        total_execution_time_ms = (time.time() - start_time) * 1000
        # Create a StatementResult for each statement in dry-run mode
        original_sqls = [stmt.format() for stmt in original_script.statements]
        transformed_sqls = [stmt.format() for stmt in transformed_script.statements]
        dry_run_statements = [
            StatementResult(
                original_sql=orig_sql,
                executed_sql=trans_sql,
                data=None,
                row_count=0,
                execution_time_ms=0,
            )
            for orig_sql, trans_sql in zip(original_sqls, transformed_sqls, strict=True)
        ]
        return QueryResultType(
            status=QueryStatus.SUCCESS,
            statements=dry_run_statements,
            query_id=None,
            total_execution_time_ms=total_execution_time_ms,
            is_cached=False,
        )

    def execute_async(
        self,
        sql: str,
        options: QueryOptions | None = None,
    ) -> AsyncQueryHandle:
        """
        Execute SQL asynchronously via Celery.

        If options.dry_run=True, returns the transformed SQL as a completed
        AsyncQueryHandle without submitting to Celery.

        See superset_core.api.models.Database.execute_async() for full documentation.
        """
        from superset_core.queries.types import (
            QueryOptions as QueryOptionsType,
            QueryResult as QueryResultType,
            QueryStatus,
        )

        opts: QueryOptionsType = options or QueryOptionsType()

        # 1. Prepare SQL (assembly only, no security checks)
        (
            original_script,
            transformed_script,
            catalog,
            schema,
            table_schemas,
        ) = self._prepare_sql(sql, opts)

        # 2. Security checks on transformed script
        self._check_security(transformed_script, schema, table_schemas)

        # 3. Get mutation status and format SQL
        has_mutation = transformed_script.has_mutation()
        # The worker re-parses the regenerated `final_sql`, so carry the count
        # the gate validated (see `build_statement_blocks`).
        validated_mutation_count = transformed_script.mutation_count()
        final_sql = transformed_script.format()

        # Re-check the regenerated text that is actually executed, before the
        # dry-run branch, so the async path rejects an added mutation exactly
        # like `execute()` does (the worker also re-checks on real runs).
        self._reject_added_mutations(transformed_script, final_sql)

        # DRY RUN: Return transformed SQL as completed async handle
        if opts.dry_run:
            from superset_core.queries.types import StatementResult

            original_sqls = [stmt.format() for stmt in original_script.statements]
            transformed_sqls = [stmt.format() for stmt in transformed_script.statements]
            dry_run_statements = [
                StatementResult(
                    original_sql=orig_sql,
                    executed_sql=trans_sql,
                    data=None,
                    row_count=0,
                    execution_time_ms=0,
                )
                for orig_sql, trans_sql in zip(
                    original_sqls, transformed_sqls, strict=True
                )
            ]
            dry_run_result = QueryResultType(
                status=QueryStatus.SUCCESS,
                statements=dry_run_statements,
                query_id=None,
                total_execution_time_ms=0,
                is_cached=False,
            )
            return self._create_cached_handle(dry_run_result)

        # 4. Check cache
        if cached := self._try_get_cached_result(has_mutation, final_sql, opts):
            return self._create_cached_handle(cached[0])

        # 5. Create Query model for audit
        query = self._create_query_record(
            final_sql, opts, catalog, schema, status=QueryStatus.PENDING
        )

        # 6. Submit to Celery
        self._submit_query_to_celery(query, final_sql, validated_mutation_count)

        # 7. Create and return handle with bound methods
        return self._create_async_handle(query.id)

    def _prepare_sql(
        self,
        sql: str,
        opts: QueryOptions,
    ) -> tuple[SQLScript, SQLScript, str | None, str | None, RLSSchema]:
        """
        Prepare SQL for execution (no side effects, no security checks).

        This method performs SQL preprocessing:
        1. Template rendering
        2. SQL parsing
        3. Catalog/schema resolution
        4. RLS application
        5. Limit application (if not mutation)

        Security checks (disallowed functions, DML permission) are performed
        by the caller after receiving the prepared scripts.

        :param sql: Original SQL query
        :param opts: Query options
        :returns: Tuple of (original_script, transformed_script, catalog, schema,
            table_schemas), where ``table_schemas`` is the schema, or search path,
            unqualified tables resolve to (see ``get_unqualified_table_schemas``)
        """
        # 1. Render Jinja2 templates
        rendered_sql = self._render_sql_template(sql, opts)

        # 2. Parse SQL with SQLScript - this is the ORIGINAL script
        original_script = SQLScript(rendered_sql, self.database.db_engine_spec.engine)

        # 3. Create a copy for transformation
        transformed_script = SQLScript(
            rendered_sql, self.database.db_engine_spec.engine
        )

        # 4. Get catalog and the effective per-query schema. Resolve the schema
        # through the query-aware ``get_default_schema_for_query`` rather than the
        # static ``get_default_schema``, the same way ``execute_sql_statements``
        # and the estimate path do: it resolves an unqualified reference to the
        # schema the engine actually uses at runtime (engines without
        # dynamic-schema support ignore the request's selected schema) and runs
        # engine-specific per-query security gates (e.g. ``PostgresEngineSpec``
        # rejects a query that sets ``search_path``), so the denylist check and
        # RLS injection match execution instead of a schema that may never apply.
        catalog = opts.catalog or self.database.get_default_catalog()
        # Resolve unconditionally, even when an explicit schema is supplied, so
        # the engine's per-query security gate always runs (parity with the
        # estimate path); the explicit schema still wins as the effective target.
        # The resolver reads the rendered text, which is what runs, as-is.
        resolved_schema = self._resolve_query_schema(rendered_sql, opts, catalog)
        schema = opts.schema or resolved_schema

        # A query without a schema still reads unqualified tables through the
        # connection's search path, so RLS and schema-qualified denylist entries
        # match each against the schema it's read from there. Fall back to the
        # request schema when the engine-resolved schema is undiscoverable (the
        # resolver returns None), the same way ``get_rls_schema`` does, so a
        # configured schema keeps its rules instead of matching on an empty one.
        from superset.utils.rls import get_unqualified_table_schemas

        table_schemas = get_unqualified_table_schemas(
            self.database,
            catalog,
            resolved_schema or schema,
            transformed_script.statements,
        )

        # 5. Apply RLS to transformed script only
        self._apply_rls_to_script(transformed_script, catalog, table_schemas)

        # 6. Apply limit only if not a mutation
        if not transformed_script.has_mutation():
            self._apply_limit_to_script(transformed_script, opts)

        return original_script, transformed_script, catalog, schema, table_schemas

    def _reject_added_mutations(
        self, transformed_script: SQLScript, final_sql: str
    ) -> None:
        """
        Apply ``build_statement_blocks``' executed-text re-check to the sync
        path, which runs the regenerated SQL without building blocks. No-op when
        the database allows DML.

        :param transformed_script: the gate-validated script, before regeneration
        :param final_sql: the regenerated text that will be executed
        :raises SupersetDMLNotAllowedException: if the regenerated text holds
            more mutating statements than the gate validated
        :raises SupersetParseError: if the regenerated text cannot be re-parsed
            (fail closed, surfaced as the parse error it is)
        """
        if self.database.allow_dml:
            return
        _check_regenerated_blocks(
            [final_sql],
            self.database.db_engine_spec.engine,
            transformed_script.mutation_count(),
        )

    def _check_security(
        self,
        script: SQLScript,
        schema: str | None = None,
        table_schemas: RLSSchema = "",
    ) -> None:
        """
        Perform security checks on prepared SQL script.

        :param script: Prepared SQLScript
        :param schema: Effective schema unqualified references resolve to
        :param table_schemas: The schema, or search path, unqualified tables
            resolve to when the query has no schema (see
            ``get_unqualified_table_schemas``)
        :raises SupersetSecurityException: If security checks fail
        """
        # Check disallowed functions
        if disallowed_functions := self._check_disallowed_functions(script):
            raise SupersetSecurityException(
                SupersetError(
                    message=(
                        f"Disallowed SQL functions: {', '.join(disallowed_functions)}"
                    ),
                    error_type=SupersetErrorType.INVALID_SQL_ERROR,
                    level=ErrorLevel.ERROR,
                )
            )

        # Check disallowed tables
        if disallowed_tables := self._check_disallowed_tables(
            script, schema, table_schemas
        ):
            raise SupersetSecurityException(
                SupersetError(
                    message=f"Disallowed SQL tables: {', '.join(disallowed_tables)}",
                    error_type=SupersetErrorType.INVALID_SQL_ERROR,
                    level=ErrorLevel.ERROR,
                )
            )

        # Rejected regardless of `allow_dml`: these do host file I/O, not DML.
        if file_transfer_commands := script.get_client_file_transfer_commands():
            raise SupersetSecurityException(
                SupersetError(
                    message=(
                        "Disallowed client-side file-transfer command(s): "
                        f"{', '.join(file_transfer_commands)}"
                    ),
                    error_type=SupersetErrorType.INVALID_SQL_ERROR,
                    level=ErrorLevel.ERROR,
                )
            )

        # Check DML permission
        if script.has_mutation() and not self.database.allow_dml:
            raise SupersetSecurityException(
                SupersetError(
                    message="DML queries are not allowed on this database",
                    error_type=SupersetErrorType.DML_NOT_ALLOWED_ERROR,
                    level=ErrorLevel.ERROR,
                )
            )

    def _execute_statements(
        self,
        original_script: SQLScript,
        transformed_script: SQLScript,
        catalog: str | None,
        schema: str | None,
        query: Any,
    ) -> list[StatementResult]:
        """
        Execute SQL statements and return per-statement results.

        Progress is tracked via Query.progress field.
        Uses the same execution path for both single and multi-statement queries.

        :param original_script: SQLScript with original SQL (before transformations)
        :param transformed_script: SQLScript with transformed SQL
            (after RLS, limits, etc.)
        :param catalog: Catalog name
        :param schema: Schema name
        :param query: Query model for progress tracking
        :returns: List of StatementResult objects
        """
        from superset.sql.execution.utils import (
            commit_target_transaction,
            executed_sql_has_mutation,
        )

        # Get original statement strings
        original_sqls = [stmt.format() for stmt in original_script.statements]

        # Handle empty script
        if not transformed_script.statements:
            return []

        # Build the execution blocks through the shared builder so
        # `SQL_QUERY_MUTATOR` / `MUTATE_AFTER_SPLIT` and
        # `run_multiple_statements_as_one` behave exactly as they do in
        # SQL Lab (sync and async). Splitting the transformed script
        # directly here bypassed the mutator under the default
        # `MUTATE_AFTER_SPLIT=False` config, and ran as-one engines'
        # scripts as separate statements.
        db_engine_spec = self.database.db_engine_spec
        execution_script, blocks = build_statement_blocks(
            transformed_script, db_engine_spec, self.database
        )

        def execute() -> list[StatementResult]:
            with self.database.get_raw_connection(
                catalog=catalog, schema=schema
            ) as conn:
                from superset.sql.execution.cancellation import cancellable_cursor

                with (
                    contextlib.closing(conn.cursor()) as cursor,
                    self.database.db_engine_spec.cursor_context(cursor),
                    cancellable_cursor(self.database, cursor, catalog, schema),
                ):
                    # Publish the cancel handle before any statement runs, so
                    # a Stop can cancel it on the warehouse.
                    if not publish_cancel_handle(self.database, cursor, query):
                        db.session.commit()  # pylint: disable=consider-using-transaction
                        return []
                    execution_results = execute_sql_with_cursor(
                        database=self.database,
                        cursor=cursor,
                        statements=blocks,
                        query=query,
                        log_query_fn=self._log_query,
                        # `blocks` is a single un-split block when the engine
                        # runs multiple statements as one; otherwise each
                        # block is an individual statement.
                        is_split=not db_engine_spec.run_multiple_statements_as_one,
                    )

                # A Stop ends execution early, before every block has a result
                if len(execution_results) < len(blocks):
                    return []

                # Build the response before committing: a conversion failure
                # rolls back only uncommitted writes when the connection closes.
                # Autocommit or implicit commits can leave changes in place,
                # so retrying a FAILED run can duplicate those writes.
                statement_results = self._build_statement_results(
                    original_script, original_sqls, execution_results
                )

                # A non-autocommit DBAPI connection rolls back an open
                # transaction when closed. Commit mutations,
                # as the SQL Lab sync and async paths do, so the reported
                # outcome matches the target database. The executed text is
                # checked as well, since a per-statement `SQL_QUERY_MUTATOR`
                # can turn a read into a write. A recorded Stop declines the
                # commit and discards the results.
                if (
                    execution_script.has_mutation()
                    or executed_sql_has_mutation(
                        (exec_sql for exec_sql, *_rest in execution_results),
                        db_engine_spec.engine,
                    )
                ) and not commit_target_transaction(query, conn.commit):
                    return []
                return statement_results

        from superset.utils.oauth2 import execute_with_oauth2_retry

        return execute_with_oauth2_retry(
            self.database, execute, can_retry=lambda: not query.progress
        )

    @staticmethod
    def _build_statement_results(
        original_script: SQLScript,
        original_sqls: list[str],
        execution_results: list[tuple[str, SupersetResultSet | None, float, int]],
    ) -> list[StatementResult]:
        """
        Pair executed blocks with the user's statements and convert their rows.

        :param original_script: SQLScript with original SQL
        :param original_sqls: Formatted original statements
        :param execution_results: (executed_sql, result_set, time_ms, rowcount)
            for every executed block
        :returns: List of StatementResult objects
        """
        from superset_core.queries.types import StatementResult

        # Pair executed blocks back to the user's statements. Counts match
        # in the common case; they diverge when the engine runs everything
        # as one block, or when the mutator adds or removes statements
        # (e.g. prepending `SET ROLE` under `MUTATE_AFTER_SPLIT=False`).
        if len(execution_results) == len(original_sqls):
            paired_originals = original_sqls
        elif len(execution_results) == 1:
            paired_originals = [original_script.format()]
        else:
            # Statements a mutator adds usually lead (e.g. a prepended
            # `SET ROLE`), so line the user's statements up from the end;
            # added statements are labelled with their own SQL.
            offset = len(execution_results) - len(original_sqls)
            paired_originals = [
                original_sqls[i - offset] if i >= offset else exec_sql
                for i, (exec_sql, *_rest) in enumerate(execution_results)
            ]

        results_list = []
        for orig_sql, (exec_sql, result_set, exec_time, rowcount) in zip(
            paired_originals, execution_results, strict=True
        ):
            if result_set is not None:
                # SELECT statement
                df = result_set.to_pandas_df()
                stmt_result = StatementResult(
                    original_sql=orig_sql,
                    executed_sql=exec_sql,
                    data=df,
                    row_count=len(df),
                    truncated=result_set.truncated,
                    execution_time_ms=exec_time,
                )
            else:
                # DML statement - no data, just row count
                stmt_result = StatementResult(
                    original_sql=orig_sql,
                    executed_sql=exec_sql,
                    data=None,
                    row_count=rowcount,
                    execution_time_ms=exec_time,
                )

            results_list.append(stmt_result)

        return results_list

    def _log_query(
        self,
        sql: str,
        schema: str | None,
    ) -> None:
        """
        Log query using QUERY_LOGGER config.

        :param sql: SQL to log
        :param schema: Schema name
        """
        from superset import security_manager

        if log_query := app.config.get("QUERY_LOGGER"):
            log_query(
                self.database,
                sql,
                schema,
                __name__,
                security_manager,
                {},
            )

    def _record_success(
        self,
        query: Query,
        statements: list[StatementResult],
        total_execution_time_ms: float,
    ) -> QueryResult:
        """Publish successful execution unless a concurrent Stop won the row."""
        from superset_core.queries.types import (
            QueryResult as QueryResultType,
            QueryStatus,
        )

        from superset.sql.execution.utils import commit_query_unless_stopped

        # Load the ID before staging updates: an expired attribute access
        # could autoflush those updates ahead of the atomic Stop guard.
        query_id = query.id
        query.status = "success"
        query.rows = sum(statement.row_count for statement in statements)
        query.progress = 100
        query.end_time = now_as_float()
        if not commit_query_unless_stopped(query):
            db.session.commit()  # pylint: disable=consider-using-transaction
            return QueryResultType(
                status=QueryStatus.STOPPED,
                statements=[],
                query_id=query_id,
                total_execution_time_ms=total_execution_time_ms,
            )

        return QueryResultType(
            status=QueryStatus.SUCCESS,
            statements=statements,
            query_id=query_id,
            total_execution_time_ms=total_execution_time_ms,
        )

    def _record_oauth2_failure(
        self,
        error: OAuth2RedirectError | OAuth2Error,
        query: Query | None,
        query_id: int | None,
        start_time: float,
    ) -> QueryResult:
        """
        Record an OAuth2 failure on the run, then re-raise it for the caller.

        :param error: The OAuth2 exception being handled; it carries the run's ID
        :param query: Query model of the run, or None if it failed before the
            run was recorded
        :param query_id: ID captured before execution can fail a metadata flush
        :param start_time: Start time for calculating execution duration
        :returns: STOPPED result if a concurrent Stop won the row
        :raises OAuth2RedirectError | OAuth2Error: Otherwise, `error`
        """
        from superset_core.queries.types import QueryStatus

        result = self._record_failure(
            query, query_id, QueryStatus.FAILED, str(error), start_time
        )
        error.query_id = result.query_id
        if result.status == QueryStatus.STOPPED:
            return result
        raise error

    def _record_failure(
        self,
        query: Query | None,
        query_id: int | None,
        status: QueryStatus,
        error_message: str,
        start_time: float,
    ) -> QueryResult:
        """
        Record a failed run on its Query row and build the error result.

        :param query: Query model of the run, or None if it failed before the
            run was recorded
        :param query_id: ID captured before execution can fail a metadata flush
        :param status: QueryStatus enum value
        :param error_message: Error message to include
        :param start_time: Start time for calculating execution duration
        :returns: QueryResult with error status and the run's query ID
        """
        from superset_core.queries.types import QueryStatus

        stopped = self._mark_query_failed(query, query_id, status, error_message)
        result = self._create_error_result(
            QueryStatus.STOPPED if stopped else status,
            None if stopped else error_message,
            start_time,
        )
        result.query_id = query_id
        return result

    def _mark_query_failed(
        self,
        query: Query | None,
        query_id: int | None,
        status: QueryStatus,
        error_message: str,
    ) -> bool:
        """
        Finish a recorded run as failed instead of leaving it running.

        A concurrent stop keeps the row; a metadata write failure is logged
        rather than masking the query's own error.

        :param query: Query model of the run, or None if not yet recorded
        :param query_id: ID captured before execution can fail a metadata flush
        :param status: QueryStatus enum value
        :param error_message: Error message to store
        :returns: Whether a concurrent Stop won
        """
        from superset.common.db_query_status import QueryStatus as DBQueryStatus
        from superset.sql.execution.utils import commit_query_unless_stopped

        try:
            if not db.session.is_active:
                db.session.rollback()  # pylint: disable=consider-using-transaction
            if query is None:
                return False
            # Loading an expired timestamp must not flush unguarded metadata.
            with db.session.no_autoflush:
                query.end_time = query.end_time or now_as_float()
                query.status = status.value
                query.error_message = error_message
            # A success commit can apply and still raise; keep that outcome.
            if not commit_query_unless_stopped(query, keep_success=True):
                stopped = query.status == DBQueryStatus.STOPPED
                db.session.commit()  # pylint: disable=consider-using-transaction
                return stopped
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Unable to record failure of query %s", query_id, exc_info=True
            )
            # Metadata recovery must not replace the original execution error.
            with contextlib.suppress(Exception):
                db.session.rollback()  # pylint: disable=consider-using-transaction
        return False

    def _record_cached_result(
        self,
        cached_result: QueryResult,
        executed_sql: str,
        sql: str,
        opts: QueryOptions,
        catalog: str | None,
        schema: str | None,
    ) -> QueryResult:
        """
        Record a run answered from the results cache in query history.

        :param cached_result: QueryResult read from the cache
        :param executed_sql: Last block this run would have sent to the
            database, mutated for the current user (see
            ``_executed_sql_for_cache_hit``)
        :param sql: SQL the run would execute
        :param opts: Query options
        :param catalog: Catalog name
        :param schema: Schema name
        :returns: The cached result carrying the recorded run's query ID
        """
        from superset_core.queries.types import QueryStatus

        cached_result.query_id = None
        try:
            query = self._create_query_record(
                sql, opts, catalog, schema, status=QueryStatus.SUCCESS, commit=False
            )
            query.executed_sql = executed_sql
            query.rows = sum(stmt.row_count for stmt in cached_result.statements)
            query.progress = 100
            query.end_time = now_as_float()
            query.set_extra_json_key("is_cached", True)
            db.session.commit()  # pylint: disable=consider-using-transaction
            cached_result.query_id = query.id
        except Exception:  # pylint: disable=broad-except
            db.session.rollback()  # pylint: disable=consider-using-transaction
            logger.warning("Unable to record cached query", exc_info=True)

        return cached_result

    def _create_error_result(
        self,
        status: Any,
        error_message: str | None,
        start_time: float,
        partial_results: list[Any] | None = None,
    ) -> QueryResult:
        """
        Create a QueryResult for error cases.

        :param status: QueryStatus enum value
        :param error_message: Error message to include
        :param start_time: Start time for calculating execution duration
        :param partial_results: Optional list of StatementResult from successful
            statements before the failure
        :returns: QueryResult with error status
        """
        from superset_core.queries.types import QueryResult as QueryResultType

        return QueryResultType(
            status=status,
            statements=partial_results or [],
            error_message=error_message,
            total_execution_time_ms=(time.time() - start_time) * 1000,
        )

    def _render_sql_template(self, sql: str, opts: QueryOptions) -> str:
        """
        Render Jinja2 template with params.

        Partition macros resolve unqualified table names against the
        request's catalog and schema, the same ones the access check
        qualifies them with.

        :param sql: SQL string potentially containing Jinja2 templates
        :param opts: Query options (supplies template params, catalog, schema)
        :returns: Rendered SQL string
        :raises SupersetTemplateException: if the template fails to render
        """
        if opts.template_params is None:
            return sql

        from superset.jinja_context import get_template_processor

        tp = get_template_processor(self.database)
        tp.set_default_location(opts.catalog, opts.schema)
        try:
            return tp.process_template(sql, **opts.template_params)
        except TemplateError as ex:
            raise SupersetTemplateException(str(ex)) from ex

    def _apply_limit_to_script(self, script: SQLScript, opts: QueryOptions) -> None:
        """
        Cap the last statement's outer limit in place without increasing it.

        :param script: SQLScript object to modify
        :param opts: Query options
        """
        # Skip if no limit requested
        if opts.limit is None:
            return

        sql_max_row = app.config.get("SQL_MAX_ROW")
        effective_limit = opts.limit
        if sql_max_row and opts.limit > sql_max_row:
            effective_limit = sql_max_row

        # Apply limit to last statement only
        if script.statements:
            script.statements[-1].cap_limit_value(
                effective_limit,
                self.database.db_engine_spec.get_limit_method(self.database),
            )

    def _try_get_cached_result(
        self,
        has_mutation: bool,
        sql: str,
        opts: QueryOptions,
    ) -> tuple[QueryResult, str] | None:
        """
        Try to get a cached result if conditions allow.

        :param has_mutation: Whether the query contains mutations (DML)
        :param sql: SQL query
        :param opts: Query options
        :returns: The cached QueryResult and the last block this run would
            have executed (see ``_executed_sql_for_cache_hit``), or None
        """
        if has_mutation or (opts.cache and opts.cache.force_refresh):
            return None

        cached = self._get_from_cache(sql, opts)
        if cached is None:
            return None
        # A cached answer would skip a write `SQL_QUERY_MUTATOR` adds to the
        # executed text, so a run that writes is never served from the cache.
        # Checked on a hit only: a miss executes, and its executed text
        # decides whether the result is stored.
        executed_sql = self._executed_sql_for_cache_hit(sql)
        if executed_sql is None:
            return None
        return cached, executed_sql

    def _executed_sql_for_cache_hit(self, sql: str) -> str | None:
        """
        The last block a run of ``sql`` would send, unless the run would write.

        Builds the blocks through the shared builder and applies the
        per-block mutator exactly as execution does, so both
        ``MUTATE_AFTER_SPLIT`` settings are covered and the recorded
        ``executed_sql`` matches what this user's run would have sent.
        Anything that stops the blocks from being built counts as a write:
        the run then executes and reports its own outcome.

        :param sql: Transformed SQL the run would execute
        :returns: The last executed block, ``sql`` itself when it has no
            statements, or ``None`` if the executed text would mutate data
        """
        from superset.sql.execution.utils import executed_sql_has_mutation

        db_engine_spec = self.database.db_engine_spec
        try:
            script = SQLScript(sql, db_engine_spec.engine)
            if not script.statements:
                return sql
            _, blocks = build_statement_blocks(script, db_engine_spec, self.database)
            is_split = not db_engine_spec.run_multiple_statements_as_one
            executed = [
                _mutate_statement(self.database, block, is_split) for block in blocks
            ]
        except Exception:  # pylint: disable=broad-except
            return None
        if executed_sql_has_mutation(executed, db_engine_spec.engine):
            return None
        return executed[-1]

    def _check_disallowed_functions(self, script: SQLScript) -> set[str] | None:
        """
        Check for disallowed SQL functions.

        :param script: Parsed SQL script
        :returns: Set of disallowed functions found, or None if none found
        """
        # Resolve through the engine-spec hierarchy so a subclass spec also picks
        # up the functions configured for the engines it inherits from
        engine_disallowed = self.database.db_engine_spec.get_disallowed_sql_functions()
        if not engine_disallowed:
            return None

        # Check the parsed AST for real function calls only. A substring check
        # would incorrectly match identifiers such as ``metric_user_count`` or
        # ``information_schema`` when functions like USER or SCHEMA are denied.
        found = script.get_disallowed_functions(engine_disallowed)

        return found if found else None

    def _resolve_query_schema(
        self, sql: str, opts: QueryOptions, catalog: str | None
    ) -> str | None:
        """
        Resolve the effective per-query default schema through the query-aware
        ``get_default_schema_for_query`` so the denylist check and RLS injection
        match the schema the engine uses at runtime, and engine-specific
        per-query security gates run on this path too.

        :param sql: Rendered SQL the query will execute, read as-is
        :param opts: Query options (supplies schema)
        :param catalog: Resolved catalog
        :returns: The runtime-resolved default schema, or None
        """
        return self.database.resolve_query_default_schema(
            sql, opts.schema, catalog, rendered=True
        )

    def _check_disallowed_tables(
        self,
        script: SQLScript,
        schema: str | None = None,
        table_schemas: RLSSchema = "",
    ) -> set[str] | None:
        """
        Check for disallowed SQL tables/views.

        :param script: Parsed SQL script
        :param schema: Effective schema unqualified references resolve to
        :param table_schemas: The schema, or search path, unqualified tables
            resolve to when the query has no schema (see
            ``get_unqualified_table_schemas``)
        :returns: Set of disallowed tables found, or None if none found
        """
        disallowed_config = app.config.get("DISALLOWED_SQL_TABLES", {})
        engine_name = self.database.db_engine_spec.engine

        # Get disallowed tables for this engine
        engine_disallowed = disallowed_config.get(engine_name, set())
        if not engine_disallowed:
            return None

        # Honors schema-qualified denylist entries (e.g.
        # ``information_schema.tables``) as well as bare names. The effective
        # schema lets an unqualified reference that resolves to it at runtime
        # (via the connection ``search_path``) match too, including the schema
        # the search path reads it from when the query has none.
        from superset.utils.rls import get_disallowed_tables

        return (
            get_disallowed_tables(
                self.database, script, engine_disallowed, table_schemas or schema
            )
            or None
        )

    def _apply_rls_to_script(
        self, script: SQLScript, catalog: str | None, schema: RLSSchema
    ) -> None:
        """
        Apply Row-Level Security to SQLScript statements in place.

        :param script: SQLScript object to modify
        :param catalog: Catalog name
        :param schema: Schema, or search path, unqualified tables resolve to
        """
        from superset.utils.rls import apply_rls

        # Apply RLS to each statement in the script
        for statement in script.statements:
            apply_rls(self.database, catalog, schema, statement)

    def _create_query_record(
        self,
        sql: str,
        opts: QueryOptions,
        catalog: str | None,
        schema: str | None,
        status: QueryStatus,
        *,
        commit: bool = True,
    ) -> Any:
        """
        Create Query model for audit/tracking.

        :param sql: SQL to execute
        :param opts: Query options
        :param catalog: Catalog name
        :param schema: Schema name
        :param status: Initial QueryStatus (RUNNING for sync, PENDING for async)
        :param commit: Commit immediately unless the caller will finish the row
        :returns: Query model instance
        """
        from superset.models.sql_lab import Query as QueryModel

        user_id = None
        if has_app_context() and hasattr(g, "user") and g.user:
            user_id = g.user.get_id()

        # Generate client_id for Query model
        client_id = uuid.uuid4().hex[:11]

        query = QueryModel(
            client_id=client_id,
            database_id=self.database.id,
            sql=sql,
            catalog=catalog,
            schema=schema,
            user_id=user_id,
            status=status.value,
            limit=opts.limit,
            select_as_cta=False,
            start_time=now_as_float(),
        )
        db.session.add(query)
        if commit:
            db.session.commit()  # pylint: disable=consider-using-transaction

        return query

    def _get_from_cache(self, sql: str, opts: QueryOptions) -> QueryResult | None:
        """
        Check results cache for existing result.

        :param sql: SQL query
        :param opts: Query options
        :returns: Cached QueryResult if found, None otherwise
        """
        from superset_core.queries.types import (
            QueryResult as QueryResultType,
            QueryStatus,
            StatementResult,
        )

        cache_key = self._generate_cache_key(sql, opts)
        if cache_key is None:
            return None

        try:
            cached = cache_manager.data_cache.get(cache_key)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Unable to read SQL result cache; treating as a miss", exc_info=True
            )
            return None

        try:
            if cached is not None:
                # Reconstruct statement results from cached data
                statements = [
                    StatementResult(
                        original_sql=stmt_data["original_sql"],
                        executed_sql=stmt_data["executed_sql"],
                        data=(
                            _records_to_dataframe(
                                stmt_data["data"],
                                stmt_data.get("columns", []),
                                dtypes=stmt_data.get("dtypes"),
                            )
                            if isinstance(stmt_data["data"], list)
                            else stmt_data["data"]
                        ),
                        row_count=stmt_data["row_count"],
                        execution_time_ms=stmt_data["execution_time_ms"],
                        truncated=stmt_data.get("truncated", False),
                    )
                    for stmt_data in cached.get("statements", [])
                ]
                return QueryResultType(
                    status=QueryStatus.SUCCESS,
                    statements=statements,
                    query_id=None,
                    is_cached=True,
                    total_execution_time_ms=cached.get("total_execution_time_ms", 0),
                )
        except Exception:  # pylint: disable=broad-except
            # A stale or unreadable cache entry must not prevent query execution.
            logger.warning(
                "Unable to decode cached SQL result; treating as a miss", exc_info=True
            )

        return None

    def _try_store_in_cache(
        self, result: QueryResult, sql: str, opts: QueryOptions
    ) -> None:
        """Cache opportunistically without discarding a successful warehouse result."""
        try:
            self._store_in_cache(result, sql, opts)
        except Exception:  # pylint: disable=broad-except
            logger.warning("Unable to store SQL result in cache", exc_info=True)

    def _store_in_cache(
        self, result: QueryResult, sql: str, opts: QueryOptions
    ) -> None:
        """
        Store result in cache.

        :param result: Query result to cache
        :param sql: SQL query (for cache key)
        :param opts: Query options
        """
        from superset_core.queries.types import QueryStatus

        if result.status != QueryStatus.SUCCESS:
            return

        # With caching disabled there is nothing to write, so skip building and
        # measuring the serialized value.
        if isinstance(cache_manager.data_cache.cache, NullCache):
            return

        cache_key = self._generate_cache_key(sql, opts)
        if cache_key is None:
            return

        timeout = (
            (opts.cache.timeout if opts.cache else None)
            or self.database.cache_timeout
            or app.config.get("CACHE_DEFAULT_TIMEOUT", 300)
        )

        # Serialize statement results for caching.
        # Convert DataFrames to list-of-dicts so the cache backend
        # does not need to pickle pandas objects (which can fail to
        # deserialize correctly with some backends or pandas versions).
        cached_data = {
            "statements": [
                {
                    "original_sql": stmt.original_sql,
                    "executed_sql": stmt.executed_sql,
                    "data": (
                        stmt.data.to_dict(orient="records")
                        if isinstance(stmt.data, pd.DataFrame)
                        else stmt.data
                    ),
                    "columns": (
                        list(stmt.data.columns)
                        if isinstance(stmt.data, pd.DataFrame)
                        else []
                    ),
                    "dtypes": (
                        [str(dtype) for dtype in stmt.data.dtypes]
                        if isinstance(stmt.data, pd.DataFrame)
                        else []
                    ),
                    "row_count": stmt.row_count,
                    "truncated": stmt.truncated,
                    "execution_time_ms": stmt.execution_time_ms,
                }
                for stmt in result.statements
            ],
            "total_execution_time_ms": result.total_execution_time_ms,
        }

        # An oversized result is left uncached and any older result under the key
        # is removed; ``_get_from_cache`` then misses and the query re-runs on the
        # next request.
        # Imported lazily: ``superset.utils.cache`` pulls in ``superset.models``,
        # which would be circular at app-initialization import time.
        from superset.utils.cache import skip_oversized_cache_value

        if skip_oversized_cache_value(cache_manager.data_cache, cache_key, cached_data):
            return

        cache_manager.data_cache.set(
            cache_key,
            cached_data,
            timeout=timeout,
        )

    def _connection_carries_user_identity(self) -> bool:
        """
        Whether the raw connection this executor's database hands out is
        bound to the calling user's identity (user impersonation or
        per-user OAuth2 tokens), such that two different users running the
        identical SQL text can see materially different data because the
        database itself, not just Superset, distinguishes them.
        """
        return bool(self.database.impersonate_user) or self.database.is_oauth2_enabled()

    def _generate_cache_key(self, sql: str, opts: QueryOptions) -> str | None:
        """
        Generate cache key for query result.

        :param sql: SQL query
        :param opts: Query options
        :returns: Cache key string, or ``None`` if the query must not be
            cached because the connection carries per-user identity but
            the effective user could not be determined -- caching in that
            case would risk serving one user's results to another.
        """
        from superset.utils.cache_keys import add_impersonation_cache_key_if_needed

        # Include relevant options in the cache key
        key_parts = [
            str(self.database.id),
            sql,
            opts.catalog or "",
            opts.schema or "",
            str(opts.limit) if opts.limit is not None else "",
        ]

        engine_spec = self.database.db_engine_spec
        if engine_spec.has_fetch_memory_cap():
            key_parts.append(f"fetch_memory_cap:{engine_spec.get_fetch_memory_cap()}")

        if self._connection_carries_user_identity():
            user_id = utils.get_user_id()
            if user_id is None:
                # Effective identity is unknown (e.g. no request context) --
                # fail safe by refusing to cache rather than risk sharing
                # results across users.
                return None
            key_parts.append(f"user:{user_id}")

        # Mirror the chart-data cache-key path so CACHE_IMPERSONATION /
        # CACHE_QUERY_BY_USER / per_user_caching semantics also scope the
        # SQL executor's result cache.
        impersonation_cache_dict: dict[str, Any] = {}
        add_impersonation_cache_key_if_needed(self.database, impersonation_cache_dict)
        if impersonation_key := impersonation_cache_dict.get("impersonation_key"):
            key_parts.append(f"impersonation:{impersonation_key}")

        key_string = "|".join(key_parts)
        return hash_from_str(key_string)

    def _submit_query_to_celery(
        self,
        query: Any,
        rendered_sql: str,
        validated_mutation_count: int | None = None,
    ) -> None:
        """
        Submit query to Celery for async execution.

        :param query: Query model instance
        :param rendered_sql: Rendered SQL to execute
        :param validated_mutation_count: see ``build_statement_blocks``
        :raises: Re-raises any exception after marking query as failed
        """
        from superset.sql.execution.celery_task import execute_sql_task
        from superset.utils.core import get_username
        from superset.utils.dates import now_as_float

        try:
            task = execute_sql_task.delay(
                query.id,
                rendered_sql,
                username=get_username(),
                start_time=now_as_float(),
                validated_mutation_count=validated_mutation_count,
            )
            task.forget()  # Don't track task result in Celery backend
        except Exception as ex:
            query.status = "failed"
            query.error_message = str(ex)
            query.end_time = now_as_float()
            db.session.commit()  # pylint: disable=consider-using-transaction
            raise

    def _create_async_handle(self, query_id: int) -> AsyncQueryHandle:
        """
        Create AsyncQueryHandle with bound methods for tracking the query.

        :param query_id: ID of the Query model
        :returns: AsyncQueryHandle with configured methods
        """
        from superset_core.queries.types import (
            AsyncQueryHandle as AsyncQueryHandleType,
            QueryResult as QueryResultType,
            QueryStatus,
        )

        handle = AsyncQueryHandleType(
            query_id=query_id,
            status=QueryStatus.PENDING,
            started_at=datetime.now(),
        )

        # Create bound closures for handle methods
        def get_status_impl() -> QueryStatus:
            return SQLExecutor._get_async_query_status(query_id)

        def get_result_impl() -> QueryResultType:
            return SQLExecutor._get_async_query_result(query_id)

        def cancel_impl() -> bool:
            return SQLExecutor._cancel_async_query(query_id, self.database)

        # Use object.__setattr__ to bypass dataclass frozen-like behavior
        object.__setattr__(handle, "get_status", get_status_impl)
        object.__setattr__(handle, "get_result", get_result_impl)
        object.__setattr__(handle, "cancel", cancel_impl)

        return handle

    def _create_cached_handle(self, cached_result: QueryResult) -> AsyncQueryHandle:
        """
        Create AsyncQueryHandle for a cached result.

        When cache hits occur for async queries, we return an AsyncQueryHandle
        that immediately provides the cached data without submitting to Celery.

        :param cached_result: The cached QueryResult
        :returns: AsyncQueryHandle that returns the cached data
        """
        from superset_core.queries.types import (
            AsyncQueryHandle as AsyncQueryHandleType,
            QueryResult as QueryResultType,
            QueryStatus,
        )

        handle = AsyncQueryHandleType(
            query_id=None,
            status=QueryStatus.SUCCESS,
            started_at=datetime.now(),
        )

        # Create closures that return the cached result
        def get_status_impl() -> QueryStatus:
            return QueryStatus.SUCCESS

        def get_result_impl() -> QueryResultType:
            return cached_result

        def cancel_impl() -> bool:
            return False  # Nothing to cancel for cached results

        object.__setattr__(handle, "get_status", get_status_impl)
        object.__setattr__(handle, "get_result", get_result_impl)
        object.__setattr__(handle, "cancel", cancel_impl)

        return handle

    @staticmethod
    def _get_async_query_status(query_id: int) -> Any:
        """Get the current status of an async query."""
        from superset_core.queries.types import QueryStatus as QueryStatusType

        from superset.models.sql_lab import Query as QueryModel

        query = db.session.query(QueryModel).filter_by(id=query_id).one_or_none()
        if not query:
            return QueryStatusType.FAILED

        status_map = {
            "pending": QueryStatusType.PENDING,
            "running": QueryStatusType.RUNNING,
            "success": QueryStatusType.SUCCESS,
            "failed": QueryStatusType.FAILED,
            "timed_out": QueryStatusType.TIMED_OUT,
            "stopped": QueryStatusType.STOPPED,
        }
        return status_map.get(query.status, QueryStatusType.FAILED)

    @staticmethod
    def _get_async_query_result(query_id: int) -> Any:
        """Get the result of an async query."""
        from superset_core.queries.types import (
            QueryResult as QueryResultType,
            QueryStatus as QueryStatusType,
            StatementResult,
        )

        from superset.models.sql_lab import Query as QueryModel

        query = db.session.query(QueryModel).filter_by(id=query_id).one_or_none()
        if not query:
            return QueryResultType(
                status=QueryStatusType.FAILED,
                error_message="Query not found",
            )

        status = SQLExecutor._get_async_query_status(query_id)
        if status != QueryStatusType.SUCCESS:
            return QueryResultType(
                status=status,
                error_message=query.error_message,
                query_id=query_id,
            )

        # Fetch results from results backend
        if query.results_key:
            from superset import results_backend_manager

            results_backend = results_backend_manager.results_backend
            if results_backend is not None:
                blob = results_backend.get(query.results_key)
                if blob:
                    try:
                        payload = _decode_async_results_payload(blob)

                        statements = [
                            StatementResult(
                                original_sql=stmt_data.get("original_sql", ""),
                                executed_sql=stmt_data.get("executed_sql", ""),
                                data=_decode_async_statement_data(stmt_data),
                                row_count=stmt_data.get("row_count", 0),
                                truncated=stmt_data.get("truncated", False),
                                execution_time_ms=stmt_data.get("execution_time_ms"),
                            )
                            for stmt_data in payload.get("statements", [])
                        ]
                        return QueryResultType(
                            status=QueryStatusType.SUCCESS,
                            statements=statements,
                            query_id=query_id,
                            total_execution_time_ms=payload.get(
                                "total_execution_time_ms"
                            ),
                            is_cached=True,
                        )
                    except Exception as ex:
                        logger.exception("Error loading async query results")
                        return QueryResultType(
                            status=QueryStatusType.FAILED,
                            error_message=f"Error loading results: {str(ex)}",
                            query_id=query_id,
                        )

        return QueryResultType(
            status=QueryStatusType.FAILED,
            error_message="Results not available",
            query_id=query_id,
        )

    @staticmethod
    def _cancel_async_query(query_id: int, database: Database) -> bool:
        """Accept a stop with best-effort engine cancellation, or report a lost race."""
        from superset.common.db_query_status import QueryStatus as DBQueryStatus
        from superset.models.sql_lab import Query as QueryModel
        from superset.sql.execution.utils import finish_query_stop, set_query_stopped
        from superset.utils.dates import now_as_float

        query = db.session.query(QueryModel).filter_by(id=query_id).one_or_none()
        if not query or query.status in (
            DBQueryStatus.SUCCESS,
            DBQueryStatus.FAILED,
            DBQueryStatus.TIMED_OUT,
        ):
            return False

        with db.session.no_autoflush:
            if not set_query_stopped(query, now_as_float()):
                db.session.commit()  # pylint: disable=consider-using-transaction
                return False
            return finish_query_stop(
                query, lambda: SQLExecutor._cancel_query(database, query)
            )

    @staticmethod
    def _cancel_query(database: Database, query: Any) -> bool:
        """
        Cancel a running query.

        This method handles query cancellation for different database types.
        Some databases have implicit cancellation, others require explicit
        cursor-based cancellation.

        :param database: Database model instance
        :param query: Query model instance to cancel
        :returns: True if cancelled successfully, False otherwise
        """
        from superset.common.db_query_status import FINISHED_QUERY_STATUSES
        from superset.constants import QUERY_CANCEL_KEY, QUERY_EARLY_CANCEL_KEY
        from superset.utils.core import QuerySource

        # Some engines implicitly handle cancellation
        if database.db_engine_spec.has_implicit_cancel():
            return True

        # Some databases may need to make preparations for query cancellation
        database.db_engine_spec.prepare_cancel_query(query)

        # The query may have finished while the stop was being prepared
        if query.status in FINISHED_QUERY_STATUSES:
            return False

        # Check early cancellation flag
        if query.extra.get(QUERY_EARLY_CANCEL_KEY):
            return True

        # Get cancel ID
        cancel_query_id = query.extra.get(QUERY_CANCEL_KEY)
        if cancel_query_id is None:
            return False

        # Execute cancellation
        with database.get_sqla_engine(
            catalog=query.catalog,
            schema=query.schema,
            source=QuerySource.SQL_LAB,
        ) as engine:
            with contextlib.closing(engine.raw_connection()) as conn:
                database.db_engine_spec.prepare_connection(conn.dbapi_connection)
                with contextlib.closing(conn.cursor()) as cursor:
                    return database.db_engine_spec.cancel_query(
                        cursor, query, cancel_query_id
                    )
