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
Configuration checks for caching.

Each check returns a list of results with a status (``ok``, ``info``, ``warn``,
``fail``), a message and a suggested fix. The checks only read config and the
cache backends ``cache_manager`` already built, so they open no connections,
query no database and write nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from cachelib.redis import RedisCache
from flask import current_app
from flask_caching.backends import FileSystemCache, NullCache, SimpleCache
from flask_caching.backends.rediscache import RedisClusterCache, RedisSentinelCache

from superset import is_feature_enabled
from superset.extensions import cache_manager

OK, INFO, WARN, FAIL = "ok", "info", "warn", "fail"

# Cache config keys and the ``cache_manager`` attribute built from each one.
CACHE_CONFIGS: dict[str, str] = {
    "CACHE_CONFIG": "cache",
    "DATA_CACHE_CONFIG": "data_cache",
    "THUMBNAIL_CACHE_CONFIG": "thumbnail_cache",
    "FILTER_STATE_CACHE_CONFIG": "filter_state_cache",
    "EXPLORE_FORM_DATA_CACHE_CONFIG": "explore_form_data_cache",
    "CHART_QUERY_CANCEL_CACHE_CONFIG": "chart_query_cancel_cache",
    "EXTENSIONS_EPHEMERAL_STORAGE": "extension_ephemeral_state_cache",
}
# Celery settings that can point at Redis, in the spellings Celery accepts.
CELERY_URLS = {
    "broker_url": ("broker_url", "BROKER_URL"),
    "result_backend": ("result_backend", "CELERY_RESULT_BACKEND"),
}
# What clear() on a cache in the same Redis db would drop for each Celery URL.
CELERY_DATA = {"broker_url": "queued Celery tasks", "result_backend": "task results"}
# Caches Superset needs to work, and what breaks without a usable backend.
REQUIRED_CACHES = {
    "FILTER_STATE_CACHE_CONFIG": "Dashboard filter state is not kept",
    "EXPLORE_FORM_DATA_CACHE_CONFIG": "Explore form data is not kept",
    "CHART_QUERY_CANCEL_CACHE_CONFIG": "Explore's Stop button does nothing",
    "EXTENSIONS_EPHEMERAL_STORAGE": "Extension state is not kept",
}

_SECRETS = [
    # Everything between "://" and the last "@" of a URL, so passwords that
    # contain an unencoded "@" or "/" are covered too.
    (re.compile(r"(://)\S*@"), r"\1***@"),
    (re.compile(r"(password=)[^&\s]+", re.IGNORECASE), r"\1***"),
]


def redact(text: str) -> str:
    """Replace credentials in any URL in ``text`` with ``***``."""
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


@dataclass(frozen=True)
class Result:
    status: str
    message: str
    fix: str = ""
    check: str = ""
    area: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "message", redact(self.message))
        object.__setattr__(self, "fix", redact(self.fix))


@dataclass(frozen=True)
class Check:
    id: str
    area: str
    run: Callable[[], list[Result]]


def _cache_backend(name: str) -> Any:
    """The live flask-caching backend built from a cache config."""
    return getattr(cache_manager, CACHE_CONFIGS[name]).cache


def _endpoint(client: Any) -> tuple[str, int] | None:
    """(server, db) of a redis-py client, or ``None`` when it has no pool."""
    pool = getattr(client, "connection_pool", None)
    if pool is None:
        return None
    kwargs = pool.connection_kwargs
    if path := kwargs.get("path"):
        server = path
    else:
        host = str(kwargs.get("host") or "localhost").lower()
        server = f"{host}:{kwargs.get('port') or 6379}"
    return server, int(kwargs.get("db") or 0)


def _celery_setting(names: tuple[str, ...]) -> str:
    celery_config = current_app.config.get("CELERY_CONFIG")
    for name in names:
        if isinstance(celery_config, dict):
            value = celery_config.get(name)
        else:
            value = getattr(celery_config, name, None)
        if value:
            return str(value)
    return ""


# ---- Cache ----------------------------------------------------------------


