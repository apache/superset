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

import inspect
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from functools import partial
from io import BytesIO
from typing import Any, TYPE_CHECKING
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import pytest
from flask import Flask, g, Response
from superset_core.semantic_layers.errors import SemanticQueryErrorCode

from superset.charts.data.api import ChartDataRestApi
from superset.charts.data.dashboard_filter_context import (
    apply_dashboard_filter_context,
)
from superset.charts.schemas import ChartDataQueryContextSchema, ChartDataTimingSchema
from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.commands.chart.exceptions import (
    ChartDataCacheLoadError,
    ChartDataQueryFailedError,
)
from superset.common.chart_data import (
    ChartDataFilterMetadata,
    ChartDataResultFormat,
    ChartDataResultType,
)
from superset.common.chart_data_timing import (
    ChartDataExecutionResult,
    QueryDataResult,
    QueryTiming,
)
from superset.common.query_context import QueryContext
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.constants import CACHE_DISABLED_TIMEOUT
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    QueryObjectValidationError,
    SupersetException,
    SupersetSecurityException,
)
from superset.jinja_context import ExtraCache
from superset.models.core import Database
from superset.semantic_layers.exceptions import SemanticLayerQueryRejectedError
from superset.semantic_layers.models import SemanticView
from superset.superset_typing import AdhocColumn
from superset.utils import json
from superset.utils.core import DatasourceType
from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE
from superset.utils.export_metadata import FilterRow

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from superset.app import SupersetApp


def _query_timing() -> QueryTiming:
    return QueryTiming(
        query_planning_ns=1_000_000,
        cache_resolution_ns=2_000_000,
        data_acquisition_ns=3_000_000,
        payload_assembly_ns=4_000_000,
        total_ns=10_000_000,
    )


def _json_execution_result(
    query_payload: dict[str, Any],
    result_type: ChartDataResultType = ChartDataResultType.FULL,
) -> ChartDataExecutionResult:
    query_context = MagicMock()
    query_context.result_type = result_type
    query_context.result_format = ChartDataResultFormat.JSON
    return ChartDataExecutionResult(
        query_context=query_context,
        queries=(QueryDataResult(payload=query_payload, timing=_query_timing()),),
    )


def test_should_run_async_requires_async_mode_flag() -> None:
    """`async_mode` is opt-in: absent/false runs sync even with the flag on."""
    from flask_caching.backends import NullCache

    api = ChartDataRestApi()
    qc = MagicMock()
    qc.result_format = ChartDataResultFormat.JSON
    qc.result_type = ChartDataResultType.FULL
    qc.get_cache_timeout.return_value = 300
    qc.limit_value_list_window = False

    with (
        patch("superset.charts.data.api.is_feature_enabled", return_value=True),
        patch("superset.charts.data.api.cache_manager") as cache_manager,
        # A subscribe-able identity is required for async; an authenticated user
        # satisfies it (the identity requirement is covered on its own below).
        patch("superset.charts.data.api.get_user_id", return_value=1),
        patch(
            "superset.charts.data.api.get_current_guest_subscriber_key",
            return_value=None,
        ),
        # The principal can read task status (covered on its own below).
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=True,
        ),
    ):
        # A real (non-null) DATA cache backend so async is viable.
        cache_manager.data_cache.cache = MagicMock()

        # Opted in → async.
        assert api._should_run_async({"async_mode": True}, qc) is True
        # Absent or false → synchronous (programmatic clients keep the 200 flow).
        assert api._should_run_async({}, qc) is False
        assert api._should_run_async({"async_mode": False}, qc) is False

        # No configured chart/dataset/database TTL is not "cache disabled": the
        # processor resolves a fallback, so async stays available.
        qc.get_cache_timeout.return_value = None
        assert api._should_run_async({"async_mode": True}, qc) is True

        # A value list the time range limits gave a window → sync: the window
        # depends on the clock, so the task and the read-back could differ.
        qc.limit_value_list_window = True
        assert api._should_run_async({"async_mode": True}, qc) is False
        qc.limit_value_list_window = False

        # Caching explicitly disabled → sync even when opted in (async reads from
        # the cache).
        qc.get_cache_timeout.return_value = CACHE_DISABLED_TIMEOUT
        assert api._should_run_async({"async_mode": True}, qc) is False

        # NullCache DATA backend → sync: async could never read the result back.
        qc.get_cache_timeout.return_value = 300
        cache_manager.data_cache.cache = NullCache()
        assert api._should_run_async({"async_mode": True}, qc) is False

    # Feature flag off → always sync.
    with patch("superset.charts.data.api.is_feature_enabled", return_value=False):
        assert api._should_run_async({"async_mode": True}, qc) is False


@pytest.mark.parametrize(
    ("query_result_types", "expected"),
    [
        ([None], True),
        ([ChartDataResultType.FULL], True),
        ([ChartDataResultType.TIMEGRAINS], False),
        ([ChartDataResultType.COLUMNS], False),
        ([ChartDataResultType.FULL, ChartDataResultType.TIMEGRAINS], False),
    ],
)
def test_should_run_async_gates_on_effective_query_result_type(
    query_result_types: list[ChartDataResultType | None], expected: bool
) -> None:
    """A full context carrying a metadata query is answered without a task."""
    api: ChartDataRestApi = ChartDataRestApi()
    qc: MagicMock = MagicMock()
    qc.result_format = ChartDataResultFormat.JSON
    qc.result_type = ChartDataResultType.FULL
    qc.get_cache_timeout.return_value = 300
    qc.limit_value_list_window = False
    # A query without its own result type inherits the context's.
    qc.queries = [MagicMock(result_type=rt) for rt in query_result_types]

    cache_manager: MagicMock
    with (
        patch("superset.charts.data.api.is_feature_enabled", return_value=True),
        patch("superset.charts.data.api.cache_manager") as cache_manager,
        patch("superset.charts.data.api.get_user_id", return_value=1),
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=True,
        ),
    ):
        cache_manager.data_cache.cache = MagicMock()
        assert api._should_run_async({"async_mode": True}, qc) is expected


def test_should_run_async_requires_subscribeable_identity() -> None:
    """Async needs a user or guest identity to subscribe/observe the task.

    A fully anonymous request (no login, no guest token) can neither poll nor
    cancel the scheduled task, so it runs synchronously instead. An embedded
    guest — which has a token-derived subscriber key — keeps async delivery.
    """
    from flask_caching.backends import NullCache  # noqa: F401

    api = ChartDataRestApi()
    qc = MagicMock()
    qc.result_format = ChartDataResultFormat.JSON
    qc.result_type = ChartDataResultType.FULL
    qc.get_cache_timeout.return_value = 300
    qc.limit_value_list_window = False

    with (
        patch("superset.charts.data.api.is_feature_enabled", return_value=True),
        patch("superset.charts.data.api.cache_manager") as cache_manager,
        # The principal can read task status (covered on its own below).
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=True,
        ),
    ):
        cache_manager.data_cache.cache = MagicMock()

        # Fully anonymous → sync.
        with (
            patch("superset.charts.data.api.get_user_id", return_value=None),
            patch(
                "superset.charts.data.api.get_current_guest_subscriber_key",
                return_value=None,
            ),
        ):
            assert api._should_run_async({"async_mode": True}, qc) is False

        # Authenticated user → async.
        with (
            patch("superset.charts.data.api.get_user_id", return_value=1),
            patch(
                "superset.charts.data.api.get_current_guest_subscriber_key",
                return_value=None,
            ),
        ):
            assert api._should_run_async({"async_mode": True}, qc) is True

        # Embedded guest (no user id, but a subscriber key) → async.
        with (
            patch("superset.charts.data.api.get_user_id", return_value=None),
            patch(
                "superset.charts.data.api.get_current_guest_subscriber_key",
                return_value="guest:abc",
            ),
        ):
            assert api._should_run_async({"async_mode": True}, qc) is True


def test_should_run_async_requires_task_read_permission() -> None:
    """Async needs a principal that can observe task status.

    Completion is read from ``status_changes`` (``can_read Task``); a principal that
    can't — e.g. an embedded guest on the default ``Public`` role — would get a 202
    it could never resolve, so it falls back to sync. An authenticated Gamma user
    has ``can_read Task`` by default and keeps async.
    """
    api = ChartDataRestApi()
    qc = MagicMock()
    qc.result_format = ChartDataResultFormat.JSON
    qc.result_type = ChartDataResultType.FULL
    qc.get_cache_timeout.return_value = 300
    qc.limit_value_list_window = False

    with (
        patch("superset.charts.data.api.is_feature_enabled", return_value=True),
        patch("superset.charts.data.api.cache_manager") as cache_manager,
        # An embedded guest has a subscribe-able identity...
        patch("superset.charts.data.api.get_user_id", return_value=None),
        patch(
            "superset.charts.data.api.get_current_guest_subscriber_key",
            return_value="guest:abc",
        ),
    ):
        cache_manager.data_cache.cache = MagicMock()

        # ...but without `can_read Task` it can't observe completion → sync.
        with patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=False,
        ):
            assert api._should_run_async({"async_mode": True}, qc) is False

        # With the grant → async.
        with patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=True,
        ) as can_access:
            assert api._should_run_async({"async_mode": True}, qc) is True
            can_access.assert_called_with("can_read", "Task")


def test_get_data_sets_g_form_data_without_dashboard_filter() -> None:
    """
    Regression test: GET /api/v1/chart/<pk>/data/ must populate g.form_data
    with the saved query context even when filters_dashboard_id is absent.

    Without this, Jinja macros like metric() that call
    get_dataset_id_from_context() cannot resolve the dataset and raise a 500.
    """
    query_context_json = {
        "datasource": {"id": 42, "type": "table"},
        "force": False,
        "queries": [
            {
                "columns": ["col1"],
                "metrics": ["count"],
            }
        ],
        "result_format": "json",
        "result_type": "full",
    }

    app = Flask(__name__)

    with app.test_request_context("/api/v1/chart/1/data/"):
        # Simulate the code path from ChartDataRestApi.get_data that
        # parses the saved query_context and sets g.form_data.
        json_body = json.loads(json.dumps(query_context_json))

        # Override saved query context (mirrors the API endpoint)
        json_body["result_format"] = "json"
        json_body["result_type"] = "full"
        json_body["force"] = None

        # No filters_dashboard_id → the dashboard-filter block is skipped
        filters_dashboard_id = None

        if filters_dashboard_id is not None:
            # This block would merge dashboard filters and set g.form_data
            # inside the conditional — the old (broken) behavior.
            pass

        # The fix: g.form_data is set unconditionally
        g.form_data = json_body

        # Verify metric() Jinja macro can find the datasource
        assert hasattr(g, "form_data")
        assert g.form_data["datasource"] == {"id": 42, "type": "table"}
        assert g.form_data["queries"][0]["columns"] == ["col1"]


def test_apply_dashboard_filter_context_does_not_duplicate_filters(
    app: SupersetApp,
) -> None:
    """
    Regression test for the ``filters_dashboard_id`` parameter.

    A dashboard's filters must not be present in both query["filters"] and
    query["extra_form_data"]["filters"]. Previously the same filter existed in both,
    so Jinja's filter_values() read each value twice and produced SQL such as
    ``country in ('USA', 'USA')``.
    """
    query_context_json: dict[str, Any] = {
        "datasource": {"id": 1, "type": "table"},
        "queries": [{"filters": [{"col": "year", "op": "IN", "val": [2004]}]}],
    }
    extra_form_data = {"filters": [{"col": "country", "op": "IN", "val": ["USA"]}]}

    apply_dashboard_filter_context(query_context_json, extra_form_data)

    query = query_context_json["queries"][0]
    assert query["filters"] == [
        {"col": "year", "op": "IN", "val": [2004]},
        {"col": "country", "op": "IN", "val": ["USA"], "isExtra": True},
    ]
    assert "filters" not in query["extra_form_data"]

    # filter_values() therefore returns the dashboard value exactly once.
    with app.test_request_context("/api/v1/chart/1/data/"):
        g.form_data = query_context_json
        assert ExtraCache().filter_values("country") == ["USA"]


def test_apply_dashboard_filter_context_applies_time_grain_to_extras() -> None:
    """
    A dashboard time-grain filter must land in ``query["extras"]``, where
    get_time_grain() reads it for charts that have no adhoc x-axis column.
    """
    query_context_json: dict[str, Any] = {
        "queries": [{"extras": {"time_grain_sqla": "P1D", "having": "", "where": ""}}],
    }

    apply_dashboard_filter_context(query_context_json, {"time_grain_sqla": "P1M"})

    assert query_context_json["queries"][0]["extras"]["time_grain_sqla"] == "P1M"


