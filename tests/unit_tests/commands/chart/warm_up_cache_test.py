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
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest

from superset.commands.chart.warm_up_cache import ChartWarmUpCacheCommand
from superset.models.slice import Slice
from superset.utils import json

DASHBOARD_FILTERS = (
    "superset.commands.chart.warm_up_cache.get_dashboard_extra_filters_and_overrides"
)


@pytest.fixture(autouse=True)
def mock_security_manager():
    with patch("superset.commands.chart.warm_up_cache.security_manager"):
        yield


@pytest.mark.parametrize("explicit_filters", [False, True])
def test_warmup_passes_dashboard_filters_to_query_context(
    explicit_filters: bool,
) -> None:
    """Metadata and explicit filter clauses reach the query context builder,
    which applies them before the query factory."""
    predicate = {"col": "country", "op": "IN", "val": "France", "is_literal": True}
    ordinary = {"col": "city", "op": "IN", "val": ["Paris"]}
    saved = {"col": "region", "op": "IN", "val": ["EMEA"]}
    query = Mock(filter=[saved])
    context = Mock(queries=[query])
    chart = Slice(id=123, slice_name="Countries")
    with (
        patch.object(
            chart, "get_query_context", return_value=context
        ) as mock_get_query_context,
        patch(DASHBOARD_FILTERS, return_value=([predicate, ordinary], {})),
        patch("superset.commands.chart.warm_up_cache.ChartDataCommand") as command,
    ):
        command.return_value.run.return_value = {"queries": []}
        ChartWarmUpCacheCommand(
            chart, 42, json.dumps([predicate, ordinary]) if explicit_filters else None
        )._warm_up_non_legacy_cache(chart)
    mock_get_query_context.assert_called_once_with(
        dashboard_overrides={}, dashboard_filters=[predicate, ordinary]
    )
    # Nothing is added after the factory has built the queries.
    assert query.filter == [saved]
    command.return_value.validate.assert_called_once()
    command.return_value.run.assert_called_once()


@patch(DASHBOARD_FILTERS)
@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_passes_dashboard_filters_to_non_legacy_chart(
    mock_chart_data_command, mock_get_dashboard_filters
):
    """Verify dashboard filters reach the query context builder."""
    legacy_filter = {"col": "region", "op": "in", "val": ["Americas"]}
    native_filter = {"col": "country", "op": "IN", "val": ["USA", "France"]}
    mock_get_dashboard_filters.return_value = ([legacy_filter, native_filter], {})

    chart = Slice(
        id=123,
        slice_name="Test Chart",
        viz_type="echarts_timeseries_bar",
        datasource_id=1,
        datasource_type="table",
    )

    mock_qc = Mock()
    mock_qc.queries = [Mock(filter=[])]
    mock_qc.force = False

    with patch.object(
        chart, "get_query_context", return_value=mock_qc
    ) as mock_get_query_context:
        mock_chart_data_command.return_value.run.return_value = {
            "queries": [{"error": None, "status": "success"}]
        }

        result = ChartWarmUpCacheCommand(chart, 42, None).run()

        mock_get_query_context.assert_called_once_with(
            dashboard_overrides={},
            dashboard_filters=[legacy_filter, native_filter],
        )
        mock_get_dashboard_filters.assert_called_once_with(123, 42)
        assert mock_qc.force is True, "force should be set to True"
        assert result["chart_id"] == 123


@patch(DASHBOARD_FILTERS)
@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_passes_dashboard_overrides_to_query_context(
    mock_chart_data_command, mock_get_dashboard_filters
):
    """Verify the dashboard's native overrides are used to build the query context"""
    native_filter = {"col": "gender", "op": "IN", "val": ["girl"]}
    dashboard_overrides = {
        "time_range": "2021-01-01 : 2022-01-01",
        "time_grain_sqla": "P1Y",
        "granularity_sqla": "other_ds",
    }
    mock_get_dashboard_filters.return_value = ([native_filter], dashboard_overrides)

    chart = Slice(
        id=134,
        slice_name="Test Chart",
        viz_type="echarts_timeseries_line",
        datasource_id=1,
        datasource_type="table",
    )

    mock_qc = Mock()
    mock_qc.queries = [Mock(filter=[])]

    with patch.object(
        chart, "get_query_context", return_value=mock_qc
    ) as mock_get_query_context:
        mock_chart_data_command.return_value.run.return_value = {
            "queries": [{"error": None, "status": "success"}]
        }

        result = ChartWarmUpCacheCommand(chart, 42, None).run()

        # VALIDATE: The filter clauses and the Time Range, Time Grain and Time
        # Column defaults reach the query context builder together
        mock_get_dashboard_filters.assert_called_once_with(134, 42)
        mock_get_query_context.assert_called_once_with(
            dashboard_overrides=dashboard_overrides,
            dashboard_filters=[native_filter],
        )
        assert result["viz_error"] is None


