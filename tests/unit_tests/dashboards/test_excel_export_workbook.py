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
"""Tests for passing already-resolved query contexts into the workbook builder.

The builder's own behavior (sheet naming, skipped charts, filter application) is
covered through the Celery task in
``tests/unit_tests/tasks/test_export_dashboard_excel.py``.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from openpyxl import load_workbook

from superset.dashboards.excel_export import email
from superset.dashboards.excel_export.workbook import (
    build_workbook,
    ChartSkippedError,
)
from superset.exceptions import OAuth2RedirectError, OAuth2TokenRefreshError
from superset.utils import json

MODULE = "superset.dashboards.excel_export.workbook"


def _chart(chart_id: int, name: str) -> mock.MagicMock:
    chart = mock.MagicMock()
    chart.id = chart_id
    chart.slice_name = name
    chart.viz_type = "table"
    chart.query_context = json.dumps({"queries": [{"row_limit": 100}]})
    return chart


@pytest.fixture
def mocks() -> Iterator[dict[str, Any]]:
    """Patch the builder's collaborators; keep the real xlsx writer."""
    with mock.patch.multiple(
        MODULE,
        get_charts_in_layout_order=mock.DEFAULT,
        get_dashboard_filter_context=mock.DEFAULT,
        ChartDataQueryContextSchema=mock.DEFAULT,
        ChartDataCommand=mock.DEFAULT,
        resolve_query_context=mock.DEFAULT,
    ) as patched:
        patched["get_dashboard_filter_context"].return_value.extra_form_data = {}
        patched["ChartDataCommand"].return_value.run.return_value = {
            "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
        }
        yield patched


@pytest.fixture
def workbook_path() -> Iterator[str]:
    file_descriptor, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(file_descriptor)
    yield path
    if os.path.exists(path):
        os.remove(path)


def _build(path: str, **kwargs: Any) -> Any:
    dashboard = mock.MagicMock()
    dashboard.id = 1
    return build_workbook(
        path, dashboard, {}, "job-1", "data", mock.MagicMock(), **kwargs
    )


def test_provided_query_context_is_used_without_resolving_again(
    mocks: dict[str, Any], workbook_path: str
) -> None:
    """Use the context measured by the row budget."""
    chart = _chart(10, "First")
    mocks["get_charts_in_layout_order"].return_value = [chart]
    provided = {"queries": [{"row_limit": 7, "metrics": ["count"]}]}

    _build(workbook_path, query_contexts={10: provided})

    mocks["resolve_query_context"].assert_not_called()
    loaded = mocks["ChartDataQueryContextSchema"].return_value.load.call_args.args[0]
    assert loaded["queries"] == provided["queries"]


def test_columns_not_included_in_export_are_left_out(
    mocks: dict[str, Any], workbook_path: str
) -> None:
    """A sheet has the same columns as the chart's own CSV and Excel files."""
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Orders")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [
            {
                "colnames": ["status", "raw_status", "sales"],
                "data": [{"status": "<b>open</b>", "raw_status": "open", "sales": 10}],
            },
            {"colnames": ["sales"], "data": [{"sales": 10}]},
        ]
    }
    query_context = {
        "queries": [{}],
        "form_data": {
            "viz_type": "table",
            "column_config": {"status": {"includeInExport": False}},
        },
    }

    _build(workbook_path, query_contexts={10: query_context})

    rows = [
        [cell.value for cell in row]
        for sheet in load_workbook(workbook_path).worksheets
        for row in sheet.iter_rows()
    ]
    assert rows == [["raw_status", "sales"], ["open", 10], ["sales"], [10]]


def test_a_chart_resolved_to_none_is_skipped_without_resolving_again(
    mocks: dict[str, Any], workbook_path: str
) -> None:
    """``None`` marks a chart already resolved as unexportable."""
    chart = _chart(20, "Skipped")
    mocks["get_charts_in_layout_order"].return_value = [chart]

    errored = _build(workbook_path, query_contexts={20: None})

    mocks["resolve_query_context"].assert_not_called()
    mocks["ChartDataCommand"].return_value.run.assert_not_called()
    assert [label for labels in errored.values() for label in labels] == [
        "20 - Skipped"
    ]


def test_skipped_charts_are_listed_by_reason_without_running(
    mocks: dict[str, Any], workbook_path: str
) -> None:
    """A chart the plan left out is reported under its reason and never queried, even
    though its context resolves; the other chart still exports."""
    exported = _chart(10, "Sales")
    pivot = _chart(20, "Pivot")
    mocks["get_charts_in_layout_order"].return_value = [exported, pivot]

    errored = _build(
        workbook_path,
        query_contexts={10: {"queries": [{"row_limit": 5}]}},
        skipped_charts={20: email.ERROR_UNBOUNDED},
    )

    assert errored == {email.ERROR_UNBOUNDED: ["20 - Pivot"]}
    mocks["resolve_query_context"].assert_not_called()
    mocks["ChartDataCommand"].return_value.run.assert_called_once()


def test_a_chart_missing_from_the_map_is_resolved_by_the_builder(
    mocks: dict[str, Any], workbook_path: str
) -> None:
    """Resolve charts missing from a partial context map."""
    chart = _chart(30, "Unmapped")
    mocks["get_charts_in_layout_order"].return_value = [chart]
    mocks["resolve_query_context"].return_value = {"queries": [{"row_limit": 5}]}

    _build(workbook_path, query_contexts={})

    mocks["resolve_query_context"].assert_called_once_with(chart)


