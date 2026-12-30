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
"""Tests for the ``users.inactivity`` task."""

from __future__ import annotations

import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.orm.session import Session

from superset.tasks import user_inactivity as module
from superset.tasks.user_inactivity import (
    NOTICE_ACTION,
    notice_email,
    plan,
    REMOVAL_ACTION,
    UserRecord,
)

NOW = datetime(2026, 6, 30)
OPTIONS: dict[str, Any] = {
    "days": 180,
    "notice_days": [14, 7, 1],
    "max_per_run": 10,
    "excluded_roles": ["Admin"],
    "kept_role": None,
}


def ago(days: int) -> datetime:
    return NOW - timedelta(days=days)


def local(when: datetime) -> datetime:
    """A naive UTC time as Flask-AppBuilder stores it: naive server-local."""
    return when.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def record(
    user_id: int,
    last_activity: datetime | None,
    notices: Collection[datetime] = (),
    **overrides: Any,
) -> UserRecord:
    base: UserRecord = {
        "id": user_id,
        "email": f"u{user_id}@example.com",
        "active": True,
        "protected": False,
        "roles": ["Gamma"],
        "last_activity": last_activity,
        "notices": list(notices),
    }
    return {**base, **overrides}  # type: ignore[typeddict-item]


def decide(users: list[UserRecord], **overrides: Any) -> module.InactivityPlan:
    return plan(users, now=NOW, **(OPTIONS | overrides))


def test_plan_warns_from_the_first_inactive_day() -> None:
    result = decide([record(1, ago(10)), record(2, ago(179)), record(3, ago(180))])
    assert (result.notify, result.remove, result.waiting) == ({3: 14}, [], [])
    assert result.abort is None


def test_plan_removes_only_after_the_grace_period() -> None:
    result = decide(
        [
            record(1, ago(200), notices=[ago(13), ago(6), ago(0)]),
            record(2, ago(200), notices=[ago(14)]),
        ]
    )
    assert (result.notify, result.remove, result.waiting) == ({}, [2], [1])


@pytest.mark.parametrize(
    ("sent_days_ago", "notice_days", "expected"),
    [
        # The day after the first email: nothing is due yet.
        ([1], [14, 7, 1], None),
        ([7], [14, 7, 1], 7),
        ([7, 0], [14, 7, 1], None),
        ([13, 7], [14, 7, 1], 1),
        # A skipped run: one email with the days actually left, not two.
        ([9], [14, 7, 1], 5),
        ([9, 0], [14, 7, 1], None),
        # A skipped run with close reminder days: the missed ones stay missed.
        ([10], [14, 7, 6, 5, 1], 4),
        ([11, 1], [14, 7, 6, 5, 1], None),
        # A single entry means a single email.
        ([7], [14], None),
        # Every day is a countdown.
        ([1], list(range(1, 15)), 13),
    ],
)
def test_plan_sends_reminders_on_the_listed_days(
    sent_days_ago: list[int], notice_days: list[int], expected: int | None
) -> None:
    user = record(1, ago(200), notices=[ago(days) for days in sent_days_ago])
    result = decide([user], notice_days=notice_days)
    assert result.notify == ({} if expected is None else {1: expected})
    assert result.waiting == ([1] if expected is None else [])


@pytest.mark.parametrize("early", [timedelta(seconds=30), timedelta(hours=1)])
def test_plan_allows_a_run_slightly_early(early: timedelta) -> None:
    """The time emails took, or a daylight saving change, does not cost a day."""
    result = decide(
        [
            record(1, ago(200), notices=[ago(7) + early]),
            record(2, ago(200), notices=[ago(14) + early]),
        ]
    )
    assert (result.notify, result.remove) == ({1: 7}, [2])