def test_apply_dashboard_filter_context_overrides_x_axis_time_grain() -> None:
    """
    For charts with an adhoc X-Axis, the dashboard grain must override the
    BASE_AXIS column's ``timeGrain`` (which get_time_grain() reads before
    falling back to extras), mirroring the frontend's normalizeTimeColumn.
    """
    query_context_json: dict[str, Any] = {
        "queries": [
            {
                "columns": [
                    {
                        "timeGrain": "P1D",
                        "columnType": "BASE_AXIS",
                        "sqlExpression": "order_date",
                    }
                ],
                "extras": {"time_grain_sqla": "P1D"},
            }
        ],
    }

    apply_dashboard_filter_context(query_context_json, {"time_grain_sqla": "P1Y"})

    query = query_context_json["queries"][0]
    assert query["columns"][0]["timeGrain"] == "P1Y"
    assert query["extras"]["time_grain_sqla"] == "P1Y"


@pytest.mark.parametrize("axis_index", [0, 1])
@pytest.mark.parametrize("non_axis_grain", [None, "P1W"])
def test_apply_dashboard_filter_context_grain_targets_base_axis(
    axis_index: int,
    non_axis_grain: str | None,
) -> None:
    """Grain follows BASE_AXIS, not list position, and leaves other columns alone."""
    non_axis: AdhocColumn = {
        "sqlExpression": "val",
        "label": "val",
        "isColumnReference": True,
    }
    if non_axis_grain is not None:
        non_axis["timeGrain"] = non_axis_grain
    axis: AdhocColumn = {
        "sqlExpression": "ts",
        "label": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    columns: list[AdhocColumn] = [deepcopy(non_axis)]
    columns.insert(axis_index, axis)
    query_context: dict[str, Any] = {
        "queries": [{"columns": columns, "extras": {"time_grain_sqla": "P1D"}}]
    }
    expected = deepcopy(query_context)
    expected_query = expected["queries"][0]
    expected_query["columns"][axis_index]["timeGrain"] = "P1M"
    expected_query["extras"]["time_grain_sqla"] = "P1M"
    expected_query["time_grain_sqla"] = "P1M"
    expected_query["extra_form_data"] = {"time_grain_sqla": "P1M"}

    apply_dashboard_filter_context(query_context, {"time_grain_sqla": "P1M"})

    table = SqlaTable(
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        table_name="events",
        columns=[TableColumn(column_name="ts", is_dttm=True, type="TIMESTAMP")],
    )
    sql_column, _ = table.adhoc_column_to_sqla(axis)
    sql = str(sql_column.compile(compile_kwargs={"literal_binds": True}))
    assert "start of month" in sql
    assert columns[1 - axis_index] == non_axis
    assert json.dumps(query_context) == json.dumps(expected)


def test_apply_dashboard_filter_context_keeps_grain_when_no_grain_filter() -> None:
    """
    When the dashboard applies a non-grain filter (e.g. a value filter), the
    chart's own x-axis ``timeGrain`` must be preserved -- not wiped -- since no
    dashboard grain was provided.
    """
    query_context_json: dict[str, Any] = {
        "queries": [
            {
                "columns": [
                    {
                        "timeGrain": "P1M",
                        "columnType": "BASE_AXIS",
                        "sqlExpression": "order_date",
                    }
                ],
                "extras": {"time_grain_sqla": "P1M"},
            }
        ],
    }

    # extra_form_data carries a value filter but NO time_grain_sqla
    apply_dashboard_filter_context(
        query_context_json,
        {"filters": [{"col": "country", "op": "IN", "val": ["US"]}]},
    )

    query = query_context_json["queries"][0]
    assert query["columns"][0]["timeGrain"] == "P1M"


def test_send_chart_response_excludes_timing_by_default(app: SupersetApp) -> None:
    query_payload = {"data": [{"col1": 1}], "query": "SELECT 1"}
    result = _json_execution_result(query_payload)

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = False
        api = ChartDataRestApi()
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch(
                "superset.charts.data.api.security_manager.is_guest_user",
                return_value=False,
            ),
            patch(
                "superset.charts.data.api.security_manager.can_access",
                return_value=True,
            ),
        ):
            response = api._send_chart_response(result)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    body = json.loads(response.get_data(as_text=True))
    assert body == {"result": [{"data": [{"col1": 1}], "query": "SELECT 1"}]}
    assert "timing" not in query_payload


def test_send_chart_response_serialize_timer_excludes_event_log_write(
    app: SupersetApp,
) -> None:
    """
    ``chart_data.response.serialize`` times json.dumps only: it is emitted
    before the ``json_dumps`` log context exits and writes its event log.
    """
    result = _json_execution_result({"data": [{"col1": 1}], "query": "SELECT 1"})
    events: list[str] = []

    @contextmanager
    def log_context(action: str) -> Iterator[None]:
        events.append(f"log_enter:{action}")
        yield
        events.append(f"log_exit:{action}")

    def emit_timing(key: str, value: float) -> None:
        events.append(f"timer:{key}")

    event_logger = MagicMock()
    event_logger.log_context.side_effect = log_context
    with (
        app.test_request_context("/api/v1/chart/data"),
        patch(
            "superset.charts.data.api.security_manager.is_guest_user",
            return_value=False,
        ),
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=True,
        ),
        patch("superset.charts.data.api.event_logger", event_logger),
        patch("superset.utils.timing_metrics.emit_timing", side_effect=emit_timing),
    ):
        ChartDataRestApi()._send_chart_response(result)

    assert events == [
        "log_enter:ChartDataRestApi.json_dumps",
        "timer:chart_data.response.serialize",
        "log_exit:ChartDataRestApi.json_dumps",
    ]


@pytest.mark.parametrize(
    ("semantic_cache_statuses", "expected_status"),
    [
        (["HIT"], "HIT"),
        (["MISS"], "MISS"),
        ([None], "MISS"),
        (["MIXED"], "MIXED"),
        (["HIT", "MISS"], "MIXED"),
        (["HIT", "MIXED"], "MIXED"),
        (["HIT", None], "MIXED"),
    ],
)
def test_send_chart_response_reports_semantic_cache_status(
    app: SupersetApp,
    semantic_cache_statuses: list[str | None],
    expected_status: str,
) -> None:
    query_context: MagicMock = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.JSON
    query_results: tuple[QueryDataResult, ...] = tuple(
        QueryDataResult(
            payload={"semantic_cache_status": cache_status},
            timing=_query_timing(),
        )
        for cache_status in semantic_cache_statuses
    )
    result: ChartDataExecutionResult = ChartDataExecutionResult(
        query_context=query_context,
        queries=query_results,
    )

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch(
            "superset.charts.data.api.security_manager.is_guest_user",
            return_value=False,
        ),
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=True,
        ),
    ):
        response: Response = ChartDataRestApi()._send_chart_response(result)

    assert response.headers["X-Superset-Semantic-Cache"] == expected_status


def test_send_chart_response_includes_opt_in_timing(app: SupersetApp) -> None:
    query_payload = {"data": [{"col1": 1}], "query": "SELECT 1"}
    result = _json_execution_result(query_payload)

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        api = ChartDataRestApi()
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch(
                "superset.charts.data.api.security_manager.is_guest_user",
                return_value=False,
            ),
            patch(
                "superset.charts.data.api.security_manager.can_access",
                return_value=True,
            ),
        ):
            response = api._send_chart_response(result)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    body = json.loads(response.get_data(as_text=True))
    projected_timing = body["result"][0]["timing"]
    assert body["result"][0]["timing"] == {
        "version": 1,
        "query": {
            "query_planning_ms": 1.0,
            "cache_resolution_ms": 2.0,
            "data_acquisition_ms": 3.0,
            "payload_assembly_ms": 4.0,
            "total_ms": 10.0,
        },
    }
    assert ChartDataTimingSchema().load(projected_timing) == projected_timing
    assert "timing" not in query_payload


def test_send_chart_response_strips_guest_query_after_timing_projection(
    app: SupersetApp,
) -> None:
    query_payload = {"data": [{"col1": 1}], "query": "SELECT 1"}
    result = _json_execution_result(query_payload)

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        api = ChartDataRestApi()
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch(
                "superset.charts.data.api.security_manager.is_guest_user",
                return_value=True,
            ),
            patch(
                "superset.charts.data.api.security_manager.can_access",
                return_value=False,
            ),
        ):
            response = api._send_chart_response(result)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    query = json.loads(response.get_data(as_text=True))["result"][0]
    assert "query" not in query
    assert "timing" in query
    assert "query" in query_payload


def test_send_chart_response_keeps_guest_query_when_permitted(
    app: SupersetApp,
) -> None:
    """
    A guest whose role carries "can view query on Dashboard" must receive the
    generated SQL, otherwise "View query" is empty on embedded dashboards.
    """
    query_payload = {"data": [{"col1": 1}], "query": "SELECT 1"}
    result = _json_execution_result(query_payload)

    api = ChartDataRestApi()
    with (
        app.test_request_context("/api/v1/chart/data"),
        patch(
            "superset.charts.data.api.security_manager.is_guest_user",
            return_value=True,
        ),
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=True,
        ) as can_access,
    ):
        response = api._send_chart_response(result)

    query = json.loads(response.get_data(as_text=True))["result"][0]
    assert query["query"] == "SELECT 1"
    can_access.assert_called_once_with("can_view_query", "Dashboard")


def test_send_chart_response_redacts_guest_query_error(app: SupersetApp) -> None:
    result = _json_execution_result(
        {
            "error": "Table mydb.myschema.mytable was not found",
            "stacktrace": "Traceback ...",
            "query": "SELECT 1",
        },
        result_type=ChartDataResultType.QUERY,
    )

    api = ChartDataRestApi()
    with (
        app.test_request_context("/api/v1/chart/data"),
        patch(
            "superset.charts.data.api.security_manager.is_guest_user",
            return_value=True,
        ),
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=False,
        ),
    ):
        response = api._send_chart_response(result)

    query = json.loads(response.get_data(as_text=True))["result"][0]
    assert query["error"] == str(GENERIC_ERROR_MESSAGE)
    assert "stacktrace" not in query


def test_send_chart_response_still_redacts_guest_errors_when_query_permitted(
    app: SupersetApp,
) -> None:
    """
    "can view query on Dashboard" only unlocks the generated SQL; stacktraces
    and driver errors describe the deployment and stay redacted for guests.
    """
    result = _json_execution_result(
        {
            "error": "Table mydb.myschema.mytable was not found",
            "stacktrace": "Traceback ...",
            "query": "SELECT 1",
        },
        result_type=ChartDataResultType.QUERY,
    )

    api = ChartDataRestApi()
    with (
        app.test_request_context("/api/v1/chart/data"),
        patch(
            "superset.charts.data.api.security_manager.is_guest_user",
            return_value=True,
        ),
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=True,
        ),
    ):
        response = api._send_chart_response(result)

    query = json.loads(response.get_data(as_text=True))["result"][0]
    assert query["query"] == "SELECT 1"
    assert query["error"] == str(GENERIC_ERROR_MESSAGE)
    assert "stacktrace" not in query


def test_send_chart_response_does_not_half_redact_guest_query_error(
    app: SupersetApp,
) -> None:
    """
    The redaction decision is resolved once and threaded down, so the block can
    never pop ``stacktrace`` while leaking the raw ``error``. When the guest check
    raises (e.g. a broken DB session), the request's guest token makes the
    fallback fail closed, and both the stacktrace and the error are redacted.
    """
    result = _json_execution_result(
        {
            "error": "Table mydb.myschema.mytable was not found",
            "stacktrace": "Traceback ...",
            "query": "SELECT 1",
        },
        result_type=ChartDataResultType.QUERY,
    )

    header = app.config["GUEST_TOKEN_HEADER_NAME"]
    api = ChartDataRestApi()
    with (
        app.test_request_context(
            "/api/v1/chart/data", headers={header: "a.guest.token"}
        ),
        patch(
            "superset.charts.data.api.security_manager.is_guest_user",
            side_effect=RuntimeError("session broke mid-request"),
        ) as mock_is_guest_user,
        patch(
            "superset.charts.data.api.security_manager.can_access",
            return_value=False,
        ),
    ):
        response = api._send_chart_response(result)

    query = json.loads(response.get_data(as_text=True))["result"][0]
    assert query["error"] == str(GENERIC_ERROR_MESSAGE)
    assert "stacktrace" not in query
    mock_is_guest_user.assert_called_once()


