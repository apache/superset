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
"""Trino's execution-thread callback publishes synchronous chart Stop handles."""

from collections.abc import Callable
from threading import Barrier, Event, get_ident, Thread
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from cachelib import SimpleCache
from flask import g
from pytest_mock import MockerFixture
from sqlalchemy import event, text
from sqlalchemy.orm import object_session, Session

from superset.db_engine_specs.trino import TrinoEngineSpec
from superset.models.core import Database
from superset.tasks.query_cancel import (
    _registry_key,
    cancel_chart_query_for_user,
    cancellable_chart_query,
    capture_cancel_id,
    chart_query_run,
    ChartQueryStoppedError,
    CursorPhase,
    notify_cursor,
)


class CallbackCursor:
    """Assign a fresh ID and emit repeated stats before returning rows."""

    description = [("v", "varchar", None, None, None, None, None)]

    def __init__(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        self.callback = callback
        self.query_id: str | None = "previous_statement"
        self.before_id: Callable[[], None] = lambda: None
        self.after_callback: Callable[[], None] = lambda: None
        self.executed: list[str] = []
        self.cancel_calls = 0

    def execute(self, sql: str) -> None:
        self.executed.append(sql)
        self.before_id()
        self.query_id = f"query_{len(self.executed)}"
        if self.callback:
            self.callback({"queryId": self.query_id})
            self.callback({"queryId": self.query_id})
        self.after_callback()

    def fetchall(self) -> list[tuple[str]]:
        return [("row",)]

    def cancel(self) -> None:
        self.cancel_calls += 1


@pytest.fixture
def setup_stop(mocker: MockerFixture, session: Session) -> Any:
    """Persist a real Database and use a real cache with a controlled driver."""
    Database.__table__.create(session.get_bind())
    Database.metadata.tables["ssh_tunnels"].create(session.get_bind())
    Database.metadata.tables["logs"].create(session.get_bind())
    session.execute(
        Database.__table__.insert().values(
            id=1,
            database_name="trino-stop-test",
            sqlalchemy_uri="trino://user@localhost:8080/tpch/tiny",
        )
    )
    session.commit()
    database = session.get(Database, 1)
    assert database is not None
    cache = SimpleCache()
    mocker.patch("superset.extensions.cache_manager._chart_query_cancel_cache", cache)
    mocker.patch("superset.models.core.event_logger", new=MagicMock())
    mocker.patch.object(database, "get_sqla_engine")
    g.user = SimpleNamespace(id=42, mutable={"caller": True})
    cursors: list[CallbackCursor] = []

    def cursor(**kwargs: Any) -> CallbackCursor:
        result = CallbackCursor(kwargs.get("stats_callback"))
        cursors.append(result)
        return result

    connection = SimpleNamespace(cursor=cursor)
    raw = mocker.patch.object(database, "get_raw_connection")
    raw.return_value.__enter__.return_value = connection
    return SimpleNamespace(
        database=database,
        cache=cache,
        session=session,
        cursors=cursors,
        connection=connection,
    )


def test_driver_without_stats_callback_keeps_running_charts(setup_stop: Any) -> None:
    """A Trino connection whose driver lacks stats_callback still runs charts."""
    env = setup_stop
    cursors: list[CallbackCursor] = []

    def cursor() -> CallbackCursor:
        result = CallbackCursor(None)
        cursors.append(result)
        return result

    env.connection.cursor = cursor
    env.database.sqlalchemy_uri = "trino+pyhive://user@localhost:8080/tpch/tiny"
    with cancellable_chart_query("run", env.database):
        result = env.database.get_df("SELECT 'row' AS v")
    assert result["v"].tolist() == ["row"]
    assert len(cursors) == 1


def test_trino_callback_publishes_once_per_statement(setup_stop: Any) -> None:
    """Repeated stats and post-execute notifications never republish an ID."""
    env = setup_stop
    writes: list[str] = []
    original = env.cache.set

    def record(key: str, value: Any, **kwargs: Any) -> Any:
        if isinstance(value, dict):
            writes.append(value["cancel_query_id"])
        return original(key, value, **kwargs)

    env.cache.set = record
    with cancellable_chart_query("run", env.database):
        result = env.database.get_df("SELECT 'row' AS v; SELECT 'row' AS v")
        # RELEASED must retire the cursor before the enclosing chart scope ends;
        # outer-scope cleanup must not conceal a broken retirement checkpoint.
        assert env.cache.get(_registry_key(42, "run")) is None
    assert result["v"].tolist() == ["row"]
    assert writes == ["query_1", "query_2"]
    assert env.cache.get(_registry_key(42, "run")) is None


def test_trino_callback_keeps_expired_orm_and_writes_on_owner_thread(
    setup_stop: Any,
    mocker: MockerFixture,
) -> None:
    """A real expired model reload and persistence use only the owner session."""
    env = setup_stop
    owner = get_ident()
    sql_threads: list[int] = []
    observed: list[tuple[int, bool, int, bool]] = []
    env.session.execute(text("CREATE TABLE stop_audit (owner INTEGER)"))
    original_publish = env.cache.set

    def publish(key: str, value: Any, **kwargs: Any) -> Any:
        if isinstance(value, dict):
            observed.append(
                (
                    get_ident(),
                    object_session(env.database) is env.session,
                    g.user.id,
                    g.user.mutable["caller"],
                )
            )
            env.session.execute(
                text("INSERT INTO stop_audit VALUES (:owner)"), {"owner": owner}
            )
        return original_publish(key, value, **kwargs)

    def record(*args: Any) -> None:
        sql_threads.append(get_ident())

    env.cache.set = publish
    original_cursor = env.connection.cursor

    def cursor(**kwargs: Any) -> CallbackCursor:
        result = original_cursor(**kwargs)
        result.before_id = lambda: env.session.expire(env.database)

        def verify_before_return() -> None:
            # A post-execute fallback must not hide a failed unsafe callback.
            assert observed == [(owner, True, 42, True)]
            assert (
                env.session.execute(text("SELECT COUNT(*) FROM stop_audit")).scalar()
                == 1
            )

        result.after_callback = verify_before_return
        return result

    env.connection.cursor = cursor
    event.listen(env.session.get_bind(), "before_cursor_execute", record)
    try:
        with cancellable_chart_query("run", env.database):
            env.database.get_df("SELECT 'row' AS v")
        env.session.commit()
        assert env.session.execute(
            text("SELECT owner FROM stop_audit")
        ).scalars().all() == [owner]
    finally:
        event.remove(env.session.get_bind(), "before_cursor_execute", record)
    assert observed == [(owner, True, 42, True)]
    assert sql_threads
    assert set(sql_threads) == {owner}


@pytest.mark.parametrize("kill_succeeds", [True, False])
def test_trino_early_stop_and_driver_error_precedence(
    setup_stop: Any,
    mocker: MockerFixture,
    kill_succeeds: bool,
) -> None:
    """Only a successful early kill may interrupt execution with stopped."""
    env = setup_stop
    mocker.patch(
        "superset.tasks.query_cancel.cancel_chart_query", return_value=kill_succeeds
    )
    original_cursor = env.connection.cursor
    failure = RuntimeError("unrelated driver failure")

    def cursor(**kwargs: Any) -> CallbackCursor:
        result = original_cursor(**kwargs)
        result.before_id = lambda: cancel_chart_query_for_user("run")

        def fail() -> None:
            raise failure

        result.after_callback = fail
        return result

    env.connection.cursor = cursor
    with chart_query_run("run"), cancellable_chart_query("run", env.database):
        with pytest.raises((RuntimeError, ChartQueryStoppedError)) as error:
            env.database.get_df("SELECT 'row' AS v; SELECT 'never'")
    if kill_succeeds:
        assert "Query was stopped" in str(error.value)
    else:
        assert "unrelated driver failure" in str(error.value)
    assert len(env.cursors[0].executed) == 1
    assert env.cache.get(_registry_key(42, "run")) is None


def test_slow_publication_has_no_background_completion_or_late_effect(
    setup_stop: Any,
) -> None:
    """The owner finishes publication before the driver can return or retire."""
    env = setup_stop
    entered, release = Event(), Event()
    original_publish = env.cache.set
    publication_threads: list[int] = []
    owner = get_ident()

    def publish(key: str, value: Any, **kwargs: Any) -> Any:
        if isinstance(value, dict):
            publication_threads.append(get_ident())
            entered.set()
            assert release.wait(3)
        return original_publish(key, value, **kwargs)

    def unblock() -> None:
        assert entered.wait(3)
        # The only thread involved in publication is the query's owner.
        assert publication_threads == [owner]
        release.set()

    env.cache.set = publish
    peer = Thread(target=unblock)
    peer.start()
    try:
        with cancellable_chart_query("run", env.database):
            env.database.get_df("SELECT 'row' AS v")
    finally:
        release.set()
        peer.join(3)
    assert not peer.is_alive()
    assert env.cache.get(_registry_key(42, "run")) is None


def test_publication_failure_does_not_break_the_driver(setup_stop: Any) -> None:
    """A failing cache forfeits cancellation, never produces a late write."""
    env = setup_stop

    def unavailable(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("cache unavailable")

    env.cache.set = unavailable
    with cancellable_chart_query("run", env.database):
        result = env.database.get_df("SELECT 'row' AS v")
    assert result["v"].tolist() == ["row"]


def test_trino_handle_is_visible_before_execute_returns(setup_stop: Any) -> None:
    """The callback, rather than the post-execute hook, makes Stop possible."""
    env = setup_stop
    original_cursor = env.connection.cursor
    observed: list[dict[str, Any]] = []

    def cursor(**kwargs: Any) -> CallbackCursor:
        result = original_cursor(**kwargs)

        def while_executing() -> None:
            handle = env.cache.get(_registry_key(42, "run"))
            assert handle is not None
            observed.append(handle)

        result.after_callback = while_executing
        return result

    env.connection.cursor = cursor
    with cancellable_chart_query("run", env.database):
        env.database.get_df("SELECT 'row' AS v")
    assert observed == [{"database_id": 1, "cancel_query_id": "query_1"}]


def test_driver_failure_is_preserved_when_cleanup_cache_fails(setup_stop: Any) -> None:
    """Retirement errors never replace the driver's useful exception context."""
    env = setup_stop
    original_cursor = env.connection.cursor
    failure = RuntimeError("original driver error")

    def cursor(**kwargs: Any) -> CallbackCursor:
        result = original_cursor(**kwargs)

        def fail() -> None:
            raise failure

        result.after_callback = fail
        return result

    def unavailable(key: str) -> None:
        raise ConnectionError("retirement unavailable")

    env.connection.cursor = cursor
    env.cache.delete = unavailable
    with cancellable_chart_query("run", env.database):
        with pytest.raises(RuntimeError, match="original driver error") as error:
            env.database.get_df("SELECT 'row' AS v")
    assert error.value is failure


@pytest.mark.parametrize("sink", [False, True])
def test_unrelated_and_async_sinks_keep_normal_trino_cursor(
    setup_stop: Any,
    sink: bool,
) -> None:
    """A generic/GTF sink does not opt into synchronous Trino callbacks."""
    env = setup_stop
    if sink:
        with capture_cancel_id(lambda *args: None):
            cursor = TrinoEngineSpec.get_chart_cursor(env.connection, env.database)
    else:
        cursor = TrinoEngineSpec.get_chart_cursor(env.connection, env.database)
    assert cursor.callback is None


def test_stop_checkpoint_does_not_republish_an_endpoint_retired_handle(
    setup_stop: Any,
    mocker: MockerFixture,
) -> None:
    """Post-execute Stop still aborts before fetching, without another kill."""
    env = setup_stop
    cancel = mocker.patch(
        "superset.tasks.query_cancel.cancel_chart_query", return_value=True
    )
    mocker.patch(
        "superset.daos.database.DatabaseDAO.find_by_id", return_value=env.database
    )
    with cancellable_chart_query("run", env.database):
        cursor = TrinoEngineSpec.get_chart_cursor(env.connection, env.database)
        cursor.execute("SELECT 1")
        assert cancel_chart_query_for_user("run") is True
        assert env.cache.get(_registry_key(42, "run")) is None
        with pytest.raises(ChartQueryStoppedError):
            notify_cursor(cursor, env.database, CursorPhase.SUBMITTED)
        assert env.cache.get(_registry_key(42, "run")) is None
    assert cancel.call_count == 1


@pytest.mark.parametrize("cancel_fails", [False, True])
def test_failed_sql_kill_cleans_up_native_cursor_after_execute(
    setup_stop: Any, mocker: MockerFixture, cancel_fails: bool
) -> None:
    """Native cleanup is best effort and never replaces Stop or retirement."""
    env = setup_stop
    kill = mocker.patch(
        "superset.tasks.query_cancel.cancel_chart_query", return_value=False
    )
    mocker.patch(
        "superset.daos.database.DatabaseDAO.find_by_id", return_value=env.database
    )
    original = env.connection.cursor
    cancels: list[Any] = []
    fetches: list[Any] = []

    def cursor(**kwargs: Any) -> CallbackCursor:
        result = original(**kwargs)
        cancel = mocker.spy(result, "cancel")
        if cancel_fails:
            cancel.side_effect = ConnectionError("native cancellation unavailable")
        cancels.append(cancel)
        fetches.append(mocker.spy(result, "fetchall"))

        def stop() -> None:
            # Repeated stats have already finished; the driver is returning.
            assert result.cancel_calls == 0
            assert cancel_chart_query_for_user("run") is False

        result.after_callback = stop
        return result

    env.connection.cursor = cursor
    with chart_query_run("run"), cancellable_chart_query("run", env.database):
        with pytest.raises(ChartQueryStoppedError, match="Query was stopped"):
            env.database.get_df("SELECT 'row'; SELECT 'never'")
        assert env.cache.get(_registry_key(42, "run")) is None
    cancels[0].assert_called_once_with()
    fetches[0].assert_not_called()
    kill.assert_called_once()
    assert len(env.cursors[0].executed) == 1


def test_post_execute_stop_does_not_native_cancel_pyhive(
    setup_stop: Any, mocker: MockerFixture
) -> None:
    """The shared engine capability never enables native cleanup for PyHive."""
    env = setup_stop
    mocker.patch("superset.tasks.query_cancel.cancel_chart_query", return_value=False)
    mocker.patch(
        "superset.daos.database.DatabaseDAO.find_by_id", return_value=env.database
    )
    env.database.sqlalchemy_uri = "trino+pyhive://user@localhost:8080/tpch/tiny"
    with cancellable_chart_query("run", env.database):
        cursor = TrinoEngineSpec.get_chart_cursor(env.connection, env.database)
        cursor.execute("SELECT 1")
        notify_cursor(cursor, env.database, CursorPhase.SUBMITTED)
        cancel_chart_query_for_user("run")
        with pytest.raises(ChartQueryStoppedError):
            notify_cursor(cursor, env.database, CursorPhase.SUBMITTED)
        assert cursor.cancel_calls == 0


def test_retained_callback_cannot_publish_into_a_later_run(setup_stop: Any) -> None:
    """A cursor from a retired scope cannot register work for a different run."""
    env = setup_stop
    with cancellable_chart_query("first", env.database):
        cursor = TrinoEngineSpec.get_chart_cursor(env.connection, env.database)
        cursor.execute("SELECT 1")
    with cancellable_chart_query("second", env.database):
        assert cursor.callback is not None
        cursor.query_id = "foreign_query"
        cursor.callback({"queryId": cursor.query_id})
        assert env.cache.get(_registry_key(42, "second")) is None
    assert env.cache.get(_registry_key(42, "first")) is None


def test_concurrent_stops_target_only_the_published_statement(
    setup_stop: Any,
    mocker: MockerFixture,
    app: Any,
) -> None:
    """Duplicate Stop requests may race, but never republish or change targets."""
    env = setup_stop
    barrier = Barrier(2)
    attempts: list[str] = []
    outcomes: list[bool] = []
    mocker.patch(
        "superset.daos.database.DatabaseDAO.find_by_id", return_value=env.database
    )

    def cancel(database: Database, query_id: str) -> bool:
        attempts.append(query_id)
        number = len(attempts)
        barrier.wait(3)
        # A real engine may decline a second kill of an already-killed ID.
        return number == 1

    mocker.patch("superset.tasks.query_cancel.cancel_chart_query", side_effect=cancel)

    def stop() -> None:
        with app.app_context():
            g.user = SimpleNamespace(id=42)
            outcomes.append(cancel_chart_query_for_user("run"))

    with cancellable_chart_query("run", env.database):
        cursor = TrinoEngineSpec.get_chart_cursor(env.connection, env.database)
        cursor.execute("SELECT 1")
        peers = [Thread(target=stop), Thread(target=stop)]
        for peer in peers:
            peer.start()
        for peer in peers:
            peer.join(4)
            assert not peer.is_alive()
        assert env.cache.get(_registry_key(42, "run")) is None
        with pytest.raises(ChartQueryStoppedError):
            notify_cursor(cursor, env.database, CursorPhase.SUBMITTED)
    assert sorted(outcomes) == [False, True]
    assert attempts == ["query_1", "query_1"]
    assert env.cache.get(_registry_key(42, "run")) is None
