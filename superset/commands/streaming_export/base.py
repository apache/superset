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
"""Base command for streaming CSV exports."""

from __future__ import annotations

import codecs
import csv
import io
import logging
import re
import time
import traceback
from abc import abstractmethod
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from contextlib import closing, contextmanager
from contextvars import copy_context
from decimal import Decimal
from numbers import Real
from typing import Any, NamedTuple, TypeVar

from flask import current_app as app, g
from flask.globals import _cv_app, _cv_request
from sqlalchemy import inspect
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import InstanceState
from werkzeug.local import LocalProxy

from superset import db
from superset.commands.base import BaseCommand
from superset.errors import SupersetError, SupersetErrorType
from superset.tasks.query_cancel import (
    cancel_chart_query,
    capture_cancel_query_id,
)
from superset.utils.csv import escape_value, format_decimal
from superset.utils.error_sanitization import sanitize_superset_error

logger = logging.getLogger(__name__)


class _RunningQuery(NamedTuple):
    """What cancelling the export's in-flight query needs."""

    database: Any
    cancel_query_id: str
    catalog: str | None
    schema: str | None


# Rows between two measurements of what a row export has written.
_BYTE_COUNT_EVERY = 1000

_T = TypeVar("_T")
_Y = TypeVar("_Y")

# Substrings of DBAPI error messages that indicate the failure is caused by
# the database account's own state (billing, suspension), not a Superset or
# query bug. These are downgraded to a warning so they don't page as
# unhandled application errors.
_CUSTOMER_CAUSED_DB_ERROR_PATTERNS = (
    re.compile(r"account is suspended", re.IGNORECASE),
    re.compile(r"lack of payment", re.IGNORECASE),
    # Statement/warehouse timeouts and cancellations are query-execution
    # outcomes (data size, warehouse sizing, user cancellation), not bugs.
    re.compile(r"statement or warehouse timeout", re.IGNORECASE),
    re.compile(r"statement reached its statement timeout", re.IGNORECASE),
    re.compile(r"sql execution canceled", re.IGNORECASE),
)


def _is_customer_caused_db_error(ex: Exception) -> bool:
    """Whether a DB error was caused by the database account's own state."""
    if not isinstance(ex, DBAPIError):
        return False
    message = str(getattr(ex, "orig", ex))
    return any(
        pattern.search(message) for pattern in _CUSTOMER_CAUSED_DB_ERROR_PATTERNS
    )


def _reload_if_detached(instance: _T) -> _T:
    """
    Return ``instance`` loaded again by primary key if it is a detached ORM
    instance, otherwise ``instance`` itself.

    The WSGI server only iterates a streaming body after the view has
    returned, and by then Flask has torn the request down, removing the
    metadata session that loaded the instance. Any attribute that session
    expired (the event logger commits once the view returns), even the
    primary key, would then raise ``DetachedInstanceError``.

    Reloading rather than merging means values read during the request are
    never written back over changes made since, by the commit that follows
    building the engine.
    """
    state = inspect(instance, raiseerr=False)
    if not isinstance(state, InstanceState) or not state.detached:
        return instance

    reloaded = db.session.get(state.class_, state.identity)
    if reloaded is None:
        # Fail closed: e.g. without the acting user, impersonation would fall
        # back to the connection's own credentials.
        raise RuntimeError(f"{state.class_.__name__} {state.identity} no longer exists")
    return reloaded


def _reload_on_this_session(instance: _T) -> _T:
    """Return ``instance`` loaded again on the calling context's own session.

    Unconditional, unlike ``_reload_if_detached``: an instance that is still
    attached stays bound to the session that loaded it, so reading an attribute
    that session has expired lazily loads it *through that session*. The
    export's cancel runs on the task's timer thread while the export is still
    using its own session on another, and a ``Session`` is not safe to use from
    two threads at once.

    Falls back to ``instance`` when there is nothing to load it by, or when the
    row is gone: the cancel is best effort, and a database that was deleted
    mid-export has nothing left to cancel against.
    """
    state = inspect(instance, raiseerr=False)
    if not isinstance(state, InstanceState) or state.identity is None:
        return instance
    reloaded = db.session.get(state.class_, state.identity)
    return instance if reloaded is None else reloaded


