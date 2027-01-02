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
Templated SQL is rendered once per request, and the text the access check
parses is exactly the text that is executed (MCP ``execute_sql``, SQL Lab
execute) or estimated (SQL Lab cost estimate).

``raise_for_access`` is replaced by a recorder that runs the same parse step it
runs for a ``sql=`` or ``query=`` check (``process_jinja_sql``, with the same
arguments) and records the text it parses. Execution is replaced by a
recorder that applies the executor's own render step and records the resulting
text. Nothing touches a real table.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastmcp import Client
from flask import current_app
from sqlalchemy.orm.attributes import set_committed_value
from superset_core.queries.types import QueryResult, QueryStatus

import superset.sql.parse as parse_module
from superset.commands.sql_lab.estimate import QueryEstimationCommand
from superset.commands.sql_lab.execute import ExecuteSqlCommand
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.extensions import feature_flag_manager
from superset.jinja_context import context_addons, get_template_processor
from superset.models.core import Database
from superset.models.sql_lab import Query
from superset.sql.execution.executor import SQLExecutor
from superset.sqllab.command_status import SqlJsonExecutionStatus
from superset.sqllab.query_render import SqlQueryRenderImpl
from superset.sqllab.sqllab_execution_context import SqlJsonExecutionContext
from superset.sqllab.validators import CanAccessQueryValidatorImpl
from superset.utils import json

RAW_SQL = "SELECT '{% raw %}{{ 1 + 1 }}{% endraw %}' AS lit, {{ tick() }} AS n"
EXPECTED_RAW_SQL = "SELECT '{{ 1 + 1 }}' AS lit, 1 AS n"
COUNTER_SQL = "SELECT {{ tick() }} AS n"
FIND_DATABASE = "superset.mcp_service.sql_lab.tool.execute_sql.find_database_for_sql"


class Recorder:
    def __init__(self) -> None:
        self.checked: list[str] = []
        self.executed: list[str] = []
        self.ticks = itertools.count(1)
        self.renders = 0

    def tick(self) -> int:
        self.renders += 1
        return next(self.ticks)

    def raise_for_access(self, **kwargs: Any) -> None:
        """Run the parse step ``raise_for_access`` runs for ``sql=`` and
        ``query=`` checks."""
        sql = kwargs.get("sql")
        database = kwargs.get("database")
        if (query := kwargs.get("query")) is not None:
            # A SQL Lab query: ``raise_for_access`` parses the caller's
            # ``rendered_sql``, else a pinned ``executed_sql``, as-is, and
            # otherwise renders ``query.sql`` with ``template_params``.
            sql, database = query.sql, query.database
            rendered_sql = kwargs.get("rendered_sql")
            if rendered_sql is None and query.executed_sql:
                rendered_sql = query.executed_sql
            kwargs = {"template_params": kwargs.get("template_params")}
            if rendered_sql is not None:
                kwargs = {"template_params": None, "rendered_sql": rendered_sql}
        if not sql or database is None:
            return
        original = parse_module.SQLScript
        captured: list[str] = []

        class RecordingScript(original):  # type: ignore[misc, valid-type]
            def __init__(self, script: str, *args: Any, **kw: Any) -> None:
                captured.append(script)
                super().__init__(script, *args, **kw)

        extra: dict[str, Any] = {}
        if "rendered_sql" in kwargs:
            extra["rendered_sql"] = kwargs["rendered_sql"]
        with patch.object(parse_module, "SQLScript", RecordingScript):
            parse_module.process_jinja_sql(
                sql, database, kwargs.get("template_params"), **extra
            )
        self.checked.append(captured[0])


def _recorder(templating: bool) -> Iterator[Recorder]:
    rec = Recorder()
    flags = {
        **(feature_flag_manager._feature_flags or {}),
        "ENABLE_TEMPLATE_PROCESSING": templating,
    }

    addons = dict(current_app.config.get("JINJA_CONTEXT_ADDONS", {}))
    current_app.config["JINJA_CONTEXT_ADDONS"] = {**addons, "tick": rec.tick}
    context_addons.cache_clear()
    with patch.object(feature_flag_manager, "get_feature_flags", return_value=flags):
        yield rec
    current_app.config["JINJA_CONTEXT_ADDONS"] = addons
    context_addons.cache_clear()


