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
"""Real blocking SQL at the MCP boundary must not monopolize its event loop."""

import asyncio
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager, ExitStack
from contextvars import Context, ContextVar
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from flask import current_app, g
from pydantic import BaseModel
from sqlalchemy import text

from superset.extensions import db
from superset.mcp_service.auth import mcp_auth_hook
from superset.mcp_service.session_scope import install_mcp_session_scoping


class SleepRequest(BaseModel):
    """Small tool contract used to exercise the production auth/runtime wrapper."""

    timeout: float = 0.2
    delay: float = 1.0


@pytest.fixture(params=["chart", "sql_lab", "sync_chart", "sync_sql_lab"])
def server(app: Any, request: pytest.FixtureRequest) -> Iterator[FastMCP]:
    """Use the real transport and auth wrapper, mocking only user resolution."""
    app.config["MCP_TOOL_WORKERS"] = 2
    install_mcp_session_scoping()
    mcp = FastMCP("worker regression")

    path = request.param.removeprefix("sync_")

    def sleep_query(request: SleepRequest) -> str:
        """Exercise the real chart/SQL Lab executor with a sleeping SQL function."""
        from superset.models.core import Database
        from superset.sql.execution.executor import SQLExecutor
        from superset.sql.parse import SQLScript

        database = Database(database_name="worker-test", sqlalchemy_uri="sqlite://")

        @contextmanager
        def connection(**kwargs: Any) -> Iterator[sqlite3.Connection]:
            """Create and close the warehouse connection on its owning thread."""
            conn = sqlite3.connect(":memory:")
            try:
                conn.create_function("sleep", 1, time.sleep)
                yield conn
            finally:
                conn.close()

        with (
            patch.object(database, "get_raw_connection", side_effect=connection),
            # The run's Query is a double: skip the metadata publication.
            patch(
                "superset.sql.execution.utils.commit_query_unless_stopped",
                return_value=True,
            ),
        ):
            sql = f"SELECT sleep({request.delay})"
            if path == "chart":
                database.get_df(sql)
            else:
                script = SQLScript(sql, "sqlite")
                SQLExecutor(database)._execute_statements(
                    script,
                    script,
                    None,
                    None,
                    Mock(progress=0, schema=None, limit=None),
                )
        return "finished"

    async def async_sleep_query(request: SleepRequest) -> str:
        """Exercise an async tool that calls synchronous warehouse APIs."""
        return sleep_query(request)

    async def quick_query() -> str:
        """A second request must finish while the first is inside DBAPI."""
        return "quick"

    with patch("superset.mcp_service.auth._setup_user_context", return_value=None):
        query = sleep_query if request.param.startswith("sync_") else async_sleep_query
        mcp.tool(mcp_auth_hook(query), name="sleep_query")
        mcp.tool(mcp_auth_hook(quick_query))
        yield mcp


@pytest.mark.asyncio
@pytest.mark.parametrize("configured, expected", [(None, 17), (90, 90), (5, 5)])
async def test_analytics_timeout_by_registered_name(
    app: Any, configured: int | None, expected: int
) -> None:
    from superset.mcp_service.sql_lab.schemas import ExecuteSqlRequest
    from superset.mcp_service.worker import active_call

    async def query_dataset(request: Any = None) -> float:
        call = active_call()
        assert call is not None
        return call.seconds

    with (
        patch.dict(
            app.config, SQLLAB_TIMEOUT=17, MCP_ANALYTICS_TIMEOUT_SECONDS=configured
        ),
        patch("superset.mcp_service.auth._setup_user_context", return_value=None),
    ):
        for name in ("query_dataset", "get_chart_data"):
            read = mcp_auth_hook(query_dataset, tool_name=name)
            assert await read(request=SleepRequest(timeout=999)) == expected
            extension = mcp_auth_hook(
                query_dataset, tool_name=f"extensions.org.demo.{name}"
            )
            assert await extension() == 17
        assert await mcp_auth_hook(query_dataset)() == 17
        assert await mcp_auth_hook(query_dataset, tool_name="get_chart_sql")() == 17
        execute = mcp_auth_hook(query_dataset, tool_name="execute_sql")
        sql = ExecuteSqlRequest(database_id=1, sql="SELECT 1")
        assert await execute(sql) == 30
        assert await execute(request=sql.model_copy(update={"timeout": 42})) == 42


@pytest.mark.asyncio
@pytest.mark.parametrize("configured, expected", [(None, 17), (90, 90)])
async def test_analytics_timeout_through_call_tool(
    app: Any, configured: int | None, expected: int
) -> None:
    """Use the registered tool and proxy, stopping before warehouse I/O."""
    from superset.mcp_service.app import mcp
    from superset.mcp_service.dataset.schemas import QueryDatasetResponse
    from superset.mcp_service.server import _apply_tool_search_transform
    from superset.mcp_service.worker import active_call

    observed: list[float] = []

    async def result(request: Any, ctx: Any) -> QueryDatasetResponse:
        call = active_call()
        assert call is not None
        observed.append(call.seconds)
        return QueryDatasetResponse(dataset_id=request.dataset_id, dataset_name="demo")

    server = FastMCP("analytics timeout")
    tool = await mcp.get_tool("query_dataset")
    assert tool is not None
    server.add_tool(tool)
    _apply_tool_search_transform(server, {"strategy": "bm25"})
    request = {
        "dataset_id": 1,
        "columns": ["city"],
        "cache_timeout": 600,
        "timeout": 999,
    }
    with (
        patch.dict(
            app.config, SQLLAB_TIMEOUT=17, MCP_ANALYTICS_TIMEOUT_SECONDS=configured
        ),
        patch("superset.mcp_service.auth._setup_user_context", return_value=None),
        patch(
            "superset.mcp_service.dataset.tool.query_dataset._finalized_query_dataset",
            result,
        ),
    ):
        async with Client(server) as client:
            await client.call_tool(
                "call_tool",
                {"name": "query_dataset", "arguments": {"request": request}},
            )
        assert observed == [expected]


