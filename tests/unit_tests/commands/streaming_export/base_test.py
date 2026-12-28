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
"""Unit tests for the shared streaming CSV export helpers."""

import codecs
from typing import Any
from unittest.mock import call, MagicMock, patch

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app as app
from pytest_mock import MockerFixture
from sqlalchemy.exc import OperationalError

from superset import db
from superset.commands.streaming_export.base import (
    _is_customer_caused_db_error,
    _reload_if_detached,
    _reload_on_this_session,
    BaseStreamingCSVExportCommand,
    encode_csv_stream,
)


def test_encode_csv_stream_writes_bom_once() -> None:
    """utf-8-sig writes a single BOM at the start, not one per chunk."""
    chunks = ["name;city\r\n", "Müller;Köln\r\n", "Weiß;Zürich\r\n"]

    data = b"".join(encode_csv_stream(chunks, "utf-8-sig"))

    assert data.startswith(codecs.BOM_UTF8)
    assert data.count(codecs.BOM_UTF8) == 1
    assert data == codecs.BOM_UTF8 + "".join(chunks).encode("utf-8")


def test_encode_csv_stream_skips_empty_chunks() -> None:
    """Empty chunks don't produce empty byte chunks in the response body."""
    encoded = list(encode_csv_stream(["", "a,b\r\n", ""], "utf-8"))

    assert encoded == [b"a,b\r\n"]


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1", "cp1252", "utf-16"])
def test_encode_csv_stream_uses_configured_encoding(encoding: str) -> None:
    """The streamed bytes match encoding the whole file in one go."""
    chunks = ["name,city\r\n", "Müller,Köln\r\n"]

    data = b"".join(encode_csv_stream(chunks, encoding))

    assert data == "".join(chunks).encode(encoding)


def test_is_customer_caused_db_error_matches_account_suspension() -> None:
    """A Snowflake billing-suspension error is flagged as customer-caused."""
    ex = OperationalError(
        "SELECT 1",
        {},
        Exception(
            "000666 (57014): Your account is suspended due to lack of payment method."
        ),
    )

    assert _is_customer_caused_db_error(ex) is True


def test_is_customer_caused_db_error_ignores_other_db_errors() -> None:
    """A generic DBAPI error is not flagged as customer-caused."""
    ex = OperationalError("SELECT 1", {}, Exception("connection reset by peer"))

    assert _is_customer_caused_db_error(ex) is False


def test_is_customer_caused_db_error_ignores_non_dbapi_errors() -> None:
    """Non-DBAPIError exceptions (e.g. plain bugs) are never flagged."""
    assert _is_customer_caused_db_error(ValueError("boom")) is False


class _FailingExportCommand(BaseStreamingCSVExportCommand):
    def validate(self) -> None:
        pass

    def _get_sql_and_database(self) -> tuple[str, Any, str | None, str | None]:
        return "SELECT 1", None, None, None

    def _get_row_limit(self) -> int | None:
        return None


class _FakeResultProxy:
    """A server-side cursor over a fixed set of rows."""

    def __init__(self, rows: list[tuple[Any, ...]], columns: list[str]) -> None:
        self._rows = rows
        self._columns = columns
        self._position = 0
        # The raw DBAPI cursor the engine cancel handle is read from.
        self.cursor: Any = MagicMock()

    def keys(self) -> list[str]:
        return self._columns

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        batch = self._rows[self._position : self._position + size]
        self._position += len(batch)
        return batch


class _Command(BaseStreamingCSVExportCommand):
    """The smallest command the base class can drive."""

    def validate(self) -> None:
        pass

    def _get_sql_and_database(self) -> tuple[str, Any, str | None, str | None]:
        raise NotImplementedError()

    def _get_row_limit(self) -> int | None:
        return None


@pytest.mark.parametrize(
    "message, expected_level",
    [
        (
            "000666 (57014): Your account is suspended due to lack of payment method.",
            "warning",
        ),
        (
            "000604 (57014): SQL execution canceled: Statement reached its "
            "statement or warehouse timeout of 300 second(s) and was canceled.",
            "warning",
        ),
        ("connection reset by peer", "error"),
    ],
)
def test_csv_generator_log_level_depends_on_error_cause(
    mocker: MockerFixture, message: str, expected_level: str
) -> None:
    """Customer-caused DB errors log at WARNING, other errors at ERROR."""
    mocker.patch("superset.commands.streaming_export.base._reload_detached_acting_user")
    logger = mocker.patch("superset.commands.streaming_export.base.logger")
    command = _FailingExportCommand()
    mocker.patch.object(
        command,
        "_execute_query_and_stream",
        side_effect=OperationalError("SELECT 1", {}, Exception(message)),
    )

    output = "".join(command.run()())

    assert output.startswith("__STREAM_ERROR__")
    other_level = "error" if expected_level == "warning" else "warning"
    assert getattr(logger, expected_level).call_count == 2
    getattr(logger, other_level).assert_not_called()


