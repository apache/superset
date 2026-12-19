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

from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, PropertyMock

import pytest
from flask import current_app, Flask
from flask_caching import Cache
from flask_caching.backends import FileSystemCache, NullCache, SimpleCache
from flask_caching.backends.rediscache import RedisClusterCache, RedisSentinelCache
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.doctor import checks
from superset.doctor.checks import (
    async_queries,
    auto_refresh,
    cache_backends,
    FAIL,
    housekeeping,
    INFO,
    OK,
    redis_cache,
    timeouts,
    WARN,
)

METASTORE_CACHES = [
    "FILTER_STATE_CACHE_CONFIG",
    "EXPLORE_FORM_DATA_CACHE_CONFIG",
    "CHART_QUERY_CANCEL_CACHE_CONFIG",
    "EXTENSIONS_EPHEMERAL_STORAGE",
]


def _redis(app_config: dict[str, Any] | None = None, **config: Any) -> Any:
    """A real flask-caching Redis backend; building it opens no connection."""
    app = Flask("doctor")
    app.config.update(app_config or {})
    cache = Cache(app, config={"CACHE_TYPE": "RedisCache", **config})
    return app.extensions["cache"][cache]


def _backends(mocker: MockerFixture, **backends: Any) -> None:
    """Replace the live cache backends; unnamed caches are NullCache."""
    null = NullCache()
    # Each area module imported the helper, so it is replaced in each of them.
    for module in (
        cache_backends,
        redis_cache,
        auto_refresh,
        async_queries,
        housekeeping,
    ):
        mocker.patch.object(
            module,
            "_cache_backend",
            side_effect=lambda name: backends.get(name, null),
        )


def _celery(
    mocker: MockerFixture, celery_config: Any, results_backend: Any = None
) -> None:
    mocker.patch.dict(
        current_app.config,
        {"CELERY_CONFIG": celery_config, "RESULTS_BACKEND": results_backend},
    )


def _statuses(results: list[checks.Result]) -> list[str]:
    return [r.status for r in results]


# ---- redaction ------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("redis://:secret@redis:6379/1", "redis://***@redis:6379/1"),
        ("redis://:p@ss@redis:6379/1", "redis://***@redis:6379/1"),
        ("redis://u:pa/ss@redis:6379/1 down", "redis://***@redis:6379/1 down"),
        (
            "redis://redis:6379/0?password=s3cret&ssl=1",
            "redis://redis:6379/0?password=***&ssl=1",
        ),
        ("redis://redis:6379/0", "redis://redis:6379/0"),
    ],
)
def test_redact(text: str, expected: str) -> None:
    assert checks.redact(text) == expected


def test_results_are_redacted_when_built() -> None:
    result = checks.Result(WARN, "uses redis://:pw@r/0", "fix redis://u:pw@r/0")

    assert (result.message, result.fix) == (
        "uses redis://***@r/0",
        "fix redis://***@r/0",
    )


# ---- cache backends -------------------------------------------------------


def test_cache_backends_of_test_app() -> None:
    """Live backends: the test app has NullCache data and metastore fallbacks."""
    results = {r.message.split()[0]: r for r in cache_backends.check_cache_backends()}

    assert results["DATA_CACHE_CONFIG"].status == WARN
    assert results["CACHE_CONFIG"].status == INFO
    for name in METASTORE_CACHES:
        assert results[name].message == f"{name} uses SupersetMetastoreCache."


