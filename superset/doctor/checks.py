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
Deployment checks behind ``superset doctor``.

Each check returns a list of results with a status (``ok``, ``info``, ``warn``,
``fail``), a message and a suggested fix. Checks live in a registry so the CLI
and other callers share them through ``run_checks()``; deployments add their own
with ``register_check()`` or the ``DOCTOR_EXTRA_CHECKS`` config key. A check's
``needs`` says what it touches. Heavy imports (models, redis) happen inside the
checks, so importing this module stays cheap.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Any, Callable, get_args, Iterable, Literal

from cachelib.redis import RedisCache
from flask import current_app
from flask_babel import gettext as _, lazy_gettext as _l
from flask_caching.backends import FileSystemCache, NullCache, SimpleCache
from flask_caching.backends.rediscache import RedisClusterCache, RedisSentinelCache
from werkzeug.utils import import_string

from superset import is_feature_enabled
from superset.extensions import cache_manager, db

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
CELERY_DATA = {
    "broker_url": _l("queued Celery tasks"),
    "result_backend": _l("task results"),
}
# What flask-caching uses when no CACHE_DEFAULT_TIMEOUT is given.
FLASK_CACHING_DEFAULT_TIMEOUT = 300
COORDINATION = "DISTRIBUTED_COORDINATION_CONFIG"
# Connect and read timeout for the one-off client that reads Redis INFO.
REDIS_INFO_TIMEOUT_SECONDS = 2
# In force mode every auto refresh bypasses the cache, so the database load grows
# with the number of open viewers. Superset offers 10 and 30 second intervals, so
# shorter ones are reported as info, not as a warning.
FORCE_REFRESH_MIN_SECONDS = 60
# Caches Superset needs to work, and what breaks without a usable backend.
REQUIRED_CACHES: dict[str, Any] = {
    "FILTER_STATE_CACHE_CONFIG": _l("Dashboard filter state is not kept"),
    "EXPLORE_FORM_DATA_CACHE_CONFIG": _l("Explore form data is not kept"),
    "CHART_QUERY_CANCEL_CACHE_CONFIG": _l("Explore's Stop button does nothing"),
    "EXTENSIONS_EPHEMERAL_STORAGE": _l("Extension state is not kept"),
}

# Most details a result keeps; the rest is summarized as "and N more".
MAX_DETAILS = 50
# Most rows a check reads from one metadata table; results say when it is hit.
ROW_LIMIT = 5000
# Control characters, such as a newline in a chart title, would break the output.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SECRETS = [
    # Everything between "://" and the last "@" of a URL, so passwords that
    # contain an unencoded "@" or "/" are covered too.
    (re.compile(r"(://)\S*@"), r"\1***@"),
    (re.compile(r"(password=)[^&\s]+", re.IGNORECASE), r"\1***"),
]


def redact(text: str) -> str:
    """Replace credentials in any URL in ``text`` with ``***``."""
    # str() resolves lazy translations, so results always hold plain strings.
    text = _CONTROL.sub(" ", str(text))
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


@dataclass(frozen=True)
class Result:
    status: str
    message: str
    fix: str = ""
    # The objects behind a finding, such as "chart 12: Sales"; run_checks()
    # keeps them only when verbose.
    details: tuple[str, ...] = ()
    check: str = ""
    area: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "message", redact(self.message))
        object.__setattr__(self, "fix", redact(self.fix))
        object.__setattr__(self, "details", tuple(map(redact, self.details)))


def _cap(details: tuple[str, ...]) -> tuple[str, ...]:
    """Keep ``MAX_DETAILS`` details. Applied once, in ``run_checks()``."""
    if len(details) <= MAX_DETAILS:
        return details
    more = _("and %(count)s more", count=len(details) - MAX_DETAILS)
    return (*details[:MAX_DETAILS], more)


# What a check touches: only config and the backends cache_manager built, the
# metadata database, a network service such as Redis, or writes (which only run
# when asked for). A check lists everything it needs.
Needs = Literal["config", "metadata_db", "network", "write"]