def _stream_rows(command: BaseStreamingCSVExportCommand, rows: int) -> list[str]:
    """Drive ``_execute_query_and_stream`` over a fake cursor.

    Everything between the command and the warehouse is mocked; what is under
    test is the bookkeeping the command does around the rows it reads.
    """
    proxy = _FakeResultProxy([(index,) for index in range(rows)], ["n"])
    database = MagicMock()
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    with patch("superset.commands.streaming_export.base.db"):
        return list(
            command._execute_query_and_stream(  # noqa: SLF001
                "SELECT n FROM t", database, None
            )
        )


@pytest.mark.parametrize("rows", [0, 1, 25])
def test_progress_callback_reports_the_row_count_it_wrote(rows: int) -> None:
    """The stream carries no row count, and a consumer that keeps the file
    needs one -- for the audit log, and to tell the requester what they got.
    It fires even for an empty result, so "no rows" is not read as "never
    ran"."""
    seen: list[tuple[int, int]] = []
    command = _Command(
        chunk_size=10, progress_callback=lambda r, b: seen.append((r, b))
    )

    _stream_rows(command, rows)

    assert seen
    assert seen[-1][0] == rows


def test_the_streamed_file_holds_every_row_with_no_limit() -> None:
    """A null row limit is what an uncapped export relies on: nothing after
    the SQL may bound the rows either."""
    command = _Command(chunk_size=10, cancellable=True)

    chunks = _stream_rows(command, 25)

    body = "".join(chunks)
    assert body.splitlines()[0] == "n"
    assert len(body.splitlines()) == 26


def test_progress_callback_is_optional() -> None:
    """Every existing caller streams to a response and passes none."""
    command = _Command(chunk_size=10, cancellable=True)

    assert command._progress_callback is None  # noqa: SLF001
    assert command._raise_on_error is False  # noqa: SLF001


def test_a_strict_consumer_gets_the_exception_not_an_error_marker() -> None:
    """Writing the ``__STREAM_ERROR__`` marker into a file would store a
    truncated export as a complete one."""
    command = _Command(raise_on_error=True)
    with (
        patch.object(
            _Command,
            "_get_sql_and_database",
            return_value=("SELECT 1", None, None, None),
        ),
        patch.object(
            _Command,
            "_execute_query_and_stream",
            side_effect=RuntimeError("the warehouse said no"),
        ),
    ):
        stream = command.run()
        with pytest.raises(RuntimeError, match="the warehouse said no"):
            list(stream())


def test_a_browser_consumer_still_gets_the_error_marker() -> None:
    """The frontend detects a failed stream by the marker, since the response
    headers are long gone by the time the query fails."""
    command = _Command()
    with (
        patch.object(
            _Command,
            "_get_sql_and_database",
            return_value=("SELECT 1", None, None, None),
        ),
        patch.object(
            _Command, "_execute_query_and_stream", side_effect=RuntimeError("boom")
        ),
    ):
        stream = command.run()
        assert "__STREAM_ERROR__" in "".join(stream())


def _rows_from(command: BaseStreamingCSVExportCommand, rows: int) -> list[Any]:
    """Drive ``_execute_query_and_stream_rows`` over a fake cursor."""
    proxy = _FakeResultProxy(
        [(index, f"n{index}") for index in range(rows)], ["n", "s"]
    )
    database = MagicMock()
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    with patch("superset.commands.streaming_export.base.db"):
        return list(
            command._execute_query_and_stream_rows(  # noqa: SLF001
                "SELECT n, s FROM t", database, None
            )
        )


def test_the_row_stream_yields_the_header_then_the_rows() -> None:
    """A spreadsheet writer needs cells, not characters; parsing the CSV back
    apart would undo the formatting the export just applied."""
    command = _Command(chunk_size=2)

    streamed = _rows_from(command, 5)

    assert streamed[0] == ["n", "s"]
    # The cursor's own rows, unrendered: a spreadsheet writer needs cells.
    assert [tuple(row) for row in streamed[1:]] == [
        (index, f"n{index}") for index in range(5)
    ]


def test_the_row_stream_reports_its_row_count() -> None:
    seen: list[tuple[int, int]] = []
    command = _Command(progress_callback=lambda r, b: seen.append((r, b)))

    _rows_from(command, 5)

    assert seen[-1][0] == 5


