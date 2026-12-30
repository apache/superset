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
from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

from flask import current_app
from flask_appbuilder import Model
from flask_appbuilder.security.sqla.models import (
    assoc_group_role,
    assoc_user_group,
    assoc_user_role,
    Role,
    User,
)
from flask_babel import gettext as _
from sqlalchemy import Column, delete, ForeignKey, or_, select, Table, update

from superset.daos.base import BaseDAO
from superset.extensions import db, security_manager
from superset.models.user_attributes import UserAttribute

logger = logging.getLogger(__name__)

# Settings whose executors may name a fixed user account.
_FIXED_EXECUTOR_SETTINGS = (
    "ALERT_REPORTS_EXECUTORS",
    "THUMBNAIL_EXECUTORS",
    "CACHE_WARMUP_EXECUTORS",
)


class UserDeletionBlockedError(Exception):
    """The user cannot be deleted right now; the message says what to change."""


# What happens to a row that references a user when that user is deleted.
#
# * personal state: the user's own rows (favorites, SQL Lab tabs, ...) are
#   deleted along with the user.
# * audit: "who did this" references (``created_by``, ``changed_by``, logs,
#   query history, the owner of a saved query) are cleared. The row itself is
#   kept.
#
# Classified references are always handled in the application. A foreign key
# that is not classified must declare ``ON DELETE CASCADE`` / ``SET NULL`` and
# is then left to the database; ``test_every_user_reference_is_classified``
# fails when a new foreign key to the user table has neither.
PERSONAL_STATE = "personal_state"
AUDIT = "audit"

_AUDIT_COLUMN_NAMES = frozenset({"created_by_fk", "changed_by_fk", "last_saved_by_fk"})
_AUDIT_TABLE_COLUMNS = frozenset(
    {("logs", "user_id"), ("query", "user_id"), ("saved_query", "user_id")}
)
_PERSONAL_STATE_TABLE_COLUMNS = frozenset(
    {
        ("favstar", "user_id"),
        ("tab_state", "user_id"),
        ("user_attribute", "user_id"),
        ("user_favorite_tag", "user_id"),
    }
)
_SELF_REFERENCE_COLUMNS = ("created_by_fk", "changed_by_fk")


def classify_user_reference(table_name: str, column_name: str) -> str | None:
    """Return how a foreign key to the user table is treated on user delete."""
    if column_name in _AUDIT_COLUMN_NAMES or (
        (table_name, column_name) in _AUDIT_TABLE_COLUMNS
    ):
        return AUDIT
    if (table_name, column_name) in _PERSONAL_STATE_TABLE_COLUMNS:
        return PERSONAL_STATE
    return None


def user_foreign_keys(user_table: Table) -> Iterator[ForeignKey]:
    """Yield every foreign key in the metadata that points at ``user_table``."""
    for table in Model.metadata.tables.values():
        for foreign_key in table.foreign_keys:
            if foreign_key.column.table is user_table:
                yield foreign_key


_IN_CLAUSE_BATCH_SIZE = 500


def _update_keeping_audit_columns(
    table: Table, whereclause: Any, values: dict[str, Any]
) -> None:
    """
    Run ``UPDATE table SET values WHERE whereclause`` without stamping the row.

    A plain UPDATE would fire the ``onupdate`` default of the audit columns
    (``changed_on``, ``changed_by_fk``), making every touched row look as if
    the current user had just edited it. Set those columns to themselves to
    keep their values.
    """
    keep: dict[str, Any] = {
        c.name: c
        for c in table.columns
        if c.name not in values and c.onupdate is not None
    }
    db.session.execute(update(table).where(whereclause).values({**keep, **values}))


