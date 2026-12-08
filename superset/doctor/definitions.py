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
"""
Checks of dataset, chart and database definitions in the metadata database.

They look for definitions that split chart results into per-user cache entries.
Each query is filtered in SQL to rows that can match and reads at most
``ROW_LIMIT`` of them; results say when that limit was hit. They read no request
logs and write nothing. RLS clauses are not scanned: a chart's cache key holds
the clause text, not its rendering per user (``get_rls_cache_key``), so a macro
there does not split entries by user.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import and_, func, or_

from superset import is_feature_enabled
from superset.doctor.checks import (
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
from superset.utils import json

JINJA_TAGS = ("{{", "{%")
# ExtraCache macros that add the viewer to the cache key, and what they split on.
PER_USER_MACROS = {
    "current_user_id": "user",
    "current_username": "user",
    "current_user_email": "user",
    "current_user_roles": "role set",
    "current_user_rls_rules": "RLS rule set",
    "get_guest_user_attribute": "embedded guest attribute value",
}

# An object found in a definition: (kind, description).
Object = tuple[str, str]


def _contains(column: Any, needles: tuple[str, ...]) -> Any:
    return or_(*(column.contains(needle, autoescape=True) for needle in needles))


def _counts(objects: list[Object]) -> str:
    """'2 datasets and 1 chart' for the kinds of ``objects``."""
    parts = [
        _plural(count, kind) for kind, count in Counter(k for k, _ in objects).items()
    ]
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _limit_note(capped: list[str]) -> str:
    if not capped:
        return ""
    return f" Read only the first {ROW_LIMIT} matching {', '.join(capped)}."


def _definitions() -> tuple[list[tuple[Object, str, str]], list[str]]:
    """
    (object, place, text) of every dataset SQL, fetch values predicate,
    calculated column and metric, and chart params, that contains ``current_user``
    or ``get_guest_user_attribute``; plus the kinds whose row limit was hit.
    These are the statements ``has_extra_cache_key_calls`` templates.
    """
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.slice import Slice

    needles = ("current_user", "get_guest_user_attribute")
    # Table columns: mypy cannot type some model attributes in this import cycle.
    table, chart = SqlaTable.__table__.c, Slice.__table__.c
    queries: list[tuple[str, Any, Any]] = [
        (
            "datasets",
            db.session.query(
                SqlaTable.id,
                SqlaTable.table_name,
                table.sql,
                table.fetch_values_predicate,
            )
            .filter(
                or_(
                    _contains(table.sql, needles),
                    _contains(table.fetch_values_predicate, needles),
                )
            )
            .order_by(SqlaTable.id),
            lambda row: [
                (_dataset(row), "SQL", row.sql),
                (_dataset(row), "fetch values predicate", row.fetch_values_predicate),
            ],
        ),
        (
            "calculated columns",
            db.session.query(
                SqlaTable.id,
                SqlaTable.table_name,
                TableColumn.column_name,
                TableColumn.expression,
            )
            .join(TableColumn, TableColumn.table_id == SqlaTable.id)
            .filter(_contains(TableColumn.expression, needles))
            .order_by(TableColumn.id),
            lambda row: [
                (
                    _dataset(row),
                    f"calculated column {row.column_name!r}",
                    row.expression,
                )
            ],
        ),
        (
            "metrics",
            db.session.query(
                SqlaTable.id,
                SqlaTable.table_name,
                SqlMetric.metric_name,
                SqlMetric.expression,
            )
            .join(SqlMetric, SqlMetric.table_id == SqlaTable.id)
            .filter(_contains(SqlMetric.expression, needles))
            .order_by(SqlMetric.id),
            lambda row: [
                (_dataset(row), f"metric {row.metric_name!r}", row.expression)
            ],
        ),
        (
            "charts",
            db.session.query(Slice.id, Slice.slice_name, chart.params)
            .filter(_contains(chart.params, needles))
            .order_by(Slice.id),
            lambda row: [
                (
                    ("chart", describe("chart", row.id, row.slice_name)),
                    "params",
                    row.params,
                )
            ],
        ),
    ]
    found: list[tuple[Object, str, str]] = []
    capped = []
    for kind, query, items in queries:
        rows, hit = limited(query)
        if hit:
            capped.append(kind)
        found += [item for row in rows for item in items(row) if item[2]]
    return found, capped


def _dataset(row: Any) -> Object:
    return "dataset", describe("dataset", row.id, row.table_name)


def _per_user_calls(text: str) -> list[str]:
    """Macros in ``text`` that add the viewer to the cache key, with what they split."""
    from superset.jinja_context import ExtraCache

    calls = []
    for match in ExtraCache.regex.finditer(text):
        call = match.group(2)
        name, _, args = call.partition("(")
        args = args.rstrip(")").replace(" ", "")
        if name not in PER_USER_MACROS or "add_to_cache_keys=False" in args:
            continue
        # The first positional argument of current_user_*() is add_to_cache_keys.
        if name != "current_user_rls_rules" and args.split(",")[0] == "False":
            continue
        label = f"{name}() per {PER_USER_MACROS[name]}"
        if label not in calls:
            calls.append(label)
    return calls


def _report(
    status: str,
    places: dict[Object, list[str]],
    capped: list[str],
    what: str,
    effect: str,
    fix: str,
    ok: str,
) -> list[Result]:
    note = _limit_note(capped)
    if not places:
        return [Result(OK, ok + note)]
    return [
        Result(
            status,
            f"{what} in {_counts(list(places))}. {effect}{note}",
            fix,
            details=tuple(
                f"{label}: {', '.join(where)}" for (_, label), where in places.items()
            ),
        )
    ]


def check_per_user_macros() -> list[Result]:
    if not is_feature_enabled("ENABLE_TEMPLATE_PROCESSING"):
        return [Result(OK, "ENABLE_TEMPLATE_PROCESSING is off: no macro is rendered.")]
    found, capped = _definitions()
    places: dict[Object, list[str]] = {}
    for obj, place, text in found:
        for call in _per_user_calls(text):
            places.setdefault(obj, []).append(f"{call} in {place}")
    return _report(
        INFO,
        places,
        capped,
        "Per-user Jinja macros",
        "Each user, role set, RLS rule set or embedded guest attribute value "
        "(whatever the macro names) gets its own cache entry for the charts on "
        "them.",
        "Where the result does not depend on the viewer, pass "
        "add_to_cache_keys=False or remove the macro; filter rows with RLS rules "
        "on roles instead of usernames so users with the same roles share entries.",
        "No dataset or chart uses a per-user Jinja macro.",
    )


def check_per_user_databases() -> list[Result]:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.slice import Slice

    if is_feature_enabled("CACHE_QUERY_BY_USER"):
        return [
            Result(
                INFO,
                "CACHE_QUERY_BY_USER is on: every chart result is cached per user.",
                "Turn it off unless results differ per user; use per_user_caching "
                "in the extra of only the databases that need it.",
            )
        ]
    impersonation_cached = is_feature_enabled("CACHE_IMPERSONATION")
    rows, capped = limited(
        db.session.query(
            Database.id,
            Database.database_name,
            Database.impersonate_user,
            Database.extra,
        )
        .filter(
            or_(
                Database.impersonate_user.is_(True),
                _contains(Database.extra, ("per_user_caching",)),
            )
        )
        .order_by(Database.id)
    )
    reasons: dict[int, str] = {}
    for row in rows:
        try:
            per_user_caching = bool(
                json.loads(row.extra or "{}").get("per_user_caching")
            )
        except (ValueError, AttributeError):
            per_user_caching = False
        if per_user_caching:
            reasons[row.id] = "per_user_caching in extra"
        elif row.impersonate_user and impersonation_cached:
            reasons[row.id] = "impersonate_user with CACHE_IMPERSONATION"
        elif row.impersonate_user:
            reasons[row.id] = "impersonate_user"
    # One query for the chart count of every database found.
    database_id = SqlaTable.__table__.c.database_id
    chart_counts = dict(
        db.session.query(database_id, func.count(Slice.id))
        .select_from(Slice)
        .join(
            SqlaTable,
            and_(
                Slice.datasource_id == SqlaTable.id,
                Slice.datasource_type == "table",
            ),
        )
        .filter(database_id.in_(reasons))
        .group_by(database_id)
        .all()
        if reasons
        else []
    )
    per_user: dict[Object, list[str]] = {}
    shared: dict[Object, list[str]] = {}
    for row in rows:
        if row.id not in reasons:
            continue
        found = shared if reasons[row.id] == "impersonate_user" else per_user
        found["database", describe("database", row.id, row.database_name)] = [
            reasons[row.id],
            _plural(chart_counts.get(row.id, 0), "chart"),
        ]
    return [
        *_report(
            INFO,
            per_user,
            ["databases"] if capped else [],
            "Per-user result caching",
            "Each user gets their own cache entry for charts on these databases.",
            "Keep per-user caching only where the warehouse returns different rows "
            "per user; otherwise remove per_user_caching from the database extra.",
            "No database caches chart results per user.",
        ),
        *(
            _report(
                INFO,
                shared,
                [],
                "User impersonation without per-user caching",
                "Queries run as each user, but CACHE_IMPERSONATION is off, so all "
                "users share one cache entry per query.",
                "If the warehouse returns different rows per user, turn on "
                "CACHE_IMPERSONATION or set per_user_caching in the database extra.",
                "",
            )
            if shared
            else []
        ),
    ]


register_check(
    Check(
        "per-user-macros",
        "Definitions",
        "Per-user Jinja macros",
        check_per_user_macros,
        needs=frozenset({"metadata_db"}),
    )
)
register_check(
    Check(
        "per-user-databases",
        "Definitions",
        "Per-user database caching",
        check_per_user_databases,
        needs=frozenset({"metadata_db"}),
    )
)