def test_the_row_stream_reports_an_empty_result() -> None:
    """So a consumer never has to tell "no rows" from "never ran"."""
    seen: list[tuple[int, int]] = []
    command = _Command(progress_callback=lambda r, b: seen.append((r, b)))

    streamed = _rows_from(command, 0)

    assert streamed == [["n", "s"]]
    assert seen[-1][0] == 0


def test_the_row_stream_honours_a_row_limit() -> None:
    """A SQL Lab export keeps a LIMIT the user wrote themselves, and it is
    applied after the fetch, so it has to bound this stream too."""
    command = _Command(chunk_size=2)
    proxy = _FakeResultProxy([(index,) for index in range(10)], ["n"])
    database = MagicMock()
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    with patch("superset.commands.streaming_export.base.db"):
        streamed = list(
            command._execute_query_and_stream_rows(  # noqa: SLF001
                "SELECT n FROM t", database, 3
            )
        )

    assert streamed[0] == ["n"]
    assert [tuple(row) for row in streamed[1:]] == [(0,), (1,), (2,)]


def test_a_row_stream_failure_propagates() -> None:
    """There is no marker row a consumer could tell apart from data, so the
    exception has to be the signal."""
    command = _Command()
    with (
        patch.object(
            _Command,
            "_get_sql_and_database",
            return_value=("SELECT 1", None, None, None),
        ),
        patch.object(
            _Command,
            "_execute_query_and_stream_rows",
            side_effect=RuntimeError("the warehouse said no"),
        ),
    ):
        stream = command.run_rows()
        with pytest.raises(RuntimeError, match="the warehouse said no"):
            list(stream())


def test_the_row_stream_leaves_values_as_the_cursor_gave_them() -> None:
    """Rendering a Decimal as text and rewriting a decimal separator is right
    for CSV and wrong for a spreadsheet cell, so the shared iteration does
    neither and each consumer applies its own."""
    from decimal import Decimal

    command = _Command(chunk_size=10, cancellable=True)
    proxy = _FakeResultProxy([(Decimal("-12.50"), 1.5)], ["amount", "ratio"])
    database = MagicMock()
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    with (
        patch.dict(app.config, {"CSV_EXPORT": {"sep": ";", "decimal": ","}}),
        patch("superset.commands.streaming_export.base.db"),
    ):
        streamed = list(
            command._execute_query_and_stream_rows(  # noqa: SLF001
                "SELECT amount, ratio FROM t", database, None
            )
        )

    assert tuple(streamed[1]) == (Decimal("-12.50"), 1.5)


