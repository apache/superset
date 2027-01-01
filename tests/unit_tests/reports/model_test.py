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
from urllib import parse

import pytest
import rison

from superset.reports.models import ReportDataFormat, ReportSchedule


def test_get_native_filters_params():
    """
    Test the ``get_native_filters_params`` method.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "filter_id",
                    "columnName": "column_name",
                    "filterType": "filter_select",
                    "filterValues": ["value1", "value2"],
                }
            ]
        }
    }

    result, warnings = report_schedule.get_native_filters_params()
    expected = (
        "(filter_id:(extraFormData:(filters:!((col:column_name,op:IN,"
        "val:!(value1,value2)))),filterState:(label:column_name,"
        "validateStatus:!f,value:!(value1,value2)),id:filter_id,ownState:()))"
    )
    assert result == expected
    assert warnings == []


def test_get_native_filters_params_multiple_filters():
    """
    Test the ``get_native_filters_params`` method with multiple native filters.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "filter_id_1",
                    "filterType": "filter_select",
                    "columnName": "column_name_1",
                    "filterValues": ["value1", "value2"],
                },
                {
                    "nativeFilterId": "filter_id_2",
                    "filterType": "filter_select",
                    "columnName": "column_name_2",
                    "filterValues": ["value3", "value4"],
                },
            ]
        }
    }

    result, warnings = report_schedule.get_native_filters_params()
    expected = (
        "(filter_id_1:(extraFormData:(filters:!((col:column_name_1,op:IN,"
        "val:!(value1,value2)))),filterState:(label:column_name_1,"
        "validateStatus:!f,value:!(value1,value2)),id:filter_id_1,ownState:()),"
        "filter_id_2:(extraFormData:(filters:!((col:column_name_2,op:IN,"
        "val:!(value3,value4)))),filterState:(label:column_name_2,"
        "validateStatus:!f,value:!(value3,value4)),id:filter_id_2,ownState:()))"
    )
    assert result == expected
    assert warnings == []


def test_report_generate_native_filter_no_values():
    """
    Test the ``_generate_native_filter`` method with no values.
    """
    report_schedule = ReportSchedule()
    native_filter_id = "filter_id"
    column_name = "column_name"
    filter_type = "filter_select"
    values: list[str | None] = []

    result, warning = report_schedule._generate_native_filter(
        native_filter_id, filter_type, column_name, values
    )
    assert result == {
        "filter_id": {
            "id": "filter_id",
            "extraFormData": {
                "filters": [{"col": "column_name", "op": "IN", "val": []}]
            },
            "filterState": {
                "label": "column_name",
                "validateStatus": False,
                "value": [],
            },
            "ownState": {},
        }
    }
    assert warning is None


def test_get_native_filters_params_missing_filter_values():
    """
    Test the ``get_native_filters_params`` method with missing filterValues.
    Should handle gracefully by using empty list as default.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "filter_id",
                    "columnName": "column_name",
                    "filterType": "filter_select",
                    # Missing "filterValues" key - should default to []
                }
            ]
        }
    }

    # Should not raise, should handle gracefully with empty filterValues
    result, warnings = report_schedule.get_native_filters_params()
    assert "filter_id" in result
    assert "column_name" in result
    assert warnings == []


def test_get_native_filters_params_explicit_none_values():
    """
    Test the ``get_native_filters_params`` method with explicit None values.
    Should handle gracefully by coercing None to empty string/list.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "filter_id",
                    "columnName": None,  # Explicit None
                    "filterType": "filter_select",
                    "filterValues": None,  # Explicit None
                }
            ]
        }
    }

    # Should not raise TypeError, should handle gracefully
    result, warnings = report_schedule.get_native_filters_params()
    assert "filter_id" in result
    assert warnings == []


