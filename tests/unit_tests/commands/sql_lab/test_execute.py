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
"""Unit tests for ExecuteSqlCommand's authorization of the SQL it executes."""

from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import DBAPIError

from superset.commands.sql_lab.execute import ExecuteSqlCommand
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetSecurityException
from superset.sqllab.command_status import SqlJsonExecutionStatus
from superset.sqllab.exceptions import (
    QueryIsForbiddenToAccessException,
    SqlLabException,
)


def _make_command(**overrides: MagicMock) -> ExecuteSqlCommand:
    kwargs: dict[str, MagicMock] = {
        "execution_context": MagicMock(),
        "query_dao": MagicMock(),
        "database_dao": MagicMock(),
        "access_validator": MagicMock(),
        "sql_query_render": MagicMock(),
        "sql_json_executor": MagicMock(),
        "execution_context_convertor": MagicMock(),
    }
    kwargs.update(overrides)
    return ExecuteSqlCommand(
        sqllab_ctas_no_limit_flag=False,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# _validate_rendered_access: hand the rendered text to the check as-is
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rendered", ["SELECT * FROM sales", ""])
def test_validate_rendered_access_authorizes_the_literal_rendered_sql(
    rendered: str,
) -> None:
    """
    ``_validate_rendered_access`` hands the already-rendered text to the
    access validator as ``rendered_sql``, so ``raise_for_access`` checks
    exactly the SQL that is about to execute rather than rendering the Jinja
    source again (which could pick a different table for a nondeterministic
    template). An empty rendering is passed through too, rather than falling
    back to a render of the source. ``query.executed_sql`` is left alone.
    """
    command = _make_command()
    query = MagicMock()
    query.executed_sql = None

    command._validate_rendered_access(query, rendered)

    command._access_validator.validate.assert_called_once_with(  # type: ignore[attr-defined]
        query,
        command._execution_context.template_params,
        rendered_sql=rendered,
    )
    assert query.executed_sql is None


def test_validate_rendered_access_raises_forbidden_on_denial() -> None:
    """
    A denial for the rendered SQL surfaces as
    ``QueryIsForbiddenToAccessException``.
    """
    command = _make_command()
    query = MagicMock()
    query.executed_sql = None
    command._access_validator.validate.side_effect = Exception("access denied")  # type: ignore[attr-defined]  # noqa: E501

    with pytest.raises(QueryIsForbiddenToAccessException):
        command._validate_rendered_access(query, "SELECT * FROM secret_payroll")

    assert query.executed_sql is None


# ---------------------------------------------------------------------------
# The template is rendered once; that text is checked and executed
# ---------------------------------------------------------------------------


def _run_from_scratch_recording_checks(
    has_partition_macros: bool,
) -> tuple[list[tuple[object, object]], MagicMock, MagicMock, MagicMock]:
    """
    Run ``_run_sql_json_exec_from_scratch`` with mocked collaborators and
    record, for each access check, the ``rendered_sql`` it was given and the
    ``executed_sql`` pinned on the query at that moment.
    """
    execution_context = MagicMock()
    execution_context.template_params = {}
    # Skip the query-limit machinery entirely; it is unrelated to this check.
    execution_context.select_as_cta = True

    query = MagicMock()
    query.id = 1
    query.executed_sql = None
    execution_context.create_query.return_value = query

    database_dao = MagicMock()
    database_dao.find_by_id.return_value = MagicMock()

    access_validator = MagicMock()
    checks: list[tuple[object, object]] = []

    def _capture_validate(
        q: MagicMock, template_params: object, rendered_sql: object = None
    ) -> None:
        checks.append((rendered_sql, q.executed_sql))

    access_validator.validate.side_effect = _capture_validate

    sql_query_render = MagicMock()
    sql_query_render.render.return_value = "SELECT * FROM sales"

    sql_json_executor = MagicMock()
    sql_json_executor.execute.return_value = SqlJsonExecutionStatus.HAS_RESULTS

    command = _make_command(
        execution_context=execution_context,
        database_dao=database_dao,
        access_validator=access_validator,
        sql_query_render=sql_query_render,
        sql_json_executor=sql_json_executor,
    )
    command._sqllab_ctas_no_limit = True

    with (
        patch("superset.commands.sql_lab.execute.db"),
        patch(
            "superset.commands.sql_lab.execute.scan_partition_macros",
            return_value=(set(), has_partition_macros),
        ),
    ):
        command._run_sql_json_exec_from_scratch()

    return checks, query, sql_query_render, sql_json_executor


def test_run_sql_json_exec_from_scratch_checks_the_rendered_sql_once() -> None:
    """
    The template is rendered once, and that rendered text is what the access
    check parses and what the executor receives. Without partition macros,
    nothing is checked before rendering, so the source is not rendered a
    second time just for a check.
    """
    checks, query, sql_query_render, sql_json_executor = (
        _run_from_scratch_recording_checks(has_partition_macros=False)
    )

    sql_query_render.render.assert_called_once()
    assert checks == [("SELECT * FROM sales", None)]
    # executed_sql is not pinned; the execution path assigns its own final
    # value.
    assert query.executed_sql is None
    sql_json_executor.execute.assert_called_once_with(
        sql_query_render.render.call_args.args[0], "SELECT * FROM sales", None
    )


def test_run_sql_json_exec_from_scratch_checks_partition_macros_first() -> None:
    """
    Partition macros query the table they name while the template renders, so
    those tables are checked before rendering, without rendering
    (``rendered_sql=""``), and the rendered text is checked afterwards.
    """
    checks, _, sql_query_render, sql_json_executor = _run_from_scratch_recording_checks(
        has_partition_macros=True
    )

    sql_query_render.render.assert_called_once()
    assert checks == [("", None), ("SELECT * FROM sales", None)]
    sql_json_executor.execute.assert_called_once()


@patch("superset.commands.sql_lab.execute.db")
def test_partition_macro_denial_stops_before_rendering(mock_db: MagicMock) -> None:
    """A denied partition macro table stops the query before it is rendered."""
    execution_context = MagicMock()
    execution_context.template_params = {}
    execution_context.create_query.return_value = MagicMock(id=1)
    access_validator = MagicMock()
    access_validator.validate.side_effect = Exception("access denied")
    sql_query_render = MagicMock()
    sql_json_executor = MagicMock()

    command = _make_command(
        execution_context=execution_context,
        access_validator=access_validator,
        sql_query_render=sql_query_render,
        sql_json_executor=sql_json_executor,
    )
    with (
        patch(
            "superset.commands.sql_lab.execute.scan_partition_macros",
            return_value=(set(), True),
        ),
        pytest.raises(QueryIsForbiddenToAccessException),
    ):
        command._run_sql_json_exec_from_scratch()

    sql_query_render.render.assert_not_called()
    sql_json_executor.execute.assert_not_called()


def test_validate_partition_macro_access_scans_template_once(
    app_context: None,
) -> None:
    """
    ``_validate_partition_macro_access`` scans the template once for both
    ``allowed_partition_tables`` and the pre-render access check decision,
    using ``partition_macros_only=True``.
    """
    from superset.db_engine_specs.presto import PrestoEngineSpec
    from superset.sql.parse import process_jinja_sql as real_process_jinja_sql, Table

    database = MagicMock()
    database.backend = "presto"
    database.db_engine_spec = PrestoEngineSpec

    execution_context = MagicMock()
    execution_context.database = database
    execution_context.template_params = {}
    query = MagicMock()
    query.sql = "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('secret.t') }}'"
    access_validator = MagicMock()

    command = _make_command(
        execution_context=execution_context,
        access_validator=access_validator,
    )

    with patch(
        "superset.sqllab.utils.process_jinja_sql",
        wraps=real_process_jinja_sql,
    ) as spy_process:
        command._validate_partition_macro_access(query)

    assert spy_process.call_count == 1
    assert spy_process.call_args.kwargs == {"partition_macros_only": True}
    assert execution_context.allowed_partition_tables == {Table("t", "secret")}
    access_validator.validate.assert_called_once_with(query, {}, rendered_sql="")


# ---------------------------------------------------------------------------
# Regression: the recomputed row limit must be committed before the async
# executor can race it (apache/superset#40070)
# ---------------------------------------------------------------------------


class _FakeQuery:
    """
    A minimal stand-in whose ``.limit`` behaves like the real ORM attribute,
    so a commit's side effect can observe its *live* value. A plain
    ``MagicMock`` attribute can't distinguish "assigned in memory" from
    "actually committed" the way this test needs to.
    """

    def __init__(self, limit: int) -> None:
        self.id = 1
        self.sql = "SELECT * FROM sales LIMIT 200"
        self.limit = limit
        self.select_as_cta = False
        self.executed_sql: str | None = None


@patch(
    "superset.commands.sql_lab.execute.scan_partition_macros",
    return_value=(set(), False),
)
@patch("superset.commands.sql_lab.execute.db")
def test_run_sql_json_exec_from_scratch_commits_recomputed_limit_before_dispatch(
    mock_db: MagicMock,
    mock_scan_partition_macros: MagicMock,
) -> None:
    """
    Regression for apache/superset#40070 (same mechanism, confirmed by a
    community member there, never fixed).

    ``_set_query_limit`` recomputes ``query.limit`` as ``min(sql_limit,
    dropdown_limit)`` and the DAO ``update`` call assigns it in place, but
    neither commits. For an async (Celery) query, ``sql_json_executor.execute``
    below is ``ASynchronousSqlJsonExecutor.execute`` -- it hands the query off
    via ``.delay()`` to a worker that re-fetches the row on its own
    connection (``get_query`` in ``superset/sql_lab.py``). Under READ
    COMMITTED, that worker only sees the recomputed limit once it is
    actually committed; otherwise it reads the row as it was at creation
    time -- the raw dropdown value written by ``create_query()``, which is
    always >= the correct minimum. That is exactly "the dropdown wins" even
    though the query's own LIMIT was smaller.

    A real Celery worker isn't needed to pin this: it is enough to prove the
    commit boundary is in the right place -- that by the time the executor
    is invoked, a commit has already been observed with the *corrected*
    limit, not just the row's original creation-time value.
    """
    query = _FakeQuery(limit=1000)  # raw dropdown value, as written by create_query()

    observed_limits_at_commit: list[int] = []
    mock_db.session.commit.side_effect = lambda: observed_limits_at_commit.append(
        query.limit
    )

    execution_context = MagicMock()
    execution_context.template_params = {}
    execution_context.select_as_cta = False
    execution_context.limit = 1000  # the dropdown value the user chose
    execution_context.create_query.return_value = query
    execution_context.query = query
    execution_context.database.db_engine_spec.get_limit_from_sql.return_value = 200

    database_dao = MagicMock()
    database_dao.find_by_id.return_value = MagicMock()

    sql_query_render = MagicMock()
    sql_query_render.render.return_value = "SELECT * FROM sales LIMIT 200"

    def _fake_execute(*_args: object, **_kwargs: object) -> SqlJsonExecutionStatus:
        assert 200 in observed_limits_at_commit, (
            "the recomputed row limit (min of the query's own LIMIT and the "
            "dropdown) must be committed before the async executor dispatches "
            "to a Celery worker, or a worker racing the dispatch can read "
            "back the stale pre-recompute (dropdown) value instead"
        )
        return SqlJsonExecutionStatus.QUERY_IS_RUNNING

    sql_json_executor = MagicMock()
    sql_json_executor.execute.side_effect = _fake_execute

    command = _make_command(
        execution_context=execution_context,
        database_dao=database_dao,
        sql_query_render=sql_query_render,
        sql_json_executor=sql_json_executor,
    )

    command._run_sql_json_exec_from_scratch()

    assert query.limit == 200
    sql_json_executor.execute.assert_called_once()


# ---------------------------------------------------------------------------
# Regression: statement-less SQL must be rejected with a clean client
# error instead of crashing with an internal IndexError
# ---------------------------------------------------------------------------


def _make_command_with_rendered_sql(
    rendered_sql: str,
) -> tuple[ExecuteSqlCommand, MagicMock, MagicMock]:
    execution_context = MagicMock()
    execution_context.template_params = {}
    execution_context.select_as_cta = False
    execution_context.database.db_engine_spec.engine = "sqlite"

    query = MagicMock()
    query.id = 1
    query.executed_sql = None
    execution_context.create_query.return_value = query

    database_dao = MagicMock()
    database_dao.find_by_id.return_value = MagicMock()

    sql_query_render = MagicMock()
    sql_query_render.render.return_value = rendered_sql

    sql_json_executor = MagicMock()
    sql_json_executor.execute.return_value = SqlJsonExecutionStatus.HAS_RESULTS

    command = _make_command(
        execution_context=execution_context,
        database_dao=database_dao,
        sql_query_render=sql_query_render,
        sql_json_executor=sql_json_executor,
    )
    return command, sql_json_executor, execution_context


@pytest.mark.parametrize(
    "rendered_sql",
    ["", "   ", "-- nothing to run", "/* just a comment */", ";"],
)
@patch("superset.commands.sql_lab.execute.db")
def test_run_sql_json_exec_from_scratch_rejects_statementless_sql(
    mock_db: MagicMock, rendered_sql: str
) -> None:
    """
    Regression: an empty editor, whitespace only, comments only, or a bare
    semicolon contain no executable statements. Such SQL used to flow into
    the limit computation, which indexed the last parsed statement and
    raised ``IndexError``, surfacing as HTTP 500 with the message
    "list index out of range". The command must reject it up front with a
    typed ``INVALID_SQL_ERROR`` and never call the executor.
    """
    command, sql_json_executor, _ = _make_command_with_rendered_sql(rendered_sql)

    with pytest.raises(SupersetErrorException) as excinfo:
        command._run_sql_json_exec_from_scratch()

    assert excinfo.value.error.error_type == SupersetErrorType.INVALID_SQL_ERROR
    assert excinfo.value.status == 400
    sql_json_executor.execute.assert_not_called()


@patch("superset.commands.sql_lab.execute.db")
def test_run_sql_json_exec_from_scratch_allows_comments_with_statement(
    mock_db: MagicMock,
) -> None:
    """Comments alongside a real statement must still execute."""
    command, sql_json_executor, execution_context = _make_command_with_rendered_sql(
        "-- a leading comment\nSELECT 1"
    )
    execution_context.database.db_engine_spec.get_limit_from_sql.return_value = None
    execution_context.limit = 1000

    command._run_sql_json_exec_from_scratch()

    sql_json_executor.execute.assert_called_once()


@patch("superset.commands.sql_lab.execute.db")
def test_run_sql_json_exec_from_scratch_access_denied_precedes_statement_check(
    mock_db: MagicMock,
) -> None:
    """
    Access validation runs before the statement check: a user without
    access to the database gets the access error even for statement-less
    SQL, so the new validation cannot be used to probe databases the
    user cannot access.
    """
    command, sql_json_executor, _ = _make_command_with_rendered_sql("")
    command._access_validator.validate.side_effect = Exception("access denied")  # type: ignore[attr-defined]  # noqa: E501

    with pytest.raises(QueryIsForbiddenToAccessException):
        command._run_sql_json_exec_from_scratch()

    sql_json_executor.execute.assert_not_called()


@patch("superset.commands.sql_lab.execute.db")
def test_run_keeps_the_access_denial_as_forbidden(mock_db: MagicMock) -> None:
    """
    ``run`` lets an access denial through as
    ``QueryIsForbiddenToAccessException``, so the API answers 403, and the
    error keeps the access check's own type and message.
    """
    command, sql_json_executor, _ = _make_command_with_rendered_sql(
        "SELECT * FROM secret_payroll"
    )
    command._query_dao.find_one_or_none.return_value = None  # type: ignore[attr-defined]
    denial = SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
            message="You need access to the following tables: secret_payroll",
            level=ErrorLevel.WARNING,
        )
    )
    command._access_validator.validate.side_effect = denial  # type: ignore[attr-defined]

    with pytest.raises(QueryIsForbiddenToAccessException) as excinfo:
        command.run()

    error = excinfo.value.to_dict()
    assert error["error_type"] == SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR
    assert error["message"] == denial.message
    sql_json_executor.execute.assert_not_called()


