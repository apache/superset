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
"""Checks of the cache backends: which class each cache uses, and a write test."""

from __future__ import annotations

import uuid
from typing import Any

from flask_babel import gettext as _, lazy_gettext as _l
from flask_caching.backends import NullCache, SimpleCache

from superset.doctor.checks import (
    _cache_backend,
    CACHE_CONFIGS,
    Check,
    FAIL,
    INFO,
    OK,
    register_check,
    Result,
    WARN,
)

# Caches Superset needs to work, and what breaks without a usable backend.
REQUIRED_CACHES: dict[str, Any] = {
    "FILTER_STATE_CACHE_CONFIG": _l("Dashboard filter state is not kept"),
    "EXPLORE_FORM_DATA_CACHE_CONFIG": _l("Explore form data is not kept"),
    "CHART_QUERY_CANCEL_CACHE_CONFIG": _l("Explore's Stop button does nothing"),
    "EXTENSIONS_EPHEMERAL_STORAGE": _l("Extension state is not kept"),
}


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
        elif isinstance(backend, SimpleCache):
            # A result cached by one web server process is a miss in the others,
            # which matters most for chart data.
            results.append(
                Result(
                    WARN if name == "DATA_CACHE_CONFIG" else INFO,
                    _(
                        "%(name)s uses SimpleCache, a per-process cache: each "
                        "worker has its own copy, so cache hits are split across "
                        "workers.",
                        name=name,
                    ),
                    _("Use a shared backend such as RedisCache."),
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
