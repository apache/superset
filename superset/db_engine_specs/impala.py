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

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Optional, TYPE_CHECKING
from weakref import WeakKeyDictionary
from zoneinfo import ZoneInfo

from flask import current_app as app
from flask_babel import gettext as __
from sqlalchemy import text, types
from sqlalchemy.engine import Engine
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.sql.expression import ColumnClause

from superset import db
from superset.constants import QUERY_EARLY_CANCEL_KEY, TimeGrain
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    DatabaseCategory,
    TIME_LIMIT_EXCEPTIONS,
    TimestampExpression,
)
from superset.exceptions import QueryObjectValidationError, QueryStoppedException
from superset.models.sql_lab import Query
from superset.utils.core import QueryStatus
from superset.utils.hive import (
    guard_cursor,
    guard_cursor_factory,
    guard_engine_connections,
    real_cursor,
    ThriftClientGuard,
)
from superset.utils.network import get_ssrf_safe_requester, is_safe_host
from superset.utils.temporal_semantics import zone_needs_no_conversion, zone_sql_literal

if TYPE_CHECKING:
    from superset.models.core import Database

logger = logging.getLogger(__name__)
# Query 5543ffdf692b7d02:f78a944000000000: 3% Complete (17 out of 547)
QUERY_PROGRESS_REGEX = re.compile(r"Query.*: (?P<query_progress>[0-9]+)%")

# SQL Lab queries whose result fetch watches for a stop, keyed by the driver
# operation ``handle_cursor`` polled. ``fetch_data`` reads rows from that same
# operation, also through wrapper cursors such as SQLExecutor's row budget, and
# an entry goes away with its operation.
_STOP_WATCHED_OPERATIONS: WeakKeyDictionary[Any, Query] = WeakKeyDictionary()


class ImpalaFetchStoppedError(QueryStoppedException):
    """A stop committed for a SQL Lab query ended its result fetch."""


