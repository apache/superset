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
"""Celery task: warn users who stopped using Superset, then remove their access.

A user who has not used Superset for ``USER_INACTIVITY_DAYS`` gets an email,
and a reminder on each of the days listed in ``USER_INACTIVITY_NOTICE_DAYS``.
If they still have not used it when the longest of those has passed, the task
either deactivates the account or, when ``USER_INACTIVITY_ROLE`` is set, leaves
it active with only that role. It is not scheduled by default; see the "User
Inactivity" admin documentation for the ``beat_schedule`` entry.

"Used" means any of: an interactive login, a request made with an API key, or
an Action Log row. A login alone is not enough, because a session can outlive
the window and an API key never logs in.

The decision is made by the pure function :func:`plan`; the task only loads
users, calls ``plan`` and applies the result. The time a user was warned is
kept as an Action Log row and nowhere else.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, TypedDict

from flask import current_app
from sqlalchemy import func

from superset.distributed_lock import DistributedLock
from superset.exceptions import LockAlreadyHeldException
from superset.extensions import celery_app, security_manager, stats_logger_manager
from superset.utils.dates import naive_utcnow

logger: logging.Logger = logging.getLogger(__name__)

_METRIC_PREFIX: str = "user_inactivity"

# Action Log rows this task writes. A notice is not use of Superset, so it is
# left out when looking for activity. The removal row is counted as activity on
# purpose: a user who gets their access back starts a new window and is warned
# again before anything is removed.
NOTICE_ACTION: str = "user_inactivity_notice"
REMOVAL_ACTION: str = "user_inactivity_removal"

# With no Action Log row for this long, actions are assumed not to be logged.
_LOG_SILENCE: timedelta = timedelta(days=7)

# A run may come this much early without counting a day less: it covers the time
# earlier emails took and a daylight saving change of a local-time schedule.
_SCHEDULE_SLACK: timedelta = timedelta(hours=2)


class UserRecord(TypedDict):
    id: int
    email: str
    active: bool
    # A service account or the last active administrator.
    protected: bool
    roles: Collection[str]
    # Latest known use; None when nothing is known, and the user is skipped.
    last_activity: datetime | None
    # When the user was emailed, inside the inactivity window.
    notices: Collection[datetime]


@dataclass
class InactivityPlan:
    # User id to the days left before the removal, for the email text.
    notify: dict[int, int] = field(default_factory=dict)
    remove: list[int] = field(default_factory=list)
    # Warned, still inside the grace period.
    waiting: list[int] = field(default_factory=list)
    # Inactive but protected (service account, last active administrator, excluded
    # role) or impossible to warn (no email): reported, never changed.
    excluded: list[int] = field(default_factory=list)
    abort: str | None = None


def _inactive(user: UserRecord, now: datetime, days: int) -> bool:
    last = user["last_activity"]
    return user["active"] and last is not None and now - last >= timedelta(days=days)


def plan(
    users: Collection[UserRecord],
    *,
    now: datetime,
    days: int,
    notice_days: Collection[int],
    max_per_run: int,
    excluded_roles: Collection[str],
    kept_role: str | None = None,
) -> InactivityPlan:
    """Decide who to warn and whose access to remove. Pure: no I/O.

    :param notice_days: ``USER_INACTIVITY_NOTICE_DAYS``: an email goes out this
        many days before the removal. The largest is the first email and the
        grace period.
    :param kept_role: ``USER_INACTIVITY_ROLE``. A user who holds nothing but
        this role has nothing left to remove and is skipped.
    """
    result = InactivityPlan()
    grace_days = max(notice_days)
    excluded = {role.lower() for role in excluded_roles}

    def days_left(first: datetime, when: datetime) -> int:
        """Days from ``when`` to the removal, by elapsed time, rounded up."""
        remaining = timedelta(days=grace_days) - (when - first) - _SCHEDULE_SLACK
        return math.ceil(remaining / timedelta(days=1))

    for user in users:
        last = user["last_activity"]
        if last is None or not _inactive(user, now, days):
            continue
        held = {role.lower() for role in user["roles"]}
        if kept_role is not None and held <= {kept_role.lower()}:
            continue
        if user["protected"] or not user["email"].strip() or held & excluded:
            result.excluded.append(user["id"])
            continue
        # A notice older than the last activity belongs to an earlier window.
        notices = sorted(sent for sent in user["notices"] if sent > last)
        if not notices:
            result.notify[user["id"]] = grace_days
            continue
        left = days_left(notices[0], now)
        if left <= 0:
            result.remove.append(user["id"])
        # A reminder day was reached since the last email. One email per run at
        # most: reminders missed by a skipped run are not sent late, the next one
        # carries the days that are actually left.
        elif any(
            left <= days_before < days_left(notices[0], notices[-1])
            for days_before in notice_days
        ):
            result.notify[user["id"]] = left
        else:
            result.waiting.append(user["id"])

    total = len(result.notify) + len(result.remove)
    if total > max_per_run:
        result.abort = (
            f"{total} users match, above the limit of {max_per_run}; review the "
            "dry-run output and raise USER_INACTIVITY_MAX_PER_RUN if this is "
            "expected"
        )
    return result


def notice_email(
    days: int, grace_days: int, url: str, kept_role: str | None
) -> tuple[str, str]:
    """Return the subject and HTML body of the warning email.

    :param grace_days: days left before the removal.
    """
    outcome = (
        "your permissions will be removed. Your account stays, and you can ask "
        "an administrator for access again"
        if kept_role is not None
        else "your account will be deactivated"
    )
    subject = "Your Superset account has not been used recently"
    span = "1 day" if grace_days == 1 else f"{grace_days} days"
    body = (
        f"<p>Your Superset account has not been used for {days} days.</p>"
        f"<p>If it is still not used {span} from now, {outcome}.</p>"
        f'<p>To keep your access, log in to <a href="{url}">Superset</a> '
        f"within {span}.</p>"
    )
    return subject, body


def _local_to_utc(when: datetime) -> datetime:
    """Convert a naive time in the server's time zone to naive UTC."""
    return when.astimezone(timezone.utc).replace(tzinfo=None)


