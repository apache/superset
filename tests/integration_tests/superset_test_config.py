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
# type: ignore
import contextlib
import logging
import math
from copy import copy
from datetime import timedelta

from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from superset.config import *  # noqa: F403
from superset.config import DATA_DIR
from tests.integration_tests.superset_test_custom_template_processors import (
    CustomPrestoTemplateProcessor,
)

logging.getLogger("flask_appbuilder.baseviews").setLevel(logging.WARNING)
logging.getLogger("flask_appbuilder.base").setLevel(logging.WARNING)
logging.getLogger("flask_appbuilder.api").setLevel(logging.WARNING)
logging.getLogger("flask_appbuilder.security.sqla.manager").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.engine.Engine").setLevel(logging.WARNING)

SECRET_KEY = "dummy_secret_key_for_test_to_silence_warnings"  # noqa: S105
AUTH_USER_REGISTRATION_ROLE = "alpha"
SQLALCHEMY_DATABASE_URI = "sqlite:///" + os.path.join(  # noqa: F405
    DATA_DIR,
    "unittests.integration_tests.db",  # noqa: F405
)
SILENCE_FAB = False
# Allowing SQLALCHEMY_DATABASE_URI and SQLALCHEMY_EXAMPLES_URI to be defined as an env vars for  # noqa: E501
# continuous integration
if "SUPERSET__SQLALCHEMY_DATABASE_URI" in os.environ:  # noqa: F405
    SQLALCHEMY_DATABASE_URI = os.environ["SUPERSET__SQLALCHEMY_DATABASE_URI"]  # noqa: F405

SQLALCHEMY_EXAMPLES_URI = SQLALCHEMY_DATABASE_URI
if "SUPERSET__SQLALCHEMY_EXAMPLES_URI" in os.environ:  # noqa: F405
    SQLALCHEMY_EXAMPLES_URI = os.environ["SUPERSET__SQLALCHEMY_EXAMPLES_URI"]  # noqa: F405

# pytest-xdist: give each worker (gw0, gw1, ...) its own SQLite metadata and
# examples DB. The controller prepares the base metadata DB once
# (`superset db upgrade` / `init` / `load-test-users`); each worker starts
# from a copy of it. The examples DB starts empty per worker, as it does in
# a single-process run. A Celery worker spawned for an xdist worker inherits
# PYTEST_XDIST_WORKER, SUPERSET_XDIST_INTEGRATION and SUPERSET_XDIST_DB_READY,
# so it resolves the same
# files without copying again.
#
# tests/conftest.py loads this config for every run under tests/, the unit
# suite included, so PYTEST_XDIST_WORKER alone is not enough: a plain
# `pytest -n` run has no prepared base DB to copy and may point at any
# backend. scripts/python_tests.sh exports SUPERSET_XDIST_INTEGRATION=1 when
# PYTEST_XDIST_WORKERS is set, and only then does the per-worker setup apply.
XDIST_WORKER = (
    os.environ.get("PYTEST_XDIST_WORKER", "")  # noqa: F405
    if os.environ.get("SUPERSET_XDIST_INTEGRATION") == "1"  # noqa: F405
    else ""
)


def _is_sqlite_file(uri: str) -> bool:
    url = make_url(uri)
    return (
        url.get_backend_name() == "sqlite"
        and bool(url.database)
        and url.database != ":memory:"
    )


def _xdist_sqlite_uri(uri: str, worker: str) -> str:
    url = make_url(uri)
    root, ext = os.path.splitext(url.database)  # noqa: F405
    return url.set(database=f"{root}_{worker}{ext}").render_as_string(
        hide_password=False
    )