@patch("superset.commands.sql_lab.execute.db")
def test_run_wraps_other_access_check_failures(mock_db: MagicMock) -> None:
    """
    A failure of the access check that is not a security denial is still
    wrapped in a plain ``SqlLabException``, so it is not reported as a 403.
    """
    command, sql_json_executor, _ = _make_command_with_rendered_sql(
        "SELECT * FROM sales"
    )
    command._query_dao.find_one_or_none.return_value = None  # type: ignore[attr-defined]
    command._access_validator.validate.side_effect = RuntimeError("unexpected")  # type: ignore[attr-defined]  # noqa: E501

    with pytest.raises(SqlLabException) as excinfo:
        command.run()

    assert not isinstance(excinfo.value, QueryIsForbiddenToAccessException)
    sql_json_executor.execute.assert_not_called()


@patch("superset.commands.sql_lab.execute.db")
def test_run_maps_dbapi_errors_to_400(mock_db: MagicMock) -> None:
    """
    Regression: a DBAPI-level failure (bad database name, expired trial /
    suspended warehouse, auth failure, etc.) is caused by the target
    database or its credentials, not a Superset bug. It used to fall
    through to the generic ``except Exception`` branch, which wraps it in
    a ``SqlLabException`` that defaults to HTTP 500 -- noisy, unactionable
    Sentry alerts for customer-caused errors. It must surface as a 400.
    """
    command, sql_json_executor, execution_context = _make_command_with_rendered_sql(
        "SELECT 1"
    )
    execution_context.database.db_engine_spec.get_limit_from_sql.return_value = None
    execution_context.limit = 1000
    sql_json_executor.execute.side_effect = DBAPIError(
        "SELECT 1", {}, Exception("boom")
    )
    command._query_dao.find_one_or_none.return_value = None  # type: ignore[attr-defined]

    with pytest.raises(SqlLabException) as excinfo:
        command.run()

    assert excinfo.value.status == 400