def test_get_native_filters_params_missing_required_fields():
    """
    Test the ``get_native_filters_params`` method with missing required fields.
    Filters missing nativeFilterId or filterType should be skipped.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    # Missing nativeFilterId - should be skipped
                    "filterType": "filter_select",
                    "columnName": "column_name",
                    "filterValues": ["value1"],
                },
                {
                    # Missing filterType - should be skipped
                    "nativeFilterId": "filter_2",
                    "columnName": "column_name",
                    "filterValues": ["value2"],
                },
                {
                    # Valid filter - should be processed
                    "nativeFilterId": "filter_3",
                    "filterType": "filter_select",
                    "columnName": "column_name",
                    "filterValues": ["value3"],
                },
            ]
        }
    }

    result, warnings = report_schedule.get_native_filters_params()
    # Only the valid filter should be in the result
    assert "filter_3" in result
    assert "filter_2" not in result
    assert "value1" not in result
    assert "value3" in result
    # Two malformed filters should generate two warnings
    assert len(warnings) == 2
    assert all("Skipping malformed native filter" in w for w in warnings)


def test_report_generate_native_filter():
    """
    Test the ``_generate_native_filter`` method.
    """
    report_schedule = ReportSchedule()
    native_filter_id = "filter_id"
    filter_type = "filter_select"
    column_name = "column_name"
    values = ["value1", "value2"]

    result, warning = report_schedule._generate_native_filter(
        native_filter_id, filter_type, column_name, values
    )
    assert result == {
        "filter_id": {
            "extraFormData": {
                "filters": [
                    {"col": "column_name", "op": "IN", "val": ["value1", "value2"]}
                ]
            },
            "filterState": {
                "label": "column_name",
                "validateStatus": False,
                "value": ["value1", "value2"],
            },
            "id": "filter_id",
            "ownState": {},
        }
    }
    assert warning is None


def test_get_native_filters_params_empty():
    """
    Test the ``get_native_filters_params`` method with empty extra.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {}

    result, warnings = report_schedule.get_native_filters_params()
    assert result == "()"
    assert warnings == []