def _is_protected(user: Any) -> bool:
    """The same guard as deleting a user: never a service account, never the last
    active administrator. Locks the admin role row for an administrator."""
    from superset.daos.user import UserDAO, UserDeletionBlockedError

    try:
        UserDAO.check_can_delete(user)
    except UserDeletionBlockedError:
        return True
    return False


def _latest(column: Any, key: Any, *criteria: Any) -> dict[int, datetime]:
    from superset import db

    rows = (
        db.session.query(key, func.max(column))
        .filter(key.isnot(None), *criteria)
        .group_by(key)
        .all()
    )
    return {user_id: latest for user_id, latest in rows if latest is not None}


def _load_users(
    now: datetime, days: int, user_ids: Collection[int] | None = None
) -> list[UserRecord]:
    """Read users with their latest activity and notice. Takes no locks, so
    ``protected`` is left to ``_check_protected``.

    :param user_ids: limit the read to these users; all users when ``None``.
    """
    from superset import db
    from superset.models.core import Log

    user_model = security_manager.user_model
    cutoff = now - timedelta(days=days)
    only_users = [] if user_ids is None else [user_model.id.in_(user_ids)]
    only_logs = [] if user_ids is None else [Log.user_id.in_(user_ids)]

    # Activity before the window makes no difference to the decision, so only
    # the window is read: the logs table can be large.
    used = _latest(
        Log.dttm,
        Log.user_id,
        Log.dttm >= cutoff,
        Log.action != NOTICE_ACTION,
        *only_logs,
    )
    # A notice from before the window was followed by activity or by a removal.
    notices: dict[int, list[datetime]] = {}
    for user_id, sent in (
        db.session.query(Log.user_id, Log.dttm)
        .filter(
            Log.user_id.isnot(None),
            Log.dttm >= cutoff,
            Log.action == NOTICE_ACTION,
            *only_logs,
        )
        .all()
    ):
        notices.setdefault(user_id, []).append(sent)
    api_key_used: dict[int, datetime] = {}
    if current_app.config.get("FAB_API_KEY_ENABLED", False):
        api_key = security_manager.api_key_model
        api_key_used = _latest(
            api_key.last_used_on,
            api_key.user_id,
            *([] if user_ids is None else [api_key.user_id.in_(user_ids)]),
        )

    records: list[UserRecord] = []
    for user in db.session.query(user_model).filter(*only_users).all():
        # Flask-AppBuilder stores these in the server's local time, while the
        # Action Log, and so the notices, are in UTC.
        seen = [
            _local_to_utc(when)
            for when in (
                user.created_on,
                user.last_login,
                api_key_used.get(user.id),
            )
            if when is not None
        ]
        if user.id in used:
            seen.append(used[user.id])
        records.append(
            {
                "id": user.id,
                "email": user.email or "",
                "active": bool(user.active),
                "protected": False,
                # Includes roles granted through groups, as
                # UserDAO.check_can_delete.
                "roles": [role.name for role in security_manager.get_user_roles(user)],
                "last_activity": max(seen) if seen else None,
                "notices": notices.get(user.id, []),
            }
        )
    return records


