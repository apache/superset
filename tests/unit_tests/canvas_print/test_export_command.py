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

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from superset.commands.canvas_print import export_pdf
from superset.commands.canvas_print.exceptions import (
    CanvasPdfForbiddenError,
    CanvasPdfRenderError,
)
from superset.commands.canvas_print.export_pdf import ExportCanvasPdfCommand
from tests.unit_tests.canvas_print.fixtures import valid_payload

KEY = uuid4()
PDF = b"%PDF-1.7 fake"


@pytest.fixture
def mocks(mocker: MockerFixture) -> dict[str, MagicMock]:
    mocker.patch.object(
        export_pdf.security_manager, "is_guest_user", return_value=False
    )
    mocker.patch.object(export_pdf, "get_user_id", return_value=1)
    mocker.patch.object(export_pdf, "g")
    create = mocker.patch.object(export_pdf, "CreateCanvasPrintSnapshotCommand")
    create.return_value.run.return_value = KEY
    delete = mocker.patch.object(export_pdf, "DeleteCanvasPrintSnapshotCommand")
    url = mocker.patch.object(
        export_pdf, "get_url_path", return_value="http://superset/print/"
    )
    render = mocker.patch.object(export_pdf, "render_canvas_pdf", return_value=PDF)
    return {"create": create, "delete": delete, "url": url, "render": render}


def test_export_renders_and_deletes_snapshot(mocks: dict[str, MagicMock]) -> None:
    payload = valid_payload()

    assert ExportCanvasPdfCommand(payload).run() == PDF

    mocks["create"].assert_called_once_with(payload)
    mocks["url"].assert_called_once_with(
        "DashboardBuilderV2View.print_view", key=str(KEY)
    )
    assert mocks["render"].call_args.args[2] == payload["layout"]["area"]
    mocks["delete"].assert_called_once_with(KEY)
    mocks["delete"].return_value.run.assert_called_once()


def test_snapshot_deleted_when_render_fails(mocks: dict[str, MagicMock]) -> None:
    mocks["render"].side_effect = CanvasPdfRenderError()

    with pytest.raises(CanvasPdfRenderError):
        ExportCanvasPdfCommand(valid_payload()).run()

    mocks["delete"].return_value.run.assert_called_once()


def test_guest_user_is_rejected(
    mocks: dict[str, MagicMock], mocker: MockerFixture
) -> None:
    mocker.patch.object(export_pdf.security_manager, "is_guest_user", return_value=True)

    with pytest.raises(CanvasPdfForbiddenError):
        ExportCanvasPdfCommand(valid_payload()).run()

    mocks["create"].assert_not_called()


def test_delete_failure_does_not_mask_result(mocks: dict[str, MagicMock]) -> None:
    mocks["delete"].return_value.run.side_effect = RuntimeError("db down")

    assert ExportCanvasPdfCommand(valid_payload()).run() == PDF