def test_get_native_filters_params_no_native_filters():
    """
    Test the ``get_native_filters_params`` method with no native filters.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {"dashboard": {"nativeFilters": []}}

    result, warnings = report_schedule.get_native_filters_params()
    assert result == "()"
    assert warnings == []


def test_report_generate_native_filter_empty_values():
    """
    Test the ``_generate_native_filter`` method with empty values.
    """
    report_schedule = ReportSchedule()
    native_filter_id = "filter_id"
    filter_type = "filter_select"
    column_name = "column_name"
    values = []

    result, warning = report_schedule._generate_native_filter(
        native_filter_id, filter_type, column_name, values
    )
    assert result == {
        "filter_id": {
            "extraFormData": {
                "filters": [{"col": "column_name", "op": "IN", "val": []}]
            },
            "filterState": {
                "label": "column_name",
                "validateStatus": False,
                "value": [],
            },
            "id": "filter_id",
            "ownState": {},
        }
    }
    assert warning is None


def test_report_generate_native_filter_no_column_name():
    """
    Test the ``_generate_native_filter`` method with no column name.
    """
    report_schedule = ReportSchedule()
    native_filter_id = "filter_id"
    filter_type = "filter_select"
    column_name = ""
    values = ["value1", "value2"]

    result, warning = report_schedule._generate_native_filter(
        native_filter_id, filter_type, column_name, values
    )
    assert result == {
        "filter_id": {
            "extraFormData": {
                "filters": [{"col": "", "op": "IN", "val": ["value1", "value2"]}]
            },
            "filterState": {
                "label": "",
                "validateStatus": False,
                "value": ["value1", "value2"],
            },
            "id": "filter_id",
            "ownState": {},
        }
    }
    assert warning is None


def test_report_generate_native_filter_select_null_column():
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "F1", "filter_select", None, ["US"]
    )
    assert result["F1"]["extraFormData"]["filters"][0]["col"] == ""
    assert result["F1"]["filterState"]["label"] == ""
    assert warning is None


def test_generate_native_filter_time_normal():
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "F2", "filter_time", "ignored", ["Last week"]
    )
    assert result == {
        "F2": {
            "id": "F2",
            "extraFormData": {"time_range": "Last week"},
            "filterState": {"value": "Last week"},
            "ownState": {},
        }
    }
    assert warning is None


def test_generate_native_filter_timegrain_normal():
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "F3", "filter_timegrain", "ignored", ["P1D"]
    )
    assert result == {
        "F3": {
            "id": "F3",
            "extraFormData": {"time_grain_sqla": "P1D"},
            "filterState": {"value": ["P1D"]},
            "ownState": {},
        }
    }
    assert warning is None


def test_generate_native_filter_timecolumn_normal():
    """filter_timecolumn is the only branch missing 'id' in its output."""
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "F4", "filter_timecolumn", "ignored", ["ds"]
    )
    assert result == {
        "F4": {
            "extraFormData": {"granularity_sqla": "ds"},
            "filterState": {"value": ["ds"]},
        }
    }
    assert "id" not in result["F4"]
    assert warning is None


def test_generate_native_filter_range_normal():
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "F5", "filter_range", "price", [10, 100]
    )
    assert result == {
        "F5": {
            "id": "F5",
            "extraFormData": {
                "filters": [
                    {"col": "price", "op": ">=", "val": 10},
                    {"col": "price", "op": "<=", "val": 100},
                ]
            },
            "filterState": {
                "value": [10, 100],
                "label": "10 ≤ x ≤ 100",
            },
            "ownState": {},
        }
    }
    assert warning is None


def test_generate_native_filter_range_min_only():
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "F5", "filter_range", "price", [10]
    )
    assert result["F5"]["extraFormData"]["filters"] == [
        {"col": "price", "op": ">=", "val": 10}
    ]
    assert result["F5"]["filterState"]["label"] == "x ≥ 10"
    assert result["F5"]["filterState"]["value"] == [10, None]
    assert warning is None


def test_generate_native_filter_range_max_only():
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "F5", "filter_range", "price", [None, 100]
    )
    assert result["F5"]["extraFormData"]["filters"] == [
        {"col": "price", "op": "<=", "val": 100}
    ]
    assert result["F5"]["filterState"]["label"] == "x ≤ 100"
    assert warning is None


def test_report_generate_native_filter_unknown_filter_type():
    """
    Test the ``_generate_native_filter`` method with an unknown filter type.
    Should return empty dict and a warning message.
    """
    report_schedule = ReportSchedule()
    native_filter_id = "filter_id"
    filter_type = "filter_unknown"
    column_name = "column_name"
    values = ["value1", "value2"]

    result, warning = report_schedule._generate_native_filter(
        native_filter_id, filter_type, column_name, values
    )
    assert result == {}
    assert warning is not None
    assert "unrecognized filter type" in warning
    assert "filter_unknown" in warning
    assert "filter_id" in warning


def test_get_native_filters_params_null_native_filters():
    report_schedule = ReportSchedule()
    report_schedule.extra = {"dashboard": {"nativeFilters": None}}
    result, warnings = report_schedule.get_native_filters_params()
    assert result == "()"
    assert warnings == []


def _select(filter_id: str, values: list[Any]) -> dict[str, Any]:
    return {
        "nativeFilterId": filter_id,
        "filterType": "filter_select",
        "columnName": "col",
        "filterValues": values,
    }


def _schedule_with(native_filters: list[dict[str, Any]]) -> ReportSchedule:
    extra: dict[str, Any] = {"dashboard": {"nativeFilters": native_filters}}
    report_schedule = ReportSchedule()
    report_schedule.extra = extra  # type: ignore[assignment]
    return report_schedule


def _range(filter_id: str) -> dict[str, Any]:
    return {
        "nativeFilterId": filter_id,
        "filterType": "filter_range",
        "columnName": "num",
        "filterValues": [3000, 5000],
    }


def _time(filter_id: str, value: str) -> dict[str, Any]:
    return {
        "nativeFilterId": filter_id,
        "filterType": "filter_time",
        "columnName": "ds",
        "filterValues": [value],
    }


NATIVE_FILTER_ROUND_TRIP_CASES = {
    "single_word": [_select("F1", ["Asia"])],
    "multi_word": [_select("F1", ["North America", "Electronic Arts"])],
    "comma": [_select("F1", ["Smith, John", "a,b"])],
    "single_quote": [_select("F1", ["O'Brien"])],
    "bang": [_select("F1", ["Hello!"])],
    "non_ascii": [_select("F1", ["Zürich", "東京 都"])],
    "numeric_range": [_range("F2")],
    "time_range_relative": [_time("F3", "Last week")],
    "time_range_absolute": [_time("F3", "2004-01-01 : 2005-01-01")],
    "combined": [
        _select("F1", ["North America", "O'Brien", "a,b"]),
        _select("F4", ["Asia"]),
        _range("F2"),
        _time("F3", "Last week"),
    ],
}


def _decode_like_browser(rison_params: str) -> str:
    """Encode as the permalink redirect does, then decode once as a browser would."""
    query = parse.urlencode([("native_filters", rison_params)])
    return parse.parse_qs(query)["native_filters"][0]


@pytest.mark.parametrize(
    "native_filters",
    list(NATIVE_FILTER_ROUND_TRIP_CASES.values()),
    ids=list(NATIVE_FILTER_ROUND_TRIP_CASES),
)
def test_get_native_filters_params_round_trips_through_redirect(
    native_filters: list[dict[str, Any]],
) -> None:
    report_schedule = _schedule_with(native_filters)
    result, warnings = report_schedule.get_native_filters_params()

    expected: dict[str, Any] = {}
    for native_filter in native_filters:
        config, _ = report_schedule._generate_native_filter(
            native_filter["nativeFilterId"],
            native_filter["filterType"],
            native_filter["columnName"],
            native_filter["filterValues"],
        )
        expected.update(config)

    assert warnings == []
    assert rison.loads(_decode_like_browser(result)) == expected


def test_get_native_filters_params_single_word_unchanged() -> None:
    report_schedule = _schedule_with([_select("F1", ["Asia"])])
    result, _ = report_schedule.get_native_filters_params()
    assert "%" not in result
    assert "'" not in result
    assert "!(Asia)" in result


def test_get_native_filters_params_does_not_pre_escape_quotes() -> None:
    """
    The redirect URL-encodes the value, so a pre-escaped ``%27`` would be
    double-encoded and fail to decode in the browser.
    """
    report_schedule = _schedule_with([_select("F1", ["O'Brien"])])
    result, warnings = report_schedule.get_native_filters_params()
    assert "%27" not in result
    assert warnings == []


def test_get_native_filters_params_newline_value_does_not_warn() -> None:
    """
    Python ``rison`` is stricter than the frontend decoder and cannot parse the
    unquoted ``!(a\\nb)`` it emits for a newline, but the dashboard decodes it
    fine, so no "not applied" warning may be raised for it.
    """
    report_schedule = _schedule_with([_select("F1", ["a\nb"])])
    result, warnings = report_schedule.get_native_filters_params()
    assert warnings == []
    assert "%" not in result
    assert "a\nb" in result


def test_get_native_filters_params_unknown_filter_type():
    """
    Test the ``get_native_filters_params`` method with an unknown filter type.
    Should skip the filter and include a warning.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "filter_1",
                    "filterType": "filter_unknown_type",
                    "columnName": "column_name",
                    "filterValues": ["value1"],
                },
                {
                    "nativeFilterId": "filter_2",
                    "filterType": "filter_select",
                    "columnName": "column_name",
                    "filterValues": ["value2"],
                },
            ]
        }
    }

    result, warnings = report_schedule.get_native_filters_params()
    # The unknown filter should be skipped, valid filter should be present
    assert "filter_2" in result
    assert "filter_1" not in result
    assert "value2" in result
    # Should have one warning for the unknown filter type
    assert len(warnings) == 1
    assert "unrecognized filter type" in warnings[0]
    assert "filter_unknown_type" in warnings[0]


