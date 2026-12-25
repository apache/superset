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
"""Check of GLOBAL_ASYNC_QUERIES against the data cache backend."""

from __future__ import annotations

from flask_babel import gettext as _, lazy_gettext as _l
from flask_caching.backends import FileSystemCache, NullCache, SimpleCache

from superset import is_feature_enabled
from superset.doctor.checks import (
    _cache_backend,
    Check,
    INFO,
    OK,
    register_check,
    Result,
    WARN,
)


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