@pytest.fixture
def recorder() -> Iterator[Recorder]:
    yield from _recorder(templating=True)


@pytest.fixture
def recorder_templating_off() -> Iterator[Recorder]:
    yield from _recorder(templating=False)


def _database(uri: str = "sqlite://") -> Database:
    return Database(id=1, database_name="invariant_db", sqlalchemy_uri=uri)


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[None]:
    with patch("superset.mcp_service.auth.get_user_from_request") as get_user:
        get_user.return_value = MagicMock(id=1, username="admin")
        yield


async def _run_mcp(rec: Recorder, sql: str, template_params: Any) -> None:
    from superset.mcp_service.app import mcp

    database = _database()

    def fake_execute(sql_text: str, options: Any) -> QueryResult:
        executor = SQLExecutor(database)
        rec.executed.append(executor._render_sql_template(sql_text, options))
        return QueryResult(
            status=QueryStatus.SUCCESS,
            statements=[],
            query_id=None,
            total_execution_time_ms=1.0,
            is_cached=False,
        )

    database.execute = fake_execute  # type: ignore[method-assign, assignment]
    security_manager = MagicMock()
    security_manager.raise_for_access.side_effect = rec.raise_for_access
    request: dict[str, Any] = {"database_id": 1, "sql": sql, "limit": 10}
    if template_params is not None:
        request["template_params"] = template_params
    with (
        patch("superset.security_manager", security_manager),
        patch(FIND_DATABASE) as mock_find_database,
    ):
        mock_find_database.return_value = database
        async with Client(mcp) as client:
            result = await client.call_tool("execute_sql", {"request": request})
    assert result.structured_content["success"] is True, result.structured_content


def _run_estimate(rec: Recorder, sql: str, template_params: dict[str, Any]) -> None:
    database = _database()

    def fake_estimate(
        cls: Any, db: Any, catalog: Any, schema: Any, sql_text: str, source: Any
    ) -> list[dict[str, Any]]:
        rec.executed.append(sql_text)
        return [{"cost": 1}]

    security_manager = MagicMock()
    security_manager.raise_for_access.side_effect = rec.raise_for_access
    with (
        patch("superset.security_manager", security_manager),
        patch("superset.commands.sql_lab.estimate.DatabaseDAO") as dao,
        patch.object(
            SqliteEngineSpec, "estimate_query_cost", classmethod(fake_estimate)
        ),
        patch.object(SqliteEngineSpec, "query_cost_formatter", lambda r: r),
    ):
        dao.find_by_id.return_value = database
        QueryEstimationCommand(
            {
                "database_id": 1,
                "sql": sql,
                "template_params": template_params,
                "catalog": None,
                "schema": None,
            }
        ).run()


def _run_sqllab(
    rec: Recorder,
    sql: str,
    template_params: dict[str, Any],
    database: Database | None = None,
    schema: str | None = None,
) -> None:
    database = database or _database()
    context = SqlJsonExecutionContext(
        {
            "database_id": 1,
            "sql": sql,
            "templateParams": json.dumps(template_params),
            "queryLimit": 10,
            "client_id": "render_once",
            "schema": schema,
        }
    )
    create_query = context.create_query

    def create_query_with_database() -> Query:
        query = create_query()
        query.id = 1
        set_committed_value(query, "database", database)
        return query

    context.create_query = create_query_with_database  # type: ignore[method-assign]
    database_dao = MagicMock()
    database_dao.find_by_id.return_value = database

    def fake_execute(
        execution_context: Any, rendered_query: str, log_params: Any
    ) -> SqlJsonExecutionStatus:
        # ``get_sql_results`` runs ``rendered_query`` as given; it does not
        # render the template again.
        rec.executed.append(rendered_query)
        return SqlJsonExecutionStatus.HAS_RESULTS

    sql_json_executor = MagicMock()
    sql_json_executor.execute.side_effect = fake_execute
    security_manager = MagicMock()
    security_manager.raise_for_access.side_effect = rec.raise_for_access
    command = ExecuteSqlCommand(
        execution_context=context,
        query_dao=MagicMock(),
        database_dao=database_dao,
        access_validator=CanAccessQueryValidatorImpl(),
        sql_query_render=SqlQueryRenderImpl(get_template_processor),
        sql_json_executor=sql_json_executor,
        execution_context_convertor=MagicMock(),
        sqllab_ctas_no_limit_flag=False,
    )
    with (
        patch("superset.sqllab.validators.security_manager", security_manager),
        patch("superset.commands.sql_lab.execute.db"),
    ):
        command._run_sql_json_exec_from_scratch()


