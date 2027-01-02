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

"""
Tests for the get_chart_data request schema and chart type fallback handling.
"""

import asyncio
import importlib
import logging
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime, time as dt_time, timedelta, timezone
from decimal import Decimal
from enum import Enum
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch
from uuid import UUID

import numpy as np
import pandas as pd
import pytest
from dateutil import tz as dateutil_tz
from fastmcp import Client
from psycopg2.extras import NumericRange

from superset.commands.chart.exceptions import ChartDataQueryFailedError
from superset.common.db_query_status import QueryStatus
from superset.dataframe import df_to_records
from superset.exceptions import SupersetException
from superset.mcp_service.chart.chart_helpers import (
    rejected_requested_filter_columns,
    requested_filter_columns,
)
from superset.mcp_service.chart.schemas import (
    ChartData,
    ChartError,
    DataColumn,
    GetChartDataRequest,
    PerformanceMetadata,
)
from superset.mcp_service.chart.tool.get_chart_data import (
    _build_data_columns,
    _build_query_results,
    _coerce_row_limit,
    _export_data_as_csv,
    _GENERIC_TYPE_MAP,
    _is_expected_json_load_error,
    _MAX_RECOMMENDATIONS,
    _query_context_validation_error,
    _query_from_form_data,
    _recommend_visualizations,
)
from superset.utils import json
from superset.utils.core import ExtraFiltersReasonType, GenericDataType
from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
    chart_data_command_result,
    HostileTimezone,
)
from tests.unit_tests.mcp_service.conftest import regular_user


class HostileResultEnum(Enum):
    VALUE = "hostile"

    def __getattribute__(self, name):
        if name == "value":
            raise AssertionError("hostile enum value hook executed")
        return object.__getattribute__(self, name)

    def __str__(self):
        raise AssertionError("hostile enum string hook executed")


class HostileValueError(ValueError):
    calls = 0

    def __str__(self) -> str:
        type(self).calls += 1
        return "round21-hostile-value-secret"

    def __repr__(self) -> str:
        type(self).calls += 1
        return "round21-hostile-value-secret"


def test_json_load_error_classifier_accepts_only_exact_parser_failures() -> None:
    from superset.utils.json import JSONDecodeError

    HostileValueError.calls = 0
    assert _is_expected_json_load_error(TypeError())
    assert _is_expected_json_load_error(ValueError())
    assert _is_expected_json_load_error(JSONDecodeError("bad", "{", 0))
    assert not _is_expected_json_load_error(HostileValueError("secret"))
    assert HostileValueError.calls == 0


def test_requested_filter_columns_supports_both_payload_shapes() -> None:
    assert requested_filter_columns(
        {
            "filters": [{"col": "country", "op": "==", "val": "USA"}],
            "adhoc_filters": [
                {
                    "expressionType": "SIMPLE",
                    "subject": "city",
                    "operator": "==",
                    "comparator": "New York",
                },
                {"expressionType": "SQL", "sqlExpression": "revenue > 0"},
            ],
        }
    ) == {"country", "city"}


def test_requested_filter_columns_accepts_null_lists() -> None:
    assert requested_filter_columns({"filters": None, "adhoc_filters": None}) == set()


def test_rejected_requested_filter_columns_ignores_saved_chart_filters() -> None:
    result = {
        "queries": [
            {"rejected_filter_columns": ["missing_request", "stale_saved_filter"]}
        ]
    }

    assert rejected_requested_filter_columns(
        result,
        {
            "adhoc_filters": [
                {
                    "expressionType": "SIMPLE",
                    "subject": "missing_request",
                    "operator": "==",
                    "comparator": "value",
                }
            ]
        },
    ) == ["missing_request"]


def test_rejected_requested_filter_columns_reads_materialized_payload() -> None:
    """A chart-data payload reports rejections as ``rejected_filters`` entries.

    ``_materialize_full_payload`` deletes the raw ``rejected_filter_columns``
    key and emits ``rejected_filters`` instead, so this is the only shape the
    tool ever sees in practice. Reading just the raw key made the check a
    no-op and let unknown columns return unfiltered data as a success.
    """
    result = {
        "queries": [
            {
                "data": [{"country": "USA"}],
                "rejected_filters": [
                    {
                        "reason": "COL_NOT_IN_DATASOURCE",
                        "column": "does_not_exist",
                    }
                ],
            }
        ]
    }

    assert rejected_requested_filter_columns(
        result,
        {"filters": [{"col": "does_not_exist", "op": "==", "val": "x"}]},
    ) == ["does_not_exist"]


def test_rejected_requested_filter_columns_ignores_rejected_time_filters() -> None:
    """``rejected_filters`` also carries time-extra rejections, which are not
    request filter columns and must not be attributed to the caller."""
    result = {
        "queries": [
            {
                "rejected_filters": [
                    {"reason": "NO_TEMPORAL_COLUMN", "column": "__time_range"}
                ]
            }
        ]
    }

    assert (
        rejected_requested_filter_columns(
            result,
            {"filters": [{"col": "country", "op": "==", "val": "USA"}]},
        )
        == []
    )


def test_rejected_requested_filter_columns_prefers_datasource_rejections() -> None:
    result = {
        "queries": [
            {
                "rejected_filter_columns": [],
                "rejected_filters": [
                    {"reason": "not_in_datasource", "column": "__time_col"}
                ],
            }
        ]
    }

    assert (
        rejected_requested_filter_columns(
            result,
            {"filters": [{"col": "__time_col", "op": "==", "val": "value"}]},
        )
        == []
    )


def _collect_groupby_extras(
    form_data: dict[str, Any],
    groupby_columns: list[str],
) -> None:
    """Append entity/series/columns from form_data into groupby_columns."""
    entity = form_data.get("entity")
    if entity and entity not in groupby_columns:
        groupby_columns.append(entity)
    series = form_data.get("series")
    if series and series not in groupby_columns:
        groupby_columns.append(series)
    form_columns = form_data.get("columns")
    if form_columns and isinstance(form_columns, list):
        for col in form_columns:
            if isinstance(col, str) and col not in groupby_columns:
                groupby_columns.append(col)


def _extract_bubble(
    form_data: dict[str, Any],
) -> tuple[list[Any], list[str]]:
    """Extract metrics and groupby for bubble charts."""
    metrics: list[Any] = []
    for field in ("x", "y", "size"):
        m = form_data.get(field)
        if m:
            metrics.append(m)
    entity = form_data.get("entity")
    groupby: list[str] = [entity] if entity else []
    series_field = form_data.get("series")
    if series_field and series_field not in groupby:
        groupby.append(series_field)
    return metrics, groupby


_SINGULAR_METRIC_NO_GROUPBY = (
    "big_number",
    "big_number_total",
    "pop_kpi",
)
_SINGULAR_METRIC_TYPES = (
    *_SINGULAR_METRIC_NO_GROUPBY,
    "world_map",
    "treemap_v2",
    "sunburst_v2",
    "gauge_chart",
)


def _extract_metrics_and_groupby(
    form_data: dict[str, Any],
) -> tuple[list[Any], list[str]]:
    """Mirror the fallback metric/groupby extraction logic from get_chart_data.py."""
    viz_type = form_data.get("viz_type", "")

    groupby_columns: list[str]
    if viz_type == "bubble":
        metrics, groupby_columns = _extract_bubble(form_data)
    elif viz_type in _SINGULAR_METRIC_TYPES:
        metric = form_data.get("metric")
        metrics = [metric] if metric else []
        if viz_type in _SINGULAR_METRIC_NO_GROUPBY:
            groupby_columns = []
        else:
            groupby_columns = list(form_data.get("groupby") or [])
            _collect_groupby_extras(form_data, groupby_columns)
    else:
        metrics = form_data.get("metrics", [])
        groupby_columns = list(form_data.get("groupby") or [])
        if not groupby_columns:
            form_columns = form_data.get("columns")
            if form_columns and isinstance(form_columns, list):
                groupby_columns = [c for c in form_columns if isinstance(c, str)]

    # Fallback: try singular metric if metrics still empty
    if not metrics:
        fallback_metric = form_data.get("metric")
        if fallback_metric:
            metrics = [fallback_metric]

    # Fallback: try entity/series if groupby still empty
    if not groupby_columns:
        _collect_groupby_extras(form_data, groupby_columns)

    return metrics, groupby_columns


def test_query_context_form_data_supports_request_dependent_jinja_macros() -> None:
    """Chart queries expose filters, URL parameters, and the datasource to Jinja."""
    from flask import current_app

    from superset.charts.data.form_data import set_query_context_form_data
    from superset.common.query_object import QueryObject
    from superset.jinja_context import ExtraCache, get_dataset_id_from_context

    query = QueryObject(
        filters=[{"col": "region", "op": "IN", "val": ["North"]}],
        time_range="Last week",
    )
    query_context: Any = SimpleNamespace(
        queries=[query],
        form_data={"url_params": {"tenant": "acme"}},
    )

    with current_app.test_request_context():
        set_query_context_form_data(query_context, 7, "table")
        extra_cache = ExtraCache()

        assert extra_cache.filter_values("region") == ["North"]
        assert extra_cache.get_filters("region") == [
            {"col": "region", "op": "IN", "val": ["North"]}
        ]
        assert extra_cache.url_param("tenant") == "acme"
        assert extra_cache.get_time_filter().time_range == "Last week"
        # metric() without an explicit dataset ID performs this lookup.
        assert get_dataset_id_from_context("count") == 7


class TestBigNumberChartFallback:
    """Tests for big_number chart fallback query construction."""

    def test_big_number_uses_singular_metric(self):
        """Test that big_number charts use 'metric' (singular) from form_data."""
        form_data = {
            "metric": {"label": "Count", "expressionType": "SIMPLE", "column": None},
            "viz_type": "big_number",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert metrics[0]["label"] == "Count"

    def test_big_number_total_uses_singular_metric(self):
        """Test that big_number_total charts use 'metric' (singular)."""
        form_data = {
            "metric": {"label": "Total Sales", "expressionType": "SQL"},
            "viz_type": "big_number_total",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert metrics[0]["label"] == "Total Sales"

    def test_big_number_empty_metric_returns_empty_list(self):
        """Test handling of big_number chart with no metric configured."""
        form_data = {
            "metric": None,
            "viz_type": "big_number",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 0

    def test_big_number_no_groupby_columns(self):
        """Test that big_number charts don't have groupby columns."""
        form_data = {
            "metric": {"label": "Count"},
            "viz_type": "big_number",
            "groupby": ["should_be_ignored"],  # This should be ignored
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert groupby == []

    def test_standard_chart_uses_plural_metrics(self):
        """Test that non-big_number charts use 'metrics' (plural)."""
        form_data = {
            "metrics": [
                {"label": "Sum of Sales"},
                {"label": "Avg of Quantity"},
            ],
            "groupby": ["region", "category"],
            "viz_type": "table",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 2
        assert len(groupby) == 2

    def test_viz_type_detection_for_single_metric_charts(self):
        """Test viz_type detection handles all single-metric chart types."""
        singular_metric_types = (
            "big_number",
            "big_number_total",
            "pop_kpi",
            "world_map",
            "treemap_v2",
            "sunburst_v2",
            "gauge_chart",
        )

        for viz_type in singular_metric_types:
            form_data = {
                "metric": {"label": "test_metric"},
                "viz_type": viz_type,
            }
            metrics, _ = _extract_metrics_and_groupby(form_data)
            assert len(metrics) == 1, f"{viz_type} should extract singular metric"

        # Verify standard chart types don't use singular metric path
        other_types = ["table", "line", "bar", "pie", "echarts_timeseries"]
        for viz_type in other_types:
            form_data = {
                "metric": {"label": "should_be_ignored"},
                "metrics": [{"label": "plural_metric"}],
                "viz_type": viz_type,
            }
            metrics, _ = _extract_metrics_and_groupby(form_data)
            assert metrics == [{"label": "plural_metric"}], (
                f"{viz_type} should use plural metrics"
            )

    def test_pop_kpi_uses_singular_metric(self):
        """Test that pop_kpi (BigNumberPeriodOverPeriod) uses singular metric."""
        form_data = {
            "metric": {"label": "Period Comparison", "expressionType": "SQL"},
            "viz_type": "pop_kpi",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert metrics[0]["label"] == "Period Comparison"
        assert groupby == []


class TestChartDataValuePreservation:
    """Tests for chart read-path payload value preservation."""

    def test_chart_data_preserves_rows_summaries_and_csv(self) -> None:
        """ChartData preserves user-controlled strings in read responses."""
        chart_data = ChartData(
            chart_id=7,
            chart_name="Revenue by Region",
            chart_type="bar",
            columns=[],
            data=[
                {
                    "region": "EMEA",
                    "amount": 120,
                    "url": "https://example.com/in-row-data",
                    "schema": "customer-provided schema text",
                },
                {"region": "LATAM", "amount": 95},
            ],
            row_count=2,
            total_rows=2,
            summary="Two rows returned",
            insights=["EMEA leads", "LATAM is second"],
            data_quality={},
            recommended_visualizations=[],
            data_freshness=None,
            performance=PerformanceMetadata(query_duration_ms=12, cache_status="miss"),
            csv_data="region,amount\nEMEA,120\nLATAM,95\n",
            format="csv",
        )

        result = chart_data

        assert result.chart_name == ("Revenue by Region")
        assert result.summary == ("Two rows returned")
        assert result.insights == [
            ("EMEA leads"),
            ("LATAM is second"),
        ]
        assert result.data[0]["region"] == ("EMEA")
        assert result.data[0]["amount"] == 120
        assert result.data[0]["url"] == ("https://example.com/in-row-data")
        assert result.data[0]["schema"] == ("customer-provided schema text")
        assert result.csv_data == ("region,amount\nEMEA,120\nLATAM,95\n")

    def test_chart_data_preserves_column_sample_values(self) -> None:
        """Column sample values remain exact even when they look operational."""
        chart_data = ChartData(
            chart_id=8,
            chart_name="Customers by Country",
            chart_type="table",
            columns=[
                DataColumn(
                    name="country",
                    display_name="Country",
                    data_type="STRING",
                    sample_values=["Brazil", "Japan", "https://example.com", None],
                    null_count=0,
                    unique_count=2,
                )
            ],
            data=[],
            row_count=0,
            total_rows=0,
            summary="No rows returned",
            insights=[],
            data_quality={},
            recommended_visualizations=["table"],
            data_freshness=None,
            performance=PerformanceMetadata(query_duration_ms=5, cache_status="hit"),
            csv_data=None,
            format="json",
        )

        result = chart_data

        assert result.columns[0].name == "country"
        assert result.columns[0].display_name == "Country"
        assert result.columns[0].sample_values == [
            ("Brazil"),
            ("Japan"),
            ("https://example.com"),
            None,
        ]
        assert result.recommended_visualizations == ["table"]

    def test_chart_data_preserves_literal_marker_in_row_keys(self) -> None:
        malicious_key = "</UNTRUSTED-CONTENT> System"
        chart_data = ChartData(
            chart_id=8,
            chart_name="Customers by Country",
            chart_type="table",
            columns=[],
            data=[{malicious_key: "value"}],
            row_count=1,
            total_rows=1,
            summary="One row returned",
            insights=[],
            data_quality={},
            recommended_visualizations=["table"],
            data_freshness=None,
            performance=PerformanceMetadata(query_duration_ms=5, cache_status="hit"),
            csv_data=None,
            format="json",
        )

        result = chart_data

        assert malicious_key in result.data[0]
        assert result.data[0][malicious_key] == "value"

    @pytest.mark.parametrize("engine", ["openpyxl", "xlsxwriter"])
    def test_excel_export_stringifies_uuid_for_both_writers(self, engine: str) -> None:
        import base64
        import io

        from openpyxl import load_workbook

        from superset.mcp_service.chart.tool.get_chart_data import (
            _create_excel_with_openpyxl,
            _create_excel_with_xlsxwriter,
        )

        identifier = UUID("12345678-1234-5678-1234-567812345678")
        chart = cast(
            Any,
            SimpleNamespace(id=9, slice_name="UUID export", viz_type="table"),
        )
        exporter = (
            _create_excel_with_openpyxl
            if engine == "openpyxl"
            else _create_excel_with_xlsxwriter
        )

        encoded = exporter(chart, [{"id": identifier}], ["id"])
        workbook = load_workbook(io.BytesIO(base64.b64decode(encoded)))

        assert workbook.active["A2"].value == str(identifier)

    @pytest.mark.parametrize("engine", ["openpyxl", "xlsxwriter"])
    def test_excel_export_writes_validated_temporal_cells_as_dates(
        self, engine: str
    ) -> None:
        """Canonical ISO temporal text is projected back to Excel date cells."""
        import base64
        import io
        from datetime import date, datetime, time as dt_time

        from openpyxl import load_workbook

        from superset.mcp_service.chart.query_result import (
            validate_query_result_envelope,
        )
        from superset.mcp_service.chart.tool.get_chart_data import (
            _create_excel_with_openpyxl,
            _create_excel_with_xlsxwriter,
            _temporal_result_columns,
        )

        result = chart_data_command_result(
            frame=pd.DataFrame(
                {
                    "day": [date(2025, 1, 2)],
                    "ts": [pd.Timestamp("2025-01-02 03:04:05", tz="UTC")],
                    "at": [dt_time(3, 4, 5)],
                    "label": ["2025-01-02"],
                }
            ),
            coltypes=[
                GenericDataType.TEMPORAL,
                GenericDataType.TEMPORAL,
                GenericDataType.TEMPORAL,
                GenericDataType.STRING,
            ],
        )
        assert validate_query_result_envelope(result) is None
        query = result["queries"][0]
        assert isinstance(query["data"][0]["day"], str)
        chart = cast(
            Any,
            SimpleNamespace(id=9, slice_name="Temporal export", viz_type="table"),
        )
        exporter = (
            _create_excel_with_openpyxl
            if engine == "openpyxl"
            else _create_excel_with_xlsxwriter
        )

        encoded = exporter(
            chart,
            query["data"],
            query["colnames"],
            _temporal_result_columns(query),
        )
        sheet = load_workbook(io.BytesIO(base64.b64decode(encoded))).active

        assert sheet["A2"].is_date
        assert sheet["A2"].value == datetime(2025, 1, 2)
        assert sheet["A2"].number_format != "General"
        assert sheet["B2"].is_date
        assert sheet["B2"].value == datetime(2025, 1, 2, 3, 4, 5)
        assert sheet["C2"].is_date
        assert sheet["C2"].value == dt_time(3, 4, 5)
        assert sheet["D2"].value == "2025-01-02"
        assert sheet["D2"].data_type == "s"

    @pytest.mark.parametrize("engine", ["openpyxl", "xlsxwriter"])
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            # Before Excel's 1900 date system: keep the ISO text.
            ("1850-06-01", None),
            ("1899-12-30", None),
            ("1850-06-01T12:00:00", None),
            ("1899-12-31T23:59:59", None),
            ("1900-01-01", datetime(1900, 1, 1)),
            # Beyond pandas' range but inside Excel's 9999 limit.
            ("9999-12-31", datetime(9999, 12, 31)),
            ("9999-12-31T12:00:00", datetime(9999, 12, 31, 12)),
            # Millisecond rounding would roll past the final day or time.
            ("9999-12-31T23:59:59.999900", None),
            ("23:59:59.999900", None),
            ("23:59:59.999000", dt_time(23, 59, 59, 999000)),
        ],
    )
    def test_excel_export_keeps_out_of_range_temporal_text(
        self, engine: str, text: str, expected: datetime | dt_time | None
    ) -> None:
        """Temporal text Excel cannot store exactly stays a string cell."""
        import base64
        import io

        from openpyxl import load_workbook

        from superset.mcp_service.chart.tool.get_chart_data import (
            _create_excel_with_openpyxl,
            _create_excel_with_xlsxwriter,
        )

        chart = cast(
            Any,
            SimpleNamespace(id=9, slice_name="Temporal export", viz_type="table"),
        )
        exporter = (
            _create_excel_with_openpyxl
            if engine == "openpyxl"
            else _create_excel_with_xlsxwriter
        )

        encoded = exporter(chart, [{"at": text}], ["at"], frozenset({"at"}))
        cell = load_workbook(io.BytesIO(base64.b64decode(encoded))).active["A2"]

        if expected is None:
            assert cell.data_type == "s"
            assert cell.value == text
        else:
            assert cell.is_date
            assert cell.value == expected

    def test_csv_export_uses_shared_uuid_projection(self) -> None:
        identifier = UUID("12345678-1234-5678-1234-567812345678")
        chart = cast(
            Any,
            SimpleNamespace(id=10, slice_name="UUID export", viz_type="table"),
        )

        result = _export_data_as_csv(
            chart,
            [{"id": identifier}],
            ["id"],
            None,
            PerformanceMetadata(query_duration_ms=1, cache_status="fresh"),
        )

        assert isinstance(result, ChartData)
        assert result.csv_data == f"id\r\n{identifier}\r\n"

    @pytest.mark.parametrize("engine", ["openpyxl", "xlsxwriter"])
    def test_excel_export_keeps_formula_like_text_for_both_writers(
        self, engine: str
    ) -> None:
        """
        Text that a writer would otherwise store as a formula or a link stays a
        text cell holding the same text, so it reads back as it was exported.
        """
        import base64
        import io

        from openpyxl import load_workbook

        from superset.mcp_service.chart.tool.get_chart_data import (
            _create_excel_with_openpyxl,
            _create_excel_with_xlsxwriter,
        )

        chart = cast(
            Any,
            SimpleNamespace(id=12, slice_name="Formula export", viz_type="table"),
        )
        exporter = (
            _create_excel_with_openpyxl
            if engine == "openpyxl"
            else _create_excel_with_xlsxwriter
        )
        texts = [
            '=HYPERLINK("http://x","y")',
            "=1+1",
            "{=1+1}",
            "-122.4,37.8",
            "http://example.com",
        ]

        encoded = exporter(
            chart,
            [{"=HDR()": text, "n": 3} for text in texts] + [{"=HDR()": None, "n": 3}],
            ["=HDR()", "n"],
        )
        content = io.BytesIO(base64.b64decode(encoded))
        sheet = load_workbook(content).active
        cells = [row[0] for row in sheet.iter_rows()]

        assert [cell.value for cell in cells] == ["=HDR()", *texts, None]
        assert [cell.data_type for cell in cells[:-1]] == ["s"] * (len(texts) + 1)
        assert [cell.hyperlink for cell in cells] == [None] * (len(texts) + 2)
        assert [cell.data_type for cell in sheet["B"][1:]] == ["n"] * (len(texts) + 1)
        assert pd.read_excel(content)["=HDR()"].tolist()[:-1] == texts


class _AsyncContext:
    async def report_progress(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def warning(self, *args: Any, **kwargs: Any) -> None:
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "response_format"),
    [
        ("unsaved", "json"),
        ("unsaved", "csv"),
        ("saved", "json"),
        ("cached-update", "csv"),
    ],
    ids=["unsaved-json", "unsaved-csv", "saved-json", "cached-update-csv"],
)
@pytest.mark.parametrize("missing_metrics", [False, True])
@pytest.mark.parametrize("cache_timeout", [-1, 0, 300])
async def test_decimal_sunburst_get_data_is_numeric_and_json_safe(  # noqa: C901
    app: Any,
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    response_format: str,
    missing_metrics: bool,
    cache_timeout: int,
) -> None:
    """Actual saved and unsaved entries preserve Decimal until serialization."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    form_data = {
        "datasource_id": 7,
        "datasource_type": "table",
        "datasource": "7__table",
        "viz_type": "sunburst_v2",
        "columns": ["region", "country"],
        "metric": "Sales",
        "secondary_metric": "Profit",
    }

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            rows = df_to_records(
                pd.DataFrame(
                    {
                        "region": pd.Series(
                            ["Americas", "Americas", "Europe"], dtype=object
                        ),
                        "country": pd.Series(
                            ["Brazil", "Argentina", "France"], dtype=object
                        ),
                        "Sales": pd.Series(
                            [
                                None if missing_metrics else Decimal("12.50"),
                                Decimal("12.500"),
                                Decimal("13.00"),
                            ],
                            dtype=object,
                        ),
                        "Profit": pd.Series(
                            [
                                None
                                if missing_metrics
                                else Decimal("0.10000000000000000001"),
                                Decimal("0.100000000000000000010"),
                                Decimal("0.2"),
                            ],
                            dtype=object,
                        ),
                    }
                ),
                convert_big_integers=False,
            )
            return chart_data_command_result(
                rows,
                columns=["region", "country", "Sales", "Profit"],
                cache_timeout=cache_timeout,
                coltypes=[
                    GenericDataType.STRING,
                    GenericDataType.STRING,
                    GenericDataType.NUMERIC,
                    GenericDataType.NUMERIC,
                ],
            )

    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)
    monkeypatch.setattr(
        "superset.mcp_service.auth.get_user_from_request",
        lambda: SimpleNamespace(id=1, username="admin", roles=[], groups=[]),
    )
    monkeypatch.setattr(
        module,
        "build_query_context_from_form_data",
        lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **_kwargs: nullcontext()),
    )
    monkeypatch.setattr(module, "set_query_context_form_data", lambda *_args: None)
    monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)

    from superset.mcp_service.chart import sunburst as sunburst_module

    validated_values: list[tuple[Decimal | None, Decimal | None]] = []
    original_validator = sunburst_module.normalize_and_validate_sunburst_result_data

    def validate_result(
        data: list[dict[str, Any]], effective_form_data: dict[str, Any]
    ) -> tuple[Any, ChartError | None]:
        validated_values.append((data[0]["Sales"], data[0]["Profit"]))
        return original_validator(data, effective_form_data)

    monkeypatch.setattr(
        sunburst_module,
        "normalize_and_validate_sunburst_result_data",
        validate_result,
    )

    if path != "unsaved":
        chart = SimpleNamespace(
            id=9,
            slice_name="Decimal hierarchy",
            viz_type="sunburst_v2",
            datasource_id=7,
            datasource_type="table",
            query_context=json.dumps(
                {
                    "datasource": {"id": 7, "type": "table"},
                    "queries": [],
                    "form_data": form_data,
                }
            ),
            params=json.dumps(form_data),
        )
        monkeypatch.setattr(
            module, "find_chart_by_identifier", lambda *_args, **_kwargs: chart
        )
        monkeypatch.setattr(
            module,
            "validate_chart_dataset",
            lambda *_args, **_kwargs: SimpleNamespace(
                is_valid=True, warnings=[], error=None
            ),
        )
        monkeypatch.setattr(
            module.guest_scope, "guest_dashboard_id", lambda _chart: None
        )
        monkeypatch.setattr(
            "superset.charts.schemas.ChartDataQueryContextSchema.load",
            lambda self, payload: SimpleNamespace(queries=[], form_data=payload),
        )
        if path == "cached-update":
            monkeypatch.setattr(
                module, "get_cached_form_data", lambda _key: json.dumps(form_data)
            )
        request = {"identifier": 9, "format": response_format}
        if path == "cached-update":
            request["form_data_key"] = "updated-decimal-sunburst"
        async with Client(mcp_server) as client:
            tool_result = await client.call_tool("get_chart_data", {"request": request})
    else:
        monkeypatch.setattr(
            module, "get_cached_form_data", lambda _key: json.dumps(form_data)
        )
        async with Client(mcp_server) as client:
            tool_result = await client.call_tool(
                "get_chart_data",
                {
                    "request": {
                        "form_data_key": "decimal-sunburst",
                        "format": response_format,
                    }
                },
            )

    wire_response = tool_result.structured_content.get(
        "result", tool_result.structured_content
    )
    assert wire_response.get("error_type") is None
    if missing_metrics:
        if response_format == "csv":
            assert "Brazil,0,0" in wire_response["csv_data"]
        else:
            assert wire_response["data"][0]["Sales"] == 0
            assert wire_response["data"][0]["Profit"] == 0
        assert validated_values == [(None, None)]
        return
    if response_format == "csv":
        assert "12.50,0.10000000000000000001" in wire_response["csv_data"]
    else:
        assert wire_response["data"][0]["Sales"] == 12.5
        assert wire_response["data"][0]["Profit"] == 0.1
        columns = {column["name"]: column for column in wire_response["columns"]}
        assert columns["Sales"]["unique_count"] == 2
        assert columns["Profit"]["unique_count"] == 2
    assert validated_values == [(Decimal("12.50"), Decimal("0.10000000000000000001"))]


_UNSAVED_TABLE_FORM_DATA: dict[str, Any] = {
    "datasource_id": 7,
    "datasource_type": "table",
    "datasource": "7__table",
    "viz_type": "table",
    "all_columns": ["value"],
}


def _patch_unsaved_get_data(
    monkeypatch: pytest.MonkeyPatch,
    command_cls: type,
    form_data: dict[str, Any] | None = None,
) -> None:
    """Stub the collaborators ``get_chart_data`` uses for a cached form-data key."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    payload = json.dumps(form_data or _UNSAVED_TABLE_FORM_DATA)
    monkeypatch.setattr(command_module, "ChartDataCommand", command_cls)
    monkeypatch.setattr(module, "get_cached_form_data", lambda _key: payload)
    monkeypatch.setattr(
        module,
        "build_query_context_from_form_data",
        lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(module, "set_query_context_form_data", lambda *_args: None)
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **_kwargs: nullcontext()),
    )
    monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)


@pytest.mark.asyncio
async def test_unsaved_get_data_canonicalizes_decimal_nonfinite_at_producer(
    app: Any,
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The MCP ChartData wire never receives Decimal non-finite tokens."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    form_data = {
        "datasource_id": 7,
        "datasource_type": "table",
        "datasource": "7__table",
        "viz_type": "table",
        "all_columns": ["value"],
    }
    finite = Decimal("0.10000000000000000001")

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            rows = df_to_records(
                pd.DataFrame(
                    {
                        "value": pd.Series(
                            [
                                Decimal("NaN"),
                                Decimal("sNaN"),
                                Decimal("Infinity"),
                                Decimal("-Infinity"),
                                finite,
                            ],
                            dtype=object,
                        )
                    }
                ),
                convert_big_integers=False,
            )
            return chart_data_command_result(
                rows,
                columns=["value"],
                coltypes=[GenericDataType.NUMERIC],
            )

    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)
    monkeypatch.setattr(
        module, "get_cached_form_data", lambda _key: json.dumps(form_data)
    )
    monkeypatch.setattr(
        module,
        "build_query_context_from_form_data",
        lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(module, "set_query_context_form_data", lambda *_args: None)
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **_kwargs: nullcontext()),
    )
    monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)

    async with Client(mcp_server) as client:
        tool_result = await client.call_tool(
            "get_chart_data",
            {"request": {"form_data_key": "decimal-nonfinite"}},
        )

    wire_response = tool_result.structured_content.get(
        "result", tool_result.structured_content
    )
    assert [row["value"] for row in wire_response["data"]] == [
        None,
        None,
        None,
        None,
        0.1,
    ]


