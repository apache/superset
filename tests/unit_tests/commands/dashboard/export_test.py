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
from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from sqlalchemy.orm.session import Session

from superset.utils import json


def _make_mock_dashboard(json_metadata: dict[str, Any]) -> MagicMock:
    dashboard = MagicMock()
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.theme = None
    dashboard.slices = []
    dashboard.tags = []
    dashboard.export_to_dict.return_value = {
        "position_json": json.dumps(
            {
                "DASHBOARD_VERSION_KEY": "v2",
                "ROOT_ID": {"children": ["GRID_ID"], "id": "ROOT_ID", "type": "ROOT"},
                "GRID_ID": {
                    "children": [],
                    "id": "GRID_ID",
                    "parents": ["ROOT_ID"],
                    "type": "GRID",
                },
                "HEADER_ID": {
                    "id": "HEADER_ID",
                    "meta": {"text": "Test Dashboard"},
                    "type": "HEADER",
                },
            }
        ),
        "json_metadata": json.dumps(json_metadata),
    }
    return dashboard


def test_file_content_replaces_dataset_id_with_uuid_in_display_controls():
    """
    _file_content must replace datasetId with datasetUuid in chart_customization_config
    targets, mirroring what it already does for native_filter_configuration.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    dataset_uuid = str(uuid.uuid4())

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-abc",
                    "type": "CHART_CUSTOMIZATION",
                    "targets": [{"datasetId": 99, "column": {"name": "col"}}],
                },
                {
                    "id": "CUSTOMIZATION-divider",
                    "type": "CHART_CUSTOMIZATION_DIVIDER",
                    "targets": [],
                },
            ],
        }
    )

    mock_dataset = MagicMock()
    mock_dataset.id = 99
    mock_dataset.uuid = dataset_uuid

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[mock_dataset],
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    result = yaml.safe_load(content)
    customizations = result["metadata"]["chart_customization_config"]

    # datasetUuid must be added; datasetId preserved for backward compat
    target = customizations[0]["targets"][0]
    assert target["datasetUuid"] == dataset_uuid
    assert target["datasetId"] == 99

    # Dividers with no targets must be unaffected
    assert customizations[1]["targets"] == []


def test_export_import_preserves_dynamic_titles_for_repeated_chart() -> None:
    """Exported layout titles survive importing under a different chart ID."""
    from superset.commands.dashboard.export import ExportDashboardsCommand
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    chart_uuid = str(uuid.uuid4())
    dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [
                {
                    "id": "country-filter",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                }
            ],
        }
    )
    exported = dashboard.export_to_dict.return_value
    position = json.loads(exported["position_json"])
    position["GRID_ID"]["children"] = ["CHART-first", "CHART-second"]
    titles = [
        {
            "template": "{{chart_title}} in {{country}}",
            "tokenMappings": {"country": "country-filter"},
        },
        {
            "template": "Comparison for {{country}}",
            "tokenMappings": {"country": "country-filter"},
        },
    ]
    for key, title, base in zip(
        ["CHART-first", "CHART-second"], titles, ["Revenue", "Comparison"], strict=True
    ):
        position[key] = {
            "id": key,
            "type": "CHART",
            "meta": {
                "chartId": 101,
                "uuid": chart_uuid,
                "sliceNameOverride": base,
                "dynamicTitle": title,
            },
        }
    exported["position_json"] = json.dumps(position)

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids", return_value=[]
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        config = yaml.safe_load(ExportDashboardsCommand._file_content(dashboard))
    # Exercise the real export serialization and importer ID-remapping boundary.
    imported = update_id_refs(config, {chart_uuid: 202}, {})
    for key, title, base in zip(
        ["CHART-first", "CHART-second"], titles, ["Revenue", "Comparison"], strict=True
    ):
        meta = imported["position"][key]["meta"]
        assert meta["chartId"] == 202
        assert meta["dynamicTitle"] == title
        assert meta["sliceNameOverride"] == base
    assert (
        imported["metadata"]["native_filter_configuration"][0]["id"] == "country-filter"
    )


def test_file_content_batches_dataset_lookup_across_targets():
    """
    Regression test: dataset lookups must go through a single batched
    DatasetDAO.find_by_ids call, not one DatasetDAO.find_by_id call per
    target. Multiple filters/customizations referencing the same dataset
    must not trigger redundant DB round-trips.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    dataset_uuid_1 = str(uuid.uuid4())
    dataset_uuid_2 = str(uuid.uuid4())

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [
                {
                    "id": "FILTER-1",
                    "targets": [{"datasetId": 1}, {"datasetId": 2}],
                },
                {
                    "id": "FILTER-2",
                    "targets": [{"datasetId": 1}],
                },
            ],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-1",
                    "type": "CHART_CUSTOMIZATION",
                    "targets": [{"datasetId": 1}],
                },
            ],
        }
    )

    mock_dataset_1 = MagicMock()
    mock_dataset_1.id = 1
    mock_dataset_1.uuid = dataset_uuid_1
    mock_dataset_2 = MagicMock()
    mock_dataset_2.id = 2
    mock_dataset_2.uuid = dataset_uuid_2

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[mock_dataset_1, mock_dataset_2],
        ) as mock_find_by_ids,
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_id"
        ) as mock_find_by_id,
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    mock_find_by_id.assert_not_called()
    mock_find_by_ids.assert_called_once()
    (called_ids,), kwargs = mock_find_by_ids.call_args
    assert set(called_ids) == {1, 2}
    # A target in the trash still resolves to its dataset.
    assert kwargs == {"skip_visibility_filter": True}

    result = yaml.safe_load(content)
    native_filters = result["metadata"]["native_filter_configuration"]
    assert native_filters[0]["targets"][0]["datasetUuid"] == dataset_uuid_1
    assert native_filters[0]["targets"][1]["datasetUuid"] == dataset_uuid_2
    assert native_filters[1]["targets"][0]["datasetUuid"] == dataset_uuid_1

    customization_target = result["metadata"]["chart_customization_config"][0][
        "targets"
    ][0]
    assert customization_target["datasetUuid"] == dataset_uuid_1