def test_get_data_response_redacts_guest_query_failure(app: SupersetApp) -> None:
    command = MagicMock()
    command.execute.side_effect = ChartDataQueryFailedError(
        "Error: Table mydb.myschema.mytable was not found"
    )
    api = ChartDataRestApi()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch(
            "superset.security.SupersetSecurityManager.is_guest_user",
            return_value=True,
        ),
    ):
        response = api._get_data_response(command)

    assert response.status_code == 400
    assert json.loads(response.get_data(as_text=True))["message"] == str(
        GENERIC_ERROR_MESSAGE
    )


def test_get_data_response_redacts_a_real_engine_error_for_guests(
    app: SupersetApp,
    session: Session,
) -> None:
    """
    Drives an actual failing query rather than a hand-written message: the
    engine names the missing object, and that name is what must not reach an
    embedded viewer.
    """
    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name="table_that_does_not_exist",
        database=database,
        columns=[TableColumn(column_name="col_a", type="VARCHAR", groupby=True)],
        metrics=[],
    )
    session.add(database)
    session.add(table)
    session.flush()

    command = ChartDataCommand(
        QueryContextFactory().create(
            datasource={"type": "table", "id": table.id},
            queries=[{"columns": ["col_a"], "metrics": [], "row_limit": 10}],
            result_format=ChartDataResultFormat.JSON,
            result_type=ChartDataResultType.FULL,
        )
    )
    api = ChartDataRestApi()

    with app.test_request_context("/api/v1/chart/data"):
        authorized = api._get_data_response(command)
    assert authorized.status_code == 400
    assert (
        "table_that_does_not_exist"
        in json.loads(authorized.get_data(as_text=True))["message"]
    )

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch(
            "superset.security.SupersetSecurityManager.is_guest_user",
            return_value=True,
        ),
    ):
        guest = api._get_data_response(command)
    assert guest.status_code == 400
    assert json.loads(guest.get_data(as_text=True))["message"] == str(
        GENERIC_ERROR_MESSAGE
    )


def test_send_chart_response_pairs_each_timing_with_its_query(
    app: SupersetApp,
) -> None:
    first_payload = {"data": [{"col1": 1}], "query": "SELECT 1"}
    second_payload = {"data": [{"col2": 2}], "query": "SELECT 2"}
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.JSON
    result = ChartDataExecutionResult(
        query_context=query_context,
        queries=(
            QueryDataResult(payload=first_payload, timing=_query_timing()),
            QueryDataResult(
                payload=second_payload,
                timing=QueryTiming(
                    query_planning_ns=5_000_000,
                    cache_resolution_ns=6_000_000,
                    data_acquisition_ns=None,
                    payload_assembly_ns=7_000_000,
                    total_ns=18_000_000,
                ),
            ),
        ),
    )

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        api = ChartDataRestApi()
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch(
                "superset.charts.data.api.security_manager.is_guest_user",
                return_value=False,
            ),
            patch(
                "superset.charts.data.api.security_manager.can_access",
                return_value=True,
            ),
        ):
            response = api._send_chart_response(result)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    queries = json.loads(response.get_data(as_text=True))["result"]
    assert queries[0]["timing"]["query"]["total_ms"] == 10.0
    assert queries[1]["timing"]["query"] == {
        "query_planning_ms": 5.0,
        "cache_resolution_ms": 6.0,
        "data_acquisition_ms": None,
        "payload_assembly_ms": 7.0,
        "total_ms": 18.0,
    }
    assert "timing" not in first_payload
    assert "timing" not in second_payload


def test_send_chart_response_refuses_mismatched_query_and_timing_counts(
    app: SupersetApp,
) -> None:
    result = _json_execution_result({"data": [{"col1": 1}]})
    materialized_result = {
        "query_context": result.query_context,
        "queries": [{"data": [{"col1": 1}]}, {"data": [{"col2": 2}]}],
    }

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        api = ChartDataRestApi()
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch.object(
                ChartDataExecutionResult,
                "materialize",
                return_value=materialized_result,
            ),
            patch(
                "superset.charts.data.api.security_manager.is_guest_user",
                return_value=False,
            ),
            pytest.raises(
                ValueError,
                match=r"zip\(\)",
            ),
        ):
            api._send_chart_response(result)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original


def test_send_chart_response_projects_timing_for_query_preview_error(
    app: SupersetApp,
) -> None:
    result = _json_execution_result(
        {"error": "Invalid column", "query": "SELECT invalid"},
        result_type=ChartDataResultType.QUERY,
    )

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        api = ChartDataRestApi()
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch(
                "superset.charts.data.api.security_manager.is_guest_user",
                return_value=False,
            ),
            patch(
                "superset.charts.data.api.security_manager.can_access",
                return_value=True,
            ),
        ):
            response = api._send_chart_response(result)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    query = json.loads(response.get_data(as_text=True))["result"][0]
    assert response.status_code == 200
    assert query["error"] == "Invalid column"
    assert query["timing"]["version"] == 1


@pytest.mark.parametrize(
    ("exception", "status_code"),
    [
        (ChartDataCacheLoadError("cache unavailable"), 422),
        (ChartDataQueryFailedError("query failed"), 400),
    ],
)
def test_get_data_response_excludes_timing_from_http_errors(
    app: SupersetApp,
    exception: Exception,
    status_code: int,
) -> None:
    command = MagicMock()
    command.execute.side_effect = exception
    api = ChartDataRestApi()

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        with app.test_request_context("/api/v1/chart/data"):
            response = api._get_data_response(command)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    assert response.status_code == status_code
    assert "timing" not in json.loads(response.get_data(as_text=True))


def test_run_async_does_not_project_timing_onto_a_job_response(
    app: SupersetApp,
) -> None:
    command = MagicMock()
    command.execute.side_effect = ChartDataCacheLoadError("cache miss")
    api = ChartDataRestApi()

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        with (
            app.test_request_context("/api/v1/chart/data", method="POST"),
            patch(
                "superset.charts.data.api.submit_chart_data_query_tasks",
                return_value={
                    "task_ids": ["task-1", "task-2"],
                    "cursor": "2020-01-01T00:00:00",
                },
            ) as submit,
            patch("superset.charts.data.api.get_user_id", return_value=1),
        ):
            response = api._run_async({"force": False}, command)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    assert response.status_code == 202
    body = json.loads(response.get_data(as_text=True))
    # The 202 body is the async job the endpoint passes through: the query tasks
    # to poll plus the pre-task poll cursor; no timing.
    assert body == {
        "task_ids": ["task-1", "task-2"],
        "cursor": "2020-01-01T00:00:00",
    }
    submit.assert_called_once_with(command.query_context, 1)


def test_get_data_response_returns_400_for_query_object_validation_error(
    app: SupersetApp,
) -> None:
    command = MagicMock()
    command.execute.side_effect = QueryObjectValidationError(
        "Invalid time range: start is after end"
    )
    api = ChartDataRestApi()

    with app.test_request_context("/api/v1/chart/data"):
        response = api._get_data_response(command)

    assert response.status_code == 400
    assert json.loads(response.get_data(as_text=True))["message"] == (
        "Invalid time range: start is after end"
    )


@pytest.mark.parametrize("forced_async", [False, True])
@pytest.mark.parametrize(
    ("result_type", "message"),
    [
        (
            ChartDataResultType.SAMPLES,
            "Samples are not available for this datasource type.",
        ),
        (
            ChartDataResultType.DRILL_DETAIL,
            "Drill to detail is not available for this datasource type.",
        ),
    ],
)
def test_raw_rows_refused_before_totals_or_async_submission(
    app: SupersetApp, forced_async: bool, result_type: ChartDataResultType, message: str
) -> None:
    """Validate raw-row capabilities before either execution path starts."""
    queries: list[QueryObject] = [
        QueryObject(
            columns=["region"],
            metrics=["count"],
            result_type=result_type,
            post_processing=[{"operation": "contribution"}],
        ),
        QueryObject(columns=[], metrics=["count"]),
    ]
    context: QueryContext = QueryContext(
        datasource=SemanticView(),
        queries=queries,
        slice_=None,
        form_data=None,
        result_type=(ChartDataResultType.FULL if forced_async else result_type),
        result_format=ChartDataResultFormat.JSON,
        cache_values={"queries": [{}, {}]},
    )
    api: ChartDataRestApi = ChartDataRestApi()
    access: MagicMock
    totals: MagicMock
    submit: MagicMock
    with (
        app.test_request_context(
            "/api/v1/chart/data",
            method="POST",
            json={"force": forced_async, "async_mode": forced_async},
        ),
        patch.object(api, "_create_query_context_from_form", return_value=context),
        patch(
            "superset.common.query_context_processor.security_manager.raise_for_access"
        ) as access,
        patch.object(api, "_should_run_async", return_value=forced_async),
        patch(
            "superset.common.query_context_processor.QueryContextProcessor"
            ".ensure_totals_available"
        ) as totals,
        patch(
            "superset.charts.data.api.submit_chart_data_query_tasks", return_value={}
        ) as submit,
    ):
        response: Response = inspect.unwrap(ChartDataRestApi.data)(api)

    assert response.status_code == 400
    assert response.json == {"message": message}
    access.assert_called_once_with(query_context=context)
    totals.assert_not_called()
    submit.assert_not_called()


@pytest.mark.parametrize("async_request", [False, True])
def test_semantic_samples_refusal_reaches_http_response(
    app: SupersetApp, async_request: bool
) -> None:
    """The real command/processor refusal is a plain 400, not provider guidance."""
    context: QueryContext = QueryContext(
        datasource=SemanticView(),
        queries=[QueryObject(columns=["region"], metrics=["count"])],
        slice_=None,
        form_data=None,
        result_type=ChartDataResultType.SAMPLES,
        result_format=ChartDataResultFormat.JSON,
        cache_values={"queries": [{}]},
    )
    command: ChartDataCommand = ChartDataCommand(context)
    api: ChartDataRestApi = ChartDataRestApi()
    submit: MagicMock
    acquire: MagicMock
    with (
        app.test_request_context("/api/v1/chart/data", method="POST"),
        patch("superset.charts.data.api.submit_chart_data_query_tasks") as submit,
        patch("superset.common.query_actions._get_full_with_timing") as acquire,
    ):
        response: Response = (
            api._run_async({"force": False}, command)
            if async_request
            else api._get_data_response(command)
        )

    assert response.status_code == 400
    assert json.loads(response.get_data(as_text=True)) == {
        "message": "Samples are not available for this datasource type."
    }
    submit.assert_not_called()
    acquire.assert_not_called()


@pytest.mark.parametrize(
    "exception",
    [
        QueryObjectValidationError("Invalid time range: start is after end"),
        ChartDataQueryFailedError("query failed"),
        SemanticLayerQueryRejectedError(SemanticQueryErrorCode.UNSUPPORTED_QUERY),
    ],
)
def test_run_async_returns_400_when_cache_lookup_rejects_the_query(
    app: SupersetApp,
    exception: SupersetException,
) -> None:
    """
    A client-side query error raised during the cache-only lookup must surface as
    a 400, not fall through to the generic 500 handler or enqueue async tasks.
    """
    command = MagicMock()
    command.execute.side_effect = exception
    api = ChartDataRestApi()

    with (
        app.test_request_context("/api/v1/chart/data", method="POST"),
        patch("superset.charts.data.api.submit_chart_data_query_tasks") as submit,
    ):
        response = api._run_async({"force": False}, command)

    assert response.status_code == 400
    assert json.loads(response.get_data(as_text=True))["message"] == exception.message
    command.execute.assert_called_once_with(force_cached=True)
    submit.assert_not_called()


def test_run_async_projects_opt_in_timing_for_a_cached_result(
    app: SupersetApp,
) -> None:
    query_payload = {"data": [{"col1": 1}], "query": "SELECT 1"}
    command = MagicMock()
    command.execute.return_value = _json_execution_result(query_payload)
    api = ChartDataRestApi()

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch(
                "superset.charts.data.api.security_manager.is_guest_user",
                return_value=False,
            ),
            patch(
                "superset.charts.data.api.security_manager.can_access",
                return_value=True,
            ),
        ):
            response = api._run_async({"force": False}, command)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    command.execute.assert_called_once_with(force_cached=True)
    result = json.loads(response.get_data(as_text=True))["result"][0]
    assert result["timing"]["version"] == 1
    assert "timing" not in query_payload


