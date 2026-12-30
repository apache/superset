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
"""Dataset references stored in a dashboard's ``json_metadata``.

Native filters and display controls (``chart_customization_config``) target
datasets by id from untyped JSON, independent of the dashboard's charts, so
anything asking which dashboards depend on a dataset has to read them here.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from superset.utils import json

#: ``json_metadata`` keys whose entries carry ``targets[].datasetId``.
DATASET_TARGETING_KEYS = ("native_filter_configuration", "chart_customization_config")


def target_datasource_type(target: dict[str, Any]) -> str:
    """Older dashboard targets omit the type when datasetId names a table."""
    source_type: object = target.get("datasourceType")
    if source_type is None:
        return "table"
    return source_type if isinstance(source_type, str) else "unknown"


def _controls(metadata: dict[str, Any], key: str) -> list[Any]:
    # Older display controls need not be a list. Leave those untouched.
    controls: Any = metadata.get(key)
    return controls if isinstance(controls, list) else []


def _targets(control: Any) -> list[dict[str, Any]]:
    targets: Any = control.get("targets") if isinstance(control, dict) else None
    return targets if isinstance(targets, list) else []


def unsupported_legacy_targets(
    metadata: dict[str, Any], warn: Callable[[str], None]
) -> list[tuple[str, Any]]:
    """Report targets that cannot travel in a legacy dashboard file."""
    skipped: list[tuple[str, Any]] = []
    for key in DATASET_TARGETING_KEYS:
        for control in _controls(metadata, key):
            for target in _targets(control):
                if not isinstance(target, dict):
                    continue
                source_type: str = target_datasource_type(target)
                if source_type != "table":
                    warn(
                        f"Skipping {source_type!r} target of {control.get('id')!r}: "
                        "legacy dashboards only support table targets"
                    )
                    skipped.append((source_type, target.get("datasetId")))
    return skipped


def _legacy_target_key(source_type: str, raw_id: Any) -> tuple[str, Any]:
    # Compare 7 and "7" alike. Use text so a malformed True cannot match table 1.
    if source_type == "table":
        dataset_id: int | None = coerce_dataset_id(raw_id)
        if dataset_id is not None:
            return source_type, str(dataset_id)
    return source_type, raw_id


def _keep_legacy_target(target: Any, skipped: list[tuple[str, Any]]) -> bool:
    if not isinstance(target, dict):
        return True
    source_type: str = target_datasource_type(target)
    if _legacy_target_key(source_type, target.get("datasetId")) not in skipped:
        return True
    if source_type != "table":
        return False
    # Keep the legacy placeholder without binding it to a table on import.
    target.pop("datasetId", None)
    return True


def drop_legacy_targets(
    metadata: dict[str, Any], skipped: list[tuple[str, Any]]
) -> None:
    """Drop unsupported targets without turning a targeted filter global."""
    skipped_keys: list[tuple[str, Any]] = [
        _legacy_target_key(kind, raw_id) for kind, raw_id in skipped
    ]
    removed: list[str] = []
    for key in DATASET_TARGETING_KEYS:
        controls: list[Any] = _controls(metadata, key)
        kept: list[dict[str, Any]] = []
        for control in controls:
            targets: list[dict[str, Any]] = _targets(control)
            retained: list[dict[str, Any]] = [
                target
                for target in targets
                if _keep_legacy_target(target, skipped_keys)
            ]
            if len(retained) != len(targets):
                if not retained:
                    if isinstance(control.get("id"), str):
                        removed.append(control["id"])
                    continue
                control["targets"] = retained
                control.pop("defaultDataMask", None)
            kept.append(control)
        controls[:] = kept

    if removed:
        _drop_cascade_links(metadata, removed)


def _drop_cascade_links(metadata: dict[str, Any], removed: list[str]) -> None:
    for key in DATASET_TARGETING_KEYS:
        for control in _controls(metadata, key):
            parents: Any = (
                control.get("cascadeParentIds") if isinstance(control, dict) else None
            )
            if isinstance(parents, list):
                control["cascadeParentIds"] = [p for p in parents if p not in removed]


def coerce_dataset_id(raw_dataset_id: Any) -> int | None:
    if isinstance(raw_dataset_id, bool):
        return None
    if isinstance(raw_dataset_id, int):
        return raw_dataset_id
    if isinstance(raw_dataset_id, str) and raw_dataset_id.isdigit():
        try:
            return int(raw_dataset_id)
        except ValueError:
            return None
    return None


def parse_dashboard_metadata(json_metadata: str | None) -> dict[str, Any]:
    """Parse ``json_metadata``, returning ``{}`` when it is absent or unusable."""
    if not json_metadata:
        return {}
    try:
        metadata = json.loads(json_metadata)
    except (TypeError, ValueError):
        return {}
    return metadata if isinstance(metadata, dict) else {}


def dashboard_table_targets(metadata: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield table targets from native filters and display controls."""
    for key in DATASET_TARGETING_KEYS:
        for control in _controls(metadata, key):
            for target in _targets(control):
                if (
                    isinstance(target, dict)
                    and target_datasource_type(target) == "table"
                ):
                    yield target


def dashboard_dataset_ids(metadata: dict[str, Any]) -> set[int]:
    """Dataset ids a dashboard's native filters and display controls target.

    A semantic-view target's ``datasetId`` names a view, not a table, so it is
    left out here, as ``export_dashboard_references`` leaves it out for tables.
    Malformed configuration (non-list entries, missing or non-dict targets) is
    ignored rather than raising.
    """
    return {
        dataset_id
        for target in dashboard_table_targets(metadata)
        if (dataset_id := coerce_dataset_id(target.get("datasetId"))) is not None
    }