def test_plan_gives_the_whole_grace_period_on_any_schedule() -> None:
    """Fourteen calendar days can be little more than thirteen days."""
    warned = ago(14) + timedelta(hours=23)
    reminded = [warned, ago(7) + timedelta(hours=23), ago(0)]
    result = decide([record(1, ago(200), notices=reminded)])
    assert (result.remove, result.waiting) == ([], [1])
    result = decide([record(1, ago(200), notices=[warned])])
    assert (result.notify, result.remove) == ({1: 1}, [])


def test_plan_warns_again_when_the_notice_is_older_than_the_last_use() -> None:
    """A notice the user answered by logging in does not count a second time."""
    result = decide([record(1, ago(190), notices=[ago(380)])])
    assert (result.notify, result.remove) == ({1: 14}, [])


@pytest.mark.parametrize(
    "overrides",
    [
        {"active": False},
        {"last_activity": None},
    ],
)
def test_plan_skips_users_it_cannot_judge(overrides: dict[str, Any]) -> None:
    result = decide([record(1, **({"last_activity": ago(300)} | overrides))])
    assert result == module.InactivityPlan()


@pytest.mark.parametrize(
    "overrides",
    [
        {"roles": ["Admin"]},
        {"roles": ["Gamma", "admin"]},
        {"email": " "},
        {"protected": True},
    ],
)
def test_plan_reports_users_it_must_not_touch(overrides: dict[str, Any]) -> None:
    result = decide([record(1, ago(300), notices=[ago(30)], **overrides)])
    assert result.excluded == [1]
    assert (result.notify, result.remove) == ({}, [])


# find_role ignores case on some databases, so the setting may differ in case.
@pytest.mark.parametrize("kept_role", ["Public", "public"])
def test_plan_skips_users_who_only_hold_the_kept_role(kept_role: str) -> None:
    result = decide(
        [
            record(1, ago(300), roles=["Public"]),
            record(2, ago(300), roles=[]),
            record(3, ago(300), roles=["Public", "Gamma"]),
        ],
        kept_role=kept_role,
    )
    assert result.notify == {3: 14}


def test_plan_aborts_above_the_cap() -> None:
    result = decide(
        [record(1, ago(300)), record(2, ago(300), notices=[ago(30)])], max_per_run=1
    )
    assert result.abort is not None
    assert "USER_INACTIVITY_MAX_PER_RUN" in result.abort


@pytest.mark.parametrize("kept_role", [None, "Public"])
def test_notice_email_names_the_window_and_the_link(kept_role: str | None) -> None:
    subject, body = notice_email(180, 14, "https://superset.example.com/", kept_role)
    assert subject
    assert "180 days" in body
    assert "14 days" in body
    assert '<a href="https://superset.example.com/">Superset</a>' in body
    assert ("deactivated" in body) is (kept_role is None)


def test_notice_email_on_the_last_day() -> None:
    _, body = notice_email(180, 1, "https://superset.example.com/", None)
    assert "not used 1 day from now" in body
    assert "within 1 day." in body


@contextmanager
def _no_lock(**_: Any) -> Iterator[None]:
    yield


@pytest.fixture
def users(session: Session) -> Iterator[dict[str, Any]]:
    """Two inactive users, an old Action Log row, and the roles they use."""
    from flask import current_app

    from superset import security_manager
    from superset.models.core import Log
    from superset.reports.models import ReportSchedule

    ReportSchedule.metadata.create_all(session.get_bind())
    gamma = security_manager.role_model(name="Gamma")
    public = security_manager.role_model(name="Public")
    admin = security_manager.role_model(name="Admin")
    group = security_manager.group_model(name="staff")
    alpha = security_manager.role_model(name="Alpha")
    group.roles = [alpha]
    people = [
        security_manager.user_model(
            id=uid,
            username=f"user{uid}",
            first_name="First",
            last_name="Last",
            email=f"u{uid}@example.com",
            active=True,
            created_on=local(ago(400)),
            last_login=local(ago(300)),
            roles=[gamma],
        )
        for uid in (1, 2)
    ]
    people[1].groups = [group]
    session.add_all([gamma, alpha, public, admin, group, *people])
    # The Action Log goes back further than the window and is still written to.
    session.add_all([Log(action="log", dttm=ago(days)) for days in (390, 1)])
    session.commit()

    config = current_app.config
    saved = {key: config.get(key) for key in config if key.startswith("USER_INACT")}
    config["USER_INACTIVITY_DAYS"] = 180
    config["USER_INACTIVITY_DRY_RUN"] = False
    with (
        patch.object(module, "naive_utcnow", return_value=NOW),
        patch.object(module, "DistributedLock", _no_lock),
    ):
        yield {"session": session, "model": security_manager.user_model, "log": Log}
    config.update(saved)