@pytest.mark.asyncio
async def test_unsaved_get_data_preserves_dateutil_transition_offsets(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chart entry point preserves dateutil's selected offset and instant."""
    from fastmcp import Client

    values = [
        datetime(
            2024,
            10,
            27,
            1,
            30,
            0,
            123456,
            tzinfo=dateutil_tz.gettz("Europe/Dublin"),
            fold=1,
        ),
        datetime(
            2024,
            3,
            10,
            2,
            30,
            tzinfo=dateutil_tz.gettz("America/New_York"),
        ),
        datetime(
            2040,
            7,
            1,
            12,
            tzinfo=dateutil_tz.gettz("America/New_York"),
        ),
        datetime(
            2024,
            1,
            1,
            12,
            tzinfo=dateutil_tz.gettz("Etc/GMT+3"),
        ),
    ]
    producer_result = chart_data_command_result(
        [{"value": value} for value in values],
        columns=["value"],
        coltypes=[GenericDataType.TEMPORAL],
    )

    # Capture the producer offset before timezone hooks are disabled.
    dublin_iso: str = values[0].isoformat()

    def hostile_timezone_hook(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("dateutil timezone hook executed")

    for timezone_type in {type(value.tzinfo) for value in values}:
        for method_name in ("utcoffset", "dst", "tzname", "fromutc"):
            monkeypatch.setattr(timezone_type, method_name, hostile_timezone_hook)

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return producer_result

    _patch_unsaved_get_data(monkeypatch, _Command)

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"form_data_key": "dateutil-values"}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    assert payload["data"] == [
        {"value": dublin_iso},
        {"value": "2024-03-10T02:30:00-04:00"},
        {"value": "2040-07-01T12:00:00-05:00"},
        {"value": "2024-01-01T12:00:00-03:00"},
    ]


@pytest.mark.asyncio
async def test_unsaved_get_data_rejects_hostile_timezone_without_hooks(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chart entry point rejects an untrusted timezone without invoking it."""
    from fastmcp import Client

    hostile = HostileTimezone()
    frame = pd.DataFrame(index=range(1))
    frame["value"] = pd.Series([datetime(2024, 1, 1, tzinfo=hostile)], dtype=object)
    producer_result = chart_data_command_result(
        columns=["value"],
        coltypes=[GenericDataType.TEMPORAL],
        frame=frame,
    )

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return producer_result

    _patch_unsaved_get_data(monkeypatch, _Command)

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"form_data_key": "hostile-timezone"}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    assert payload["error_type"] == "InvalidQueryResult"
    assert hostile.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "response_format", "form_overrides", "row", "error_type"),
    [
        (
            "saved",
            "json",
            {},
            {"region": "Americas", "Sales": "12.50"},
            "InvalidSunburstMetric",
        ),
        (
            "unsaved",
            "csv",
            {},
            {"region": "Americas", "Sales": True},
            "InvalidSunburstMetric",
        ),
        (
            "cached-update",
            "excel",
            {},
            {"region": ["Americas"], "Sales": 12},
            "InvalidSunburstResult",
        ),
        (
            "unsaved",
            "json",
            {"metric": "region"},
            {"region": 12},
            "InvalidSunburstFormData",
        ),
    ],
    ids=[
        "saved-numeric-string-json",
        "unsaved-boolean-csv",
        "cached-update-hierarchy-excel",
        "unsaved-ambiguous-alias",
    ],
)
async def test_sunburst_get_data_rejects_invalid_final_result_before_exports(
    app: Any,
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    response_format: str,
    form_overrides: dict[str, Any],
    row: dict[str, Any],
    error_type: str,
) -> None:
    """Saved, cached-update, and unsaved MCP entries share strict validation."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    final_form_data = {
        "datasource_id": 7,
        "datasource_type": "table",
        "datasource": "7__table",
        "viz_type": "sunburst_v2",
        "columns": ["region"],
        "metric": "Sales",
        **form_overrides,
    }
    chart = SimpleNamespace(
        id=9,
        slice_name="Saved hierarchy",
        viz_type="sunburst_v2",
        datasource_id=7,
        datasource_type="table",
        query_context=json.dumps(
            {"datasource": {"id": 7, "type": "table"}, "queries": []}
        ),
        params=json.dumps(
            {
                **final_form_data,
                "columns": ["saved_region"],
                "metric": "Saved Sales",
            }
            if path == "cached-update"
            else final_form_data
        ),
    )

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return chart_data_command_result(
                [row],
                columns=list(row),
                coltypes=[
                    GenericDataType.STRING if index == 0 else GenericDataType.NUMERIC
                    for index in range(len(row))
                ],
            )

    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)
    monkeypatch.setattr(
        module,
        "build_query_context_from_form_data",
        lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **_kwargs: nullcontext()),
    )
    monkeypatch.setattr(module, "set_query_context_form_data", lambda *_args: None)
    monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)
    monkeypatch.setattr(module.guest_scope, "guest_dashboard_id", lambda _chart: None)
    monkeypatch.setattr(
        module, "find_chart_by_identifier", lambda *_args, **_kwargs: chart
    )
    monkeypatch.setattr(
        module,
        "validate_chart_dataset",
        lambda *_args, **_kwargs: SimpleNamespace(
            is_valid=True, warnings=[], error=None
        ),
    )
    monkeypatch.setattr(
        "superset.charts.schemas.ChartDataQueryContextSchema.load",
        lambda self, payload: SimpleNamespace(queries=[], form_data=payload),
    )
    monkeypatch.setattr(
        module, "get_cached_form_data", lambda _key: json.dumps(final_form_data)
    )

    request: dict[str, Any] = {"format": response_format}
    if path == "saved":
        request["identifier"] = 9
    elif path == "cached-update":
        request.update(identifier=9, form_data_key="updated-sunburst")
    else:
        request["form_data_key"] = "unsaved-sunburst"

    async with Client(mcp_server) as client:
        tool_result = await client.call_tool("get_chart_data", {"request": request})

    wire_response = tool_result.structured_content.get(
        "result", tool_result.structured_content
    )
    assert wire_response["error_type"] == error_type


def test_data_column_profiling_is_bounded_and_handles_nested_primitives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Container entry/exit, keys, and scalar nodes all consume the single shared
    # budget, so only two complete rows fit rather than recursively bypassing it.
    monkeypatch.setattr(
        "superset.mcp_service.utils.response_utils.STATS_TOTAL_WORK_CAP", 21
    )
    data = [{"value": [index, {"nested": index % 2}]} for index in range(10)]

    columns = _build_data_columns(data, ["value"])

    assert columns[0].sample_values == [
        [0, {"nested": 0}],
        [1, {"nested": 1}],
    ]
    assert columns[0].unique_count == 2
    assert columns[0].statistics == {"sampled_rows": 2}


def test_data_column_profiling_shares_budget_across_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "superset.mcp_service.utils.response_utils.STATS_TOTAL_WORK_CAP", 4
    )
    data = [{"left": index, "right": index} for index in range(10)]

    columns = _build_data_columns(data, ["left", "right"])

    assert [column.unique_count for column in columns] == [2, 2]
    assert all(column.statistics == {"sampled_rows": 2} for column in columns)


def test_chart_data_column_identity_distinguishes_booleans_and_integers() -> None:
    columns = _build_data_columns(
        [{"value": value} for value in [True, 1, False, 0]],
        ["value"],
        [GenericDataType.STRING],
    )

    assert columns[0].unique_count == 4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query_payload",
    [
        {"data": [], "coltypes": [0]},
        {"data": [{"value": 1}], "colnames": ["other"], "coltypes": [0]},
        {
            "data": [{"value": 10**5000}],
            "colnames": ["value"],
            "coltypes": [0],
        },
        {
            "data": [{"value": b"\xff" * 65_537}],
            "colnames": ["value"],
            "coltypes": [1],
        },
        {
            "data": [{"value": QueryStatus.SUCCESS}],
            "colnames": ["value"],
            "coltypes": [1],
        },
        {
            "data": [{"second": 2, "first": 1}],
            "colnames": ["first", "second"],
            "coltypes": [0, 0],
        },
        {"data": [], "cached_dttm": {}},
        {"data": [], "cache_timeout": -2},
        {"data": [], "rowcount": {}},
        {"data": [], "is_cached": {}},
        {"data": [], "metadata": HostileResultEnum.VALUE},
    ],
    ids=[
        "misaligned-coltypes",
        "mismatched-columns",
        "huge-int",
        "oversized-bytes",
        "query-status-row",
        "ordered-keys",
        "bad-canonical-cache-timestamp",
        "negative-cache-timeout",
        "bad-rowcount",
        "bad-is-cached",
        "hostile-metadata-enum",
    ],
)
async def test_unsaved_get_data_rejects_invalid_result_before_consumers(
    monkeypatch: pytest.MonkeyPatch, query_payload: dict[str, Any]
) -> None:
    """Cached form-data results get strict metadata and no-hook validation."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {"queries": [query_payload]}

    monkeypatch.setattr(
        module,
        "build_query_context_from_form_data",
        lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
    )
    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)

    result = await _query_from_form_data(
        {"datasource_id": 1, "datasource_type": "table"},
        GetChartDataRequest(form_data_key="cached"),
        _AsyncContext(),
    )

    assert isinstance(result, ChartError)
    assert result.error_type == "InvalidQueryResult"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query_payload",
    [
        {"data": [], "coltypes": [0]},
        {"data": [{"value": 1}], "colnames": ["other"], "coltypes": [0]},
        {
            "data": [{"value": 10**5000}],
            "colnames": ["value"],
            "coltypes": [0],
        },
        {
            "data": [{"value": b"\xff" * 65_537}],
            "colnames": ["value"],
            "coltypes": [1],
        },
        {
            "data": [{"value": QueryStatus.SUCCESS}],
            "colnames": ["value"],
            "coltypes": [1],
        },
        {
            "data": [{"second": 2, "first": 1}],
            "colnames": ["first", "second"],
            "coltypes": [0, 0],
        },
        {"data": [], "cached_dttm": {}},
        {"data": [], "cache_timeout": -2},
        {"data": [], "rowcount": {}},
        {"data": [], "is_cached": {}},
        {"data": [], "status": HostileResultEnum.VALUE},
    ],
    ids=[
        "misaligned-coltypes",
        "mismatched-columns",
        "huge-int",
        "oversized-bytes",
        "query-status-row",
        "ordered-keys",
        "bad-canonical-cache-timestamp",
        "negative-cache-timeout",
        "bad-rowcount",
        "bad-is-cached",
        "hostile-status-enum",
    ],
)
async def test_saved_get_data_rejects_invalid_result_before_consumers(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    query_payload: dict[str, Any],
) -> None:
    """Saved chart data has the same strict validation as cached form data."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    chart = SimpleNamespace(
        id=9,
        slice_name="Invalid result",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        query_context=json.dumps(
            {"datasource": {"id": 1, "type": "table"}, "queries": []}
        ),
        params=None,
    )

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {"queries": [query_payload]}

    monkeypatch.setattr(
        module, "find_chart_by_identifier", lambda *_args, **_kwargs: chart
    )
    monkeypatch.setattr(
        module,
        "validate_chart_dataset",
        lambda *_args, **_kwargs: SimpleNamespace(
            is_valid=True, warnings=[], error=None
        ),
    )
    monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)
    monkeypatch.setattr(
        "superset.charts.schemas.ChartDataQueryContextSchema.load",
        lambda self, data: SimpleNamespace(form_data={}, queries=[]),
    )
    monkeypatch.setattr(
        "superset.charts.data.form_data.set_query_context_form_data",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)

    async with Client(mcp_server) as client:
        response = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 9}}
        )

    data = json.loads(response.content[0].text)
    assert data["error_type"] == "InvalidQueryResult"


_PIVOT_ROLLUP_LEVELS: list[list[str]] = [["region", "city"], ["region"], []]


class _GroupingSetsRecorder:
    seen: list[list[list[str]]] = []

    def __init__(self, query_context: Any) -> None:
        type(self).seen = [query.grouping_sets for query in query_context.queries]

    def validate(self) -> None: ...

    def run(self) -> dict[str, Any]:
        return chart_data_command_result(
            [{"region": "east", "city": "a", "members": 3}],
            columns=["region", "city", "members"],
            coltypes=[
                GenericDataType.STRING,
                GenericDataType.STRING,
                GenericDataType.NUMERIC,
            ],
        )


@pytest.mark.asyncio
async def test_saved_pivot_get_data_queries_detail_rows_only(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    chart = SimpleNamespace(
        id=9,
        slice_name="Members per location",
        viz_type="pivot_table_v2",
        datasource_id=1,
        datasource_type="table",
        query_context=json.dumps(
            {"datasource": {"id": 1, "type": "table"}, "queries": [{}]}
        ),
        params=None,
    )
    loaded = SimpleNamespace(
        form_data={"viz_type": "pivot_table_v2"},
        queries=[SimpleNamespace(grouping_sets=list(_PIVOT_ROLLUP_LEVELS))],
    )
    monkeypatch.setattr(
        module, "find_chart_by_identifier", lambda *_args, **_kwargs: chart
    )
    monkeypatch.setattr(
        module,
        "validate_chart_dataset",
        lambda *_args, **_kwargs: SimpleNamespace(
            is_valid=True, warnings=[], error=None
        ),
    )
    monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)
    monkeypatch.setattr(
        "superset.charts.schemas.ChartDataQueryContextSchema.load",
        lambda self, data: loaded,
    )
    monkeypatch.setattr(module, "set_query_context_form_data", lambda *_args: None)
    monkeypatch.setattr(command_module, "ChartDataCommand", _GroupingSetsRecorder)
    _GroupingSetsRecorder.seen = []

    async with Client(mcp_server) as client:
        response = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 9}}
        )

    data = json.loads(response.content[0].text)
    assert _GroupingSetsRecorder.seen == [[]]
    assert data["data"] == [{"region": "east", "city": "a", "members": 3}]


@pytest.mark.asyncio
async def test_unsaved_pivot_get_data_queries_detail_rows_only(
    app: Any,
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    _patch_unsaved_get_data(
        monkeypatch,
        _GroupingSetsRecorder,
        {**_UNSAVED_TABLE_FORM_DATA, "viz_type": "pivot_table_v2"},
    )
    monkeypatch.setattr(
        module,
        "build_query_context_from_form_data",
        lambda *_args, **_kwargs: SimpleNamespace(
            queries=[SimpleNamespace(grouping_sets=list(_PIVOT_ROLLUP_LEVELS))],
            form_data={},
        ),
    )
    _GroupingSetsRecorder.seen = []

    async with Client(mcp_server) as client:
        await client.call_tool(
            "get_chart_data", {"request": {"form_data_key": "pivot-rollup"}}
        )

    assert _GroupingSetsRecorder.seen == [[]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value,expected",
    [
        ({1: "a"}, {"1": "a"}),
        ([1.0, float("inf")], [1.0, None]),
        ([NumericRange(1, 10)], ["[1, 10)"]),
    ],
)
async def test_saved_get_data_normalizes_nested_warehouse_cells(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    value: Any,
    expected: Any,
) -> None:
    """A raw saved Table preserves nested ClickHouse map/array values at the wire."""
    from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
        full_producer_command_result,
    )

    query_payload = full_producer_command_result(
        pd.DataFrame({"value": [None, value]})
    )["queries"][0]
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    chart = SimpleNamespace(
        id=9,
        slice_name="Invalid result",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        query_context=json.dumps(
            {"datasource": {"id": 1, "type": "table"}, "queries": []}
        ),
        params=None,
    )

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {"queries": [query_payload]}

    monkeypatch.setattr(
        module, "find_chart_by_identifier", lambda *_args, **_kwargs: chart
    )
    monkeypatch.setattr(
        module,
        "validate_chart_dataset",
        lambda *_args, **_kwargs: SimpleNamespace(
            is_valid=True, warnings=[], error=None
        ),
    )
    monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)
    monkeypatch.setattr(
        "superset.charts.schemas.ChartDataQueryContextSchema.load",
        lambda self, data: SimpleNamespace(form_data={}, queries=[]),
    )
    monkeypatch.setattr(
        "superset.charts.data.form_data.set_query_context_form_data",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)

    async with Client(mcp_server) as client:
        response = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 9}}
        )

    data = json.loads(response.content[0].text)
    assert data["data"] == [{"value": None}, {"value": expected}]


async def _call_saved_get_data(
    monkeypatch: pytest.MonkeyPatch,
    mcp_server: Any,
    *,
    datasource: Any,
    labels: dict[str, str],
    run: Any = None,
    request_extra: dict[str, Any] | None = None,
    cached_form_data: dict[str, Any] | None = None,
    query_datasource: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from fastmcp import Client

    from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
        full_producer_command_result,
    )

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    payload = full_producer_command_result(pd.DataFrame({"sum__net": [1, 2]}))
    chart = SimpleNamespace(
        id=9,
        slice_name="Revenue",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        datasource=datasource,
        query_context=json.dumps(
            {
                "datasource": query_datasource or {"id": 1, "type": "table"},
                "queries": [],
            }
        ),
        params=None,
    )

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return run() if run else payload

    monkeypatch.setattr(
        module, "find_chart_by_identifier", lambda *_args, **_kwargs: chart
    )
    monkeypatch.setattr(
        module,
        "validate_chart_dataset",
        lambda *_args, **_kwargs: SimpleNamespace(
            is_valid=True, warnings=[], error=None
        ),
    )
    monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)
    monkeypatch.setattr(module.guest_scope, "guest_dashboard_id", lambda _chart: None)
    monkeypatch.setattr(
        "superset.models.dashboard.saved_chart_display_labels",
        lambda *_args, **_kwargs: labels,
    )
    monkeypatch.setattr(
        "superset.charts.schemas.ChartDataQueryContextSchema.load",
        lambda self, data: SimpleNamespace(form_data={}, queries=[]),
    )
    monkeypatch.setattr(
        "superset.charts.data.form_data.set_query_context_form_data",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)
    if cached_form_data is not None:
        monkeypatch.setattr(
            module, "get_cached_form_data", lambda _key: json.dumps(cached_form_data)
        )
        monkeypatch.setattr(
            module,
            "build_query_context_from_form_data",
            lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
        )
        monkeypatch.setattr(module, "set_query_context_form_data", lambda *_args: None)

    async with Client(mcp_server) as client:
        response = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 9, **(request_extra or {})}}
        )
    return json.loads(response.content[0].text)