def test_export_batches_dataset_export_across_targets():
    """
    Regression test: _export must batch dataset exports into a single
    ExportDatasetsCommand call, not one call per target. Multiple
    filters/customizations referencing the same dataset must only trigger
    a single find_by_ids lookup and a single export command.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [
                {
                    "id": "FILTER-1",
                    "targets": [{"datasetId": 1}, {"datasetId": 2}],
                },
            ],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-1",
                    "type": "CHART_CUSTOMIZATION",
                    "targets": [{"datasetId": 1}],
                },
            ],
        }
    )

    mock_dataset_1 = MagicMock()
    mock_dataset_1.id = 1
    mock_dataset_2 = MagicMock()
    mock_dataset_2.id = 2
    mock_datasets_cmd = MagicMock()
    mock_datasets_cmd.run.return_value = iter([])

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[mock_dataset_1, mock_dataset_2],
        ) as mock_find_by_ids,
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_id"
        ) as mock_find_by_id,
        patch(
            "superset.commands.dashboard.export.ExportDatasetsCommand",
            return_value=mock_datasets_cmd,
        ) as mock_datasets_cls,
        patch(
            "superset.commands.dashboard.export.ExportChartsCommand"
        ) as mock_charts_cls,
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        mock_charts_cls.return_value.run.return_value = iter([])
        list(ExportDashboardsCommand._export(mock_dashboard))

    mock_find_by_id.assert_not_called()
    mock_find_by_ids.assert_called_once()
    # A dataset in the trash is still bundled for the filters that use it.
    assert mock_find_by_ids.call_args.kwargs == {"skip_visibility_filter": True}
    mock_datasets_cls.assert_called_once()
    mock_datasets_cmd.run.assert_called_once()
    (called_ids,), _ = mock_datasets_cls.call_args
    assert set(called_ids) == {1, 2}


def test_file_content_resolves_string_and_int_dataset_ids_to_same_dataset():
    """
    Regression test: datasetId may be stored as either an int or a numeric
    string (native_filter_cache.py types it int | str). A target with a
    string datasetId must still resolve against the (int-keyed) dataset
    lookup instead of silently missing datasetUuid.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    dataset_uuid = str(uuid.uuid4())

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [
                {
                    "id": "FILTER-1",
                    "targets": [{"datasetId": "5"}, {"datasetId": 5}],
                },
            ],
            "chart_customization_config": [],
        }
    )

    mock_dataset = MagicMock()
    mock_dataset.id = 5
    mock_dataset.uuid = dataset_uuid

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[mock_dataset],
        ) as mock_find_by_ids,
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    # both the string and int forms of the same id are batched together
    (called_ids,), _ = mock_find_by_ids.call_args
    assert set(called_ids) == {5}

    native_filters = yaml.safe_load(content)["metadata"]["native_filter_configuration"]
    assert native_filters[0]["targets"][0]["datasetUuid"] == dataset_uuid
    assert native_filters[0]["targets"][1]["datasetUuid"] == dataset_uuid


def test_coerce_dataset_id_rejects_non_integral_values():
    """Regression test: bare int() silently truncates 1.9 to 1, parses "1_0" as 10."""
    from superset.commands.dashboard.export import _coerce_dataset_id

    assert _coerce_dataset_id(5) == 5
    assert _coerce_dataset_id("5") == 5
    assert _coerce_dataset_id(1.9) is None
    assert _coerce_dataset_id("1.9") is None
    assert _coerce_dataset_id("1_0") is None
    assert _coerce_dataset_id("abc") is None
    assert _coerce_dataset_id(None) is None
    assert _coerce_dataset_id(True) is None
    assert _coerce_dataset_id(-5) == -5
    assert _coerce_dataset_id("-5") is None


def test_export_skips_dangling_dataset_references_without_raising():
    """
    Regression test: the find_by_ids pre-filter in _export must only pass
    ids that actually resolved to ExportDatasetsCommand. Passing every
    referenced id straight through — including one for a dataset that no
    longer exists — would make ExportModelsCommand.validate() raise
    DatasetNotFoundError and abort the entire dashboard export over a
    single dangling filter/customization reference.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [
                {
                    "id": "FILTER-1",
                    "targets": [{"datasetId": 1}, {"datasetId": 2}],
                },
            ],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-1",
                    "type": "CHART_CUSTOMIZATION",
                    # dataset 3 no longer exists (deleted dataset)
                    "targets": [{"datasetId": 3}],
                },
            ],
        }
    )

    mock_dataset_1 = MagicMock()
    mock_dataset_1.id = 1
    mock_dataset_2 = MagicMock()
    mock_dataset_2.id = 2
    mock_datasets_cmd = MagicMock()
    mock_datasets_cmd.run.return_value = iter([])

    with (
        # dataset 3 is deliberately absent from the resolved list
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[mock_dataset_1, mock_dataset_2],
        ),
        patch(
            "superset.commands.dashboard.export.ExportDatasetsCommand",
            return_value=mock_datasets_cmd,
        ) as mock_datasets_cls,
        patch(
            "superset.commands.dashboard.export.ExportChartsCommand"
        ) as mock_charts_cls,
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        mock_charts_cls.return_value.run.return_value = iter([])
        # must not raise DatasetNotFoundError
        list(ExportDashboardsCommand._export(mock_dashboard))

    mock_datasets_cls.assert_called_once()
    (called_ids,), _ = mock_datasets_cls.call_args
    assert set(called_ids) == {1, 2}


def test_export_yields_dataset_files_for_display_controls():
    """
    _export must yield dataset files for datasets referenced by display controls.

    The _export generator has a second pass over json_metadata (separate from
    _file_content) whose job is to emit dataset YAML files into the bundle.
    Without this, the round-trip fails: the UUID is in the dashboard YAML but
    the dataset file is absent from the ZIP.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    dataset_id = 42
    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-abc",
                    "type": "CHART_CUSTOMIZATION",
                    "targets": [{"datasetId": dataset_id}],
                },
            ],
        }
    )

    mock_dataset = MagicMock()
    mock_dataset.id = dataset_id
    sentinel_file = ("datasets/my_dataset.yaml", lambda: "dataset_content")
    mock_datasets_cmd = MagicMock()
    mock_datasets_cmd.run.return_value = iter([sentinel_file])

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[mock_dataset],
        ),
        patch(
            "superset.commands.dashboard.export.ExportDatasetsCommand",
            return_value=mock_datasets_cmd,
        ) as mock_datasets_cls,
        patch(
            "superset.commands.dashboard.export.ExportChartsCommand"
        ) as mock_charts_cls,
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        mock_charts_cls.return_value.run.return_value = iter([])
        results = list(ExportDashboardsCommand._export(mock_dashboard))

    mock_datasets_cls.assert_called_once_with([dataset_id], include_deleted=True)
    mock_datasets_cmd.run.assert_called_once()
    filenames = [name for name, _ in results]
    assert "datasets/my_dataset.yaml" in filenames


