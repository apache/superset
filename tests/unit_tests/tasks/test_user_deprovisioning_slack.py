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
"""Unit tests for ``SlackUserDeprovisioningProvider``."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from superset.tasks.user_deprovisioning_slack import SlackUserDeprovisioningProvider


def member(email: str, **kwargs: Any) -> dict[str, Any]:
    return {"id": email, "deleted": False, "profile": {"email": email}} | kwargs


def run(pages: list[list[dict[str, Any]]], emails: list[str]) -> Any:
    client = MagicMock()
    client.users_list.return_value = iter([{"members": page} for page in pages])
    with (
        patch(
            "superset.utils.slack.get_slack_client",
            return_value=client,
        ),
        patch(
            "superset.utils.slack.get_team_id",
            return_value="T123",
        ),
    ):
        result = SlackUserDeprovisioningProvider().statuses(emails)
    client.users_list.assert_called_once_with(limit=200, team_id="T123")
    return result


def test_deleted_is_deprovisioned_and_active_is_not() -> None:
    result = run(
        [[member("a@example.com", deleted=True), member("b@example.com")]],
        ["a@example.com", "b@example.com"],
    )
    assert result == {"a@example.com": True, "b@example.com": False}


def test_email_match_is_case_insensitive() -> None:
    result = run([[member("A@Example.com", deleted=True)]], ["a@example.COM"])
    assert result == {"a@example.com": True}


def test_duplicate_accounts_active_if_any_is_active() -> None:
    result = run(
        [[member("a@example.com", deleted=True), member("a@example.com", id="2")]],
        ["a@example.com"],
    )
    assert result == {"a@example.com": False}


def test_bots_are_ignored() -> None:
    result = run(
        [
            [
                member("bot@example.com", is_bot=True, deleted=True),
                member("slackbot@example.com", id="USLACKBOT", deleted=True),
                member("a@example.com"),
            ]
        ],
        ["bot@example.com", "slackbot@example.com", "a@example.com"],
    )
    assert result == {"a@example.com": False}


@pytest.mark.parametrize("flag", ["is_restricted", "is_ultra_restricted"])
def test_guests_are_unknown(flag: str) -> None:
    result = run(
        [
            [
                member("g@example.com", deleted=True, **{flag: True}),
                member("a@example.com"),
            ]
        ],
        ["g@example.com", "a@example.com"],
    )
    assert result == {"a@example.com": False}


def test_users_missing_from_slack_are_unknown() -> None:
    result = run([[member("a@example.com")]], ["a@example.com", "x@example.com"])
    assert "x@example.com" not in result


def test_only_requested_emails_are_returned() -> None:
    result = run(
        [[member("a@example.com"), member("b@example.com")]], ["a@example.com"]
    )
    assert result == {"a@example.com": False}


def test_pagination_reads_every_page() -> None:
    result = run(
        [[member("a@example.com")], [member("b@example.com", deleted=True)]],
        ["a@example.com", "b@example.com"],
    )
    assert result == {"a@example.com": False, "b@example.com": True}


def test_empty_member_list_raises() -> None:
    with pytest.raises(RuntimeError):
        run([[]], ["a@example.com"])


def test_api_error_raises() -> None:
    client = MagicMock()
    client.users_list.side_effect = RuntimeError("ratelimited")
    with (
        patch(
            "superset.utils.slack.get_slack_client",
            return_value=client,
        ),
        patch("superset.utils.slack.get_team_id"),
        pytest.raises(RuntimeError),
    ):
        SlackUserDeprovisioningProvider().statuses(["a@example.com"])


def test_heavy_slack_import_is_lazy() -> None:
    from superset.tasks import user_deprovisioning_slack as module

    assert not hasattr(module, "get_slack_client")