@pytest.mark.asyncio
async def test_analytics_timeout_without_app_context(app: Any) -> None:
    """Standalone calls read and validate the Flask singleton's config."""
    from superset.mcp_service.worker import active_call

    async def read() -> float:
        call = active_call()
        assert call is not None
        return call.seconds

    tool = mcp_auth_hook(read, tool_name="get_chart_data")
    with (
        patch.dict(app.config, MCP_ANALYTICS_TIMEOUT_SECONDS=45),
        patch("superset.mcp_service.flask_singleton.get_flask_app", return_value=app),
        patch("superset.mcp_service.auth._setup_user_context", return_value=None),
    ):
        assert await Context().run(asyncio.create_task, tool()) == 45
        app.config.pop("MCP_ANALYTICS_TIMEOUT_SECONDS")
        app.config.pop("SQLLAB_TIMEOUT", None)
        assert await Context().run(asyncio.create_task, tool()) == 30
        app.config["MCP_ANALYTICS_TIMEOUT_SECONDS"] = 0
        with pytest.raises(ValueError, match="MCP_ANALYTICS_TIMEOUT_SECONDS"):
            await Context().run(asyncio.create_task, tool())


@pytest.mark.asyncio
async def test_nested_analytics_read_keeps_outer_deadline(app: Any) -> None:
    from superset.mcp_service.worker import active_call, run_in_worker

    async def deadline() -> float:
        call = active_call()
        assert call is not None
        return call.deadline

    async def outer() -> None:
        original = await deadline()
        assert await mcp_auth_hook(deadline, tool_name="get_chart_data")() == original
        assert await deadline() == original

    with (
        patch.dict(app.config, MCP_ANALYTICS_TIMEOUT_SECONDS=90),
        patch("superset.mcp_service.auth._setup_user_context", return_value=None),
    ):
        await run_in_worker(outer, (), {}, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_abandoned_analytics_read_retains_slot(app: Any, cancel: bool) -> None:
    from superset.mcp_service.worker import active_call, WorkerPool

    pool = WorkerPool(1)
    entered = threading.Event()
    abandoned = threading.Event()
    release = threading.Event()

    async def blocked() -> None:
        call = active_call()
        assert call is not None
        call.on_abandon(abandoned.set)
        entered.set()
        release.wait(5)

    read = mcp_auth_hook(blocked, tool_name="get_chart_data")
    try:
        with (
            patch.dict(app.config, SQLLAB_TIMEOUT=3, MCP_ANALYTICS_TIMEOUT_SECONDS=1),
            patch("superset.mcp_service.auth._setup_user_context", return_value=None),
            patch("superset.mcp_service.worker._get_pool", return_value=pool),
        ):
            task = asyncio.create_task(read())
            assert await asyncio.to_thread(entered.wait, 2)
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(ToolError, match="timed out after 1 seconds"):
                    await task
            assert abandoned.is_set()
            with pytest.raises(ToolError, match="MCP server busy"):
                await read()
    finally:
        release.set()
        await asyncio.to_thread(pool.executor.shutdown)
        pool.cancellations.shutdown()


@pytest.mark.asyncio
async def test_sleeping_query_returns_at_tool_deadline(server: FastMCP) -> None:
    """On master the call succeeds only after the whole one-second SQL sleep."""
    async with Client(server) as client:
        started = time.monotonic()
        with pytest.raises(ToolError, match="timed out after 0.2 seconds"):
            await client.call_tool("sleep_query", {"request": {}})
        assert 0.15 <= time.monotonic() - started < 0.7
    # Let the abandoned DBAPI call finish before fixture/context teardown.
    await asyncio.sleep(1.05)


@pytest.mark.asyncio
async def test_deadline_reply_names_the_recorded_query(app: Any) -> None:
    """A run recorded before the deadline is named in the timeout reply."""
    from superset.sql.execution.cancellation import report_query_recorded

    app.config["MCP_TOOL_WORKERS"] = 2
    install_mcp_session_scoping()
    mcp = FastMCP("deadline query id")

    def recorded_query(request: SleepRequest) -> str:
        """Record a run, then block past the deadline like a warehouse call."""
        report_query_recorded(4242)
        time.sleep(request.delay)
        return "finished"

    def unrecorded_query(request: SleepRequest) -> str:
        """Block past the deadline before any run is recorded."""
        time.sleep(request.delay)
        return "finished"

    with patch("superset.mcp_service.auth._setup_user_context", return_value=None):
        mcp.tool(mcp_auth_hook(recorded_query), name="recorded_query")
        mcp.tool(mcp_auth_hook(unrecorded_query), name="unrecorded_query")
        async with Client(mcp) as client:
            with pytest.raises(
                ToolError, match=r"Call id: \w+\. Query history id: 4242"
            ):
                await client.call_tool("recorded_query", {"request": {"delay": 0.5}})
            with pytest.raises(ToolError) as unrecorded:
                await client.call_tool("unrecorded_query", {"request": {"delay": 0.5}})
            assert "Query history id" not in str(unrecorded.value)
            # Let the abandoned calls finish before teardown.
            await asyncio.sleep(0.6)


@pytest.mark.asyncio
async def test_second_request_finishes_during_sleeping_query(server: FastMCP) -> None:
    """On master the sleep blocks even scheduling the second request."""
    async with Client(server) as client:
        started = time.monotonic()
        slow = asyncio.create_task(
            client.call_tool("sleep_query", {"request": {"timeout": 2}})
        )
        await asyncio.sleep(0.05)
        result = await client.call_tool("quick_query", {})
        elapsed = time.monotonic() - started
        await slow
        assert result.data == "quick"
        assert elapsed < 0.7


@pytest.mark.asyncio
async def test_full_pool_fails_fast_and_retains_abandoned_slot(app: Any) -> None:
    """A caller timeout cannot admit extra work while its driver is still busy."""
    from superset.mcp_service.worker import run_in_worker, WorkerPool

    pool = WorkerPool(1)
    entered = threading.Event()
    release = threading.Event()

    async def blocked() -> None:
        """Simulate an uncancellable warehouse connection."""
        entered.set()
        release.wait(3)

    try:
        with patch("superset.mcp_service.worker._get_pool", return_value=pool):
            with pytest.raises(ToolError, match="timed out"):
                await run_in_worker(blocked, (), {}, 0.1)
            assert entered.is_set()
            started = time.monotonic()
            with pytest.raises(ToolError, match="server busy"):
                await run_in_worker(blocked, (), {}, 0.1)
            assert time.monotonic() - started < 0.1
    finally:
        release.set()
        await asyncio.to_thread(pool.executor.shutdown)
        pool.cancellations.shutdown()


@pytest.mark.asyncio
async def test_worker_owns_context_session_and_transport_loop(app: Any) -> None:
    """No shared g/Session, and ctx notifications stay on the transport loop."""
    from superset.mcp_service.worker import run_in_worker

    install_mcp_session_scoping()
    parent_session = db.session()
    parent_g = g._get_current_object()
    loop_thread = threading.get_ident()
    sessions = []
    contexts = []

    async def notify(message: str) -> None:
        """Assert the notification is on the server thread."""
        assert message == "worker"
        assert threading.get_ident() == loop_thread

    ctx = Mock()
    ctx.info = notify

    async def query(ctx: Any) -> int:
        """Use real scoped sessions on sequential worker calls."""
        assert threading.get_ident() != loop_thread
        assert current_app._get_current_object() is app
        assert g._get_current_object() is not parent_g
        session = db.session()
        sessions.append(session)
        contexts.append(g._get_current_object())
        assert session is not parent_session
        assert session.execute(text("SELECT 1")).scalar() == 1
        await ctx.info("worker")
        return 1

    assert await run_in_worker(query, (), {"ctx": ctx}, 2) == 1
    assert await run_in_worker(query, (), {"ctx": ctx}, 2) == 1
    assert sessions[0] is not sessions[1]
    assert contexts[0] is not contexts[1]
    assert db.session() is parent_session
    assert all(
        session not in db.session.registry.registry.values() for session in sessions
    )


@pytest.mark.asyncio
async def test_timeout_dispatches_engine_cancellation_off_loop(app: Any) -> None:
    """Use existing cancellation hooks, without sharing ORM/session objects."""
    from superset.mcp_service.worker import run_in_worker
    from superset.sql.execution.cancellation import cancellable_cursor

    entered = threading.Event()
    cancelled = threading.Event()
    finished = threading.Event()
    database = Mock(id=42)
    database.db_engine_spec.has_implicit_cancel.return_value = False
    database.db_engine_spec.has_query_id_before_execute = True
    cursor = Mock()
    server_thread = threading.get_ident()
    worker_session = []

    async def query() -> None:
        """Block until the separate engine cancellation connection releases us."""
        try:
            worker_session.append(db.session())
            with cancellable_cursor(database, cursor, "catalog", "schema"):
                entered.set()
                cancelled.wait(3)
        finally:
            finished.set()

    def cancel(target: Any, cancel_id: str, **kwargs: Any) -> bool:
        """Verify the cancellation thread has a distinct metadata session."""
        assert threading.get_ident() != server_thread
        assert db.session() is not worker_session[0]
        assert target is database
        assert cancel_id == "warehouse-handle"
        assert kwargs == {"catalog": "catalog", "schema": "schema"}
        cancelled.set()
        return True

    with (
        patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            return_value="warehouse-handle",
        ),
        patch(
            "superset.tasks.query_cancel.cancel_chart_query", side_effect=cancel
        ) as cancellation,
        patch.object(db.session, "get", return_value=database),
    ):
        with pytest.raises(ToolError, match="timed out"):
            await run_in_worker(query, (), {}, 0.15)
        assert entered.is_set()
        assert await asyncio.to_thread(finished.wait, 2)
        cancellation.assert_called_once()
        assert cancelled.is_set()


