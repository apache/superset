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
"""Unit tests for ``superset.tasks.user_deprovisioning``."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from superset.tasks import user_deprovisioning as module
from superset.tasks.user_deprovisioning import deprovision_users, plan


def user(uid: int, **kwargs: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": uid,
        "username": f"user{uid}",
        "email": f"u{uid}@example.com",
        "active": True,
        "roles": ["Gamma"],
    }
    return base | kwargs


def run_plan(users: list[dict[str, Any]], status: Any, **kwargs: Any) -> Any:
    options: dict[str, Any] = {
        "max_per_run": 10,
        "min_match_ratio": 0.8,
        "excluded_roles": ["Admin"],
    }
    return plan(users, status, **(options | kwargs))  # type: ignore[arg-type]


def test_provider_deprovisioned_users_are_targeted() -> None:
    users = [user(1), user(2), user(3)]
    result = run_plan(
        users,
        {"u1@example.com": True, "u2@example.com": False, "u3@example.com": False},
    )
    assert result.deactivate == [1]
    assert result.abort is None


def test_email_match_is_case_insensitive() -> None:
    users = [user(1, email="Alice@Example.com")]
    assert run_plan(users, {"alice@example.COM": True}).deactivate == [1]


def test_users_without_email_are_never_matched() -> None:
    users = [user(1, email=" "), user(2)]
    status = {"": True, "u2@example.com": False}
    assert run_plan(users, status, min_match_ratio=0.5).deactivate == []


def test_load_users_reads_roles_granted_through_groups() -> None:
    row = MagicMock(id=1, username="alice", email="a@example.com", active=True)
    row.roles = []
    group_role = MagicMock()
    group_role.name = "Admin"
    with (
        patch.object(module, "security_manager", new=MagicMock()) as sm,
        patch("superset.db") as db,
    ):
        sm.get_user_roles.return_value = [group_role]
        db.session.query.return_value.all.return_value = [row]
        users = module._load_users()
    assert users[0]["roles"] == ["Admin"]
    sm.get_user_roles.assert_called_once_with(row)
    # Ends the read transaction after the query, not before it.
    calls = [name for name, *_ in db.session.mock_calls]
    assert calls[-1] == "commit"
    assert calls.count("commit") == 1


def test_unknown_users_are_untouched() -> None:
    users = [user(i) for i in range(1, 11)]
    status = {f"u{i}@example.com": False for i in range(1, 10)}
    assert run_plan(users, status).deactivate == []


def test_already_inactive_users_are_skipped() -> None:
    users = [user(1, active=False), user(2)]
    result = run_plan(users, {"u1@example.com": True, "u2@example.com": False})
    assert result.deactivate == []


def test_excluded_roles_are_reported_not_deactivated() -> None:
    users = [user(1, roles=["admin"]), user(2)]
    result = run_plan(users, {"u1@example.com": True, "u2@example.com": True})
    assert result.excluded == [1]
    assert result.deactivate == [2]


def test_low_match_ratio_aborts() -> None:
    users = [user(i) for i in range(1, 6)]
    result = run_plan(users, {"u1@example.com": True})
    assert result.abort is not None
    assert "matched" in result.abort
    assert result.deactivate == []


def test_cap_aborts_without_partial_changes() -> None:
    users = [user(i) for i in range(1, 5)]
    status = {u["email"]: True for u in users}
    result = run_plan(users, status, max_per_run=3)
    assert result.abort is not None
    assert "limit" in result.abort


def test_protected_usernames_are_reported_not_deactivated() -> None:
    users = [user(1, username="Reports"), user(2)]
    result = run_plan(
        users,
        {"u1@example.com": True, "u2@example.com": True},
        protected_usernames=["reports"],
    )
    assert result.excluded == [1]
    assert result.deactivate == [2]


def test_protected_usernames_case_sensitive_when_ci_off() -> None:
    users = [user(1, username="Reports"), user(2, username="reports")]
    result = run_plan(
        users,
        {"u1@example.com": True, "u2@example.com": True},
        protected_usernames=["reports"],
        case_insensitive_usernames=False,
    )
    assert result.excluded == [2]
    assert result.deactivate == [1]


def test_admins_can_be_deactivated_but_not_the_last_one() -> None:
    admins = [user(i, roles=["Superuser"]) for i in (1, 2, 3)]
    status = {"u1@example.com": True, "u2@example.com": True, "u3@example.com": False}
    result = run_plan(admins, status, excluded_roles=[], admin_role="superuser")
    assert result.deactivate == [1, 2]

    status["u3@example.com"] = True
    result = run_plan(admins, status, excluded_roles=[], admin_role="superuser")
    assert result.deactivate == [2, 3]
    assert result.excluded == [1]


def test_no_deprovisioned_users_no_targets() -> None:
    assert run_plan([user(1)], {"u1@example.com": False}).deactivate == []


class FakeProvider:
    def statuses(self, emails: Any) -> dict[str, bool]:
        return dict.fromkeys(emails, True)


@pytest.fixture
def app() -> Iterator[Flask]:
    flask_app = Flask(__name__)
    flask_app.config.update(
        USER_DEPROVISIONING_PROVIDER=FakeProvider(),
        USER_DEPROVISIONING_MAX_PER_RUN=10,
    )
    with patch.object(module, "DistributedLock"):
        yield flask_app


def _patched(users: list[dict[str, Any]]) -> Any:
    return (
        patch.object(module, "_load_users", return_value=users),
        patch.object(module, "_apply", return_value=len(users)),
        patch.object(module, "stats_logger_manager"),
    )


def test_task_dry_run_does_not_apply(app: Flask) -> None:
    load, apply, stats = _patched([user(1)])
    with app.app_context(), load, apply as applied, stats:
        out = deprovision_users()
    assert out["dry_run"] is True
    assert out["candidates"] == 1
    assert out["deactivated"] == 0
    applied.assert_not_called()


def test_task_applies_when_dry_run_disabled(app: Flask) -> None:
    app.config["USER_DEPROVISIONING_DRY_RUN"] = False
    load, apply, stats = _patched([user(1)])
    with app.app_context(), load, apply as applied, stats:
        out = deprovision_users()
    assert applied.call_args.args[0] == [1]
    assert out["deactivated"] == 1


def test_task_protects_service_accounts_and_last_admin(app: Flask) -> None:
    from superset.tasks.types import FixedExecutor

    app.config["USER_DEPROVISIONING_DRY_RUN"] = False
    app.config["USER_DEPROVISIONING_EXCLUDED_ROLES"] = []
    app.config["AUTH_ROLE_ADMIN"] = "Superuser"
    app.config["ALERT_REPORTS_EXECUTORS"] = [FixedExecutor("user1")]
    users = [user(1), user(2, roles=["Superuser"]), user(3)]
    load, apply, stats = _patched(users)
    with app.app_context(), load, apply as applied, stats:
        out = deprovision_users()
    assert applied.call_args.args[0] == [3]
    assert out["excluded"] == 2


def test_task_skips_users_whose_roles_changed_during_the_run(app: Flask) -> None:
    app.config["USER_DEPROVISIONING_DRY_RUN"] = False
    before = [user(1), user(2)]
    after = [user(1), user(2, roles=["Admin"])]
    load = patch.object(module, "_load_users", side_effect=[before, after])
    _, apply, stats = _patched(before)
    with app.app_context(), load, apply as applied, stats:
        out = deprovision_users()
    assert applied.call_args.args[0] == [1]
    # Excluded only by the fresh plan, so it is reported for review too.
    assert out["excluded"] == 1


def test_task_aborts_when_the_fresh_plan_aborts(app: Flask) -> None:
    app.config["USER_DEPROVISIONING_DRY_RUN"] = False
    before = [user(1)]
    # Users created during the provider call are unknown to it.
    after = [user(1), *(user(i) for i in range(2, 6))]
    load = patch.object(module, "_load_users", side_effect=[before, after])
    _, apply, stats = _patched(before)
    with app.app_context(), load, apply as applied, stats:
        out = deprovision_users()
    assert out["aborted"] == 1
    applied.assert_not_called()


def test_task_skips_apply_while_another_run_holds_the_lock(app: Flask) -> None:
    app.config["USER_DEPROVISIONING_DRY_RUN"] = False
    load, apply, stats = _patched([user(1)])
    lock = patch.object(
        module, "DistributedLock", side_effect=module.LockAlreadyHeldException
    )
    with app.app_context(), load, apply as applied, stats, lock:
        assert deprovision_users() == {"skipped": 1}
    applied.assert_not_called()


def test_cap_aborts_task_without_partial_changes(app: Flask) -> None:
    app.config["USER_DEPROVISIONING_DRY_RUN"] = False
    app.config["USER_DEPROVISIONING_MAX_PER_RUN"] = 3
    load, apply, stats = _patched([user(i) for i in range(1, 5)])
    with app.app_context(), load, apply as applied, stats:
        out = deprovision_users()
    assert out["aborted"] == 1
    assert "limit" in out["reason"]
    applied.assert_not_called()


def test_dry_run_over_cap_logs_candidate_ids(
    app: Flask, caplog: pytest.LogCaptureFixture
) -> None:
    app.config["USER_DEPROVISIONING_MAX_PER_RUN"] = 3
    load, apply, stats = _patched([user(i) for i in range(1, 5)])
    with app.app_context(), load, apply, stats:
        out = deprovision_users()
    assert out["aborted"] == 1
    assert "over-limit candidate ids [1, 2, 3, 4]" in caplog.text


def test_task_without_provider_is_noop() -> None:
    with Flask(__name__).app_context():
        assert deprovision_users() == {"skipped": 1}


def test_task_provider_failure_changes_nothing(app: Flask) -> None:
    app.config["USER_DEPROVISIONING_DRY_RUN"] = False
    app.config["USER_DEPROVISIONING_PROVIDER"] = MagicMock(
        statuses=MagicMock(side_effect=RuntimeError)
    )
    load, apply, stats = _patched([user(1)])
    with app.app_context(), load, apply as applied, stats as stats_manager:
        assert deprovision_users() == {"failed": 1}
    applied.assert_not_called()
    stats_manager.instance.incr.assert_called_once_with("user_deprovisioning.failed")


OPTIONS: dict[str, Any] = {
    "max_per_run": 10,
    "min_match_ratio": 0.8,
    "excluded_roles": ["Admin"],
}


def db_user(uid: int, active: bool = True) -> MagicMock:
    row = MagicMock(id=uid, username=f"user{uid}", active=active)
    row.email = f"u{uid}@example.com"
    return row


def session_with(*rows: MagicMock) -> MagicMock:
    by_id = {row.id: row for row in rows}
    session = MagicMock()
    session.get.side_effect = lambda _model, uid, **_: by_id.get(uid)
    return session


def apply_users(*user_ids: int) -> int:
    status = {f"u{uid}@example.com": True for uid in user_ids}
    return module._apply(user_ids, status, OPTIONS)


def test_apply_deactivates_through_fab_without_its_log() -> None:
    target, gone = db_user(1), db_user(2, active=False)
    session = session_with(target, gone)
    with (
        patch.object(module, "security_manager", new=MagicMock()) as sm,
        patch("superset.db") as db,
        patch(
            "superset.daos.user.UserDAO.deactivate_orphaned_report_schedules"
        ) as orphans,
        patch("superset.daos.user.UserDAO.check_can_remove") as guard,
        patch.object(module, "event_logger", new=MagicMock()) as event_logger,
    ):
        db.session = session
        assert apply_users(1, 2, 3) == 1
    guard.assert_called_once_with(target)
    orphans.assert_called_once_with(target)
    assert target.active is False
    sm.update_user.assert_called_once_with(target, commit=False)
    session.commit.assert_called_once_with()
    event_logger.log_with_context.assert_called_once_with(
        action="user_deprovisioning_deactivate",
        log_to_statsd=False,
        include_request_data=False,
        deactivated_user_id=target.id,
    )


def test_apply_keeps_going_when_the_action_log_fails() -> None:
    first, second = db_user(1), db_user(2)
    session = session_with(first, second)
    with (
        patch.object(module, "security_manager", new=MagicMock()),
        patch("superset.db") as db,
        patch("superset.daos.user.UserDAO.deactivate_orphaned_report_schedules"),
        patch("superset.daos.user.UserDAO.check_can_remove"),
        patch.object(module, "event_logger", new=MagicMock()) as event_logger,
    ):
        event_logger.log_with_context.side_effect = RuntimeError("logs table down")
        db.session = session
        assert apply_users(1, 2) == 2
    assert first.active is False
    assert second.active is False
    assert session.commit.call_count == 2
    assert event_logger.log_with_context.call_count == 2


@pytest.mark.parametrize(
    "update_user",
    [
        {"return_value": False},
        {"side_effect": RuntimeError("update failed for user id=1")},
    ],
    ids=["returns_false", "raises"],
)
def test_apply_rolls_back_and_raises_when_update_fails(
    update_user: dict[str, Any],
) -> None:
    target = db_user(1)
    session = session_with(target)
    with (
        patch.object(module, "security_manager", new=MagicMock()) as sm,
        patch("superset.db") as db,
        patch("superset.daos.user.UserDAO.deactivate_orphaned_report_schedules"),
        patch("superset.daos.user.UserDAO.check_can_remove"),
    ):
        sm.update_user.configure_mock(**update_user)
        db.session = session
        with pytest.raises(RuntimeError, match="id=1"):
            apply_users(1)
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()


def test_apply_skips_users_the_delete_guard_protects() -> None:
    from superset.daos.user import UserDeletionBlockedError

    last_admin, other = db_user(1), db_user(2)
    session = session_with(last_admin, other)
    with (
        patch.object(module, "security_manager", new=MagicMock()) as sm,
        patch("superset.db") as db,
        patch(
            "superset.daos.user.UserDAO.deactivate_orphaned_report_schedules"
        ) as orphans,
        patch(
            "superset.daos.user.UserDAO.check_can_remove",
            side_effect=[UserDeletionBlockedError("last admin"), None],
        ),
        patch.object(module, "event_logger", new=MagicMock()),
    ):
        db.session = session
        assert apply_users(1, 2) == 1
    assert last_admin.active is True
    assert other.active is False
    orphans.assert_called_once_with(other)
    sm.update_user.assert_called_once_with(other, commit=False)
    session.rollback.assert_called_once_with()
    session.commit.assert_called_once_with()
