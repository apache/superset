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
Tests for SQLExecutor.

These tests cover the SQL execution API including:
- Basic execution
- DML handling
- Jinja2 template rendering
- CTAS/CVAS support
- Security features (RLS, disallowed functions)
- Result caching
- Query model persistence
- Async execution
"""

import sqlite3
from contextlib import closing
from itertools import islice
from typing import Any
from unittest.mock import call, MagicMock

import msgpack
import pandas as pd
import pytest
from flask import current_app, has_request_context
from pytest_mock import MockerFixture
from superset_core.queries.types import (
    CacheOptions,
    QueryOptions,
    QueryStatus,
)

from superset.db_engine_specs.base import TIME_LIMIT_EXCEPTIONS
from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.exceptions import QueryStoppedException
from superset.models.core import Database
from superset.sql.parse import LimitMethod, SQLScript, SQLStatement
from tests.unit_tests.conftest import with_feature_flags

# Note: database, database_with_dml, mock_db_session fixtures and
# mock_query_execution helper are imported from conftest.py
from .conftest import (
    _passthrough_mutate_sql_based_on_config,
    create_mock_connection,
    create_mock_cursor,
    mock_query_execution,
)

# =============================================================================
# Basic Execution Tests
# =============================================================================


def test_execute_select_success(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test successful SELECT query execution."""
    mock_query_execution(
        mocker,
        database,
        return_data=[(1, "Alice"), (2, "Bob")],
        column_names=["id", "name"],
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT id, name FROM users")

    assert result.status == QueryStatus.SUCCESS
    assert len(result.statements) == 1
    assert result.statements[0].data is not None
    assert result.statements[0].row_count == 2
    assert result.error_message is None


def test_execute_with_options(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test query execution with custom options."""
    get_raw_conn_mock = mock_query_execution(
        mocker, database, return_data=[(100,)], column_names=["count"]
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    options = QueryOptions(catalog="main", schema="public", limit=50)
    result = database.execute("SELECT COUNT(*) FROM users", options=options)

    assert result.status == QueryStatus.SUCCESS
    get_raw_conn_mock.assert_called_once()
    call_kwargs = get_raw_conn_mock.call_args[1]
    assert call_kwargs["catalog"] == "main"
    assert call_kwargs["schema"] == "public"


def test_execute_records_execution_time(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that execution time is recorded."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT id FROM users")

    assert result.status == QueryStatus.SUCCESS
    assert result.total_execution_time_ms is not None
    assert result.total_execution_time_ms >= 0


def test_execute_creates_query_record(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test that execute creates a Query record for audit."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    # Mock _create_query_record to return a mock query with ID
    mock_query = MagicMock()
    mock_query.id = 123
    mock_create_query = mocker.patch.object(
        SQLExecutor, "_create_query_record", return_value=mock_query
    )

    result = database.execute("SELECT id FROM users")

    assert result.status == QueryStatus.SUCCESS
    assert result.query_id == 123
    mock_create_query.assert_called_once()


# =============================================================================
# DML Handling Tests
# =============================================================================


def test_execute_dml_without_permission(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that DML queries fail when database.allow_dml is False."""
    mocker.patch.dict(
        current_app.config,
        {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30},
    )

    result = database.execute("INSERT INTO users (name) VALUES ('test')")

    assert result.status == QueryStatus.FAILED
    assert result.error_message is not None
    assert "DML queries are not allowed" in result.error_message


def test_execute_dml_with_permission(
    mocker: MockerFixture, database_with_dml: Database, app_context: None
) -> None:
    """Test that DML queries succeed when database.allow_dml is True."""
    mock_query_execution(mocker, database_with_dml, return_data=[], column_names=[])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database_with_dml.execute("INSERT INTO users (name) VALUES ('test')")

    assert result.status == QueryStatus.SUCCESS


def test_execute_update_without_permission(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that UPDATE queries fail when database.allow_dml is False."""
    mocker.patch.dict(
        current_app.config,
        {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30},
    )

    result = database.execute("UPDATE users SET name = 'test' WHERE id = 1")

    assert result.status == QueryStatus.FAILED
    assert result.error_message is not None
    assert "DML queries are not allowed" in result.error_message


def test_execute_delete_without_permission(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that DELETE queries fail when database.allow_dml is False."""
    mocker.patch.dict(
        current_app.config,
        {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30},
    )

    result = database.execute("DELETE FROM users WHERE id = 1")

    assert result.status == QueryStatus.FAILED
    assert result.error_message is not None
    assert "DML queries are not allowed" in result.error_message


# =============================================================================
# Validated-vs-executed SQL agreement tests
# =============================================================================


# A mutator that rewrites the validated text into something that runs an extra
# mutating statement. ``SQL_QUERY_MUTATOR`` is a config hook that rewrites the
# query *after* the up-front statement-type gate has already validated the
# parsed script, so the text that reaches the engine can carry a mutating
# statement the gate never saw. This is the validated-vs-executed gap the
# re-check in ``build_statement_blocks`` is meant to close, and (unlike a
# parser round-trip quirk) it is deterministic across parser versions.
def _appends_mutation(sql: str, **kwargs: Any) -> str:
    return sql + "; DROP TABLE users"


# Dialects where ``SELECT ... INTO t`` round-trips through ``format()`` into
# ``CREATE TABLE t AS ...``. ``is_mutating()`` classifies the statement as a
# write up front, so the tests below switch that classification off (see
# ``select_into_validates_as_read``) to model a statement the up-front gate
# validates as a read while the regenerated text actually executed is a write:
# the validated-vs-executed gap the re-check closes, deterministic across
# parser versions (unlike a collapsed-quote round-trip).
_SELECT_INTO_DIALECTS = {
    "trino": "trino://user@localhost:8080/catalog",
    "bigquery": "bigquery://project",
    "mysql": "mysql://user:pw@localhost/db",
    "snowflake": "snowflake://user:pw@account/db/schema",
}


@pytest.fixture
def select_into_validates_as_read(mocker: MockerFixture) -> None:
    """
    Make ``SELECT ... INTO t`` validate as a read, leaving only its
    regenerated ``CREATE TABLE t AS ...`` text classified as a write.
    """
    mocker.patch.object(SQLStatement, "_has_select_into_table", return_value=False)


def _identity_mutator(sql: str, **_kwargs: Any) -> str:
    return sql


def _unparseable_mutator(sql: str, **_kwargs: Any) -> str:
    # Operator-supplied output our parser cannot model; it must not loosen the
    # re-check, which runs on Superset's own regenerated text.
    return sql + ";\n)("


@pytest.mark.parametrize("dialect,uri", sorted(_SELECT_INTO_DIALECTS.items()))
@pytest.mark.parametrize("mutate_after_split", [False, True])
@pytest.mark.parametrize(
    "mutator",
    [None, _identity_mutator, _unparseable_mutator],
    ids=["no_mutator", "identity_mutator", "unparseable_mutator"],
)
def test_build_statement_blocks_rejects_select_into_regenerated_as_ctas(
    mocker: MockerFixture,
    app_context: None,
    select_into_validates_as_read: None,
    dialect: str,
    uri: str,
    mutate_after_split: bool,
    mutator: Any,
) -> None:
    """A read that regenerates into a write is rejected on a DML-off database.

    ``SELECT col INTO t FROM src`` validates as a read, but ``format()``
    regenerates it as ``CREATE TABLE t AS SELECT ...``. The re-check runs on
    Superset's own regenerated text before ``SQL_QUERY_MUTATOR``, so it rejects
    this identically across the ``MUTATE_AFTER_SPLIT`` matrix, with the identity
    default mutator, and even when the mutator's output does not parse.
    """
    from superset.exceptions import SupersetDMLNotAllowedException
    from superset.sql.execution.executor import build_statement_blocks

    mocker.patch.dict(
        current_app.config,
        {"SQL_QUERY_MUTATOR": mutator, "MUTATE_AFTER_SPLIT": mutate_after_split},
    )

    database = Database(
        database_name=f"{dialect}_select_into",
        sqlalchemy_uri=uri,
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    parsed_script = SQLScript("SELECT col INTO t FROM src", engine=engine)

    # Precondition: the up-front gate sees a read and would let this through.
    assert parsed_script.mutation_count() == 0
    assert parsed_script.has_mutation() is False

    with pytest.raises(SupersetDMLNotAllowedException):
        build_statement_blocks(parsed_script, database.db_engine_spec, database)


def test_build_statement_blocks_rejects_unparseable_regenerated_sql(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """A regenerated block that cannot be re-parsed fails closed without DML.

    It surfaces as the parse error it is, not a misleading "DML not allowed":
    the block was regenerated from an already parsed script, so the re-parse
    failure is a parsing problem, and raising it stops execution all the same.
    """
    from superset.exceptions import SupersetParseError
    from superset.sql.execution import executor

    database = Database(
        database_name="pg_no_dml_unparseable",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=False,
    )
    parsed_script = SQLScript("SELECT 1 AS n", engine=database.db_engine_spec.engine)

    # Skip the whole-script re-parse so only the post-build re-check parses.
    mocker.patch.dict(current_app.config, {"MUTATE_AFTER_SPLIT": True})
    # Simulate the regenerated block text failing to re-parse.
    mocker.patch.object(
        executor,
        "SQLScript",
        side_effect=SupersetParseError("SELECT 1 AS n"),
    )

    with pytest.raises(SupersetParseError):
        executor.build_statement_blocks(
            parsed_script, database.db_engine_spec, database
        )


def test_build_statement_blocks_allows_mutator_added_statement(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """A statement the mutator adds is not rejected by the re-check.

    The re-check runs on Superset's own regenerated text before
    ``SQL_QUERY_MUTATOR``, so a mutator that legitimately prepends a statement
    (for example a ``SET ROLE``, see #47339) is left to the engine to run and
    does not trip the DML gate, even on a DML-off database.
    """
    from superset.sql.execution.executor import build_statement_blocks

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": lambda sql, **_: "SET ROLE reporting;\n" + sql,
            "MUTATE_AFTER_SPLIT": False,
        },
    )

    database = Database(
        database_name="pg_no_dml_set_role",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    parsed_script = SQLScript("SELECT 1 AS n", engine=engine)

    # Does not raise: the mutator's added statement is not re-gated.
    _script, blocks = build_statement_blocks(
        parsed_script, database.db_engine_spec, database
    )
    assert blocks


def test_build_statement_blocks_rejects_unparseable_joined_block_without_mutator(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """With no mutator, a joined block is our own text and must re-parse."""
    from superset.exceptions import SupersetParseError
    from superset.sql.execution import executor

    database = Database(
        database_name="pg_no_dml_joined_no_mutator",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=False,
    )
    parsed_script = SQLScript("SELECT 1 AS n", engine=database.db_engine_spec.engine)

    mocker.patch.dict(
        current_app.config, {"MUTATE_AFTER_SPLIT": True, "SQL_QUERY_MUTATOR": None}
    )
    mocker.patch.object(database.db_engine_spec, "run_multiple_statements_as_one", True)
    mocker.patch.object(
        executor,
        "SQLScript",
        side_effect=SupersetParseError("SELECT 1 AS n"),
    )

    with pytest.raises(SupersetParseError):
        executor.build_statement_blocks(
            parsed_script, database.db_engine_spec, database
        )


def test_build_statement_blocks_allows_benign_regenerated_sql(
    app_context: None,
) -> None:
    """A benign statement whose regeneration stays non-mutating is untouched."""
    from superset.sql.execution.executor import build_statement_blocks

    database = Database(
        database_name="pg_no_dml_benign",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    parsed_script = SQLScript("SELECT INTERVAL '1' DAY", engine=engine)

    _script, blocks = build_statement_blocks(
        parsed_script, database.db_engine_spec, database
    )

    assert blocks
    assert not SQLScript(blocks[0], engine=engine).has_mutation()


def test_build_statement_blocks_revalidation_respects_allow_dml(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """When DML is allowed the executed-text re-check does not fire."""
    from superset.sql.execution.executor import build_statement_blocks

    mocker.patch.dict(
        current_app.config,
        {"SQL_QUERY_MUTATOR": _appends_mutation, "MUTATE_AFTER_SPLIT": False},
    )

    database = Database(
        database_name="pg_with_dml",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=True,
    )
    engine = database.db_engine_spec.engine
    parsed_script = SQLScript("SELECT 1 AS n", engine=engine)

    # Does not raise; blocks are returned for execution as before.
    _script, blocks = build_statement_blocks(
        parsed_script, database.db_engine_spec, database
    )
    assert blocks


def test_build_statement_blocks_rechecks_when_validated_already_mutating(
    app_context: None,
    select_into_validates_as_read: None,
) -> None:
    """The re-check compares counts, so it fires even on an already-mutating script.

    A script may legitimately validate as mutating (an approved CTAS), so a
    plain "is anything mutating" check would skip the re-check entirely. Here an
    approved ``CREATE TABLE AS`` is followed by a ``SELECT ... INTO`` that
    regenerates into a second CTAS, so the executed text holds two mutating
    statements where the gate validated one, and building the blocks must still
    reject it.
    """
    from superset.exceptions import SupersetDMLNotAllowedException
    from superset.sql.execution.executor import build_statement_blocks

    database = Database(
        database_name="mysql_no_dml_mixed",
        sqlalchemy_uri="mysql://user:pw@localhost/db",
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    parsed_script = SQLScript(
        "CREATE TABLE keep AS SELECT 1; SELECT a INTO t FROM src", engine=engine
    )

    # Precondition: the gate validates one mutation (the CREATE); the SELECT
    # INTO still reads, so a boolean short-circuit would let it through.
    assert parsed_script.mutation_count() == 1

    with pytest.raises(SupersetDMLNotAllowedException):
        build_statement_blocks(parsed_script, database.db_engine_spec, database)


def test_build_statement_blocks_allows_benign_ctas_wrapped_sql(
    app_context: None,
) -> None:
    """A benign CTAS whose regeneration keeps one mutation is untouched."""
    from superset.sql.execution.executor import build_statement_blocks
    from superset.sql.parse import CTASMethod, Table

    database = Database(
        database_name="pg_no_dml_ctas_benign",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    parsed_script = SQLScript("SELECT 1 AS n", engine=engine)
    parsed_script.statements[-1] = parsed_script.statements[-1].as_create_table(  # type: ignore
        Table(table="tmp_result", schema="public"),
        CTASMethod.TABLE,
    )

    # One expected mutation (the CREATE); regeneration must not add more.
    _script, blocks = build_statement_blocks(
        parsed_script, database.db_engine_spec, database
    )
    assert blocks


def test_build_statement_blocks_uses_carried_validated_count(
    app_context: None,
) -> None:
    """A carried validated count is the baseline, not the re-parsed script.

    The async path parses this function's ``parsed_script`` from text it already
    regenerated with ``format()``. If regeneration surfaced an extra mutating
    statement, that statement is already in ``parsed_script``, so recomputing
    the baseline from it would count the surfaced statement as validated and let
    it through. Passing the count the up-front gate actually saw (here 0, a lone
    ``SELECT``) makes the re-check reject the surfaced mutation.
    """
    from superset.exceptions import SupersetDMLNotAllowedException
    from superset.sql.execution.executor import build_statement_blocks

    database = Database(
        database_name="pg_no_dml_carried",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    # Stands in for text whose regeneration surfaced the second statement: the
    # worker re-parses it and sees two statements, one mutating.
    parsed_script = SQLScript("SELECT 1; DROP TABLE users", engine=engine)
    assert parsed_script.mutation_count() == 1

    with pytest.raises(SupersetDMLNotAllowedException):
        build_statement_blocks(
            parsed_script,
            database.db_engine_spec,
            database,
            validated_mutation_count=0,
        )


def test_build_statement_blocks_without_carried_count_misses_surfaced_mutation(
    app_context: None,
) -> None:
    """Without the carried count, the re-parsed baseline hides the gap.

    This is the async hole the carried count closes: recomputing the baseline
    from the already-regenerated text counts the surfaced mutation as validated,
    so the re-check does not fire. Kept as the counterpart to the test above so a
    regression that drops the carried count is visible.
    """
    from superset.sql.execution.executor import build_statement_blocks

    database = Database(
        database_name="pg_no_dml_uncarried",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    parsed_script = SQLScript("SELECT 1; DROP TABLE users", engine=engine)

    # No carried count: the baseline is taken from the re-parsed script (1), so
    # the surfaced mutation is treated as validated and passes.
    _script, blocks = build_statement_blocks(
        parsed_script, database.db_engine_spec, database
    )
    assert blocks


def test_reject_added_mutations_rejects_surfaced_statement(
    app_context: None,
) -> None:
    """The sync re-check rejects a mutation regeneration surfaced.

    The sync ``execute`` path runs the regenerated text directly rather than
    through ``build_statement_blocks``, so without its own re-check a regenerated
    statement that re-parses into an extra mutating statement would reach the
    engine. Here the gate validated a single ``SELECT`` (zero mutations) but the
    regenerated text carries a second, mutating statement (the deterministic
    stand-in for a ``format()`` round-trip quirk), so it must be rejected.
    """
    from superset.exceptions import SupersetDMLNotAllowedException
    from superset.sql.execution.executor import SQLExecutor

    database = Database(
        database_name="sqlite_no_dml_surfaced_sync",
        sqlalchemy_uri="sqlite://",
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    # Gate baseline: a lone SELECT validates zero mutations.
    transformed_script = SQLScript("SELECT 1 AS n", engine=engine)
    assert transformed_script.mutation_count() == 0

    with pytest.raises(SupersetDMLNotAllowedException):
        SQLExecutor(database)._reject_added_mutations(
            transformed_script, "SELECT 1 AS n; DROP TABLE users"
        )


def test_reject_added_mutations_allows_benign_regeneration(
    app_context: None,
) -> None:
    """Regeneration that keeps the validated statement count is left untouched.

    The sync re-check must only reject regeneration that *adds* a mutating
    statement, not a faithful round-trip of the validated query.
    """
    from superset.sql.execution.executor import SQLExecutor

    database = Database(
        database_name="sqlite_no_dml_benign_sync",
        sqlalchemy_uri="sqlite://",
        allow_dml=False,
    )
    engine = database.db_engine_spec.engine
    transformed_script = SQLScript("SELECT 1 AS n", engine=engine)

    # Does not raise: the regenerated text matches what the gate validated.
    SQLExecutor(database)._reject_added_mutations(transformed_script, "SELECT 1 AS n")


def test_execute_async_carries_validated_mutation_count(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """``execute_async`` hands the gate's mutation count to the Celery task.

    The worker re-parses the regenerated text, so the gate's count must ride
    along for the executed-text re-check to use the pre-regeneration baseline.
    A lone ``SELECT`` on a DML-off database validates zero mutations.
    """
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    def set_query_id(query: Any) -> None:
        if not hasattr(query, "id") or query.id is None:
            query.id = 123

    mock_db_session.add.side_effect = set_query_id
    mock_celery_task = mocker.patch(
        "superset.sql.execution.celery_task.execute_sql_task"
    )

    database.execute_async("SELECT 1 AS n")

    assert mock_celery_task.delay.call_args.kwargs["validated_mutation_count"] == 0


def test_prepare_statement_blocks_rejects_surfaced_mutation_in_async_worker(
    app_context: None,
) -> None:
    """The async worker rejects a mutation the gate never validated.

    ``_prepare_statement_blocks`` is the async execution entry that re-parses
    the regenerated text. Given the gate's count (0, a lone ``SELECT``), a
    second mutating statement that regeneration surfaced must be rejected
    instead of sailing through on a recomputed baseline.
    """
    from superset.exceptions import SupersetDMLNotAllowedException
    from superset.sql.execution.celery_task import _prepare_statement_blocks

    database = Database(
        database_name="pg_no_dml_worker",
        sqlalchemy_uri="postgresql://localhost/test",
        allow_dml=False,
    )

    with pytest.raises(SupersetDMLNotAllowedException):
        _prepare_statement_blocks(
            "SELECT 1; DROP TABLE users",
            database.db_engine_spec,
            database,
            validated_mutation_count=0,
        )


# With ``select_into_validates_as_read``, a read whose regenerated text is a
# write: validated as a read, executed as a CREATE TABLE AS. Drives the
# entry-point re-check deterministically.
_SELECT_INTO = "SELECT col INTO t FROM src"


def test_execute_rejects_select_into_before_execution(
    mocker: MockerFixture,
    app_context: None,
    select_into_validates_as_read: None,
    mock_db_session: MagicMock,
) -> None:
    """``execute`` rejects a read that regenerates into a write, before running.

    This exercises the guard in ``execute`` through the public entry point: a
    helper-level test would stay green if the guard were dropped. With execution
    fully mocked, removing the ``_reject_added_mutations`` call lets the query
    run and return SUCCESS, so this failing is what keeps the wiring in place.
    """
    from superset.sql.execution.executor import SQLExecutor

    database = Database(
        database_name="mysql_execute_into",
        sqlalchemy_uri="mysql://user:pw@localhost/db",
        allow_dml=False,
    )
    get_conn = mock_query_execution(
        mocker, database, return_data=[(1,)], column_names=["col"]
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )
    mock_query = MagicMock()
    mock_query.id = 1
    mocker.patch.object(SQLExecutor, "_create_query_record", return_value=mock_query)

    result = database.execute(_SELECT_INTO)

    assert result.status == QueryStatus.FAILED
    assert "does not allow for DDL/DML" in (result.error_message or "")
    get_conn.assert_not_called()


def test_execute_dry_run_rejects_select_into(
    mocker: MockerFixture,
    app_context: None,
    select_into_validates_as_read: None,
) -> None:
    """``execute(dry_run=True)`` runs the same re-check and rejects before return."""
    database = Database(
        database_name="mysql_execute_into_dry",
        sqlalchemy_uri="mysql://user:pw@localhost/db",
        allow_dml=False,
    )
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    get_conn = mocker.patch.object(database, "get_raw_connection")

    result = database.execute(_SELECT_INTO, options=QueryOptions(dry_run=True))

    assert result.status == QueryStatus.FAILED
    assert "does not allow for DDL/DML" in (result.error_message or "")
    get_conn.assert_not_called()


def test_execute_async_dry_run_rejects_select_into(
    mocker: MockerFixture,
    app_context: None,
    select_into_validates_as_read: None,
) -> None:
    """``execute_async(dry_run=True)`` runs the same re-check as ``execute``.

    Without the re-check on the async dry-run path the read-that-regenerates-
    into-a-write would be returned as a successful transformed query. Removing
    the guard makes this stop raising, so the test fails closed on the wiring.
    """
    from superset.exceptions import SupersetDMLNotAllowedException

    database = Database(
        database_name="mysql_execute_async_into_dry",
        sqlalchemy_uri="mysql://user:pw@localhost/db",
        allow_dml=False,
    )
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mock_celery_task = mocker.patch(
        "superset.sql.execution.celery_task.execute_sql_task"
    )

    with pytest.raises(SupersetDMLNotAllowedException):
        database.execute_async(_SELECT_INTO, options=QueryOptions(dry_run=True))

    mock_celery_task.delay.assert_not_called()


# =============================================================================
# Client-side file-transfer statement tests
# =============================================================================


@pytest.mark.parametrize("allow_dml", [False, True])
@pytest.mark.parametrize(
    "sql, expected_heads",
    [
        # Per-statement parsing of every form is covered in parse_tests; here
        # one Command fallback, one structured node, one multi-statement.
        ("PUT file:///tmp/data.csv @my_stage", "PUT"),
        ("GET @my_stage 'file:///tmp/'", "GET"),
        ("SELECT 1; PUT file:///tmp/data.csv @my_stage", "PUT"),
        # Several heads render sorted and comma-separated, not as a raw set.
        ("REMOVE @my_stage/b; PUT file:///tmp/a @my_stage", "PUT, REMOVE"),
    ],
)
def test_check_security_rejects_client_file_transfer(
    mocker: MockerFixture,
    app_context: None,
    sql: str,
    expected_heads: str,
    allow_dml: bool,
) -> None:
    """
    Client-side file-transfer statements are rejected regardless of
    `allow_dml`: they perform host file I/O, not DML.
    """
    from superset.exceptions import SupersetSecurityException
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(
        current_app.config,
        {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}},
    )
    database = Database(
        id=3,
        database_name="test_snowflake",
        sqlalchemy_uri="snowflake://user:pw@account/db/schema",
        allow_dml=allow_dml,
    )

    with pytest.raises(SupersetSecurityException) as excinfo:
        SQLExecutor(database)._check_security(SQLScript(sql, "snowflake"))

    assert excinfo.value.error.message == (
        f"Disallowed client-side file-transfer command(s): {expected_heads}"
    )


# =============================================================================
# Jinja2 Template Rendering Tests
# =============================================================================


def test_execute_with_template_params(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test query execution with Jinja2 template parameters."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    # Mock the template processor
    mock_tp = MagicMock()
    mock_tp.process_template.return_value = (
        "SELECT * FROM events WHERE date > '2024-01-01'"
    )
    mocker.patch(
        "superset.jinja_context.get_template_processor",
        return_value=mock_tp,
    )

    options = QueryOptions(
        template_params={"table": "events", "start_date": "2024-01-01"}
    )
    result = database.execute(
        "SELECT * FROM {{ table }} WHERE date > '{{ start_date }}'",
        options=options,
    )

    assert result.status == QueryStatus.SUCCESS
    mock_tp.process_template.assert_called_once()


def test_execute_without_template_params_no_rendering(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that template rendering is skipped when no params provided."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    mock_get_tp = mocker.patch("superset.jinja_context.get_template_processor")

    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS
    mock_get_tp.assert_not_called()


# =============================================================================
# Disallowed Functions Tests
# =============================================================================


def test_execute_disallowed_functions(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that disallowed SQL functions are blocked."""
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "DISALLOWED_SQL_FUNCTIONS": {"sqlite": {"LOAD_EXTENSION"}},
        },
    )

    result = database.execute("SELECT LOAD_EXTENSION('malicious.so')")

    assert result.status == QueryStatus.FAILED
    assert result.error_message is not None
    assert "Disallowed SQL functions" in result.error_message


def test_execute_allowed_functions(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that allowed SQL functions work normally."""
    mock_query_execution(mocker, database, return_data=[(5,)], column_names=["count"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "DISALLOWED_SQL_FUNCTIONS": {"sqlite": {"LOAD_EXTENSION"}},
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT COUNT(*) FROM users")

    assert result.status == QueryStatus.SUCCESS


def test_execute_disallowed_function_names_in_identifiers_are_allowed(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """
    Test that disallowed function names are not matched inside identifiers.

    The denylist should block actual function calls such as USER() or SCHEMA(),
    but not column names, table names, or aliases that merely contain those
    words.
    """
    mock_query_execution(
        mocker,
        database,
        return_data=[(10, "example_schema")],
        column_names=["total_users", "table_schema"],
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "DISALLOWED_SQL_FUNCTIONS": {"sqlite": {"USER", "SCHEMA"}},
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute(
        """
        SELECT
          SUM(metric_user_count) AS total_users,
          table_schema
        FROM information_schema_tables
        GROUP BY table_schema
        LIMIT 5
        """,
    )

    assert result.status == QueryStatus.SUCCESS


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT version()", {"version"}),
        ("SELECT pg_catalog.version()", {"version"}),
        ("SELECT conversion FROM metrics", None),
        ('SELECT "conversions_value" FROM metrics', None),
        ("SELECT * FROM custom_skill_versions", None),
        ("SELECT 'version conversion' AS label", None),
        ("SELECT 1 /* version() conversion */", None),
    ],
)
def test_check_disallowed_functions_matches_ast_function_nodes(
    mocker: MockerFixture,
    mock_database: MagicMock,
    app_context: None,
    sql: str,
    expected: set[str] | None,
) -> None:
    """Disallowed functions match calls, not SQL text substrings."""
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(
        current_app.config,
        {"DISALLOWED_SQL_FUNCTIONS": {"postgresql": {"version"}}},
    )

    mock_database.db_engine_spec = PostgresEngineSpec
    executor = SQLExecutor(mock_database)
    script = SQLScript(sql, engine="postgresql")

    assert executor._check_disallowed_functions(script) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM remote('host', db, tbl)",
        "SELECT * FROM url('http://example.com/data', 'CSV')",
    ],
)
def test_check_disallowed_functions_uses_parent_engine_spec_entries(
    mocker: MockerFixture,
    mock_database: MagicMock,
    app_context: None,
    sql: str,
) -> None:
    """
    ``clickhousedb`` subclasses ``clickhouse``; functions listed only under
    ``clickhouse`` still apply to a ``clickhousedb`` database.
    """
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(
        current_app.config,
        {"DISALLOWED_SQL_FUNCTIONS": {"clickhouse": {"remote", "url"}}},
    )

    mock_database.db_engine_spec = ClickHouseConnectEngineSpec
    executor = SQLExecutor(mock_database)
    script = SQLScript(sql, engine=ClickHouseConnectEngineSpec.engine)

    assert executor._check_disallowed_functions(script)


def test_check_disallowed_functions_without_config(
    mocker: MockerFixture, mock_database: MagicMock, app_context: None
) -> None:
    """An absent function configuration behaves like an empty mapping."""
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(current_app.config)
    current_app.config.pop("DISALLOWED_SQL_FUNCTIONS", None)
    mock_database.db_engine_spec = ClickHouseConnectEngineSpec
    executor = SQLExecutor(mock_database)

    assert (
        executor._check_disallowed_functions(
            SQLScript("SELECT version()", engine="clickhousedb")
        )
        is None
    )


def test_check_disallowed_functions_traverses_script_once(
    mocker: MockerFixture,
    mock_database: MagicMock,
    app_context: None,
) -> None:
    """The executor checks the complete denylist in one AST traversal."""
    from superset.sql.execution.executor import SQLExecutor

    disallowed = {"version", "pg_sleep", "lo_export"}
    mocker.patch.dict(
        current_app.config,
        {"DISALLOWED_SQL_FUNCTIONS": {"postgresql": disallowed}},
    )
    script = SQLScript("SELECT version()", engine="postgresql")
    get_disallowed_functions = mocker.spy(
        script.statements[0], "get_disallowed_functions"
    )

    mock_database.db_engine_spec = PostgresEngineSpec
    executor = SQLExecutor(mock_database)

    assert executor._check_disallowed_functions(script) == {"version"}
    get_disallowed_functions.assert_called_once_with(disallowed)


def test_execute_disallowed_tables(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that disallowed SQL tables are blocked."""
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "DISALLOWED_SQL_FUNCTIONS": {},
            "DISALLOWED_SQL_TABLES": {"sqlite": {"pg_stat_activity", "pg_roles"}},
        },
    )

    result = database.execute("SELECT * FROM pg_stat_activity")

    assert result.status == QueryStatus.FAILED
    assert result.error_message is not None
    assert "Disallowed SQL tables: pg_stat_activity" == result.error_message


def test_execute_allowed_tables(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that allowed SQL tables work normally."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "DISALLOWED_SQL_FUNCTIONS": {},
            "DISALLOWED_SQL_TABLES": {"sqlite": {"pg_stat_activity", "pg_roles"}},
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS


def test_check_disallowed_tables_no_config(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test disallowed tables check when no config exists."""
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(current_app.config, {"DISALLOWED_SQL_TABLES": {}})

    executor = SQLExecutor(database)
    script = MagicMock()
    result = executor._check_disallowed_tables(script)

    assert result is None


@pytest.mark.parametrize(
    "entry, sql, search_path, blocked",
    [
        # a qualified entry matches an unqualified table in the default schema
        ("public.secrets", "SELECT * FROM secrets", "public", True),
        ("archive.secrets", "SELECT * FROM secrets", "public", False),
        # or in the schema the search path reads it from
        ("public.secrets", "SELECT * FROM secrets", {"secrets": ["public"]}, True),
        ("analyst.secrets", "SELECT * FROM secrets", {"secrets": ["public"]}, False),
        # without a known default schema only a bare entry can match
        ("public.secrets", "SELECT * FROM secrets", "", False),
        ("secrets", "SELECT * FROM secrets", "", True),
        # a qualified table matches as before
        ("public.secrets", "SELECT * FROM public.secrets", "", True),
    ],
)
def test_check_disallowed_tables_without_schema(
    mocker: MockerFixture,
    app_context: None,
    entry: str,
    sql: str,
    search_path: str | dict[str, list[str]],
    blocked: bool,
) -> None:
    """
    A query without a schema reads unqualified tables through the connection's
    search path, the ``table_schemas`` ``_prepare_sql`` resolves, so a
    schema-qualified entry is matched against the schema each is read from.
    """
    from superset.sql.execution.executor import SQLExecutor
    from superset.utils.rls import SearchPath

    database = Database(
        id=1, database_name="pg", sqlalchemy_uri="postgresql://u:p@h/analytics"
    )
    mocker.patch.dict(
        current_app.config, {"DISALLOWED_SQL_TABLES": {"postgresql": {entry}}}
    )
    table_schemas: str | SearchPath = search_path  # type: ignore[assignment]
    if isinstance(search_path, dict):
        mocker.patch.object(
            database,
            "get_search_path",
            return_value=(["analyst", "public"], search_path),
        )
        table_schemas = SearchPath(database, None, ["analyst", "public"])

    result = SQLExecutor(database)._check_disallowed_tables(
        SQLScript(sql, "postgresql"), None, table_schemas
    )

    assert result == ({entry} if blocked else None)


def test_prepare_sql_resolves_table_schemas_once(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    ``_prepare_sql`` looks the unqualified tables of a query without a schema up on
    the connection's search path once, and hands it to both RLS and the denylist
    check.
    """
    from superset.sql.execution.executor import SQLExecutor
    from superset.utils.rls import SearchPath

    database = Database(
        id=1, database_name="pg", sqlalchemy_uri="postgresql://u:p@h/analytics"
    )
    mocker.patch.dict(
        current_app.config,
        {"DISALLOWED_SQL_TABLES": {"postgresql": {"public.secrets"}}},
    )
    get_search_path = mocker.patch.object(
        database, "get_search_path", return_value=(["analyst", "public"], {})
    )
    apply_rls = mocker.patch.object(SQLExecutor, "_apply_rls_to_script")

    *_, schema, table_schemas = SQLExecutor(database)._prepare_sql(
        "SELECT * FROM secrets", QueryOptions()
    )

    assert schema is None
    assert isinstance(table_schemas, SearchPath)
    get_search_path.assert_called_once_with("analytics", ["secrets"])
    assert apply_rls.call_args.args[2] is table_schemas


def test_prepare_sql_skips_search_path_when_no_control_could_match(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    ``_prepare_sql`` doesn't connect for the search path of a query reading no table
    an RLS rule or a schema-qualified denylist entry could be about, a dry run
    included.
    """
    from superset.sql.execution.executor import SQLExecutor

    database = Database(
        id=1, database_name="pg", sqlalchemy_uri="postgresql://u:p@h/analytics"
    )
    mocker.patch.dict(
        current_app.config,
        {"DISALLOWED_SQL_TABLES": {"postgresql": {"public.secrets"}}},
    )
    mocker.patch("superset.utils.rls.get_predicates_for_table", return_value=[])
    get_search_path = mocker.patch.object(database, "get_search_path")
    get_inspector = mocker.patch.object(database, "get_inspector")
    get_raw_connection = mocker.patch.object(database, "get_raw_connection")

    *_, table_schemas = SQLExecutor(database)._prepare_sql(
        "SELECT * FROM unrelated", QueryOptions(dry_run=True)
    )

    assert table_schemas == ""
    get_search_path.assert_not_called()
    get_inspector.assert_not_called()
    get_raw_connection.assert_not_called()


# =============================================================================
# Row-Level Security Tests
# =============================================================================


def test_execute_rls_applied(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that RLS is always applied."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    # Mock _apply_rls_to_script to verify it's always called
    mock_apply_rls = mocker.patch.object(SQLExecutor, "_apply_rls_to_script")

    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS
    mock_apply_rls.assert_called()


# =============================================================================
# Result Caching Tests
# =============================================================================


def test_execute_returns_cached_result(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that cached results are returned when available."""
    from superset.sql.execution.executor import SQLExecutor

    cached_df = pd.DataFrame({"id": [1, 2]})

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    from superset_core.queries.types import QueryResult, StatementResult

    cached_result = QueryResult(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="SELECT * FROM users",
                executed_sql="SELECT * FROM users",
                data=cached_df,
                row_count=2,
                execution_time_ms=0,
            )
        ],
        is_cached=True,
    )
    mocker.patch.object(SQLExecutor, "_get_from_cache", return_value=cached_result)

    # get_raw_connection should NOT be called if cache hit
    get_conn_mock = mocker.patch.object(database, "get_raw_connection")

    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS
    assert result.is_cached is True
    assert result.statements[0].data is not None
    assert result.statements[0].data.equals(cached_df)
    assert result.statements[0].row_count == 2
    get_conn_mock.assert_not_called()


def test_execute_force_cache_refresh(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that force_cache_refresh bypasses the cache."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    # Mock _get_from_cache - should NOT be called when force_refresh=True
    mock_get_cache = mocker.patch.object(SQLExecutor, "_get_from_cache")

    options = QueryOptions(cache=CacheOptions(force_refresh=True))
    result = database.execute("SELECT * FROM users", options=options)

    assert result.status == QueryStatus.SUCCESS
    assert result.is_cached is False
    assert sum(s.row_count for s in result.statements) == 1  # Fresh result
    mock_get_cache.assert_not_called()


def test_execute_stores_in_cache(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that results are stored in cache."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "CACHE_DEFAULT_TIMEOUT": 300,
            "QUERY_LOGGER": None,
        },
    )

    # Mock _get_from_cache to return None (cache miss)
    mocker.patch.object(SQLExecutor, "_get_from_cache", return_value=None)
    # Mock _store_in_cache to verify it gets called
    mock_store_cache = mocker.patch.object(SQLExecutor, "_store_in_cache")

    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS
    mock_store_cache.assert_called_once()


# =============================================================================
# Timeout Tests
# =============================================================================


def test_execute_timeout(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test query timeout handling."""
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException

    # Mock get_raw_connection to raise timeout
    mock_conn = MagicMock()
    mock_conn.__enter__ = MagicMock(
        side_effect=SupersetTimeoutException(
            error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
            message="Query timed out",
            level=ErrorLevel.ERROR,
        )
    )
    mock_conn.__exit__ = MagicMock(return_value=False)
    mocker.patch.object(database, "get_raw_connection", return_value=mock_conn)
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 1,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT * FROM large_table")

    assert result.status == QueryStatus.TIMED_OUT
    assert result.error_message is not None


def test_execute_timeout_records_query(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """A timed-out run is finished as timed out in query history."""
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException
    from superset.sql.execution.executor import SQLExecutor

    mock_conn = MagicMock()
    mock_conn.__enter__ = MagicMock(
        side_effect=SupersetTimeoutException(
            error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
            message="Query timed out",
            level=ErrorLevel.ERROR,
        )
    )
    mock_conn.__exit__ = MagicMock(return_value=False)
    mocker.patch.object(database, "get_raw_connection", return_value=mock_conn)
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 1,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )
    mock_query = MagicMock(id=123, status="running", end_time=None)
    mocker.patch.object(SQLExecutor, "_create_query_record", return_value=mock_query)
    commit = mocker.patch(
        "superset.sql.execution.utils.commit_query_unless_stopped",
        return_value=True,
    )

    result = database.execute("SELECT * FROM large_table")

    assert result.status == QueryStatus.TIMED_OUT
    assert result.query_id == 123
    assert mock_query.status == QueryStatus.TIMED_OUT.value
    assert mock_query.error_message == "Query exceeded the timeout limit"
    assert mock_query.end_time is not None
    # Once to publish the start of the run, once to record the timeout.
    assert commit.call_args_list == [
        call(mock_query),
        call(mock_query, keep_success=True),
    ]


@pytest.mark.parametrize("status", [QueryStatus.FAILED, QueryStatus.TIMED_OUT])
def test_record_failure_metadata_write_error(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
    status: QueryStatus,
) -> None:
    """A metadata write error rolls back without replacing the query error."""
    from superset.sql.execution.executor import SQLExecutor

    query = MagicMock(id=123)
    commit = mocker.patch(
        "superset.sql.execution.utils.commit_query_unless_stopped",
        side_effect=RuntimeError("metadata unavailable"),
    )
    warning = mocker.patch("superset.sql.execution.executor.logger.warning")

    result = SQLExecutor(database)._record_failure(
        query, 123, status, "original query error", 0.0
    )

    commit.assert_called_once_with(query, keep_success=True)
    mock_db_session.rollback.assert_called_once_with()
    warning.assert_called_once_with(
        "Unable to record failure of query %s", 123, exc_info=True
    )
    assert result.status == status
    assert result.error_message == "original query error"
    assert result.query_id == 123


def test_execute_custom_timeout(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test query with custom timeout option."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    mock_timeout = mocker.patch("superset.sql.execution.executor.utils.timeout")
    mock_timeout.return_value.__enter__ = MagicMock()
    mock_timeout.return_value.__exit__ = MagicMock(return_value=False)

    options = QueryOptions(timeout_seconds=60)
    result = database.execute("SELECT * FROM users", options=options)

    assert result.status == QueryStatus.SUCCESS
    mock_timeout.assert_called_with(
        seconds=60,
        error_message="Query exceeded the 60 seconds timeout.",
    )


# =============================================================================
# Error Handling Tests
# =============================================================================


def test_execute_error(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test general error handling."""
    # Mock get_raw_connection to raise an error
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_conn.__enter__ = MagicMock(return_value=mock_conn)
    mock_conn.__exit__ = MagicMock(return_value=False)
    mocker.patch.object(database, "get_raw_connection", return_value=mock_conn)
    mocker.patch.object(
        database, "mutate_sql_based_on_config", side_effect=lambda sql, **kw: sql
    )
    mocker.patch.object(
        database.db_engine_spec, "execute", side_effect=Exception("Database error")
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT * FROM nonexistent")

    assert result.status == QueryStatus.FAILED
    assert result.error_message is not None
    assert "Database error" in result.error_message


def test_execute_oauth2_redirect_error_propagates(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that OAuth2RedirectError propagates instead of being swallowed."""
    from superset.exceptions import OAuth2RedirectError

    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_conn.__enter__ = MagicMock(return_value=mock_conn)
    mock_conn.__exit__ = MagicMock(return_value=False)
    mocker.patch.object(database, "get_raw_connection", return_value=mock_conn)
    mocker.patch.object(
        database, "mutate_sql_based_on_config", side_effect=lambda sql, **kw: sql
    )
    mocker.patch.object(
        database.db_engine_spec,
        "execute",
        side_effect=OAuth2RedirectError(
            url="https://oauth.example.com/authorize",
            tab_id="test-tab",
            redirect_uri="https://superset.example.com/callback",
        ),
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    with pytest.raises(OAuth2RedirectError):
        database.execute("SELECT 1")


def test_execute_oauth2_error_propagates(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that OAuth2Error propagates instead of being swallowed."""
    from superset.exceptions import OAuth2Error

    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_conn.__enter__ = MagicMock(return_value=mock_conn)
    mock_conn.__exit__ = MagicMock(return_value=False)
    mocker.patch.object(database, "get_raw_connection", return_value=mock_conn)
    mocker.patch.object(
        database, "mutate_sql_based_on_config", side_effect=lambda sql, **kw: sql
    )
    mocker.patch.object(
        database.db_engine_spec,
        "execute",
        side_effect=OAuth2Error("No configuration found for OAuth2"),
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    with pytest.raises(OAuth2Error):
        database.execute("SELECT 1")


# =============================================================================
# Async Execution Tests
# =============================================================================


def test_execute_async_creates_query(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test that execute_async creates a Query record and submits to Celery."""
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    # Mock db.session.add to set query.id (simulating database auto-increment)
    def set_query_id(query: Any) -> None:
        if not hasattr(query, "id") or query.id is None:
            query.id = 123

    mock_db_session.add.side_effect = set_query_id

    mock_celery_task = mocker.patch(
        "superset.sql.execution.celery_task.execute_sql_task"
    )

    result = database.execute_async("SELECT * FROM users")

    assert result.status == QueryStatus.PENDING
    assert result.query_id is not None
    assert result.query_id == 123
    mock_db_session.add.assert_called()
    mock_celery_task.delay.assert_called()


def test_execute_async_with_options(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test async execution with custom options."""
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    mock_celery_task = mocker.patch(
        "superset.sql.execution.celery_task.execute_sql_task"
    )

    options = QueryOptions(catalog="analytics", schema="reports")
    result = database.execute_async("SELECT * FROM sales", options=options)

    assert result.status == QueryStatus.PENDING
    mock_celery_task.delay.assert_called_once()


def test_execute_async_dml_without_permission_raises(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that async DML queries raise exception when not allowed."""
    from superset.exceptions import SupersetSecurityException

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    with pytest.raises(SupersetSecurityException, match="DML queries are not allowed"):
        database.execute_async("INSERT INTO users (name) VALUES ('test')")


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_execute_async_undefined_template_var_raises_superset_template_exception(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """A Jinja template referencing an undefined variable (not called as a
    function) must not leak a raw ``jinja2.exceptions.UndefinedError`` out of
    ``execute_async`` - it should surface as ``SupersetTemplateException``."""
    from superset.exceptions import SupersetTemplateException

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    options = QueryOptions(template_params={"foo": "bar"})

    with pytest.raises(SupersetTemplateException):
        database.execute_async("SELECT {{ missing_var[0] }}", options=options)


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_execute_sync_undefined_template_var_returns_failed_result(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """The sync ``execute`` path's broad ``except Exception`` still catches the
    template rendering failure and returns a FAILED ``QueryResult``, unchanged
    by the ``_render_sql_template`` fix."""
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    options = QueryOptions(template_params={"foo": "bar"})
    result = database.execute("SELECT {{ missing_var[0] }}", options=options)

    assert result.status == QueryStatus.FAILED


def test_async_handle_get_status(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test that async handle can retrieve query status."""
    from superset.models.sql_lab import Query

    mock_query = MagicMock(spec=Query)
    mock_query.status = "success"
    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = mock_query

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    status = result.get_status()
    assert status == QueryStatus.SUCCESS


def test_async_handle_cancel(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test that async handle can cancel a query."""
    from superset.models.sql_lab import Query
    from superset.sql.execution.executor import SQLExecutor

    mock_query = Query(status="running")
    mock_query.database = database
    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = mock_query

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")
    mock_cancel = mocker.patch.object(SQLExecutor, "_cancel_query", return_value=True)

    result = database.execute_async("SELECT * FROM users")

    cancelled = result.cancel()
    assert cancelled is True
    mock_cancel.assert_called_once()


# =============================================================================
# SQL Mutation Tests
# =============================================================================


def test_execute_applies_sql_mutator(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that SQL mutator is applied internally."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])

    # Track what SQL gets mutated
    mutate_mock = mocker.patch.object(
        database, "mutate_sql_based_on_config", side_effect=lambda sql, **kw: sql
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": lambda sql, **kwargs: f"/* mutated */ {sql}",
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT id FROM users")

    assert result.status == QueryStatus.SUCCESS
    # Verify mutate_sql_based_on_config was called
    mutate_mock.assert_called()


@pytest.mark.parametrize("is_split", [True, False])
def test_execute_sql_with_cursor_forwards_is_split(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
    mock_query: MagicMock,
    is_split: bool,
) -> None:
    """
    `execute_sql_with_cursor` must forward `is_split` to the SQL mutator.

    `Database.mutate_sql_based_on_config` only fires `SQL_QUERY_MUTATOR` when
    `is_split == MUTATE_AFTER_SPLIT`, so passing the wrong value silently skips
    mutation (the SQL Lab bug behind issue #30169). This guards the contract.
    """
    from superset.sql.execution.executor import execute_sql_with_cursor

    mutate_mock: MagicMock = mocker.patch.object(
        database,
        "mutate_sql_based_on_config",
        side_effect=_passthrough_mutate_sql_based_on_config,
    )
    mocker.patch.object(database.db_engine_spec, "execute")
    mocker.patch.object(database.db_engine_spec, "fetch_data", return_value=[(1,)])
    mocker.patch("superset.result_set.SupersetResultSet", return_value=MagicMock())

    cursor: MagicMock = create_mock_cursor(["id"], data=[(1,)])

    execute_sql_with_cursor(
        database=database,
        cursor=cursor,
        statements=["SELECT id FROM t"],
        query=mock_query,
        is_split=is_split,
    )

    mutate_mock.assert_called_once()
    assert mutate_mock.call_args.kwargs["is_split"] is is_split


def _mock_execution_capturing_sql(
    mocker: MockerFixture, database: Database
) -> list[str]:
    """
    Mock the raw-connection path like ``mock_query_execution``, but keep the
    real ``mutate_sql_based_on_config`` so the configured ``SQL_QUERY_MUTATOR``
    actually runs. Returns the list that collects the SQL handed to the
    engine spec's ``execute``.
    """
    from superset.result_set import SupersetResultSet

    executed: list[str] = []
    mock_cursor = create_mock_cursor(["a"], [(1,)])
    mock_conn = create_mock_connection(mock_cursor)
    mocker.patch.object(database, "get_raw_connection", return_value=mock_conn)
    mocker.patch.object(
        database.db_engine_spec,
        "execute",
        side_effect=lambda cursor, sql, db: executed.append(sql),
    )
    mocker.patch.object(database.db_engine_spec, "fetch_data", return_value=[(1,)])
    mock_result_set = MagicMock(spec=SupersetResultSet)
    mock_result_set.truncated = False
    mock_result_set.nested_columns = {}
    mock_result_set.to_pandas_df.return_value = pd.DataFrame([(1,)], columns=["a"])
    mocker.patch("superset.result_set.SupersetResultSet", return_value=mock_result_set)
    return executed


@pytest.mark.parametrize("mutate_after_split", [False, True])
def test_execute_mutator_fires_for_multi_statement(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mutate_after_split: bool,
) -> None:
    """
    `Database.execute` must apply `SQL_QUERY_MUTATOR` like SQL Lab does.

    With the default `MUTATE_AFTER_SPLIT=False` the mutator runs once on the
    whole un-split script; with `True` it runs on each statement. The sync
    executor used to split the script itself and pass `is_split=True`
    unconditionally, so under the default config the mutator never fired.
    """
    executed = _mock_execution_capturing_sql(mocker, database)
    mutator_calls: list[str] = []

    def mutator(sql: str, **kwargs: Any) -> str:
        mutator_calls.append(sql)
        return f"/* mutated */ {sql}"

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": mutator,
            "MUTATE_AFTER_SPLIT": mutate_after_split,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT 1 AS a; SELECT 2 AS a")

    assert result.status == QueryStatus.SUCCESS
    assert len(executed) == 2
    assert "/* mutated */" in executed[0]
    if mutate_after_split:
        assert len(mutator_calls) == 2
        assert "/* mutated */" in executed[1]
    else:
        assert len(mutator_calls) == 1


@pytest.mark.parametrize("mutate_after_split", [False, True])
def test_execute_as_one_engine_runs_single_block(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mutate_after_split: bool,
) -> None:
    """
    Engines with `run_multiple_statements_as_one` (BigQuery, Kusto,
    Datastore) must receive one joined block from `Database.execute`, with
    the mutator applied per `MUTATE_AFTER_SPLIT`, exactly as in SQL Lab.
    """
    executed = _mock_execution_capturing_sql(mocker, database)
    mocker.patch.object(database.db_engine_spec, "run_multiple_statements_as_one", True)
    mutator_calls: list[str] = []

    def mutator(sql: str, **kwargs: Any) -> str:
        mutator_calls.append(sql)
        return f"/* mutated */ {sql}"

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": mutator,
            "MUTATE_AFTER_SPLIT": mutate_after_split,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT 1 AS a; SELECT 2 AS a")

    assert result.status == QueryStatus.SUCCESS
    # One joined block, not one execute per statement.
    assert len(executed) == 1
    assert "SELECT" in executed[0]
    assert executed[0].count("SELECT") == 2
    assert "/* mutated */" in executed[0]
    if mutate_after_split:
        # Each statement mutated before joining.
        assert len(mutator_calls) == 2
        assert executed[0].count("/* mutated */") == 2
    else:
        assert len(mutator_calls) == 1
    # A single block produces a single result for the whole script.
    assert len(result.statements) == 1
    assert result.statements[0].executed_sql == executed[0]


def test_execute_mutator_prepending_statement(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """
    A mutator that prepends a statement (the documented `SET ROLE` use case
    under `MUTATE_AFTER_SPLIT=False`) changes the statement count; execution
    must still succeed and report one result per executed block.
    """
    executed = _mock_execution_capturing_sql(mocker, database)
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": lambda sql, **kwargs: f"SELECT 0 AS a; {sql}",
            "MUTATE_AFTER_SPLIT": False,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT 1 AS a; SELECT 2 AS a")

    assert result.status == QueryStatus.SUCCESS
    assert len(executed) == 3
    assert "0 AS a" in executed[0]
    assert len(result.statements) == 3
    # The prepended statement is labelled with its own SQL; the user's
    # statements keep their submitted labels (no shift by one).
    labels = [" ".join(stmt.original_sql.split()) for stmt in result.statements]
    assert labels == ["SELECT 0 AS a", "SELECT 1 AS a", "SELECT 2 AS a"]


def test_execute_cached_result_records_mutated_sql(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """
    A cache hit records the run in query history; the recorded
    `executed_sql` must carry the mutator output under the default
    `MUTATE_AFTER_SPLIT=False` config, like a real execution would.
    """
    from superset_core.queries.types import QueryResult, StatementResult

    from superset.sql.execution.executor import SQLExecutor

    cached_result = QueryResult(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="SELECT 1 AS a",
                executed_sql="SELECT 1 AS a",
                data=pd.DataFrame({"a": [1]}),
                row_count=1,
                execution_time_ms=0,
            )
        ],
        is_cached=True,
    )
    mocker.patch.object(SQLExecutor, "_get_from_cache", return_value=cached_result)
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": lambda sql, **kwargs: f"/* mutated */ {sql}",
            "MUTATE_AFTER_SPLIT": False,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT 1 AS a")

    assert result.status == QueryStatus.SUCCESS
    assert result.is_cached is True
    recorded = [
        call.args[0]
        for call in mock_db_session.add.call_args_list
        if getattr(call.args[0], "executed_sql", None)
    ]
    assert recorded, "expected the cached run to be recorded in query history"
    assert "/* mutated */" in recorded[-1].executed_sql


# =============================================================================
# Progress Tracking Tests
# =============================================================================


def test_execute_multi_statement_updates_query_progress(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test that multi-statement execution updates Query.progress."""
    from sqlalchemy import inspect

    from superset.models.sql_lab import Query as QueryModel
    from superset.result_set import SupersetResultSet
    from superset.sql.execution.executor import SQLExecutor

    # Mock raw connection for multi-statement execution
    mock_cursor = MagicMock()
    mock_cursor.description = [("id",), ("name",)]
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_conn.__enter__ = MagicMock(return_value=mock_conn)
    mock_conn.__exit__ = MagicMock(return_value=False)

    mocker.patch.object(database, "get_raw_connection", return_value=mock_conn)
    mocker.patch.object(
        database,
        "mutate_sql_based_on_config",
        side_effect=lambda sql, **kw: sql,
    )
    mocker.patch.object(database.db_engine_spec, "execute")
    mocker.patch.object(
        database.db_engine_spec, "fetch_data", return_value=[("1", "Alice")]
    )

    mock_result_set = MagicMock(spec=SupersetResultSet)
    mock_result_set.truncated = False
    mock_result_set.to_pandas_df.return_value = pd.DataFrame(
        {"id": ["1"], "name": ["Alice"]}
    )
    mocker.patch("superset.result_set.SupersetResultSet", return_value=mock_result_set)

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    # Track progress updates on the Query model
    mock_query = MagicMock(spec=QueryModel)
    mock_query.limit = None
    mock_query.id = 123
    # Replace only the tracking record, not the mapped schema-resolution probe.
    create_record = mocker.patch.object(
        SQLExecutor, "_create_query_record", return_value=mock_query
    )
    resolve_schema = mocker.spy(database, "get_default_schema_for_query")

    # Execute multiple statements
    result = database.execute("SELECT 1; SELECT 2;")

    assert result.status == QueryStatus.SUCCESS
    create_record.assert_called_once()
    resolve_schema.assert_called_once()
    probe = resolve_schema.call_args.args[0]
    assert isinstance(probe, QueryModel)
    assert inspect(probe).transient
    assert probe.database is database
    assert result.query_id == mock_query.id
    # Query.progress should have been updated
    assert mock_query.progress == 100  # Final progress after completion
    # set_extra_json_key should have been called for progress messages
    assert mock_query.set_extra_json_key.call_count >= 2


# =============================================================================
# Query Logging Tests
# =============================================================================


def test_execute_calls_query_logger(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that QUERY_LOGGER is called when configured."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    log_calls: list[tuple[str, str, str | None]] = []

    def mock_logger(db, sql, schema, module, security_manager, context) -> None:  # noqa: ARG001
        log_calls.append((db.database_name, sql, schema))

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": mock_logger,
        },
    )

    result = database.execute(
        "SELECT * FROM users", options=QueryOptions(schema="public")
    )

    assert result.status == QueryStatus.SUCCESS
    assert len(log_calls) == 1
    assert log_calls[0][0] == "test_db"
    # SQL may be formatted/prettified, so check for key parts
    logged_sql = log_calls[0][1]
    assert "SELECT" in logged_sql
    assert "FROM users" in logged_sql
    assert log_calls[0][2] == "public"


def test_execute_no_query_logger_configured(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that execution works when QUERY_LOGGER is not configured."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    # Should not raise any errors
    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS


# =============================================================================
# Dry Run Tests
# =============================================================================


def test_execute_dry_run_returns_transformed_sql(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test dry run returns transformed SQL without execution."""
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(
        current_app.config,
        {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30, "SQL_MAX_ROW": 100},
    )

    # Mock _apply_rls_to_script to verify it's called even in dry run
    mock_apply_rls = mocker.patch.object(SQLExecutor, "_apply_rls_to_script")

    # get_raw_connection should NOT be called in dry run
    get_conn_mock = mocker.patch.object(database, "get_raw_connection")

    options = QueryOptions(dry_run=True, limit=50)
    result = database.execute("SELECT * FROM users", options=options)

    assert result.status == QueryStatus.SUCCESS
    assert len(result.statements) > 0  # Transformed SQL returned in statements
    assert result.statements[0].original_sql is not None  # Has original SQL
    assert result.statements[0].executed_sql is not None  # Has transformed SQL
    assert result.statements[0].data is None  # No data in dry run
    assert result.query_id is None  # No Query model created
    mock_apply_rls.assert_called()  # RLS still applied
    get_conn_mock.assert_not_called()  # No execution


def test_execute_async_dry_run_returns_transformed_sql(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test async dry run returns transformed SQL without Celery submission."""
    mocker.patch.dict(
        current_app.config,
        {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30},
    )

    # Mock Celery task - should NOT be called
    mock_celery_task = mocker.patch(
        "superset.sql.execution.celery_task.execute_sql_task"
    )

    options = QueryOptions(dry_run=True)
    result = database.execute_async("SELECT * FROM users", options=options)

    assert result.status == QueryStatus.SUCCESS
    assert result.query_id is None  # None for cached/dry-run results
    mock_celery_task.delay.assert_not_called()

    # Handle should return the dry run result
    status = result.get_status()
    assert status == QueryStatus.SUCCESS


def test_execute_async_cached_result_returns_immediately(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test async execution with cached result returns immediately."""
    from superset.sql.execution.executor import SQLExecutor

    cached_df = pd.DataFrame({"id": [1, 2]})
    cached_result = MagicMock()
    cached_result.status = QueryStatus.SUCCESS
    cached_result.data = cached_df
    cached_result.is_cached = True

    mocker.patch.dict(
        current_app.config,
        {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30},
    )
    mocker.patch.object(SQLExecutor, "_get_from_cache", return_value=cached_result)

    # Mock Celery task - should NOT be called
    mock_celery_task = mocker.patch(
        "superset.sql.execution.celery_task.execute_sql_task"
    )

    result = database.execute_async("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS
    assert result.query_id is None
    mock_celery_task.delay.assert_not_called()


# =============================================================================
# Empty Statement Tests
# =============================================================================


def test_execute_empty_sql(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test execution with empty SQL."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[], column_names=[])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    # Mock _create_query_record
    mock_query = MagicMock()
    mock_query.id = 123
    mocker.patch.object(SQLExecutor, "_create_query_record", return_value=mock_query)

    result = database.execute("")

    assert result.status == QueryStatus.SUCCESS
    assert sum(s.row_count for s in result.statements) == 0


def test_execute_sql_with_cursor_empty_statements(app_context: None) -> None:
    """Test execute_sql_with_cursor with empty statement list."""
    from superset.sql.execution.executor import execute_sql_with_cursor

    mock_database = MagicMock()
    mock_cursor = MagicMock()
    mock_query = MagicMock()

    result = execute_sql_with_cursor(
        database=mock_database,
        cursor=mock_cursor,
        statements=[],
        query=mock_query,
    )

    assert result == []  # Returns empty list for empty statements


@pytest.mark.parametrize("mutated_output", ["   \n", "-- governance comment\n"])
def test_execute_sql_with_cursor_empty_after_mutation(
    app_context: None,
    mutated_output: str,
) -> None:
    """A mutator that strips a statement to nothing executable (whitespace or
    comments only) raises a clean error."""
    from superset.errors import SupersetErrorType
    from superset.exceptions import SupersetErrorException
    from superset.sql.execution.executor import execute_sql_with_cursor

    mock_database = MagicMock()
    mock_database.db_engine_spec.engine = "postgresql"
    mock_database.mutate_sql_based_on_config = lambda sql, **kw: mutated_output

    mock_cursor = MagicMock()
    mock_query = MagicMock()

    with pytest.raises(SupersetErrorException) as excinfo:
        execute_sql_with_cursor(
            database=mock_database,
            cursor=mock_cursor,
            statements=["SELECT 1"],
            query=mock_query,
        )

    assert excinfo.value.error.error_type == SupersetErrorType.INVALID_SQL_ERROR
    mock_database.db_engine_spec.execute.assert_not_called()


def test_execute_sql_with_cursor_stopped_mid_execution(
    mocker: MockerFixture, app_context: None
) -> None:
    """Test execute_sql_with_cursor when query is stopped mid-execution."""
    from superset.sql.execution.executor import execute_sql_with_cursor

    mock_database = MagicMock()
    mock_database.mutate_sql_based_on_config = lambda sql, **kw: sql
    mock_database.db_engine_spec.execute = MagicMock()
    mock_database.db_engine_spec.fetch_data = MagicMock(return_value=[])

    mock_cursor = MagicMock()
    mock_cursor.description = [("id",)]
    mock_cursor.fetchall = MagicMock()

    mock_query = MagicMock()
    mock_query.limit = None
    mock_query.schema = "public"
    mock_query.progress = 0
    mock_query.set_extra_json_key = MagicMock()

    mocker.patch("superset.sql.execution.executor.db.session")

    # Check stopped function returns True after first statement
    call_count = {"count": 0}

    def check_stopped():
        call_count["count"] += 1
        return call_count["count"] > 1

    result = execute_sql_with_cursor(
        database=mock_database,
        cursor=mock_cursor,
        statements=["SELECT 1", "SELECT 2", "SELECT 3"],
        query=mock_query,
        check_stopped_fn=check_stopped,
    )

    # Returns results collected before stopped (first statement completed)
    assert len(result) == 1  # Only first statement completed before stop


def test_execute_sql_with_cursor_custom_execute_fn(
    mocker: MockerFixture, app_context: None
) -> None:
    """Test execute_sql_with_cursor with custom execute function."""
    from superset.sql.execution.executor import execute_sql_with_cursor

    mock_database = MagicMock()
    mock_database.mutate_sql_based_on_config = lambda sql, **kw: sql
    mock_database.db_engine_spec = MagicMock()

    mock_cursor = MagicMock()
    mock_cursor.description = [("count",)]
    mock_cursor.fetchall = MagicMock()

    mock_query = MagicMock()
    mock_query.limit = None
    mock_query.schema = "public"
    mock_query.progress = 0
    mock_query.set_extra_json_key = MagicMock()

    mocker.patch("superset.sql.execution.executor.db.session")
    mock_database.db_engine_spec.fetch_data = MagicMock(return_value=[(100,)])

    custom_execute_calls = []

    def custom_execute(cursor, sql):
        custom_execute_calls.append(sql)

    result = execute_sql_with_cursor(
        database=mock_database,
        cursor=mock_cursor,
        statements=["SELECT COUNT(*) FROM users"],
        query=mock_query,
        execute_fn=custom_execute,
    )

    assert len(custom_execute_calls) == 1
    assert result is not None


# =============================================================================
# Limit Application Tests
# =============================================================================


def test_execute_applies_limit(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that limit is applied to SELECT queries."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    # Mock _apply_limit_to_script
    apply_limit_mock = mocker.patch.object(SQLExecutor, "_apply_limit_to_script")

    options = QueryOptions(limit=50)
    result = database.execute("SELECT * FROM users", options=options)

    assert result.status == QueryStatus.SUCCESS
    # Verify limit was applied
    assert apply_limit_mock.called


def test_execute_respects_sql_max_row(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that SQL_MAX_ROW config limits the effective limit."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": 100,
            "QUERY_LOGGER": None,
        },
    )

    apply_limit_mock = mocker.patch.object(SQLExecutor, "_apply_limit_to_script")

    # Request 1000 but should be capped at 100
    options = QueryOptions(limit=1000)
    result = database.execute("SELECT * FROM users", options=options)

    assert result.status == QueryStatus.SUCCESS
    # Verify limit was applied
    assert apply_limit_mock.called


def test_execute_no_limit_for_dml(
    mocker: MockerFixture, database_with_dml: Database, app_context: None
) -> None:
    """Test that limit is not applied to DML queries."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database_with_dml, return_data=[], column_names=[])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": 100,
            "QUERY_LOGGER": None,
        },
    )

    apply_limit_mock = mocker.patch.object(SQLExecutor, "_apply_limit_to_script")

    options = QueryOptions(limit=50)
    database_with_dml.execute("INSERT INTO users VALUES (1)", options=options)

    # Should not apply limit to DML
    apply_limit_mock.assert_not_called()


@pytest.mark.parametrize(
    "sql,limit,sql_max_row,expected",
    [
        ("SELECT 1 LIMIT 5", 10, None, "SELECT 1 LIMIT 5"),
        ("SELECT 1 LIMIT 10", 5, None, "SELECT 1 LIMIT 5"),
        ("SELECT 1 LIMIT 5", 5, None, "SELECT 1 LIMIT 5"),
        ("SELECT 1 LIMIT 5", None, None, "SELECT 1 LIMIT 5"),
        ("SELECT 1", 5, None, "SELECT 1 LIMIT 5"),
        ("SELECT 1", None, None, "SELECT 1"),
        ("SELECT 1 LIMIT 0", 10, None, "SELECT 1 LIMIT 0"),
        ("SELECT 1 LIMIT 10 OFFSET 2", 5, None, "SELECT 1 LIMIT 5 OFFSET 2"),
        ("SELECT 1 LIMIT 5 OFFSET 2", 10, None, "SELECT 1 LIMIT 5 OFFSET 2"),
        (
            "WITH c AS (SELECT 1 LIMIT 2) SELECT * FROM c LIMIT 10",
            5,
            None,
            "WITH c AS (SELECT 1 LIMIT 2) SELECT * FROM c LIMIT 5",
        ),
        (
            "SELECT * FROM (SELECT 1 LIMIT 2) AS s LIMIT 10",
            5,
            None,
            "SELECT * FROM (SELECT 1 LIMIT 2) AS s LIMIT 5",
        ),
        (
            "SELECT * FROM (SELECT 1 LIMIT 2) AS s",
            5,
            None,
            "SELECT * FROM (SELECT 1 LIMIT 2) AS s LIMIT 5",
        ),
        (
            "SELECT 1 LIMIT 20; SELECT 2 LIMIT 10",
            5,
            None,
            "SELECT 1 LIMIT 20; SELECT 2 LIMIT 5",
        ),
        ("SELECT 1 LIMIT 10", 20, 3, "SELECT 1 LIMIT 3"),
        ("SELECT 1 LIMIT 2", 20, 3, "SELECT 1 LIMIT 2"),
        ("SELECT 1", 20, 3, "SELECT 1 LIMIT 3"),
        ("SELECT 1 LIMIT 10", None, 3, "SELECT 1 LIMIT 10"),
    ],
)
def test_apply_limit_to_script_caps_outer_limit(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    sql: str,
    limit: int | None,
    sql_max_row: int | None,
    expected: str,
) -> None:
    """Cap only the last outer limit, preserving omitted limits and SQL structure."""
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": sql_max_row})
    engine = database.db_engine_spec.engine
    script = SQLScript(sql, engine)
    SQLExecutor(database)._apply_limit_to_script(script, QueryOptions(limit=limit))
    assert script.format() == SQLScript(expected, engine).format()


@pytest.mark.parametrize(
    "sql,limit,expected",
    [
        ("SELECT 1 LIMIT 5", 10, "SELECT 1 LIMIT 5"),
        ("SELECT 1 LIMIT 5", 5, "SELECT 1 LIMIT 5"),
        ("SELECT 1 LIMIT 0", 10, "SELECT 1 LIMIT 0"),
        ("SELECT 1 LIMIT 10", 5, "SELECT * FROM (SELECT 1 LIMIT 10) LIMIT 5"),
        ("SELECT 1", 5, "SELECT * FROM (SELECT 1) LIMIT 5"),
        ("SELECT 1 LIMIT 5", None, "SELECT 1 LIMIT 5"),
        ("SELECT 1 LIMIT 0", None, "SELECT 1 LIMIT 0"),
    ],
)
def test_apply_limit_to_script_wrap_sql(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    sql: str,
    limit: int | None,
    expected: str,
) -> None:
    """WRAP_SQL must cap explicit limits and preserve omitted limits."""
    from superset.sql.execution.executor import SQLExecutor
    from superset.sql.parse import LimitMethod

    # Exercise the wrapping strategy independently of dialect-specific parsers.
    mocker.patch.object(database.db_engine_spec, "limit_method", LimitMethod.WRAP_SQL)
    mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": None})
    assert database.db_engine_spec.limit_method == LimitMethod.WRAP_SQL
    engine = database.db_engine_spec.engine
    script = SQLScript(sql, engine)
    SQLExecutor(database)._apply_limit_to_script(script, QueryOptions(limit=limit))
    assert script.format() == SQLScript(expected, engine).format()


@pytest.mark.parametrize("run_async", [False, True])
@pytest.mark.parametrize("sql_limit,request_limit", [(5, 10), (10, 5), (5, None)])
def test_execute_dry_run_caps_limit(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    run_async: bool,
    sql_limit: int,
    request_limit: int | None,
) -> None:
    """Sync and async dry runs expose capped SQL without executing a query."""
    mocker.patch.dict(
        current_app.config, {"SQL_MAX_ROW": None, "SQL_QUERY_MUTATOR": None}
    )
    connection = mocker.patch.object(database, "get_raw_connection")
    sql = f"SELECT 1 LIMIT {sql_limit}"
    options = QueryOptions(limit=request_limit, dry_run=True)
    result = (
        database.execute_async(sql, options).get_result()
        if run_async
        else database.execute(sql, options)
    )
    assert result.status == QueryStatus.SUCCESS
    assert (
        result.statements[0].executed_sql
        == SQLScript("SELECT 1 LIMIT 5", "sqlite").format()
    )
    assert result.statements[0].original_sql == SQLScript(sql, "sqlite").format()
    connection.assert_not_called()


@pytest.mark.parametrize(
    "sql_limit,request_limit,expected_rows",
    [
        (5, 10, 5),
        (10, 5, 5),
        (5, 5, 5),
        (5, None, 5),
        (3, None, 3),
        (7, 2, 2),
        (None, 5, 5),
        (0, 10, 0),
    ],
)
def test_execute_limit_caps_returned_rows(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    sql_limit: int | None,
    request_limit: int | None,
    expected_rows: int,
) -> None:
    """Execute against in-memory SQLite to verify actual rows, not mocked results."""
    mocker.patch.dict(
        current_app.config,
        {"SQL_MAX_ROW": None, "SQL_QUERY_MUTATOR": None, "QUERY_LOGGER": None},
    )
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE numbers (n INTEGER)")
        connection.executemany(
            "INSERT INTO numbers VALUES (?)", [(n,) for n in range(20)]
        )
        mocker.patch.object(database, "get_raw_connection", return_value=connection)
        sql = "SELECT n FROM numbers ORDER BY n"
        if sql_limit is not None:
            sql += f" LIMIT {sql_limit}"
        result = database.execute(sql, QueryOptions(limit=request_limit))
    assert result.status == QueryStatus.SUCCESS
    statement = result.statements[0]
    assert statement.row_count == expected_rows
    assert statement.data is not None
    assert len(statement.data) == expected_rows
    assert (
        SQLScript(statement.executed_sql, "sqlite").statements[0].get_limit_value()
        == expected_rows
    )


@pytest.mark.parametrize("engine", ["postgresql", "duckdb"])
@pytest.mark.parametrize(
    "sql,request_limit,expected_rows,inner_limit",
    [
        ("SELECT * FROM generate_series(1,20) LIMIT 4", 10, 4, None),
        ("SELECT * FROM generate_series(1,20) LIMIT 0", 10, 0, None),
        (
            "SELECT * FROM (SELECT * FROM generate_series(1,20) LIMIT 7) AS s LIMIT 4",
            10,
            4,
            7,
        ),
        (
            "SELECT * FROM (SELECT * FROM generate_series(1,20) LIMIT 7) AS s",
            2,
            2,
            7,
        ),
    ],
)
def test_apply_limit_generate_series_returned_rows(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    engine: str,
    sql: str,
    request_limit: int,
    expected_rows: int,
    inner_limit: int | None,
) -> None:
    """Run capped SELECTs locally, preserving outer and nested limit semantics."""
    import duckdb

    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": None})
    script = SQLScript(sql, engine)
    SQLExecutor(database)._apply_limit_to_script(
        script, QueryOptions(limit=request_limit)
    )
    executed_sql = script.format()
    assert script.statements[0].get_limit_value() == expected_rows
    if inner_limit is not None:
        assert f"LIMIT {inner_limit} )" in " ".join(executed_sql.split())
    # DuckDB executes the PostgreSQL-compatible series without an external server.
    with closing(duckdb.connect(":memory:")) as connection:
        assert len(connection.execute(executed_sql).fetchall()) == expected_rows


@pytest.mark.parametrize(
    "engine,sql,expected",
    [
        (
            "postgresql",
            "SELECT * FROM t FETCH FIRST 5 ROWS ONLY",
            "SELECT * FROM t FETCH FIRST 5 ROWS ONLY",
        ),
        (
            "postgresql",
            "SELECT * FROM t FETCH FIRST ROW ONLY",
            "SELECT * FROM t FETCH FIRST ROW ONLY",
        ),
        ("sqlite", "SELECT * FROM t LIMIT (5)", "SELECT * FROM t LIMIT (5)"),
        (
            "sqlite",
            "SELECT * FROM t LIMIT (2 + 3)",
            "SELECT * FROM (SELECT * FROM t LIMIT (2 + 3)) "
            "AS __superset_limit LIMIT 10",
        ),
        (
            "mssql",
            "SELECT TOP 5 PERCENT * FROM t",
            "SELECT TOP 5 PERCENT * FROM t",
        ),
        (
            "mssql",
            "SELECT TOP 5 WITH TIES * FROM t ORDER BY n",
            "SELECT TOP 5 WITH TIES * FROM t ORDER BY n",
        ),
        (
            "postgresql",
            "SELECT * FROM t ORDER BY n FETCH FIRST 5 ROWS WITH TIES",
            "SELECT * FROM (SELECT * FROM t ORDER BY n FETCH FIRST 5 ROWS WITH TIES) "
            "AS __superset_limit LIMIT 10",
        ),
        (
            "mssql",
            "WITH t AS (SELECT 1 AS n) SELECT TOP 5 PERCENT * FROM t",
            "WITH t AS (SELECT 1 AS n) SELECT TOP 5 PERCENT * FROM t",
        ),
    ],
)
@pytest.mark.parametrize("request_limit", [10, 100])
def test_apply_limit_preserves_nonliteral_and_modified_limits(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    engine: str,
    sql: str,
    expected: str,
    request_limit: int,
) -> None:
    """Preserve SQL row restrictions while enforcing request and server caps."""
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": 10})
    script = SQLScript(sql, engine)
    SQLExecutor(database)._apply_limit_to_script(
        script, QueryOptions(limit=request_limit)
    )
    assert script.format() == SQLScript(expected, engine).format()


@pytest.mark.parametrize("modifier", ["PERCENT", "WITH TIES"])
@pytest.mark.parametrize(
    "projection,source,order_by",
    [
        ("1 AS n, 2 AS n", "", "1"),
        ("COUNT(*)", "FROM t", "COUNT(*)"),
        ("a.id, b.id", "FROM a JOIN b ON a.id = b.id", "a.id"),
        ("*", "FROM a JOIN b ON a.id = b.id", "a.id"),
        ("1 AS n, 2 AS N", "", "1"),
    ],
)
def test_apply_limit_preserves_unsafe_tsql_projections(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    modifier: str,
    projection: str,
    source: str,
    order_by: str,
) -> None:
    """Do not introduce invalid derived tables for unnamed or duplicate columns."""
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": 10})
    sql = f"SELECT TOP 50 {modifier} {projection} {source} ORDER BY {order_by}"
    script = SQLScript(sql, "mssql")
    original = script.format()

    SQLExecutor(database)._apply_limit_to_script(script, QueryOptions(limit=10))

    assert script.format() == original
    assert script.statements[0].get_limit_value() is None


@pytest.mark.parametrize(
    "request_limit,server_limit,expected_rows",
    [
        (10, None, 10),
        (10, 5, 5),
        (5, 10, 5),
        (20, None, 20),
        (30, None, 20),
        (None, 5, 20),
        (0, None, 0),
    ],
)
def test_execute_caps_rows_without_sql_rewrite(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    request_limit: int | None,
    server_limit: int | None,
    expected_rows: int,
) -> None:
    """The shared result path caps the last statement even without a SQL cap."""
    mocker.patch.dict(
        current_app.config,
        {"SQL_MAX_ROW": server_limit, "SQL_QUERY_MUTATOR": None, "QUERY_LOGGER": None},
    )
    # SQLite supplies real cursor results without requiring a SQL Server service.
    mocker.patch("superset.sql.execution.executor.SQLExecutor._apply_limit_to_script")
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE numbers (n INTEGER)")
        connection.executemany(
            "INSERT INTO numbers VALUES (?)", [(n,) for n in range(20)]
        )
        mocker.patch.object(database, "get_raw_connection", return_value=connection)
        result = database.execute(
            "SELECT n FROM numbers; SELECT n FROM numbers",
            QueryOptions(limit=request_limit),
        )

    assert result.status == QueryStatus.SUCCESS
    assert result.statements[0].row_count == 20
    assert result.statements[-1].row_count == expected_rows
    assert result.statements[0].truncated is False
    assert result.statements[-1].truncated is (expected_rows < 20)
    assert result.statements[-1].data is not None
    assert len(result.statements[-1].data) == expected_rows


@pytest.mark.parametrize("limit_method", list(LimitMethod))
@pytest.mark.parametrize("engine", ["base", "mssql", "bigquery"])
@pytest.mark.parametrize(
    "request_limit,server_limit,expected_limit",
    [(10, None, 10), (10, 5, 5), (5, 10, 5), (0, 10, 0)],
)
def test_execute_bounds_cursor_fetches(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
    engine: str,
    limit_method: LimitMethod,
    request_limit: int,
    server_limit: int | None,
    expected_limit: int,
) -> None:
    """Cap cursor reads, not just results, while retaining engine processing."""
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.db_engine_specs.mssql import MssqlEngineSpec
    from superset.sql.execution.executor import execute_sql_with_cursor

    spec = {
        "base": BaseEngineSpec,
        "mssql": MssqlEngineSpec,
        "bigquery": BigQueryEngineSpec,
    }[engine]
    mocker.patch.object(spec, "limit_method", limit_method)
    mock_database.db_engine_spec = spec
    mock_query.limit = request_limit
    mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": server_limit})
    rows = [(n,) for n in range(100)]
    cursor = create_mock_cursor(["n"], rows)
    remaining = iter(rows)
    cursor.fetchmany.side_effect = lambda size: list(islice(remaining, size))
    mocker.patch("superset.db_engine_specs.bigquery._BQ_INITIAL_SAMPLE_ROWS", 2)
    result_set = mocker.patch("superset.result_set.SupersetResultSet")
    convert = mocker.spy(MssqlEngineSpec, "pyodbc_rows_to_tuples")

    execute_sql_with_cursor(
        database=mock_database,
        cursor=cursor,
        statements=["SELECT TOP 50 PERCENT n FROM t"],
        query=mock_query,
        execute_fn=MagicMock(),
    )

    cursor.fetchall.assert_not_called()
    assert (
        sum(call.args[0] for call in cursor.fetchmany.call_args_list)
        <= expected_limit + 1
    )
    assert result_set.call_args.args[0] == rows[:expected_limit]
    if engine == "mssql":
        assert convert.call_args_list == [
            mocker.call(rows[:expected_limit]),
            mocker.call(rows[expected_limit : expected_limit + 1]),
        ]


def test_limited_cursor_writes_driver_state_to_the_real_cursor() -> None:
    """
    State an engine spec sets, such as a closed flag, reaches the real cursor.

    The executor closes the real cursor, so a flag left on the wrapper would
    be invisible to the driver.
    """
    from superset.sql.execution.executor import _LimitedCursor

    cursor = create_mock_cursor(["n"], [(n,) for n in range(3)])
    cursor.fetchmany.return_value = [(0,)]
    limited = _LimitedCursor(cursor, 3)
    probe = _LimitedCursor(limited, 1)

    probe._closed = True

    assert cursor._closed is True
    assert "_closed" not in vars(limited)
    assert "_closed" not in vars(probe)
    assert probe.fetchall() == [(0,)]


@pytest.mark.parametrize("first_read", ["fetchmany", "fetchone", "iterate"])
def test_limited_cursor_shares_read_budget(first_read: str) -> None:
    """All cursor read methods share a budget; metadata stays on the driver."""
    from superset.sql.execution.executor import _LimitedCursor

    cursor = create_mock_cursor(["n"], [(n,) for n in range(100)])
    cursor.arraysize = 7
    cursor.fetchmany.side_effect = [[(1,)], [(2,), (3,)]]
    limited = _LimitedCursor(cursor, 3)
    assert limited.description is cursor.description
    limited.arraysize = 1
    assert cursor.arraysize == limited.arraysize == 1

    if first_read == "fetchmany":
        assert limited.fetchmany() == [(1,)]
    elif first_read == "fetchone":
        assert limited.fetchone() == (1,)
    else:
        assert next(iter(limited)) == (1,)
    assert limited.fetchall() == [(2,), (3,)]
    assert limited.fetchmany(100) == []
    assert limited.fetchall() == []
    assert limited.fetchone() is None
    assert list(limited) == []
    assert [call.args[0] for call in cursor.fetchmany.call_args_list] == [1, 2]
    cursor.fetchall.assert_not_called()


@pytest.mark.parametrize("retry_method", ["fetchall", "fetchmany"])
@pytest.mark.parametrize("failed_size", [3, 100])
def test_limited_cursor_error_fallback_stays_bounded(
    retry_method: str, failed_size: int
) -> None:
    """Failed reads preserve the budget for a bounded fallback or retry."""
    from superset.sql.execution.executor import _LimitedCursor

    cursor = create_mock_cursor(["n"])
    cursor.fetchmany.side_effect = [
        RuntimeError("fetch failed"),
        [(1,), (2,)],
        [(3,), (4,), (5,)],
    ]
    limited = _LimitedCursor(cursor, 5)
    with pytest.raises(RuntimeError, match="fetch failed"):
        limited.fetchmany(failed_size)
    if retry_method == "fetchall":
        # A short batch does not end the read while budget remains.
        assert limited.fetchall() == [(1,), (2,), (3,), (4,), (5,)]
    else:
        assert limited.fetchmany(100) == [(1,), (2,)]
        assert limited.fetchall() == [(3,), (4,), (5,)]
    assert limited.fetchall() == []
    assert limited.fetchmany(100) == []
    assert [call.args[0] for call in cursor.fetchmany.call_args_list] == [
        min(failed_size, 5),
        5,
        3,
    ]
    cursor.fetchall.assert_not_called()


def test_limited_cursor_fetchall_reads_through_short_batches() -> None:
    """A driver returning short batches cannot make a capped result look complete."""
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.sql.execution.executor import _LimitedCursor

    available = [(n,) for n in range(10)]
    cursor = create_mock_cursor(["n"])

    def short_batches(size: int) -> list[tuple[int]]:
        """Serve at most two rows per call, as PEP 249 allows."""
        batch = available[:2][:size]
        del available[: len(batch)]
        return batch

    cursor.fetchmany.side_effect = short_batches
    limited = _LimitedCursor(cursor, 5)

    assert BaseEngineSpec.fetch_data(limited) == [(n,) for n in range(5)]
    assert limited.check_truncated(BaseEngineSpec) is True
    assert [call.args[0] for call in cursor.fetchmany.call_args_list] == [
        5,
        3,
        1,
        1,
    ]
    cursor.fetchall.assert_not_called()


def test_limited_cursor_bigquery_error_fallback() -> None:
    """BigQuery's parent fetch fallback retains the budget after a driver error."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.sql.execution.executor import _LimitedCursor

    cursor = create_mock_cursor(["n"])
    rows = [(1,), (2,), (3,)]
    cursor.fetchmany.side_effect = [RuntimeError("fetch failed"), rows]
    limited = _LimitedCursor(cursor, 3)

    assert BigQueryEngineSpec.fetch_data(limited) == rows
    assert limited.fetchall() == []
    assert [call.args[0] for call in cursor.fetchmany.call_args_list] == [3, 3]
    cursor.fetchall.assert_not_called()


def test_limited_cursor_preserves_engine_conversions(mocker: MockerFixture) -> None:
    """Keep base column normalization and SQL Server's native row conversion."""
    from typing import NamedTuple

    from sqlalchemy.types import Integer

    from superset.db_engine_specs.mssql import MssqlEngineSpec
    from superset.sql.execution.executor import _LimitedCursor

    class Row(NamedTuple):
        """Stand in for a native pyodbc row."""

        n: int

    cursor = create_mock_cursor(["n"])
    cursor.fetchmany.return_value = [Row(1), Row(2)]
    rows = MssqlEngineSpec.fetch_data(_LimitedCursor(cursor, 2))
    assert rows == [(1,), (2,)]
    assert all(type(row) is tuple for row in rows)

    mocker.patch.object(MssqlEngineSpec, "get_sqla_column_type", return_value=Integer())
    mocker.patch.object(
        MssqlEngineSpec, "column_type_mutators", {Integer: lambda value: value + 10}
    )
    rows = MssqlEngineSpec.fetch_data(_LimitedCursor(cursor, 2))
    assert rows == [(11,), (12,)]
    cursor.fetchall.assert_not_called()


@pytest.mark.parametrize(
    "sql_limit", ["(5)", "(2 + 3)", "(0)", "(1 - 1)", "(15)", "(10 + 5)"]
)
def test_execute_expression_limit_never_increases_rows(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    sql_limit: str,
) -> None:
    """Verify conservative caps on expressions using actual SQLite results."""
    mocker.patch.dict(
        current_app.config,
        {"SQL_MAX_ROW": 10, "SQL_QUERY_MUTATOR": None, "QUERY_LOGGER": None},
    )
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE numbers (n INTEGER)")
        connection.executemany(
            "INSERT INTO numbers VALUES (?)", [(n,) for n in range(20)]
        )
        mocker.patch.object(database, "get_raw_connection", return_value=connection)
        sql = f"SELECT n FROM numbers ORDER BY n LIMIT {sql_limit}"  # noqa: S608
        original = connection.execute(sql).fetchall()
        result = database.execute(sql, QueryOptions(limit=10))
    assert result.status == QueryStatus.SUCCESS
    assert result.statements[0].row_count == min(len(original), 10)


def test_apply_limit_to_script_respects_sql_max_row(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that _apply_limit_to_script caps limit at SQL_MAX_ROW."""
    from superset.sql.execution.executor import SQLExecutor
    from superset.sql.parse import SQLScript

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_MAX_ROW": 100,
        },
    )

    executor = SQLExecutor(database)

    # Create a script with a statement
    script = SQLScript("SELECT * FROM users", database.db_engine_spec.engine)

    # Mock set_limit_value on the first statement
    set_limit_mock = mocker.patch.object(script.statements[0], "set_limit_value")

    options = QueryOptions(limit=1000)  # Request 1000 but should be capped at 100
    executor._apply_limit_to_script(script, options)

    # Verify limit was capped at SQL_MAX_ROW (100)
    set_limit_mock.assert_called_once_with(100, database.db_engine_spec.limit_method)


def test_apply_limit_to_script_with_empty_statements(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that _apply_limit_to_script handles empty script.statements."""
    from superset.sql.execution.executor import SQLExecutor
    from superset.sql.parse import SQLScript

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_MAX_ROW": 100,
        },
    )

    executor = SQLExecutor(database)

    # Create a script with no statements (empty string)
    script = SQLScript("", database.db_engine_spec.engine)

    options = QueryOptions(limit=50)
    # Should not raise any errors when statements is empty
    executor._apply_limit_to_script(script, options)

    # Verify no error occurred and statements is still empty
    assert script.statements == []


# =============================================================================
# Catalog/Schema Resolution Tests
# =============================================================================


def test_execute_uses_default_catalog_and_schema(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that default catalog and schema are used when not specified."""
    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    get_default_catalog_mock = mocker.patch.object(
        database, "get_default_catalog", return_value="main"
    )
    # Schema is resolved through the query-aware ``get_default_schema_for_query``
    # (so per-query engine gates run), not the static ``get_default_schema``.
    get_default_schema_mock = mocker.patch.object(
        database, "get_default_schema_for_query", return_value="public"
    )
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS
    # Verify default catalog/schema were fetched
    get_default_catalog_mock.assert_called()
    get_default_schema_mock.assert_called()


def test_resolve_query_schema_uses_query_aware_resolution(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """``_resolve_query_schema`` resolves through the query-aware
    ``get_default_schema_for_query`` (which runs per-query engine security gates),
    handing it a transient probe Query that carries the rendered SQL, schema and
    catalog. The SQL is already rendered, so it is read as-is."""
    from superset.models.sql_lab import Query
    from superset.sql.execution.executor import SQLExecutor

    resolve_mock = mocker.patch.object(
        database, "get_default_schema_for_query", return_value="resolved_schema"
    )

    executor = SQLExecutor(database)
    options = QueryOptions(schema="explicit", template_params={"p": 1})

    result = executor._resolve_query_schema("SELECT 1", options, "cat")

    assert result == "resolved_schema"
    probe, template_params = resolve_mock.call_args.args
    assert isinstance(probe, Query)
    assert probe.sql == "SELECT 1"
    assert probe.schema == "explicit"
    assert probe.catalog == "cat"
    assert template_params is None
    assert resolve_mock.call_args.kwargs == {"rendered": True}


def test_resolve_query_schema_omits_blank_schema(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """An unset request schema reaches the probe as ``None`` so the engine spec
    resolves the runtime default instead of matching on an empty string."""
    resolve_mock = mocker.patch.object(
        database, "get_default_schema_for_query", return_value="public"
    )

    from superset.sql.execution.executor import SQLExecutor

    executor = SQLExecutor(database)

    result = executor._resolve_query_schema("SELECT 1", QueryOptions(), None)

    assert result == "public"
    probe = resolve_mock.call_args.args[0]
    assert probe.schema is None
    assert probe.catalog is None


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_prepare_sql_schema_gate_reads_rendered_sql_as_is(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    With ``template_params=None`` the SQL is already rendered and runs as-is,
    so the per-query schema gate reads it as-is too, rather than rendering it
    again into text without the ``SET``.
    """
    from superset.exceptions import SupersetSecurityException
    from superset.sql.execution.executor import SQLExecutor

    database = Database(
        id=1, database_name="pg", sqlalchemy_uri="postgresql://u:p@h/analytics"
    )
    rendered = (
        "SELECT 1; /* {% if 0 %} */ SET search_path TO s; /* {% endif %} */ "
        "SELECT * FROM t"
    )

    with pytest.raises(SupersetSecurityException, match="search path"):
        SQLExecutor(database)._prepare_sql(rendered, QueryOptions(template_params=None))


def test_prepare_sql_runs_schema_gate_with_explicit_schema(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """The per-query schema gate must run even when an explicit schema is
    supplied, so an explicit-schema request cannot smuggle a ``SET search_path``
    past the gate the resolver enforces (parity with the estimate path, which
    resolves unconditionally)."""
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException
    from superset.sql.execution.executor import SQLExecutor

    gate = mocker.patch.object(
        database,
        "get_default_schema_for_query",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="blocked",
                error_type=SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    )
    executor = SQLExecutor(database)

    with pytest.raises(SupersetSecurityException):
        executor._prepare_sql(
            "SET search_path = secret; SELECT 1",
            QueryOptions(schema="explicit"),
        )

    gate.assert_called_once()


# =============================================================================
# Async Query Status and Result Tests
# =============================================================================


def test_async_handle_get_result_query_not_found(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test getting result for non-existent query."""

    # Query not found
    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = None

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    # Try to get result
    query_result = result.get_result()

    assert query_result.status == QueryStatus.FAILED
    assert query_result.error_message is not None
    assert "not found" in query_result.error_message.lower()


def test_async_handle_get_result_pending(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test getting result for pending query."""
    from superset.models.sql_lab import Query

    mock_query = MagicMock(spec=Query)
    mock_query.status = "pending"
    mock_query.error_message = None
    mock_query.executed_sql = "SELECT * FROM users"
    mock_query.results_key = None

    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = mock_query

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    query_result = result.get_result()

    assert query_result.status == QueryStatus.PENDING


def test_async_handle_get_result_with_results_backend(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test getting result from results backend."""
    from superset.models.sql_lab import Query

    mock_query = MagicMock(spec=Query)
    mock_query.status = "success"
    mock_query.error_message = None
    mock_query.executed_sql = "SELECT * FROM users"
    mock_query.results_key = "result_key_123"

    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = mock_query

    # Mock results backend with new multi-statement format
    payload = msgpack.dumps(
        {
            "statements": [
                {
                    "original_sql": "SELECT * FROM users",
                    "executed_sql": "SELECT * FROM users",
                    "data": [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}],
                    "columns": [
                        {"column_name": "id", "name": "id"},
                        {"column_name": "name", "name": "name"},
                    ],
                    "row_count": 2,
                    "execution_time_ms": 10.0,
                    "truncated": True,
                }
            ],
            "total_execution_time_ms": 10.0,
        }
    )
    compressed_payload = b"compressed_data"

    mock_results_backend = MagicMock()
    mock_results_backend.get.return_value = compressed_payload

    mock_results_backend_manager = MagicMock()
    mock_results_backend_manager.results_backend = mock_results_backend

    mocker.patch(
        "superset.results_backend_manager",
        mock_results_backend_manager,
    )
    mocker.patch("superset.utils.core.zlib_decompress", return_value=payload)
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    query_result = result.get_result()

    assert query_result.status == QueryStatus.SUCCESS
    assert len(query_result.statements) > 0
    assert query_result.statements[0].data is not None
    assert sum(s.row_count for s in query_result.statements) == 2
    assert query_result.statements[0].truncated is True


def test_async_handle_get_result_backend_load_error(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test error handling when loading results from backend."""
    from superset.models.sql_lab import Query

    mock_query = MagicMock(spec=Query)
    mock_query.status = "success"
    mock_query.error_message = None
    mock_query.executed_sql = "SELECT * FROM users"
    mock_query.results_key = "result_key_123"

    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = mock_query

    # Mock results backend with error
    mock_results_backend = MagicMock()
    mock_results_backend.get.return_value = b"invalid_data"

    mock_results_backend_manager = MagicMock()
    mock_results_backend_manager.results_backend = mock_results_backend

    mocker.patch(
        "superset.results_backend_manager",
        mock_results_backend_manager,
    )
    mocker.patch(
        "superset.utils.core.zlib_decompress",
        side_effect=Exception("Decompression failed"),
    )
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    query_result = result.get_result()

    assert query_result.status == QueryStatus.FAILED
    assert query_result.error_message is not None
    assert "Error loading results" in query_result.error_message


def test_async_handle_get_result_no_results_key(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test getting result when results_key is missing."""
    from superset.models.sql_lab import Query

    mock_query = MagicMock(spec=Query)
    mock_query.status = "success"
    mock_query.error_message = None
    mock_query.executed_sql = "SELECT * FROM users"
    mock_query.results_key = None  # No results key

    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = mock_query

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    query_result = result.get_result()

    assert query_result.status == QueryStatus.FAILED
    assert query_result.error_message is not None
    assert "Results not available" in query_result.error_message


def test_async_handle_get_status_query_not_found(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test getting status for non-existent query."""
    # Query not found
    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = None

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    # Override the query_id to simulate looking up a non-existent query
    object.__setattr__(result, "query_id", 999999)

    status = result.get_status()

    assert status == QueryStatus.FAILED


# =============================================================================
# Query Cancellation Tests
# =============================================================================


def test_cancel_query_implicit_cancel(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test cancel_query with implicit cancellation."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query = MagicMock()
    mock_query.extra = {}

    mocker.patch.object(
        database.db_engine_spec, "has_implicit_cancel", return_value=True
    )

    result = SQLExecutor._cancel_query(database, mock_query)

    assert result is True


def test_cancel_query_early_cancel_flag(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test cancel_query with early cancel flag set."""
    from superset.constants import QUERY_EARLY_CANCEL_KEY
    from superset.sql.execution.executor import SQLExecutor

    session = mocker.patch("superset.sql.execution.executor.db.session")
    mock_query = MagicMock()
    mock_query.extra = {QUERY_EARLY_CANCEL_KEY: True}

    mocker.patch.object(
        database.db_engine_spec, "has_implicit_cancel", return_value=False
    )
    prepare_cancel_mock = mocker.patch.object(
        database.db_engine_spec, "prepare_cancel_query"
    )

    result = SQLExecutor._cancel_query(database, mock_query)

    assert result is True
    prepare_cancel_mock.assert_called_with(mock_query)
    session.commit.assert_not_called()


@pytest.mark.parametrize("finished_status", ["success", "failed", "timed_out"])
def test_cancel_query_finished_while_preparing(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    finished_status: str,
) -> None:
    """A query that finished while the stop was prepared is not cancelled."""
    from superset.common.db_query_status import QueryStatus
    from superset.constants import QUERY_CANCEL_KEY
    from superset.sql.execution.executor import SQLExecutor

    mock_query = MagicMock()
    mock_query.status = QueryStatus.RUNNING
    mock_query.extra = {QUERY_CANCEL_KEY: "0123456789abcdef:0123456789abcdef"}

    def finish(query: MagicMock) -> None:
        query.status = QueryStatus(finished_status)

    mocker.patch.object(
        database.db_engine_spec, "has_implicit_cancel", return_value=False
    )
    mocker.patch.object(
        database.db_engine_spec, "prepare_cancel_query", side_effect=finish
    )
    cancel_mock = mocker.patch.object(
        database.db_engine_spec, "cancel_query", return_value=True
    )
    get_engine = mocker.patch.object(database, "get_sqla_engine")

    result = SQLExecutor._cancel_query(database, mock_query)

    assert result is False
    cancel_mock.assert_not_called()
    get_engine.assert_not_called()


def test_cancel_query_no_cancel_id(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test cancel_query when no cancel ID is available."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query = MagicMock()
    mock_query.extra = {}

    mocker.patch.object(
        database.db_engine_spec, "has_implicit_cancel", return_value=False
    )
    mocker.patch.object(database.db_engine_spec, "prepare_cancel_query")

    result = SQLExecutor._cancel_query(database, mock_query)

    assert result is False


def test_cancel_query_with_cancel_id(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test cancel_query executes cancellation with cancel ID."""
    from superset.constants import QUERY_CANCEL_KEY
    from superset.sql.execution.executor import SQLExecutor
    from superset.utils.core import QuerySource

    mock_query = MagicMock()
    mock_query.extra = {QUERY_CANCEL_KEY: "cancel_123"}
    mock_query.catalog = "main"
    mock_query.schema = "public"

    mocker.patch.object(
        database.db_engine_spec, "has_implicit_cancel", return_value=False
    )
    mocker.patch.object(database.db_engine_spec, "prepare_cancel_query")
    cancel_query_mock = mocker.patch.object(
        database.db_engine_spec, "cancel_query", return_value=True
    )

    # Mock engine and connection
    mock_cursor = MagicMock()
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
    mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    mock_conn.__enter__ = MagicMock(return_value=mock_conn)
    mock_conn.__exit__ = MagicMock(return_value=False)

    mock_engine = MagicMock()
    mock_engine.raw_connection.return_value.__enter__ = MagicMock(
        return_value=mock_conn
    )
    mock_engine.raw_connection.return_value.__exit__ = MagicMock(return_value=False)
    mock_engine.__enter__ = MagicMock(return_value=mock_engine)
    mock_engine.__exit__ = MagicMock(return_value=False)

    get_sqla_engine_mock = mocker.patch.object(
        database, "get_sqla_engine", return_value=mock_engine
    )

    result = SQLExecutor._cancel_query(database, mock_query)

    assert result is True
    get_sqla_engine_mock.assert_called_with(
        catalog="main", schema="public", source=QuerySource.SQL_LAB
    )
    cancel_query_mock.assert_called_once()


def test_async_handle_cancel_query_not_found(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test cancelling non-existent query."""

    # Query not found
    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = None

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    # Override to simulate non-existent query
    object.__setattr__(result, "query_id", 999999)

    cancelled = result.cancel()

    assert cancelled is False


# =============================================================================
# Cache Timeout Tests
# =============================================================================


def test_execute_uses_database_cache_timeout(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    enabled_data_cache: MagicMock,
) -> None:
    """Test that database cache timeout is used when available."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
            "CACHE_DEFAULT_TIMEOUT": 300,
        },
    )

    database.cache_timeout = 600  # Custom timeout

    # Mock cache operations
    mocker.patch.object(SQLExecutor, "_get_from_cache", return_value=None)
    mock_cache_set = enabled_data_cache.set

    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS
    # Verify cache timeout used
    mock_cache_set.assert_called_once()
    assert mock_cache_set.call_args.kwargs["timeout"] == 600


def test_execute_uses_custom_cache_timeout_option(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    enabled_data_cache: MagicMock,
) -> None:
    """Test that custom cache timeout from options is used."""
    from superset.sql.execution.executor import SQLExecutor

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
            "CACHE_DEFAULT_TIMEOUT": 300,
        },
    )

    # Mock cache operations
    mocker.patch.object(SQLExecutor, "_get_from_cache", return_value=None)
    mock_cache_set = enabled_data_cache.set

    options = QueryOptions(cache=CacheOptions(timeout=1200))
    result = database.execute("SELECT * FROM users", options=options)

    assert result.status == QueryStatus.SUCCESS
    # Verify custom timeout used
    mock_cache_set.assert_called_once()
    assert mock_cache_set.call_args.kwargs["timeout"] == 1200


# =============================================================================
# Celery Submission Error Tests
# =============================================================================


def test_execute_async_celery_submission_error(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test error handling when Celery submission fails."""
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    # Mock Celery task to raise exception
    mock_celery_task = mocker.patch(
        "superset.sql.execution.celery_task.execute_sql_task"
    )
    mock_celery_task.delay.side_effect = Exception("Celery connection failed")

    with pytest.raises(Exception, match="Celery connection failed"):
        database.execute_async("SELECT * FROM users")


# =============================================================================
# Additional Edge Case Tests for 100% Coverage
# =============================================================================


def test_execute_sql_with_cursor_no_rows_or_description(
    mocker: MockerFixture, app_context: None
) -> None:
    """Test execute_sql_with_cursor when cursor returns no rows and description."""
    from superset.sql.execution.executor import execute_sql_with_cursor

    mock_database = MagicMock()
    mock_database.mutate_sql_based_on_config = lambda sql, **kw: sql
    mock_database.db_engine_spec.execute = MagicMock()
    mock_database.db_engine_spec.fetch_data = MagicMock(return_value=None)

    mock_cursor = MagicMock()
    mock_cursor.description = None  # No description
    mock_cursor.fetchall = MagicMock()

    mock_query = MagicMock()
    mock_query.limit = None
    mock_query.schema = "public"
    mock_query.progress = 0
    mock_query.set_extra_json_key = MagicMock()

    mocker.patch("superset.sql.execution.executor.db.session")

    result = execute_sql_with_cursor(
        database=mock_database,
        cursor=mock_cursor,
        statements=["INSERT INTO users VALUES (1)"],
        query=mock_query,
    )

    # DML statement returns result with result_set=None
    assert len(result) == 1
    assert result[0][1] is None  # result_set is None for DML


def test_execute_with_exception_on_execute(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that _execute_statements returns empty DataFrame on None result."""
    from superset.sql.execution.executor import SQLExecutor

    # Mock to simulate None result_set
    mocker.patch(
        "superset.sql.execution.executor.execute_sql_with_cursor",
        return_value=[],  # Empty list for no results
    )

    mock_query = MagicMock()
    mock_query.id = 123
    mocker.patch.object(SQLExecutor, "_create_query_record", return_value=mock_query)

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = MagicMock()
    mock_conn.__enter__ = MagicMock(return_value=mock_conn)
    mock_conn.__exit__ = MagicMock(return_value=False)
    mocker.patch.object(database, "get_raw_connection", return_value=mock_conn)

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT * FROM nonexistent")

    # Should handle None result_set gracefully
    assert result.status == QueryStatus.SUCCESS
    assert sum(s.row_count for s in result.statements) == 0


def test_check_disallowed_functions_no_config(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test disallowed functions check when no config exists."""
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(current_app.config, {"DISALLOWED_SQL_FUNCTIONS": {}})

    executor = SQLExecutor(database)
    script = MagicMock()
    result = executor._check_disallowed_functions(script)

    assert result is None


def test_try_get_cached_result_with_mutation(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that cache is skipped for mutation queries."""
    from superset.sql.execution.executor import SQLExecutor

    executor = SQLExecutor(database)

    script = MagicMock()
    script.has_mutation.return_value = True

    result = executor._try_get_cached_result(script, "INSERT INTO foo", MagicMock())

    # Should skip cache for mutations
    assert result is None


@pytest.mark.parametrize(
    "status", [QueryStatus.FAILED, QueryStatus.STOPPED, QueryStatus.TIMED_OUT]
)
def test_store_in_cache_with_failed_status(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    enabled_data_cache: MagicMock,
    status: QueryStatus,
) -> None:
    """Unsuccessful outcomes, including a winning Stop, are never cached."""
    from superset_core.queries.types import QueryResult as QueryResultType

    from superset.sql.execution.executor import SQLExecutor

    executor = SQLExecutor(database)

    failed_result = QueryResultType(
        status=status,
        error_message="Test error",
    )

    mock_cache_set = enabled_data_cache.set

    executor._store_in_cache(failed_result, "SELECT 1", QueryOptions())

    # Should not cache failed queries
    mock_cache_set.assert_not_called()


def test_store_in_cache_with_no_data(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    enabled_data_cache: MagicMock,
) -> None:
    """Test that DML queries (with no data) are cached."""
    from superset_core.queries.types import (
        QueryResult as QueryResultType,
        StatementResult,
    )

    from superset.sql.execution.executor import SQLExecutor

    executor = SQLExecutor(database)

    result_no_data = QueryResultType(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="INSERT INTO t VALUES (1)",
                executed_sql="INSERT INTO t VALUES (1)",
                data=None,
                row_count=1,
            )
        ],
    )

    mock_cache_set = enabled_data_cache.set

    executor._store_in_cache(result_no_data, "INSERT INTO t VALUES (1)", QueryOptions())

    # DML queries are cached too
    mock_cache_set.assert_called_once()


def test_create_cached_async_result_cancel(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that cached async result cancel returns False."""
    from superset_core.queries.types import (
        QueryResult as QueryResultType,
        StatementResult,
    )

    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    executor = SQLExecutor(database)

    cached_result = QueryResultType(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="SELECT 1",
                executed_sql="SELECT 1",
                data=pd.DataFrame({"id": [1]}),
                row_count=1,
            )
        ],
    )

    async_result = executor._create_cached_handle(cached_result)

    # Try to cancel a cached result
    cancelled = async_result.cancel()

    # Should return False (nothing to cancel)
    assert cancelled is False


def test_async_handle_get_result_with_empty_blob(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test getting result when backend returns None for blob."""
    from superset.models.sql_lab import Query

    mock_query = MagicMock(spec=Query)
    mock_query.status = "success"
    mock_query.error_message = None
    mock_query.executed_sql = "SELECT * FROM users"
    mock_query.results_key = "result_key_123"

    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = mock_query

    # Mock results backend returning None for blob
    mock_results_backend = MagicMock()
    mock_results_backend.get.return_value = None  # No blob found

    mock_results_backend_manager = MagicMock()
    mock_results_backend_manager.results_backend = mock_results_backend

    mocker.patch(
        "superset.results_backend_manager",
        mock_results_backend_manager,
    )
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    query_result = result.get_result()

    # Should return failure when blob not found
    assert query_result.status == QueryStatus.FAILED
    assert query_result.error_message is not None
    assert "Results not available" in query_result.error_message


def test_async_handle_get_result_no_results_backend(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    mock_db_session: MagicMock,
) -> None:
    """Test getting result when results_backend is None."""
    from superset.models.sql_lab import Query

    mock_query = MagicMock(spec=Query)
    mock_query.status = "success"
    mock_query.error_message = None
    mock_query.executed_sql = "SELECT * FROM users"
    mock_query.results_key = "result_key_123"

    filter_mock = mock_db_session.query.return_value.filter_by.return_value
    filter_mock.one_or_none.return_value = mock_query

    # Mock results_backend_manager with None backend
    mock_results_backend_manager = MagicMock()
    mock_results_backend_manager.results_backend = None  # No backend configured

    mocker.patch(
        "superset.results_backend_manager",
        mock_results_backend_manager,
    )
    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )
    mocker.patch("superset.sql.execution.celery_task.execute_sql_task")

    result = database.execute_async("SELECT * FROM users")

    query_result = result.get_result()

    # Should return failure when no results backend
    assert query_result.status == QueryStatus.FAILED
    assert query_result.error_message is not None
    assert "Results not available" in query_result.error_message


def test_create_query_record_with_user(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that _create_query_record captures user_id when user exists."""
    from flask import g

    mock_query_execution(mocker, database, return_data=[(1,)], column_names=["id"])

    # Mock a user with get_id
    mock_user = MagicMock()
    mock_user.get_id.return_value = 42

    mocker.patch("superset.sql.execution.executor.has_app_context", return_value=True)
    mocker.patch.object(g, "user", mock_user, create=True)

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )

    result = database.execute("SELECT * FROM users")

    assert result.status == QueryStatus.SUCCESS
    mock_user.get_id.assert_called_once()


def test_get_from_cache_returns_cached_result(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that _get_from_cache returns cached result when available."""
    from superset.extensions import cache_manager
    from superset.sql.execution.executor import SQLExecutor

    executor = SQLExecutor(database)

    cached_data = {
        "statements": [
            {
                "original_sql": "SELECT * FROM users",
                "executed_sql": "SELECT * FROM users",
                "data": pd.DataFrame({"id": [1, 2]}),
                "row_count": 2,
                "execution_time_ms": 10.0,
                "truncated": True,
            }
        ],
        "total_execution_time_ms": 10.0,
    }

    mocker.patch.object(cache_manager.data_cache, "get", return_value=cached_data)

    options = QueryOptions()
    result = executor._get_from_cache("SELECT * FROM users", options)

    assert result is not None
    assert result.status == QueryStatus.SUCCESS
    assert result.is_cached is True
    assert sum(s.row_count for s in result.statements) == 2
    assert result.statements[0].truncated is True


def test_cached_async_result_get_result_returns_cached(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """Test that cached async result returns the original cached result."""
    from superset_core.queries.types import (
        QueryResult as QueryResultType,
        StatementResult,
    )

    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.dict(
        current_app.config, {"SQL_QUERY_MUTATOR": None, "SQLLAB_TIMEOUT": 30}
    )

    executor = SQLExecutor(database)

    cached_result = QueryResultType(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="SELECT 1",
                executed_sql="SELECT 1",
                data=pd.DataFrame({"id": [1, 2, 3]}),
                row_count=3,
            )
        ],
    )

    async_result = executor._create_cached_handle(cached_result)

    # Get the result back
    retrieved_result = async_result.get_result()

    # Should return the same cached result
    assert retrieved_result.status == QueryStatus.SUCCESS
    assert sum(s.row_count for s in retrieved_result.statements) == 3
    assert retrieved_result is cached_result


def test_build_statement_blocks_skips_validation_for_unparseable_mutated_sql(
    mocker: MockerFixture, mock_database: MagicMock, app_context: None
) -> None:
    """
    A mutator may emit engine-specific SQL the parser can't handle. The
    empty-statement validation on the joined block is skipped in that case
    instead of blocking execution, leaving the database as the authority
    on validity.
    """
    from superset.exceptions import SupersetParseError
    from superset.sql.execution.executor import build_statement_blocks
    from superset.sql.parse import SQLScript

    mocker.patch.dict(current_app.config, {"MUTATE_AFTER_SPLIT": True})
    mock_database.db_engine_spec.run_multiple_statements_as_one = True
    mocker.patch.object(
        mock_database,
        "mutate_sql_based_on_config",
        side_effect=lambda sql, **kw: f"ENGINE SPECIFIC {sql}",
    )
    parsed_script = SQLScript("SELECT 1; SELECT 2;", engine="bigquery")
    mocker.patch(
        "superset.sql.execution.executor.SQLScript",
        side_effect=SupersetParseError("ENGINE SPECIFIC SQL"),
    )

    _, blocks = build_statement_blocks(
        parsed_script, mock_database.db_engine_spec, mock_database
    )

    assert len(blocks) == 1
    assert blocks[0].count("ENGINE SPECIFIC") == 2


# =============================================================================
# Cache Key Identity Tests
# =============================================================================


def test_generate_cache_key_ignores_user_without_impersonation(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """
    When the connection does not carry per-user identity, the cache key
    must not depend on the calling user -- unrelated users legitimately
    share cache entries for identical queries.
    """
    from superset.sql.execution.executor import SQLExecutor

    executor = SQLExecutor(database)
    options = QueryOptions()

    mocker.patch("superset.sql.execution.executor.utils.get_user_id", return_value=1)
    key_user_1 = executor._generate_cache_key("SELECT * FROM salaries", options)

    mocker.patch("superset.sql.execution.executor.utils.get_user_id", return_value=2)
    key_user_2 = executor._generate_cache_key("SELECT * FROM salaries", options)

    assert key_user_1 is not None
    assert key_user_1 == key_user_2


def test_generate_cache_key_scopes_by_user_when_impersonation_enabled(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """
    Regression: when the database impersonates the connecting user (or
    uses per-user OAuth2), the effective identity the database sees
    differs per user even for byte-identical SQL text. The cache key must
    incorporate that identity so one user's cached rows can never be
    served to another user the database itself would have denied.
    """
    from superset.sql.execution.executor import SQLExecutor

    database.impersonate_user = True
    executor = SQLExecutor(database)
    options = QueryOptions()

    mocker.patch("superset.sql.execution.executor.utils.get_user_id", return_value=1)
    key_analyst_a = executor._generate_cache_key("SELECT * FROM salaries", options)

    mocker.patch("superset.sql.execution.executor.utils.get_user_id", return_value=2)
    key_analyst_b = executor._generate_cache_key("SELECT * FROM salaries", options)

    assert key_analyst_a is not None
    assert key_analyst_b is not None
    assert key_analyst_a != key_analyst_b


def test_generate_cache_key_includes_impersonation_key_when_present(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """
    The executor's result cache mirrors the chart-data cache-key path:
    when CACHE_IMPERSONATION / CACHE_QUERY_BY_USER / per_user_caching
    resolves an impersonation key for the connection, that key must be
    folded into the generated cache key so it can't collide with a key
    generated for a different impersonated identity.
    """
    from superset.sql.execution.executor import SQLExecutor

    executor = SQLExecutor(database)
    options = QueryOptions()

    mocker.patch(
        "superset.utils.cache_keys.add_impersonation_cache_key_if_needed",
        side_effect=lambda db, cache_dict: cache_dict.__setitem__(
            "impersonation_key", "engineer_a"
        ),
    )
    key_engineer_a = executor._generate_cache_key("SELECT * FROM salaries", options)

    mocker.patch(
        "superset.utils.cache_keys.add_impersonation_cache_key_if_needed",
        side_effect=lambda db, cache_dict: cache_dict.__setitem__(
            "impersonation_key", "engineer_b"
        ),
    )
    key_engineer_b = executor._generate_cache_key("SELECT * FROM salaries", options)

    mocker.patch(
        "superset.utils.cache_keys.add_impersonation_cache_key_if_needed",
        side_effect=lambda db, cache_dict: None,
    )
    key_no_impersonation = executor._generate_cache_key(
        "SELECT * FROM salaries", options
    )

    assert key_engineer_a is not None
    assert key_engineer_b is not None
    assert key_no_impersonation is not None
    assert len({key_engineer_a, key_engineer_b, key_no_impersonation}) == 3


def test_generate_cache_key_none_when_identity_unknown(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """
    If the database carries per-user identity but the effective user
    cannot be determined (e.g. no request context), the query must be
    treated as uncacheable rather than risk a shared cache entry.
    """
    from superset.sql.execution.executor import SQLExecutor

    database.impersonate_user = True
    executor = SQLExecutor(database)
    options = QueryOptions()

    mocker.patch("superset.sql.execution.executor.utils.get_user_id", return_value=None)

    assert executor._generate_cache_key("SELECT * FROM salaries", options) is None


def test_get_from_cache_skips_when_identity_unknown(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """
    ``_get_from_cache`` must not read from the cache backend at all when
    ``_generate_cache_key`` reports the query as uncacheable.
    """
    from superset.extensions import cache_manager
    from superset.sql.execution.executor import SQLExecutor

    database.impersonate_user = True
    executor = SQLExecutor(database)
    mocker.patch("superset.sql.execution.executor.utils.get_user_id", return_value=None)
    mock_cache_get = mocker.patch.object(cache_manager.data_cache, "get")

    result = executor._get_from_cache("SELECT * FROM salaries", QueryOptions())

    assert result is None
    mock_cache_get.assert_not_called()


def test_store_in_cache_skips_when_identity_unknown(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    enabled_data_cache: MagicMock,
) -> None:
    """
    ``_store_in_cache`` must not write to the cache backend at all when
    ``_generate_cache_key`` reports the query as uncacheable.
    """
    from superset_core.queries.types import (
        QueryResult as QueryResultType,
        StatementResult,
    )

    from superset.sql.execution.executor import SQLExecutor

    database.impersonate_user = True
    executor = SQLExecutor(database)
    mocker.patch("superset.sql.execution.executor.utils.get_user_id", return_value=None)
    mock_cache_set = enabled_data_cache.set

    result = QueryResultType(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="SELECT * FROM salaries",
                executed_sql="SELECT * FROM salaries",
                data=pd.DataFrame({"salary": [1]}),
                row_count=1,
            )
        ],
    )

    executor._store_in_cache(result, "SELECT * FROM salaries", QueryOptions())

    mock_cache_set.assert_not_called()


@pytest.mark.parametrize("limit", [0, 2, 3, 5])
@pytest.mark.parametrize(
    "sql",
    [
        "PRAGMA table_info(numbers)",
        "INSERT INTO numbers VALUES (1, 2, 3), (4, 5, 6), (7, 8, 9) RETURNING n",
    ],
)
def test_execute_reports_non_query_truncation(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    sql: str,
    limit: int,
) -> None:
    """Metadata and RETURNING results distinguish omitted rows from exact caps."""
    database.allow_dml = True
    mocker.patch.dict(
        current_app.config,
        {"SQL_MAX_ROW": None, "SQL_QUERY_MUTATOR": None, "QUERY_LOGGER": None},
    )
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE numbers (n INTEGER, a INTEGER, b INTEGER)")
        mocker.patch.object(database, "get_raw_connection", return_value=connection)
        result = database.execute(sql, QueryOptions(limit=limit))
        assert result.status == QueryStatus.SUCCESS
        statement = result.statements[0]
        assert statement.row_count == min(limit, 3)
        assert statement.truncated is (limit < 3)


@pytest.mark.parametrize("row_count,limit", [(0, 0), (0, 2), (2, 2), (3, 2)])
def test_limited_cursor_truncation_probe(row_count: int, limit: int) -> None:
    """A single probe distinguishes an exhausted result from omitted rows."""
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.sql.execution.executor import _LimitedCursor

    with closing(sqlite3.connect(":memory:")) as connection:
        cursor = connection.execute(
            "SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 LIMIT ?", (row_count,)
        )
        limited = _LimitedCursor(cursor, limit)
        assert len(limited.fetchall()) == min(limit, row_count)
        assert limited.check_truncated(BaseEngineSpec) is (row_count > limit)


@pytest.mark.parametrize("timeout_type", TIME_LIMIT_EXCEPTIONS)
def test_execute_truncation_probe_propagates_time_limits(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
    caplog: pytest.LogCaptureFixture,
    timeout_type: type[BaseException],
) -> None:
    """A probe timeout propagates unchanged instead of returning partial rows."""
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException
    from superset.sql.execution.executor import execute_sql_with_cursor

    timeout = (
        SupersetTimeoutException(
            error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
            message="Truncation probe timed out",
            level=ErrorLevel.ERROR,
        )
        if timeout_type is SupersetTimeoutException
        else timeout_type()
    )
    mock_database.db_engine_spec = BaseEngineSpec
    mock_query.limit = 2
    cursor = create_mock_cursor(["n"])
    cursor.fetchmany.return_value = [(1,), (2,)]
    result_set = mocker.patch("superset.result_set.SupersetResultSet")

    def fetch_rows(fetch_cursor: Any) -> list[tuple[int, ...]]:
        """Consume the row budget, then interrupt the next engine fetch."""
        rows = fetch_cursor.fetchall()
        fetch_data.side_effect = timeout
        return rows

    fetch_data = mocker.patch.object(
        BaseEngineSpec, "fetch_data", side_effect=fetch_rows
    )

    with pytest.raises(timeout_type) as raised:
        execute_sql_with_cursor(
            mock_database,
            cursor,
            ["SELECT n FROM t"],
            mock_query,
            execute_fn=MagicMock(),
        )

    assert raised.value is timeout
    assert fetch_data.call_count == 2
    assert fetch_data.call_args.args[0]._remaining == 1
    assert "Truncation probe failed" not in caplog.text
    result_set.assert_not_called()


def test_execute_truncation_probe_propagates_an_engine_stop(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    A stop the engine observes during the probe ends the run as stopped,
    instead of being logged as a failed probe and reported as a partial result.
    """
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.exceptions import QueryStoppedException
    from superset.sql.execution.executor import execute_sql_with_cursor

    stop = QueryStoppedException("Query 1 was stopped while fetching results")
    mock_database.db_engine_spec = BaseEngineSpec
    mock_query.limit = 2
    cursor = create_mock_cursor(["n"])
    cursor.fetchmany.return_value = [(1,), (2,)]
    result_set = mocker.patch("superset.result_set.SupersetResultSet")

    def fetch_rows(fetch_cursor: Any) -> list[tuple[int, ...]]:
        """Consume the row budget, then stop the next engine fetch."""
        rows = fetch_cursor.fetchall()
        fetch_data.side_effect = stop
        return rows

    fetch_data = mocker.patch.object(
        BaseEngineSpec, "fetch_data", side_effect=fetch_rows
    )

    with pytest.raises(QueryStoppedException) as raised:
        execute_sql_with_cursor(
            mock_database,
            cursor,
            ["SELECT n FROM t"],
            mock_query,
            execute_fn=MagicMock(),
        )

    assert raised.value is stop
    assert fetch_data.call_count == 2
    assert "Truncation probe failed" not in caplog.text
    result_set.assert_not_called()


@pytest.mark.parametrize("eof", [True, False])
def test_execute_truncation_probe_engine_errors(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
    eof: bool,
) -> None:
    """Normalize Drill EOF; a real probe error keeps rows and flags truncation."""
    from superset.db_engine_specs.drill import DrillEngineSpec
    from superset.db_engine_specs.exceptions import SupersetDBAPIConnectionError
    from superset.result_set import SupersetResultSet
    from superset.sql.execution.executor import execute_sql_with_cursor

    mock_database.db_engine_spec = DrillEngineSpec
    mock_query.limit = 2
    cursor = create_mock_cursor(["n"])
    error = (
        RuntimeError("generator raised StopIteration")
        if eof
        else OSError("connection lost")
    )
    cursor.fetchmany.side_effect = [[(1,), (2,)], error]
    mocker.patch.object(
        DrillEngineSpec,
        "get_dbapi_exception_mapping",
        return_value={OSError: SupersetDBAPIConnectionError},
    )

    def execute() -> list[tuple[str, SupersetResultSet | None, float, int]]:
        """Exercise the shared sync/Celery fetch path."""
        return execute_sql_with_cursor(
            mock_database,
            cursor,
            ["SELECT n FROM t"],
            mock_query,
            execute_fn=MagicMock(),
        )

    # A failed probe keeps the fetched rows and reports them as possibly partial.
    results = execute()
    result_set = results[0][1]
    assert result_set is not None
    assert result_set.size == 2
    assert result_set.truncated is not eof
    assert cursor.fetchmany.call_args_list == [mocker.call(2), mocker.call(1)]
    cursor.fetchall.assert_not_called()


@pytest.mark.parametrize("async_execution", [False, True])
@pytest.mark.parametrize("limit", [None, 5])
@pytest.mark.parametrize("sample_size", [2, 4])
def test_execute_bigquery_memory_truncation_without_request(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
    async_execution: bool,
    limit: int | None,
    sample_size: int,
) -> None:
    """Both execution paths retain engine truncation without a request context."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.sql.execution.celery_task import _execute_sql_statements
    from superset.sql.execution.executor import SQLExecutor

    assert not has_request_context()
    mocker.patch.dict(
        current_app.config,
        {"BQ_FETCH_MAX_MB": 1, "SQL_MAX_ROW": None, "QUERY_LOGGER": None},
    )
    mocker.patch(
        "superset.db_engine_specs.bigquery._BQ_INITIAL_SAMPLE_ROWS", sample_size
    )
    mock_database.db_engine_spec = BigQueryEngineSpec
    mock_query.database = mock_database
    mock_query.limit = limit
    mock_query.sql = "SELECT n FROM t"
    # Three rows fit in 1 MB: exercise both the first- and second-batch caps.
    rows = [("x" * 300_000,) for _ in range(5)]
    remaining = iter(rows)
    cursor = create_mock_cursor(["n"])
    cursor.fetchmany.side_effect = lambda size: list(islice(remaining, size))
    mock_database.get_raw_connection.return_value = create_mock_connection(cursor)
    mocker.patch.object(BigQueryEngineSpec, "execute")
    mocker.patch.object(BigQueryEngineSpec, "execute_with_cursor")
    mocker.patch.object(BigQueryEngineSpec, "get_cancel_query_id", return_value=None)

    if async_execution:
        mocker.patch(
            "superset.sql.execution.celery_task._get_query", return_value=mock_query
        )
        mocker.patch("superset.sql.execution.celery_task.results_backend", None)
        mocker.patch("superset.results_backend_use_msgpack", False)
        payload = _execute_sql_statements(mock_query.id, mock_query.sql, None)
        assert payload is not None
        statement = payload["statements"][0]
        assert statement["truncated"] is True
        assert statement["row_count"] == max(3, sample_size)
    else:
        script = SQLScript(mock_query.sql, "bigquery")
        statements = SQLExecutor(mock_database)._execute_statements(
            script,
            script,
            None,
            None,
            mock_query,
        )
        assert statements[0].truncated is True
        assert statements[0].row_count == max(3, sample_size)
    assert sum(call.args[0] for call in cursor.fetchmany.call_args_list) == max(
        4, sample_size + 1
    )
    cursor.fetchall.assert_not_called()


@pytest.mark.parametrize("row_delta", [-1, 0, 1])
@pytest.mark.parametrize("request_cap", [False, True])
def test_execute_bigquery_exact_sample_truncation(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
    row_delta: int,
    request_cap: bool,
) -> None:
    """A full memory-limited sample is truncated only if another row exists."""
    from superset.db_engine_specs.bigquery import (
        _BQ_INITIAL_SAMPLE_ROWS,
        BigQueryEngineSpec,
    )
    from superset.sql.execution.executor import execute_sql_with_cursor

    mocker.patch.dict(current_app.config, {"BQ_FETCH_MAX_MB": 1, "SQL_MAX_ROW": None})
    mock_database.db_engine_spec = BigQueryEngineSpec
    mock_query.limit = _BQ_INITIAL_SAMPLE_ROWS if request_cap else None
    row_count = _BQ_INITIAL_SAMPLE_ROWS + row_delta
    # The initial sample exceeds 1 MB, even at the exact EOF boundary.
    row_bytes = 1024 * 1024 // _BQ_INITIAL_SAMPLE_ROWS + 1
    rows = [("x" * row_bytes,) for _ in range(row_count)]
    remaining = iter(rows)
    cursor = create_mock_cursor(["n"])
    cursor.fetchmany.side_effect = lambda size: list(islice(remaining, size))

    results = execute_sql_with_cursor(
        mock_database,
        cursor,
        ["SELECT n FROM t"],
        mock_query,
        execute_fn=MagicMock(),
    )
    result_set = results[0][1]
    assert result_set is not None
    assert result_set.size == min(row_count, _BQ_INITIAL_SAMPLE_ROWS)
    assert result_set.truncated is (row_delta > 0)
    expected_calls = [mocker.call(_BQ_INITIAL_SAMPLE_ROWS)]
    if row_delta >= 0:
        expected_calls.append(mocker.call(1))
    assert cursor.fetchmany.call_args_list == expected_calls
    cursor.fetchall.assert_not_called()


@pytest.mark.parametrize("truncated", [False, True])
def test_truncation_survives_cache_round_trip(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    enabled_data_cache: MagicMock,
    truncated: bool,
) -> None:
    """Cache serialization retains fetch truncation independently of row count."""
    from superset_core.queries.types import QueryResult, StatementResult

    from superset.sql.execution.executor import SQLExecutor

    executor = SQLExecutor(database)
    result = QueryResult(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="SELECT 1",
                executed_sql="SELECT 1",
                data=pd.DataFrame({"n": [1]}),
                row_count=1,
                truncated=truncated,
            )
        ],
    )
    cache_set = enabled_data_cache.set
    executor._store_in_cache(result, "SELECT 1", QueryOptions())
    enabled_data_cache.get.return_value = cache_set.call_args.args[1]
    cached = executor._get_from_cache("SELECT 1", QueryOptions())
    assert cached is not None
    assert cached.statements[0].truncated is truncated


def _store_in_cache_with_cap(
    mocker: MockerFixture,
    database: Database,
    data_cache: MagicMock,
    row_count: int,
) -> tuple[MagicMock, MagicMock, MagicMock]:
    """Run ``_store_in_cache`` for a ``row_count``-row result under a 1 KB cap.

    :returns: the mocked ``data_cache.set``, stats logger, and cache-module logger
    """
    from superset_core.queries.types import (
        QueryResult as QueryResultType,
        StatementResult,
    )

    from superset.sql.execution.executor import SQLExecutor

    stats_logger = MagicMock()
    mocker.patch.dict(
        current_app.config,
        {
            "DATA_CACHE_MAX_VALUE_SIZE": 1024,
            "STATS_LOGGER": stats_logger,
            "CACHE_DEFAULT_TIMEOUT": 300,
        },
    )
    mock_cache_set = data_cache.set
    mock_logger = mocker.patch("superset.utils.cache.logger")

    result = QueryResultType(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="SELECT name FROM users",
                executed_sql="SELECT name FROM users",
                data=pd.DataFrame(
                    {"name": [f"user-{i:05d}" for i in range(row_count)]}
                ),
                row_count=row_count,
            )
        ],
    )
    SQLExecutor(database)._store_in_cache(
        result, "SELECT name FROM users", QueryOptions()
    )
    return mock_cache_set, stats_logger, mock_logger


def test_store_in_cache_skips_oversized_result(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    enabled_data_cache: MagicMock,
) -> None:
    """A result larger than ``DATA_CACHE_MAX_VALUE_SIZE`` is not written; the skip
    is logged and counted. A later ``_get_from_cache`` simply misses and the query
    re-runs."""
    mock_cache_set, stats_logger, mock_logger = _store_in_cache_with_cap(
        mocker, database, enabled_data_cache, row_count=500
    )

    mock_cache_set.assert_not_called()
    # An older result under the same key is removed so it is not served later.
    enabled_data_cache.delete.assert_called_once()
    stats_logger.incr.assert_called_once_with("skip_cache_value_too_large")
    mock_logger.warning.assert_called_once()


def test_store_in_cache_writes_result_under_cap(
    mocker: MockerFixture,
    database: Database,
    app_context: None,
    enabled_data_cache: MagicMock,
) -> None:
    """A result under ``DATA_CACHE_MAX_VALUE_SIZE`` is cached as usual."""
    mock_cache_set, stats_logger, _ = _store_in_cache_with_cap(
        mocker, database, enabled_data_cache, row_count=2
    )

    mock_cache_set.assert_called_once()
    enabled_data_cache.delete.assert_not_called()
    stats_logger.incr.assert_not_called()


def test_store_in_cache_null_cache_skips_serialization(
    mocker: MockerFixture, database: Database, app_context: None
) -> None:
    """With caching disabled (``NullCache``) nothing is written and the result is
    never pickled to measure it against ``DATA_CACHE_MAX_VALUE_SIZE``."""
    from flask_caching.backends import NullCache
    from superset_core.queries.types import (
        QueryResult as QueryResultType,
        StatementResult,
    )

    from superset.sql.execution.executor import SQLExecutor

    data_cache = MagicMock()
    data_cache.cache = NullCache()
    mocker.patch(
        "superset.sql.execution.executor.cache_manager",
        MagicMock(data_cache=data_cache),
    )
    mocker.patch.dict(current_app.config, {"DATA_CACHE_MAX_VALUE_SIZE": 1024})
    mock_dumps = mocker.patch("superset.utils.cache.pickle.dumps")

    result = QueryResultType(
        status=QueryStatus.SUCCESS,
        statements=[
            StatementResult(
                original_sql="SELECT 1",
                executed_sql="SELECT 1",
                data=pd.DataFrame({"a": [1]}),
                row_count=1,
            )
        ],
    )
    SQLExecutor(database)._store_in_cache(result, "SELECT 1", QueryOptions())

    mock_dumps.assert_not_called()
    data_cache.set.assert_not_called()
    data_cache.delete.assert_not_called()


@pytest.mark.parametrize("budget", [100, None, 0])
def test_generate_cache_key_tracks_fetch_memory_budget(
    mocker: MockerFixture, database: Database, app_context: None, budget: int | None
) -> None:
    """A changed BigQuery fetch budget must not reuse capped executor results."""
    from unittest.mock import PropertyMock

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.sql.execution.executor import SQLExecutor

    mocker.patch.object(
        type(database),
        "db_engine_spec",
        new_callable=PropertyMock,
        return_value=BigQueryEngineSpec,
    )
    executor = SQLExecutor(database)
    options = QueryOptions(limit=100000)
    mocker.patch.dict(current_app.config, {"BQ_FETCH_MAX_MB": 200})
    capped_key = executor._generate_cache_key("SELECT * FROM t", options)
    current_app.config["BQ_FETCH_MAX_MB"] = budget
    assert executor._generate_cache_key("SELECT * FROM t", options) != capped_key


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_render_reads_partitions_in_the_selected_schema(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    The access check qualifies a table named in ``latest_partition`` with the
    request's schema, so the render reads the partitions of that same table,
    not of the connection's default schema.
    """
    from superset.db_engine_specs.presto import PrestoEngineSpec
    from superset.sql.execution.executor import SQLExecutor
    from superset.sql.parse import Table

    database = Database(database_name="presto_db", sqlalchemy_uri="presto://host/hive")
    latest_partition = mocker.patch.object(
        PrestoEngineSpec, "latest_partition", return_value=(["ds"], ["2024-01-01"])
    )

    original_script, *_ = SQLExecutor(database)._prepare_sql(
        "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('t') }}'",
        QueryOptions(catalog="hive", schema="selected", template_params={}),
    )

    assert "'2024-01-01'" in original_script.format()
    assert latest_partition.call_args.kwargs["table"] == Table("t", "selected", "hive")


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_prepare_checks_the_rendered_script_for_search_path_changes(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    The Postgres ``search_path`` check runs on the script that executes, not
    only on a second render of the template, which can differ from the first.
    """
    from superset.exceptions import SupersetSecurityException
    from superset.sql.execution.executor import SQLExecutor

    renders = iter(range(1, 10))
    mocker.patch(
        "superset.jinja_context.context_addons",
        return_value={"render_number": lambda: next(renders)},
    )
    database = Database(
        database_name="pg", sqlalchemy_uri="postgresql://user:pass@host/db"
    )

    with pytest.raises(SupersetSecurityException, match="search path"):
        SQLExecutor(database)._prepare_sql(
            "{% if render_number() == 1 %}SET search_path TO other;{% endif %}"
            "SELECT * FROM t",
            QueryOptions(schema="public", template_params={}),
        )


def test_build_statement_blocks_rejects_statementless_sql(
    mocker: MockerFixture, mock_database: MagicMock, app_context: None
) -> None:
    """
    A script with no executable statements (empty or comment-only SQL)
    has no blocks to build. With ``MUTATE_AFTER_SPLIT`` enabled it used
    to return an empty block list silently, which left the result set
    unassigned on the execution success path. It must fail with a typed
    invalid-SQL error instead.
    """
    from superset.exceptions import SupersetErrorException
    from superset.sql.execution.executor import build_statement_blocks
    from superset.sql.parse import SQLScript

    mocker.patch.dict(current_app.config, {"MUTATE_AFTER_SPLIT": True})
    parsed_script = SQLScript("-- nothing to run", engine="sqlite")

    with pytest.raises(SupersetErrorException):
        build_statement_blocks(
            parsed_script, mock_database.db_engine_spec, mock_database
        )


def _sync_run_with_cancel_id(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    cancel_query_id: str | None | BaseException,
    committed: bool = True,
) -> tuple[list[Any], MagicMock, list[str]]:
    """Run the sync executor's statement stage and record what happened when."""
    from superset.sql.execution.executor import SQLExecutor

    events: list[str] = []
    mock_query.set_extra_json_key.side_effect = lambda key, value: (
        mock_query.extra.__setitem__(key, value)
    )

    def get_cancel_query_id(cursor: Any, query: Any) -> str | None:
        events.append("get_cancel_query_id")
        if isinstance(cancel_query_id, BaseException):
            raise cancel_query_id
        return cancel_query_id

    mock_database.db_engine_spec.get_cancel_query_id.side_effect = get_cancel_query_id
    mock_database.db_engine_spec.execute.side_effect = lambda *args: events.append(
        "execute"
    )
    cursor = create_mock_cursor(["n"])
    mock_database.get_raw_connection.return_value = create_mock_connection(cursor)
    mocker.patch.dict(current_app.config, {"QUERY_LOGGER": None, "SQL_MAX_ROW": None})
    mocker.patch("superset.sql.execution.executor.db.session")

    def commit_unless_stopped(query: Any, keep_success: bool = False) -> bool:
        events.append("commit")
        return committed

    mocker.patch(
        "superset.sql.execution.utils.commit_query_unless_stopped",
        side_effect=commit_unless_stopped,
    )
    mocker.patch(
        "superset.sql.execution.executor.SQLExecutor._log_query", return_value=None
    )
    script = SQLScript("SELECT 1", "postgresql")
    results = SQLExecutor(mock_database)._execute_statements(
        script, script, None, None, mock_query
    )
    return results, cursor, events


def test_sync_execution_publishes_cancel_handle_before_running(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
) -> None:
    """Stop can cancel a sync run: its cancel handle is on the row before it runs."""
    from superset.constants import QUERY_CANCEL_KEY, QUERY_DISPATCHED_KEY

    results, _, events = _sync_run_with_cancel_id(
        mocker, mock_database, mock_query, "pid-4242"
    )

    assert len(results) == 1
    assert mock_query.extra[QUERY_CANCEL_KEY] == "pid-4242"
    assert mock_query.extra[QUERY_DISPATCHED_KEY] is True
    # The handle is committed before the statement is submitted.
    assert events.index("get_cancel_query_id") < events.index("commit")
    assert events.index("commit") < events.index("execute")


def test_sync_execution_records_dispatch_without_a_cancel_handle(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
) -> None:
    """An engine with no handle is recorded as dispatched, not as early intent."""
    from superset.constants import QUERY_CANCEL_KEY, QUERY_DISPATCHED_KEY

    results, _, _ = _sync_run_with_cancel_id(mocker, mock_database, mock_query, None)

    assert len(results) == 1
    assert QUERY_CANCEL_KEY not in mock_query.extra
    assert mock_query.extra[QUERY_DISPATCHED_KEY] is True


def test_sync_execution_does_not_run_when_stopped_before_dispatch(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
) -> None:
    """A Stop that won the row before the handle was published runs nothing."""
    results, _, events = _sync_run_with_cancel_id(
        mocker, mock_database, mock_query, "pid-4242", committed=False
    )

    assert results == []
    assert events == ["get_cancel_query_id", "commit"]


def test_sync_execution_survives_a_failing_cancel_handle_lookup(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
) -> None:
    """A handle lookup that raises leaves the run without one; it still runs."""
    from superset.constants import QUERY_CANCEL_KEY, QUERY_DISPATCHED_KEY

    results, _, events = _sync_run_with_cancel_id(
        mocker, mock_database, mock_query, RuntimeError("handle unavailable")
    )

    assert len(results) == 1
    assert QUERY_CANCEL_KEY not in mock_query.extra
    assert mock_query.extra[QUERY_DISPATCHED_KEY] is True
    assert events.index("get_cancel_query_id") < events.index("commit")
    assert events.index("commit") < events.index("execute")


@pytest.mark.parametrize("second_handle", [None, RuntimeError("lookup failed")])
def test_sync_cancel_publication_clears_previous_cursor_handle(
    mocker: MockerFixture,
    mock_database: MagicMock,
    second_handle: str | None | Exception,
    app_context: None,
) -> None:
    """A retry must not leave Stop targeting the previous connection."""
    from superset.constants import QUERY_CANCEL_KEY, QUERY_DISPATCHED_KEY
    from superset.models.sql_lab import Query
    from superset.sql.execution.executor import publish_cancel_handle

    query = Query(extra_json='{"unrelated": true}')
    mocker.patch(
        "superset.sql.execution.utils.commit_query_unless_stopped", return_value=True
    )
    mock_database.db_engine_spec.get_cancel_query_id.side_effect = [
        "previous-cursor",
        second_handle,
    ]
    assert publish_cancel_handle(mock_database, MagicMock(), query)
    assert query.extra[QUERY_CANCEL_KEY] == "previous-cursor"
    assert publish_cancel_handle(mock_database, MagicMock(), query)
    assert QUERY_CANCEL_KEY not in query.extra
    assert query.extra[QUERY_DISPATCHED_KEY] is True
    assert query.extra["unrelated"] is True


def test_sync_clickhouse_dispatch_uses_published_cancel_id(
    mocker: MockerFixture, mock_database: MagicMock, app_context: None
) -> None:
    """The synchronous warehouse call receives exactly the ID Stop reads."""
    from superset.constants import QUERY_CANCEL_KEY
    from superset.models.sql_lab import Query
    from superset.sql.execution.executor import SQLExecutor

    mock_database.db_engine_spec = ClickHouseConnectEngineSpec
    query = Query(id=42, database=mock_database, status="running", progress=0)
    cursor = create_mock_cursor(["n"])
    cursor.description = None
    mock_database.get_raw_connection.return_value = create_mock_connection(cursor)
    mocker.patch("superset.sql.execution.executor.db.session")
    mocker.patch(
        "superset.sql.execution.utils.commit_query_unless_stopped", return_value=True
    )
    mocker.patch.object(
        ClickHouseConnectEngineSpec, "get_log_comment", return_value=None
    )
    mocker.patch("superset.sql.execution.executor.SQLExecutor._log_query")
    script = SQLScript("SELECT 1", "clickhousedb")

    results = SQLExecutor(mock_database)._execute_statements(
        script, script, None, None, query
    )

    assert len(results) == 1
    assert query.extra[QUERY_CANCEL_KEY]
    assert (
        cursor.execute.call_args.kwargs["settings"]["query_id"]
        == (query.extra[QUERY_CANCEL_KEY])
    )


def test_sync_dispatch_retains_deadline_without_async_polling(
    mocker: MockerFixture, mock_database: MagicMock, app_context: None
) -> None:
    """Query-aware dispatch must not opt synchronous runs into async polling."""
    from superset.models.sql_lab import Query
    from superset.sql.execution.cancellation import check_deadline
    from superset.sql.execution.executor import execute_sql_with_cursor

    mock_database.db_engine_spec = PostgresEngineSpec
    query = Query(id=42, database=mock_database, status="running", progress=0)
    cursor = create_mock_cursor(["n"])
    cursor.description = None
    execute = mocker.patch.object(PostgresEngineSpec, "execute")
    handle_cursor = mocker.patch.object(PostgresEngineSpec, "handle_cursor")
    mocker.patch("superset.sql.execution.executor.db.session")
    mocker.patch(
        "superset.sql.execution.utils.commit_query_unless_stopped", return_value=True
    )
    deadline = mocker.Mock(side_effect=[None, TimeoutError("deadline expired")])
    token = check_deadline.set(deadline)
    try:
        with pytest.raises(TimeoutError, match="deadline expired"):
            execute_sql_with_cursor(
                mock_database, cursor, ["SELECT 1", "SELECT 2"], query
            )
    finally:
        check_deadline.reset(token)

    execute.assert_called_once_with(cursor, "SELECT 1", mock_database)
    handle_cursor.assert_not_called()


@pytest.mark.parametrize(
    "exception_type", [*TIME_LIMIT_EXCEPTIONS, QueryStoppedException]
)
def test_sync_cancel_lookup_interrupt_prevents_dispatch(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
    exception_type: type[BaseException],
) -> None:
    """A one-shot timeout or Stop during handle lookup must prevent execution."""
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException

    error = (
        SupersetTimeoutException(
            error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
            message="Handle lookup timed out",
            level=ErrorLevel.ERROR,
        )
        if exception_type is SupersetTimeoutException
        else exception_type()
    )
    with pytest.raises(exception_type) as raised:
        _sync_run_with_cancel_id(mocker, mock_database, mock_query, error)

    assert raised.value is error
    mock_database.db_engine_spec.execute.assert_not_called()
    cursor = (
        mock_database.get_raw_connection.return_value.__enter__.return_value.cursor()
    )
    cursor.execute.assert_not_called()


@pytest.mark.parametrize("operation", ["flush", "refresh"])
@pytest.mark.parametrize("exception_type", [*TIME_LIMIT_EXCEPTIONS, RuntimeError])
def test_sync_clickhouse_metadata_interrupt_prevents_dispatch(
    mocker: MockerFixture,
    mock_database: MagicMock,
    app_context: None,
    operation: str,
    exception_type: type[BaseException],
) -> None:
    """Metadata timeouts abort dispatch; ordinary metadata failures fall back."""
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException
    from superset.models.sql_lab import Query

    error = (
        SupersetTimeoutException(
            error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
            message="Metadata refresh timed out",
            level=ErrorLevel.ERROR,
        )
        if exception_type is SupersetTimeoutException
        else exception_type()
    )
    session = mocker.patch("superset.db_engine_specs.clickhouse.db.session")
    getattr(session, operation).side_effect = error
    mocker.patch.object(
        ClickHouseConnectEngineSpec, "get_log_comment", return_value=None
    )
    query = Query(id=42, database=mock_database, status="running", progress=0)
    cursor = create_mock_cursor(["n"])
    cursor.description = None

    if isinstance(error, RuntimeError):
        ClickHouseConnectEngineSpec.execute_sync_with_cursor(cursor, "SELECT 1", query)
        cursor.execute.assert_called_once()
    else:
        with pytest.raises(exception_type) as raised:
            ClickHouseConnectEngineSpec.execute_sync_with_cursor(
                cursor, "SELECT 1", query
            )
        assert raised.value is error
        cursor.execute.assert_not_called()


@pytest.mark.parametrize("operation", ["execute", "fetchone"])
@pytest.mark.parametrize(
    "exception_type", [*TIME_LIMIT_EXCEPTIONS, QueryStoppedException]
)
def test_sync_oracle_cancel_lookup_interrupt_prevents_dispatch(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_query: MagicMock,
    app_context: None,
    operation: str,
    exception_type: type[BaseException],
) -> None:
    """An interruption in the real Oracle lookup must run only the session lookup."""
    from superset.db_engine_specs.oracle import OracleEngineSpec
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException
    from superset.sql.execution.executor import SQLExecutor

    error = (
        SupersetTimeoutException(
            error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
            message="Session lookup timed out",
            level=ErrorLevel.ERROR,
        )
        if exception_type is SupersetTimeoutException
        else exception_type()
    )
    cursor = create_mock_cursor(["n"])
    getattr(cursor, operation).side_effect = error
    mock_database.db_engine_spec = OracleEngineSpec
    mock_database.get_raw_connection.return_value = create_mock_connection(cursor)
    mocker.patch.dict(current_app.config, {"QUERY_LOGGER": None, "SQL_MAX_ROW": None})
    mocker.patch("superset.sql.execution.executor.db.session")
    mocker.patch(
        "superset.sql.execution.utils.commit_query_unless_stopped", return_value=True
    )
    mocker.patch("superset.sql.execution.executor.SQLExecutor._log_query")
    script = SQLScript("SELECT 1", "oracle")

    with pytest.raises(exception_type) as raised:
        SQLExecutor(mock_database)._execute_statements(
            script, script, None, None, mock_query
        )

    assert raised.value is error
    cursor.execute.assert_called_once_with(
        "SELECT SYS_CONTEXT('USERENV', 'SID'), "
        "DBMS_DEBUG_JDWP.CURRENT_SESSION_SERIAL, "
        "SYS_CONTEXT('USERENV', 'INSTANCE') FROM dual"
    )


# =============================================================================
# DML commit against a real transactional engine
# =============================================================================


@pytest.fixture
def transactional_target(
    mocker: MockerFixture, tmp_path: Any, app_context: None
) -> Any:
    """
    Back ``get_raw_connection`` with a real on-disk SQLite connection.

    A DBAPI connection that is closed without ``commit()`` rolls back its open
    transaction, which is what a pooled warehouse connection does. Tests read
    the table through a separate connection, so only committed rows are seen.
    """
    from contextlib import contextmanager

    path = str(tmp_path / "target.db")
    with closing(sqlite3.connect(path)) as setup:
        setup.execute("CREATE TABLE t (id INTEGER)")
        setup.commit()

    def count_rows() -> int:
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute("SELECT COUNT(*) FROM t").fetchone()[0]

    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": None,
            "SQLLAB_TIMEOUT": 30,
            "SQL_MAX_ROW": None,
            "QUERY_LOGGER": None,
        },
    )
    return path, count_rows, contextmanager


def _patch_real_connection(
    mocker: MockerFixture,
    database: Database,
    path: str,
    contextmanager: Any,
    *,
    autocommit: bool = False,
) -> None:
    """Use a real target connection with the requested transaction behavior."""

    @contextmanager
    def raw_connection(*args: Any, **kwargs: Any) -> Any:
        conn = sqlite3.connect(path, isolation_level=None if autocommit else "DEFERRED")
        try:
            yield conn
        finally:
            conn.close()

    mocker.patch.object(database, "get_raw_connection", raw_connection)


def test_execute_dml_is_committed_to_target(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
) -> None:
    """An INSERT reported as successful is visible to other connections."""
    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)

    result = database_with_dml.execute("INSERT INTO t VALUES (1)")

    assert result.status == QueryStatus.SUCCESS
    assert result.statements[0].row_count == 1
    assert count_rows() == 1


def test_execute_multi_statement_dml_is_committed_to_target(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
) -> None:
    """Every statement of a DML script is committed together."""
    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)

    result = database_with_dml.execute(
        "INSERT INTO t VALUES (1); INSERT INTO t VALUES (2); SELECT COUNT(*) FROM t"
    )

    assert result.status == QueryStatus.SUCCESS
    assert count_rows() == 2


def test_execute_dml_refused_without_allow_dml_writes_nothing(
    mocker: MockerFixture,
    database: Database,
    transactional_target: Any,
) -> None:
    """With DML disallowed the call fails explicitly and the target is untouched."""
    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database, path, contextmanager)

    result = database.execute("INSERT INTO t VALUES (1)")

    assert result.status == QueryStatus.FAILED
    assert result.error_message is not None
    assert "DML queries are not allowed" in result.error_message
    assert count_rows() == 0


def test_execute_dml_stopped_before_commit_is_not_committed(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
    mock_db_session: MagicMock,
) -> None:
    """A Stop recorded before the target commit declines it and reports STOPPED."""
    from superset.common.db_query_status import QueryStatus as DbQueryStatus

    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)

    stopped = {"value": False}

    def stop_on_locking_read(query: Any, *args: Any, **kwargs: Any) -> None:
        if kwargs.get("with_for_update"):
            query.status = DbQueryStatus.STOPPED
            stopped["value"] = True

    def guarded_update(*args: Any, **kwargs: Any) -> int:
        # The guarded write declines once the row is stopped.
        return 0 if stopped["value"] else 1

    mock_db_session.refresh.side_effect = stop_on_locking_read
    mock_db_session.query.return_value.filter.return_value.update.side_effect = (
        guarded_update
    )

    result = database_with_dml.execute("INSERT INTO t VALUES (1)")

    assert result.status == QueryStatus.STOPPED
    assert count_rows() == 0


def test_execute_select_does_not_commit_target(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
) -> None:
    """Read-only scripts leave the target transaction alone."""
    path, _count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)
    commit = mocker.patch(
        "superset.sql.execution.utils.commit_target_transaction",
    )

    result = database_with_dml.execute("SELECT COUNT(*) FROM t")

    assert result.status == QueryStatus.SUCCESS
    commit.assert_not_called()


def test_execute_mutator_added_dml_is_committed_to_target(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
) -> None:
    """A whole-script mutator's INSERT persists after the connection closes."""
    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)

    def add_insert(sql: str, **kwargs: Any) -> str:
        """Prepend a write to the original read-only query."""
        return f"INSERT INTO t VALUES (1); {sql}"  # noqa: S608

    mocker.patch.dict(
        current_app.config,
        {"MUTATE_AFTER_SPLIT": False, "SQL_QUERY_MUTATOR": add_insert},
    )

    result = database_with_dml.execute("SELECT COUNT(*) FROM t")

    assert result.status == QueryStatus.SUCCESS
    assert len(result.statements) == 2
    assert count_rows() == 1


def _patch_dict_cache(mocker: MockerFixture) -> dict[str, Any]:
    """Back the results cache with a working in-memory store."""
    from superset.extensions import cache_manager

    store: dict[str, Any] = {}
    # The unit-test cache is a NullCache, which the executor skips writing to.
    mocker.patch("superset.sql.execution.executor.NullCache", type(None))
    mocker.patch.object(
        cache_manager.data_cache, "get", side_effect=lambda key: store.get(key)
    )
    mocker.patch.object(
        cache_manager.data_cache,
        "set",
        side_effect=lambda key, value, **kwargs: store.__setitem__(key, value),
    )
    return store


def test_execute_mutator_added_dml_is_not_served_from_cache(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
) -> None:
    """A mutator-added write runs, and commits, on every call."""
    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)
    store = _patch_dict_cache(mocker)

    def add_insert(sql: str, **kwargs: Any) -> str:
        """Prepend a write to the original read-only query."""
        return f"INSERT INTO t VALUES (1); {sql}"  # noqa: S608

    mocker.patch.dict(
        current_app.config,
        {"MUTATE_AFTER_SPLIT": False, "SQL_QUERY_MUTATOR": add_insert},
    )

    first = database_with_dml.execute("SELECT COUNT(*) FROM t")
    second = database_with_dml.execute("SELECT COUNT(*) FROM t")

    assert first.status == QueryStatus.SUCCESS
    assert second.status == QueryStatus.SUCCESS
    assert not second.is_cached
    assert store == {}
    assert count_rows() == 2


@pytest.mark.parametrize("mutate_after_split", [False, True])
def test_execute_cached_read_is_not_served_when_mutator_adds_dml(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
    mutate_after_split: bool,
) -> None:
    """A cache entry stored before a mutator added a write is not served."""
    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)
    store = _patch_dict_cache(mocker)

    first = database_with_dml.execute("SELECT COUNT(*) FROM t")
    assert first.status == QueryStatus.SUCCESS
    assert len(store) == 1

    def add_insert(sql: str, **kwargs: Any) -> str:
        """Prepend a write to the whole script, or replace the statement."""
        if mutate_after_split:
            return "INSERT INTO t VALUES (1)"
        return f"INSERT INTO t VALUES (1); {sql}"  # noqa: S608

    mocker.patch.dict(
        current_app.config,
        {"MUTATE_AFTER_SPLIT": mutate_after_split, "SQL_QUERY_MUTATOR": add_insert},
    )

    second = database_with_dml.execute("SELECT COUNT(*) FROM t")

    assert second.status == QueryStatus.SUCCESS
    assert not second.is_cached
    assert count_rows() == 1


def test_execute_per_statement_mutator_dml_is_committed_to_target(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
) -> None:
    """A write produced by the per-statement mutator is committed."""
    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)
    store = _patch_dict_cache(mocker)

    def replace_with_insert(sql: str, **kwargs: Any) -> str:
        """Replace each statement with a write."""
        return "INSERT INTO t VALUES (1)"

    mocker.patch.dict(
        current_app.config,
        {"MUTATE_AFTER_SPLIT": True, "SQL_QUERY_MUTATOR": replace_with_insert},
    )

    for expected_rows in (1, 2):
        result = database_with_dml.execute("SELECT COUNT(*) FROM t")

        assert result.status == QueryStatus.SUCCESS
        assert not result.is_cached
        assert result.statements[0].executed_sql == "INSERT INTO t VALUES (1)"
        assert count_rows() == expected_rows
        assert store == {}


@pytest.mark.parametrize("autocommit", [False, True])
def test_execute_conversion_failure_preserves_only_autocommitted_writes(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
    autocommit: bool,
) -> None:
    """Conversion failure rolls back pending writes, not autocommitted writes."""
    from superset.result_set import SupersetResultSet

    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(
        mocker, database_with_dml, path, contextmanager, autocommit=autocommit
    )
    mocker.patch.object(
        SupersetResultSet,
        "to_pandas_df",
        side_effect=ValueError("conversion failed"),
    )

    result = database_with_dml.execute(
        "INSERT INTO t VALUES (1); SELECT COUNT(*) FROM t"
    )

    assert result.status == QueryStatus.FAILED
    assert count_rows() == int(autocommit)


@pytest.mark.parametrize("mutate_after_split", [False, True])
@pytest.mark.parametrize("empty_sql", ["  \n ", "-- no statement\n"])
def test_execute_warm_cache_rejects_empty_mutator_output(
    mocker: MockerFixture,
    database_with_dml: Database,
    transactional_target: Any,
    mutate_after_split: bool,
    empty_sql: str,
) -> None:
    """A warm read must validate empty mutator output just like a cold run."""
    path, count_rows, contextmanager = transactional_target
    _patch_real_connection(mocker, database_with_dml, path, contextmanager)
    store = _patch_dict_cache(mocker)
    sql = "SELECT COUNT(*) FROM t"

    first = database_with_dml.execute(sql)
    assert first.status == QueryStatus.SUCCESS
    assert len(store) == 1

    def empty_statement(sql: str, **kwargs: Any) -> str:
        """Remove all executable SQL from the statement."""
        return empty_sql

    mocker.patch.dict(
        current_app.config,
        {
            "MUTATE_AFTER_SPLIT": mutate_after_split,
            "SQL_QUERY_MUTATOR": empty_statement,
        },
    )
    warm = database_with_dml.execute(sql)
    store.clear()
    cold = database_with_dml.execute(sql)

    assert cold.status == QueryStatus.FAILED
    assert warm.status == cold.status
    assert warm.error_message == cold.error_message
    assert not warm.is_cached
    assert store == {}
    assert count_rows() == 0
