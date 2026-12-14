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

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.doctor import usage
from superset.doctor.checks import CHECKS, Result, run_checks
from superset.doctor.events import ACTION
from superset.doctor.usage import INFO, OK, WARN
from superset.utils import json
from superset.utils.log import DBEventLogger

NOW = datetime(2026, 12, 9, 12, 0)
DAY = 86400


def _row(
    slice_id: int | None = 1,
    minutes_ago: int = 60,
    dashboard_id: int | None = 10,
    user_id: int | None = 1,
    **record: Any,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=0,
        dttm=NOW - timedelta(minutes=minutes_ago),
        slice_id=slice_id,
        dashboard_id=dashboard_id,
        user_id=user_id,
        json=json.dumps(record),
    )


def _hit(**kwargs: Any) -> SimpleNamespace:
    return _row(query_ms=[None], cache_age_s=[30], **kwargs)


def _miss(ms: float = 100.0, **kwargs: Any) -> SimpleNamespace:
    return _row(query_ms=[ms], cache_age_s=[None], **kwargs)


def _async(**kwargs: Any) -> SimpleNamespace:
    return _row(async_submitted=True, db_engine="postgresql", **kwargs)


@pytest.fixture
def analyze(mocker: MockerFixture) -> Any:
    """Run the analysis on synthetic rows with a fixed clock."""
    mocker.patch.object(usage, "naive_utcnow", return_value=NOW)
    mocker.patch.object(usage, "event_logger", DBEventLogger())
    # Tests give a timeout in seconds, or a full usage._Timeout.
    chart_info = mocker.MagicMock(return_value={1: DAY, 2: DAY})
    mocker.patch.object(
        usage,
        "_chart_timeouts",
        side_effect=lambda ids: {
            key: value
            if isinstance(value, usage._Timeout)
            else usage._Timeout(value, value, None)
            for key, value in chart_info(ids).items()
        },
    )
    mocker.patch.object(
        usage,
        "_names",
        side_effect=lambda ids, _: ({1: "Sales", 2: "Users"}, {}),
    )

    def run(
        rows: list[Any], days: int = 7, limit: int = 1000
    ) -> tuple[list[Result], dict[str, Any]]:
        # Rows are newest first, as the query returns them; ids grow with time.
        events = []
        for i, row in enumerate(rows):
            row.id = len(rows) - i
            events.append(usage._event(row))
        read = mocker.patch.object(
            usage, "_read_events", return_value=(events, 1, len(events))
        )
        result = usage.analyze_usage(days, limit)
        read.assert_called_once_with(NOW - timedelta(days=days), limit)
        return result

    run.chart_info = chart_info  # type: ignore[attr-defined]
    return run


def _checks(findings: list[Result]) -> dict[str, Result]:
    return {f.check: f for f in findings}


def test_empty_logs(analyze: Any) -> None:
    findings, summary = analyze([])
    assert [(f.status, f.check) for f in findings] == [(INFO, "usage_coverage")]
    assert "No ChartDataRestApi.data events" in findings[0].message
    assert summary["rows"] == 0
    assert summary["window"]["truncated"] is False
    assert summary["window"]["covered_from"] == (NOW - timedelta(days=7)).isoformat()
    json.dumps(summary)
    analyze.chart_info.assert_not_called()


def test_all_hits_is_ok(analyze: Any) -> None:
    findings, summary = analyze([_hit() for _ in range(30)])
    checks = _checks(findings)
    assert checks["usage_hit_rate"].status == OK
    assert summary["charts"][0]["hit_rate"] == 1.0
    assert summary["charts"][0]["requests"] == 30


