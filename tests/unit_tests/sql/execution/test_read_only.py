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

"""Read-only query policy at submission and at the warehouse cursor."""

import sqlite3
import threading
from contextlib import closing
from unittest.mock import MagicMock

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from superset_core.queries.types import QueryOptions, QueryStatus

from superset.errors import ErrorLevel, SupersetErrorType
from superset.exceptions import SupersetSecurityException, SupersetTimeoutException
from superset.models.core import Database
from superset.sql.execution.executor import SQLExecutor
from superset.sql.parse import SQLScript, Table
from tests.unit_tests.conftest import with_feature_flags

from .conftest import mock_query_execution, setup_mock_raw_connection


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("allow_dml", [False, True])
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sample SET value = 2",
        "CREATE TABLE sample (value INTEGER)",
        "WITH rows_to_add AS (SELECT 1) INSERT INTO sample SELECT * FROM rows_to_add",
        "WITH changed AS (DELETE FROM sample RETURNING value) SELECT * FROM changed",
        "SELECT 1; DELETE FROM sample",
        "SELECT 1; SELECT 2",
        "SELECT value FROM sample FOR UPDATE",
        "BEGIN",
        "SELECT report_routine(1)",
    ],
)
def test_read_only_rejects_before_cache_or_submission(
    database: Database, mocker: MockerFixture, sql: str, is_async: bool, allow_dml: bool
) -> None:
    database.allow_dml = allow_dml
    cache = mocker.patch.object(SQLExecutor, "_get_from_cache")
    submit = mocker.patch.object(SQLExecutor, "_submit_query_to_celery")
    driver = mocker.patch.object(database.db_engine_spec, "execute")
    options = QueryOptions(read_only=True)

    if is_async:
        with pytest.raises(SupersetSecurityException, match="read-only"):
            database.execute_async(sql, options)
    else:
        result = database.execute(sql, options)
        assert result.status == QueryStatus.FAILED
        assert "read-only" in (result.error_message or "")

    cache.assert_not_called()
    submit.assert_not_called()
    driver.assert_not_called()


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_read_only_checks_rendered_jinja(database_with_dml: Database) -> None:
    sql = "{% if update_rows %}UPDATE sample SET value = 1{% else %}SELECT 1{% endif %}"
    for update_rows, status in [
        (False, QueryStatus.SUCCESS),
        (True, QueryStatus.FAILED),
    ]:
        options = QueryOptions(
            read_only=True, dry_run=True, template_params={"update_rows": update_rows}
        )
        assert database_with_dml.execute(sql, options).status == status


@pytest.mark.parametrize("engine", ["unknown_engine", "kustokql"])
def test_read_only_requires_a_modeled_dialect(engine: str) -> None:
    from superset.sql.execution.executor import _check_read_only

    with pytest.raises(SupersetSecurityException, match="read-only"):
        _check_read_only(
            SQLScript("print value=1" if engine == "kustokql" else "SELECT 1", engine)
        )


@pytest.mark.parametrize("after_split", [False, True])
@pytest.mark.parametrize("as_one", [False, True])
@pytest.mark.parametrize(
    "sql", ["SELECT 1; UPDATE sample SET value = 2", "SELECT 1; SELECT 2", "SELECT ("]
)
def test_read_only_checks_final_sync_block(
    mocker: MockerFixture,
    database_with_dml: Database,
    sql: str,
    after_split: bool,
    as_one: bool,
) -> None:
    spec = database_with_dml.db_engine_spec
    mocker.patch.object(spec, "run_multiple_statements_as_one", as_one)
    driver = mocker.patch.object(spec, "execute")
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": lambda *args, **kwargs: sql,
            "MUTATE_AFTER_SPLIT": after_split,
        },
    )
    result = database_with_dml.execute("SELECT 1", QueryOptions(read_only=True))
    assert result.status == QueryStatus.FAILED
    driver.assert_not_called()


