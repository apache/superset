#!/usr/bin/env bash
#
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
#
HYPHEN_SYMBOL='-'

# Kubernetes injects SERVICE_PORT-style variables for every Service in the
# namespace, so a Service named "superset" sets SUPERSET_PORT to something like
# "tcp://10.0.0.1:8088". That is not a port gunicorn can bind, so fall back to
# the default instead of failing with "tcp is not a valid port number".
if [[ -n "${SUPERSET_PORT}" && ! "${SUPERSET_PORT}" =~ ^[0-9]+$ ]]; then
    echo "Ignoring non-numeric SUPERSET_PORT='${SUPERSET_PORT}' (likely a Kubernetes service link), using 8088" >&2
    SUPERSET_PORT=8088
fi

STATSD_ARGS=()
STATSD_HOST="${SERVER_STATSD_HOST//[[:space:]]/}"
if [ -n "${STATSD_HOST}" ]; then
    STATSD_PORT="${SERVER_STATSD_PORT//[[:space:]]/}"
    STATSD_PORT="${STATSD_PORT:-8125}"
    STATSD_ARGS=(--statsd-host "${STATSD_HOST}:${STATSD_PORT}" --statsd-prefix "${SERVER_STATSD_PREFIX:-superset}")
fi

# Prefer shared memory when writable, otherwise let Gunicorn choose its temp directory.
WORKER_TMP_ARGS=()
if [ -n "${GUNICORN_WORKER_TMP_DIR:-}" ]; then
    WORKER_TMP_ARGS=(--worker-tmp-dir "${GUNICORN_WORKER_TMP_DIR}")
elif [ -d /dev/shm ] && [ -w /dev/shm ]; then
    WORKER_TMP_ARGS=(--worker-tmp-dir /dev/shm)
fi

# Guest tokens with many RLS rules can exceed 8 KB. Since gunicorn 25.2, a field size of 0
# means the 8190-byte default instead of unlimited, so the limit is set explicitly.
exec gunicorn \
    --bind "${SUPERSET_BIND_ADDRESS:-0.0.0.0}:${SUPERSET_PORT:-8088}" \
    --access-logfile "${ACCESS_LOG_FILE:-$HYPHEN_SYMBOL}" \
    --error-logfile "${ERROR_LOG_FILE:-$HYPHEN_SYMBOL}" \
    --workers ${SERVER_WORKER_AMOUNT:-1} \
    --worker-class ${SERVER_WORKER_CLASS:-gthread} \
    "${WORKER_TMP_ARGS[@]}" \
    --threads ${SERVER_THREADS_AMOUNT:-20} \
    --log-level "${GUNICORN_LOGLEVEL:-info}" \
    --timeout ${GUNICORN_TIMEOUT:-60} \
    --keep-alive ${GUNICORN_KEEPALIVE:-2} \
    --max-requests ${WORKER_MAX_REQUESTS:-0} \
    --max-requests-jitter ${WORKER_MAX_REQUESTS_JITTER:-0} \
    --limit-request-line ${SERVER_LIMIT_REQUEST_LINE:-0} \
    --limit-request-field_size ${SERVER_LIMIT_REQUEST_FIELD_SIZE:-65536} \
    "${STATSD_ARGS[@]}" \
    "${FLASK_APP}"
