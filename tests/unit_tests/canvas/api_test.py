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

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm.session import Session

from superset.exceptions import SupersetSecurityException
from superset.utils import json
from tests.unit_tests.canvas.fixtures import FakeResolver, unavailable

# The canvas API only exists while its feature flag is on.
pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)

BASE = "/api/v1/canvas"
URL = f"{BASE}/100/definition"


@pytest.fixture
def canvas(
    session: Session, mocker: MockerFixture, widget_types: FakeResolver
) -> Iterator[Any]:
    from superset.canvas.definition.schemas import empty_definition
    from superset.models.canvas import Canvas

    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    canvas = Canvas(
        id=100,
        title="Exec overview",
        definition=json.dumps(empty_definition()),
        definition_version=1,
        revision=1,
    )
    session.add(canvas)
    session.commit()

    # Admins see every canvas; access rules have their own test below.
    mocker.patch("superset.canvas.filters.security_manager.is_admin", return_value=True)
    mocker.patch("superset.security_manager.raise_for_editorship")
    yield canvas
    session.rollback()


@pytest.fixture
def published(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("superset.commands.canvas.apply_ops.publish_realtime")


def apply_ops(
    base_revision: int, *ops: dict[str, Any], canvas_ref: int | str = 100
) -> Any:
    """Apply ``ops`` to the canvas, as a draft commit or ``create_canvas`` does."""
    from superset.canvas.definition.schemas import ApplyOperationsRequest
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand

    request = ApplyOperationsRequest.model_validate(
        {"base_revision": base_revision, "ops": list(ops)}
    )
    return ApplyCanvasOperationsCommand(
        canvas_ref, request.base_revision, request.ops
    ).run()


def add(widget: str, **extra: Any) -> dict[str, Any]:
    return {"op": "add", "widgetId": widget, **extra}


def test_create_and_read_a_canvas(
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.commands.canvas.create.populate_subjects")

    response = client.post(BASE + "/", json={"title": "Ops breakdown"})

    assert response.status_code == 201
    new_id = response.json["id"]
    definition = client.get(f"{BASE}/{new_id}/definition").json["result"]
    assert definition["revision"] == 1
    assert definition["definition"]["nodes"] == {}


def test_create_fires_the_post_create_asset_hook(
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
) -> None:
    """
    A canvas create fires ``AFTER_ASSET_CREATE`` the way a chart or dashboard
    create does, so a deployment that registers new assets externally (folder
    permissions, say) is not silently skipped by canvases.
    """
    mocker.patch("superset.commands.canvas.create.populate_subjects")
    after_create = MagicMock()
    mocker.patch.dict(
        "superset.commands.canvas.create.current_app.config",
        {"AFTER_ASSET_CREATE": after_create},
    )

    response = client.post(BASE + "/", json={"title": "Ops breakdown"})

    assert response.status_code == 201
    after_create.assert_called_once()
    created, asset_type = after_create.call_args.args
    assert asset_type == "canvas"
    assert created.title == "Ops breakdown"


def test_create_without_the_hook_configured_still_succeeds(
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.commands.canvas.create.populate_subjects")

    assert client.post(BASE + "/", json={"title": "No hook"}).status_code == 201


def test_metadata_and_slug(
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
    session: Session,
) -> None:
    from superset.models.canvas import Canvas

    mocker.patch("superset.commands.canvas.create.populate_subjects")
    metadata = {
        "slug": "sales-overview",
        "css": ".x { color: red; }",
        "certified_by": "Data team",
        "certification_details": "Reviewed weekly",
        "external_url": "https://example.com/canvas.yaml",
        "is_managed_externally": True,
    }

    response = client.post(BASE + "/", json={"title": "Sales", **metadata})

    assert response.status_code == 201
    created = session.get(Canvas, response.json["id"])
    assert {key: getattr(created, key) for key in metadata} == metadata
    assert created.url == "/canvas/sales-overview/"

    taken = client.put(f"{BASE}/100", json={"slug": "sales-overview"})
    assert taken.status_code == 422
    assert taken.json["message"] == {"slug": ["Must be unique"]}
    for slug in ("123", "list", "has space"):
        assert client.put(f"{BASE}/100", json={"slug": slug}).status_code == 400
    flagged = client.put(f"{BASE}/100", json={"is_managed_externally": True})
    assert flagged.status_code == 200
    assert session.get(Canvas, 100).is_managed_externally is not True
    missing_theme = client.put(f"{BASE}/100", json={"theme_id": 999})
    assert missing_theme.json["message"] == {"theme_id": ["Theme does not exist"]}


def test_create_validates_the_body(
    client: Any, full_api_access: None, canvas: Any
) -> None:
    assert client.post(BASE + "/", json={}).status_code == 400


def test_update_and_delete(client: Any, full_api_access: None, canvas: Any) -> None:
    response = client.put(f"{BASE}/100", json={"title": "Renamed"})

    assert response.status_code == 200
    assert canvas.title == "Renamed"
    assert client.delete(f"{BASE}/100").status_code == 200
    assert client.get(URL).status_code == 404


def test_update_publishes_the_change(
    client: Any, full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    """
    A property change nudges open viewers, like a definition change does.

    The title is not in the definition and has no operation log, so without the
    nudge an open canvas keeps showing the old one until it is reloaded.
    """
    response = client.put(f"{BASE}/100", json={"title": "Renamed"})

    assert response.status_code == 200
    assert canvas.title == "Renamed"
    published.assert_called_once_with(
        topic="entity.changed",
        scope="authenticated_global",
        payload={"entity_type": "canvas", "id": 100},
    )


@pytest.mark.parametrize(
    "target, error, status",
    [
        (
            "superset.security_manager.raise_for_editorship",
            SupersetSecurityException(MagicMock()),
            403,
        ),
        (
            "superset.commands.canvas.update.CanvasDAO.update",
            SQLAlchemyError("write failed"),
            422,
        ),
    ],
    ids=["refused-by-the-command", "rolled-back"],
)
def test_update_refused_publishes_nothing(
    client: Any,
    full_api_access: None,
    canvas: Any,
    published: MagicMock,
    mocker: MockerFixture,
    target: str,
    error: Exception,
    status: int,
) -> None:
    """
    A change that never happened is never announced: neither one the command
    refuses nor one whose transaction rolls back.
    """
    mocker.patch(target, side_effect=error)

    response = client.put(f"{BASE}/100", json={"title": "Renamed"})

    assert response.status_code == status
    published.assert_not_called()


def test_get_definition(client: Any, full_api_access: None, canvas: Any) -> None:
    response = client.get(URL)

    assert response.status_code == 200
    assert response.json["result"]["revision"] == 1
    assert response.json["result"]["definition"]["nodes"] == {}
    assert response.json["result"]["filterScopes"] == {}
    assert response.json["result"]["crossFilterScopes"] == {}
    assert response.json["result"]["customizationScopes"] == {}
    assert response.json["result"]["placements"] == {}
    assert response.json["result"]["widgetTypes"] == {}
    assert response.json["result"]["gridColumns"] == {}
    assert response.json["result"]["layoutConstraints"] == {}
    assert response.json["result"]["canEdit"] is True
    assert response.json["result"]["openDraft"] is False


def test_definition_reports_a_view_only_user_cannot_edit(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    """
    ``canEdit`` answers the same question the write path enforces, so a user
    who may only read is told not to offer drag and resize.
    """
    mocker.patch(
        "superset.canvas.api.security_manager.raise_for_editorship",
        side_effect=SupersetSecurityException(MagicMock()),
    )

    response = client.get(URL)

    assert response.status_code == 200
    assert response.json["result"]["canEdit"] is False


def test_definition_reports_no_edit_without_route_write_permission(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    """
    The write route needs ``can_write`` on Canvas as well as editorship, so an
    object editor whose role lacks the route permission is told not to offer
    editing -- otherwise its saves would 403.
    """
    # Denies only `can_write`, so this still fails if production is changed to
    # check a different permission on Canvas.
    mocker.patch(
        "superset.canvas.api.security_manager.can_access",
        side_effect=lambda permission, view: (
            not (permission == "can_write" and view == "Canvas")
        ),
    )

    response = client.get(URL)

    assert response.status_code == 200
    assert response.json["result"]["canEdit"] is False


def test_apply_operations_bumps_revision_logs_and_publishes(
    client: Any, full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    result = apply_ops(1, add("filter"), add("chart-1"))

    assert result.revision == 2
    filter_id, chart_id = (op["id"] for op in result.ops)
    assert result.scopes["filterScopes"] == {filter_id: [chart_id]}
    assert json.loads(canvas.definition)["root"]["children"] == [filter_id, chart_id]
    assert canvas.revision == 2
    published.assert_called_once_with(
        topic="entity.changed",
        scope="authenticated_global",
        payload={"entity_type": "canvas", "id": 100},
    )

    changes = client.get(f"{URL}/changes?since=1").json["result"]
    assert changes["revision"] == 2
    assert [op["id"] for op in changes["changes"][0]["ops"]] == [filter_id, chart_id]


def test_definition_is_not_written_directly(
    client: Any, full_api_access: None, canvas: Any
) -> None:
    """Changes go through a draft, so every write to a canvas is a save."""
    response = client.patch(URL, json={"base_revision": 1, "ops": [add("chart-1")]})

    assert response.status_code == 405
    assert canvas.revision == 1


def test_non_overlapping_stale_write_is_merged(
    full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    first, second = (
        op["id"] for op in apply_ops(1, add("chart-1"), add("chart-2")).ops
    )
    apply_ops(2, {"op": "place", "id": first, "layout": {"colSpan": 8}})

    # A second writer still at revision 2 resizes the other node.
    apply_ops(2, {"op": "place", "id": second, "layout": {"colSpan": 16}})

    nodes = json.loads(canvas.definition)["nodes"]
    assert nodes[first]["layout"] == {"colSpan": 8}
    assert nodes[second]["layout"] == {"colSpan": 16}


def test_overlapping_stale_write_is_rejected(
    full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    from superset.commands.canvas.exceptions import DefinitionConflictError

    node_id = apply_ops(1, add("chart-1")).ops[0]["id"]
    apply_ops(2, {"op": "remove", "id": node_id})

    with pytest.raises(DefinitionConflictError) as excinfo:
        apply_ops(2, {"op": "place", "id": node_id, "layout": {"colSpan": 8}})

    assert excinfo.value.to_payload() == {
        "message": "Placements you edited were changed since your revision.",
        "revision": 3,
        "conflicts": [node_id],
        "stale": False,
        "error_type": "CanvasRevisionConflict",
        "currentCanvasRevision": 3,
    }


def test_write_from_the_future_is_stale(
    full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    from superset.commands.canvas.exceptions import DefinitionConflictError

    with pytest.raises(DefinitionConflictError) as excinfo:
        apply_ops(7, add("chart-1"))

    assert excinfo.value.stale is True


def test_caller_ids_let_one_request_build_a_nested_layout(
    full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    from superset.commands.canvas.exceptions import DefinitionInvalidError

    group_id = "6f1c2b7e-2d4a-4c1e-9a53-0f3b8d2e7a10"

    result = apply_ops(
        1,
        add("group", id=group_id),
        add("chart-1", parent=group_id),
        add("chart-2", parent=group_id),
    )

    assert result.revision == 2
    assert result.ops[0]["id"] == group_id
    nodes = json.loads(canvas.definition)["nodes"]
    assert len(nodes[group_id]["children"]) == 2

    with pytest.raises(DefinitionInvalidError):
        apply_ops(2, add("group", id=group_id))
    assert canvas.revision == 2


def test_invalid_operation_reports_its_index(
    full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    from superset.commands.canvas.exceptions import DefinitionInvalidError

    with pytest.raises(DefinitionInvalidError) as excinfo:
        apply_ops(1, add("chart-1"), {"op": "remove", "id": "ghost"})

    payload = excinfo.value.to_payload()
    assert payload["operation"] == 1
    assert payload["errors"] == [{"path": "/ops/1", "message": "unknown node 'ghost'"}]
    assert canvas.revision == 1
    published.assert_not_called()


def test_invalid_result_reports_paths(
    full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    from superset.commands.canvas.exceptions import DefinitionInvalidError

    with pytest.raises(DefinitionInvalidError) as excinfo:
        apply_ops(1, add("tab"))

    assert excinfo.value.to_payload()["errors"][0]["message"] == (
        "a tab widget cannot be placed in root"
    )


def test_widgets_the_author_cannot_place_are_rejected(
    full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    from superset.commands.canvas.exceptions import DefinitionInvalidError

    with pytest.raises(DefinitionInvalidError) as excinfo:
        apply_ops(1, add("chart-1"), add("chart-secret"))

    assert excinfo.value.to_payload()["errors"] == [
        {
            "path": "/ops/1/widgetId",
            "message": "unknown widget, or no access to it",
        }
    ]


def test_a_widget_type_unavailable_to_the_author_cannot_be_added(
    full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    from superset.commands.canvas.exceptions import DefinitionInvalidError

    with unavailable("chart"):
        with pytest.raises(DefinitionInvalidError) as by_type:
            apply_ops(1, {"op": "add", "widgetType": "chart", "props": {}})
        with pytest.raises(DefinitionInvalidError) as by_id:
            apply_ops(1, add("chart-1"), add("chart-secret"), add("xchart-1"))

    # As a type the host doesn't know.
    assert by_type.value.to_payload()["errors"] == [
        {"path": "/ops/0", "message": "unknown widget 'chart'"}
    ]
    # A widget the author can't place is reported once, as before.
    assert by_id.value.to_payload()["errors"] == [
        {"path": "/ops/1/widgetId", "message": "unknown widget, or no access to it"},
        {
            "path": "/ops/0/widgetId",
            "message": "this widget's type is unavailable here",
        },
    ]
    assert canvas.revision == 1
    published.assert_not_called()


def test_malformed_body(client: Any, full_api_access: None, canvas: Any) -> None:
    response = client.patch(f"{BASE}/draft", json={"ops": [{"op": "explode"}]})

    assert response.status_code == 400
    paths = {error["path"] for error in response.json["message"]}
    assert "/revision" in paths


def test_malformed_op_paths_point_into_the_body(
    client: Any, full_api_access: None, canvas: Any
) -> None:
    response = client.patch(
        f"{BASE}/draft", json={"revision": 0, "ops": [add("chart-1", layout=[])]}
    )

    assert response.status_code == 400
    assert response.json["message"][0]["path"] == "/ops/0/layout"


def test_non_editors_cannot_write(
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
    published: MagicMock,
) -> None:
    from superset.commands.canvas.exceptions import CanvasForbiddenError

    mocker.patch(
        "superset.security_manager.raise_for_editorship",
        side_effect=SupersetSecurityException(MagicMock()),
    )

    with pytest.raises(CanvasForbiddenError):
        apply_ops(1, add("chart-1"))
    assert client.put(f"{BASE}/100", json={"title": "x"}).status_code == 403
    assert client.delete(f"{BASE}/100").status_code == 403
    assert canvas.revision == 1


def test_users_without_access_see_nothing(
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
    published: MagicMock,
) -> None:
    from superset.commands.canvas.exceptions import CanvasNotFoundError

    apply_ops(1, add("chart-1"))
    # Not an admin, and not an editor or viewer of this canvas.
    mocker.patch(
        "superset.canvas.filters.security_manager.is_admin", return_value=False
    )

    assert client.get(URL).status_code == 404
    assert client.get(f"{URL}/changes?since=1").status_code == 404
    with pytest.raises(CanvasNotFoundError):
        apply_ops(2, add("chart-2"))


def test_changes_since_a_pruned_revision_are_stale(
    client: Any,
    full_api_access: None,
    canvas: Any,
    mocker: MockerFixture,
    published: MagicMock,
) -> None:
    mocker.patch("superset.commands.canvas.apply_ops.OP_LOG_RETAINED_REVISIONS", 1)
    apply_ops(1, add("chart-1"))
    apply_ops(2, add("chart-2"))

    assert client.get(f"{URL}/changes?since=1").status_code == 409
    assert client.get(f"{URL}/changes?since=2").status_code == 200
    assert client.get(f"{URL}/changes?since=3").json["result"]["changes"] == []


def test_definition_from_a_newer_superset_is_refused(
    client: Any, full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    from superset.canvas.definition.versions import DefinitionVersionError

    canvas.definition = json.dumps({**json.loads(canvas.definition), "version": 99})

    response = client.get(URL)
    assert response.status_code == 422
    assert "Upgrade Superset" in response.json["message"]
    with pytest.raises(DefinitionVersionError):
        apply_ops(1, add("chart-1"))
    assert canvas.revision == 1


def test_definition_routes_take_the_canvas_uuid(
    client: Any, full_api_access: None, canvas: Any, published: MagicMock
) -> None:
    url = f"{BASE}/{canvas.uuid}/definition"

    assert client.get(url).status_code == 200
    assert apply_ops(1, add("chart-1"), canvas_ref=str(canvas.uuid)).revision == 2
    assert client.get(f"{url}/changes?since=1").json["result"]["revision"] == 2


def test_schema_is_published(
    client: Any, full_api_access: None, widget_types: FakeResolver
) -> None:
    result = client.get(f"{BASE}/schema").json["result"]

    assert result["version"] == 1
    assert "interactions" in result["definition"]["properties"]
    assert result["operation"]["discriminator"]["propertyName"] == "op"
    assert "colSpan" in result["gridPlacement"]["properties"]
    by_id = {widget["id"]: widget for widget in result["widgets"]}
    assert by_id["tabs"]["acceptedChildren"] == ["tab"]
    assert by_id["filterbar"]["boundsFilterScope"] is False
    assert by_id["chart"]["filterable"] is True
    assert by_id["chart"]["createdElsewhere"] is False
    assert by_id["chart"]["schemaVersion"] == 1


def test_schema_leaves_out_a_widget_type_unavailable_to_the_caller(
    client: Any, full_api_access: None, widget_types: FakeResolver
) -> None:
    def listed() -> set[str]:
        widgets = client.get(f"{BASE}/schema").json["result"]["widgets"]
        return {widget["id"] for widget in widgets}

    every_type = listed()
    with unavailable("chart"):
        available = listed()

    assert every_type - available == {"chart"}


def test_every_exposed_route_is_served(
    client: Any, full_api_access: None, widget_types: FakeResolver
) -> None:
    """
    An `@expose`d method that Flask-AppBuilder was never told to register is
    simply not routed, and the endpoint answers 404 with nothing to say why.
    One left out of the permission map is routed but asks for a permission no
    role was granted, so it answers 403 instead.
    """
    from superset.canvas.api import CanvasRestApi

    exposed = {
        name
        for name, member in vars(CanvasRestApi).items()
        if getattr(member, "_urls", None)
    }

    assert exposed - set(CanvasRestApi.include_route_methods) == set()
    assert exposed - set(CanvasRestApi.method_permission_name) == set()


@pytest.mark.parametrize(
    (
        "error_type",
        "revision",
        "canvas_changed",
        "widgets",
        "draft_revision",
        "canvas_revision",
    ),
    [
        ("DraftRevisionConflict", 2, False, [], 2, None),
        ("CanvasRevisionConflict", 8, True, [], 2, 8),
        ("WidgetRevisionConflict", 7, False, ["changed-widget"], 2, 7),
    ],
)
def test_draft_conflict_response_preserves_legacy_fields_and_revision_provenance(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    error_type: str,
    revision: int,
    canvas_changed: bool,
    widgets: list[str],
    draft_revision: int,
    canvas_revision: int | None,
) -> None:
    """REST keeps its status/envelope while exposing unambiguous conflicts,
    with camelCase keys like the rest of the Canvas API."""
    from superset.commands.canvas.exceptions import DraftConflictError

    error = DraftConflictError(
        revision,
        canvas_changed=canvas_changed,
        widgets=widgets,
        draft_revision=draft_revision,
        current_canvas_revision=canvas_revision,
    )
    mocker.patch(
        "superset.canvas.api.load_draft",
        return_value=MagicMock(token="token"),  # noqa: S106
    )
    command = mocker.patch("superset.canvas.api.CommitCanvasDraftCommand")
    command.return_value.run.side_effect = error

    response = client.post(
        f"{BASE}/draft/commit",
        json={"revision": 1},
        headers={"X-Canvas-Draft": "token"},
    )

    expected: dict[str, Any] = {
        "message": str(error.message),
        "revision": revision,
        "canvasChanged": canvas_changed,
        "error_type": error_type,
        "draftRevision": draft_revision,
    }
    if widgets:
        expected["widgets"] = widgets
    if canvas_revision is not None:
        expected["currentCanvasRevision"] = canvas_revision
    assert response.status_code == 409
    assert response.json == expected


def test_a_draft_answers_its_save_notes(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    draft = MagicMock(canvas_id=7)
    mocker.patch("superset.canvas.api.load_draft", return_value=draft)
    notes = [{"widgetId": "app-1", "name": "App", "notes": ["Loads a CDN"]}]
    save_notes = mocker.patch("superset.canvas.api.save_notes", return_value=notes)

    response = client.get(f"{BASE}/draft/notes", headers={"X-Canvas-Draft": "token"})

    assert response.status_code == 200
    assert response.json == {"result": notes}
    save_notes.assert_called_once_with(draft)


def test_save_notes_need_a_draft(client: Any, full_api_access: None) -> None:
    assert client.get(f"{BASE}/draft/notes").status_code == 404


@pytest.mark.parametrize("unavailable", [True, False])
def test_draft_and_canvas_not_found_responses_remain_distinct(
    client: Any, full_api_access: None, mocker: MockerFixture, unavailable: bool
) -> None:
    """Only unavailable draft tokens receive the draft recovery category."""
    from superset.commands.canvas.exceptions import (
        CanvasDraftNotFoundError,
        CanvasNotFoundError,
    )

    error = CanvasDraftNotFoundError() if unavailable else CanvasNotFoundError()
    mocker.patch("superset.canvas.api.load_draft", side_effect=error)

    response = client.get(f"{BASE}/draft", headers={"X-Canvas-Draft": "token"})

    assert response.status_code == 404
    assert response.json == (
        {"message": "Not found", "error_type": "DraftUnavailable"}
        if unavailable
        else {"message": "Not found"}
    )


@pytest.mark.parametrize(
    "family,status,category",
    [
        ("datasource-access", 403, "DatasetNotAccessible"),
        ("table-access", 403, "DatasetNotAccessible"),
        ("database-access", 403, "DatasetNotAccessible"),
        ("subquery", 400, "QueryError"),
        ("security", 403, "QueryError"),
        ("security-status", 401, "QueryError"),
        ("safe-security", 403, "QueryError"),
        ("validation", 400, "QueryError"),
        ("query-failed", 400, "QueryError"),
        ("query-validation", 400, "QueryError"),
        ("function", 400, "QueryError"),
        ("table", 400, "QueryError"),
        ("cache", 422, "QueryError"),
        ("schema", 400, "QueryError"),
        ("missing-datasource", 404, "QueryError"),
        ("unexpected", 500, "QueryError"),
    ],
)
@pytest.mark.parametrize("wrapped", [False, True], ids=["direct", "wrapped"])
@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest-policy"])
def test_placement_and_preview_query_error_contract(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    family: str,
    status: int,
    category: str,
    wrapped: bool,
    guest: bool,
) -> None:
    """REST and both MCP query tools share outer classification and message policy.

    The command/Canvas lookup are isolated to exercise every exception family;
    real data-path tests separately establish source authorization and RLS.
    Guest policy is defense in depth, not permission to use Canvas as a guest.
    """
    from marshmallow import ValidationError

    from superset import security_manager
    from superset.commands.chart.exceptions import (
        ChartDataCacheLoadError,
        ChartDataQueryFailedError,
        ChartDataQueryValidationError,
    )
    from superset.daos.exceptions import DatasourceNotFound
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import (
        QueryObjectValidationError,
        SupersetDisallowedSQLFunctionException,
        SupersetDisallowedSQLTableException,
    )
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.models.canvas import Canvas
    from superset.utils.error_sanitization import (
        GENERIC_ACCESS_MESSAGE,
        GENERIC_ERROR_MESSAGE,
    )

    detail = "source-authorized diagnostic"
    error_types = {
        "datasource-access": SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
        "table-access": SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
        "database-access": SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR,
        "subquery": SupersetErrorType.ADHOC_SUBQUERY_NOT_ALLOWED_ERROR,
        "security": SupersetErrorType.GENERIC_BACKEND_ERROR,
        "security-status": SupersetErrorType.GENERIC_BACKEND_ERROR,
        "safe-security": SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
    }
    error: Exception
    if family in error_types:
        security_error = SupersetSecurityException(
            SupersetError(
                message=detail,
                error_type=error_types[family],
                level=ErrorLevel.ERROR,
                extra={"sql": "private-extra"},
            )
        )
        if family == "security-status":
            security_error.status = 401
        error = security_error
    else:
        errors = {
            "validation": QueryObjectValidationError(detail),
            "query-failed": ChartDataQueryFailedError(detail),
            "query-validation": ChartDataQueryValidationError(detail),
            "function": SupersetDisallowedSQLFunctionException({detail}),
            "table": SupersetDisallowedSQLTableException({detail}),
            "cache": ChartDataCacheLoadError(detail),
            "schema": ValidationError({"queries": [detail]}),
            "missing-datasource": DatasourceNotFound(),
            "unexpected": RuntimeError("private-unexpected-diagnostic"),
        }
        error = errors[family]
    if wrapped:
        error.__cause__ = SupersetSecurityException(
            SupersetError(
                message="private-cause-diagnostic",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        )
    mocker.patch.object(security_manager, "is_guest_user", return_value=guest)
    mocker.patch(
        "superset.mcp_service.canvas.tool.canvas_ops_common.can_view_query",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.canvas.placement_data.GetPlacementDataCommand._validated_binding"
    )
    mocker.patch(
        "superset.commands.canvas.placement_data.run_binding", side_effect=error
    )
    response = client.post(f"{BASE}/100/placement/chart/data", json={})
    assert response.status_code == status

    module = "superset.mcp_service.canvas.tool.preview_widget"
    dao = mocker.patch(f"{module}.CanvasDAO")
    dao.find_by_id_or_uuid.return_value = Canvas(id=100, slug="sales")
    dao.load.return_value = {
        "nodes": {"chart": {"widgetType": "echarts", "props": {"chartType": "bar"}}}
    }
    mocker.patch(f"{module}._with_rows", side_effect=error)
    render = mocker.patch(f"{module}._render")
    preview, image = _preview_widget_impl(100, "chart", False)
    mcp_category = (
        "DatasetNotAccessible" if family == "missing-datasource" else category
    )
    assert preview["error_type"] == mcp_category
    assert image is None
    render.assert_not_called()
    assert not {"sample_rows", "query", "columns", "option", "image"} & preview.keys()
    if family == "missing-datasource":
        expected = "This widget's dataset or semantic view no longer exists."
        assert response.json == {"message": expected}
    elif category == "DatasetNotAccessible":
        expected = str(GENERIC_ACCESS_MESSAGE)
    elif (guest and family != "safe-security") or family == "unexpected":
        expected = str(GENERIC_ERROR_MESSAGE)
    else:
        expected = str(error)
    if mcp_category == "DatasetNotAccessible":
        mcp_message = (
            "The widget's dataset does not exist, or you have no access to it."
        )
    elif family in error_types:
        mcp_message = f"The widget's query was refused ({error_types[family].value})."
    else:
        mcp_message = f"The widget's query failed: {expected}"
    assert preview["error"] == mcp_message
    if family != "missing-datasource":
        assert response.json == {"message": expected, "error_type": category}
    from superset.mcp_service.canvas.schemas import CanvasWidgetData
    from superset.mcp_service.canvas.tool.get_canvas_data import _widget_data

    mocker.patch(
        "superset.mcp_service.canvas.tool.get_canvas_data.run_binding",
        side_effect=error,
    )
    log = mocker.patch(
        "superset.mcp_service.canvas.tool.canvas_ops_common.logger.warning"
    )
    widget = CanvasWidgetData.model_validate(
        _widget_data("chart", "echarts", {"dataBinding": {}}, "Chart", 50, None)
    ).model_dump(exclude_none=True)
    assert widget["error_type"] == mcp_category
    assert widget["error"] == mcp_message
    assert not {"rows", "row_count", "columns", "query"} & widget.keys()
    assert "private-" not in json.dumps([response.json, preview, widget])
    assert "private-" not in str(log.call_args_list)


@pytest.mark.parametrize(
    "family,status",
    [
        ("canvas", 404),
        ("placement", 404),
        ("draft", 404),
        ("version", 404),
        ("forbidden", 403),
        ("unbound", 422),
    ],
)
def test_placement_preserves_object_errors(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    family: str,
    status: int,
) -> None:
    """Query classification does not swallow object and draft recovery errors."""
    from superset.commands.canvas.exceptions import (
        CanvasDraftNotFoundError,
        CanvasForbiddenError,
        CanvasNotFoundError,
        CanvasPlacementNotFoundError,
        CanvasPlacementUnboundError,
        CanvasVersionNotFoundError,
    )

    errors = {
        "canvas": CanvasNotFoundError(),
        "placement": CanvasPlacementNotFoundError(),
        "draft": CanvasDraftNotFoundError(),
        "version": CanvasVersionNotFoundError(),
        "forbidden": CanvasForbiddenError(),
        "unbound": CanvasPlacementUnboundError(),
    }
    mocker.patch(
        "superset.commands.canvas.placement_data.GetPlacementDataCommand._validated_binding",
        side_effect=errors[family],
    )
    response = client.post(f"{BASE}/100/placement/chart/data", json={})
    assert response.status_code == status
    assert response.json.get("error_type") == (
        "DraftUnavailable" if family == "draft" else None
    )


@pytest.mark.parametrize("guest", [False, True], ids=["user", "guest-policy"])
@pytest.mark.parametrize(
    "family,status",
    [
        ("parse", 422),
        ("database", 400),
        ("multiple", 422),
        ("empty", 409),
        ("oauth-redirect", 403),
        ("oauth-error", 500),
    ],
)
def test_structured_query_errors_preserve_diagnostics_and_oauth_contract(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    guest: bool,
    family: str,
    status: int,
) -> None:
    from superset import security_manager
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import (
        OAuth2Error,
        OAuth2RedirectError,
        SupersetErrorsException,
        SupersetGenericDBErrorException,
        SupersetParseError,
    )
    from superset.mcp_service.canvas.schemas import (
        CanvasWidgetData,
        PreviewWidgetResponse,
    )
    from superset.mcp_service.canvas.tool.get_canvas_data import _widget_data
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.models.canvas import Canvas

    detail = "Actionable expression diagnostic"
    errors = {
        "parse": SupersetParseError("SELECT broken", message=detail),
        "database": SupersetGenericDBErrorException(detail),
        "multiple": SupersetErrorsException(
            [
                SupersetError(
                    message=detail,
                    error_type=SupersetErrorType.INVALID_SQL_ERROR,
                    level=ErrorLevel.ERROR,
                    extra={"sql": "SELECT broken"},
                ),
                SupersetError(
                    message="Second diagnostic",
                    error_type=SupersetErrorType.INVALID_SQL_ERROR,
                    level=ErrorLevel.ERROR,
                ),
            ],
            status=422,
        ),
        "empty": SupersetErrorsException([], status=409),
        "oauth-redirect": OAuth2RedirectError(
            "https://example.test/authorize", "tab", "https://example.test/callback"
        ),
        "oauth-error": OAuth2Error("provider-private-detail"),
    }
    error = errors[family]
    mocker.patch.object(security_manager, "is_guest_user", return_value=guest)
    mocker.patch(
        "superset.mcp_service.canvas.tool.canvas_ops_common.can_view_query",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.canvas.placement_data.GetPlacementDataCommand._validated_binding"
    )
    mocker.patch(
        "superset.commands.canvas.placement_data.run_binding", side_effect=error
    )
    response = client.post(f"{BASE}/100/placement/chart/data", json={})
    assert response.status_code == status
    expected_type = "OAuth2Redirect" if family == "oauth-redirect" else "QueryError"
    assert response.json["error_type"] == expected_type
    if family == "oauth-redirect":
        assert response.json["errors"][0]["extra"] == {
            "url": "https://example.test/authorize",
            "tab_id": "tab",
            "redirect_uri": "https://example.test/callback",
        }
        assert response.json["errors"][0]["error_type"] == "OAUTH2_REDIRECT"
    elif family == "oauth-error":
        assert response.json["message"] == "Something went wrong while doing OAuth2"
        if guest:
            assert not response.json["errors"][0].get("extra")
            assert "provider-private-detail" not in str(response.json)
    elif guest or family == "empty":
        assert response.json["message"] == "An error occurred while fetching the data."
        assert "SELECT broken" not in str(response.json)
    else:
        assert response.json["message"] == detail
    if family == "multiple":
        assert len(response.json["errors"]) == 2

    module = "superset.mcp_service.canvas.tool.preview_widget"
    dao = mocker.patch(f"{module}.CanvasDAO")
    dao.find_by_id_or_uuid.return_value = Canvas(id=100, slug="sales")
    dao.load.return_value = {"nodes": {"chart": {"widgetType": "echarts", "props": {}}}}
    mocker.patch(f"{module}._with_rows", side_effect=error)
    render = mocker.patch(f"{module}._render")
    preview, image = _preview_widget_impl(100, "chart", False)
    PreviewWidgetResponse.model_validate(preview)
    mocker.patch(
        "superset.mcp_service.canvas.tool.get_canvas_data.run_binding",
        side_effect=error,
    )
    widget = _widget_data("chart", "echarts", {"dataBinding": {}}, "Chart", 50, None)
    CanvasWidgetData.model_validate(widget)
    for payload in (preview, widget):
        assert payload["error_type"] == expected_type
        if family == "oauth-redirect":
            assert "https://example.test/authorize" in payload["error"]
            assert "authorize access, then retry" in payload["error"]
        else:
            assert (
                payload["error"]
                == f"The widget's query failed: {response.json['message']}"
            )
        assert (
            not {"rows", "sample_rows", "columns", "row_count", "query"}
            & payload.keys()
        )
    assert image is None
    render.assert_not_called()


@pytest.mark.parametrize(
    "family",
    [
        "invalid",
        "definition-invalid",
        "conflict",
        "draft-conflict",
        "create",
        "update",
        "delete",
    ],
)
def test_placement_forwards_all_canvas_error_payloads(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    family: str,
) -> None:
    from marshmallow import ValidationError

    from superset.commands.canvas.exceptions import (
        CanvasCreateFailedError,
        CanvasDeleteFailedError,
        CanvasInvalidError,
        CanvasUpdateFailedError,
        DefinitionConflictError,
        DefinitionInvalidError,
        DraftConflictError,
    )

    error = {
        "invalid": CanvasInvalidError(
            exceptions=[ValidationError({"id": ["Invalid id"]})]
        ),
        "definition-invalid": DefinitionInvalidError(
            "Cannot apply snapshot", operation_index=1
        ),
        "conflict": DefinitionConflictError(4, ["chart"], stale=False),
        "draft-conflict": DraftConflictError(4, draft_revision=4),
        "create": CanvasCreateFailedError(),
        "update": CanvasUpdateFailedError(),
        "delete": CanvasDeleteFailedError(),
    }[family]
    mocker.patch(
        "superset.commands.canvas.placement_data.GetPlacementDataCommand._validated_binding",
        side_effect=error,
    )
    response = client.post(f"{BASE}/100/placement/chart/data", json={})
    assert response.status_code == (
        409 if family in {"conflict", "draft-conflict"} else 422
    )
    if isinstance(
        error, (DefinitionInvalidError, DefinitionConflictError, DraftConflictError)
    ):
        assert response.json == error.to_payload()
    elif isinstance(error, CanvasInvalidError):
        assert response.json == {"message": error.normalized_messages()}
    else:
        assert response.json == {"message": str(error)}


def test_unexpected_query_failures_keep_traceback_only_in_server_logs(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: Any,
) -> None:
    mocker.patch(
        "superset.commands.canvas.placement_data.GetPlacementDataCommand._validated_binding"
    )
    mocker.patch(
        "superset.commands.canvas.placement_data.run_binding",
        side_effect=RuntimeError("private-server-diagnostic"),
    )
    response = client.post(f"{BASE}/100/placement/chart/data", json={})
    assert response.status_code == 500
    assert "private-server-diagnostic" not in str(response.json)
    records = [
        record
        for record in caplog.records
        if record.message == "Canvas placement query failed"
    ]
    assert records
    assert records[-1].exc_info
    assert str(records[-1].exc_info[1].__cause__) == "private-server-diagnostic"


@pytest.mark.parametrize("view_query", [False, True])
@pytest.mark.parametrize(
    "family", ["known", "unknown", "denied", "missing", "wrapped", "oauth"]
)
def test_mcp_query_permissions_preserve_classification_and_reconnect(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    view_query: bool,
    family: str,
) -> None:
    """Both transports gate known diagnostics without changing error categories."""
    from superset import security_manager
    from superset.commands.chart.exceptions import ChartDataQueryValidationError
    from superset.daos.exceptions import DatasourceNotFound
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import OAuth2RedirectError, SupersetParseError
    from superset.mcp_service.canvas.tool.get_canvas_data import _widget_data
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl
    from superset.models.canvas import Canvas

    denial = SupersetSecurityException(
        SupersetError(
            message="private-dataset-name",
            level=ErrorLevel.ERROR,
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
        )
    )
    wrapped = ChartDataQueryValidationError("Repairable expression")
    wrapped.__cause__ = denial
    error = {
        "known": SupersetParseError("SELECT broken", message="Repairable expression"),
        "unknown": RuntimeError("private-driver-sql"),
        "denied": denial,
        "missing": DatasourceNotFound(),
        "wrapped": wrapped,
        "oauth": OAuth2RedirectError(
            "https://example.test/authorize", "tab", "https://example.test/callback"
        ),
    }[family]
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)
    mocker.patch(
        "superset.mcp_service.canvas.tool.canvas_ops_common.can_view_query",
        return_value=view_query,
    )
    module = "superset.mcp_service.canvas.tool.preview_widget"
    dao = mocker.patch(f"{module}.CanvasDAO")
    dao.find_by_id_or_uuid.return_value = Canvas(id=100, slug="sales")
    dao.load.return_value = {"nodes": {"chart": {"widgetType": "echarts", "props": {}}}}
    mocker.patch(f"{module}._with_rows", side_effect=error)
    render = mocker.patch(f"{module}._render")
    preview, image = _preview_widget_impl(100, "chart", False)
    mocker.patch(
        "superset.mcp_service.canvas.tool.get_canvas_data.run_binding",
        side_effect=error,
    )
    widget = _widget_data("chart", "echarts", {"dataBinding": {}}, "Chart", 50, None)
    for payload in (preview, widget):
        if family in {"denied", "missing"}:
            assert payload["error_type"] == "DatasetNotAccessible"
            assert (
                payload["error"]
                == "The widget's dataset does not exist, or you have no access to it."
            )
        elif family == "oauth":
            assert payload["error_type"] == "OAuth2Redirect"
            assert "https://example.test/authorize" in payload["error"]
        else:
            assert payload["error_type"] == "QueryError"
            message = (
                "Repairable expression"
                if family in {"known", "wrapped"}
                else "An error occurred while fetching the data."
            )
            assert payload["error"] == (
                f"The widget's query failed: {message}"
                if view_query
                else "The widget's query failed."
            )
        assert "private-" not in str(payload)
        assert (
            not {"rows", "sample_rows", "columns", "row_count", "query"}
            & payload.keys()
        )
    assert image is None
    render.assert_not_called()


def test_list_columns_carry_viewers_as_well_as_editors(app: Any) -> None:
    """
    A canvas row has to carry both subject lists.

    The share form is opened straight from a list row, so it can only show
    what the row carried. While ``viewers`` was absent from ``list_columns``
    that form opened blank and saving wrote the blank back over whatever the
    canvas held.
    """
    from superset.canvas.api import CanvasRestApi

    for column in CanvasRestApi._viewer_columns:  # noqa: SLF001
        assert column in CanvasRestApi.list_columns
    for column in CanvasRestApi._subject_columns:  # noqa: SLF001
        assert column in CanvasRestApi.list_columns


def test_duplicate_a_canvas(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    """A duplicate carries the definition and presentation, nothing else."""
    from superset import db
    from superset.models.canvas import Canvas

    mocker.patch("superset.commands.canvas.create.populate_subjects")
    canvas.description = "Quarterly numbers"
    canvas.slug = "exec-overview"
    canvas.css = ".x { color: red; }"
    canvas.certified_by = "Finance"
    canvas.certification_details = "Checked"
    canvas.is_managed_externally = True
    canvas.external_url = "https://example.com/canvas"
    db.session.commit()

    response = client.post(f"{BASE}/100/duplicate", json={})

    assert response.status_code == 201
    duplicate = db.session.get(Canvas, response.json["id"])
    assert duplicate is not None
    assert duplicate.id != canvas.id
    assert str(duplicate.uuid) == response.json["uuid"]
    assert duplicate.title == "Copy of Exec overview"
    assert duplicate.description == "Quarterly numbers"
    assert duplicate.css == ".x { color: red; }"
    assert duplicate.definition == canvas.definition
    assert duplicate.revision == 1
    # Identity, certification and external management belong to the source.
    assert duplicate.slug is None
    assert duplicate.certified_by is None
    assert duplicate.certification_details is None
    assert duplicate.is_managed_externally is False
    assert duplicate.external_url is None
    # The source is untouched.
    assert canvas.title == "Exec overview"
    assert canvas.slug == "exec-overview"


def test_duplicate_a_canvas_with_a_title(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    from superset import db
    from superset.models.canvas import Canvas

    mocker.patch("superset.commands.canvas.create.populate_subjects")

    response = client.post(f"{BASE}/100/duplicate", json={"title": "Exec copy"})

    assert response.status_code == 201
    duplicate = db.session.get(Canvas, response.json["id"])
    assert duplicate is not None
    assert duplicate.title == "Exec copy"
    assert client.post(f"{BASE}/100/duplicate", json={"title": ""}).status_code == 400


def test_duplicate_a_canvas_by_numeric_id(
    full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    """The MCP tool passes an integer id, so the command must accept one."""
    from superset.commands.canvas.duplicate import DuplicateCanvasCommand

    mocker.patch("superset.commands.canvas.create.populate_subjects")

    duplicate = DuplicateCanvasCommand(100).run()

    assert duplicate.id != canvas.id
    assert duplicate.title == "Copy of Exec overview"


def test_duplicate_a_canvas_the_caller_cannot_see(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.canvas.filters.security_manager.is_admin", return_value=False
    )

    assert client.post(f"{BASE}/100/duplicate", json={}).status_code == 404
    assert client.post(f"{BASE}/999/duplicate", json={}).status_code == 404


def test_duplicate_refuses_a_widget_that_does_not_exist(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    """A placed widget that is gone is refused, not silently dropped."""
    from superset import db
    from superset.models.canvas import Canvas
    from tests.unit_tests.canvas.fixtures import canvas as definition, node

    mocker.patch("superset.commands.canvas.create.populate_subjects")
    canvas.definition = json.dumps(definition({"a": node("missing-1")}))
    db.session.commit()

    response = client.post(f"{BASE}/100/duplicate", json={})

    assert response.status_code == 422
    assert db.session.query(Canvas).count() == 1
