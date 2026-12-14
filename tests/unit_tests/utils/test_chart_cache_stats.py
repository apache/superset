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

from datetime import datetime, timedelta
from unittest.mock import MagicMock

from pytest_mock import MockerFixture

from superset.utils import chart_cache_stats as stats_utils, json


def test_effective_cache_timeout() -> None:
    config = {
        "DATA_CACHE_CONFIG": {"CACHE_DEFAULT_TIMEOUT": 600},
        "CACHE_DEFAULT_TIMEOUT": 86400,
    }
    chart = MagicMock(cache_timeout=None)
    datasource = MagicMock(cache_timeout=None)

    assert stats_utils.effective_cache_timeout(chart, datasource, config) == (
        600,
        "DATA_CACHE_CONFIG",
    )
    assert stats_utils.effective_cache_timeout(
        chart, datasource, {"DATA_CACHE_CONFIG": {}, "CACHE_DEFAULT_TIMEOUT": 86400}
    ) == (86400, "CACHE_DEFAULT_TIMEOUT")
    # The public property, which already falls back to the database's timeout.
    datasource.cache_timeout = 0
    assert stats_utils.effective_cache_timeout(chart, datasource, config) == (
        0,
        "dataset",
    )
    chart.cache_timeout = 60
    assert stats_utils.effective_cache_timeout(chart, datasource, config) == (
        60,
        "chart",
    )


def test_summarize_chart_requests() -> None:
    now = datetime(2026, 12, 9, 12)
    rows = [
        (
            now,
            json.dumps({"cache_age_s": [None], "query_ms": [120.5], "row_count": [10]}),
        ),
        (
            now - timedelta(hours=1),
            json.dumps({"cache_age_s": [30, None], "query_ms": [None, 80.0]}),
        ),
        (now - timedelta(hours=2), json.dumps({"async_submitted": True})),
        (now - timedelta(hours=3), json.dumps({"is_cached": [True]})),
        (now - timedelta(hours=4), "not json"),
        (now - timedelta(hours=5), None),
        (now - timedelta(hours=6), json.dumps({"query_ms": [True, "7"]})),
    ]

    stats = stats_utils.summarize_chart_requests(rows, window_days=7, max_rows=1000)

    assert list(stats)[:2] == ["cache_miss_query_ms_total", "cache_hit_rate"]
    assert stats["cache_miss_query_ms_total"] == 200.5
    assert stats["cache_hit_rate"] == round(1 / 4, 4)
    assert stats["requests"] == 7
    assert stats["capped"] is False
    assert stats["id_capped"] is False
    assert stats["requests_with_query_details"] == 3
    assert stats["async_submitted_requests"] == 1
    assert (stats["cached_queries"], stats["executed_queries"]) == (1, 3)
    assert stats["query_ms_p50"] == 120.5
    assert stats["query_ms_max"] == 120.5
    assert stats["max_row_count"] == 10
    assert stats["covered_to"] == now.isoformat()
    assert stats["covered_from"] == (now - timedelta(hours=6)).isoformat()


def test_summarize_chart_requests_empty_and_capped() -> None:
    empty = stats_utils.summarize_chart_requests([], 7, 10)
    assert empty["requests"] == 0
    assert empty["cache_hit_rate"] is None
    assert empty["covered_from"] is None
    capped = stats_utils.summarize_chart_requests([(datetime(2026, 1, 1), "{}")], 7, 1)
    assert capped["capped"] is True


def test_chart_request_stats_bounds_the_scan(mocker: MockerFixture) -> None:
    session = mocker.patch("superset.db.session")
    query = session.query.return_value
    query.scalar.return_value = stats_utils.SCAN_CAP + 50_000
    limited = query.filter.return_value.order_by.return_value.limit
    limited.return_value.all.return_value = [
        (datetime(2026, 12, 9), json.dumps({"query_ms": [5.0]}))
    ]

    stats = stats_utils.chart_request_stats(42, window_days=3, max_rows=50)

    limited.assert_called_once_with(50)
    id_filter = query.filter.call_args.args[0]
    assert id_filter.right.value == 50_001
    assert stats["executed_queries"] == 1
    assert stats["window_days"] == 3
    assert stats["id_capped"] is True


def test_chart_request_stats_empty_logs(mocker: MockerFixture) -> None:
    session = mocker.patch("superset.db.session")
    session.query.return_value.scalar.return_value = None

    stats = stats_utils.chart_request_stats(42, window_days=7, max_rows=50)

    assert stats["requests"] == 0
    session.query.return_value.filter.assert_not_called()


def test_summarize_chart_requests_async_read_back_and_legacy() -> None:
    now = datetime(2026, 1, 1)
    submitted = (now, json.dumps({"async_submitted": True}))
    read_back = (
        now,
        json.dumps({"async_read_back": True, "cache_age_s": [5], "query_ms": [None]}),
    )
    legacy = (now, json.dumps({"cache_age_s": [5], "query_ms": [None]}))

    marked = stats_utils.summarize_chart_requests([submitted, read_back], 7, 10)
    assert marked["requests"] == 1
    assert marked["read_back_requests"] == 1
    assert (marked["cached_queries"], marked["executed_queries"]) == (0, 1)
    assert marked["cache_hit_rate"] == 0.0
    assert marked["cache_miss_query_ms_total"] is None

    old = stats_utils.summarize_chart_requests([legacy], 7, 10)
    assert old["requests"] == 1
    assert old["read_back_requests"] == 0
    assert (old["cached_queries"], old["executed_queries"]) == (1, 0)


def test_summarize_chart_requests_async_read_back_logged_as_string() -> None:
    # The marker arrives as the query arg ``async_read_back=true``, so the event
    # logger records the string "true" (see test_data_logs_async_read_back_marker).
    now = datetime(2026, 1, 1)
    submitted = (now, json.dumps({"async_submitted": True}))
    read_back = (
        now,
        json.dumps({"async_read_back": "true", "cache_age_s": [5], "query_ms": [None]}),
    )

    stats = stats_utils.summarize_chart_requests([submitted, read_back], 7, 10)

    assert stats["requests"] == 1
    assert stats["read_back_requests"] == 1
    assert (stats["cached_queries"], stats["executed_queries"]) == (0, 1)
    assert stats["cache_hit_rate"] == 0.0
