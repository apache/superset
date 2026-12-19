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
Deployment checks behind ``superset doctor``.

Each check returns a list of results with a status (``ok``, ``info``, ``warn``,
``fail``), a message and a suggested fix. Checks live in a registry so the CLI
and other callers share them through ``run_checks()``; deployments add their own
with ``register_check()`` or the ``DOCTOR_EXTRA_CHECKS`` config key. A check's
``needs`` says what it touches, and ``run_checks(allow=...)`` skips checks that
need more than the caller allows. Heavy imports (models, redis) happen inside the
checks, so importing this module stays cheap.
"""

from __future__ import annotations

import importlib
import re
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Any, Callable, Collection, get_args, Iterable, Literal

from flask import current_app
from flask_babel import gettext as _
from werkzeug.utils import import_string

from superset.extensions import cache_manager, db

OK, INFO, WARN, FAIL = "ok", "info", "warn", "fail"

# Cache config keys and the ``cache_manager`` attribute built from each one.
CACHE_CONFIGS: dict[str, str] = {
    "CACHE_CONFIG": "cache",
    "DATA_CACHE_CONFIG": "data_cache",
    "THUMBNAIL_CACHE_CONFIG": "thumbnail_cache",
    "FILTER_STATE_CACHE_CONFIG": "filter_state_cache",
    "EXPLORE_FORM_DATA_CACHE_CONFIG": "explore_form_data_cache",
    "CHART_QUERY_CANCEL_CACHE_CONFIG": "chart_query_cancel_cache",
    "EXTENSIONS_EPHEMERAL_STORAGE": "extension_ephemeral_state_cache",
}
# Celery settings that can point at Redis, in the spellings Celery accepts.
CELERY_URLS = {
    "broker_url": ("broker_url", "BROKER_URL"),
    "result_backend": ("result_backend", "CELERY_RESULT_BACKEND"),
}

# Most details a result keeps; the rest is summarized as "and N more".
MAX_DETAILS = 50
# Control characters, such as a newline in a chart title, would break the output.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SECRETS = [
    # Everything between "://" and the last "@" of a URL, so passwords that
    # contain an unencoded "@" or "/" are covered too.
    (re.compile(r"(://)\S*@"), r"\1***@"),
    (re.compile(r"(password=)[^&\s]+", re.IGNORECASE), r"\1***"),
]


def redact(text: str) -> str:
    """Replace credentials in any URL in ``text`` with ``***``."""
    # str() resolves lazy translations, so results always hold plain strings.
    text = _CONTROL.sub(" ", str(text))
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


@dataclass(frozen=True)
class Result:
    status: str
    message: str
    fix: str = ""
    # The objects behind a finding, such as "chart 12: Sales"; run_checks()
    # keeps them only when verbose.
    details: tuple[str, ...] = ()
    check: str = ""
    area: str = ""
    # A change the UI can apply for this finding, such as {"object_type":
    # "chart", "object_id": 12, "field": "cache_timeout", "value": 3600};
    # object_type is "chart" or "dataset". None when there is nothing to apply.
    action: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "message", redact(self.message))
        object.__setattr__(self, "fix", redact(self.fix))
        object.__setattr__(self, "details", tuple(map(redact, self.details)))


def _cap(details: tuple[str, ...]) -> tuple[str, ...]:
    """Keep ``MAX_DETAILS`` details. Applied once, in ``run_checks()``."""
    if len(details) <= MAX_DETAILS:
        return details
    more = _("and %(count)s more", count=len(details) - MAX_DETAILS)
    return (*details[:MAX_DETAILS], more)


# What a check touches: only config and the backends cache_manager built, the
# metadata database, a network service such as Redis, or writes (which only run
# when asked for). A check lists everything it needs.
Needs = Literal["config", "metadata_db", "network", "write"]


@dataclass(frozen=True)
class Check:
    id: str
    area: str
    run: Callable[[], list[Result]]
    needs: frozenset[Needs] = frozenset({"config"})

    def __post_init__(self) -> None:
        # A bare string is one need, not a set of characters.
        needs = {self.needs} if isinstance(self.needs, str) else set(self.needs)
        # A typo here would run a write check without write=True.
        if unknown := needs - set(get_args(Needs)):
            raise ValueError(f"Check {self.id!r} has unknown needs {sorted(unknown)}.")
        object.__setattr__(self, "needs", frozenset(needs))


# ---- Registry --------------------------------------------------------------

CHECKS: dict[str, Check] = {}


def register_check(check: Check) -> Check:
    """Add a check to the registry. Check ids are unique."""
    if check.id in CHECKS:
        raise ValueError(f"A check with id {check.id!r} is already registered.")
    CHECKS[check.id] = check
    return check


def threshold(name: str, default: Any) -> Any:
    """
    ``DOCTOR_THRESHOLDS[name]``, or ``default`` (the constant the config default
    copies) when an override of ``DOCTOR_THRESHOLDS`` leaves the key out.
    """
    return (current_app.config.get("DOCTOR_THRESHOLDS") or {}).get(name, default)


def _cache_backend(name: str) -> Any:
    """The live flask-caching backend built from a cache config."""
    return getattr(cache_manager, CACHE_CONFIGS[name]).cache


def _endpoint(client: Any) -> tuple[str, int] | None:
    """(server, db) of a redis-py client, or ``None`` when it has no pool."""
    pool = getattr(client, "connection_pool", None)
    if pool is None:
        return None
    kwargs = pool.connection_kwargs
    if path := kwargs.get("path"):
        server = path
    else:
        host = str(kwargs.get("host") or "localhost").lower()
        server = f"{host}:{kwargs.get('port') or 6379}"
    return server, int(kwargs.get("db") or 0)


def _celery_config(key: str) -> Any:
    celery_config = current_app.config.get("CELERY_CONFIG")
    if isinstance(celery_config, dict):
        return celery_config.get(key)
    return getattr(celery_config, key, None)


def _celery_setting(names: tuple[str, ...]) -> str:
    for name in names:
        if value := _celery_config(name):
            return str(value)
    return ""


def _celery_redis_urls() -> list[tuple[str, str, tuple[str, int] | None]]:
    """
    (label, url, endpoint) of each Celery URL that points at Redis; the
    endpoint is ``None`` when the URL does not parse.
    """
    import redis

    found = []
    for label, names in CELERY_URLS.items():
        url = _celery_setting(names)
        # Kombu's socket form (redis+socket://) is not checked.
        if not url.startswith(("redis://", "rediss://")):
            continue
        try:
            endpoint = _endpoint(redis.from_url(url))
        except Exception:  # pylint: disable=broad-except
            endpoint = None
        found.append((label, url, endpoint))
    return found


def _scheduled_tasks() -> set[Any]:
    """Task names in the Celery beat schedule, in either spelling Celery accepts."""
    schedule = (
        _celery_config("beat_schedule") or _celery_config("CELERYBEAT_SCHEDULE") or {}
    )
    return {entry.get("task") for entry in schedule.values() if isinstance(entry, dict)}


def _estimate_rows(table: str) -> int | None:
    """Planner row estimate; never runs ``COUNT(*)``. ``None`` when unknown."""
    from sqlalchemy import text

    queries = {
        "postgresql": "SELECT reltuples::bigint FROM pg_class "
        "WHERE oid = to_regclass(:table)",
        "mysql": "SELECT table_rows FROM information_schema.tables "
        "WHERE table_schema = DATABASE() AND table_name = :table",
    }
    query = queries.get(db.session.get_bind().dialect.name)
    if query is None:
        return None
    try:
        # A savepoint, so a failure rolls back only this query.
        with db.session.begin_nested():
            rows = db.session.execute(text(query), {"table": table}).scalar()
    except Exception:  # pylint: disable=broad-except
        return None
    # Postgres reports -1 for a table that was never analyzed.
    return int(rows) if rows is not None and rows >= 0 else None


def _about_rows(table: str) -> str:
    import humanize

    rows = _estimate_rows(table)
    return (
        f" ({table}: about {humanize.intword(rows)} rows)" if rows is not None else ""
    )


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _join(labels: list[str]) -> str:
    return (
        labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"
    )


# ---- Runner ----------------------------------------------------------------


def get_checks() -> list[Check]:
    """
    The registered checks and those in ``DOCTOR_EXTRA_CHECKS`` (``Check``
    objects or their import paths), grouped by area in first-seen order.
    """
    extras = []
    for extra in current_app.config.get("DOCTOR_EXTRA_CHECKS") or []:
        check = import_string(extra) if isinstance(extra, str) else extra
        if not isinstance(check, Check):
            raise TypeError(f"DOCTOR_EXTRA_CHECKS entry {extra!r} is not a Check.")
        extras.append(check)
    # Importing a module may register its check, so the registry is read after.
    checks = list(CHECKS.values())
    for check in extras:
        # A module that registers its check and is also listed here is the same
        # check, not a repeat.
        if any(c is check for c in checks):
            continue
        if any(c.id == check.id for c in checks):
            raise ValueError(f"DOCTOR_EXTRA_CHECKS repeats the check id {check.id!r}.")
        checks.append(check)
    areas = list(dict.fromkeys(str(c.area) for c in checks))
    return sorted(checks, key=lambda c: areas.index(str(c.area)))


def run_checks(
    ids: str | Iterable[str] | None = None,
    *,
    write: bool = False,
    verbose: bool = False,
    checks: list[Check] | None = None,
    allow: Collection[Needs] | None = None,
) -> list[Result]:
    """
    Run the selected checks (all by default) and tag results with their check.

    Checks that need ``write`` only run with ``write=True``; selected by id
    without it, they report that they were skipped. With ``allow``, such as
    ``{"config"}``, checks that need anything else are skipped the same way.
    Result details are kept only with ``verbose=True``, at most ``MAX_DETAILS``
    of them. Pass ``checks`` from ``get_checks()`` to run those instead of
    resolving them again. Raises ``ValueError`` for an unknown id.
    """
    checks = get_checks() if checks is None else checks
    selected = {ids} if isinstance(ids, str) else set(ids or ())
    if unknown := selected - {c.id for c in checks}:
        raise ValueError(f"Unknown check: {', '.join(sorted(unknown))}.")
    results = []
    for check in checks:
        if selected and check.id not in selected:
            continue
        if "write" in check.needs and not write:
            skipped = _(
                "Skipped. Run with --write (CLI) or write=True to run this check."
            )
        elif allow is not None and (denied := check.needs - set(allow)):
            skipped = _(
                "Skipped. Needs %(needs)s, which is not allowed.",
                needs=", ".join(sorted(denied)),
            )
        else:
            skipped = None
        if skipped is not None:
            if not selected:
                continue
            check_results = [Result(INFO, skipped)]
        else:
            # A check that reads the metadata database runs in a savepoint, so
            # its failure rolls back only its own work: the session stays usable
            # for the checks that follow and the caller's uncommitted changes
            # are kept. Write checks may commit, which would close a savepoint,
            # and the others must not need the database to run.
            reads_db = "metadata_db" in check.needs and "write" not in check.needs
            try:
                with db.session.begin_nested() if reads_db else nullcontext():
                    check_results = check.run()
            except Exception as ex:  # pylint: disable=broad-except
                reason = (str(ex).splitlines() or [type(ex).__name__])[0]
                check_results = [
                    Result(
                        FAIL,
                        _("Check could not run: %(reason)s", reason=reason),
                    )
                ]
        # replace() runs __post_init__ again, so details are capped here, once.
        results += [
            replace(
                r,
                details=_cap(r.details) if verbose else (),
                check=check.id,
                area=str(check.area),
            )
            for r in check_results
        ]
    return results


# The checks live in one module per area and register themselves when
# imported. They are imported last, since they need the names above, and in
# this order, which is the order the CLI lists them in.
for _module in (
    "cache_backends",
    "redis_cache",
    "timeouts",
    "auto_refresh",
    "async_queries",
    "housekeeping",
):
    importlib.import_module(f"{__name__}.{_module}")