def _reload_detached_acting_user() -> None:
    """
    Point ``g.user`` at the acting user loaded again if it was detached.

    Users that are not ORM instances, such as embedded guest users, are left
    as they are.
    """
    user = getattr(g, "user", None)
    if isinstance(user, LocalProxy):
        # Flask-AppBuilder sets ``g.user`` to Flask-Login's ``current_user``.
        user = user._get_current_object()

    reloaded = _reload_if_detached(user)
    if reloaded is user:
        return
    g.user = reloaded
    if getattr(g, "_login_user", None) is user:
        # Keep Flask-Login's ``current_user`` on the same, reloaded user.
        g._login_user = reloaded


def _classify_stream_error(e: Exception, database: Any) -> str:
    """
    Classify an exception raised mid-stream and return the message to send
    to the client.

    A classified, customer-caused error (e.g. a suspended Snowflake account
    for lack of payment) is expected noise for error monitoring; it's logged at
    warning level with its specific message. Only a truly unclassified
    failure is logged at error level with a traceback.
    """
    try:
        # The body usually streams after the view returned, and the export's
        # own session has been closed by now: reload what was detached.
        database = _reload_if_detached(database)
        _reload_detached_acting_user()
        superset_errors = database.db_engine_spec.extract_errors(
            e, database_name=database.database_name
        )
        if not isinstance(superset_errors, list):
            superset_errors = []
    except Exception:  # noqa: BLE001
        superset_errors = []

    known_customer_errors = [
        error
        for error in superset_errors
        if isinstance(error, SupersetError)
        and error.error_type != SupersetErrorType.GENERIC_DB_ENGINE_ERROR
    ]
    if known_customer_errors:
        error = known_customer_errors[0]
        logger.warning("Error in streaming CSV generator: %s (%s)", error.message, e)
        # Embedded guests get the same redaction as the chart-data response.
        return sanitize_superset_error(error).message

    log = logger.warning if _is_customer_caused_db_error(e) else logger.error
    log("Error in streaming CSV generator: %s", e)
    log("Traceback: %s", traceback.format_exc())
    return "Export failed. Please try again in some time."


def encode_csv_stream(
    chunks: Iterable[str], encoding: str
) -> Generator[bytes, None, None]:
    """
    Encode streamed CSV chunks with the configured CSV_EXPORT encoding.

    Werkzeug encodes ``str`` chunks of a response body as plain UTF-8, which
    ignores the configured encoding. An incremental encoder is used so that
    codecs with a preamble, such as the default "utf-8-sig", write the byte
    order mark once at the start of the file rather than once per chunk.

    Args:
        chunks: CSV data chunks as strings
        encoding: Name of the codec to encode the chunks with

    Yields:
        Encoded CSV data chunks
    """
    encoder = codecs.getincrementalencoder(encoding)()
    for chunk in chunks:
        if data := encoder.encode(chunk):
            yield data
    if data := encoder.encode("", final=True):
        yield data