def test_report_generate_native_filter_time_empty_values():
    """
    Test filter_time with empty values returns empty dict and warning.
    """
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "filter_id", "filter_time", "column_name", []
    )
    assert result == {}
    assert warning is not None
    assert "filter_time" in warning
    assert "empty filterValues" in warning
    assert "filter_id" in warning


def test_report_generate_native_filter_timegrain_empty_values():
    """
    Test filter_timegrain with empty values returns empty dict and warning.
    """
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "filter_id", "filter_timegrain", "column_name", []
    )
    assert result == {}
    assert warning is not None
    assert "filter_timegrain" in warning
    assert "empty filterValues" in warning
    assert "filter_id" in warning


def test_report_generate_native_filter_timecolumn_empty_values():
    """
    Test filter_timecolumn with empty values returns empty dict and warning.
    """
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "filter_id", "filter_timecolumn", "column_name", []
    )
    assert result == {}
    assert warning is not None
    assert "filter_timecolumn" in warning
    assert "empty filterValues" in warning
    assert "filter_id" in warning


def test_report_generate_native_filter_range_empty_values():
    """
    Test filter_range with empty values returns empty dict and warning.
    """
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "filter_id", "filter_range", "column_name", []
    )
    assert result == {}
    assert warning is not None
    assert "filter_range" in warning
    assert "empty filterValues" in warning
    assert "filter_id" in warning