def check_cache_backends() -> list[Result]:
    results = []
    for name in CACHE_CONFIGS:
        backend = _cache_backend(name)
        kind = type(backend).__name__
        broken = REQUIRED_CACHES.get(name)
        if broken and isinstance(backend, (NullCache, SimpleCache)):
            null = isinstance(backend, NullCache)
            results.append(
                Result(
                    WARN if null else INFO,
                    f"{name} uses {kind}. {broken}"
                    + ("." if null else " across web server processes."),
                    "Remove the setting to use the default SupersetMetastoreCache, "
                    "or use a shared backend such as RedisCache.",
                )
            )
        elif not isinstance(backend, NullCache):
            results.append(Result(OK, f"{name} uses {kind}."))
        elif name == "DATA_CACHE_CONFIG":
            results.append(
                Result(
                    WARN,
                    "DATA_CACHE_CONFIG uses NullCache. Chart results are never cached.",
                    "Set DATA_CACHE_CONFIG to a shared backend such as RedisCache.",
                )
            )
        else:
            results.append(Result(INFO, f"{name} uses NullCache."))
    return results


def check_shared_keyspace() -> list[Result]:
    """
    A cache with an empty key prefix on the Redis db of the Celery broker or
    result backend. Superset never calls ``clear()``, but if anything does,
    cachelib runs FLUSHDB for an empty prefix. flask-caching uses
    ``flask_cache_`` when ``CACHE_KEY_PREFIX`` is not set, so for flask-caching
    caches only an explicit ``""`` matters; a cachelib ``RESULTS_BACKEND`` has
    no prefix unless ``key_prefix`` is passed.
    """
    import redis

    results = []
    celery: dict[tuple[str, int], list[str]] = {}
    for label, names in CELERY_URLS.items():
        url = _celery_setting(names)
        # Kombu's socket form (redis+socket://) is not checked.
        if not url.startswith(("redis://", "rediss://")):
            continue
        try:
            endpoint = _endpoint(redis.from_url(url))
        except Exception:  # pylint: disable=broad-except
            results.append(Result(INFO, f"Could not parse Celery {label} {url}."))
            continue
        if endpoint:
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
                    f"{name} has an empty key prefix on Redis {server} db "
                    f"{db_index}, which also holds the Celery "
                    f"{' and '.join(labels)}. If anything calls clear() on this "
                    "cache (a shell, a script or an extension), it runs FLUSHDB "
                    "and also drops "
                    f"{' and '.join(CELERY_DATA[label] for label in labels)}.",
                    "Set a key prefix, or move the cache to its own Redis database.",
                )
            )
    return results or [Result(OK, "No cache shares Celery's Redis keys.")]


# ---- Async -----------------------------------------------------------------


def check_async_queries() -> list[Result]:
    if not is_feature_enabled("GLOBAL_ASYNC_QUERIES"):
        return [Result(OK, "GLOBAL_ASYNC_QUERIES is off.")]
    backend = _cache_backend("DATA_CACHE_CONFIG")
    if isinstance(backend, NullCache):
        # The NullCache itself is reported by cache-backends.
        return [
            Result(
                INFO,
                "GLOBAL_ASYNC_QUERIES has no effect while DATA_CACHE_CONFIG uses "
                "NullCache: async is refused and chart requests run synchronously.",
            )
        ]
    if isinstance(backend, SimpleCache):
        return [
            Result(
                WARN,
                "GLOBAL_ASYNC_QUERIES is on but DATA_CACHE_CONFIG uses SimpleCache, "
                "which lives in one process. Workers write results that web "
                "servers cannot read.",
                "Use a shared backend such as RedisCache.",
            )
        ]
    if isinstance(backend, FileSystemCache):
        return [
            Result(
                INFO,
                "GLOBAL_ASYNC_QUERIES is on with FileSystemCache. Web servers and "
                "workers must share its CACHE_DIR.",
                "Mount the same volume on every web server and worker, or use "
                "RedisCache.",
            )
        ]
    return [Result(OK, f"GLOBAL_ASYNC_QUERIES is on with {type(backend).__name__}.")]


CHECKS: list[Check] = [
    Check("cache-backends", "Cache", check_cache_backends),
    Check("shared-keyspace", "Cache", check_shared_keyspace),
    Check("async-queries", "Async", check_async_queries),
]


def run_checks(check_ids: tuple[str, ...] = ()) -> list[Result]:
    """Run the selected checks (all by default) and tag results with their check."""
    results = []
    for check in CHECKS:
        if check_ids and check.id not in check_ids:
            continue
        try:
            check_results = check.run()
        except Exception as ex:  # pylint: disable=broad-except
            reason = (str(ex).splitlines() or [type(ex).__name__])[0]
            check_results = [Result(FAIL, f"Check could not run: {reason}")]
        results += [replace(r, check=check.id, area=check.area) for r in check_results]
    return results
