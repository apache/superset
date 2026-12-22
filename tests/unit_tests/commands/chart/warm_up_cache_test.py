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
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, Mock, patch

import pytest
from flask import current_app, g

from superset.commands.chart.warm_up_cache import ChartWarmUpCacheCommand
from superset.common.query_object import QueryObject
from superset.jinja_context import get_template_processor
from superset.models.core import Database
from superset.models.slice import Slice
from superset.utils import json

DASHBOARD_FILTERS = (
    "superset.commands.chart.warm_up_cache.get_dashboard_extra_filters_and_overrides"
)


def _mock_query(**kwargs: Any) -> Mock:
    """A query whose serialized form is readable by the Jinja form data."""
    query = Mock(time_range=None, **kwargs)
    query.to_dict.return_value = {}
    return query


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
    query = _mock_query(filter=[saved])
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
    mock_qc.queries = [_mock_query(filter=[])]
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
    mock_qc.queries = [_mock_query(filter=[])]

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

    mock_query = _mock_query()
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
    mock_qc.queries = [_mock_query(filter=[])]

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

    mock_query = _mock_query()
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

    mock_query = _mock_query()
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

    mock_query = _mock_query()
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


SAVED_TIME_RANGE = "2020-01-01 : 2020-02-01"
DASHBOARD_TIME_RANGE = "2024-01-01 : 2024-02-01"
DASHBOARD_COUNTRY = {"col": "country", "op": "IN", "val": ["France"]}
EXPLICIT_COUNTRY = {"col": "country", "op": "IN", "val": ["Spain"]}


def _query_context(
    filters: list[dict[str, Any]], time_range: str | None = None
) -> SimpleNamespace:
    """A QueryContext-shaped object built from a real QueryObject."""
    return SimpleNamespace(
        queries=[QueryObject(filters=cast(Any, filters), time_range=time_range)],
        form_data={},
        datasource=SimpleNamespace(id=7, type="table"),
    )


def _build_query_context(
    dashboard_overrides: dict[str, Any], dashboard_filters: list[dict[str, Any]]
) -> SimpleNamespace:
    """Stand in for ``Slice.get_query_context``: the filters and time range
    the warm-up hands over end up on the query, over the chart's saved range."""
    return _query_context(
        dashboard_filters, dashboard_overrides.get("time_range", SAVED_TIME_RANGE)
    )


def _render_dataset_sql(sql: str, query_context: Any) -> str:
    """Render virtual dataset SQL as ``get_sqla_query`` does: through the
    template processor, with the query's filters as the ``filter`` kwarg."""
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(
        database=database, filter=query_context.queries[0].filter
    )
    return processor.process_template(sql)


def _warm_up_and_render(sql: str, explicit_filters: bool) -> str:
    """Warm one chart up and return the dataset SQL rendered while it ran.

    The dashboard supplies one country and time range; explicit
    ``extra_filters`` supply another country and keep the chart's saved range.
    """
    chart = Slice(id=123, slice_name="Countries")
    rendered: list[str] = []

    # The warm-up request body has no ``queries`` for the macros to read.
    with (
        current_app.test_request_context(
            method="PUT", json={"chart_id": 123, "dashboard_id": 42}
        ),
        patch.object(chart, "get_query_context", side_effect=_build_query_context),
        patch(
            DASHBOARD_FILTERS,
            return_value=([DASHBOARD_COUNTRY], {"time_range": DASHBOARD_TIME_RANGE}),
        ),
        patch("superset.commands.chart.warm_up_cache.ChartDataCommand") as command,
    ):

        def run() -> dict[str, Any]:
            rendered.append(_render_dataset_sql(sql, command.call_args.args[0]))
            return {"queries": []}

        command.return_value.run.side_effect = run
        result = ChartWarmUpCacheCommand(
            chart, 42, json.dumps([EXPLICIT_COUNTRY]) if explicit_filters else None
        ).run()
        assert "form_data" not in g

    assert result["viz_error"] is None
    assert len(rendered) == 1
    return rendered[0]


@pytest.mark.parametrize(
    "explicit_filters,expected",
    [
        (False, "SELECT * FROM sales WHERE country IN ('France')"),
        (True, "SELECT * FROM sales WHERE country IN ('Spain')"),
    ],
    ids=["dashboard_defaults", "explicit_extra_filters"],
)
def test_warm_up_filters_reach_filter_values(
    explicit_filters: bool, expected: str
) -> None:
    """Dataset SQL using ``filter_values('col')`` sees the warm-up filter, as it
    does when the dashboard requests the chart."""
    sql = "SELECT * FROM sales WHERE country IN {{ filter_values('country')|where_in }}"
    assert _warm_up_and_render(sql, explicit_filters) == expected