def test_get_native_filters_params_time_filters_empty_values():
    """
    Test get_native_filters_params with time filters having empty values.
    Should skip those filters and include warnings.
    """
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "time_filter",
                    "filterType": "filter_time",
                    "columnName": "time_col",
                    "filterValues": [],  # Empty values
                },
                {
                    "nativeFilterId": "timegrain_filter",
                    "filterType": "filter_timegrain",
                    "columnName": "grain_col",
                    "filterValues": None,  # None values (coerced to [])
                },
                {
                    "nativeFilterId": "select_filter",
                    "filterType": "filter_select",
                    "columnName": "select_col",
                    "filterValues": ["value1"],  # Valid filter
                },
            ]
        }
    }

    result, warnings = report_schedule.get_native_filters_params()
    # The time filters should be skipped, select filter should be present
    assert "select_filter" in result
    assert "time_filter" not in result
    assert "timegrain_filter" not in result
    assert "value1" in result
    # Should have two warnings for the empty time filters
    assert len(warnings) == 2
    assert any("filter_time" in w for w in warnings)
    assert any("filter_timegrain" in w for w in warnings)


def test_get_native_filters_params_missing_filter_id_key():
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "filterType": "filter_select",
                    "columnName": "col",
                    "filterValues": ["v"],
                    # Missing "nativeFilterId" key — skipped by defensive guard
                }
            ]
        }
    }
    result, warnings = report_schedule.get_native_filters_params()
    assert result == "()"
    assert len(warnings) == 1
    assert "Skipping malformed native filter" in warnings[0]


def test_generate_native_filter_empty_filter_id():
    """Empty native_filter_id triggers the ``or ""`` fallback branches."""
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "", "filter_select", "col", ["x"]
    )
    assert "" in result
    assert result[""]["id"] == ""
    assert warning is None


def test_generate_native_filter_range_zero_min():
    """Zero min_val should produce a two-sided label, not a max-only label."""
    report_schedule = ReportSchedule()
    result, _ = report_schedule._generate_native_filter(
        "F5", "filter_range", "price", [0, 100]
    )
    assert result["F5"]["extraFormData"]["filters"] == [
        {"col": "price", "op": ">=", "val": 0},
        {"col": "price", "op": "<=", "val": 100},
    ]
    # Label generation correctly treats zero as a valid bound
    assert result["F5"]["filterState"]["label"] == "0 ≤ x ≤ 100"


def test_generate_native_filter_range_zero_max():
    """Zero max_val should produce a two-sided label, not a min-only label."""
    report_schedule = ReportSchedule()
    result, _ = report_schedule._generate_native_filter(
        "F5", "filter_range", "price", [10, 0]
    )
    assert result["F5"]["extraFormData"]["filters"] == [
        {"col": "price", "op": ">=", "val": 10},
        {"col": "price", "op": "<=", "val": 0},
    ]
    assert result["F5"]["filterState"]["label"] == "10 ≤ x ≤ 0"


def test_generate_native_filter_range_both_zero():
    """Both values zero should produce a two-sided label, not an empty string."""
    report_schedule = ReportSchedule()
    result, _ = report_schedule._generate_native_filter(
        "F5", "filter_range", "price", [0, 0]
    )
    assert result["F5"]["extraFormData"]["filters"] == [
        {"col": "price", "op": ">=", "val": 0},
        {"col": "price", "op": "<=", "val": 0},
    ]
    assert result["F5"]["filterState"]["label"] == "0 ≤ x ≤ 0"


def test_get_native_filters_params_missing_filter_type():
    """Missing filterType skips the filter and emits a warning."""
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "F1",
                    "columnName": "col",
                    "filterValues": ["v"],
                }
            ]
        }
    }
    result, warnings = report_schedule.get_native_filters_params()
    assert result == "()"
    assert len(warnings) == 1
    assert "Skipping malformed native filter" in warnings[0]


def test_get_native_filters_params_missing_column_name():
    """Missing columnName defaults to empty string via .get() fallback."""
    report_schedule = ReportSchedule()
    report_schedule.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "F1",
                    "filterType": "filter_select",
                    "filterValues": ["v"],
                }
            ]
        }
    }
    result, warnings = report_schedule.get_native_filters_params()
    assert "F1" in result
    assert warnings == []


def test_generate_native_filter_range_null_column():
    """Range filter with None column_name falls back to empty string."""
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "F5", "filter_range", None, [10, 100]
    )
    assert result["F5"]["extraFormData"]["filters"][0]["col"] == ""
    assert result["F5"]["extraFormData"]["filters"][1]["col"] == ""
    assert warning is None


