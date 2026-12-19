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

# Opt-in parallel run: PYTEST_XDIST_WORKERS=4 runs 4 pytest-xdist workers,
# each with its own SQLite metadata/examples DB, cache key prefix and Celery
# queue (see tests/integration_tests/superset_test_config.py).
XDIST_ARGS=()
if [ -n "${PYTEST_XDIST_WORKERS:-}" ]; then
  # Only SQLite files are copied per worker; xdist workers sharing a MySQL or
  # PostgreSQL metadata or examples DB would race, so refuse those up front,
  # before anything is migrated.
  for uri in "${SUPERSET__SQLALCHEMY_DATABASE_URI:-sqlite://}" \
    "${SUPERSET__SQLALCHEMY_EXAMPLES_URI:-sqlite://}"; do
    case "$uri" in
      sqlite:*) ;;
      *)
        echo "PYTEST_XDIST_WORKERS needs SQLite metadata and examples DBs; unset it for other backends." >&2
        exit 1
        ;;
    esac
  done
  XDIST_ARGS=(-n "$PYTEST_XDIST_WORKERS" --dist "${PYTEST_XDIST_DIST:-loadfile}")
  # The test config only does its per-worker setup when this is set, so that
  # a plain `pytest -n` run (the unit suite, say) is left alone.
  export SUPERSET_XDIST_INTEGRATION=1
fi

superset db upgrade
superset init
superset load-test-users

echo "Running tests"

pytest --durations-min=2 --cov-report= --cov=superset "${XDIST_ARGS[@]}" ./tests/integration_tests "$@"
