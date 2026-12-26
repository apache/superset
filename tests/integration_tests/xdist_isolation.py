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
"""Per-worker isolation for running the integration tests under pytest-xdist.

Load it explicitly, ahead of the conftest files, with
``-p tests.integration_tests.xdist_isolation`` (``scripts/python_tests.sh``
does this when ``PYTEST_XDIST_WORKERS`` is set on PostgreSQL). pytest imports ``-p``
plugins before it loads any conftest, and xdist sets ``PYTEST_XDIST_WORKER``
before that, so the environment is rewritten here before
``tests/integration_tests/test_app.py`` builds the app from it.

Each worker gets:

- its own metadata database (and examples database, when one is configured
  separately), named ``<database>_<worker>``, e.g. ``superset_gw0``.
  ``scripts/integration_test_databases.py`` creates them from an
  initialized template before the tests start;
- its own Redis cache database, so ``cache.clear()`` in one worker doesn't
  wipe another's entries.

Celery: the ``xdist_celery_worker`` fixture in
``tests/integration_tests/conftest.py`` starts a Celery worker per xdist
worker on its own queue. It inherits the environment rewritten here, so it
reads and writes the same per-worker database. The Celery worker CI starts
serves the serial pass, against the base database.

Outside an xdist worker (a plain ``pytest`` run, or the serial pass) this
module changes nothing.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping

from sqlalchemy.engine import make_url

DATABASE_URI_VARIABLES = (
    "SUPERSET__SQLALCHEMY_DATABASE_URI",
    "SUPERSET__SQLALCHEMY_EXAMPLES_URI",
)
# Redis has 16 numbered databases by default. superset_test_config.py uses 2
# (Celery broker), 3 (Celery results) and 4 (cache), so worker caches start
# above those.
FIRST_WORKER_CACHE_DB = 5
REDIS_DATABASE_COUNT = 16


def worker_database_name(database: str, worker: str) -> str:
    return f"{database}_{worker}"


def isolate_worker(environ: MutableMapping[str, str]) -> None:
    """Points this xdist worker at its own databases. No-op outside a worker."""
    worker = environ.get("PYTEST_XDIST_WORKER")
    if not worker:
        return

    for variable in DATABASE_URI_VARIABLES:
        if uri := environ.get(variable):
            url = make_url(uri)
            if url.get_backend_name() != "postgresql":
                raise RuntimeError(
                    f"{variable} uses {url.get_backend_name()}; per-worker "
                    "databases are only set up for PostgreSQL."
                )
            environ[variable] = url.set(
                database=worker_database_name(url.database or "", worker)
            ).render_as_string(hide_password=False)

    cache_db = FIRST_WORKER_CACHE_DB + int(worker.removeprefix("gw"))
    if cache_db >= REDIS_DATABASE_COUNT:
        raise RuntimeError(
            f"Worker {worker} would need Redis database {cache_db}; run fewer "
            "xdist workers."
        )
    environ["REDIS_CACHE_DB"] = str(cache_db)
    # Tells superset_test_config.py the databases are already per worker, so
    # it skips its SQLite-only copy step.
    environ["SUPERSET_XDIST_DATABASES_ISOLATED"] = "1"


isolate_worker(os.environ)