def test_generate_native_filter_time_empty_id():
    """Empty string filter ID for filter_time uses the ``or ""`` fallback."""
    report_schedule = ReportSchedule()
    result, warning = report_schedule._generate_native_filter(
        "", "filter_time", "ignored", ["Last week"]
    )
    assert "" in result
    assert result[""]["id"] == ""
    assert warning is None


def test_tabular_returns_csv_and_xlsx():
    """
    Test the ``tabular`` method.
    """
    assert ReportDataFormat.tabular() == {ReportDataFormat.CSV, ReportDataFormat.XLSX}


def _stale_filter_report(dashboard_metadata: object) -> ReportSchedule:
    from superset.models.dashboard import Dashboard
    from superset.utils import json

    report_schedule = ReportSchedule()
    report_schedule.dashboard = Dashboard(
        json_metadata=(
            dashboard_metadata
            if isinstance(dashboard_metadata, str)
            else json.dumps(dashboard_metadata)
        )
    )
    report_schedule.extra = {
        "dashboard": {  # type: ignore[typeddict-unknown-key]
            "nativeFilters": [
                {
                    "nativeFilterId": "NATIVE_FILTER-2",
                    "columnName": "region",
                    "filterType": "filter_select",
                    "filterValues": ["North America", "Latin America"],
                }
            ]
        }
    }
    return report_schedule


def test_get_native_filters_params_warns_about_a_deleted_filter():
    """A filter removed from the dashboard is flagged, but the run is not failed."""
    report_schedule = _stale_filter_report(
        {"native_filter_configuration": [{"id": "NATIVE_FILTER-1"}]}
    )

    result, warnings = report_schedule.get_native_filters_params()

    assert "NATIVE_FILTER-2" in result
    assert len(warnings) == 1
    assert "NATIVE_FILTER-2" in warnings[0]


def test_get_native_filters_params_does_not_warn_about_a_live_filter():
    report_schedule = _stale_filter_report(
        {"native_filter_configuration": [{"id": "NATIVE_FILTER-2"}]}
    )

    _, warnings = report_schedule.get_native_filters_params()

    assert warnings == []


def test_get_native_filters_params_tolerates_unreadable_dashboard_metadata():
    """Metadata of the wrong shape says nothing about which filters exist.

    ``null`` is excluded deliberately: it reads as an empty configuration
    rather than an unreadable one, so it is covered by
    :func:`test_get_native_filters_params_warns_on_null_metadata` instead.
    """
    for metadata in ("{not json", "[]", {"native_filter_configuration": 3}):
        report_schedule = _stale_filter_report(metadata)

        result, warnings = report_schedule.get_native_filters_params()

        assert "NATIVE_FILTER-2" in result
        assert warnings == []


def test_get_native_filters_params_warns_on_null_metadata():
    """A dashboard with ``null`` metadata has no filters, so the stored one is gone."""
    report_schedule = _stale_filter_report("null")

    result, warnings = report_schedule.get_native_filters_params()

    assert "NATIVE_FILTER-2" in result
    assert len(warnings) == 1
    assert "NATIVE_FILTER-2" in warnings[0]


def _reference_report(
    *,
    dashboard_metadata: object = None,
    position_json: str | None = None,
    native_filter_ids: list[str] | None = None,
    anchor: str | None = None,
    active_tabs: list[str] | None = None,
) -> ReportSchedule:
    """Build a report whose stored ``extra`` references the given objects."""
    from superset.models.dashboard import Dashboard
    from superset.utils import json

    report_schedule = ReportSchedule()
    report_schedule.dashboard = Dashboard(
        json_metadata=(
            dashboard_metadata
            if isinstance(dashboard_metadata, str) or dashboard_metadata is None
            else json.dumps(dashboard_metadata)
        ),
        position_json=position_json,
    )
    dashboard_state: dict[str, Any] = {}
    if native_filter_ids is not None:
        dashboard_state["nativeFilters"] = [
            {
                "nativeFilterId": filter_id,
                "columnName": "region",
                "filterType": "filter_select",
                "filterValues": ["TX"],
            }
            for filter_id in native_filter_ids
        ]
    if anchor is not None:
        dashboard_state["anchor"] = anchor
    if active_tabs is not None:
        dashboard_state["activeTabs"] = active_tabs
    report_schedule.extra = {"dashboard": dashboard_state}  # type: ignore[typeddict-item]
    return report_schedule