def xdist_worker_uris(
    metadata_uri: str, examples_uri: str, worker: str
) -> tuple[str, str]:
    """
    Return the metadata and examples URIs for one xdist worker.

    Only file-based SQLite DBs can be copied per worker. Workers sharing a
    MySQL or PostgreSQL DB would race over the same rows, and a shared
    examples DB lets one worker drop tables (``birth_names`` at fixture
    teardown, for instance) another worker is still reading, so both URIs
    must be SQLite files.

    The paths must also be absolute. A relative SQLite path means different
    files to different code: Flask-SQLAlchemy resolves it under the app's
    instance folder, while the migrations and the examples engine resolve it
    against the CWD, so the copy would not be the DB the workers open.
    """
    for name, uri in (("metadata", metadata_uri), ("examples", examples_uri)):
        if not _is_sqlite_file(uri):
            raise RuntimeError(
                f"pytest-xdist integration runs need file-based SQLite {name} "
                f"DB; got {make_url(uri).get_backend_name()!r}. Run without -n "
                "for other backends."
            )
        if not os.path.isabs(make_url(uri).database):  # noqa: F405
            raise RuntimeError(
                f"pytest-xdist integration runs need an absolute path for the "
                f"SQLite {name} DB; got {make_url(uri).database!r}."
            )
    return (
        _xdist_sqlite_uri(metadata_uri, worker),
        _xdist_sqlite_uri(examples_uri, worker),
    )


if XDIST_WORKER:
    _base_db = make_url(SQLALCHEMY_DATABASE_URI).database
    SQLALCHEMY_DATABASE_URI, SQLALCHEMY_EXAMPLES_URI = xdist_worker_uris(
        SQLALCHEMY_DATABASE_URI, SQLALCHEMY_EXAMPLES_URI, XDIST_WORKER
    )
    if not os.environ.get("SUPERSET_XDIST_DB_READY"):  # noqa: F405
        import shutil

        _worker_db = make_url(SQLALCHEMY_DATABASE_URI).database
        shutil.copyfile(_base_db, _worker_db)
        _examples_db = make_url(SQLALCHEMY_EXAMPLES_URI).database
        if _examples_db != _worker_db:
            with contextlib.suppress(FileNotFoundError):
                os.remove(_examples_db)  # noqa: F405
        os.environ["SUPERSET_XDIST_DB_READY"] = "1"  # noqa: F405

if "UPLOAD_FOLDER" in os.environ:  # noqa: F405
    UPLOAD_FOLDER = os.environ["UPLOAD_FOLDER"]  # noqa: F405

if make_url(SQLALCHEMY_DATABASE_URI).get_backend_name() == "sqlite":
    logger.warning(  # noqa: F405
        "SQLite Database support for metadata databases will be "
        "removed in a future version of Superset."
    )
    # SQLAlchemy 2.0 changed the default poolclass for file-based SQLite
    # engines from NullPool to QueuePool (SQLAlchemy 1.4 always created a
    # fresh low-level connection per checkout for sqlite files, so a pooled
    # connection was never handed to a thread other than the one that opened
    # it). QueuePool reuses connections across checkouts, including checkouts
    # from background threads (e.g. the GTF task framework's deferred-flush
    # timer in superset/tasks/context.py). Combined with our
    # `?check_same_thread=true` test URIs, a connection opened on the main
    # thread can now be handed to a timer thread, which pysqlite rejects with
    # "SQLite objects created in a thread can only be used in that same
    # thread." Pin poolclass back to NullPool to restore the 1.4 behavior for
    # the test suite specifically; Superset's non-test default config uses
    # `check_same_thread=false`, which is unaffected by this pool reuse.
    SQLALCHEMY_ENGINE_OPTIONS = {  # noqa: F405
        **SQLALCHEMY_ENGINE_OPTIONS,  # noqa: F405
        "poolclass": NullPool,  # noqa: F405
    }

# Speeding up the tests.integration_tests.
PRESTO_POLL_INTERVAL = 0.1
HIVE_POLL_INTERVAL = 0.1

SQL_MAX_ROW = 50000
SQLLAB_CTAS_NO_LIMIT = True  # SQL_MAX_ROW will not take effect for the CTA queries
FEATURE_FLAGS = {
    **FEATURE_FLAGS,  # noqa: F405
    "foo": "bar",
    "ENABLE_TEMPLATE_PROCESSING": True,
    "ALERT_REPORTS": True,
    "DRILL_TO_DETAIL": True,
    "DRILL_BY": True,
    "GLOBAL_TASK_FRAMEWORK": True,
    # Version-history UI ships dark; e2e coverage needs the panel reachable
    # (capture itself is enabled via ENABLE_VERSIONING_CAPTURE below).
    "VERSION_HISTORY": True,
}