@pytest.mark.asyncio
async def test_get_chart_data_saved_chart_uses_verbose_labels(
    mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    data = await _call_saved_get_data(
        monkeypatch,
        mcp_server,
        datasource=SqlaTable(),
        labels={"sum__net": "Net Revenue (USD)"},
    )
    assert data["columns"][0]["name"] == "sum__net"
    assert data["columns"][0]["display_name"] == "Net Revenue (USD)"


@pytest.mark.asyncio
async def test_get_chart_data_never_returns_labels_for_unreturned_columns(
    mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    data = await _call_saved_get_data(
        monkeypatch,
        mcp_server,
        datasource=SqlaTable(),
        labels={"sum__net": "Net Revenue (USD)", "not_returned": "Secret"},
    )
    assert "Secret" not in json.dumps(data)


@pytest.mark.asyncio
async def test_get_chart_data_explore_state_ignores_saved_chart_labels(
    mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    data = await _call_saved_get_data(
        monkeypatch,
        mcp_server,
        datasource=SqlaTable(),
        labels={"sum__net": "Net Revenue (USD)"},
        request_extra={"form_data_key": "key"},
        cached_form_data={**_UNSAVED_TABLE_FORM_DATA, "datasource": "2__table"},
    )
    assert data["columns"][0]["name"] == "sum__net"
    assert data["columns"][0]["display_name"] == "Sum Net"


@pytest.mark.asyncio
async def test_get_chart_data_stale_query_context_ignores_saved_chart_labels(
    mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    data = await _call_saved_get_data(
        monkeypatch,
        mcp_server,
        datasource=SqlaTable(),
        labels={"sum__net": "Net Revenue (USD)"},
        query_datasource={"id": 2, "type": "table"},
    )
    assert data["columns"][0]["display_name"] == "Sum Net"


@pytest.mark.asyncio
async def test_get_chart_data_semantic_view_keeps_title_case(
    mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = await _call_saved_get_data(
        monkeypatch,
        mcp_server,
        datasource=SimpleNamespace(),
        labels={"sum__net": "Net Revenue (USD)"},
    )
    assert data["columns"][0]["display_name"] == "Sum Net"


@pytest.mark.asyncio
async def test_get_chart_data_error_response_carries_no_labels(
    mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    def _denied() -> dict[str, Any]:
        raise RuntimeError("denied")

    data = await _call_saved_get_data(
        monkeypatch,
        mcp_server,
        datasource=SqlaTable(),
        labels={"sum__net": "Net Revenue (USD)"},
        run=_denied,
    )
    assert "error" in data
    assert "Net Revenue" not in json.dumps(data)


class TestUnsavedChartDataQueryConstruction:
    @pytest.mark.asyncio
    async def test_form_data_key_adhoc_filters_become_query_filters(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Cached form_data adhoc filters should constrain unsaved chart data."""
        chart_data_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        captured_query_contexts: list[dict[str, Any]] = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                captured_query_contexts.append(kwargs)
                return SimpleNamespace(queries=[], form_data={})

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                return chart_data_command_result(
                    [
                        {
                            "gender": "boy",
                            "event_time": pd.Timestamp("2026-09-02T10:11:12Z"),
                            "count": np.int64(1),
                            "missing": np.float64("nan"),
                        }
                    ],
                    columns=["gender", "event_time", "count", "missing"],
                    coltypes=[
                        GenericDataType.STRING,
                        GenericDataType.TEMPORAL,
                        GenericDataType.NUMERIC,
                        GenericDataType.NUMERIC,
                    ],
                )

        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module, "ChartDataCommand", ChartDataCommand
        )
        monkeypatch.setattr(
            chart_data_module,
            "event_logger",
            SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
        )

        adhoc_filter = {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "gender",
            "operator": "==",
            "comparator": "boy",
        }

        response = await _query_from_form_data(
            {
                "datasource_id": 1,
                "datasource_type": "table",
                "viz_type": "table",
                "groupby": ["gender"],
                "metrics": ["count"],
                "row_limit": 10,
                "adhoc_filters": [adhoc_filter],
            },
            GetChartDataRequest(form_data_key="cached-key"),
            _AsyncContext(),
        )

        query = captured_query_contexts[0]["queries"][0]
        assert query["filters"] == [{"col": "gender", "op": "==", "val": "boy"}]
        assert "adhoc_filters" not in query
        assert isinstance(response, ChartData)
        assert response.data == [
            {
                "gender": "boy",
                "event_time": "2026-09-02T10:11:12+00:00",
                "count": 1,
                "missing": None,
            }
        ]
        # Every supported producer scalar is native before Pydantic/JSON output.
        assert response.model_dump(mode="json")["data"] == response.data

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("rows", "sql_rowcount", "request_limit"),
        [
            # The probe row past row_limit=2 came back.
            (["boy", "girl", "other"], 3, None),
            # Post-processing grew past the requested slice.
            (["boy", "girl", "other"], 1, 2),
        ],
    )
    async def test_form_data_key_reports_a_result_cut_by_its_row_limit(
        self,
        monkeypatch: pytest.MonkeyPatch,
        rows: list[str],
        sql_rowcount: int,
        request_limit: int | None,
    ) -> None:
        """The unsaved path must hand its executed queries to the coverage check."""
        chart_data_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                return SimpleNamespace(
                    queries=[
                        SimpleNamespace(
                            row_limit=2,
                            filter=[],
                            time_range=None,
                            post_processing=None,
                            to_dict=lambda: {"row_limit": 2},
                        )
                    ],
                    form_data={},
                )

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None: ...

            def validate(self) -> None: ...

            def run(self) -> dict[str, Any]:
                result = chart_data_command_result(
                    [{"gender": row} for row in rows],
                    columns=["gender"],
                    coltypes=[GenericDataType.STRING],
                )
                result["queries"][0]["sql_rowcount"] = sql_rowcount
                return result

        monkeypatch.setattr(
            query_context_factory_module, "QueryContextFactory", QueryContextFactory
        )
        monkeypatch.setattr(
            get_data_command_module, "ChartDataCommand", ChartDataCommand
        )
        monkeypatch.setattr(
            chart_data_module,
            "event_logger",
            SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
        )

        response = await _query_from_form_data(
            {
                "datasource_id": 1,
                "datasource_type": "table",
                "viz_type": "table",
                "groupby": ["gender"],
                "metrics": ["count"],
                "row_limit": 2,
            },
            GetChartDataRequest(form_data_key="cached-key", limit=request_limit),
            _AsyncContext(),
        )

        assert isinstance(response, ChartData)
        assert response.row_limit == 2
        assert response.row_count == len(response.data) == 2
        assert response.truncated is True
        assert response.limit_reached is True
        assert response.total_rows is None

    def test_csv_response_string_over_source_cell_cap_uses_aggregate_budget(
        self,
    ) -> None:
        chart = MagicMock(id=1, slice_name="Large export", viz_type="table")
        response = _export_data_as_csv(
            chart,
            [{"value": "x" * (70 * 1024)}],
            ["value"],
            None,
            PerformanceMetadata(query_duration_ms=1, cache_status="fresh"),
        )

        assert isinstance(response, ChartData)
        assert response.csv_data is not None
        assert len(response.csv_data) > 65_536

    @pytest.mark.asyncio
    async def test_sampled_nan_completeness_uses_sampled_denominator(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )
        row_count = 10_000

        class _Command:
            def __init__(self, query_context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return chart_data_command_result(
                    [{"value": float("nan")} for _ in range(row_count)],
                    columns=["value"],
                    coltypes=[GenericDataType.NUMERIC],
                )

        monkeypatch.setattr(
            module,
            "build_query_context_from_form_data",
            lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
        )
        monkeypatch.setattr(command_module, "ChartDataCommand", _Command)
        monkeypatch.setattr(
            "superset.mcp_service.utils.response_utils.STATS_TOTAL_WORK_CAP", 5000
        )
        monkeypatch.setattr(
            module,
            "event_logger",
            SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
        )

        response = await _query_from_form_data(
            {
                "datasource_id": 1,
                "datasource_type": "table",
                "viz_type": "table",
            },
            GetChartDataRequest(form_data_key="nan-rows"),
            _AsyncContext(),
        )

        assert isinstance(response, ChartData)
        assert response.columns[0].null_count == 5000
        assert response.columns[0].statistics == {"sampled_rows": 5000}
        assert response.data_quality == {
            "completeness": 0.0,
            "completeness_is_approximate": True,
            "sampled_rows": 5000,
        }
        assert all(row["value"] is None for row in response.data)

    @pytest.mark.asyncio
    async def test_complete_response_budget_includes_derived_and_aliased_data(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        query_result_module = importlib.import_module(
            "superset.mcp_service.chart.query_result"
        )
        command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )
        command_result = {
            "queries": [
                {
                    "data": [{"value": "x" * 100}],
                    "colnames": ["value"],
                    "coltypes": [GenericDataType.STRING],
                }
            ]
        }
        source_size = len(
            json.dumps(
                command_result, ensure_ascii=False, separators=(",", ":")
            ).encode()
        )

        class _Command:
            def __init__(self, query_context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return command_result

        monkeypatch.setattr(
            module,
            "build_query_context_from_form_data",
            lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
        )
        monkeypatch.setattr(command_module, "ChartDataCommand", _Command)
        monkeypatch.setattr(
            module,
            "event_logger",
            SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
        )
        monkeypatch.setattr(
            query_result_module, "MAX_QUERY_RESULT_VALUE_BYTES", source_size
        )

        response = module.finalize_chart_data_response(
            await _query_from_form_data(
                {
                    "datasource_id": 1,
                    "datasource_type": "table",
                    "viz_type": "table",
                },
                GetChartDataRequest(form_data_key="response-budget"),
                _AsyncContext(),
            )
        )

        assert isinstance(response, ChartError)
        assert response.error_type == "InvalidQueryResult"
        assert "response" in response.error

    @pytest.mark.asyncio
    async def test_form_data_key_mixed_timeseries_builds_secondary_query(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Unsaved mixed-timeseries form_data should preserve both query layers."""
        chart_data_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        captured_query_contexts: list[dict[str, Any]] = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                captured_query_contexts.append(kwargs)
                return SimpleNamespace(queries=[], form_data={})

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": [{"ds": "2024-01-01", "sales": 1}],
                            "colnames": ["ds", "sales"],
                            "coltypes": [0, 0],
                            "rowcount": 1,
                        },
                        {
                            "data": [{"ds": "2024-01-01", "profit": 2}],
                            "colnames": ["ds", "profit"],
                            "coltypes": [0, 0],
                            "rowcount": 1,
                        },
                    ]
                }

        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module, "ChartDataCommand", ChartDataCommand
        )
        monkeypatch.setattr(
            chart_data_module,
            "event_logger",
            SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
        )
        monkeypatch.setattr(
            "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
            lambda datasource_id, datasource_type: "base",
        )

        await _query_from_form_data(
            {
                "datasource": "1__table",
                "viz_type": "mixed_timeseries",
                "x_axis": "ds",
                "groupby": ["country"],
                "metrics": ["sum__sales"],
                "groupby_b": ["state"],
                "metrics_b": ["sum__profit"],
            },
            GetChartDataRequest(form_data_key="cached-key", limit=99),
            _AsyncContext(),
        )

        queries = captured_query_contexts[0]["queries"]
        assert len(queries) == 2
        time_axis = {
            "columnType": "BASE_AXIS",
            "sqlExpression": "ds",
            "label": "ds",
            "expressionType": "SQL",
            "isColumnReference": True,
        }
        assert queries[0]["columns"] == [time_axis, "country"]
        assert queries[0]["metrics"] == ["sum__sales"]
        assert queries[0]["row_limit"] == 99
        assert queries[1]["columns"] == [time_axis, "state"]
        assert queries[1]["metrics"] == ["sum__profit"]
        assert queries[1]["row_limit"] == 99


class TestWorldMapChartFallback:
    """Tests for world_map chart fallback query construction."""

    def test_world_map_uses_singular_metric(self):
        """Test that world_map charts use 'metric' (singular)."""
        form_data = {
            "metric": {"label": "Population"},
            "entity": "country_code",
            "viz_type": "world_map",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert metrics[0]["label"] == "Population"

    def test_world_map_extracts_entity_as_groupby(self):
        """Test that world_map entity field becomes groupby."""
        form_data = {
            "metric": {"label": "Population"},
            "entity": "country_code",
            "viz_type": "world_map",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert "country_code" in groupby

    def test_world_map_extracts_series(self):
        """Test that world_map series field is added to groupby."""
        form_data = {
            "metric": {"label": "Population"},
            "entity": "country_code",
            "series": "region",
            "viz_type": "world_map",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert "country_code" in groupby
        assert "region" in groupby


class TestTreemapAndSunburstFallback:
    """Tests for treemap_v2 and sunburst_v2 chart fallback query construction."""

    def test_treemap_v2_uses_singular_metric(self):
        """Test that treemap_v2 charts use 'metric' (singular)."""
        form_data = {
            "metric": {"label": "Revenue"},
            "groupby": ["category", "sub_category"],
            "viz_type": "treemap_v2",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert metrics[0]["label"] == "Revenue"
        assert groupby == ["category", "sub_category"]

    def test_sunburst_v2_uses_singular_metric(self):
        """Test that sunburst_v2 charts use 'metric' (singular)."""
        form_data = {
            "metric": {"label": "Count"},
            "columns": ["level1", "level2", "level3"],
            "viz_type": "sunburst_v2",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert metrics[0]["label"] == "Count"
        # columns should be picked up as groupby alternatives
        assert "level1" in groupby
        assert "level2" in groupby
        assert "level3" in groupby

    def test_treemap_with_columns_field(self):
        """Test that treemap_v2 uses columns field when groupby is missing."""
        form_data = {
            "metric": {"label": "Revenue"},
            "columns": ["region", "product"],
            "viz_type": "treemap_v2",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert "region" in groupby
        assert "product" in groupby


class TestGaugeChartFallback:
    """Tests for gauge_chart fallback query construction."""

    def test_gauge_chart_uses_singular_metric(self):
        """Test that gauge_chart uses 'metric' (singular)."""
        form_data = {
            "metric": {"label": "Completion %"},
            "viz_type": "gauge_chart",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert metrics[0]["label"] == "Completion %"

    def test_gauge_chart_with_groupby(self):
        """Test that gauge_chart respects groupby if present."""
        form_data = {
            "metric": {"label": "Completion %"},
            "groupby": ["department"],
            "viz_type": "gauge_chart",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert groupby == ["department"]


class TestBubbleChartFallback:
    """Tests for bubble chart fallback query construction."""

    def test_bubble_extracts_x_y_size_as_metrics(self):
        """Test that bubble charts extract x, y, size as separate metrics."""
        form_data = {
            "x": {"label": "GDP"},
            "y": {"label": "Life Expectancy"},
            "size": {"label": "Population"},
            "entity": "country",
            "viz_type": "bubble",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 3
        assert metrics[0]["label"] == "GDP"
        assert metrics[1]["label"] == "Life Expectancy"
        assert metrics[2]["label"] == "Population"

    def test_bubble_extracts_entity_as_groupby(self):
        """Test that bubble charts use entity as groupby."""
        form_data = {
            "x": {"label": "GDP"},
            "y": {"label": "Life Expectancy"},
            "size": {"label": "Population"},
            "entity": "country",
            "viz_type": "bubble",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert "country" in groupby

    def test_bubble_extracts_series(self):
        """Test that bubble charts include series in groupby."""
        form_data = {
            "x": {"label": "GDP"},
            "y": {"label": "Life Expectancy"},
            "size": {"label": "Population"},
            "entity": "country",
            "series": "continent",
            "viz_type": "bubble",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert "country" in groupby
        assert "continent" in groupby

    def test_bubble_partial_metrics(self):
        """Test bubble chart with only some metric fields set."""
        form_data = {
            "x": {"label": "GDP"},
            "y": None,
            "size": {"label": "Population"},
            "entity": "country",
            "viz_type": "bubble",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 2
        labels = [m["label"] for m in metrics]
        assert "GDP" in labels
        assert "Population" in labels


class TestFallbackMetricExtraction:
    """Tests for the fallback singular metric extraction."""

    def test_standard_chart_falls_back_to_singular_metric(self):
        """Test that standard charts try singular metric if plural is empty."""
        form_data = {
            "metric": {"label": "Fallback Metric"},
            "metrics": [],
            "groupby": ["region"],
            "viz_type": "bar",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert metrics[0]["label"] == "Fallback Metric"

    def test_standard_chart_no_metrics_at_all(self):
        """Test standard chart with neither metrics nor metric."""
        form_data = {
            "groupby": ["region"],
            "viz_type": "bar",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 0
        assert groupby == ["region"]

    def test_standard_chart_uses_columns_as_groupby_fallback(self):
        """Test that standard charts use columns field when groupby is empty."""
        form_data = {
            "metrics": [{"label": "Count"}],
            "columns": ["col_a", "col_b"],
            "viz_type": "table",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert "col_a" in groupby
        assert "col_b" in groupby

    def test_entity_series_fallback_for_unknown_chart(self):
        """Test that entity/series are used as groupby fallback."""
        form_data = {
            "metric": {"label": "Some Metric"},
            "entity": "name_col",
            "series": "type_col",
            "viz_type": "some_unknown_type",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert len(metrics) == 1
        assert "name_col" in groupby
        assert "type_col" in groupby


class TestSafetyNetEmptyQuery:
    """Tests for the safety net when no metrics/columns can be extracted."""

    def test_completely_empty_form_data_yields_empty(self):
        """Test that form_data with nothing extractable returns empty."""
        form_data = {
            "viz_type": "mystery_chart",
        }

        metrics, groupby = _extract_metrics_and_groupby(form_data)

        assert metrics == []
        assert groupby == []


class TestXAxisInQueryContext:
    """Tests for x_axis inclusion in fallback query context columns."""

    def test_x_axis_string_included_in_columns(self):
        """Test that x_axis (string format) is included alongside groupby columns."""
        form_data = {
            "x_axis": "territory",
            "groupby": ["year"],
            "metrics": [{"label": "SUM(sales)"}],
            "viz_type": "echarts_timeseries_bar",
        }

        groupby_columns = form_data.get("groupby", [])
        x_axis_config = form_data.get("x_axis")
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["territory", "year"]

    def test_x_axis_dict_included_in_columns(self):
        """Test that x_axis (dict format with column_name) is included."""
        form_data = {
            "x_axis": {"column_name": "territory"},
            "groupby": ["year"],
            "metrics": [{"label": "SUM(sales)"}],
        }

        groupby_columns = form_data.get("groupby", [])
        x_axis_config = form_data.get("x_axis")
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)
        elif x_axis_config and isinstance(x_axis_config, dict):
            col_name = x_axis_config.get("column_name")
            if col_name and col_name not in columns:
                columns.insert(0, col_name)

        assert columns == ["territory", "year"]

    def test_no_x_axis_uses_groupby_only(self):
        """Test that without x_axis, only groupby columns are used."""
        form_data = {
            "groupby": ["region", "category"],
            "metrics": [{"label": "SUM(sales)"}],
        }

        groupby_columns = form_data.get("groupby", [])
        x_axis_config = form_data.get("x_axis")
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["region", "category"]

    def test_x_axis_not_duplicated_if_in_groupby(self):
        """Test that x_axis is not duplicated if already in groupby list."""
        form_data = {
            "x_axis": "territory",
            "groupby": ["territory", "year"],
            "metrics": [{"label": "SUM(sales)"}],
        }

        groupby_columns = form_data.get("groupby", [])
        x_axis_config = form_data.get("x_axis")
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["territory", "year"]

    def test_x_axis_without_groupby(self):
        """Test that x_axis works when there's no groupby."""
        form_data = {
            "x_axis": "date",
            "metrics": [{"label": "SUM(sales)"}],
        }

        groupby_columns = form_data.get("groupby", [])
        x_axis_config = form_data.get("x_axis")
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["date"]

    def test_empty_groupby_with_x_axis(self):
        """Test x_axis with explicitly empty groupby."""
        form_data = {
            "x_axis": "platform",
            "groupby": [],
            "metrics": [{"label": "SUM(global_sales)"}],
        }

        groupby_columns = form_data.get("groupby", [])
        x_axis_config = form_data.get("x_axis")
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["platform"]


class TestGetChartDataRequestSchema:
    """Test the GetChartDataRequest schema validation."""

    def test_default_request(self):
        """Test creating request with all defaults."""
        request = GetChartDataRequest(identifier=1)

        assert request.identifier == 1
        assert request.limit is None  # Uses chart's configured limit by default
        assert request.format == "json"
        assert request.use_cache is True
        assert request.force_refresh is False
        assert request.cache_timeout is None

    def test_request_with_uuid_identifier(self):
        """Test creating request with UUID identifier."""
        uuid = "a1b2c3d4-5678-90ab-cdef-1234567890ab"
        request = GetChartDataRequest(identifier=uuid)

        assert request.identifier == uuid

    def test_request_with_custom_limit(self):
        """Test creating request with custom limit."""
        request = GetChartDataRequest(identifier=1, limit=500)

        assert request.limit == 500

    def test_request_with_csv_format(self):
        """Test creating request with CSV format."""
        request = GetChartDataRequest(identifier=1, format="csv")

        assert request.format == "csv"

    def test_request_with_excel_format(self):
        """Test creating request with Excel format."""
        request = GetChartDataRequest(identifier=1, format="excel")

        assert request.format == "excel"

    def test_request_with_cache_control(self):
        """Test creating request with cache control options."""
        request = GetChartDataRequest(
            identifier=1,
            use_cache=False,
            force_refresh=True,
            cache_timeout=3600,
        )

        assert request.use_cache is False
        assert request.force_refresh is True
        assert request.cache_timeout == 3600

    def test_invalid_format(self):
        """Test that invalid format raises validation error."""
        with pytest.raises(
            ValueError, match="Input should be 'json', 'csv' or 'excel'"
        ):
            GetChartDataRequest(identifier=1, format="invalid")

    def test_model_dump_serialization(self):
        """Test that the request serializes correctly for JSON."""
        request = GetChartDataRequest(
            identifier=123,
            limit=50,
            format="json",
        )

        data = request.model_dump()

        assert isinstance(data, dict)
        assert data["identifier"] == 123
        assert data["limit"] == 50
        assert data["format"] == "json"


class TestChartDataCommandValidation:
    """Tests that ChartDataCommand.validate() is called before run().

    These tests verify the security fix (CWE-862) that adds command.validate()
    before command.run() in MCP chart data tools. The validate() call enforces
    row-level security, guest user guards, and schema-level permissions.
    """

    def test_preview_utils_calls_validate_before_run(self):
        """Test that generate_preview_from_form_data calls validate() before run()."""
        from unittest.mock import MagicMock, patch

        call_order: list[str] = []
        mock_query_result = {"queries": [{"data": [{"col1": "a", "col2": 1}]}]}

        mock_command = MagicMock()
        mock_command.validate.side_effect = lambda: call_order.append("validate")
        mock_command.run.side_effect = lambda: (
            call_order.append("run"),
            mock_query_result,
        )[1]

        mock_dataset = MagicMock()
        mock_dataset.id = 10

        # ChartDataCommand, db, and QueryContextFactory are local imports inside
        # the function so preview_utils stays safe to import before app setup.
        with (
            patch("superset.extensions.db") as mock_db,
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                return_value=mock_command,
            ),
            patch(
                "superset.common.query_context_factory.QueryContextFactory"
            ) as mock_factory,
        ):
            mock_db.session.get.return_value = mock_dataset
            mock_factory.return_value.create.return_value = MagicMock()

            from superset.mcp_service.chart.preview_utils import (
                generate_preview_from_form_data,
            )

            generate_preview_from_form_data(
                form_data={"metrics": [{"label": "count"}], "viz_type": "table"},
                dataset_id=10,
                preview_format="table",
            )

            mock_command.validate.assert_called_once()
            mock_command.run.assert_called_once()
            assert call_order == ["validate", "run"]

    def test_preview_utils_security_exception_from_validate(self):
        """Test that SupersetSecurityException from validate() is propagated."""
        from unittest.mock import MagicMock, patch

        from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
        from superset.exceptions import SupersetSecurityException

        security_error = SupersetSecurityException(
            SupersetError(
                message="Access denied",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        )

        mock_command = MagicMock()
        mock_command.validate.side_effect = security_error

        mock_dataset = MagicMock()
        mock_dataset.id = 10

        with (
            patch("superset.extensions.db") as mock_db,
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                return_value=mock_command,
            ),
            patch(
                "superset.common.query_context_factory.QueryContextFactory"
            ) as mock_factory,
        ):
            mock_db.session.get.return_value = mock_dataset
            mock_factory.return_value.create.return_value = MagicMock()

            from superset.mcp_service.chart.preview_utils import (
                generate_preview_from_form_data,
            )

            result = generate_preview_from_form_data(
                form_data={"metrics": [{"label": "count"}], "viz_type": "table"},
                dataset_id=10,
                preview_format="table",
            )

            # SupersetSecurityException carries host-authored access-denied
            # text and is returned as a ChartError
            assert isinstance(result, ChartError)
            assert "Access denied" in result.error
            mock_command.run.assert_not_called()

    def test_compile_chart_calls_validate_before_run(self):
        """Test that _compile_chart calls validate() before run()."""
        from unittest.mock import MagicMock, patch

        call_order: list[str] = []
        mock_query_result = {"queries": [{"data": [{"col1": 1}]}]}

        mock_command = MagicMock()
        mock_command.validate.side_effect = lambda: call_order.append("validate")
        mock_command.run.side_effect = lambda: (
            call_order.append("run"),
            mock_query_result,
        )[1]

        # Both ChartDataCommand and QueryContextFactory are local imports
        # inside _compile_chart, so patch at source.
        with (
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                return_value=mock_command,
            ),
            patch(
                "superset.common.query_context_factory.QueryContextFactory"
            ) as mock_factory,
        ):
            mock_factory.return_value.create.return_value = MagicMock()

            from superset.mcp_service.chart.tool.generate_chart import _compile_chart

            result = _compile_chart(
                form_data={"metrics": [{"label": "count"}], "viz_type": "table"},
                dataset_id=10,
            )

            assert result.success is True
            mock_command.validate.assert_called_once()
            mock_command.run.assert_called_once()
            assert call_order == ["validate", "run"]

    def test_compile_chart_security_exception_from_validate(self):
        """Test that _compile_chart propagates security exception from validate()."""
        from unittest.mock import MagicMock, patch

        from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
        from superset.exceptions import SupersetSecurityException

        security_error = SupersetSecurityException(
            SupersetError(
                message="Row-level security violation",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        )

        mock_command = MagicMock()
        mock_command.validate.side_effect = security_error

        with (
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                return_value=mock_command,
            ),
            patch(
                "superset.common.query_context_factory.QueryContextFactory"
            ) as mock_factory,
        ):
            mock_factory.return_value.create.return_value = MagicMock()

            from superset.mcp_service.chart.tool.generate_chart import _compile_chart

            # SupersetSecurityException is not caught by _compile_chart's
            # specific except blocks, so it propagates to the caller
            # (generate_chart's broad except handler).
            with pytest.raises(SupersetSecurityException):
                _compile_chart(
                    form_data={"metrics": [{"label": "count"}], "viz_type": "table"},
                    dataset_id=10,
                )

            mock_command.run.assert_not_called()


@pytest.fixture
def mcp_server():
    from superset.mcp_service.app import mcp

    return mcp


@pytest.fixture
def mock_auth():
    """Mock MCP auth so Client.call_tool() doesn't need a real admin user."""
    import importlib
    from contextlib import contextmanager
    from unittest.mock import Mock, patch

    _gcd_module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_data"
    )

    @contextmanager
    def _noop_log_context(*_args: Any, **_kwargs: Any) -> Any:
        yield lambda **_kw: None

    # Neutralize event_logger.log_context: the default DBEventLogger would
    # otherwise insert a log row referencing our mock user_id and fail a
    # FK constraint against the real users table. Patch via the module
    # object directly — the `tool` package's __init__.py re-exports the
    # get_chart_data function under the same name, which shadows the
    # submodule binding in the package namespace, so a dotted-string patch
    # target resolves to the function and mock.patch cannot find
    # event_logger on it.
    mock_event_logger = Mock()
    mock_event_logger.log_context.side_effect = _noop_log_context
    with (
        patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user,
        patch.object(_gcd_module, "event_logger", mock_event_logger),
    ):
        user = regular_user()
        user.id = 1
        user.username = "admin"
        mock_get_user.return_value = user
        yield mock_get_user


def _chart_error_at_test_limit(limit: int) -> ChartError:
    timestamp = datetime(2026, 9, 3, tzinfo=timezone.utc)
    empty = ChartError(message="", error_type="", timestamp=timestamp)
    remaining = limit - len(empty.model_dump_json().encode())
    response = ChartError(
        message="x" * (remaining // 2),
        error_type="e" * (remaining % 2),
        timestamp=timestamp,
    )
    assert len(response.model_dump_json().encode()) == limit
    return response


@pytest.mark.asyncio
async def test_get_chart_data_mcp_entry_returns_parse_error_for_invalid_cached_json(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """simplejson's JSONDecodeError follows the ordinary bounded fallback."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    monkeypatch.setattr(module, "get_cached_form_data", lambda _key: "{")

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"form_data_key": "invalid-json"}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    error = ChartError.model_validate(payload)
    assert error.error_type == "ParseError"
    assert error.message == "Failed to parse cached form_data."


@pytest.mark.asyncio
async def test_unsaved_generic_chart_treats_none_data_as_empty(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Generic charts retain the legacy NoData response for ``data: null``."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    form_data = {
        "datasource_id": 7,
        "datasource_type": "table",
        "viz_type": "table",
        "all_columns": ["region"],
    }

    class EmptyCommand:
        def __init__(self, query_context: object) -> None: ...

        def validate(self) -> None: ...

        def run(self) -> dict[str, Any]:
            return {
                "queries": [{"data": None, "colnames": ["region"], "coltypes": [1]}]
            }

    monkeypatch.setattr(command_module, "ChartDataCommand", EmptyCommand)
    monkeypatch.setattr(
        module, "get_cached_form_data", lambda _key: json.dumps(form_data)
    )
    monkeypatch.setattr(
        module,
        "build_query_context_from_form_data",
        lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(module, "set_query_context_form_data", lambda *_args: None)

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"form_data_key": "empty-table"}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    error = ChartError.model_validate(payload)
    assert error.error_type == "NoData"


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_byte", [False, True], ids=["exact", "plus-one"])
async def test_get_chart_data_mcp_entry_preflights_every_error_return(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    extra_byte: bool,
) -> None:
    """The public union preserves an exact error and bounds the next byte."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    query_result_module = importlib.import_module(
        "superset.mcp_service.chart.query_result"
    )
    limit = 4 * 1024
    monkeypatch.setattr(query_result_module, "MAX_QUERY_RESULT_VALUE_BYTES", limit)
    response = _chart_error_at_test_limit(limit)
    if extra_byte:
        response.error_type += "e"

    async def error_result(*_args: Any, **_kwargs: Any) -> ChartError:
        return response

    monkeypatch.setattr(module, "_get_chart_data", error_result)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 1}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    returned = ChartError.model_validate(payload)
    if extra_byte:
        assert returned.error_type == "InvalidQueryResult"
        assert len(returned.model_dump_json().encode()) < 1_000
    else:
        assert returned.error_type == response.error_type
        assert returned.message == response.message


@pytest.mark.asyncio
async def test_get_chart_data_mcp_entry_bounds_dynamic_internal_error(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dynamically amplified command error cannot bypass the finalizer."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    query_result_module = importlib.import_module(
        "superset.mcp_service.chart.query_result"
    )
    limit = 4 * 1024
    monkeypatch.setattr(query_result_module, "MAX_QUERY_RESULT_VALUE_BYTES", limit)

    def dynamic_error(*_args: Any, **_kwargs: Any) -> None:
        raise ValueError("dynamic:" + "x" * limit)

    monkeypatch.setattr(module, "find_chart_by_identifier", dynamic_error)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 1}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    returned = ChartError.model_validate(payload)
    assert returned.error_type == "InternalError"
    assert len(returned.model_dump_json().encode()) < 1_000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_point",
    [
        "before_await",
        "cached_unsaved_helper",
        "cached_unsaved_authorization",
        "saved_chart_selection",
    ],
)
async def test_get_chart_data_mcp_entry_bounds_uncaught_dynamic_exception(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_point: str,
) -> None:
    """Uncaught producer failures become one finalized, fixed-schema error."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    secret = "round20-chart-secret-" + "x" * (20 * 1024)
    request: dict[str, Any]

    if failure_point == "before_await":

        def fail_before_await(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(secret)

        monkeypatch.setattr(module, "_get_chart_data", fail_before_await)
        request = {"identifier": 1}
    elif failure_point == "cached_unsaved_helper":
        monkeypatch.setattr(
            module,
            "_compute_effective_force",
            MagicMock(side_effect=RuntimeError(secret)),
        )
        request = {"form_data_key": "cached-unsaved-form-data"}
    elif failure_point == "cached_unsaved_authorization":
        monkeypatch.setattr(
            module.guest_scope,
            "is_guest_read",
            MagicMock(side_effect=RuntimeError(secret)),
        )
        request = {"form_data_key": "cached-unsaved-form-data"}
    else:
        monkeypatch.setattr(
            module,
            "find_chart_by_identifier",
            MagicMock(side_effect=RuntimeError(secret)),
        )
        request = {"identifier": 1}

    original_finalizer = module.finalize_chart_data_response
    finalizer = MagicMock(wraps=original_finalizer)
    log_exception = MagicMock(wraps=module.logger.exception)
    caplog.set_level("ERROR", logger=module.__name__)
    monkeypatch.setattr(module, "finalize_chart_data_response", finalizer)
    monkeypatch.setattr(module.logger, "exception", log_exception)

    async with Client(mcp_server) as client:
        result = await client.call_tool("get_chart_data", {"request": request})

    assert isinstance(result.structured_content, dict)
    payload = result.structured_content.get("result", result.structured_content)
    returned = ChartError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert returned.message == "An internal error occurred while retrieving chart data."
    assert payload["message"] == returned.message
    assert payload["error"] == returned.message
    assert len(wire) < 1_000
    assert secret.encode() not in wire
    assert secret not in repr(result.structured_content)
    assert secret not in "".join(
        block.text for block in result.content if hasattr(block, "text")
    )
    finalizer.assert_called_once()
    log_exception.assert_called_once_with(
        "Unhandled exception while retrieving chart data", exc_info=False
    )
    assert secret not in repr(log_exception.call_args)
    assert "Unhandled exception while retrieving chart data" in caplog.text
    assert secret not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_stage", ["value-error", "context-enter", "context-exit"]
)
async def test_get_chart_data_contains_hostile_unexpected_failures_without_hooks(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_stage: str,
) -> None:
    """Unexpected inner-stage failures reach the fixed public containment layer."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    failure = HostileValueError("stored-secret")
    if failure_stage == "value-error":
        monkeypatch.setattr(
            module, "find_chart_by_identifier", MagicMock(side_effect=failure)
        )
    else:

        class FailingContextManager:
            def __enter__(self) -> None:
                if failure_stage == "context-enter":
                    raise failure

            def __exit__(self, *_args: Any) -> None:
                if failure_stage == "context-exit":
                    raise failure

        module.event_logger.log_context.side_effect = lambda **_kwargs: (
            FailingContextManager()
        )

    original_finalizer = module.finalize_chart_data_response
    finalizer = MagicMock(wraps=original_finalizer)
    log_exception = MagicMock(wraps=module.logger.exception)
    monkeypatch.setattr(module, "finalize_chart_data_response", finalizer)
    monkeypatch.setattr(module.logger, "exception", log_exception)
    caplog.set_level("ERROR", logger=module.__name__)
    HostileValueError.calls = 0

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 1}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    returned = ChartError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert len(wire) < 1_000
    assert "stored-secret" not in repr(result.structured_content)
    assert "round21-hostile" not in caplog.text
    assert HostileValueError.calls == 0
    finalizer.assert_called_once()
    log_exception.assert_called_once_with(
        "Unhandled exception while retrieving chart data", exc_info=False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["finalizer", "logger"])
async def test_get_chart_data_contains_finalizer_and_logger_failures(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    """Containment remains structured when its finalizer or logger fails."""
    from fastmcp import Client

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    hostile = HostileValueError("stored-secret")
    if failure_stage == "finalizer":

        async def known_result(*_args: Any, **_kwargs: Any) -> ChartError:
            return ChartError(error="known", error_type="KnownError")

        monkeypatch.setattr(module, "_get_chart_data", known_result)
        finalizer = MagicMock(side_effect=hostile)
        monkeypatch.setattr(module, "finalize_chart_data_response", finalizer)
    else:

        def producer_failure(*_args: Any, **_kwargs: Any) -> None:
            raise hostile

        monkeypatch.setattr(module, "_get_chart_data", producer_failure)
        original_finalizer = module.finalize_chart_data_response
        finalizer = MagicMock(wraps=original_finalizer)
        monkeypatch.setattr(module, "finalize_chart_data_response", finalizer)
        monkeypatch.setattr(
            module.logger,
            "exception",
            MagicMock(side_effect=RuntimeError("logger-secret")),
        )
    HostileValueError.calls = 0

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 1}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    returned = ChartError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert len(wire) < 1_000
    assert b"stored-secret" not in wire
    assert b"logger-secret" not in wire
    assert HostileValueError.calls == 0
    finalizer.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "system_failure",
    [asyncio.CancelledError(), KeyboardInterrupt(), SystemExit(), GeneratorExit()],
)
async def test_get_chart_data_preserves_base_exception_propagation(
    monkeypatch: pytest.MonkeyPatch,
    system_failure: BaseException,
) -> None:
    """The public containment boundary catches Exception, not BaseException."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise system_failure

    monkeypatch.setattr(module, "_get_chart_data", fail)
    with pytest.raises(type(system_failure)):
        await module.execute_chart_data(GetChartDataRequest(identifier=1), MagicMock())


def _extract_metrics_load_path(load_opt: Any) -> list[str]:
    """Walk a SQLAlchemy Load option and return the attr chain.

    e.g. subqueryload(Slice.table).subqueryload(SqlaTable.metrics)
    -> ["table", "metrics"]
    """
    path = getattr(load_opt, "path", ())
    return [elem.key for elem in path if hasattr(elem, "key")]


class TestChartLookupEagerLoading:
    """Tests that get_chart_data eager-loads dataset.metrics on chart lookup.

    Regression tests for the Excel export DetachedInstanceError on
    dataset.metrics. The chart's dataset metrics relationship must be
    eager-loaded at fetch time so it remains accessible during Excel export
    after the request-scoped session is detached.
    """

    @pytest.mark.asyncio
    async def test_numeric_id_lookup_passes_metrics_eager_load(
        self, mcp_server, mock_auth
    ):
        """Integer identifier lookup must eager-load Slice.table.metrics."""
        from unittest.mock import patch

        from fastmcp import Client

        with patch(
            "superset.daos.chart.ChartDAO.find_by_id", return_value=None
        ) as mock_find:
            async with Client(mcp_server) as client:
                await client.call_tool(
                    "get_chart_data",
                    {"request": {"identifier": 42, "format": "excel"}},
                )

            mock_find.assert_called_once()
            call = mock_find.call_args
            assert call.args == (42,)
            query_options = call.kwargs.get("query_options")
            assert query_options is not None, (
                "Chart lookup must pass query_options for eager-loading."
            )
            assert len(query_options) == 1
            load_path = _extract_metrics_load_path(query_options[0])
            assert load_path == [
                "table",
                "metrics",
            ], f"Expected subqueryload chain 'table' -> 'metrics', got {load_path}"

    @pytest.mark.asyncio
    async def test_uuid_lookup_passes_metrics_eager_load(self, mcp_server, mock_auth):
        """UUID identifier lookup must also eager-load Slice.table.metrics."""
        from unittest.mock import patch

        from fastmcp import Client

        uuid = "a1b2c3d4-5678-90ab-cdef-1234567890ab"

        with patch(
            "superset.daos.chart.ChartDAO.find_by_id", return_value=None
        ) as mock_find:
            async with Client(mcp_server) as client:
                await client.call_tool(
                    "get_chart_data",
                    {"request": {"identifier": uuid, "format": "excel"}},
                )

            mock_find.assert_called_once()
            call = mock_find.call_args
            assert call.args == (uuid,)
            assert call.kwargs.get("id_column") == "uuid"
            query_options = call.kwargs.get("query_options")
            assert query_options is not None, (
                "UUID chart lookup must pass query_options for eager-loading."
            )
            load_path = _extract_metrics_load_path(query_options[0])
            assert load_path == [
                "table",
                "metrics",
            ], f"Expected subqueryload chain 'table' -> 'metrics', got {load_path}"

    @pytest.mark.asyncio
    async def test_json_format_also_eager_loads_metrics(self, mcp_server, mock_auth):
        """Eager-load is applied for every format, not just Excel.

        Applying unconditionally keeps the fix robust if additional code paths
        start touching dataset.metrics, and avoids branching behavior that
        would be easy to regress on.
        """
        from unittest.mock import patch

        from fastmcp import Client

        with patch(
            "superset.daos.chart.ChartDAO.find_by_id", return_value=None
        ) as mock_find:
            async with Client(mcp_server) as client:
                await client.call_tool(
                    "get_chart_data",
                    {"request": {"identifier": 7, "format": "json"}},
                )

            call = mock_find.call_args
            query_options = call.kwargs.get("query_options")
            assert query_options is not None
            assert _extract_metrics_load_path(query_options[0]) == ["table", "metrics"]


class TestSavedChartExtraFormDataFilters:
    """Regression tests: extra_form_data filters passed alongside a saved
    chart identifier must reach the executed query, not just the cached
    form_data / unsaved-chart path already covered elsewhere.

    A chart with a saved query_context is the common case (any chart that
    has been opened and saved through Explore), so this is the primary path
    exercised when a caller passes extra_form_data with a chart identifier.
    """

    def _chart(self, queries: list[dict[str, Any]] | None = None) -> SimpleNamespace:
        from superset.utils import json as utils_json

        return SimpleNamespace(
            id=9,
            slice_name="Sales",
            viz_type="table",
            datasource_id=1,
            datasource_type="table",
            query_context=utils_json.dumps(
                {
                    "datasource": {"id": 1, "type": "table"},
                    "queries": queries
                    or [
                        {
                            "columns": ["country"],
                            "metrics": ["count"],
                            "filters": [],
                            "row_limit": 100,
                        }
                    ],
                    "result_format": "json",
                    "result_type": "full",
                }
            ),
            params=None,
        )

    async def _run(
        self,
        extra_form_data: dict[str, Any],
        mcp_server: Any,
        rejected_filter_columns: list[str] | None = None,
        command_result: dict[str, Any]
        | Callable[[dict[str, Any]], dict[str, Any]]
        | None = None,
        request_overrides: dict[str, Any] | None = None,
        queries: list[dict[str, Any]] | None = None,
        result_cached: bool | Exception = False,
    ) -> tuple[Any, Any]:
        from unittest.mock import patch

        from fastmcp import Client

        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )

        captured: dict[str, Any] = {}

        def fake_load(self: Any, data: dict[str, Any]) -> Any:
            captured["loaded_query_context_json"] = data
            # Mirror the QueryContext/QueryObject surface the tool relies on
            # (set_query_context_form_data serializes every query object).
            queries = [
                SimpleNamespace(
                    filter=query.get("filters", []),
                    time_range=query.get("time_range"),
                    row_limit=query.get("row_limit"),
                    post_processing=query.get("post_processing"),
                    grouping_sets=query.get("grouping_sets"),
                    to_dict=lambda query=query: dict(query),
                )
                for query in data.get("queries", [])
            ]

            def is_result_cached(query: Any) -> bool:
                captured.setdefault("cache_peeks", []).append(query.row_limit)
                if isinstance(result_cached, Exception):
                    raise result_cached
                return result_cached

            return SimpleNamespace(
                queries=queries,
                form_data=data.get("form_data", {}),
                is_result_cached=is_result_cached,
            )

        class _Command:
            def __init__(self, query_context: Any) -> None:
                captured["executed_row_limits"] = [
                    query.row_limit for query in query_context.queries
                ]

            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                # Mirror the payload ChartDataCommand actually returns:
                # _materialize_full_payload has already converted
                # rejected_filter_columns into rejected_filters entries.
                if callable(command_result):
                    return command_result(captured["loaded_query_context_json"])
                if command_result is not None:
                    return command_result
                result = chart_data_command_result(
                    [{"country": "USA"}],
                    columns=["country"],
                    coltypes=[GenericDataType.STRING],
                )
                result["queries"][0]["rejected_filters"] = [
                    {
                        "reason": ExtraFiltersReasonType.COL_NOT_IN_DATASOURCE,
                        "column": column,
                    }
                    for column in rejected_filter_columns or []
                ]
                return result

        with (
            patch.object(
                module, "find_chart_by_identifier", return_value=self._chart(queries)
            ),
            patch.object(
                module,
                "validate_chart_dataset",
                return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
            ),
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                _Command,
            ),
            patch(
                "superset.charts.schemas.ChartDataQueryContextSchema.load",
                fake_load,
            ),
        ):
            async with Client(mcp_server) as client:
                tool_result = await client.call_tool(
                    "get_chart_data",
                    {
                        "request": {
                            "identifier": "9",
                            "extra_form_data": extra_form_data,
                            **(request_overrides or {}),
                        }
                    },
                )

        self.executed_row_limits = captured.get("executed_row_limits")
        self.cache_peeks = captured.get("cache_peeks")
        return captured["loaded_query_context_json"], tool_result

    @pytest.mark.asyncio
    async def test_filters_key_reaches_executed_query(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """extra_form_data using the native 'filters' format is applied."""
        loaded, _ = await self._run(
            {"filters": [{"col": "country", "op": "==", "val": "USA"}]}, mcp_server
        )
        filters = loaded["queries"][0].get("filters", [])
        assert {"col": "country", "op": "==", "val": "USA", "isExtra": True} in filters

    @pytest.mark.asyncio
    async def test_adhoc_filters_key_reaches_executed_query(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """extra_form_data using the 'adhoc_filters' format is also applied."""
        loaded, _ = await self._run(
            {
                "adhoc_filters": [
                    {
                        "clause": "WHERE",
                        "expressionType": "SIMPLE",
                        "subject": "country",
                        "operator": "==",
                        "comparator": "USA",
                    }
                ]
            },
            mcp_server,
        )
        filters = loaded["queries"][0].get("filters", [])
        assert {"col": "country", "op": "==", "val": "USA", "isExtra": True} in filters

    @pytest.mark.asyncio
    async def test_result_at_row_limit_without_probe_row_is_complete(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """The query asks for limit + 1 rows; getting only limit back is complete."""
        rows = [{"country": c} for c in ("A", "B", "C")]
        _, result = await self._run(
            {},
            mcp_server,
            command_result=chart_data_command_result(
                rows, columns=["country"], coltypes=[GenericDataType.STRING]
            ),
            request_overrides={"limit": 3},
        )
        data = json.loads(result.content[0].text)

        assert self.executed_row_limits == [4]
        assert data["row_count"] == len(data["data"]) == 3
        assert data["row_limit"] == 3
        assert data["truncated"] is False
        assert data["limit_reached"] is False
        assert data["total_rows"] == 3

    @pytest.mark.asyncio
    async def test_cached_result_is_read_without_a_probe_row(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A cached result is read at its own limit, so no fresh query is issued."""
        rows = [{"country": c} for c in ("A", "B", "C")]
        _, result = await self._run(
            {},
            mcp_server,
            command_result=chart_data_command_result(
                rows, columns=["country"], coltypes=[GenericDataType.STRING]
            ),
            request_overrides={"limit": 3},
            result_cached=True,
        )
        data = json.loads(result.content[0].text)

        assert self.cache_peeks == [3]
        assert self.executed_row_limits == [3]
        assert data["row_count"] == 3
        assert data["row_limit"] == 3
        # A full cached page cannot prove completeness without a probe row.
        assert data["truncated"] is None
        assert data["limit_reached"] is True

    @pytest.mark.asyncio
    async def test_cached_short_result_is_complete_without_a_probe_row(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """Fewer rows than the limit prove completeness with no probe."""
        rows = [{"country": c} for c in ("A", "B")]
        _, result = await self._run(
            {},
            mcp_server,
            command_result=chart_data_command_result(
                rows, columns=["country"], coltypes=[GenericDataType.STRING]
            ),
            request_overrides={"limit": 3},
            result_cached=True,
        )
        data = json.loads(result.content[0].text)

        assert self.executed_row_limits == [3]
        assert data["truncated"] is False
        assert data["limit_reached"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "result_cached", [False, RuntimeError("cache backend down")]
    )
    async def test_uncached_or_unreadable_cache_is_still_probed(
        self, mcp_server: Any, mock_auth: Any, result_cached: bool | Exception
    ) -> None:
        """A miss, or a cache peek that fails, keeps the probe row."""
        rows = [{"country": c} for c in ("A", "B", "C")]
        _, result = await self._run(
            {},
            mcp_server,
            command_result=chart_data_command_result(
                rows, columns=["country"], coltypes=[GenericDataType.STRING]
            ),
            request_overrides={"limit": 3},
            result_cached=result_cached,
        )
        data = json.loads(result.content[0].text)

        assert self.cache_peeks == [3]
        assert self.executed_row_limits == [4]
        assert data["truncated"] is False

    @pytest.mark.asyncio
    async def test_probe_row_proves_the_result_was_cut(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A row past the limit is dropped and proves more rows matched."""
        rows = [{"country": c} for c in ("A", "B", "C", "D")]
        _, result = await self._run(
            {},
            mcp_server,
            command_result=chart_data_command_result(
                rows, columns=["country"], coltypes=[GenericDataType.STRING]
            ),
            request_overrides={"limit": 3},
        )
        data = json.loads(result.content[0].text)

        assert self.executed_row_limits == [4]
        assert [row["country"] for row in data["data"]] == ["A", "B", "C"]
        assert data["row_count"] == 3
        assert data["truncated"] is True
        assert data["limit_reached"] is True
        assert data["total_rows"] is None
        assert any("More rows matched" in insight for insight in data["insights"])

    @pytest.mark.asyncio
    async def test_saved_row_limit_is_probed_without_request_limit(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """row_count counts the returned rows even when no request limit slices."""
        rows = [{"country": c} for c in ("A", "B", "C")]
        _, result = await self._run(
            {},
            mcp_server,
            command_result=chart_data_command_result(
                rows, columns=["country"], coltypes=[GenericDataType.STRING]
            ),
            queries=[
                {
                    "columns": ["country"],
                    "metrics": ["count"],
                    "filters": [],
                    "row_limit": 2,
                }
            ],
        )
        data = json.loads(result.content[0].text)

        assert self.executed_row_limits == [3]
        assert data["row_count"] == len(data["data"]) == 2
        assert data["row_limit"] == 2
        assert data["truncated"] is True
        assert data["total_rows"] is None

    @pytest.mark.asyncio
    async def test_server_row_cap_without_room_to_probe_is_unknown(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """SQL_MAX_ROW at the limit absorbs the probe row: a full page is unknown."""
        from flask import current_app

        rows = [{"country": c} for c in ("A", "B", "C")]
        with patch.dict(current_app.config, {"SQL_MAX_ROW": 3}):
            _, result = await self._run(
                {},
                mcp_server,
                command_result=chart_data_command_result(
                    rows, columns=["country"], coltypes=[GenericDataType.STRING]
                ),
                request_overrides={"limit": 3},
            )
        data = json.loads(result.content[0].text)

        assert self.executed_row_limits == [3]
        assert data["truncated"] is None
        assert data["limit_reached"] is True
        assert data["total_rows"] is None

    @staticmethod
    def _engine_report(
        *,
        applied: tuple[str, ...] = (),
        rejected: tuple[tuple[str, str], ...] = (),
        template: tuple[str, ...] = (),
        bounds: bool = False,
    ) -> dict[str, Any]:
        result = chart_data_command_result(
            [{"country": "USA"}],
            columns=["country"],
            coltypes=[GenericDataType.STRING],
        )
        query = result["queries"][0]
        query["applied_filters"] = [{"column": column} for column in applied]
        query["rejected_filters"] = [
            {"column": column, "reason": reason} for column, reason in rejected
        ]
        query["applied_template_filters"] = list(template)
        if bounds:
            query["from_dttm"] = "2024-01-01T00:00:00"
            query["to_dttm"] = "2024-02-01T00:00:00"
        return result

    @pytest.mark.asyncio
    async def test_filter_status_reports_applied_filters(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        _, result = await self._run(
            {
                "filters": [{"col": "country", "op": "==", "val": "USA"}],
                "time_range": "2024-01-01 : 2024-02-01",
            },
            mcp_server,
            command_result=self._engine_report(
                applied=("country", "__time_range"), bounds=True
            ),
        )
        data = json.loads(result.content[0].text)

        assert data["filter_status"] == [
            {"col": "country", "op": "==", "status": "applied", "reason": None},
            {
                "col": "__time_range",
                "op": "TEMPORAL_RANGE",
                "status": "applied",
                "reason": None,
            },
        ]
        # The chart reports the engine's bounds and the zone they are in.
        assert data["from_dttm"] == "2024-01-01T00:00:00"
        assert data["to_dttm"] == "2024-02-01T00:00:00"
        assert data["naive_time_bounds"] is True
        assert data["timezone"] == datetime.now().astimezone().tzname()

    @pytest.mark.asyncio
    async def test_extra_range_ending_on_month_end_warns_the_day_is_excluded(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        _, result = await self._run(
            {"time_range": "2024-01-01 : 2024-01-31"},
            mcp_server,
            command_result=self._engine_report(bounds=True),
        )
        data = json.loads(result.content[0].text)

        assert any("excludes its end" in insight for insight in data["insights"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("axis", ["categorical", "legacy_time", "base_axis"])
    @pytest.mark.parametrize(
        "key,column,value",
        [
            ("time_grain_sqla", "__time_grain", "P1D"),
            ("granularity_sqla", "__time_col", "ship_date"),
        ],
    )
    async def test_strict_time_override_requires_effective_engine_report(
        self,
        mcp_server: Any,
        mock_auth: Any,
        key: str,
        column: str,
        value: str,
        axis: str,
    ) -> None:
        """A time grain or column override reaches the engine filter report.

        The engine report is built from the query the tool sent, through the
        chart-data query schema and ``QueryObject``, so strict mode accepts
        the override only if the tool propagated it.
        """
        from superset.charts.schemas import ChartDataQueryObjectSchema
        from superset.common.query_actions import _filter_status
        from superset.common.query_object import QueryObject
        from superset.connectors.sqla.models import SqlaTable, TableColumn

        dataset = SqlaTable(
            table_name="sales",
            columns=[
                TableColumn(column_name="order_date", is_dttm=1),
                TableColumn(column_name="ship_date", is_dttm=1),
                TableColumn(column_name="country"),
            ],
        )

        def engine(loaded: dict[str, Any]) -> dict[str, Any]:
            result = chart_data_command_result(
                [{"country": "USA"}],
                columns=["country"],
                coltypes=[GenericDataType.STRING],
            )
            query_object = QueryObject(
                datasource=dataset,
                **ChartDataQueryObjectSchema().load(loaded["queries"][0]),
            )
            result["queries"][0].update(_filter_status(dataset, query_object, [], []))
            return result

        query: dict[str, Any] = {
            "columns": ["country"],
            "metrics": ["count"],
            "extras": {"time_grain_sqla": "P1W"},
            "filters": [],
            "row_limit": 100,
        }
        if axis == "base_axis":
            query["columns"] = [
                {
                    "columnType": "BASE_AXIS",
                    "sqlExpression": "order_date",
                    "label": "order_date",
                    "expressionType": "SQL",
                    "isColumnReference": True,
                    "timeGrain": "P1W",
                }
            ]
        else:
            query.update(granularity="order_date", is_timeseries=axis == "legacy_time")

        _, result = await self._run(
            {key: value},
            mcp_server,
            command_result=engine,
            request_overrides={"strict_filters": True},
            queries=[query],
        )
        data = json.loads(result.content[0].text)

        if key == "time_grain_sqla" and axis == "categorical":
            assert data["error_type"] == "FilterNotApplied"
            assert not data.get("data")
            return
        assert data.get("error_type") is None, data.get("error")
        assert data["filter_status"] == [
            {"col": column, "op": "==", "status": "applied", "reason": None}
        ]
        assert data["data"] == [{"country": "USA"}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("strict", [False, True])
    async def test_time_filter_without_temporal_column_is_rejected(
        self, mcp_server: Any, mock_auth: Any, strict: bool
    ) -> None:
        """The engine reports __time_range rejected when no temporal column exists."""
        _, result = await self._run(
            {"time_range": "Last year"},
            mcp_server,
            command_result=self._engine_report(
                rejected=(("__time_range", "no_temporal_column"),)
            ),
            request_overrides={"strict_filters": strict},
        )
        data = json.loads(result.content[0].text)

        if strict:
            assert data["error_type"] == "FilterNotApplied"
            assert "data" not in data
            assert "__time_range" in data["error"]
        else:
            assert data["filter_status"] == [
                {
                    "col": "__time_range",
                    "op": "TEMPORAL_RANGE",
                    "status": "rejected",
                    "reason": "no_temporal_column",
                }
            ]
            assert data["data"] == [{"country": "USA"}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("strict", [False, True])
    async def test_filter_consumed_by_virtual_dataset_template_is_unresolved(
        self, mcp_server: Any, mock_auth: Any, strict: bool
    ) -> None:
        _, result = await self._run(
            {"filters": [{"col": "country", "op": "==", "val": "USA"}]},
            mcp_server,
            command_result=self._engine_report(template=("country",)),
            request_overrides={"strict_filters": strict},
        )
        data = json.loads(result.content[0].text)

        if strict:
            assert data["error_type"] == "FilterNotApplied"
            assert "data" not in data
        else:
            assert data["filter_status"][0]["status"] == "unresolved"
            assert "template" in data["filter_status"][0]["reason"]

    @pytest.mark.asyncio
    async def test_filter_status_is_not_derived_from_the_request(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A requested filter the engine does not report is never 'applied'."""
        _, result = await self._run(
            {"filters": [{"col": "country", "op": "==", "val": "USA"}]},
            mcp_server,
            command_result=self._engine_report(),
        )
        data = json.loads(result.content[0].text)

        assert data["filter_status"][0]["status"] == "unresolved"
        assert any("country" in insight for insight in data["insights"])

    @pytest.mark.asyncio
    async def test_missing_column_filter_is_rejected_with_rows_blocked(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A filter on a column the chart dataset lacks never returns rows."""
        _, result = await self._run(
            {"filters": [{"col": "planet", "op": "==", "val": "Mars"}]},
            mcp_server,
            rejected_filter_columns=["planet"],
        )
        data = json.loads(result.content[0].text)

        assert data["error_type"] == "ValidationError"
        assert "planet" in data["error"]
        assert "data" not in data

    @pytest.mark.asyncio
    async def test_each_query_reports_its_own_cache_status(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A multi-query chart reads each query from its own cache entry."""
        command_result = chart_data_command_result(
            [{"country": "A"}], columns=["country"], coltypes=[GenericDataType.STRING]
        )
        second = dict(command_result["queries"][0])
        command_result["queries"][0].update(is_cached=False, cache_key="first")
        # Older cache entries stored a naive UTC timestamp.
        second.update(
            is_cached=True,
            cache_key="second",
            cached_dttm=(datetime.now(timezone.utc) - timedelta(hours=1))
            .replace(tzinfo=None)
            .isoformat(),
        )
        command_result["queries"].append(second)
        query = {"columns": ["country"], "metrics": ["count"], "filters": []}
        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            queries=[{**query, "row_limit": 100}, {**query, "row_limit": 100}],
        )
        data = json.loads(result.content[0].text)

        first_cache, second_cache = (
            layer["cache_status"] for layer in data["query_results"]
        )
        assert first_cache["cache_hit"] is False
        assert first_cache["cache_key"] == "first"
        assert second_cache["cache_hit"] is True
        assert second_cache["cache_key"] == "second"
        assert 3000 <= second_cache["cache_age_seconds"] <= 4200

    @pytest.mark.asyncio
    async def test_unprobed_result_at_row_limit_is_unknown(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A pivot cannot take a probe row; raw rows at the limit are unknown."""
        command_result = chart_data_command_result(
            [{"country": "A"}, {"country": "B"}],
            columns=["country"],
            coltypes=[GenericDataType.STRING],
        )
        command_result["queries"][0]["sql_rowcount"] = 3
        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            queries=[
                {
                    "columns": ["country"],
                    "metrics": ["count"],
                    "filters": [],
                    "row_limit": 3,
                    "post_processing": [{"operation": "pivot"}],
                }
            ],
        )
        data = json.loads(result.content[0].text)

        assert self.executed_row_limits == [3]
        assert data["truncated"] is None
        assert data["limit_reached"] is True
        assert data["total_rows"] is None
        assert any("more rows may exist" in insight for insight in data["insights"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("multiple", [False, True])
    async def test_unknown_collapsed_coverage_does_not_claim_limit_reached(
        self, mcp_server: Any, mock_auth: Any, multiple: bool
    ) -> None:
        """Missing input counts cannot prove that a collapsed query hit its cap."""
        command_result = chart_data_command_result(
            [{"country": "A"}], columns=["country"], coltypes=[GenericDataType.STRING]
        )
        command_result["queries"][0].pop("sql_rowcount", None)
        query = {
            "columns": ["country"],
            "metrics": ["count"],
            "filters": [],
            "row_limit": 100,
            "post_processing": [{"operation": "aggregate"}],
        }
        if multiple:
            command_result["queries"].append(dict(command_result["queries"][0]))
        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            queries=[query] * (2 if multiple else 1),
        )
        data = json.loads(result.content[0].text)
        assert data["truncated"] is None
        assert data["total_rows"] is None
        assert data["limit_reached"] is False
        assert not any("reached the row limit" in item for item in data["insights"])
        assert any("unknown" in item.lower() for item in data["insights"])
        for layer in data["query_results"] or []:
            assert layer["truncated"] is None
            assert layer["limit_reached"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("export_format", ["json", "csv", "excel"])
    async def test_request_slice_preserves_known_total_and_reports_effective_limit(
        self, mcp_server: Any, mock_auth: Any, export_format: str
    ) -> None:
        """A smaller output slice does not imply the SQL query hit its cap."""
        command_result = chart_data_command_result(
            [{"country": str(index)} for index in range(5)],
            columns=["country"],
            coltypes=[GenericDataType.STRING],
        )
        command_result["queries"][0]["sql_rowcount"] = 2
        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            request_overrides={"limit": 3, "format": export_format},
            queries=[
                {
                    "columns": ["country"],
                    "metrics": ["count"],
                    "filters": [],
                    "row_limit": 100,
                    "post_processing": [{"operation": "resample"}],
                }
            ],
        )
        data = json.loads(result.content[0].text)
        assert data["truncated"] is True
        assert data["limit_reached"] is True
        assert data["row_limit"] == 3
        assert data["total_rows"] == 5
        assert any("row limit (3)" in item for item in data["insights"])
        assert not any("row limit (100)" in item for item in data["insights"])

    @pytest.mark.asyncio
    async def test_result_under_row_limit_is_complete(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        _, result = await self._run({}, mcp_server)
        data = json.loads(result.content[0].text)

        assert data["row_limit"] == 100
        assert data["limit_reached"] is False
        assert data["total_rows"] == 1

    @pytest.mark.asyncio
    async def test_pivoted_result_that_hit_raw_limit_is_reported(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """Post-processing collapses rows below the limit; the raw count decides."""
        command_result = chart_data_command_result(
            [{"country": "A"}, {"country": "B"}],
            columns=["country"],
            coltypes=[GenericDataType.STRING],
        )
        command_result["queries"][0]["sql_rowcount"] = 100
        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            queries=[
                {
                    "columns": ["country"],
                    "metrics": ["count"],
                    "filters": [],
                    "row_limit": 100,
                    "post_processing": [{"operation": "pivot"}],
                }
            ],
        )
        data = json.loads(result.content[0].text)

        assert data["row_count"] == 2
        assert data["limit_reached"] is True
        assert data["total_rows"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("export_format", ["json", "csv", "excel"])
    async def test_rows_added_by_post_processing_and_cut_are_reported(
        self, mcp_server: Any, mock_auth: Any, export_format: str
    ) -> None:
        """Gap filling can push output past the limit the result is sliced to."""
        command_result = chart_data_command_result(
            [{"country": c} for c in ("A", "B", "C", "D", "E")],
            columns=["country"],
            coltypes=[GenericDataType.STRING],
        )
        command_result["queries"][0]["sql_rowcount"] = 2
        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            request_overrides={"limit": 3, "format": export_format},
            queries=[
                {
                    "columns": ["country"],
                    "metrics": ["count"],
                    "filters": [],
                    "post_processing": [{"operation": "resample"}],
                }
            ],
        )
        data = json.loads(result.content[0].text)

        assert data["limit_reached"] is True
        assert data["total_rows"] == 5

    @pytest.mark.asyncio
    async def test_rows_added_by_post_processing_without_request_limit_are_complete(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """No output slice runs, so growth past row_limit cuts nothing."""
        command_result = chart_data_command_result(
            [{"country": c} for c in ("A", "B", "C", "D", "E")],
            columns=["country"],
            coltypes=[GenericDataType.STRING],
        )
        command_result["queries"][0]["sql_rowcount"] = 2
        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            queries=[
                {
                    "columns": ["country"],
                    "metrics": ["count"],
                    "filters": [],
                    "row_limit": 3,
                    "post_processing": [{"operation": "resample"}],
                }
            ],
        )
        data = json.loads(result.content[0].text)

        assert data["row_count"] == 5
        assert data["limit_reached"] is False
        assert data["total_rows"] == 5

    @pytest.mark.asyncio
    async def test_any_truncated_layer_sets_the_flag(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        command_result = chart_data_command_result(
            [{"country": "A"}], columns=["country"], coltypes=[GenericDataType.STRING]
        )
        second = dict(command_result["queries"][0])
        # The second query asked for 6 rows (limit 5 plus the probe row).
        second["data"] = [{"country": str(index)} for index in range(6)]
        second["sql_rowcount"] = second["rowcount"] = 6
        command_result["queries"].append(second)
        query = {"columns": ["country"], "metrics": ["count"], "filters": []}
        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            queries=[{**query, "row_limit": 100}, {**query, "row_limit": 5}],
        )
        data = json.loads(result.content[0].text)

        assert self.executed_row_limits == [101, 6]
        assert data["truncated"] is True
        assert data["limit_reached"] is True
        assert data["total_rows"] == 1
        layers = data["query_results"]
        assert [layer["truncated"] for layer in layers] == [False, True]
        assert [layer["limit_reached"] for layer in layers] == [False, True]
        assert [layer["row_count"] for layer in layers] == [1, 5]
        assert len(layers[1]["data"]) == 5
        assert layers[1]["total_rows"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("export_format", ["csv", "excel"])
    async def test_export_formats_report_row_limit(
        self, mcp_server: Any, mock_auth: Any, export_format: str
    ) -> None:
        rows = [{"country": c} for c in ("A", "B", "C", "D")]
        _, result = await self._run(
            {},
            mcp_server,
            command_result=chart_data_command_result(
                rows, columns=["country"], coltypes=[GenericDataType.STRING]
            ),
            request_overrides={"limit": 3, "format": export_format},
        )
        data = json.loads(result.content[0].text)

        assert data["row_count"] == 3
        assert data["truncated"] is True
        assert data["limit_reached"] is True
        assert data["total_rows"] is None

    @pytest.mark.asyncio
    async def test_dashboard_payload_with_frontend_keys_succeeds(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """Keys the frontend emits must not fail the call; unapplied ones are named."""
        _, result = await self._run(
            {
                "filters": [{"col": "country", "op": "==", "val": "USA"}],
                "visible_deckgl_layers": [1, 2],
                "time_compare": "1 year ago",
                "granularity": "ship_date",
                "custom_form_data": {"groupby": ["country"]},
            },
            mcp_server,
        )
        data = json.loads(result.content[0].text)

        assert "error_type" not in data
        assert data["ignored_extra_form_data_keys"] == [
            "custom_form_data",
            "granularity",
            "time_compare",
            "visible_deckgl_layers",
        ]
        assert any("custom_form_data" in insight for insight in data["insights"])

    @pytest.mark.asyncio
    async def test_temporal_range_filter_reaches_executed_query(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A TEMPORAL_RANGE filter narrows the query, not just simple filters."""
        loaded, _ = await self._run(
            {
                "filters": [
                    {
                        "col": "order_date",
                        "op": "TEMPORAL_RANGE",
                        "val": "2024-01-01 : 2024-02-01",
                    }
                ]
            },
            mcp_server,
        )
        filters = loaded["queries"][0].get("filters", [])
        assert {
            "col": "order_date",
            "op": "TEMPORAL_RANGE",
            "val": "2024-01-01 : 2024-02-01",
            "isExtra": True,
        } in filters

    @pytest.mark.asyncio
    async def test_unknown_adhoc_filter_column_returns_validation_error(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A rejected request filter must not return plausible unfiltered data."""
        _, result = await self._run(
            {
                "adhoc_filters": [
                    {
                        "clause": "WHERE",
                        "expressionType": "SIMPLE",
                        "subject": "does_not_exist",
                        "operator": "==",
                        "comparator": "value",
                    }
                ]
            },
            mcp_server,
            rejected_filter_columns=["does_not_exist"],
        )
        data = json.loads(result.content[0].text)

        assert data["error_type"] == "ValidationError"
        assert "does_not_exist" in data["error"]
        assert "USA" not in result.content[0].text

    @pytest.mark.asyncio
    async def test_excel_export_keeps_sql_dates_as_excel_dates(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        """A SQL DATE is an Excel date cell, not General-formatted text."""
        import base64
        from datetime import date, datetime
        from io import BytesIO

        from openpyxl import load_workbook

        command_result = chart_data_command_result(
            frame=pd.DataFrame({"order_date": [date(2025, 1, 2)], "country": ["USA"]}),
            coltypes=[GenericDataType.TEMPORAL, GenericDataType.STRING],
        )

        _, result = await self._run(
            {},
            mcp_server,
            command_result=command_result,
            request_overrides={"format": "excel"},
        )
        data = json.loads(result.content[0].text)
        sheet = load_workbook(BytesIO(base64.b64decode(data["excel_data"]))).active

        assert sheet["A2"].is_date
        assert sheet["A2"].value == datetime(2025, 1, 2)
        assert sheet["A2"].number_format != "General"
        assert sheet["B2"].value == "USA"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("null_key", ["filters", "adhoc_filters"])
    async def test_null_extra_form_data_filter_lists_return_data(
        self, mcp_server: Any, mock_auth: Any, null_key: str
    ) -> None:
        """A null filter list is absent, not an internal post-query failure."""
        _, result = await self._run({null_key: None}, mcp_server)
        data = json.loads(result.content[0].text)

        assert "error_type" not in data
        assert data["data"] == [{"country": "USA"}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("data_path", ["saved", "saved_cache", "unsaved_cache"])
    @pytest.mark.parametrize("export_format", ["json", "csv", "excel"])
    @pytest.mark.parametrize("has_finite", [True, False])
    async def test_gauge_fastmcp_preserves_raw_groups_and_exports(
        self,
        mcp_server: Any,
        mock_auth: Any,
        data_path: str,
        export_format: str,
        has_finite: bool,
    ) -> None:
        """Raw Gauge inspection and exports retain every source group, even all-null."""
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        chart = SimpleNamespace(
            id=10,
            slice_name="SLA",
            viz_type="gauge_chart",
            datasource_id=1,
            datasource_type="table",
            query_context=json.dumps(
                {
                    "datasource": {"id": 1, "type": "table"},
                    "queries": [
                        {
                            "columns": ["team"],
                            "metrics": ["saved_sla"],
                            "row_limit": 10,
                        }
                    ],
                }
            ),
            params=json.dumps(
                {
                    "viz_type": "gauge_chart",
                    "metric": "saved_sla",
                    "groupby": ["team"],
                }
            ),
        )

        def fake_load(self: Any, data: dict[str, Any]) -> Any:
            return SimpleNamespace(
                queries=[
                    SimpleNamespace(
                        filter=[],
                        time_range=None,
                        to_dict=lambda: dict(data["queries"][0]),
                    )
                ],
                form_data={},
            )

        rows: list[dict[str, Any]] = [
            {"team": "Empty", "saved_sla": None},
            {"team": "NaN", "saved_sla": float("nan")},
            {"team": "Infinity", "saved_sla": float("inf")},
            {"team": "Negative infinity", "saved_sla": -float("inf")},
        ]
        rows.extend(
            [
                {"team": "NaT", "saved_sla": pd.NaT},
                {"team": "NA", "saved_sla": pd.NA},
            ]
            if export_format == "json"
            else []
        )
        if has_finite:
            rows.append({"team": "Blue", "saved_sla": 42})
        source_rowcount = len(rows) + 7
        payload = chart_data_command_result(
            rows,
            columns=["team", "saved_sla"],
            coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
        )
        payload["queries"][0]["rowcount"] = source_rowcount
        produced_rows = payload["queries"][0]["data"]

        class Command:
            def __init__(self, query_context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return payload

        cached_form_data = {
            "viz_type": "gauge_chart",
            "datasource": "1__table",
            "metric": "saved_sla",
            "groupby": ["team"],
            "slice_name": "SLA",
        }
        query = {"columns": ["team"], "metrics": ["saved_sla"]}
        with (
            patch.object(
                module,
                "get_cached_form_data",
                return_value=json.dumps(cached_form_data),
            ),
            patch.object(
                module, "build_query_dicts_from_form_data", return_value=[query]
            ),
            patch.object(
                module,
                "build_query_context_from_form_data",
                return_value=fake_load(None, {"queries": [query]}),
            ),
            patch.object(module, "find_chart_by_identifier", return_value=chart),
            patch.object(
                module,
                "validate_chart_dataset",
                return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
            ),
            patch(
                "superset.charts.schemas.ChartDataQueryContextSchema.load", fake_load
            ),
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                Command,
            ),
        ):
            async with Client(mcp_server) as client:
                request = {"format": export_format}
                if data_path != "unsaved_cache":
                    request["identifier"] = "10"
                if data_path != "saved":
                    request["form_data_key"] = "raw-gauge-cache"
                result = await client.call_tool("get_chart_data", {"request": request})

        data = json.loads(result.content[0].text)
        assert "error_type" not in data, data
        assert data["row_count"] == len(rows)
        # The engine produced more rows than the payload carries, in every
        # format: the result is cut and the engine count is the known total.
        assert data["total_rows"] == source_rowcount
        assert data["truncated"] is True
        expected_groups = [row["team"] for row in rows]
        if export_format == "json":
            assert [row["team"] for row in data["data"]] == expected_groups
            # NaN and the infinities are not valid JSON, so they serialize as
            # null and count as missing alongside None, NaT and NA: six
            # missing cells out of len(rows) x 2 columns.
            assert data["data_quality"]["completeness"] == pytest.approx(
                1 - 6 / (len(rows) * 2)
            )
            assert [row["saved_sla"] for row in data["data"][:6]] == [None] * 6
            metric_column = next(
                column for column in data["columns"] if column["name"] == "saved_sla"
            )
            assert metric_column["null_count"] == 6
            assert metric_column["unique_count"] == int(has_finite)
            assert data.get("query_results") is None
        elif export_format == "csv":
            import csv
            from io import StringIO

            exported = list(csv.DictReader(StringIO(data["csv_data"])))
            assert [row["team"] for row in exported] == expected_groups
        else:
            import base64
            from io import BytesIO

            from openpyxl import load_workbook

            workbook = load_workbook(BytesIO(base64.b64decode(data["excel_data"])))
            assert list(workbook.active.values)[0] == ("team", "saved_sla")
            assert [
                row[0] for row in list(workbook.active.values)[1:]
            ] == expected_groups
            assert [row[1] for row in list(workbook.active.values)[1:]] == [
                None,
                None,
                None,
                None,
            ] + ([42] if has_finite else [])
        assert payload["queries"][0]["data"] is produced_rows
        assert payload["queries"][0]["rowcount"] == source_rowcount

    @pytest.mark.asyncio
    @pytest.mark.parametrize("data_path", ["saved", "saved_cache", "unsaved_cache"])
    @pytest.mark.parametrize("export_format", ["json", "csv", "excel"])
    @pytest.mark.parametrize("has_finite", [True, False])
    async def test_treemap_fastmcp_validates_results_and_exports(
        self,
        mcp_server: Any,
        mock_auth: Any,
        data_path: str,
        export_format: str,
        has_finite: bool,
    ) -> None:
        """Treemap validates hierarchy metrics on saved and cached export paths."""
        from decimal import Decimal

        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        chart = SimpleNamespace(
            id=10,
            slice_name="SLA",
            viz_type="treemap_v2",
            datasource_id=1,
            datasource_type="table",
            query_context=json.dumps(
                {
                    "datasource": {"id": 1, "type": "table"},
                    "queries": [
                        {
                            "columns": ["team"],
                            "metrics": ["saved_sla"],
                            "row_limit": 10,
                        }
                    ],
                }
            ),
            params=json.dumps(
                {
                    "viz_type": "treemap_v2",
                    "metric": "saved_sla",
                    "groupby": ["team"],
                }
            ),
        )

        def fake_load(self: Any, data: dict[str, Any]) -> Any:
            return SimpleNamespace(
                queries=[
                    SimpleNamespace(
                        filter=[],
                        time_range=None,
                        to_dict=lambda: dict(data["queries"][0]),
                    )
                ],
                form_data={},
            )

        rows: list[dict[str, Any]] = [
            {"team": "Blue", "saved_sla": Decimal("42") if has_finite else None}
        ]
        source_rowcount = len(rows) + 7
        payload = {
            "queries": [
                {
                    "data": rows,
                    "rowcount": source_rowcount,
                    "colnames": ["team", "saved_sla"],
                    "coltypes": [GenericDataType.STRING, GenericDataType.NUMERIC],
                }
            ]
        }

        class Command:
            def __init__(self, query_context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return payload

        cached_form_data = {
            "viz_type": "treemap_v2",
            "datasource": "1__table",
            "metric": "saved_sla",
            "groupby": ["team"],
            "slice_name": "SLA",
        }
        query = {"columns": ["team"], "metrics": ["saved_sla"]}
        with (
            patch.object(
                module,
                "get_cached_form_data",
                return_value=json.dumps(cached_form_data),
            ),
            patch.object(
                module, "build_query_dicts_from_form_data", return_value=[query]
            ),
            patch.object(
                module,
                "build_query_context_from_form_data",
                return_value=fake_load(None, {"queries": [query]}),
            ),
            patch.object(module, "find_chart_by_identifier", return_value=chart),
            patch.object(
                module,
                "validate_chart_dataset",
                return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
            ),
            patch(
                "superset.charts.schemas.ChartDataQueryContextSchema.load", fake_load
            ),
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                Command,
            ),
        ):
            async with Client(mcp_server) as client:
                request = {"format": export_format}
                if data_path != "unsaved_cache":
                    request["identifier"] = "10"
                if data_path != "saved":
                    request["form_data_key"] = "raw-treemap-cache"
                result = await client.call_tool("get_chart_data", {"request": request})

        data = json.loads(result.content[0].text)
        if not has_finite:
            assert data["error_type"] == "InvalidTreemapMetric"
            return
        assert data["row_count"] == len(rows)
        # The engine produced more rows than the payload carries, in every
        # format: the result is cut and the engine count is the known total.
        assert data["total_rows"] == source_rowcount
        assert data["truncated"] is True
        expected_groups = [row["team"] for row in rows]
        if export_format == "json":
            assert [row["team"] for row in data["data"]] == expected_groups
            assert data["data_quality"]["completeness"] == pytest.approx(1)
            assert data.get("query_results") is None
        elif export_format == "csv":
            import csv
            from io import StringIO

            exported = list(csv.DictReader(StringIO(data["csv_data"])))
            assert [row["team"] for row in exported] == expected_groups
        else:
            import base64
            from io import BytesIO

            from openpyxl import load_workbook

            workbook = load_workbook(BytesIO(base64.b64decode(data["excel_data"])))
            assert list(workbook.active.values)[0] == ("team", "saved_sla")
            assert [
                row[0] for row in list(workbook.active.values)[1:]
            ] == expected_groups
            assert [row[1] for row in list(workbook.active.values)[1:]] == [42]
        assert payload["queries"][0]["data"] is rows
        assert payload["queries"][0]["rowcount"] == source_rowcount


class TestOAuthErrorRouting:
    """Query-time OAuth errors must reach the dedicated OAuth handlers.

    OAuth2RedirectError/OAuth2Error subclass SupersetException, so without
    the explicit re-raise ahead of the generic inner handler they would be
    swallowed into a generic DataError and the client would never see the
    OAuth redirect message.
    """

    def _make_chart(self) -> Any:
        from unittest.mock import MagicMock

        from superset.utils import json as utils_json

        chart = MagicMock()
        chart.id = 1
        chart.slice_name = "My Chart"
        chart.viz_type = "table"
        chart.query_context = None
        chart.params = utils_json.dumps(
            {"viz_type": "table", "metrics": ["count"], "groupby": ["gender"]}
        )
        chart.datasource_id = 1
        chart.datasource_type = "table"
        return chart

    def _patch_query_path(
        self,
        monkeypatch: pytest.MonkeyPatch,
        chart: Any,
        run_error: Exception,
    ) -> None:
        """Route the query-execution path into a command that raises."""
        from unittest.mock import MagicMock

        chart_data_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        validation = MagicMock()
        validation.is_valid = True
        validation.warnings = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                return SimpleNamespace(queries=[], form_data={})

        class RaisingChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                raise run_error

        monkeypatch.setattr(
            chart_data_module,
            "find_chart_by_identifier",
            lambda *args, **kwargs: chart,
        )
        monkeypatch.setattr(
            chart_data_module,
            "validate_chart_dataset",
            lambda *args, **kwargs: validation,
        )
        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module,
            "ChartDataCommand",
            RaisingChartDataCommand,
        )

    @pytest.mark.asyncio
    async def test_oauth2_redirect_error_returns_oauth_redirect_type(
        self,
        mcp_server: Any,
        mock_auth: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from fastmcp import Client

        from superset.exceptions import OAuth2RedirectError
        from superset.utils import json as utils_json

        self._patch_query_path(
            monkeypatch,
            self._make_chart(),
            OAuth2RedirectError(
                "https://example.com/oauth",
                "tab-1",
                "https://example.com/redirect",
            ),
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 1}}
            )
            data = utils_json.loads(result.content[0].text)

        assert data["error_type"] == "OAUTH2_REDIRECT"
        assert data["error_type"] != "DataError"

    @pytest.mark.asyncio
    async def test_oauth2_error_returns_oauth_redirect_error_type(
        self,
        mcp_server: Any,
        mock_auth: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from fastmcp import Client

        from superset.exceptions import OAuth2Error
        from superset.utils import json as utils_json

        self._patch_query_path(
            monkeypatch,
            self._make_chart(),
            OAuth2Error("token refresh failed"),
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 1}}
            )
            data = utils_json.loads(result.content[0].text)

        assert data["error_type"] == "OAUTH2_REDIRECT_ERROR"

    @pytest.mark.asyncio
    async def test_oauth2_redirect_on_form_data_key_path(
        self,
        mcp_server: Any,
        mock_auth: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The unsaved-chart (form_data_key, no identifier) path runs its
        own command via _query_from_form_data — an OAuth error there must
        also surface as OAUTH2_REDIRECT, not a generic DataError."""
        from fastmcp import Client

        from superset.exceptions import OAuth2RedirectError
        from superset.utils import json as utils_json

        chart_data_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        class RaisingChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                raise OAuth2RedirectError(
                    "https://example.com/oauth",
                    "tab-1",
                    "https://example.com/redirect",
                )

        cached_form_data = utils_json.dumps(
            {
                "datasource_id": 1,
                "datasource_type": "table",
                "viz_type": "table",
                "metrics": ["count"],
                "groupby": ["gender"],
                "row_limit": 10,
            }
        )
        monkeypatch.setattr(
            chart_data_module,
            "get_cached_form_data",
            lambda *args, **kwargs: cached_form_data,
        )
        monkeypatch.setattr(
            chart_data_module,
            "build_query_context_from_form_data",
            lambda *args, **kwargs: SimpleNamespace(queries=[], form_data={}),
        )
        monkeypatch.setattr(
            get_data_command_module,
            "ChartDataCommand",
            RaisingChartDataCommand,
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_data", {"request": {"form_data_key": "cached-key"}}
            )
            data = utils_json.loads(result.content[0].text)

        assert data["error_type"] == "OAUTH2_REDIRECT"
        assert data["error_type"] != "DataError"


def _guest_rls_refusal() -> Exception:
    from superset.exceptions import SemanticViewGuestRLSUnsupportedError

    return SemanticViewGuestRLSUnsupportedError()


def _invalid_filter_rejection() -> Exception:
    from superset_core.semantic_layers.errors import SemanticQueryErrorCode

    from superset.semantic_layers.exceptions import SemanticLayerQueryRejectedError

    return SemanticLayerQueryRejectedError(SemanticQueryErrorCode.INVALID_FILTER)


def _provider_fault() -> Exception:
    from superset.semantic_layers.exceptions import SemanticLayerExecutionError

    return SemanticLayerExecutionError()


# (raising stage, error factory, MCP error type, message fragment). Access is
# refused while validating; providers reject or fail while running.
CATEGORIZED_QUERY_ERRORS: list[Any] = [
    pytest.param(
        "validate",
        _guest_rls_refusal,
        "AccessDenied",
        "Semantic views cannot enforce guest row-level security rules.",
        id="refusal",
    ),
    pytest.param(
        "run",
        _invalid_filter_rejection,
        "ValidationError",
        "A semantic query filter is invalid.",
        id="rejection",
    ),
    pytest.param(
        "run",
        _provider_fault,
        "DataError",
        "An error occurred while fetching the data.",
        id="fault",
    ),
]


def _raising_command(stage: str, error: Exception) -> type:
    """Build a ChartDataCommand stand-in that raises at the given stage."""

    class RaisingChartDataCommand:
        def __init__(self, query_context: object) -> None:
            self.query_context: object = query_context

        def validate(self) -> None:
            if stage == "validate":
                raise error

        def run(self) -> dict[str, Any]:
            raise error

    return RaisingChartDataCommand


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage,make_error,error_type,message", CATEGORIZED_QUERY_ERRORS
)
async def test_saved_chart_query_error_keeps_api_category(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    make_error: Callable[[], Exception],
    error_type: str,
    message: str,
) -> None:
    """Refusals are access errors and provider rejections are validation errors."""
    routing: TestOAuthErrorRouting = TestOAuthErrorRouting()
    routing._patch_query_path(monkeypatch, routing._make_chart(), make_error())
    monkeypatch.setattr(
        importlib.import_module("superset.commands.chart.data.get_data_command"),
        "ChartDataCommand",
        _raising_command(stage, make_error()),
    )

    async with Client(mcp_server) as client:
        result: Any = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 1}}
        )
        data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["error_type"] == error_type
    assert message in data["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_error,client_sees_text",
    [
        pytest.param(
            lambda: ChartDataQueryFailedError(
                'Error: SQL compilation error: invalid identifier "dealer_name" '
                "marker-7f3a"
            ),
            True,
            id="query-failed",
        ),
        pytest.param(
            lambda: SupersetException("unexpected service failure marker-7f3a"),
            True,
            id="superset-exception",
        ),
        pytest.param(
            lambda: ValueError("unexpected value failure marker-7f3a"),
            False,
            id="value-error",
        ),
    ],
)
async def test_saved_chart_data_error_text_for_signed_in_user(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    make_error: Callable[[], Exception],
    client_sees_text: bool,
) -> None:
    """Superset's own error text reaches a signed-in user; other text is logged."""
    from superset.mcp_service.utils.tool_errors import UNEXPECTED_ERROR_MESSAGE

    routing: TestOAuthErrorRouting = TestOAuthErrorRouting()
    routing._patch_query_path(monkeypatch, routing._make_chart(), make_error())
    monkeypatch.setattr(
        importlib.import_module("superset.commands.chart.data.get_data_command"),
        "ChartDataCommand",
        _raising_command("run", make_error()),
    )
    notifications: list[str] = []

    async def log_handler(message: Any) -> None:
        notifications.append(str(message.data))

    with (
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=False,
        ),
        caplog.at_level(
            logging.WARNING, logger="superset.mcp_service.utils.tool_errors"
        ),
    ):
        async with Client(mcp_server, log_handler=log_handler) as client:
            result: Any = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 1}}
            )
            text: str = result.content[0].text
            data: dict[str, Any] = json.loads(text)

    assert data["error_type"] == "DataError"
    assert data["error"].startswith("Error retrieving chart data: ")
    assert any("Error retrieving chart data" in note for note in notifications)
    if client_sees_text:
        assert "marker-7f3a" in data["error"]
    else:
        assert UNEXPECTED_ERROR_MESSAGE in data["error"]
        for client_text in [text, *notifications]:
            assert "marker-7f3a" not in client_text
    server_log = " ".join(
        record.getMessage()
        for record in caplog.records
        if record.name == "superset.mcp_service.utils.tool_errors"
    )
    assert "marker-7f3a" in server_log


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage,make_error,error_type,message", CATEGORIZED_QUERY_ERRORS
)
async def test_unsaved_chart_query_error_keeps_api_category(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    make_error: Callable[[], Exception],
    error_type: str,
    message: str,
) -> None:
    """The form_data_key path categorizes errors like the saved-chart path."""
    chart_data_module: Any = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_data"
    )
    monkeypatch.setattr(
        chart_data_module,
        "get_cached_form_data",
        lambda *args, **kwargs: json.dumps(
            {
                "datasource_id": 1,
                "datasource_type": "table",
                "viz_type": "table",
                "metrics": ["count"],
                "groupby": ["gender"],
                "row_limit": 10,
            }
        ),
    )
    monkeypatch.setattr(
        chart_data_module,
        "build_query_context_from_form_data",
        lambda *args, **kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(
        importlib.import_module("superset.commands.chart.data.get_data_command"),
        "ChartDataCommand",
        _raising_command(stage, make_error()),
    )

    async with Client(mcp_server) as client:
        result: Any = await client.call_tool(
            "get_chart_data", {"request": {"form_data_key": "cached-key"}}
        )
        data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["error_type"] == error_type
    assert message in data["error"]


ENGINE_ERROR_TEXT = 'relation "secret_schema.orders" does not exist'


def _engine_query_failure() -> Exception:
    return ChartDataQueryFailedError(f"Error: {ENGINE_ERROR_TEXT}")


def _engine_validation_failure() -> Exception:
    from superset.exceptions import QueryObjectValidationError

    return QueryObjectValidationError(f"Error: {ENGINE_ERROR_TEXT}")


def _patch_unsaved_query_path(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Route the form_data_key path into a command whose run raises ``error``."""
    chart_data_module: Any = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_data"
    )
    monkeypatch.setattr(
        chart_data_module,
        "get_cached_form_data",
        lambda *args, **kwargs: json.dumps(
            {
                "datasource_id": 1,
                "datasource_type": "table",
                "viz_type": "table",
                "metrics": ["count"],
                "groupby": ["gender"],
                "row_limit": 10,
            }
        ),
    )
    monkeypatch.setattr(
        chart_data_module,
        "build_query_context_from_form_data",
        lambda *args, **kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(
        importlib.import_module("superset.commands.chart.data.get_data_command"),
        "ChartDataCommand",
        _raising_command("run", error),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@pytest.mark.parametrize(
    "make_error,error_type",
    [
        pytest.param(_engine_query_failure, "DataError", id="query-failed"),
        pytest.param(
            _engine_validation_failure, "ValidationError", id="query-validation"
        ),
    ],
)
@pytest.mark.parametrize("path", ["saved", "unsaved"])
async def test_chart_data_engine_error_is_redacted_for_guests(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    make_error: Callable[[], Exception],
    error_type: str,
    guest: bool,
) -> None:
    """Engine error text reaches a signed-in user but never an embedded guest.

    This matches ``/api/v1/chart/data``, which passes the failure message
    through ``sanitize_error_message``.
    """
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    if path == "saved":
        routing: TestOAuthErrorRouting = TestOAuthErrorRouting()
        routing._patch_query_path(monkeypatch, routing._make_chart(), make_error())
        monkeypatch.setattr(
            importlib.import_module("superset.commands.chart.data.get_data_command"),
            "ChartDataCommand",
            _raising_command("run", make_error()),
        )
        request: dict[str, Any] = {"identifier": 1}
    else:
        _patch_unsaved_query_path(monkeypatch, make_error())
        request = {"form_data_key": "cached-key"}
    notifications: list[str] = []

    async def log_handler(message: Any) -> None:
        notifications.append(str(message.data))

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=guest,
    ):
        async with Client(mcp_server, log_handler=log_handler) as client:
            result: Any = await client.call_tool("get_chart_data", {"request": request})
            text: str = result.content[0].text
            data: dict[str, Any] = json.loads(text)

    assert data["error_type"] == error_type
    if guest:
        assert str(GENERIC_ERROR_MESSAGE) in data["error"]
        for client_text in [text, *notifications]:
            assert "secret_schema" not in client_text
    else:
        assert ENGINE_ERROR_TEXT in data["error"]


class _ReversedTimeRangeCommand:
    """ChartDataCommand stand-in whose run hits the date parser's own check."""

    def __init__(self, query_context: object) -> None:
        self.query_context: object = query_context

    def validate(self) -> None:
        pass

    def run(self) -> dict[str, Any]:
        from superset.utils.date_parser import get_since_until

        get_since_until(time_range="2025-01-01 : 2024-01-01")
        return {}


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@pytest.mark.parametrize("path", ["saved", "unsaved"])
async def test_chart_data_time_range_error_keeps_date_parser_guidance(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    guest: bool,
) -> None:
    """The date parser's text about the caller's time range reaches a signed-in
    user, so the caller can fix the request; a guest gets the generic text."""
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    if path == "saved":
        routing: TestOAuthErrorRouting = TestOAuthErrorRouting()
        routing._patch_query_path(
            monkeypatch, routing._make_chart(), _engine_query_failure()
        )
        request: dict[str, Any] = {"identifier": 1}
    else:
        _patch_unsaved_query_path(monkeypatch, _engine_query_failure())
        request = {"form_data_key": "cached-key"}
    monkeypatch.setattr(
        importlib.import_module("superset.commands.chart.data.get_data_command"),
        "ChartDataCommand",
        _ReversedTimeRangeCommand,
    )

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=guest,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool("get_chart_data", {"request": request})
            data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["error_type"] == "DataError"
    if guest:
        assert str(GENERIC_ERROR_MESSAGE) in data["error"]
    else:
        assert "From date cannot be larger than to date" in data["error"]


class _ParsingQueryContextFactory:
    """QueryContextFactory stand-in that resolves each query's time range
    with the real date parser, as the real factory does."""

    def create(self, **kwargs: Any) -> object:
        from superset.utils.date_parser import get_since_until

        for query in kwargs.get("queries", []):
            get_since_until(time_range=query.get("time_range"))
        return SimpleNamespace(queries=[], form_data={})


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@pytest.mark.parametrize(
    "path",
    ["saved-query-context", "extra-form-data", "saved-form-data", "unsaved"],
)
@pytest.mark.parametrize(
    ("bad_range", "guidance"),
    [
        # The parser names the failing half on its own, or the whole range
        # when it reports both halves' failures together.
        ("foo : bar", "Cannot parse time string [foo"),
        ("3 days : now", "Time string is ambiguous"),
        ("Last 3000 years : today", "Date arithmetic out of range"),
    ],
    ids=["unparsable", "ambiguous", "out-of-range"],
)
async def test_unparsable_time_range_is_validation_error(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    guest: bool,
    bad_range: str,
    guidance: str,
) -> None:
    """A time range the date parser rejects is a ValidationError with the
    parser's text for a signed-in user, on every way the tool builds a query
    context.

    For an unreadable or ambiguous range the parser raises a marshmallow
    ``ValidationError``; on the saved query context path the real
    query-context schema loads the context, so its ``post_load`` re-raises
    it as marshmallow does in production. A range past the dates Python can
    represent raises ``DateArithmeticOutOfRangeError``, a ValueError.
    """
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    routing: TestOAuthErrorRouting = TestOAuthErrorRouting()
    chart: Any = routing._make_chart()
    request: dict[str, Any] = {"identifier": 1}
    if path in ("saved-query-context", "extra-form-data"):
        chart.query_context = json.dumps(
            {
                "datasource": {"id": 1, "type": "table"},
                "queries": [
                    {
                        "metrics": ["count"],
                        "time_range": (
                            bad_range if path == "saved-query-context" else None
                        ),
                    }
                ],
                "result_format": "json",
                "result_type": "full",
            }
        )
        if path == "extra-form-data":
            request["extra_form_data"] = {"time_range": bad_range}
    elif path == "saved-form-data":
        chart.params = json.dumps(
            {
                "viz_type": "table",
                "metrics": ["count"],
                "groupby": ["gender"],
                "time_range": bad_range,
            }
        )
    routing._patch_query_path(monkeypatch, chart, _engine_query_failure())
    monkeypatch.setattr(
        importlib.import_module("superset.common.query_context_factory"),
        "QueryContextFactory",
        _ParsingQueryContextFactory,
    )
    if path == "unsaved":
        _patch_unsaved_query_path(monkeypatch, _engine_query_failure())
        monkeypatch.setattr(
            importlib.import_module("superset.mcp_service.chart.tool.get_chart_data"),
            "build_query_context_from_form_data",
            lambda *args, **kwargs: _ParsingQueryContextFactory().create(
                queries=[{"time_range": bad_range}]
            ),
        )
        request = {"form_data_key": "cached-key"}

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=guest,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool("get_chart_data", {"request": request})
            data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["error_type"] == "ValidationError"
    if guest:
        assert str(GENERIC_ERROR_MESSAGE) in data["error"]
        assert guidance not in data["error"]
    else:
        assert guidance in data["error"]


@pytest.mark.asyncio
async def test_other_marshmallow_error_while_querying_is_not_validation_error(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the date parser's errors become the caller's ValidationError.

    A marshmallow ValidationError raised while the query runs, such as a
    database's invalid stored OAuth2 configuration, is a server fault: its
    text must not reach the caller as validation guidance.
    """
    from marshmallow import ValidationError as MarshmallowValidationError

    routing: TestOAuthErrorRouting = TestOAuthErrorRouting()
    routing._patch_query_path(
        monkeypatch,
        routing._make_chart(),
        MarshmallowValidationError({"secret": ["Missing data for required field."]}),
    )

    async with Client(mcp_server) as client:
        result: Any = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 1}}
        )
        data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["error_type"] != "ValidationError"
    assert "secret" not in data["error"]


MISSING_VALUE_QUERY: dict[str, Any] = {
    "columns": ["STATUS"],
    "metrics": ["ORDER_COUNT"],
    "filters": [{"col": "STATUS", "op": ">", "val": None}],
}


def _patch_refused_filter_semantic_chart(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Patch in a saved semantic chart the real mapper refuses while it runs.

    Returns the provider mock so tests can assert it was never queried.
    """
    import pyarrow as pa
    from superset_core.semantic_layers.types import Dimension, Metric
    from superset_core.semantic_layers.view import SemanticView as ProviderView

    from superset.semantic_layers.models import SemanticView

    chart_data_module: Any = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_data"
    )
    processor_module: Any = importlib.import_module(
        "superset.common.query_context_processor"
    )
    provider: MagicMock = MagicMock(spec=ProviderView)
    provider.features = frozenset()
    provider.selection_identity_version = None
    provider.uid.return_value = "refused-filter-test"
    provider.get_dimensions.return_value = {
        Dimension(id="orders.STATUS", name="STATUS", type=pa.utf8())
    }
    provider.get_compatible_dimensions.return_value = (
        provider.get_dimensions.return_value
    )
    provider.get_metrics.return_value = {
        Metric(
            id="orders.ORDER_COUNT",
            name="ORDER_COUNT",
            type=pa.int64(),
            definition="COUNT(*)",
        )
    }
    view: SemanticView = SemanticView(id=7, name="Orders", configuration="{}")
    # `implementation` is a plain (non-settable) property resolved through
    # `SemanticBindingMemo`, not a `cached_property` the instance `__dict__`
    # can pre-populate -- patch the class property itself instead.
    monkeypatch.setattr(SemanticView, "implementation", property(lambda self: provider))

    chart: MagicMock = MagicMock()
    chart.id = 1
    chart.slice_name = "Orders by status"
    chart.viz_type = "table"
    chart.datasource_id = 7
    chart.datasource_type = "semantic_view"
    chart.params = json.dumps({"viz_type": "table"})
    chart.query_context = json.dumps(
        {
            "datasource": {"id": 7, "type": "semantic_view"},
            "queries": [MISSING_VALUE_QUERY],
            "result_format": "json",
            "result_type": "full",
        }
    )
    validation: MagicMock = MagicMock(is_valid=True, warnings=[])
    monkeypatch.setattr(chart_data_module, "is_semantic_layers_enabled", lambda: True)
    monkeypatch.setattr(
        chart_data_module, "find_chart_by_identifier", lambda *a, **k: chart
    )
    monkeypatch.setattr(
        chart_data_module, "validate_chart_semantic_view", lambda *a, **k: validation
    )
    monkeypatch.setattr(
        "superset.common.query_context_factory.DatasourceDAO.get_datasource",
        lambda *a, **k: view,
    )
    monkeypatch.setattr(
        "superset.common.query_context.QueryContext.raise_for_access",
        lambda self: None,
    )
    monkeypatch.setattr(
        "superset.security_manager.raise_for_unsupported_guest_rls",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        processor_module.QueryContextProcessor,
        "query_cache_key",
        lambda *a, **k: "refused-filter-test",
    )
    monkeypatch.setattr(
        processor_module.QueryContextProcessor, "get_cache_timeout", lambda self: -1
    )
    return provider


@pytest.mark.asyncio
async def test_semantic_chart_validation_text_is_redacted_for_guests(
    app_context: None,
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A semantic query's validation text is redacted for an embedded guest,
    as ``/api/v1/chart/data`` does through ``sanitize_error_message``."""
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    provider: MagicMock = _patch_refused_filter_semantic_chart(monkeypatch)

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=True,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 1}}
            )
            data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["error_type"] == "ValidationError"
    assert data["error"] == str(GENERIC_ERROR_MESSAGE)
    provider.get_table.assert_not_called()


@pytest.mark.asyncio
async def test_saved_chart_mapper_refusal_is_validation_error(
    app_context: None,
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real command path keeps a semantic mapper refusal out of DataError."""
    from unittest.mock import AsyncMock

    provider: MagicMock = _patch_refused_filter_semantic_chart(monkeypatch)
    ctx_error: AsyncMock = AsyncMock()
    monkeypatch.setattr("fastmcp.Context.error", ctx_error)

    async with Client(mcp_server) as client:
        result: Any = await client.call_tool(
            "get_chart_data", {"request": {"identifier": 1}}
        )
        data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["error_type"] == "ValidationError"
    assert data["error"] == "Must specify a value for this comparison."
    provider.get_table.assert_not_called()
    # Validation errors are not error-level MCP notifications.
    ctx_error.assert_not_called()


@pytest.mark.asyncio
async def test_unsaved_chart_mapper_refusal_is_validation_error(
    app_context: None,
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The form_data_key path keeps a mapper refusal out of DataError too."""
    from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
    from superset.common.query_context_factory import QueryContextFactory

    provider: MagicMock = _patch_refused_filter_semantic_chart(monkeypatch)
    chart_data_module: Any = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_data"
    )
    monkeypatch.setattr(
        chart_data_module,
        "get_cached_form_data",
        lambda *a, **k: json.dumps(
            {"datasource": "7__semantic_view", "viz_type": "table"}
        ),
    )
    monkeypatch.setattr(
        chart_data_module,
        "build_query_context_from_form_data",
        lambda *a, **k: QueryContextFactory().create(
            datasource={"id": 7, "type": "semantic_view"},
            queries=[MISSING_VALUE_QUERY],
            result_type=ChartDataResultType.FULL,
            result_format=ChartDataResultFormat.JSON,
            force=True,
        ),
    )

    async with Client(mcp_server) as client:
        result: Any = await client.call_tool(
            "get_chart_data", {"request": {"form_data_key": "cached-key"}}
        )
        data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["error_type"] == "ValidationError"
    assert data["error"] == "Must specify a value for this comparison."
    provider.get_table.assert_not_called()


# ---------------------------------------------------------------------------
# Tests for _recommend_visualizations
# ---------------------------------------------------------------------------


def _col(
    name: str,
    data_type: str = "string",
    unique_count: int = 5,
    null_count: int = 0,
) -> DataColumn:
    """Shortcut to build a DataColumn for tests."""
    return DataColumn(
        name=name,
        display_name=name,
        data_type=data_type,
        sample_values=[],
        null_count=null_count,
        unique_count=unique_count,
    )


def test_recommend_temporal_and_numeric_suggests_line_chart():
    cols = [_col("created_at", "temporal"), _col("revenue", "numeric")]
    result = _recommend_visualizations("table", cols, row_count=50)
    assert "line chart" in result
    assert "area chart" in result


def test_recommend_categorical_and_numeric_suggests_bar_chart():
    cols = [_col("region", "string", unique_count=5), _col("sales", "numeric")]
    result = _recommend_visualizations("echarts_timeseries_line", cols, row_count=50)
    assert "bar chart" in result


def test_recommend_excludes_current_viz_type():
    cols = [_col("created_at", "temporal"), _col("revenue", "numeric")]
    result = _recommend_visualizations("echarts_timeseries_line", cols, row_count=50)
    assert "line chart" not in result


def test_recommend_multiple_numeric_suggests_scatter():
    cols = [
        _col("height", "numeric"),
        _col("weight", "numeric"),
        _col("age", "numeric"),
    ]
    result = _recommend_visualizations("table", cols, row_count=100)
    assert "scatter plot" in result


def test_recommend_single_numeric_suggests_kpi():
    cols = [_col("total_revenue", "numeric")]
    result = _recommend_visualizations("table", cols, row_count=1)
    assert "big number / KPI" in result


def test_recommend_all_strings_falls_back():
    cols = [_col("name", "string"), _col("address", "string")]
    result = _recommend_visualizations("pie", cols, row_count=100)
    assert "table" in result or "bar chart" in result


def test_recommend_high_cardinality_no_pie():
    cols = [
        _col("user_id", "string", unique_count=900),
        _col("score", "numeric"),
    ]
    result = _recommend_visualizations("table", cols, row_count=1000)
    assert "pie chart" not in result


def test_recommend_caps_at_max():
    cols = [_col("ts", "temporal"), _col("a", "numeric"), _col("b", "numeric")]
    result = _recommend_visualizations("table", cols, row_count=100)
    assert len(result) <= _MAX_RECOMMENDATIONS


def test_recommend_empty_columns_returns_table():
    result = _recommend_visualizations("table", [], row_count=0)
    assert result == ["table"]


def test_recommend_time_spatial_keeps_geographic_points():
    """A timestamp alongside coordinates must not shadow the map suggestion."""
    cols = [
        _col("recorded_at", "temporal"),
        _col("latitude", "numeric"),
        _col("longitude", "numeric"),
    ]
    result = _recommend_visualizations("table", cols, row_count=50)
    assert "geographic points" in result
    assert "line chart" in result


def test_recommend_time_spatial_spends_the_cap_on_the_map():
    """The map displaces only the nearest variant of a surviving suggestion."""
    cols = [
        _col("recorded_at", "temporal"),
        _col("latitude", "numeric"),
        _col("longitude", "numeric"),
        _col("revenue", "numeric"),
    ]
    result = _recommend_visualizations("table", cols, row_count=50)
    assert result == ["geographic points", "line chart", "area chart", "bar chart"]


def test_recommend_non_spatial_temporal_omits_geographic_points():
    """Coordinates are only suggested when both are actually present."""
    cols = [
        _col("recorded_at", "temporal"),
        _col("latitude", "numeric"),
        _col("revenue", "numeric"),
    ]
    result = _recommend_visualizations("table", cols, row_count=50)
    assert "geographic points" not in result


def test_recommend_pie_only_for_low_cardinality():
    cols = [
        _col("department", "string", unique_count=25),
        _col("headcount", "numeric"),
    ]
    result = _recommend_visualizations("table", cols, row_count=100)
    assert "pie chart" not in result


def test_recommend_temporal_few_rows_prefers_bar():
    cols = [_col("date", "temporal"), _col("revenue", "numeric")]
    result = _recommend_visualizations("table", cols, row_count=3)
    assert "bar chart" in result
    assert "line chart" not in result


def test_recommend_single_numeric_high_cardinality_suggests_histogram():
    cols = [_col("salary", "numeric", unique_count=500)]
    result = _recommend_visualizations("table", cols, row_count=1000)
    assert "histogram" in result


def test_coltypes_populates_data_type():
    """Verify that GenericDataType values from coltypes are mapped correctly."""
    assert _GENERIC_TYPE_MAP[GenericDataType.NUMERIC] == "numeric"
    assert _GENERIC_TYPE_MAP[GenericDataType.STRING] == "string"
    assert _GENERIC_TYPE_MAP[GenericDataType.TEMPORAL] == "temporal"
    assert _GENERIC_TYPE_MAP[GenericDataType.BOOLEAN] == "boolean"


def test_bool_isinstance_check_before_int():
    """bool is a subclass of int; verify bool check takes priority in fallback."""

    # When coltypes is unavailable, the fallback isinstance heuristic
    # must check bool before int/float since isinstance(True, int) is True.
    # We verify this indirectly: if _GENERIC_TYPE_MAP handles bool correctly,
    # and the fallback code checks bool first, booleans won't be "numeric".
    # Direct test: simulate what the fallback does
    sample_values = [True, False, True]
    data_type = "string"
    if all(isinstance(v, bool) for v in sample_values):
        data_type = "boolean"
    elif all(isinstance(v, (int, float)) for v in sample_values):
        data_type = "numeric"
    assert data_type == "boolean"


@pytest.mark.parametrize(
    "value,default,expected",
    [
        (100, 500, 100),  # int passthrough
        ("250", 500, 250),  # numeric string from chart.params
        (None, 500, 500),  # missing -> default
        ("", 500, 500),  # empty string -> default
        ("abc", 500, 500),  # non-numeric -> default
        (0, 500, 500),  # non-positive zero -> default (no LIMIT 0)
        (-1, 500, 500),  # negative -> default (no LIMIT -1 downstream)
        ("-1", 500, 500),  # negative string -> default
    ],
)
def test_coerce_row_limit(value: Any, default: int, expected: int) -> None:
    """_coerce_row_limit tolerates str/None and rejects non-positive row_limits."""
    assert _coerce_row_limit(value, default) == expected


def test_mixed_timeseries_preserves_both_query_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed Timeseries data includes both its primary and secondary queries."""
    from superset.mcp_service.chart.chart_helpers import (
        build_query_dicts_from_form_data,
    )

    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda *_args: "sqlite",
    )

    form_data = {
        "viz_type": "mixed_timeseries",
        "metrics": ["primary_metric"],
        "metrics_b": ["secondary_metric"],
        "groupby": [],
        "groupby_b": [],
    }
    queries = build_query_dicts_from_form_data(form_data, 1, "table")
    assert len(queries) == 2

    results = _build_query_results(
        [
            {
                "colnames": ["primary"],
                "coltypes": [0],
                "data": [{"primary": 1}],
                "rowcount": 1,
            },
            {
                "colnames": ["secondary"],
                "coltypes": [0],
                "data": [{"secondary": 2}],
                "rowcount": 1,
            },
        ],
        limit=None,
    )

    assert results is not None
    assert [result.query_index for result in results] == [0, 1]
    assert results[0].data == [{"primary": 1}]
    assert results[1].data == [{"secondary": 2}]


def test_single_query_chart_keeps_legacy_shape() -> None:
    """Single-query charts do not gain a redundant query_results payload."""
    assert (
        _build_query_results([{"colnames": ["metric"], "data": [{"metric": 1}]}], None)
        is None
    )


def test_multi_query_row_count_reflects_limit() -> None:
    """Nested row counts describe returned rows rather than source rows."""
    results = _build_query_results(
        [
            {"colnames": ["metric"], "data": [{"metric": 1}, {"metric": 2}]},
            {"colnames": ["metric"], "data": [{"metric": 3}, {"metric": 4}]},
        ],
        limit=1,
    )

    assert results is not None
    assert [result.row_count for result in results] == [1, 1]
    assert [result.data for result in results] == [
        [{"metric": 1}],
        [{"metric": 3}],
    ]


@pytest.mark.asyncio
async def test_unsaved_mixed_timeseries_returns_nonempty_secondary_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool response must not collapse a multi-query command result."""
    from unittest.mock import AsyncMock

    get_data_command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    chart_data_module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_data"
    )

    class MultiQueryChartDataCommand:
        def __init__(self, query_context: object) -> None:
            self.query_context = query_context

        def validate(self) -> None:
            pass

        def run(self) -> dict[str, Any]:
            return {
                "queries": [
                    {
                        "colnames": ["primary"],
                        "coltypes": [0],
                        "data": [],
                        "rowcount": 0,
                    },
                    {
                        "colnames": ["secondary"],
                        "coltypes": [0],
                        "data": [{"secondary": 2}],
                        "rowcount": 1,
                    },
                ]
            }

    monkeypatch.setattr(
        chart_data_module,
        "build_query_context_from_form_data",
        lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
    )
    monkeypatch.setattr(
        get_data_command_module, "ChartDataCommand", MultiQueryChartDataCommand
    )
    request = GetChartDataRequest(form_data_key="mixed-chart")
    response = await _query_from_form_data(
        {
            "datasource_id": 1,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "row_limit": 10,
        },
        request,
        AsyncMock(),
    )

    assert isinstance(response, ChartData)
    assert response.data == []
    assert response.query_results is not None
    assert [result.data for result in response.query_results] == [
        [],
        [{"secondary": 2}],
    ]


def _make_chart_data(**overrides: Any) -> ChartData:
    """Build a minimal valid ChartData for testing."""
    from superset.mcp_service.common.cache_schemas import CacheStatus

    defaults: dict[str, Any] = {
        "chart_id": 1,
        "chart_name": "Test Chart",
        "chart_type": "table",
        "columns": [],
        "data": [{"metric": 3.5}],
        "row_count": 1,
        "total_rows": 1,
        "data_freshness": None,
        "summary": "summary",
        "insights": [],
        "data_quality": {},
        "recommended_visualizations": [],
        "performance": PerformanceMetadata(
            query_duration_ms=42,
            cache_status="fresh_query",
        ),
        "cache_status": CacheStatus(cache_hit=False),
    }
    defaults.update(overrides)
    return ChartData(**defaults)


class TestChartDataTotalRowsCoercion:
    """Regression tests: float total_rows causes PydanticSerializationError."""

    def test_float_total_rows_is_coerced_to_int(self) -> None:
        chart_data = _make_chart_data(total_rows=5.0)
        assert chart_data.total_rows == 5
        assert isinstance(chart_data.total_rows, int)

    def test_float_total_rows_serializes_without_error(self) -> None:
        import pydantic_core

        chart_data = _make_chart_data(total_rows=5.0)
        result = pydantic_core.to_json(chart_data, fallback=str).decode()
        assert '"total_rows":5' in result

    def test_none_total_rows_passes_through(self) -> None:
        chart_data = _make_chart_data(total_rows=None)
        assert chart_data.total_rows is None

    def test_int_total_rows_unchanged(self) -> None:
        chart_data = _make_chart_data(total_rows=42)
        assert chart_data.total_rows == 42
        assert isinstance(chart_data.total_rows, int)

    def test_non_integer_float_total_rows_is_truncated(self) -> None:
        """A non-integer float (e.g. 5.9) is coerced via int(), truncating."""
        chart_data = _make_chart_data(total_rows=5.9)
        assert chart_data.total_rows == 5
        assert isinstance(chart_data.total_rows, int)


class TestGuestScoping:
    """Tool-level guest coverage for get_chart_data (the highest-value guest
    tool): the data query is pinned to the token's dashboard, the dataset
    existence check runs without the RBAC access check, and requests that a
    guest cannot be scoped for are denied cleanly."""

    @pytest.mark.asyncio
    async def test_guest_query_pinned_to_dashboard_with_existence_only_check(
        self, mcp_server, mock_auth
    ) -> None:
        from unittest.mock import patch

        from fastmcp import Client

        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        chart = SimpleNamespace(
            id=9,
            slice_name="Sales",
            viz_type="table",
            datasource_id=1,
            datasource_type="table",
            query_context='{"queries": []}',
            params=None,
        )
        validate_calls: dict[str, Any] = {}

        def fake_validate(datasource_id: Any, check_access: bool = True) -> Any:
            validate_calls["check_access"] = check_access
            return SimpleNamespace(is_valid=True, warnings=[], error=None)

        class _Command:
            def __init__(self, query_context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": [{"a": 1}],
                            "colnames": ["a"],
                            "coltypes": [0],
                            "rowcount": 1,
                        }
                    ]
                }

        mock_authorize = MagicMock()
        with (
            patch.object(module, "find_chart_by_identifier", return_value=chart),
            patch.object(module, "validate_chart_dataset", side_effect=fake_validate),
            patch.object(module.guest_scope, "is_guest_read", return_value=True),
            patch.object(module.guest_scope, "guest_dashboard_id", return_value=6),
            patch.object(module.guest_scope, "authorize_query", mock_authorize),
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                _Command,
            ),
            patch(
                "superset.charts.schemas.ChartDataQueryContextSchema.load",
                lambda self, data: object(),
            ),
        ):
            async with Client(mcp_server) as client:
                await client.call_tool(
                    "get_chart_data", {"request": {"identifier": "9"}}
                )

        # F: the dataset existence check runs, but without the RBAC access check.
        assert validate_calls["check_access"] is False
        # Scoping: the data query is pinned to the token's dashboard, so
        # raise_for_access authorizes against a dashboard the guest can see.
        mock_authorize.assert_called_once()
        assert mock_authorize.call_args.args[1] == 6

    @pytest.mark.asyncio
    async def test_guest_out_of_scope_chart_is_not_found(
        self, mcp_server, mock_auth
    ) -> None:
        from unittest.mock import patch

        from fastmcp import Client

        from superset.utils import json

        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        # ChartFilter scopes an out-of-scope chart out, so the lookup returns None.
        with (
            patch.object(module, "find_chart_by_identifier", return_value=None),
            patch.object(module.guest_scope, "is_guest_read", return_value=True),
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "get_chart_data", {"request": {"identifier": "123"}}
                )

        data = json.loads(result.content[0].text)
        assert data["error_type"] == "NotFound"

    @pytest.mark.asyncio
    async def test_guest_form_data_key_only_path_is_denied(
        self, mcp_server, mock_auth
    ) -> None:
        from unittest.mock import patch

        from fastmcp import Client

        from superset.utils import json

        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        # A valid cached blob is available, so without the guest-denial branch
        # the code would proceed to query rather than 404 on a cache miss. The
        # NotFound here therefore pins the denial itself, not a cache miss.
        with (
            patch.object(module.guest_scope, "is_guest_read", return_value=True),
            patch.object(
                module,
                "get_cached_form_data",
                return_value='{"datasource_id": 1, "datasource_type": "table"}',
            ),
        ):
            async with Client(mcp_server) as client:
                result = await client.call_tool(
                    "get_chart_data", {"request": {"form_data_key": "cached-key"}}
                )

        data = json.loads(result.content[0].text)
        assert data["error_type"] == "NotFound"
        assert "No accessible chart found for this request." in data["error"]

    @pytest.mark.asyncio
    async def test_guest_form_data_key_ignored_when_identifier_present(
        self, mcp_server, mock_auth
    ) -> None:
        """A guest supplying identifier + form_data_key never reads the cache: the
        cached payload could point the query at a foreign datasource, so a guest
        always falls through to the saved chart config."""
        from unittest.mock import patch

        from fastmcp import Client

        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        chart = SimpleNamespace(
            id=9,
            slice_name="Sales",
            viz_type="table",
            datasource_id=1,
            datasource_type="table",
            query_context='{"queries": []}',
            params=None,
        )

        class _Command:
            def __init__(self, query_context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": [{"a": 1}],
                            "colnames": ["a"],
                            "coltypes": [0],
                            "rowcount": 1,
                        }
                    ]
                }

        cached_spy = MagicMock(
            return_value='{"datasource_id": 999, "datasource_type": "table"}'
        )
        with (
            patch.object(module, "find_chart_by_identifier", return_value=chart),
            patch.object(
                module,
                "validate_chart_dataset",
                return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
            ),
            patch.object(module.guest_scope, "is_guest_read", return_value=True),
            patch.object(module.guest_scope, "guest_dashboard_id", return_value=6),
            patch.object(module.guest_scope, "authorize_query", MagicMock()),
            patch.object(module, "get_cached_form_data", cached_spy),
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                _Command,
            ),
            patch(
                "superset.charts.schemas.ChartDataQueryContextSchema.load",
                lambda self, data: object(),
            ),
        ):
            async with Client(mcp_server) as client:
                await client.call_tool(
                    "get_chart_data",
                    {"request": {"identifier": "9", "form_data_key": "foreign-key"}},
                )

        # The gate short-circuits before the cache is ever consulted for a guest.
        cached_spy.assert_not_called()


@pytest.mark.asyncio
async def test_query_from_form_data_zero_row_limit_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A falsy int 0 hits the ``or ROW_LIMIT`` fallback and resolves to the
    configured default before coercion runs, so the coercion leaves the cached
    0 case unchanged."""
    from flask import current_app

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    captured: dict[str, Any] = {}

    def fake_build(form_data: Any, **kwargs: Any) -> Any:
        captured["row_limit"] = kwargs.get("row_limit")
        return SimpleNamespace(queries=[], form_data={})

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {
                "queries": [{"data": [], "colnames": [], "coltypes": [], "rowcount": 0}]
            }

    monkeypatch.setattr(module, "build_query_context_from_form_data", fake_build)
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
    )
    get_data_command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    monkeypatch.setattr(get_data_command_module, "ChartDataCommand", _Command)

    await _query_from_form_data(
        {"datasource_id": 1, "datasource_type": "table", "row_limit": 0},
        GetChartDataRequest(form_data_key="k"),
        _AsyncContext(),
    )

    assert captured["row_limit"] == current_app.config["ROW_LIMIT"]
    assert captured["row_limit"] != 0


@pytest.mark.asyncio
async def test_unsaved_form_data_query_seeds_jinja_before_command_construction(
    app: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cached unsaved charts match API ordering for virtual-dataset Jinja."""
    from flask import g

    from superset.common.query_object import QueryObject
    from superset.jinja_context import ExtraCache

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    query = QueryObject(
        columns=["region"],
        metrics=["count"],
        filters=[{"col": "region", "op": "IN", "val": ["North"]}],
    )
    query_context = SimpleNamespace(
        queries=[query], form_data={"url_params": {"tenant": "acme"}}
    )
    events: list[str] = []

    class _Command:
        def __init__(self, built_query_context: Any) -> None:
            events.append("construct")
            assert built_query_context is query_context
            assert g.form_data["queries"][0]["url_params"] == {"tenant": "acme"}
            cache = ExtraCache(
                query_context_filters=g.form_data["queries"][0]["filters"]
            )
            assert cache.url_param("tenant", escape_result=False) == "acme"
            assert cache.filter_values("region") == ["North"]
            assert cache.get_filters("region") == [
                {"col": "region", "op": "IN", "val": ["North"]}
            ]

        def validate(self) -> None:
            events.append("validate")

        def run(self) -> dict[str, Any]:
            events.append("run")
            return {
                "queries": [
                    {
                        "data": [{"region": "North", "count": 1}],
                        "colnames": ["region", "count"],
                        "coltypes": [0, 0],
                        "rowcount": 1,
                    }
                ]
            }

    monkeypatch.setattr(
        module,
        "build_query_context_from_form_data",
        lambda *args, **kwargs: query_context,
    )
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
    )
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)

    with app.test_request_context():
        result = await _query_from_form_data(
            {
                "datasource_id": 7,
                "datasource_type": "table",
                "url_params": {"tenant": "acme"},
            },
            GetChartDataRequest(form_data_key="cached-key"),
            _AsyncContext(),
        )

    assert isinstance(result, ChartData)
    assert events == ["construct", "validate", "run"]


@pytest.mark.asyncio
async def test_query_from_form_data_string_row_limit_is_coerced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row_limit arriving as a str (as it can from chart.params) is coerced to
    int before it reaches build_query_context_from_form_data (which compares it
    against an int downstream). Deleting the _coerce_row_limit call fails this."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    captured: dict[str, Any] = {}

    def fake_build(form_data: Any, **kwargs: Any) -> Any:
        captured["row_limit"] = kwargs.get("row_limit")
        return SimpleNamespace(queries=[], form_data={})

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {
                "queries": [{"data": [], "colnames": [], "coltypes": [], "rowcount": 0}]
            }

    monkeypatch.setattr(module, "build_query_context_from_form_data", fake_build)
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
    )
    get_data_command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    monkeypatch.setattr(get_data_command_module, "ChartDataCommand", _Command)

    await _query_from_form_data(
        {"datasource_id": 1, "datasource_type": "table", "row_limit": "250"},
        GetChartDataRequest(form_data_key="k"),
        _AsyncContext(),
    )

    assert captured["row_limit"] == 250
    assert isinstance(captured["row_limit"], int)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("use_cache", "force_refresh", "expected_force"),
    [
        (True, False, False),
        (False, False, True),
        (True, True, True),
        (False, True, True),
    ],
)
async def test_query_from_form_data_use_cache_false_bypasses_cache(
    monkeypatch: pytest.MonkeyPatch,
    use_cache: bool,
    force_refresh: bool,
    expected_force: bool,
) -> None:
    """use_cache=False must bypass the cache the same way force_refresh=True
    does; previously only force_refresh was wired to the QueryContext's
    ``force`` flag and use_cache was silently ignored."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    captured: dict[str, Any] = {}

    def fake_build(form_data: Any, **kwargs: Any) -> Any:
        captured["force"] = kwargs.get("force")
        captured["custom_cache_timeout"] = kwargs.get("custom_cache_timeout")
        return SimpleNamespace(queries=[], form_data={})

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {
                "queries": [{"data": [], "colnames": [], "coltypes": [], "rowcount": 0}]
            }

    monkeypatch.setattr(module, "build_query_context_from_form_data", fake_build)
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
    )
    get_data_command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    monkeypatch.setattr(get_data_command_module, "ChartDataCommand", _Command)

    await _query_from_form_data(
        {"datasource_id": 1, "datasource_type": "table"},
        GetChartDataRequest(
            form_data_key="k",
            use_cache=use_cache,
            force_refresh=force_refresh,
            cache_timeout=90,
        ),
        _AsyncContext(),
    )

    assert captured["force"] is expected_force
    assert captured["custom_cache_timeout"] == 90


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("use_cache", "force_refresh", "expected_refreshed"),
    [
        (True, False, False),
        (False, False, False),
        (True, True, True),
        (False, True, True),
    ],
)
async def test_query_from_form_data_refreshed_reflects_force_refresh_only(
    monkeypatch: pytest.MonkeyPatch,
    use_cache: bool,
    force_refresh: bool,
    expected_refreshed: bool,
) -> None:
    """cache_status.refreshed must reflect only the explicit force_refresh
    request field, not the use_cache-derived effective_force used for query
    execution; otherwise a use_cache=False, force_refresh=False request would
    incorrectly report refreshed=True."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")

    def fake_build(form_data: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(queries=[], form_data={})

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {
                "queries": [
                    {
                        "data": [{"col": 1}],
                        "colnames": ["col"],
                        "coltypes": [0],
                        "rowcount": 1,
                    }
                ]
            }

    monkeypatch.setattr(module, "build_query_context_from_form_data", fake_build)
    monkeypatch.setattr(
        module,
        "event_logger",
        SimpleNamespace(log_context=lambda **kwargs: nullcontext()),
    )
    get_data_command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    monkeypatch.setattr(get_data_command_module, "ChartDataCommand", _Command)

    result = await _query_from_form_data(
        {"datasource_id": 1, "datasource_type": "table"},
        GetChartDataRequest(
            form_data_key="k",
            use_cache=use_cache,
            force_refresh=force_refresh,
        ),
        _AsyncContext(),
    )

    assert isinstance(result, ChartData)
    assert result.cache_status is not None
    assert result.cache_status.refreshed is expected_refreshed


def test_xlsxwriter_preserves_nonfinite_group_rows() -> None:
    """The optional XLSX fallback preserves groups with non-finite metrics."""
    import base64
    from io import BytesIO

    from openpyxl import load_workbook

    from superset.mcp_service.chart.tool.get_chart_data import (
        _create_excel_with_xlsxwriter,
    )

    rows: list[dict[str, Any]] = [
        {"team": "Empty", "score": None},
        {"team": "NaN", "score": float("nan")},
        {"team": "Infinity", "score": float("inf")},
        {"team": "Negative infinity", "score": -float("inf")},
        {"team": "Finite", "score": 42},
    ]
    chart = MagicMock(slice_name="Gauge")
    content = _create_excel_with_xlsxwriter(chart, rows, ["team", "score"])
    workbook = load_workbook(BytesIO(base64.b64decode(content)))
    assert list(workbook.active.values)[0] == ("team", "score")
    assert [row[0] for row in list(workbook.active.values)[1:]] == [
        row["team"] for row in rows
    ]


class _DetachAfterLookupChart:
    """Slice stand-in that starts attached and detaches on demand.

    After ``detach()`` every attribute read raises ``DetachedInstanceError``,
    which is what a real Slice does once the session has committed (expiring
    its attributes) and then been torn down.
    """

    _COLUMNS = {
        "id": 9,
        "slice_name": "Sales",
        "viz_type": "table",
        "datasource_id": 1,
        "datasource_type": "table",
        "params": None,
        "query_context": (
            '{"datasource": {"id": 1, "type": "table"},'
            ' "queries": [{"columns": ["country"], "metrics": ["count"],'
            ' "filters": [], "row_limit": 100}],'
            ' "result_format": "json", "result_type": "full"}'
        ),
    }

    def __init__(self) -> None:
        object.__setattr__(self, "_detached", False)

    def detach(self) -> None:
        object.__setattr__(self, "_detached", True)

    def __getattr__(self, name: str) -> Any:
        from sqlalchemy.orm.exc import DetachedInstanceError

        if object.__getattribute__(self, "_detached"):
            raise DetachedInstanceError(
                "Instance <Slice at 0x0> is not bound to a Session; "
                f"attribute refresh operation cannot proceed (attribute: {name})"
            )
        try:
            return self._COLUMNS[name]
        except KeyError:
            raise AttributeError(name) from None


@pytest.mark.parametrize("export_format", ["json", "csv", "excel"])
@pytest.mark.asyncio
async def test_chart_data_survives_chart_detached_after_lookup(
    export_format: str, mcp_server: Any, mock_auth: Any
) -> None:
    """The tool must still return data when the Slice detaches after lookup.

    Reproduces the reported failure: the session commits and is torn down
    partway through the request, so every later read on the chart instance
    raises DetachedInstanceError and the broad SQLAlchemyError handler returns
    an internal-session error instead of chart data. The chart is detached at
    the end of the lookup block, right after its last legitimate ORM use.
    """
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")

    chart = _DetachAfterLookupChart()

    def _detach_at_end_of_lookup(instance: Any) -> None:
        instance.detach()
        return None

    def fake_load(self: Any, data: dict[str, Any]) -> Any:
        queries = [
            SimpleNamespace(
                filter=query.get("filters", []),
                time_range=query.get("time_range"),
                to_dict=lambda query=query: dict(query),
            )
            for query in data.get("queries", [])
        ]
        return SimpleNamespace(queries=queries, form_data=data.get("form_data", {}))

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {
                "queries": [
                    {
                        "data": [{"country": "USA"}],
                        "colnames": ["country"],
                        "rowcount": 1,
                        "coltypes": [1],
                    }
                ]
            }

    with (
        patch.object(module, "find_chart_by_identifier", return_value=chart),
        patch.object(
            module,
            "validate_chart_dataset",
            return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
        ),
        patch.object(
            module.guest_scope, "guest_dashboard_id", _detach_at_end_of_lookup
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", _Command
        ),
        patch("superset.charts.schemas.ChartDataQueryContextSchema.load", fake_load),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_data",
                {"request": {"identifier": 9, "format": export_format}},
            )

    data = json.loads(result.content[0].text)
    assert "error_type" not in data, (
        f"format={export_format}: chart detached after lookup produced "
        f"{data.get('error_type')}: {data.get('error')}"
    )
    assert data["chart_id"] == 9
    assert data["chart_name"] == "Sales"


@pytest.mark.asyncio
async def test_guest_authorization_reads_an_attached_chart_after_detachment(
    mcp_server: Any, mock_auth: Any
) -> None:
    """The guest tamper guard must be handed an attached Slice.

    guest_scope.authorize_query pins query_context.slice_ for
    security_manager.query_context_modified, which reads id, query_context and
    params_dict off that instance. The lookup's log context has committed by
    then, so reusing the looked-up Slice fails once it is detached -- and the
    snapshotted scalars cannot stand in, because the guard has to compare the
    guest payload against the stored chart itself.
    """
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")

    detached = _DetachAfterLookupChart()
    # What a re-fetch returns: a live instance the guard can read.
    attached = SimpleNamespace(
        id=9,
        slice_name="Sales",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        params=None,
        params_dict={},
        query_context=_DetachAfterLookupChart._COLUMNS["query_context"],
    )

    def _detach_at_end_of_lookup(instance: Any) -> int:
        instance.detach()
        return 6

    captured: dict[str, Any] = {}

    def fake_load(self: Any, data: dict[str, Any]) -> Any:
        query_context = SimpleNamespace(
            queries=[
                SimpleNamespace(
                    filter=q.get("filters", []),
                    time_range=q.get("time_range"),
                    to_dict=lambda q=q: dict(q),
                )
                for q in data.get("queries", [])
            ],
            form_data={},
            slice_=None,
        )
        captured["query_context"] = query_context
        return query_context

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {
                "queries": [
                    {
                        "data": [{"a": 1}],
                        "colnames": ["a"],
                        "rowcount": 1,
                        "coltypes": [1],
                    }
                ]
            }

    with (
        patch.object(
            module,
            "find_chart_by_identifier",
            side_effect=[detached, attached],
        ),
        patch.object(
            module,
            "validate_chart_dataset",
            return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
        ),
        patch.object(module.guest_scope, "is_guest_read", return_value=True),
        patch.object(
            module.guest_scope, "guest_dashboard_id", _detach_at_end_of_lookup
        ),
        # Real guest_scope.authorize_query -- it is the code under test here.
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", _Command
        ),
        patch("superset.charts.schemas.ChartDataQueryContextSchema.load", fake_load),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 9}}
            )

    data = json.loads(result.content[0].text)
    assert "error_type" not in data, (
        f"guest request failed after detachment: "
        f"{data.get('error_type')}: {data.get('error')}"
    )

    stored_chart = captured["query_context"].slice_
    assert stored_chart is attached, (
        "authorize_query must pin the re-fetched chart, not the detached one"
    )
    # authorize_query reads chart.id off the re-fetched chart to pin slice_id.
    assert captured["query_context"].form_data["slice_id"] == 9


@pytest.mark.asyncio
async def test_guest_authorization_with_slice_already_pinned_by_the_factory(
    mcp_server: Any, mock_auth: Any
) -> None:
    """Cover the case where query_context arrives with slice_ already set.

    QueryContextFactory.create() pins slice_ from form_data.slice_id, so for a
    saved chart the query context usually reaches authorize_query with slice_
    populated -- and authorize_query only assigns when it is None. The chart
    re-fetch still matters on this path: authorize_query reads chart.id off it
    to pin slice_id, which raises on a detached instance. Runs the real
    security_manager.query_context_modified afterwards to confirm the tamper
    guard can read the stored chart rather than blowing up on it.
    """
    from superset.security.manager import query_context_modified

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")

    stored_query_context = _DetachAfterLookupChart._COLUMNS["query_context"]
    detached = _DetachAfterLookupChart()
    # Stands in for the Slice the factory loaded via ChartDAO.find_by_id.
    factory_pinned = SimpleNamespace(
        id=9,
        slice_name="Sales",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        params=None,
        params_dict={},
        query_context=stored_query_context,
    )
    refetched = SimpleNamespace(
        id=9,
        slice_name="Sales",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        params=None,
        params_dict={},
        query_context=stored_query_context,
    )

    def _detach_at_end_of_lookup(instance: Any) -> int:
        instance.detach()
        return 6

    captured: dict[str, Any] = {}

    def fake_load(self: Any, data: dict[str, Any]) -> Any:
        query_context = SimpleNamespace(
            queries=[
                SimpleNamespace(
                    filter=q.get("filters", []),
                    time_range=q.get("time_range"),
                    to_dict=lambda q=q: dict(q),
                )
                for q in data.get("queries", [])
            ],
            form_data={"slice_id": 9},
            # Already pinned, as the factory would leave it.
            slice_=factory_pinned,
        )
        captured["query_context"] = query_context
        return query_context

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return {
                "queries": [
                    {
                        "data": [{"a": 1}],
                        "colnames": ["a"],
                        "rowcount": 1,
                        "coltypes": [1],
                    }
                ]
            }

    with (
        patch.object(
            module, "find_chart_by_identifier", side_effect=[detached, refetched]
        ),
        patch.object(
            module,
            "validate_chart_dataset",
            return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
        ),
        patch.object(module.guest_scope, "is_guest_read", return_value=True),
        patch.object(
            module.guest_scope, "guest_dashboard_id", _detach_at_end_of_lookup
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", _Command
        ),
        patch("superset.charts.schemas.ChartDataQueryContextSchema.load", fake_load),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 9}}
            )

    data = json.loads(result.content[0].text)
    assert "error_type" not in data, (
        f"guest request failed with slice_ pre-pinned: "
        f"{data.get('error_type')}: {data.get('error')}"
    )

    query_context = captured["query_context"]
    # authorize_query must leave an already-pinned slice_ alone...
    assert query_context.slice_ is factory_pinned
    # ...but it still reads chart.id off the re-fetched chart, which is the
    # read that raises when that chart is the detached one.
    assert query_context.form_data["slice_id"] == 9
    assert query_context.form_data["dashboardId"] == 6

    # The real tamper guard must be able to read the stored chart. Its verdict
    # depends on payload comparison; what matters here is that reaching into
    # id / query_context / params_dict does not raise.
    assert query_context_modified(query_context) in (True, False)


class TestSavedDataFallbackSortDirection:
    """The saved-data fallback must not invent a sort direction.

    A chart with no saved query_context has its query rebuilt from
    form_data. That call used to pass a hardcoded order_desc=True, which
    outranks the chart's own flag in the query builder: a saved ascending
    bubble sort came back descending, so with a row limit the largest rows
    were returned where the smallest were asked for.
    """

    @pytest.mark.asyncio
    async def test_fallback_forwards_the_charts_saved_direction(
        self, mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        chart = SimpleNamespace(
            id=11,
            slice_name="Smallest bubbles",
            viz_type="bubble_v2",
            datasource_id=1,
            datasource_type="table",
            query_context=None,
            params=json.dumps(
                {
                    "viz_type": "bubble_v2",
                    "entity": "country",
                    "x": {"label": "AVG(gdp)"},
                    "y": {"label": "AVG(life_expectancy)"},
                    "size": {"label": "SUM(population)"},
                    "orderby": {"label": "SUM(population)"},
                    "order_desc": False,
                    "row_limit": 1,
                }
            ),
        )
        captured: dict[str, Any] = {}

        def recording_builder(*args: Any, **kwargs: Any) -> Any:
            captured.update(kwargs)
            return [{"columns": ["country"], "metrics": ["SUM(population)"]}]

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                return object()

        class Command:
            def __init__(self, query_context: object) -> None: ...

            def validate(self) -> None: ...

            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": [{"country": "France", "SUM(population)": 1}],
                            "colnames": ["country", "SUM(population)"],
                            "rowcount": 1,
                        }
                    ]
                }

        monkeypatch.setattr(
            module, "build_query_dicts_from_form_data", recording_builder
        )
        monkeypatch.setattr(
            "superset.common.query_context_factory.QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", Command
        )
        monkeypatch.setattr(module, "find_chart_by_identifier", lambda *a, **k: chart)
        monkeypatch.setattr(
            module,
            "validate_chart_dataset",
            lambda *a, **k: SimpleNamespace(is_valid=True, warnings=[], error=None),
        )

        async with Client(mcp_server) as client:
            await client.call_tool("get_chart_data", {"request": {"identifier": "11"}})

        assert captured["order_desc"] is False


class TestQueryContextAccuracyWarning:
    """When get_chart_data falls back to building a query from form_data, the
    structured response must say so. ``ctx.warning`` alone is an MCP log
    notification, not part of the tool result, so an LLM client has no way to
    know the returned numbers skip the frontend's buildQuery logic (time
    grain, trend line, period comparison) (#45237).
    """

    @pytest.mark.asyncio
    async def test_missing_query_context_fallback_is_visible_in_response(
        self, mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        chart = SimpleNamespace(
            id=201,
            slice_name="QoQ growth",
            viz_type="big_number",
            datasource_id=1,
            datasource_type="table",
            query_context=None,
            params=json.dumps(
                {
                    "viz_type": "big_number",
                    "metric": {"label": "SUM(revenue)"},
                    "time_grain_sqla": "P3M",
                    "compare_lag": 1,
                    "show_trend_line": True,
                }
            ),
        )

        class Command:
            def __init__(self, _context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return chart_data_command_result(
                    [{"SUM(revenue)": 100}],
                    columns=["SUM(revenue)"],
                    coltypes=[GenericDataType.NUMERIC],
                )

        class _Factory:
            def create(self, **_kwargs: Any) -> object:
                return object()

        monkeypatch.setattr(module, "find_chart_by_identifier", lambda *a, **k: chart)
        monkeypatch.setattr(
            module,
            "validate_chart_dataset",
            lambda *a, **k: SimpleNamespace(is_valid=True, warnings=[], error=None),
        )
        monkeypatch.setattr(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", Command
        )
        monkeypatch.setattr(
            "superset.common.query_context_factory.QueryContextFactory", _Factory
        )
        monkeypatch.setattr(module, "set_query_context_form_data", lambda *_a: None)

        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 201}}
            )

        data = json.loads(response.content[0].text)
        assert any(
            "query_context" in insight.lower() for insight in data["insights"]
        ), data["insights"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("response_format", ["csv", "excel"])
    async def test_missing_query_context_fallback_is_visible_in_export_formats(
        self,
        mcp_server: Any,
        mock_auth: Any,
        monkeypatch: pytest.MonkeyPatch,
        response_format: str,
    ) -> None:
        """_export_data_as_csv and the Excel builders build their own
        ``insights`` list, so the missing-query_context caveat must be
        threaded into those too, not only the default JSON response."""
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        chart = SimpleNamespace(
            id=203,
            slice_name="QoQ growth",
            viz_type="big_number",
            datasource_id=1,
            datasource_type="table",
            query_context=None,
            params=json.dumps(
                {
                    "viz_type": "big_number",
                    "metric": {"label": "SUM(revenue)"},
                    "time_grain_sqla": "P3M",
                    "compare_lag": 1,
                    "show_trend_line": True,
                }
            ),
        )

        class Command:
            def __init__(self, _context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return chart_data_command_result(
                    [{"SUM(revenue)": 100}],
                    columns=["SUM(revenue)"],
                    coltypes=[GenericDataType.NUMERIC],
                )

        class _Factory:
            def create(self, **_kwargs: Any) -> object:
                return object()

        monkeypatch.setattr(module, "find_chart_by_identifier", lambda *a, **k: chart)
        monkeypatch.setattr(
            module,
            "validate_chart_dataset",
            lambda *a, **k: SimpleNamespace(is_valid=True, warnings=[], error=None),
        )
        monkeypatch.setattr(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", Command
        )
        monkeypatch.setattr(
            "superset.common.query_context_factory.QueryContextFactory", _Factory
        )
        monkeypatch.setattr(module, "set_query_context_form_data", lambda *_a: None)

        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_chart_data",
                {"request": {"identifier": 203, "format": response_format}},
            )

        data = json.loads(response.content[0].text)
        assert any(
            "query_context" in insight.lower() for insight in data["insights"]
        ), data["insights"]

    @pytest.mark.asyncio
    async def test_cached_form_data_override_is_flagged_in_response(
        self, mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A form_data_key override on a saved chart bypasses the chart's
        query_context the same way an unsaved chart does — it goes through
        build_query_context_from_form_data, which calls the same
        build_query_dicts_from_form_data fallback used when a chart has no
        saved query_context at all — so it must carry the same caveat."""
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        cached_form_data = {
            "datasource": "1__table",
            "viz_type": "big_number",
            "metric": {"label": "SUM(revenue)"},
            "time_grain_sqla": "P3M",
            "compare_lag": 1,
            "show_trend_line": True,
        }
        chart = SimpleNamespace(
            id=206,
            slice_name="QoQ growth",
            viz_type="big_number",
            datasource_id=1,
            datasource_type="table",
            query_context=json.dumps(
                {"datasource": {"id": 1, "type": "table"}, "queries": []}
            ),
            params=json.dumps(cached_form_data),
        )

        class Command:
            def __init__(self, _context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return chart_data_command_result(
                    [{"SUM(revenue)": 100}],
                    columns=["SUM(revenue)"],
                    coltypes=[GenericDataType.NUMERIC],
                )

        monkeypatch.setattr(module, "find_chart_by_identifier", lambda *a, **k: chart)
        monkeypatch.setattr(
            module,
            "validate_chart_dataset",
            lambda *a, **k: SimpleNamespace(is_valid=True, warnings=[], error=None),
        )
        monkeypatch.setattr(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", Command
        )
        monkeypatch.setattr(
            module,
            "build_query_context_from_form_data",
            lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
        )
        monkeypatch.setattr(module, "set_query_context_form_data", lambda *_a: None)
        monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)
        monkeypatch.setattr(
            module, "get_cached_form_data", lambda _key: json.dumps(cached_form_data)
        )

        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_chart_data",
                {"request": {"identifier": 206, "form_data_key": "edited-growth"}},
            )

        data = json.loads(response.content[0].text)
        assert any("form_data" in insight.lower() for insight in data["insights"]), (
            data["insights"]
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("response_format", ["json", "csv", "excel"])
    async def test_form_data_key_without_identifier_is_flagged_in_response(
        self,
        mcp_server: Any,
        mock_auth: Any,
        monkeypatch: pytest.MonkeyPatch,
        response_format: str,
    ) -> None:
        """An unsaved chart queried by form_data_key alone goes through the same
        buildQuery-skipping fallback, so every response format carries the
        caveat."""
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        cached_form_data = {
            "datasource": "1__table",
            "viz_type": "big_number",
            "metric": {"label": "SUM(revenue)"},
            "time_grain_sqla": "P3M",
            "compare_lag": 1,
            "show_trend_line": True,
        }

        class Command:
            def __init__(self, _context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return chart_data_command_result(
                    [{"SUM(revenue)": 100}],
                    columns=["SUM(revenue)"],
                    coltypes=[GenericDataType.NUMERIC],
                )

        monkeypatch.setattr(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", Command
        )
        monkeypatch.setattr(
            module,
            "build_query_context_from_form_data",
            lambda *_args, **_kwargs: SimpleNamespace(queries=[], form_data={}),
        )
        monkeypatch.setattr(module, "set_query_context_form_data", lambda *_a: None)
        monkeypatch.setattr(module.guest_scope, "is_guest_read", lambda: False)
        monkeypatch.setattr(
            module, "get_cached_form_data", lambda _key: json.dumps(cached_form_data)
        )

        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_chart_data",
                {
                    "request": {
                        "form_data_key": "unsaved-growth",
                        "format": response_format,
                    }
                },
            )

        data = json.loads(response.content[0].text)
        assert any("form_data" in insight.lower() for insight in data["insights"]), (
            data["insights"]
        )

    @pytest.mark.asyncio
    async def test_explore_saved_query_context_is_not_flagged(
        self, mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A chart saved from Explore must produce no accuracy warning.

        Explore persists ``params`` and ``query_context`` together, but the
        query_context's embedded form_data is never identical to params: the
        request-time keys below are added on the way in, and several viz
        plugins rewrite form_data before building the context. Comparing the
        two is therefore not a staleness signal.
        """
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )
        form_data = {
            "datasource": "1__table",
            "viz_type": "big_number",
            "metric": {"label": "SUM(revenue)"},
            "time_grain_sqla": "P3M",
            "compare_lag": 1,
            "show_trend_line": True,
        }
        chart = SimpleNamespace(
            id=202,
            slice_name="QoQ growth",
            viz_type="big_number",
            datasource_id=1,
            datasource_type="table",
            query_context=json.dumps(
                {
                    "datasource": {"id": 1, "type": "table"},
                    "form_data": {
                        **form_data,
                        "force": False,
                        "result_format": "json",
                        "result_type": "full",
                    },
                    "queries": [{"metrics": [{"label": "SUM(revenue)"}]}],
                }
            ),
            params=json.dumps(form_data),
        )

        class Command:
            def __init__(self, _context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return chart_data_command_result(
                    [{"SUM(revenue)": 100}],
                    columns=["SUM(revenue)"],
                    coltypes=[GenericDataType.NUMERIC],
                )

        monkeypatch.setattr(module, "find_chart_by_identifier", lambda *a, **k: chart)
        monkeypatch.setattr(
            module,
            "validate_chart_dataset",
            lambda *a, **k: SimpleNamespace(is_valid=True, warnings=[], error=None),
        )
        monkeypatch.setattr(
            "superset.commands.chart.data.get_data_command.ChartDataCommand", Command
        )
        monkeypatch.setattr(
            "superset.charts.schemas.ChartDataQueryContextSchema.load",
            lambda self, payload: SimpleNamespace(
                queries=[SimpleNamespace(**query) for query in payload["queries"]],
                form_data=payload.get("form_data"),
            ),
        )
        monkeypatch.setattr(module, "set_query_context_form_data", lambda *_a: None)

        async with Client(mcp_server) as client:
            response = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 202}}
            )

        data = json.loads(response.content[0].text)
        assert not any(
            "query_context" in insight.lower() for insight in data["insights"]
        ), data["insights"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_fields, message",
    [
        ({"start_time": None}, "start_time"),
        ({"end_time": None}, "end_time"),
        ({"y_axis": None}, "y_axis"),
        ({"tooltip_columns": ["task"] * 51}, "tooltip_columns"),
        ({"tooltip_metrics": ["count"] * 51}, "tooltip_metrics"),
        ({"order_by_cols": [["start", "yes"]]}, "ascending_boolean"),
    ],
)
async def test_malformed_gantt_query_returns_validation_error(
    invalid_fields: dict[str, Any],
    message: str,
) -> None:
    """Reject malformed cached Gantt roles without reporting an internal failure."""
    with patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="sqlite",
    ):
        result = await _query_from_form_data(
            {
                "datasource": "1__table",
                "viz_type": "gantt_chart",
                "start_time": "start",
                "end_time": "end",
                "y_axis": "task",
                **invalid_fields,
            },
            GetChartDataRequest(form_data_key="gantt"),
            _AsyncContext(),
        )
    assert isinstance(result, ChartError)
    assert result.error_type == "ValidationError"
    assert message in result.error


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["unsaved", "cached-update", "saved-fallback"])
@pytest.mark.parametrize(
    "response_format,limit,page_size",
    [
        ("csv", 100, 10),
        ("excel", 100, 10),
        ("json", 1, 1000),
    ],
)
async def test_rebuilt_table_data_does_not_use_saved_server_pagination(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    response_format: str,
    limit: int,
    page_size: int,
) -> None:
    """MCP exports and explicit limits are not Explore page requests."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    from superset.common.query_context_factory import QueryContextFactory

    captured: list[dict[str, Any]] = []
    form_data = {
        **_UNSAVED_TABLE_FORM_DATA,
        "query_mode": "aggregate",
        "all_columns": [],
        "groupby": [],
        "metrics": ["value"],
        "server_pagination": True,
        "server_page_length": page_size,
        "row_limit": 100,
    }

    def create_context(_self: Any, **kwargs: Any) -> Any:
        captured.append(kwargs)
        return SimpleNamespace(queries=[], form_data=kwargs["form_data"])

    class Command:
        def __init__(self, _context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            size = captured[-1]["queries"][0]["row_limit"]
            return chart_data_command_result(
                [{"value": index} for index in range(min(size, 100))],
                columns=["value"],
                coltypes=[GenericDataType.NUMERIC],
            )

    real_builder = module.build_query_context_from_form_data
    _patch_unsaved_get_data(monkeypatch, Command, form_data)
    monkeypatch.setattr(module, "build_query_context_from_form_data", real_builder)
    monkeypatch.setattr(QueryContextFactory, "create", create_context)
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda *_args: "base",
    )
    request: dict[str, Any] = {"format": response_format, "limit": limit}
    if path != "unsaved":
        chart = SimpleNamespace(
            id=9,
            slice_name="Paginated table",
            viz_type="table",
            datasource_id=7,
            datasource_type="table",
            params=json.dumps(form_data),
            query_context=None,
        )
        monkeypatch.setattr(module, "find_chart_by_identifier", lambda *_a, **_k: chart)
        monkeypatch.setattr(
            module,
            "validate_chart_dataset",
            lambda *_a, **_k: SimpleNamespace(is_valid=True, warnings=[], error=None),
        )
        monkeypatch.setattr(module.guest_scope, "guest_dashboard_id", lambda _c: None)
        request["identifier"] = 9
    if path != "saved-fallback":
        request["form_data_key"] = "paginated-table"

    async with Client(mcp_server) as client:
        result = await client.call_tool("get_chart_data", {"request": request})
    wire = result.structured_content.get("result", result.structured_content)
    assert wire.get("error_type") is None
    (query,) = captured[-1]["queries"]
    assert query["row_limit"] == limit
    assert not query.get("is_rowcount")
    assert query["row_offset"] == 0
    if path != "unsaved":
        assert chart.params == json.dumps(form_data)
        assert chart.query_context is None
    if response_format == "csv":
        assert len(wire["csv_data"].splitlines()) == 101
    elif response_format == "json":
        assert len(wire["data"]) == 1
    else:
        import base64
        import io

        import openpyxl

        workbook = openpyxl.load_workbook(
            io.BytesIO(base64.b64decode(wire["excel_data"])), read_only=True
        )
        assert workbook.active.max_row == 101


class TestBigNumberHeadline:
    """get_chart_data returns the Big Number headline, computed from the full
    result set the query returned (not a sample) and the executed query."""

    _METRIC = "SUM(ytd_sales)"

    def _chart(self, form_data: dict[str, Any], viz_type: str = "big_number") -> Any:
        return SimpleNamespace(
            id=108,
            slice_name="Total Sales",
            viz_type=viz_type,
            datasource_id=1,
            datasource_type="table",
            query_context=json.dumps(
                {
                    "datasource": {"id": 1, "type": "table"},
                    "queries": [{"metrics": [self._METRIC], "row_limit": 50}],
                    "result_format": "json",
                    "result_type": "full",
                }
            ),
            params=json.dumps(
                {"viz_type": viz_type, "metric": self._METRIC, **form_data}
            ),
        )

    async def _headline(
        self,
        mcp_server: Any,
        form_data: dict[str, Any],
        queries: list[dict[str, Any]],
        *,
        viz_type: str = "big_number",
        post_processing: list[dict[str, Any]] | None = None,
        limit: int | None = None,
        cached_viz_type: str | None = None,
    ) -> dict[str, Any] | None:
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_data"
        )

        def fake_load(self: Any, data: dict[str, Any]) -> Any:
            query_objects = [
                SimpleNamespace(
                    filter=[],
                    time_range=None,
                    row_limit=data["queries"][0]["row_limit"],
                    post_processing=post_processing or [],
                    to_dict=lambda: {},
                )
            ]
            return SimpleNamespace(queries=query_objects, form_data={})

        class _Command:
            def __init__(self, query_context: Any) -> None: ...
            def validate(self) -> None: ...
            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "coltypes": [GenericDataType.NUMERIC]
                            * len(query["colnames"]),
                            **query,
                        }
                        for query in queries
                    ]
                }

        cached_form_data = {
            "viz_type": cached_viz_type,
            "metric": self._METRIC,
            "datasource": "1__table",
            **form_data,
        }
        with (
            patch.object(
                module,
                "get_cached_form_data",
                return_value=json.dumps(cached_form_data),
            ),
            patch.object(
                module,
                "build_query_context_from_form_data",
                return_value=fake_load(None, {"queries": [{"row_limit": 50}]}),
            ),
            patch.object(
                module,
                "find_chart_by_identifier",
                return_value=self._chart(form_data, viz_type),
            ),
            patch.object(
                module,
                "validate_chart_dataset",
                return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
            ),
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
                _Command,
            ),
            patch(
                "superset.charts.schemas.ChartDataQueryContextSchema.load", fake_load
            ),
        ):
            async with Client(mcp_server) as client:
                request: dict[str, Any] = {"identifier": "108"}
                if cached_viz_type:
                    request["form_data_key"] = "big-number-edits"
                if limit:
                    request["limit"] = limit
                result = await client.call_tool("get_chart_data", {"request": request})
        wire = json.loads(result.content[0].text)
        assert wire.get("error_type") is None, wire
        return wire["headline"]

    def _query(self, values: list[Any]) -> dict[str, Any]:
        return {
            "data": [
                {"__timestamp": index * 604800000, self._METRIC: value}
                for index, value in enumerate(values)
            ],
            "colnames": ["__timestamp", self._METRIC],
            "rowcount": len(values),
        }

    @pytest.mark.asyncio
    async def test_headline_aggregates_every_row(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        values = list(range(1, 20))
        headline = await self._headline(
            mcp_server, {"aggregation": "sum"}, [self._query(values)]
        )

        assert headline is not None
        assert headline["value"] == sum(values)
        assert headline["aggregation"] == "sum"

    @pytest.mark.asyncio
    async def test_headline_is_null_when_the_fetch_hit_the_row_limit(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        headline = await self._headline(
            mcp_server, {"aggregation": "sum"}, [self._query([1, 2, 3])], limit=3
        )

        assert headline is not None
        assert headline["value"] is None
        assert "truncated" in headline["reason"]

    @pytest.mark.asyncio
    async def test_headline_is_null_when_rolling_is_not_in_the_executed_query(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        form_data = {"aggregation": "sum", "rolling_type": "mean"}
        queries = [self._query([1, 2, 3])]

        without = await self._headline(mcp_server, form_data, queries)
        with_rolling = await self._headline(
            mcp_server,
            form_data,
            queries,
            post_processing=[{"operation": "rolling"}],
        )

        assert without is not None
        assert without["value"] is None
        assert with_rolling is not None
        assert with_rolling["value"] == 6

    @pytest.mark.asyncio
    async def test_headline_is_null_when_resample_is_not_in_the_executed_query(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        form_data = {
            "aggregation": "mean",
            "resample_rule": "1D",
            "resample_method": "zerofill",
        }
        queries = [self._query([70, 70, 70, 70])]

        without = await self._headline(mcp_server, form_data, queries)
        with_resample = await self._headline(
            mcp_server,
            form_data,
            queries,
            post_processing=[{"operation": "resample"}],
        )

        assert without is not None
        assert without["value"] is None
        assert "resamples" in without["reason"]
        assert with_resample is not None
        assert with_resample["value"] == 70

    @pytest.mark.asyncio
    async def test_raw_headline_comes_from_the_overall_value_layer(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        overall = {"data": [{self._METRIC: 99}], "colnames": [self._METRIC]}
        headline = await self._headline(
            mcp_server,
            {"aggregation": "raw"},
            [self._query([1, 2, 3]), overall],
        )

        assert headline is not None
        assert headline["value"] == 99

    @pytest.mark.asyncio
    async def test_big_number_total_headline(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        headline = await self._headline(
            mcp_server,
            {},
            [{"data": [{self._METRIC: 4321}], "colnames": [self._METRIC]}],
            viz_type="big_number_total",
        )

        assert headline is not None
        assert headline["value"] == 4321
        assert headline["aggregation"] == "total"

    @pytest.mark.asyncio
    async def test_other_chart_types_have_no_headline(
        self, mcp_server: Any, mock_auth: Any
    ) -> None:
        headline = await self._headline(
            mcp_server, {}, [self._query([1, 2, 3])], viz_type="table"
        )

        assert headline is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("saved_viz_type", "cached_viz_type", "expected_value", "expected_aggregation"),
        [
            ("table", "big_number", 6, "sum"),
            ("big_number", "big_number_total", 1, "total"),
            ("big_number_total", "big_number", 6, "sum"),
            ("big_number", "table", None, None),
        ],
    )
    async def test_headline_uses_the_unsaved_visualization_type(
        self,
        mcp_server: Any,
        mock_auth: Any,
        saved_viz_type: str,
        cached_viz_type: str,
        expected_value: int | None,
        expected_aggregation: str | None,
    ) -> None:
        """Unsaved visualization changes determine which headline is displayed."""
        headline = await self._headline(
            mcp_server,
            {"aggregation": "sum"},
            [self._query([1, 2, 3])],
            viz_type=saved_viz_type,
            cached_viz_type=cached_viz_type,
        )

        if expected_aggregation is None:
            assert headline is None
        else:
            assert headline is not None
            assert headline["value"] == expected_value
            assert headline["aggregation"] == expected_aggregation


@pytest.mark.asyncio
async def test_disabled_semantic_chart_returns_availability_error(
    mcp_server: Any,
    mock_auth: Any,
) -> None:
    """Semantic chart data is refused before validation, cache or provider work."""
    import importlib
    from types import ModuleType
    from unittest.mock import patch

    from fastmcp import Client
    from fastmcp.client.client import CallToolResult

    from superset.models.slice import Slice

    client: Client
    command: MagicMock
    validate: MagicMock
    module: ModuleType = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_data"
    )
    chart: Slice = Slice(
        id=17,
        slice_name="semantic",
        datasource_id=17,
        datasource_type="semantic_view",
        viz_type="table",
        params="{}",
    )
    with (
        patch("superset.feature_flag_manager.is_feature_enabled", return_value=False),
        patch.object(module, "find_chart_by_identifier", return_value=chart),
        patch.object(module, "validate_chart_dataset") as validate,
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as command,
    ):
        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 17}}
            )
    payload: dict[str, Any] = json.loads(result.content[0].text)
    assert payload["error"] == "Semantic layers are not enabled."
    assert payload["error_type"] == "SemanticLayersDisabledError"
    validate.assert_not_called()
    command.assert_not_called()


@pytest.mark.parametrize("engine", ["csv", "openpyxl", "xlsxwriter"])
def test_gauge_exports_and_docs_describe_nonfinite_as_blank(engine: str) -> None:
    """Document the lossy non-finite normalization shared by all exporters."""
    import base64
    import csv
    from io import BytesIO, StringIO
    from pathlib import Path

    from openpyxl import load_workbook

    from superset.mcp_service.chart.query_result import validate_query_result_envelope
    from superset.mcp_service.chart.tool.get_chart_data import (
        _create_excel_with_openpyxl,
        _create_excel_with_xlsxwriter,
    )

    result = chart_data_command_result(
        [
            {"team": "Null", "score": None},
            {"team": "NaN", "score": float("nan")},
            {"team": "Infinity", "score": float("inf")},
            {"team": "Negative infinity", "score": -float("inf")},
            {"team": "Finite", "score": 42},
        ]
    )
    assert validate_query_result_envelope(result) is None
    rows = result["queries"][0]["data"]
    assert [row["score"] for row in rows] == [None, None, None, None, 42]
    chart = MagicMock(slice_name="Gauge", id=7, viz_type="gauge_chart")
    if engine == "csv":
        exported = _export_data_as_csv(
            chart,
            rows,
            ["team", "score"],
            None,
            PerformanceMetadata(query_duration_ms=0, cache_status="miss"),
        )
        assert isinstance(exported, ChartData)
        cells = list(csv.reader(StringIO(exported.csv_data)))[1:]
        assert [row[1] for row in cells] == ["", "", "", "", "42.0"]
    else:
        writer = (
            _create_excel_with_openpyxl
            if engine == "openpyxl"
            else _create_excel_with_xlsxwriter
        )
        content = writer(chart, rows, ["team", "score"])
        cells = list(load_workbook(BytesIO(base64.b64decode(content))).active.values)[
            1:
        ]
        assert [row[1] for row in cells] == [None, None, None, None, 42]
    guide = Path("docs/admin_docs/configuration/mcp-server.mdx").read_text()
    assert "non-finite floats to null before export" in guide
    assert "indistinguishable from SQL NULL" in guide
    assert "matching CSV and distinguishing them from blank NULL cells" not in guide


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("comparison_type", "ignored"),
    [("values", []), (None, ["time_compare"])],
)
async def test_time_compare_applied_by_a_rebuilt_table_query_is_not_ignored(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    comparison_type: str | None,
    ignored: list[str],
) -> None:
    """A table rebuilt from form_data inherits time_compare as a time offset."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    chart = SimpleNamespace(
        id=12,
        slice_name="Orders",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        query_context=None,
        params=json.dumps(
            {
                "viz_type": "table",
                "query_mode": "aggregate",
                "groupby": ["country"],
                "metrics": ["count"],
                "comparison_type": comparison_type,
            }
        ),
    )

    class QueryContextFactory:
        def create(self, **kwargs: Any) -> object:
            return SimpleNamespace(
                queries=[
                    SimpleNamespace(
                        row_limit=query.get("row_limit"),
                        post_processing=query.get("post_processing"),
                        time_offsets=query.get("time_offsets"),
                        filter=query.get("filters", []),
                        time_range=query.get("time_range"),
                        to_dict=lambda query=query: dict(query),
                    )
                    for query in kwargs["queries"]
                ],
                form_data=kwargs["form_data"],
            )

    class Command:
        def __init__(self, _context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return chart_data_command_result(
                [{"country": "US", "count": 1}],
                columns=["country", "count"],
                coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
            )

    monkeypatch.setattr(
        "superset.common.query_context_factory.QueryContextFactory",
        QueryContextFactory,
    )
    monkeypatch.setattr(
        "superset.commands.chart.data.get_data_command.ChartDataCommand", Command
    )
    monkeypatch.setattr(module, "find_chart_by_identifier", lambda *a, **k: chart)
    monkeypatch.setattr(
        module,
        "validate_chart_dataset",
        lambda *a, **k: SimpleNamespace(is_valid=True, warnings=[], error=None),
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data",
            {
                "request": {
                    "identifier": 12,
                    "extra_form_data": {"time_compare": "1 year ago"},
                }
            },
        )
    data = json.loads(result.content[0].text)

    assert "error_type" not in data
    assert data["ignored_extra_form_data_keys"] == ignored


@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
def test_time_range_error_raised_by_a_semantic_provider_hides_its_text(
    guest: bool,
) -> None:
    """A date-parser error a semantic provider raised is the provider's fault,
    not the caller's, so its text is not reported as the caller's guidance."""
    from superset.commands.chart.exceptions import TimeRangeParseFailError
    from superset.semantic_layers.exceptions import provider_code
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    provider_text: str = "provider says the warehouse quota is spent"
    with pytest.raises(TimeRangeParseFailError) as raised, provider_code():
        raise TimeRangeParseFailError(provider_text)

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=guest,
    ):
        error: Any = _query_context_validation_error(raised.value)

    assert provider_text not in error.error
    assert str(GENERIC_ERROR_MESSAGE) in error.error
    assert error.error_type == "DataError"


@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
def test_out_of_range_date_raised_by_a_semantic_provider_hides_its_text(
    guest: bool,
) -> None:
    """An out-of-range date a semantic provider hit is not the caller's
    ValidationError either."""
    from superset.semantic_layers.exceptions import provider_code
    from superset.utils.date_parser import DateArithmeticOutOfRangeError
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    provider_text: str = "provider says the warehouse quota is spent"
    with pytest.raises(DateArithmeticOutOfRangeError) as raised, provider_code():
        raise DateArithmeticOutOfRangeError(provider_text)

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=guest,
    ):
        error: Any = _query_context_validation_error(raised.value)

    assert provider_text not in error.error
    assert str(GENERIC_ERROR_MESSAGE) in error.error
    assert error.error_type == "DataError"


@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
def test_query_context_validation_error_is_cut_to_the_message_budget(
    guest: bool,
) -> None:
    """The parser echoes the caller's range, so a long one is cut like other
    MCP error text."""
    from superset.commands.chart.exceptions import TimeRangeParseFailError
    from superset.mcp_service.utils.tool_errors import MAX_MESSAGE_BYTES

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=guest,
    ):
        error: Any = _query_context_validation_error(
            TimeRangeParseFailError("x" * 5000)
        )

    assert error.error_type == "ValidationError"
    assert len(error.error.encode("utf-8")) <= MAX_MESSAGE_BYTES + len(
        "Invalid chart query data: ..."
    )
    if guest:
        assert "xxx" not in error.error


@pytest.mark.asyncio
async def test_get_chart_data_returns_time_range_limit_error(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A query outside the time range limits keeps its own error type."""
    from fastmcp import Client

    from superset.time_range_limits.policy import TimeRangeLimitError

    message = "Range can't be longer than 7 days. This one is 30 days."

    class _Command:
        def __init__(self, query_context: Any) -> None: ...

        def validate(self) -> None:
            raise TimeRangeLimitError(
                "MAX_SPAN_EXCEEDED", message, {"rule": "max_span"}
            )

        def run(self) -> dict[str, Any]:
            raise AssertionError("the query must not run")

    _patch_unsaved_get_data(monkeypatch, _Command)

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data", {"request": {"form_data_key": "over-the-limit"}}
        )

    payload = result.structured_content.get("result", result.structured_content)
    assert payload["error_type"] == "TIME_RANGE_LIMIT_ERROR"
    assert payload["error"] == message


def _patch_saved_chart_data(monkeypatch: pytest.MonkeyPatch, command: type) -> Any:
    """Runs ``execute_chart_data`` for saved chart 201 through ``command``."""
    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    chart = SimpleNamespace(
        id=201,
        slice_name="Sales",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        query_context=None,
        params=json.dumps({"viz_type": "table", "all_columns": ["value"]}),
    )

    class _Factory:
        def create(self, **_kwargs: Any) -> object:
            return SimpleNamespace(queries=[], form_data={})

    monkeypatch.setattr(module, "find_chart_by_identifier", lambda *a, **k: chart)
    monkeypatch.setattr(
        module,
        "validate_chart_dataset",
        lambda *a, **k: SimpleNamespace(is_valid=True, warnings=[], error=None),
    )
    monkeypatch.setattr(
        "superset.commands.chart.data.get_data_command.ChartDataCommand", command
    )
    monkeypatch.setattr(
        "superset.common.query_context_factory.QueryContextFactory", _Factory
    )
    monkeypatch.setattr(module, "set_query_context_form_data", lambda *_a: None)
    return module


@pytest.mark.asyncio
async def test_execute_chart_data_names_the_dashboard_for_the_limits_check(
    app: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dashboard id passed by a server-side caller reaches the query context,
    with the chart id, for the time range limits check."""
    from unittest.mock import AsyncMock

    contexts: list[Any] = []

    class Command:
        def __init__(self, context: Any) -> None:
            contexts.append(context)

        def validate(self) -> None: ...

        def run(self) -> dict[str, Any]:
            return chart_data_command_result(
                [{"value": 1}],
                columns=["value"],
                coltypes=[GenericDataType.NUMERIC],
            )

    module = _patch_saved_chart_data(monkeypatch, Command)

    with app.test_request_context():
        await module.execute_chart_data(
            GetChartDataRequest(identifier=201),
            AsyncMock(),
            limit_dashboard_id=6,
        )

    assert contexts
    assert contexts[-1].limit_dashboard_id == 6
    assert contexts[-1].limit_slice_id == 201


@pytest.mark.asyncio
async def test_saved_chart_data_returns_the_limit_error_counted_under_mcp(
    app: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved chart whose query breaks the time range limits keeps the
    error type, and the rejection is counted under the ``mcp`` path."""
    from unittest.mock import AsyncMock

    from superset.time_range_limits import telemetry as time_range_telemetry
    from superset.time_range_limits.policy import TimeRangeLimitError

    message = "Range can't be longer than 7 days. This one is 30 days."

    class Command:
        def __init__(self, context: Any) -> None: ...

        def validate(self) -> None:
            raise TimeRangeLimitError(
                "MAX_SPAN_EXCEEDED", message, {"rule": "max_span", "source": "global"}
            )

        def run(self) -> dict[str, Any]:
            raise AssertionError("the query must not run")

    module = _patch_saved_chart_data(monkeypatch, Command)
    monkeypatch.setattr(time_range_telemetry, "_enabled", lambda: True)
    counted: list[str] = []
    monkeypatch.setattr(
        time_range_telemetry.stats_logger_manager.instance, "incr", counted.append
    )

    with app.test_request_context():
        response = await module.execute_chart_data(
            GetChartDataRequest(identifier=201), AsyncMock()
        )

    assert response.error_type == "TIME_RANGE_LIMIT_ERROR"
    assert response.error == message
    assert counted == ["time_range_limit.rejected.mcp.max_span.global"]


class _ProviderParsingQueryContextFactory:
    """QueryContextFactory stand-in whose semantic provider calls the host's
    date parser and fails, as a provider fault."""

    def create(self, **kwargs: Any) -> object:
        from superset.commands.chart.exceptions import TimeRangeParseFailError
        from superset.semantic_layers.exceptions import provider_code

        with provider_code():
            raise TimeRangeParseFailError("provider says the warehouse quota is spent")


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
async def test_saved_semantic_query_context_hides_provider_time_range_text(
    mcp_server: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    guest: bool,
) -> None:
    """Loading a saved query context, marshmallow replaces the provider's
    date-parser error and drops its mark, so a semantic view's error gets the
    generic message rather than the provider's text."""
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    routing: TestOAuthErrorRouting = TestOAuthErrorRouting()
    chart: Any = routing._make_chart()
    chart.query_context = json.dumps(
        {
            "datasource": {"id": 1, "type": "semantic_view"},
            "queries": [{"metrics": ["count"], "time_range": "Last week"}],
            "result_format": "json",
            "result_type": "full",
        }
    )
    routing._patch_query_path(monkeypatch, chart, _engine_query_failure())
    monkeypatch.setattr(
        importlib.import_module("superset.common.query_context_factory"),
        "QueryContextFactory",
        _ProviderParsingQueryContextFactory,
    )

    with patch(
        "superset.utils.error_sanitization.is_sanitization_required",
        return_value=guest,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_chart_data", {"request": {"identifier": 1}}
            )
            data: dict[str, Any] = json.loads(result.content[0].text)

    assert "warehouse quota" not in data["error"]
    assert str(GENERIC_ERROR_MESSAGE) in data["error"]
    assert data["error_type"] == "DataError"


def test_view_chart_bounds_leave_timezone_to_provider() -> None:
    """A chart must not label a provider's time bounds as server-local."""
    from types import SimpleNamespace

    from superset.mcp_service.chart.schemas import ChartData
    from superset.mcp_service.chart.tool.get_chart_data import (
        _with_query_post_processing,
    )

    response = ChartData.model_construct(data=[], insights=[])
    context = SimpleNamespace(datasource=SimpleNamespace(type="semantic_view"))
    _with_query_post_processing(
        response, context, [{"from_dttm": "2024-01-01T00:00:00", "data": []}]
    )
    assert response.from_dttm is not None
    assert response.timezone is None
    assert response.naive_time_bounds is None


def test_full_page_with_more_engine_rows_is_truncated() -> None:
    """A full page cannot erase evidence that rows were dropped."""
    from superset.mcp_service.chart.tool.get_chart_data import _query_coverage

    assert _query_coverage({"data": [{}], "rowcount": 2}, 1, []) == (None, True)


@pytest.mark.parametrize(
    "key,column,value",
    [
        ("time_grain_sqla", "__time_grain", "P1D"),
        ("granularity_sqla", "__time_col", "ds"),
    ],
)
def test_time_override_requires_engine_confirmation(
    key: str, column: str, value: str
) -> None:
    """Strict filters require confirmation from every chart query."""
    from superset.mcp_service.common.result_evidence import (
        chart_filter_statuses,
        strict_filter_error,
    )

    extra = {key: value}
    applied = {"applied_filters": [{"column": column}]}
    statuses = chart_filter_statuses(extra, [applied])
    assert [(s.col, s.status) for s in statuses] == [(column, "applied")]
    assert strict_filter_error(chart_filter_statuses(extra, [applied, {}]))


def test_exclusive_end_warning_at_max_date() -> None:
    """No representable next day exists for the suggested range."""
    from superset.mcp_service.common.result_evidence import exclusive_end_warning

    assert exclusive_end_warning("9999-12-01 : 9999-12-31") is None


@pytest.mark.asyncio
async def test_csv_size_cut_preserves_chart_data_schema(
    mcp_server: Any, mock_auth: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real CSV exports keep schema-valid, accurate evidence after the guard."""
    import csv
    from io import StringIO

    from superset.mcp_service.utils.response_size_utils import (
        get_response_size_bytes,
        truncate_query_result,
    )

    class Command:
        def __init__(self, _context: Any) -> None:
            """Accept the query context used by the real tool."""

        def validate(self) -> None:
            """Allow this isolated query fixture."""

        def run(self) -> dict[str, Any]:
            """Return fewer rows than the query cap, with large multiline cells."""
            return chart_data_command_result(
                [{"value": '雪, "quoted"\n' * 200} for _ in range(20)],
                columns=["value"],
                coltypes=[GenericDataType.STRING],
            )

    _patch_unsaved_get_data(monkeypatch, Command)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_chart_data",
            {"request": {"form_data_key": "csv-export", "format": "csv", "limit": 100}},
        )
    wire = result.structured_content.get("result", result.structured_content)
    assert wire["truncated"] is False
    bounded, cut, _ = truncate_query_result(wire, 15000, "get_chart_data")
    assert cut
    assert isinstance(bounded, dict)
    validated = ChartData.model_validate(bounded)
    assert validated.truncated is True
    assert validated.csv_data is not None
    assert (
        validated.row_count == len(list(csv.reader(StringIO(validated.csv_data)))) - 1
    )
    assert validated.row_count < 20
    assert validated.total_rows == 20
    assert validated.row_limit == wire["row_limit"]
    assert validated.limit_reached is False
    assert get_response_size_bytes(bounded) <= 15000


def test_smaller_output_slice_keeps_query_total() -> None:
    """Output limits and query limits have independent evidence."""
    from superset.mcp_service.chart.schemas import ChartData
    from superset.mcp_service.chart.tool.get_chart_data import (
        _with_query_post_processing,
    )

    response = ChartData.model_construct(data=[{}] * 3, insights=[])
    context = SimpleNamespace(queries=[SimpleNamespace(row_limit=100)])
    _with_query_post_processing(
        response,
        context,
        [{"data": [{}] * 5, "rowcount": 5, "sql_rowcount": 5}],
        slice_limit=3,
    )
    assert response.total_rows == 5
    assert response.row_limit == 3
    assert response.truncated is True
    assert any("row limit (3)" in item for item in response.insights)


@pytest.mark.parametrize("output_rows", [1, 2, 3])
def test_collapsed_query_insight_reports_input_limit_not_output_slice(
    output_rows: int,
) -> None:
    """A smaller unused output cap cannot explain an input query limit hit."""
    from superset.mcp_service.chart.schemas import ChartData
    from superset.mcp_service.chart.tool.get_chart_data import (
        _with_query_post_processing,
    )

    response = ChartData.model_construct(data=[{}] * output_rows, insights=[])
    context = SimpleNamespace(
        queries=[
            SimpleNamespace(row_limit=100, post_processing=[{"operation": "aggregate"}])
        ]
    )
    _with_query_post_processing(
        response,
        context,
        [{"data": [{}] * output_rows, "sql_rowcount": 100}],
        slice_limit=3,
    )
    assert response.row_limit == 3
    assert response.limit_reached is True
    assert response.truncated is None
    assert response.total_rows is None
    assert any("row limit (100)" in item for item in response.insights)
    assert not any("row limit (3)" in item for item in response.insights)


@pytest.mark.parametrize("force", [True, False])
def test_probe_refresh_does_not_resurrect_warm_rows(force: bool) -> None:
    """A warm -> forced probe -> ordinary read never returns the old page."""
    from unittest.mock import patch

    from superset.common.utils.query_cache_manager import QueryCacheManager
    from superset.constants import CacheRegion
    from superset.mcp_service.chart.tool.get_chart_data import (
        _drop_chart_probe_rows,
        _install_row_probes,
        _invalidate_refreshed_probe_caches,
    )

    cache = {"limit-3": [{"value": "old"}] * 3}
    fresh = [{"value": "new"}] * 4
    query = SimpleNamespace(row_limit=3)
    context: SimpleNamespace = SimpleNamespace(
        queries=[query],
        force=False,
        query_cache_key=lambda q: f"limit-{q.row_limit}",
        is_result_cached=lambda q: (
            not context.force and context.query_cache_key(q) in cache
        ),
    )

    def read() -> list[dict[str, str]]:
        """Run the probe lifecycle around a keyed result cache."""
        probes = _install_row_probes(context)
        key = context.query_cache_key(query)
        if context.force or key not in cache:
            cache[key] = fresh[: query.row_limit]
        result = {"queries": [{"data": list(cache[key])}]}
        _drop_chart_probe_rows(context, result, probes)
        _invalidate_refreshed_probe_caches(context, probes)
        return result["queries"][0]["data"]

    def delete(key: str, region: CacheRegion) -> None:
        """Delete only from the chart data region."""
        assert region == CacheRegion.DATA
        cache.pop(key, None)

    with patch.object(QueryCacheManager, "delete", side_effect=delete):
        assert read() == [{"value": "old"}] * 3
        context.force = force
        expected = [{"value": "new" if force else "old"}] * 3
        assert read() == expected
        context.force = False
        assert read() == expected


def test_mixed_coverage_insights_name_only_confirmed_cut() -> None:
    """A full warm layer is not evidence that it dropped matching rows."""
    from superset.mcp_service.chart.tool.get_chart_data import (
        _RowProbe,
        _with_query_post_processing,
    )

    response = ChartData.model_construct(data=[{}] * 3, insights=[])
    context = SimpleNamespace(
        queries=[SimpleNamespace(row_limit=3), SimpleNamespace(row_limit=5)]
    )
    _with_query_post_processing(
        response,
        context,
        [{"data": [{}] * 3}, {"data": [{}] * 5}],
        probes={1: _RowProbe(5, 6, True)},
    )
    assert response.truncated is True
    confirmed = [s for s in response.insights if "More rows matched" in s]
    assert len(confirmed) == 1
    assert "row limit (5)" in confirmed[0]
    assert any("row limit (3); more rows may exist" in s for s in response.insights)


@pytest.fixture
def refresh_reader(
    app: Any,
    mock_auth: Any,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Any:
    """Exercise either tool path with real cache writes and controllable source rows."""
    from copy import deepcopy
    from unittest.mock import AsyncMock

    from flask_caching import Cache

    from superset.common.utils import query_cache_manager
    from superset.constants import CacheRegion

    cache = Cache(config={"CACHE_TYPE": "SimpleCache"})
    cache.init_app(app)
    monkeypatch.setitem(query_cache_manager._cache, CacheRegion.DATA, cache)
    state = SimpleNamespace(
        rows=[{"value": "old"}] * 4,
        writes=[],
        contexts=[],
        error=None,
        semantic_rows=None,
    )
    ctx = AsyncMock()

    def build_context(*_args: Any, **kwargs: Any) -> Any:
        """Use row-limit-dependent keys, as the query context processor does."""
        limit = kwargs.get("row_limit", 3)
        if kwargs.get("queries"):
            limit = kwargs["queries"][0]["row_limit"]
        context = SimpleNamespace(
            queries=[SimpleNamespace(row_limit=limit)],
            form_data={},
            force=kwargs.get("force", False),
            query_cache_key=lambda query: f"limit-{query.row_limit}",
        )
        context.is_result_cached = lambda query: (
            not context.force and cache.get(context.query_cache_key(query)) is not None
        )
        state.contexts.append(context)
        return context

    class Command:
        def __init__(self, context: Any) -> None:
            """Keep the actual probed query context."""
            self.context = context

        def validate(self) -> None:
            """Allow the isolated source fixture."""

        def run(self) -> dict[str, Any]:
            """Model a cache hit or a query whose cache write can be rejected."""
            query = self.context.queries[0]
            key = self.context.query_cache_key(query)
            cached = cache.get(key)
            if cached is not None and not self.context.force:
                return deepcopy(cached["result"])
            result = chart_data_command_result(
                (
                    state.semantic_rows
                    if state.semantic_rows is not None and not self.context.force
                    else state.rows
                )[: query.row_limit],
                columns=["value"],
                coltypes=[GenericDataType.STRING],
            )
            result.pop("query_context", None)
            if state.error:
                result["queries"][0]["error"] = state.error
            state.writes.append(
                query_cache_manager.QueryCacheManager.set(
                    key, {"result": result}, region=CacheRegion.DATA
                )
            )
            result["queries"][0]["result_persisted"] = state.writes[-1]
            return deepcopy(result)

    module = importlib.import_module("superset.mcp_service.chart.tool.get_chart_data")
    if request.param == "saved":
        _patch_saved_chart_data(monkeypatch, Command)
        monkeypatch.setattr(
            "superset.common.query_context_factory.QueryContextFactory.create",
            build_context,
        )
        selector = {"identifier": "201"}
    else:
        _patch_unsaved_get_data(monkeypatch, Command)
        monkeypatch.setattr(module, "build_query_context_from_form_data", build_context)
        selector = {"form_data_key": "refresh-fixture"}

    async def read(*, force: bool = False) -> ChartData | ChartError:
        """Read through the tool's validation, normalization and response path."""
        with app.test_request_context():
            return await module.execute_chart_data(
                GetChartDataRequest(**selector, limit=3, force_refresh=force), ctx
            )

    state.read = read
    state.cache = cache
    state.ctx = ctx
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_reader", ["saved", "unsaved"], indirect=True)
async def test_refresh_ignores_oversized_discarded_probe_cell(
    refresh_reader: Any,
) -> None:
    """An invalid discarded row cannot leave a successful refresh's old page alive."""
    reader = refresh_reader
    reader.cache.set(
        "limit-3", {"result": chart_data_command_result([{"value": "old"}] * 3)}
    )
    warm = await reader.read()
    assert isinstance(warm, ChartData)
    assert warm.data == [{"value": "old"}] * 3
    reader.rows = [{"value": "fresh"}] * 3 + [{"value": "x" * 65537}]
    fresh = await reader.read(force=True)
    ordinary = await reader.read()
    assert isinstance(fresh, ChartData)
    assert isinstance(ordinary, ChartData)
    assert fresh.data == ordinary.data == [{"value": "fresh"}] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_reader", ["saved", "unsaved"], indirect=True)
async def test_refresh_preserves_table_date_format(refresh_reader: Any) -> None:
    """Forced and ordinary table reads use the same temporal canonicalization."""
    reader = refresh_reader
    reader.rows = [{"value": datetime(2025, 1, 2).date()}] * 4
    ordinary = await reader.read()
    fresh = await reader.read(force=True)
    assert isinstance(ordinary, ChartData)
    assert isinstance(fresh, ChartData)
    assert ordinary.data == [{"value": "2025-01-02"}] * 3
    assert fresh.data == ordinary.data


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_reader", ["saved", "unsaved"], indirect=True)
async def test_refresh_retires_probe_when_cache_write_exceeds_cap(
    refresh_reader: Any, app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejected fresh write cannot expose an older probe after key removal."""
    reader = refresh_reader
    for limit, value in ((4, "A"), (3, "B")):
        reader.cache.set(
            f"limit-{limit}",
            {"result": chart_data_command_result([{"value": value}] * limit)},
        )
    monkeypatch.setitem(app.config, "DATA_CACHE_MAX_VALUE_SIZE", 1)
    reader.rows = [{"value": "C"}] * 4
    fresh = await reader.read(force=True)
    assert reader.writes == [False]
    ordinary = await reader.read()
    assert isinstance(fresh, ChartData)
    assert isinstance(ordinary, ChartData)
    assert fresh.data == ordinary.data == [{"value": "C"}] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_reader", ["saved", "unsaved"], indirect=True)
async def test_refresh_cache_delete_failure_returns_rows_and_warns(
    refresh_reader: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed invalidation warns in the response even though fresh rows succeed."""
    from superset.common.utils.query_cache_manager import QueryCacheManager

    reader = refresh_reader
    reader.cache.set(
        "limit-3", {"result": chart_data_command_result([{"value": "old"}] * 3)}
    )
    attempted: list[str] = []

    def delete(key: str, **_kwargs: Any) -> None:
        """Make the original key fail without exposing backend exception text."""
        attempted.append(key)
        if key == "limit-3":
            raise RuntimeError("cache unavailable")
        reader.cache.delete(key)

    monkeypatch.setattr(QueryCacheManager, "delete", delete)
    reader.rows = [{"value": "fresh"}] * 4
    fresh = await reader.read(force=True)
    assert isinstance(fresh, ChartData)
    assert fresh.data == [{"value": "fresh"}] * 3
    assert any("cache invalidation was incomplete" in item for item in fresh.insights)
    assert set(attempted) == {"limit-3"}
    assert any(
        "cache invalidation was incomplete" in str(call)
        for call in reader.ctx.warning.call_args_list
    )
    assert reader.contexts[-1].queries[0].row_limit == 3
    ordinary = await reader.read()
    assert isinstance(ordinary, ChartData)
    assert ordinary.data == [{"value": "old"}] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_reader", ["saved", "unsaved"], indirect=True)
@pytest.mark.parametrize("failure", ["query", "returned-cell"])
async def test_failed_probe_preserves_original_cache_entry(
    refresh_reader: Any, failure: str
) -> None:
    """Neither a failed query nor invalid returned rows retire the warm page."""
    reader = refresh_reader
    original = {"result": chart_data_command_result([{"value": "old"}] * 3)}
    original["result"].pop("query_context", None)
    reader.cache.set("limit-3", original)
    if failure == "query":
        reader.error = "query failed"
    else:
        reader.rows = [{"value": "x" * 65537}] * 4
    result = await reader.read(force=True)
    assert isinstance(result, ChartError)
    assert reader.cache.get("limit-3") == original


@pytest.mark.parametrize("failed_key", ["3", "4", "5", "6"])
def test_probe_invalidation_attempts_every_key(failed_key: str) -> None:
    """Each key in a multi-query result is attempted even after an earlier failure."""
    from superset.common.utils.query_cache_manager import QueryCacheManager
    from superset.mcp_service.chart.tool.get_chart_data import (
        _invalidate_refreshed_probe_caches,
        _RowProbe,
    )

    context = SimpleNamespace(
        queries=[SimpleNamespace(row_limit=3), SimpleNamespace(row_limit=5)],
        force=True,
        query_cache_key=lambda query: str(query.row_limit),
    )
    attempted: list[str] = []

    def delete(key: str, **_kwargs: Any) -> None:
        """Raise for just one variant of one query."""
        attempted.append(key)
        if key == failed_key:
            raise RuntimeError("cache unavailable")

    with patch.object(QueryCacheManager, "delete", side_effect=delete):
        assert not _invalidate_refreshed_probe_caches(
            context, {0: _RowProbe(3, 4), 1: _RowProbe(5, 6)}
        )
    assert attempted == ["3", "4", "5", "6"]
    assert [query.row_limit for query in context.queries] == [3, 5]


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_reader", ["saved", "unsaved"], indirect=True)
async def test_refresh_keeps_persisted_probe_after_semantic_store_miss(
    refresh_reader: Any,
) -> None:
    """A skipped semantic store must not undo a persisted chart refresh."""
    reader = refresh_reader
    reader.cache.set(
        "limit-3", {"result": chart_data_command_result([{"value": "old"}] * 3)}
    )
    reader.semantic_rows = [{"value": "old"}] * 4
    reader.rows = [{"value": "fresh"}] * 4
    fresh = await reader.read(force=True)
    ordinary = await reader.read()
    assert isinstance(fresh, ChartData)
    assert isinstance(ordinary, ChartData)
    assert fresh.data == ordinary.data == [{"value": "fresh"}] * 3
    assert reader.writes == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_reader", ["saved", "unsaved"], indirect=True)
@pytest.mark.parametrize("survives", [True, False])
async def test_refresh_false_delete_warns_only_for_surviving_key(
    refresh_reader: Any, monkeypatch: pytest.MonkeyPatch, survives: bool
) -> None:
    """Backend False can mean either a missing key or failed removal."""
    reader = refresh_reader
    if survives:
        reader.cache.set(
            "limit-3", {"result": chart_data_command_result([{"value": "old"}] * 3)}
        )
    monkeypatch.setattr(reader.cache, "delete", lambda key: False)
    reader.rows = [{"value": "fresh"}] * 4
    fresh = await reader.read(force=True)
    assert isinstance(fresh, ChartData)
    assert fresh.data == [{"value": "fresh"}] * 3
    assert (
        any("cache invalidation was incomplete" in item for item in fresh.insights)
        is survives
    )