@pytest.mark.asyncio
async def test_late_cancel_handle_is_used_after_deadline(app: Any) -> None:
    """An async driver's handle may arrive only after the caller has timed out."""
    from superset.mcp_service.worker import run_in_worker
    from superset.sql.execution.cancellation import cancellable_cursor, query_executed

    database = Mock(id=42)
    database.db_engine_spec.has_implicit_cancel.return_value = False
    database.db_engine_spec.has_query_id_before_execute = False
    cancelled = threading.Event()
    finished = threading.Event()

    async def query() -> None:
        """Publish the handle after the request's deadline has expired."""
        try:
            with cancellable_cursor(database, Mock()):
                time.sleep(0.25)
                query_executed()
                pytest.fail("An expired call must not proceed to fetch results")
        finally:
            finished.set()

    with (
        patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            side_effect=[None, "late-handle"],
        ),
        patch(
            "superset.tasks.query_cancel.cancel_chart_query",
            side_effect=lambda *args, **kwargs: cancelled.set(),
        ) as cancellation,
        patch.object(db.session, "get", return_value=database),
    ):
        with pytest.raises(ToolError, match="timed out"):
            await run_in_worker(query, (), {}, 0.1)
        assert await asyncio.to_thread(finished.wait, 2)
        assert await asyncio.to_thread(cancelled.wait, 2)
        assert cancellation.call_args.args[1] == "late-handle"