def test_cache_backends_reports_backend_class(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    files = FileSystemCache(str(tmp_path))
    _backends(mocker, DATA_CACHE_CONFIG=_redis(), CACHE_CONFIG=files)

    ok = [r.message for r in cache_backends.check_cache_backends() if r.status == OK]
    assert "DATA_CACHE_CONFIG uses RedisCache." in ok
    assert "CACHE_CONFIG uses FileSystemCache." in ok


@pytest.mark.parametrize(
    "name, status", [("DATA_CACHE_CONFIG", WARN), ("CACHE_CONFIG", INFO)]
)
def test_cache_backends_simple_cache_is_per_process(
    mocker: MockerFixture, name: str, status: str
) -> None:
    """Each web server process keeps its own SimpleCache, splitting the hits."""
    _backends(mocker, **{name: SimpleCache()})

    (result,) = [
        r
        for r in cache_backends.check_cache_backends()
        if r.message.startswith(f"{name} ")
    ]
    assert result.status == status
    assert "per-process cache: each worker has its own copy" in result.message
    assert "RedisCache" in result.fix


@pytest.mark.parametrize(
    "name, backend, status, message",
    [
        (
            "FILTER_STATE_CACHE_CONFIG",
            NullCache(),
            WARN,
            "FILTER_STATE_CACHE_CONFIG uses NullCache. Dashboard filter state is "
            "not kept.",
        ),
        (
            "EXPLORE_FORM_DATA_CACHE_CONFIG",
            SimpleCache(),
            INFO,
            "EXPLORE_FORM_DATA_CACHE_CONFIG uses SimpleCache. Explore form data is "
            "not kept across web server processes.",
        ),
        (
            "CHART_QUERY_CANCEL_CACHE_CONFIG",
            NullCache(),
            WARN,
            "CHART_QUERY_CANCEL_CACHE_CONFIG uses NullCache. Explore's Stop button "
            "does nothing.",
        ),
        (
            "EXTENSIONS_EPHEMERAL_STORAGE",
            NullCache(),
            WARN,
            "EXTENSIONS_EPHEMERAL_STORAGE uses NullCache. Extension state is not kept.",
        ),
        (
            "THUMBNAIL_CACHE_CONFIG",
            NullCache(),
            INFO,
            "THUMBNAIL_CACHE_CONFIG uses NullCache.",
        ),
    ],
)
def test_cache_backends_required_caches(
    mocker: MockerFixture, name: str, backend: Any, status: str, message: str
) -> None:
    _backends(mocker, **{name: backend})

    (result,) = [
        r for r in cache_backends.check_cache_backends() if r.message.startswith(name)
    ]
    assert (result.status, result.message) == (status, message)


# ---- cache write ----------------------------------------------------------


def test_cache_write_round_trip(mocker: MockerFixture) -> None:
    backend = SimpleCache()
    _backends(mocker, DATA_CACHE_CONFIG=backend)

    results = cache_backends.check_cache_write()

    assert _statuses(results) == [OK]
    assert results[0].message.startswith("DATA_CACHE_CONFIG: ")
    assert not backend._cache  # noqa: SLF001


def test_cache_write_metastore_round_trip(session: Session) -> None:
    """The real SupersetMetastoreCache backends, writing to the key_value table."""
    from superset.key_value.models import KeyValueEntry

    KeyValueEntry.metadata.create_all(session.get_bind())

    results = cache_backends.check_cache_write()

    assert [r.message.split(":")[0] for r in results] == METASTORE_CACHES
    assert set(_statuses(results)) == {OK}
    assert session.query(KeyValueEntry).count() == 0


def test_cache_write_fails_when_value_is_lost(mocker: MockerFixture) -> None:
    _backends(mocker, DATA_CACHE_CONFIG=MagicMock(get=MagicMock(return_value=None)))

    assert _statuses(cache_backends.check_cache_write()) == [FAIL]


def test_cache_write_fails_on_error(mocker: MockerFixture) -> None:
    backend = MagicMock()
    backend.set.side_effect = ConnectionError("redis://:pw@r/0 refused")
    _backends(mocker, DATA_CACHE_CONFIG=backend)

    (result,) = cache_backends.check_cache_write()

    assert result.status == FAIL
    assert result.message == (
        "DATA_CACHE_CONFIG: write, read or delete failed: redis://***@r/0 refused"
    )


# ---- shared keyspace ------------------------------------------------------


class Celery:
    broker_url = "redis://user:pw@r:6379/0"
    result_backend = "redis://user:pw@r:6379/0"


def test_shared_keyspace_empty_prefix_on_celery_db(mocker: MockerFixture) -> None:
    _celery(mocker, Celery)
    _backends(
        mocker, DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r", CACHE_KEY_PREFIX="")
    )

    (result,) = redis_cache.check_shared_keyspace()

    assert result.status == WARN
    assert result.message == (
        "DATA_CACHE_CONFIG has an empty key prefix on Redis r:6379 db 0, which also "
        "holds the Celery broker_url and result_backend. If anything calls clear() "
        "on this cache (a shell, a script or an extension), it runs FLUSHDB and "
        "also drops queued Celery tasks and task results."
    )


@pytest.mark.parametrize("key_prefix, status", [(None, WARN), ("sqllab_", OK)])
def test_shared_keyspace_sql_lab_results_backend(
    mocker: MockerFixture, key_prefix: str | None, status: str
) -> None:
    """A cachelib RESULTS_BACKEND has no key prefix unless one is passed."""
    from cachelib.redis import RedisCache

    results_backend = RedisCache(host="r", key_prefix=key_prefix)
    _celery(mocker, {"broker_url": "redis://r:6379/0"}, results_backend)
    _backends(mocker)

    (result,) = redis_cache.check_shared_keyspace()
    assert result.status == status
    if status == WARN:
        assert result.message.startswith("RESULTS_BACKEND has an empty key prefix")


def test_shared_keyspace_default_prefix_is_ok(mocker: MockerFixture) -> None:
    """Without CACHE_KEY_PREFIX flask-caching uses "flask_cache_", not ""."""
    _celery(mocker, Celery)
    _backends(mocker, DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r"))

    assert _statuses(redis_cache.check_shared_keyspace()) == [OK]


def test_shared_keyspace_same_prefix_is_ok(mocker: MockerFixture) -> None:
    """Superset's docker and helm configs share "superset_" across caches."""
    _celery(mocker, None)
    _backends(
        mocker,
        CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r", CACHE_KEY_PREFIX="superset_"),
        DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r", CACHE_KEY_PREFIX="superset_"),
    )

    assert _statuses(redis_cache.check_shared_keyspace()) == [OK]


def test_shared_keyspace_other_db_is_ok(mocker: MockerFixture) -> None:
    _celery(mocker, Celery)
    _backends(
        mocker,
        # The URL's db wins over CACHE_REDIS_DB, as in flask-caching.
        DATA_CACHE_CONFIG=_redis(
            CACHE_REDIS_URL="redis://r/1", CACHE_REDIS_DB=0, CACHE_KEY_PREFIX=""
        ),
    )

    assert _statuses(redis_cache.check_shared_keyspace()) == [OK]


def test_shared_keyspace_uppercase_broker_and_inherited_host(
    mocker: MockerFixture,
) -> None:
    _celery(
        mocker,
        {
            "BROKER_URL": "redis://r:6379/2",
            "CELERY_RESULT_BACKEND": "redis://r:6379/2",
        },
    )
    _backends(
        mocker,
        # Inherits host and db from the top-level config, like flask-caching
        # does; host names compare case-insensitively.
        CACHE_CONFIG=_redis(
            {"CACHE_REDIS_HOST": "R", "CACHE_REDIS_DB": 2}, CACHE_KEY_PREFIX=""
        ),
    )

    (result,) = redis_cache.check_shared_keyspace()

    assert result.message.startswith(
        "CACHE_CONFIG has an empty key prefix on Redis r:6379 db 2, which also "
        "holds the Celery broker_url and result_backend."
    )


def test_shared_keyspace_socket_broker_is_skipped(mocker: MockerFixture) -> None:
    _celery(mocker, {"broker_url": "redis+socket:///tmp/redis.sock"})
    _backends(
        mocker,
        CACHE_CONFIG=_redis(
            CACHE_REDIS_URL="unix:///tmp/redis.sock", CACHE_KEY_PREFIX=""
        ),
    )

    assert _statuses(redis_cache.check_shared_keyspace()) == [OK]


def test_shared_keyspace_does_not_read_coordination_backend(
    mocker: MockerFixture,
) -> None:
    """Its prefix is empty by default, but nothing calls clear() on it."""
    from superset.utils.cache_manager import CacheManager

    coordination = mocker.patch.object(
        CacheManager, "distributed_coordination", new_callable=PropertyMock
    )
    _celery(mocker, Celery)
    _backends(mocker)

    assert _statuses(redis_cache.check_shared_keyspace()) == [OK]
    coordination.assert_not_called()


def test_shared_keyspace_malformed_url_is_info(mocker: MockerFixture) -> None:
    _celery(mocker, {"broker_url": "redis://:pw@r:notaport/0"})
    _backends(mocker)

    results = checks.run_checks(("shared-keyspace",))

    assert _statuses(results) == [INFO]
    assert results[0].message == (
        "Could not parse Celery broker_url redis://***@r:notaport/0."
    )


# ---- redis memory ---------------------------------------------------------


def _memory(mocker: MockerFixture, **info: Any) -> MagicMock:
    return mocker.patch.object(
        redis_cache,
        "_redis_info",
        return_value={"used_memory_human": "10M", "maxmemory_human": "1G", **info},
    )


@pytest.mark.parametrize(
    "broker, info, status",
    [
        (None, {"maxmemory": 1, "maxmemory_policy": "noeviction"}, WARN),
        (None, {"maxmemory": 1, "maxmemory_policy": "allkeys-lru"}, OK),
        (None, {"maxmemory": 0, "maxmemory_policy": "noeviction"}, INFO),
        # The same server also holds the Celery queue, in another db.
        ("redis://r/5", {"maxmemory": 1, "maxmemory_policy": "noeviction"}, OK),
        ("redis://r/5", {"maxmemory": 1, "maxmemory_policy": "allkeys-lru"}, WARN),
        ("redis://r/5", {"maxmemory": 1, "maxmemory_policy": "volatile-lru"}, OK),
        # Another server.
        ("redis://q/0", {"maxmemory": 1, "maxmemory_policy": "allkeys-lru"}, OK),
    ],
)
def test_redis_memory_policy(
    mocker: MockerFixture, broker: str | None, info: dict[str, Any], status: str
) -> None:
    _celery(mocker, {"broker_url": broker})
    _backends(mocker, DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r"))
    _memory(mocker, **info)

    (result,) = redis_cache.check_redis_memory()
    assert result.status == status
    if broker and status == WARN:
        assert "also holds the Celery broker" in result.message
        assert "volatile-*" in result.fix


@pytest.mark.parametrize(
    "kind, statuses",
    [(None, [WARN]), ("Sentinel", [INFO, OK]), ("Cluster", [INFO, OK])],
)
def test_redis_memory_coordination_backend(
    mocker: MockerFixture, kind: str | None, statuses: list[str]
) -> None:
    """Locks of a coordination backend on the same server can be evicted."""
    from superset.coordination.cache_backend import (
        RedisCacheBackend,
        RedisSentinelCacheBackend,
    )
    from superset.utils.cache_manager import CacheManager

    coordination = {
        "Sentinel": MagicMock(spec=RedisSentinelCacheBackend),
        "Cluster": MagicMock(spec=RedisClusterCache),
    }.get(kind or "", None) or RedisCacheBackend(host="r", port=6379, db=3)
    mocker.patch.object(
        CacheManager,
        "distributed_coordination",
        new_callable=PropertyMock,
        return_value=coordination,
    )
    _celery(mocker, None)
    _backends(mocker, DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r"))
    _memory(mocker, maxmemory=1, maxmemory_policy="allkeys-lru")

    results = redis_cache.check_redis_memory()
    assert _statuses(results) == statuses
    if kind:
        assert results[0].message.startswith(
            f"DISTRIBUTED_COORDINATION_CONFIG uses {kind}"
        )
    else:
        assert "also holds DISTRIBUTED_COORDINATION_CONFIG" in results[0].message


@pytest.mark.parametrize("policy", ["volatile-lru", "allkeys-lru"])
def test_redis_memory_coordination_locks_are_evicted_by_volatile_too(
    mocker: MockerFixture, policy: str
) -> None:
    """Locks have a TTL, so volatile-* evicts them; Celery queues survive it."""
    from superset.coordination.cache_backend import RedisCacheBackend
    from superset.utils.cache_manager import CacheManager

    mocker.patch.object(
        CacheManager,
        "distributed_coordination",
        new_callable=PropertyMock,
        return_value=RedisCacheBackend(host="r", port=6379, db=3),
    )
    _celery(mocker, None)
    _backends(mocker, DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r"))
    _memory(mocker, maxmemory=1, maxmemory_policy=policy)

    (result,) = redis_cache.check_redis_memory()
    assert result.status == WARN
    assert "separate one" in result.fix
    assert "volatile-* policy" not in result.fix


def test_redis_memory_errors_are_info_and_redacted(mocker: MockerFixture) -> None:
    _celery(mocker, None)
    _backends(mocker, DATA_CACHE_CONFIG=_redis())
    mocker.patch.object(
        redis_cache, "_redis_info", side_effect=OSError("redis://:pw@r/0 refused")
    )

    (result,) = redis_cache.check_redis_memory()
    assert result.status == INFO
    assert result.message == (
        "DATA_CACHE_CONFIG: could not read INFO memory: redis://***@r/0 refused"
    )


def test_redis_memory_groups_caches_per_server_and_skips_cluster_and_sentinel(
    mocker: MockerFixture,
) -> None:
    _celery(mocker, None)
    _backends(
        mocker,
        CACHE_CONFIG=_redis(CACHE_REDIS_DB=1),
        DATA_CACHE_CONFIG=_redis(CACHE_REDIS_DB=2),
        THUMBNAIL_CACHE_CONFIG=MagicMock(spec=RedisClusterCache),
        FILTER_STATE_CACHE_CONFIG=MagicMock(spec=RedisSentinelCache),
    )
    info = _memory(mocker, maxmemory=1, maxmemory_policy="allkeys-lru")

    results = redis_cache.check_redis_memory()
    assert _statuses(results) == [INFO, INFO, OK]
    assert results[2].message.startswith("CACHE_CONFIG and DATA_CACHE_CONFIG: ")
    info.assert_called_once()


def test_redis_memory_without_redis(mocker: MockerFixture) -> None:
    _celery(mocker, None)
    _backends(mocker, DATA_CACHE_CONFIG=SimpleCache())
    info = _memory(mocker)

    assert _statuses(redis_cache.check_redis_memory()) == [OK]
    info.assert_not_called()


def test_redis_info_uses_short_timeouts_without_retries(
    mocker: MockerFixture,
) -> None:
    import redis

    pool = mocker.spy(redis, "ConnectionPool")

    with pytest.raises(redis.ConnectionError):
        redis_cache._redis_info(redis.Redis(host="127.0.0.1", port=1))  # noqa: SLF001

    kwargs = pool.call_args.kwargs
    assert kwargs["socket_connect_timeout"] == kwargs["socket_timeout"] == 2
    assert kwargs["retry"].get_retries() == 0


# ---- database-backed checks -----------------------------------------------


@pytest.fixture
def objects(session: Session) -> dict[str, Any]:
    from superset import db
    from superset.connectors.sqla.models import Database, SqlaTable
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    Dashboard.metadata.create_all(session.get_bind())
    database = Database(database_name="warehouse", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(table_name="sales", database=database, cache_timeout=-1)
    plain = SqlaTable(table_name="plain", database=database)
    db.session.add_all([dataset, plain])
    db.session.flush()

    def chart(name: str, table: SqlaTable, **kwargs: Any) -> Slice:
        return Slice(
            slice_name=name,
            datasource_id=table.id,
            datasource_type="table",
            **kwargs,
        )

    forever = chart("forever", plain, cache_timeout=0)
    deleted = chart("deleted", plain, cache_timeout=0, deleted_at=datetime(2026, 1, 1))
    short = chart("short", plain, cache_timeout=10)
    inherits = chart("inherits", plain)
    bypass = chart("bypass", dataset)

    def dashboard(title: str, metadata: str, slices: list[Slice]) -> Dashboard:
        return Dashboard(dashboard_title=title, json_metadata=metadata, slices=slices)

    db.session.add_all(
        [
            dashboard("Ops", '{"refresh_frequency": 10}', [short]),
            dashboard("Daily", '{"refresh_frequency": 300}', [inherits, forever]),
            dashboard("Live", '{"refresh_frequency": 30}', [bypass]),
            dashboard("Broken", "{refresh_frequency", [inherits]),
            dashboard("Off", '{"refresh_frequency": 0}', [inherits]),
            deleted,
        ]
    )
    db.session.flush()
    return {"database": database}


def test_cache_timeouts(objects: dict[str, Any]) -> None:
    zero, bypass = timeouts.check_cache_timeouts()

    # The soft-deleted chart is not counted.
    assert (zero.status, bypass.status) == (INFO, INFO)
    assert zero.message.startswith("1 chart with cache_timeout 0 (never expires)")
    assert bypass.message.startswith("1 dataset with cache_timeout -1")
    assert [d.split(": ")[1] for d in zero.details] == ["forever"]
    assert [d.split(": ")[1] for d in bypass.details] == ["sales"]


def test_cache_timeouts_reads_at_most_max_details(objects: dict[str, Any]) -> None:
    from superset import db
    from superset.models.slice import Slice

    db.session.add_all(
        Slice(
            slice_name=f"c{i}",
            datasource_id=1,
            datasource_type="table",
            cache_timeout=0,
        )
        for i in range(checks.MAX_DETAILS + 5)
    )
    db.session.flush()

    zero, _bypass = timeouts.check_cache_timeouts()
    assert zero.message.startswith(f"{checks.MAX_DETAILS + 6} charts with")
    assert len(zero.details) == checks.MAX_DETAILS


def test_cache_timeouts_ok(session: Session) -> None:
    from superset.models.dashboard import Dashboard

    Dashboard.metadata.create_all(session.get_bind())

    assert _statuses(timeouts.check_cache_timeouts()) == [OK]


def test_auto_refresh_sql_leaves_out_dashboards_with_refresh_off(
    objects: dict[str, Any],
) -> None:
    from superset import db
    from superset.models.dashboard import Dashboard

    titles = {
        title
        for (title,) in db.session.query(Dashboard.dashboard_title).filter(
            *auto_refresh._refresh_filters()  # noqa: SLF001
        )
    }

    # "Off" stores "refresh_frequency": 0; "Broken" is left to the Python check.
    assert titles == {"Ops", "Daily", "Live", "Broken"}
    assert {d[1] for d in auto_refresh._refreshing_dashboards()} == {  # noqa: SLF001
        "Ops",
        "Daily",
        "Live",
    }


def test_auto_refresh_force_mode(
    mocker: MockerFixture, objects: dict[str, Any]
) -> None:
    mocker.patch.dict(current_app.config, {"DASHBOARD_AUTO_REFRESH_MODE": "force"})
    (result,) = auto_refresh.check_auto_refresh()

    assert result.status == INFO
    assert result.message.startswith("2 dashboards with auto refresh under 60")
    assert sorted(d.split(": ")[1] for d in result.details) == [
        "Live (every 30s)",
        "Ops (every 10s)",
    ]


def test_auto_refresh_force_mode_reads_threshold(
    mocker: MockerFixture, objects: dict[str, Any]
) -> None:
    # A partial override: keys left out keep their default.
    mocker.patch.dict(
        current_app.config,
        {
            "DASHBOARD_AUTO_REFRESH_MODE": "force",
            "DOCTOR_THRESHOLDS": {"force_refresh_min_seconds": 20},
        },
    )
    (result,) = auto_refresh.check_auto_refresh()

    assert result.message.startswith("1 dashboard with auto refresh under 20")
    assert checks.threshold("left_out", 7) == 7


def test_threshold_config_defaults_match_constants() -> None:
    from superset import config

    assert config.DOCTOR_THRESHOLDS == {
        "force_refresh_min_seconds": auto_refresh.FORCE_REFRESH_MIN_SECONDS,
    }


def _fetch_mode(mocker: MockerFixture) -> None:
    mocker.patch.dict(
        current_app.config,
        {
            "DASHBOARD_AUTO_REFRESH_MODE": "fetch",
            "DATA_CACHE_CONFIG": {
                "CACHE_TYPE": "RedisCache",
                "CACHE_DEFAULT_TIMEOUT": 3600,
            },
        },
    )
    _backends(mocker, DATA_CACHE_CONFIG=SimpleCache())


def test_auto_refresh_fetch_mode(
    mocker: MockerFixture, objects: dict[str, Any]
) -> None:
    _fetch_mode(mocker)
    (result,) = auto_refresh.check_auto_refresh()

    # Ops: chart timeout 10 matches its 10s refresh; Live: the dataset's -1
    # bypasses the cache. Daily: "inherits" resolves to 3600 > 300 and
    # "forever" never expires.
    assert result.status == WARN
    assert result.message.startswith("1 dashboard with auto refresh shorter")
    assert len(result.details) == 2
    assert all(": Daily (every 300s)" in d for d in result.details)
    assert any("inherits (cache_timeout 3600)" in d for d in result.details)
    assert any("forever (cache_timeout 0)" in d for d in result.details)


def test_auto_refresh_fetch_mode_database_timeout(
    mocker: MockerFixture, objects: dict[str, Any]
) -> None:
    from superset import db

    objects["database"].cache_timeout = 60
    db.session.flush()
    _fetch_mode(mocker)
    (result,) = auto_refresh.check_auto_refresh()

    # "inherits" now resolves to the database's 60s, below the 300s refresh.
    assert not any("inherits" in d for d in result.details)


def test_auto_refresh_fetch_mode_semantic_view_timeout(
    mocker: MockerFixture, objects: dict[str, Any]
) -> None:
    import uuid

    from superset import db
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.semantic_layers.models import SemanticLayer, SemanticView

    Dashboard.metadata.create_all(db.session.get_bind())
    layer = SemanticLayer(
        uuid=uuid.uuid4(), name="layer", type="test", configuration="{}"
    )
    db.session.add(layer)
    db.session.flush()
    view = SemanticView(
        uuid=uuid.uuid4(),
        name="orders",
        semantic_layer_uuid=layer.uuid,
        configuration="{}",
        cache_timeout=0,
    )
    db.session.add(view)
    db.session.flush()
    chart = Slice(
        slice_name="semantic",
        datasource_id=view.id,
        datasource_type="semantic_view",
    )
    db.session.add(
        Dashboard(
            dashboard_title="Semantic",
            json_metadata='{"refresh_frequency": 30}',
            slices=[chart],
        )
    )
    db.session.flush()
    _fetch_mode(mocker)
    (result,) = auto_refresh.check_auto_refresh()

    # The chart inherits the semantic view's 0 (never expires), not 3600.
    assert any(
        ": Semantic (every 30s)" in d and "semantic (cache_timeout 0)" in d
        for d in result.details
    )


def test_auto_refresh_fetch_mode_null_cache(
    mocker: MockerFixture, objects: dict[str, Any]
) -> None:
    mocker.patch.dict(current_app.config, {"DASHBOARD_AUTO_REFRESH_MODE": "fetch"})
    _backends(mocker)

    assert _statuses(auto_refresh.check_auto_refresh()) == [OK]


# ---- async ----------------------------------------------------------------


@pytest.mark.parametrize(
    "enabled, data_cache, status",
    [
        (False, NullCache(), OK),
        (True, NullCache(), INFO),
        (True, SimpleCache(), WARN),
        (True, "filesystem", INFO),
        (True, "redis", OK),
    ],
)
def test_async_queries(
    mocker: MockerFixture, tmp_path: Path, enabled: bool, data_cache: Any, status: str
) -> None:
    if data_cache == "filesystem":
        data_cache = FileSystemCache(str(tmp_path))
    elif data_cache == "redis":
        data_cache = _redis()
    _backends(mocker, DATA_CACHE_CONFIG=data_cache)
    mocker.patch.object(async_queries, "is_feature_enabled", return_value=enabled)

    assert _statuses(async_queries.check_async_queries()) == [status]


# ---- housekeeping ---------------------------------------------------------


def test_prune_key_value_not_scheduled(mocker: MockerFixture) -> None:
    _celery(mocker, None)
    (result,) = housekeeping.check_prune_key_value()

    assert result.status == INFO
    assert result.message.startswith(
        "4 caches use SupersetMetastoreCache, but prune_key_value is not scheduled"
    )
    assert result.details == tuple(METASTORE_CACHES)


@pytest.mark.parametrize("key", ["beat_schedule", "CELERYBEAT_SCHEDULE"])
def test_prune_key_value_matches_task_not_entry_name(
    mocker: MockerFixture, key: str
) -> None:
    _celery(mocker, {key: {"nightly": {"task": "prune_key_value"}}})

    assert _statuses(housekeeping.check_prune_key_value()) == [OK]


def test_prune_key_value_without_metastore_cache(mocker: MockerFixture) -> None:
    _celery(mocker, None)
    _backends(mocker)

    assert housekeeping.check_prune_key_value()[0].message == (
        "No cache uses SupersetMetastoreCache."
    )


@pytest.mark.parametrize(
    "dialect, estimate, suffix",
    [
        ("postgresql", 4_200_000, " (key_value: about 4.2 million rows)"),
        ("postgresql", -1, ""),
        ("mysql", 12, " (key_value: about 12 rows)"),
        ("sqlite", 12, ""),
    ],
)
def test_row_estimate(
    mocker: MockerFixture, dialect: str, estimate: int, suffix: str
) -> None:
    session = mocker.patch.object(checks.db, "session")
    session.get_bind.return_value.dialect.name = dialect
    session.execute.return_value.scalar.return_value = estimate

    assert checks._about_rows("key_value") == suffix  # noqa: SLF001
    if dialect == "sqlite":
        session.execute.assert_not_called()
    else:
        assert "COUNT" not in str(session.execute.call_args[0][0]).upper()


def test_row_estimate_error_is_unknown(mocker: MockerFixture) -> None:
    session = mocker.patch.object(checks.db, "session")
    session.get_bind.return_value.dialect.name = "postgresql"
    session.execute.side_effect = RuntimeError("permission denied")

    assert checks._about_rows("key_value") == ""  # noqa: SLF001
    session.begin_nested.assert_called_once()
    session.rollback.assert_not_called()


@pytest.mark.parametrize("enabled, status", [(True, INFO), (False, OK)])
def test_cache_keys_table(mocker: MockerFixture, enabled: bool, status: str) -> None:
    mocker.patch.dict(current_app.config, {"STORE_CACHE_KEYS_IN_METADATA_DB": enabled})
    about = mocker.patch.object(
        housekeeping, "_about_rows", return_value=" (cache_keys: about 3 million rows)"
    )

    (result,) = housekeeping.check_cache_keys_table()
    assert result.status == status
    if enabled:
        about.assert_called_once_with("cache_keys")
        assert result.message.endswith("(cache_keys: about 3 million rows).")
    else:
        about.assert_not_called()


# ---- runner ---------------------------------------------------------------


def _check(check_id: str, area: str = "Area", **kwargs: Any) -> checks.Check:
    return checks.Check(
        check_id,
        area,
        lambda: [checks.Result(OK, check_id, details=("chart 1: Sales",))],
        **kwargs,
    )


EXTRA = _check("extra", "Cache")


def _registry(mocker: MockerFixture, *registered: checks.Check) -> None:
    mocker.patch.object(checks, "CHECKS", {c.id: c for c in registered})


def test_run_checks(mocker: MockerFixture) -> None:
    def broken() -> list[checks.Result]:
        raise RuntimeError("redis://:pw@r/0 refused\nDETAIL: long driver text")

    _registry(mocker, checks.Check("broken", "Area", broken), _check("fine"))

    results = checks.run_checks()
    assert [(r.check, r.area, r.status) for r in results] == [
        ("broken", "Area", FAIL),
        ("fine", "Area", OK),
    ]
    assert results[0].message == "Check could not run: redis://***@r/0 refused"
    assert [r.check for r in checks.run_checks(("fine",))] == ["fine"]


def test_run_checks_failure_keeps_uncommitted_changes(
    mocker: MockerFixture, session: Session
) -> None:
    from superset import db
    from superset.models.core import Database

    Database.metadata.create_all(session.get_bind())

    def broken() -> list[checks.Result]:
        db.session.add(Database(database_name="check", sqlalchemy_uri="sqlite://"))
        db.session.flush()
        raise RuntimeError("boom")

    _registry(
        mocker, checks.Check("broken", "Area", broken, needs=frozenset({"metadata_db"}))
    )
    db.session.add(Database(database_name="caller", sqlalchemy_uri="sqlite://"))

    (result,) = checks.run_checks()
    # The failed check's row is rolled back; the caller's is not.
    assert result.status == FAIL
    assert [d.database_name for d in db.session.query(Database)] == ["caller"]


def test_estimate_rows_failure_keeps_uncommitted_changes(
    mocker: MockerFixture, session: Session
) -> None:
    from superset import db
    from superset.models.core import Database

    Database.metadata.create_all(session.get_bind())
    db.session.add(Database(database_name="caller", sqlalchemy_uri="sqlite://"))
    db.session.flush()
    # The Postgres query is not valid on SQLite, so it fails.
    mocker.patch.object(db.session.get_bind().dialect, "name", "postgresql")

    assert checks._estimate_rows("logs") is None  # noqa: SLF001
    assert db.session.query(Database).count() == 1


def test_run_checks_unknown_id(mocker: MockerFixture) -> None:
    _registry(mocker, _check("fine"))

    with pytest.raises(ValueError, match="Unknown check: nope."):
        checks.run_checks(["fine", "nope"])


def test_run_checks_write_needs_write(mocker: MockerFixture) -> None:
    _registry(mocker, _check("reads"), _check("writes", needs="write"))

    assert [r.check for r in checks.run_checks()] == ["reads"]
    assert [r.check for r in checks.run_checks(write=True)] == ["reads", "writes"]
    (skipped,) = checks.run_checks(["writes"])
    assert (skipped.status, skipped.message) == (
        INFO,
        "Skipped. Run with --write (CLI) or write=True to run this check.",
    )


def test_run_checks_allow_skips_other_needs(mocker: MockerFixture) -> None:
    _registry(
        mocker,
        _check("config"),
        _check("db", needs="metadata_db"),
        _check("redis", needs=frozenset({"config", "network"})),
    )

    assert [r.check for r in checks.run_checks(allow={"config"})] == ["config"]
    assert [r.check for r in checks.run_checks(allow={"config", "network"})] == [
        "config",
        "redis",
    ]
    (skipped,) = checks.run_checks(["redis"], allow={"config"})
    assert (skipped.status, skipped.message) == (
        INFO,
        "Skipped. Needs network, which is not allowed.",
    )
    # Without allow every check that does not write runs.
    assert len(checks.run_checks()) == 3


@pytest.mark.parametrize("verbose, details", [(False, ()), (True, ("chart 1: Sales",))])
def test_run_checks_keeps_details_when_verbose(
    mocker: MockerFixture, verbose: bool, details: tuple[str, ...]
) -> None:
    _registry(mocker, _check("fine"))

    (result,) = checks.run_checks(verbose=verbose)
    assert result.details == details


def test_run_checks_keeps_action(mocker: MockerFixture) -> None:
    from dataclasses import asdict

    action = {
        "object_type": "chart",
        "object_id": 12,
        "field": "cache_timeout",
        "value": 3600,
    }
    _registry(
        mocker,
        checks.Check("act", "Area", lambda: [checks.Result(WARN, "m", action=action)]),
        checks.Check("plain", "Area", lambda: [checks.Result(OK, "m")]),
    )

    with_action, plain = checks.run_checks()
    assert asdict(with_action)["action"] == action
    assert asdict(plain)["action"] is None


def test_details_are_redacted() -> None:
    result = checks.Result(INFO, "m", details=("db redis://:pw@r/0",))

    assert result.details == ("db redis://***@r/0",)


def test_run_checks_caps_details_once(mocker: MockerFixture) -> None:
    """replace() re-runs __post_init__; a second cut would read "and 1 more"."""
    details = tuple(f"chart {i}" for i in range(checks.MAX_DETAILS + 7))
    many = checks.Check(
        "many", "Area", lambda: [checks.Result(INFO, "m", details=details)]
    )
    few = checks.Check(
        "few", "Area", lambda: [checks.Result(INFO, "m", details=details[:3])]
    )
    _registry(mocker, many, few)

    many_result, few_result = checks.run_checks(verbose=True)
    assert many_result.details == (*details[: checks.MAX_DETAILS], "and 7 more")
    assert few_result.details == details[:3]
    assert checks.run_checks(verbose=False)[0].details == ()


def test_extra_check_that_registers_on_import(mocker: MockerFixture) -> None:
    """A module that calls register_check() on import is not a repeat."""
    _registry(mocker)
    late = _check("late")
    mocker.patch.dict(current_app.config, {"DOCTOR_EXTRA_CHECKS": ["some.module.late"]})

    def import_and_register(path: str) -> checks.Check:
        return checks.register_check(late)

    mocker.patch.object(checks, "import_string", side_effect=import_and_register)

    assert [c.id for c in checks.get_checks()] == ["late"]


def test_results_hold_plain_strings_for_lazy_text() -> None:
    from flask_babel import lazy_gettext

    result = checks.Result(INFO, lazy_gettext("m"), lazy_gettext("f"))

    assert (type(result.message), type(result.fix)) == (str, str)


def test_check_rejects_unknown_needs() -> None:
    with pytest.raises(ValueError, match="unknown needs"):
        _check("typo", needs={"config", "writes"})


def test_check_needs_is_a_frozenset() -> None:
    assert _check("a").needs == frozenset({"config"})
    assert _check("b", needs="write").needs == frozenset({"write"})
    assert _check("c", needs=["network", "write"]).needs == {"network", "write"}


def test_run_checks_accepts_a_single_id(mocker: MockerFixture) -> None:
    _registry(mocker, _check("fine"), _check("other"))

    assert [r.check for r in checks.run_checks("fine")] == ["fine"]


def test_run_checks_uses_the_checks_it_is_given(mocker: MockerFixture) -> None:
    get = mocker.patch.object(checks, "get_checks")

    assert [r.check for r in checks.run_checks(checks=[_check("given")])] == ["given"]
    get.assert_not_called()


def test_result_text_has_no_control_characters() -> None:
    result = checks.Result(INFO, "a\nb\x1b[31m", "c\td", ("chart 1: x\ry",))

    assert (result.message, result.fix, result.details) == (
        "a b [31m",
        "c d",
        ("chart 1: x y",),
    )


def test_register_check(mocker: MockerFixture) -> None:
    _registry(mocker)

    assert checks.register_check(EXTRA) is EXTRA
    assert checks.CHECKS == {"extra": EXTRA}
    with pytest.raises(ValueError, match="already registered"):
        checks.register_check(EXTRA)


def test_extra_check_that_is_also_registered_is_not_a_repeat(
    mocker: MockerFixture,
) -> None:
    """get_checks() runs again for every run_checks() call."""
    _registry(mocker, EXTRA)
    mocker.patch.dict(current_app.config, {"DOCTOR_EXTRA_CHECKS": [EXTRA]})

    assert [c.id for c in checks.get_checks()] == ["extra"]
    assert [c.id for c in checks.get_checks()] == ["extra"]
    assert [r.check for r in checks.run_checks()] == ["extra"]


@pytest.mark.parametrize("extra", [EXTRA, "tests.unit_tests.doctor.checks_test.EXTRA"])
def test_extra_checks_from_config(mocker: MockerFixture, extra: Any) -> None:
    """Extra checks join their area's group, after the registered checks."""
    _registry(mocker, _check("backends", "Cache"), _check("async", "Async"))
    mocker.patch.dict(current_app.config, {"DOCTOR_EXTRA_CHECKS": [extra]})

    assert [c.id for c in checks.get_checks()] == ["backends", "extra", "async"]
    assert [r.check for r in checks.run_checks(["extra"])] == ["extra"]


@pytest.mark.parametrize(
    "extra, error",
    [
        (_check("extra", "Cache"), "repeats the check id 'extra'"),
        ("tests.unit_tests.doctor.checks_test._check", "is not a Check"),
    ],
)
def test_bad_extra_checks(mocker: MockerFixture, extra: Any, error: str) -> None:
    _registry(mocker, EXTRA)
    mocker.patch.dict(current_app.config, {"DOCTOR_EXTRA_CHECKS": [extra]})

    with pytest.raises((TypeError, ValueError), match=error):
        checks.get_checks()


def test_builtin_checks_are_registered() -> None:
    assert list(checks.CHECKS) == [
        "cache-backends",
        "cache-write",
        "shared-keyspace",
        "redis-memory",
        "cache-timeouts",
        "auto-refresh",
        "async-queries",
        "prune-key-value",
        "cache-keys-table",
    ]