def test_unsupported_semantic_chart_is_listed_without_running(
    mocks: dict[str, Any], workbook_path: str
) -> None:
    """A chart type semantic views refuse is an expected skip, not an error."""
    exported = _chart(10, "Sales")
    refused = _chart(20, "Rose")
    refused.datasource_type = "semantic_view"
    refused.viz_type = "rose"
    mocks["get_charts_in_layout_order"].return_value = [exported, refused]

    with mock.patch(f"{MODULE}.logger") as logger:
        errored = _build(workbook_path)

    assert errored == {email.ERROR_UNSUPPORTED_CHART_TYPE: ["20 - Rose"]}
    mocks["ChartDataCommand"].return_value.run.assert_called_once()
    logger.exception.assert_not_called()


def test_time_option_semantic_partition_is_listed_without_running(
    mocks: dict[str, Any], workbook_path: str
) -> None:
    """A Partition using a time option is an expected skip on a semantic view."""
    exported: mock.MagicMock = _chart(10, "Sales")
    refused: mock.MagicMock = _chart(20, "Partition")
    refused.datasource_type = "semantic_view"
    refused.viz_type = "partition"
    refused.params = json.dumps({"time_series_option": "point_diff"})
    mocks["get_charts_in_layout_order"].return_value = [exported, refused]

    errored = _build(workbook_path)

    assert errored == {email.ERROR_UNSUPPORTED_CHART_TYPE: ["20 - Partition"]}
    mocks["ChartDataCommand"].return_value.run.assert_called_once()


@pytest.mark.parametrize("unavailable", [False, True], ids=["refused", "unavailable"])
def test_a_chart_refused_by_time_range_limits_is_listed_with_its_reason(
    mocks: dict[str, Any], workbook_path: str, unavailable: bool
) -> None:
    from superset.time_range_limits.policy import (
        TimeRangeLimitError,
        TimeRangeLimitsUnavailableError,
    )

    chart = _chart(10, "Sales")
    mocks["get_charts_in_layout_order"].return_value = [chart]
    mocks["ChartDataCommand"].return_value.run.side_effect = (
        TimeRangeLimitsUnavailableError()
        if unavailable
        else TimeRangeLimitError("MAX_SPAN_EXCEEDED", "Too long", {})
    )

    with mock.patch(f"{MODULE}.logger") as logger:
        errored = _build(workbook_path, query_contexts={10: {"queries": [{}]}})

    assert errored == {email.ERROR_TIME_RANGE_LIMITS: ["10 - Sales"]}
    logger.exception.assert_not_called()
    assert email.errored_groups(errored)[0][0].startswith(
        "The following charts were omitted because of the time range limits"
    )


def _oauth2_redirect_error() -> OAuth2RedirectError:
    return OAuth2RedirectError("https://auth.example/start", "tab-id", "https://r")


@pytest.mark.parametrize(
    "error_factory",
    [_oauth2_redirect_error, OAuth2TokenRefreshError],
    ids=["redirect", "token-refresh"],
)
def test_oauth2_error_skips_chart_with_warning_only(
    mocks: dict[str, Any],
    workbook_path: str,
    caplog: pytest.LogCaptureFixture,
    error_factory: Any,
) -> None:
    """A missing per-user OAuth2 token skips the chart without an ERROR log."""
    blocked = _chart(10, "Sales")
    exported = _chart(20, "Users")
    mocks["get_charts_in_layout_order"].return_value = [blocked, exported]
    mocks["ChartDataCommand"].return_value.run.side_effect = [
        error_factory(),
        {"queries": [{"colnames": ["a"], "data": [{"a": 1}]}]},
    ]

    with caplog.at_level(logging.DEBUG, logger=MODULE):
        errored = _build(
            workbook_path,
            query_contexts={10: {"queries": [{}]}, 20: {"queries": [{}]}},
        )

    assert errored == {email.ERROR_GENERAL: ["10 - Sales"]}
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].exc_info is None
    assert warnings[0].getMessage() == (
        "Skipping chart 10 in dashboard export job-1 (OAuth2 authorization required)"
    )
    assert mocks["ChartDataCommand"].return_value.run.call_count == 2


def test_chart_skipped_error_still_logs_could_not_render(
    mocks: dict[str, Any], workbook_path: str, caplog: pytest.LogCaptureFixture
) -> None:
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Sales")]
    mocks["ChartDataCommand"].return_value.run.side_effect = ChartSkippedError()

    with caplog.at_level(logging.DEBUG, logger=MODULE):
        errored = _build(workbook_path, query_contexts={10: {"queries": [{}]}})

    assert errored == {email.ERROR_GENERAL: ["10 - Sales"]}
    assert [r.getMessage() for r in caplog.records] == [
        "Skipping chart 10 in dashboard export job-1 (could not render)"
    ]
    assert caplog.records[0].levelno == logging.WARNING


def test_other_exceptions_are_still_logged_with_traceback(
    mocks: dict[str, Any], workbook_path: str, caplog: pytest.LogCaptureFixture
) -> None:
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Sales")]
    mocks["ChartDataCommand"].return_value.run.side_effect = RuntimeError("boom")

    with caplog.at_level(logging.DEBUG, logger=MODULE):
        errored = _build(workbook_path, query_contexts={10: {"queries": [{}]}})

    assert errored == {email.ERROR_GENERAL: ["10 - Sales"]}
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
    assert caplog.records[0].exc_info is not None