def test_file_content_null_chart_customization_config_does_not_raise():
    """
    When chart_customization_config is explicitly null in metadata,
    _file_content must not raise — the `or []` guard handles it.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [],
            "chart_customization_config": None,
        }
    )

    with patch(
        "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    result = yaml.safe_load(content)
    assert result["metadata"]["chart_customization_config"] is None


def test_file_content_omits_roles_field():
    """
    Dashboard export no longer emits resource-level role restrictions.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard({"native_filter_configuration": []})

    with patch(
        "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    result = yaml.safe_load(content)
    assert "roles" not in result


def test_position_json_chart_id_is_stable_across_environments() -> None:
    """
    Regression for #32972: dashboard export must produce stable output that does
    not vary with env-local integer chartIds.

    The export format includes a ``meta.chartId`` field inside each ``CHART-*``
    position entry. Historically that integer was the database auto-increment
    primary key from the source environment. When a bundle is imported into a
    different environment the importer (``update_id_refs``) rewrites those IDs to
    the destination-env primary keys, so a second export from the destination
    would serialize the new env-local integers — the same logical chart produced
    different ``chartId`` values in each environment.

    The exporter now derives ``meta.chartId`` from the (stable) ``meta.uuid``
    instead, so this test asserts that two exports of the same logical dashboard
    agree on ``chartId`` even when the underlying chart has a different integer
    primary key in each environment.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"

    # ------------------------------------------------------------------ #
    # Source environment: chart has auto-increment id = 392               #
    # ------------------------------------------------------------------ #
    source_position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"children": ["GRID_ID"], "id": "ROOT_ID", "type": "ROOT"},
        "GRID_ID": {
            "children": ["CHART-srcAAA"],
            "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "type": "GRID",
        },
        "HEADER_ID": {
            "id": "HEADER_ID",
            "meta": {"text": "My Dashboard"},
            "type": "HEADER",
        },
        "CHART-srcAAA": {
            "children": [],
            "id": "CHART-srcAAA",
            "meta": {
                "chartId": 392,  # source-env integer primary key
                "height": 20,
                "sliceName": "My Wonderful Chart",
                "uuid": chart_uuid,
                "width": 4,
            },
            "parents": ["ROOT_ID", "GRID_ID"],
            "type": "CHART",
        },
    }

    src_dashboard = MagicMock()
    src_dashboard.dashboard_title = "My Dashboard"
    src_dashboard.theme = None
    src_dashboard.slices = []
    src_dashboard.tags = []
    src_dashboard.export_to_dict.return_value = {
        "position_json": json.dumps(source_position),
        "json_metadata": json.dumps({"native_filter_configuration": []}),
    }

    with patch(
        "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        first_export_content = ExportDashboardsCommand._file_content(src_dashboard)

    first_export = yaml.safe_load(first_export_content)
    first_chart_positions = [
        node
        for node in first_export["position"].values()
        if isinstance(node, dict) and node.get("type") == "CHART"
    ]
    assert first_chart_positions, "Export must contain at least one CHART position node"
    first_chart_meta = first_chart_positions[0]["meta"]

    # uuid must be present — it is the stable cross-environment identifier
    assert first_chart_meta.get("uuid") == chart_uuid, (
        "meta.uuid must be present in exported position_json; "
        "it is the stable identifier that survives re-import."
    )

    # ------------------------------------------------------------------ #
    # Destination environment: same chart receives a different id = 1001  #
    # (This is what happens after import — update_id_refs rewrites the    #
    # chartId field inside position_json to the destination-env integer.) #
    # ------------------------------------------------------------------ #
    dest_position = {
        k: (
            {
                **v,
                "meta": {
                    **v["meta"],
                    "chartId": 1001,  # destination-env integer primary key
                },
            }
            if isinstance(v, dict)
            and v.get("type") == "CHART"
            and v.get("meta", {}).get("uuid") == chart_uuid
            else v
        )
        for k, v in source_position.items()
    }

    dest_dashboard = MagicMock()
    dest_dashboard.dashboard_title = "My Dashboard"
    dest_dashboard.theme = None
    dest_dashboard.slices = []
    dest_dashboard.tags = []
    dest_dashboard.export_to_dict.return_value = {
        "position_json": json.dumps(dest_position),
        "json_metadata": json.dumps({"native_filter_configuration": []}),
    }

    with patch(
        "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        second_export_content = ExportDashboardsCommand._file_content(dest_dashboard)

    second_export = yaml.safe_load(second_export_content)
    second_chart_positions = [
        node
        for node in second_export["position"].values()
        if isinstance(node, dict) and node.get("type") == "CHART"
    ]
    assert second_chart_positions, "Second export must contain at least one CHART node"
    second_chart_meta = second_chart_positions[0]["meta"]

    # uuid must survive the re-import round-trip unchanged
    assert second_chart_meta.get("uuid") == chart_uuid, (
        "meta.uuid must be stable across export → import → re-export; "
        "UUIDs are the cross-environment identity, not integer IDs."
    )

    # ------------------------------------------------------------------ #
    # THE INVARIANT: chartId must be stable across environments.         #
    #                                                                     #
    # The source-env export and the destination-env export (whose        #
    # position_json carries a different env-local integer after import)   #
    # must agree on chartId, because it is derived from the stable        #
    # meta.uuid rather than the env-local primary key.                    #
    # ------------------------------------------------------------------ #
    first_chart_id = first_chart_meta.get("chartId")
    second_chart_id = second_chart_meta.get("chartId")

    assert first_chart_id == second_chart_id, (
        f"meta.chartId must be stable across environments, but the source-env "
        f"export produced chartId={first_chart_id!r} while the destination-env "
        f"export (after re-import with remapped IDs) produced "
        f"chartId={second_chart_id!r}. "
        "Env-local integer IDs must not leak into the export format (issue "
        "#32972); chartId is derived from meta.uuid so the export stays "
        "environment-independent."
    )


def _export_with_chart(
    chart_uuid: str,
    chart_id: int,
    json_metadata: dict[str, Any],
) -> dict[str, Any]:
    """Export a single-chart dashboard and return the parsed YAML payload."""
    from superset.commands.dashboard.export import ExportDashboardsCommand

    position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"children": ["GRID_ID"], "id": "ROOT_ID", "type": "ROOT"},
        "GRID_ID": {
            "children": ["CHART-aaa"],
            "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "type": "GRID",
        },
        "CHART-aaa": {
            "children": [],
            "id": "CHART-aaa",
            "meta": {
                "chartId": chart_id,
                "height": 20,
                "sliceName": "Chart",
                "uuid": chart_uuid,
                "width": 4,
            },
            "parents": ["ROOT_ID", "GRID_ID"],
            "type": "CHART",
        },
    }

    dashboard = MagicMock()
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.theme = None
    dashboard.slices = []
    dashboard.tags = []
    dashboard.export_to_dict.return_value = {
        "position_json": json.dumps(position),
        "json_metadata": json.dumps(json_metadata),
    }

    with patch(
        "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        content = ExportDashboardsCommand._file_content(dashboard)

    return yaml.safe_load(content)


def test_orphan_chart_gets_uuid_derived_chart_id() -> None:
    """
    A chart in ``model.slices`` that is NOT referenced in ``position_json`` is
    appended via ``append_charts`` (which writes the env-local ``chart.id``).
    ``_stabilize_chart_ids`` runs afterwards, so the appended node must end up
    with a UUID-derived ``chartId`` rather than the env-local integer.
    """
    from superset.commands.dashboard.export import (
        ExportDashboardsCommand,
        stable_chart_id,
    )

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    env_local_id = 392

    orphan = MagicMock()
    orphan.id = env_local_id
    orphan.uuid = chart_uuid
    orphan.slice_name = "Orphan Chart"

    # position_json references no charts, so ``orphan`` is appended as an orphan.
    mock_dashboard = _make_mock_dashboard({"native_filter_configuration": []})
    mock_dashboard.slices = [orphan]

    with patch(
        "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    result = yaml.safe_load(content)
    chart_nodes = [
        node
        for node in result["position"].values()
        if isinstance(node, dict) and node.get("type") == "CHART"
    ]
    assert chart_nodes, "Orphan chart must be appended to the position tree"
    chart_meta = chart_nodes[0]["meta"]
    assert chart_meta["uuid"] == chart_uuid
    # The env-local id must have been stabilized away, not serialized verbatim.
    assert chart_meta["chartId"] == stable_chart_id(chart_uuid)
    assert chart_meta["chartId"] != env_local_id


def test_stabilize_chart_ids_skips_invalid_uuid() -> None:
    """A malformed meta.uuid must not abort the whole dashboard export."""
    result = _export_with_chart(
        "not-a-valid-uuid",
        392,
        {"native_filter_configuration": []},
    )
    chart_nodes = [
        node
        for node in result["position"].values()
        if isinstance(node, dict) and node.get("type") == "CHART"
    ]
    # Export still succeeds; the unstabilizable node keeps its original chartId.
    assert chart_nodes
    assert chart_nodes[0]["meta"]["chartId"] == 392


def test_stabilize_chart_ids_remaps_native_filter_scope() -> None:
    """Native filter scope.excluded / chartsInScope must track the stabilized id."""
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-1",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": [392]},
                    "chartsInScope": [392],
                }
            ]
        },
    )

    native_filter = result["metadata"]["native_filter_configuration"][0]
    assert native_filter["scope"]["excluded"] == [new_id]
    assert native_filter["chartsInScope"] == [new_id]


def test_stabilize_chart_ids_remaps_display_control_scope() -> None:
    """Display control scope.excluded / chartsInScope must track the stabilized id."""
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            "native_filter_configuration": [],
            "chart_customization_config": [
                {
                    "id": "CHART_CUSTOMIZATION-1",
                    "type": "CHART_CUSTOMIZATION",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": [392]},
                    "chartsInScope": [392],
                    "targets": [],
                }
            ],
        },
    )

    display_control = result["metadata"]["chart_customization_config"][0]
    assert display_control["scope"]["excluded"] == [new_id]
    assert display_control["chartsInScope"] == [new_id]


@pytest.mark.parametrize(
    "config_key", ["native_filter_configuration", "chart_customization_config"]
)
def test_stabilize_chart_ids_remaps_selected_layers(config_key: str) -> None:
    """Layer keys embed a chart id, so they must track the stabilized id."""
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            config_key: [
                {
                    "id": "ITEM-1",
                    "scope": {
                        "rootPath": ["ROOT_ID"],
                        "excluded": [],
                        "selectedLayers": ["chart-392-layer-1", "chart-999-layer-0"],
                    },
                }
            ]
        },
    )

    scope = result["metadata"][config_key][0]["scope"]
    assert scope["selectedLayers"] == [f"chart-{new_id}-layer-1"]


def test_stabilize_chart_ids_remaps_cross_filter_selected_layers() -> None:
    """Cross-filter scopes are edited in the same tree, so they hold layers too."""
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            "global_chart_configuration": {
                "scope": {
                    "rootPath": ["ROOT_ID"],
                    "excluded": [],
                    "selectedLayers": ["chart-392-layer-1"],
                },
            },
        },
    )

    scope = result["metadata"]["global_chart_configuration"]["scope"]
    assert scope["selectedLayers"] == [f"chart-{new_id}-layer-1"]


@pytest.mark.parametrize(
    "config_key", ["native_filter_configuration", "chart_customization_config"]
)
def test_selected_layers_survive_an_export_import_round_trip(config_key: str) -> None:
    """
    The exporter replaces the ids in the layout, so the importer can only
    resolve a layer key when the exporter rewrote that key to the same id.
    Remapping on one side alone leaves the selection unresolvable.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    bundle = _export_with_chart(
        chart_uuid,
        392,
        {
            config_key: [
                {
                    "id": "ITEM-1",
                    "scope": {
                        "rootPath": ["ROOT_ID"],
                        "excluded": [],
                        "selectedLayers": ["chart-392-layer-1"],
                    },
                }
            ]
        },
    )

    imported = update_id_refs(bundle, {chart_uuid: 1001}, {})

    scope = imported["metadata"][config_key][0]["scope"]
    assert scope["selectedLayers"] == ["chart-1001-layer-1"]


def test_stabilize_chart_ids_remaps_cross_filter_configuration() -> None:
    """global_chart_configuration and chart_configuration must be remapped."""
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            "native_filter_configuration": [],
            "global_chart_configuration": {
                "scope": {"rootPath": ["ROOT_ID"], "excluded": [392]},
                "chartsInScope": [392],
            },
            "chart_configuration": {
                "392": {
                    "id": 392,
                    "crossFilters": {
                        "scope": {"rootPath": ["ROOT_ID"], "excluded": [392]},
                        "chartsInScope": [392],
                    },
                }
            },
        },
    )

    metadata = result["metadata"]
    assert metadata["global_chart_configuration"]["scope"]["excluded"] == [new_id]
    assert metadata["global_chart_configuration"]["chartsInScope"] == [new_id]

    # chart_configuration is re-keyed and its inner id / scopes are remapped.
    assert str(new_id) in metadata["chart_configuration"]
    chart_config = metadata["chart_configuration"][str(new_id)]
    assert chart_config["id"] == new_id
    assert chart_config["crossFilters"]["scope"]["excluded"] == [new_id]
    assert chart_config["crossFilters"]["chartsInScope"] == [new_id]


