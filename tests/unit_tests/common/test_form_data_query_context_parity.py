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
JS/Python parity for the server-side query context builder.

The goldens in ``superset-frontend/spec/queryContextParity/goldens/`` are
written by the frontend test ``queryContextParity.test.ts`` next to them, which
runs each case's form data through the plugin's real ``buildQuery``. This test
replays the same form data through ``build_query_context_from_form_data`` and
asserts the queries match, after ``normalize_query`` drops the differences that
cannot change what the backend runs.

When a frontend ``buildQuery`` changes, regenerate the goldens from
``superset-frontend/``::

    UPDATE_QUERY_CONTEXT_GOLDENS=1 npx jest spec/queryContextParity

and then make this test pass, either by porting the change to
``superset/common/form_data_query_context.py`` or, for a divergence that needs
its own fix, by listing the case in ``KNOWN_DIVERGENCES``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from superset.commands.chart.query_context_builder import (
    _BUILDER_MAPPED_VIZ,
    _is_builder_mapped,
)
from superset.common.form_data_query_context import (
    build_query_context_from_form_data,
)
from superset.utils import json

GOLDEN_DIR = (
    Path(__file__).resolve().parents[3]
    / "superset-frontend/spec/queryContextParity/goldens"
)
DATASOURCE = {"id": 7, "type": "table"}

# Query-object keys whose listed value is the backend default (``QueryObject``
# and ``ChartDataQueryObjectSchema``): sending the value and omitting the key
# run the same query. The frontend always sends these keys; the Python builder
# only sets them when the form data does.
QUERY_OBJECT_DEFAULTS: dict[str, Any] = {
    "annotation_layers": [],
    "applied_time_extras": {},
    "custom_form_data": {},
    "custom_params": {},
    "url_params": {},
    "filters": [],
    "orderby": [],
    "post_processing": [],
    "time_offsets": [],
    "time_compare_full_range": False,
    "series_limit": 0,
    "group_others_when_limit_reached": False,
    "order_desc": True,
    # ``No filter`` and an absent range both mean "no time bounds", unless the
    # query has a TEMPORAL_RANGE filter (see ``normalize_query``).
    "time_range": "No filter",
}

# ``extras`` entries that are equivalent to being absent (empty free-form
# WHERE/HAVING clauses).
EMPTY_EXTRAS: dict[str, Any] = {"having": "", "where": ""}

# Post-processing options the frontend leaves ``undefined`` (dropped by
# ``JSON.stringify``) and the Python builder sends as ``None``. Each listed
# option defaults to ``None`` in its ``pandas_postprocessing`` function, so the
# two are the same call. ``(operation, option)`` pairs.
NONE_DEFAULT_POST_PROCESSING_OPTIONS = frozenset({("boxplot", "percentiles")})

# Mapped viz types with no current frontend plugin, so no golden: legacy
# aliases that older saved charts may still carry.
LEGACY_ALIASES_WITHOUT_PLUGIN = frozenset({"bubble", "gantt", "ag-grid-pivot-table"})

# Cases where the Python builder is known to differ from the frontend.
# ``<viz_type>/<case name>`` -> reason. These run as strict xfails, so fixing
# the divergence fails the test until the entry is removed.
_RAW_METRICS = (
    "Python sends `metrics: []` where the frontend sends none, and "
    "`get_sqla_query` sets `need_groupby` for any non-None metrics, so the "
    "unaggregated query gets a GROUP BY over its columns"
)
KNOWN_DIVERGENCES: dict[str, str] = {
    "table/raw": _RAW_METRICS,
    "ag-grid-table/raw": _RAW_METRICS,
    "histogram_v2/basic": _RAW_METRICS,
    "echarts_timeseries_line/tooltip_metrics": (
        "tooltip-only metrics are not queried (#47097, fix in #47106)"
    ),
    "gauge_chart/min_max_metrics": (
        "Gauge's `min_metric`/`max_metric` bounds are not queried"
    ),
}


def _drop_matching(values: dict[str, Any], defaults: dict[str, Any]) -> None:
    for key, default in defaults.items():
        if key in values and values[key] == default:
            del values[key]


def normalize_query(query: dict[str, Any]) -> dict[str, Any]:
    """Drop values that the backend treats the same as an absent key."""
    normalized = json.loads(json.dumps(query))
    defaults = dict(QUERY_OBJECT_DEFAULTS)
    if any(
        isinstance(flt, dict) and flt.get("op") == "TEMPORAL_RANGE"
        for flt in normalized.get("filters") or []
    ):
        # The server copies ``time_range`` into TEMPORAL_RANGE filters, so
        # ``No filter`` and an absent range differ here.
        defaults.pop("time_range")
    _drop_matching(normalized, defaults)
    for operation in normalized.get("post_processing") or []:
        options = (operation or {}).get("options") or {}
        for key in [key for key, value in options.items() if value is None]:
            if (operation["operation"], key) in NONE_DEFAULT_POST_PROCESSING_OPTIONS:
                del options[key]
    if isinstance(extras := normalized.get("extras"), dict):
        _drop_matching(extras, EMPTY_EXTRAS)
        if not extras:
            del normalized["extras"]
    return normalized


def _load_cases() -> list[Any]:
    params = []
    for path in sorted(GOLDEN_DIR.glob("*.json")):
        golden = json.loads(path.read_text(encoding="utf-8"))
        viz_type = golden["viz_type"]
        for case in golden["cases"]:
            case_id = f"{viz_type}/{case['name']}"
            marks = []
            if reason := KNOWN_DIVERGENCES.get(case_id):
                marks.append(
                    pytest.mark.xfail(reason=reason, strict=True, raises=AssertionError)
                )
            params.append(
                pytest.param(
                    viz_type,
                    case["form_data"],
                    case["queries"],
                    id=case_id,
                    marks=marks,
                )
            )
    return params


@pytest.mark.parametrize("viz_type,form_data,expected_queries", _load_cases())
def test_query_context_matches_frontend_build_query(
    viz_type: str,
    form_data: dict[str, Any],
    expected_queries: list[dict[str, Any]],
) -> None:
    query_context = build_query_context_from_form_data(
        dict(form_data), DATASOURCE, viz_type=viz_type
    )
    actual = [normalize_query(query) for query in query_context["queries"]]
    expected = [normalize_query(query) for query in expected_queries]
    assert actual == expected


def test_known_divergences_name_existing_cases() -> None:
    case_ids = {param.id for param in _load_cases()}
    assert set(KNOWN_DIVERGENCES) <= case_ids


def test_every_mapped_viz_type_has_goldens() -> None:
    """Each frontend viz type the builder maps explicitly is parity-tested."""
    goldens = {path.stem for path in GOLDEN_DIR.glob("*.json")}
    assert all(_is_builder_mapped(viz_type) for viz_type in goldens)
    assert not LEGACY_ALIASES_WITHOUT_PLUGIN & goldens
    timeseries = {viz for viz in goldens if viz.startswith("echarts_timeseries")}
    assert timeseries >= {
        "echarts_timeseries",
        "echarts_timeseries_bar",
        "echarts_timeseries_line",
        "echarts_timeseries_scatter",
        "echarts_timeseries_smooth",
        "echarts_timeseries_step",
    }
    assert _BUILDER_MAPPED_VIZ - LEGACY_ALIASES_WITHOUT_PLUGIN <= goldens