@pytest.mark.parametrize("method", ["execute", "execute_async"])
@pytest.mark.parametrize("final_sql", ["SELECT 2", "UPDATE sample SET value = 2"])
def test_read_only_checks_engine_rewrites_at_the_driver(
    mocker: MockerFixture, database_with_dml: Database, method: str, final_sql: str
) -> None:
    connect = mock_query_execution(mocker, database_with_dml, [(2,)], ["value"])
    driver = getattr(connect.return_value.cursor.return_value, method)

    def rewrite(cursor: MagicMock, sql: str, database: Database) -> None:
        getattr(cursor, method)(final_sql)

    mocker.patch.object(
        database_with_dml.db_engine_spec, "execute", side_effect=rewrite
    )
    result = database_with_dml.execute("SELECT 1", QueryOptions(read_only=True))
    if final_sql == "SELECT 2":
        assert result.status == QueryStatus.SUCCESS
        driver.assert_called_once_with(final_sql)
    else:
        assert result.status == QueryStatus.FAILED
        assert "read-only" in (result.error_message or "")
        driver.assert_not_called()


def test_read_only_d1_reordered_comment_reaches_sqlite(
    mock_database: MagicMock, mock_query: MagicMock
) -> None:
    from superset.db_engine_specs.d1 import CloudflareD1EngineSpec
    from superset.sql.execution.executor import execute_sql_with_cursor

    mock_database.db_engine_spec = CloudflareD1EngineSpec
    with closing(sqlite3.connect(":memory:")) as conn:
        sent: list[str] = []
        conn.set_trace_callback(sent.append)
        results = execute_sql_with_cursor(
            mock_database,
            conn.cursor(),
            ["-- report\nSELECT 1"],
            mock_query,
            read_only=True,
        )
    assert len(results) == 1
    assert sent == ["SELECT 1\n-- report"]


def test_read_only_cursor_preserves_driver_capabilities() -> None:
    from superset.sql.execution.executor import _ReadOnlyCursor

    driver = MagicMock(spec_set=["arraysize", "callproc", "execute"])
    cursor = _ReadOnlyCursor(driver, "SELECT 1", "sqlite")
    cursor.arraysize = 10
    assert driver.arraysize == 10
    assert not hasattr(cursor, "execute_async")
    assert not hasattr(cursor, "callproc")
    driver.callproc.assert_not_called()


@pytest.mark.parametrize("after_split", [False, True])
@pytest.mark.parametrize("as_one", [False, True])
@pytest.mark.parametrize(
    "final_sql", ["SELECT 2", "SELECT 1; SELECT 2", "UPDATE sample SET value = 2"]
)
def test_read_only_survives_celery_submission_and_worker_mutation(
    mocker: MockerFixture,
    database_with_dml: Database,
    mock_database: MagicMock,
    mock_query: MagicMock,
    after_split: bool,
    as_one: bool,
    final_sql: str,
) -> None:
    from superset.sql.execution import celery_task

    mocker.patch.object(SQLExecutor, "_create_query_record", return_value=mock_query)
    delay = mocker.patch.object(celery_task.execute_sql_task, "delay")
    handle = database_with_dml.execute_async("SELECT 1", QueryOptions(read_only=True))
    assert handle.status == QueryStatus.PENDING
    delay.assert_called_once()

    mock_query.database = mock_database
    mock_database.allow_dml = True
    mock_database.db_engine_spec.run_multiple_statements_as_one = as_one
    mocker.patch.dict(current_app.config, {"MUTATE_AFTER_SPLIT": after_split})
    mock_database.mutate_sql_based_on_config.side_effect = (
        lambda sql, is_split: final_sql if is_split == after_split else sql
    )
    conn = setup_mock_raw_connection(mock_database)
    mocker.patch.object(celery_task, "_get_query", return_value=mock_query)
    mocker.patch.object(celery_task.security_manager, "find_user", return_value=None)
    mocker.patch.object(celery_task, "results_backend", None)
    payload = celery_task.execute_sql_task.run(
        *delay.call_args.args, **delay.call_args.kwargs
    )

    driver = mock_database.db_engine_spec.execute_with_cursor
    if final_sql == "SELECT 2":
        assert payload["status"] == "success"
        driver.assert_called_once()
        assert " ".join(driver.call_args.args[1].split()) == final_sql
    else:
        assert payload["status"] == "failed"
        assert "read-only" in payload["error"]
        driver.assert_not_called()
    conn.commit.assert_not_called()