def test_low_hit_rate_and_slow_misses(analyze: Any) -> None:
    rows = [_hit() for _ in range(10)] + [
        _miss(ms=1000.0 * i, dashboard_id=11) for i in range(1, 21)
    ]
    findings, summary = analyze(rows)
    checks = _checks(findings)

    hit_rate = checks["usage_hit_rate"]
    assert hit_rate.status == WARN
    assert hit_rate.message.startswith("Sales (chart 1):")
    assert hit_rate.details == ("chart: Sales", "dashboards: 10, 11")
    assert "hit rate 33% over 30 requests" in hit_rate.message
    assert "cache_timeout" in hit_rate.fix

    slow = checks["usage_slow_misses"]
    assert slow.status == WARN
    assert "p50 10000 ms, p90 18000 ms over 20 misses" in slow.message
    assert "not warehouse time" in slow.message
    assert "top_n_dashboards" in slow.fix

    chart = summary["charts"][0]
    assert chart["median_miss_ms"] == 10000.0
    assert chart["miss_p90_ms"] == 18000.0
    assert chart["dashboards"] == [10, 11]
    json.dumps(summary)


def test_multi_query_miss_sums_queries_that_ran(analyze: Any) -> None:
    rows = [_row(query_ms=[3000.0, None, 4000.0]) for _ in range(10)]
    findings, _ = analyze(rows)
    assert "p50 7000 ms" in _checks(findings)["usage_slow_misses"].message


def test_async_rows_count_as_misses_and_drop_replays(analyze: Any) -> None:
    # Each async request is re-issued and read from the cache once it is done.
    rows = (
        [_async() for _ in range(20)]
        + [_hit() for _ in range(20)]
        + [_miss(ms=9000.0) for _ in range(10)]
    )
    findings, summary = analyze(rows)
    checks = _checks(findings)
    assert "hit rate 0% over 30 requests" in checks["usage_hit_rate"].message
    assert "20 async requests excluded" in checks["usage_slow_misses"].message
    assert "over 10 misses" in checks["usage_slow_misses"].message
    assert "20 async submitted requests" in checks["usage_coverage"].message
    assert summary["charts"][0]["async_submitted"] == 20


def test_forced_refreshes(analyze: Any) -> None:
    rows = [_miss(force=True) for _ in range(25)] + [
        _miss(force="true") for _ in range(5)
    ]
    findings, summary = analyze(rows)
    checks = _checks(findings)
    forced = checks["usage_forced_refresh"]
    assert forced.status == WARN
    assert "30 forced refreshes in 7.0 days" in forced.message
    assert "timeout of 86400 s expires about 7 times" in forced.message
    assert "forced refresh" in checks["usage_hit_rate"].fix
    assert summary["charts"][0]["forced"] == 30


def test_forced_refreshes_within_timeout_are_not_flagged(
    analyze: Any,
) -> None:
    analyze.chart_info.return_value = {1: 600}
    findings, _ = analyze([_hit() for _ in range(30)] + [_miss(force=True)] * 12)
    assert "usage_forced_refresh" not in _checks(findings)


def test_cache_split(analyze: Any) -> None:
    rows = [
        _hit(queries=[{"filters": [{"col": "a", "op": "==", "val": i}]}])
        for i in range(25)
    ]
    findings, summary = analyze(rows)
    split = _checks(findings)["usage_cache_split"]
    assert split.status == INFO
    assert "25 distinct query payloads in 25 requests" in split.message
    assert summary["charts"][0]["distinct_payloads"] == 25


def test_per_user_cache_key(analyze: Any) -> None:
    rows = [_miss(user_id=i % 6, queries=[{"metrics": ["count"]}]) for i in range(30)]
    findings, _ = analyze(rows)
    assert "current_username()" in _checks(findings)["usage_hit_rate"].fix


def test_skipped_rows_and_truncated_window(analyze: Any) -> None:
    rows = [
        _hit(minutes_ago=10),
        _row(minutes_ago=20, is_cached=[True]),  # logged before the new fields
        _hit(slice_id=None, minutes_ago=30),  # unsaved chart in Explore
        _row(result_type="query", query_ms=[None], minutes_ago=40),
        _row(minutes_ago=50),
    ]
    rows[-1].json = "not json"
    findings, summary = analyze(rows, limit=5)
    coverage = _checks(findings)["usage_coverage"]
    assert "capped at the newest 5 rows" in coverage.message
    assert "Skipped 2 without cache details, 1 without a saved chart" in (
        coverage.message
    )
    assert "1 non-data requests" in coverage.message
    assert coverage.fix.startswith("Raise the row limit")
    assert summary["window"]["truncated"] is True
    assert summary["window"]["covered_from"] == rows[-1].dttm.isoformat()
    assert summary["skipped"] == {
        "no_details": 2,
        "no_chart": 1,
        "not_data": 1,
        "read_backs": 0,
    }


