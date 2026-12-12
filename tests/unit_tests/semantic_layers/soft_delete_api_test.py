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
"""REST routes for archiving, restoring and purging semantic views."""

import uuid
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from werkzeug.test import TestResponse

from superset.commands.semantic_layer.exceptions import (
    SemanticLayerDeleteSoftDeletedViewsExistFailedError,
    SemanticViewForbiddenError,
    SemanticViewLogicalDuplicateError,
    SemanticViewNotFoundError,
)
from superset.exceptions import SupersetSecurityException

SEMANTIC_LAYERS_APP = pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True, "SOFT_DELETE": True}}],
    indirect=True,
)
VIEW_UUID: str = str(uuid.UUID(int=7))


@SEMANTIC_LAYERS_APP
def test_related_objects_reports_dependents_and_blocking_reports(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    """The read returns the dependents payload for a view the caller can access."""
    view: MagicMock = MagicMock(id=7)
    mocker.patch(
        "superset.semantic_layers.api.SemanticViewDAO.find_by_id", return_value=view
    )
    payload: dict[str, Any] = {
        "total": 1,
        "dependents": [
            {"type": "chart", "id": 3, "name": "Revenue", "archived": False}
        ],
        "inaccessible_count": 0,
        "archived_count": 0,
        "blocking_reports": {"total": 0, "dependents": [], "inaccessible_count": 0},
    }
    dependents: MagicMock = mocker.patch(
        "superset.semantic_layers.api.semantic_view_dependents", return_value=payload
    )

    response: TestResponse = client.get("/api/v1/semantic_view/7/related_objects")

    assert response.status_code == 200
    assert response.json == payload
    dependents.assert_called_once_with(7)


@SEMANTIC_LAYERS_APP
def test_related_objects_of_an_unknown_view_is_not_found(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    """A view the caller cannot see is not found."""
    mocker.patch(
        "superset.semantic_layers.api.SemanticViewDAO.find_by_id", return_value=None
    )

    response: TestResponse = client.get("/api/v1/semantic_view/7/related_objects")

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_related_objects_needs_data_access(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    """Dependents are not described to someone without access to the view."""
    view: MagicMock = MagicMock(id=7)
    view.raise_for_access.side_effect = SupersetSecurityException(MagicMock())
    mocker.patch(
        "superset.semantic_layers.api.SemanticViewDAO.find_by_id", return_value=view
    )

    response: TestResponse = client.get("/api/v1/semantic_view/7/related_objects")

    assert response.status_code == 403


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    ("error", "status"),
    [
        (None, 200),
        (SemanticViewNotFoundError(), 404),
        (SemanticViewForbiddenError(), 403),
        (SemanticViewLogicalDuplicateError(), 422),
    ],
)
def test_restore_maps_command_outcomes(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    error: Exception | None,
    status: int,
) -> None:
    """Restore returns the platform's status for each outcome."""
    command: MagicMock = mocker.patch(
        "superset.semantic_layers.api.SemanticViewRestApi.restore_command_cls"
    )
    command.return_value.warnings = []
    command.return_value.run.side_effect = error

    response: TestResponse = client.post(f"/api/v1/semantic_view/{VIEW_UUID}/restore")

    assert response.status_code == status
    command.assert_called_once_with(VIEW_UUID)


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    ("error", "status"),
    [
        (None, 200),
        (SemanticViewNotFoundError(), 404),
        (SemanticViewForbiddenError(), 403),
    ],
)
def test_purge_maps_command_outcomes(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    error: Exception | None,
    status: int,
) -> None:
    """Purge runs the shared purge command with the semantic view binding."""
    command: MagicMock = mocker.patch("superset.commands.purge.PurgeArchivedCommand")
    command.return_value.run.side_effect = error

    response: TestResponse = client.post(f"/api/v1/semantic_view/{VIEW_UUID}/purge")

    assert response.status_code == status
    binding: Any = command.call_args.args[1]
    assert binding.not_found is SemanticViewNotFoundError
    assert binding.can_purge is not None


@SEMANTIC_LAYERS_APP
def test_layer_with_archived_views_is_refused_as_unprocessable(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    """The archived-only refusal is a 422 with its Recently Archived guidance."""
    command: MagicMock = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticLayerCommand"
    )
    command.return_value.run.side_effect = (
        SemanticLayerDeleteSoftDeletedViewsExistFailedError(2, True)
    )

    response: TestResponse = client.delete(
        "/api/v1/semantic_layer/00000000-0000-0000-0000-000000000001"
    )

    assert response.status_code == 422
    assert "Recently Archived" in response.json["message"]


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    ("audience", "soft_delete"), [(True, True), (False, True), (True, False)]
)
def test_add_views_marks_an_archived_twin_only_for_its_audience(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    audience: bool,
    soft_delete: bool,
) -> None:
    """An archived twin is not addable; only its audience learns it is archived.

    With soft delete off there is no archive to point at, so nobody is told.
    """
    layer: MagicMock = MagicMock(uuid=uuid.UUID(int=1))
    upstream: MagicMock = MagicMock()
    upstream.name = "Orders"
    layer.implementation.get_semantic_views.return_value = [upstream]
    layer.implementation.prepare_view_configuration.side_effect = (
        lambda name, config: config
    )
    dao: MagicMock = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    dao.find_by_uuid.return_value = layer
    archived: MagicMock = MagicMock(
        uuid=uuid.UUID(int=9), configuration="{}", deleted_at="2026-01-01"
    )
    archived.name = "Orders"
    dao.get_semantic_views.return_value = [archived]
    mocker.patch(
        "superset.semantic_layers.api.current_user_can_modify_object",
        return_value=audience,
    )
    mocker.patch(
        "superset.semantic_layers.api.is_feature_enabled", return_value=soft_delete
    )

    response: TestResponse = client.post(
        "/api/v1/semantic_layer/00000000-0000-0000-0000-000000000001/views",
        json={"runtime_data": {}},
    )

    assert response.status_code == 200
    item: dict[str, Any] = response.json["result"][0]
    assert item["already_added"] is True
    assert ("archived" in item) is (audience and soft_delete)
    assert "uuid" not in item


