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
"""Detect Mixed Timeseries charts that are configured to query two datasets."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flask_babel import _

from superset.utils import json


def chart_form_data(chart: Any) -> dict[str, Any]:
    """Return a chart's saved form data, or an empty dict when it is unreadable."""
    try:
        form_data = json.loads(getattr(chart, "params", None) or "{}")
    except (TypeError, ValueError):
        form_data = {}
    if not isinstance(form_data, dict):
        return {}
    return form_data


def form_data_queries_two_datasets(
    form_data: Mapping[str, Any] | None,
) -> bool:
    """Return whether form data turns on the secondary-dataset switch.

    The switch is the source of truth: an incomplete chart with the switch on
    and no Dataset B must not be treated as a single-dataset chart.
    """
    if not isinstance(form_data, Mapping):
        return False
    return bool(form_data.get("use_secondary_dataset"))


def chart_queries_two_datasets(chart: Any) -> bool:
    """Return whether ``chart`` is saved with the secondary-dataset switch on."""
    return form_data_queries_two_datasets(chart_form_data(chart))


def chart_config_form_data(config: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return an import/export chart config's form data, or an empty dict."""
    if not isinstance(config, Mapping):
        return {}
    params = config.get("params") or {}
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except (TypeError, ValueError):
            params = {}
    if not isinstance(params, dict):
        return {}
    return params


def chart_config_queries_two_datasets(config: Mapping[str, Any] | None) -> bool:
    """Return whether an import/export chart config uses two datasets."""
    return form_data_queries_two_datasets(chart_config_form_data(config))


TWO_DATASET_SINGLE_RESULT_ERROR = (
    "This chart uses two datasets and cannot be served as a single result. "
    "Query A and Query B run against different datasets."
)

TWO_DATASET_PORTABILITY_ERROR = (
    "Charts that use two datasets cannot be exported or imported yet. "
    "Dataset B is stored as a numeric id and would not remap on another instance."
)


def two_dataset_portability_error(chart_name: object = None) -> str:
    """Return the refusal for exporting or importing a two-dataset chart.

    When the chart's name is known, include it so a dashboard or assets
    export tells the caller which chart is blocking the bundle.
    """
    if isinstance(chart_name, str) and chart_name:
        return _(
            'Chart "%(name)s" uses two datasets and cannot be exported or '
            "imported yet. Dataset B is stored as a numeric id and would not "
            "remap on another instance.",
            name=chart_name,
        )
    return _(
        "Charts that use two datasets cannot be exported or imported yet. "
        "Dataset B is stored as a numeric id and would not remap on another instance."
    )


_MIXED_TARGET_FIELD = "_mixed_target"


def is_two_dataset_half(form_data: Mapping[str, Any] | None) -> bool:
    """Return whether form data is one stamped half of a two-dataset chart."""
    if not isinstance(form_data, Mapping):
        return False
    return form_data.get(_MIXED_TARGET_FIELD) in {"A", "B"}


def unstamped_two_dataset_request_error(
    form_data: Mapping[str, Any] | None,
) -> str | None:
    """Refuse a two-dataset request that is not one stamped Query A/B half."""
    if not form_data_queries_two_datasets(form_data):
        return None
    if is_two_dataset_half(form_data):
        return None
    return TWO_DATASET_SINGLE_RESULT_ERROR


def chart_single_result_error(chart: Any) -> str | None:
    """Refuse replaying a saved two-dataset chart as one query context."""
    if chart_queries_two_datasets(chart):
        return TWO_DATASET_SINGLE_RESULT_ERROR
    return None


def parse_datasource_uid(value: Any) -> tuple[int, str] | None:
    """Return ``(id, type)`` from a ``"<id>__<type>"`` datasource uid."""
    if not isinstance(value, str) or "__" not in value:
        return None
    datasource_id, _, datasource_type = value.partition("__")
    if not datasource_type:
        return None
    try:
        return int(datasource_id), datasource_type
    except ValueError:
        return None
