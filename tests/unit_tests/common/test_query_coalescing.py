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
from __future__ import annotations

import sys
from collections.abc import Iterator
from threading import Event, Lock, Thread
from time import monotonic, sleep
from typing import Any, Callable, cast
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from flask_caching import Cache as FlaskCache
from redis.exceptions import ConnectionError as RedisConnectionError

from superset.common.chart_data_timing import QueryAcquisitionResult
from superset.common.db_query_status import QueryStatus
from superset.common.query_context_processor import QueryContextProcessor
from superset.common.utils import query_cache_manager, query_coalescing
from superset.common.utils.query_coalescing import CoalescedQuery
from superset.constants import CacheRegion
from superset.coordination.base import CoordinationService
from superset.models.helpers import QueryResult
from superset.tasks.query_cancel import ChartQueryAbortedError

KEY = "chart-query:key"


class FakeBackend:
    """The coordination commands the lease uses, without expiry."""

    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}
        self.leases: list[int | None] = []
        self.signals = 0
        self.renewals = 0
        self._lock = Lock()

    def set(
        self,
        name: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
        xx: bool = False,
    ) -> bool | None:
        with self._lock:
            if (nx and name in self.values) or (xx and name not in self.values):
                return None
            self.values[name] = value.encode()
            self.leases.append(ex)
            return True

    def get(self, name: str) -> bytes | None:
        return self.values.get(name)

    def release_owner_token(self, key: str, token: str) -> bool:
        with self._lock:
            if self.values.get(key) != token.encode():
                return False
            del self.values[key]
            return True

    def refresh_owner_token(self, key: str, token: str, lease: int) -> bool:
        self.renewals += 1
        return self.values.get(key) == token.encode()

    def xadd(self, *args: Any) -> str:
        self.signals += 1
        return str(self.signals)

    def expire(self, name: str, seconds: int) -> bool:
        return True

    def stream_last_id(self, name: str) -> str:
        return str(self.signals)

    def xread(self, streams: dict[str, str], block_ms: int) -> list[Any]:
        deadline = monotonic() + block_ms / 1000
        while monotonic() < deadline:
            if str(self.signals) != (last := next(iter(streams.values()))):
                return [["s", [(str(self.signals), {})]]] if last else []
            sleep(0.005)
        return []


class Cache:
    """A result cache holding at most one result."""

    def __init__(self) -> None:
        self.stored = False

    def read(self) -> Any:
        return MagicMock(is_loaded=self.stored)


@pytest.fixture
def backend(app_context: None) -> Iterator[FakeBackend]:
    fake = FakeBackend()
    with patch.object(CoordinationService, "get_backend", return_value=fake):
        yield fake


def never() -> bool:
    return False


def lead(cache: Cache) -> CoalescedQuery:
    leader = CoalescedQuery()
    assert leader.join("key", cache.read, never) is None
    return leader


def finish(
    leader: CoalescedQuery,
    cache: Cache | None = None,
    stopped: bool = False,
) -> None:
    if cache:
        cache.stored = True
    leader.set_outcome("key" if cache else None, lambda: stopped)
    leader.__exit__(None, None, None)


def after(seconds: float, action: Callable[[], None]) -> Thread:
    def run() -> None:
        sleep(seconds)
        action()

    thread = Thread(target=run)
    thread.start()
    return thread


def test_waits_for_the_leader_and_reads_its_result(backend: FakeBackend) -> None:
    cache = Cache()
    leader = lead(cache)

    def end() -> None:
        cache.stored = True
        leader.set_outcome("key", never)
        backend.release_owner_token(KEY, backend.values[KEY].decode())
        backend.signals += 1

    thread = after(0.1, end)
    with CoalescedQuery() as follower:
        result = follower.join("key", cache.read, never)
    thread.join()

    assert result is not None
    assert result.is_loaded


def test_leader_releases_the_lease_when_it_ends(backend: FakeBackend) -> None:
    cache = Cache()
    leader = lead(cache)
    assert KEY in backend.values

    finish(leader, cache)

    assert KEY not in backend.values
    assert backend.signals == 1


def test_reads_a_result_cached_just_before_leading(backend: FakeBackend) -> None:
    cache = Cache()
    cache.stored = True
    with CoalescedQuery() as coalesced:
        assert coalesced.join("key", cache.read, never) is not None
    assert KEY not in backend.values


def test_does_not_wait_after_a_query_without_a_result(backend: FakeBackend) -> None:
    cache = Cache()
    finish(lead(cache))
    assert backend.values[KEY] == query_coalescing.UNSHARED.encode()

    started = monotonic()
    with CoalescedQuery() as coalesced:
        assert coalesced.join("key", cache.read, never) is None
    assert monotonic() - started < 0.5