def _assert_check_matches_execution(rec: Recorder) -> None:
    assert len(rec.executed) == 1, rec.executed
    assert rec.checked, "access check never parsed any SQL"
    for checked in rec.checked:
        assert checked == rec.executed[0], (
            f"access check parsed {checked!r} but ran {rec.executed[0]!r}"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("template_params", [None, {"x": 1}])
async def test_mcp_execute_sql_check_text_equals_executed_text(
    recorder: Recorder, template_params: Any
) -> None:
    """Rendered output that still looks like Jinja is executed as-is without a
    second render, so the access check parses the exact first-render text."""
    await _run_mcp(recorder, RAW_SQL, template_params)
    _assert_check_matches_execution(recorder)
    assert recorder.executed == [EXPECTED_RAW_SQL]
    assert recorder.renders == 1


@pytest.mark.parametrize("template_params", [{}, {"x": 1}])
def test_estimate_check_text_equals_estimated_text(
    recorder: Recorder, template_params: dict[str, Any]
) -> None:
    """The estimate checks and estimates the same rendered text, including
    when ``template_params`` is empty."""
    _run_estimate(recorder, RAW_SQL, template_params)
    _assert_check_matches_execution(recorder)
    assert recorder.executed == [EXPECTED_RAW_SQL]
    assert recorder.renders == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("template_params", [None, {"x": 1}])
async def test_mcp_execute_sql_renders_once(
    recorder: Recorder, template_params: Any
) -> None:
    """A template whose output changes on every render is rendered once, and
    that one output is what is checked and executed."""
    await _run_mcp(recorder, COUNTER_SQL, template_params)
    _assert_check_matches_execution(recorder)
    assert recorder.renders == 1, (
        f"template rendered {recorder.renders} times; "
        f"checked={recorder.checked!r} executed={recorder.executed!r}"
    )


@pytest.mark.parametrize("template_params", [{}, {"x": 1}])
def test_estimate_renders_once(
    recorder: Recorder, template_params: dict[str, Any]
) -> None:
    """A template whose output changes on every render is rendered once, and
    that one output is what is checked and estimated."""
    _run_estimate(recorder, COUNTER_SQL, template_params)
    _assert_check_matches_execution(recorder)
    assert recorder.renders == 1, (
        f"template rendered {recorder.renders} times; "
        f"checked={recorder.checked!r} executed={recorder.executed!r}"
    )


@pytest.mark.parametrize("template_params", [{}, {"x": 1}])
def test_sqllab_execute_check_text_equals_executed_text(
    recorder: Recorder, template_params: dict[str, Any]
) -> None:
    """SQL Lab checks and executes the same rendered text."""
    _run_sqllab(recorder, RAW_SQL, template_params)
    _assert_check_matches_execution(recorder)
    assert recorder.executed == [EXPECTED_RAW_SQL]
    assert recorder.renders == 1


@pytest.mark.parametrize("template_params", [{}, {"x": 1}])
def test_sqllab_execute_renders_once(
    recorder: Recorder, template_params: dict[str, Any]
) -> None:
    """A template whose output changes on every render is rendered once in SQL
    Lab, and that one output is what is checked and executed."""
    _run_sqllab(recorder, COUNTER_SQL, template_params)
    _assert_check_matches_execution(recorder)
    assert recorder.renders == 1, (
        f"template rendered {recorder.renders} times; "
        f"checked={recorder.checked!r} executed={recorder.executed!r}"
    )


ARRAY_LITERAL_SQL = "SELECT '{{1,2},{3,4}}' AS a"


@pytest.mark.asyncio
async def test_mcp_execute_sql_templating_off_runs_jinja_like_literals(
    recorder_templating_off: Recorder,
) -> None:
    """With templating off, SQL that only looks like Jinja is plain SQL: it is
    checked and executed unchanged rather than refused as a template."""
    await _run_mcp(recorder_templating_off, ARRAY_LITERAL_SQL, None)
    _assert_check_matches_execution(recorder_templating_off)
    assert recorder_templating_off.executed == [ARRAY_LITERAL_SQL]


def test_estimate_templating_off_runs_jinja_like_literals(
    recorder_templating_off: Recorder,
) -> None:
    """With templating off, the estimate checks and estimates SQL that only
    looks like Jinja unchanged."""
    _run_estimate(recorder_templating_off, ARRAY_LITERAL_SQL, {})
    _assert_check_matches_execution(recorder_templating_off)
    assert recorder_templating_off.executed == [ARRAY_LITERAL_SQL]


def test_sqllab_execute_templating_off_runs_jinja_like_literals(
    recorder_templating_off: Recorder,
) -> None:
    """With templating off, SQL Lab checks and executes SQL that only looks
    like Jinja unchanged."""
    _run_sqllab(recorder_templating_off, ARRAY_LITERAL_SQL, {})
    _assert_check_matches_execution(recorder_templating_off)
    assert recorder_templating_off.executed == [ARRAY_LITERAL_SQL]


PRESTO_URI = "presto://localhost:8080/hive/default"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t WHERE ds = '{{ presto['latest_partition']('secret.t') }}'",
        (
            "{% set lp = presto.latest_partition %}"
            "SELECT * FROM t WHERE ds = '{{ lp('secret.t') }}'"
        ),
    ],
    ids=["subscript", "set-alias"],
)
def test_sqllab_execute_refuses_partition_macros_it_did_not_check(
    recorder: Recorder, sql: str
) -> None:
    """A partition macro call SQL Lab could not read from the template before
    rendering is refused when it runs, before it queries its table."""
    from superset.db_engine_specs.presto import PrestoEngineSpec
    from superset.exceptions import SupersetParseError

    jinja_security_manager = MagicMock()
    jinja_security_manager.can_access_database.return_value = False
    with (
        patch("superset.jinja_context.security_manager", new=jinja_security_manager),
        patch.object(PrestoEngineSpec, "latest_partition") as latest_partition,
        pytest.raises(SupersetParseError),
    ):
        _run_sqllab(recorder, sql, {}, database=_database(PRESTO_URI))

    latest_partition.assert_not_called()
    assert recorder.executed == []


def test_sqllab_execute_runs_partition_macros_it_checked(recorder: Recorder) -> None:
    """A partition macro call SQL Lab read from the template and checked runs,
    reading the table in the selected schema."""
    from superset.db_engine_specs.presto import PrestoEngineSpec
    from superset.sql.parse import Table

    jinja_security_manager = MagicMock()
    jinja_security_manager.can_access_database.return_value = False
    sql = "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('t') }}'"
    with (
        patch("superset.jinja_context.security_manager", new=jinja_security_manager),
        patch.object(
            PrestoEngineSpec,
            "latest_partition",
            return_value=(["ds"], ["2024-01-01"]),
        ) as latest_partition,
    ):
        _run_sqllab(
            recorder, sql, {}, database=_database(PRESTO_URI), schema="analytics"
        )

    # The partition macro table is checked before rendering (no rendered text
    # yet), then the rendered text is checked and executed.
    assert recorder.executed == ["SELECT * FROM t WHERE ds = '2024-01-01'"]
    assert recorder.checked == ["", recorder.executed[0]]
    assert latest_partition.call_args.kwargs["table"] == Table("t", "analytics", "hive")