@dataclass(frozen=True)
class Check:
    id: str
    area: str
    run: Callable[[], list[Result]]
    needs: frozenset[Needs] = frozenset({"config"})

    def __post_init__(self) -> None:
        # A bare string is one need, not a set of characters.
        needs = {self.needs} if isinstance(self.needs, str) else set(self.needs)
        # A typo here would run a write check without write=True.
        if unknown := needs - set(get_args(Needs)):
            raise ValueError(f"Check {self.id!r} has unknown needs {sorted(unknown)}.")
        object.__setattr__(self, "needs", frozenset(needs))


# ---- Registry --------------------------------------------------------------

CHECKS: dict[str, Check] = {}


def register_check(check: Check) -> Check:
    """Add a check to the registry. Check ids are unique."""
    if check.id in CHECKS:
        raise ValueError(f"A check with id {check.id!r} is already registered.")
    CHECKS[check.id] = check
    return check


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


def _celery_config(key: str) -> Any:
    celery_config = current_app.config.get("CELERY_CONFIG")
    if isinstance(celery_config, dict):
        return celery_config.get(key)
    return getattr(celery_config, key, None)


def _celery_setting(names: tuple[str, ...]) -> str:
    for name in names:
        if value := _celery_config(name):
            return str(value)
    return ""


def _celery_redis_urls() -> list[tuple[str, str, tuple[str, int] | None]]:
    """
    (label, url, endpoint) of each Celery URL that points at Redis; the
    endpoint is ``None`` when the URL does not parse.
    """
    import redis

    found = []
    for label, names in CELERY_URLS.items():
        url = _celery_setting(names)
        # Kombu's socket form (redis+socket://) is not checked.
        if not url.startswith(("redis://", "rediss://")):
            continue
        try:
            endpoint = _endpoint(redis.from_url(url))
        except Exception:  # pylint: disable=broad-except
            endpoint = None
        found.append((label, url, endpoint))
    return found


def _scheduled_tasks() -> set[Any]:
    """Task names in the Celery beat schedule, in either spelling Celery accepts."""
    schedule = (
        _celery_config("beat_schedule") or _celery_config("CELERYBEAT_SCHEDULE") or {}
    )
    return {entry.get("task") for entry in schedule.values() if isinstance(entry, dict)}


def _estimate_rows(table: str) -> int | None:
    """Planner row estimate; never runs ``COUNT(*)``. ``None`` when unknown."""
    from sqlalchemy import text

    queries = {
        "postgresql": "SELECT reltuples::bigint FROM pg_class "
        "WHERE oid = to_regclass(:table)",
        "mysql": "SELECT table_rows FROM information_schema.tables "
        "WHERE table_schema = DATABASE() AND table_name = :table",
    }
    query = queries.get(db.session.get_bind().dialect.name)
    if query is None:
        return None
    try:
        rows = db.session.execute(text(query), {"table": table}).scalar()
    except Exception:  # pylint: disable=broad-except
        db.session.rollback()  # pylint: disable=consider-using-transaction
        return None
    # Postgres reports -1 for a table that was never analyzed.
    return int(rows) if rows is not None and rows >= 0 else None


def _about_rows(table: str) -> str:
    import humanize

    rows = _estimate_rows(table)
    return (
        f" ({table}: about {humanize.intword(rows)} rows)" if rows is not None else ""
    )


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def limited(query: Any) -> tuple[list[Any], bool]:
    """At most ``ROW_LIMIT`` rows of ``query``, and whether there were more."""
    rows = query.limit(ROW_LIMIT + 1).all()
    return rows[:ROW_LIMIT], len(rows) > ROW_LIMIT


# Where to open an object that a finding names.
OBJECT_LINKS = {
    "chart": "/explore/?slice_id={}",
    "dataset": "/explore/?datasource_type=table&datasource_id={}",
    "database": "/databaseview/list/",
}


def describe(kind: str, object_id: int, name: str | None) -> str:
    """'chart 12: Sales (/explore/?slice_id=12)' for a finding's details."""
    return f"{kind} {object_id}: {name} ({OBJECT_LINKS[kind].format(object_id)})"


