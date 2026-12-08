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

from pathlib import Path
from typing import Any
from unittest.mock import PropertyMock

import pytest
from flask import current_app, Flask
from flask_caching import Cache
from flask_caching.backends import FileSystemCache, NullCache, SimpleCache
from pytest_mock import MockerFixture

from superset.doctor import checks
from superset.doctor.checks import FAIL, INFO, OK, WARN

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
    mocker.patch.object(
        checks, "_cache_backend", side_effect=lambda name: backends.get(name, null)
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
    results = {r.message.split()[0]: r for r in checks.check_cache_backends()}

    assert results["DATA_CACHE_CONFIG"].status == WARN
    assert results["CACHE_CONFIG"].status == INFO
    for name in METASTORE_CACHES:
        assert results[name].message == f"{name} uses SupersetMetastoreCache."


def test_cache_backends_reports_backend_class(mocker: MockerFixture) -> None:
    _backends(mocker, DATA_CACHE_CONFIG=_redis(), CACHE_CONFIG=SimpleCache())

    ok = [r.message for r in checks.check_cache_backends() if r.status == OK]
    assert "DATA_CACHE_CONFIG uses RedisCache." in ok
    assert "CACHE_CONFIG uses SimpleCache." in ok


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

    (result,) = [r for r in checks.check_cache_backends() if r.message.startswith(name)]
    assert (result.status, result.message) == (status, message)


# ---- shared keyspace ------------------------------------------------------


class Celery:
    broker_url = "redis://user:pw@r:6379/0"
    result_backend = "redis://user:pw@r:6379/0"


def test_shared_keyspace_empty_prefix_on_celery_db(mocker: MockerFixture) -> None:
    _celery(mocker, Celery)
    _backends(
        mocker, DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r", CACHE_KEY_PREFIX="")
    )

    (result,) = checks.check_shared_keyspace()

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

    (result,) = checks.check_shared_keyspace()
    assert result.status == status
    if status == WARN:
        assert result.message.startswith("RESULTS_BACKEND has an empty key prefix")


def test_shared_keyspace_default_prefix_is_ok(mocker: MockerFixture) -> None:
    """Without CACHE_KEY_PREFIX flask-caching uses "flask_cache_", not ""."""
    _celery(mocker, Celery)
    _backends(mocker, DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r"))

    assert _statuses(checks.check_shared_keyspace()) == [OK]


def test_shared_keyspace_same_prefix_is_ok(mocker: MockerFixture) -> None:
    """Superset's docker and helm configs share "superset_" across caches."""
    _celery(mocker, None)
    _backends(
        mocker,
        CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r", CACHE_KEY_PREFIX="superset_"),
        DATA_CACHE_CONFIG=_redis(CACHE_REDIS_HOST="r", CACHE_KEY_PREFIX="superset_"),
    )

    assert _statuses(checks.check_shared_keyspace()) == [OK]


def test_shared_keyspace_other_db_is_ok(mocker: MockerFixture) -> None:
    _celery(mocker, Celery)
    _backends(
        mocker,
        # The URL's db wins over CACHE_REDIS_DB, as in flask-caching.
        DATA_CACHE_CONFIG=_redis(
            CACHE_REDIS_URL="redis://r/1", CACHE_REDIS_DB=0, CACHE_KEY_PREFIX=""
        ),
    )

    assert _statuses(checks.check_shared_keyspace()) == [OK]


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

    (result,) = checks.check_shared_keyspace()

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

    assert _statuses(checks.check_shared_keyspace()) == [OK]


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

    assert _statuses(checks.check_shared_keyspace()) == [OK]
    coordination.assert_not_called()


def test_shared_keyspace_malformed_url_is_info(mocker: MockerFixture) -> None:
    _celery(mocker, {"broker_url": "redis://:pw@r:notaport/0"})
    _backends(mocker)

    results = checks.run_checks(("shared-keyspace",))

    assert _statuses(results) == [INFO]
    assert results[0].message == (
        "Could not parse Celery broker_url redis://***@r:notaport/0."
    )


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
    mocker.patch.object(checks, "is_feature_enabled", return_value=enabled)

    assert _statuses(checks.check_async_queries()) == [status]


# ---- runner ---------------------------------------------------------------


def test_run_checks(mocker: MockerFixture) -> None:
    def broken() -> list[checks.Result]:
        raise RuntimeError("redis://:pw@r/0 refused\nDETAIL: long driver text")

    mocker.patch.object(
        checks,
        "CHECKS",
        [
            checks.Check("broken", "Area", broken),
            checks.Check("fine", "Area", lambda: [checks.Result(OK, "fine")]),
        ],
    )

    results = checks.run_checks()
    assert [(r.check, r.area, r.status) for r in results] == [
        ("broken", "Area", FAIL),
        ("fine", "Area", OK),
    ]
    assert results[0].message == "Check could not run: redis://***@r/0 refused"
    assert [r.check for r in checks.run_checks(("fine",))] == ["fine"]
