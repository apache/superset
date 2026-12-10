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
Tests db_engine_specs.clickhouse against a real ClickHouse instance, spun
up on demand via testcontainers. Run via .github/workflows/testcontainers.yml.

Superset's recommended ClickHouse connector is `clickhouse-connect`
(`ClickHouseConnectEngineSpec`, engine "clickhousedb"), which talks HTTP,
not `ClickHouseContainer`'s own documented `clickhouse_driver` (a different,
native-TCP-protocol package Superset doesn't use at all). The container
exposes both the native TCP port (9000) and the HTTP port (8123); this test
connects over the HTTP port to match Superset's actual driver.

Unlike every other dialect in this suite, ClickHouse tables have no real
primary key/constraint concept -- CREATE TABLE requires an explicit engine
(e.g. MergeTree), or clickhouse-connect's DDL compiler raises a CompileError
rather than defaulting to one.

`superset.db_engine_specs.clickhouse` runs module-level setup code (default
type-formatting overrides) that dereferences `current_app.config` whenever
clickhouse-connect is installed, so importing it outside a Flask app context
raises RuntimeError the first time it's imported in a process.
`tests/unit_tests/db_engine_specs/test_clickhouse.py` gets an app context
for free from that suite's autouse fixture; this suite has no such fixture,
so this test pushes one explicitly around just that one-time import, reusing
the real app instance `tests/conftest.py` already builds for the rest of the
test run rather than constructing a second one.
"""

import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any, TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import (
    Column,
    create_engine,
    insert,
    inspect,
    Integer,
    MetaData,
    String,
    Table as SATable,
    text,
)
from sqlalchemy.engine import Engine

from superset.errors import SupersetError
from superset.sql.parse import Table
from superset.utils import json
from superset.utils.core import GenericDataType

if TYPE_CHECKING:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

pytestmark = pytest.mark.testcontainers

from ._driver import require_driver  # noqa: E402

require_driver("testcontainers.community.clickhouse")
require_driver("clickhouse_connect")

from clickhouse_connect.cc_sqlalchemy.ddl.tableengine import MergeTree  # noqa: E402
from testcontainers.community.clickhouse import ClickHouseContainer  # noqa: E402

from ._pagination import (  # noqa: E402
    assert_paginated_query_returns_correct_rows_in_order,
)

HTTP_PORT = 8123


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    # Access management lets the impersonation tests create users and row policies.
    with ClickHouseContainer("clickhouse/clickhouse-server:latest").with_env(
        "CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT", "1"
    ) as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(HTTP_PORT)
        yield create_engine(
            f"clickhousedb://{container.username}:{container.password}"
            f"@{host}:{port}/{container.dbname}"
        )


def test_paginated_query_returns_correct_rows_in_order(engine: Engine) -> None:
    """
    A plain SQLAlchemy Core LIMIT/OFFSET query, compiled and executed against
    a real instance. Mocked tests cannot catch a dialect compiling this
    incorrectly (see apache/superset#42899, where Trino emitted OFFSET
    before LIMIT) -- only real execution can.
    """
    assert_paginated_query_returns_correct_rows_in_order(
        engine, extra_table_args=(MergeTree(order_by="id"),)
    )


def test_get_columns_maps_native_types(engine: Engine) -> None:
    """
    ClickHouseConnectEngineSpec.get_columns wraps a real SQLAlchemy
    Inspector; this exercises that against actual server-reported column
    metadata rather than a mocked Inspector.
    """
    from tests.integration_tests.test_app import app

    with app.app_context():
        from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    metadata = MetaData()
    SATable(
        "pilot_types",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        MergeTree(order_by="id"),
    )
    metadata.create_all(engine)

    inspector = inspect(engine)
    columns = ClickHouseConnectEngineSpec.get_columns(inspector, Table("pilot_types"))

    by_name = {col["column_name"]: col for col in columns}
    assert set(by_name) == {"id", "amount"}
    for col in by_name.values():
        spec = ClickHouseConnectEngineSpec.get_column_spec(str(col["type"]))
        assert spec is not None
        assert spec.generic_type == GenericDataType.NUMERIC
        assert isinstance(spec.sqla_type, Integer)


def test_physical_table_metadata_serializes_expression_columns(
    engine: Engine,
) -> None:
    from tests.integration_tests.test_app import app

    with app.app_context():
        from superset.connectors.sqla.utils import get_physical_table_metadata
        from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec
        from superset.utils import json

    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE pilot_expressions ("
                "ts DateTime, price Float64, qty UInt32, "
                "total Float64 ALIAS price * qty, "
                "day Date MATERIALIZED toDate(ts), "
                "note String DEFAULT 'x'"
                ") ENGINE = MergeTree ORDER BY ts"
            )
        )

    database = MagicMock()
    database.db_engine_spec = ClickHouseConnectEngineSpec
    database.get_dialect.return_value = engine.dialect
    database.get_extra.return_value = {}
    database.get_columns.side_effect = (
        lambda table: ClickHouseConnectEngineSpec.get_columns(inspect(engine), table)
    )

    columns = get_physical_table_metadata(
        database, Table("pilot_expressions"), normalize_columns=False
    )

    by_name = {col["column_name"]: dict(col) for col in columns}
    assert by_name["total"]["clickhouse_alias"] == "price * qty"
    assert by_name["day"]["clickhouse_materialized"] == "toDate(ts)"
    assert by_name["note"]["server_default"] == "'x'"
    json.dumps(columns, default=json.json_int_dttm_ser, ignore_nan=True)


def test_group_by_all_groups_correctly(engine: Engine) -> None:
    """
    ClickHouse's `GROUP BY ALL` shorthand (group by every non-aggregated
    SELECT column) executed for real over clickhouse-connect's HTTP driver,
    the one Superset actually ships (apache/superset#40482 reported it
    failing in SQL Lab, with no error text or repro steps attached).
    Superset's own AST-based query mutation (sqlglot parse + LIMIT
    injection) already round-trips this syntax cleanly -- this covers the
    one layer that can't: the real driver/server actually executing it.
    """
    metadata = MetaData()
    t = SATable(
        "pilot_group_by_all",
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=False),
        Column("category", String(16)),
        Column("amount", Integer),
        MergeTree(order_by="id"),
    )
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            insert(t),
            [
                {"id": 1, "category": "a", "amount": 10},
                {"id": 2, "category": "a", "amount": 5},
                {"id": 3, "category": "b", "amount": 7},
            ],
        )

        rows = conn.execute(
            text(
                "SELECT category, sum(amount) AS total "
                "FROM pilot_group_by_all GROUP BY ALL ORDER BY category"
            )
        ).fetchall()

    assert [tuple(row) for row in rows] == [("a", 15), ("b", 7)]


def _processes_count_for(engine: Engine, query_id: str) -> int:
    conn = engine.raw_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT count() FROM system.processes WHERE query_id = %(query_id)s",
        {"query_id": query_id},
    )
    return cursor.fetchone()[0]


def test_cancel_query_actually_stops_the_query_server_side(engine: Engine) -> None:
    """
    SQL Lab's Stop button must make the query actually stop running on the
    ClickHouse server -- not just make Superset give up waiting on it. Drives
    the real `get_cancel_query_id` -> `execute_with_cursor` -> `cancel_query`
    sequence `superset/sql_lab.py` uses, against a real server, with a second,
    independent connection/cursor for the cancellation itself (mirroring
    `superset/sql_lab.py::cancel_query()`'s own `engine.raw_connection()`).
    A regression that merely raises client-side without reaching a real
    `KILL QUERY` on the server would leave the query in `system.processes`
    and this test would catch that even though the client-side call returned.

    Two things this test deliberately gets right that an earlier version of
    it got wrong (caught by review, see RCA.md):

    - `sleep(N)` runs once PER BLOCK, not once per row. `numbers(20)` alone
      fits in a single block under ClickHouse's default `max_block_size`, so
      `SELECT sleep(1) FROM numbers(20)` finishes in ~1s regardless of
      whether cancellation works at all -- a no-op `KILL QUERY` would look
      identical to a real one. `SETTINGS max_block_size=1` forces 20
      separate blocks (and therefore 20 separate ~1s `sleep()` calls),
      guaranteeing the query is still running seconds in, verified
      empirically against a real server.
    - The test confirms the query is ACTUALLY still running (queries
      `system.processes` directly) before cancelling, rather than just
      sleeping an arbitrary amount of time and hoping that's enough.
    """
    from tests.integration_tests.test_app import app

    with app.app_context():
        from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    from superset.models.sql_lab import Query

    query = Query()
    query.id = 1

    worker_conn = engine.raw_connection()
    worker_cursor = worker_conn.cursor()

    cancel_query_id = ClickHouseConnectEngineSpec.get_cancel_query_id(
        worker_cursor, query
    )
    assert cancel_query_id is not None
    query.set_extra_json_key("cancel_query", cancel_query_id)

    # Forces 20 separate ~1s `sleep()` calls (one per block), guaranteeing
    # genuine multi-second runtime regardless of ClickHouse's default block
    # sizing -- see the docstring above.
    sql = "SELECT sleep(1) FROM numbers(20) SETTINGS max_block_size=1"
    elapsed_seconds: list[float] = []
    errors: list[BaseException] = []
    start = time.monotonic()

    def run_query() -> None:
        try:
            ClickHouseConnectEngineSpec.execute_with_cursor(worker_cursor, sql, query)
        except Exception as ex:  # pylint: disable=broad-except
            # A genuine mid-flight kill makes clickhouse-connect raise
            # QUERY_WAS_CANCELLED on the worker's own cursor.execute() call
            # -- verified empirically against a real server. This is
            # expected and not itself a failure; the real proof of
            # cancellation is `system.processes` below, not whether this
            # particular call happened to raise.
            errors.append(ex)
        finally:
            elapsed_seconds.append(time.monotonic() - start)

    worker_thread = threading.Thread(target=run_query)
    worker_thread.start()

    # Confirm the query is ACTUALLY still running server-side before
    # cancelling it -- not just "we slept a bit and assumed so". Polls
    # briefly since the query needs a moment to register in
    # system.processes after the thread starts.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if _processes_count_for(engine, cancel_query_id) == 1:
            break
        time.sleep(0.2)
    else:
        raise AssertionError(
            "query never appeared in system.processes -- can't prove "
            "cancellation works against a query that was never confirmed "
            "running in the first place"
        )

    cancel_conn = engine.raw_connection()
    cancel_cursor = cancel_conn.cursor()
    assert (
        ClickHouseConnectEngineSpec.cancel_query(cancel_cursor, query, cancel_query_id)
        is True
    )

    worker_thread.join(timeout=25)
    assert not worker_thread.is_alive(), (
        "worker query did not stop after cancel_query() returned True"
    )
    # The real assertion: fewer than the full ~20s elapsed, proving the
    # query was actually killed server-side rather than running to
    # completion while Superset's cancel_query() call merely returned True.
    assert elapsed_seconds[0] < 15

    assert _processes_count_for(engine, cancel_query_id) == 0


def _execute_failing_statement(
    engine: Engine, sql: str
) -> tuple[Exception, str, list[SupersetError]]:
    """
    Run ``sql``, expected to fail, the way SQL Lab does: through
    ``ClickHouseConnectEngineSpec.execute_with_cursor`` on a raw DB-API cursor.

    Returns the exception the engine spec raised, the string SQL Lab stores on
    ``Query.error_message`` (``extract_error_message``) and the structured errors
    SQL Lab returns to the UI (``extract_errors``).
    """
    from tests.integration_tests.test_app import app

    with app.app_context():
        from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

        database = MagicMock()
        database.is_oauth2_enabled.return_value = False
        database.db_engine_spec = ClickHouseConnectEngineSpec
        query = MagicMock(id=1, database=database)

        connection = engine.raw_connection()
        try:
            with pytest.raises(Exception) as excinfo:  # noqa: PT011
                ClickHouseConnectEngineSpec.execute_with_cursor(
                    connection.cursor(), sql, query
                )
        finally:
            connection.close()
        exception = excinfo.value
        return (
            exception,
            ClickHouseConnectEngineSpec.extract_error_message(exception),
            ClickHouseConnectEngineSpec.extract_errors(exception),
        )


@pytest.mark.parametrize(
    ("sql", "expected_fragments"),
    [
        (
            "SELECT * FROM pilot_missing_table",
            ["Code: 60", "(UNKNOWN_TABLE)", "pilot_missing_table"],
        ),
        (
            "SELECT pilot_missing_column FROM system.one",
            ["Code: 47", "(UNKNOWN_IDENTIFIER)", "pilot_missing_column"],
        ),
        (
            "SELEC 1",
            ["Code: 62", "Syntax error", "(SYNTAX_ERROR)"],
        ),
        (
            "SELECT toInt32('not a number')",
            ["Code: 6", "Cannot parse string", "(CANNOT_PARSE_TEXT)"],
        ),
    ],
    ids=["unknown_table", "unknown_column", "syntax_error", "failing_cast"],
)
def test_failed_query_error_carries_server_error_text(
    engine: Engine, sql: str, expected_fragments: list[str]
) -> None:
    """
    A statement the server rejects must surface ClickHouse's own error (code,
    exception name and the offending identifier) through the engine spec, in
    both the legacy ``extract_error_message`` string SQL Lab stores on
    ``Query.error_message`` and the structured ``extract_errors`` result, rather
    than a generic message. Mocked tests only assume the driver's error shape.
    """
    _, legacy_message, errors = _execute_failing_statement(engine, sql)

    assert legacy_message.startswith("clickhousedb error: ")
    assert len(errors) == 1
    for fragment in expected_fragments:
        assert fragment in legacy_message
        assert fragment in errors[0].message
    assert "The ClickHouse server returned an error" not in legacy_message


def test_error_raised_mid_result_stream_carries_server_error_text(
    engine: Engine,
) -> None:
    """
    A runtime error raised by the server after it has already started producing
    result blocks (millions of rows in, with small blocks so earlier blocks are
    sent first) must still report ClickHouse's own error text.

    ``clickhouse-connect`` reads the whole response inside ``cursor.execute``, so
    this surfaces from the execute step; a failure during the later
    ``fetch_data`` step cannot be provoked against a real server, which is why the
    fetch step is covered with a stand-in cursor in
    ``tests/unit_tests/sql_lab_clickhouse_errors_test.py``.
    """
    _, legacy_message, errors = _execute_failing_statement(
        engine,
        "SELECT number, throwIf(number = 3000000, 'pilot late failure') "
        "FROM numbers(5000000) SETTINGS max_block_size = 1000",
    )

    assert "Code: 395" in legacy_message
    assert "pilot late failure" in legacy_message
    assert "(FUNCTION_THROW_IF_VALUE_IS_NON_ZERO)" in legacy_message
    (error,) = errors
    assert "pilot late failure" in error.message


def test_failed_query_error_is_generic_when_show_clickhouse_errors_is_false(
    engine: Engine,
) -> None:
    """
    Characterization, not desired behavior: with ``show_clickhouse_errors=false``
    in the connection URI, ``clickhouse-connect`` withholds the server's error
    text and raises only "The ClickHouse server returned an error". The engine
    spec has nothing more to show, so the generic text is exactly what
    ``extract_error_message`` and ``extract_errors`` report.
    """
    hidden_errors_engine = create_engine(
        engine.url.update_query_dict({"show_clickhouse_errors": "false"})
    )
    try:
        exception, legacy_message, errors = _execute_failing_statement(
            hidden_errors_engine, "SELECT * FROM pilot_missing_table"
        )
    finally:
        hidden_errors_engine.dispose()

    assert str(exception) == "The ClickHouse server returned an error"
    assert legacy_message == (
        "clickhousedb error: The ClickHouse server returned an error"
    )
    (error,) = errors
    assert error.message == "The ClickHouse server returned an error"
    assert "pilot_missing_table" not in error.message


def _logged_comment(engine: Engine, marker: str) -> str:
    with engine.connect() as connection:
        connection.execute(text("SYSTEM FLUSH LOGS"))
        return connection.execute(
            text(
                "SELECT log_comment FROM system.query_log "
                "WHERE type = 'QueryFinish' AND startsWith(query, :sql)"
            ),
            {"sql": f"SELECT '{marker}'"},
        ).scalar_one()


def test_log_comment_tags_dashboard_chart_queries(engine: Engine) -> None:
    from tests.integration_tests.test_app import app

    marker = uuid.uuid4().hex
    with app.app_context():
        from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

        with (
            patch.dict(
                app.config,
                {"QUERY_LOG_COMMENT_FUNC": lambda database, ctx: json.dumps(ctx)},
            ),
            app.test_request_context(
                "/api/v1/chart/data?dashboard_id=3",
                method="POST",
                json={"form_data": {"slice_id": 12}},
            ),
        ):
            connection = engine.raw_connection()
            try:
                ClickHouseConnectEngineSpec.execute(
                    connection.cursor(), f"SELECT '{marker}'", MagicMock()
                )
            finally:
                connection.close()

    assert json.loads(_logged_comment(engine, marker)) == {
        "dashboard_id": 3,
        "chart_id": 12,
    }


def test_log_comment_tags_sqllab_queries_next_to_query_id(engine: Engine) -> None:
    from tests.integration_tests.test_app import app

    marker = uuid.uuid4().hex
    with app.app_context():
        from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec
        from superset.models.sql_lab import Query

        query = Query()
        query.id = 42
        query.set_extra_json_key("cancel_query", str(uuid.uuid4()))
        with patch.dict(
            app.config,
            {"QUERY_LOG_COMMENT_FUNC": lambda database, ctx: json.dumps(ctx)},
        ):
            connection = engine.raw_connection()
            try:
                ClickHouseConnectEngineSpec.execute_with_cursor(
                    connection.cursor(), f"SELECT '{marker}'", query
                )
            finally:
                connection.close()

    with engine.connect() as connection:
        connection.execute(text("SYSTEM FLUSH LOGS"))
        query_id = connection.execute(
            text(
                "SELECT query_id FROM system.query_log "
                "WHERE type = 'QueryFinish' AND startsWith(query, :sql)"
            ),
            {"sql": f"SELECT '{marker}'"},
        ).scalar_one()
    assert query_id == query.extra["cancel_query"]
    assert json.loads(_logged_comment(engine, marker)) == {"sqllab_query_id": 42}


# User impersonation with ``EXECUTE AS``
#
# Two tenants in one table, each Superset user limited to theirs by a row
# policy, and a connection user that may act as them but has no SELECT of its
# own. Whatever path a statement takes, it must return the logged-in user's
# rows and nobody else's.

IMPERSONATION_PASSWORD = uuid.uuid4().hex
IMPERSONATION_ROWS = {
    "imp_alice": [("acme", 10), ("acme", 20)],
    "imp_bob": [("globex", 30)],
    # User names that have to be quoted and escaped.
    "imp.dave": [("acme", 10), ("acme", 20)],
    "imp`erin": [("globex", 30)],
}


@pytest.fixture(scope="module")
def impersonation(engine: Engine) -> Iterator[Engine]:
    """
    Create the tenants, users and row policies; yield the admin engine.
    """
    database = engine.url.database
    statements = [
        "CREATE TABLE imp_sales (tenant String, amount UInt32) "
        "ENGINE = MergeTree ORDER BY tenant",
        "INSERT INTO imp_sales VALUES ('acme', 10), ('acme', 20), ('globex', 30)",
        "CREATE USER imp_connection IDENTIFIED WITH sha256_password "
        f"BY '{IMPERSONATION_PASSWORD}'",
        f"GRANT SHOW TABLES, SHOW COLUMNS ON {database}.* TO imp_connection",
    ]
    quote = _spec().quote_execute_as_user
    for i, (user, rows) in enumerate(IMPERSONATION_ROWS.items()):
        tenant = rows[0][0]
        statements += [
            f"CREATE USER {quote(user)} IDENTIFIED WITH sha256_password "
            f"BY '{uuid.uuid4().hex}'",
            f"GRANT SELECT ON {database}.imp_sales TO {quote(user)}",
            f"CREATE ROW POLICY imp_policy_{i} ON {database}.imp_sales "
            f"USING tenant = '{tenant}' TO {quote(user)}",
            f"GRANT IMPERSONATE ON {quote(user)} TO imp_connection",
        ]
    cleanup = [
        *(
            f"DROP ROW POLICY IF EXISTS imp_policy_{i} ON {database}.imp_sales"
            for i in range(len(IMPERSONATION_ROWS))
        ),
        *(f"DROP USER IF EXISTS {quote(user)}" for user in IMPERSONATION_ROWS),
        "DROP USER IF EXISTS imp_connection",
        "DROP TABLE IF EXISTS imp_sales",
    ]
    with engine.connect() as conn:
        for statement in statements:
            conn.execute(text(statement))
    try:
        yield engine
    finally:
        with engine.connect() as conn:
            for statement in cleanup:
                conn.execute(text(statement))


def _spec() -> "type[ClickHouseConnectEngineSpec]":
    from tests.integration_tests.test_app import app

    with app.app_context():
        from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    return ClickHouseConnectEngineSpec


def _engine_as(admin: Engine, username: str | None) -> Engine:
    """
    The engine ``Database._get_sqla_engine`` builds for ``username`` on a
    connection that signs in as ``imp_connection`` with impersonation on.
    """
    spec = _spec()
    url = admin.url.set(username="imp_connection", password=IMPERSONATION_PASSWORD)
    url, engine_kwargs = spec.impersonate_user(MagicMock(), username, None, url, {})
    impersonating = create_engine(url, **engine_kwargs)
    spec.register_engine_events(impersonating)
    return impersonating


def _rows_via_sqlalchemy(engine: Engine, sql: str) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        return [tuple(row) for row in conn.execute(text(sql))]


def _rows_via_cursor(engine: Engine, sql: str) -> list[tuple[Any, ...]]:
    from tests.integration_tests.test_app import app

    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        with app.app_context():
            _spec().execute(cursor, sql, MagicMock())
        return [tuple(row) for row in cursor.fetchall()]
    finally:
        raw.close()


@pytest.mark.parametrize("read", [_rows_via_sqlalchemy, _rows_via_cursor])
@pytest.mark.parametrize("user", list(IMPERSONATION_ROWS))
def test_impersonation_reads_only_the_users_rows(
    impersonation: Engine, read: Any, user: str
) -> None:
    """
    Both execution paths -- SQLAlchemy connections (filter values, validation)
    and raw cursors (chart data, SQL Lab) -- run as the user.
    """
    engine = _engine_as(impersonation, user)
    expected = IMPERSONATION_ROWS[user]

    assert (
        read(engine, "SELECT tenant, amount FROM imp_sales ORDER BY amount") == expected
    )
    # The query behind dashboard filter values.
    assert read(engine, "SELECT DISTINCT tenant FROM imp_sales") == [(expected[0][0],)]
    assert read(engine, "SELECT currentUser(), authenticatedUser()") == [
        (user, "imp_connection")
    ]


@pytest.mark.parametrize("read", [_rows_via_sqlalchemy, _rows_via_cursor])
def test_impersonation_without_a_user_reads_nothing(
    impersonation: Engine, read: Any
) -> None:
    """
    Without a logged-in user statements run as the connection, which has no
    SELECT: the query fails rather than returning anyone's rows.
    """
    engine = _engine_as(impersonation, None)

    with pytest.raises(Exception, match="ACCESS_DENIED"):
        read(engine, "SELECT tenant, amount FROM imp_sales")


@pytest.mark.parametrize("read", [_rows_via_sqlalchemy, _rows_via_cursor])
def test_impersonation_ignores_a_typed_execute_as(
    impersonation: Engine, read: Any
) -> None:
    """
    A user can't pick another identity by typing ``EXECUTE AS`` themselves.
    """
    engine = _engine_as(impersonation, "imp_alice")

    with pytest.raises(Exception, match="SYNTAX_ERROR|Syntax error"):
        read(engine, "EXECUTE AS imp_bob SELECT tenant, amount FROM imp_sales")


def test_impersonation_inspector_runs_as_the_user(impersonation: Engine) -> None:
    engine = _engine_as(impersonation, "imp_alice")
    inspector = inspect(engine)

    assert "imp_sales" in inspector.get_table_names()
    assert {col["name"] for col in inspector.get_columns("imp_sales")} == {
        "tenant",
        "amount",
    }


def test_impersonation_keeps_concurrent_users_apart(impersonation: Engine) -> None:
    """
    Users querying at the same time, each on their own engine, never get each
    other's rows on either path.
    """
    engines = {user: _engine_as(impersonation, user) for user in IMPERSONATION_ROWS}
    mismatches: list[str] = []

    def work(user: str) -> None:
        for i in range(10):
            read = _rows_via_sqlalchemy if i % 2 else _rows_via_cursor
            rows = read(
                engines[user], "SELECT tenant, amount FROM imp_sales ORDER BY amount"
            )
            if rows != IMPERSONATION_ROWS[user]:
                mismatches.append(f"{user}: {rows}")

    threads = [
        threading.Thread(target=work, args=(user,))
        for user in IMPERSONATION_ROWS
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert mismatches == []
