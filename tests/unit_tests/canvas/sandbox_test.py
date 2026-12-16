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

from importlib.resources import files
from typing import Any
from unittest.mock import MagicMock

import pytest
from jinja2 import FileSystemLoader
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.canvas.data import PlacementData
from superset.commands.canvas.exceptions import DefinitionInvalidError
from superset.utils import json
from superset.widgets.sandbox import SANDBOX_TYPE, sandbox_warnings
from tests.unit_tests.canvas.fixtures import ops

pytestmark = pytest.mark.parametrize(
    "app",
    [
        {
            "FEATURE_FLAGS": {"CANVAS": True, "SANDBOXED_WIDGETS": True},
            "TALISMAN_ENABLED": True,
            "TALISMAN_CONFIG": {"force_https": False},
        }
    ],
    indirect=True,
)

BASE = "/api/v1/canvas/100"
PROPS = {"description": "Sales", "source": "<p>Sales</p>"}
ADD = {"op": "add", "id": "sales", "widgetType": SANDBOX_TYPE, "props": PROPS}
EDIT = {"op": "set_props", "id": "sales", "props": {**PROPS, "source": "<p>New</p>"}}


@pytest.fixture
def canvas(session: Session, mocker: MockerFixture) -> Any:
    from superset.canvas.definition.schemas import empty_definition
    from superset.models.canvas import Canvas

    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    model = Canvas(
        id=100,
        title="Sales",
        definition=json.dumps(empty_definition()),
        definition_version=1,
        revision=1,
    )
    session.add(model)
    session.commit()
    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.canvas.apply_ops.publish_realtime")
    return model


@pytest.fixture
def author(mocker: MockerFixture) -> MagicMock:
    # Vary only the sandbox grant, keeping the ordinary editor permissions.
    granted = mocker.MagicMock(return_value=True)
    mocker.patch(
        "superset.security_manager.can_access",
        side_effect=lambda permission, view: (
            (permission, view) != ("can_write", "SandboxedWidget") or granted()
        ),
    )
    return granted


def apply(canvas: Any, operation: dict[str, Any]) -> None:
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand

    ApplyCanvasOperationsCommand(canvas.id, canvas.revision, ops(operation)).run()


@pytest.fixture
def placed(canvas: Any, author: MagicMock) -> str:
    apply(canvas, ADD)
    return json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]


def test_shell_requires_read_access(
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.security_manager.is_admin", return_value=False)
    missing = client.get("/api/v1/canvas/101/sandbox")
    for ref in (canvas.id, canvas.uuid):
        denied = client.get(f"/api/v1/canvas/{ref}/sandbox")
        assert denied.status_code == missing.status_code == 404
        assert denied.json == missing.json


def test_shell_headers_with_talisman(
    app: Any,
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
) -> None:
    # The unit test app is rooted in tests.unit_tests.
    mocker.patch.object(
        app, "jinja_loader", FileSystemLoader(str(files("superset") / "templates"))
    )
    response = client.get(f"{BASE}/sandbox")
    assert response.status_code == 200
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.cache_control.no_store
    assert response.cache_control.private
    assert response.headers.getlist("Content-Security-Policy") == [
        "sandbox allow-scripts; default-src 'none'; base-uri 'none'; "
        "script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src data: blob:; font-src data:; connect-src 'none'; "
        "form-action 'none'; frame-ancestors 'self'"
    ]
    assert client.get(f"{BASE}/definition").headers["Referrer-Policy"] != "no-referrer"


def test_add_requires_author(canvas: Any, author: MagicMock) -> None:
    author.return_value = False
    with pytest.raises(DefinitionInvalidError, match="SandboxedWidget"):
        apply(canvas, ADD)


def test_reusing_or_editing_requires_author_but_renaming_does_not(
    canvas: Any,
    placed: str,
    author: MagicMock,
) -> None:
    from superset.daos.widget import WidgetDAO

    author.return_value = False
    with pytest.raises(DefinitionInvalidError, match="cannot be placed"):
        apply(canvas, {"op": "add", "widgetId": placed})
    with pytest.raises(DefinitionInvalidError, match="SandboxedWidget"):
        apply(canvas, EDIT)
    apply(canvas, {"op": "rename", "id": "sales", "name": "Renamed"})
    widget = WidgetDAO.find_by_id(placed, id_column="uuid")
    assert widget is not None
    assert widget.name == "Renamed"
    assert widget.props == PROPS


def test_initial_definition_cannot_bypass_the_placement_grant(
    canvas: Any,
    placed: str,
    author: MagicMock,
    mocker: MockerFixture,
) -> None:
    from superset.commands.canvas.create import CreateCanvasCommand
    from superset.commands.canvas.exceptions import CanvasInvalidError

    mocker.patch("superset.commands.canvas.create.populate_subjects")
    payload = {"title": "Copy", "definition": json.loads(canvas.definition)}
    CreateCanvasCommand(payload).validate()
    author.return_value = False
    with pytest.raises(CanvasInvalidError) as denied:
        CreateCanvasCommand(payload).validate()
    assert "/nodes/sales/widgetId" in denied.value.normalized_messages()["definition"]


def test_widget_put_checks_content_and_version_but_allows_metadata(
    client: Any,
    full_api_access: None,
    placed: str,
    author: MagicMock,
) -> None:
    url = f"/api/v1/widget/{placed}"
    author.return_value = False
    for body in ({"props": EDIT["props"]}, {"schema_version": 2}):
        assert client.put(url, json=body).status_code == 403
    renamed = client.put(url, json={"name": "Renamed", "viewers": []})
    assert renamed.status_code == 200
    assert renamed.json["result"]["props"] == PROPS
    author.return_value = True
    assert client.put(url, json={"props": EDIT["props"]}).status_code == 200


@pytest.fixture
def draft_cache(mocker: MockerFixture) -> None:
    """Keep each editor's draft in an isolated cache."""
    from cachelib import SimpleCache

    cache = mocker.patch("superset.commands.canvas.draft.cache_manager")
    cache.explore_form_data_cache = SimpleCache()
    mocker.patch("superset.commands.canvas.draft.get_user_id", return_value=5)


@pytest.mark.usefixtures("draft_cache")
def test_draft_rename_does_not_grant_placement(
    canvas: Any, placed: str, author: MagicMock
) -> None:
    """Renaming stages the widget in the draft without granting reuse."""
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
    )

    author.return_value = False
    draft = CreateCanvasDraftCommand(canvas.id).run()
    rename = {"op": "rename", "id": "sales", "name": "Renamed"}
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token, draft.revision, ops(rename)
    ).run()
    assert draft.widgets[placed].name == "Renamed"

    add = {"op": "add", "id": "copy", "widgetId": placed}
    with pytest.raises(DefinitionInvalidError, match="SandboxedWidget"):
        ApplyCanvasDraftOperationsCommand(draft.token, draft.revision, ops(add)).run()


