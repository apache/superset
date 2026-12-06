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
"""Fail CI when sample chart YAML still uses NVD3-era form-data fields.

Viz-type migrations (for example area → echarts_area) only rewrite charts
whose viz_type is still the *source* type. Sample files that already declare
an ECharts viz_type but keep old params are skipped by those processors.
This test reports those half-migrated configs so they can be fixed in YAML.
It does not rewrite files.

Legacy keys come from ``TimeseriesChart`` / area / bar processors in
``superset/migrations/shared/migrate_viz/processors.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
EXAMPLES_CHARTS = REPO_ROOT / "superset" / "examples"

# NVD3 keys the ECharts processors delete (no ECharts equivalent under this name).
NVD3_REMOVED_FIELDS = (
    "stacked_style",
    "bar_stacked",
    "show_bar_value",
    "line_interpolation",
    "contribution",
    "reduce_x_ticks",
    "show_brush",
    "show_markers",
    "order_bars",
)

# NVD3 keys the processors rename. Old name should not remain on ECharts YAML.
NVD3_RENAMED_FIELDS = {
    "bottom_margin": "x_axis_title_margin",
    "left_margin": "y_axis_title_margin",
    "show_controls": "show_extra_controls",
    "x_axis_label": "x_axis_title",
    "x_axis_format": "x_axis_time_format",
    "x_axis_showminmax": "truncateXAxis",
    "x_ticks_layout": "xAxisLabelRotation",
    "y_axis_label": "y_axis_title",
    "y_axis_showminmax": "truncateYAxis",
    "y_log_scale": "logAxis",
}

ECHARTS_VIZ_TYPES = {
    "echarts_area",
    "echarts_timeseries",
    "echarts_timeseries_bar",
    "echarts_timeseries_line",
    "echarts_timeseries_smooth",
    "echarts_timeseries_step",
}


def _chart_yaml_files() -> list[Path]:
    return sorted(EXAMPLES_CHARTS.glob("**/charts/*.yaml"))


def _issues_for_chart(path: Path, config: dict[str, Any]) -> list[str]:
    params = config.get("params") or {}
    if not isinstance(params, dict):
        return []

    viz_type = config.get("viz_type") or params.get("viz_type")
    issues: list[str] = []

    if viz_type in ECHARTS_VIZ_TYPES:
        for field in NVD3_REMOVED_FIELDS:
            if field in params:
                replacement = {
                    "stacked_style": "stack",
                    "bar_stacked": "stack",
                    "show_bar_value": "show_value",
                    "contribution": "contributionMode",
                    "show_brush": "zoomable",
                    "show_markers": "markerEnabled",
                }.get(field)
                if replacement:
                    issues.append(f"remove {field} (ECharts uses {replacement})")
                else:
                    issues.append(f"remove {field} (NVD3-only)")
        for old_name, new_name in NVD3_RENAMED_FIELDS.items():
            if old_name in params:
                issues.append(f"{old_name} is an NVD3 field; use {new_name} instead")

        # Dual Boys/Girls series on a bar chart should be stacked.
        metric_labels = {
            (metric.get("label") or "").lower()
            for metric in params.get("metrics") or []
            if isinstance(metric, dict)
        }
        if (
            viz_type == "echarts_timeseries_bar"
            and "stack" not in params
            and "boys" in metric_labels
            and "girls" in metric_labels
        ):
            issues.append(
                "missing stack (Boys/Girls bar chart should use stack: Stack)"
            )

    # histogram_v2 is not ECharts, but processors.py maps legacy
    # link_length -> bins (default 5). Flag the old key so regressions fail CI.
    if viz_type == "histogram_v2" and "link_length" in params:
        issues.append("link_length is an NVD3 field; use bins instead")

    return issues


def test_sample_chart_configs_are_not_half_migrated() -> None:
    yaml_files = _chart_yaml_files()
    assert yaml_files, f"No sample chart YAML found under {EXAMPLES_CHARTS}"

    failures: list[str] = []
    for path in yaml_files:
        loaded = yaml.safe_load(path.read_text())
        if not isinstance(loaded, dict):
            continue
        issues = _issues_for_chart(path, loaded)
        if issues:
            rel = path.relative_to(REPO_ROOT)
            failures.append(f"{rel}: " + "; ".join(issues))

    if failures:
        pytest.fail(
            "Sample chart YAML still has half-migrated NVD3 fields. "
            "Update the YAML (do not change this test to hide failures):\n"
            + "\n".join(f"  - {item}" for item in failures)
        )
