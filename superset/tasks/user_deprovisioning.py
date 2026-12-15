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
"""Celery task: deactivate Superset users who left the organization.

Superset only checks the identity provider at login, so a user who leaves
keeps a working account (sessions, API keys) until someone removes it. This
task closes that gap. It is not scheduled by default; see the "User
Deprovisioning" admin documentation for the ``beat_schedule`` entry.

Two independent rules decide who is deactivated:

* ``USER_DEPROVISIONING_PROVIDER``: an adapter (:class:`UserDeprovisioningProvider`)
  that reports which users the external system considers deprovisioned.
* ``USER_DEPROVISIONING_INACTIVE_DAYS``: users who have not logged in for N days.

The decision is made by the pure function :func:`plan`; the task only loads
users, calls ``plan`` and applies the result. Users are only ever deactivated
(``active = False``), never deleted, so the action is reversible.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol, TypedDict

from flask import current_app

from superset.extensions import celery_app, security_manager, stats_logger_manager

logger: logging.Logger = logging.getLogger(__name__)

_METRIC_PREFIX: str = "user_deprovisioning"

# Maps a lowercase email to ``True`` when the directory says the person is
# deprovisioned, ``False`` when still active. An email that is absent is
# unknown and its user is never touched.
DeprovisioningStatus = Mapping[str, bool]


class UserDeprovisioningProvider(Protocol):
    """Adapter between Superset and the system that knows who left.

    Superset ships no implementation; deployments write one for their identity
    provider, HR system or SCIM source and set it as
    ``USER_DEPROVISIONING_PROVIDER``.
    """

    def statuses(self, emails: Collection[str]) -> DeprovisioningStatus:
        """Report whether each person is deprovisioned.

        :param emails: lowercase emails of Superset's active users.
        :returns: ``{email: True}`` for deprovisioned, ``{email: False}`` for
            still active. Emails left out are unknown and never touched.
        :raises Exception: any exception aborts the run without changes, so
            raise rather than return a partial or empty answer.
        """


class UserRecord(TypedDict):
    id: int
    email: str
    active: bool
    roles: Collection[str]
    last_login: datetime | None
    created_on: datetime | None


@dataclass
class DeprovisioningPlan:
    deactivate: list[int] = field(default_factory=list)
    # Matched a rule but hold an excluded role: reported, never changed.
    excluded: list[int] = field(default_factory=list)
    abort: str | None = None


def plan(  # noqa: C901
    users: Collection[UserRecord],
    status: DeprovisioningStatus | None,
    *,
    now: datetime,
    max_per_run: int,
    min_match_ratio: float,
    excluded_roles: Collection[str],
    inactive_days: int | None,
) -> DeprovisioningPlan:
    """Decide which users to deactivate. Pure: no I/O, no Superset imports."""
    result = DeprovisioningPlan()
    active = [u for u in users if u["active"]]

    targets: set[int] = set()
    if status is not None:
        known = {email.strip().lower(): gone for email, gone in status.items()}
        matched = [u for u in active if u["email"].strip().lower() in known]
        # A truncated or empty directory response would otherwise look like
        # "nobody matches", which is harmless, or "everybody left", which is not.
        if active and len(matched) < min_match_ratio * len(active):
            result.abort = (
                f"only {len(matched)} of {len(active)} active users matched the "
                f"provider data (minimum ratio {min_match_ratio}); check the provider"
            )
            return result
        targets.update(u["id"] for u in matched if known[u["email"].strip().lower()])

    if inactive_days is not None:
        cutoff = now - timedelta(days=inactive_days)
        for user in active:
            # A user who never logged in is judged by account age instead.
            seen = user["last_login"] or user["created_on"]
            if seen is not None and seen < cutoff:
                targets.add(user["id"])

    excluded = {role.lower() for role in excluded_roles}
    for user in active:
        if user["id"] not in targets:
            continue
        if any(role.lower() in excluded for role in user["roles"]):
            result.excluded.append(user["id"])
        else:
            result.deactivate.append(user["id"])

    if len(result.deactivate) > max_per_run:
        result.abort = (
            f"{len(result.deactivate)} users match, above the limit of "
            f"{max_per_run}; review the dry-run output and raise "
            "USER_DEPROVISIONING_MAX_PER_RUN if this is expected"
        )
    return result


def _load_users() -> list[UserRecord]:
    from superset import db

    user_model = security_manager.user_model
    return [
        {
            "id": user.id,
            "email": user.email or "",
            "active": bool(user.active),
            "roles": [role.name for role in user.roles],
            "last_login": user.last_login,
            "created_on": user.created_on,
        }
        for user in db.session.query(user_model).all()
    ]


def _apply(user_ids: Collection[int]) -> int:
    from superset import db
    from superset.daos.user import UserDAO

    user_model = security_manager.user_model
    done = 0
    for user_id in user_ids:
        user = db.session.get(user_model, user_id)
        if user is None or not user.active:
            continue
        # Reports the user solely ran would fail on every run once inactive.
        UserDAO.deactivate_orphaned_report_schedules(user)
        user.active = False
        security_manager.update_user(user)
        done += 1
        logger.warning("user_deprovisioning: deactivated user id=%s", user_id)
    return done


@celery_app.task(name="users.deprovision")
def deprovision_users() -> dict[str, Any]:
    """Celery entry point. Returns counts; never raises so beat keeps firing."""
    try:
        config = current_app.config
        provider: UserDeprovisioningProvider | None = config.get(
            "USER_DEPROVISIONING_PROVIDER"
        )
        inactive_days: int | None = config.get("USER_DEPROVISIONING_INACTIVE_DAYS")
        if provider is None and inactive_days is None:
            logger.info("user_deprovisioning: no provider or inactivity rule set")
            return {"skipped": 1}

        users = _load_users()
        status = None
        if provider is not None:
            emails = {u["email"].strip().lower() for u in users if u["active"]}
            status = provider.statuses(emails)
        dry_run: bool = bool(config.get("USER_DEPROVISIONING_DRY_RUN", True))
        decision = plan(
            users,
            status,
            now=datetime.now(),
            max_per_run=int(config.get("USER_DEPROVISIONING_MAX_PER_RUN", 10)),
            min_match_ratio=float(
                config.get("USER_DEPROVISIONING_MIN_MATCH_RATIO", 0.8)
            ),
            excluded_roles=config.get("USER_DEPROVISIONING_EXCLUDED_ROLES", ["Admin"]),
            inactive_days=inactive_days,
        )
        # Ids only: emails and names stay out of the logs.
        if decision.abort:
            logger.error("user_deprovisioning: aborted: %s", decision.abort)
            stats_logger_manager.instance.incr(f"{_METRIC_PREFIX}.aborted")
            return {"aborted": 1, "reason": decision.abort}
        if decision.excluded:
            logger.warning(
                "user_deprovisioning: excluded-role users need manual review: %s",
                decision.excluded,
            )
        deactivated = 0
        if dry_run:
            logger.warning(
                "user_deprovisioning: dry run, would deactivate user ids %s",
                decision.deactivate,
            )
        else:
            deactivated = _apply(decision.deactivate)
        stats_logger_manager.instance.gauge(
            f"{_METRIC_PREFIX}.deactivated", deactivated
        )
        return {
            "dry_run": dry_run,
            "candidates": len(decision.deactivate),
            "excluded": len(decision.excluded),
            "deactivated": deactivated,
        }
    except Exception:  # pylint: disable=broad-except
        logger.exception("user_deprovisioning: task failed")
        return {"failed": 1}