def _check_protected(record: UserRecord, now: datetime, days: int) -> None:
    """Fill in ``protected``, which only matters for an inactive user.

    For an administrator this locks the admin role row and the row of another
    active administrator, whose login then waits: end the transaction soon.
    """
    from superset import db

    if _inactive(record, now, days):
        user = db.session.get(security_manager.user_model, record["id"])
        record["protected"] = user is not None and _is_protected(user)


def _read_users(now: datetime, days: int) -> list[UserRecord]:
    """Read all users for the plan, leaving no transaction open."""
    from superset import db

    users = _load_users(now, days)
    db.session.commit()  # pylint: disable=consider-using-transaction
    for user in users:
        _check_protected(user, now, days)
        # Release the locks of the check before the next user.
        db.session.rollback()  # pylint: disable=consider-using-transaction
    return users


def _action_log_covers(now: datetime, days: int) -> bool:
    """Whether the Action Log goes back over the window and is still written to.

    With a custom ``EVENT_LOGGER`` that does not write to the database, or with
    ``prune_logs`` keeping fewer days than the window, a user who works in a
    long-lived session would look inactive. Old rows alone prove nothing: they
    stay after ``EVENT_LOGGER`` is changed.
    """
    from superset import db
    from superset.models.core import Log

    cutoff = now - timedelta(days=days)
    covered = all(
        db.session.query(Log.id).filter(*criteria).first() is not None
        for criteria in (
            (Log.dttm < cutoff,),
            (
                Log.dttm >= now - _LOG_SILENCE,
                # This task writes its own rows whatever EVENT_LOGGER is.
                Log.action.notin_([NOTICE_ACTION, REMOVAL_ACTION]),
            ),
        )
    )
    db.session.commit()  # pylint: disable=consider-using-transaction
    return covered


def _still(
    user_id: int, decision: str, now: datetime, options: dict[str, Any]
) -> Any | None:
    """Return the locked user if a fresh plan still makes the same decision.

    Earlier users took time, and the user may have logged in, been given an
    excluded role or become the last active administrator since the plan was
    made. The row stays locked until the caller commits or rolls back, which it
    must do in either case.
    """
    from superset import db

    # Rows loaded for earlier users would hide what changed since.
    db.session.expire_all()
    user = db.session.get(security_manager.user_model, user_id, with_for_update=True)
    if user is None:
        return None
    records = _load_users(now, options["days"], [user_id])
    for record in records:
        _check_protected(record, now, options["days"])
    if user_id not in getattr(plan(records, now=now, **options), decision):
        logger.warning(
            "user_inactivity: user id=%s changed during the run, skipped", user_id
        )
        return None
    return user