def test_the_cancel_handle_never_runs_on_the_streaming_cursor() -> None:
    """``get_cancel_query_id`` executes a statement on the cursor it is given
    (``SELECT CONNECTION_ID()`` on MySQL), so reading it from the export's own
    cursor replaces the rows the export is there to fetch."""
    proxy = _FakeResultProxy([(index,) for index in range(5)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = True
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy
    scratch = connection.connection.cursor.return_value

    module = "superset.commands.streaming_export.base"
    seen: list[Any] = []
    order: list[str] = []

    def _capture(_db: Any, cursor: Any) -> str:
        seen.append(cursor)
        order.append("capture")
        return "handle-1"

    def _execute(_sql: Any) -> Any:
        order.append("execute")
        return proxy

    connection.execution_options.return_value.exec_driver_sql = _execute
    with (
        patch(f"{module}.db"),
        patch(f"{module}.capture_cancel_query_id", side_effect=_capture),
        patch(f"{module}.cancel_chart_query"),
    ):
        rows = list(
            _Command(chunk_size=10, cancellable=True)._execute_query_and_stream_rows(  # noqa: SLF001
                "SELECT n FROM t", database, None
            )
        )

    assert seen == [scratch]
    assert seen[0] is not proxy.cursor
    # ...and before the export's statement is submitted: on MySQL a second
    # statement on the same connection while a streaming result is unread is
    # "commands out of sync".
    assert order == ["capture", "execute"]
    # The export still read every row.
    assert rows[0] == ["n"]
    assert len(rows) == 6


def test_an_engine_that_knows_its_id_only_after_execute_is_not_cancellable() -> None:
    """Reading the handle afterwards would discard the export's rows, so those
    engines stay non-cancellable instead."""
    proxy = _FakeResultProxy([(1,)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = False
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    with (
        patch(f"{module}.db"),
        patch(f"{module}.capture_cancel_query_id") as capture,
        patch(f"{module}.cancel_chart_query") as cancel,
    ):
        stream = _Command(
            chunk_size=10, cancellable=True
        )._execute_query_and_stream_rows(  # noqa: SLF001
            "SELECT n FROM t", database, None
        )
        next(stream)
        with pytest.raises(SoftTimeLimitExceeded):
            stream.throw(SoftTimeLimitExceeded())

    capture.assert_not_called()
    cancel.assert_not_called()


def test_a_timed_out_export_cancels_the_warehouse_query() -> None:
    """Closing the connection as the stack unwinds does not stop the query on
    every engine. Cancelled by whoever gave up, because when the limit fires
    the export may be waiting on the warehouse or suspended in the writer --
    an exception raised inside the generator reaches neither."""
    proxy = _FakeResultProxy([(index,) for index in range(5)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = True
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    command = _Command(chunk_size=10, cancellable=True)
    with (
        patch(f"{module}.db"),
        patch(f"{module}.capture_cancel_query_id", return_value="handle-1"),
        patch(f"{module}.cancel_chart_query") as cancel,
    ):
        stream = command._execute_query_and_stream_rows(  # noqa: SLF001
            "SELECT n FROM t", database, None, catalog="c", schema="s"
        )
        next(stream)
        # Suspended mid-export, as it is while the writer works.
        assert command.cancel_running_query() is cancel.return_value

    assert cancel.call_args.args[1] == "handle-1"
    assert cancel.call_args.kwargs == {"catalog": "c", "schema": "s"}


def test_reading_the_cancel_handle_leaves_no_metadata_transaction_open() -> None:
    """The commit that persists an OAuth2 refresh also expires the Database, so
    reading its engine spec for the handle lazily refreshes it -- opening a
    metadata transaction that nothing else would close, holding its lock on
    ``dbs`` against a migration for as long as the rows stream."""
    order: list[str] = []
    proxy = _FakeResultProxy([(1,)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = True
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    def capture(*_: Any) -> str:
        order.append("handle")
        return "handle-1"

    module = "superset.commands.streaming_export.base"
    with (
        patch(f"{module}.db") as db_mock,
        patch(f"{module}.capture_cancel_query_id", side_effect=capture),
        patch(f"{module}.cancel_chart_query"),
    ):
        session = db_mock.session.return_value.__enter__.return_value
        session.commit.side_effect = lambda: order.append("commit")
        list(
            _Command(chunk_size=10, cancellable=True)._execute_query_and_stream(  # noqa: SLF001
                "SELECT n FROM t", database, None
            )
        )

    assert order == ["commit", "handle", "commit"]


def test_an_attached_instance_is_reloaded_too(session: Any) -> None:
    """An attached instance stays bound to the session that loaded it, so a
    lazy load of an attribute that session expired runs *on that session*. The
    cancel reaches here from the task's timer thread while the export is still
    using its session on another, and a ``Session`` cannot be shared. Waiting
    for a detach, as ``_reload_if_detached`` does, is therefore not enough."""
    from superset.models.core import Database

    Database.metadata.create_all(session.get_bind())
    database = Database(database_name="examples", sqlalchemy_uri="sqlite://")
    session.add(database)
    session.flush()

    assert _reload_if_detached(database) is database
    with patch.object(db.session, "get", return_value=database) as get:
        assert _reload_on_this_session(database) is database
    assert get.call_args == call(Database, (database.id,))


def test_a_cancel_loads_the_database_the_export_captured_again() -> None:
    """Whoever gives up cancels after the export's session has committed and
    closed, which leaves the captured Database detached and expired: reading
    the engine spec or the connection details off it would raise, and the
    cancel would be lost to the broad except that logs it."""
    proxy = _FakeResultProxy([(index,) for index in range(5)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = True
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    command = _Command(chunk_size=10, cancellable=True)
    with (
        patch(f"{module}.db"),
        patch(f"{module}.capture_cancel_query_id", return_value="handle-1"),
        patch(f"{module}.cancel_chart_query") as cancel,
        patch(
            f"{module}._reload_on_this_session", side_effect=lambda obj: obj
        ) as reload,
    ):
        stream = command._execute_query_and_stream_rows(  # noqa: SLF001
            "SELECT n FROM t", database, None
        )
        next(stream)
        reload.reset_mock()
        command.cancel_running_query()

    # Loaded again at cancel time, not carried over from the export.
    assert reload.call_args_list == [call(database)]
    assert cancel.call_args.args[0] is database


def test_there_is_nothing_to_cancel_once_the_export_is_done() -> None:
    """The handle is dropped when the statement finishes, so a late caller
    does not cancel a query that already returned."""
    proxy = _FakeResultProxy([(1,)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = True
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    command = _Command(chunk_size=10, cancellable=True)
    with (
        patch(f"{module}.db"),
        patch(f"{module}.capture_cancel_query_id", return_value="handle-1"),
        patch(f"{module}.cancel_chart_query") as cancel,
    ):
        list(
            command._execute_query_and_stream_rows(  # noqa: SLF001
                "SELECT n FROM t", database, None
            )
        )
        assert command.cancel_running_query() is False

    cancel.assert_not_called()


def test_an_engine_without_a_cancel_handle_still_times_out_cleanly() -> None:
    """Engines with no cancel support leave the export non-cancellable rather
    than failing it differently."""
    proxy = _FakeResultProxy([(1,)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = True
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    with (
        patch(f"{module}.db"),
        patch(f"{module}.capture_cancel_query_id", side_effect=RuntimeError("nope")),
        patch(f"{module}.cancel_chart_query") as cancel,
    ):
        command = _Command(chunk_size=10, cancellable=True)
        stream = command._execute_query_and_stream_rows(  # noqa: SLF001
            "SELECT n FROM t", database, None
        )
        next(stream)
        assert command.cancel_running_query() is False

    cancel.assert_not_called()


def test_the_handle_survives_a_stream_that_unwound() -> None:
    """A soft limit raised while executing or fetching unwinds the stream and
    closes its generators before the task's handler cancels, so the handle has
    to outlive that -- only a clean finish drops it."""
    proxy = _FakeResultProxy([(index,) for index in range(5)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = True
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    command = _Command(chunk_size=10, cancellable=True)
    with (
        patch(f"{module}.db"),
        patch(f"{module}.capture_cancel_query_id", return_value="handle-1"),
        patch(f"{module}.cancel_chart_query") as cancel,
    ):
        stream = command._execute_query_and_stream_rows(  # noqa: SLF001
            "SELECT n FROM t", database, None
        )
        next(stream)
        # What the soft limit does to the stream before the task's handler runs.
        stream.close()

        assert command.cancel_running_query() is cancel.return_value

    assert cancel.call_args.args[1] == "handle-1"


def test_a_browser_export_does_not_pay_for_a_cancel_handle() -> None:
    """Reading one costs a session-id round trip before every statement, and
    only a caller that can act on it -- the export task, on its time limit --
    has any use for it."""
    proxy = _FakeResultProxy([(1,)], ["n"])
    database = MagicMock()
    database.db_engine_spec.has_query_id_before_execute = True
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    with (
        patch(f"{module}.db"),
        patch(f"{module}.capture_cancel_query_id") as capture,
    ):
        list(
            _Command(chunk_size=10)._execute_query_and_stream_rows(  # noqa: SLF001
                "SELECT n FROM t", database, None
            )
        )

    capture.assert_not_called()


def test_a_row_export_reports_what_its_consumer_measured() -> None:
    """A row stream yields cell values, not encoded text, and the writer
    consuming them buffers to its own files, so the stream cannot say how
    large the export has grown. Reporting zero instead left anything acting on
    the byte count -- the size ceiling -- unable to fire on an Excel export."""
    seen: list[tuple[int, int]] = []
    command = _Command(
        chunk_size=10, progress_callback=lambda r, b: seen.append((r, b))
    )
    command.set_byte_counter(lambda: 4096)

    proxy = _FakeResultProxy([(n,) for n in range(2500)], ["n"])
    database = MagicMock()
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    with patch(f"{module}.db"):
        list(
            command._execute_query_and_stream_rows(  # noqa: SLF001
                "SELECT n FROM t", database, None
            )
        )

    assert seen[-1] == (2500, 4096)
    assert any(written == 4096 for _rows, written in seen[:-1]), (
        "the count is never refreshed while the rows stream"
    )


def test_a_row_export_without_a_consumer_measure_reports_nothing() -> None:
    """Every caller that cannot measure keeps the old behaviour rather than
    paying for a stat it has nothing to do with."""
    seen: list[tuple[int, int]] = []
    command = _Command(
        chunk_size=10, progress_callback=lambda r, b: seen.append((r, b))
    )

    proxy = _FakeResultProxy([(n,) for n in range(5)], ["n"])
    database = MagicMock()
    connection = database.get_sqla_engine.return_value.__enter__.return_value
    connection = connection.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = proxy

    module = "superset.commands.streaming_export.base"
    with patch(f"{module}.db"):
        list(
            command._execute_query_and_stream_rows(  # noqa: SLF001
                "SELECT n FROM t", database, None
            )
        )

    assert {written for _rows, written in seen} == {0}