def test_stable_chart_id_is_deterministic_and_in_range() -> None:
    """
    stable_chart_id must derive a stable, environment-independent integer from a
    chart UUID. The same UUID always yields the same id, and the id stays within
    the positive signed 32-bit range so it can stand in for a database
    auto-increment primary key without colliding with the sign bit.
    """
    from superset.commands.dashboard.export import (
        _STABLE_CHART_ID_MODULO,
        stable_chart_id,
    )

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"

    # Deterministic: repeated derivations of the same UUID agree.
    assert stable_chart_id(chart_uuid) == stable_chart_id(chart_uuid)

    # Distinct UUIDs map to distinct ids (no accidental collapse).
    other_uuid = "00000000-0000-4000-8000-000000000001"
    assert stable_chart_id(chart_uuid) != stable_chart_id(other_uuid)

    # Bounded to [1, _STABLE_CHART_ID_MODULO] for any UUID, including one whose
    # high bits are all set (boundary case). Static inputs keep the test
    # deterministic.
    high_bits_uuid = "ffffffff-ffff-4fff-bfff-ffffffffffff"
    for candidate in (chart_uuid, other_uuid, high_bits_uuid):
        derived = stable_chart_id(candidate)
        assert 1 <= derived <= _STABLE_CHART_ID_MODULO