def _notify(days_left: dict[int, int], now: datetime, options: dict[str, Any]) -> int:
    """Email each user; a notice is recorded only after its email was sent.

    :param days_left: user id to the days left before the removal.
    """
    from superset import db
    from superset.models.core import Log
    from superset.utils.core import send_email_smtp

    config = current_app.config
    done = 0
    for user_id, left in days_left.items():
        subject, body = notice_email(
            options["days"],
            left,
            config["WEBDRIVER_BASEURL_USER_FRIENDLY"],
            options["kept_role"],
        )
        # Taken before the check: use while the email is being sent is newer than
        # the notice, so it starts a new window with a new warning.
        noticed = naive_utcnow()
        user = _still(user_id, "notify", now, options)
        email = user.email if user is not None else None
        # Do not hold the row lock while talking to the mail server.
        db.session.rollback()  # pylint: disable=consider-using-transaction
        if email is None:
            continue
        try:
            send_email_smtp(email, subject, body, config)
        except Exception as ex:  # pylint: disable=broad-except
            # The exception text can carry the address: log its type only.
            logger.warning(
                "user_inactivity: notice to user id=%s failed (%s), retried on "
                "the next run",
                user_id,
                type(ex).__name__,
            )
            continue
        db.session.add(Log(action=NOTICE_ACTION, user_id=user_id, dttm=noticed))
        db.session.commit()  # pylint: disable=consider-using-transaction
        done += 1
        logger.warning("user_inactivity: notified user id=%s", user_id)
    return done


def _remove(user_ids: Collection[int], now: datetime, options: dict[str, Any]) -> int:
    """Remove access one transaction at a time; earlier ones stay committed."""
    from superset import db
    from superset.daos.user import UserDAO
    from superset.models.core import Log

    kept_role = options["kept_role"]
    done = 0
    for user_id in user_ids:
        user = _still(user_id, "remove", now, options)
        if user is None:
            db.session.rollback()  # pylint: disable=consider-using-transaction
            continue
        try:
            if kept_role is None:
                # Reports the user solely ran would fail on every run once
                # inactive.
                UserDAO.deactivate_orphaned_report_schedules(user)
                user.active = False
            else:
                # Groups grant roles too, so they go with the roles.
                user.roles = [security_manager.find_role(kept_role)]
                user.groups = []
            # commit=False: the change and its Action Log row commit together.
            if security_manager.update_user(user, commit=False) is False:
                raise RuntimeError(f"update failed for user id={user_id}")
            db.session.add(Log(action=REMOVAL_ACTION, user_id=user_id))
        except Exception:
            db.session.rollback()  # pylint: disable=consider-using-transaction
            raise
        db.session.commit()  # pylint: disable=consider-using-transaction
        done += 1
        logger.warning("user_inactivity: removed access of user id=%s", user_id)
    return done


def _options(config: Any) -> dict[str, Any] | str:
    """Read the settings; a string is the reason they cannot be used."""
    days = int(config["USER_INACTIVITY_DAYS"])
    notice_days = [
        int(d) for d in config.get("USER_INACTIVITY_NOTICE_DAYS", [14, 7, 1])
    ]
    kept_role = config.get("USER_INACTIVITY_ROLE")
    excluded_roles = config.get("USER_INACTIVITY_EXCLUDED_ROLES", ["Admin"])
    if days <= 0:
        return "USER_INACTIVITY_DAYS must be positive"
    if not notice_days or min(notice_days) < 1:
        return "USER_INACTIVITY_NOTICE_DAYS must list at least one day, each 1 or more"
    # A notice is only looked for inside the window.
    if max(notice_days) >= days:
        return "USER_INACTIVITY_NOTICE_DAYS must be shorter than USER_INACTIVITY_DAYS"
    if kept_role is not None and security_manager.find_role(kept_role) is None:
        return f"USER_INACTIVITY_ROLE names a role that does not exist: {kept_role}"
    # The kept role replaces the user's roles, so it must never be a privileged one.
    if kept_role is not None and kept_role.lower() in {
        role.lower() for role in (*excluded_roles, config["AUTH_ROLE_ADMIN"])
    }:
        return (
            "USER_INACTIVITY_ROLE must not be the admin role or one of "
            f"USER_INACTIVITY_EXCLUDED_ROLES: {kept_role}"
        )
    return {
        "days": days,
        "notice_days": notice_days,
        "max_per_run": int(config.get("USER_INACTIVITY_MAX_PER_RUN", 10)),
        "excluded_roles": excluded_roles,
        "kept_role": kept_role,
    }