def test_read_only_rechecks_the_mutator_instead_of_reusing_results(
    mocker: MockerFixture, database_with_dml: Database
) -> None:
    from cachelib import SimpleCache

    from superset.extensions import cache_manager

    cache = SimpleCache()
    get = mocker.patch.object(cache_manager.data_cache, "get", side_effect=cache.get)
    store = mocker.patch.object(cache_manager.data_cache, "set", side_effect=cache.set)
    connect = mock_query_execution(mocker, database_with_dml, [(1,)], ["value"])
    sql = "SELECT 1"
    assert database_with_dml.execute(sql).status == QueryStatus.SUCCESS
    assert database_with_dml.execute(sql).is_cached
    get.reset_mock()
    store.reset_mock()

    opts = QueryOptions(read_only=True)
    assert database_with_dml.execute(sql, opts).status == QueryStatus.SUCCESS
    connect.reset_mock()
    mocker.patch.object(
        database_with_dml,
        "mutate_sql_based_on_config",
        return_value="SELECT 1; SELECT 2",
    )
    result = database_with_dml.execute(sql, opts)
    assert result.status == QueryStatus.FAILED
    assert "read-only" in (result.error_message or "")
    get.assert_not_called()
    store.assert_not_called()
    connect.assert_not_called()


@pytest.mark.parametrize("read_only", [False, True])
def test_celery_message_preserves_mutation_count_and_read_only_payload(
    database_with_dml: Database,
    mocker: MockerFixture,
    mock_query: MagicMock,
    read_only: bool,
) -> None:
    from superset.extensions import cache_manager
    from superset.sql.execution.celery_task import execute_sql_task

    get = mocker.patch.object(cache_manager.data_cache, "get", return_value=None)
    mocker.patch.object(SQLExecutor, "_create_query_record", return_value=mock_query)
    delay = mocker.patch.object(execute_sql_task, "delay")
    result = database_with_dml.execute_async(
        "SELECT 1", QueryOptions(read_only=read_only)
    )
    assert result.status == QueryStatus.PENDING
    sql = SQLScript("SELECT 1", "sqlite").format()
    assert delay.call_args.args == (
        mock_query.id,
        {"read_only_sql": sql} if read_only else sql,
    )
    assert delay.call_args.kwargs.keys() == {
        "username",
        "start_time",
        "validated_mutation_count",
    }
    assert delay.call_args.kwargs["validated_mutation_count"] == 0
    if read_only:
        get.assert_not_called()
    else:
        get.assert_called_once()


@pytest.mark.parametrize(
    "read_only, rule, expected",
    [
        (False, "tenant_id = current_tenant", "tenant_id = current_tenant"),
        (True, "tenant_id = 7", "orders.tenant_id = 7"),
    ],
)
def test_oracle_rls_qualification_is_opt_in(
    mocker: MockerFixture, read_only: bool, rule: str, expected: str
) -> None:
    database = Database(id=1, database_name="test", sqlalchemy_uri="oracle://")
    mocker.patch.object(database, "get_default_schema_for_query", return_value="sales")
    mocker.patch(
        "superset.utils.rls.get_rls_predicates",
        return_value=({Table("orders", "sales"): [rule]}, None),
    )
    _, script, *_ = SQLExecutor(database)._prepare_sql(
        "SELECT o.amount FROM sales.orders o", QueryOptions(read_only=read_only)
    )
    assert f"WHERE {expected}" in " ".join(script.format().split())


def test_read_only_preserves_rls_at_dispatch(
    mocker: MockerFixture, database_with_dml: Database
) -> None:
    mocker.patch(
        "superset.utils.rls.get_rls_predicates",
        return_value=({Table("sample", schema="main"): ["tenant_id = 7"]}, None),
    )
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE sample (tenant_id INTEGER)")
        conn.executemany("INSERT INTO sample VALUES (?)", [(7,), (9,)])
        mocker.patch.object(database_with_dml, "get_raw_connection", return_value=conn)
        result = database_with_dml.execute(
            "SELECT tenant_id FROM main.sample",
            QueryOptions(schema="main", read_only=True),
        )
    assert result.status == QueryStatus.SUCCESS
    data = result.statements[0].data
    assert data is not None
    assert data["tenant_id"].tolist() == [7]


