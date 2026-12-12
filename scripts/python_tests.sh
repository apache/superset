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

# SUPERSET_TEST_XDIST_WORKERS=N runs the suite on N pytest-xdist workers, each
# with its own metadata database cloned from a template (PostgreSQL only; see
# scripts/integration_test_databases.py and
# tests/integration_tests/xdist_isolation.py). Tests that can't run in
# parallel yet are marked `serial` and run afterwards in a second, plain pass
# against the base database.
XDIST_WORKERS=${SUPERSET_TEST_XDIST_WORKERS:-}
if [[ -n "$XDIST_WORKERS" ]]; then
  python scripts/integration_test_databases.py "$XDIST_WORKERS" &
  WORKER_DATABASES=$!
fi

superset db upgrade
superset init
superset load-test-users

if [[ -z "$XDIST_WORKERS" ]]; then
  echo "Running tests"
  pytest --durations-min=2 --cov-report= --cov=superset ./tests/integration_tests "$@"
  exit
fi

wait "$WORKER_DATABASES"

# `-m` replaces the `-m "not testcontainers"` in pytest.ini's addopts, so both
# passes repeat it.
echo "Running tests on $XDIST_WORKERS workers"
set +e
pytest -n "$XDIST_WORKERS" --dist loadfile \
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
