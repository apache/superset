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
"""Ensure a print job uses frozen published props and server-resolved scopes."""

from unittest.mock import patch
from uuid import uuid4

import pytest

from superset.canvas_print.jobs import filters_for_node, get_job, normalize_snapshot
from superset.commands.canvas_print.exceptions import CanvasPdfSnapshotNotFoundError


def test_snapshot_uses_stored_props_and_resolved_filter_targets() -> None:
    rendered = {
        "definition": {
            "root": {
                "layout": {"columns": 24},
                "children": ["filter", "chart", "other"],
            },
            "nodes": {
                "filter": {"props": {"column": "region"}},
                "chart": {"widgetId": "shared"},
                "other": {"props": {}},
            },
            "settings": {"colors": {"labelColors": {}}},
        },
        "widgets": {"shared": {"props": {"dataBinding": {"datasetId": 8}}}},
        "widgetTypes": {
            "filter": "filter.select",
            "chart": "echarts",
            "other": "echarts",
        },
        "placements": {},
        "gridColumns": {},
        "filterScopes": {"filter": ["chart"]},
    }
    snapshot = normalize_snapshot(
        rendered,
        {
            "filter": {
                "filter": {"datasetId": 8, "column": "region", "values": ["East"]}
            }
        },
    )
    assert snapshot["nodes"]["chart"]["props"]["dataBinding"] == {"datasetId": 8}
    assert filters_for_node(snapshot, "chart")[0].values == ["East"]
    assert filters_for_node(snapshot, "other") == []


def test_job_is_inaccessible_to_non_owner() -> None:
    with (
        patch(
            "superset.canvas_print.jobs.KeyValueDAO.get_value",
            return_value={"ownerId": 8, "canvasId": 2},
        ),
        patch("superset.canvas_print.jobs.get_user_id", return_value=9),
        pytest.raises(CanvasPdfSnapshotNotFoundError),
    ):
        get_job(uuid4())


@pytest.mark.parametrize("existing_context", [False, True])
def test_worker_uses_flask_context_for_job(existing_context: bool) -> None:
    """Spawned workers need a context and eager tasks must retain their session."""
    from types import SimpleNamespace

    from flask import current_app, Flask

    from superset.tasks.canvas_print import generate_canvas_pdf

    worker_app = Flask("worker")
    key = uuid4()
    observed: list[str] = []
    with (
        Flask("caller").app_context(),
        patch.dict(
            "sys.modules",
            {"superset.tasks.celery_app": SimpleNamespace(flask_app=worker_app)},
        ),
        patch(
            "superset.tasks.canvas_print.has_app_context", return_value=existing_context
        ),
        patch(
            "superset.tasks.canvas_print._generate_canvas_pdf",
            side_effect=lambda *_: observed.append(current_app.name),
        ) as run,
    ):
        generate_canvas_pdf.run(str(key), 42)
        run.assert_called_once_with(key, 42)
        assert observed == ["caller" if existing_context else "worker"]