def test_an_exception_in_the_query_leaves_nothing_to_wait_for(
    backend: FakeBackend,
) -> None:
    coalesced = lead(Cache())
    coalesced.__exit__(ValueError, ValueError("boom"), None)
    assert backend.values[KEY] == query_coalescing.UNSHARED.encode()


def test_takes_over_when_the_leader_was_stopped(backend: FakeBackend) -> None:
    cache = Cache()
    finish(lead(cache), stopped=True)

    with CoalescedQuery() as successor:
        assert successor.join("key", cache.read, never) is None
        assert backend.values[KEY] != query_coalescing.UNSHARED.encode()


def test_takes_over_when_the_lease_of_a_dead_leader_expires(
    backend: FakeBackend,
) -> None:
    backend.values[KEY] = b"dead"

    def expire() -> None:
        del backend.values[KEY]

    thread = after(0.1, expire)
    with CoalescedQuery() as successor:
        assert successor.join("key", Cache().read, never) is None
        assert backend.values[KEY] != b"dead"
    thread.join()


def test_stops_waiting_when_the_user_stops_the_chart(backend: FakeBackend) -> None:
    backend.values[KEY] = b"leader"
    stopped = Event()
    thread = after(0.1, stopped.set)

    started = monotonic()
    with CoalescedQuery() as follower:
        assert follower.join("key", Cache().read, stopped.is_set) is None
    thread.join()

    assert monotonic() - started < 2 * query_coalescing.STOP_CHECK_SECONDS
    assert backend.values[KEY] == b"leader"