def test_stabilize_chart_ids_remaps_default_filters() -> None:
    """
    default_filters is a JSON *string* keyed by env-local chart id. The exporter
    must parse it, remap the top-level keys to the stabilized ids, and re-emit it
    as a JSON string so the bundle never leaks the source-env integer.
    """
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            "native_filter_configuration": [],
            "default_filters": json.dumps({"392": {"__time_range": "No filter"}}),
        },
    )

    # default_filters round-trips as a JSON string keyed by the stabilized id.
    default_filters = json.loads(result["metadata"]["default_filters"])
    assert str(new_id) in default_filters
    assert "392" not in default_filters
    assert default_filters[str(new_id)] == {"__time_range": "No filter"}


def test_stabilize_chart_ids_remaps_timed_refresh_immune_slices() -> None:
    """
    timed_refresh_immune_slices is a flat list of env-local chart ids. Each entry
    must be remapped to the stabilized id so the immune list keeps pointing at the
    same logical charts after a cross-environment round-trip.
    """
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            "native_filter_configuration": [],
            "timed_refresh_immune_slices": [392],
        },
    )

    assert result["metadata"]["timed_refresh_immune_slices"] == [new_id]


def test_stabilize_chart_ids_remaps_filter_scopes_keys_and_immune() -> None:
    """
    filter_scopes is a dict keyed by env-local chart id, whose values hold nested
    per-column ``immune`` lists of chart ids. The exporter must remap BOTH the
    top-level keys AND the nested immune arrays to the stabilized ids.
    """
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            "native_filter_configuration": [],
            "filter_scopes": {
                "392": {
                    "region": {
                        "scope": ["ROOT_ID"],
                        "immune": [392],
                    }
                }
            },
        },
    )

    filter_scopes = result["metadata"]["filter_scopes"]
    # Top-level key remapped to the stabilized id (and the old key is gone).
    assert str(new_id) in filter_scopes
    assert "392" not in filter_scopes
    # Nested immune array remapped too.
    assert filter_scopes[str(new_id)]["region"]["immune"] == [new_id]


def test_stabilize_chart_ids_remaps_expanded_slices() -> None:
    """
    expanded_slices is a dict keyed by env-local chart id. The exporter must
    re-key it to the stabilized ids while preserving the values.
    """
    from superset.commands.dashboard.export import stable_chart_id

    chart_uuid = "812bc377-ac09-475a-8d34-a63f7f087bd7"
    new_id = stable_chart_id(chart_uuid)

    result = _export_with_chart(
        chart_uuid,
        392,
        {
            "native_filter_configuration": [],
            "expanded_slices": {"392": True},
        },
    )

    expanded_slices = result["metadata"]["expanded_slices"]
    assert str(new_id) in expanded_slices
    assert "392" not in expanded_slices
    assert expanded_slices[str(new_id)] is True


