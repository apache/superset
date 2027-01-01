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

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask_babel import lazy_gettext
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm.session import Session

from superset.commands.sql_lab.execute import ExecuteSqlCommand
from superset.common.db_query_status import QueryStatus
from superset.daos.query import QueryDAO
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetErrorException,
    SupersetErrorsException,
    SupersetSecurityException,
)
from superset.models.sql_lab import Query
from superset.sqllab.command_status import SqlJsonExecutionStatus
from superset.sqllab.exceptions import (
    QueryIsForbiddenToAccessException,
    SqlLabException,
)
from superset.sqllab.query_render import SqlQueryRenderException
from superset.sqllab.sql_json_executer import ASynchronousSqlJsonExecutor


@pytest.fixture
def session_engine(tmp_path: Path) -> Iterator[Engine]:
    """
    A file database, so another session has a connection of its own: with an
    in-memory one, every session of the test shares a single connection.
    """
    # A short busy timeout turns a leaked write lock into a fast failure.
    engine = create_engine(
        f"sqlite:///{tmp_path / 'metadata.db'}", connect_args={"timeout": 1}
    )
    yield engine
    engine.dispose()


def _make_command(**overrides: Any) -> ExecuteSqlCommand:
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


# ---------------------------------------------------------------------------
# A query that fails to run is saved as FAILED, although ``@transaction()``
# on ``run`` rolls the session back when the failure is raised
# ---------------------------------------------------------------------------


def _make_command_with_saved_query(
    mocker: MockerFixture, session: Session
) -> tuple[ExecuteSqlCommand, Query]:
    """
    A command on the real ``QueryDAO`` and the in-memory session, whose query
    is a real row, so a test can read back what was committed.
    """
    Query.__table__.create(session.get_bind())
    query = Query(
        client_id="failing",
        user_id=7,
        database_id=1,
        sql="SELECT 1",
        limit=1000,
        status=QueryStatus.PENDING,
    )
    mocker.patch.object(QueryDAO, "find_one_or_none", return_value=None)

    execution_context = MagicMock()
    execution_context.template_params = {}
    execution_context.select_as_cta = False
    execution_context.limit = 1000
    execution_context.database.db_engine_spec.engine = "sqlite"
    execution_context.database.db_engine_spec.get_limit_from_sql.return_value = 10
    execution_context.create_query.return_value = query
    execution_context.query = query

    database_dao = MagicMock()
    database_dao.find_by_id.return_value = MagicMock()

    sql_query_render = MagicMock()
    sql_query_render.render.return_value = "SELECT 1"

    sql_json_executor = MagicMock()
    sql_json_executor.execute.return_value = SqlJsonExecutionStatus.HAS_RESULTS

    command = _make_command(
        execution_context=execution_context,
        query_dao=QueryDAO(),
        database_dao=database_dao,
        sql_query_render=sql_query_render,
        sql_json_executor=sql_json_executor,
    )
    return command, query


def _read_saved(session: Session, *columns: Any) -> Any:
    """Read the committed values of the test's one query row."""
    session.rollback()
    session.expire_all()
    row = session.query(*columns).filter(Query.client_id == "failing").one()
    return row[0] if len(columns) == 1 else tuple(row)