@pytest.mark.usefixtures("draft_cache")
@pytest.mark.parametrize(
    "change", [EDIT, {**ADD, "id": "new"}, {"op": "add", "id": "copy"}]
)
def test_draft_commit_rechecks_revoked_grant(
    canvas: Any,
    placed: str,
    author: MagicMock,
    change: dict[str, Any],
) -> None:
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
    )

    draft = CreateCanvasDraftCommand(canvas.id).run()
    if change["op"] == "add" and "widgetType" not in change:
        change = {**change, "widgetId": placed}
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token, draft.revision, ops(change)
    ).run()
    author.return_value = False
    with pytest.raises(DefinitionInvalidError) as denied:
        CommitCanvasDraftCommand(draft.token, draft.revision).run()
    if "widgetId" in change:
        assert denied.value.issues[0].path == "/ops/0/widgetId"
    else:
        assert "SandboxedWidget" in denied.value.issues[0].message
    assert canvas.revision == 2


@pytest.mark.parametrize("name", ["", "1sales", "sales.net", "a" * 65])
def test_invalid_binding_name(name: str) -> None:
    from pydantic import ValidationError

    from superset.canvas.data import PlacementDataRequest
    from superset.widgets.controls import SandboxedHtmlControls

    with pytest.raises(ValidationError):
        PlacementDataRequest(binding=name, widget_id="sales")
    with pytest.raises(ValidationError):
        SandboxedHtmlControls(
            **PROPS, bindings={name: {"datasetId": 1, "metrics": ["count"]}}
        )


def test_binding_warnings_recognize_widget_alias() -> None:
    """Check the guide's alias and ignore unrelated data calls."""
    source = """
        const widget = window.supersetWidget;
        widget.data('sales');
        widget.data("orders");
        window.supersetWidget.data("items");
        const other = window.supersetWidget.context();
        other.data('unrelated');
    """
    assert sandbox_warnings({"source": source, "bindings": {"orders": {}}}) == [
        "Unknown binding: items",
        "Unknown binding: sales",
    ]


def test_named_binding_rejects_unknown_nested_fields() -> None:
    from pydantic import ValidationError

    from superset.widgets.controls import SandboxedHtmlControls

    binding = {
        "datasetId": 13,
        "metrics": ["count"],
        "orderBy": [{"field": "count", "unknown": True}],
    }
    with pytest.raises(ValidationError) as error:
        SandboxedHtmlControls(**PROPS, bindings={"sales": binding})
    assert error.value.errors()[0]["loc"] == (
        "bindings",
        "sales",
        "orderBy",
        0,
        "unknown",
    )


def test_named_data_uses_only_the_placed_widgets_stored_binding(
    client: Any,
    full_api_access: None,
    canvas: Any,
    placed: str,
    mocker: MockerFixture,
) -> None:
    binding = {"datasetId": 13, "metrics": ["count"]}
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    apply(canvas, {**EDIT, "props": {**PROPS, "bindings": {"sales": binding}}})
    run = mocker.patch(
        "superset.commands.canvas.placement_data.run_binding",
        return_value=PlacementData([{"count": 1}], "SELECT COUNT(*) FROM sales", "sql"),
    )
    url = f"{BASE}/placement/sales/data"
    request = {"binding": "sales", "widget_id": placed}
    for invalid, expected in (
        ({"binding": "unknown"}, 422),
        ({"widget_id": "other"}, 422),
        ({"binding": "sales.sql"}, 400),
        ({"datasetId": 123}, 400),
    ):
        assert client.post(url, json={**request, **invalid}).status_code == expected
    run.assert_not_called()
    response = client.post(url, json=request)
    assert response.status_code == 200
    dataset = response.json["result"]["datasets"][0]
    assert dataset["inline_data"] == [{"count": 1}]
    assert "query" not in dataset
    assert "language" not in dataset
    run.assert_called_once_with(binding, [])

    # A previously published page must stop serving data when disabled.
    mocker.patch(
        "superset.commands.canvas.placement_data.sandbox_enabled", return_value=False
    )
    assert client.post(url, json=request).status_code == 422
    run.assert_called_once()
