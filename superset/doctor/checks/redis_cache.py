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
"""Checks of Redis caches: keys shared with Celery, and the eviction policy."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from cachelib.redis import RedisCache
from flask import current_app
from flask_babel import gettext as _, lazy_gettext as _l
from flask_caching.backends.rediscache import RedisClusterCache, RedisSentinelCache

from superset.doctor.checks import (
    _cache_backend,
    _celery_redis_urls,
    _endpoint,
    _join,
    CACHE_CONFIGS,
    Check,
    INFO,
    OK,
    register_check,
    Result,
    WARN,
)
from superset.extensions import cache_manager

# What clear() on a cache in the same Redis db would drop for each Celery URL.
CELERY_DATA = {
    "broker_url": _l("queued Celery tasks"),
    "result_backend": _l("task results"),
}
COORDINATION = "DISTRIBUTED_COORDINATION_CONFIG"
# Connect and read timeout for the one-off client that reads Redis INFO.
REDIS_INFO_TIMEOUT_SECONDS = 2


def check_shared_keyspace() -> list[Result]:
    """
    A cache with an empty key prefix on the Redis db of the Celery broker or
    result backend. Superset never calls ``clear()``, but if anything does,
    cachelib runs FLUSHDB for an empty prefix. flask-caching uses
    ``flask_cache_`` when ``CACHE_KEY_PREFIX`` is not set, so for flask-caching
    caches only an explicit ``""`` matters; a cachelib ``RESULTS_BACKEND`` has
    no prefix unless ``key_prefix`` is passed.
    """
    results = []
    celery: dict[tuple[str, int], list[str]] = {}
    for label, url, endpoint in _celery_redis_urls():
        if endpoint is None:
            results.append(
                Result(
                    INFO,
                    _(
                        "Could not parse Celery %(label)s %(url)s.",
                        label=label,
                        url=url,
                    ),
                )
            )
        else:
            celery.setdefault(endpoint, []).append(label)

    caches = [(name, _cache_backend(name)) for name in CACHE_CONFIGS]
    # SQL Lab's results backend is a cachelib object; its key_prefix defaults to None.
    caches.append(("RESULTS_BACKEND", current_app.config.get("RESULTS_BACKEND")))
    for name, backend in caches:
        # Sentinel and Cluster clients have no single host to compare.
        if not isinstance(backend, RedisCache) or isinstance(
            backend, (RedisClusterCache, RedisSentinelCache)
        ):
            continue
        prefix = backend.key_prefix
        if callable(prefix) or prefix:
            continue
        endpoint = _endpoint(getattr(backend, "_write_client", None))
        if endpoint in celery:
            server, db_index = endpoint
            labels = celery[endpoint]
            results.append(
                Result(
                    WARN,
                    _(
                        "%(name)s has an empty key prefix on Redis %(server)s db "
                        "%(db)s, which also holds the Celery %(labels)s. If "
                        "anything calls clear() on this cache (a shell, a script "
                        "or an extension), it runs FLUSHDB and also drops "
                        "%(data)s.",
                        name=name,
                        server=server,
                        db=db_index,
                        labels=" and ".join(labels),
                        data=" and ".join(str(CELERY_DATA[label]) for label in labels),
                    ),
                    _("Set a key prefix, or move the cache to its own Redis database."),
                )
            )
    return results or [Result(OK, _("No cache shares Celery's Redis keys."))]


register_check(
    Check(
        "shared-keyspace",
        _l("Cache"),
        check_shared_keyspace,
    )
)


def _redis_info(client: Any) -> Any:
    """``INFO memory`` from a one-off client with short timeouts and no retries."""
    import redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    pool = client.connection_pool
    one_off = redis.ConnectionPool(
        connection_class=pool.connection_class,
        **{
            **pool.connection_kwargs,
            "socket_connect_timeout": REDIS_INFO_TIMEOUT_SECONDS,
            "socket_timeout": REDIS_INFO_TIMEOUT_SECONDS,
            "retry": Retry(NoBackoff(), 0),
        },
    )
    try:
        return redis.Redis(connection_pool=one_off).info("memory")
    finally:
        one_off.disconnect()


def _eviction_sensitive_servers() -> dict[str, list[str]]:
    """
    Redis servers that also hold keys eviction must not drop: the Celery broker's
    queues and the coordination backend's locks. Keyed by server, since the
    eviction policy covers all of its databases.
    """
    servers: dict[str, list[str]] = defaultdict(list)
    for label, _url, endpoint in _celery_redis_urls():
        if label == "broker_url" and endpoint:
            servers[endpoint[0]].append(_("the Celery broker"))
    coordination = cache_manager.distributed_coordination
    # A Sentinel or Cluster coordination backend has no fixed server to compare.
    if isinstance(coordination, RedisCache) and not isinstance(
        coordination, (RedisClusterCache, RedisSentinelCache)
    ):
        if endpoint := _endpoint(getattr(coordination, "_write_client", None)):
            servers[endpoint[0]].append(COORDINATION)
    return servers


def check_redis_memory() -> list[Result]:
    others = _eviction_sensitive_servers()
    results = []
    coordination = cache_manager.distributed_coordination
    if isinstance(coordination, (RedisClusterCache, RedisSentinelCache)):
        kind = "Cluster" if isinstance(coordination, RedisClusterCache) else "Sentinel"
        results.append(
            Result(
                INFO,
                _(
                    "%(coordination)s uses %(kind)s, so whether a cache server's "
                    "eviction can drop its locks is not checked.",
                    coordination=COORDINATION,
                    kind=kind,
                ),
            )
        )
    # Cache names per server, since one INFO call covers all of them.
    servers: dict[str, tuple[Any, list[str]]] = {}
    for name in CACHE_CONFIGS:
        backend = _cache_backend(name)
        if isinstance(backend, (RedisClusterCache, RedisSentinelCache)):
            kind = type(backend).__name__
            results.append(
                Result(
                    INFO,
                    _("%(name)s: %(kind)s is not inspected.", name=name, kind=kind),
                )
            )
            continue
        if not isinstance(backend, RedisCache):
            continue
        client = getattr(backend, "_write_client", None)
        endpoint = _endpoint(client)
        if endpoint is None:
            results.append(
                Result(INFO, _("%(name)s: no Redis client to inspect.", name=name))
            )
            continue
        servers.setdefault(endpoint[0], (client, []))[1].append(name)
    for server, (client, names) in servers.items():
        label = _join(names)
        try:
            info = _redis_info(client)
        except Exception as ex:  # pylint: disable=broad-except
            results.append(
                Result(
                    INFO,
                    _(
                        "%(name)s: could not read INFO memory: %(error)s",
                        name=label,
                        error=ex,
                    ),
                )
            )
            continue
        if not isinstance(info, dict) or "maxmemory_policy" not in info:
            results.append(
                Result(
                    INFO, _("%(name)s: INFO memory reply not recognized.", name=label)
                )
            )
            continue
        results.append(_memory_result(label, info, others.get(server, [])))
    return results or [Result(OK, _("No Redis cache backend to inspect."))]


def _memory_result(name: str, info: dict[str, Any], others: list[str]) -> Result:
    policy = info["maxmemory_policy"]
    used = info.get("used_memory_human", "?")
    usage = f"{used} of {info.get('maxmemory_human', '?')}"
    if not info.get("maxmemory"):
        return Result(
            INFO,
            _(
                "%(name)s: Redis has no maxmemory limit (using %(used)s). It grows "
                "until the host runs out of memory.",
                name=name,
                used=used,
            ),
            _("Set maxmemory and an eviction policy."),
        )
    if others:
        # Evicting any key could drop queued tasks or locks. Locks have a TTL, so
        # a volatile-* policy evicts them too; queues have none and survive it.
        locks = COORDINATION in others
        if policy.startswith("allkeys") or (locks and policy.startswith("volatile")):
            return Result(
                WARN,
                _(
                    "%(name)s: maxmemory_policy is %(policy)s (%(usage)s) on a "
                    "server that also holds %(others)s, which eviction can remove.",
                    name=name,
                    policy=policy,
                    usage=usage,
                    others=_join(others),
                ),
                _(
                    "Move the caches to their own Redis instance, and keep "
                    "coordination on a separate one."
                )
                if locks
                else _(
                    "Move the caches to their own Redis instance, or use a "
                    "volatile-* policy."
                ),
            )
        return Result(
            OK,
            _(
                "%(name)s: maxmemory_policy is %(policy)s (%(usage)s), shared with "
                "%(others)s.",
                name=name,
                policy=policy,
                usage=usage,
                others=_join(others),
            ),
        )
    if policy == "noeviction":
        return Result(
            WARN,
            _(
                "%(name)s: maxmemory_policy is noeviction (%(usage)s). Cache writes "
                "fail when Redis is full.",
                name=name,
                usage=usage,
            ),
            _("Use an evicting policy such as allkeys-lru."),
        )
    return Result(
        OK,
        _(
            "%(name)s: maxmemory_policy is %(policy)s (%(usage)s).",
            name=name,
            policy=policy,
            usage=usage,
        ),
    )


register_check(
    Check(
        "redis-memory",
        _l("Cache"),
        check_redis_memory,
        needs=frozenset({"network"}),
    )
)
