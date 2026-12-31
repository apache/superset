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
"""Unit tests for GTF chart-data query cancellation (Phase 2)."""

import copy
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, ExitStack
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import ANY, call, MagicMock, patch
from uuid import UUID

import pytest
from pytest_mock import MockerFixture

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.db_engine_specs.base import BaseEngineSpec, TIME_LIMIT_EXCEPTIONS
from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec
from superset.db_engine_specs.databricks import DatabricksPythonConnectorEngineSpec
from superset.db_engine_specs.impala import ImpalaEngineSpec
from superset.db_engine_specs.ocient import OcientEngineSpec
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.exceptions import QueryStoppedException
from superset.models.core import Database
from superset.models.sql_lab import Query
from superset.superset_typing import AdhocColumn
from superset.tasks.context import TaskContext
from superset.tasks.query_cancel import (
    _cancel_id_sink,
    _CancellationQuery,
    cancel_chart_query,
    capture_cancel_id,
    capture_cancel_query_id,
    ChartQueryAbortedError,
    CursorPhase,
    notify_cursor,
    tracked_cursor,
)


def _mock_database(cancel_result: bool = True):
    database = MagicMock()
    database.id = 5
    cursor = MagicMock()
    conn = MagicMock()
    conn.cursor.return_value = cursor
    engine = MagicMock()
    engine.raw_connection.return_value = conn
    database.get_sqla_engine.return_value.__enter__ = MagicMock(return_value=engine)
    database.get_sqla_engine.return_value.__exit__ = MagicMock(return_value=None)
    database.db_engine_spec.cancel_query.return_value = cancel_result
    return database, cursor


def _app_with_stats(stats: MagicMock) -> MagicMock:
    app = MagicMock()
    app.config = {"STATS_LOGGER": stats}
    return app


# --- capture seam ---------------------------------------------------------


def test_notify_cursor_is_noop_without_a_sink() -> None:
    # No sink registered: must not raise and must not touch the cursor.
    assert _cancel_id_sink.get() is None
    notify_cursor(MagicMock(), MagicMock())


def test_capture_cancel_id_sets_and_resets_the_sink() -> None:
    sink = MagicMock()
    with capture_cancel_id(sink):
        cursor, database = MagicMock(), MagicMock()
        notify_cursor(cursor, database)
        notify_cursor(cursor, database, CursorPhase.SUBMITTED)
        assert sink.call_args_list == [
            call(cursor, database, CursorPhase.OPENED),
            call(cursor, database, CursorPhase.SUBMITTED),
        ]
    assert _cancel_id_sink.get() is None


def test_notify_cursor_swallows_sink_errors() -> None:
    with capture_cancel_id(MagicMock(side_effect=RuntimeError("boom"))):
        # A capture failure only forfeits cancellability; it must not raise.
        notify_cursor(MagicMock(), MagicMock())


def test_notify_cursor_propagates_an_accepted_abort() -> None:
    # The abort is the one signal a sink may raise: it stops the task's work.
    with capture_cancel_id(MagicMock(side_effect=ChartQueryAbortedError())):
        with pytest.raises(ChartQueryAbortedError):
            notify_cursor(MagicMock(), MagicMock(), CursorPhase.SUBMITTING)


def test_tracked_cursor_notifies_the_failure_when_the_cursor_fails() -> None:
    sink = MagicMock()
    cursor, database = MagicMock(), MagicMock()
    with capture_cancel_id(sink):
        with pytest.raises(RuntimeError):
            with tracked_cursor(cursor, database):
                raise RuntimeError("statement failed")
    assert sink.call_args_list == [
        call(cursor, database, CursorPhase.OPENED),
        call(cursor, database, CursorPhase.FAILED),
    ]


# --- cancel helper --------------------------------------------------------


def test_cancel_chart_query_success() -> None:
    stats = MagicMock()
    database, cursor = _mock_database(cancel_result=True)

    assert cancel_chart_query(database, "123", _app_with_stats(stats)) is True
    # Called with the live cursor, a Query stand-in bound to this database, and id.
    call = database.db_engine_spec.cancel_query.call_args
    assert call.args[0] is cursor
    assert isinstance(call.args[1], _CancellationQuery)
    assert call.args[1].database is database
    assert call.args[2] == "123"
    stats.incr.assert_any_call("gtf.query.cancel")


def test_cancellation_query_stub_exposes_expected_attributes() -> None:
    database = MagicMock()
    query = _CancellationQuery(database)
    # id is None so an engine that cancels by query id declines rather than raises.
    assert query.id is None
    assert query.database is database
    query.set_extra_json_key("early_cancel_query", True)
    assert query.extra["early_cancel_query"] is True


def test_capture_cancel_query_id_passes_a_query_stub() -> None:
    database = MagicMock()
    database.db_engine_spec.get_cancel_query_id.return_value = "42"
    cursor = MagicMock()

    assert capture_cancel_query_id(database, cursor) == "42"
    call = database.db_engine_spec.get_cancel_query_id.call_args
    assert call.args[0] is cursor
    assert isinstance(call.args[1], _CancellationQuery)


def test_cancel_chart_query_reports_failure_when_engine_declines() -> None:
    stats = MagicMock()
    database, _ = _mock_database(cancel_result=False)

    assert cancel_chart_query(database, "123", _app_with_stats(stats)) is False
    stats.incr.assert_any_call("gtf.query.cancel_failed")


def test_cancel_chart_query_swallows_exceptions() -> None:
    stats = MagicMock()
    database, _ = _mock_database()
    database.get_sqla_engine.side_effect = RuntimeError("no connection")

    assert cancel_chart_query(database, "123", _app_with_stats(stats)) is False
    stats.incr.assert_any_call("gtf.query.cancel_failed")


# --- capture wiring in execute_chart_query --------------------------------


def _query_context(cancel_id):
    qc = MagicMock()
    spec = qc.datasource.database.db_engine_spec
    spec.get_cancel_query_id.return_value = cancel_id
    spec.has_query_id_before_execute = True
    return qc


def test_capture_registers_one_abort_handler_and_follows_each_cursor() -> None:
    """The first id registers the abort handler; each later cursor replaces it.

    For engines that expose the id before execution, every cursor's id is read
    when it opens, so a second cursor (e.g. a time comparison) replaces the first
    one's id instead of leaving the abort to cancel a session that is done.
    """
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx = MagicMock()
    qc = _query_context("42")
    database = qc.datasource.database
    with (
        patch("superset.tasks.async_queries.get_context", return_value=ctx),
        patch("superset.tasks.async_queries.current_app"),
        patch("superset.tasks.async_queries.cancel_chart_query") as cancel,
    ):
        with _capture_query_cancellation(qc):
            sink = _cancel_id_sink.get()
            assert sink is not None
            sink(MagicMock(), database, CursorPhase.OPENED)  # registers handler
            sink(MagicMock(), database, CursorPhase.RELEASED)
            database.db_engine_spec.get_cancel_query_id.return_value = "43"
            sink(MagicMock(), database, CursorPhase.OPENED)  # second cursor
            ctx.on_abort.call_args.args[0]()  # abort while it runs

    ctx.on_abort.assert_called_once()
    # The first handle is persisted (for the orphan reaper) before on_abort,
    # whose write flushes it — assert both the call and the ordering.
    ctx.set_cancellation.assert_called_once_with(database.id, "42")
    ordered = [c[0] for c in ctx.method_calls]
    assert ordered.index("set_cancellation") < ordered.index("on_abort")
    # Cleared when the first cursor was released, then replaced by the second.
    assert ctx.persist_cancellation.call_args_list == [
        call(database.id, None),
        call(database.id, "43"),
    ]
    cancel.assert_called_once_with(database, "43", ANY)


def test_capture_skips_abort_handler_when_engine_has_no_cancel_id() -> None:
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx = MagicMock()
    qc = _query_context(None)
    database = qc.datasource.database
    with (
        patch("superset.tasks.async_queries.get_context", return_value=ctx),
        patch("superset.tasks.async_queries.current_app"),
    ):
        with _capture_query_cancellation(qc):
            sink = _cancel_id_sink.get()
            assert sink is not None
            for phase in CursorPhase:
                sink(MagicMock(), database, phase)

    ctx.on_abort.assert_not_called()
    ctx.set_cancellation.assert_not_called()
    ctx.persist_cancellation.assert_not_called()


@pytest.mark.parametrize("has_query_id_before_execute", [True, False])
def test_cursor_on_another_database_is_never_captured(
    has_query_id_before_execute: bool,
) -> None:
    """A query on another database (e.g. an annotation layer's) is never the handle.

    Its id would be cancelled against the task's database, so it must neither be
    read nor make the task abortable, whichever phase the engine is read in.
    """
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx = MagicMock()
    qc = _query_context("42")
    database = qc.datasource.database
    database.id = 7
    database.db_engine_spec.has_query_id_before_execute = has_query_id_before_execute
    other_database = MagicMock()
    other_database.id = 8
    with (
        patch("superset.tasks.async_queries.get_context", return_value=ctx),
        patch("superset.tasks.async_queries.current_app"),
    ):
        with _capture_query_cancellation(qc):
            sink = _cancel_id_sink.get()
            assert sink is not None
            for phase in CursorPhase:
                sink(MagicMock(), other_database, phase)

    database.db_engine_spec.get_cancel_query_id.assert_not_called()
    other_database.db_engine_spec.get_cancel_query_id.assert_not_called()
    ctx.on_abort.assert_not_called()
    ctx.set_cancellation.assert_not_called()
    ctx.persist_cancellation.assert_not_called()