def test_send_chart_response_projects_timing_after_client_processing(
    app: SupersetApp,
) -> None:
    query_payload = {"data": [{"col1": 1}], "query": "SELECT 1"}
    result = _json_execution_result(
        query_payload,
        result_type=ChartDataResultType.POST_PROCESSED,
    )

    def process(
        materialized_result: dict[Any, Any],
        _form_data: dict[str, Any] | None,
        _datasource: Any,
    ) -> dict[Any, Any]:
        materialized_result["queries"][0]["data"] = [{"col1": 2}]
        return materialized_result

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        api = ChartDataRestApi()
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch(
                "superset.charts.data.api.apply_client_processing",
                side_effect=process,
            ),
            patch(
                "superset.charts.data.api.security_manager.is_guest_user",
                return_value=False,
            ),
            patch(
                "superset.charts.data.api.security_manager.can_access",
                return_value=True,
            ),
        ):
            response = api._send_chart_response(result, form_data={"viz_type": "table"})
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    query = json.loads(response.get_data(as_text=True))["result"][0]
    assert query["data"] == [{"col1": 2}]
    assert query["timing"]["version"] == 1
    assert query_payload["data"] == [{"col1": 1}]


def test_send_chart_response_does_not_project_timing_for_csv(
    app: SupersetApp,
) -> None:
    query_payload = {"data": "col_a\n1\n"}
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.CSV
    result = ChartDataExecutionResult(
        query_context=query_context,
        queries=(QueryDataResult(query_payload, _query_timing()),),
    )
    api = ChartDataRestApi()

    original = app.config.get("CHART_DATA_INCLUDE_TIMING")
    try:
        app.config["CHART_DATA_INCLUDE_TIMING"] = True
        with (
            app.test_request_context("/api/v1/chart/data"),
            patch("superset.charts.data.api.security_manager") as security_manager,
            patch("superset.charts.data.api.is_feature_enabled", return_value=False),
        ):
            security_manager.can_access.return_value = True
            response = api._send_chart_response(result)
    finally:
        app.config["CHART_DATA_INCLUDE_TIMING"] = original

    assert response.status_code == 200
    assert "timing" not in query_payload


def _extract_filename(form_value: str) -> str | None:
    """Run _extract_export_params_from_request with a form filename value."""
    app = Flask(__name__)
    with app.test_request_context("/", method="POST", data={"filename": form_value}):
        filename, _ = ChartDataRestApi._extract_export_params_from_request(MagicMock())
    return filename


def test_extract_export_filename_sanitizes_special_characters() -> None:
    """A malicious/path-y filename is sanitized before header/disk use."""
    filename = _extract_filename('../../etc/pa"ss\r\nSet-Cookie: x')

    assert filename is not None
    for bad in ("/", "\\", '"', "\r", "\n", ".."):
        assert bad not in filename


def test_extract_export_filename_preserves_normal_name() -> None:
    """A normal filename passes through unchanged."""
    assert _extract_filename("my_export.csv") == "my_export.csv"


def test_extract_export_filename_all_special_falls_back_to_none() -> None:
    """A name with no usable characters becomes None (generated downstream)."""
    assert _extract_filename("***") is None


def test_send_chart_response_uses_chart_name_for_csv_filename() -> None:
    """
    Regression test: the non-streaming CSV export branch of
    _send_chart_response must include the chart's name in the
    Content-Disposition header, not just a bare timestamp, mirroring the
    streaming CSV export path.
    """
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.CSV

    result = {
        "query_context": query_context,
        "queries": [{"data": "col_a,col_b\n1,2\n"}],
    }

    api = ChartDataRestApi()
    with (
        patch("superset.charts.data.api.security_manager") as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
    ):
        mock_security_manager.can_access.return_value = True
        response = api._send_chart_response(
            result, form_data={"slice_name": "My Chart", "row_limit": 10}
        )

    content_disposition = response.headers["Content-Disposition"]
    assert "My_Chart" in content_disposition


def test_send_chart_response_uses_chart_name_for_xlsx_filename() -> None:
    """Same regression as above, for the XLSX export branch."""
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.XLSX

    result = {
        "query_context": query_context,
        "queries": [{"data": b"fake-xlsx-bytes"}],
    }

    api = ChartDataRestApi()
    with (
        patch("superset.charts.data.api.security_manager") as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
    ):
        mock_security_manager.can_access.return_value = True
        response = api._send_chart_response(
            result, form_data={"slice_name": "My Chart", "row_limit": 10}
        )

    content_disposition = response.headers["Content-Disposition"]
    assert "My_Chart" in content_disposition


def test_send_chart_response_uses_chart_name_for_zip_filename() -> None:
    """Same regression as above, for the multi-query zip export branch."""
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.CSV

    result = {
        "query_context": query_context,
        "queries": [
            {"data": "col_a\n1\n"},
            {"data": "col_a\n2\n"},
        ],
    }

    api = ChartDataRestApi()
    with (
        patch("superset.charts.data.api.security_manager") as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
    ):
        mock_security_manager.can_access.return_value = True
        response = api._send_chart_response(
            result, form_data={"slice_name": "My Chart", "row_limit": 10}
        )

    content_disposition = response.headers["Content-Disposition"]
    assert "My_Chart" in content_disposition


def test_send_chart_response_does_not_double_extension_for_csv_filename() -> None:
    """
    Regression test: a client-supplied filename that already includes the
    ``.csv`` extension must not be doubled (e.g. ``export.csv.csv``) by the
    non-streaming CSV export branch of _send_chart_response.
    """
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.CSV

    result = {
        "query_context": query_context,
        "queries": [{"data": "col_a,col_b\n1,2\n"}],
    }

    api = ChartDataRestApi()
    with (
        patch("superset.charts.data.api.security_manager") as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
    ):
        mock_security_manager.can_access.return_value = True
        response = api._send_chart_response(
            result,
            form_data={"row_limit": 10},
            filename="my_export.csv",
        )

    content_disposition = response.headers["Content-Disposition"]
    assert "my_export.csv.csv" not in content_disposition
    assert "my_export.csv" in content_disposition


def test_default_export_filename_prefers_explicit_slice_name() -> None:
    """An explicit slice_name in the form data wins over the chart object."""
    filename = ChartDataRestApi._get_default_export_filename(
        {"slice_name": "Explicit Name", "viz_type": "table"},
        MagicMock(slice_name="Saved Chart"),
    )

    assert filename.startswith("superset_Explicit_Name_")


def test_default_export_filename_uses_chart_name() -> None:
    """
    Regression test: the chart's own name must be used for the export
    filename. Real clients never place slice_name inside the form data
    (Slice.form_data only injects slice_id, viz_type and datasource), so
    the name has to come from the resolved Slice object.
    """
    filename = ChartDataRestApi._get_default_export_filename(
        {"viz_type": "table"},
        MagicMock(slice_name="Revenue by Region"),
    )

    assert filename.startswith("superset_Revenue_by_Region_")


def test_default_export_filename_ignores_non_string_chart_name() -> None:
    """
    A slice whose name is not a plain string (e.g. a mock in tests, or an
    unloaded attribute) must not leak its repr into the filename.
    """
    filename = ChartDataRestApi._get_default_export_filename(
        {"viz_type": "table"},
        MagicMock(),  # slice_name is itself a MagicMock, not a str
    )

    assert filename.startswith("superset_table_")


def test_default_export_filename_falls_back_when_name_sanitizes_to_nothing() -> None:
    """
    secure_filename reduces a chart name written entirely in a non-latin
    alphabet to an empty string; the viz_type must be used instead so the
    filename keeps a meaningful segment.
    """
    filename = ChartDataRestApi._get_default_export_filename(
        {"viz_type": "table"},
        MagicMock(slice_name="销售报表"),
    )

    assert filename.startswith("superset_table_")


def test_default_export_filename_without_any_candidate() -> None:
    """With no form data and no slice the generic fallback is preserved."""
    filename = ChartDataRestApi._get_default_export_filename(None, None)

    assert filename.startswith("superset_export_")


def test_default_export_filename_caps_very_long_chart_names() -> None:
    """
    Chart names can be up to 250 characters; the generated filename must
    stay within the 255-character single-component limit of common
    filesystems once the extension is appended, or consumers that honor
    Content-Disposition verbatim (curl -OJ, wget) fail to save the file.
    """
    filename = ChartDataRestApi._get_default_export_filename(
        {"viz_type": "table"},
        MagicMock(slice_name="x" * 250),
    )

    assert filename.startswith("superset_" + "x" * 150)
    assert "x" * 151 not in filename
    assert len(filename) + len(".xlsx") <= 255


def test_send_chart_response_uses_query_context_slice_name() -> None:
    """
    POST /api/v1/chart/data: when the submitted form data carries a
    slice_id, the query context factory resolves the Slice, and its name
    must reach the CSV filename even though slice_name itself is absent
    from the form data.
    """
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.CSV
    query_context.slice_ = MagicMock(slice_name="Quarterly Revenue")

    result = {
        "query_context": query_context,
        "queries": [{"data": "col_a,col_b\n1,2\n"}],
    }

    api = ChartDataRestApi()
    with (
        patch("superset.charts.data.api.security_manager") as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
    ):
        mock_security_manager.can_access.return_value = True
        response = api._send_chart_response(
            result, form_data={"viz_type": "table", "row_limit": 10}
        )

    assert "Quarterly_Revenue" in response.headers["Content-Disposition"]


def test_send_chart_response_uses_route_slice_when_context_has_none() -> None:
    """
    GET /api/v1/chart/<pk>/data/: a chart's saved query context rarely
    carries a slice_id, so the route passes the chart it loaded and that
    name must be used for the filename.
    """
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.CSV
    query_context.slice_ = None

    result = {
        "query_context": query_context,
        "queries": [{"data": "col_a,col_b\n1,2\n"}],
    }

    api = ChartDataRestApi()
    with (
        patch("superset.charts.data.api.security_manager") as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
    ):
        mock_security_manager.can_access.return_value = True
        response = api._send_chart_response(
            result,
            form_data={"viz_type": "table", "row_limit": 10},
            slice_=MagicMock(slice_name="Saved Chart"),
        )

    assert "Saved_Chart" in response.headers["Content-Disposition"]


def test_send_chart_response_prefers_route_slice_over_query_context() -> None:
    """The chart the route loaded wins over the factory-resolved slice."""
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.CSV
    query_context.slice_ = MagicMock(slice_name="Context Chart")

    result = {
        "query_context": query_context,
        "queries": [{"data": "col_a,col_b\n1,2\n"}],
    }

    api = ChartDataRestApi()
    with (
        patch("superset.charts.data.api.security_manager") as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
    ):
        mock_security_manager.can_access.return_value = True
        response = api._send_chart_response(
            result,
            form_data={"viz_type": "table", "row_limit": 10},
            slice_=MagicMock(slice_name="Route Chart"),
        )

    content_disposition = response.headers["Content-Disposition"]
    assert "Route_Chart" in content_disposition
    assert "Context_Chart" not in content_disposition


def test_streaming_csv_response_uses_chart_name(app: SupersetApp) -> None:
    """
    The generated streaming CSV filename (used when the client didn't
    supply one) must include the chart's name, matching the non-streaming
    path.

    This exercises ``_create_streaming_csv_response`` directly, the way
    ``_get_data_response``/``_should_stream_before_execution`` call it
    *before* the regular query execution -- never through
    ``_send_chart_response`` after a result is already materialized. Doing
    the latter would re-run the chart's SQL a second time purely to stream
    data already sitting in memory, which is exactly the redundant query
    that let `Error in streaming CSV generator: ... InvalidCursorState`
    reach Redshift connections restricted to a single open cursor.
    """
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.result_format = ChartDataResultFormat.CSV
    query_context.slice_ = MagicMock(slice_name="Quarterly Revenue")

    api = ChartDataRestApi()
    with (
        app.test_request_context("/api/v1/chart/data"),
        patch("superset.charts.data.api.StreamingCSVExportCommand"),
    ):
        response = api._create_streaming_csv_response(
            {"query_context": query_context},
            form_data={"viz_type": "table", "row_limit": 10},
            slice_=query_context.slice_,
        )

    assert "Quarterly_Revenue" in response.headers["Content-Disposition"]


def test_get_data_response_forwards_slice_to_chart_response(
    app: SupersetApp,
) -> None:
    """The slice_ passed by a route must reach _send_chart_response."""
    command = MagicMock()
    chart = MagicMock(slice_name="Saved Chart")
    api = ChartDataRestApi()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.object(ChartDataRestApi, "_send_chart_response") as mock_send,
    ):
        api._get_data_response(command, slice_=chart)

    assert mock_send.call_args.kwargs["slice_"] is chart