@pytest.mark.asyncio
async def test_implicit_cursor_cancellation(app: Any) -> None:
    """Presto/Hive-style engines cancel the live cursor instead of another one."""
    from superset.mcp_service.worker import run_in_worker
    from superset.sql.execution.cancellation import cancellable_cursor

    database = Mock(id=42)
    database.db_engine_spec.has_implicit_cancel.return_value = True
    cursor = Mock()
    cancelled = threading.Event()
    finished = threading.Event()
    cursor.cancel.side_effect = cancelled.set

    async def query() -> None:
        """Wait for the same driver hook used by the engine's handle_cursor."""
        try:
            with cancellable_cursor(database, cursor):
                cancelled.wait(2)
        finally:
            finished.set()

    with patch(
        "superset.tasks.query_cancel.capture_cancel_query_id", return_value=None
    ):
        with pytest.raises(ToolError, match="timed out"):
            await run_in_worker(query, (), {}, 0.1)
        assert await asyncio.to_thread(finished.wait, 2)
        cursor.cancel.assert_called_once()


@pytest.mark.asyncio
async def test_failed_warehouse_discards_metadata_session(app: Any) -> None:
    """Error handling keeps its session; the next worker call gets a new one."""
    from sqlalchemy_continuum import versioning_manager

    from superset.mcp_service.worker import run_in_worker, WorkerPool
    from superset.sql.execution.cancellation import cancellable_cursor

    pool = WorkerPool(1)
    database = Mock(id=42)
    database.db_engine_spec.has_implicit_cancel.return_value = False
    sessions = []
    threads = []

    async def failed() -> None:
        """The tool handles the warehouse error with its own, intact Session."""
        session = db.session()
        sessions.append(session)
        threads.append(threading.get_ident())
        session.execute(text("SELECT 1"))
        with pytest.raises(RuntimeError, match="warehouse failed"):
            with cancellable_cursor(database, Mock()):
                raise RuntimeError("warehouse failed")
        assert db.session() is session
        assert session.is_active
        assert session.execute(text("SELECT 1")).scalar() == 1
        raise RuntimeError("tool failed")

    async def healthy() -> None:
        """The same executor thread must receive an entirely new Session."""
        sessions.append(db.session())
        threads.append(threading.get_ident())
        assert db.session.execute(text("SELECT 1")).scalar() == 1

    try:
        with (
            patch("superset.mcp_service.worker._get_pool", return_value=pool),
            patch(
                "superset.tasks.query_cancel.capture_cancel_query_id", return_value=None
            ),
            # Continuum's rollback listener inspects other tracked connections;
            # the worker's teardown rollback must tolerate one being present.
            db.engine.connect() as other_connection,
            patch.dict(versioning_manager.units_of_work, {other_connection: Mock()}),
        ):
            with pytest.raises(RuntimeError, match="tool failed"):
                await run_in_worker(failed, (), {}, 2)
            await run_in_worker(healthy, (), {}, 2)
        assert threads[0] == threads[1]
        assert sessions[0] is not sessions[1]
        assert all(
            session not in db.session.registry.registry.values() for session in sessions
        )
    finally:
        pool.executor.shutdown()
        pool.cancellations.shutdown()


def test_query_cancellation_capture_resets_stale_id_on_failed_recapture() -> None:
    """A failed re-capture must not leave register() republishing a stale id
    from an earlier, already-finished statement in a multi-statement call.
    """
    from superset.mcp_service.worker import QueryCancellation

    call = MagicMock()
    call.expired.is_set.return_value = False
    database = MagicMock()
    database.db_engine_spec.has_implicit_cancel.return_value = False
    database.db_engine_spec.has_query_id_during_execute = False
    cancellation = QueryCancellation(call, database, Mock(), None, None)

    with patch(
        "superset.tasks.query_cancel.capture_cancel_query_id",
        return_value="statement-1-id",
    ):
        cancellation.capture()
    assert cancellation.cancel_id == "statement-1-id"
    cancellation.register()
    assert call.cancel_query is not None

    with patch(
        "superset.tasks.query_cancel.capture_cancel_query_id",
        side_effect=RuntimeError("driver refused a second handle"),
    ):
        cancellation.capture()
    assert cancellation.cancel_id is None
    cancellation.register()
    # No usable handle for this statement: cancellation must go unavailable,
    # not silently keep dispatching against the finished first statement.
    assert call.cancel_query is None


@pytest.mark.parametrize(
    ("driver", "native_cancel", "registered"),
    [
        ("pyodbc", False, False),
        ("pyodbc", True, True),
        ("pytds", True, False),
        ("pymssql", True, False),
    ],
)
def test_sql_server_cancellation_uses_only_the_live_cursor(
    driver: str, native_cancel: bool, registered: bool
) -> None:
    """SQL Server cancellation requires pyodbc's native cursor API."""
    from superset.db_engine_specs.mssql import MssqlEngineSpec
    from superset.mcp_service.worker import _active_call, warehouse_cursor

    call = Mock(lock=threading.RLock(), expired=threading.Event())
    database = Mock(id=42, db_engine_spec=MssqlEngineSpec, driver=driver)
    cursor = Mock(spec=["execute", "cancel"] if native_cancel else ["execute"])
    token = _active_call.set(call)
    try:
        with warehouse_cursor(database, cursor, None, None):
            if registered:
                assert call.cancel_query is not None
                call.cancel_query()
                cursor.cancel.assert_called_once_with()
            else:
                assert call.cancel_query is None
                if native_cancel:
                    cursor.cancel.assert_not_called()
        assert call.cancel_query is None
        cursor.execute.assert_not_called()
    finally:
        _active_call.reset(token)


