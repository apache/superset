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

``USER_DEPROVISIONING_PROVIDER`` decides who is deactivated: an adapter
(:class:`UserDeprovisioningProvider`) that reports which users the external
system considers deprovisioned.

The decision is made by the pure function :func:`plan`; the task only loads
users, calls ``plan`` and applies the result. Users are only ever deactivated
(``active = False``), never deleted, so the action is reversible.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, TypedDict

from flask import current_app

from superset.distributed_lock import DistributedLock
from superset.exceptions import LockAlreadyHeldException
from superset.extensions import (
    celery_app,
    event_logger,
    security_manager,
    stats_logger_manager,
)

logger: logging.Logger = logging.getLogger(__name__)

_METRIC_PREFIX: str = "user_deprovisioning"

# Maps a lowercase email to ``True`` when the directory says the person is
# deprovisioned, ``False`` when still active. An email that is absent is
# unknown and its user is never touched.
DeprovisioningStatus = Mapping[str, bool]


class UserDeprovisioningProvider(Protocol):
    """Adapter between Superset and the system that knows who left.

    Superset ships one for Slack,
    ``superset.tasks.user_deprovisioning_slack.SlackUserDeprovisioningProvider``;
    deployments can write one for their identity provider, HR system or SCIM
    source. Set it as ``USER_DEPROVISIONING_PROVIDER``.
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
    username: str
    email: str
    active: bool
    roles: Collection[str]


@dataclass
class DeprovisioningPlan:
    deactivate: list[int] = field(default_factory=list)
    # Deprovisioned but protected (excluded role, service account or the last
    # active administrator):
    # reported, never changed.
    excluded: list[int] = field(default_factory=list)
    abort: str | None = None


def plan(
    users: Collection[UserRecord],
    status: DeprovisioningStatus,
    *,
    max_per_run: int,
    min_match_ratio: float,
    excluded_roles: Collection[str],
    protected_usernames: Collection[str] = (),
    case_insensitive_usernames: bool = True,
    admin_role: str = "Admin",
) -> DeprovisioningPlan:
    """Decide which users to deactivate. Pure: no I/O, no Superset imports.

    :param protected_usernames: accounts Superset runs work as; reported like
        excluded roles, never deactivated.
    :param case_insensitive_usernames: match ``protected_usernames`` ignoring
        case, as Flask-AppBuilder does unless ``AUTH_USERNAME_CI`` is off.
    :param admin_role: the ``AUTH_ROLE_ADMIN`` role. Administrators can be
        deactivated, but never the last active one: nobody could re-enable
        users from the UI after that.
    """

    def fold(username: str) -> str:
        return username.lower() if case_insensitive_usernames else username

    result = DeprovisioningPlan()
    active = [u for u in users if u["active"]]

    known = {email.strip().lower(): gone for email, gone in status.items()}
    matched = [
        u for u in active if u["email"].strip() and u["email"].strip().lower() in known
    ]
    # A truncated or empty directory response would otherwise look like
    # "nobody matches", which is harmless, or "everybody left", which is not.
    if active and len(matched) < min_match_ratio * len(active):
        result.abort = (
            f"only {len(matched)} of {len(active)} active users matched the "
            f"provider data (minimum ratio {min_match_ratio}); check the provider"
        )
        return result
    targets = {u["id"] for u in matched if known[u["email"].strip().lower()]}

    excluded = {role.lower() for role in excluded_roles}
    protected = {fold(name) for name in protected_usernames}
    for user in active:
        if user["id"] not in targets:
            continue
        if fold(user["username"]) in protected or any(
            role.lower() in excluded for role in user["roles"]
        ):
            result.excluded.append(user["id"])
        else:
            result.deactivate.append(user["id"])

    admins = {
        u["id"]
        for u in active
        if any(role.lower() == admin_role.lower() for role in u["roles"])
    }
    if admins and admins <= set(result.deactivate):
        kept = min(admins)
        result.deactivate.remove(kept)
        result.excluded.append(kept)

    if len(result.deactivate) > max_per_run:
        result.abort = (
            f"{len(result.deactivate)} users match, above the limit of "
            f"{max_per_run}; review the dry-run output and raise "
            "USER_DEPROVISIONING_MAX_PER_RUN if this is expected"
        )
    return result


def _record(user: Any) -> UserRecord:
    return {
        "id": user.id,
        "username": user.username or "",
        "email": user.email or "",
        "active": bool(user.active),
        # Includes roles granted through groups, as UserDAO.check_can_delete.
        "roles": [role.name for role in security_manager.get_user_roles(user)],
    }


def _load_users() -> list[UserRecord]:
    from superset import db

    user_model = security_manager.user_model
    records = [_record(user) for user in db.session.query(user_model).all()]
    # End the read transaction: the provider call can be slow, and a later
    # call must see rows committed since.
    db.session.commit()  # pylint: disable=consider-using-transaction
    return records


def _apply(
    user_ids: Collection[int], status: DeprovisioningStatus, options: dict[str, Any]
) -> int:
    """Deactivate users one transaction at a time; earlier ones stay committed."""
    from superset import db
    from superset.daos.user import UserDAO, UserDeletionBlockedError

    user_model = security_manager.user_model
    done = 0
    for user_id in user_ids:
        user = db.session.get(user_model, user_id)
        if user is None or not user.active:
            continue
        # The same guard as deleting a user, checked on the current rows under
        # the admin role lock: someone may have removed another administrator
        # in the UI since the plan was made.
        try:
            UserDAO.check_can_remove(user)
        except UserDeletionBlockedError:
            # Release the lock; nothing has changed yet.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            logger.warning(
                "user_deprovisioning: user id=%s is a service account or the "
                "last active administrator, needs manual review",
                user_id,
            )
            continue
        # Earlier users took time: decide again on this user's current email and
        # roles, with the row locked until the commit below. The guard above has
        # already covered the last administrator, which needs every user.
        db.session.expire_all()
        user = db.session.get(user_model, user_id, with_for_update=True)
        if (
            user is None
            or not plan(
                [_record(user)], status, **(options | {"admin_role": ""})
            ).deactivate
        ):
            db.session.rollback()  # pylint: disable=consider-using-transaction
            logger.warning(
                "user_deprovisioning: user id=%s changed during the run, skipped",
                user_id,
            )
            continue
        try:
            # Reports the user solely ran would fail on every run once inactive.
            UserDAO.deactivate_orphaned_report_schedules(user)
            user.active = False
            # commit=False: FAB still syncs the Subject row through its signal,
            # but only logs "Updated user <full name>" when it commits itself.
            if security_manager.update_user(user, commit=False) is False:
                raise RuntimeError(f"update failed for user id={user_id}")
        except Exception:
            # The lock release commits this session: roll back first, or the
            # user or their reports end up inactive without the Action Log entry.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            raise
        db.session.commit()  # pylint: disable=consider-using-transaction
        done += 1
        logger.warning("user_deprovisioning: deactivated user id=%s", user_id)
        _log_deactivation(user)
    return done


def _log_deactivation(user: Any) -> None:
    """Add an Action Log entry so admins can see who was deactivated and when."""
    try:
        event_logger.log_with_context(
            action="user_deprovisioning_deactivate",
            log_to_statsd=False,
            include_request_data=False,
            deactivated_user_id=user.id,
        )
    except Exception:  # pylint: disable=broad-except
        # The user is already deactivated; a logging failure must not undo that
        # or stop the remaining deactivations.
        logger.warning("user_deprovisioning: action log entry failed", exc_info=True)


@celery_app.task(name="users.deprovision")
def deprovision_users() -> dict[str, Any]:
    """Celery entry point. Returns counts; never raises so beat keeps firing."""
    try:
        from superset.daos.user import UserDAO

        config = current_app.config
        provider: UserDeprovisioningProvider | None = config.get(
            "USER_DEPROVISIONING_PROVIDER"
        )
        if provider is None:
            logger.info("user_deprovisioning: no provider set")
            return {"skipped": 1}

        users = _load_users()
        emails = {u["email"].strip().lower() for u in users if u["active"]}
        status = provider.statuses(emails)
        dry_run: bool = bool(config.get("USER_DEPROVISIONING_DRY_RUN", True))
        options: dict[str, Any] = {
            "max_per_run": int(config.get("USER_DEPROVISIONING_MAX_PER_RUN", 10)),
            "min_match_ratio": float(
                config.get("USER_DEPROVISIONING_MIN_MATCH_RATIO", 0.8)
            ),
            "excluded_roles": config.get(
                "USER_DEPROVISIONING_EXCLUDED_ROLES", ["Admin"]
            ),
            # The accounts UserDAO.check_can_delete refuses to delete.
            "protected_usernames": [name for _, name in UserDAO.service_accounts()],
            "case_insensitive_usernames": config.get("AUTH_USERNAME_CI", True),
            "admin_role": config.get("AUTH_ROLE_ADMIN", "Admin"),
        }
        decision = plan(users, status, **options)
        # Ids only: emails and names stay out of the logs.
        if decision.abort:
            logger.error("user_deprovisioning: aborted: %s", decision.abort)
            if dry_run and decision.deactivate:
                logger.warning(
                    "user_deprovisioning: dry run, over-limit candidate ids %s",
                    decision.deactivate,
                )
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
            # Roles can change while the provider call runs: plan again on
            # fresh rows and only apply what both plans agree on. The lock
            # keeps overlapping runs from each keeping a different "last"
            # administrator.
            try:
                with DistributedLock(namespace=_METRIC_PREFIX, ttl_seconds=600):
                    fresh = plan(_load_users(), status, **options)
                    if fresh.abort:
                        logger.error("user_deprovisioning: aborted: %s", fresh.abort)
                        stats_logger_manager.instance.incr(f"{_METRIC_PREFIX}.aborted")
                        return {"aborted": 1, "reason": fresh.abort}
                    late = [i for i in fresh.excluded if i not in decision.excluded]
                    if late:
                        logger.warning(
                            "user_deprovisioning: excluded during the run, "
                            "need manual review: %s",
                            late,
                        )
                        decision.excluded.extend(late)
                    keep = set(fresh.deactivate)
                    deactivated = _apply(
                        [i for i in decision.deactivate if i in keep], status, options
                    )
            except LockAlreadyHeldException:
                logger.warning("user_deprovisioning: another run is applying")
                return {"skipped": 1}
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
        stats_logger_manager.instance.incr(f"{_METRIC_PREFIX}.failed")
        return {"failed": 1}