@pytest.mark.parametrize(
    "explicit_filters,expected",
    [
        (False, "SELECT * FROM sales WHERE ds >= '2024-01-01' AND ds < '2024-02-01'"),
        (True, "SELECT * FROM sales WHERE ds >= '2020-01-01' AND ds < '2020-02-01'"),
    ],
    ids=["dashboard_defaults", "explicit_extra_filters"],
)
def test_warm_up_time_range_reaches_get_time_filter(
    explicit_filters: bool, expected: str
) -> None:
    """Dataset SQL using ``get_time_filter()`` sees the time range the warm-up
    queries with: the dashboard's, or the chart's saved one when explicit
    ``extra_filters`` are passed. The macro reads only the form data, so
    without it the range would render as unbounded."""
    sql = (
        "{% set tf = get_time_filter(strftime='%Y-%m-%d') %}"
        "SELECT * FROM sales "
        "WHERE ds >= '{{ tf.from_expr }}' AND ds < '{{ tf.to_expr }}'"
    )
    assert _warm_up_and_render(sql, explicit_filters) == expected


def test_warm_up_url_params_reach_url_param() -> None:
    """Dataset SQL using ``url_param()`` sees the URL params saved in the
    chart's form data, and records the value for the cache key, as it does when
    the dashboard requests the chart. The warm-up request has no such query
    string or form data of its own, so without the built queries the macro
    would render its default."""
    chart = Slice(id=123, slice_name="Countries")
    query_context = _query_context([], SAVED_TIME_RANGE)
    query_context.form_data = {"url_params": {"region": "EMEA"}}
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    rendered: list[str] = []
    extra_cache_keys: list[Any] = []

    with (
        current_app.test_request_context(method="PUT", json={"chart_id": 123}),
        patch.object(chart, "get_query_context", return_value=query_context),
        patch("superset.commands.chart.warm_up_cache.ChartDataCommand") as command,
    ):

        def run() -> dict[str, Any]:
            processor = get_template_processor(
                database=database, extra_cache_keys=extra_cache_keys
            )
            rendered.append(
                processor.process_template(
                    "SELECT * FROM sales "
                    "WHERE region = '{{ url_param('region', 'none') }}'"
                )
            )
            return {"queries": []}

        command.return_value.run.side_effect = run
        result = ChartWarmUpCacheCommand(chart, None, None).run()
        assert "form_data" not in g

    assert result["viz_error"] is None
    assert rendered == ["SELECT * FROM sales WHERE region = 'EMEA'"]
    assert extra_cache_keys == ["EMEA"]


def test_warm_up_form_data_is_scoped_to_each_chart() -> None:
    """One chart's time range is not read by the next chart warmed in the same
    context, and form data set before the warm-up is put back."""
    earlier = {"queries": [{"time_range": "Last year"}]}
    seen: list[str] = []

    with (
        current_app.test_request_context(method="PUT", json={"chart_id": 1}),
        patch("superset.commands.chart.warm_up_cache.ChartDataCommand") as command,
    ):

        def run() -> dict[str, Any]:
            seen.append(
                _render_dataset_sql(
                    "{{ get_time_filter().time_range }}", command.call_args.args[0]
                )
            )
            return {"queries": []}

        command.return_value.run.side_effect = run
        g.form_data = earlier
        for time_range in (SAVED_TIME_RANGE, None):
            chart = Slice(id=1, slice_name="Chart")
            with patch.object(
                chart, "get_query_context", return_value=_query_context([], time_range)
            ):
                ChartWarmUpCacheCommand(chart, None, None).run()
            assert g.form_data is earlier

    assert seen == [SAVED_TIME_RANGE, "No filter"]


def test_warm_up_form_data_is_cleared_when_the_query_fails() -> None:
    """A failing warm-up does not leave its form data behind."""
    chart = Slice(id=123, slice_name="Countries")
    country = {"col": "country", "op": "IN", "val": ["France"]}
    with (
        current_app.test_request_context(method="PUT", json={"chart_id": 123}),
        patch.object(
            chart, "get_query_context", return_value=_query_context([country])
        ),
        patch("superset.commands.chart.warm_up_cache.ChartDataCommand") as command,
    ):
        command.return_value.run.side_effect = RuntimeError("boom")
        result = ChartWarmUpCacheCommand(chart, None, None).run()
        assert "form_data" not in g

    assert result["viz_error"] == "boom"
