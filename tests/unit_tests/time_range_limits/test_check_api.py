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
# pylint: disable=import-outside-toplevel, unused-argument
"""``POST /api/v1/time_range_limits/check/``."""

from datetime import datetime
from typing import Any

import pytest
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.extensions import security_manager
from superset.time_range_limits.policy import FEATURE_FLAG
from tests.unit_tests.conftest import with_feature_flags

URI = "/api/v1/time_range_limits/check/"
NOW = datetime(2025, 5, 31, 14, 30)
FLAG_ON = {FEATURE_FLAG: True}


def rule(quantity: int, grain: str) -> dict[str, Any]:
    return {"quantity": quantity, "time_grain": grain}


def payload(
    span: dict[str, Any] | None = None,
    back: dict[str, Any] | None = None,
    forward: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {"max_span": span, "max_look_back": back, "max_look_forward": forward}


POLICY_A = payload(rule(3, "P1M"), rule(13, "P1M"), rule(0, "P1D"))


@pytest.fixture
def allowed(mocker: MockerFixture) -> list[tuple[str, str]]:
    """Grant only ``can_time_range on Api``; returns every pair asked for."""
    asked: list[tuple[str, str]] = []

    def has_access(permission: str, view: str) -> bool:
        asked.append((permission, view))
        return (permission, view) == ("can_time_range", "Api")

    mocker.patch(
        "flask_appbuilder.security.decorators.verify_jwt_in_request",
        return_value=True,
    )
    mocker.patch.object(security_manager, "is_item_public", return_value=False)
    mocker.patch.object(security_manager, "has_access", side_effect=has_access)
    return asked


def post(client: Any, body: Any) -> Any:
    return client.post(URI, json=body)


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_check_answers_limits_and_every_failure_of_each_range(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    response = post(
        client,
        {
            "levels": [
                {"source": "global", "policy": POLICY_A},
                {"source": "dashboard", "policy": payload(rule(90, "P1D"))},
            ],
            "ranges": [
                {"key": "draft", "time_range": "2024-02-28 : 2024-05-31"},
                {"key": "ok", "time_range": "2025-04-01 : 2025-05-31"},
            ],
            "on_dashboard": True,
        },
    )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["now"] == "2025-05-31T14:30:00"
    assert result["today"] == "2025-05-31T00:00:00"
    assert result["timezone"] == "UTC"
    assert result["limits"] == {
        "status": "ok",
        "earliest_start": {
            "value": "2024-04-30T00:00:00",
            "sub_day": False,
            "zero": False,
            "text": "Apr 30, 2024 (13 months ago)",
            "day_reason": "Before the earliest start allowed (Apr 30, 2024)",
        },
        "latest_end": {
            "value": "2025-06-01T00:00:00",
            "sub_day": False,
            "zero": True,
            "text": "today",
            "day_reason": "After today",
        },
        "today_span": {
            "source": "dashboard",
            "quantity": 90,
            "time_grain": "P1D",
            "sub_day": False,
            "text": "90 days",
        },
        "use_last": {
            "value": 'DATEADD(DATETIME("today"), -90, day) : today',
            "label": "90 days",
        },
        "line_parts": "up to 90 days, within the last 13 months, no future dates",
        "line": "Limit on this dashboard: up to 90 days, within the last 13 months, "
        "no future dates",
    }
    draft, ok = result["ranges"]
    assert draft == {
        "key": "draft",
        "status": "ok",
        "since": "2024-02-28T00:00:00",
        "until": "2024-05-31T00:00:00",
        "line": "Limit on this dashboard: up to 90 days, within the last 13 months, "
        "no future dates",
        "failures": [
            {
                "reason": "MAX_SPAN_EXCEEDED",
                "rule": "max_span",
                "field": "range",
                "limit": {
                    "source": "dashboard",
                    "quantity": 90,
                    "time_grain": "P1D",
                    "sub_day": False,
                    "text": "90 days",
                },
                "bound": "2024-03-02T00:00:00",
                "length_text": "93 days",
                "message": "Range can't be longer than 90 days. This one is 93 days.",
            },
            {
                "reason": "MAX_LOOK_BACK_EXCEEDED",
                "rule": "max_look_back",
                "field": "start",
                "limit": {
                    "source": "global",
                    "quantity": 13,
                    "time_grain": "P1M",
                    "sub_day": False,
                    "text": "13 months",
                },
                "bound": "2024-04-30T00:00:00",
                "length_text": None,
                "message": "Start can't be earlier than Apr 30, 2024 (13 months ago).",
            },
        ],
    }
    assert ok["failures"] == []
    assert ok["since"] == "2025-04-01T00:00:00"
    assert allowed == [("can_time_range", "Api")]


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_the_line_off_a_dashboard_names_the_level_and_binds_to_the_range_end(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    levels = [
        {"source": "global", "policy": payload(rule(90, "P1D"))},
        {"source": "global", "policy": payload(rule(3, "P1M"))},
    ]
    response = post(
        client,
        {
            "levels": levels,
            "ranges": [
                {"key": "mid", "time_range": "2025-03-01 : 2025-05-15"},
                {"key": "open", "time_range": "2025-03-01 : "},
            ],
        },
    )

    result = response.json["result"]
    assert result["limits"]["line"] == "Admin limit: up to 90 days."
    mid, open_range = result["ranges"]
    assert mid["line"] == "Admin limit: up to 3 months."
    assert open_range["until"] is None
    assert open_range["line"] == "Admin limit: up to 90 days."
    assert [failure["message"] for failure in open_range["failures"]] == [
        "An end date is required."
    ]


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    ("on_dashboard", "line"),
    [
        (False, "Time range limit: up to 90 days, within the last 13 months."),
        (True, "Limit on this dashboard: up to 90 days, within the last 13 months"),
    ],
)
def test_the_limits_line_for_a_range_with_no_end_names_every_level(
    client: Any, allowed: list[tuple[str, str]], on_dashboard: bool, line: str
) -> None:
    response = post(
        client,
        {
            "levels": [
                {"source": "global", "policy": payload(back=rule(13, "P1M"))},
                {"source": "dataset", "policy": payload(rule(90, "P1D"))},
            ],
            "ranges": [{"key": "a", "time_range": "2025-04-01 : 2025-05-31"}],
            "on_dashboard": on_dashboard,
        },
    )

    assert response.json["result"]["limits"]["line"] == line


@with_feature_flags(**{FEATURE_FLAG: False})
def test_check_is_not_found_with_the_flag_off(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    response = post(
        client,
        {"levels": [], "ranges": [{"key": "a", "time_range": "Last week"}]},
    )

    assert response.status_code == 404


@with_feature_flags(**FLAG_ON)
def test_check_is_forbidden_without_can_time_range_on_api(
    client: Any, mocker: MockerFixture
) -> None:
    asked: list[tuple[str, str]] = []

    def has_access(permission: str, view: str) -> bool:
        asked.append((permission, view))
        return False

    mocker.patch(
        "flask_appbuilder.security.decorators.verify_jwt_in_request",
        return_value=True,
    )
    mocker.patch.object(security_manager, "is_item_public", return_value=False)
    mocker.patch.object(security_manager, "has_access", side_effect=has_access)

    response = post(
        client,
        {"levels": [], "ranges": [{"key": "a", "time_range": "Last week"}]},
    )

    assert response.status_code in (401, 403)
    assert set(asked) == {("can_time_range", "Api")}


def test_check_shares_the_time_range_permission(app: Any) -> None:
    from superset.time_range_limits.api import TimeRangeCheckRestApi
    from superset.views.api import Api

    assert TimeRangeCheckRestApi.class_permission_name == "Api"
    assert TimeRangeCheckRestApi.method_permission_name == {"check": "time_range"}
    assert ("can_time_range", "Api") in security_manager.PUBLIC_ROLE_PERMISSIONS
    assert "time_range" in Api.__dict__
    assert {rule.endpoint for rule in app.url_map.iter_rules() if rule.rule == URI} == {
        "TimeRangeCheckRestApi.check"
    }


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_an_embedded_guest_with_the_permission_can_check(
    client: Any, allowed: list[tuple[str, str]], mocker: MockerFixture
) -> None:
    from superset.security.guest_token import GuestTokenResourceType, GuestUser

    guest = GuestUser(
        token={
            "user": {"username": "guest"},
            "resources": [{"type": GuestTokenResourceType.DASHBOARD, "id": "1"}],
            "rls_rules": [],
            "iat": 0,
            "exp": 0,
        },
        roles=[],
    )
    mocker.patch.object(security_manager, "is_guest_user", return_value=True)
    mocker.patch("flask_login.utils._get_user", return_value=guest)

    response = post(
        client,
        {
            "levels": [{"source": "global", "policy": POLICY_A}],
            "ranges": [{"key": "a", "time_range": "2025-04-01 : 2025-05-31"}],
        },
    )

    assert response.status_code == 200
    assert response.json["result"]["ranges"][0]["failures"] == []
    assert allowed == [("can_time_range", "Api")]


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_a_range_that_does_not_parse_fails_only_itself(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    response = post(
        client,
        {
            "levels": [{"source": "global", "policy": POLICY_A}],
            "ranges": [
                {"key": "bad", "time_range": "2025-05-01 : 2025-04-01"},
                {"key": "garbage", "time_range": "not a time range"},
                {"key": "good", "time_range": "2025-04-01 : 2025-05-31"},
            ],
        },
    )

    assert response.status_code == 200
    bad, garbage, good = response.json["result"]["ranges"]
    assert bad == {
        "key": "bad",
        "status": "error",
        "reason": "UNEXPECTED_TIME_RANGE",
        "message": "Unexpected time range: From date cannot be larger than to date",
    }
    assert garbage["status"] == "error"
    assert garbage["reason"] == "UNEXPECTED_TIME_RANGE"
    assert garbage["message"].startswith("Unexpected time range: ")
    assert good["status"] == "ok"
    assert good["failures"] == []


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_a_range_with_a_utc_offset_is_judged_in_utc_without_failing_the_others(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    response = post(
        client,
        {
            "levels": [{"source": "global", "policy": POLICY_A}],
            "ranges": [
                {"key": "before", "time_range": "2025-04-01 : 2025-05-31"},
                {"key": "utc", "time_range": "2025-04-01T00:00:00Z : 2025-05-31"},
                {
                    "key": "plus_two",
                    "time_range": "2024-04-30T01:00:00+02:00 : "
                    "2024-06-01T00:00:00+02:00",
                },
                {
                    "key": "minus_five",
                    "time_range": "2025-05-31T10:00:00-05:00 : "
                    "2025-05-31T20:00:00-05:00",
                },
                {"key": "after", "time_range": "2025-04-01 : 2025-05-31"},
            ],
        },
    )

    assert response.status_code == 200
    assert [
        (
            answer["key"],
            answer["status"],
            answer["since"],
            answer["until"],
            [failure["reason"] for failure in answer["failures"]],
        )
        for answer in response.json["result"]["ranges"]
    ] == [
        ("before", "ok", "2025-04-01T00:00:00", "2025-05-31T00:00:00", []),
        ("utc", "ok", "2025-04-01T00:00:00", "2025-05-31T00:00:00", []),
        (
            "plus_two",
            "ok",
            "2024-04-29T23:00:00",
            "2024-05-31T22:00:00",
            ["MAX_LOOK_BACK_EXCEEDED"],
        ),
        (
            "minus_five",
            "ok",
            "2025-05-31T15:00:00",
            "2025-06-01T01:00:00",
            ["MAX_LOOK_FORWARD_EXCEEDED"],
        ),
        ("after", "ok", "2025-04-01T00:00:00", "2025-05-31T00:00:00", []),
    ]


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_a_range_whose_utc_time_is_out_of_range_fails_only_itself(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    response = post(
        client,
        {
            "levels": [{"source": "global", "policy": POLICY_A}],
            "ranges": [
                {
                    "key": "late",
                    "time_range": "9999-12-31T22:00:00-05:00 : "
                    "9999-12-31T23:00:00-05:00",
                },
                {
                    "key": "early",
                    "time_range": "0001-01-01T00:00:00+05:00 : 2020-01-01",
                },
                {"key": "good", "time_range": "2025-04-01 : 2025-05-31"},
            ],
        },
    )

    assert response.status_code == 200
    late, early, good = response.json["result"]["ranges"]
    for answer in (late, early):
        assert answer == {
            "key": answer["key"],
            "status": "error",
            "reason": "UNEXPECTED_TIME_RANGE",
            "message": "Unexpected time range: date value out of range",
        }
    assert good["status"] == "ok"
    assert good["failures"] == []


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    "bad_policy",
    [
        payload(rule(1, "P1Q")),
        payload(rule(0, "P1D")),
        {**POLICY_A, "unknown": 1},
        "not a policy",
    ],
)
def test_a_level_that_cannot_be_used_makes_the_limits_unavailable(
    client: Any, allowed: list[tuple[str, str]], bad_policy: Any
) -> None:
    response = post(
        client,
        {
            "levels": [
                {"source": "global", "policy": POLICY_A},
                {"source": "dataset", "policy": bad_policy},
            ],
            "ranges": [{"key": "a", "time_range": "2020-01-01 : 2025-05-31"}],
        },
    )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["limits"] == {
        "status": "unavailable",
        "earliest_start": None,
        "latest_end": None,
        "today_span": None,
        "use_last": None,
        "line_parts": "",
        "line": "",
    }
    (answer,) = result["ranges"]
    assert answer["status"] == "ok"
    assert answer["failures"] == []
    assert answer["line"] == ""


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_no_rule_set_means_no_limits_but_an_open_range_still_fails(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    response = post(
        client,
        {
            "levels": [
                {"source": "global", "policy": None},
                {"source": "dashboard", "policy": payload()},
            ],
            "ranges": [
                {"key": "long", "time_range": "2000-01-01 : 2030-01-01"},
                {"key": "open", "time_range": "No filter"},
            ],
        },
    )

    result = response.json["result"]
    assert result["limits"]["status"] == "none"
    assert result["limits"]["line_parts"] == ""
    long, open_range = result["ranges"]
    assert long["failures"] == []
    assert long["line"] == ""
    assert [failure["reason"] for failure in open_range["failures"]] == [
        "UNBOUNDED_RANGE"
    ]
    assert open_range["failures"][0]["field"] == "range"


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_a_start_after_the_end_is_an_error_the_browser_reads_as_unavailable(
    client: Any, allowed: list[tuple[str, str]], mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.time_range_limits.api.get_since_until",
        return_value=(datetime(2025, 5, 2), datetime(2025, 5, 1)),
    )

    response = post(
        client,
        {
            "levels": [{"source": "global", "policy": POLICY_A}],
            "ranges": [{"key": "a", "time_range": "anything"}],
        },
    )

    assert response.json["result"]["ranges"] == [
        {
            "key": "a",
            "status": "error",
            "reason": "START_AFTER_END",
            "message": "From date cannot be larger than to date",
        }
    ]


@with_feature_flags(**FLAG_ON)
def test_the_server_clock_is_read_after_every_range_is_resolved(
    client: Any, allowed: list[tuple[str, str]], mocker: MockerFixture
) -> None:
    calls: list[str] = []

    def resolve(**kwargs: Any) -> tuple[datetime, datetime]:
        calls.append(f"resolve {kwargs['time_range']}")
        return datetime(2025, 5, 30), datetime(2025, 5, 31)

    clock = mocker.patch("superset.time_range_limits.api.datetime")

    def now() -> datetime:
        calls.append("now")
        return NOW

    clock.now.side_effect = now
    mocker.patch("superset.time_range_limits.api.get_since_until", side_effect=resolve)

    response = post(
        client,
        {
            "levels": [],
            "ranges": [
                {"key": "a", "time_range": "first"},
                {"key": "b", "time_range": "second"},
            ],
        },
    )

    assert response.status_code == 200
    assert calls == ["resolve first", "resolve second", "now"]
    assert response.json["result"]["now"] == "2025-05-31T14:30:00"


@with_feature_flags(**FLAG_ON)
def test_ranges_resolve_with_the_relative_time_settings(
    client: Any, allowed: list[tuple[str, str]], mocker: MockerFixture, app: Any
) -> None:
    resolve = mocker.patch(
        "superset.time_range_limits.api.get_since_until",
        return_value=(datetime(2025, 5, 30), datetime(2025, 5, 31)),
    )
    mocker.patch.dict(
        app.config,
        {"DEFAULT_RELATIVE_START_TIME": "now", "DEFAULT_RELATIVE_END_TIME": "today"},
    )

    post(client, {"levels": [], "ranges": [{"key": "a", "time_range": "Last day"}]})

    resolve.assert_called_once_with(
        relative_start="now", relative_end="today", time_range="Last day"
    )


@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    "body",
    [
        {"levels": [], "ranges": []},
        {
            "levels": [],
            "ranges": [{"key": str(i), "time_range": "Last day"} for i in range(101)],
        },
        {"levels": [{"source": "chart", "policy": None}], "ranges": [{"key": "a"}]},
        {"ranges": [{"key": "a", "time_range": "Last day"}]},
        {"levels": [], "ranges": [{"time_range": "Last day"}]},
        ["not", "an", "object"],
    ],
)
def test_a_bad_request_is_a_400(
    client: Any, allowed: list[tuple[str, str]], body: Any
) -> None:
    assert post(client, body).status_code == 400


@with_feature_flags(**FLAG_ON)
def test_a_body_that_is_not_json_is_a_400(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    response = client.post(URI, data="nope", content_type="text/plain")

    assert response.status_code == 400
    assert response.json == {"message": "Request is not JSON"}


@with_feature_flags(**FLAG_ON)
def test_a_hundred_ranges_are_allowed(
    client: Any, allowed: list[tuple[str, str]]
) -> None:
    response = post(
        client,
        {
            "levels": [],
            "ranges": [{"key": str(i), "time_range": "Last day"} for i in range(100)],
        },
    )

    assert response.status_code == 200
    assert len(response.json["result"]["ranges"]) == 100


@freeze_time("2026-07-02T00:30:00Z")
@with_feature_flags(**FLAG_ON)
def test_check_uses_the_dataset_clock(
    client: Any, allowed: list[tuple[str, str]], mocker: MockerFixture
) -> None:
    """
    "Last week" on a Chicago dataset at 00:30 UTC on July 2 is June 24 to July 1,
    Chicago's last week, which a 7-day look-back allows from Chicago's July 1.
    """
    datasource = mocker.Mock()
    datasource.get_dataset_timezone.return_value = "America/Chicago"
    mocker.patch(
        "superset.time_range_limits.api.load_optional_datasource",
        return_value=datasource,
    )
    response = post(
        client,
        {
            "levels": [
                {
                    "source": "global",
                    "policy": payload(back=rule(7, "P1D"), forward=rule(0, "P1D")),
                }
            ],
            "ranges": [{"key": "r", "time_range": "Last week"}],
            "datasource": {"id": 1, "type": "table"},
        },
    )
    assert response.status_code == 200
    result = response.json["result"]
    assert result["timezone"] == "America/Chicago"
    assert result["ranges"][0]["since"] == "2026-06-24T00:00:00"
    assert result["ranges"][0]["until"] == "2026-07-01T00:00:00"
    assert result["ranges"][0]["failures"] == []


@freeze_time("2026-07-02T00:30:00Z")
@with_feature_flags(**FLAG_ON)
def test_check_judges_an_offset_range_on_the_dataset_clock(
    client: Any, allowed: list[tuple[str, str]], mocker: MockerFixture
) -> None:
    """An explicit UTC offset is read as the dataset's local time before judging."""
    datasource = mocker.Mock()
    datasource.get_dataset_timezone.return_value = "America/Chicago"
    mocker.patch(
        "superset.time_range_limits.api.load_optional_datasource",
        return_value=datasource,
    )
    response = post(
        client,
        {
            "levels": [
                {
                    "source": "global",
                    "policy": payload(back=rule(0, "P1D"), forward=rule(0, "P1D")),
                }
            ],
            "ranges": [
                {
                    "key": "r",
                    "time_range": "2026-07-01T23:00:00Z : 2026-07-02T05:00:00Z",
                }
            ],
            "datasource": {"id": 1, "type": "table"},
        },
    )
    assert response.status_code == 200
    answer = response.json["result"]["ranges"][0]
    # 23:00Z is 18:00 in Chicago on July 1, still Chicago's current day.
    assert answer["since"] == "2026-07-01T18:00:00"
    assert answer["until"] == "2026-07-02T00:00:00"


@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    ("now", "minutes", "expected", "reasons"),
    [
        (
            "2026-11-01T07:30:00Z",
            60,
            {
                "since": "2026-11-01T01:30:00",
                "until": "2026-11-01T01:30:00",
                "since_offset": "-05:00",
                "until_offset": "-06:00",
            },
            [],
        ),
        (
            "2026-11-01T07:40:00Z",
            90,
            {
                "since": "2026-11-01T01:10:00",
                "until": "2026-11-01T01:40:00",
                "since_offset": "-05:00",
                "until_offset": "-06:00",
            },
            ["MAX_SPAN_EXCEEDED"],
        ),
        (
            "2026-03-08T08:30:00Z",
            60,
            {
                "since": "2026-03-08T01:30:00",
                "until": "2026-03-08T03:30:00",
                "since_offset": None,
                "until_offset": None,
            },
            [],
        ),
    ],
)
def test_check_measures_a_sub_day_range_across_a_dst_change(
    client: Any,
    allowed: list[tuple[str, str]],
    mocker: MockerFixture,
    now: str,
    minutes: int,
    expected: dict[str, str | None],
    reasons: list[str],
) -> None:
    """
    The range is as long as it says when the clocks change, and bounds that the
    clock shows twice are told apart by their UTC offsets.
    """
    datasource = mocker.Mock()
    datasource.get_dataset_timezone.return_value = "America/Chicago"
    mocker.patch(
        "superset.time_range_limits.api.load_optional_datasource",
        return_value=datasource,
    )
    time_range = f"DATEADD(DATETIME('now'), -{minutes}, minute) : now"
    with freeze_time(now):
        response = post(
            client,
            {
                "levels": [
                    {"source": "global", "policy": payload(span=rule(1, "PT1H"))}
                ],
                "ranges": [{"key": "r", "time_range": time_range}],
                "datasource": {"id": 1, "type": "table"},
            },
        )

    assert response.status_code == 200
    answer = response.json["result"]["ranges"][0]
    assert {key: answer.get(key) for key in expected} == expected
    assert [failure["reason"] for failure in answer["failures"]] == reasons