def _join(labels: list[str]) -> str:
    return (
        labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"
    )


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
                    _(
                        "%(name)s uses %(kind)s. %(broken)s",
                        name=name,
                        kind=kind,
                        broken=broken,
                    )
                    + ("." if null else _(" across web server processes.")),
                    _(
                        "Remove the setting to use the default "
                        "SupersetMetastoreCache, or use a shared backend such as "
                        "RedisCache."
                    ),
                )
            )
        elif not isinstance(backend, NullCache):
            results.append(
                Result(OK, _("%(name)s uses %(kind)s.", name=name, kind=kind))
            )
        elif name == "DATA_CACHE_CONFIG":
            results.append(
                Result(
                    WARN,
                    _(
                        "DATA_CACHE_CONFIG uses NullCache. "
                        "Chart results are never cached."
                    ),
                    _("Set DATA_CACHE_CONFIG to a shared backend such as RedisCache."),
                )
            )
        else:
            results.append(Result(INFO, _("%(name)s uses NullCache.", name=name)))
    return results


register_check(Check("cache-backends", _l("Cache"), check_cache_backends))


def check_cache_write() -> list[Result]:
    results = []
    for name in CACHE_CONFIGS:
        backend = _cache_backend(name)
        if isinstance(backend, NullCache):
            continue
        key, value = f"superset_doctor_{uuid.uuid4().hex}", uuid.uuid4().hex
        try:
            backend.set(key, value, timeout=60)
            read = backend.get(key)
            backend.delete(key)
        except Exception as ex:  # pylint: disable=broad-except
            results.append(
                Result(
                    FAIL,
                    _(
                        "%(name)s: write, read or delete failed: %(error)s",
                        name=name,
                        error=ex,
                    ),
                )
            )
            continue
        if read == value:
            results.append(
                Result(
                    OK, _("%(name)s: wrote, read and deleted a test key.", name=name)
                )
            )
        else:
            results.append(
                Result(
                    FAIL,
                    _(
                        "%(name)s: a test key written to the cache could not be "
                        "read back.",
                        name=name,
                    ),
                    _(
                        "Check the backend's connection settings and that it is "
                        "shared by all web servers and workers."
                    ),
                )
            )
    return results


register_check(
    Check(
        "cache-write",
        _l("Cache"),
        check_cache_write,
        needs=frozenset({"write"}),
    )
)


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


# ---- Cache timeouts --------------------------------------------------------


def check_cache_timeouts() -> list[Result]:
    from superset.connectors.sqla.models import SqlaTable
    from superset.constants import CACHE_DISABLED_TIMEOUT
    from superset.models.core import Database
    from superset.models.slice import Slice

    sources: list[tuple[str, Any, Any, Any]] = [
        ("chart", Slice, Slice.cache_timeout, Slice.slice_name),
        ("dataset", SqlaTable, SqlaTable._cache_timeout, SqlaTable.table_name),  # noqa: SLF001
        ("database", Database, Database.cache_timeout, Database.database_name),
    ]
    meanings = {
        0: (
            _("never expires"),
            _("Set a finite timeout unless the data never changes."),
        ),
        CACHE_DISABLED_TIMEOUT: (
            _("bypasses the cache, so every load queries the database"),
            _("Clear the timeout to inherit the default unless caching must be off."),
        ),
    }
    results = []
    for timeout, (meaning, fix) in meanings.items():
        counts, details, capped = [], [], []
        for noun, model, column, name in sources:
            # Fetches only the matching ids and names; no COUNT over the table.
            rows, hit = limited(
                db.session.query(model.id, name)
                .filter(column == timeout)
                .order_by(model.id)
            )
            if hit:
                capped.append(f"{noun}s")
            if rows:
                counts.append(_plural(len(rows), noun))
                details += [
                    describe(noun, row_id, row_name) for row_id, row_name in rows
                ]
        if counts:
            note = (
                f" Read only the first {ROW_LIMIT} matching {_join(capped)}."
                if capped
                else ""
            )
            results.append(
                Result(
                    INFO,
                    _(
                        "%(counts)s with cache_timeout %(timeout)s (%(meaning)s).",
                        counts=", ".join(counts),
                        timeout=timeout,
                        meaning=meaning,
                    )
                    + note,
                    fix,
                    tuple(details),
                )
            )
    return results or [Result(OK, _("No chart, dataset or database sets 0 or -1."))]


register_check(
    Check(
        "cache-timeouts",
        _l("Cache timeouts"),
        check_cache_timeouts,
        needs=frozenset({"metadata_db"}),
    )
)


