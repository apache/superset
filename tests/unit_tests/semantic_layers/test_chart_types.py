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
from unittest.mock import MagicMock

import pytest

from superset.exceptions import QueryObjectValidationError
from superset.semantic_layers.chart_types import (
    pin_saved_chart_type,
    saved_chart_form_data,
    semantic_chart_refusal,
    validate_query_context_chart_type,
    validate_semantic_chart_type,
)
from superset.utils import json


@pytest.mark.parametrize(
    ("viz_type", "label"),
    [
        ("histogram_v2", "Histogram"),
        ("cal_heatmap", "Calendar Heatmap"),
        ("time_table", "Time-series Table"),
        ("time_pivot", "Time-series Period Pivot"),
        ("rose", "Nightingale Rose"),
        ("horizon", "Horizon"),
        ("paired_ttest", "Paired t-test"),
    ],
)
def test_raw_row_charts_are_refused_with_an_alternative(
    viz_type: str, label: str
) -> None:
    """Each incompatible visualization reports its name and a usable alternative."""
    error: pytest.ExceptionInfo[QueryObjectValidationError]
    with pytest.raises(QueryObjectValidationError, match=label) as error:
        validate_semantic_chart_type("semantic_view", viz_type)
    assert "not yet supported on semantic views. Use " in str(error.value)


@pytest.mark.parametrize("viz_type", [["histogram_v2"], {"type": "table"}, 1, False])
def test_malformed_semantic_chart_type_is_rejected(viz_type: object) -> None:
    """Invalid metadata raises a validation error instead of a server error."""
    with pytest.raises(QueryObjectValidationError, match="Chart type must be a string"):
        validate_semantic_chart_type("semantic_view", viz_type)


@pytest.mark.parametrize(
    "viz_type", [None, "table", "echarts_timeseries_line", "mixed_timeseries"]
)
def test_supported_or_unspecified_semantic_chart_type_is_allowed(
    viz_type: str | None,
) -> None:
    """Supported charts and requests without visualization metadata remain valid."""
    validate_semantic_chart_type("semantic_view", viz_type)


@pytest.mark.parametrize("viz_type", ["histogram_v2", ["histogram_v2"], None])
def test_ordinary_datasets_are_outside_the_policy(viz_type: object) -> None:
    """The semantic policy does not validate ordinary dataset visualization input."""
    validate_semantic_chart_type("table", viz_type)


@pytest.mark.parametrize(
    ("datasource_type", "viz_type", "refused"),
    [
        ("semantic_view", "rose", True),
        ("semantic_view", "table", False),
        ("semantic_view", None, False),
        ("semantic_view", ["rose"], False),
        ("table", "rose", False),
        (None, "rose", False),
    ],
)
def test_semantic_chart_refusal(
    datasource_type: str | None, viz_type: object, refused: bool
) -> None:
    """Only a known refused type on a semantic view returns a reason."""
    reason: str | None = semantic_chart_refusal(datasource_type, viz_type)
    assert (reason is not None) is refused
    if refused:
        assert "Nightingale Rose" in str(reason)


def test_pin_saved_chart_type_overrides_a_stale_request_type() -> None:
    """A replayed context can't claim a supported type the chart no longer has."""
    payload: dict[str, Any] = {"form_data": {"viz_type": "table", "x": 1}}
    pin_saved_chart_type(payload, "semantic_view", "histogram_v2")
    assert payload["form_data"] == {"viz_type": "histogram_v2", "x": 1}


@pytest.mark.parametrize(
    ("datasource_type", "viz_type"),
    [("semantic_view", "pivot_table_v2"), ("table", "histogram_v2")],
)
def test_pin_saved_chart_type_leaves_other_charts_alone(
    datasource_type: str, viz_type: str
) -> None:
    """Supported and non-semantic charts keep their saved context verbatim."""
    payload: dict[str, Any] = {"queries": [{}]}
    pin_saved_chart_type(payload, datasource_type, viz_type)
    assert payload == {"queries": [{}]}


def test_pin_saved_chart_type_replaces_a_stale_refused_request_type() -> None:
    """A chart switched to a supported type isn't replayed under its old type."""
    payload: dict[str, Any] = {"form_data": {"viz_type": "rose", "x": 1}}
    pin_saved_chart_type(payload, "semantic_view", "table")
    assert payload["form_data"] == {"viz_type": "table", "x": 1}