def test_task_context_set_cancellation_merges_into_properties_cache() -> None:
    from superset.tasks.context import TaskContext

    task = MagicMock()
    task.uuid = "u"
    task.properties_dict = {"is_abortable": False}
    task.payload_dict = {}
    ctx = TaskContext(task)

    ctx.set_cancellation(7, "42")

    # Merged into the cache's private.task namespace (no write); a later
    # _set_abortable flush persists them together, and existing cached keys and
    # the framework namespace are preserved.
    assert ctx._properties_cache["private"]["task"]["cancel_database_id"] == 7
    assert ctx._properties_cache["private"]["task"]["cancel_query_id"] == "42"
    assert ctx._properties_cache["is_abortable"] is False


def test_capture_is_noop_without_a_database() -> None:
    from superset.tasks.async_queries import _capture_query_cancellation

    qc = MagicMock()
    qc.datasource.database = None
    with patch("superset.tasks.async_queries.get_context") as get_context:
        with _capture_query_cancellation(qc):
            assert _cancel_id_sink.get() is None
    get_context.assert_not_called()


# --- synchronous Explore cancellation registry ----------------------------


class _FakeCache:
    """Minimal dict-backed stand-in for ``cache_manager.cache``.

    Real storage (rather than a MagicMock) so the user-scoping of the registry
    keys is genuinely exercised end to end.
    """

    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    def set(self, key: str, value: object, timeout: int | None = None) -> None:
        self.store[key] = value

    def get(self, key: str) -> object | None:
        return self.store.get(key)

    def delete(self, key: str) -> None:
        self.store.pop(key, None)


@contextmanager
def _registry_env(user_id: int | None, cache: "_FakeCache"):
    """Run with a given current user and a shared fake cache backend."""
    # ``cache_manager.chart_query_cancel_cache`` is a read-only property; swap
    # the backing attribute.
    with (
        patch("superset.utils.core.get_user_id", return_value=user_id),
        patch("superset.extensions.cache_manager._chart_query_cancel_cache", cache),
        patch("superset.tasks.query_cancel._registry_ttl", return_value=60),
    ):
        yield


def _run_cancellable(client_id, database, cache, user_id, cancel_id="engine-1"):
    """Drive one cancellable query, returning whether a handle was live inside it."""
    from superset.tasks.query_cancel import cancellable_chart_query

    with _registry_env(user_id, cache):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            return_value=cancel_id,
        ):
            with cancellable_chart_query(client_id, database):
                # Stands in for Database._execute_sql_with_mutation_and_logging
                # handing the live cursor to the active sink before executing.
                notify_cursor(MagicMock(), database)
                inside = dict(cache.store)
    return inside


def test_registry_key_is_scoped_by_user() -> None:
    """The same ``client_id`` under two users maps to two distinct keys."""
    from superset.tasks.query_cancel import _registry_key

    # Same client_id under two users must not collide.
    assert _registry_key(1, "abc") != _registry_key(2, "abc")
    assert "abc" in _registry_key(1, "abc")


def test_cancellable_chart_query_publishes_then_discards_the_handle() -> None:
    """A captured handle is live for the query's duration, then removed."""
    cache = _FakeCache()
    database = MagicMock()
    database.id = 5

    inside = _run_cancellable("client-1", database, cache, user_id=1)

    # Live for the duration of the query...
    assert inside == {
        "chart-query-cancel:1:client-1": {
            "database_id": 5,
            "cancel_query_id": "engine-1",
        }
    }
    # ...and cleaned up once it returns.
    assert cache.store == {}


def test_cancellable_chart_query_republishes_for_each_cursor() -> None:
    """Every cursor the query opens refreshes the handle to its own session.

    One query object can run several statements in turn (the grouping-sets
    fallback does), each on whatever pooled connection it gets, so the handle
    must follow the statement that is executing now rather than the first one.
    """
    from superset.tasks.query_cancel import cancellable_chart_query

    cache = _FakeCache()
    database = MagicMock()
    database.id = 5
    seen: list[object] = []

    with _registry_env(1, cache):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            side_effect=["engine-1", "engine-2"],
        ):
            with cancellable_chart_query("client-1", database):
                notify_cursor(MagicMock(), database)
                seen.append(cache.store["chart-query-cancel:1:client-1"])
                notify_cursor(MagicMock(), database)
                seen.append(cache.store["chart-query-cancel:1:client-1"])

    assert seen == [
        {"database_id": 5, "cancel_query_id": "engine-1"},
        {"database_id": 5, "cancel_query_id": "engine-2"},
    ]
    assert cache.store == {}


def test_cancellable_chart_query_is_noop_without_a_client_id() -> None:
    """Requests that carry no ``client_id`` register nothing."""
    cache = _FakeCache()
    database = MagicMock()
    database.id = 5

    assert _run_cancellable(None, database, cache, user_id=1) == {}


def test_cancellable_chart_query_is_noop_without_a_database() -> None:
    """Datasources without a database (e.g. annotations) register nothing."""
    cache = _FakeCache()

    assert _run_cancellable("client-1", None, cache, user_id=1) == {}


def test_cancellable_chart_query_is_noop_for_an_anonymous_request() -> None:
    """An anonymous request has no user id to scope a handle to."""
    # An anonymous viewer has no user id to scope the handle to, and an unscoped
    # handle would be cancellable by any other anonymous visitor.
    cache = _FakeCache()
    database = MagicMock()
    database.id = 5

    assert _run_cancellable("client-1", database, cache, user_id=None) == {}


def test_cancellable_chart_query_publishes_nothing_when_engine_has_no_cancel_id() -> (
    None
):
    """Engines with no pre-execution cancel id leave the query non-cancellable."""
    cache = _FakeCache()
    database = MagicMock()
    database.id = 5

    assert _run_cancellable("client-1", database, cache, 1, cancel_id=None) == {}


def test_cancel_chart_query_for_user_cancels_its_own_query() -> None:
    """Cancelling one's own registered query hits the engine and cleans up."""
    from superset.tasks.query_cancel import (
        _cancel_requested_key,
        cancel_chart_query_for_user,
    )

    cache = _FakeCache()
    cache.store["chart-query-cancel:1:client-1"] = {
        "database_id": 5,
        "cancel_query_id": "engine-1",
    }
    database = MagicMock()

    with _registry_env(1, cache):
        with (
            patch(
                "superset.daos.database.DatabaseDAO.find_by_id", return_value=database
            ),
            patch(
                "superset.tasks.query_cancel.cancel_chart_query", return_value=True
            ) as cancel,
        ):
            assert cancel_chart_query_for_user("client-1") is True

    cancel.assert_called_once_with(database, "engine-1")
    # A cancelled query's handle is dropped rather than left to expire; the
    # run's cancel intent stays until the run itself ends (see chart_query_run).
    assert cache.store == {_cancel_requested_key(1, "client-1"): True}


def test_cancel_chart_query_for_user_bypasses_the_database_base_filter() -> None:
    """Stop must work for ``all_datasource_access`` users with no database grants.

    The database base filter hides every database from such a user, so the
    lookup only succeeds when it skips the filter.
    """
    from superset.tasks.query_cancel import cancel_chart_query_for_user

    cache = _FakeCache()
    cache.store["chart-query-cancel:1:client-1"] = {
        "database_id": 5,
        "cancel_query_id": "engine-1",
    }
    database = MagicMock()

    def find_by_id(_id: int, skip_base_filter: bool = False) -> MagicMock | None:
        # A user without per-database grants only sees the row unfiltered.
        return database if skip_base_filter else None

    with _registry_env(1, cache):
        with (
            patch(
                "superset.daos.database.DatabaseDAO.find_by_id",
                side_effect=find_by_id,
            ),
            patch(
                "superset.tasks.query_cancel.cancel_chart_query", return_value=True
            ) as cancel,
        ):
            assert cancel_chart_query_for_user("client-1") is True

    cancel.assert_called_once_with(database, "engine-1")


def test_cancel_chart_query_for_user_does_not_discard_a_newer_handle() -> None:
    """A stale handle's cancellation must not clobber a fresher cursor's handle.

    Sequential cursors in a multi-statement query (e.g. the grouping-sets
    fallback) republish the same key. A Stop that reads the cache in the gap
    between one cursor finishing and the next cursor's republish resolves the
    finished cursor's stale id; if the engine reports that cancellation
    successful anyway, discarding must not remove the entry a later cursor has
    since published for the statement that is actually still running.
    """
    from superset.tasks.query_cancel import (
        _cancel_requested_key,
        cancel_chart_query_for_user,
    )

    cache = _FakeCache()
    cache.store["chart-query-cancel:1:client-1"] = {
        "database_id": 5,
        "cancel_query_id": "engine-1",  # the stale handle the Stop reads
    }
    database = MagicMock()

    def _republish_newer_handle(*_args: object, **_kwargs: object) -> bool:
        # A later cursor republishes its own handle while the stale
        # cancellation is in flight against the engine.
        cache.store["chart-query-cancel:1:client-1"] = {
            "database_id": 5,
            "cancel_query_id": "engine-2",
        }
        return True

    with _registry_env(1, cache):
        with (
            patch(
                "superset.daos.database.DatabaseDAO.find_by_id", return_value=database
            ),
            patch(
                "superset.tasks.query_cancel.cancel_chart_query",
                side_effect=_republish_newer_handle,
            ),
        ):
            assert cancel_chart_query_for_user("client-1") is True

    # The newer, still-live handle survives the stale cancellation's cleanup.
    assert cache.store == {
        "chart-query-cancel:1:client-1": {
            "database_id": 5,
            "cancel_query_id": "engine-2",
        },
        _cancel_requested_key(1, "client-1"): True,
    }