def test_delayed_cursor_cancellation_after_release_is_ignored() -> None:
    """A queued cancellation cannot touch a cursor after its owner's scope."""
    from superset.mcp_service.worker import _active_call, warehouse_cursor

    call = Mock(lock=threading.RLock(), expired=threading.Event())
    database, cursor = Mock(id=42), Mock()
    database.db_engine_spec.has_implicit_cancel.return_value = True
    database.db_engine_spec.get_cancel_query_id.return_value = None
    token = _active_call.set(call)
    try:
        with closing(cursor), warehouse_cursor(database, cursor, None, None):
            callback = call.cancel_query
            assert callback is not None
        cursor.close.assert_called_once_with()
        callback()
        cursor.cancel.assert_not_called()
    finally:
        _active_call.reset(token)


def test_cursor_release_waits_for_inflight_native_cancellation() -> None:
    """Keep the original cursor alive while its native cancel is running."""
    from concurrent.futures import ThreadPoolExecutor

    from superset.mcp_service.worker import _active_call, warehouse_cursor

    call = Mock(lock=threading.RLock(), expired=threading.Event())
    database, cursor = Mock(id=42), Mock()
    database.db_engine_spec.has_implicit_cancel.return_value = True
    database.db_engine_spec.get_cancel_query_id.return_value = None
    entered, leave, leaving, cancelling, finish_cancel, closed = (
        threading.Event() for _ in range(6)
    )
    cursor.close.side_effect = closed.set

    def cancel() -> None:
        """Hold cancellation open until the owner tries to close its cursor."""
        cancelling.set()
        assert finish_cancel.wait(3)

    def own_cursor() -> None:
        """Use the same nested contexts as the SQL executor."""
        token = _active_call.set(call)
        try:
            with closing(cursor), warehouse_cursor(database, cursor, None, None):
                entered.set()
                assert leave.wait(3)
                leaving.set()
        finally:
            _active_call.reset(token)

    cursor.cancel.side_effect = cancel
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(own_cursor)
        try:
            assert entered.wait(2)
            callback = call.cancel_query
            assert callback is not None
            cancellation = pool.submit(callback)
            assert cancelling.wait(2)
            leave.set()
            assert leaving.wait(2)
            assert not closed.wait(0.05)
        finally:
            leave.set()
            finish_cancel.set()
        cancellation.result(timeout=2)
        owner.result(timeout=2)
    assert closed.is_set()
    callback()
    cursor.cancel.assert_called_once_with()


def test_worker_pool_cancel_releases_slot_on_unexpected_submit_error() -> None:
    """Any failure to dispatch cancellation I/O must release its permit, not
    just the already-handled RuntimeError-on-shutdown case."""
    from superset.mcp_service.worker import WorkerPool

    pool = WorkerPool(1)
    try:
        with patch.object(pool.cancellations, "submit", side_effect=ValueError("boom")):
            with pytest.raises(ValueError, match="boom"):
                pool.cancel(Mock(), Mock())
        # The permit was released despite the unexpected exception type, so a
        # later cancellation can still be admitted.
        assert pool.cancel_slots.acquire(blocking=False)
        pool.cancel_slots.release()
    finally:
        pool.executor.shutdown()
        pool.cancellations.shutdown()


@pytest.mark.asyncio
async def test_sqlalchemy_warehouse_queries_register_cancellation(app: Any) -> None:
    """Metadata discovery also uses the engine hooks, not just chart/SQL Lab SQL."""
    from superset.mcp_service.worker import run_in_worker
    from superset.models.core import Database

    async def discover() -> None:
        """Exercise real engine listeners; exclude the metadata DB connection."""
        database = Database(database_name="worker-test", sqlalchemy_uri="sqlite://")
        with database.get_sqla_engine() as engine:
            with engine.connect() as connection:
                assert connection.execute(text("SELECT 1")).scalar() == 1
                assert db.session.execute(text("SELECT 2")).scalar() == 2

    with patch(
        "superset.tasks.query_cancel.capture_cancel_query_id", return_value=None
    ) as capture:
        await run_in_worker(discover, (), {}, 2)
        capture.assert_called_once()


@pytest.mark.asyncio
async def test_worker_audit_identity_reaches_caller(app: Any) -> None:
    """ContextVars set in the worker's asyncio task do not propagate implicitly."""
    from superset.mcp_service.auth import _mcp_user_id_var

    user = Mock(id=7, username="worker-user", is_active=True)

    async def identify() -> int:
        """The auth hook has resolved the acting user inside the worker."""
        assert g.user is user
        return g.user.id

    with patch("superset.mcp_service.auth.get_user_from_request", return_value=user):
        wrapped = mcp_auth_hook(identify)
        assert await wrapped() == 7
    assert _mcp_user_id_var.get() == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [True, False])
async def test_worker_guest_principal_reaches_caller(app: Any, guest: bool) -> None:
    """The error middleware reads the principal after the worker's context is gone."""
    from superset.mcp_service.auth import _mcp_guest_var
    from superset.security.guest_token import GuestUser

    user: Any = (
        GuestUser(
            token={
                "user": {"username": "guest"},
                "resources": [],
                "rls_rules": [],
                "iat": 1,
                "exp": 9_999_999_999,
            },
            roles=[],
        )
        if guest
        else Mock(id=7, username="worker-user", is_active=True)
    )

    async def identify() -> bool:
        return True

    _mcp_guest_var.set(not guest)
    with (
        patch("superset.mcp_service.auth.get_user_from_request", return_value=user),
        patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
        patch(
            "superset.mcp_service.auth._tool_denied_for_principal", return_value=False
        ),
    ):
        wrapped = mcp_auth_hook(identify)
        assert await wrapped() is True
    assert _mcp_guest_var.get() is guest