def test_file_content_missing_dataset_preserves_dataset_id() -> None:
    """
    When DatasetDAO.find_by_ids does not return a match for a display
    control target's dataset, datasetId is preserved (dual-write: it was
    never popped) and no datasetUuid is added — the target is not silently
    emptied.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard(
        {
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-orphan",
                    "type": "CHART_CUSTOMIZATION",
                    "targets": [{"datasetId": 9999}],
                },
            ],
        }
    )

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[],
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    result = yaml.safe_load(content)
    target = result["metadata"]["chart_customization_config"][0]["targets"][0]
    assert target["datasetId"] == 9999
    assert "datasetUuid" not in target


def test_stabilize_chart_ids_resolves_id_collisions() -> None:
    """
    Two charts whose UUIDs reduce to the same derived id must still get distinct
    stabilized ids, so the chart-keyed metadata remaps (filter_scopes,
    chart_configuration, …) never silently overwrite one another. The forced
    collision is simulated by stubbing ``stable_chart_id`` to a constant.
    """
    from superset.commands.dashboard.export import _stabilize_chart_ids

    uuid_a = "00000000-0000-4000-8000-00000000000a"
    uuid_b = "00000000-0000-4000-8000-00000000000b"
    payload: dict[str, Any] = {
        "position": {
            "CHART-a": {
                "type": "CHART",
                "meta": {"chartId": 1, "uuid": uuid_a},
            },
            "CHART-b": {
                "type": "CHART",
                "meta": {"chartId": 2, "uuid": uuid_b},
            },
        },
        "metadata": {
            "expanded_slices": {"1": True, "2": False},
        },
    }

    with patch(
        "superset.commands.dashboard.export.stable_chart_id",
        return_value=100,
    ):
        _stabilize_chart_ids(payload)

    id_a = payload["position"]["CHART-a"]["meta"]["chartId"]
    id_b = payload["position"]["CHART-b"]["meta"]["chartId"]
    # Distinct ids despite the collision; one keeps the derived value, the other
    # is deterministically probed forward.
    assert id_a != id_b
    assert {id_a, id_b} == {100, 101}
    # Neither expanded_slices entry was dropped by a key clash.
    assert set(payload["metadata"]["expanded_slices"]) == {str(id_a), str(id_b)}


def test_file_name_untitled_dashboard_falls_back_to_id() -> None:
    """
    ``dashboard_title`` is nullable and the API accepts ``null`` for it, so an
    untitled dashboard must still export instead of raising ``TypeError``.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    dashboard = MagicMock()
    dashboard.id = 7
    dashboard.dashboard_title = None

    assert ExportDashboardsCommand._file_name(dashboard) == "dashboards/7.yaml"
    file_name, _ = next(
        ExportDashboardsCommand._export(dashboard, export_related=False)
    )
    assert file_name == "dashboards/7.yaml"


def test_untitled_dashboard_export_can_be_reimported(session: Session) -> None:
    """
    An untitled dashboard's export bundle must import back cleanly.
    """
    from superset import db, security_manager
    from superset.commands.dashboard.export import ExportDashboardsCommand
    from superset.commands.dashboard.importers.v1 import ImportDashboardsCommand
    from superset.commands.importers.v1.utils import METADATA_FILE_NAME
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    Slice.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    dashboard = Dashboard(dashboard_title=None, position_json="{}")
    db.session.add(dashboard)
    db.session.flush()

    with patch(
        "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        contents = {
            file_name: file_content()
            for file_name, file_content in ExportDashboardsCommand._export(
                dashboard, export_related=False
            )
        }
    contents[METADATA_FILE_NAME] = yaml.safe_dump(
        {"version": "1.0.0", "type": "Dashboard", "timestamp": "2026-01-01T00:00:00"}
    )
    db.session.delete(dashboard)
    db.session.flush()

    with patch.object(security_manager, "can_access", return_value=True):
        ImportDashboardsCommand(contents, overwrite=True).run()

    assert db.session.query(Dashboard).count() == 1


NULL_NATIVE_FILTER_SHAPES = [
    pytest.param(None, id="null-filter-list"),
    pytest.param([{"id": "NATIVE_FILTER-1", "targets": None}], id="null-targets"),
]


@pytest.mark.parametrize("native_filters", NULL_NATIVE_FILTER_SHAPES)
def test_file_content_accepts_null_native_filter_configuration(
    native_filters: list[dict[str, Any]] | None,
) -> None:
    """
    The metadata schema allows a null filter list and null filter targets, so
    either must export unchanged instead of failing.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    metadata = {"native_filter_configuration": native_filters}
    mock_dashboard = _make_mock_dashboard(metadata)

    with patch(
        "superset.commands.dashboard.export.DatasetDAO.find_by_ids", return_value=[]
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    assert yaml.safe_load(content)["metadata"] == metadata


@pytest.mark.parametrize("native_filters", NULL_NATIVE_FILTER_SHAPES)
def test_export_accepts_null_native_filter_configuration(
    native_filters: list[dict[str, Any]] | None,
) -> None:
    """
    A null filter list or null filter targets must not stop the export from
    bundling the datasets that display controls reference.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": native_filters,
            "chart_customization_config": [
                {"id": "CUSTOMIZATION-1", "targets": [{"datasetId": 1}]},
            ],
        }
    )
    mock_dataset = MagicMock()
    mock_dataset.id = 1

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[mock_dataset],
        ),
        patch(
            "superset.commands.dashboard.export.ExportDatasetsCommand"
        ) as mock_datasets_cls,
        patch("superset.commands.dashboard.export.ExportChartsCommand"),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        list(ExportDashboardsCommand._export(mock_dashboard))

    (called_ids,), _ = mock_datasets_cls.call_args
    assert called_ids == [1]