@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_no_filters_applied_without_dashboard_id(mock_chart_data_command):
    """Verify no dashboard context is applied when dashboard_id is not provided"""
    chart = Slice(
        id=124,
        slice_name="Test Chart",
        viz_type="big_number",
        datasource_id=1,
        datasource_type="table",
    )

    mock_query = Mock()
    mock_query.filter = [{"col": "existing", "op": "==", "val": "filter"}]
    mock_qc = Mock()
    mock_qc.queries = [mock_query]

    with patch.object(
        chart, "get_query_context", return_value=mock_qc
    ) as mock_get_query_context:
        mock_chart_data_command.return_value.run.return_value = {
            "queries": [{"error": None, "status": "success"}]
        }

        ChartWarmUpCacheCommand(chart, None, None).run()

        assert mock_query.filter == [{"col": "existing", "op": "==", "val": "filter"}]
        mock_get_query_context.assert_called_once_with(
            dashboard_overrides={}, dashboard_filters=[]
        )


@patch(DASHBOARD_FILTERS)
@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_extra_filters_parameter_takes_precedence(
    mock_chart_data_command, mock_get_dashboard_filters
):
    """Verify extra_filters parameter is used instead of fetching from dashboard"""
    chart = Slice(
        id=125,
        slice_name="Test Chart",
        viz_type="pie",
        datasource_id=1,
        datasource_type="table",
    )

    mock_qc = Mock()
    mock_qc.queries = [Mock(filter=[])]

    with patch.object(
        chart, "get_query_context", return_value=mock_qc
    ) as mock_get_query_context:
        mock_chart_data_command.return_value.run.return_value = {
            "queries": [{"error": None, "status": "success"}]
        }

        extra_filters_json = '[{"col": "state", "op": "==", "val": "CA"}]'
        ChartWarmUpCacheCommand(chart, 42, extra_filters_json).run()

        mock_get_dashboard_filters.assert_not_called()
        # Explicit extra_filters are parsed and keep the chart's saved time
        # settings
        mock_get_query_context.assert_called_once_with(
            dashboard_overrides={},
            dashboard_filters=[{"col": "state", "op": "==", "val": "CA"}],
        )


@patch(DASHBOARD_FILTERS)
@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_handles_empty_dashboard_filters(
    mock_chart_data_command, mock_get_dashboard_filters
):
    """Verify graceful handling when dashboard has no filters configured"""
    mock_get_dashboard_filters.return_value = ([], {})

    chart = Slice(
        id=127,
        slice_name="Test Chart",
        viz_type="echarts_area",
        datasource_id=1,
        datasource_type="table",
    )

    mock_query = Mock()
    mock_query.filter = []
    mock_qc = Mock()
    mock_qc.queries = [mock_query]

    with patch.object(
        chart, "get_query_context", return_value=mock_qc
    ) as mock_get_query_context:
        mock_chart_data_command.return_value.run.return_value = {
            "queries": [{"error": None, "status": "success"}]
        }

        ChartWarmUpCacheCommand(chart, 42, None).run()

        assert mock_query.filter == []
        mock_get_query_context.assert_called_once_with(
            dashboard_overrides={}, dashboard_filters=[]
        )
        assert mock_get_dashboard_filters.called, (
            "Should still call get_dashboard_extra_filters_and_overrides"
        )


@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_invalid_json_in_extra_filters_raises_error(mock_chart_data_command):
    """Verify that invalid JSON in extra_filters raises appropriate error"""
    chart = Slice(
        id=128,
        slice_name="Test Chart",
        viz_type="pie",
        datasource_id=1,
        datasource_type="table",
    )

    # Invalid JSON string - missing closing brace
    invalid_json = '{"col": "state", "op": "==", "val": ["CA"]'

    mock_query = Mock()
    mock_query.filter = []
    mock_qc = Mock()
    mock_qc.queries = [mock_query]

    with patch.object(chart, "get_query_context", return_value=mock_qc):
        result = ChartWarmUpCacheCommand(chart, 42, invalid_json).run()

        assert result["viz_error"] is not None, "Should return an error"
        assert result["chart_id"] == 128
        # JSONDecodeError messages vary across Python versions
        error_str = str(result["viz_error"]).lower()
        assert (
            "json" in error_str
            or "decode" in error_str
            or "expecting" in error_str
            or "delimiter" in error_str
        ), f"Error should be a JSON decode issue: {result['viz_error']}"


@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_non_list_extra_filters_returns_error(mock_chart_data_command):
    """Verify a JSON value that is not a list of clauses is reported, not
    silently warmed without filters"""
    chart = Slice(
        id=129,
        slice_name="Test Chart",
        viz_type="pie",
        datasource_id=1,
        datasource_type="table",
    )

    with patch.object(chart, "get_query_context") as mock_get_query_context:
        result = ChartWarmUpCacheCommand(
            chart, 42, '{"col": "state", "op": "==", "val": "CA"}'
        ).run()

    assert result["chart_id"] == 129
    assert "extra_filters must be a JSON list" in str(result["viz_error"])
    mock_get_query_context.assert_not_called()
    mock_chart_data_command.assert_not_called()


