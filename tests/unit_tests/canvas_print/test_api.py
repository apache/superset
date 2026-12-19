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
"""API contracts for queued PDF generation and result retrieval."""

from typing import Any
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from tests.unit_tests.conftest import with_feature_flags

pytestmark = pytest.mark.parametrize(
    "app",
    [
        {
            "FEATURE_FLAGS": {"CANVAS": True, "CANVAS_PDF_EXPORT": True},
            "DATA_CACHE_CONFIG": {"CACHE_TYPE": "SupersetMetastoreCache"},
        }
    ],
    indirect=True,
)


@with_feature_flags(CANVAS=True, CANVAS_PDF_EXPORT=True, GRANULAR_EXPORT_CONTROLS=True)
@pytest.mark.parametrize("allowed", [False, True])
def test_submit_respects_image_permission_before_queueing(
    client: Any, full_api_access: None, mocker: MockerFixture, allowed: bool
) -> None:
    access = mocker.patch(
        "superset.canvas_print.api.security_manager.can_access", return_value=allowed
    )
    job_key = uuid4()
    create = mocker.patch(
        "superset.canvas_print.api.create_job",
        return_value=(job_key, {"ownerId": 3, "snapshotId": str(job_key)}),
    )
    submit = mocker.patch("superset.canvas_print.api.generate_canvas_pdf.apply_async")
    response = client.post(
        "/api/v1/canvas_print/pdf",
        json={
            "canvasId": 1,
            "revision": 2,
            "settings": {
                "paper": "A4",
                "orientation": "portrait",
                "marginsMm": {"top": 10, "right": 10, "bottom": 10, "left": 10},
            },
        },
    )
    access.assert_any_call("can_export_image", "Superset")
    if not allowed:
        assert response.status_code == 403
        create.assert_not_called()
        submit.assert_not_called()
        return
    assert response.status_code == 202
    assert response.json["job_id"] == str(job_key)
    assert submit.call_args.kwargs["args"] == [str(job_key), 3]
    assert (
        submit.call_args.kwargs["soft_time_limit"]
        < submit.call_args.kwargs["time_limit"]
    )


def test_result_streams_the_cached_pdf_without_regeneration(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    key = uuid4()
    mocker.patch(
        "superset.canvas_print.api.get_job",
        return_value={"status": "ready", "title": "Sales"},
    )
    mocker.patch(
        "superset.canvas_print.api.cache_manager.data_cache.get",
        return_value=b"%PDF-1.7",
    )
    response = client.get(f"/api/v1/canvas_print/jobs/{key}/result")
    assert response.status_code == 200
    assert response.mimetype == "application/pdf"
    assert response.headers["Content-Disposition"] == 'inline; filename="Sales.pdf"'
    assert response.data == b"%PDF-1.7"
    assert response.headers["Cache-Control"] == "no-store"


@with_feature_flags(CANVAS=True, CANVAS_PDF_EXPORT=True, GRANULAR_EXPORT_CONTROLS=True)
def test_revoked_image_permission_blocks_cached_result(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.canvas_print.api.security_manager.can_access", return_value=False
    )
    read = mocker.patch("superset.canvas_print.api.cache_manager.data_cache.get")
    assert client.get(f"/api/v1/canvas_print/jobs/{uuid4()}/result").status_code == 403
    read.assert_not_called()
