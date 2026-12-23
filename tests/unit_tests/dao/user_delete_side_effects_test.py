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
What a user delete does to the things that depended on that user: the alerts
and reports it executed, and the guards that refuse a delete the deployment
could not recover from.
"""

from __future__ import annotations

import sqlite3
from typing import Any
from unittest.mock import patch

import pytest
from flask import current_app
from flask_appbuilder.security.sqla.models import Role, User
from sqlalchemy import event, update
from sqlalchemy.dialects import postgresql

from superset import db
from superset.daos.user import UserDAO, UserDeletionBlockedError
from superset.reports.models import ReportSchedule, ReportScheduleType
from superset.subjects.sync import sync_user_subject
from superset.tasks.types import ExecutorType, FixedExecutor
from superset.utils.core import override_user
from tests.unit_tests.fixtures.common import after_each  # noqa: F401


def _make_user(username: str, *roles: Role, active: bool = True) -> User:
    user = User(
        first_name="Test",
        last_name="User",
        email=f"{username}@example.org",
        username=username,
        active=active,
        roles=list(roles),
    )
    db.session.add(user)
    db.session.flush()
    sync_user_subject(user)
    db.session.flush()
    return user


def _subject(user: User) -> Any:
    from superset.subjects.models import Subject

    return db.session.query(Subject).filter_by(user_id=user.id).one()


def _schedule(
    name: str,
    *,
    creator: User,
    modifier: User,
    editors: list[User],
    schedule_type: str = ReportScheduleType.REPORT,
    **columns: Any,
) -> ReportSchedule:
    schedule = ReportSchedule(
        type=schedule_type,
        name=name,
        crontab="0 9 * * *",
        active=True,
        created_by_fk=creator.id,
        changed_by_fk=modifier.id,
        **columns,
    )
    db.session.add(schedule)
    db.session.flush()
    schedule.editors = [_subject(u) for u in editors]
    db.session.flush()
    return schedule


def _active(schedule_id: int) -> bool:
    db.session.expire_all()
    return db.session.get(ReportSchedule, schedule_id).active


def _delete(user: User) -> None:
    UserDAO.delete([user])
    db.session.flush()


# --------------------------------------------------------------------------
# Alerts and reports
# --------------------------------------------------------------------------


def _executors(*executors: Any) -> Any:
    return patch.dict(current_app.config, {"ALERT_REPORTS_EXECUTORS": list(executors)})


def test_report_with_no_executor_left_is_deactivated(after_each: None) -> None:  # noqa: F811
    leaver = _make_user("leaver")
    schedule = _schedule(
        "only the leaver", creator=leaver, modifier=leaver, editors=[leaver]
    )
    with _executors(ExecutorType.EDITOR):
        _delete(leaver)
    assert _active(schedule.id) is False


def test_report_that_still_resolves_an_executor_stays_active(
    after_each: None,  # noqa: F811
) -> None:
    leaver = _make_user("leaver")
    colleague = _make_user("colleague")
    # The leaver made the last change; the editor resolution falls back to the
    # creator, who is still an editor.
    schedule = _schedule(
        "shared", creator=colleague, modifier=leaver, editors=[leaver, colleague]
    )
    with _executors(ExecutorType.EDITOR):
        _delete(leaver)
    assert _active(schedule.id) is True


@pytest.mark.parametrize(
    "executor, who",
    [
        (ExecutorType.CREATOR, "creator"),
        (ExecutorType.MODIFIER, "modifier"),
        (ExecutorType.CREATOR_EDITOR, "creator"),
        (ExecutorType.MODIFIER_EDITOR, "modifier"),
    ],
)
def test_each_executor_type_notices_the_deleted_user(
    executor: ExecutorType,
    who: str,
    after_each: None,  # noqa: F811
) -> None:
    leaver = _make_user("leaver")
    colleague = _make_user("colleague")
    roles = {"creator": colleague, "modifier": colleague, who: leaver}
    schedule = _schedule(
        "report",
        creator=roles["creator"],
        modifier=roles["modifier"],
        editors=[leaver, colleague],
    )
    with _executors(executor):
        _delete(leaver)
    assert _active(schedule.id) is False


def test_unrelated_and_already_inactive_reports_are_left_alone(
    after_each: None,  # noqa: F811
) -> None:
    leaver = _make_user("leaver")
    colleague = _make_user("colleague")
    unrelated = _schedule(
        "unrelated", creator=colleague, modifier=colleague, editors=[colleague]
    )
    inactive = _schedule("inactive", creator=leaver, modifier=leaver, editors=[leaver])
    inactive.active = False
    db.session.flush()
    with _executors(ExecutorType.EDITOR):
        _delete(leaver)
    assert _active(unrelated.id) is True
    assert _active(inactive.id) is False


def _dynamic_executor() -> Any:
    return patch("superset.reports.utils.is_feature_enabled", return_value=True)


def test_report_run_as_the_deleted_user_is_deactivated(after_each: None) -> None:  # noqa: F811
    leaver = _make_user("leaver")
    colleague = _make_user("colleague")
    schedule = _schedule(
        "run as leaver",
        creator=colleague,
        modifier=colleague,
        editors=[colleague],
        run_as_type=ExecutorType.FIXED_USER,
        run_as_fk=leaver.id,
    )
    with _dynamic_executor(), _executors(ExecutorType.EDITOR):
        _delete(leaver)
    assert _active(schedule.id) is False


def test_report_run_as_someone_else_stays_active(after_each: None) -> None:  # noqa: F811
    leaver = _make_user("leaver")
    colleague = _make_user("colleague")
    schedule = _schedule(
        "run as colleague",
        creator=leaver,
        modifier=leaver,
        editors=[leaver],
        run_as_type=ExecutorType.FIXED_USER,
        run_as_fk=colleague.id,
    )
    with _dynamic_executor(), _executors(ExecutorType.EDITOR):
        _delete(leaver)
    assert _active(schedule.id) is True


def test_alert_whose_query_ran_as_the_deleted_user_is_deactivated(
    after_each: None,  # noqa: F811
) -> None:
    leaver = _make_user("leaver")
    colleague = _make_user("colleague")
    schedule = _schedule(
        "alert",
        schedule_type=ReportScheduleType.ALERT,
        creator=colleague,
        modifier=colleague,
        editors=[colleague],
        run_as_type=ExecutorType.FIXED_USER,
        run_as_fk=colleague.id,
        run_alert_query_as_type=ExecutorType.FIXED_USER,
        run_alert_query_as_fk=leaver.id,
    )
    with _dynamic_executor(), _executors(ExecutorType.EDITOR):
        _delete(leaver)
    assert _active(schedule.id) is False


def test_report_shared_by_two_users_deleted_together_is_deactivated(
    after_each: None,  # noqa: F811
) -> None:
    creator = _make_user("creator")
    modifier = _make_user("modifier")
    schedule = _schedule(
        "shared", creator=creator, modifier=modifier, editors=[creator, modifier]
    )
    with _executors(ExecutorType.CREATOR, ExecutorType.MODIFIER):
        UserDAO.delete([creator, modifier])
        db.session.flush()
    assert schedule.active is False
    assert _active(schedule.id) is False


def test_deactivating_many_reports_stays_within_the_bind_parameter_limit(
    after_each: None,  # noqa: F811
) -> None:
    leaver = _make_user("leaver")
    schedules = [
        _schedule(f"report {i}", creator=leaver, modifier=leaver, editors=[leaver])
        for i in range(12)
    ]
    sqlite_connection = db.session.connection().connection.driver_connection
    default_limit = sqlite_connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    sqlite_connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 10)
    try:
        with (
            patch("superset.daos.user._IN_CLAUSE_BATCH_SIZE", 5),
            _executors(ExecutorType.EDITOR),
        ):
            _delete(leaver)
    finally:
        sqlite_connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, default_limit)
    assert not any(_active(schedule.id) for schedule in schedules)


def test_deactivating_a_report_keeps_its_last_modifier(
    after_each: None,  # noqa: F811
) -> None:
    deleting_admin = _make_user("admin", _admin_role())
    leaver = _make_user("leaver")
    colleague = _make_user("colleague")
    schedule = _schedule(
        "created by the leaver",
        creator=leaver,
        modifier=colleague,
        editors=[leaver],
    )
    changed_on = schedule.changed_on
    with override_user(deleting_admin), _executors(ExecutorType.CREATOR):
        _delete(leaver)
    assert _active(schedule.id) is False
    schedule = db.session.get(ReportSchedule, schedule.id)
    assert schedule.changed_by_fk == colleague.id
    assert schedule.changed_on == changed_on


# --------------------------------------------------------------------------
# Guards
# --------------------------------------------------------------------------


def _admin_role() -> Role:
    name = current_app.config["AUTH_ROLE_ADMIN"]
    role = db.session.query(Role).filter_by(name=name).one_or_none()
    if role is None:
        role = Role(name=name)
        db.session.add(role)
        db.session.flush()
    return role


def test_a_user_cannot_delete_their_own_account(after_each: None) -> None:  # noqa: F811
    admin = _make_user("admin", _admin_role())
    _make_user("other_admin", _admin_role())
    with (
        patch("superset.utils.core.get_user_id", return_value=admin.id),
        pytest.raises(UserDeletionBlockedError, match="own account"),
    ):
        _delete(admin)


def test_the_last_active_admin_cannot_be_deleted(after_each: None) -> None:  # noqa: F811
    admin = _make_user("admin", _admin_role())
    _make_user("inactive_admin", _admin_role(), active=False)
    _make_user("not_an_admin")
    with pytest.raises(UserDeletionBlockedError, match="administrator"):
        _delete(admin)
    assert db.session.get(User, admin.id) is not None


def test_an_admin_can_be_deleted_while_another_remains(after_each: None) -> None:  # noqa: F811
    admin = _make_user("admin", _admin_role())
    _make_user("other_admin", _admin_role())
    admin_id = admin.id
    _delete(admin)
    assert db.session.get(User, admin_id) is None


def test_deleting_every_admin_in_one_call_is_refused(after_each: None) -> None:  # noqa: F811
    first = _make_user("admin", _admin_role())
    second = _make_user("other_admin", _admin_role())
    with pytest.raises(UserDeletionBlockedError, match="administrator"):
        UserDAO.delete([first, second])


def test_an_inactive_admin_can_be_deleted_when_no_active_admin_is_left(
    after_each: None,  # noqa: F811
) -> None:
    inactive_admin = _make_user("inactive_admin", _admin_role(), active=False)
    inactive_admin_id = inactive_admin.id
    _delete(inactive_admin)
    assert db.session.get(User, inactive_admin_id) is None


def test_deleting_an_inactive_admin_still_takes_the_admin_role_lock(
    after_each: None,  # noqa: F811
) -> None:
    _make_user("admin", _admin_role())
    inactive_admin = _make_user("inactive_admin", _admin_role(), active=False)
    statements: list[str] = []

    def record(state: Any) -> None:
        statements.append(str(state.statement.compile(dialect=postgresql.dialect())))

    session = db.session()
    event.listen(session, "do_orm_execute", record)
    try:
        _delete(inactive_admin)
    finally:
        event.remove(session, "do_orm_execute", record)
    assert any(
        "FROM ab_role" in sql and "FOR NO KEY UPDATE" in sql for sql in statements
    )


def test_deleting_the_last_active_admin_with_an_inactive_one_is_refused(
    after_each: None,  # noqa: F811
) -> None:
    admin = _make_user("admin", _admin_role())
    inactive_admin = _make_user("inactive_admin", _admin_role(), active=False)
    with pytest.raises(UserDeletionBlockedError, match="administrator"):
        UserDAO.delete([inactive_admin, admin])


def test_an_admin_reactivated_after_it_was_loaded_is_not_deleted(
    after_each: None,  # noqa: F811
) -> None:
    inactive_admin = _make_user("inactive_admin", _admin_role(), active=False)
    # Another request reactivates the account after this one loaded it, so
    # the loaded object still says inactive. It is now the only active admin.
    db.session.execute(
        update(User.__table__)
        .where(User.__table__.c.id == inactive_admin.id)
        .values(active=True)
    )
    assert inactive_admin.active is False
    with pytest.raises(UserDeletionBlockedError, match="changed"):
        _delete(inactive_admin)


@pytest.mark.parametrize(
    "setting",
    ["ALERT_REPORTS_EXECUTORS", "THUMBNAIL_EXECUTORS", "CACHE_WARMUP_EXECUTORS"],
)
def test_a_configured_fixed_executor_cannot_be_deleted(
    setting: str,
    after_each: None,  # noqa: F811
) -> None:
    service = _make_user("svc")
    with (
        patch.dict(current_app.config, {setting: [FixedExecutor(service.username)]}),
        pytest.raises(UserDeletionBlockedError, match=setting),
    ):
        _delete(service)