@pytest.mark.asyncio
@pytest.mark.parametrize("is_async", [True, False])
async def test_an_extension_tool_runs_in_its_extension_context(
    app: Any, is_async: bool
) -> None:
    """An extension registers a tool while it loads, and it runs much later."""
    from superset.extensions.context import extension_context, get_context
    from tests.unit_tests.extensions.storage.conftest import create_manifest

    user = Mock(id=7, username="worker-user", is_active=True)

    def whoami() -> str:
        """The extension the call runs as."""
        return get_context().extension.id

    async def whoami_async() -> str:
        """The extension the call runs as."""
        return whoami()

    with patch("superset.mcp_service.auth.get_user_from_request", return_value=user):
        with extension_context(create_manifest("acme", "tools")):
            wrapped = mcp_auth_hook(whoami_async if is_async else whoami)
        assert await wrapped() == "acme.tools"
        assert await wrapped() == "acme.tools"


@pytest.mark.asyncio
async def test_host_and_extension_tools_each_run_in_their_own_context(
    app: Any,
) -> None:
    """A host tool runs with no extension context; each extension's in its own."""
    from superset.extensions.context import (
        extension_context,
        get_current_extension_context,
    )
    from tests.unit_tests.extensions.storage.conftest import create_manifest

    user = Mock(id=7, username="worker-user", is_active=True)

    def whoami() -> str | None:
        """The extension the call runs as, if any."""
        context = get_current_extension_context()
        return None if context is None else context.extension.id

    with patch("superset.mcp_service.auth.get_user_from_request", return_value=user):
        host = mcp_auth_hook(whoami)
        with extension_context(create_manifest("acme", "tools")):
            acme = mcp_auth_hook(whoami)
        with extension_context(create_manifest("other", "kit")):
            other = mcp_auth_hook(whoami)

        assert [await acme(), await host(), await other(), await host()] == [
            "acme.tools",
            None,
            "other.kit",
            None,
        ]
    assert get_current_extension_context() is None


@pytest.mark.asyncio
async def test_request_worker_reloads_user_and_preserves_request_context(
    app: Any,
) -> None:
    """External middleware's identity is reloaded, while request routing survives."""
    from superset.mcp_service.worker import run_in_worker

    original_user = Mock(id=7)
    worker_user = Mock(id=7)

    async def inspect_request() -> None:
        """Use a worker-owned g and Session, not the parent's ORM user."""
        from flask import request

        assert g.user is worker_user
        assert g.routing_marker == "request-route"
        assert request.path == "/mcp/"
        g.routing_marker = "worker-route"

    with app.test_request_context("/mcp/"):
        g.user = original_user
        g.routing_marker = "request-route"
        with patch.object(db.session, "get", return_value=worker_user):
            await run_in_worker(inspect_request, (), {}, 2)
        assert g.user is original_user
        assert g.routing_marker == "request-route"


@pytest.mark.asyncio
async def test_stuck_cancellation_retains_admission_slot(app: Any) -> None:
    """Old cancellation I/O must not starve cancellation for newly admitted work."""
    from superset.mcp_service.worker import _active_call, run_in_worker, WorkerPool

    pool = WorkerPool(1)
    cancelled = threading.Event()
    release = threading.Event()
    worker_done = threading.Event()

    def cancel() -> None:
        """Simulate a cancellation connection that releases SQL but hangs itself."""
        cancelled.set()
        release.wait(3)

    async def query() -> None:
        """Finish SQL before the cancellation request's connection has closed."""
        call = _active_call.get()
        assert call is not None
        with call.lock:
            call.cancel_query = cancel
        cancelled.wait(2)
        worker_done.set()

    try:
        with patch("superset.mcp_service.worker._get_pool", return_value=pool):
            with pytest.raises(ToolError, match="timed out"):
                await run_in_worker(query, (), {}, 0.1)
            assert await asyncio.to_thread(worker_done.wait, 2)
            with pytest.raises(ToolError, match="server busy"):
                await run_in_worker(query, (), {}, 0.1)
    finally:
        release.set()
        await asyncio.to_thread(pool.executor.shutdown)
        await asyncio.to_thread(pool.cancellations.shutdown)
    assert pool.slots.acquire(blocking=False)