class BaseStreamingCSVExportCommand(BaseCommand):
    """
    Base class for streaming CSV export commands.

    Provides shared functionality for:
    - Generating CSV data in chunks
    - Managing database connections
    - Buffering data for efficient streaming
    - Error handling with user-friendly messages

    Subclasses must implement:
    - _get_sql_and_database(): Return SQL query string and database object
    - _get_row_limit(): Return optional row limit for the export
    """

    def __init__(
        self,
        chunk_size: int = 1000,
        *,
        progress_callback: Callable[[int, int], None] | None = None,
        raise_on_error: bool = False,
        cancellable: bool = False,
    ):
        """
        Initialize the streaming export command.

        Args:
            chunk_size: Number of rows to fetch per database query (default: 1000)
            progress_callback: Called with (rows, bytes) written so far every
                time a chunk is flushed, and once more when the export
                finishes. A consumer that keeps the file (rather than
                streaming it to a browser) needs the counts for its own
                bookkeeping, and the stream itself carries no row count.
            raise_on_error: Let a failure mid-stream propagate instead of
                yielding the ``__STREAM_ERROR__`` marker the browser-facing
                path relies on. A consumer that writes the chunks to a file
                must not store a truncated export as a complete one, so it
                asks for the exception.
            cancellable: Capture an engine cancel handle so the caller can
                stop the query from outside. Costs a session-id round trip
                before the statement, so it is asked for only by a caller
                that can act on it -- the export task, on its time limit.
        """
        self._chunk_size = chunk_size
        self._progress_callback = progress_callback
        # Set by a consumer of ``run_rows`` that knows what the rows are
        # costing on disk; a row stream carries no byte count of its own.
        self._byte_counter: Callable[[], int] | None = None
        self._raise_on_error = raise_on_error
        self._cancellable = cancellable
        # Set while a statement is in flight, for cancel_running_query().
        self._running_query: _RunningQuery | None = None

    @abstractmethod
    def _get_sql_and_database(self) -> tuple[str, Any, str | None, str | None]:
        """
        Get the SQL query, database, catalog, and schema for execution.

        The returned SQL is expected to already carry any
        ``is_split=False`` mutation applied upstream (e.g. by
        ``get_query_str_extended`` for charts, or SQL Lab's stored
        ``executed_sql``); ``run()`` applies the complementary
        ``is_split=True`` mutation exactly once before execution, so the
        mutator fires once total under either ``MUTATE_AFTER_SPLIT``
        setting.

        Returns:
            Tuple of (sql_query, database_object, catalog, schema)
        """

    @abstractmethod
    def _get_row_limit(self) -> int | None:
        """
        Get the row limit for the export.

        Returns:
            Row limit or None for unlimited
        """

    def _write_csv_header(
        self, columns: list[str], csv_writer: Any, buffer: io.StringIO
    ) -> tuple[str, int]:
        """Write CSV header and return header data with byte count."""
        # Mirror the non-streaming export path (df_to_escaped_csv): header
        # cells can carry attacker-influenced labels, so neutralize
        # spreadsheet formula prefixes here too.
        csv_writer.writerow(
            [
                escape_value(column) if isinstance(column, str) else column
                for column in columns
            ]
        )
        header_data = buffer.getvalue()
        total_bytes = len(header_data.encode("utf-8"))
        buffer.seek(0)
        buffer.truncate()
        return header_data, total_bytes

    def _format_row_values(
        self, row: tuple[Any, ...], decimal_separator: str | None
    ) -> list[Any]:
        """
        Format row values: escape string cells against CSV formula injection
        and apply the custom decimal separator if specified.

        Args:
            row: Database row as a tuple
            decimal_separator: Custom decimal separator (e.g., ",") or None

        Returns:
            List of formatted values
        """
        active_decimal_separator = (
            decimal_separator
            if decimal_separator and decimal_separator != "."
            else None
        )

        formatted: list[Any] = []
        for value in row:
            # Escape string cells so spreadsheet formula prefixes (= + - @ |,
            # leading tab/CR) are neutralized, mirroring the non-streaming
            # CSV path (superset.utils.csv.df_to_escaped_csv).
            if isinstance(value, str):
                formatted.append(escape_value(value))
            # Apply the custom decimal separator to any real numeric value
            # (float, decimal.Decimal, numpy numeric types, ...). Booleans are
            # technically a numeric type in Python but should never be rewritten
            # as numbers in CSV output.
            elif isinstance(value, Decimal):
                decimal_value = format_decimal(value)
                if active_decimal_separator is not None:
                    decimal_value = str(decimal_value).replace(
                        ".", active_decimal_separator
                    )
                formatted.append(decimal_value)
            elif isinstance(value, bool):
                formatted.append(value)
            elif active_decimal_separator is not None and isinstance(
                value, (float, Real)
            ):
                # Format numeric values with custom decimal separator
                formatted.append(str(value).replace(".", active_decimal_separator))
            else:
                formatted.append(value)
        return formatted

    def _process_rows(
        self,
        result_proxy: Any,
        csv_writer: Any,
        buffer: io.StringIO,
        limit: int | None,
        decimal_separator: str | None = None,
    ) -> Generator[tuple[str, int, int], None, None]:
        """
        Process database rows and yield CSV data chunks.

        Args:
            result_proxy: SQLAlchemy result proxy
            csv_writer: CSV writer instance
            buffer: StringIO buffer for CSV data
            limit: Maximum number of rows to process, or None for unlimited
            decimal_separator: Custom decimal separator (e.g., ",") or None

        Yields tuples of (data_chunk, row_count, byte_count).
        """
        row_count = 0
        flush_threshold = 65536  # 64KB

        for row in self._iterate_rows(result_proxy, limit):
            csv_writer.writerow(self._format_row_values(row, decimal_separator))
            row_count += 1

            # Check buffer size and flush if needed
            current_size = buffer.tell()
            if current_size >= flush_threshold:
                data = buffer.getvalue()
                data_bytes = len(data.encode("utf-8"))
                yield data, row_count, data_bytes
                buffer.seek(0)
                buffer.truncate()

        # Flush remaining buffer
        if remaining_data := buffer.getvalue():
            data_bytes = len(remaining_data.encode("utf-8"))
            yield remaining_data, row_count, data_bytes

    def _iterate_rows(
        self,
        result_proxy: Any,
        limit: int | None,
    ) -> Generator[tuple[Any, ...], None, None]:
        """
        Fetch rows in batches from the cursor and yield them as they came.

        The one place rows are read, so no consumer can disagree about
        batching or where a row cap applies. Values are deliberately left
        alone: turning a ``Decimal`` into text and rewriting a decimal
        separator is right for CSV and wrong for a spreadsheet cell, so each
        consumer applies its own rendering.

        Args:
            result_proxy: SQLAlchemy result proxy
            limit: Maximum number of rows to yield, or None for unlimited
        """
        row_count = 0
        while rows := result_proxy.fetchmany(self._chunk_size):
            for row in rows:
                # Apply limit if specified
                if limit is not None and row_count >= limit:
                    return
                yield row
                row_count += 1

    def _execute_query_and_stream(
        self,
        sql: str,
        database: Any,
        limit: int | None,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> Generator[str, None, None]:
        """Execute query with streaming and yield CSV chunks."""
        start_time = time.time()
        total_bytes = 0

        # Get CSV export configuration. CSV_EXPORT has an explicit default in
        # config.py, so index directly rather than using .get() with a hardcoded
        # fallback that would silently mask a misconfiguration removing the key.
        #
        # The streaming path only honors the `sep` and `decimal` keys from
        # CSV_EXPORT. Unlike the non-streaming path in
        # superset.charts.client_processing (which builds the whole file with a
        # single DataFrame.to_csv(**CSV_EXPORT) call), this path writes rows
        # incrementally via csv.writer, so the remaining pandas to_csv kwargs
        # (e.g. quotechar, lineterminator) do not map onto it and are
        # intentionally not applied here. The `encoding` key is applied by the
        # API layer when it encodes the streamed chunks (see encode_csv_stream).
        csv_export_config = app.config["CSV_EXPORT"]
        delimiter = csv_export_config.get("sep", ",")
        decimal_separator = csv_export_config.get("decimal", ".")

        with self._open_result(sql, database, catalog, schema) as (
            columns,
            result_proxy,
        ):
            # Use StringIO with csv.writer for proper escaping
            # Apply delimiter from CSV_EXPORT config
            buffer = io.StringIO()
            csv_writer = csv.writer(
                buffer, delimiter=delimiter, quoting=csv.QUOTE_MINIMAL
            )

            # Write CSV header
            header_data, header_bytes = self._write_csv_header(
                columns, csv_writer, buffer
            )
            total_bytes += header_bytes
            yield header_data

            # Process rows and yield chunks
            row_count = 0
            for data_chunk, rows_processed, chunk_bytes in self._process_rows(
                result_proxy, csv_writer, buffer, limit, decimal_separator
            ):
                total_bytes += chunk_bytes
                row_count = rows_processed
                yield data_chunk
                if self._progress_callback:
                    self._progress_callback(row_count, total_bytes)

            if self._progress_callback:
                # Fires even for an empty result set, so a consumer
                # never has to tell "no rows" from "never ran".
                self._progress_callback(row_count, total_bytes)

            # Log completion
            total_time = time.time() - start_time
            total_mb = total_bytes / (1024 * 1024)
            logger.info(
                "Streaming CSV completed: %s rows, %.1fMB in %.2fs",
                f"{row_count:,}",
                total_mb,
                total_time,
            )

    @contextmanager
    def _open_result(
        self,
        sql: str,
        database: Any,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> Iterator[tuple[list[str], Any]]:
        """Execute ``sql`` and yield its ``(column names, result proxy)``.

        Shared by every shape of streaming export -- CSV chunks for a browser,
        rows for a spreadsheet writer -- so none of the connection handling
        below can drift between them.
        """
        with db.session() as session:
            # Load the database again rather than merging it, see
            # _reload_if_detached.
            merged_database = _reload_if_detached(database)

            # `is_split=True` mirrors the non-streaming download path exactly:
            # Database.get_df() -> _execute_sql_with_mutation_and_logging()
            # always calls mutate_sql_based_on_config(..., is_split=True) on
            # SQL Lab's stored select_sql/executed_sql, and the chart query
            # path applies its own mutation upstream (in
            # get_query_str_extended, with is_split=False) before landing
            # here. Since `is_split` and `MUTATE_AFTER_SPLIT` are compared
            # for equality, `is_split=True` is the complement of that
            # upstream chart mutation -- together they mutate the SQL
            # exactly once for either MUTATE_AFTER_SPLIT setting, instead of
            # double-mutating when it's False and never mutating when it's
            # True.
            mutated_sql = merged_database.mutate_sql_based_on_config(sql, is_split=True)

            with merged_database.get_sqla_engine(
                catalog=catalog, schema=schema
            ) as engine:
                # Building the engine may have refreshed the user's OAuth2
                # token, which is only staged on the session. Commit it, as the
                # buffered export's query logging does, instead of losing it
                # when the session closes (a single-use refresh token would be
                # spent), and so no metadata transaction is held open while the
                # rows stream.
                session.commit()  # pylint: disable=consider-using-transaction
                with engine.connect() as connection:
                    # Read before the export runs, on a cursor of its own.
                    # ``get_cancel_query_id`` *executes* a statement on the
                    # cursor it is handed (``SELECT CONNECTION_ID()`` on
                    # MySQL, ``pg_backend_pid()`` on Postgres), so reading it
                    # from the streaming cursor would replace the rows the
                    # export is there to fetch.
                    cancel_query_id = self._cancel_handle(merged_database, connection)
                    if self._cancellable:
                        # The commit above expired the Database, so reading its
                        # engine spec just now opened a metadata transaction of
                        # its own -- and nothing else would close it before the
                        # export ends an hour later, holding its lock on ``dbs``
                        # against a migration for all of it. Only a cancellable
                        # export reads the spec, so only it has one to close.
                        session.commit()  # pylint: disable=consider-using-transaction
                    # Published before the statement is submitted and left
                    # until it finishes, so a caller that runs out of time can
                    # cancel it whatever the export was doing: still waiting on
                    # the warehouse, reading rows, or suspended while the
                    # writer works. An exception inside the generator reaches
                    # only the second of those, and a soft limit's signal does
                    # not reach the first at all -- the worker is inside the
                    # driver, where no Python handler runs -- which is why
                    # ``export_full_data`` also cancels from a thread of its
                    # own.
                    self._running_query = (
                        _RunningQuery(merged_database, cancel_query_id, catalog, schema)
                        if cancel_query_id is not None
                        else None
                    )
                    result_proxy = connection.execution_options(
                        stream_results=True, no_parameters=True
                    ).exec_driver_sql(mutated_sql)
                    yield list(result_proxy.keys()), result_proxy
                    # Cleared only on a clean finish. A soft limit raised while
                    # executing or fetching unwinds this frame, closing the
                    # generators, before the task's handler calls
                    # ``cancel_running_query`` -- a ``finally`` here would have
                    # dropped the handle it needs.
                    self._running_query = None

    def cancel_running_query(self) -> bool:
        """Stop the export's query on the warehouse, if one is still running.

        Closing the connection as the stack unwinds does not stop the query on
        every engine, so an export abandoned part-way can leave it running for
        as long as the warehouse allows. Called by whoever gave up -- the task
        on its soft time limit -- because the export itself may be suspended
        inside the writer when that happens.
        """
        running = self._running_query
        if running is None:
            return False
        # Loaded again on the caller's own session: by the time whoever gave up
        # gets here the export's session may be gone (detached and expired, so
        # every attribute the cancel reads would raise) or may still be open on
        # another thread, which is worse -- a lazy load from here would use that
        # session concurrently with the export itself.
        database = _reload_on_this_session(running.database)
        return cancel_chart_query(
            database,
            running.cancel_query_id,
            catalog=running.catalog,
            schema=running.schema,
        )

    def _cancel_handle(self, database: Any, connection: Any) -> str | None:
        """An engine cancel handle for the session the export will run in.

        Taken on a scratch cursor of the connection, before the export's own
        statement is submitted: the handle identifies the session (MySQL's
        connection id, Postgres's backend pid), so a cursor of the same
        connection answers for the query that runs next.

        Engines that only know the id once a statement has run
        (``has_query_id_before_execute`` False) are left non-cancellable
        rather than read afterwards, which would discard the export's rows.
        Best effort otherwise: an engine that raises trying leaves the export
        non-cancellable rather than failing it.
        """
        if not self._cancellable:
            # Nobody is in a position to use it, and reading one costs a
            # round trip on every export, the uncapped flag off included.
            return None
        if not database.db_engine_spec.has_query_id_before_execute:
            return None
        try:
            with closing(connection.connection.cursor()) as cursor:
                return capture_cancel_query_id(database, cursor)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not capture a cancel handle for the export query",
                exc_info=True,
            )
            return None

    def _execute_query_and_stream_rows(
        self,
        sql: str,
        database: Any,
        limit: int | None,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> Generator[Sequence[Any], None, None]:
        """Execute the query and yield the header, then one list per data row.

        The cursor's own values, before the CSV path renders them as text: a
        spreadsheet writer needs cells rather than characters, and a
        ``Decimal`` written as "-12.50" or a float rewritten with a comma
        decimal separator lands in the workbook as text rather than a number.
        """
        start_time = time.time()

        with self._open_result(sql, database, catalog, schema) as (
            columns,
            result_proxy,
        ):
            yield columns
            row_count = 0
            written = 0
            for row in self._iterate_rows(result_proxy, limit):
                yield row
                row_count += 1
                if self._progress_callback:
                    # Measured every so often rather than per row: it stats
                    # the writer's temp files, and a consumer acting on it
                    # (a size ceiling) is not served by finer resolution.
                    if self._byte_counter and row_count % _BYTE_COUNT_EVERY == 0:
                        written = self._byte_counter()
                    self._progress_callback(row_count, written)

            if self._progress_callback:
                # Fires even for an empty result set, so a consumer never has
                # to tell "no rows" from "never ran".
                if self._byte_counter:
                    written = self._byte_counter()
                self._progress_callback(row_count, written)

            logger.info(
                "Streaming rows completed: %s rows in %.2fs",
                f"{row_count:,}",
                time.time() - start_time,
            )

    def _handle_stream_error(self, error: Exception, database: Any) -> str:
        """Report a failure that happened mid-stream.

        By then the response headers are long gone, so the browser-facing path
        detects a failed export from a marker in the body. A consumer that
        writes the chunks to a file instead gets the exception: it must not
        keep a truncated export as a complete one.
        """
        message = _classify_stream_error(error, database)
        if self._raise_on_error:
            raise error
        return f"__STREAM_ERROR__:{message}\n"

    def run(self) -> Callable[[], Iterator[str]]:
        """
        Execute the streaming CSV export.

        Returns:
            A callable that returns an iterator yielding CSV data chunks as
            strings. Call it while handling the request: the iterator then
            runs the export inside that request's context, even though the
            body is only streamed once the view has returned. Outside a
            request, consume the iterator inside the caller's app context;
            it then runs as the caller's ``g.user`` (set it with
            ``override_user``).
        """
        # Load all needed data while session is still active
        # to avoid DetachedInstanceError
        sql, database, catalog, schema = self._get_sql_and_database()
        limit = self._get_row_limit()

        def csv_generator() -> Generator[str, None, None]:
            """Generator that yields CSV data chunks."""
            try:
                _reload_detached_acting_user()
                yield from self._execute_query_and_stream(
                    sql, database, limit, catalog, schema
                )
            except Exception as e:
                yield self._handle_stream_error(e, database)

        return self._bound(csv_generator)

    def set_byte_counter(self, counter: Callable[[], int] | None) -> None:
        """Tell the row stream how to measure what it has written.

        ``run_rows`` yields cell values, not encoded text, and the writer
        consuming them buffers to its own files, so the stream cannot say how
        large the export has grown. A consumer that can -- the spreadsheet
        writer -- supplies it here, and progress reports it instead of zero.
        """
        self._byte_counter = counter

    def run_rows(self) -> Callable[[], Iterator[Sequence[Any]]]:
        """
        Execute the export as rows rather than CSV text.

        Returns:
            A callable that returns an iterator yielding the header row first
            and then one list per data row, bound to the current request the
            same way :meth:`run` binds its chunks.

        Unlike :meth:`run` this never swallows a failure into the stream:
        there is no marker row a consumer could tell apart from data, so the
        exception propagates and ``raise_on_error`` does not apply.
        """
        # Load all needed data while session is still active
        # to avoid DetachedInstanceError
        sql, database, catalog, schema = self._get_sql_and_database()
        limit = self._get_row_limit()

        def row_generator() -> Generator[Sequence[Any], None, None]:
            _reload_detached_acting_user()
            yield from self._execute_query_and_stream_rows(
                sql, database, limit, catalog, schema
            )

        return self._bound(row_generator)

    def _bound(
        self, make_generator: Callable[[], Generator[_Y, None, None]]
    ) -> Callable[[], Iterator[_Y]]:
        """
        Wrap a generator factory so it runs bound to the current request, if any.

        The export runs inside the request it belongs to, as the buffered
        export does, not merely inside an app context. Code on the
        connection path depends on it: Snowflake only uses the user's
        OAuth2 token inside a request, the OAuth2 redirect URI may be
        built from it, and the query source passed to
        DB_CONNECTION_MUTATOR is read from it.

        The request's contexts are recorded here and pushed again only
        while the body is iterated, as ``flask.stream_with_context`` does
        from Flask 3.1.2. Pushing them up front, as older releases do,
        leaves them on the worker thread when the response never reaches
        the server (e.g. an ``after_request`` hook fails), and later
        requests on that thread would inherit this one's ``g`` and user.
        """

        def stream() -> Iterator[_Y]:
            request_context = _cv_request.get(None)
            if request_context is None:
                return make_generator()
            app_context = _cv_app.get()

            def in_request() -> Generator[_Y, None, None]:
                if _cv_request.get(None) is request_context:
                    # Pulled while the request is still being handled: its
                    # contexts are already active, and pushing them again here
                    # would leave a token Flask's own pop can't reset.
                    yield from make_generator()
                    return
                with app_context, request_context:
                    yield from make_generator()

            def generator_in_request() -> Generator[_Y, None, None]:
                # Step the export in a contextvars Context of its own, so the
                # request's contexts are only ever pushed there, never on the
                # worker thread: a body the server abandons mid-stream (e.g.
                # an error raised while encoding keeps it alive on a
                # traceback) or closes from another thread can't leave them
                # behind for the thread's next request to inherit.
                context = copy_context()
                inner = in_request()
                try:
                    while True:
                        try:
                            chunk = context.run(next, inner)
                        except StopIteration:
                            return
                        yield chunk
                finally:
                    context.run(inner.close)

            return generator_in_request()

        return stream