def test_export_multiple_dashboards_includes_every_dashboards_tags() -> None:
    """
    Exporting several dashboards with TAGGING_SYSTEM on writes one tags.yaml
    holding the tags of every exported dashboard, not only the first one.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand
    from superset.tags.models import TagType

    def make_tag(name: str) -> MagicMock:
        tag = MagicMock()
        tag.name = name
        tag.description = f"{name} description"
        tag.type = TagType.custom
        return tag

    dashboards = {}
    for dashboard_id, tag_name in ((1, "finance"), (2, "marketing")):
        dashboard = _make_mock_dashboard({"native_filter_configuration": []})
        dashboard.id = dashboard_id
        dashboard.dashboard_title = f"Dashboard {dashboard_id}"
        dashboard.tags = [make_tag(tag_name)]
        dashboards[dashboard_id] = dashboard

    with (
        patch(
            "superset.commands.dashboard.export.DashboardDAO.find_by_ids",
            return_value=list(dashboards.values()),
        ),
        patch(
            "superset.daos.dashboard.DashboardDAO.find_by_id",
            side_effect=dashboards.get,
        ),
        patch(
            "superset.commands.dashboard.export.ExportChartsCommand"
        ) as mock_charts_cls,
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=True,
        ),
    ):
        mock_charts_cls.return_value.run.return_value = iter([])
        mock_charts_cls.chart_ids_with_annotation_sources.return_value = []
        files = dict(ExportDashboardsCommand([1, 2]).run())
        tags_content = files["tags.yaml"]()

    tag_names = {tag["tag_name"] for tag in yaml.safe_load(tags_content)["tags"]}
    assert tag_names == {"finance", "marketing"}


@pytest.mark.parametrize(
    "target",
    [
        pytest.param({"datasetId": 404, "column": {"name": "col"}}, id="unknown-id"),
        pytest.param({"datasetId": "404", "column": {"name": "col"}}, id="string-id"),
        pytest.param({"datasetId": "abc", "column": {"name": "col"}}, id="malformed"),
    ],
)
def test_file_content_warns_on_native_filter_target_with_missing_dataset(
    target: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    A native filter target whose dataset isn't found (deleted, or not readable
    by the exporting user) loses its datasetId and gets no datasetUuid. That
    must be logged, as it already is for display control targets.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [
                {"id": "FILTER-1", "targets": [target]},
            ],
            "chart_customization_config": [],
        }
    )

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[],
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
        caplog.at_level("WARNING", logger="superset.commands.dashboard.export"),
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    # The exported target is unchanged by the warning: no id, no uuid.
    exported = yaml.safe_load(content)["metadata"]["native_filter_configuration"]
    assert exported[0]["targets"] == [{"column": {"name": "col"}}]

    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "Test Dashboard" in message
    assert "native filter target" in message
    assert str(target["datasetId"]) in message


def test_file_content_does_not_warn_on_native_filter_target_without_dataset(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    Targets that never referenced a dataset (no datasetId, or an explicit null)
    and targets whose dataset is found log nothing.
    """
    from superset.commands.dashboard.export import ExportDashboardsCommand

    dataset_uuid = str(uuid.uuid4())
    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [
                {"id": "FILTER-1", "targets": [{}]},
                {"id": "FILTER-2", "targets": [{"datasetId": None}]},
                {"id": "FILTER-3", "targets": [{"datasetId": 7}]},
                {"id": "FILTER-4"},
            ],
            "chart_customization_config": [],
        }
    )
    mock_dataset = MagicMock()
    mock_dataset.id = 7
    mock_dataset.uuid = dataset_uuid

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[mock_dataset],
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
        caplog.at_level("WARNING", logger="superset.commands.dashboard.export"),
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    exported = yaml.safe_load(content)["metadata"]["native_filter_configuration"]
    assert exported[0]["targets"] == [{}]
    assert exported[1]["targets"] == [{}]
    assert exported[2]["targets"] == [{"datasetUuid": dataset_uuid}]
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_file_content_warns_on_display_control_target_with_missing_dataset(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The existing display control warning keeps its wording and its datasetId."""
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-1",
                    "type": "CHART_CUSTOMIZATION",
                    "targets": [{"datasetId": 404}],
                },
            ],
        }
    )

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[],
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
        caplog.at_level("WARNING", logger="superset.commands.dashboard.export"),
    ):
        content = ExportDashboardsCommand._file_content(mock_dashboard)

    exported = yaml.safe_load(content)["metadata"]["chart_customization_config"]
    assert exported[0]["targets"] == [{"datasetId": 404}]

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert warnings == [
        "Dashboard 'Test Dashboard': display control target references "
        "missing dataset 404; datasetUuid will not be set"
    ]


def test_export_warns_on_native_filter_target_with_missing_dataset(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The warning is logged when the export renders the dashboard file."""
    from superset.commands.dashboard.export import ExportDashboardsCommand

    mock_dashboard = _make_mock_dashboard(
        {
            "native_filter_configuration": [
                {"id": "FILTER-1", "targets": [{"datasetId": 404}]},
            ],
            "chart_customization_config": [],
        }
    )

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[],
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
        caplog.at_level("WARNING", logger="superset.commands.dashboard.export"),
    ):
        mock_dashboard.id = 1
        files = dict(ExportDashboardsCommand._export(mock_dashboard, False))
        assert list(files) == ["dashboards/Test_Dashboard_1.yaml"]
        content = files["dashboards/Test_Dashboard_1.yaml"]()

    exported = yaml.safe_load(content)["metadata"]["native_filter_configuration"]
    assert exported[0]["targets"] == [{}]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert warnings == [
        "Dashboard 'Test Dashboard': native filter target references "
        "missing dataset 404; datasetUuid will not be set"
    ]


def test_export_dashboards_run_loads_requested_dashboards_once() -> None:
    """Reuse the dashboards loaded for the files when exporting tags."""
    from superset.commands.dashboard.export import ExportDashboardsCommand

    dashboards = []
    for dashboard_id in (1, 2):
        dashboard = _make_mock_dashboard({"native_filter_configuration": []})
        dashboard.id = dashboard_id
        dashboard.dashboard_title = f"Dashboard {dashboard_id}"
        dashboards.append(dashboard)

    with (
        patch(
            "superset.commands.dashboard.export.DashboardDAO.find_by_ids",
            return_value=dashboards,
        ) as find_by_ids,
        patch(
            "superset.commands.dashboard.export.ExportDashboardsCommand._export",
            return_value=iter(()),
        ),
        patch(
            "superset.commands.dashboard.export.ExportChartsCommand"
        ) as mock_charts_cls,
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=True,
        ),
        patch("superset.commands.dashboard.export.ExportTagsCommand") as mock_tags_cls,
    ):
        mock_charts_cls.chart_ids_with_annotation_sources.return_value = []
        mock_tags_cls.return_value.run.return_value = iter(())
        list(ExportDashboardsCommand([1, 2]).run())

    find_by_ids.assert_called_once_with([1, 2])