def test_query_context_chart_type_falls_back_to_the_saved_chart() -> None:
    """Without a request type, the saved chart's type is validated."""
    query_context: MagicMock = MagicMock()
    query_context.datasource.type = "semantic_view"
    query_context.form_data = {}
    query_context.slice_.viz_type = "rose"
    with pytest.raises(QueryObjectValidationError, match="Nightingale Rose"):
        validate_query_context_chart_type(query_context)


PARTITION_TIME_OPTIONS: list[str] = [
    "time_series",
    "agg_mean",
    "agg_sum",
    "point_diff",
    "point_percent",
    "point_factor",
    "adv_anal",
]


@pytest.mark.parametrize("option", PARTITION_TIME_OPTIONS)
def test_partition_time_options_are_refused(option: str) -> None:
    """Partition's time options need a timestamp a semantic view never returns."""
    form_data: dict[str, Any] = {"time_series_option": option}
    with pytest.raises(
        QueryObjectValidationError,
        match="Partition time-series options are not yet supported on semantic "
        'views. Choose "Not Time Series" or use a Line or Bar chart.',
    ):
        validate_semantic_chart_type("semantic_view", "partition", form_data=form_data)
    assert semantic_chart_refusal("semantic_view", "partition", form_data=form_data)


@pytest.mark.parametrize("form_data", [None, {}, {"time_series_option": "not_time"}])
def test_partition_without_time_options_is_allowed(
    form_data: dict[str, Any] | None,
) -> None:
    """The default "Not Time Series" Partition sends a plain grouped query."""
    validate_semantic_chart_type("semantic_view", "partition", form_data=form_data)
    assert (
        semantic_chart_refusal("semantic_view", "partition", form_data=form_data)
        is None
    )


@pytest.mark.parametrize("option", PARTITION_TIME_OPTIONS)
def test_partition_time_options_on_datasets_are_allowed(option: str) -> None:
    """Ordinary datasets return the timestamp, so every option still works."""
    form_data: dict[str, Any] = {"time_series_option": option}
    validate_semantic_chart_type("table", "partition", form_data=form_data)
    assert semantic_chart_refusal("table", "partition", form_data=form_data) is None


def test_query_context_partition_option_falls_back_to_the_saved_chart() -> None:
    """Without request form data, the saved chart's time option is validated."""
    query_context: MagicMock = MagicMock()
    query_context.datasource.type = "semantic_view"
    query_context.form_data = {}
    query_context.slice_.viz_type = "partition"
    query_context.slice_.datasource_type = "semantic_view"
    query_context.slice_.params = json.dumps(
        {"viz_type": "partition", "time_series_option": "point_diff"}
    )
    with pytest.raises(QueryObjectValidationError, match="Partition time-series"):
        validate_query_context_chart_type(query_context)


def test_query_context_partition_request_option_wins() -> None:
    """Explore can switch a saved time-mode Partition back to "Not Time Series"."""
    query_context: MagicMock = MagicMock()
    query_context.datasource.type = "semantic_view"
    query_context.form_data = {
        "viz_type": "partition",
        "time_series_option": "not_time",
    }
    query_context.slice_.viz_type = "partition"
    query_context.slice_.datasource_type = "semantic_view"
    query_context.slice_.params = json.dumps({"time_series_option": "point_diff"})
    validate_query_context_chart_type(query_context)


@pytest.mark.parametrize(
    ("datasource_type", "params", "expected"),
    [
        (
            "semantic_view",
            '{"time_series_option": "agg_sum"}',
            {"time_series_option": "agg_sum"},
        ),
        ("semantic_view", None, {}),
        ("semantic_view", "{not json", {}),
        ("semantic_view", "[1]", {}),
        ("table", "{not json", {}),
    ],
)
def test_saved_chart_form_data_never_raises(
    datasource_type: str, params: str | None, expected: dict[str, Any]
) -> None:
    """Missing, malformed or non-semantic saved options read as empty."""
    chart: MagicMock = MagicMock(datasource_type=datasource_type, params=params)
    assert saved_chart_form_data(chart) == expected