def test_cancel_chart_query_for_user_cannot_reach_another_users_query() -> None:
    """Regression test: ``client_id`` is untrusted, client-supplied input.

    User 1 has a running, cancellable query. User 2 asks to cancel that exact
    ``client_id``. Because the registry key embeds the requesting user, the
    lookup misses: no engine cancellation is attempted and user 1's handle is
    left untouched.
    """
    from superset.tasks.query_cancel import (
        _cancel_requested_key,
        _registry_key,
        cancel_chart_query_for_user,
    )

    cache = _FakeCache()
    victim_handle = {"database_id": 5, "cancel_query_id": "engine-1"}
    cache.store[_registry_key(1, "client-1")] = victim_handle

    with _registry_env(2, cache):
        with (
            patch("superset.daos.database.DatabaseDAO.find_by_id") as find_by_id,
            patch("superset.tasks.query_cancel.cancel_chart_query") as cancel,
        ):
            assert cancel_chart_query_for_user("client-1") is False

    cancel.assert_not_called()
    find_by_id.assert_not_called()
    # User 1's handle is untouched, and user 2's cancel intent lands in user
    # 2's own namespace, where user 1's run never looks.
    assert cache.store == {
        _registry_key(1, "client-1"): victim_handle,
        _cancel_requested_key(2, "client-1"): True,
    }


def test_cancellable_chart_query_cannot_overwrite_another_users_handle() -> None:
    """A client_id colliding with another user's lands in its own namespace."""
    from superset.tasks.query_cancel import _registry_key

    cache = _FakeCache()
    victim_handle = {"database_id": 5, "cancel_query_id": "engine-victim"}
    cache.store[_registry_key(1, "client-1")] = victim_handle

    database = MagicMock()
    database.id = 9
    inside = _run_cancellable(
        "client-1", database, cache, user_id=2, cancel_id="engine-attacker"
    )

    # The attacker's own entry is separate; the victim's is intact throughout.
    assert inside[_registry_key(1, "client-1")] == victim_handle
    assert inside[_registry_key(2, "client-1")] == {
        "database_id": 9,
        "cancel_query_id": "engine-attacker",
    }
    assert cache.store == {_registry_key(1, "client-1"): victim_handle}


def test_cancel_chart_query_for_user_returns_false_for_anonymous() -> None:
    """Anonymous callers can never resolve a handle, so nothing is cancelled."""
    from superset.tasks.query_cancel import cancel_chart_query_for_user

    cache = _FakeCache()
    with _registry_env(None, cache):
        with patch("superset.tasks.query_cancel.cancel_chart_query") as cancel:
            assert cancel_chart_query_for_user("client-1") is False
    cancel.assert_not_called()


def test_cancel_chart_query_for_user_returns_false_when_nothing_registered() -> None:
    """An unknown ``client_id`` is a miss, not an error."""
    from superset.tasks.query_cancel import cancel_chart_query_for_user

    cache = _FakeCache()
    with _registry_env(1, cache):
        with patch("superset.tasks.query_cancel.cancel_chart_query") as cancel:
            assert cancel_chart_query_for_user("missing") is False
    cancel.assert_not_called()


# --- run-level cancel intent ----------------------------------------------


def test_cancel_chart_query_for_user_records_intent_even_without_a_handle() -> None:
    """A Stop with nothing executing yet still flags the run to be skipped.

    Between statements (or before the first one) there is no handle to cancel,
    so the engine is never reached and the call reports nothing stopped; the
    recorded intent is what makes the run's next checkpoint bail out.
    """
    from superset.tasks.query_cancel import (
        cancel_chart_query_for_user,
        chart_query_cancel_requested,
    )

    cache = _FakeCache()

    with _registry_env(1, cache):
        with patch("superset.tasks.query_cancel.cancel_chart_query") as cancel:
            assert cancel_chart_query_for_user("client-1") is False
            assert chart_query_cancel_requested("client-1") is True

    cancel.assert_not_called()


def test_cancel_intent_is_scoped_by_user() -> None:
    """Another user's Stop naming the same ``client_id`` is invisible to this run."""
    from superset.tasks.query_cancel import (
        cancel_chart_query_for_user,
        chart_query_cancel_requested,
    )

    cache = _FakeCache()

    with _registry_env(2, cache):
        assert cancel_chart_query_for_user("client-1") is False

    with _registry_env(1, cache):
        assert chart_query_cancel_requested("client-1") is False


def test_cancel_intent_is_never_requested_without_a_client_id_or_a_user() -> None:
    cache = _FakeCache()
    from superset.tasks.query_cancel import chart_query_cancel_requested

    with _registry_env(1, cache):
        assert chart_query_cancel_requested(None) is False
    with _registry_env(None, cache):
        assert chart_query_cancel_requested("client-1") is False


def test_chart_query_run_keeps_an_earlier_stop_and_clears_it_at_the_end() -> None:
    """A Stop that beat the run to the cache is honoured inside, then dropped."""
    from superset.tasks.query_cancel import (
        cancel_chart_query_for_user,
        chart_query_cancel_requested,
        chart_query_run,
    )

    cache = _FakeCache()

    with _registry_env(1, cache):
        assert cancel_chart_query_for_user("client-1") is False
        with chart_query_run("client-1"):
            assert chart_query_cancel_requested("client-1") is True
        assert chart_query_cancel_requested("client-1") is False
    assert cache.store == {}


def test_chart_query_cancel_requested_is_false_when_the_cache_fails() -> None:
    """A registry outage must not stop a query that nobody asked to stop."""
    from superset.tasks.query_cancel import chart_query_cancel_requested

    cache = MagicMock()
    cache.get.side_effect = RuntimeError("cache down")

    with _registry_env(1, cache):
        assert chart_query_cancel_requested("client-1") is False


def test_notify_cursor_aborts_a_statement_whose_run_was_already_stopped() -> None:
    """A Stop recorded before the handle exists blocks the statement from running."""
    import pytest

    from superset.tasks.query_cancel import (
        _cancel_requested_key,
        cancellable_chart_query,
        ChartQueryStoppedError,
    )

    cache = _FakeCache()
    cache.store[_cancel_requested_key(1, "client-1")] = True
    database = MagicMock()
    database.id = 5

    with _registry_env(1, cache):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            return_value="engine-1",
        ):
            with cancellable_chart_query("client-1", database):
                with pytest.raises(ChartQueryStoppedError):
                    notify_cursor(MagicMock(), database)

    assert "chart-query-cancel:1:client-1" not in cache.store


def test_notify_cursor_aborts_when_stop_lands_during_publish() -> None:
    """A Stop arriving between the intent check and the publish is still honoured."""
    import pytest

    from superset.tasks import query_cancel
    from superset.tasks.query_cancel import (
        _cancel_requested_key,
        cancellable_chart_query,
        ChartQueryStoppedError,
    )

    cache = _FakeCache()
    database = MagicMock()
    database.id = 5
    real_publish = query_cancel._publish_cancel_handle

    def publish_then_stop(*args: object, **kwargs: object) -> None:
        real_publish(*args, **kwargs)  # type: ignore[arg-type]
        cache.store[_cancel_requested_key(1, "client-1")] = True

    with _registry_env(1, cache):
        with (
            patch(
                "superset.tasks.query_cancel.capture_cancel_query_id",
                return_value="engine-1",
            ),
            patch(
                "superset.tasks.query_cancel._publish_cancel_handle",
                side_effect=publish_then_stop,
            ),
        ):
            with cancellable_chart_query("client-1", database):
                with pytest.raises(ChartQueryStoppedError):
                    notify_cursor(MagicMock(), database)

    assert "chart-query-cancel:1:client-1" not in cache.store


def test_cancellable_chart_query_skips_a_statement_once_stopped() -> None:
    """A Stop recorded before a statement is submitted keeps it from running.

    Applies to cursors on other databases too, which never publish a handle of
    their own.
    """
    from superset.tasks.query_cancel import (
        _cancel_requested_key,
        cancellable_chart_query,
        ChartQueryStoppedError,
    )

    cache = _FakeCache()
    database = MagicMock()
    database.id = 5
    other_database = MagicMock()
    other_database.id = 6

    with _registry_env(1, cache):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            return_value=None,
        ):
            with cancellable_chart_query("client-1", database):
                notify_cursor(MagicMock(), database, CursorPhase.SUBMITTING)
                cache.store[_cancel_requested_key(1, "client-1")] = True
                for target in (database, other_database):
                    with pytest.raises(ChartQueryStoppedError):
                        notify_cursor(MagicMock(), target, CursorPhase.SUBMITTING)