def test_run_saves_failed_status_when_the_render_fails(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A template that fails to render leaves the saved query ``failed``. The
    status used to be set without a commit and rolled back with the rest of
    the session, so the saved row stayed ``pending``.
    """
    command, _ = _make_command_with_saved_query(mocker, session)
    command._sql_query_render.render.side_effect = ValueError("bad template")  # type: ignore[attr-defined]

    with pytest.raises(SqlLabException):
        command.run()

    assert _read_saved(session, Query.status) == QueryStatus.FAILED
    command._sql_json_executor.execute.assert_not_called()  # type: ignore[attr-defined]


def test_run_saves_failed_status_when_access_is_refused(
    mocker: MockerFixture, session: Session
) -> None:
    """A query refused by the access check is saved as ``failed`` as well."""
    command, _ = _make_command_with_saved_query(mocker, session)
    command._access_validator.validate.side_effect = SupersetSecurityException(  # type: ignore[attr-defined]
        SupersetError(
            error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
            message="You need access to the following tables: secret_payroll",
            level=ErrorLevel.WARNING,
        )
    )

    with pytest.raises(QueryIsForbiddenToAccessException):
        command.run()

    assert _read_saved(session, Query.status) == QueryStatus.FAILED
    command._sql_json_executor.execute.assert_not_called()  # type: ignore[attr-defined]


def test_run_discards_pending_work_before_saving_the_failed_status(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A query that fails after its limit was recomputed, but before it is
    dispatched, is saved as ``failed`` with the limit it was created with.
    """
    command, query = _make_command_with_saved_query(mocker, session)

    def render(_: Any) -> str:
        query.tmp_table_name = "left_by_the_render"
        return "SELECT 1"

    command._sql_query_render.render.side_effect = render  # type: ignore[attr-defined]
    real_commit = session.commit
    commits: list[int] = []

    def commit() -> None:
        commits.append(1)
        if len(commits) == 2:
            # The commit before the dispatch: the limit is pending here.
            assert query.limit == 10
            raise RuntimeError("failed before the dispatch")
        real_commit()

    mocker.patch.object(session, "commit", side_effect=commit)

    with pytest.raises(SqlLabException):
        command.run()

    assert _read_saved(session, Query.status, Query.limit, Query.tmp_table_name) == (
        QueryStatus.FAILED,
        1000,
        None,
    )
    command._sql_json_executor.execute.assert_not_called()  # type: ignore[attr-defined]


def test_run_saves_the_failure_the_executor_set_on_the_query(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The asynchronous executor sets the status, the message and the errors on
    the query and raises without committing; all three are saved.
    """
    command, query = _make_command_with_saved_query(mocker, session)

    def execute(*args: Any, **kwargs: Any) -> None:
        query.set_extra_json_key("errors", [{"message": "no worker"}])
        query.status = QueryStatus.FAILED
        query.error_message = "Failed to start remote query on a worker."
        raise SupersetErrorException(
            SupersetError(
                message="Failed to start remote query on a worker.",
                error_type=SupersetErrorType.ASYNC_WORKERS_ERROR,
                level=ErrorLevel.ERROR,
            )
        )

    command._sql_json_executor.execute.side_effect = execute  # type: ignore[attr-defined]

    with pytest.raises(SupersetErrorException):
        command.run()

    status, error_message, limit = _read_saved(
        session, Query.status, Query.error_message, Query.limit
    )
    assert status == QueryStatus.FAILED
    assert error_message == "Failed to start remote query on a worker."
    assert limit == 10
    saved = session.query(Query).filter(Query.client_id == "failing").one()
    assert saved.extra["errors"] == [{"message": "no worker"}]


@pytest.mark.parametrize(
    "ended_with",
    [QueryStatus.TIMED_OUT, QueryStatus.STOPPED, QueryStatus.FAILED],
)
def test_run_keeps_the_status_the_executor_committed(
    mocker: MockerFixture, session: Session, ended_with: QueryStatus
) -> None:
    """
    An executor that committed the query's outcome itself before raising
    keeps it: the status is not replaced by ``failed``.
    """
    command, query = _make_command_with_saved_query(mocker, session)

    def execute(*args: Any, **kwargs: Any) -> None:
        query.status = ended_with
        query.error_message = "recorded by the executor"
        session.commit()
        raise RuntimeError("the executor failed")

    command._sql_json_executor.execute.side_effect = execute  # type: ignore[attr-defined]

    with pytest.raises(SqlLabException):
        command.run()

    assert _read_saved(session, Query.status, Query.error_message) == (
        ended_with,
        "recorded by the executor",
    )


def _record_elsewhere_before_next_update(
    engine: Engine, status: QueryStatus
) -> Callable[[], bool]:
    """
    Let another session commit an outcome just before the next ``UPDATE``.

    That is the latest point at which the command can still have read the row
    as unfinished and be about to write its own outcome.

    :returns: A callable telling whether the other session has committed
    """
    committed = False

    def commit_first(*args: Any) -> None:
        nonlocal committed
        if committed or not args[2].startswith('UPDATE "query" '):
            return
        committed = True
        with Session(bind=engine) as other_session:
            other_session.query(Query).filter(Query.client_id == "failing").update(
                {Query.status: status, Query.error_message: "recorded elsewhere"},
                synchronize_session=False,
            )
            other_session.commit()

    event.listen(engine, "before_cursor_execute", commit_first)
    return lambda: committed


@pytest.mark.parametrize(
    "recorded",
    [
        QueryStatus.STOPPED,
        QueryStatus.SUCCESS,
        QueryStatus.TIMED_OUT,
        QueryStatus.FAILED,
    ],
)
@pytest.mark.parametrize("failure", ["before_dispatch", "staged_by_executor"])
def test_run_keeps_an_outcome_another_session_committed_first(
    mocker: MockerFixture,
    session: Session,
    session_engine: Engine,
    failure: str,
    recorded: QueryStatus,
) -> None:
    """
    An outcome that another session commits after this one last read the row is
    kept whole, whether the query failed before its dispatch or the executor
    already set its own failure on the query.
    """
    command, query = _make_command_with_saved_query(mocker, session)
    other_session_committed: list[Callable[[], bool]] = []

    def fail(*args: Any, **kwargs: Any) -> None:
        if failure == "staged_by_executor":
            query.set_extra_json_key("errors", [{"message": "no worker"}])
            query.status = QueryStatus.FAILED
            query.error_message = "Failed to start remote query on a worker."
        other_session_committed.append(
            _record_elsewhere_before_next_update(session_engine, recorded)
        )
        raise ValueError("the query could not be run")

    if failure == "before_dispatch":
        command._sql_query_render.render.side_effect = fail  # type: ignore[attr-defined]
    else:
        command._sql_json_executor.execute.side_effect = fail  # type: ignore[attr-defined]

    with pytest.raises(SqlLabException):
        command.run()

    assert other_session_committed[0]()
    assert _read_saved(session, Query.status, Query.error_message) == (
        recorded,
        "recorded elsewhere",
    )
    assert "errors" not in query.extra


def test_run_saves_failed_status_when_the_executor_recorded_nothing(
    mocker: MockerFixture, session: Session
) -> None:
    """An executor that raises without recording an outcome leaves ``failed``."""
    command, _ = _make_command_with_saved_query(mocker, session)
    command._sql_json_executor.execute.side_effect = RuntimeError("the executor failed")  # type: ignore[attr-defined]

    with pytest.raises(SqlLabException):
        command.run()

    assert _read_saved(session, Query.status) == QueryStatus.FAILED


def test_run_raises_the_original_error_when_the_status_cannot_be_saved(
    mocker: MockerFixture, session: Session
) -> None:
    """
    A database error while saving the status does not replace the error that
    failed the query.
    """
    command, _ = _make_command_with_saved_query(mocker, session)
    command._sql_query_render.render.side_effect = ValueError("bad template")  # type: ignore[attr-defined]
    real_commit = session.commit

    def commit() -> None:
        # The first commit saves the new query, the second one the status.
        if mock_commit.call_count == 2:
            raise OperationalError(
                "UPDATE query", {}, Exception("the database is gone")
            )
        real_commit()

    mock_commit = mocker.patch.object(session, "commit", side_effect=commit)

    with pytest.raises(SqlLabException) as excinfo:
        command.run()

    assert mock_commit.call_count == 2
    assert isinstance(excinfo.value.__cause__, ValueError)
    command._sql_json_executor.execute.assert_not_called()  # type: ignore[attr-defined]


def test_run_saves_the_errors_of_a_failed_render(
    mocker: MockerFixture, session: Session
) -> None:
    """
    The saved row has the errors the API answers with, since a polling update
    in SQL Lab replaces those with the ones it finds on the row.
    """
    command, _ = _make_command_with_saved_query(mocker, session)
    command._sql_query_render.render.side_effect = SqlQueryRenderException(  # type: ignore[attr-defined]
        sql_json_execution_context=command._execution_context,
        error_type=SupersetErrorType.MISSING_TEMPLATE_PARAMS_ERROR,
        reason_message="The parameter ds in your query is undefined.",
        suggestion_help_msg="Check your template parameters.",
        extra={"undefined_parameters": ["ds"]},
    )

    with pytest.raises(SqlQueryRenderException) as excinfo:
        command.run()

    saved_message = _read_saved(session, Query.error_message)
    saved = session.query(Query).filter(Query.client_id == "failing").one()
    assert "The parameter ds in your query is undefined." in saved_message
    assert saved.extra["errors"] == [excinfo.value.to_dict()]
    assert saved.extra["errors"][0]["extra"] == {"undefined_parameters": ["ds"]}


def test_run_saves_the_errors_of_a_refused_access_check(
    mocker: MockerFixture, session: Session
) -> None:
    """A refused access check saves its own message, type and link."""
    command, _ = _make_command_with_saved_query(mocker, session)
    message = "You need access to the following tables: sales"
    command._access_validator.validate.side_effect = SupersetSecurityException(  # type: ignore[attr-defined]
        SupersetError(
            error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
            message=message,
            level=ErrorLevel.WARNING,
            extra={"link": "https://example.org/access"},
        )
    )

    with pytest.raises(QueryIsForbiddenToAccessException) as excinfo:
        command.run()

    assert _read_saved(session, Query.error_message) == message
    saved = session.query(Query).filter(Query.client_id == "failing").one()
    assert saved.extra["errors"] == [excinfo.value.to_dict()]
    assert saved.extra["errors"][0]["extra"]["link"] == "https://example.org/access"


def test_run_saves_the_errors_of_a_query_without_statements(
    mocker: MockerFixture, session: Session
) -> None:
    """An error with a ``SupersetError`` of its own is saved in full."""
    command, _ = _make_command_with_saved_query(mocker, session)
    command._sql_query_render.render.return_value = "-- nothing to run"  # type: ignore[attr-defined]

    with pytest.raises(SupersetErrorException) as excinfo:
        command.run()

    assert _read_saved(session, Query.error_message) == excinfo.value.error.message
    saved = session.query(Query).filter(Query.client_id == "failing").one()
    assert [
        (error["error_type"], error["level"]) for error in saved.extra["errors"]
    ] == [(SupersetErrorType.INVALID_SQL_ERROR, ErrorLevel.ERROR)]


def test_run_saves_every_error_of_an_executor_that_recorded_nothing(
    mocker: MockerFixture, session: Session
) -> None:
    """Several errors are all saved, with lazy translations resolved."""
    command, _ = _make_command_with_saved_query(mocker, session)
    command._sql_json_executor.execute.side_effect = SupersetErrorsException(  # type: ignore[attr-defined]
        [
            SupersetError(
                message=message,
                error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                level=ErrorLevel.ERROR,
            )
            for message in ("first", lazy_gettext("second"))
        ]
    )

    with pytest.raises(SupersetErrorsException):
        command.run()

    assert _read_saved(session, Query.error_message) == "first\nsecond"
    saved = session.query(Query).filter(Query.client_id == "failing").one()
    assert [error["message"] for error in saved.extra["errors"]] == ["first", "second"]


def test_run_saves_the_error_the_api_answers_with_for_an_unexpected_failure(
    mocker: MockerFixture, session: Session
) -> None:
    """An exception that ``run`` wraps is saved as it is answered."""
    command, _ = _make_command_with_saved_query(mocker, session)
    command._sql_query_render.render.side_effect = ValueError("bad template")  # type: ignore[attr-defined]
    command._execution_context.get_query_details.return_value = "query 'SELECT 1'"  # type: ignore[attr-defined]

    with pytest.raises(SqlLabException) as excinfo:
        command.run()

    assert _read_saved(session, Query.error_message) == (
        "Failed to execute query 'SELECT 1': bad template"
    )
    saved = session.query(Query).filter(Query.client_id == "failing").one()
    assert saved.extra["errors"] == [excinfo.value.to_dict()]


def test_run_keeps_a_running_query_when_its_task_cannot_be_forgotten(
    mocker: MockerFixture, session: Session, session_engine: Engine
) -> None:
    """
    A worker can commit ``running`` before the executor forgets the task. A
    failure to forget it leaves that query alone: marked as failed, it could
    not be stopped any more.
    """
    command, _ = _make_command_with_saved_query(mocker, session)

    def delay(*args: Any, **kwargs: Any) -> MagicMock:
        with Session(bind=session_engine) as worker_session:
            worker_session.query(Query).filter(Query.client_id == "failing").update(
                {Query.status: QueryStatus.RUNNING}, synchronize_session=False
            )
            worker_session.commit()
        task = MagicMock()
        task.forget.side_effect = ConnectionError("the result backend is gone")
        return task

    get_sql_results = MagicMock()
    get_sql_results.delay.side_effect = delay
    command._sql_json_executor = ASynchronousSqlJsonExecutor(
        QueryDAO(), get_sql_results
    )
    mocker.patch("superset.sqllab.sql_json_executer.get_username", return_value="user")
    mocker.patch.object(QueryDAO, "save_metadata")

    result = command.run()

    assert result["status"] == SqlJsonExecutionStatus.QUERY_IS_RUNNING
    assert _read_saved(session, Query.status, Query.error_message) == (
        QueryStatus.RUNNING,
        None,
    )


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