def test_missing_dashboard_references_flags_a_deleted_filter() -> None:
    """A stored filter id absent from the live dashboard is reported."""
    report_schedule = _reference_report(
        dashboard_metadata={"native_filter_configuration": [{"id": "NATIVE_FILTER-1"}]},
        native_filter_ids=["NATIVE_FILTER-2"],
    )

    missing = report_schedule.missing_dashboard_references()

    assert len(missing) == 1
    assert "NATIVE_FILTER-2" in missing[0]


def test_missing_dashboard_references_passes_a_live_filter() -> None:
    report_schedule = _reference_report(
        dashboard_metadata={"native_filter_configuration": [{"id": "NATIVE_FILTER-2"}]},
        native_filter_ids=["NATIVE_FILTER-2"],
    )

    assert report_schedule.missing_dashboard_references() == []


def test_missing_dashboard_references_flags_a_deleted_anchor_tab() -> None:
    """A stored single-tab anchor absent from the live layout is reported."""
    report_schedule = _reference_report(
        position_json='{"TAB-live": {}}',
        anchor="TAB-deleted",
    )

    missing = report_schedule.missing_dashboard_references()

    assert len(missing) == 1
    assert "TAB-deleted" in missing[0]


def test_missing_dashboard_references_can_leave_tabs_out() -> None:
    """Delivery asks with ``include_tabs=False``: filters, not tab anchors."""
    report_schedule = _reference_report(
        dashboard_metadata={"native_filter_configuration": []},
        position_json='{"TAB-live": {}}',
        native_filter_ids=["NATIVE_FILTER-gone"],
        anchor="TAB-deleted",
    )

    missing = report_schedule.missing_dashboard_references(include_tabs=False)

    assert len(missing) == 1
    assert "NATIVE_FILTER-gone" in missing[0]
    assert len(report_schedule.missing_dashboard_references()) == 2


def test_missing_dashboard_references_flags_a_deleted_tab_in_a_list_anchor() -> None:
    from superset.utils import json

    report_schedule = _reference_report(
        position_json='{"TAB-live": {}}',
        anchor=json.dumps(["TAB-live", "TAB-deleted"]),
    )

    missing = report_schedule.missing_dashboard_references()

    assert len(missing) == 1
    assert "TAB-deleted" in missing[0]


def test_missing_dashboard_references_flags_deleted_active_tabs() -> None:
    report_schedule = _reference_report(
        position_json='{"TAB-live": {}}',
        active_tabs=["TAB-live", "TAB-deleted"],
    )

    missing = report_schedule.missing_dashboard_references()

    assert len(missing) == 1
    assert "TAB-deleted" in missing[0]


def test_missing_dashboard_references_ignores_active_tabs_under_a_list_anchor() -> None:
    """A JSON-list anchor delivers per-tab permalinks that carry no activeTabs.

    ``_get_tabs_urls`` builds each url with ``"activeTabs": None``, so a
    deleted id there cannot change what is delivered and must not refuse the
    run. Only the anchor ids that branch really uses are worth checking.
    """
    from superset.utils import json

    report_schedule = _reference_report(
        position_json='{"TAB-live": {}, "TAB-other": {}}',
        anchor=json.dumps(["TAB-live", "TAB-other"]),
        active_tabs=["TAB-live", "TAB-deleted"],
    )

    assert report_schedule.missing_dashboard_references() == []


def test_missing_dashboard_references_flags_a_deleted_anchor_in_a_list() -> None:
    """The anchor ids of that same branch are still checked."""
    from superset.utils import json

    report_schedule = _reference_report(
        position_json='{"TAB-live": {}}',
        anchor=json.dumps(["TAB-live", "TAB-deleted"]),
    )

    missing = report_schedule.missing_dashboard_references()

    assert len(missing) == 1
    assert "TAB-deleted" in missing[0]


def test_missing_dashboard_references_flags_active_tabs_under_a_single_anchor() -> None:
    """A bare-string anchor keeps activeTabs, so a deleted id there still counts.

    That branch of ``get_dashboard_urls`` spreads the whole stored
    ``dashboard_state`` into one permalink, activeTabs included.
    """
    report_schedule = _reference_report(
        position_json='{"TAB-live": {}}',
        anchor="TAB-live",
        active_tabs=["TAB-live", "TAB-deleted"],
    )

    missing = report_schedule.missing_dashboard_references()

    assert len(missing) == 1
    assert "TAB-deleted" in missing[0]