def test_execute_path_registers_only_the_host_database_cursor() -> None:
    """
    The real execute path hands each cursor to the sink with the database that
    opened it, so a statement run on another database inside the host's
    cancellable span (e.g. an annotation source) never becomes the Stop target.
    """
    from superset.tasks.query_cancel import cancellable_chart_query

    cache = _FakeCache()
    key = "chart-query-cancel:1:client-1"
    host = Database(database_name="host", sqlalchemy_uri="sqlite://")
    host.id = 5
    other = Database(database_name="other", sqlalchemy_uri="sqlite://")
    other.id = 6
    during_execute: dict[int, dict[str, Any]] = {}

    def run(database: Database) -> None:
        def execute(*args: Any, **kwargs: Any) -> None:
            during_execute[database.id] = dict(cache.store)

        with (
            patch.object(database, "get_sqla_engine"),
            patch.object(database, "get_raw_connection"),
            patch.object(database.db_engine_spec, "fetch_data", return_value=[]),
            patch.object(database.db_engine_spec, "execute", side_effect=execute),
        ):
            database._execute_sql_with_mutation_and_logging(
                "SELECT 1", fetch_last_result=True
            )

    with _registry_env(1, cache):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            return_value="engine-1",
        ):
            with cancellable_chart_query("client-1", host):
                run(other)
                run(host)

    assert key not in during_execute[other.id]
    assert during_execute[host.id][key] == {
        "database_id": host.id,
        "cancel_query_id": "engine-1",
    }
    assert key not in cache.store


def test_cancellable_chart_query_retires_the_handle_when_the_cursor_ends() -> None:
    """A released cursor's session is never left behind as the Stop target."""
    from superset.tasks.query_cancel import cancellable_chart_query

    cache = _FakeCache()
    database = MagicMock()
    database.id = 5
    other_database = MagicMock()
    other_database.id = 6
    key = "chart-query-cancel:1:client-1"

    with _registry_env(1, cache):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            return_value="engine-1",
        ) as capture:
            with cancellable_chart_query("client-1", database):
                notify_cursor(MagicMock(), other_database)
                assert key not in cache.store
                notify_cursor(MagicMock(), database)
                assert cache.store[key] == {
                    "database_id": 5,
                    "cancel_query_id": "engine-1",
                }
                notify_cursor(MagicMock(), database, CursorPhase.RELEASED)
                assert key not in cache.store

    capture.assert_called_once()


def test_cancellable_chart_query_follows_each_submission_for_impala() -> None:
    """Engines without an id before execution publish after each submission."""
    from superset.tasks.query_cancel import cancellable_chart_query

    cache = _FakeCache()
    database = MagicMock()
    database.id = 5
    database.db_engine_spec.has_query_id_before_execute = False
    key = "chart-query-cancel:1:client-1"
    cursor = MagicMock()

    with _registry_env(1, cache):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            side_effect=["op-1", "op-2"],
        ):
            with cancellable_chart_query("client-1", database):
                notify_cursor(cursor, database)
                assert key not in cache.store
                notify_cursor(cursor, database, CursorPhase.SUBMITTING)
                notify_cursor(cursor, database, CursorPhase.SUBMITTED)
                assert cache.store[key] == {"database_id": 5, "cancel_query_id": "op-1"}
                notify_cursor(cursor, database, CursorPhase.SUBMITTING)
                assert key not in cache.store
                notify_cursor(cursor, database, CursorPhase.SUBMITTED)
                assert cache.store[key] == {"database_id": 5, "cancel_query_id": "op-2"}

    assert cache.store == {}


def test_cancellable_chart_query_cancels_a_submitted_impala_operation() -> None:
    """A Stop landing while an operation was submitted cancels it before fetch."""
    from superset.tasks.query_cancel import (
        _cancel_requested_key,
        cancellable_chart_query,
        ChartQueryStoppedError,
    )

    cache = _FakeCache()
    database = MagicMock()
    database.id = 5
    database.db_engine_spec.has_query_id_before_execute = False
    cursor = MagicMock()

    with _registry_env(1, cache):
        with (
            patch(
                "superset.tasks.query_cancel.capture_cancel_query_id",
                return_value="op-1",
            ),
            patch("superset.tasks.query_cancel.cancel_chart_query") as cancel,
        ):
            with cancellable_chart_query("client-1", database):
                notify_cursor(cursor, database, CursorPhase.SUBMITTING)
                cache.store[_cancel_requested_key(1, "client-1")] = True
                with pytest.raises(ChartQueryStoppedError):
                    notify_cursor(cursor, database, CursorPhase.SUBMITTED)

    cancel.assert_called_once_with(database, "op-1")
    assert "chart-query-cancel:1:client-1" not in cache.store


def _record_writes(mocker: MockerFixture) -> list[dict[str, Any]]:
    """Record the properties of each task metastore write instead of running it."""
    writes: list[dict[str, Any]] = []

    class RecordingUpdate:
        def __init__(
            self, task_uuid: Any, properties: Any = None, payload: Any = None
        ) -> None:
            writes.append(copy.deepcopy(properties))

        def run(self) -> bool:
            return True

    mocker.patch(
        "superset.commands.tasks.internal_update.InternalUpdateTaskCommand",
        RecordingUpdate,
    )
    return writes


def test_task_context_persist_cancellation_writes_and_clears_the_handle(
    mocker: MockerFixture,
) -> None:
    writes = _record_writes(mocker)
    task = MagicMock()
    task.uuid = "u"
    task.properties_dict = {
        "is_abortable": True,
        "private": {"framework": {"celery_task_id": "c1"}},
    }
    task.payload_dict = {}
    ctx = TaskContext(task)

    ctx.persist_cancellation(7, "42")
    ctx.persist_cancellation(7, None)

    # Each call writes at once and keeps the rest of the cache; a cleared handle
    # is written as None, which the orphan reaper skips.
    assert [write["private"] for write in writes] == [
        {
            "framework": {"celery_task_id": "c1"},
            "task": {"cancel_database_id": 7, "cancel_query_id": "42"},
        },
        {
            "framework": {"celery_task_id": "c1"},
            "task": {"cancel_database_id": 7, "cancel_query_id": None},
        },
    ]
    assert all(write["is_abortable"] is True for write in writes)


# --- chart-data queries through Database.get_df -----------------------------


@pytest.fixture
def task_context(mocker: MockerFixture) -> tuple[TaskContext, list[dict[str, Any]]]:
    """The running chart task's real TaskContext, with its metastore writes recorded.

    Its abort is fired by calling ``_on_abort_detected``, as the abort listener
    does; abort handlers then run once, in the calling thread.
    """
    writes = _record_writes(mocker)
    mocker.patch("superset.tasks.manager.TaskManager.listen_for_abort")
    task = MagicMock()
    task.uuid = UUID("b8b61b7b-1cd3-4a31-a74a-0a95341afc06")
    task.properties_dict = {}
    task.payload_dict = {}
    ctx = TaskContext(task)
    mocker.patch("superset.tasks.async_queries.get_context", return_value=ctx)
    return ctx, writes


def _persisted(writes: list[dict[str, Any]]) -> list[Any]:
    """The cancel id each metastore write carried for the orphan reaper, in order."""
    return [
        write["private"]["task"]["cancel_query_id"]
        for write in writes
        if "task" in (write.get("private") or {})
    ]


def _chart_query(database: Database) -> Any:
    return SimpleNamespace(datasource=SimpleNamespace(database=database))


class _FakeImpala:
    """Hands out HS2 operations, and records the statements and fetches."""

    def __init__(self) -> None:
        self.operations: list[SimpleNamespace] = []
        self.statements = 0
        self.fetches = 0
        # Runs while the n-th statement (1-based, not counting ``USE``) is being
        # submitted, which is when Impala plans it: the cursor does not hold its
        # operation yet.
        self.while_submitting: dict[int, Callable[[], None]] = {}
        # Runs while the n-th fetch (1-based) waits on its statement.
        self.while_fetching: dict[int, Callable[[], None]] = {}

    def submit(self, sql: str) -> SimpleNamespace:
        if not sql.startswith("USE "):
            self.statements += 1
            if self.statements in self.while_submitting:
                self.while_submitting[self.statements]()
        number = len(self.operations) + 1
        high, low = f"{number:016x}", f"{number + 0xA0:016x}"
        operation = SimpleNamespace(
            sql=sql,
            cancel_id=f"{high}:{low}",
            # The inverse of ImpalaEngineSpec.get_cancel_query_id's formatting.
            handle=SimpleNamespace(
                operationId=SimpleNamespace(guid=bytes.fromhex(low + high)[::-1])
            ),
        )
        self.operations.append(operation)
        return operation

    def fetch(self) -> list[tuple[Any, ...]]:
        self.fetches += 1
        if self.fetches in self.while_fetching:
            self.while_fetching[self.fetches]()
        return [(1,)]


class _FakeImpalaCursor:
    """An impyla-like cursor (impyla is an optional extra, absent in CI).

    Like ``HiveServer2Connection.cursor()``, opening a cursor on a URL that names
    a database runs ``USE <db>``, which leaves that finished operation in
    ``_last_operation``. ``execute_async`` clears it, and assigns the new
    operation only once the statement has been submitted.
    """

    description = [("one", "INT", None, None, None, None, None)]

    def __init__(self, impala: _FakeImpala, default_db: str | None) -> None:
        self._impala = impala
        self._last_operation: SimpleNamespace | None = None
        if default_db is not None:
            self.execute_async(f"USE {default_db}")

    def execute_async(self, sql: str) -> None:
        self._last_operation = None
        self._last_operation = self._impala.submit(sql)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._impala.fetch()


