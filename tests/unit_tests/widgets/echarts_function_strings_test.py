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
"""A JavaScript function in an ECharts option is refused when written: the
renderer can't run it, and ECharts would draw its source as the label."""

from __future__ import annotations

from typing import Any

import pytest

from superset.widgets.controls import javascript_functions
from superset.widgets.registry import registry


def props(options: dict[str, Any]) -> dict[str, Any]:
    return {
        "dataBinding": {"datasetId": 1, "metrics": ["count"]},
        "echartsOptions": options,
    }


@pytest.mark.parametrize(
    "source",
    [
        "function (p) { return '$' + p.value.toLocaleString(); }",
        "async function format(p) { return p.value }",
        "(p) => p.value",
        "p => p.value",
        "value => value + ' USD'",
        "p => p",
        "  function(){}",
    ],
)
def test_a_function_string_anywhere_in_the_option_is_refused(source: str) -> None:
    widget = registry["echarts"]

    errors = widget.validate_control_values(props({"tooltip": {"formatter": source}}))

    assert [error["loc"] for error in errors] == [["echartsOptions"]]
    assert "tooltip.formatter is a JavaScript function" in errors[0]["message"]
    assert "$template" in errors[0]["message"]

    nested = props({"series": [{"label": {"formatter": source}}]})
    assert (
        "series[0].label.formatter"
        in widget.validate_control_values(nested)[0]["message"]
    )


def test_template_strings_and_prose_are_not_functions() -> None:
    widget = registry["echarts"]
    options = {
        "tooltip": {"formatter": "{b}: {c} USD"},
        "title": {"text": "2023 => 2024 (forecast)", "subtext": "function (beta) x"},
        "legend": {"data": ["Old => New (2024)"]},
        "series": [{"name": "f => growth", "data": [1, 2]}],
        "label": {"formatter": {"$template": "{{name}}"}},
    }

    assert widget.validate_control_values(props(options)) == []
    assert javascript_functions(options) == []


@pytest.mark.parametrize(
    "path,options",
    [
        (
            "series[0].renderItem",
            {
                "series": [
                    {"type": "custom", "renderItem": "function (p, api) { return {}; }"}
                ]
            },
        ),
        ("series[0].symbolSize", {"series": [{"symbolSize": "v => v[2] * 4"}]}),
        (
            "series[0].itemStyle.color",
            {"series": [{"itemStyle": {"color": "(p) => p.color"}}]},
        ),
        (
            "series[0].itemStyle.color",
            {"series": [{"itemStyle": {"color": "() => '#f00'"}}]},
        ),
        ("xAxis.data.sort", {"xAxis": {"data": {"sort": "(a, b) => a - b"}}}),
        ("series[0].data[0]", {"series": [{"data": ["x => { return x; }"]}]}),
    ],
)
def test_a_function_string_outside_a_formatter_is_refused(
    path: str, options: dict[str, Any]
) -> None:
    errors = registry["echarts"].validate_control_values(props(options))

    assert [error["loc"] for error in errors] == [["echartsOptions"]]
    assert f"{path} is a JavaScript function" in errors[0]["message"]


def test_prose_that_looks_like_an_arrow_is_kept_outside_formatters() -> None:
    options = {
        "series": [
            {"name": "x => y", "data": [{"name": "Revenue => Profit", "value": 1}]}
        ],
        "graphic": [{"type": "text", "style": {"text": "(old) => new"}}],
    }

    assert javascript_functions(options) == []


@pytest.mark.parametrize(
    "source",
    [
        "function λ(p) { return p; }",
        "({ value: point }) => point",
        "([first, second], { x = 1 }) => first + x",
        "(\tv) => v",
        "(a, b) =>\n  a - b",
    ],
)
def test_unusual_parameter_lists_still_read_as_functions(source: str) -> None:
    assert javascript_functions({"series": [{"symbolSize": source}]}) == [
        "series[0].symbolSize"
    ]


def test_a_template_or_bind_holding_an_arrow_is_not_a_function() -> None:
    options = {
        "tooltip": {"valueFormatter": {"$template": "Change => {{value}}"}},
        "series": [
            {
                "data": {"$bind": {"source": "records", "fields": {"x": "p => p"}}},
                "label": {"formatter": {"$template": "x => {{name}}"}},
            }
        ],
    }

    assert javascript_functions(options) == []
    assert registry["echarts"].validate_control_values(props(options)) == []


def test_a_long_parameter_list_is_checked_without_a_scan_per_name() -> None:
    names = ", ".join(f"p{index}" for index in range(20_000))
    body = " ".join(["q"] * 20_000)

    assert javascript_functions({"a": f"({names}) => {body}"}) == []
    assert javascript_functions({"a": f"({names}) => p19999 + {body}"}) == ["a"]
