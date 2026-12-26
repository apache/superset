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
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from superset.canvas.data import RuntimeFilter
from superset.canvas.definition.scopes import resolve_scopes
from superset.canvas.definition.validation import normalize_definition
from superset.canvas.export_filters import (
    reaching_values,
    ReachingValue,
    shape_runtime_filter,
)
from superset.utils import json
from tests.unit_tests.canvas.fixtures import canvas, FakeResolver, node

CASES: list[dict[str, Any]] = json.loads(
    (
        Path(__file__).parents[3]
        / "superset-frontend/src/features/canvas/echarts/runtimeFilterCases.json"
    ).read_text()
)


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_shape_rule_matches_frontend_cases(case: dict[str, Any]) -> None:
    assert shape_runtime_filter(case["value"]) == case["expected"]


def select(column: str = "c", *values: Any) -> dict[str, Any]:
    return {"datasetId": 1, "column": column, "values": list(values) or ["a"]}


def test_only_values_scoped_to_the_widget_reach_it() -> None:
    scopes: dict[str, dict[str, list[str]]] = {
        "filterScopes": {"f1": ["c1"], "f2": ["c2"]},
        "crossFilterScopes": {"x1": ["c1"]},
    }

    result = reaching_values(
        scopes,
        "c1",
        {"f1": select("a"), "f2": select("b")},
        {"x1": select("x")},
    )

    assert result == [
        ReachingValue("f1", RuntimeFilter.model_validate(select("a"))),
        ReachingValue("x1", RuntimeFilter.model_validate(select("x"))),
    ]


def test_unknown_source_node_is_ignored() -> None:
    scopes: dict[str, dict[str, list[str]]] = {
        "filterScopes": {"f1": ["c1"]},
        "crossFilterScopes": {},
    }

    assert reaching_values(scopes, "c1", {"ghost": select()}, {"ghost": select()}) == []


def test_cross_filters_absent_from_scopes_are_ignored() -> None:
    scopes: dict[str, dict[str, list[str]]] = {
        "filterScopes": {},
        "crossFilterScopes": {},
    }

    assert reaching_values(scopes, "c1", {}, {"x1": select()}) == []


def test_wrong_shape_is_dropped() -> None:
    scopes: dict[str, dict[str, list[str]]] = {
        "filterScopes": {"f1": ["c1"]},
        "crossFilterScopes": {},
    }
    value = {"datasetId": 1, "column": "c", "values": []}

    assert reaching_values(scopes, "c1", {"f1": value}, {}) == []


@pytest.mark.parametrize(
    "value",
    [
        {"datasetId": 1, "column": "c", "timeRange": "not a range"},
        {"datasetId": 1, "column": "c", "values": [{"nested": 1}]},
    ],
)
def test_shaped_but_invalid_value_raises(value: dict[str, Any]) -> None:
    scopes: dict[str, dict[str, list[str]]] = {
        "filterScopes": {"f1": ["c1"]},
        "crossFilterScopes": {},
    }

    with pytest.raises(ValidationError):
        reaching_values(scopes, "c1", {"f1": value}, {})


def test_more_than_100_values_raise() -> None:
    names = [f"f{i}" for i in range(101)]
    scopes: dict[str, dict[str, list[str]]] = {
        "filterScopes": {name: ["c1"] for name in names},
        "crossFilterScopes": {},
    }

    with pytest.raises(ValidationError):
        reaching_values(scopes, "c1", {name: select() for name in names}, {})


def test_resolve_scopes_with_crossfilters_off_returns_no_crossfilter_scopes(
    widget_types: FakeResolver,
) -> None:
    raw = canvas({"x1": node("xchart-1"), "x2": node("xchart-2")})
    raw["settings"] = {"crossFilters": {"enabled": False}}

    resolved = resolve_scopes(normalize_definition(raw))

    assert resolved["crossFilterScopes"] == {}