@pytest.mark.asyncio
async def test_prequery_registers_cancellation_before_blocking(app: Any) -> None:
    """A raw connect-event cursor must be cancellable before engine statements."""
    from sqlalchemy import create_engine

    from superset.mcp_service.worker import run_in_worker, WorkerPool
    from superset.models.core import Database

    # Resolve the engine spec (first use loads every spec) before the short
    # deadline starts, so a cold process still reaches the prequery in time.
    assert Database(sqlalchemy_uri="sqlite://").db_engine_spec.engine == "sqlite"
    pool = WorkerPool(1)
    entered = threading.Event()
    cancelled = threading.Event()
    closed = threading.Event()
    statements = []

    class Cursor(sqlite3.Cursor):
        """A DBAPI prequery that blocks until driver cancellation arrives."""

        def execute(self, sql: str, parameters: Any = ()) -> Any:
            """Record whether a subsequent prequery escapes the deadline."""
            statements.append(sql)
            if sql == "SELECT 42":
                entered.set()
                cancelled.wait(3)
            return super().execute(sql, parameters)

        def cancel(self) -> None:
            """Emulate a driver's implicit cancellation hook."""
            cancelled.set()

        def close(self) -> None:
            """Signal cursor cleanup after the abandoned prequery returns."""
            super().close()
            closed.set()

    class Connection(sqlite3.Connection):
        """Provide a cancellable cursor for the connect-event prequeries."""

        def cursor(self, factory: Any = Cursor) -> Any:
            """Use the blocking driver cursor for this warehouse connection."""
            return super().cursor(factory)

    async def connect() -> None:
        """Open a real SQLAlchemy engine through the production model path."""
        database = Database(database_name="prequery-test", sqlalchemy_uri="sqlite://")
        engine = create_engine(
            "sqlite://",
            creator=lambda: sqlite3.connect(":memory:", factory=Connection),
        )
        with (
            patch.object(database, "_get_sqla_engine", return_value=engine),
            patch.object(
                database.db_engine_spec,
                "get_prequeries",
                return_value=["SELECT 42", "SELECT 43"],
            ),
            patch.object(
                database.db_engine_spec, "has_implicit_cancel", return_value=True
            ),
            database.get_sqla_engine() as warehouse,
            warehouse.connect(),
        ):
            pytest.fail("An expired prequery must not proceed to the main query")

    try:
        with (
            patch("superset.mcp_service.worker._get_pool", return_value=pool),
            patch(
                "superset.tasks.query_cancel.capture_cancel_query_id", return_value=None
            ),
        ):
            with pytest.raises(ToolError, match="timed out"):
                await run_in_worker(connect, (), {}, 0.15)
            assert entered.is_set()
            assert await asyncio.to_thread(cancelled.wait, 1)
            await asyncio.to_thread(pool.executor.shutdown)
            assert closed.is_set()
            assert "SELECT 43" not in statements
    finally:
        cancelled.set()
        await asyncio.to_thread(pool.executor.shutdown)
        await asyncio.to_thread(pool.cancellations.shutdown)


@pytest.mark.asyncio
@pytest.mark.parametrize("inherit_statement_hooks", [False, True])
async def test_expired_call_cancellation_reaches_engine_after_prequery(
    app: Any, inherit_statement_hooks: bool
) -> None:
    """Cancellation prequeries must not inherit the abandoned execution hooks."""
    from sqlalchemy import create_engine

    from superset.mcp_service.worker import (
        _active_call,
        QueryCancellation,
        warehouse_cursor,
        WorkerCall,
    )
    from superset.models.core import Database
    from superset.sql.execution.cancellation import (
        after_execute,
        check_deadline,
        cursor_scope,
    )

    database = Database(id=42, database_name="cancel-test", sqlalchemy_uri="sqlite://")
    call = WorkerCall(app, Mock(), 30)
    engine = create_engine("sqlite://")
    tenant: ContextVar[str | None] = ContextVar("cancel_test_tenant", default=None)
    refresh = Mock()

    def cancel(cursor: Any, query: Any, cancel_id: str) -> bool:
        """Verify prequeries completed and unrelated context survived the copy."""
        assert cursor.execute("PRAGMA user_version").fetchone() == (42,)
        assert cancel_id == "warehouse-handle"
        assert tenant.get() == "tenant-a"
        assert _active_call.get() is None
        assert cursor_scope.get() is None
        assert check_deadline.get() is None
        assert after_execute.get() is None
        return True

    try:
        with ExitStack() as stack:
            stack.callback(_active_call.reset, _active_call.set(call))
            stack.callback(cursor_scope.reset, cursor_scope.set(warehouse_cursor))
            stack.callback(tenant.reset, tenant.set("tenant-a"))
            deadline = call.check if inherit_statement_hooks else None
            execute = refresh if inherit_statement_hooks else None
            stack.callback(check_deadline.reset, check_deadline.set(deadline))
            stack.callback(after_execute.reset, after_execute.set(execute))
            cancellation = QueryCancellation(call, database, Mock(), None, "public")
            cancellation.cancel_id = "warehouse-handle"
            with (
                patch.object(db.session, "get", return_value=database),
                patch.object(database, "_get_sqla_engine", return_value=engine),
                patch.object(
                    database.db_engine_spec,
                    "get_prequeries",
                    return_value=["PRAGMA user_version = 42"],
                ),
                patch.object(
                    database.db_engine_spec, "cancel_query", side_effect=cancel
                ) as cancel_hook,
            ):
                cancellation.register()
                call.expired.set()
                assert call.cancel_query is not None
                call.cancel_query()
                cancel_hook.assert_called_once()
            refresh.assert_not_called()
            assert _active_call.get() is call
            assert cursor_scope.get() is warehouse_cursor
            assert check_deadline.get() == deadline
            assert after_execute.get() is execute
            assert tenant.get() == "tenant-a"
    finally:
        engine.dispose()


TRINO_QUERY_ID = "20261001_000000_00001_mcpts"