def test_missing_dashboard_references_passes_live_tabs() -> None:
    from superset.utils import json

    report_schedule = _reference_report(
        position_json='{"TAB-live": {}, "TAB-other": {}}',
        anchor=json.dumps(["TAB-live", "TAB-other"]),
        active_tabs=["TAB-live"],
    )

    assert report_schedule.missing_dashboard_references() == []


def test_missing_dashboard_references_tolerates_an_unreadable_layout() -> None:
    """An unreadable layout yields no tab references rather than failing a run.

    A tab only decides which part of the layout is shown, so an id that cannot
    be confirmed is not worth refusing over. Unreadable *metadata* is a
    different matter and is covered by
    :func:`test_missing_dashboard_references_refuses_filters_it_cannot_confirm`.
    ``null`` is excluded deliberately: it reads as an absent object rather than
    an unreadable one, and is covered by the two ``..._reads_null_...`` tests.
    """
    for position in ("{not json", "[]"):
        report_schedule = _reference_report(
            position_json=position,
            anchor="TAB-deleted",
        )

        assert report_schedule.missing_dashboard_references() == []


def test_missing_dashboard_references_flags_a_tab_on_an_empty_layout() -> None:
    """An absent layout has no tabs, matching how create/update validate them."""
    report_schedule = _reference_report(position_json=None, anchor="TAB-deleted")

    missing = report_schedule.missing_dashboard_references()

    assert len(missing) == 1
    assert "TAB-deleted" in missing[0]


def test_missing_dashboard_references_without_a_dashboard() -> None:
    report_schedule = ReportSchedule()
    report_schedule.extra = {"dashboard": {"anchor": "TAB-deleted"}}

    assert report_schedule.missing_dashboard_references() == []


def test_missing_dashboard_references_reads_null_metadata_as_no_filters() -> None:
    """``null`` metadata has no filters, so a stored filter id is missing."""
    report_schedule = _reference_report(
        dashboard_metadata="null",
        native_filter_ids=["NATIVE_FILTER-gone"],
    )

    assert report_schedule.missing_dashboard_references() == [
        "native filter NATIVE_FILTER-gone"
    ]


def test_missing_dashboard_references_reads_null_layout_as_no_tabs() -> None:
    """``null`` layout has no tabs, so a stored anchor id is missing."""
    report_schedule = _reference_report(
        position_json="null",
        anchor="TAB-deleted",
    )

    assert report_schedule.missing_dashboard_references() == [
        "dashboard tab TAB-deleted"
    ]


def test_missing_dashboard_references_survives_an_unhashable_filter_id() -> None:
    """A filter whose ``id`` is a list or dict cannot match a stored id.

    Collecting such a value into a set raises ``TypeError`` before any
    comparison happens, which would fail the run outright.
    """
    report_schedule = _reference_report(
        dashboard_metadata={
            "native_filter_configuration": [
                {"id": ["NATIVE_FILTER-gone"]},
                {"id": {"a": 1}},
                {"id": "NATIVE_FILTER-live"},
            ]
        },
        native_filter_ids=["NATIVE_FILTER-gone", "NATIVE_FILTER-live"],
    )

    assert report_schedule.missing_dashboard_references() == [
        "native filter NATIVE_FILTER-gone"
    ]


def test_missing_dashboard_references_refuses_filters_it_cannot_confirm() -> None:
    """Stored filters on unreadable metadata can't be applied, so don't send.

    Metadata that cannot be read cannot confirm any stored filter id. Sending
    anyway drops every one of them and records a success, which is the defect
    this check exists to stop, and would also disagree with the re-enable
    check, which refuses the same report.
    """
    for metadata in ("{not json", "[]", {"native_filter_configuration": 3}):
        report_schedule = _reference_report(
            dashboard_metadata=metadata,
            native_filter_ids=["NATIVE_FILTER-2"],
        )

        assert report_schedule.missing_dashboard_references() == [
            "native filter NATIVE_FILTER-2"
        ]


def test_missing_dashboard_references_without_a_dashboard_keeps_its_filters() -> None:
    """With no dashboard at all there is nothing to compare against."""
    report_schedule = _reference_report(native_filter_ids=["NATIVE_FILTER-2"])
    report_schedule.dashboard = None

    assert report_schedule.missing_dashboard_references() == []