@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_none_query_context_raises_chart_invalid_error(mock_chart_data_command):
    """Verify that None query context raises ChartInvalidError for non-legacy charts"""
    chart = Slice(
        id=129,
        slice_name="Test Chart",
        viz_type="echarts_timeseries",
        datasource_id=1,
        datasource_type="table",
    )

    # Mock get_query_context to return None (chart has no query_context)
    with patch.object(chart, "get_query_context", return_value=None):
        result = ChartWarmUpCacheCommand(chart, None, None).run()

        assert result["viz_error"] is not None, "Should return an error"
        assert result["chart_id"] == 129
        error_str = str(result["viz_error"]).lower()
        assert "query context" in error_str, (
            f"Error should mention query context: {result['viz_error']}"
        )
        assert "not exist" in error_str, (
            f"Error should mention not exist: {result['viz_error']}"
        )


@patch("superset.commands.chart.warm_up_cache.ChartDataCommand")
def test_non_legacy_chart_returns_first_error(mock_chart_data_command):
    """Test that first query error is returned when multiple queries exist"""
    chart = Slice(
        id=132,
        slice_name="Chart with Error",
        viz_type="echarts_timeseries",
        datasource_id=1,
        datasource_type="table",
    )

    mock_query = Mock()
    mock_query.filter = []
    mock_qc = Mock()
    mock_qc.queries = [mock_query]

    with patch.object(chart, "get_query_context", return_value=mock_qc):
        mock_chart_data_command.return_value.run.return_value = {
            "queries": [
                {"error": "Database connection failed", "status": "failed"},
                {"error": None, "status": "success"},
            ]
        }

        result = ChartWarmUpCacheCommand(chart, None, None).run()

        assert result["chart_id"] == 132
        assert result["viz_error"] == "Database connection failed"
        assert result["viz_status"] == "failed"


@patch("superset.commands.chart.warm_up_cache.db")
def test_validate_with_integer_chart_id(mock_db):
    """Test validation when passing integer chart ID instead of Slice object"""
    chart = Slice(id=133, slice_name="Test Chart")
    mock_db.session.query.return_value.filter_by.return_value.scalar.return_value = (
        chart
    )

    command = ChartWarmUpCacheCommand(133, None, None)
    command.validate()

    assert command._chart_or_id == chart
    mock_db.session.query.assert_called_once()


@patch("superset.commands.chart.warm_up_cache.db")
def test_validate_with_nonexistent_chart_id(mock_db):
    """Test validation raises error when chart ID does not exist"""
    from superset.commands.chart.exceptions import WarmUpCacheChartNotFoundError

    mock_db.session.query.return_value.filter_by.return_value.scalar.return_value = None

    command = ChartWarmUpCacheCommand(99999, None, None)

    with pytest.raises(WarmUpCacheChartNotFoundError):
        command.validate()


def _ctx(keys: list[str]) -> MagicMock:
    query_context = MagicMock(queries=[MagicMock() for _ in keys])
    query_context.get_cache_timeout.return_value = 300
    query_context.query_cache_key.side_effect = keys
    return query_context


def test_missing_cache_keys_none_when_cached() -> None:
    with patch("superset.commands.chart.warm_up_cache.cache_manager") as cm:
        cm.data_cache.get.return_value = {"df": 1}
        assert ChartWarmUpCacheCommand._missing_cache_keys(_ctx(["k1", "k2"])) == []


def test_missing_cache_keys_reports_expired_entry() -> None:
    with patch("superset.commands.chart.warm_up_cache.cache_manager") as cm:
        cm.data_cache.get.side_effect = [{"df": 1}, None]
        assert ChartWarmUpCacheCommand._missing_cache_keys(_ctx(["k1", "k2"])) == ["k2"]


def test_missing_cache_keys_validates_before_keying() -> None:
    """Keys are derived after query validation, as on the request path."""
    query_context = _ctx(["k1"])
    order: list[str] = []

    def record_validate() -> None:
        order.append("validate")

    def record_key(_query: Any) -> str:
        order.append("key")
        return "k1"

    query_context.queries[0].validate.side_effect = record_validate
    query_context.query_cache_key.side_effect = record_key
    with patch("superset.commands.chart.warm_up_cache.cache_manager") as cm:
        cm.data_cache.get.return_value = {"df": 1}
        ChartWarmUpCacheCommand._missing_cache_keys(query_context)
    assert order == ["validate", "key"]


def test_missing_cache_keys_empty_when_caching_disabled() -> None:
    query_context = _ctx(["k1"])
    query_context.get_cache_timeout.return_value = -1
    assert ChartWarmUpCacheCommand._missing_cache_keys(query_context) == []


def test_run_propagates_soft_time_limit() -> None:
    """A Celery soft time limit must reach the task instead of becoming a viz error."""
    from celery.exceptions import SoftTimeLimitExceeded

    chart = Mock(spec=Slice)
    command = ChartWarmUpCacheCommand(chart, None, None)
    with (
        patch.object(command, "validate"),
        patch.object(
            command, "_warm_up_non_legacy_cache", side_effect=SoftTimeLimitExceeded()
        ),
        pytest.raises(SoftTimeLimitExceeded),
    ):
        command.run()