def test_read_only_cte_union_and_limit(
    mocker: MockerFixture, database_with_dml: Database
) -> None:
    mock_query_execution(mocker, database_with_dml, [(1,)], ["value"])
    sql = (
        "WITH sample AS (SELECT 1 AS value) "
        "SELECT value FROM sample UNION ALL SELECT 2 LIMIT 5"
    )
    result = database_with_dml.execute(sql, QueryOptions(read_only=True, limit=100))
    assert result.status == QueryStatus.SUCCESS
    assert (
        SQLScript(result.statements[0].executed_sql, "sqlite")
        .statements[0]
        .get_limit_value()
        == 5
    )


def test_read_only_honors_deadline_after_mutation(
    mocker: MockerFixture, database_with_dml: Database
) -> None:
    from superset.sql.execution.cancellation import check_deadline

    mutated = False

    def mutate(sql: str, **kwargs: object) -> str:
        nonlocal mutated
        mutated = True
        return sql

    def check() -> None:
        if mutated:
            raise SupersetTimeoutException(
                error_type=SupersetErrorType.SQLLAB_TIMEOUT_ERROR,
                message="deadline",
                level=ErrorLevel.ERROR,
            )

    driver = mocker.patch.object(database_with_dml.db_engine_spec, "execute")
    mocker.patch.object(
        database_with_dml, "mutate_sql_based_on_config", side_effect=mutate
    )
    token = check_deadline.set(check)
    try:
        result = database_with_dml.execute("SELECT 1", QueryOptions(read_only=True))
    finally:
        check_deadline.reset(token)
    assert result.status == QueryStatus.TIMED_OUT
    driver.assert_not_called()


@pytest.mark.parametrize("cancel", [False, True])
def test_read_only_preserves_nested_top_and_live_driver_cancellation(
    mocker: MockerFixture,
    cancel: bool,
) -> None:
    from superset.mcp_service.worker import (
        _active_call,
        warehouse_cursor,
        WorkerDeadlineExceeded,
    )
    from superset.sql.execution.cancellation import cursor_scope

    database = Database(
        id=1,
        database_name="warehouse",
        sqlalchemy_uri="mssql+pyodbc://",
        allow_dml=True,
    )
    mocker.patch.object(database, "get_default_catalog", return_value=None)
    mocker.patch.object(database, "resolve_query_default_schema", return_value="dbo")
    mock_query_execution(mocker, database, [(1,)], ["value"])
    call = MagicMock(lock=threading.RLock(), expired=threading.Event())

    def execute(cursor: MagicMock, sql: str, database: Database) -> None:
        expected = SQLScript(
            "SELECT TOP 100 value FROM "
            "(SELECT TOP 5 value FROM sample ORDER BY value) AS s",
            "mssql",
        )
        assert SQLScript(sql, "mssql").format() == expected.format()
        if cancel:
            call.expired.set()
            call.cancel_query()
            cursor.cancel.assert_called_once_with()
            raise RuntimeError("driver cancelled the query")

    driver = mocker.patch.object(
        database.db_engine_spec, "execute", side_effect=execute
    )
    token = _active_call.set(call)
    scope = cursor_scope.set(warehouse_cursor)
    try:
        sql = "SELECT value FROM (SELECT TOP 5 value FROM sample ORDER BY value) AS s"
        options = QueryOptions(read_only=True, limit=100)
        if cancel:
            with pytest.raises(WorkerDeadlineExceeded):
                database.execute(sql, options)
        else:
            assert database.execute(sql, options).status == QueryStatus.SUCCESS
    finally:
        cursor_scope.reset(scope)
        _active_call.reset(token)
    driver.assert_called_once()
    assert call.cancel_query is None
