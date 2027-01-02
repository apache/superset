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
"""Run one query for concurrent chart-data requests that miss the same cache key."""

from __future__ import annotations

import logging
import sys
from threading import Event, Thread
from time import monotonic
from types import TracebackType
from typing import Callable, TYPE_CHECKING
from uuid import uuid4

from flask import current_app
from redis.exceptions import RedisError

from superset.coordination.base import CoordinationService
from superset.tasks.query_cancel import ChartQueryAbortedError

if TYPE_CHECKING:
    from superset.common.utils.query_cache_manager import QueryCacheManager
    from superset.coordination.types import CoordinationBackend

logger = logging.getLogger(__name__)

# How long a crashed leader can hold up the requests waiting on it.
LEASE_SECONDS = 15
# How long requests skip waiting after a query left nothing in the cache.
UNSHARED_SECONDS = 10
UNSHARED = "unshared"
# How often a waiting request checks whether its user stopped it.
STOP_CHECK_SECONDS = 1.0
# A leader that was stopped or died is replaced once; after that requests run their
# own query.
MAX_WAITS = 2


def _threads_are_greenlets() -> bool:
    """Whether gevent replaced threads, as in a gunicorn ``gevent`` worker."""
    monkey = sys.modules.get("gevent.monkey")
    return monkey is not None and monkey.is_module_patched("threading")


class CoalescedQuery:
    """One request's part in a query that several requests may need at once.

    The first request to miss a cache key leads: it holds a lease while it runs the
    query. The others wait for the lease to end and read the result from the cache.
    The lease key is the only shared state, and it is in one of three states:

    - an owner token: a leader is running the query
    - ``UNSHARED``: a query just ended without a cached result (it failed, or the
      result was too large to store), so waiting would not help
    - absent: the result is cached, or the leader was stopped or died

    Sharing is an optimization only. Without a coordination backend, or when it
    fails, every request runs its own query.
    """

    def __init__(self) -> None:
        self._backend: CoordinationBackend | None = None
        self._key = ""
        self._token: str | None = None
        self._renewal_stopped = Event()
        self._shareable = False

    def __enter__(self) -> CoalescedQuery:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if isinstance(exc, ChartQueryAbortedError):
            self._shareable = True
        self._release()

    def join(
        self,
        cache_key: str,
        read_cache: Callable[[], QueryCacheManager],
        stop_requested: Callable[[], bool],
        wait: bool = True,
    ) -> QueryCacheManager | None:
        """Lead the query for ``cache_key``, or wait for the request leading it.

        :param wait: whether to wait for a leader; a request that does not wait can
            still lead
        :returns: the leader's result, or ``None`` if the caller has to run the query
        """
        backend = CoordinationService.get_backend()
        if backend is None:
            return None
        self._key = self._lease_key(cache_key)
        try:
            for _ in range(MAX_WAITS):
                if self._lead(backend):
                    # The previous leader may have finished since the cache was read.
                    cache = read_cache()
                    self._shareable = cache.is_loaded
                    return cache if cache.is_loaded else None
                if not wait:
                    return None
                if self._wait(backend, stop_requested) == UNSHARED:
                    return None
                cache = read_cache()
                if cache.is_loaded:
                    current_app.config["STATS_LOGGER"].incr("chart_data.coalesced")
                    return cache
                if stop_requested():
                    return None
        except RedisError:
            logger.warning("Could not share a chart query", exc_info=True)
        return None

    def set_outcome(
        self, stored_key: str | None, stop_requested: Callable[[], bool]
    ) -> None:
        """Record whether waiting requests can expect a result.

        A stopped query says nothing about the next one, so a waiting request
        takes over as leader.

        :param stored_key: the cache key the result was stored under, if it was
        """
        if self._token is not None:
            self._shareable = (
                stored_key is not None and self._lease_key(stored_key) == self._key
            ) or stop_requested()

    @staticmethod
    def _lease_key(cache_key: str) -> str:
        return f"chart-query:{cache_key}"

    def _lead(self, backend: CoordinationBackend) -> bool:
        token = uuid4().hex
        timeout = current_app.config["SUPERSET_WEBSERVER_TIMEOUT"]
        # A database driver that blocks the event loop would also block the renewal.
        renew = not _threads_are_greenlets()
        lease = LEASE_SECONDS if renew else max(timeout, LEASE_SECONDS)
        if not backend.set(self._key, token, ex=lease, nx=True):
            return False
        self._backend, self._token = backend, token
        if not renew:
            return True
        # A query that hangs must not hold up its chart for good.
        deadline = monotonic() + timeout
        try:
            Thread(
                target=self._renew,
                args=(backend, token, deadline),
                name="chart-query-lease",
                daemon=True,
            ).start()
        except RuntimeError:
            logger.warning("Could not renew a chart query lease", exc_info=True)
        return True

    def _renew(self, backend: CoordinationBackend, token: str, deadline: float) -> None:
        while (
            not self._renewal_stopped.wait(LEASE_SECONDS / 3) and monotonic() < deadline
        ):
            try:
                if not backend.refresh_owner_token(self._key, token, LEASE_SECONDS):
                    return
            except RedisError:
                logger.warning("Could not renew a chart query lease", exc_info=True)

    def _wait(
        self, backend: CoordinationBackend, stop_requested: Callable[[], bool]
    ) -> str:
        def ended() -> str | None:
            if (value := backend.get(self._key)) is None:
                return "ended"
            return UNSHARED if value in (UNSHARED, UNSHARED.encode()) else None

        while not stop_requested():
            try:
                return CoordinationService.wait_for_signal(
                    self._key + ":signal", ended, timeout=STOP_CHECK_SECONDS
                )
            except TimeoutError:
                continue
        return "stopped"

    def _release(self) -> None:
        backend, token = self._backend, self._token
        if backend is None or token is None:
            return
        self._renewal_stopped.set()
        try:
            if self._shareable:
                backend.release_owner_token(self._key, token)
            elif backend.refresh_owner_token(self._key, token, LEASE_SECONDS):
                backend.set(self._key, UNSHARED, ex=UNSHARED_SECONDS, xx=True)
            CoordinationService.notify(self._key + ":signal", ttl=LEASE_SECONDS)
        except RedisError:
            logger.warning("Could not release a chart query lease", exc_info=True)
