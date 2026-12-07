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
# pylint: disable=unused-argument
from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from flask import current_app
from pytest_mock import MockerFixture

from superset.commands.canvas_print.exceptions import (
    CanvasPdfBusyError,
    CanvasPdfForbiddenError,
    CanvasPdfRenderError,
    CanvasPdfSnapshotNotFoundError,
    CanvasPdfTimeoutError,
    CanvasPdfUnavailableError,
)
from superset.utils import json
from tests.unit_tests.canvas_print.fixtures import valid_payload
from tests.unit_tests.conftest import with_feature_flags

PDF_URL = "/api/v1/canvas_print/pdf"
PDF = b"%PDF-1.7 fake"
EXPORT_RUN = "superset.canvas_print.api.ExportCanvasPdfCommand.run"
SNAPSHOT_RUN = "superset.canvas_print.api.GetCanvasPrintSnapshotCommand.run"


def _post(client: Any, payload: Any) -> Any:
    return client.post(
        PDF_URL, data=json.dumps(payload), content_type="application/json"
    )


@with_feature_flags(CANVAS_PDF_EXPORT=True)
def test_export_returns_pdf(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    run = mocker.patch(EXPORT_RUN, return_value=PDF)

    resp = _post(client, valid_payload())

    assert resp.status_code == 200
    assert resp.data == PDF
    assert resp.mimetype == "application/pdf"
    assert resp.headers["Content-Disposition"] == (
        'attachment; filename="Quarterly_report.pdf"'
    )
    assert resp.headers["Cache-Control"] == "no-store"
    run.assert_called_once()


@with_feature_flags(CANVAS_PDF_EXPORT=True)
@pytest.mark.parametrize("title", [None, "", "../.."])
def test_export_filename_falls_back(
    client: Any, full_api_access: None, mocker: MockerFixture, title: Any
) -> None:
    mocker.patch(EXPORT_RUN, return_value=PDF)
    payload = valid_payload()
    payload["title"] = title

    resp = _post(client, payload)

    assert resp.headers["Content-Disposition"] == (
        'attachment; filename="canvas-report.pdf"'
    )


@with_feature_flags(CANVAS_PDF_EXPORT=True)
def test_export_rejects_invalid_body(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    run = mocker.patch(EXPORT_RUN)
    payload = valid_payload()
    payload["snapshot"]["version"] = 99

    resp = _post(client, payload)

    assert resp.status_code == 400
    assert "snapshot" in resp.get_json()["message"]
    run.assert_not_called()


@with_feature_flags(CANVAS_PDF_EXPORT=True)
def test_export_rejects_oversized_body(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    mocker.patch.dict(current_app.config, {"CANVAS_PDF_MAX_REQUEST_BYTES": 10})
    run = mocker.patch(EXPORT_RUN)

    resp = _post(client, valid_payload())

    assert resp.status_code == 413
    run.assert_not_called()


@with_feature_flags(CANVAS_PDF_EXPORT=True)
@pytest.mark.parametrize(
    "error,status",
    [
        (CanvasPdfForbiddenError(), 403),
        (CanvasPdfRenderError(), 422),
        (CanvasPdfBusyError(), 429),
        (CanvasPdfUnavailableError(), 503),
        (CanvasPdfTimeoutError(), 504),
    ],
)
def test_export_maps_command_errors(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    error: Exception,
    status: int,
) -> None:
    mocker.patch(EXPORT_RUN, side_effect=error)

    resp = _post(client, valid_payload())

    assert resp.status_code == status
    assert resp.get_json()["message"]
    assert resp.get_json()["reference_id"]


@with_feature_flags(CANVAS_PDF_EXPORT=True)
def test_export_returns_block_diagnostics_and_correlated_reference(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    """Render failures expose safe categories with a stable support reference."""
    reference = str(uuid4())
    blocks = [{"node_id": "chart-1", "reason": "render_failed"}]
    mocker.patch(EXPORT_RUN, side_effect=CanvasPdfRenderError(blocks))
    resp = client.post(
        PDF_URL, json=valid_payload(), headers={"X-Canvas-Print-Reference": reference}
    )
    assert resp.status_code == 422
    assert resp.get_json()["reference_id"] == reference
    assert resp.get_json()["blocks"] == blocks


@with_feature_flags(CANVAS_PDF_EXPORT=False)
def test_endpoints_hidden_when_flag_off(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    run = mocker.patch(EXPORT_RUN)

    assert _post(client, valid_payload()).status_code == 404
    assert client.get(f"/api/v1/canvas_print/snapshot/{uuid4()}").status_code == 404
    run.assert_not_called()


@with_feature_flags(CANVAS_PDF_EXPORT=True)
def test_snapshot_returned_to_owner(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    value: dict[str, Any] = {"snapshot": {}, "layout": {}}
    mocker.patch(SNAPSHOT_RUN, return_value=value)

    resp = client.get(f"/api/v1/canvas_print/snapshot/{uuid4()}")

    assert resp.status_code == 200
    assert resp.get_json()["result"] == value


@with_feature_flags(CANVAS_PDF_EXPORT=True)
def test_snapshot_not_found(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    mocker.patch(SNAPSHOT_RUN, side_effect=CanvasPdfSnapshotNotFoundError())

    resp = client.get(f"/api/v1/canvas_print/snapshot/{uuid4()}")

    assert resp.status_code == 404


@with_feature_flags(CANVAS_PDF_EXPORT=True)
def test_snapshot_malformed_key(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    run = mocker.patch(SNAPSHOT_RUN)

    resp = client.get("/api/v1/canvas_print/snapshot/not-a-uuid")

    assert resp.status_code == 404
    run.assert_not_called()