def test_custom_event_logger(analyze: Any, mocker: MockerFixture) -> None:
    mocker.patch.object(usage, "event_logger", object())
    findings, _ = analyze([])
    logger = _checks(findings)["usage_event_logger"]
    assert logger.status == INFO
    assert "may be incomplete" in logger.message


def test_cost_numbers(analyze: Any) -> None:
    analyze.chart_info.return_value = {1: 3600}
    timeline = [  # oldest first, minutes before NOW
        _miss(ms=1000.0, minutes_ago=300),  # first request: unavoidable
        _hit(minutes_ago=290),
        _hit(minutes_ago=280),
        _miss(ms=3000.0, minutes_ago=270),  # 30 min after the write: avoidable
        _miss(ms=2000.0, minutes_ago=100),  # 170 min later, expired: unavoidable
        _async(minutes_ago=90),  # 10 min after the write: avoidable, priced at median
        _hit(minutes_ago=89),  # the async re-issue, not a hit
        _miss(ms=9000.0, minutes_ago=80, queries=[{"x": 1}]),  # new payload
        _miss(ms=500.0, minutes_ago=70, queries=[{"x": 2}]),  # new payload
    ]
    findings, summary = analyze(list(reversed(timeline)))
    chart = summary["charts"][0]
    assert chart["requests"] == 8
    assert chart["hits"] == 2
    assert chart["timed_misses"] == 5
    assert chart["median_miss_ms"] == 2000.0
    assert chart["spent_ms"] == 15500.0
    assert chart["saved_ms"] == 4000.0  # 2 hits x 2000 ms
    assert chart["avoidable_misses"] == 2
    assert chart["avoidable_ms"] == 5000.0  # 3000 ms + async priced at 2000 ms
    assert chart["hit_rate"] == 0.25
    assert chart["target_hit_rate"] == 0.5
    totals = summary["totals"]
    assert (totals["saved_ms"], totals["spent_ms"], totals["avoidable_ms"]) == (
        4000.0,
        15500.0,
        5000.0,
    )
    assert totals["timed_misses"] == 5
    cost = _checks(findings)["usage_cost"]
    assert "saved about 4.0 s of engine time" in cost.message
    assert "timed misses: 5, on 1 charts" in cost.message
    assert "2 avoidable misses cost about 5.0 s" in cost.message
    assert "would be 50% instead of 25%" in cost.message
    json.dumps(summary)


def test_totals_line_omits_empty_avoidable_clauses(analyze: Any) -> None:
    # No avoidable misses: no clause about them, no "would be" sentence.
    message = _checks(analyze([_hit(minutes_ago=i + 1) for i in range(30)])[0])[
        "usage_cost"
    ].message
    assert "avoidable" not in message
    assert "would be" not in message

    # One avoidable miss that rounds to the same hit rate: the cost stays, the
    # "would be X% instead of X%" sentence goes.
    rows = [_miss(minutes_ago=100), _miss(minutes_ago=90)]
    rows += [_hit(minutes_ago=50) for _ in range(600)]
    message = _checks(analyze(rows)[0])["usage_cost"].message
    assert "1 avoidable miss costs about" in message
    assert "would be" not in message


def test_avoidable_misses_finding_and_hit_rate_cost(analyze: Any) -> None:
    rows = [_miss(ms=2000.0, minutes_ago=100 + i) for i in range(30)]
    findings, _ = analyze(rows)
    checks = _checks(findings)
    avoidable = checks["usage_avoidable_misses"]
    assert avoidable.status == WARN
    assert "29 misses repeat a query last written to the cache" in avoidable.message
    assert "costing about 58.0 s of engine time." in avoidable.message
    assert "from 0% to 97%" in avoidable.message
    assert "CACHE_THRESHOLD" in avoidable.fix
    assert "median miss 2000 ms from 30 timed misses" in (
        checks["usage_hit_rate"].message
    )