class ImpalaEngineSpec(BaseEngineSpec):
    """Engine spec for Cloudera's Impala"""

    engine = "impala"
    engine_name = "Apache Impala"
    # The engine's default text comparison is binary, so a mirrored
    # ``partition_col = T(v)`` agrees with the ``col = v`` it stands in for.
    binary_string_comparison = True

    # A numeric key does not reveal its bucket size or timezone.
    partition_value_transform_default = None
    # Impala tables are laid out as partition directories, so mirroring a filter
    # onto the partition column lets the engine prune them.
    supports_partition_filter_mapping = True
    supports_timezone_bucketing = True
    supports_timezone_instants = True

    metadata = {
        "description": (
            "Apache Impala is an open-source massively parallel "
            "processing SQL query engine."
        ),
        "logo": "apache-impala.png",
        "homepage_url": "https://impala.apache.org/",
        "categories": [
            DatabaseCategory.APACHE_PROJECTS,
            DatabaseCategory.QUERY_ENGINES,
            DatabaseCategory.OPEN_SOURCE,
        ],
        "pypi_packages": ["impyla"],
        "connection_string": "impala://{hostname}:{port}/{database}",
        "default_port": 21050,
    }

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.MINUTE: "TRUNC({col}, 'MI')",
        TimeGrain.HOUR: "TRUNC({col}, 'HH')",
        TimeGrain.DAY: "TRUNC({col}, 'DD')",
        TimeGrain.WEEK: "TRUNC({col}, 'D')",
        TimeGrain.MONTH: "TRUNC({col}, 'MONTH')",
        TimeGrain.QUARTER: "TRUNC({col}, 'Q')",
        TimeGrain.YEAR: "TRUNC({col}, 'YYYY')",
    }

    #: Grains truncated on the wall clock of a zone. Any other grain, such as one a
    #: deployment adds, is refused.
    _timezone_grains = frozenset(
        {
            TimeGrain.MINUTE,
            TimeGrain.HOUR,
            TimeGrain.DAY,
            TimeGrain.WEEK,
            TimeGrain.MONTH,
            TimeGrain.QUARTER,
            TimeGrain.YEAR,
        }
    )

    @classmethod
    def get_timezone_timestamp_expr(
        cls,
        col: ColumnClause,
        pdf: str | None,
        time_grain: str | None,
        zone: ZoneInfo | str,
    ) -> TimestampExpression:
        """
        Bucket in ``zone``. See ``BaseEngineSpec.get_timezone_timestamp_expr``.

        Impala has no zone-aware column type, so stored values are naive UTC and
        need no conversion in UTC.
        """
        if not time_grain or cls.has_no_time_of_day(col, pdf):
            return cls.get_timestamp_expr(col, pdf, time_grain)
        if zone_needs_no_conversion(str(zone)):
            return cls.get_timestamp_expr(col, pdf, time_grain)

        source, _ = cls.get_timezone_bucketing_source(col, pdf)
        expr = cls._timezone_grain_sql(source, time_grain, zone)
        return TimestampExpression(expr, col, type_=types.DateTime())

    @classmethod
    def _timezone_grain_sql(
        cls, col: str, time_grain: str, zone: ZoneInfo | str
    ) -> str:
        """
        The SQL that buckets ``col``, a naive UTC template, by ``time_grain``.

        :raises ValueError: the zone is not a known IANA zone
        :raises QueryObjectValidationError: the grain has no expression in a time zone
        """
        literal = zone_sql_literal(zone)
        template = cls.get_time_grain_expressions().get(time_grain)
        if not template or time_grain not in cls._timezone_grains:
            raise QueryObjectValidationError(
                __(
                    "Time grain %(grain)s cannot be used with the time zone of the "
                    "dataset on this database.",
                    grain=time_grain,
                )
            )
        return template.replace("{col}", f"FROM_UTC_TIMESTAMP({col}, {literal})")

    @classmethod
    def get_timezone_instant_expr(
        cls,
        col: ColumnClause,
        pdf: str | None,
        time_grain: str,
        zone: ZoneInfo | str,
    ) -> TimestampExpression:
        """
        The start of the bucket. See ``BaseEngineSpec.get_timezone_instant_expr``.

        That is the bucket on the wall clock, less the UTC offset of the row::

            bucket - (wall - instant)
        """
        source, _ = cls.get_timezone_bucketing_source(col, pdf)
        bucket = cls._timezone_grain_sql(source, time_grain, zone)
        wall = f"FROM_UTC_TIMESTAMP({source}, {zone_sql_literal(zone)})"
        offset = f"UNIX_TIMESTAMP({wall}) - UNIX_TIMESTAMP({source})"
        expr = f"SECONDS_SUB({bucket}, {offset})"
        return TimestampExpression(expr, col, type_=types.DateTime())

    has_query_id_before_execute = False

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "from_unixtime({col})"

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        # Impala's ``/`` always returns DOUBLE, which ``from_unixtime(BIGINT)``
        # rejects, so convert the whole seconds with ``DIV`` and add the rest back.
        return (
            "MILLISECONDS_ADD(CAST(from_unixtime(({col}) DIV 1000) AS TIMESTAMP),"
            " MOD(({col}), 1000))"
        )

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        # See ``epoch_ms_to_dttm``.
        return (
            "MICROSECONDS_ADD(CAST(from_unixtime(({col}) DIV 1000000) AS TIMESTAMP),"
            " MOD(({col}), 1000000))"
        )

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: dict[str, Any] | None = None
    ) -> str | None:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, types.Date):
            return f"CAST('{dttm.date().isoformat()}' AS DATE)"
        if isinstance(sqla_type, types.TIMESTAMP):
            return f"""CAST('{dttm.isoformat(timespec="microseconds")}' AS TIMESTAMP)"""
        return None

    @classmethod
    def get_schema_names(cls, inspector: Inspector) -> set[str]:
        with inspector.engine.connect() as conn:
            return {
                row[0]
                for row in conn.execute(text("SHOW SCHEMAS"))
                if not row[0].startswith("_")
            }

    @classmethod
    def has_implicit_cancel(cls) -> bool:
        """
        Keep the HTTP cancel available to callers without a polling loop, such as
        chart and MCP cancellation. SQL Lab stops are routed to the live cursor by
        ``prepare_cancel_query``.
        """
        return False

    @classmethod
    @guard_cursor
    def execute(
        cls,
        cursor: Any,
        query: str,
        database: Database,
        **kwargs: Any,
    ) -> None:
        try:
            cursor.execute_async(query)
        except TIME_LIMIT_EXCEPTIONS:
            raise
        except Exception as ex:
            raise cls.get_dbapi_mapped_exception(ex) from ex

    @classmethod
    @guard_cursor
    def fetch_data(cls, cursor: Any, limit: int | None = None) -> list[tuple[Any, ...]]:
        """Wait for asynchronous operations using the public cursor API.

        For a SQL Lab query that ``handle_cursor`` polled, a committed stop is
        also checked while the results are read (see ``_stop_checked_fetch``).

        On a time limit, only cancel before abandoning locally: alerts/reports
        have a short soft-to-hard limit gap. CancelOperation itself is not
        bounded here; configure a driver network timeout or increase
        ALERT_REPORTS_WORKING_TIME_OUT_LAG for Impala alerts/reports.
        """
        try:
            if callable(getattr(cursor, "execute_async", None)):
                from impala.error import Error

                deadline = time.monotonic() + app.config["SQLLAB_TIMEOUT"]
                try:
                    while cursor.is_executing():
                        if time.monotonic() >= deadline:
                            cls._cancel_operation(cursor)
                            raise TimeoutError(
                                "Timed out waiting for the Impala operation"
                            )
                        time.sleep(0.1)
                    if cursor.execution_failed():
                        # Fetching surfaces the driver's detailed asynchronous error,
                        # including errors on statements that produce no result set.
                        cursor.fetchall()
                except Error as ex:
                    raise cls.get_dbapi_mapped_exception(ex) from ex
            operation = getattr(cursor, "_last_operation", None)
            try:
                query = _STOP_WATCHED_OPERATIONS.get(operation)
            except TypeError:
                # The cursor exposes no driver operation that could be watched.
                query = None
            if query is None:
                return super().fetch_data(cursor, limit)
            with cls._stop_checked_fetch(cursor, operation, query):
                return super().fetch_data(cursor, limit)
        except TIME_LIMIT_EXCEPTIONS as ex:
            cls._cancel_operation_on_time_limit(cursor, fetch_time_limit=ex)
            raise

    @classmethod
    @contextmanager
    def _stop_checked_fetch(
        cls, cursor: Any, operation: Any, query: Query
    ) -> Iterator[None]:
        """
        Check for a committed stop before each result RPC of a SQL Lab query.

        Impala reports a streaming SELECT as finished once its rows can be
        fetched, so most of such a query runs while the worker reads results,
        after ``handle_cursor`` stopped polling. The driver issues one fetch RPC
        at a time, and while the coordinator's ``FETCH_ROWS_TIMEOUT_MS`` is
        positive each returns within it even when no rows are ready, so a stop
        goes unseen for at most about that plus the poll interval. A stop is applied
        on the worker's own cursor and thread, as in ``handle_cursor``, so no
        second connection or HTTP call is involved.
        """
        fetch = operation.fetch
        # Read once: after a failed check the instance can be expired in a
        # session that cannot load it, so reading it then would raise again.
        query_id = query.id
        interval = app.config["DB_POLL_INTERVAL_SECONDS"].get(cls.engine, 5)
        last_check: float | None = None
        checking = True

        def fetch_unless_stopped(*args: Any, **kwargs: Any) -> Any:
            nonlocal last_check, checking
            now = time.monotonic()
            if checking and (last_check is None or now - last_check >= interval):
                last_check = now
                try:
                    stopped = cls._stop_requested(query, query_id)
                except TIME_LIMIT_EXCEPTIONS:
                    raise
                except Exception:  # pylint: disable=broad-except
                    # A metadata hiccup must not fail a query nobody stopped.
                    logger.warning(
                        "Query %s: stop check failed while fetching", query_id
                    )
                    checking = False
                    stopped = False
                if stopped:
                    cls._cancel_operation(cursor, query_id)
                    raise ImpalaFetchStoppedError(
                        f"Query {query_id} was stopped while fetching results"
                    )
            return fetch(*args, **kwargs)

        # Restore exactly what was there: a driver operation normally has no
        # fetch of its own, so removing the wrapper re-exposes the method.
        had_own_fetch = "fetch" in getattr(operation, "__dict__", {})
        operation.fetch = fetch_unless_stopped
        try:
            yield
        finally:
            if had_own_fetch:
                operation.fetch = fetch
            else:
                del operation.fetch

    @classmethod
    def _stop_requested(cls, query: Query, query_id: int) -> bool:
        """
        Read whether a stop was committed for the query.

        A failed read rolls the session back before it propagates, so the
        failed transaction does not outlive the check and the rest of the run
        can still use the session.

        Removing a running query from SQL Lab stops it, then deletes its row. If
        the delete lands before the next check, the missing row is the only stop
        signal left, so it counts as a stop. ``_execute_query`` treats a missing
        row the same way, so the run still ends as stopped.

        :param query_id: The query's ID, read by the caller before polling. Any
            commit expires the query, including the one that records progress,
            and once the row is deleted, even ``query.id`` can't be loaded.
        """
        try:
            # End the read transaction first. Under REPEATABLE READ, refreshing
            # inside one long transaction keeps returning the first snapshot,
            # so a Stop committed by another request would never be seen.
            db.session.commit()  # pylint: disable=consider-using-transaction
            db.session.refresh(query)
        except TIME_LIMIT_EXCEPTIONS:
            raise
        except Exception as ex:
            try:
                db.session.rollback()  # pylint: disable=consider-using-transaction
            except Exception:  # pylint: disable=broad-except
                logger.debug("Rollback after a failed stop check failed")
            if (
                isinstance(ex, InvalidRequestError)
                and db.session.query(Query.id).filter_by(id=query_id).one_or_none()
                is None
            ):
                return True
            raise
        # Stop was requested: either before a cancel handle was published
        # (early-cancel flag) or through SQL Lab's stop, which persists STOPPED
        # once cancel_query() succeeds.
        return bool(
            query.extra.get(QUERY_EARLY_CANCEL_KEY)
            or query.status == QueryStatus.STOPPED
        )

    @classmethod
    def register_engine_events(cls, engine: Engine) -> None:
        """Guard raw connections used outside SQL Lab, including dialect pings."""
        super().register_engine_events(engine)
        guard_engine_connections(
            engine,
            cls.prepare_connection,
            lambda connection: (
                connection.service.client.interrupted
                or getattr(connection.service, "_superset_abandoned", False) is True
            ),
        )

    @classmethod
    def prepare_connection(cls, connection: Any) -> None:
        """Guard OpenSession and all cursors sharing this connection's client."""
        service = connection.service
        if not isinstance(service.client, ThriftClientGuard):
            service.client = ThriftClientGuard(service.client)
        service.client.register(service, cls._abandon_service)
        guard_cursor_factory(connection, cls.prepare_cursor)

    @staticmethod
    def _abandon_service(service: Any) -> None:
        """Make connection close local-only and non-fatal after interruption."""
        service._superset_abandoned = True  # pylint: disable=protected-access
        transport = service.client._iprot.trans
        # impyla opens a closed transport before looking up the RPC method.
        # Reject that open too, including inside the driver's own close().
        transport.open = service.client.check_active

        def close() -> None:
            try:
                transport.close()
            except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
                logger.warning("Dropping the interrupted Impala transport failed")

        service.close = close
        close()

    @classmethod
    def prepare_cursor(cls, cursor: Any) -> Callable[[BaseException], None] | None:
        """Cover lazy metadata and cleanup inside the driver, as well as rows."""
        cursor = real_cursor(cursor)
        session = getattr(cursor, "session", None)
        if session is None:
            return None
        service = session.service
        if not isinstance(service.client, ThriftClientGuard):
            service.client = ThriftClientGuard(service.client)
        guard = service.client
        session.client = guard
        if cursor._last_operation is not None:  # pylint: disable=protected-access
            cursor._last_operation.client = guard  # pylint: disable=protected-access
        guard.register(service, cls._abandon_service)
        guard.register(cursor, cls._abandon_cursor)
        return guard.on_time_limit

    @classmethod
    def _abandon_cursor(cls, cursor: Any, query_id: int | None = None) -> None:
        """Send no further RPC on a transport that may hold an unread reply."""
        cursor = real_cursor(cursor)
        if (
            getattr(cursor, "_superset_abandoned", False) is True
            or getattr(cursor, "_closed", False) is True
        ):
            return
        cursor._superset_abandoned = True  # pylint: disable=protected-access
        if (session := getattr(cursor, "session", None)) is not None:
            session.service._superset_abandoned = True  # pylint: disable=protected-access
        # ``HiveServer2Cursor.close()``, which callers reach through
        # ``closing()``, and its finalizer send CloseOperation and CloseSession.
        # Both skip a cursor already marked closed. Wrappers such as SQL Lab's
        # row-limited cursor forward the attribute to the driver's cursor.
        cursor._closed = True  # pylint: disable=protected-access
        # Metadata reads after a Stop must not reach the abandoned operation,
        # even if its transport stack could not be recognised or dropped.
        cursor._last_operation_active = False  # pylint: disable=protected-access
        cursor._last_operation = None  # pylint: disable=protected-access
        cursor._description = None  # pylint: disable=protected-access
        # Discard any buffered reply before releasing the connection locally.
        try:
            cls._reset_transport(cursor, reconnect=False)
        except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
            # The closed flag is set before this best-effort, local cleanup.
            logger.warning("Query %s: dropping the transport failed", query_id)

    @classmethod
    def _reset_transport(cls, cursor: Any, reconnect: bool = True) -> bool:
        """
        Close the cursor's Thrift transport with every buffer emptied.

        impyla's ``reconnect()`` only closes and reopens the socket or HTTP
        connection, while the buffering layers above it keep their read and
        write buffers. Returns whether every layer was recognised and reset.

        With ``reconnect`` the transport is opened again. Without it every
        transport remains closed; an abandoned client's open guard also stops
        driver-internal cleanup from reconnecting before attempting an RPC.
        """
        # pylint: disable=import-outside-toplevel
        from io import BytesIO

        # The same transport object impyla's own ``reconnect()`` reopens.
        transport = cursor.session.service.client._iprot.trans
        stack = cls._transport_buffers(transport)
        if stack is None:
            if not reconnect:
                transport.close()
            return False
        buffers, _ = stack

        # Closing drops the socket together with any reply bytes still in it.
        try:
            transport.close()
        except TIME_LIMIT_EXCEPTIONS:
            raise
        except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
            # An HTTP client that was already closed raises on a second close.
            if transport.isOpen():
                raise
        for buffered_layer, attribute in buffers:
            setattr(buffered_layer, attribute, BytesIO())
        if reconnect:
            transport.open()
        return True

    @staticmethod
    def _transport_buffers(
        transport: Any,
    ) -> tuple[list[tuple[Any, str]], bool] | None:
        """
        List the buffers of every layer of an impyla transport stack.

        Returns the (layer, buffer attribute) pairs and whether the stack ends
        in a socket rather than an HTTP client, or None if a layer is not
        recognised.
        """
        # pylint: disable=import-outside-toplevel
        from impala._thrift_api import ImpalaHttpClient
        from thrift.transport.TSocket import TSocket
        from thrift.transport.TTransport import TBufferedTransport

        # (layer type, its buffer attributes, the attribute of the layer below).
        # The buffers are private to thrift, thrift_sasl and impyla, so the
        # whole stack is checked before anything is changed.
        layouts: list[tuple[type, tuple[str, ...], str | None]] = [
            (
                TBufferedTransport,
                ("_TBufferedTransport__rbuf", "_TBufferedTransport__wbuf"),
                "_TBufferedTransport__trans",
            ),
            # Each HTTP request opens a new connection; only the pending
            # request body is kept on the client.
            (ImpalaHttpClient, ("_ImpalaHttpClient__wbuf",), None),
        ]
        try:
            from thrift_sasl import TSaslClientTransport

            layouts.append(
                (
                    TSaslClientTransport,
                    ("_TSaslClientTransport__rbuf", "_TSaslClientTransport__wbuf"),
                    "_trans",
                )
            )
        except ImportError:
            pass

        buffers: list[tuple[Any, str]] = []
        layer = transport
        while not isinstance(layer, TSocket):
            layout = next((lay for lay in layouts if isinstance(layer, lay[0])), None)
            if layout is None:
                return None
            _, attributes, inner = layout
            if not all(hasattr(layer, attribute) for attribute in attributes):
                return None
            buffers.extend((layer, attribute) for attribute in attributes)
            if inner is None:
                return buffers, False
            layer = getattr(layer, inner, None)
        return buffers, True

    @staticmethod
    def _is_error_reply(ex: Exception) -> bool:
        """Whether ``ex`` reports an error reply that was read to its end."""
        # impyla raises HiveServer2Error for an error status, and Thrift raises
        # TApplicationException for an exception reply, each after reading the
        # whole reply. Any other failure, such as a dropped connection or a
        # reply that could not be parsed, can leave part of a reply unread.
        # pylint: disable=import-outside-toplevel
        reply_errors: list[type[Exception]] = []
        try:
            from impala.error import HiveServer2Error

            reply_errors.append(HiveServer2Error)
        except ImportError:
            pass
        try:
            from thrift.Thrift import TApplicationException

            reply_errors.append(TApplicationException)
        except ImportError:
            pass
        return isinstance(ex, tuple(reply_errors))

    @classmethod
    def _cancel_operation(cls, cursor: Any, query_id: int | None = None) -> None:
        """Cancel the live operation and release its handles."""
        # The handles are released even when the coordinator rejects the
        # cancel, so a stopped query does not leave an operation open on the
        # coordinator for the rest of the connection's life. A call that fails
        # without reading its whole reply leaves the transport unusable, so the
        # cursor is abandoned instead of reading the next reply from it.
        for name, rpc in (
            ("cancel_operation", cursor.cancel_operation),
            ("close_operation", cursor.close_operation),
            ("close", cursor.close),
        ):
            try:
                rpc()
            except TIME_LIMIT_EXCEPTIONS:
                # Also covers Stop and the local fetch deadline: their outer
                # time-limit handler must not retry this interrupted cleanup.
                cls._abandon_cursor(cursor, query_id)
                raise
            except Exception as ex:  # pylint: disable=broad-except
                logger.warning("Query %s: %s() failed", query_id, name)
                if not cls._is_error_reply(ex):
                    if cls.prepare_cursor(cursor) is not None:
                        guard = real_cursor(cursor).session.service.client
                        guard.abandon(ex)
                    else:
                        cls._abandon_cursor(cursor, query_id)
                    return

    @classmethod
    def _cancel_operation_on_time_limit(
        cls,
        cursor: Any,
        query_id: int | None = None,
        *,
        fetch_time_limit: BaseException | None = None,
    ) -> None:
        """Cancel after a limit between RPCs, never on an interrupted transport."""
        cursor = real_cursor(cursor)
        if (
            getattr(cursor, "_superset_abandoned", False) is True
            or getattr(cursor, "_closed", False) is True
        ):
            return
        session = getattr(cursor, "session", None)
        guard = session.service.client if session is not None else None
        if isinstance(guard, ThriftClientGuard) and guard.interrupted:
            return
        if fetch_time_limit is not None:
            try:
                # The default resets state via CloseOperation, which can block.
                cursor.cancel_operation(reset_state=False)
            except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
                logger.warning("Query %s: cancel_operation() failed", query_id)
            finally:
                if isinstance(guard, ThriftClientGuard):
                    guard.abandon(fetch_time_limit)
                else:
                    cls._abandon_cursor(cursor, query_id)
            return
        try:
            cls._cancel_operation(cursor, query_id)
        except TIME_LIMIT_EXCEPTIONS:
            # Cleanup abandons its interrupted transport; preserve the first limit.
            logger.warning("Query %s: time limit during cancellation", query_id)

    @classmethod
    @guard_cursor
    def handle_cursor(cls, cursor: Any, query: Query) -> None:
        """Stop query and updates progress information"""

        query_id = query.id
        unfinished_states = (
            "PENDING_STATE",
            "INITIALIZED_STATE",
            "RUNNING_STATE",
        )
        # An operation waiting for admission often starts within moments, so it
        # is polled with a short interval that backs off to the configured one,
        # rather than holding a short query back for a full poll interval.
        pending_sleep_interval = 0.1

        try:
            status = cursor.status()
            # A stop is checked before each sleep and once more after the last
            # poll, so a stop committed during the last poll interval, or before
            # an operation that is finished at its first poll, is caught before
            # the fetch.
            while not (stopped := cls._stop_requested(query, query_id)) and (
                status in unfinished_states
            ):
                sleep_interval = app.config["DB_POLL_INTERVAL_SECONDS"].get(
                    cls.engine, 5
                )
                # Pending/initialized operations have no execution progress yet.
                if status == "RUNNING_STATE":
                    try:
                        log = cursor.get_log() or ""
                    except TIME_LIMIT_EXCEPTIONS:
                        raise
                    except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
                        logger.warning("Call to GetLog() failed")
                        log = ""

                    if match := QUERY_PROGRESS_REGEX.match(log):
                        progress = int(match.groupdict()["query_progress"])
                        logger.debug("Query %s: Progress total: %s", query_id, progress)
                        if progress > query.progress:
                            query.progress = progress
                            db.session.commit()  # pylint: disable=consider-using-transaction
                else:
                    sleep_interval = min(pending_sleep_interval, sleep_interval)
                    pending_sleep_interval *= 2
                time.sleep(sleep_interval)
                status = cursor.status()
            if stopped:
                cls._cancel_operation(cursor, query_id)
                return
        except TIME_LIMIT_EXCEPTIONS:
            cls._cancel_operation_on_time_limit(cursor, query_id)
            raise
        except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
            logger.debug("Call to status() failed ")
            return
        cls._watch_result_fetch(cursor, query)

    @classmethod
    def _watch_result_fetch(cls, cursor: Any, query: Query) -> None:
        """Have the fetch that follows the poll check for a stop of the query."""
        if (operation := getattr(cursor, "_last_operation", None)) is None:
            return
        try:
            _STOP_WATCHED_OPERATIONS[operation] = query
        except TypeError:
            # The operation cannot be weakly referenced, so the fetch that
            # follows reads results without stop checks.
            logger.debug("Query %s: fetch not watched for a stop", query.id)

    @classmethod
    def prepare_cancel_query(cls, query: Query) -> None:
        """
        Route a SQL Lab stop to the live cursor, whether or not the operation's
        cancel handle has been published.

        The early-cancel flag lets the stop succeed, and ``handle_cursor`` cancels
        the operation with ``cancel_operation()`` as soon as it polls. Cancelling
        through the coordinator's HTTP endpoint instead would invalidate the
        handle the worker is still polling, so the run fails with an unknown
        query handle error rather than ending as stopped.

        The stop caller commits STOPPED before preparing engine cancellation,
        and persists this flag afterwards through the guarded-stop protocol.
        Preparation must not commit or claim the stop a second time.

        The worker observes the stop while it polls the operation in
        ``handle_cursor`` and, for a SQL Lab query it polled, between the result
        RPCs of ``fetch_data``. Known gaps: the query is marked stopped, but
        Impala keeps running it and holds its admission slot until it finishes or
        Impala closes it on its own, when:

        - the worker has died or restarted;
        - polling ended early because ``cursor.status()`` raised.

        Impala itself checks for cancellation only between row batches, so a
        batch whose rows are expensive to compute, such as a slow function in the
        select list over a single batch, runs to its end before the fetch can
        return.

        Hive and Presto stop SQL Lab queries the same way. Chart and MCP
        cancellation still use the coordinator's HTTP endpoint through
        ``cancel_query``.
        """
        query.set_extra_json_key(QUERY_EARLY_CANCEL_KEY, True)

    @classmethod
    def get_cancel_query_id(cls, cursor: Any, query: Query) -> Optional[str]:
        """
        Get Impala Query ID that will be used to cancel the running
        queries to release impala resources.

        :param cursor: Cursor instance in which the query will be executed
        :param query: Query instance
        :return: Impala Query ID
        """
        last_operation = getattr(cursor, "_last_operation", None)
        if not last_operation:
            return None
        guid = last_operation.handle.operationId.guid[::-1].hex()
        return f"{guid[-16:]}:{guid[:16]}"

    @classmethod
    def cancel_query(cls, cursor: Any, query: Query, cancel_query_id: str) -> bool:
        """
        Cancel query in the underlying database.

        :param cursor: New cursor instance to the db of the query
        :param query: Query instance
        :param cancel_query_id: Impala query ID in format "hex:hex"
        :return: True if query cancelled successfully, False otherwise
        """
        # Validate cancel_query_id to prevent URL injection
        # Impala query IDs are in "hex:hex" form (16 hex chars per side)
        if not cls.validate_cancel_query_id(
            cancel_query_id, r"^[A-Fa-f0-9]{16}:[A-Fa-f0-9]{16}$"
        ):
            return False

        try:
            impala_host = query.database.url_object.host
            # The cancel call issues an outbound HTTP request from the
            # Superset backend to whatever host the DB connection was
            # configured with; validate it before the call to keep this
            # path consistent with the dataset-import and webhook URL
            # checks. Operators with internal Impala targets can opt out
            # via IMPALA_CANCEL_QUERY_ALLOW_INTERNAL_HOSTS.
            if not impala_host:
                return False
            if not app.config[
                "IMPALA_CANCEL_QUERY_ALLOW_INTERNAL_HOSTS"
            ] and not is_safe_host(impala_host):
                logger.warning(
                    "Impala cancel_query refused: target host is not allowed"
                )
                return False
            url = f"http://{impala_host}:25000/cancel_query?query_id={cancel_query_id}"
            # Do not follow redirects: a validated host could otherwise 30x the
            # request to an internal target, bypassing the is_safe_host check.
            # get_ssrf_safe_requester also re-validates the actually-connected
            # peer on this request, closing the DNS-rebinding/TOCTOU gap the
            # upfront is_safe_host check alone leaves open.
            requester = get_ssrf_safe_requester(
                allow_unsafe_hosts=app.config[
                    "IMPALA_CANCEL_QUERY_ALLOW_INTERNAL_HOSTS"
                ]
            )
            response = requester.post(url, timeout=3, allow_redirects=False)
        except (Exception, KeyboardInterrupt):  # pylint: disable=broad-except
            return False

        return bool(response and response.status_code == 200)