WEBDRIVER_BASEURL = "http://0.0.0.0:8081/"


def GET_FEATURE_FLAGS_FUNC(ff):  # noqa: N802
    ff_copy = copy(ff)
    ff_copy["super"] = "set"
    return ff_copy


TESTING = True
TALISMAN_ENABLED = False
WTF_CSRF_ENABLED = False

# Production ships entity-version capture OFF (see ``config.py``); the test
# suite turns it ON so the capture pipeline (Continuum shadow rows + baseline
# + ``version_changes``) is actually exercised. The dark/kill-switch contract
# is proven separately by
# ``tests/integration_tests/versioning/capture_disabled_tests.py``, which
# detaches the listeners within the test.
ENABLE_VERSIONING_CAPTURE = True

FAB_ROLES = {"TestRole": [["Security", "menu_access"], ["List Users", "menu_access"]]}

PUBLIC_ROLE_LIKE = "Gamma"
AUTH_ROLE_PUBLIC = "Public"
REDIS_HOST = os.environ.get("REDIS_HOST", "localhost")  # noqa: F405
REDIS_PORT = os.environ.get("REDIS_PORT", "6379")  # noqa: F405
REDIS_CELERY_DB = os.environ.get("REDIS_CELERY_DB", 2)  # noqa: F405
REDIS_RESULTS_DB = os.environ.get("REDIS_RESULTS_DB", 3)  # noqa: F405
REDIS_CACHE_DB = os.environ.get("REDIS_CACHE_DB", 4)  # noqa: F405

RATELIMIT_ENABLED = False


CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": int(timedelta(minutes=1).total_seconds()),
    "CACHE_KEY_PREFIX": f"superset_cache_{XDIST_WORKER}_"
    if XDIST_WORKER
    else "superset_cache",
    "CACHE_REDIS_URL": f"redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_CACHE_DB}",
}

DATA_CACHE_CONFIG = {
    **CACHE_CONFIG,
    "CACHE_DEFAULT_TIMEOUT": int(timedelta(seconds=30).total_seconds()),
    "CACHE_KEY_PREFIX": f"superset_data_cache_{XDIST_WORKER}_"
    if XDIST_WORKER
    else "superset_data_cache",
}

FILTER_STATE_CACHE_CONFIG = {
    "CACHE_TYPE": "SimpleCache",
    "CACHE_THRESHOLD": math.inf,
    "CACHE_DEFAULT_TIMEOUT": int(timedelta(minutes=10).total_seconds()),
}

EXPLORE_FORM_DATA_CACHE_CONFIG = {
    "CACHE_TYPE": "SimpleCache",
    "CACHE_THRESHOLD": math.inf,
    "CACHE_DEFAULT_TIMEOUT": int(timedelta(minutes=10).total_seconds()),
}


ALERT_REPORTS_WORKING_TIME_OUT_KILL = True

ALERT_REPORTS_QUERY_EXECUTION_MAX_TRIES = 3

FAB_ADD_SECURITY_API = True

# Swagger UI / OpenAPI spec is opt-in in the base config; enable it for tests
# that exercise the /api/v1/_openapi spec endpoint.
FAB_API_SWAGGER_UI = True


class CeleryConfig:
    broker_url = f"redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_CELERY_DB}"
    imports = ("superset.sql_lab",)
    result_backend = f"redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_RESULTS_DB}"
    concurrency = 1
    # Under xdist each worker gets its own queue, consumed by a Celery worker
    # bound to that xdist worker's metadata DB (see conftest.py).
    task_default_queue = f"celery_{XDIST_WORKER}" if XDIST_WORKER else "celery"


CELERY_CONFIG = CeleryConfig

CUSTOM_TEMPLATE_PROCESSORS = {
    CustomPrestoTemplateProcessor.engine: CustomPrestoTemplateProcessor
}

PRESERVE_CONTEXT_ON_EXCEPTION = False

# Dashboard API: Return only custom tags (performance optimization)
DASHBOARD_LIST_CUSTOM_TAGS_ONLY = True

print("Loaded TEST config for INTEGRATION tests")