def _gap_rows(gap_minutes: list[int]) -> list[SimpleNamespace]:
    """Misses of one payload, each ``gap_minutes[i]`` after the previous one."""
    ago = sum(gap_minutes) + 5
    rows = [_miss(ms=100.0, minutes_ago=ago)]
    for gap in gap_minutes:
        ago -= gap
        rows.append(_miss(ms=100.0, minutes_ago=ago))
    return rows[::-1]  # newest first


def test_expired_misses_suggest_the_p75_gap_with_current_in_action(
    analyze: Any,
) -> None:
    analyze.chart_info.return_value = {1: 600}
    # Gaps of 660 to 900 s all exceed the 600 s timeout; p75 is 840 s.
    findings, _ = analyze(_gap_rows([11, 12, 13, 14, 15]))
    expired = _checks(findings)["usage_expired_misses"]
    assert expired.message.startswith("Sales (chart 1): 5 misses repeat")
    assert "timeout of 840 s would have served 4 of them" in expired.message
    assert "capped" not in expired.message
    assert expired.action == {
        "object_type": "chart",
        "object_id": 1,
        "field": "cache_timeout",
        "value": 840,
        "current": 600,
        "effective": 600,
    }


def test_inherited_timeout_is_explained_and_current_is_the_own_column(
    analyze: Any,
) -> None:
    analyze.chart_info.return_value = {1: usage._Timeout(None, 600, None)}
    findings, _ = analyze(_gap_rows([11, 12, 13, 14, 15]))
    expired = _checks(findings)["usage_expired_misses"]
    assert "chart inherits 600 s from its dataset, database" in expired.message
    assert expired.action is not None
    assert expired.action["current"] is None
    assert expired.action["effective"] == 600


def test_only_misses_after_the_last_change_count(analyze: Any) -> None:
    rows = _gap_rows([11, 12, 13, 14, 15])  # newest first, 65 min of gaps
    analyze.chart_info.return_value = {
        1: usage._Timeout(600, 600, NOW - timedelta(minutes=20))
    }
    findings, summary = analyze(rows)
    assert "usage_expired_misses" not in _checks(findings)
    assert summary["charts"][0]["suggested_timeout"] is None
    analyze.chart_info.return_value = {
        1: usage._Timeout(600, 600, NOW - timedelta(days=1))
    }
    assert "usage_expired_misses" in _checks(analyze(rows)[0])


def test_misses_before_the_last_change_are_not_classified(analyze: Any) -> None:
    # 36 requests 15 to 24 s apart while the timeout was 10 s: all expired, but
    # they would look avoidable against today's 24 s. Then 35 requests 30 s apart.
    start = NOW - timedelta(minutes=30)
    times = [start]
    for i in range(35):
        times.append(times[-1] + timedelta(seconds=15 + i % 10))
    changed_on = times[-1] + timedelta(seconds=5)
    times.append(changed_on + timedelta(seconds=30))
    for _ in range(34):
        times.append(times[-1] + timedelta(seconds=30))
    rows = []
    for logged in reversed(times):
        row = _miss(ms=100.0)
        row.dttm = logged
        rows.append(row)
    analyze.chart_info.return_value = {1: usage._Timeout(24, 24, changed_on)}
    findings, _ = analyze(rows)
    checks = _checks(findings)
    assert "usage_avoidable_misses" not in checks
    expired = checks["usage_expired_misses"]
    assert "35 misses repeat a query whose cached result had expired" in (
        expired.message
    )
    assert "Only the 35 requests since the chart last changed at" in expired.message
    # The 36 requests before the change are not judged: the low hit rate WARN
    # covers the 35 since, says so, and the whole-window totals line says "all".
    hit_rate = checks["usage_hit_rate"]
    assert "over 35 requests (0 hits, 35 misses" in hit_rate.message
    assert "Only the 35 requests since the chart last changed at" in hit_rate.message
    assert "71 requests" not in hit_rate.message
    assert "all 71 requests in the window" in checks["usage_cost"].message

    # No events after the change: nothing to classify at all.
    analyze.chart_info.return_value = {
        1: usage._Timeout(24, 24, NOW + timedelta(minutes=1))
    }
    checks = _checks(analyze(rows)[0])
    assert "usage_avoidable_misses" not in checks
    assert "usage_expired_misses" not in checks


