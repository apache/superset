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
"""Athena's query-start callback publishes synchronous chart Stop handles.

The fakes below follow PyAthena 4.x: ``Connection.cursor()`` accepts an
``on_start_query_execution`` callback, and ``Cursor.execute()`` sets
``query_id`` after ``StartQueryExecution``, calls the callback, then blocks
polling until the query reaches a terminal state.
"""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from cachelib import SimpleCache
from flask import g
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset.db_engine_specs.athena import AthenaEngineSpec
from superset.models.core import Database
from superset.tasks.query_cancel import (
    _registry_key,
    cancel_chart_query_for_user,
    cancellable_chart_query,
    capture_cancel_id,
    chart_query_run,
    ChartQueryStoppedError,
)

QUERY_IDS = [
    "11111111-2222-3333-4444-555555555555",
    "66666666-7777-8888-9999-000000000000",
]


class FakeAthenaClient:
    """The ``StopQueryExecution`` side of a boto3 Athena client."""

    def __init__(self) -> None:
        self.stopped: list[str] = []

    def stop_query_execution(self, QueryExecutionId: str) -> dict[str, Any]:  # noqa: N803
        self.stopped.append(QueryExecutionId)
        return {}


class FakeAthenaCursor:
    """A PyAthena cursor whose ``execute`` blocks until the query is terminal."""

    description = [("v", "varchar", None, None, None, None, None)]

    def __init__(
        self,
        connection: "FakeAthenaConnection",
        on_start_query_execution: Callable[[str], None] | None,
    ) -> None:
        self.connection = connection
        self.on_start_query_execution = on_start_query_execution
        self.query_id: str | None = None
        self.executed: list[str] = []
        # Runs while ``execute`` is still blocked polling the query's state.
        self.while_running: Callable[[], None] = lambda: None

    def execute(self, sql: str) -> "FakeAthenaCursor":
        self.executed.append(sql)
        self.query_id = self.connection.next_query_id()
        if self.on_start_query_execution:
            self.on_start_query_execution(self.query_id)
        self.while_running()
        if self.query_id in self.connection.client.stopped:
            # PyAthena raises OperationalError(state_change_reason) for a
            # query that ends in any state other than SUCCEEDED.
            raise RuntimeError("Query cancelled by user")
        return self

    def fetchall(self) -> list[tuple[str]]:
        return [("row",)]

    def close(self) -> None:
        pass


class FakeAthenaConnection:
    """A PyAthena connection; ``on_start_query_execution`` marks 4.x support."""

    def __init__(self) -> None:
        self.on_start_query_execution: Callable[[str], None] | None = None
        self.client = FakeAthenaClient()
        self.cursors: list[FakeAthenaCursor] = []
        self.cursor_kwargs: list[dict[str, Any]] = []
        self._issued = 0

    def next_query_id(self) -> str:
        query_id = QUERY_IDS[self._issued % len(QUERY_IDS)]
        self._issued += 1
        return query_id

    def cursor(self, **kwargs: Any) -> FakeAthenaCursor:
        self.cursor_kwargs.append(kwargs)
        cursor = FakeAthenaCursor(self, kwargs.get("on_start_query_execution"))
        self.cursors.append(cursor)
        return cursor

    def close(self) -> None:
        pass


@pytest.fixture
def setup_stop(mocker: MockerFixture, session: Session) -> Any:
    """Persist a real Athena Database and use a real cache and a fake driver."""
    Database.__table__.create(session.get_bind())
    Database.metadata.tables["ssh_tunnels"].create(session.get_bind())
    Database.metadata.tables["logs"].create(session.get_bind())
    session.execute(
        Database.__table__.insert().values(
            id=1,
            database_name="athena-stop-test",
            sqlalchemy_uri=(
                "awsathena+rest://@athena.us-east-1.amazonaws.com/default"
                "?s3_staging_dir=s3%3A//bucket/results/"
            ),
        )
    )
    session.commit()
    database = session.get(Database, 1)
    assert database is not None
    cache = SimpleCache()
    mocker.patch("superset.extensions.cache_manager._chart_query_cancel_cache", cache)
    mocker.patch("superset.models.core.event_logger", new=MagicMock())
    mocker.patch("superset.daos.database.DatabaseDAO.find_by_id", return_value=database)
    g.user = SimpleNamespace(id=42)

    connection = FakeAthenaConnection()
    raw = mocker.patch.object(database, "get_raw_connection")
    raw.return_value.__enter__.return_value = connection
    # The Stop request cancels over a fresh connection to the same database.
    engine = mocker.patch.object(database, "get_sqla_engine")
    engine.return_value.__enter__.return_value.raw_connection.return_value = connection
    return SimpleNamespace(database=database, cache=cache, connection=connection)


def test_stop_during_blocked_execute_stops_the_athena_query(setup_stop: Any) -> None:
    """Stop while ``execute`` is still polling sends ``StopQueryExecution``."""
    env = setup_stop
    original_cursor = env.connection.cursor
    stop_results: list[bool] = []

    def cursor(**kwargs: Any) -> FakeAthenaCursor:
        result = original_cursor(**kwargs)
        result.while_running = lambda: stop_results.append(
            cancel_chart_query_for_user("run")
        )
        return result

    env.connection.cursor = cursor
    with chart_query_run("run"), cancellable_chart_query("run", env.database):
        with pytest.raises(Exception, match="Query cancelled by user"):
            env.database.get_df("SELECT 'row' AS v")
    assert stop_results == [True]
    assert env.connection.client.stopped == [QUERY_IDS[0]]
    assert env.cache.get(_registry_key(42, "run")) is None