def _slice(chart_id: int, chart_uuid: str, name: str) -> MagicMock:
    """A dashboard member chart, as ``append_charts`` reads it."""
    chart = MagicMock()
    chart.id = chart_id
    chart.uuid = uuid.UUID(chart_uuid)
    chart.slice_name = name
    return chart


def _layout_with_charts(*metas: dict[str, Any]) -> dict[str, Any]:
    """A one-row layout holding a ``CHART-<n>`` node for each of *metas*."""
    keys = [f"CHART-{index}" for index in range(len(metas))]
    return {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"children": ["GRID_ID"], "id": "ROOT_ID", "type": "ROOT"},
        "GRID_ID": {
            "children": ["ROW-1"],
            "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "type": "GRID",
        },
        "ROW-1": {
            "children": keys,
            "id": "ROW-1",
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
            "parents": ["ROOT_ID", "GRID_ID"],
            "type": "ROW",
        },
        **{
            key: {
                "children": [],
                "id": key,
                "meta": {"height": 50, "width": 4, **meta},
                "parents": ["ROOT_ID", "GRID_ID", "ROW-1"],
                "type": "CHART",
            }
            for key, meta in zip(keys, metas, strict=True)
        },
    }


def _export_layout(
    position: dict[str, Any],
    charts: list[MagicMock],
    json_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export a dashboard with this layout and these member charts."""
    from superset.commands.dashboard.export import ExportDashboardsCommand

    dashboard = _make_mock_dashboard(json_metadata or {})
    dashboard.slices = charts
    dashboard.export_to_dict.return_value["position_json"] = json.dumps(position)
    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids", return_value=[]
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        return yaml.safe_load(ExportDashboardsCommand._file_content(dashboard))


CHART_UUID_1 = "11111111-1111-4111-8111-111111111111"
CHART_UUID_2 = "22222222-2222-4222-8222-222222222222"


@pytest.mark.parametrize(
    "meta",
    [
        {"chartId": 36},
        {"chartId": 36, "uuid": None},
        {"chartId": 36, "uuid": ""},
        {"chartId": "36"},
        {"chartId": 36.0},
    ],
    ids=["missing", "null", "empty", "string-id", "float-id"],
)
def test_export_fills_missing_chart_uuid_from_chart_id(meta: dict[str, Any]) -> None:
    """A placed chart whose node has no uuid is not exported as an orphan."""
    from superset.commands.dashboard.export import stable_chart_id

    position = _layout_with_charts(meta)

    payload = _export_layout(
        position,
        [_slice(36, CHART_UUID_1, "One")],
        {"timed_refresh_immune_slices": [36]},
    )
    exported = payload["position"]

    # No ``ROW-N-<n>`` row and no second node: the layout has the same keys.
    assert set(exported) == set(position)
    assert exported["GRID_ID"] == position["GRID_ID"]
    assert exported["ROW-1"] == position["ROW-1"]
    assert exported["CHART-0"] == {
        **position["CHART-0"],
        "meta": {
            "height": 50,
            "width": 4,
            "uuid": CHART_UUID_1,
            "chartId": stable_chart_id(CHART_UUID_1),
        },
    }
    assert payload["metadata"]["timed_refresh_immune_slices"] == [
        stable_chart_id(CHART_UUID_1)
    ]


def test_export_import_maps_chart_whose_layout_uuid_is_missing() -> None:
    """The original node and the metadata referencing it get the imported ID."""
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = _export_layout(
        _layout_with_charts({"chartId": 36}, {"chartId": 37, "uuid": CHART_UUID_2}),
        [_slice(36, CHART_UUID_1, "One"), _slice(37, CHART_UUID_2, "Two")],
        {"expanded_slices": {"36": True}, "timed_refresh_immune_slices": [36, 37]},
    )

    imported = update_id_refs(config, {CHART_UUID_1: 201, CHART_UUID_2: 202}, {})

    chart_ids = {
        key: node["meta"]["chartId"]
        for key, node in imported["position"].items()
        if isinstance(node, dict) and node["type"] == "CHART"
    }
    assert chart_ids == {"CHART-0": 201, "CHART-1": 202}
    assert imported["metadata"]["expanded_slices"] == {"201": True}
    assert imported["metadata"]["timed_refresh_immune_slices"] == [201, 202]


def test_export_leaves_node_of_non_member_chart_without_uuid() -> None:
    """A chartId that is not one of the dashboard's charts gets no uuid, and a
    chart the layout does not place is still appended in a new row."""
    position = _layout_with_charts({"chartId": 999}, {"chartId": None}, {})

    exported = _export_layout(position, [_slice(36, CHART_UUID_1, "One")])["position"]

    for key in ("CHART-0", "CHART-1", "CHART-2"):
        assert exported[key] == position[key]
    assert exported["GRID_ID"]["children"] == ["ROW-1", "ROW-N-1"]
    assert exported["ROW-N-1"]["children"] == [f"CHART-{CHART_UUID_1}"]


def test_export_keeps_existing_chart_uuid() -> None:
    """A uuid already in the layout wins, even if its chartId names another chart."""
    position = _layout_with_charts(
        {"chartId": 37, "uuid": CHART_UUID_1}, {"chartId": 36, "uuid": CHART_UUID_2}
    )

    exported = _export_layout(
        position, [_slice(36, CHART_UUID_1, "One"), _slice(37, CHART_UUID_2, "Two")]
    )["position"]

    assert set(exported) == set(position)
    assert exported["CHART-0"]["meta"]["uuid"] == CHART_UUID_1
    assert exported["CHART-1"]["meta"]["uuid"] == CHART_UUID_2
