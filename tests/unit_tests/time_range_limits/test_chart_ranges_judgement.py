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
# pylint: disable=import-outside-toplevel, unused-argument, redefined-outer-name
"""``chart_ranges`` judging each chart with the policies the caller sends."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.time_range_limits.policy import FEATURE_FLAG
from superset.utils.temporal_semantics import resolve_temporal_semantics
from tests.unit_tests.conftest import with_feature_flags

URI = "/api/v1/time_range_limits/chart_ranges/"
NOW = datetime(2026, 10, 30, 12)
FLAG_ON = {FEATURE_FLAG: True}


def rule(quantity: int, grain: str) -> dict[str, Any]:
    return {"quantity": quantity, "time_grain": grain}


def payload(
    span: dict[str, Any] | None = None,
    back: dict[str, Any] | None = None,
    forward: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {"max_span": span, "max_look_back": back, "max_look_forward": forward}


SPAN_30 = payload(rule(30, "P1D"))
SPAN_60 = payload(rule(60, "P1D"))


def chart_range(
    since: str | None,
    until: str | None,
    time_offset: str | None = None,
    source: list[dict[str, Any]] | None | str = "filter",
) -> dict[str, Any]:
    return {
        "since": since,
        "until": until,
        "time_offset": time_offset,
        "source": [{"kind": "adhoc_filter", "query_index": 0, "index": 0}]
        if source == "filter"
        else source,
    }


LAST_45_DAYS = chart_range("2026-09-15T00:00:00", "2026-10-30T00:00:00")


@pytest.fixture
def answers(mocker: MockerFixture, full_api_access: None) -> dict[str, Any]:
    """The answer the chart data route reading gives each key."""
    canned: dict[str, Any] = {}

    def modern_ranges(key: str, body: Any) -> tuple[dict[str, Any], Any]:
        answer = dict(canned[key])
        datasource = answer.pop("datasource", None)
        if answer.get("status") == "error":
            return {"key": key, **answer}, None
        return {
            "key": key,
            "status": "ok",
            "dataset_id": 7,
            "dashboard_id": None,
            **answer,
        }, datasource

    mocker.patch(
        "superset.time_range_limits.api._modern_ranges", side_effect=modern_ranges
    )
    return canned


def post(
    client: Any,
    entries: list[dict[str, Any]],
    levels: dict[str, Any] | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "charts": [{"query_context": {}, **entry} for entry in entries]
    }
    if levels is not None:
        body["levels"] = levels
    response = client.post(URI, json=body)
    assert response.status_code == 200, response.json
    return {chart["key"]: chart for chart in response.json["result"]["charts"]}


def judgements(charts: dict[str, Any]) -> dict[str, Any]:
    return {key: chart.get("judgement") for key, chart in charts.items()}


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_each_chart_is_judged_with_its_dataset_and_the_dashboard_when_applied(
    client: Any, answers: dict[str, Any]
) -> None:
    answers.update(
        {
            "on": {"ranges": [LAST_45_DAYS], "dashboard_id": 1},
            "probe N": {"ranges": [LAST_45_DAYS]},
            "strict dataset": {"ranges": [LAST_45_DAYS], "dataset_id": 8},
        }
    )

    charts = post(
        client,
        [{"key": key} for key in answers],
        {
            "global": SPAN_60,
            "dashboard": SPAN_30,
            "datasets": [
                {"id": 7, "name": "events", "policy": payload()},
                {"id": 8, "name": "strict", "policy": SPAN_30},
            ],
        },
    )

    assert charts["probe N"]["judgement"] == {"status": "valid"}
    on = charts["on"]["judgement"]
    assert on["status"] == "invalid"
    assert on["failures"] == [
        {
            "reason": "MAX_SPAN_EXCEEDED",
            "rule": "max_span",
            "field": "range",
            "limit": {
                "source": "dashboard",
                "quantity": 30,
                "time_grain": "P1D",
                "sub_day": False,
                "text": "30 days",
            },
            "bound": "2026-09-30T00:00:00",
            "length_text": "45 days",
            "message": "Range can't be longer than 30 days. This one is 45 days.",
            "range": LAST_45_DAYS,
        }
    ]
    strict = charts["strict dataset"]["judgement"]
    assert strict["status"] == "invalid"
    assert [
        (failure["reason"], failure["limit"]["source"])
        for failure in strict["failures"]
    ] == [("MAX_SPAN_EXCEEDED", "dataset")]


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_no_limit_for_a_chart_runs_it_an_open_range_too(
    client: Any, answers: dict[str, Any]
) -> None:
    answers.update(
        {
            "open": {"ranges": [chart_range(None, None, source=None)]},
            "other dataset": {"ranges": [chart_range(None, None)], "dataset_id": 9},
        }
    )

    charts = post(
        client,
        [{"key": key} for key in answers],
        {
            "global": None,
            "dashboard": SPAN_30,
            "datasets": [{"id": 8, "name": "strict", "policy": SPAN_30}],
        },
    )

    assert judgements(charts) == {
        "open": {"status": "valid"},
        "other dataset": {"status": "valid"},
    }
    assert charts["open"]["limits"] == {"earliest_start": None}


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_open_at_both_ends_is_unbounded_and_open_at_one_end_invalid(
    client: Any, answers: dict[str, Any]
) -> None:
    answers.update(
        {
            "K": {"ranges": [chart_range(None, None, source=None)]},
            "J": {"ranges": [chart_range(None, None)], "dashboard_id": 1},
            "no end": {"ranges": [chart_range("2026-10-23T00:00:00", None)]},
            "no start": {"ranges": [chart_range(None, "2026-10-30T00:00:00")]},
        }
    )

    charts = judgements(
        post(
            client,
            [{"key": key} for key in answers],
            {"global": SPAN_60, "dashboard": payload()},
        )
    )

    assert charts["K"]["status"] == "unbounded"
    assert [(f["reason"], f["message"]) for f in charts["K"]["failures"]] == [
        (
            "UNBOUNDED_RANGE",
            "Choose a start and an end date. Time range limits are on.",
        )
    ]
    assert charts["J"]["status"] == "unbounded"
    assert [f["message"] for f in charts["J"]["failures"]] == [
        "This chart requires a bounded time range. Ask a dashboard editor to add "
        "or scope a time range filter."
    ]
    assert charts["no end"]["status"] == "invalid"
    assert [
        (f["reason"], f["field"], f["message"]) for f in charts["no end"]["failures"]
    ] == [("UNBOUNDED_RANGE", "end", "An end date is required.")]
    assert charts["no start"]["status"] == "invalid"
    assert [(f["reason"], f["field"]) for f in charts["no start"]["failures"]] == [
        ("UNBOUNDED_RANGE", "range")
    ]


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_every_failure_of_every_range_with_offsets_named_first_failure_first(
    client: Any, answers: dict[str, Any]
) -> None:
    offset = chart_range(
        "2020-01-01T00:00:00",
        "2020-01-08T00:00:00",
        time_offset="2020-01-01",
        source=[{"kind": "time_comparison", "query_index": 0, "index": 0}],
    )
    answers.update(
        {
            "D3": {
                "ranges": [
                    chart_range("2026-10-23T00:00:00", "2026-10-30T00:00:00"),
                    offset,
                ]
            },
            "two rules": {
                "ranges": [chart_range("2024-01-01T00:00:00", "2026-10-30T00:00:00")]
            },
        }
    )

    charts = judgements(
        post(
            client,
            [{"key": key} for key in answers],
            {"global": payload(rule(60, "P1D"), rule(400, "P1D"))},
        )
    )

    assert charts["D3"]["status"] == "invalid"
    assert [
        (f["reason"], f["message"], f["range"]) for f in charts["D3"]["failures"]
    ] == [
        (
            "MAX_LOOK_BACK_EXCEEDED",
            'Time comparison "2020-01-01": Start can\'t be earlier than Sep 25, '
            "2025 (400 days ago).",
            offset,
        )
    ]
    assert [f["reason"] for f in charts["two rules"]["failures"]] == [
        "MAX_SPAN_EXCEEDED",
        "MAX_LOOK_BACK_EXCEEDED",
    ]


@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    "now, status",
    [(NOW, "valid"), (datetime(2026, 11, 20, 12), "invalid")],
)
def test_the_server_clock_decides(
    client: Any, answers: dict[str, Any], now: datetime, status: str
) -> None:
    answers["c"] = {
        "ranges": [chart_range("2026-10-23T00:00:00", "2026-10-30T00:00:00")],
        "dataset_id": None,
    }

    with freeze_time(now):
        charts = post(client, [{"key": "c"}], {"global": payload(back=rule(10, "P1D"))})

    assert charts["c"]["judgement"]["status"] == status


@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    "timezone, status",
    [(None, "invalid"), ("America/Chicago", "valid")],
)
@pytest.mark.usefixtures("server_clock_is_utc")
def test_a_dataset_timezone_clock_decides(
    client: Any, answers: dict[str, Any], timezone: str | None, status: str
) -> None:
    """
    "Last week" on a Chicago dataset at 00:30 UTC on July 2 is June 24 to July 1,
    Chicago's last week, which a 7-day look-back allows from Chicago's July 1.
    """
    datasource = dataset_in(timezone)
    answers["c"] = {
        "ranges": [chart_range("2026-06-24T00:00:00", "2026-07-01T00:00:00")],
        "datasource": datasource,
    }

    with freeze_time("2026-07-02T00:30:00"):
        charts = post(
            client,
            [{"key": "c"}],
            {"global": payload(back=rule(7, "P1D"), forward=rule(0, "P1D"))},
        )

    assert charts["c"]["judgement"]["status"] == status


def dataset_in(timezone: str | None) -> Any:
    class Datasource:
        def get_dataset_timezone(self) -> str | None:
            return timezone

    return Datasource()


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_an_unknown_grain_or_a_dataset_that_cannot_load_is_unavailable(
    client: Any, answers: dict[str, Any]
) -> None:
    answers.update(
        {
            "odd grain": {"ranges": [LAST_45_DAYS], "dataset_id": 9},
            "broken dataset": {"ranges": [LAST_45_DAYS], "dataset_id": 8},
        }
    )

    charts = post(
        client,
        [{"key": key} for key in answers],
        {
            "global": None,
            "datasets": [
                {
                    "id": 8,
                    "name": "broken",
                    "policy": None,
                    "error": {"message": "x", "error_type": "POLICY_UNAVAILABLE"},
                },
                {"id": 9, "name": "odd", "policy": payload(rule(1, "P2Q"))},
            ],
        },
    )

    assert {key: chart["judgement"] for key, chart in charts.items()} == {
        "odd grain": {"status": "unavailable"},
        "broken dataset": {"status": "unavailable"},
    }
    assert charts["odd grain"]["limits"] == {"earliest_start": None}


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_a_chart_the_server_could_not_read_keeps_its_route_error(
    client: Any, answers: dict[str, Any]
) -> None:
    error = {
        "status": 403,
        "body": {"errors": [{"error_type": "DATASOURCE_SECURITY_ACCESS_ERROR"}]},
    }
    answers.update(
        {
            "denied": {"status": "error", "error": error},
            "good": {
                "ranges": [chart_range("2026-10-23T00:00:00", "2026-10-30T00:00:00")]
            },
        }
    )

    charts = post(client, [{"key": "denied"}, {"key": "good"}], {"global": SPAN_60})

    assert charts["denied"] == {"key": "denied", "status": "error", "error": error}
    assert charts["good"]["judgement"] == {"status": "valid"}


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_an_open_time_filter_adds_an_open_range_first(
    client: Any, answers: dict[str, Any]
) -> None:
    answers.update(
        {
            "scoped": {"ranges": [LAST_45_DAYS], "dashboard_id": 1},
            "not scoped": {"ranges": [LAST_45_DAYS], "dashboard_id": 1},
        }
    )

    charts = judgements(
        post(
            client,
            [{"key": "scoped", "open_time_filter": True}, {"key": "not scoped"}],
            {"global": SPAN_60},
        )
    )

    assert charts["not scoped"] == {"status": "valid"}
    assert charts["scoped"] == {
        "status": "unbounded",
        "failures": [
            {
                "reason": "UNBOUNDED_RANGE",
                "rule": None,
                "field": "range",
                "limit": None,
                "bound": None,
                "length_text": None,
                "message": "This chart requires a bounded time range. Ask a "
                "dashboard editor to add or scope a time range filter.",
                "range": {
                    "since": None,
                    "until": None,
                    "time_offset": None,
                    "source": [{"kind": "time_range", "query_index": 0, "index": None}],
                },
            }
        ],
    }


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_explore_entries_word_an_open_range_as_explore_does(
    client: Any, answers: dict[str, Any]
) -> None:
    answers.update(
        {
            "explore": {"ranges": [chart_range(None, None)], "dashboard_id": 1},
            "explore no end": {
                "ranges": [chart_range("2026-10-23T00:00:00", None, "1 week ago")],
                "dashboard_id": 1,
            },
            "dashboard": {"ranges": [chart_range(None, None)], "dashboard_id": 1},
        }
    )

    charts = judgements(
        post(
            client,
            [
                {"key": "explore", "wording": "explore"},
                {"key": "explore no end", "wording": "explore"},
                {"key": "dashboard"},
            ],
            {"global": SPAN_60},
        )
    )

    assert [f["message"] for f in charts["explore"]["failures"]] == [
        "Choose a start and an end date. Time range limits are on."
    ]
    assert [f["message"] for f in charts["explore no end"]["failures"]] == [
        'Time comparison "1 week ago": An end date is required.'
    ]
    assert [f["message"] for f in charts["dashboard"]["failures"]] == [
        "This chart requires a bounded time range. Ask a dashboard editor to add "
        "or scope a time range filter."
    ]


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_the_limits_give_the_earliest_start_the_chart_is_judged_with(
    client: Any, answers: dict[str, Any]
) -> None:
    answers.update(
        {
            "dataset": {"ranges": [LAST_45_DAYS], "dataset_id": 8},
            "global": {"ranges": [LAST_45_DAYS]},
        }
    )

    charts = post(
        client,
        [{"key": "dataset"}, {"key": "global"}],
        {
            "global": payload(back=rule(400, "P1D")),
            "datasets": [
                {"id": 8, "name": "strict", "policy": payload(back=rule(60, "P1D"))}
            ],
        },
    )

    assert charts["dataset"]["limits"] == {
        "earliest_start": {
            "value": "2026-08-31T00:00:00",
            "sub_day": False,
            "zero": False,
            "text": "Aug 31, 2026 (60 days ago)",
            "day_reason": "Before the earliest start allowed (Aug 31, 2026)",
        }
    }
    assert charts["global"]["limits"]["earliest_start"]["value"] == (
        "2025-09-25T00:00:00"
    )


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_a_verified_non_temporal_chart_is_valid(
    client: Any, answers: dict[str, Any]
) -> None:
    answers["flat"] = {"ranges": [], "non_temporal": True}

    charts = post(client, [{"key": "flat"}], {"global": SPAN_60})

    assert charts["flat"]["judgement"] == {"status": "valid"}
    assert charts["flat"]["non_temporal"] is True


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
def test_without_levels_the_answers_are_unchanged(
    client: Any, answers: dict[str, Any]
) -> None:
    answers["c"] = {"ranges": [LAST_45_DAYS], "dashboard_id": 1}

    charts = post(client, [{"key": "c", "open_time_filter": True}], None)

    assert charts["c"] == {
        "key": "c",
        "status": "ok",
        "ranges": [LAST_45_DAYS],
        "dataset_id": 7,
        "dashboard_id": 1,
    }


@with_feature_flags(**FLAG_ON)
@pytest.mark.parametrize(
    "levels",
    [
        {"datasets": [{"policy": None}]},
        {"datasets": "nope"},
        "nope",
    ],
)
def test_bad_levels_are_a_400(
    client: Any, answers: dict[str, Any], levels: Any
) -> None:
    response = client.post(URI, json={"charts": [], "levels": levels})

    assert response.status_code == 400


@freeze_time(NOW)
@with_feature_flags(**FLAG_ON)
@pytest.mark.usefixtures("server_clock_is_utc")
def test_a_chart_is_judged_on_the_clock_of_its_dataset(
    client: Any, answers: dict[str, Any], mocker: MockerFixture
) -> None:
    semantics = resolve_temporal_semantics(
        dataset_zone_name="Asia/Tokyo", deployment_default=None, feature_enabled=True
    )
    answers["chart"] = {
        "ranges": [LAST_45_DAYS],
        "datasource": SimpleNamespace(temporal_semantics=semantics),
    }
    judge = mocker.patch("superset.time_range_limits.api._judge", return_value={})
    post(client, [{"key": "chart"}], {"global": SPAN_60})
    assert judge.call_args.args[2] == NOW + timedelta(hours=9)