def _actions(env: dict[str, Any], user_id: int) -> list[str]:
    log = env["log"]
    rows = env["session"].query(log.action).filter(log.user_id == user_id).all()
    return sorted(action for (action,) in rows)


def test_load_users_reads_every_activity_signal(users: dict[str, Any]) -> None:
    session, log = users["session"], users["log"]
    session.add_all(
        [
            log(action="dashboard", user_id=1, dttm=ago(5)),
            # A notice is not use of Superset.
            log(action=NOTICE_ACTION, user_id=2, dttm=ago(3)),
            # Outside the window: neither activity nor a notice that counts.
            log(action=NOTICE_ACTION, user_id=1, dttm=ago(200)),
        ]
    )
    session.commit()

    by_id = {r["id"]: r for r in module._load_users(NOW, 180)}

    assert by_id[1]["last_activity"] == ago(5)
    assert by_id[1]["notices"] == []
    assert by_id[2]["last_activity"] == ago(300)
    assert by_id[2]["notices"] == [ago(3)]
    # Roles granted through a group are included.
    assert sorted(by_id[2]["roles"]) == ["Alpha", "Gamma"]
    assert [r["id"] for r in module._load_users(NOW, 180, [2])] == [2]


def test_load_users_counts_api_key_use(users: dict[str, Any]) -> None:
    """An account that only uses an API key never logs in."""
    from flask import current_app

    from superset import security_manager

    session = users["session"]
    session.add(
        security_manager.api_key_model(
            name="key",
            key_hash="hash",
            key_prefix="sst_",
            user_id=1,
            last_used_on=local(ago(2)),
        )
    )
    session.commit()

    with patch.dict(current_app.config, {"FAB_API_KEY_ENABLED": True}):
        by_id = {r["id"]: r for r in module._load_users(NOW, 180)}

    assert by_id[1]["last_activity"] == ago(2)
    assert by_id[2]["last_activity"] == ago(300)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