# ---- Auto refresh ----------------------------------------------------------


def _refresh_filters() -> list[Any]:
    """
    SQL that keeps dashboards that may auto-refresh. Saved dashboards store
    ``"refresh_frequency": 0`` when it is off, so those spellings are left out;
    any other spelling is settled in Python.
    """
    from superset.models.dashboard import Dashboard

    column = Dashboard.json_metadata
    return [
        column.like("%refresh_frequency%"),
        *(
            column.notlike(f'%"refresh_frequency":{space}0{end}%')
            for space in ("", " ")
            for end in (",", "}")
        ),
    ]


def _refreshing_dashboards() -> list[tuple[int, str, int]]:
    from superset.models.dashboard import Dashboard
    from superset.utils import json

    dashboards = []
    for dashboard_id, title, metadata in (
        db.session.query(
            Dashboard.id, Dashboard.dashboard_title, Dashboard.json_metadata
        )
        .filter(*_refresh_filters())
        .yield_per(500)
    ):
        try:
            frequency = int(json.loads(metadata).get("refresh_frequency") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if frequency > 0:
            dashboards.append((dashboard_id, title, frequency))
    return dashboards


def _effective_timeouts() -> dict[int, list[tuple[int, str, int]]]:
    """
    Chart cache timeouts per auto-refreshing dashboard: chart, then dataset,
    then database, then DATA_CACHE_CONFIG, then CACHE_DEFAULT_TIMEOUT, the same
    order ``QueryContextProcessor`` resolves for a saved chart.
    """
    from sqlalchemy import and_, func

    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard, dashboard_slices
    from superset.models.slice import Slice

    default = current_app.config["DATA_CACHE_CONFIG"].get("CACHE_DEFAULT_TIMEOUT")
    if default is None:
        default = current_app.config["CACHE_DEFAULT_TIMEOUT"]
    if default is None:
        # None is not "never expires": flask-caching hands it to the backend,
        # which applies its own default (300 seconds unless set otherwise).
        default = FLASK_CACHING_DEFAULT_TIMEOUT
    rows = (
        db.session.query(
            dashboard_slices.c.dashboard_id,
            Slice.id,
            Slice.slice_name,
            func.coalesce(
                Slice.cache_timeout,
                SqlaTable._cache_timeout,  # noqa: SLF001
                Database.cache_timeout,
            ),
        )
        .join(Dashboard, Dashboard.id == dashboard_slices.c.dashboard_id)
        .join(Slice, Slice.id == dashboard_slices.c.slice_id)
        .outerjoin(
            SqlaTable,
            and_(Slice.datasource_type == "table", Slice.datasource_id == SqlaTable.id),
        )
        .outerjoin(Database, SqlaTable.database)
        .filter(*_refresh_filters())
        .yield_per(500)
    )
    timeouts: dict[int, list[tuple[int, str, int]]] = defaultdict(list)
    for dashboard_id, chart_id, name, timeout in rows:
        timeouts[dashboard_id].append(
            (chart_id, name, default if timeout is None else timeout)
        )
    return timeouts


def check_auto_refresh() -> list[Result]:
    dashboards = _refreshing_dashboards()
    if current_app.config.get("DASHBOARD_AUTO_REFRESH_MODE") != "fetch":
        fast = [d for d in dashboards if d[2] < FORCE_REFRESH_MIN_SECONDS]
        if not fast:
            return [
                Result(
                    OK,
                    _(
                        "No dashboard auto-refreshes more often than every "
                        "%(seconds)s seconds in force mode.",
                        seconds=FORCE_REFRESH_MIN_SECONDS,
                    ),
                )
            ]
        return [
            Result(
                INFO,
                _(
                    "%(count)s with auto refresh under %(seconds)s seconds in "
                    "force mode. Each refresh bypasses the cache for every open "
                    "viewer.",
                    count=_plural(len(fast), "dashboard"),
                    seconds=FORCE_REFRESH_MIN_SECONDS,
                ),
                _(
                    "Raise refresh_frequency to %(seconds)s seconds or more, or "
                    'set DASHBOARD_AUTO_REFRESH_MODE = "fetch".',
                    seconds=FORCE_REFRESH_MIN_SECONDS,
                ),
                tuple(f"dashboard {i}: {title} (every {s}s)" for i, title, s in fast),
            )
        ]

    if isinstance(_cache_backend("DATA_CACHE_CONFIG"), NullCache):
        return [Result(OK, _("Fetch mode with NullCache: refreshes always query."))]
    timeouts = _effective_timeouts() if dashboards else {}
    flagged, details = 0, []
    for dashboard_id, title, frequency in dashboards:
        # 0 never expires; -1 bypasses the cache, so those refreshes do query.
        stale = [
            f"dashboard {dashboard_id}: {title} (every {frequency}s), "
            f"chart {chart_id}: {name} (cache_timeout {timeout})"
            for chart_id, name, timeout in timeouts.get(dashboard_id, [])
            if timeout == 0 or timeout > frequency
        ]
        flagged += bool(stale)
        details += stale
    if not flagged:
        return [Result(OK, _("No dashboard refreshes faster than its charts' cache."))]
    return [
        Result(
            WARN,
            _(
                "%(count)s with auto refresh shorter than the cache timeout of "
                "their charts. Refreshes redraw the cached result until it "
                "expires.",
                count=_plural(flagged, "dashboard"),
            ),
            _(
                "Lower those charts' cache timeout to the refresh interval, or "
                "refresh less often."
            ),
            tuple(details),
        )
    ]


register_check(
    Check(
        "auto-refresh",
        _l("Auto refresh"),
        check_auto_refresh,
        needs=frozenset({"metadata_db"}),
    )
)


# ---- Async -----------------------------------------------------------------


def check_async_queries() -> list[Result]:
    if not is_feature_enabled("GLOBAL_ASYNC_QUERIES"):
        return [Result(OK, _("GLOBAL_ASYNC_QUERIES is off."))]
    backend = _cache_backend("DATA_CACHE_CONFIG")
    if isinstance(backend, NullCache):
        # The NullCache itself is reported by cache-backends.
        return [
            Result(
                INFO,
                _(
                    "GLOBAL_ASYNC_QUERIES has no effect while DATA_CACHE_CONFIG "
                    "uses NullCache: async is refused and chart requests run "
                    "synchronously."
                ),
            )
        ]
    if isinstance(backend, SimpleCache):
        return [
            Result(
                WARN,
                _(
                    "GLOBAL_ASYNC_QUERIES is on but DATA_CACHE_CONFIG uses "
                    "SimpleCache, which lives in one process. Workers write "
                    "results that web servers cannot read."
                ),
                _("Use a shared backend such as RedisCache."),
            )
        ]
    if isinstance(backend, FileSystemCache):
        return [
            Result(
                INFO,
                _(
                    "GLOBAL_ASYNC_QUERIES is on with FileSystemCache. Web servers "
                    "and workers must share its CACHE_DIR."
                ),
                _(
                    "Mount the same volume on every web server and worker, or use "
                    "RedisCache."
                ),
            )
        ]
    return [
        Result(
            OK,
            _(
                "GLOBAL_ASYNC_QUERIES is on with %(kind)s.",
                kind=type(backend).__name__,
            ),
        )
    ]


register_check(Check("async-queries", _l("Async"), check_async_queries))


# ---- Housekeeping ----------------------------------------------------------


def check_prune_key_value() -> list[Result]:
    from superset.extensions.metastore_cache import SupersetMetastoreCache

    names = [
        name
        for name in CACHE_CONFIGS
        if isinstance(_cache_backend(name), SupersetMetastoreCache)
    ]
    if not names:
        return [Result(OK, _("No cache uses SupersetMetastoreCache."))]
    if "prune_key_value" in _scheduled_tasks():
        return [Result(OK, _("prune_key_value is scheduled."))]
    return [
        Result(
            INFO,
            _(
                "%(count)s use SupersetMetastoreCache, but prune_key_value is not "
                "scheduled, so expired entries stay in the key_value "
                "table%(rows)s.",
                count=_plural(len(names), "cache"),
                rows=_about_rows("key_value"),
            ),
            _(
                'Add a "prune_key_value" task to CELERY_CONFIG.beat_schedule '
                "(see the commented example in superset/config.py)."
            ),
            tuple(names),
        )
    ]


register_check(
    Check(
        "prune-key-value",
        _l("Housekeeping"),
        check_prune_key_value,
        needs=frozenset({"metadata_db"}),
    )
)


def check_cache_keys_table() -> list[Result]:
    if not current_app.config.get("STORE_CACHE_KEYS_IN_METADATA_DB"):
        return [Result(OK, _("STORE_CACHE_KEYS_IN_METADATA_DB is off."))]
    return [
        Result(
            INFO,
            _(
                "STORE_CACHE_KEYS_IN_METADATA_DB is on. cache_keys rows are only "
                "removed by the cache invalidation API%(rows)s.",
                rows=_about_rows("cache_keys"),
            ),
            _(
                "Turn it off unless you invalidate caches by datasource, or prune "
                "the cache_keys table yourself."
            ),
        )
    ]


register_check(
    Check(
        "cache-keys-table",
        _l("Housekeeping"),
        check_cache_keys_table,
        needs=frozenset({"metadata_db"}),
    )
)


# Checks in their own modules register themselves when imported. This stays at
# the bottom: the module needs Check, Result and register_check from here.
import superset.doctor.definitions  # noqa: E402, F401, I001


# ---- Runner ----------------------------------------------------------------


def get_checks() -> list[Check]:
    """
    The registered checks and those in ``DOCTOR_EXTRA_CHECKS`` (``Check``
    objects or their import paths), grouped by area in first-seen order.
    """
    extras = []
    for extra in current_app.config.get("DOCTOR_EXTRA_CHECKS") or []:
        check = import_string(extra) if isinstance(extra, str) else extra
        if not isinstance(check, Check):
            raise TypeError(f"DOCTOR_EXTRA_CHECKS entry {extra!r} is not a Check.")
        extras.append(check)
    # Importing a module may register its check, so the registry is read after.
    checks = list(CHECKS.values())
    for check in extras:
        # A module that registers its check and is also listed here is the same
        # check, not a repeat.
        if any(c is check for c in checks):
            continue
        if any(c.id == check.id for c in checks):
            raise ValueError(f"DOCTOR_EXTRA_CHECKS repeats the check id {check.id!r}.")
        checks.append(check)
    areas = list(dict.fromkeys(str(c.area) for c in checks))
    return sorted(checks, key=lambda c: areas.index(str(c.area)))


def run_checks(
    ids: str | Iterable[str] | None = None,
    *,
    write: bool = False,
    verbose: bool = False,
    checks: list[Check] | None = None,
) -> list[Result]:
    """
    Run the selected checks (all by default) and tag results with their check.

    Checks that need ``write`` only run with ``write=True``; selected by id
    without it, they report that they were skipped. Result details are kept only
    with ``verbose=True``, at most ``MAX_DETAILS`` of them. Pass ``checks`` from
    ``get_checks()`` to run those instead of resolving them again. Raises
    ``ValueError`` for an unknown id.
    """
    checks = get_checks() if checks is None else checks
    selected = {ids} if isinstance(ids, str) else set(ids or ())
    if unknown := selected - {c.id for c in checks}:
        raise ValueError(f"Unknown check: {', '.join(sorted(unknown))}.")
    results = []
    for check in checks:
        if selected and check.id not in selected:
            continue
        if "write" in check.needs and not write:
            if not selected:
                continue
            check_results = [
                Result(
                    INFO,
                    _(
                        "Skipped. Run with --write (CLI) or write=True to run "
                        "this check."
                    ),
                )
            ]
        else:
            try:
                check_results = check.run()
            except Exception as ex:  # pylint: disable=broad-except
                # Leave the session usable for the checks that follow.
                db.session.rollback()  # pylint: disable=consider-using-transaction
                reason = (str(ex).splitlines() or [type(ex).__name__])[0]
                check_results = [
                    Result(
                        FAIL,
                        _("Check could not run: %(reason)s", reason=reason),
                    )
                ]
        # replace() runs __post_init__ again, so details are capped here, once.
        results += [
            replace(
                r,
                details=_cap(r.details) if verbose else (),
                check=check.id,
                area=str(check.area),
            )
            for r in check_results
        ]
    return results