@SEMANTIC_LAYERS_APP
def test_list_and_info_delegate_to_the_model_api(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    """The list and info routes are FAB's, behind the semantic-layer guard."""
    from flask import Response

    from superset.semantic_layers.api import SemanticViewRestApi

    listed: MagicMock = mocker.patch.object(
        SemanticViewRestApi,
        "get_list_headless",
        return_value=Response('{"count": 0, "result": []}', 200),
    )
    described: MagicMock = mocker.patch.object(
        SemanticViewRestApi,
        "info_headless",
        return_value=Response('{"permissions": []}', 200),
    )

    assert client.get("/api/v1/semantic_view/").status_code == 200
    assert client.get("/api/v1/semantic_view/_info").status_code == 200
    listed.assert_called_once()
    described.assert_called_once()


def test_restore_audience_is_the_creator_and_never_anonymous(
    app_context: None,
) -> None:
    """Creators match; a missing user id never matches orphaned views."""
    from superset.semantic_layers.models import SemanticView

    creator: Any = SemanticView.restore_audience_clause(7)
    anonymous: Any = SemanticView.restore_audience_clause(None)

    assert "created_by_fk" in str(creator)
    assert str(anonymous.compile(compile_kwargs={"literal_binds": True})) in {
        "false",
        "0 = 1",
    }


@pytest.mark.parametrize("all_access", [True, False])
def test_access_filter_keeps_archived_views_for_their_audience(
    app_context: None, mocker: MockerFixture, all_access: bool
) -> None:
    """Live views by grant; archived views also for whoever may restore them."""
    from superset import db
    from superset.semantic_layers.filters import SemanticViewAccessFilter
    from superset.semantic_layers.models import SemanticView

    mocker.patch(
        "superset.semantic_layers.filters.security_manager.can_access_all_datasources",
        return_value=all_access,
    )
    mocker.patch(
        "superset.semantic_layers.filters.security_manager.user_view_menu_names",
        return_value={"view-grant"},
    )
    mocker.patch("superset.semantic_layers.filters.get_user_id", return_value=7)
    mocker.patch("superset.security_manager.is_guest_user", return_value=False)

    sql: str = str(
        SemanticViewAccessFilter("id", MagicMock())
        .apply(db.session.query(SemanticView.id), None)
        .statement
    )

    if all_access:
        assert "deleted_at IS NOT NULL" not in sql
    else:
        assert "semantic_views.perm IN" in sql
        assert "semantic_layers.perm IN" in sql
        assert "semantic_views.deleted_at IS NOT NULL" in sql
        assert "semantic_views.created_by_fk" in sql