def test_local_times_are_read_as_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    """A login after a notice must not sort before it west of UTC."""
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        assert module._local_to_utc(datetime(2026, 6, 1, 20)) == datetime(2026, 6, 2, 3)
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
def test_load_users_converts_local_times(
    users: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under UTC a missing conversion would go unnoticed."""
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        users["session"].get(users["model"], 1).last_login = local(ago(2))
        users["session"].commit()
        by_id = {r["id"]: r for r in module._load_users(NOW, 180)}
    finally:
        monkeypatch.undo()
        time.tzset()

    assert by_id[1]["last_activity"] == ago(2)


def test_first_run_only_warns(users: dict[str, Any]) -> None:
    """Users already past the window still get an email and a grace period."""
    with patch("superset.utils.core.send_email_smtp") as send:
        result = module.review_inactive_users()

    assert result["notified"] == 2
    assert result["removed"] == 0
    assert sorted(call.args[0] for call in send.call_args_list) == [
        "u1@example.com",
        "u2@example.com",
    ]
    assert _actions(users, 1) == [NOTICE_ACTION]
    assert users["session"].get(users["model"], 1).active is True


def test_failed_email_records_no_notice(users: dict[str, Any]) -> None:
    def send(to: str, *args: Any, **kwargs: Any) -> None:
        if to == "u1@example.com":
            raise OSError("smtp down for u1@example.com")

    with patch("superset.utils.core.send_email_smtp", side_effect=send):
        result = module.review_inactive_users()

    assert result["notified"] == 1
    assert _actions(users, 1) == []
    assert _actions(users, 2) == [NOTICE_ACTION]


def test_use_while_the_email_is_sent_starts_a_new_window(
    users: dict[str, Any],
) -> None:
    session, log = users["session"], users["log"]
    used = NOW + timedelta(seconds=1)

    with (
        patch.object(module, "naive_utcnow", return_value=NOW) as clock,
        patch("superset.utils.core.send_email_smtp") as send_email,
    ):

        def send(to: str, *args: Any, **kwargs: Any) -> None:
            if to == "u1@example.com":
                session.add(log(action="dashboard", user_id=1, dttm=used))
                session.commit()
            # Sending took time: a clock read from here on is after the use.
            clock.return_value = used + timedelta(seconds=1)

        send_email.side_effect = send
        module.review_inactive_users()

    later = used + timedelta(days=180)
    records = [r for r in module._load_users(later, 180) if r["id"] == 1]
    result = plan(records, now=later, **OPTIONS)
    assert (result.notify, result.remove) == ({1: 14}, [])


@pytest.mark.parametrize("missing", ["old", "recent"])
def test_incomplete_action_log_aborts(users: dict[str, Any], missing: str) -> None:
    """Old rows remain after EVENT_LOGGER stops writing to the database."""
    session, log = users["session"], users["log"]
    # Rows this task writes itself do not show that actions are logged.
    _warn(users, 1)
    dttm = ago(390 if missing == "old" else 1)
    session.query(log).filter(log.action == "log", log.dttm == dttm).delete()
    session.add(
        users["model"](
            id=3,
            username="user3",
            first_name="First",
            last_name="Last",
            email="u3@example.com",
            active=True,
            created_on=local(ago(400)),
        )
    )
    session.commit()

    with patch("superset.utils.core.send_email_smtp") as send:
        result = module.review_inactive_users()

    send.assert_not_called()
    assert result["aborted"] == 1
    assert "Action Log" in result["reason"]


def _warn(env: dict[str, Any], days_ago: int) -> None:
    log = env["log"]
    env["session"].add_all(
        [log(action=NOTICE_ACTION, user_id=uid, dttm=ago(days_ago)) for uid in (1, 2)]
    )
    env["session"].commit()


def test_reminder_states_the_days_left(users: dict[str, Any]) -> None:
    _warn(users, 7)

    with patch("superset.utils.core.send_email_smtp") as send:
        result = module.review_inactive_users()

    assert (result["notified"], result["removed"]) == (2, 0)
    assert all("7 days" in call.args[2] for call in send.call_args_list)
    assert _actions(users, 1) == [NOTICE_ACTION, NOTICE_ACTION]


def test_removal_deactivates_after_the_grace_period(users: dict[str, Any]) -> None:
    _warn(users, 14)

    with patch("superset.utils.core.send_email_smtp") as send:
        result = module.review_inactive_users()

    send.assert_not_called()
    assert result["removed"] == 2
    session = users["session"]
    session.expire_all()
    assert session.get(users["model"], 1).active is False
    assert _actions(users, 1) == [NOTICE_ACTION, REMOVAL_ACTION]


def test_removal_keeps_the_account_with_one_role(users: dict[str, Any]) -> None:
    from flask import current_app

    _warn(users, 14)

    with (
        patch.dict(current_app.config, {"USER_INACTIVITY_ROLE": "Public"}),
        patch("superset.utils.core.send_email_smtp"),
    ):
        result = module.review_inactive_users()
        again = module.review_inactive_users()

    assert result["removed"] == 2
    session = users["session"]
    session.expire_all()
    user = session.get(users["model"], 2)
    assert user.active is True
    assert [role.name for role in user.roles] == ["Public"]
    assert user.groups == []
    # Nothing is left to remove, so the next run leaves the user alone.
    assert (again["to_notify"], again["to_remove"]) == (0, 0)


def test_user_who_came_back_during_the_run_is_skipped(users: dict[str, Any]) -> None:
    _warn(users, 14)
    session, log = users["session"], users["log"]
    decision = module.plan(module._load_users(NOW, 180), now=NOW, **OPTIONS)
    assert decision.remove == [1, 2]
    session.add(log(action="dashboard", user_id=2, dttm=ago(0)))
    session.commit()

    assert module._remove(decision.remove, NOW, OPTIONS) == 1

    session.expire_all()
    assert session.get(users["model"], 1).active is False
    assert session.get(users["model"], 2).active is True


def test_access_given_back_starts_a_new_window(users: dict[str, Any]) -> None:
    """The old notice must not remove a re-enabled user without a new email."""
    _warn(users, 14)
    with patch("superset.utils.core.send_email_smtp"):
        module.review_inactive_users()
    session = users["session"]
    session.expire_all()
    session.get(users["model"], 1).active = True
    session.commit()

    with patch("superset.utils.core.send_email_smtp"):
        result = module.review_inactive_users()

    assert (result["to_notify"], result["to_remove"]) == (0, 0)
    assert session.get(users["model"], 1).active is True


def test_last_administrator_is_left_alone(users: dict[str, Any]) -> None:
    """It is reported and does not use up the cap."""
    from flask import current_app

    from superset import security_manager

    _warn(users, 14)
    session = users["session"]
    session.get(users["model"], 1).roles = [security_manager.find_role("Admin")]
    session.commit()

    with (
        patch.dict(
            current_app.config,
            {"USER_INACTIVITY_EXCLUDED_ROLES": [], "USER_INACTIVITY_MAX_PER_RUN": 1},
        ),
        patch("superset.utils.core.send_email_smtp"),
    ):
        result = module.review_inactive_users()

    assert (result["excluded"], result["removed"]) == (1, 1)
    session.expire_all()
    assert session.get(users["model"], 1).active is True
    assert session.get(users["model"], 2).active is False


def test_one_of_two_inactive_administrators_is_kept(users: dict[str, Any]) -> None:
    """Both are planned: only the check right before the removal keeps the last."""
    from flask import current_app

    from superset import security_manager

    _warn(users, 14)
    session = users["session"]
    for uid in (1, 2):
        session.get(users["model"], uid).roles = [security_manager.find_role("Admin")]
    session.commit()

    with (
        patch.dict(current_app.config, {"USER_INACTIVITY_EXCLUDED_ROLES": []}),
        patch("superset.utils.core.send_email_smtp"),
    ):
        result = module.review_inactive_users()

    assert (result["to_remove"], result["removed"]) == (2, 1)
    session.expire_all()
    assert session.get(users["model"], 1).active is False
    assert session.get(users["model"], 2).active is True


def test_protection_is_checked_in_one_transaction_per_user(
    users: dict[str, Any],
) -> None:
    """The check locks rows of other administrators, so it must not add up."""
    from flask import current_app

    steps: list[Any] = []

    def protected(user: Any) -> bool:
        steps.append(user.id)
        return False

    def ended(_: Any) -> None:
        steps.append("end")

    session = users["session"]
    event.listen(session, "after_commit", ended)
    event.listen(session, "after_rollback", ended)
    try:
        with (
            patch.dict(current_app.config, {"USER_INACTIVITY_DRY_RUN": True}),
            patch.object(module, "_is_protected", side_effect=protected),
        ):
            module.review_inactive_users()
    finally:
        event.remove(session, "after_commit", ended)
        event.remove(session, "after_rollback", ended)

    assert steps[:5] == ["end", 1, "end", 2, "end"]


@pytest.mark.parametrize("reason", ["role", "email", "kept role"])
def test_protection_is_not_checked_for_users_left_alone(
    users: dict[str, Any], reason: str
) -> None:
    """The check takes locks, so it is skipped when it cannot change the result."""
    from flask import current_app

    from superset import security_manager

    session = users["session"]
    user = session.get(users["model"], 1)
    if reason == "email":
        user.email = ""
    else:
        role = "Admin" if reason == "role" else "Public"
        user.roles = [security_manager.find_role(role)]
    session.commit()

    with (
        patch.dict(
            current_app.config,
            {"USER_INACTIVITY_DRY_RUN": True, "USER_INACTIVITY_ROLE": "Public"},
        ),
        patch.object(module, "_is_protected", return_value=False) as check,
    ):
        result = module.review_inactive_users()

    assert [call.args[0].id for call in check.call_args_list] == [2]
    assert result["to_notify"] == 1
    assert result["excluded"] == (0 if reason == "kept role" else 1)


def test_dry_run_changes_nothing(users: dict[str, Any]) -> None:
    from flask import current_app

    _warn(users, 14)

    with (
        patch.dict(current_app.config, {"USER_INACTIVITY_DRY_RUN": True}),
        patch("superset.utils.core.send_email_smtp") as send,
    ):
        result = module.review_inactive_users()

    send.assert_not_called()
    assert (result["dry_run"], result["to_remove"], result["removed"]) == (True, 2, 0)
    assert users["session"].get(users["model"], 1).active is True


def test_short_action_log_aborts(users: dict[str, Any]) -> None:
    """Without logs for the whole window, recent use cannot be ruled out."""
    session, log = users["session"], users["log"]
    session.query(log).delete()
    session.add(log(action="log", dttm=ago(30)))
    session.commit()

    with patch("superset.utils.core.send_email_smtp") as send:
        result = module.review_inactive_users()

    send.assert_not_called()
    assert result["aborted"] == 1
    assert "Action Log" in result["reason"]


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"USER_INACTIVITY_DAYS": None}, {"skipped": 1}),
        ({"USER_INACTIVITY_NOTICE_DAYS": [180]}, "USER_INACTIVITY_NOTICE_DAYS"),
        ({"USER_INACTIVITY_NOTICE_DAYS": []}, "USER_INACTIVITY_NOTICE_DAYS"),
        ({"USER_INACTIVITY_NOTICE_DAYS": [7, 0]}, "USER_INACTIVITY_NOTICE_DAYS"),
        ({"USER_INACTIVITY_ROLE": "Missing"}, "USER_INACTIVITY_ROLE"),
        # Either would give inactive users more access instead of less.
        (
            {"USER_INACTIVITY_ROLE": "Admin", "USER_INACTIVITY_EXCLUDED_ROLES": []},
            "must not be the admin role",
        ),
        (
            {
                "USER_INACTIVITY_ROLE": "Alpha",
                "USER_INACTIVITY_EXCLUDED_ROLES": ["alpha"],
            },
            "must not be the admin role",
        ),
        ({"USER_INACTIVITY_MAX_PER_RUN": 1}, "USER_INACTIVITY_MAX_PER_RUN"),
    ],
)
def test_settings_that_stop_the_run(
    users: dict[str, Any], settings: dict[str, Any], expected: Any
) -> None:
    from flask import current_app

    with (
        patch.dict(current_app.config, settings),
        patch("superset.utils.core.send_email_smtp") as send,
    ):
        result = module.review_inactive_users()

    send.assert_not_called()
    if isinstance(expected, dict):
        assert result == expected
    else:
        assert result["aborted"] == 1
        assert expected in result["reason"]


def test_task_never_raises(users: dict[str, Any]) -> None:
    stats = MagicMock()
    with (
        patch.object(module, "_load_users", side_effect=RuntimeError("boom")),
        patch.object(module, "stats_logger_manager", stats),
    ):
        assert module.review_inactive_users() == {"failed": 1}
    stats.instance.incr.assert_called_once_with("user_inactivity.failed")
