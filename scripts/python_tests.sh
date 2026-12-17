#!/usr/bin/env bash

#
# Licensed to the Apache Software Foundation (ASF) under one or more
# contributor license agreements.  See the NOTICE file distributed with
# this work for additional information regarding copyright ownership.
# The ASF licenses this file to You under the Apache License, Version 2.0
# (the "License"); you may not use this file except in compliance with
# the License.  You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
set -e

# Temporary fix, probably related with https://bugs.launchpad.net/ubuntu/+source/opencv/+bug/1890170
# MySQL was failing with:
# from . import _mysql
# ImportError: /lib/x86_64-linux-gnu/libstdc++.so.6: cannot allocate memory in static TLS block
export LD_PRELOAD=/lib/x86_64-linux-gnu/libstdc++.so.6
export SUPERSET_CONFIG=${SUPERSET_CONFIG:-tests.integration_tests.superset_test_config}
export SUPERSET_TESTENV=true
echo "Superset config module: $SUPERSET_CONFIG"

# Opt-in parallel run: PYTEST_XDIST_WORKERS=N runs the suite on N pytest-xdist
# workers, each with its own metadata and examples DB, cache and Celery
# worker/queue (tests/integration_tests/superset_test_config.py and the
# xdist_celery_worker fixture in tests/integration_tests/conftest.py).
# - SQLite: each worker copies the base DB this script initializes below.
# - PostgreSQL: scripts/integration_test_databases.py clones one database per
#   worker from an initialized template, and the
#   tests.integration_tests.xdist_isolation plugin points each worker at its
#   own. Tests marked `serial` (SERIAL_TEST_FILES in
#   tests/integration_tests/conftest.py) then run in a second, plain pass.
# Other backends run serially; leave PYTEST_XDIST_WORKERS unset for them.
XDIST_WORKERS=${PYTEST_XDIST_WORKERS:-}
XDIST_BACKEND=
if [[ -n "$XDIST_WORKERS" ]]; then
  case "${SUPERSET__SQLALCHEMY_DATABASE_URI:-sqlite://}" in
    sqlite:*) XDIST_BACKEND=sqlite ;;
    postgresql*) XDIST_BACKEND=postgresql ;;
    *)
      echo "PYTEST_XDIST_WORKERS needs a SQLite or PostgreSQL metadata DB; unset it for other backends." >&2
      exit 1
      ;;
  esac
  # The examples DB must be isolated per worker too: on SQLite a file of its
  # own, on PostgreSQL the same server (it gets cloned per worker as well).
  case "${SUPERSET__SQLALCHEMY_EXAMPLES_URI:-$XDIST_BACKEND:}" in
    "$XDIST_BACKEND"*) ;;
    *)
      echo "PYTEST_XDIST_WORKERS needs the examples DB on the same backend as the metadata DB ($XDIST_BACKEND)." >&2
      exit 1
      ;;
  esac
fi

if [[ "$XDIST_BACKEND" == postgresql ]]; then
  python scripts/integration_test_databases.py "$XDIST_WORKERS" &
  WORKER_DATABASES=$!
fi

superset db upgrade
superset init
superset load-test-users

if [[ -z "$XDIST_BACKEND" ]]; then
  echo "Running tests"
  pytest --durations-min=2 --cov-report= --cov=superset ./tests/integration_tests "$@"
  exit
fi

if [[ "$XDIST_BACKEND" == sqlite ]]; then
  echo "Running tests on $XDIST_WORKERS workers"
  pytest -n "$XDIST_WORKERS" --dist "${PYTEST_XDIST_DIST:-loadfile}" \
    --durations-min=2 --cov-report= --cov=superset ./tests/integration_tests "$@"
  exit
fi

wait "$WORKER_DATABASES"

# `-m` replaces the `-m "not testcontainers"` in pytest.ini's addopts, so both
# passes repeat it.
echo "Running tests on $XDIST_WORKERS workers"
set +e
pytest -n "$XDIST_WORKERS" --dist "${PYTEST_XDIST_DIST:-loadfile}" \
  -p tests.integration_tests.xdist_isolation \
  -m "not testcontainers and not serial" \
  --durations-min=2 --cov-report= --cov=superset ./tests/integration_tests "$@"
PARALLEL=$?

echo "Running the serial tests"
pytest -m "serial and not testcontainers" \
  --durations-min=2 --cov-report= --cov=superset --cov-append \
  ./tests/integration_tests "$@"
SERIAL=$?
set -e

# Exit code 5 means the pass collected no tests.
[[ $SERIAL -eq 5 ]] && SERIAL=0
if [[ $PARALLEL -ne 0 || $SERIAL -ne 0 ]]; then
  echo "Parallel pass exited $PARALLEL, serial pass exited $SERIAL"
  exit 1
fi