def _impala_database(
    mocker: MockerFixture,
    impala: _FakeImpala,
    *,
    database_id: int = 7,
    default_db: str | None = "sales",
) -> Database:
    """An Impala database whose connections open impyla-like cursors."""
    uri = "impala://coordinator:21050" + (f"/{default_db}" if default_db else "")
    database = Database(
        id=database_id, database_name=f"impala_{database_id}", sqlalchemy_uri=uri
    )
    # The execution event names the database's driver, which needs impyla.
    mocker.patch("superset.models.core.event_logger", new=MagicMock())
    mocker.patch.object(database, "get_sqla_engine")
    connection = MagicMock()
    connection.cursor.side_effect = lambda: _FakeImpalaCursor(impala, default_db)
    get_raw_connection = mocker.patch.object(database, "get_raw_connection")
    get_raw_connection.return_value.__enter__.return_value = connection
    # The engine's own fetch_data waits on the operation through impyla.
    mocker.patch.object(
        ImpalaEngineSpec,
        "fetch_data",
        side_effect=lambda cursor, limit=None: cursor.fetchall(),
    )
    return database


def test_impala_abort_cancels_the_running_select_not_the_use(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """Opening the cursor ran ``USE``; the abort cancels the chart's SELECT."""
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, writes = task_context
    impala = _FakeImpala()
    impala.while_fetching[1] = ctx._on_abort_detected
    database = _impala_database(mocker, impala)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 1 AS one")

    use, select = impala.operations
    assert use.sql == "USE sales"
    cancel.assert_called_once_with(database, select.cancel_id, ANY)
    # Persisted while the SELECT ran, cleared once its cursor was released.
    assert _persisted(writes) == [select.cancel_id, None]


def test_impala_without_a_url_database_is_abortable_once_the_cursor_opens(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """Without ``USE`` there is no id before execute; the task is abortable anyway."""
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, _ = task_context
    impala = _FakeImpala()
    abortable_while_submitting: list[bool] = []
    impala.while_submitting[1] = lambda: abortable_while_submitting.append(
        ctx._properties_cache.get("is_abortable", False)
    )
    impala.while_fetching[1] = ctx._on_abort_detected
    database = _impala_database(mocker, impala, default_db=None)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 1 AS one")

    (select,) = impala.operations
    assert abortable_while_submitting == [True]
    assert len(ctx._abort_handlers) == 1
    cancel.assert_called_once_with(database, select.cancel_id, ANY)


@pytest.mark.parametrize("statement", [1, 2])
def test_impala_abort_while_submitting_is_honored_once_the_id_is_published(
    mocker: MockerFixture,
    task_context: tuple[TaskContext, list[dict[str, Any]]],
    statement: int,
) -> None:
    """An abort while Impala plans a statement cancels it once its id exists.

    The handler runs once and finds nothing to cancel (the previous statement's
    id was retired), so the worker cancels the id it publishes, then stops
    before fetching or running the next statement.
    """
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, _ = task_context
    impala = _FakeImpala()
    impala.while_submitting[statement] = ctx._on_abort_detected
    database = _impala_database(mocker, impala)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with pytest.raises(ChartQueryAbortedError):
        with _capture_query_cancellation(_chart_query(database)):
            database.get_df("SELECT 1 AS a;\nSELECT 2 AS b;\nSELECT 3 AS c")

    # Nothing after the aborted statement was submitted or fetched.
    *_, aborted = impala.operations
    assert impala.statements == statement
    assert impala.fetches == statement - 1
    cancel.assert_called_once_with(database, aborted.cancel_id, ANY)


def test_impala_multi_statement_cancels_the_statement_that_is_running(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, _ = task_context
    impala = _FakeImpala()
    impala.while_fetching[2] = ctx._on_abort_detected  # the second statement's
    database = _impala_database(mocker, impala)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 1 AS a;\nSELECT 2 AS b")

    _, _, second = impala.operations
    cancel.assert_called_once_with(database, second.cancel_id, ANY)


def test_impala_abort_stops_before_the_next_statement(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, _ = task_context
    impala = _FakeImpala()
    impala.while_fetching[1] = ctx._on_abort_detected  # the first statement's
    database = _impala_database(mocker, impala)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with pytest.raises(ChartQueryAbortedError):
        with _capture_query_cancellation(_chart_query(database)):
            database.get_df("SELECT 1 AS a;\nSELECT 2 AS b")

    _, first = impala.operations  # the second statement was never submitted
    cancel.assert_called_once_with(database, first.cancel_id, ANY)


def test_impala_second_cursor_replaces_the_handle(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """A time comparison runs a second query, on its own cursor (and ``USE``)."""
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, _ = task_context
    impala = _FakeImpala()
    impala.while_fetching[2] = ctx._on_abort_detected  # the second query's
    database = _impala_database(mocker, impala)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 1 AS main")
        database.get_df("SELECT 1 AS shifted")

    _, _, _, shifted = impala.operations
    assert len(ctx._abort_handlers) == 1
    cancel.assert_called_once_with(database, shifted.cancel_id, ANY)


def test_impala_cursor_on_another_database_does_not_replace_the_handle(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """An annotation layer's query on another database runs in the same task."""
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, writes = task_context
    impala, annotation_impala = _FakeImpala(), _FakeImpala()
    annotation_impala.while_fetching[1] = ctx._on_abort_detected
    database = _impala_database(mocker, impala)
    annotation_database = _impala_database(mocker, annotation_impala, database_id=8)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 1 AS one")
        annotation_database.get_df("SELECT 1 AS annotation")
        # Once aborting, the task stops before its next statement.
        with pytest.raises(ChartQueryAbortedError):
            database.get_df("SELECT 1 AS one")

    _, select = impala.operations[:2]
    # Only the task's own operations were persisted, and the annotation query's
    # id was never cancelled against the task's database.
    assert _persisted(writes) == [select.cancel_id, None]
    cancel.assert_not_called()


def test_impala_persisted_handle_follows_the_running_operation(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    from superset.tasks.async_queries import _capture_query_cancellation

    _, writes = task_context
    impala = _FakeImpala()
    database = _impala_database(mocker, impala)

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 1 AS a;\nSELECT 2 AS b")
        database.get_df("SELECT 1 AS shifted")

    _, first, second, _, shifted = impala.operations
    # Abortable from the first cursor's opening, before any id existed.
    assert writes[0] == {"is_abortable": True}
    # Each id is persisted once its statement is submitted, and cleared before
    # the next statement and when the cursor is released.
    assert _persisted(writes) == [
        first.cancel_id,
        None,
        second.cancel_id,
        None,
        shifted.cancel_id,
        None,
    ]


def test_impala_capture_failure_leaves_no_stale_handle(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, writes = task_context
    impala = _FakeImpala()
    impala.while_fetching[2] = ctx._on_abort_detected  # the second statement's
    database = _impala_database(mocker, impala)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")
    get_cancel_query_id = ImpalaEngineSpec.get_cancel_query_id

    def fail_for_the_second_statement(cursor: Any, query: Any) -> str | None:
        if len(impala.operations) == 3:  # ``USE`` and both statements
            raise RuntimeError("capture failed")
        return get_cancel_query_id(cursor, query)

    mocker.patch.object(
        ImpalaEngineSpec,
        "get_cancel_query_id",
        side_effect=fail_for_the_second_statement,
    )

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 1 AS a;\nSELECT 2 AS b")

    _, first, _ = impala.operations
    # The first statement's id was retired: nothing stale is cancelled or reaped.
    cancel.assert_not_called()
    assert _persisted(writes) == [first.cancel_id, None]


def test_impala_handle_is_cleared_after_a_failed_write(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """A failed write leaves the id in the task's property cache, which its next
    write persists, so releasing the cursor still writes the cleared handle."""
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, writes = task_context
    impala = _FakeImpala()
    database = _impala_database(mocker, impala)
    write_to_db = ctx._write_to_db
    failed: list[str] = []

    def fail_the_first_handle_write() -> None:
        handle = (ctx._properties_cache.get("private") or {}).get("task") or {}
        if handle.get("cancel_query_id") and not failed:
            failed.append(handle["cancel_query_id"])
            raise RuntimeError("metastore unavailable")
        write_to_db()

    mocker.patch.object(ctx, "_write_to_db", side_effect=fail_the_first_handle_write)

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 1 AS one")
    # The task's next write, such as the one that publishes its cache key.
    ctx.update_task(payload={"cache_key": "key"}, immediate=True)

    _, select = impala.operations
    assert failed == [select.cancel_id]
    assert _persisted(writes) == [None, None]


def test_impala_timeout_outcome_is_read_after_its_cancel_returns(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """The worker stops once a timeout is accepted, which can be before the timer
    thread's cancel returns. The executor reads the abort handler's outcome after
    cleanup, which waits for it, so the task ends TIMED_OUT rather than FAILURE.
    """
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, _ = task_context
    mocker.patch("superset.commands.tasks.update.UpdateTaskCommand")
    impala = _FakeImpala()
    database = _impala_database(mocker, impala)
    cancelling, cancelled = threading.Event(), threading.Event()

    def slow_cancel(*args: Any) -> bool:
        cancelling.set()
        return cancelled.wait(5)

    cancel = mocker.patch(
        "superset.tasks.async_queries.cancel_chart_query", side_effect=slow_cancel
    )

    def time_out() -> None:
        ctx.start_timeout_timer(0)
        # The timer thread is cancelling the statement, which then finishes.
        assert cancelling.wait(5)

    impala.while_fetching[1] = time_out

    with pytest.raises(ChartQueryAbortedError):
        with _capture_query_cancellation(_chart_query(database)):
            database.get_df("SELECT 1 AS a;\nSELECT 2 AS b")
    # As the executor does once the task's work has raised.
    ctx.mark_execution_completed()
    threading.Timer(0.1, cancelled.set).start()
    ctx._run_cleanup()

    _, first = impala.operations  # the second statement was never submitted
    cancel.assert_called_once_with(database, first.cancel_id, ANY)
    assert ctx.timeout_triggered is True
    assert ctx.abort_handlers_completed is True


def _postgres_database(
    mocker: MockerFixture, pids: list[int | None]
) -> tuple[Database, list[list[str]]]:
    """A PostgreSQL database whose connections are in-memory SQLite ones.

    Each connection reports the next of ``pids`` from ``pg_backend_pid()`` (None:
    the probe fails) and records the statements that run on it, in order.
    """
    database = Database(
        id=9,
        database_name="postgres",
        sqlalchemy_uri="postgresql://user:password@postgres:5432/db",
    )
    mocker.patch.object(database, "get_sqla_engine")
    statements: list[list[str]] = []
    remaining = iter(pids)

    @contextmanager
    def raw_connection(*args: Any, **kwargs: Any) -> Iterator[sqlite3.Connection]:
        pid = next(remaining)
        connection = sqlite3.connect(":memory:")
        log: list[str] = []
        statements.append(log)
        connection.set_trace_callback(log.append)

        def pg_backend_pid() -> int:
            if pid is None:
                raise RuntimeError("probe failed")
            return pid

        connection.create_function("pg_backend_pid", 0, pg_backend_pid)
        try:
            yield connection
        finally:
            connection.close()

    mocker.patch.object(database, "get_raw_connection", side_effect=raw_connection)
    return database, statements


def _abort_while_fetching_query(
    mocker: MockerFixture, ctx: TaskContext, statements: list[list[str]], number: int
) -> None:
    """Fire the task's abort while the ``number``-th query fetches its results."""
    fetch_data = PostgresEngineSpec.fetch_data

    def fetch_and_abort(cursor: Any, limit: int | None = None) -> list[Any]:
        rows = fetch_data(cursor, limit)
        if len(statements) == number:
            ctx._on_abort_detected()
        return rows

    mocker.patch.object(PostgresEngineSpec, "fetch_data", side_effect=fetch_and_abort)


def test_postgres_id_is_captured_once_per_cursor_before_execute(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """``pg_backend_pid()`` runs on the chart's cursor, so only before its query.

    Read after the query it would replace the rows about to be fetched. Each
    cursor is read once, so a time comparison's second query is the one an abort
    cancels.
    """
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, writes = task_context
    database, statements = _postgres_database(mocker, [4242, 5353])
    _abort_while_fetching_query(mocker, ctx, statements, number=2)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with _capture_query_cancellation(_chart_query(database)):
        main = database.get_df("SELECT 'user-row' AS v")
        shifted = database.get_df("SELECT 'user-row' AS v")

    assert statements == [["SELECT pg_backend_pid()", "SELECT 'user-row' AS v"]] * 2
    assert main["v"].tolist() == shifted["v"].tolist() == ["user-row"]
    assert len(ctx._abort_handlers) == 1
    cancel.assert_called_once_with(database, 5353, ANY)
    assert _persisted(writes) == [4242, None, 5353, None]


def test_postgres_capture_failure_leaves_no_stale_handle(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """A failed probe on the second cursor must not leave the first cursor's PID."""
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, writes = task_context
    database, statements = _postgres_database(mocker, [4242, None])
    _abort_while_fetching_query(mocker, ctx, statements, number=2)
    cancel = mocker.patch("superset.tasks.async_queries.cancel_chart_query")

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 'user-row' AS v")
        shifted = database.get_df("SELECT 'user-row' AS v")

    assert shifted["v"].tolist() == ["user-row"]
    cancel.assert_not_called()
    assert _persisted(writes) == [4242, None]


def test_timeout_keeps_its_error_message(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """The task's later writes replace its properties, but keep the timeout's error.

    The timeout records ``error_message`` with the ABORTING status. The handle is
    cleared afterwards, by a write of the whole properties column from the cache,
    which must still carry that message for the TIMED_OUT task to report it.
    """
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, writes = task_context
    database, _ = _postgres_database(mocker, [4242])
    mocker.patch("superset.commands.tasks.update.UpdateTaskCommand")
    mocker.patch("superset.tasks.async_queries.cancel_chart_query")
    fetch_data = PostgresEngineSpec.fetch_data

    def time_out_while_fetching(cursor: Any, limit: int | None = None) -> list[Any]:
        # What the timeout timer does while the query runs.
        with ctx._abort_lock:
            ctx._timeout_triggered = True
        ctx._abort_locally("Task timed out")
        return fetch_data(cursor, limit)

    mocker.patch.object(
        PostgresEngineSpec, "fetch_data", side_effect=time_out_while_fetching
    )

    with _capture_query_cancellation(_chart_query(database)):
        database.get_df("SELECT 'user-row' AS v")

    cleared = writes[-1]
    assert cleared["private"]["task"]["cancel_query_id"] is None
    assert cleared["error_message"] == "Task timed out"


def _time_comparison(path: str) -> tuple[QueryContext, QueryObject]:
    """A chart comparing each month's revenue with a year earlier."""
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE sales (ds TEXT, revenue INTEGER)")
    connection.executemany(
        "INSERT INTO sales VALUES (?, ?)",
        [
            (f"{year}-{month:02d}-01", 100 + month)
            for year in (2024, 2025)
            for month in range(1, 13)
        ],
    )
    connection.commit()
    connection.close()
    database = Database(id=1, database_name="sales", sqlalchemy_uri=f"sqlite:///{path}")
    table = SqlaTable(id=1, table_name="sales", database=database)
    table.columns = [
        TableColumn(column_name="ds", is_dttm=True, type="DATETIME"),
        TableColumn(column_name="revenue", type="INTEGER"),
    ]
    table.metrics = [SqlMetric(metric_name="sum_revenue", expression="SUM(revenue)")]
    x_axis: AdhocColumn = {
        "label": "ds",
        "sqlExpression": "ds",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1M",
        "isColumnReference": True,
    }
    query_object = QueryObject(
        datasource=table,
        columns=[x_axis],
        metrics=["sum_revenue"],
        granularity="ds",
        row_limit=10000,
        time_offsets=["1 year ago"],
        time_range="2025-01-01 : 2026-01-01",
        from_dttm=datetime(2025, 1, 1),
        to_dttm=datetime(2026, 1, 1),
        filters=[
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2025-01-01 : 2026-01-01"}
        ],
        extras={"time_grain_sqla": "P1M"},
    )
    query_context = QueryContext(
        datasource=table,
        queries=[query_object],
        slice_=None,
        form_data={},
        result_type=ChartDataResultType.FULL,
        result_format=ChartDataResultFormat.JSON,
        cache_values={},
    )
    return query_context, query_object


@pytest.mark.parametrize("fetch", [1, 2])
def test_abort_during_a_time_comparison_caches_nothing(
    mocker: MockerFixture,
    task_context: tuple[TaskContext, list[dict[str, Any]]],
    tmp_path: Any,
    fetch: int,
) -> None:
    """An aborted time comparison must not be cached without its shifted series.

    The abort lands once the main query has fetched its rows (the shifted query
    is never submitted) or while the shifted query fetches (its cancel fails it).
    Either way the abort ends the acquisition instead of becoming a failed shifted
    query whose empty result is merged into a cached, successful one.
    """
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, _ = task_context
    query_context, query_object = _time_comparison(str(tmp_path / "sales.db"))
    mocker.patch(
        "superset.common.query_context_processor.security_manager.get_rls_cache_key",
        return_value=[],
    )
    cached = mocker.patch(
        "superset.common.utils.query_cache_manager.set_and_log_cache",
        return_value=True,
    )
    # A session id per connection, as on PostgreSQL; a cancel fails its fetch.
    sessions: dict[int, str] = {}
    cancelled: list[str] = []
    mocker.patch.object(
        SqliteEngineSpec,
        "get_cancel_query_id",
        side_effect=lambda cursor, query: sessions.setdefault(
            id(cursor), str(len(sessions) + 1)
        ),
    )
    mocker.patch(
        "superset.tasks.async_queries.cancel_chart_query",
        side_effect=lambda database, cancel_id, app: cancelled.append(cancel_id),
    )
    fetch_data = SqliteEngineSpec.fetch_data
    fetches: list[int] = []

    def fetch_and_abort(cursor: Any, limit: int | None = None) -> list[Any]:
        fetches.append(1)
        if len(fetches) == fetch == 2:
            ctx._on_abort_detected()
        if sessions[id(cursor)] in cancelled:
            raise sqlite3.OperationalError("canceling statement due to user request")
        rows = fetch_data(cursor, limit)
        if len(fetches) == fetch == 1:
            ctx._on_abort_detected()
        return rows

    mocker.patch.object(SqliteEngineSpec, "fetch_data", side_effect=fetch_and_abort)

    with pytest.raises(ChartQueryAbortedError):
        with _capture_query_cancellation(query_context):
            query_context.get_df_payload_result(query_object)

    # The abort cancelled the session that was fetching, and nothing ran after.
    assert len(fetches) == fetch
    assert cancelled == [str(fetch)]
    cached.assert_not_called()


class _FakeTrinoCursor:
    """A Trino-like cursor: the query id is assigned once execution starts."""

    description = [("v", "varchar", None, None, None, None, None)]

    def __init__(self) -> None:
        self.query_id: str | None = None

    def execute(self, sql: str) -> None:
        self.query_id = "20261029_000000_00001_abcde"

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [("user-row",)]


def test_engine_with_an_id_only_after_execute_is_unchanged(
    mocker: MockerFixture, task_context: tuple[TaskContext, list[dict[str, Any]]]
) -> None:
    """Trino's id is read when the cursor opens, as before, so it is never found.

    Engines that expose the id before execution are never read after it, so the
    task stays non-abortable, as it was.
    """
    from superset.db_engine_specs.trino import TrinoEngineSpec
    from superset.tasks.async_queries import _capture_query_cancellation

    ctx, writes = task_context
    database = Database(
        id=9, database_name="trino", sqlalchemy_uri="trino://user@trino:8080/hive"
    )
    mocker.patch.object(
        Database,
        "db_engine_spec",
        new_callable=mocker.PropertyMock,
        return_value=TrinoEngineSpec,
    )
    # The execution event names the database's driver, which needs trino.
    mocker.patch("superset.models.core.event_logger", new=MagicMock())
    mocker.patch.object(database, "get_sqla_engine")
    cursor = _FakeTrinoCursor()
    get_raw_connection = mocker.patch.object(database, "get_raw_connection")
    get_raw_connection.return_value.__enter__.return_value.cursor.return_value = cursor
    get_cancel_query_id = mocker.spy(TrinoEngineSpec, "get_cancel_query_id")

    with _capture_query_cancellation(_chart_query(database)):
        df = database.get_df("SELECT 'user-row' AS v")

    assert df["v"].tolist() == ["user-row"]
    assert cursor.query_id is not None
    assert get_cancel_query_id.call_count == 1
    assert get_cancel_query_id.spy_return is None
    assert ctx._abort_handlers == []
    assert writes == []


@pytest.mark.parametrize(
    ("sqlalchemy_uri", "dashboard_render", "cancellable"),
    [
        ("postgresql://user@host/db", True, True),
        ("sqlite://", True, False),
        ("clickhousedb://user@host/db", True, False),
        # Explore keeps its Stop checkpoints on every engine.
        ("sqlite://", False, True),
        ("clickhousedb://user@host/db", False, True),
    ],
)
def test_chart_query_cancel_bookkeeping_only_for_engines_that_cancel(
    sqlalchemy_uri: str, dashboard_render: bool, cancellable: bool
) -> None:
    """A dashboard chart run registers a cancel entry only when its engine can cancel.

    Dashboard chart renders send a ``client_id`` on every engine; one that
    can't cancel a running query must not pay a registry read or write for it.
    """
    from superset.common.query_context_factory import QueryContextFactory
    from superset.tasks.query_cancel import (
        cancellable_chart_query,
        chart_query_cancel_requested,
        chart_query_run,
    )

    database = Database(id=5, database_name="test", sqlalchemy_uri=sqlalchemy_uri)
    dataset = SqlaTable(
        id=1,
        table_name="events",
        database=database,
        columns=[TableColumn(column_name="country", type="VARCHAR")],
    )
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=dataset,
    ):
        context = QueryContextFactory(dashboard_render=dashboard_render).create(
            datasource={"id": 1, "type": "table"},
            queries=[{"columns": ["country"]}],
            client_id="client-1",
        )

    cache = MagicMock(wraps=_FakeCache())
    published: list[object] = []
    with _registry_env(1, cache):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            return_value="engine-1",
        ):
            with chart_query_run(context.client_id):
                chart_query_cancel_requested(context.client_id)
                with cancellable_chart_query(context.client_id, database):
                    notify_cursor(MagicMock(), database)
                    published.append(cache.get("chart-query-cancel:1:client-1"))

    if cancellable:
        assert context.client_id == "client-1"
        assert published == [{"database_id": 5, "cancel_query_id": "engine-1"}]
    else:
        assert context.client_id is None
        assert published == [None]
        # Only the assertion's own lookup above reached the registry.
        assert cache.method_calls == [call.get("chart-query-cancel:1:client-1")]


def test_supports_chart_query_cancel() -> None:
    """Engines count as cancellable when both halves of the cancel contract work.

    That takes a ``cancel_query`` and a ``get_cancel_query_id`` that identifies a
    run without a SQL Lab ``Query`` row.
    """
    from superset.tasks.query_cancel import supports_chart_query_cancel

    class CancelWithoutIdSpec(BaseEngineSpec):
        @classmethod
        def cancel_query(cls, cursor: Any, query: Any, cancel_query_id: str) -> bool:
            return True

    assert supports_chart_query_cancel(None) is False
    for spec, expected in (
        (PostgresEngineSpec, True),
        (ImpalaEngineSpec, True),
        # Depends on the connection (SEA or Thrift), which the spec can't tell.
        (DatabricksPythonConnectorEngineSpec, True),
        (SqliteEngineSpec, False),
        (ClickHouseConnectEngineSpec, False),
        (OcientEngineSpec, False),
        (CancelWithoutIdSpec, False),
    ):
        database = MagicMock()
        database.db_engine_spec = spec
        assert supports_chart_query_cancel(database) is expected, spec.__name__


@pytest.mark.parametrize("spec", [ClickHouseConnectEngineSpec, OcientEngineSpec])
def test_engines_needing_a_query_row_cannot_cancel_a_chart_query(
    spec: type[BaseEngineSpec],
) -> None:
    """Pins why these specs set ``cancel_requires_query_row``.

    A chart-data run has no ``Query`` row, so ClickHouse yields no cancel id and
    Ocient, whose id is a placeholder, finds no query to cancel.
    """
    database = MagicMock()
    database.db_engine_spec = spec

    assert spec.cancel_requires_query_row is True
    if (cancel_query_id := capture_cancel_query_id(database, MagicMock())) is not None:
        # The stand-in cancel_chart_query hands to every engine.
        query = cast(Query, _CancellationQuery(database))
        assert spec.cancel_query(MagicMock(), query, cancel_query_id) is False


@pytest.mark.parametrize(
    ("dashboard_render", "registry_calls"),
    [
        # A dashboard render only publishes the handle and drops it again.
        (True, ["set", "delete"]),
        # Explore also checks for a Stop before and after the statement and when
        # the handle goes up, and clears the recorded intent at the end.
        (False, ["get", "set", "get", "get", "delete", "get", "delete"]),
    ],
)
def test_registry_calls_per_chart_data_run(
    mocker: MockerFixture,
    tmp_path: Any,
    dashboard_render: bool,
    registry_calls: list[str],
) -> None:
    """A dashboard chart's cancel bookkeeping costs two registry round trips.

    The registry is the metadata database by default, so every call is a query
    of its own, paid once per chart on every dashboard load. Dashboard runs are
    only ever stopped by leaving the page, so they skip the Stop checkpoints
    that Explore's button needs and keep just the handle a leave cancels.
    """
    from superset.common.query_context_factory import QueryContextFactory

    _, query_object = _time_comparison(str(tmp_path / "sales.db"))
    table = query_object.datasource
    mocker.patch(
        "superset.common.query_context_processor.security_manager.get_rls_cache_key",
        return_value=[],
    )
    mocker.patch(
        "superset.common.utils.query_cache_manager.set_and_log_cache",
        return_value=True,
    )
    mocker.patch(
        "superset.common.query_context_factory.supports_chart_query_cancel",
        return_value=True,
    )
    mocker.patch.object(
        SqliteEngineSpec, "get_cancel_query_id", return_value="engine-1"
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=table
    )
    context = QueryContextFactory(dashboard_render=dashboard_render).create(
        datasource={"id": 1, "type": "table"},
        queries=[{"columns": ["ds"], "metrics": ["sum_revenue"]}],
        force=True,
        client_id="client-1",
    )

    store = _FakeCache()
    cache = MagicMock(wraps=store)
    with _registry_env(1, cache):
        result = context.get_payload_result()

    assert result.queries[0].payload["status"] == "success"
    assert [name for name, _, _ in cache.method_calls] == registry_calls
    assert store.store == {}


_SALES_BY_MONTH: dict[str, Any] = {
    "columns": [
        {
            "label": "ds",
            "sqlExpression": "ds",
            "columnType": "BASE_AXIS",
            "timeGrain": "P1M",
            "isColumnReference": True,
        }
    ],
    "metrics": ["sum_revenue"],
    "granularity": "ds",
    "time_range": "2025-01-01 : 2026-01-01",
    "extras": {"time_grain_sqla": "P1M"},
}


@pytest.mark.parametrize("dashboard_render", [True, False])
@pytest.mark.parametrize(
    ("queries", "leave_during_fetch", "fetches_run"),
    [
        # The shifted query, after the chart's own.
        ([{**_SALES_BY_MONTH, "time_offsets": ["1 year ago"]}], 2, 2),
        # The contribution totals, before the chart's own query.
        (
            [
                {
                    **_SALES_BY_MONTH,
                    "post_processing": [
                        {
                            "operation": "contribution",
                            "options": {
                                "columns": ["sum_revenue"],
                                "rename_columns": ["%sum_revenue"],
                            },
                        }
                    ],
                },
                {**_SALES_BY_MONTH, "columns": [], "extras": {}},
            ],
            1,
            1,
        ),
    ],
    ids=["time-comparison", "contribution-totals"],
)
def test_leaving_during_a_secondary_statement_caches_nothing(
    mocker: MockerFixture,
    tmp_path: Any,
    queries: list[dict[str, Any]],
    leave_during_fetch: int,
    fetches_run: int,
    dashboard_render: bool,
) -> None:
    """A run cancelled in a statement feeding the chart's query is not cached.

    A cancelled time-offset or totals query yields an empty frame that reads as
    "no data", so without a check after it the chart would be cached as a success
    with its shifted series or its percentages missing.
    """
    from superset.common.query_context_factory import QueryContextFactory
    from superset.tasks.query_cancel import cancel_chart_query_for_user

    _, query_object = _time_comparison(str(tmp_path / "sales.db"))
    table = query_object.datasource
    mocker.patch(
        "superset.common.query_context_processor.security_manager.get_rls_cache_key",
        return_value=[],
    )
    cached = mocker.patch(
        "superset.common.utils.query_cache_manager.set_and_log_cache",
        return_value=True,
    )
    mocker.patch(
        "superset.common.query_context_factory.supports_chart_query_cancel",
        return_value=True,
    )
    mocker.patch.object(
        SqliteEngineSpec, "get_cancel_query_id", return_value="engine-1"
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=table
    )
    mocker.patch(
        "superset.daos.database.DatabaseDAO.find_by_id", return_value=MagicMock()
    )
    cancel = mocker.patch(
        "superset.tasks.query_cancel.cancel_chart_query", return_value=True
    )
    fetch_data = SqliteEngineSpec.fetch_data
    fetches: list[int] = []

    def fetch_and_leave(cursor: Any, limit: int | None = None) -> list[Any]:
        fetches.append(1)
        if len(fetches) == leave_during_fetch:
            assert cancel_chart_query_for_user("client-1") is True
            raise sqlite3.OperationalError("canceling statement due to user request")
        return fetch_data(cursor, limit)

    mocker.patch.object(SqliteEngineSpec, "fetch_data", side_effect=fetch_and_leave)
    context = QueryContextFactory(dashboard_render=dashboard_render).create(
        datasource={"id": 1, "type": "table"},
        queries=copy.deepcopy(queries),
        force=True,
        client_id="client-1",
    )

    with _registry_env(1, _FakeCache()):
        result = context.get_payload_result()

    cancel.assert_called_once()
    assert len(fetches) == fetches_run
    for query in result.queries:
        assert query.payload["status"] == "failed"
        assert query.payload["error"] == "Query was stopped"
    cached.assert_not_called()


def test_a_failed_handle_delete_is_retried_when_the_scope_ends() -> None:
    """A handle whose delete failed is dropped by the scope's final discard.

    Otherwise it would name a pooled session until it expires.
    """
    from superset.tasks.query_cancel import cancellable_chart_query

    cache = _FakeCache()
    database = MagicMock()
    database.id = 5
    database.db_engine_spec = PostgresEngineSpec
    cursor = MagicMock()
    registry = MagicMock(wraps=cache)
    delete = cache.delete
    registry.delete.side_effect = [ConnectionError("registry down"), None]

    with _registry_env(1, registry):
        with patch(
            "superset.tasks.query_cancel.capture_cancel_query_id",
            return_value="engine-1",
        ):
            with cancellable_chart_query("client-1", database):
                with tracked_cursor(cursor, database):
                    pass
                assert registry.delete.call_count == 1
                assert "chart-query-cancel:1:client-1" in cache.store
                registry.delete.side_effect = delete

    assert registry.delete.call_count == 2
    assert cache.store == {}


def test_leaving_a_dashboard_still_cancels_its_running_query() -> None:
    """A dashboard run skips the Stop checks but keeps the handle a leave cancels.

    The statement already executing is killed through its published handle,
    and the handle is gone once the cursor ends, so a late leave can't cancel
    whatever the pooled session runs next.
    """
    from superset.tasks.query_cancel import (
        cancel_chart_query_for_user,
        cancellable_chart_query,
        chart_query_run,
    )

    cache = _FakeCache()
    database = MagicMock()
    database.id = 5
    database.db_engine_spec = PostgresEngineSpec
    cursor = MagicMock()
    owner = MagicMock()

    with _registry_env(1, cache):
        with (
            patch(
                "superset.tasks.query_cancel.capture_cancel_query_id",
                return_value="engine-1",
            ),
            patch("superset.daos.database.DatabaseDAO.find_by_id", return_value=owner),
            patch(
                "superset.tasks.query_cancel.cancel_chart_query", return_value=True
            ) as cancel,
        ):
            with chart_query_run("client-1", honor_stop_intent=False):
                with cancellable_chart_query(
                    "client-1", database, honor_stop_intent=False
                ):
                    with tracked_cursor(cursor, database):
                        notify_cursor(cursor, database, CursorPhase.SUBMITTING)
                        # The viewer leaves while the statement executes.
                        assert cancel_chart_query_for_user("client-1") is True
                        cancel.assert_called_once_with(owner, "engine-1")
                        notify_cursor(cursor, database, CursorPhase.SUBMITTED)
                    # Once the cursor is over there is nothing left to cancel.
                    cancel.reset_mock()
                    assert cancel_chart_query_for_user("client-1") is False
                    cancel.assert_not_called()

    assert cancel.call_count == 0
    assert "chart-query-cancel:1:client-1" not in cache.store


def test_failed_offset_never_populates_outer_chart_cache(
    mocker: MockerFixture, tmp_path: Any
) -> None:
    """An inner database failure must escape instead of caching a partial chart."""
    from superset.exceptions import SupersetGenericDBErrorException

    context, query = _time_comparison(str(tmp_path / "sales.db"))
    context.force = True
    mocker.patch(
        "superset.common.query_context_processor.security_manager.get_rls_cache_key",
        return_value=[],
    )
    cached = mocker.patch(
        "superset.common.utils.query_cache_manager.set_and_log_cache",
        return_value=True,
    )
    fetch_data = SqliteEngineSpec.fetch_data
    fetches: list[int] = []

    def fail_offset_fetch(cursor: Any, limit: int | None = None) -> list[Any]:
        fetches.append(1)
        if len(fetches) == 2:
            raise sqlite3.OperationalError("comparison connection failed")
        return fetch_data(cursor, limit)

    mocker.patch.object(SqliteEngineSpec, "fetch_data", side_effect=fail_offset_fetch)
    with pytest.raises(
        SupersetGenericDBErrorException, match="comparison connection failed"
    ):
        context.get_df_payload_result(query)
    assert len(fetches) == 2
    cached.assert_not_called()


@pytest.mark.parametrize("capture_path", ["chart", "async_chart", "mcp"])
@pytest.mark.parametrize("operation", ["execute", "fetchone"])
@pytest.mark.parametrize(
    "exception_type", [*TIME_LIMIT_EXCEPTIONS, QueryStoppedException, RuntimeError]
)
def test_oracle_capture_interrupt_prevents_sibling_dispatch(
    app_context: None,
    capture_path: str,
    operation: str,
    exception_type: type[BaseException],
) -> None:
    """Every pre-dispatch capture preserves interrupts through the real Oracle hook."""
    from superset.db_engine_specs.oracle import OracleEngineSpec
    from superset.errors import ErrorLevel, SupersetErrorType
    from superset.exceptions import SupersetTimeoutException
    from superset.mcp_service.worker import _active_call, warehouse_cursor
    from superset.tasks.async_queries import _QueryCancellation
    from superset.tasks.query_cancel import cancellable_chart_query

    error = (
        SupersetTimeoutException(
            error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
            message="Session lookup timed out",
            level=ErrorLevel.ERROR,
        )
        if exception_type is SupersetTimeoutException
        else exception_type()
    )
    database = MagicMock(id=5, db_engine_spec=OracleEngineSpec)
    cursor = MagicMock()
    # Raise once so a swallowed lookup error permits the user statement to run.
    getattr(cursor, operation).side_effect = [error, None]
    with ExitStack() as stack:
        if capture_path == "chart":
            stack.enter_context(_registry_env(1, _FakeCache()))
            stack.enter_context(cancellable_chart_query("interrupt-test", database))
        elif capture_path == "async_chart":
            stack.enter_context(
                patch(
                    "superset.tasks.async_queries.get_context", return_value=MagicMock()
                )
            )
            stack.enter_context(capture_cancel_id(_QueryCancellation(database)))
        else:
            token = _active_call.set(MagicMock())
            stack.callback(_active_call.reset, token)

        def dispatch() -> None:
            """Enter the production cursor scope before submitting user SQL."""
            scope = (
                warehouse_cursor(database, cursor, None, None)
                if capture_path == "mcp"
                else tracked_cursor(cursor, database)
            )
            with scope:
                cursor.execute("SELECT 1 FROM dual")

        if exception_type is RuntimeError:
            dispatch()
            assert cursor.execute.call_args == call("SELECT 1 FROM dual")
            assert cursor.execute.call_count == 2
        else:
            with pytest.raises(exception_type) as raised:
                dispatch()
            assert raised.value is error
            cursor.execute.assert_called_once_with(
                "SELECT SYS_CONTEXT('USERENV', 'SID'), "
                "DBMS_DEBUG_JDWP.CURRENT_SESSION_SERIAL, "
                "SYS_CONTEXT('USERENV', 'INSTANCE') FROM dual"
            )