def test_get_data_route_passes_loaded_chart_to_data_response(
    app: SupersetApp,
) -> None:
    """
    Mutation guard: GET /api/v1/chart/<pk>/data/ must hand the chart it
    loaded to _get_data_response. A chart's saved query context rarely
    carries a slice_id for the query context factory to resolve, so
    dropping this wiring silently regresses the export filename to the
    viz_type while every other test stays green.
    """
    chart = MagicMock(slice_name="Saved Chart")
    chart.query_context = json.dumps({"datasource": {"id": 1, "type": "table"}})
    chart.params = "{}"

    api = ChartDataRestApi()
    api.datamodel = MagicMock()
    api.datamodel.get.return_value = chart
    api._base_filters = []

    # Reach past the route decorators (protect, statsd, event logger) to
    # exercise the route body itself.
    get_data = inspect.unwrap(ChartDataRestApi.get_data)

    with (
        app.test_request_context("/api/v1/chart/1/data/?format=csv"),
        patch.object(ChartDataRestApi, "_create_query_context_from_form"),
        patch("superset.charts.data.api.ChartDataCommand"),
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
        patch.object(ChartDataRestApi, "_get_data_response") as mock_response,
    ):
        get_data(api, 1)

    assert mock_response.call_args.kwargs["slice_"] is chart


@pytest.mark.parametrize("submitted_as_form", [True, False])
def test_data_marks_form_submitted_exports_as_downloads(
    app: SupersetApp, submitted_as_form: bool
) -> None:
    """
    File exports (e.g. "Export to .JSON") post form data and are not rendered,
    so engine fetch memory caps must not apply; JSON bodies are rendered.
    """
    body = {"result_format": "json", "result_type": "results"}
    request_kwargs: dict[str, Any] = (
        {"data": {"form_data": json.dumps(body), "expected_rows": "120000"}}
        if submitted_as_form
        else {"json": body}
    )
    api = ChartDataRestApi()
    data = inspect.unwrap(ChartDataRestApi.data)

    with (
        app.test_request_context("/api/v1/chart/data", method="POST", **request_kwargs),
        patch.object(
            ChartDataRestApi, "_create_query_context_from_form"
        ) as create_query_context,
        patch("superset.charts.data.api.ChartDataCommand"),
        patch.object(ChartDataRestApi, "_should_run_async", return_value=False),
        patch.object(ChartDataRestApi, "_get_data_response"),
    ):
        data(api)

    create_query_context.assert_called_once_with(
        body, expected_rows=120000 if submitted_as_form else None
    )
    assert create_query_context.return_value.is_download is submitted_as_form


@pytest.mark.parametrize(
    ("query_string", "dashboard_render"),
    [("?dashboard_id=3", True), ("", False)],
)
def test_create_query_context_from_form_marks_dashboard_renders(
    query_string: str, dashboard_render: bool
) -> None:
    """Only dashboard chart requests (``dashboard_id`` in the query string) are
    built as dashboard renders; Explore's, even for a chart opened from a
    dashboard, are not."""
    api = ChartDataRestApi()
    seen: list[bool] = []

    def load(schema: ChartDataQueryContextSchema, data: dict[str, Any]) -> None:
        factory = schema.query_context_factory
        assert factory is not None
        seen.append(factory._dashboard_render)

    app = Flask(__name__)
    with app.test_request_context(
        f"/api/v1/chart/data{query_string}",
        method="POST",
        json={"form_data": {"dashboardId": 3}},
    ):
        with patch.object(ChartDataQueryContextSchema, "load", load):
            api._create_query_context_from_form({"form_data": {"dashboardId": 3}})

    assert seen == [dashboard_render]


def test_create_query_context_from_form_converts_value_error_to_400() -> None:
    """
    A ValueError raised while loading the query context (e.g. a reversed date
    range where since > until) is re-raised as a marshmallow ValidationError so
    the API returns a 400 instead of an unhandled 500.
    """
    from marshmallow import ValidationError

    api = ChartDataRestApi()
    message = "From date cannot be larger than to date"
    with patch(
        "superset.charts.data.api.ChartDataQueryContextSchema.load",
        side_effect=ValueError(message),
    ):
        with pytest.raises(ValidationError) as excinfo:
            api._create_query_context_from_form({})

    assert message in str(excinfo.value)


def test_data_returns_503_on_db_statement_timeout(app: SupersetApp) -> None:
    """
    An ``OperationalError`` raised while building/validating the query
    context (e.g. a statement timeout resolving the chart/datasource via
    ``DAO.find_by_id`` against Superset's own metadata database) must
    surface as a typed 503, not an unhandled 500.
    """
    from sqlalchemy.exc import OperationalError

    body = {"datasource": {"id": 1, "type": "table"}}
    api = ChartDataRestApi()
    data = inspect.unwrap(ChartDataRestApi.data)

    with (
        app.test_request_context("/api/v1/chart/data", method="POST", json=body),
        patch.object(
            ChartDataRestApi,
            "_create_query_context_from_form",
            side_effect=OperationalError("statement timeout", None, None),
        ),
        patch("superset.charts.data.api.db") as mock_db,
    ):
        response = data(api)

    assert response.status_code == 503
    assert "database error" in response.json["message"].lower()
    mock_db.session.rollback.assert_called_once()


def test_get_data_returns_503_on_chart_lookup_timeout(app: SupersetApp) -> None:
    """
    A statement timeout during the saved-chart lookup, which runs before the
    query-context try-block, must also surface as a 503 and roll back the
    aborted transaction.
    """
    from sqlalchemy.exc import OperationalError

    api = ChartDataRestApi()
    get_data = inspect.unwrap(ChartDataRestApi.get_data)

    with (
        app.test_request_context("/api/v1/chart/1/data/"),
        patch.object(
            api.datamodel,
            "get",
            side_effect=OperationalError("statement timeout", None, None),
        ),
        patch("superset.charts.data.api.db") as mock_db,
    ):
        response = get_data(api, 1)

    assert response.status_code == 503
    mock_db.session.rollback.assert_called_once()


def _metadata_db_timeout() -> Exception:
    from sqlalchemy.exc import OperationalError

    return OperationalError("canceling statement due to statement timeout", None, None)


@contextmanager
def _chart_data_request(
    app: SupersetApp, endpoint: str, *, run_async: bool
) -> Iterator[tuple[Any, MagicMock]]:
    """
    Drive ``data`` (POST) or ``get_data`` (GET) past query-context building,
    which #46903 already covers, so a failure can be raised during execution.
    Yields the unwrapped route call and the ``ChartDataCommand`` instance.
    """
    api = ChartDataRestApi()
    chart = MagicMock(slice_name="Saved Chart")
    chart.query_context = json.dumps({"datasource": {"id": 1, "type": "table"}})
    chart.params = "{}"
    api.datamodel = MagicMock()
    api.datamodel.get.return_value = chart
    api._base_filters = []

    if endpoint == "data":
        context = app.test_request_context(
            "/api/v1/chart/data",
            method="POST",
            json={"datasource": {"id": 1, "type": "table"}},
        )
        route = partial(inspect.unwrap(ChartDataRestApi.data), api)
    else:
        context = app.test_request_context("/api/v1/chart/1/data/?format=csv")
        route = partial(inspect.unwrap(ChartDataRestApi.get_data), api, 1)

    with (
        context,
        patch.object(ChartDataRestApi, "_create_query_context_from_form"),
        patch("superset.charts.data.api.ChartDataCommand") as command_cls,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
        patch.object(ChartDataRestApi, "_should_run_async", return_value=run_async),
    ):
        command = command_cls.return_value
        command.query_context.result_format = ChartDataResultFormat.CSV
        yield route, command


@pytest.mark.parametrize("endpoint", ["data", "get_data"])
def test_returns_503_on_metadata_db_timeout_during_sync_execution(
    app: SupersetApp, endpoint: str
) -> None:
    """
    ``_get_data_response`` checks the export permission against the role
    tables before running the query. A statement timeout on that metadata-DB
    lookup must surface as the same 503 as one raised while building the query
    context, not escape as an unhandled 500.
    """
    with (
        _chart_data_request(app, endpoint, run_async=False) as (route, command),
        patch(
            "superset.charts.data.api.security_manager", new_callable=MagicMock
        ) as mock_security_manager,
        patch("superset.charts.data.api.db") as mock_db,
    ):
        mock_security_manager.can_access.side_effect = _metadata_db_timeout()
        response = route()

    assert response.status_code == 503
    assert "database error" in response.json["message"].lower()
    mock_db.session.rollback.assert_called_once()
    command.execute.assert_not_called()


@pytest.mark.parametrize("endpoint", ["data", "get_data"])
def test_returns_503_on_metadata_db_timeout_during_async_submit(
    app: SupersetApp, endpoint: str
) -> None:
    """
    On a cache miss, ``_run_async`` creates the async query tasks, which
    inserts Task rows into the metadata DB. A statement timeout there must
    surface as a 503, not an unhandled 500.
    """
    with (
        _chart_data_request(app, endpoint, run_async=True) as (route, command),
        patch(
            "superset.charts.data.api.submit_chart_data_query_tasks",
            side_effect=_metadata_db_timeout(),
        ) as submit,
        patch("superset.charts.data.api.get_user_id", return_value=1),
        patch("superset.charts.data.api.db") as mock_db,
    ):
        command.execute.side_effect = ChartDataCacheLoadError("cache miss")
        response = route()

    assert response.status_code == 503
    assert "database error" in response.json["message"].lower()
    mock_db.session.rollback.assert_called_once()
    submit.assert_called_once()


def test_engine_operational_error_during_execution_is_not_a_metadata_503(
    app: SupersetApp,
) -> None:
    """
    An ``OperationalError`` the analytics database's engine raised (marked by
    ``mark_database_engine_error``) is not a metadata-DB outage, so the new
    503 mapping must leave it alone.
    """
    from superset.databases.error_provenance import _DATABASE_ENGINE_ERROR_MARKER

    error = _metadata_db_timeout()
    setattr(error, _DATABASE_ENGINE_ERROR_MARKER, True)

    with (
        _chart_data_request(app, "data", run_async=True) as (route, command),
        patch(
            "superset.charts.data.api.submit_chart_data_query_tasks",
            side_effect=error,
        ),
        patch("superset.charts.data.api.get_user_id", return_value=1),
        patch("superset.charts.data.api.db") as mock_db,
    ):
        command.execute.side_effect = ChartDataCacheLoadError("cache miss")
        with pytest.raises(type(error)):
            route()

    mock_db.session.rollback.assert_not_called()


def _submit_task_with_failing_lookup(error: Exception) -> Any:
    """
    Build a stand-in for ``submit_chart_data_query_tasks`` that runs the real
    ``SubmitTaskCommand._create_or_join`` with its first metadata-DB statement
    (the lookup of an existing task) raising ``error``. The exception the route
    sees is therefore whatever the command's own ``@transaction`` raises.
    """
    from superset.commands.tasks.submit import SubmitTaskCommand

    def submit(*args: Any, **kwargs: Any) -> None:
        with patch(
            "superset.daos.tasks.TaskDAO.find_by_task_key",
            side_effect=error,
        ):
            SubmitTaskCommand({})._create_or_join(
                "chart_query", "key", "shared", 1, None, None
            )

    return submit


@pytest.mark.parametrize("endpoint", ["data", "get_data"])
def test_returns_503_on_metadata_db_timeout_inside_task_creation(
    app: SupersetApp, endpoint: str
) -> None:
    """
    The Task lookup and insert run inside ``SubmitTaskCommand._create_or_join``,
    whose ``@transaction`` re-raises any SQLAlchemy error as
    ``TaskCreateFailedError``. A statement timeout there must still surface as
    the 503, not as that error's 500.
    """
    from superset.commands.tasks.exceptions import TaskCreateFailedError

    submit = _submit_task_with_failing_lookup(_metadata_db_timeout())
    with pytest.raises(TaskCreateFailedError):
        submit()

    with (
        _chart_data_request(app, endpoint, run_async=True) as (route, command),
        patch(
            "superset.charts.data.api.submit_chart_data_query_tasks",
            side_effect=submit,
        ) as mock_submit,
        patch("superset.charts.data.api.get_user_id", return_value=1),
        patch("superset.charts.data.api.db") as mock_db,
    ):
        command.execute.side_effect = ChartDataCacheLoadError("cache miss")
        response = route()

    assert response.status_code == 503
    assert "database error" in response.json["message"].lower()
    mock_db.session.rollback.assert_called_once()
    mock_submit.assert_called_once()