@pytest.fixture
def local_zone(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run with a fixed local zone, restoring the process zone afterwards."""
    import time

    def use(name: str) -> None:
        monkeypatch.setenv("TZ", name)
        time.tzset()

    yield use
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("zone", "local", "utc"),
    [
        ("Asia/Seoul", datetime(2026, 5, 1, 9), datetime(2026, 5, 1, 0)),
        # Spring forward 2026-03-08 02:00 EST: before it UTC-5, after it UTC-4.
        ("America/New_York", datetime(2026, 3, 1, 12), datetime(2026, 3, 1, 17)),
        ("America/New_York", datetime(2026, 3, 20, 12), datetime(2026, 3, 20, 16)),
    ],
)
def test_changed_on_is_converted_with_the_offset_of_its_own_date(
    local_zone: Any, zone: str, local: datetime, utc: datetime
) -> None:
    # The offset is taken at changed_on, not now, so DST does not shift it.
    local_zone(zone)
    assert usage._to_log_clock(local) == utc
    assert usage._to_log_clock(None) is None


def test_hard_cap_is_named_in_the_message(analyze: Any, mocker: MockerFixture) -> None:
    mocker.patch.dict(
        current_app.config, {"DOCTOR_THRESHOLDS": {"max_suggested_timeout": 1000}}
    )
    analyze.chart_info.return_value = {1: 600}
    findings, _ = analyze(_gap_rows([60] * 5))
    expired = _checks(findings)["usage_expired_misses"]
    assert expired.action is not None
    assert expired.action["value"] == 1000
    assert "capped at 1000 s (max_suggested_timeout)" in expired.message


def test_expired_misses_need_a_minimum_count(analyze: Any) -> None:
    analyze.chart_info.return_value = {1: 600}
    findings, summary = analyze(_gap_rows([11, 12, 13, 14]))
    assert "usage_expired_misses" not in _checks(findings)
    assert summary["charts"][0]["suggested_timeout"] is None


def test_expired_misses_suggestion_is_capped_per_step(analyze: Any) -> None:
    analyze.chart_info.return_value = {1: 600}
    findings, _ = analyze(_gap_rows([60] * 5))  # 3600 s gaps, cap is 4 x 600
    expired = _checks(findings)["usage_expired_misses"]
    assert expired.action is not None
    assert expired.action["value"] == 2400
    assert "would have served 0 of them" in expired.message
    assert "capped at 4x the current timeout; run again after it settles" in (
        expired.message
    )


def test_no_action_when_a_longer_timeout_would_not_help(analyze: Any) -> None:
    # Every repeat is within the timeout: evictions, not expiry.
    findings, summary = analyze([_miss(minutes_ago=100 + i) for i in range(10)])
    assert _checks(findings)["usage_avoidable_misses"].action is None
    assert summary["charts"][0]["suggested_timeout"] is None


def test_suggested_timeout() -> None:
    gaps = [(g, 1.0, False) for g in (700.4, 710.0, 720.0, 729.5, 740.0)]
    chart = usage._Chart(misses_seen=[(None, 1.0, False), *gaps])
    assert usage._suggested_timeout(chart, 600) == 730  # p75, rounded up
    assert usage._suggested_timeout(chart, 731) is None  # fewer than 5 expired
    assert usage._suggested_timeout(chart, 0) is None  # never expires
    assert usage._suggested_timeout(chart, None) is None
    assert usage._suggested_timeout(chart, -1) is None  # cache disabled
    assert usage._suggested_timeout(usage._Chart(), 600) is None  # no gaps
    long = usage._Chart(misses_seen=[(10 * DAY, 1.0, False)] * 5)
    assert usage._suggested_timeout(long, 1000) == 3600  # capped at one hour
    assert usage._suggested_timeout(long, 3600) is None


@pytest.mark.parametrize("minimum", [0, -3])
def test_suggested_timeout_without_expired_misses_at_a_zero_threshold(
    mocker: MockerFixture, minimum: int
) -> None:
    mocker.patch.dict(
        current_app.config, {"DOCTOR_THRESHOLDS": {"min_expired_misses": minimum}}
    )
    # A threshold of 0 or less must not ask for a percentile of no gaps.
    assert usage._suggested_timeout(usage._Chart(), 600) is None


def test_thresholds_come_from_config(analyze: Any, mocker: MockerFixture) -> None:
    rows = [_miss(minutes_ago=100 + i, queries=[{"i": i}]) for i in range(8)]
    findings, _ = analyze(rows)
    assert _checks(findings)["usage_hit_rate"].status == OK  # 8 requests < 20
    mocker.patch.dict(
        current_app.config,
        {"DOCTOR_THRESHOLDS": {"min_requests": 5, "low_hit_rate": 0.9}},
    )
    findings, _ = analyze(rows)
    assert _checks(findings)["usage_hit_rate"].status == WARN


def test_event_fields_come_from_the_events_parser() -> None:
    row = _row(query_ms=[5.0], cache_age_s=[None], user_id=9, queries=[{"a": 1}])
    event = usage._event(row)
    assert (event.kind, event.ms, event.user_id) == ("miss", 5.0, 9)
    assert event.payload is not None
    assert usage._event(_row(query_ms=[None], cache_age_s=[3])).payload is None


def test_findings_ranked_by_avoidable_engine_time(analyze: Any) -> None:
    # Chart 1: many misses, all on distinct payloads, so none avoidable.
    many = [
        _miss(ms=100.0, slice_id=1, queries=[{"i": i}], minutes_ago=500 + i)
        for i in range(40)
    ]
    # Chart 2: fewer misses, but each repeats the last payload and is slow.
    few = [_miss(ms=8000.0, slice_id=2, minutes_ago=200 + i) for i in range(8)]
    findings, summary = analyze(few + many)
    assert [c["chart_id"] for c in summary["charts"]] == [2, 1]
    assert summary["charts"][0]["avoidable_ms"] == 56000.0
    first = next(f for f in findings if "(chart " in f.message)
    assert first.check == "usage_avoidable_misses"
    assert first.message.startswith("Users (chart 2):")
    assert first.details[0] == "chart: Users"


def test_cost_without_expiry_counts_every_repeat() -> None:
    chart = usage._Chart(
        hits=1, misses_seen=[(None, 100.0, False), (5 * DAY, 300.0, False)]
    )
    assert usage._cost(chart, None)["avoidable_misses"] == 1
    assert usage._cost(chart, 0)["avoidable_ms"] == 300.0
    assert usage._cost(chart, DAY)["avoidable_misses"] == 0
    assert usage._cost(usage._Chart(hits=3), DAY)["saved_ms"] is None
    assert usage._cost(chart, -1)["avoidable_misses"] == 0
    assert usage._cost(chart, -1)["cache_disabled"] is True


def test_invalid_arguments() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        usage.collect_usage_findings(days=0)
    with pytest.raises(ValueError, match="at least 1"):
        usage.usage_summary(limit=0)


def test_public_functions(analyze: Any, mocker: MockerFixture) -> None:
    mocker.patch.object(usage, "_read_events", return_value=([], 0, 0))
    assert usage.collect_usage_findings(3, 10)[0].check == "usage_coverage"
    assert usage.usage_summary(3, 10)["window"]["days"] == 3


def test_read_events_newest_first_within_window(
    session: Session, mocker: MockerFixture
) -> None:
    from superset.models.core import Log

    Log.metadata.create_all(session.get_bind(), tables=[Log.__table__])
    session.add_all(
        [
            Log(action=ACTION, dttm=NOW - timedelta(days=10), json="{}"),
            Log(action=ACTION, dttm=NOW - timedelta(days=2), json="{}"),
            Log(action="other", dttm=NOW - timedelta(days=1), json="{}"),
            Log(action=ACTION, dttm=NOW - timedelta(days=1), json="{}"),
            Log(action=ACTION, dttm=NOW, json="{}"),
        ]
    )
    session.flush()
    events, first_id, last_id = usage._read_events(NOW - timedelta(days=7), 2)
    assert [e.dttm for e in events] == [NOW, NOW - timedelta(days=1)]
    assert (first_id, last_id) == (1, 5)
    assert len(usage._read_events(NOW - timedelta(days=7), 100)[0]) == 3
    mocker.patch.dict(current_app.config, {"DOCTOR_THRESHOLDS": {"scan_cap": 2}})
    events, first_id, _ = usage._read_events(NOW - timedelta(days=7), 100)
    assert (len(events), first_id) == (2, 4)  # only ids 4 and 5 are scanned


def test_chart_timeouts_resolve_chart_dataset_database_then_default(
    mocker: MockerFixture, local_zone: Any
) -> None:
    query = mocker.patch.object(usage.db.session, "query")
    changed = NOW - timedelta(days=2)
    # Naive local changed_on equals UTC only when the process zone is UTC.
    local_zone("UTC")
    query.return_value.outerjoin.return_value.outerjoin.return_value.filter.return_value = [  # noqa: E501
        (1, 60, changed, None, 500, None, None),
        (2, None, changed, 120, 500, None, None),
        (3, None, changed, None, None, None, None),
        (4, None, changed, None, 500, None, None),
    ]
    mocker.patch.dict(
        current_app.config,
        {"DATA_CACHE_CONFIG": {"CACHE_DEFAULT_TIMEOUT": 300}},
    )
    assert usage._chart_timeouts([1, 2, 3, 4]) == {
        1: usage._Timeout(60, 60, changed),
        2: usage._Timeout(None, 120, changed),
        3: usage._Timeout(None, 300, changed),
        4: usage._Timeout(None, 500, changed),  # inherited from the database
    }
    # The query must select columns, not the SqlaTable.cache_timeout property.
    assert all(hasattr(arg, "__clause_element__") for arg in query.call_args.args)


def test_names_are_loaded_for_the_given_ids_only(mocker: MockerFixture) -> None:
    query = mocker.patch.object(usage.db.session, "query")
    query.return_value.filter.side_effect = [[(1, "a\x00b")], [(10, "Sales")]]
    assert usage._names([1], [10]) == ({1: "ab"}, {10: "Sales"})


def test_only_the_costliest_charts_get_names(
    analyze: Any, mocker: MockerFixture
) -> None:
    mocker.patch.object(usage, "TOP_CHARTS", 1)
    analyze.chart_info.return_value = {1: DAY, 2: DAY}
    rows = [_miss(slice_id=2) for _ in range(6)] + [_miss(slice_id=1)]
    _, summary = analyze(rows)
    assert [c["chart_id"] for c in summary["charts"]] == [2]
    usage._names.assert_called_once_with([2], [10])  # type: ignore[attr-defined]


def test_usage_is_a_registered_check(mocker: MockerFixture) -> None:
    check = CHECKS["usage"]
    assert check.needs == {"metadata_db"}
    findings = [Result(WARN, "Chart 1: slow.", details=("chart: a",))]
    mocker.patch.object(usage, "analyze_usage", return_value=(findings, {}))
    results = run_checks("usage", verbose=True, checks=[check])
    assert [(r.status, r.check, r.area, r.details) for r in results] == [
        (WARN, "usage", "Usage", ("chart: a",))
    ]


def test_hits_do_not_extend_the_timeout(analyze: Any) -> None:
    analyze.chart_info.return_value = {1: 3600}
    timeline = [
        _miss(minutes_ago=120),
        _hit(minutes_ago=90),  # 30 min
        _hit(minutes_ago=61),  # 59 min
        _miss(minutes_ago=59),  # 61 min after the write: expired
    ]
    _, summary = analyze(list(reversed(timeline)))
    assert summary["charts"][0]["avoidable_misses"] == 0


def test_forced_misses_are_not_avoidable_but_still_write(analyze: Any) -> None:
    analyze.chart_info.return_value = {1: 3600}
    timeline = [
        _miss(minutes_ago=100),
        _miss(minutes_ago=90, force=True),  # counted as forced, not avoidable
        _miss(minutes_ago=80),  # 10 min after the forced write: avoidable
    ]
    _, summary = analyze(list(reversed(timeline)))
    assert summary["charts"][0]["avoidable_misses"] == 1
    assert summary["charts"][0]["forced"] == 1


def test_disabled_cache_is_its_own_finding(analyze: Any) -> None:
    analyze.chart_info.return_value = {1: -1}
    findings, summary = analyze([_miss(minutes_ago=100 + i) for i in range(6)])
    checks = _checks(findings)
    assert "usage_cache_disabled" in checks
    assert "usage_avoidable_misses" not in checks
    assert summary["charts"][0]["cache_disabled"] is True


def test_marked_read_backs_are_not_hits_or_requests(analyze: Any) -> None:
    timeline = (
        [_async(minutes_ago=300 + i) for i in range(10)]  # before the marker
        + [_hit(minutes_ago=200 + i) for i in range(10)]  # their read backs
        + [_async(minutes_ago=150 + i) for i in range(3)]
        + [_hit(minutes_ago=100 + i, async_read_back="true") for i in range(3)]
        + [_hit(minutes_ago=50 + i) for i in range(2)]  # real hits
    )
    _, summary = analyze(list(reversed(timeline)))
    chart = summary["charts"][0]
    assert summary["skipped"]["read_backs"] == 3
    assert chart["hits"] == 2
    assert chart["requests"] == 15  # 12 hits + 13 async - 10 unmarked replays


def test_payload_from_form_data_and_non_json_formats(analyze: Any) -> None:
    rows = [_hit(form_data={"a": i}, minutes_ago=10 + i) for i in range(25)] + [
        _hit(result_format="csv")
    ]
    _, summary = analyze(rows)
    assert summary["charts"][0]["distinct_payloads"] == 25
    assert summary["skipped"]["not_data"] == 1


def test_unpriced_async_and_small_samples(analyze: Any) -> None:
    findings, summary = analyze([_async(minutes_ago=100 + i) for i in range(6)])
    avoidable = _checks(findings)["usage_avoidable_misses"]
    assert "5 async misses are unpriced" in avoidable.message
    chart = summary["charts"][0]
    assert chart["saved_ms"] is None
    assert chart["miss_p90_ms"] is None


def test_async_results_live_at_least_the_min_ttl() -> None:
    chart = usage._Chart(misses_seen=[(None, None, True), (400.0, None, True)])
    assert usage._cost(chart, 60, 0)["avoidable_misses"] == 0
    assert usage._cost(chart, 60, 600)["avoidable_misses"] == 1


def test_event_cleans_ids_and_ignores_bool_query_ms() -> None:
    row = _row(query_ms=[True], cache_age_s=[None])
    assert usage._event(row).kind == "hit"
    assert usage._clean("a\x00b\n" + "x" * 100) == "ab" + "x" * 78


def test_usage_module_does_not_import_models_at_import_time() -> None:
    """The CLI imports the checks before the app is set up, so importing
    superset.doctor.usage must not import the models."""
    import ast
    from pathlib import Path

    import superset.doctor.usage as module

    tree = ast.parse(Path(module.__file__).read_text())
    top_level = [
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module
    ]
    assert not [
        m for m in top_level if m.startswith(("superset.models", "superset.connectors"))
    ]


def test_inherited_timeout_scope_starts_at_the_source_change(
    mocker: MockerFixture, local_zone: Any
) -> None:
    local_zone("UTC")
    query = mocker.patch.object(usage.db.session, "query")
    chart = NOW - timedelta(days=5)
    table = NOW - timedelta(days=2)
    database = NOW - timedelta(days=1)
    old = NOW - timedelta(days=9)
    query.return_value.outerjoin.return_value.outerjoin.return_value.filter.return_value = [  # noqa: E501
        (1, None, chart, 120, 500, table, database),  # dataset supplies it
        (2, None, chart, None, 500, table, database),  # database supplies it
        (3, 60, chart, 120, 500, table, database),  # own timeout: chart only
        (4, None, chart, None, None, table, database),  # default: chart only
        (5, None, chart, 120, None, old, None),  # source older than the chart
    ]
    mocker.patch.dict(current_app.config, {"DATA_CACHE_CONFIG": {}})
    changed = {
        k: v.changed_on for k, v in usage._chart_timeouts([1, 2, 3, 4, 5]).items()
    }
    assert changed == {1: table, 2: database, 3: chart, 4: chart, 5: chart}