def _aborted(reason: str) -> dict[str, Any]:
    logger.error("user_inactivity: aborted: %s", reason)
    stats_logger_manager.instance.incr(f"{_METRIC_PREFIX}.aborted")
    return {"aborted": 1, "reason": reason}


@celery_app.task(name="users.inactivity")
def review_inactive_users() -> dict[str, Any]:
    """Celery entry point. Returns counts; never raises so beat keeps firing."""
    try:

        config = current_app.config
        if config.get("USER_INACTIVITY_DAYS") is None:
            logger.info("user_inactivity: USER_INACTIVITY_DAYS is not set")
            return {"skipped": 1}
        options = _options(config)
        if isinstance(options, str):
            return _aborted(options)

        # Naive UTC, as the Action Log.
        now = naive_utcnow()
        decision = plan(_read_users(now, options["days"]), now=now, **options)
        if (decision.notify or decision.remove) and not _action_log_covers(
            now, options["days"]
        ):
            return _aborted(
                "the Action Log does not go back USER_INACTIVITY_DAYS days or has "
                "no recent rows, so recent use cannot be ruled out; check "
                "EVENT_LOGGER and the prune_logs retention"
            )
        dry_run: bool = bool(config.get("USER_INACTIVITY_DRY_RUN", True))
        # Ids only: emails and names stay out of the logs.
        if decision.abort:
            if dry_run:
                logger.warning(
                    "user_inactivity: dry run, over-limit candidate ids: notify "
                    "%s, remove %s",
                    list(decision.notify),
                    decision.remove,
                )
            return _aborted(decision.abort)
        if decision.excluded:
            logger.warning(
                "user_inactivity: inactive service accounts, the last active "
                "administrator, and inactive users with an excluded role or no "
                "email need manual review: %s",
                decision.excluded,
            )
        notified = removed = 0
        if dry_run:
            logger.warning(
                "user_inactivity: dry run, would notify user ids %s and remove "
                "access of user ids %s",
                list(decision.notify),
                decision.remove,
            )
        else:
            # Overlapping runs would each email the same users.
            try:
                with DistributedLock(namespace=_METRIC_PREFIX, ttl_seconds=600):
                    notified = _notify(decision.notify, now, options)
                    removed = _remove(decision.remove, now, options)
            except LockAlreadyHeldException:
                logger.warning("user_inactivity: another run is applying")
                return {"skipped": 1}
        stats_logger_manager.instance.gauge(f"{_METRIC_PREFIX}.notified", notified)
        stats_logger_manager.instance.gauge(f"{_METRIC_PREFIX}.removed", removed)
        return {
            "dry_run": dry_run,
            "to_notify": len(decision.notify),
            "to_remove": len(decision.remove),
            "waiting": len(decision.waiting),
            "excluded": len(decision.excluded),
            "notified": notified,
            "removed": removed,
        }
    except Exception:  # pylint: disable=broad-except
        logger.exception("user_inactivity: task failed")
        stats_logger_manager.instance.incr(f"{_METRIC_PREFIX}.failed")
        return {"failed": 1}
