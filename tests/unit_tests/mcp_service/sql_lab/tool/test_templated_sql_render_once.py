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
from typing import Any, Iterator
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

RAW_SQL = "SELECT '{% raw %}{{ 1 + 1 }}{% endraw %}'"
COUNTER_SQL = "SELECT {{ tick() }} AS n"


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


@pytest.fixture
def recorder() -> Iterator[Recorder]:
    rec = Recorder()
    original = feature_flag_manager.is_feature_enabled

    def flags(name: str, *args: Any, **kwargs: Any) -> bool:
        if name == "ENABLE_TEMPLATE_PROCESSING":
            return True
        return original(name, *args, **kwargs)

    addons = dict(current_app.config.get("JINJA_CONTEXT_ADDONS", {}))
    current_app.config["JINJA_CONTEXT_ADDONS"] = {**addons, "tick": rec.tick}
    context_addons.cache_clear()
    with patch.object(feature_flag_manager, "is_feature_enabled", side_effect=flags):
        yield rec
    current_app.config["JINJA_CONTEXT_ADDONS"] = addons
    context_addons.cache_clear()


def _database() -> Database:
    return Database(id=1, database_name="invariant_db", sqlalchemy_uri="sqlite://")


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
        rec.executed.append(
            executor._render_sql_template(sql_text, options.template_params)
        )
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
        patch("superset.db") as mock_db,
    ):
        mock_db.session.query.return_value.filter_by.return_value.first.return_value = (  # noqa: E501
            database
        )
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


def _run_sqllab(rec: Recorder, sql: str, template_params: dict[str, Any]) -> None:
    database = _database()
    context = SqlJsonExecutionContext(
        {
            "database_id": 1,
            "sql": sql,
            "templateParams": json.dumps(template_params),
            "queryLimit": 10,
            "client_id": "render_once",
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
    """Rendered output that still looks like Jinja is executed as-is, so the
    access check has to parse it as-is too rather than render it again."""
    await _run_mcp(recorder, RAW_SQL, template_params)
    _assert_check_matches_execution(recorder)


@pytest.mark.parametrize("template_params", [{}, {"x": 1}])
def test_estimate_check_text_equals_estimated_text(
    recorder: Recorder, template_params: dict[str, Any]
) -> None:
    """The estimate checks and estimates the same rendered text, including
    when ``template_params`` is empty."""
    _run_estimate(recorder, RAW_SQL, template_params)
    _assert_check_matches_execution(recorder)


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