def test_stops_renewing_a_query_that_hangs(
    backend: FakeBackend, app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(app.config, "SUPERSET_WEBSERVER_TIMEOUT", 0)
    monkeypatch.setattr(query_coalescing, "LEASE_SECONDS", 0.06)
    leader = lead(Cache())
    sleep(0.2)
    assert backend.renewals == 0
    finish(leader)


@pytest.mark.parametrize(("patched", "lease"), [(False, 15), (True, 60)])
def test_takes_a_long_lease_when_gevent_replaced_threads(
    backend: FakeBackend,
    app: Any,
    monkeypatch: pytest.MonkeyPatch,
    patched: bool,
    lease: int,
) -> None:
    monkeypatch.setitem(app.config, "SUPERSET_WEBSERVER_TIMEOUT", 60)
    monkey = MagicMock()
    monkey.is_module_patched.return_value = patched
    monkeypatch.setitem(sys.modules, "gevent.monkey", monkey)
    with patch.object(query_coalescing, "Thread") as thread:
        leader = lead(Cache())
    assert backend.leases == [lease]
    assert thread.called is not patched
    finish(leader)


def test_takes_over_when_the_leading_task_was_aborted(backend: FakeBackend) -> None:
    lead(Cache()).__exit__(None, ChartQueryAbortedError(), None)
    assert KEY not in backend.values


def test_a_result_stored_under_another_key_is_not_shared(
    backend: FakeBackend,
) -> None:
    leader = lead(Cache())
    leader.set_outcome("another key", never)
    leader.__exit__(None, None, None)
    assert backend.values[KEY] == query_coalescing.UNSHARED.encode()


def test_leads_when_the_renewal_thread_cannot_start(backend: FakeBackend) -> None:
    with patch.object(query_coalescing, "Thread") as thread:
        thread.return_value.start.side_effect = RuntimeError
        leader = lead(Cache())
    assert KEY in backend.values
    finish(leader)


def test_can_lead_without_waiting(backend: FakeBackend) -> None:
    backend.values[KEY] = b"leader"
    started = monotonic()
    with CoalescedQuery() as task:
        assert task.join("key", Cache().read, never, wait=False) is None
    assert monotonic() - started < 0.5


def test_renews_the_lease_while_the_query_runs(
    backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(query_coalescing, "LEASE_SECONDS", 0.06)
    leader = lead(Cache())
    sleep(0.2)
    assert backend.renewals >= 2
    finish(leader)


def test_keeps_a_lease_that_another_request_took_over(backend: FakeBackend) -> None:
    cache = Cache()
    leader = lead(cache)
    backend.values[KEY] = b"successor"
    finish(leader, cache)
    assert backend.values[KEY] == b"successor"

    leader = CoalescedQuery()
    del backend.values[KEY]
    leader.join("key", Cache().read, never)
    backend.values[KEY] = b"successor"
    finish(leader)
    assert backend.values[KEY] == b"successor"


def test_only_the_leader_checks_for_a_stop(backend: FakeBackend) -> None:
    stop_requested = MagicMock(return_value=False)
    CoalescedQuery().set_outcome(None, stop_requested)
    stop_requested.assert_not_called()


def test_runs_the_query_without_a_backend(app_context: None) -> None:
    with patch.object(CoordinationService, "get_backend", return_value=None):
        with CoalescedQuery() as coalesced:
            assert coalesced.join("key", Cache().read, never) is None


def test_runs_the_query_when_the_backend_fails(app_context: None) -> None:
    broken = MagicMock()
    broken.set.side_effect = RedisConnectionError
    with patch.object(CoordinationService, "get_backend", return_value=broken):
        with CoalescedQuery() as coalesced:
            assert coalesced.join("key", Cache().read, never) is None


def test_a_failed_release_does_not_fail_the_request(backend: FakeBackend) -> None:
    cache = Cache()
    leader = lead(cache)
    with patch.object(backend, "release_owner_token", side_effect=RedisConnectionError):
        finish(leader, cache)


def _processor(run: Callable[..., QueryResult], force: bool) -> QueryContextProcessor:
    context = MagicMock(force=force, force_nonce=None, client_id=None, form_data={})
    context.is_async_execution = False
    processor = QueryContextProcessor.__new__(QueryContextProcessor)
    processor._query_context = context
    processor._qc_datasource = MagicMock(uid="1__table", column_names=["a"])
    for name, value in {
        "query_cache_key": "key",
        "get_cache_timeout": 300,
        "get_annotation_data": {},
    }.items():
        setattr(processor, name, MagicMock(return_value=value))
    cast(Any, processor).get_query_result = run
    return processor


@pytest.mark.parametrize(
    ("enabled", "force", "failed", "in_request", "expected_queries"),
    [
        (True, False, False, True, 1),
        (False, False, False, True, 3),
        (True, True, False, True, 3),
        (True, False, True, True, 3),
        (True, False, False, False, 3),
    ],
    ids=["enabled", "disabled", "forced refresh", "failing query", "background"],
)
def test_concurrent_chart_requests(
    backend: FakeBackend,
    app: Any,
    enabled: bool,
    force: bool,
    failed: bool,
    in_request: bool,
    expected_queries: int,
) -> None:
    queries: list[int] = []

    def run(_: Any) -> QueryResult:
        queries.append(1)
        sleep(0.3)
        return QueryResult(
            df=pd.DataFrame({"a": [1]}),
            query="SELECT 1",
            duration=MagicMock(),
            status=QueryStatus.FAILED if failed else QueryStatus.SUCCESS,
            error_message="boom" if failed else None,
        )

    results: list[QueryAcquisitionResult] = []

    def request() -> None:
        query = MagicMock(columns=["a"], column_names=["a"], metrics=[])
        query.metric_names = []
        query.filter = []
        query.force_nonce = None
        with app.test_request_context() if in_request else app.app_context():
            results.append(_processor(run, force).get_df_payload_result(query))

    data_cache = FlaskCache(app, config={"CACHE_TYPE": "SimpleCache"})
    with (
        patch.dict(query_cache_manager._cache, {CacheRegion.DATA: data_cache}),
        patch(
            "superset.common.query_context_processor.feature_flag_manager"
            ".is_feature_enabled",
            side_effect=lambda flag: enabled and flag == "CHART_QUERY_COALESCING",
        ),
    ):
        threads = [Thread(target=request) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    assert len(queries) == expected_queries
    assert len(results) == 3
    assert {r.payload["error"] for r in results} == {"boom" if failed else None}
    if not failed:
        assert all(r.payload["df"]["a"].tolist() == [1] for r in results)


def test_does_not_share_an_entry_without_filter_reporting(
    backend: FakeBackend, app: Any
) -> None:
    """A cached result that the normal lookup rejects stays rejected."""
    entry = {"df": pd.DataFrame({"a": [0]}), "query": "old", "dttm": "2020-01-01"}
    data_cache = FlaskCache(app, config={"CACHE_TYPE": "SimpleCache"})
    data_cache.set("key", entry)
    run = MagicMock(
        return_value=QueryResult(
            df=pd.DataFrame({"a": [1]}),
            query="new",
            duration=MagicMock(),
            applied_filter_columns=["a"],
        )
    )
    query = MagicMock(columns=["a"], column_names=["a"], metrics=[], metric_names=[])
    query.filter = [{"col": "a", "op": "==", "val": 1}]
    with (
        patch.dict(query_cache_manager._cache, {CacheRegion.DATA: data_cache}),
        patch(
            "superset.common.query_context_processor.feature_flag_manager"
            ".is_feature_enabled",
            side_effect=lambda flag: flag == "CHART_QUERY_COALESCING",
        ),
    ):
        result = _processor(run, force=False).get_df_payload_result(query)

    assert result.payload["query"] == "new"