@contextmanager
def fake_trino_coordinator(killed: threading.Event) -> Iterator[int]:
    """Serve a Trino query that keeps running until ``killed`` is set."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from superset.utils import json

    base_url: list[str] = []

    class Coordinator(BaseHTTPRequestHandler):
        """Minimal statement protocol: queued, then running, then killed."""

        def log_message(self, *args: Any) -> None:
            """Keep the test output quiet."""

        def _reply(self, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _status(self) -> dict[str, Any]:
            status: dict[str, Any] = {
                "id": TRINO_QUERY_ID,
                "infoUri": f"{base_url[0]}/ui/query.html?{TRINO_QUERY_ID}",
                "stats": {"state": "RUNNING"},
            }
            if killed.is_set():
                status["stats"] = {"state": "FAILED"}
                status["error"] = {
                    "message": "Query killed. Message: Query cancelled by Superset",
                    "errorCode": 3,
                    "errorName": "ADMINISTRATIVELY_KILLED",
                    "errorType": "USER_ERROR",
                }
            else:
                status["nextUri"] = f"{base_url[0]}/v1/statement/executing"
            return status

        def do_POST(self) -> None:  # noqa: N802
            """Accept the statement; the client now knows the query id."""
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self._reply(self._status())

        def do_GET(self) -> None:  # noqa: N802
            """Report progress without rows until the query is killed."""
            killed.wait(0.05)
            self._reply(self._status())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Coordinator)
    base_url.append(f"http://127.0.0.1:{server.server_port}")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_abandoned_trino_query_is_killed_by_its_query_id(app: Any) -> None:
    """Trino's client blocks in execute(); its queryId still reaches the kill.

    No handle exists before execute(), so the cancellation thread reads the
    live cursor's queryId and kills the query through the engine's
    ``cancel_query``, which unblocks the abandoned worker.
    """
    import trino.dbapi

    from superset.db_engine_specs.trino import TrinoEngineSpec
    from superset.mcp_service.worker import run_in_worker, WorkerDeadlineExceeded
    from superset.sql.execution.cancellation import cancellable_cursor

    killed = threading.Event()
    finished = threading.Event()
    errors: list[BaseException] = []
    worker_threads: list[int] = []
    database = Mock(id=42, db_engine_spec=TrinoEngineSpec)
    database.is_oauth2_enabled.return_value = False

    with fake_trino_coordinator(killed) as port:

        async def query() -> None:
            """Run a real Trino DB-API cursor through the engine spec."""
            worker_threads.append(threading.get_ident())
            connection = trino.dbapi.connect(
                host="127.0.0.1", port=port, user="mcp", http_scheme="http"
            )
            cursor = connection.cursor()
            assert TrinoEngineSpec.get_cancel_query_id(cursor, Mock()) is None
            try:
                with cancellable_cursor(database, cursor, "hive", "default"):
                    TrinoEngineSpec.execute(cursor, "SELECT sleep()", database)
            except BaseException as ex:
                errors.append(ex)
                raise
            finally:
                finished.set()

        def kill(target: Any, cancel_id: str, **kwargs: Any) -> bool:
            """Record the engine kill instead of opening a second connection."""
            assert threading.get_ident() not in worker_threads
            assert target is database
            assert cancel_id == TRINO_QUERY_ID
            assert kwargs == {"catalog": "hive", "schema": "default"}
            killed.set()
            return True

        with (
            patch(
                "superset.tasks.query_cancel.cancel_chart_query", side_effect=kill
            ) as cancellation,
            patch.object(db.session, "get", return_value=database),
        ):
            with pytest.raises(ToolError, match="timed out"):
                await run_in_worker(query, (), {}, 0.3)
            assert await asyncio.to_thread(finished.wait, 5)

    cancellation.assert_called_once()
    assert killed.is_set()
    # The deadline classification preserves the engine-mapped driver error.
    assert isinstance(errors[0], WorkerDeadlineExceeded)
    assert "name=ADMINISTRATIVELY_KILLED" in str(errors[0].__cause__)
    assert f"query_id={TRINO_QUERY_ID}" in str(errors[0].__cause__)


@pytest.mark.asyncio
async def test_query_id_during_execute_without_a_handle_is_not_killed(
    app: Any,
) -> None:
    """If the live cursor has no id yet, nothing is cancelled by mistake."""
    from superset.mcp_service import worker
    from superset.mcp_service.worker import run_in_worker
    from superset.sql.execution.cancellation import cancellable_cursor

    database = Mock(id=42)
    database.db_engine_spec.has_implicit_cancel.return_value = False
    database.db_engine_spec.has_query_id_during_execute = True
    database.db_engine_spec.get_cancel_query_id.return_value = None
    gave_up = threading.Event()
    finished = threading.Event()

    async def query() -> None:
        """Stay blocked until the cancellation thread has given up."""
        try:
            with cancellable_cursor(database, Mock()):
                gave_up.wait(3)
        finally:
            finished.set()

    def warning(message: str, *args: Any, **kwargs: Any) -> None:
        """Observe the cancellation thread's outcome."""
        if "no cancellation handle" in message:
            gave_up.set()

    with (
        patch("superset.tasks.query_cancel.cancel_chart_query") as cancellation,
        patch.object(db.session, "get", return_value=database),
        patch.object(worker.logger, "warning", side_effect=warning),
    ):
        with pytest.raises(ToolError, match="timed out"):
            await run_in_worker(query, (), {}, 0.1)
        assert await asyncio.to_thread(gave_up.wait, 3)
        assert await asyncio.to_thread(finished.wait, 3)
    # Once when the cursor was registered, once more on the cancel thread.
    assert database.db_engine_spec.get_cancel_query_id.call_count == 2
    cancellation.assert_not_called()


@pytest.mark.asyncio
async def test_abandonment_runs_registered_callbacks_once(app: Any) -> None:
    """Work the worker cannot interrupt is stopped when the call is abandoned."""
    from superset.mcp_service.worker import _get_pool, WorkerCall

    call = WorkerCall(app, _get_pool(app), 30)
    ran: list[str] = []
    call.on_abandon(lambda: ran.append("kept"))
    forget = call.on_abandon(lambda: ran.append("forgotten"))
    forget()

    def failing() -> None:
        raise RuntimeError("callback failed")

    call.on_abandon(failing)
    call.abandon()
    call.abandon()
    assert ran == ["kept"]


@pytest.mark.asyncio
async def test_abandon_callback_on_an_abandoned_call_runs_at_once(app: Any) -> None:
    from superset.mcp_service.worker import _get_pool, WorkerCall

    call = WorkerCall(app, _get_pool(app), 30)
    call.abandon()
    ran: list[bool] = []
    call.on_abandon(lambda: ran.append(True))()
    assert ran == [True]
