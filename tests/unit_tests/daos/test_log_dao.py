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
from datetime import timedelta
from typing import Any

from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset.daos.log import LogDAO
from superset.models.core import Log
from superset.utils import json
from superset.utils.dates import naive_utcnow


def _log(
    payload: dict[str, Any],
    duration_ms: int | None = 100,
    slice_id: int = 1,
    action: str = "ChartDataRestApi.data",
    days_ago: int = 0,
) -> Log:
    """Build a log row the way ``DBEventLogger`` stores a chart data request."""
    return Log(
        action=action,
        slice_id=slice_id,
        duration_ms=duration_ms,
        dttm=naive_utcnow() - timedelta(days=days_ago),
        json=json.dumps(
            {
                "path": "/api/v1/chart/data",
                "result_format": "json",
                "result_type": "full",
                **payload,
            }
        ),
    )


def test_get_chart_cache_usage(session: Session) -> None:
    """Only recent chart renders are counted, misses are timed."""
    Log.__table__.create(session.get_bind())
    session.add_all(
        [
            # hits: sync (list), async served from cache (scalar), multi-query
            _log({"is_cached": [True]}, duration_ms=100),
            _log({"async_mode": True, "is_cached": True}, duration_ms=10),
            _log({"is_cached": [True, True]}, duration_ms=20),
            # a nested "type" is not the result type
            _log({"is_cached": [True], "datasource": {"id": 1, "type": "query"}}),
            # misses: queried, partly queried, an error without is_cached
            _log({"is_cached": [None]}, duration_ms=3000),
            _log({"is_cached": [True, False]}, duration_ms=2000),
            _log({"is_cached": [False]}, duration_ms=1000),
            _log({}, duration_ms=50),
            # not a chart render: samples, drill detail, post processed,
            # "view query" (GET args), CSV and XLSX exports
            _log({"is_cached": [None], "result_type": "samples"}),
            _log({"is_cached": [None], "result_type": "drill_detail"}),
            _log({"is_cached": [None], "result_type": "post_processed"}),
            _log({"is_cached": [None], "type": "query"}),
            _log({"is_cached": [True], "result_format": "csv"}),
            _log({"is_cached": [None], "format": "xlsx"}),
            # older than 7 days
            _log({"is_cached": [True]}, days_ago=8),
            # another chart
            _log({"is_cached": [True]}, slice_id=2),
            # other rows the same request writes
            _log({"is_cached": [True]}, action="_get_data_response"),
            _log({}, action="ChartDataRestApi.json_dumps"),
        ]
    )
    session.flush()

    assert LogDAO.get_chart_cache_usage(1) == {
        "loads": 8,
        "cache_hits": 4,
        "cache_misses": 4,
        "hit_rate": 0.5,
        "median_query_ms": 1000,
        "p90_query_ms": 3000,
        "sampled": False,
    }


def test_get_chart_cache_usage_percentiles(session: Session) -> None:
    """Median and p90 use the lower middle and the nearest rank of the misses."""
    Log.__table__.create(session.get_bind())
    session.add_all(
        [_log({"is_cached": [None]}, duration_ms=ms) for ms in range(100, 2100, 100)]
        + [
            # no duration: counted, not timed
            _log({"is_cached": [None]}, duration_ms=None),
            # hits are never timed
            _log({"is_cached": [True]}, duration_ms=99_999),
        ]
    )
    session.flush()

    assert LogDAO.get_chart_cache_usage(1) == {
        "loads": 22,
        "cache_hits": 1,
        "cache_misses": 21,
        "hit_rate": 1 / 22,
        "median_query_ms": 1000,
        "p90_query_ms": 1800,
        "sampled": False,
    }


def test_get_chart_cache_usage_async(session: Session) -> None:
    """A 202 is one miss, and the repeat request that reads the result is not
    counted again."""
    Log.__table__.create(session.get_bind())
    session.add_all(
        [
            # a miss: the 202 that queued the query, then the repeat request
            _log({"async_mode": True, "async_submitted": True}, duration_ms=30),
            _log({"is_cached": [True]}, duration_ms=40),
            # a hit answered from the cache right away
            _log({"async_mode": True, "is_cached": True}, duration_ms=10),
        ]
    )
    session.flush()

    assert LogDAO.get_chart_cache_usage(1) == {
        "loads": 2,
        "cache_hits": 1,
        "cache_misses": 1,
        "hit_rate": 0.5,
        "median_query_ms": None,
        "p90_query_ms": None,
        "sampled": False,
    }


def test_get_chart_cache_usage_async_abandoned(session: Session) -> None:
    """A 202 without a repeat request does not cancel async cache hits."""
    Log.__table__.create(session.get_bind())
    session.add_all(
        [
            # the user left before the task finished: no repeat request
            _log({"async_mode": True, "async_submitted": True}, duration_ms=30),
            _log({"async_mode": True, "async_submitted": True}, duration_ms=30),
            # hits answered from the cache right away
            _log({"async_mode": True, "is_cached": True}, duration_ms=10),
            _log({"async_mode": True, "is_cached": [True, True]}, duration_ms=10),
        ]
    )
    session.flush()

    usage = LogDAO.get_chart_cache_usage(1)

    assert (usage["loads"], usage["cache_hits"], usage["cache_misses"]) == (4, 2, 2)


def test_get_chart_cache_usage_async_failed(session: Session) -> None:
    """An async request that fails before the job is queued is a plain miss: only
    a row marked ``async_submitted`` cancels a repeat request."""
    Log.__table__.create(session.get_bind())
    session.add_all(
        [
            # rejected (e.g. a 400): ``async_mode`` from the body, nothing else
            _log({"async_mode": True}, duration_ms=30),
            # a query arg is a string, not the marker the 202 path writes
            _log({"async_mode": True, "async_submitted": "true"}, duration_ms=50),
            # unrelated cache hits of other renders
            _log({"is_cached": [True]}, duration_ms=40),
            _log({"is_cached": [True]}, duration_ms=40),
        ]
    )
    session.flush()

    assert LogDAO.get_chart_cache_usage(1) == {
        "loads": 4,
        "cache_hits": 2,
        "cache_misses": 2,
        "hit_rate": 0.5,
        "median_query_ms": 30,
        "p90_query_ms": 50,
        "sampled": False,
    }


def test_get_chart_cache_usage_sampled(mocker: MockerFixture, session: Session) -> None:
    """Only the newest rows up to the cap are read, and the result says so."""
    mocker.patch("superset.daos.log.CHART_CACHE_USAGE_MAX_ROWS", 3)
    Log.__table__.create(session.get_bind())
    session.add_all(
        [
            _log({"is_cached": [None]}, days_ago=2),
            *(_log({"is_cached": [True]}) for _ in range(3)),
        ]
    )
    session.flush()

    usage = LogDAO.get_chart_cache_usage(1)

    assert (usage["loads"], usage["cache_hits"], usage["sampled"]) == (3, 3, True)


def test_get_chart_cache_usage_no_data(session: Session) -> None:
    """A chart without logged renders reports zeros and no times."""
    Log.__table__.create(session.get_bind())

    assert LogDAO.get_chart_cache_usage(1) == {
        "loads": 0,
        "cache_hits": 0,
        "cache_misses": 0,
        "hit_rate": None,
        "median_query_ms": None,
        "p90_query_ms": None,
        "sampled": False,
    }
