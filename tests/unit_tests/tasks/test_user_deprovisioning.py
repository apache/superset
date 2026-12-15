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
"""Unit tests for ``superset.tasks.user_deprovisioning`` and its providers."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from superset.tasks import user_deprovisioning as module
from superset.tasks.user_deprovisioning import deprovision_users, plan
from superset.tasks.user_deprovisioning_google import GoogleWorkspaceProvider

NOW = datetime(2026, 1, 1)


def user(uid: int, **kwargs: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": uid,
        "email": f"u{uid}@example.com",
        "active": True,
        "roles": ["Gamma"],
        "last_login": NOW,
        "created_on": NOW,
    }
    return base | kwargs


def run_plan(users: list[dict[str, Any]], status: Any = None, **kwargs: Any) -> Any:
    options: dict[str, Any] = {
        "now": NOW,
        "max_per_run": 10,
        "min_match_ratio": 0.8,
        "excluded_roles": ["Admin"],
        "inactive_days": None,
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


def test_inactivity_rule_uses_last_login_then_created_on() -> None:
    old = NOW - timedelta(days=100)
    users = [
        user(1, last_login=old),
        user(2, last_login=NOW - timedelta(days=5)),
        user(3, last_login=None, created_on=old),
        user(4, last_login=None, created_on=NOW),
    ]
    assert run_plan(users, None, inactive_days=90).deactivate == [1, 3]


def test_no_rules_no_targets() -> None:
    assert run_plan([user(1)], None).deactivate == []


@pytest.fixture
def app() -> Flask:
    flask_app = Flask(__name__)
    flask_app.config.update(
        USER_DEPROVISIONING_PROVIDER=lambda emails: dict.fromkeys(emails, True),
        USER_DEPROVISIONING_MAX_PER_RUN=10,
    )
    return flask_app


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
    applied.assert_called_once_with([1])
    assert out["deactivated"] == 1


def test_task_without_rules_is_noop() -> None:
    with Flask(__name__).app_context():
        assert deprovision_users() == {"skipped": 1}


def test_task_provider_failure_changes_nothing(app: Flask) -> None:
    app.config["USER_DEPROVISIONING_DRY_RUN"] = False
    app.config["USER_DEPROVISIONING_PROVIDER"] = MagicMock(side_effect=RuntimeError)
    load, apply, stats = _patched([user(1)])
    with app.app_context(), load, apply as applied, stats:
        assert deprovision_users() == {"failed": 1}
    applied.assert_not_called()


def _google_response(body: dict[str, Any]) -> MagicMock:
    response = MagicMock()
    response.json.return_value = body
    return response


def test_google_provider_pagination_and_mapping() -> None:
    pages = [
        _google_response(
            {
                "users": [
                    {"primaryEmail": "a@example.com", "suspended": True},
                    {"primaryEmail": "b@example.com", "archived": True},
                ],
                "nextPageToken": "t",
            }
        ),
        _google_response(
            {
                "users": [
                    {
                        "primaryEmail": "c@example.com",
                        "aliases": ["C.Alias@example.com"],
                    }
                ]
            }
        ),
    ]
    session = MagicMock()
    session.get.side_effect = pages
    provider = GoogleWorkspaceProvider({}, ["example.com"])
    with patch.object(provider, "_session", return_value=session):
        status = provider(
            [
                "a@example.com",
                "b@example.com",
                "c.alias@example.com",
                "gone@example.com",
                "x@other.org",
            ]
        )
    assert status == {
        "a@example.com": True,
        "b@example.com": True,
        "c.alias@example.com": False,
        "gone@example.com": True,
    }
    assert session.get.call_args_list[1].kwargs["params"]["pageToken"] == "t"


def test_google_provider_empty_directory_raises() -> None:
    session = MagicMock()
    session.get.return_value = _google_response({})
    provider = GoogleWorkspaceProvider({}, ["example.com"])
    with patch.object(provider, "_session", return_value=session):
        with pytest.raises(RuntimeError):
            provider(["a@example.com"])


def test_apply_deactivates_via_security_manager() -> None:
    target = MagicMock(active=True)
    gone = MagicMock(active=False)
    session = MagicMock()
    session.get.side_effect = [target, gone, None]
    with (
        patch.object(module, "security_manager") as sm,
        patch("superset.db") as db,
        patch(
            "superset.daos.user.UserDAO.deactivate_orphaned_report_schedules"
        ) as orphans,
    ):
        db.session = session
        assert module._apply([1, 2, 3]) == 1
    orphans.assert_called_once_with(target)
    assert target.active is False
    sm.update_user.assert_called_once_with(target)


def test_google_provider_domain_alias_resolves_to_primary_status() -> None:
    session = MagicMock()
    session.get.return_value = _google_response(
        {
            "users": [
                {"primaryEmail": "a@example.com", "suspended": True},
                {"primaryEmail": "b@example.com"},
            ]
        }
    )
    provider = GoogleWorkspaceProvider({}, ["example.com", "alias.example.org"])
    with patch.object(provider, "_session", return_value=session):
        status = provider(
            ["a@alias.example.org", "b@alias.example.org", "c@alias.example.org"]
        )
    assert status == {
        "a@alias.example.org": True,
        "b@alias.example.org": False,
        "c@alias.example.org": True,
    }
