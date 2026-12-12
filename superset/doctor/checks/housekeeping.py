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
"""Checks of metadata tables that grow unless something prunes them."""

from __future__ import annotations

from flask import current_app
from flask_babel import gettext as _, lazy_gettext as _l

from superset.doctor.checks import (
    _about_rows,
    _cache_backend,
    _plural,
    _scheduled_tasks,
    CACHE_CONFIGS,
    Check,
    INFO,
    OK,
    register_check,
    Result,
)


def check_prune_key_value() -> list[Result]:
    from superset.extensions.metastore_cache import SupersetMetastoreCache

    names = [
        name
        for name in CACHE_CONFIGS
        if isinstance(_cache_backend(name), SupersetMetastoreCache)
    ]
    if not names:
        return [Result(OK, _("No cache uses SupersetMetastoreCache."))]
    if "prune_key_value" in _scheduled_tasks():
        return [Result(OK, _("prune_key_value is scheduled."))]
    return [
        Result(
            INFO,
            _(
                "%(count)s use SupersetMetastoreCache, but prune_key_value is not "
                "scheduled, so expired entries stay in the key_value "
                "table%(rows)s.",
                count=_plural(len(names), "cache"),
                rows=_about_rows("key_value"),
            ),
            _(
                'Add a "prune_key_value" task to CELERY_CONFIG.beat_schedule '
                "(see the commented example in superset/config.py)."
            ),
            tuple(names),
        )
    ]


register_check(
    Check(
        "prune-key-value",
        _l("Housekeeping"),
        check_prune_key_value,
        needs=frozenset({"metadata_db"}),
    )
)


def check_cache_keys_table() -> list[Result]:
    if not current_app.config.get("STORE_CACHE_KEYS_IN_METADATA_DB"):
        return [Result(OK, _("STORE_CACHE_KEYS_IN_METADATA_DB is off."))]
    return [
        Result(
            INFO,
            _(
                "STORE_CACHE_KEYS_IN_METADATA_DB is on. cache_keys rows are only "
                "removed by the cache invalidation API%(rows)s.",
                rows=_about_rows("cache_keys"),
            ),
            _(
                "Turn it off unless you invalidate caches by datasource, or prune "
                "the cache_keys table yourself."
            ),
        )
    ]


register_check(
    Check(
        "cache-keys-table",
        _l("Housekeeping"),
        check_cache_keys_table,
        needs=frozenset({"metadata_db"}),
    )
)
