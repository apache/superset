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
"""Check of cache timeouts that turn off expiry or caching."""

from __future__ import annotations

from typing import Any

from flask_babel import gettext as _, lazy_gettext as _l

from superset.doctor.checks import (
    _join,
    _plural,
    Check,
    describe,
    INFO,
    limited,
    OK,
    register_check,
    Result,
    ROW_LIMIT,
)
from superset.extensions import db


def check_cache_timeouts() -> list[Result]:
    from superset.connectors.sqla.models import SqlaTable
    from superset.constants import CACHE_DISABLED_TIMEOUT
    from superset.models.core import Database
    from superset.models.slice import Slice

    sources: list[tuple[str, Any, Any, Any]] = [
        ("chart", Slice, Slice.cache_timeout, Slice.slice_name),
        ("dataset", SqlaTable, SqlaTable._cache_timeout, SqlaTable.table_name),  # noqa: SLF001
        ("database", Database, Database.cache_timeout, Database.database_name),
    ]
    meanings = {
        0: (
            _("never expires"),
            _("Set a finite timeout unless the data never changes."),
        ),
        CACHE_DISABLED_TIMEOUT: (
            _("bypasses the cache, so every load queries the database"),
            _("Clear the timeout to inherit the default unless caching must be off."),
        ),
    }
    results = []
    for timeout, (meaning, fix) in meanings.items():
        counts: list[str] = []
        details: list[str] = []
        capped: list[str] = []
        for noun, model, column, name in sources:
            # Fetches only the matching ids and names; no COUNT over the table.
            rows, hit = limited(
                db.session.query(model.id, name)
                .filter(column == timeout)
                .order_by(model.id)
            )
            if hit:
                capped.append(f"{noun}s")
            if rows:
                counts.append(_plural(len(rows), noun))
                details += [
                    describe(noun, row_id, row_name) for row_id, row_name in rows
                ]
        if counts:
            note = (
                " "
                + _(
                    "Read only the first %(limit)s matching %(kinds)s.",
                    limit=ROW_LIMIT,
                    kinds=_join(capped),
                )
                if capped
                else ""
            )
            results.append(
                Result(
                    INFO,
                    _(
                        "%(counts)s with cache_timeout %(timeout)s (%(meaning)s).",
                        counts=", ".join(counts),
                        timeout=timeout,
                        meaning=meaning,
                    )
                    + note,
                    fix,
                    tuple(details),
                )
            )
    return results or [Result(OK, _("No chart, dataset or database sets 0 or -1."))]


register_check(
    Check(
        "cache-timeouts",
        _l("Cache timeouts"),
        check_cache_timeouts,
        needs=frozenset({"metadata_db"}),
    )
)
