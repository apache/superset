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

from superset.doctor import events
from superset.utils import json

NOW = datetime(2026, 12, 9, 12)


def _event(record: Any, **row: Any) -> events.ChartDataEvent:
    raw = record if record is None or isinstance(record, str) else json.dumps(record)
    return events.parse_event(
        SimpleNamespace(
            **{
                "id": 1,
                "dttm": NOW,
                "slice_id": 7,
                "dashboard_id": 3,
                **row,
                "json": raw,
            }
        )
    )


def test_hit_has_cache_age_and_no_time() -> None:
    event = _event({"query_ms": [None, None], "cache_age_s": [40, 300]})

    assert (event.is_cached, event.query_ms, event.cache_age_s) == (True, None, 300)
    assert (event.slice_id, event.dashboard_id, event.dttm) == (7, 3, NOW)


def test_miss_sums_the_queries_that_ran() -> None:
    event = _event({"query_ms": [120.5, None, 30], "cache_age_s": [None, 9, None]})

    assert (event.is_cached, event.query_ms, event.cache_age_s) == (False, 150.5, None)


@pytest.mark.parametrize("marker", [True, "true", "True", "1"])
def test_async_read_back_is_not_a_hit(marker: Any) -> None:
    """The read-back of an async result also reports query_ms None, like a hit."""
    event = _event({"query_ms": [None], "async_read_back": marker})

    assert event.async_read_back is True
    assert event.is_cached is None


def test_async_read_back_false_is_an_ordinary_hit() -> None:
    event = _event({"query_ms": [None], "async_read_back": "false"})

    assert (event.async_read_back, event.is_cached) == (False, True)


def test_async_submitted_is_a_miss_with_unknown_time() -> None:
    event = _event({"async_submitted": True})

    assert (event.async_submitted, event.is_cached, event.query_ms) == (
        True,
        False,
        None,
    )


@pytest.mark.parametrize(
    "force, forced", [(True, True), ("true", True), ("false", False), (None, False)]
)
def test_forced(force: Any, forced: bool) -> None:
    assert _event({"query_ms": [5], "force": force}).forced is forced


@pytest.mark.parametrize(
    "record, is_cached",
    [
        (None, None),
        ("not json", None),
        ("[1, 2]", None),
        ({}, None),
        # Rows from before query_ms was logged.
        ({"is_cached": True}, True),
        ({"is_cached": [True, False]}, False),
        ({"is_cached": [True, None]}, None),
    ],
)
def test_rows_without_cache_fields(record: Any, is_cached: bool | None) -> None:
    event = _event(record)

    assert event.is_cached is is_cached
    assert event.query_ms is None


def test_payload_compares_queries_regardless_of_key_order() -> None:
    first = _event({"query_ms": [1], "queries": [{"a": 1, "b": 2}]})
    same = _event({"query_ms": [1], "queries": [{"b": 2, "a": 1}]})
    other = _event({"query_ms": [1], "form_data": {"a": 1}})

    assert first.payload == same.payload != other.payload
    assert _event({"query_ms": [1]}).payload is None


def test_user_and_data_fields() -> None:
    event = _event({"query_ms": [1]}, user_id=4)
    assert (event.user_id, event.is_data, event.has_details) == (4, True, True)
    assert _event({"query_ms": [1]}).user_id is None  # row without a user_id
    assert _event({"query_ms": [None], "result_type": "query"}).is_data is False
    assert _event({"query_ms": [None], "result_format": "CSV"}).is_data is False
    assert _event({"query_ms": [None], "result_format": "json"}).is_data is True


@pytest.mark.parametrize(
    ("record", "has_details"),
    [
        ({"query_ms": [None]}, True),
        ({"async_submitted": True}, True),
        ({"is_cached": [True]}, False),
        ("not json", False),
        (None, False),
    ],
)
def test_has_details(record: Any, has_details: bool) -> None:
    assert _event(record).has_details is has_details


def _logs(session: Session) -> None:
    from superset.models.core import Log

    Log.metadata.create_all(session.get_bind(), tables=[Log.__table__])
    session.add_all(
        [
            Log(action=events.ACTION, dttm=NOW - timedelta(days=10), json="{}"),
            Log(action=events.ACTION, dttm=NOW - timedelta(days=2), json="{}"),
            Log(action="other", dttm=NOW - timedelta(days=1), json="{}"),
            Log(action=events.ACTION, dttm=NOW - timedelta(days=1), json="{}"),
            Log(action=events.ACTION, dttm=NOW, json="{}"),
        ]
    )
    session.flush()


def test_iter_events_newest_first_within_window(session: Session) -> None:
    _logs(session)

    ids = events.scan_range()
    assert (ids.start, ids.stop) == (1, 6)
    assert [e.id for e in events.iter_events(ids)] == [5, 4, 2, 1]
    assert [e.id for e in events.iter_events(since=NOW - timedelta(days=7))] == [
        5,
        4,
        2,
    ]


def test_iter_events_limit(session: Session) -> None:
    _logs(session)

    assert [e.id for e in events.iter_events(limit=2)] == [5, 4]


def test_iter_events_reads_only_the_newest_scan_cap_ids(
    session: Session, mocker: MockerFixture
) -> None:
    _logs(session)
    mocker.patch.dict(current_app.config, {"DOCTOR_THRESHOLDS": {"scan_cap": 2}})

    ids = events.scan_range()
    assert (ids.start, ids.stop) == (4, 6)  # id > max_id - scan_cap
    assert [e.id for e in events.iter_events(ids)] == [5, 4]


def test_iter_events_with_empty_logs(session: Session) -> None:
    from superset.models.core import Log

    Log.metadata.create_all(session.get_bind(), tables=[Log.__table__])

    assert not events.scan_range()
    assert list(events.iter_events()) == []


def test_events_module_does_not_import_models_at_import_time() -> None:
    """The CLI imports the checks before the app is set up, so importing
    superset.doctor.events must not import the models."""
    import ast
    from pathlib import Path

    import superset.doctor.events as module

    tree = ast.parse(Path(module.__file__).read_text())
    top_level = [
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module
    ]
    assert not [m for m in top_level if m.startswith("superset.models")]