class UserDAO(BaseDAO[User]):
    @staticmethod
    def get_by_id(user_id: int) -> User:
        return db.session.query(security_manager.user_model).filter_by(id=user_id).one()

    @staticmethod
    def set_avatar_url(user: User, url: str) -> None:
        if user.extra_attributes:
            user.extra_attributes[0].avatar_url = url
        else:
            attrs = UserAttribute(avatar_url=url, user_id=user.id)
            user.extra_attributes = [attrs]
            db.session.add(attrs)

    @classmethod
    def create(
        cls,
        item: User | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> User:
        user = super().create(item=item, attributes=attributes)
        db.session.flush()
        cls._sync_subject(user)
        return user

    @classmethod
    def update(
        cls,
        item: User | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> User:
        user = super().update(item=item, attributes=attributes)
        cls._sync_subject(user)
        return user

    @classmethod
    def delete(cls, items: list[User]) -> None:
        for item in items:
            cls.check_can_delete(item, together_with=items)
        for item in items:
            cls.prepare_delete(item)
        super().delete(items)

    @classmethod
    def check_can_delete(
        cls, user: User, together_with: list[User] | None = None
    ) -> None:
        """
        Refuse a delete the deployment could not recover from.

        :param together_with: the users deleted in the same call, so that
            deleting every administrator at once is caught too
        :raises UserDeletionBlockedError: with the reason
        """
        from superset.utils.core import get_user_id

        if get_user_id() == user.id:
            raise UserDeletionBlockedError(_("You cannot delete your own account."))
        cls.check_can_remove(user, together_with=together_with)

    @classmethod
    def check_can_remove(
        cls, user: User, together_with: list[User] | None = None
    ) -> None:
        """
        Refuse to delete or deactivate a service account or the last active
        administrator.

        Locks the admin role row until the transaction ends; commit or roll
        back to release it.

        :param together_with: the users removed in the same call, so that
            removing every administrator at once is caught too
        :raises UserDeletionBlockedError: with the reason
        """
        # Flask-AppBuilder finds users case-insensitively unless
        # AUTH_USERNAME_CI is off, so "Admin" in a setting means "admin".
        case_insensitive = current_app.config.get("AUTH_USERNAME_CI", True)

        def fold(username: str) -> str:
            return username.lower() if case_insensitive else username

        for setting, username in cls.service_accounts():
            if fold(username) == fold(user.username):
                raise UserDeletionBlockedError(
                    _(
                        "%(username)s is named in %(setting)s; change that "
                        "setting before deleting the account.",
                        username=user.username,
                        setting=setting,
                    )
                )
        admin_role_name = current_app.config["AUTH_ROLE_ADMIN"]
        # Every user delete locks the admin role row for the rest of its
        # transaction, so user deletes take turns. Two deletes of users who
        # reference each other (each last changed the other's account, or a
        # dashboard the other created) would otherwise lock those rows in
        # opposite order and deadlock. The lock also keeps two deletes of the
        # last two administrators from both passing the check below. On
        # PostgreSQL, key_share (FOR NO KEY UPDATE) still lets the role be
        # granted meanwhile. MySQL takes a plain FOR UPDATE instead, so granting
        # the role waits for the delete, and can deadlock with it when the
        # deleted user created or last changed the grantee's account.
        db.session.query(Role).filter_by(name=admin_role_name).with_for_update(
            key_share=True
        ).one_or_none()
        # Roles can come from the user's groups as well as directly.
        user_roles = security_manager.get_user_roles(user)
        if admin_role_name not in {role.name for role in user_roles}:
            return
        if not user.active:
            # Deleting an inactive user does not change how many active
            # administrators there are.
            return
        leaving = {u.id for u in together_with or ()} | {user.id}
        direct_admins = (
            select(assoc_user_role.c.user_id)
            .join(Role, Role.id == assoc_user_role.c.role_id)
            .where(Role.name == admin_role_name)
        )
        group_admins = (
            select(assoc_user_group.c.user_id)
            .join(
                assoc_group_role,
                assoc_group_role.c.group_id == assoc_user_group.c.group_id,
            )
            .join(Role, Role.id == assoc_group_role.c.role_id)
            .where(Role.name == admin_role_name)
        )
        # A locking read sees rows committed while this delete waited for the
        # lock above. A plain read would not under REPEATABLE READ, and would
        # still count an administrator another delete has just removed.
        another_admin = (
            db.session.query(User.id)
            .filter(
                User.active.is_(True),
                User.id.notin_(leaving),
                or_(User.id.in_(direct_admins), User.id.in_(group_admins)),
            )
            .with_for_update(read=True)
            .first()
        )
        if another_admin is None:
            raise UserDeletionBlockedError(
                _(
                    "Superset needs at least one active administrator, and "
                    "this is the last one."
                )
            )

    @staticmethod
    def service_accounts() -> Iterator[tuple[str, str]]:
        """Yield ``(setting, username)`` for each account Superset runs work as."""
        from superset.tasks.types import FixedExecutor

        for setting in _FIXED_EXECUTOR_SETTINGS:
            for executor in current_app.config.get(setting) or []:
                if isinstance(executor, FixedExecutor):
                    yield setting, executor.username
        # The cache warm-up task logs in as this user rather than resolving an
        # executor, so CACHE_WARMUP_EXECUTORS does not cover it.
        if warmup_user := current_app.config.get("SUPERSET_CACHE_WARMUP_USER"):
            yield "SUPERSET_CACHE_WARMUP_USER", warmup_user

    @classmethod
    def prepare_delete(cls, user: User) -> None:
        """Everything that has to happen before the user row is deleted."""
        cls.deactivate_orphaned_report_schedules(user)
        cls.release_references(user)
        cls._delete_subject(user.id)

    @staticmethod
    def deactivate_orphaned_report_schedules(user: User) -> None:
        """
        Deactivate the alerts and reports that would have nobody left to run as.

        An executor is resolved from the schedule's creator, last modifier,
        editors or explicit "run as" user. Every active schedule that involves
        ``user`` is resolved again as if the user were already gone; one that
        no longer resolves to anyone would otherwise stay active and fail on
        every run.
        """
        from superset.commands.report.exceptions import (
            ReportScheduleExecutorNotFoundError,
        )
        from superset.commands.report.execute import get_executor_user
        from superset.reports.models import ReportSchedule, ReportScheduleType
        from superset.reports.utils import get_dynamic_executor
        from superset.subjects.models import report_schedule_editors, Subject

        edited = (
            db.session.query(report_schedule_editors.c.report_schedule_id)
            .join(Subject, Subject.id == report_schedule_editors.c.subject_id)
            .filter(Subject.user_id == user.id)
        )
        schedules = (
            db.session.query(ReportSchedule)
            .filter(
                ReportSchedule.active.is_(True),
                or_(
                    ReportSchedule.created_by_fk == user.id,
                    ReportSchedule.changed_by_fk == user.id,
                    ReportSchedule.run_as_fk == user.id,
                    ReportSchedule.run_alert_query_as_fk == user.id,
                    ReportSchedule.id.in_(edited),
                ),
            )
            # Lock them, in a fixed order, until the delete commits. Two users
            # who share a schedule can be deleted at the same time (two admins,
            # or two API clients, each deleting one); without the lock each
            # delete keeps the schedule active because the other user is still
            # there, and it is left with nobody to run it.
            .order_by(ReportSchedule.id)
            .with_for_update(of=ReportSchedule)
            # A schedule loaded while releasing another user deleted in the
            # same call still holds that user in its audit columns; reload it.
            .populate_existing()
            .all()
        )
        if not schedules:
            return

        def resolves(schedule: ReportSchedule) -> bool:
            executor, _ = get_executor_user(schedule)
            if executor is None:
                return False
            if schedule.type == ReportScheduleType.ALERT:
                try:
                    query_executor = get_dynamic_executor(schedule, alert_query=True)
                except ReportScheduleExecutorNotFoundError:
                    return False
                if query_executor is not None and not query_executor.is_active:
                    return False
            return True

        # The resolvers skip inactive users, which is what this user is about
        # to become. Flip the flag for the check only, without flushing it.
        was_active = user.active
        user.active = False
        try:
            with db.session.no_autoflush:
                orphaned = [s for s in schedules if not resolves(s)]
        finally:
            user.active = was_active
        if not orphaned:
            return
        # Bypass the ORM so that the audit columns keep naming the last person
        # who edited the schedule, not the one deleting the user.
        orphaned_ids = [s.id for s in orphaned]
        # Bound IN clauses for metadata databases with parameter limits.
        for offset in range(0, len(orphaned_ids), _IN_CLAUSE_BATCH_SIZE):
            _update_keeping_audit_columns(
                ReportSchedule.__table__,
                ReportSchedule.id.in_(
                    orphaned_ids[offset : offset + _IN_CLAUSE_BATCH_SIZE]
                ),
                {"active": False},
            )
        for schedule in orphaned:
            logger.info(
                "Deactivated report schedule %s: nobody left to run it "
                "once user id=%s is deleted or deactivated",
                schedule.id,
                user.id,
            )
            db.session.expire(schedule, ["active"])

    @classmethod
    def release_references(cls, user: User) -> None:
        """
        Apply the user deletion policy to every row that references ``user``.

        See the comment above ``PERSONAL_STATE`` for the policy. Must run before
        the user row is deleted.
        """
        # Lock the user row for the rest of the transaction. A request of this
        # user that is still running cannot then add a reference between the
        # cleanup below and the delete: an insert with a foreign key to this
        # row waits for the lock, and fails once the row is gone.
        active_now = (
            db.session.query(type(user).active)
            .filter_by(id=user.id)
            .with_for_update()
            .one()
            .active
        )
        # ``check_can_delete`` skips the administrator count for a user loaded
        # as inactive. If the account has been reactivated since, that skip was
        # based on old data: another administrator may have been deleted in
        # the meantime on the strength of this one being active. The row is
        # locked now, so its flag can no longer change under this delete.
        if active_now and not user.active:
            raise UserDeletionBlockedError(
                _(
                    "%(username)s was changed while it was being deleted; "
                    "reload and try again.",
                    username=user.username,
                )
            )
        # A user whose audit column points at itself cannot be ordered for
        # DELETE (``CircularDependencyError``); clear those in the loaded object.
        for column_name in _SELF_REFERENCE_COLUMNS:
            if getattr(user, column_name, None) == user.id:
                setattr(user, column_name, None)
        for foreign_key in user_foreign_keys(user.__table__):
            column = foreign_key.parent
            kind = classify_user_reference(column.table.name, column.name)
            # A classified reference is always handled here, even if the model
            # declares an ``ondelete`` rule: the rule is only what the model
            # says, and a database created by older migrations may not have it.
            if kind == PERSONAL_STATE:
                cls._delete_user_rows(column, user.id)
            elif kind == AUDIT:
                cls._clear_user_reference(column, user.id)
        db.session.flush()
        # The updates above bypass the ORM, so a relationship collection loaded
        # earlier (e.g. ``user.saved_queries``) still holds the released rows,
        # and its delete-orphan cascade would delete them along with the user.
        db.session.expire(user)

    @staticmethod
    def _delete_user_rows(column: Column[Any], user_id: int) -> None:
        # Go through the ORM where the table is mapped, so that relationship
        # cascades (e.g. ``TabState.table_schemas``) and any mapper-level
        # ``after_delete`` listener registered later still run.
        table = column.table
        mapped_class = next(
            (m.class_ for m in Model.registry.mappers if m.local_table is table),
            None,
        )
        if mapped_class is None:
            db.session.execute(delete(table).where(column == user_id))
            return
        for row in db.session.query(mapped_class).filter(column == user_id).all():
            db.session.delete(row)

    @staticmethod
    def _clear_user_reference(column: Column[Any], user_id: int) -> None:
        _update_keeping_audit_columns(
            column.table, column == user_id, {column.name: None}
        )

    @staticmethod
    def _sync_subject(user: User) -> None:
        from superset.subjects.sync import sync_user_subject

        sync_user_subject(user)

    @staticmethod
    def _delete_subject(user_id: int) -> None:
        from superset.subjects.sync import delete_user_subject

        delete_user_subject(user_id)