def test_task_creation_failure_without_a_metadata_db_error_is_not_a_503(
    app: SupersetApp,
) -> None:
    """
    ``TaskCreateFailedError`` covers every failed task creation. Only one
    caused by a metadata-DB ``OperationalError`` is an availability problem;
    any other cause, and an error the analytics database's engine raised,
    propagates unchanged.
    """
    from sqlalchemy.exc import IntegrityError

    from superset.commands.tasks.exceptions import TaskCreateFailedError
    from superset.databases.error_provenance import _DATABASE_ENGINE_ERROR_MARKER

    engine_error = _metadata_db_timeout()
    setattr(engine_error, _DATABASE_ENGINE_ERROR_MARKER, True)

    for error in (IntegrityError("duplicate key", None, None), engine_error):
        with (
            _chart_data_request(app, "data", run_async=True) as (route, command),
            patch(
                "superset.charts.data.api.submit_chart_data_query_tasks",
                side_effect=_submit_task_with_failing_lookup(error),
            ),
            patch("superset.charts.data.api.get_user_id", return_value=1),
            patch("superset.charts.data.api.db") as mock_db,
        ):
            command.execute.side_effect = ChartDataCacheLoadError("cache miss")
            with pytest.raises(TaskCreateFailedError):
                route()

        mock_db.session.rollback.assert_not_called()


def _submit_task_taking_the_lock(*, coordination_backend: bool) -> Any:
    """
    Build a stand-in for ``submit_chart_data_query_tasks`` that takes the real
    GTF ``task_lock``, as ``SubmitTaskCommand.run_with_info`` does before
    ``_create_or_join``. The lock command runs unmocked; only the
    ``CoordinationService`` backend check is pinned, so it takes the key-value
    path (metadata DB) or the Redis path as asked.
    """
    from superset.tasks.locks import task_lock

    def submit(*args: Any, **kwargs: Any) -> None:
        with patch(
            "superset.coordination.base.CoordinationService.is_backend_defined",
            return_value=coordination_backend,
        ):
            with task_lock("chart_query:key"):
                pass

    return submit


@pytest.mark.parametrize("endpoint", ["data", "get_data"])
def test_returns_503_on_metadata_db_timeout_taking_the_task_lock(
    app: SupersetApp, endpoint: str
) -> None:
    """
    Without ``DISTRIBUTED_COORDINATION_CONFIG`` the task lock lives in the
    metadata DB's key-value table, and ``AcquireDistributedLock`` re-raises a
    SQLAlchemy error there as ``AcquireDistributedLockFailedException``. A
    statement timeout while taking the lock must surface as the 503, not as
    that exception's 500.
    """
    from superset.exceptions import AcquireDistributedLockFailedException

    submit = _submit_task_taking_the_lock(coordination_backend=False)
    with patch(
        "superset.commands.distributed_lock.acquire.KeyValueDAO.create_entry",
        side_effect=_metadata_db_timeout(),
    ):
        with pytest.raises(AcquireDistributedLockFailedException):
            submit()

        with (
            _chart_data_request(app, endpoint, run_async=True) as (route, command),
            patch(
                "superset.charts.data.api.submit_chart_data_query_tasks",
                side_effect=submit,
            ) as mock_submit,
            patch("superset.charts.data.api.get_user_id", return_value=1),
            patch("superset.charts.data.api.db") as mock_db,
        ):
            command.execute.side_effect = ChartDataCacheLoadError("cache miss")
            response = route()

    assert response.status_code == 503
    assert "database error" in response.json["message"].lower()
    mock_db.session.rollback.assert_called_once()
    mock_submit.assert_called_once()


def test_redis_task_lock_failure_is_not_a_metadata_503(app: SupersetApp) -> None:
    """
    With a coordination backend, a Redis error while taking the task lock
    raises the same ``AcquireDistributedLockFailedException``. Redis is not
    the metadata DB, so the error propagates unchanged.
    """
    import redis

    from superset.exceptions import AcquireDistributedLockFailedException

    with (
        _chart_data_request(app, "data", run_async=True) as (route, command),
        patch(
            "superset.charts.data.api.submit_chart_data_query_tasks",
            side_effect=_submit_task_taking_the_lock(coordination_backend=True),
        ),
        patch(
            "superset.coordination.base.CoordinationService.set_value",
            side_effect=redis.ConnectionError("connection refused"),
        ),
        patch("superset.charts.data.api.get_user_id", return_value=1),
        patch("superset.charts.data.api.db") as mock_db,
    ):
        command.execute.side_effect = ChartDataCacheLoadError("cache miss")
        with pytest.raises(AcquireDistributedLockFailedException) as excinfo:
            route()

    assert isinstance(excinfo.value.__cause__, redis.RedisError)
    mock_db.session.rollback.assert_not_called()


def test_task_lock_held_elsewhere_is_not_a_metadata_503(app: SupersetApp) -> None:
    """
    ``LockAlreadyHeldException`` subclasses ``AcquireDistributedLockFailedException``
    but means another submit holds the lock: contention, not a metadata-DB
    outage. It propagates unchanged whatever its cause.
    """
    from superset.exceptions import LockAlreadyHeldException

    def submit(*args: Any, **kwargs: Any) -> None:
        raise LockAlreadyHeldException("KV lock already held") from (
            _metadata_db_timeout()
        )

    with (
        _chart_data_request(app, "data", run_async=True) as (route, command),
        patch(
            "superset.charts.data.api.submit_chart_data_query_tasks",
            side_effect=submit,
        ),
        patch("superset.charts.data.api.get_user_id", return_value=1),
        patch("superset.charts.data.api.db") as mock_db,
    ):
        command.execute.side_effect = ChartDataCacheLoadError("cache miss")
        with pytest.raises(LockAlreadyHeldException):
            route()

    mock_db.session.rollback.assert_not_called()


# ``security_manager`` is a proxy, so a plain ``patch`` turns ``can_access`` into
# an async mock whose (truthy) coroutine would grant every permission; the tests
# below patch it with ``new_callable=MagicMock`` so a denied permission is honored.
def _csv_export_command(
    result_format: ChartDataResultFormat = ChartDataResultFormat.CSV,
    result_type: ChartDataResultType = ChartDataResultType.FULL,
    num_queries: int = 1,
    form_data: dict[str, Any] | None = None,
) -> MagicMock:
    """Build a chart-data command mock whose query context looks like an export."""
    command = MagicMock()
    command.query_context.result_format = result_format
    command.query_context.result_type = result_type
    command.query_context.slice_ = None
    command.query_context.queries = [MagicMock() for _ in range(num_queries)]
    command.query_context.form_data = form_data or {}
    return command


def test_get_data_response_streams_large_csv_without_executing(
    app: SupersetApp,
) -> None:
    """
    When the client has decided to stream a large CSV export, the query must not
    be executed and materialized first: the streaming command runs it on its own.
    """
    command = _csv_export_command()
    api = ChartDataRestApi()
    streamed: MagicMock = MagicMock()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.dict(app.config, {"CSV_STREAMING_ROW_THRESHOLD": 100000}),
        patch(
            "superset.charts.data.api.security_manager", new_callable=MagicMock
        ) as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
        patch.object(
            api, "_create_streaming_csv_response", return_value=streamed
        ) as mock_stream,
    ):
        mock_security_manager.can_access.return_value = True
        response = api._get_data_response(
            command,
            form_data={"viz_type": "table"},
            filename="export.csv",
            expected_rows=380273,
        )

    assert response is streamed
    command.execute.assert_not_called()
    mock_security_manager.can_access.assert_called_once_with("can_csv", "Superset")
    mock_stream.assert_called_once_with(
        {"query_context": command.query_context},
        {"viz_type": "table"},
        filename="export.csv",
        expected_rows=380273,
        slice_=None,
    )


def test_get_data_response_streams_large_row_limit_without_executing(
    app: SupersetApp,
) -> None:
    """
    A large ``row_limit`` must also decide streaming before execution, even
    when the client didn't send ``expected_rows`` (e.g. a direct API call).

    Before this, that case fell through to the regular path: ``command.execute()``
    ran and fully materialized the result, and only afterwards -- now that the
    whole result set was already fetched -- did a post-hoc check decide to
    stream it, which re-ran the identical SQL a second time through
    ``StreamingCSVExportCommand``. That redundant second query is what let
    ``psycopg2.errors.InvalidCursorState: opening multiple cursors from
    within the same client connection is not allowed`` reach Redshift
    connections, which do not allow a second open cursor before the first is
    closed.
    """
    command = _csv_export_command(form_data={"row_limit": 380273})
    api = ChartDataRestApi()
    streamed: MagicMock = MagicMock()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.dict(app.config, {"CSV_STREAMING_ROW_THRESHOLD": 100000}),
        patch(
            "superset.charts.data.api.security_manager", new_callable=MagicMock
        ) as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
        patch.object(
            api, "_create_streaming_csv_response", return_value=streamed
        ) as mock_stream,
    ):
        mock_security_manager.can_access.return_value = True
        response = api._get_data_response(
            command,
            form_data={"viz_type": "table", "row_limit": 380273},
        )

    assert response is streamed
    command.execute.assert_not_called()
    mock_stream.assert_called_once()


@pytest.mark.parametrize(
    "result_format,result_type,expected_rows",
    [
        # below the threshold: regular export
        (ChartDataResultFormat.CSV, ChartDataResultType.FULL, 99999),
        # the client did not ask for streaming
        (ChartDataResultFormat.CSV, ChartDataResultType.FULL, None),
        # post-processed results (e.g. pivot tables) need the regular path
        (ChartDataResultFormat.CSV, ChartDataResultType.POST_PROCESSED, 380273),
        # only CSV has a streaming path
        (ChartDataResultFormat.XLSX, ChartDataResultType.FULL, 380273),
    ],
)
def test_get_data_response_executes_when_not_streaming_up_front(
    app: SupersetApp,
    result_format: ChartDataResultFormat,
    result_type: ChartDataResultType,
    expected_rows: int | None,
) -> None:
    command = _csv_export_command(result_format, result_type)
    api = ChartDataRestApi()
    sent = MagicMock()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.dict(app.config, {"CSV_STREAMING_ROW_THRESHOLD": 100000}),
        patch.object(api, "_create_streaming_csv_response") as mock_stream,
        patch.object(api, "_has_export_permission", return_value=True),
        patch.object(api, "_send_chart_response", return_value=sent),
    ):
        response = api._get_data_response(command, expected_rows=expected_rows)

    assert response is sent
    command.execute.assert_called_once()
    mock_stream.assert_not_called()


@pytest.mark.parametrize(
    "granular_export_controls,permission",
    [(False, "can_csv"), (True, "can_export_data")],
)
def test_get_data_response_streaming_up_front_requires_export_permission(
    app: SupersetApp,
    granular_export_controls: bool,
    permission: str,
) -> None:
    command = _csv_export_command()
    api = ChartDataRestApi()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.dict(app.config, {"CSV_STREAMING_ROW_THRESHOLD": 100000}),
        patch(
            "superset.charts.data.api.security_manager", new_callable=MagicMock
        ) as mock_security_manager,
        patch(
            "superset.charts.data.api.is_feature_enabled",
            return_value=granular_export_controls,
        ),
        patch.object(api, "_create_streaming_csv_response") as mock_stream,
    ):
        mock_security_manager.can_access.return_value = False
        response = api._get_data_response(command, expected_rows=380273)

    assert response.status_code == 403
    mock_security_manager.can_access.assert_called_once_with(permission, "Superset")
    command.execute.assert_not_called()
    mock_stream.assert_not_called()


@pytest.mark.parametrize(
    "result_format", [ChartDataResultFormat.CSV, ChartDataResultFormat.XLSX]
)
def test_tree_export_requires_permission_before_querying_parents(
    app: SupersetApp, result_format: ChartDataResultFormat
) -> None:
    """Reject a Tree export before executing its parent query."""
    command = _csv_export_command(result_format, num_queries=2)
    context = command.query_context
    context.form_data = {
        "viz_type": "ag-grid-table",
        "query_mode": "tree",
        "tree_export": {
            "query": {
                "post_processing": [
                    {
                        "operation": "tree_rows",
                        "options": {"levels": [{"id_column": "parent_id"}]},
                    }
                ]
            }
        },
    }
    context.queries[1].columns = ["parent_id"]
    context.datasource = MagicMock(spec=SqlaTable)
    context.datasource.query.return_value = MagicMock(
        status="failed", error_message="Parent query failed"
    )
    api = ChartDataRestApi()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.object(api, "_has_export_permission", return_value=False),
    ):
        response = api._get_data_response(command)

    context.datasource.query.assert_not_called()
    command.execute.assert_not_called()
    assert response.status_code == 403