def test_handle_is_visible_before_execute_returns(setup_stop: Any) -> None:
    """The callback, not the post-execute hook, publishes each statement once."""
    env = setup_stop
    original_cursor = env.connection.cursor
    observed: list[Any] = []
    writes: list[str] = []
    original_set = env.cache.set

    def record(key: str, value: Any, **kwargs: Any) -> Any:
        if isinstance(value, dict):
            writes.append(value["cancel_query_id"])
        return original_set(key, value, **kwargs)

    env.cache.set = record

    def cursor(**kwargs: Any) -> FakeAthenaCursor:
        result = original_cursor(**kwargs)
        result.while_running = lambda: observed.append(
            env.cache.get(_registry_key(42, "run"))
        )
        return result

    env.connection.cursor = cursor
    with cancellable_chart_query("run", env.database):
        result = env.database.get_df("SELECT 'row' AS v; SELECT 'row' AS v")
        # RELEASED retires the handle before the chart scope ends.
        assert env.cache.get(_registry_key(42, "run")) is None
    assert result["v"].tolist() == ["row"]
    assert observed == [
        {"database_id": 1, "cancel_query_id": QUERY_IDS[0]},
        {"database_id": 1, "cancel_query_id": QUERY_IDS[1]},
    ]
    # The post-execute notification does not republish the same ID.
    assert writes == QUERY_IDS
    assert env.connection.client.stopped == []


def test_stop_before_the_id_exists_is_honored_once_it_does(setup_stop: Any) -> None:
    """A Stop with no handle to kill yet stops the query once Athena names it."""
    env = setup_stop
    original_cursor = env.connection.cursor
    stop_results: list[bool] = []
    after_start: list[str] = []

    def cursor(**kwargs: Any) -> FakeAthenaCursor:
        result = original_cursor(**kwargs)
        callback = result.on_start_query_execution
        if callback is None:
            # The Stop request's own cursor, opened to send the cancel.
            return result

        def on_start(query_id: str) -> None:
            # Stop lands after StartQueryExecution, before the ID is published.
            stop_results.append(cancel_chart_query_for_user("run"))
            callback(query_id)
            after_start.append(query_id)

        result.on_start_query_execution = on_start
        return result

    env.connection.cursor = cursor
    with chart_query_run("run"), cancellable_chart_query("run", env.database):
        with pytest.raises(ChartQueryStoppedError, match="Query was stopped"):
            env.database.get_df("SELECT 'row' AS v; SELECT 'never'")
    # No handle existed when Stop was requested.
    assert stop_results == [False]
    assert env.connection.client.stopped == [QUERY_IDS[0]]
    # The stop interrupted execute() instead of letting it keep polling.
    assert after_start == []
    assert len(env.connection.cursors[0].executed) == 1
    assert env.cache.get(_registry_key(42, "run")) is None


@pytest.mark.parametrize("sink", [False, True])
def test_no_stop_scope_means_no_callback(setup_stop: Any, sink: bool) -> None:
    """SQL Lab, async tasks and other cursor callers keep a plain cursor."""
    env = setup_stop
    if sink:
        with capture_cancel_id(lambda *args: None):
            cursor = AthenaEngineSpec.get_chart_cursor(env.connection, env.database)
    else:
        cursor = AthenaEngineSpec.get_chart_cursor(env.connection, env.database)
    assert cursor.on_start_query_execution is None
    assert env.connection.cursor_kwargs == [{}]


def test_driver_without_the_callback_keeps_running_charts(setup_stop: Any) -> None:
    """A connection without the callback (PyAthenaJDBC) gets a plain cursor."""
    env = setup_stop
    del env.connection.on_start_query_execution
    calls: list[dict[str, Any]] = []
    original_cursor = env.connection.cursor

    def cursor(**kwargs: Any) -> FakeAthenaCursor:
        # Like PyAthenaJDBC, reject the keyword outright.
        if kwargs:
            raise TypeError(f"unexpected keyword arguments {sorted(kwargs)}")
        calls.append(kwargs)
        return original_cursor()

    env.connection.cursor = cursor
    with cancellable_chart_query("run", env.database):
        result = env.database.get_df("SELECT 'row' AS v")
    assert result["v"].tolist() == ["row"]
    assert calls == [{}]


def test_pool_proxy_is_unwrapped_to_find_the_driver_connection(
    setup_stop: Any,
) -> None:
    """SQLAlchemy's pooled connection is checked through ``driver_connection``."""
    env = setup_stop
    proxy = SimpleNamespace(
        driver_connection=env.connection, cursor=env.connection.cursor
    )
    with cancellable_chart_query("run", env.database):
        cursor = AthenaEngineSpec.get_chart_cursor(proxy, env.database)
    assert cursor.on_start_query_execution is not None


def test_retained_callback_cannot_publish_into_a_later_run(setup_stop: Any) -> None:
    """A cursor from a retired scope cannot register work for a different run."""
    env = setup_stop
    with cancellable_chart_query("first", env.database):
        cursor = AthenaEngineSpec.get_chart_cursor(env.connection, env.database)
        cursor.execute("SELECT 1")
    with cancellable_chart_query("second", env.database):
        assert cursor.on_start_query_execution is not None
        cursor.query_id = QUERY_IDS[1]
        cursor.on_start_query_execution(cursor.query_id)
        assert env.cache.get(_registry_key(42, "second")) is None
    assert env.cache.get(_registry_key(42, "first")) is None


def test_publication_failure_does_not_break_the_query(setup_stop: Any) -> None:
    """A failing cache forfeits Stop, never the chart's results."""
    env = setup_stop

    def unavailable(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("cache unavailable")

    env.cache.set = unavailable
    with cancellable_chart_query("run", env.database):
        result = env.database.get_df("SELECT 'row' AS v")
    assert result["v"].tolist() == ["row"]
