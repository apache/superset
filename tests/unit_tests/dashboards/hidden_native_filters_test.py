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
A native filter's ``hidden`` flag survives every path that carries dashboard
metadata: save validation, copy, export/import, scope derivation and the
version diff. The flag is stored verbatim on the filter entry, so each test
only needs to show that nothing rebuilds or prunes the entry.
"""

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import yaml

from superset.commands.dashboard.export import ExportDashboardsCommand
from superset.commands.dashboard.importers.v1.utils import update_id_refs
from superset.daos.dashboard import DashboardDAO
from superset.dashboards.filter_scope import derive_json_metadata
from superset.dashboards.schemas import (
    DashboardCopySchema,
    DashboardPostSchema,
    DashboardPutSchema,
)
from superset.models.dashboard import Dashboard
from superset.utils import json
from superset.versioning.diff import diff_dashboard

HIDDEN_FILTER: dict[str, Any] = {
    "id": "NATIVE_FILTER-hidden",
    "type": "NATIVE_FILTER",
    "filterType": "filter_select",
    "name": "Region",
    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
    "targets": [{"datasetId": 99, "column": {"name": "region"}}],
    "controlValues": {},
    "defaultDataMask": {
        "filterState": {"value": ["EMEA"]},
        "extraFormData": {"filters": [{"col": "region", "op": "IN", "val": ["EMEA"]}]},
    },
    "hidden": True,
}


def _metadata(*filters: dict[str, Any]) -> str:
    return json.dumps({"native_filter_configuration": list(filters)})


def test_save_schemas_accept_and_keep_hidden() -> None:
    metadata = _metadata(HIDDEN_FILTER)

    for schema in (DashboardPostSchema(), DashboardPutSchema()):
        loaded = schema.load({"json_metadata": metadata})
        stored = json.loads(loaded["json_metadata"])
        assert stored["native_filter_configuration"][0]["hidden"] is True

    copied = DashboardCopySchema().load(
        {"dashboard_title": "Copy", "json_metadata": metadata}
    )
    assert json.loads(copied["json_metadata"])["native_filter_configuration"][0][
        "hidden"
    ]


def test_update_native_filters_config_round_trips_hidden() -> None:
    dashboard = Dashboard(json_metadata=_metadata())

    with patch("superset.daos.dashboard._raise_for_unreadable_new_filter_targets"):
        DashboardDAO.update_native_filters_config(
            dashboard, {"modified": [HIDDEN_FILTER]}
        )

    stored = json.loads(dashboard.json_metadata)["native_filter_configuration"]
    assert stored[0]["hidden"] is True


def test_scope_derivation_keeps_hidden() -> None:
    dashboard = SimpleNamespace(
        position={"ROOT_ID": {"children": []}}, slices=[SimpleNamespace(id=1)]
    )

    derived = json.loads(derive_json_metadata(dashboard, _metadata(HIDDEN_FILTER)))  # type: ignore[arg-type]

    assert derived["native_filter_configuration"][0]["hidden"] is True


def test_v1_export_then_import_keeps_hidden() -> None:
    dataset = MagicMock()
    dataset.id = 99
    dataset.uuid = str(uuid.uuid4())
    dashboard = MagicMock()
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.theme = None
    dashboard.slices = []
    dashboard.tags = []
    dashboard.export_to_dict.return_value = {
        "position_json": json.dumps(
            {
                "ROOT_ID": {"children": [], "id": "ROOT_ID", "type": "ROOT"},
                "HEADER_ID": {
                    "id": "HEADER_ID",
                    "meta": {"text": "Test Dashboard"},
                    "type": "HEADER",
                },
            }
        ),
        "json_metadata": _metadata(HIDDEN_FILTER),
    }

    with (
        patch(
            "superset.commands.dashboard.export.DatasetDAO.find_by_ids",
            return_value=[dataset],
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager"
            ".is_feature_enabled",
            return_value=False,
        ),
    ):
        content = ExportDashboardsCommand._file_content(dashboard)

    exported = yaml.safe_load(content)
    assert exported["metadata"]["native_filter_configuration"][0]["hidden"] is True

    imported = update_id_refs(
        exported, {}, {dataset.uuid: {"datasource_id": 7, "datasource_type": "table"}}
    )
    filter_config = imported["metadata"]["native_filter_configuration"][0]
    assert filter_config["hidden"] is True
    assert filter_config["targets"][0]["datasetId"] == 7


def test_version_diff_records_a_hidden_toggle() -> None:
    visible = {k: v for k, v in HIDDEN_FILTER.items() if k != "hidden"}

    records = diff_dashboard(
        {"json_metadata": _metadata(visible)},
        {"json_metadata": _metadata(HIDDEN_FILTER)},
        fields=[],
    )

    assert len(records) == 1
    assert records[0].path == ["json_metadata", "native_filter_configuration"]
    assert records[0].from_value == [visible]
    assert records[0].to_value[0]["hidden"] is True