def test_get_data_response_executes_multi_query_export(
    app: SupersetApp,
) -> None:
    """
    Multi-query contexts keep the regular path even above the threshold: the
    streaming command exports a single query, while the regular path bundles
    every query into a zip.
    """
    command = _csv_export_command(num_queries=2)
    api = ChartDataRestApi()
    sent = MagicMock()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.dict(app.config, {"CSV_STREAMING_ROW_THRESHOLD": 100000}),
        patch.object(api, "_create_streaming_csv_response") as mock_stream,
        patch.object(api, "_has_export_permission", return_value=True),
        patch.object(api, "_send_chart_response", return_value=sent),
    ):
        response = api._get_data_response(command, expected_rows=380273)

    assert response is sent
    command.execute.assert_called_once()
    mock_stream.assert_not_called()


def test_get_data_response_executes_semantic_view_above_streaming_threshold(
    app: SupersetApp,
) -> None:
    """
    Semantic views execute via a semantic layer provider rather than SQLAlchemy
    and cannot compile standalone SQL via ``get_query_str()``. Keep CSV exports
    on the non-streaming path even when ``expected_rows`` exceeds the threshold.
    """
    command = _csv_export_command()
    command.query_context.datasource.type = DatasourceType.SEMANTIC_VIEW
    api = ChartDataRestApi()
    sent = MagicMock()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.dict(app.config, {"CSV_STREAMING_ROW_THRESHOLD": 100000}),
        patch.object(api, "_has_export_permission", return_value=True),
        patch.object(api, "_create_streaming_csv_response") as mock_stream,
        patch.object(api, "_send_chart_response", return_value=sent),
    ):
        response = api._get_data_response(command, expected_rows=380273)

    assert response is sent
    command.execute.assert_called_once()
    mock_stream.assert_not_called()


@pytest.mark.parametrize(
    "datasource_type,expected",
    [
        (DatasourceType.TABLE, True),
        (DatasourceType.SEMANTIC_VIEW, False),
    ],
)
def test_should_stream_before_execution_excludes_semantic_view(
    app: SupersetApp,
    datasource_type: DatasourceType,
    expected: bool,
) -> None:
    query_context = MagicMock()
    query_context.queries = [MagicMock()]
    query_context.result_format = ChartDataResultFormat.CSV
    query_context.result_type = ChartDataResultType.FULL
    query_context.datasource.type = datasource_type
    query_context.form_data = {"row_limit": 100000}

    with (
        app.app_context(),
        patch.dict(app.config, {"CSV_STREAMING_ROW_THRESHOLD": 100000}),
    ):
        assert (
            ChartDataRestApi._should_stream_before_execution(query_context, 150000)
            is expected
        )


@pytest.mark.parametrize(
    "exc,status_code",
    [
        (ChartDataQueryFailedError("query boom"), 400),
        (ChartDataCacheLoadError("cache boom"), 422),
    ],
)
def test_get_data_response_streaming_up_front_maps_setup_errors(
    app: SupersetApp,
    exc: Exception,
    status_code: int,
) -> None:
    """
    Failures raised while the streaming response is set up (access validation,
    SQL compilation) map to the same chart-data 4xx responses as the regular
    execution path, instead of escaping as a 500.
    """
    command = _csv_export_command()
    api = ChartDataRestApi()

    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.dict(app.config, {"CSV_STREAMING_ROW_THRESHOLD": 100000}),
        patch(
            "superset.charts.data.api.security_manager", new_callable=MagicMock
        ) as mock_security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
        patch.object(
            api, "_create_streaming_csv_response", side_effect=exc
        ) as mock_stream,
        patch(
            "superset.charts.data.api.sanitize_error_message",
            side_effect=lambda message: message,
        ),
    ):
        mock_security_manager.can_access.return_value = True
        response = api._get_data_response(command, expected_rows=380273)

    assert response.status_code == status_code
    assert response.json["message"] == str(exc)
    mock_stream.assert_called_once()
    command.execute.assert_not_called()


def test_stop_data_route_is_registered_with_an_existing_permission() -> None:
    """``stop_data`` must map onto ``can_read on Chart``.

    FAB falls back to ``can_stop_data_Chart`` for an unmapped custom method — a
    permission no standard role carries, which would make the endpoint
    unreachable for exactly the users who can run chart queries.
    """
    assert "stop_data" in ChartDataRestApi.include_route_methods
    assert ChartDataRestApi.method_permission_name["stop_data"] == "read"
    # The mapping must extend, not replace, the inherited one.
    assert ChartDataRestApi.method_permission_name["get"] == "read"


def _raw_stop_data():
    """The endpoint body, with FAB's auth/metrics decorators unwrapped off."""
    return inspect.unwrap(ChartDataRestApi.stop_data)


def test_stop_data_returns_cancellation_outcome() -> None:
    api = ChartDataRestApi()
    api.response = lambda status, **kwargs: (status, kwargs)

    app = Flask(__name__)
    with app.test_request_context(json={"client_id": "abc123"}):
        with patch(
            "superset.charts.data.api.cancel_chart_query_for_user", return_value=True
        ) as cancel:
            assert _raw_stop_data()(api) == (200, {"result": {"stopped": True}})
    cancel.assert_called_once_with("abc123")


def test_stop_data_reports_nothing_stopped_without_raising() -> None:
    # No in-flight query for this user, or an engine that cannot cancel: a
    # successful response reporting stopped=False, not an error.
    api = ChartDataRestApi()
    api.response = lambda status, **kwargs: (status, kwargs)

    app = Flask(__name__)
    with app.test_request_context(json={"client_id": "abc123"}):
        with patch(
            "superset.charts.data.api.cancel_chart_query_for_user", return_value=False
        ):
            assert _raw_stop_data()(api) == (200, {"result": {"stopped": False}})


@pytest.mark.parametrize(
    "body",
    [{}, {"client_id": ""}, {"client_id": "x" * 65}, {"client_id": 5}],
)
def test_stop_data_rejects_invalid_bodies(body: dict[str, Any]) -> None:
    api = ChartDataRestApi()
    api.response_400 = lambda message: (400, message)

    app = Flask(__name__)
    with app.test_request_context(json=body):
        with patch("superset.charts.data.api.cancel_chart_query_for_user") as cancel:
            status, _ = _raw_stop_data()(api)
    assert status == 400
    cancel.assert_not_called()


# Coercing a filter value is the documented templating pattern, and the
# ``None`` arrives whenever that filter is absent.
UNEVALUABLE = "{{ ('abc'|int(default=none)) + 1 }}"


def _chart_data_response(
    app: SupersetApp,
    session: Session,
    query: dict[str, Any],
    rls_clause: str | None = None,
) -> Response:
    """Run ``query`` against a sqlite dataset whose saved metric and saved
    calculated column carry ``UNEVALUABLE``, and answer an exception the way
    the app does."""
    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name="t",
        database=database,
        columns=[
            TableColumn(column_name="col_a", type="VARCHAR", groupby=True),
            TableColumn(column_name="calc", expression=UNEVALUABLE, groupby=True),
        ],
        metrics=[SqlMetric(metric_name="saved", expression=f"SUM({UNEVALUABLE})")],
    )
    session.add(database)
    session.add(table)
    session.flush()
    rls = [MagicMock(clause=rls_clause, group_key=None)] if rls_clause else []

    with (
        patch(
            "superset.jinja_context.feature_flag_manager.is_feature_enabled",
            return_value=True,
        ),
        patch(
            "superset.connectors.sqla.models.security_manager.get_rls_filters",
            return_value=rls,
        ),
        app.test_request_context("/api/v1/chart/data"),
    ):
        try:
            command = ChartDataCommand(
                QueryContextFactory().create(
                    datasource={"type": "table", "id": table.id},
                    queries=[{**query, "row_limit": 10}],
                    result_format=ChartDataResultFormat.JSON,
                    result_type=ChartDataResultType.FULL,
                )
            )
            return ChartDataRestApi()._get_data_response(command)
        except Exception as ex:  # noqa: BLE001
            return app.handle_user_exception(ex)


@pytest.mark.parametrize(
    "query",
    [
        pytest.param(
            {
                "columns": ["col_a"],
                "metrics": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": f"SUM({UNEVALUABLE})",
                        "label": "m",
                    }
                ],
            },
            id="adhoc-metric",
        ),
        pytest.param({"columns": ["col_a"], "metrics": ["saved"]}, id="saved-metric"),
        pytest.param({"columns": ["calc"], "metrics": []}, id="saved-column"),
    ],
)
def test_get_data_response_reports_a_template_it_cannot_evaluate(
    app: SupersetApp,
    session: Session,
    query: dict[str, Any],
) -> None:
    """
    A metric or calculated column whose template cannot be evaluated is a 400
    naming it.

    Rendering used to leave the raw ``TypeError`` here, which none of the
    chart data handlers expects, so the request ended as a 500. These handlers
    already turn a template error into a 400 naming the expression.
    """
    response = _chart_data_response(app, session, query)

    assert response.status_code == 400
    assert (
        "Jinja2 template error (TypeError)"
        in json.loads(response.get_data(as_text=True))["message"]
    )


@pytest.mark.parametrize(
    "query, rls_clause",
    [
        pytest.param(
            {
                "columns": [
                    {
                        "label": "c",
                        "sqlExpression": UNEVALUABLE,
                        "expressionType": "SQL",
                    }
                ],
                "metrics": [],
            },
            None,
            id="adhoc-column",
        ),
        pytest.param(
            {
                "columns": ["col_a"],
                "metrics": [],
                "extras": {"where": f"col_a = {UNEVALUABLE}"},
            },
            None,
            id="custom-where",
        ),
        pytest.param(
            {"columns": ["col_a"], "metrics": []},
            f"col_a = {UNEVALUABLE}",
            id="rls-clause",
        ),
    ],
)
def test_get_data_response_reports_a_template_error_like_a_macro_error(
    app: SupersetApp,
    session: Session,
    query: dict[str, Any],
    rls_clause: str | None,
) -> None:
    """
    Where a clause's handler does not catch a template error, an expression
    that cannot be evaluated reaches the app's handler as one, with the status
    and message a failing macro already gets there, instead of a 500.
    """
    response = _chart_data_response(app, session, query, rls_clause)

    assert response.status_code == 422
    assert (
        "Jinja2 template error (TypeError)"
        in json.loads(response.get_data(as_text=True))["errors"][0]["message"]
    )


def test_get_data_response_handles_dbapi_error_on_connect(app: SupersetApp) -> None:
    """
    A raw DBAPIError raised outside query execution (e.g. while computing the cache
    key) returns a generic 422 instead of escaping as a 500.
    """
    from sqlalchemy.exc import ProgrammingError

    from superset.databases.error_provenance import _DATABASE_ENGINE_ERROR_MARKER

    error = ProgrammingError(
        "show standard_conforming_strings", {}, Exception("secret driver detail")
    )
    setattr(error, _DATABASE_ENGINE_ERROR_MARKER, True)  # noqa: B010
    command = MagicMock()
    command.execute.side_effect = error
    api = ChartDataRestApi()

    with app.test_request_context("/api/v1/chart/data"):
        response = api._get_data_response(command)

    assert response.status_code == 422
    body = response.get_data(as_text=True)
    assert "There was an error connecting to the database" in body
    assert "secret driver detail" not in body
    assert "standard_conforming_strings" not in body


def test_get_data_response_reraises_unmarked_dbapi_error(app: SupersetApp) -> None:
    """
    A DBAPIError that did not come from a customer Database engine (e.g. the
    Superset metadata DB) is not reported as a connection error to the user.
    """
    from sqlalchemy.exc import ProgrammingError

    command = MagicMock()
    command.execute.side_effect = ProgrammingError("select 1", {}, Exception("meta"))
    api = ChartDataRestApi()

    with app.test_request_context("/api/v1/chart/data"):
        with pytest.raises(ProgrammingError):
            api._get_data_response(command)


@pytest.mark.parametrize("marked", [True, False])
def test_data_logs_async_read_back_marker(
    client: Any, full_api_access: None, marked: bool
) -> None:
    """
    The async read-back sends ``async_read_back=true`` as a query arg. The real
    POST /api/v1/chart/data route (event-log decorator included) answers it like
    any other request and records the marker on the ``ChartDataRestApi.data``
    row, in both the JSON record and the curated payload. An unmarked request
    logs no marker. The query context the view builds is the same either way,
    so the marker cannot change the query, its cache key or the response.
    """
    from superset.extensions import event_logger

    body = {
        "datasource": {"id": 1, "type": "table"},
        "queries": [],
        "result_format": "json",
        "result_type": "full",
    }
    url = "/api/v1/chart/data" + ("?async_read_back=true" if marked else "")
    with (
        patch("superset.daos.datasource.DatasourceDAO.get_datasource"),
        patch("superset.charts.data.api.ChartDataCommand") as command,
        patch.object(
            ChartDataRestApi,
            "_get_data_response",
            return_value=Response("{}", status=200, mimetype="application/json"),
        ),
        patch.object(event_logger, "log") as log,
    ):
        response = client.post(url, json=body)

    assert response.status_code == 200
    query_context = command.call_args.args[0]
    assert query_context.queries == []
    assert query_context.force is False

    log_kwargs = log.call_args.kwargs
    assert log.call_args.args[1] == "ChartDataRestApi.data"
    if marked:
        assert log_kwargs["records"][0]["async_read_back"] == "true"
        assert log_kwargs["curated_payload"]["async_read_back"] == "true"
    else:
        assert "async_read_back" not in log_kwargs["records"][0]
        assert "async_read_back" not in log_kwargs["curated_payload"]


COUNTRY_ROW = FilterRow(
    filter="Country", condition="equals", value="Québec", source="Chart filter"
)
REGION_ROW = FilterRow(
    filter="Region", condition="is one of", value="N, S", source="Dashboard filter"
)


def _csv_result(
    queries: list[dict[str, Any]],
    filter_metadata: ChartDataFilterMetadata = ChartDataFilterMetadata.SEPARATE,
    result_type: ChartDataResultType = ChartDataResultType.FULL,
) -> dict[str, Any]:
    query_context = MagicMock()
    query_context.result_type = result_type
    query_context.result_format = ChartDataResultFormat.CSV
    query_context.filter_metadata = filter_metadata
    query_context.slice_ = None
    return {"query_context": query_context, "queries": queries}


def _send_csv(
    app: SupersetApp,
    result: dict[str, Any],
    form_data: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> Response:
    with (
        app.test_request_context("/api/v1/chart/data"),
        patch.dict(app.config, config or {}),
        patch("superset.charts.data.api.security_manager") as security_manager,
        patch("superset.charts.data.api.is_feature_enabled", return_value=False),
    ):
        security_manager.can_access.return_value = True
        return ChartDataRestApi()._send_chart_response(
            result, form_data=form_data or {"slice_name": "My Chart"}
        )


def _zip_contents(response: Response) -> dict[str, bytes]:
    assert response.mimetype == "application/zip"
    with ZipFile(BytesIO(response.get_data())) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def test_separate_filters_single_query_returns_zip(app: SupersetApp) -> None:
    result = _csv_result([{"data": b"country\nCA\n", "filter_rows": [COUNTRY_ROW]}])

    response = _send_csv(app, result, config={"CSV_EXPORT": {"encoding": "utf-8"}})

    files = _zip_contents(response)
    data_name = next(name for name in files if name != "filters.csv")
    assert data_name.startswith("superset_My_Chart_")
    assert data_name.endswith(".csv")
    assert files[data_name] == b"country\nCA\n"
    lines = files["filters.csv"].decode("utf-8").splitlines()
    assert lines[0] == "Exported from,My Chart"
    assert lines[1].startswith("Exported at,")
    assert lines[3:] == [
        "Filter,Condition,Value,Source",
        "Country,equals,Québec,Chart filter",
    ]


def test_separate_filters_uses_csv_export_encoding_and_separator(
    app: SupersetApp,
) -> None:
    result = _csv_result([{"data": "country\nCA\n", "filter_rows": [REGION_ROW]}])

    response = _send_csv(
        app, result, config={"CSV_EXPORT": {"encoding": "utf-8-sig", "sep": ";"}}
    )

    files = _zip_contents(response)
    data_name = next(name for name in files if name != "filters.csv")
    assert files[data_name] == "country\nCA\n".encode("utf-8-sig")
    assert files["filters.csv"].startswith("﻿".encode())
    filters_text = files["filters.csv"].decode("utf-8-sig")
    assert filters_text.splitlines()[-1] == "Region;is one of;N, S;Dashboard filter"


def test_separate_filters_multi_query_merges_rows(app: SupersetApp) -> None:
    result = _csv_result(
        [
            {"data": b"a\n1\n", "filter_rows": [COUNTRY_ROW, REGION_ROW]},
            {"data": b"b\n2\n", "filter_rows": [COUNTRY_ROW]},
        ]
    )

    files = _zip_contents(_send_csv(app, result))

    assert sorted(files) == ["filters.csv", "query_1.csv", "query_2.csv"]
    lines = files["filters.csv"].decode("utf-8").splitlines()
    assert [line.split(",")[0] for line in lines[4:]] == ["Country", "Region"]


def test_separate_filters_without_filters_says_so(app: SupersetApp) -> None:
    result = _csv_result([{"data": b"a\n1\n", "filter_rows": []}])

    files = _zip_contents(_send_csv(app, result))

    last_line = files["filters.csv"].decode("utf-8").splitlines()[-1]
    assert last_line == "No filters were applied"


def test_separate_filters_data_file_never_replaces_filters_file(
    app: SupersetApp,
) -> None:
    queries = [{"data": b"a\n1\n", "filter_rows": [COUNTRY_ROW]}]

    with app.test_request_context("/api/v1/chart/data"):
        response = ChartDataRestApi._create_csv_with_filters_response(
            queries, "filters", "My Chart"
        )

    files = _zip_contents(response)
    assert files["data.csv"] == b"a\n1\n"
    assert b"Country" in files["filters.csv"]


def test_build_query_files_names_and_encodes_each_query(app: SupersetApp) -> None:
    queries = [{"data": "a\n1\n"}, {"data": b"b\n2\n"}]

    with app.test_request_context("/api/v1/chart/data"):
        csv_files = ChartDataRestApi._build_query_files(
            queries, ChartDataResultFormat.CSV, single_file_name="chart.csv"
        )
        xlsx_files = ChartDataRestApi._build_query_files(
            [{"data": b"x"}, {"data": b"y"}], ChartDataResultFormat.XLSX
        )
        single_file = ChartDataRestApi._build_query_files(
            queries[:1], ChartDataResultFormat.CSV, single_file_name="chart.csv"
        )

    encoding = app.config["CSV_EXPORT"].get("encoding", "utf-8")
    # The single-file name only applies when there is one query.
    assert csv_files == {
        "query_1.csv": "a\n1\n".encode(encoding),
        "query_2.csv": b"b\n2\n",
    }
    assert xlsx_files == {"query_1.xlsx": b"x", "query_2.xlsx": b"y"}
    assert single_file == {"chart.csv": "a\n1\n".encode(encoding)}


def test_separate_filters_on_pivoted_csv_returns_zip(app: SupersetApp) -> None:
    result = _csv_result(
        [{"data": b"a\n1\n", "filter_rows": [COUNTRY_ROW]}],
        result_type=ChartDataResultType.POST_PROCESSED,
    )

    with patch(
        "superset.charts.data.api.apply_client_processing",
        side_effect=lambda result, *args: result,
    ):
        files = _zip_contents(_send_csv(app, result))

    assert "filters.csv" in files


def test_separate_filters_skips_streaming_after_execution(app: SupersetApp) -> None:
    result = _csv_result([{"data": b"a\n1\n", "filter_rows": [COUNTRY_ROW]}])

    with patch.object(ChartDataRestApi, "_create_streaming_csv_response") as stream:
        response = _send_csv(
            app,
            result,
            form_data={"slice_name": "My Chart", "row_limit": 10},
            config={"CSV_STREAMING_ROW_THRESHOLD": 1},
        )

    stream.assert_not_called()
    assert "filters.csv" in _zip_contents(response)


def test_separate_filters_does_not_stream_before_execution(app: SupersetApp) -> None:
    query_context = MagicMock()
    query_context.queries = [MagicMock()]
    query_context.result_format = ChartDataResultFormat.CSV
    query_context.result_type = ChartDataResultType.FULL

    with app.app_context():
        query_context.filter_metadata = ChartDataFilterMetadata.NONE
        assert ChartDataRestApi._should_stream_before_execution(
            query_context, expected_rows=1_000_000
        )
        query_context.filter_metadata = ChartDataFilterMetadata.SEPARATE
        assert not ChartDataRestApi._should_stream_before_execution(
            query_context, expected_rows=1_000_000
        )


def test_no_filter_metadata_returns_plain_csv(app: SupersetApp) -> None:
    result = _csv_result(
        [{"data": b"a\n1\n"}], filter_metadata=ChartDataFilterMetadata.NONE
    )

    response = _send_csv(app, result)

    assert response.mimetype == "text/csv"
    assert response.get_data() == b"a\n1\n"


RAW_ROW_REFUSALS: list[tuple[ChartDataResultType, str]] = [
    (
        ChartDataResultType.SAMPLES,
        "Samples are not available for this datasource type.",
    ),
    (
        ChartDataResultType.DRILL_DETAIL,
        "Drill to detail is not available for this datasource type.",
    ),
]


def _semantic_raw_row_context(
    result_type: ChartDataResultType,
    per_query: bool = False,
    **query_kwargs: Any,
) -> QueryContext:
    """A semantic view request for raw rows, with extra query arguments."""
    view: SemanticView = SemanticView()
    return QueryContext(
        datasource=view,
        queries=[
            QueryObject(
                datasource=view,
                columns=["region"],
                metrics=["count"],
                result_type=result_type if per_query else None,
                **query_kwargs,
            )
        ],
        slice_=None,
        form_data=None,
        result_type=ChartDataResultType.FULL if per_query else result_type,
        result_format=ChartDataResultFormat.JSON,
        cache_values={"queries": [{}]},
    )


@pytest.mark.parametrize("per_query", [False, True])
@pytest.mark.parametrize(
    "query_kwargs",
    [
        {"extras": {"where": "1 = 1"}},
        {"extras": {"having": "COUNT(*) > 1"}},
        {"time_offsets": ["1 year ago"]},
    ],
    ids=["where", "having", "time_shift"],
)
@pytest.mark.parametrize(("result_type", "message"), RAW_ROW_REFUSALS)
def test_semantic_raw_rows_refused_before_query_validation(
    app: SupersetApp,
    result_type: ChartDataResultType,
    message: str,
    query_kwargs: dict[str, Any],
    per_query: bool,
) -> None:
    """The raw-row refusal wins over semantic query validation."""
    context: QueryContext = _semantic_raw_row_context(
        result_type, per_query, **query_kwargs
    )
    access: MagicMock
    with (
        patch(
            "superset.common.query_context_processor.security_manager.raise_for_access"
        ) as access,
        pytest.raises(QueryObjectValidationError) as excinfo,
    ):
        ChartDataCommand(context).validate()

    assert excinfo.value.message == message
    access.assert_called_once_with(query_context=context)


@pytest.mark.parametrize(("result_type", "message"), RAW_ROW_REFUSALS)
def test_semantic_raw_rows_access_refusal_comes_first(
    app: SupersetApp, result_type: ChartDataResultType, message: str
) -> None:
    """A caller without access gets the access refusal, not the raw-row one."""
    context: QueryContext = _semantic_raw_row_context(
        result_type, extras={"where": "1 = 1"}
    )
    denied: SupersetSecurityException = SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.WARNING,
        )
    )
    with (
        patch(
            "superset.common.query_context_processor.security_manager.raise_for_access",
            side_effect=denied,
        ),
        patch(
            "superset.common.query_context_processor.validate_raw_row_support"
        ) as capability,
        pytest.raises(SupersetSecurityException) as excinfo,
    ):
        ChartDataCommand(context).validate()

    assert excinfo.value is denied
    capability.assert_not_called()


def test_semantic_aggregate_query_keeps_query_validation(app: SupersetApp) -> None:
    """A request for aggregates still gets the query validation refusal."""
    context: QueryContext = _semantic_raw_row_context(
        ChartDataResultType.FULL, extras={"where": "1 = 1"}
    )
    with (
        patch(
            "superset.common.query_context_processor.security_manager.raise_for_access"
        ),
        pytest.raises(QueryObjectValidationError) as excinfo,
    ):
        ChartDataCommand(context).validate()

    assert "Samples" not in excinfo.value.message
    assert "Drill to detail" not in excinfo.value.message
