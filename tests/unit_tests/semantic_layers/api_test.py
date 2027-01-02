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

import logging
import time
import uuid as uuid_lib
from typing import Annotated, Any, Literal
from unittest.mock import ANY, MagicMock

import pyarrow as pa
import pytest
from flask.testing import FlaskClient
from pydantic import BaseModel, Field, model_validator, SecretStr
from pytest_mock import MockerFixture
from superset_core.semantic_layers.layer import (
    SemanticLayerAction,
    SemanticLayerActionResult,
    SemanticLayerAuthenticationRequiredError,
)
from superset_core.semantic_layers.transport import (
    ProviderRequestError,
    ProviderRequestFailure,
)
from superset_core.semantic_layers.types import Dimension, Grains
from werkzeug.test import TestResponse

from superset import security_manager
from superset.commands.semantic_layer.exceptions import (
    SemanticDeleteBlockerDetails,
    SemanticDeleteDependentsError,
    SemanticLayerCreateFailedError,
    SemanticLayerDeleteFailedError,
    SemanticLayerForbiddenError,
    SemanticLayerInvalidError,
    SemanticLayerNotFoundError,
    SemanticLayerUpdateFailedError,
    SemanticViewCreateFailedError,
    SemanticViewDeleteFailedError,
    SemanticViewForbiddenError,
    SemanticViewInvalidError,
    SemanticViewNotFoundError,
    SemanticViewUpdateFailedError,
)
from superset.constants import PASSWORD_MASK
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import OAuth2RedirectError, SupersetSecurityException
from superset.models.core import Database
from superset.semantic_layers.api import (
    _mask_configuration,
    SemanticLayerRestApi,
    SemanticViewRestApi,
)
from superset.semantic_layers.models import SemanticLayer
from superset.utils import json

SEMANTIC_LAYERS_APP = pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}],
    indirect=True,
)


@pytest.fixture
def action_provider(mocker: MockerFixture) -> tuple[MagicMock, MagicMock]:
    """Provide an accessible stored layer and its configuration action provider."""
    layer = MagicMock(type="personal", configuration='{"host":"provider"}')
    provider = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.configuration_class.model_json_schema.return_value = {
        "type": "object",
        "properties": {},
    }
    provider.execute_configuration_action.return_value = SemanticLayerActionResult(
        "https://provider.example/authorize"
    )
    provider.get_configuration_actions.return_value = [
        SemanticLayerAction(
            id="connect", label="Connect", status="required", required=True
        )
    ]
    mocker.patch("superset.semantic_layers.api.get_user_id", return_value=42)
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )
    mocker.patch.dict(
        "superset.semantic_layers.api.registry", {"personal": provider}, clear=True
    )
    from tests.unit_tests.extensions.storage.conftest import create_manifest

    mocker.patch.dict(
        "superset.semantic_layers.registry._extension_manifests",
        {"personal": create_manifest()},
    )
    return layer, provider


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("configuration", [{"host": "provider"}, '{"host":"provider"}'])
@pytest.mark.parametrize("execute", [False, True])
def test_stored_layer_personal_actions(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    configuration: dict[str, str] | str,
    execute: bool,
) -> None:
    """Personal actions use authorized stored configuration and host completion URLs."""
    layer, provider = action_provider
    layer.configuration = configuration
    path = f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/actions"
    response = client.post(f"{path}/connect") if execute else client.get(path)
    assert response.status_code == 200
    layer.raise_for_access.assert_called_once_with()
    provider.configuration_class.model_validate.assert_called_once_with(
        {"host": "provider"}
    )
    parsed_config = provider.configuration_class.model_validate.return_value
    if execute:
        result = response.json["result"]
        uuid_lib.UUID(result["tab_id"])
        assert result["redirect_url"] == "https://provider.example/authorize"
        provider.execute_configuration_action.assert_called_once_with(
            "connect",
            parsed_config,
            f"http://example.com/api/v1/semantic_layer/oauth2/complete/{result['tab_id']}",
        )
    else:
        assert response.json["result"] == [
            {
                "id": "connect",
                "label": "Connect",
                "status": "required",
                "required": True,
                "message": None,
            }
        ]
        provider.get_configuration_actions.assert_called_once_with(parsed_config)


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("endpoint", ["actions", "actions/connect", "oauth2/connect"])
@pytest.mark.parametrize(
    "failure,status",
    [
        ("disabled", 404),
        ("anonymous", 401),
        ("missing", 404),
        ("forbidden", 403),
        ("invalid_view", 400),
        ("unknown_type", 400),
    ],
)
def test_personal_actions_reject_inaccessible_layers(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    mocker: MockerFixture,
    endpoint: str,
    failure: str,
    status: int,
) -> None:
    """Action entry points check user and resource access before calling providers."""
    layer, provider = action_provider
    if failure == "disabled":
        mocker.patch(
            "superset.semantic_layers.api.is_semantic_layers_enabled",
            return_value=False,
        )
    elif failure == "anonymous":
        mocker.patch("superset.semantic_layers.api.get_user_id", return_value=None)
    elif failure == "missing":
        mocker.patch(
            "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid",
            return_value=None,
        )
    elif failure == "forbidden":
        layer.raise_for_access.side_effect = SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                message="Access denied",
                level=ErrorLevel.ERROR,
            )
        )
    elif failure == "unknown_type":
        layer.type = "unregistered"
    query = {"tab_id": str(uuid_lib.uuid4())}
    if failure == "invalid_view":
        query["view_uuid"] = "not-a-uuid"
    path = f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/{endpoint}"
    response = (
        client.post(path, query_string=query)
        if endpoint == "actions/connect"
        else client.get(path, query_string=query)
    )
    assert response.status_code == status
    provider.get_configuration_actions.assert_not_called()
    provider.execute_configuration_action.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("tab_id", [None, "invalid"])
def test_oauth2_start_rejects_invalid_tab_id(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    tab_id: str | None,
) -> None:
    """OAuth redirects require a valid initiating tab correlation ID."""
    response = client.get(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/oauth2/connect",
        query_string={} if tab_id is None else {"tab_id": tab_id},
    )
    assert response.status_code == 400
    assert response.json["message"] == "Invalid OAuth2 tab ID"
    action_provider[1].execute_configuration_action.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("endpoint", ["actions/connect", "oauth2/connect"])
def test_action_provider_rejects_operation(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    endpoint: str,
) -> None:
    """Invalid actions return 400; redirect errors keep provider details private."""
    action_provider[1].execute_configuration_action.side_effect = ValueError(
        "private-detail"
    )
    prefix = "" if endpoint.startswith("type/") else f"{uuid_lib.uuid4()}/"
    path = f"/api/v1/semantic_layer/{prefix}{endpoint}"
    response = (
        client.get(path, query_string={"tab_id": str(uuid_lib.uuid4())})
        if endpoint.startswith("oauth2")
        else client.post(path, json={})
    )
    assert response.status_code == 400
    assert response.json["message"] == "Unable to start the connection"
    assert "private-detail" not in response.text


@SEMANTIC_LAYERS_APP
def test_unbound_configuration_actions_require_private_draft(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
) -> None:
    """An unbound configuration cannot read or replace personal credentials."""
    response = client.post(
        "/api/v1/semantic_layer/type/personal/actions/connect",
        json={"configuration": {}},
    )
    assert response.status_code == 400
    action_provider[1].execute_configuration_action.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("disabled,status", [(True, 404), (False, 401)])
def test_oauth2_completion_requires_enabled_feature_and_user(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    disabled: bool,
    status: int,
) -> None:
    """Completion pages enforce the feature flag and authenticated principal."""
    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=not disabled,
    )
    mocker.patch("superset.semantic_layers.api.get_user_id", return_value=None)
    response = client.get(f"/api/v1/semantic_layer/oauth2/complete/{uuid_lib.uuid4()}")
    assert response.status_code == status


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("method", ["get_dimensions", "get_metrics"])
def test_semantic_view_structure_preserves_oauth_redirect(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    method: str,
) -> None:
    """Structure failures retain the OAuth contract needed to authorize from Explore."""
    view = MagicMock()
    error = OAuth2RedirectError("/connect", str(uuid_lib.uuid4()), "/complete")
    getattr(view.implementation, method).side_effect = error
    session = mocker.patch("superset.semantic_layers.api.db.session")
    session.query.return_value.filter_by.return_value.first.return_value = view
    response = client.get("/api/v1/semantic_view/1/structure")
    assert response.status_code == 403
    assert response.json["errors"][0]["error_type"] == "OAUTH2_REDIRECT"
    assert response.json["errors"][0]["extra"] == error.error.extra


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("reselect", [False, True])
def test_put_semantic_view(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    reselect: bool,
) -> None:
    """Test successful PUT updates a semantic view."""
    changed_model: MagicMock = MagicMock()
    changed_model.id = 1

    mock_command: MagicMock = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.return_value = changed_model

    payload: dict[str, Any] = {
        "description": "Updated description",
        "cache_timeout": 300,
    }
    if reselect:
        payload["configuration"] = {"dimensions": ["time__day", "time__month"]}
    response: TestResponse = client.put(
        "/api/v1/semantic_view/1",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json["id"] == 1
    assert response.json["result"] == payload
    mock_command.assert_called_once_with(1, payload)


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT returns 404 when semantic view does not exist."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewNotFoundError()

    response = client.put(
        "/api/v1/semantic_view/999",
        json={"description": "Updated"},
    )

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT returns 403 when user lacks ownership."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewForbiddenError()

    response = client.put(
        "/api/v1/semantic_view/1",
        json={"description": "Updated"},
    )

    assert response.status_code == 403


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_invalid(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT returns 422 when validation fails."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewInvalidError()

    response = client.put(
        "/api/v1/semantic_view/1",
        json={"description": "Updated"},
    )

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_update_failed(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT returns 422 when the update operation fails."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewUpdateFailedError()

    response = client.put(
        "/api/v1/semantic_view/1",
        json={"description": "Updated"},
    )

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_bad_request(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT returns 400 when the request payload has invalid fields."""
    # Marshmallow raises ValidationError for unknown fields
    mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )

    response = client.put(
        "/api/v1/semantic_view/1",
        json={"invalid_field": "value"},
    )

    assert response.status_code == 400


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_description_only(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT with only description field."""
    changed_model = MagicMock()
    changed_model.id = 1

    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.return_value = changed_model

    payload = {"description": "New description"}
    response = client.put(
        "/api/v1/semantic_view/1",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json["result"] == payload


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_cache_timeout_only(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT with only cache_timeout field."""
    changed_model = MagicMock()
    changed_model.id = 2

    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.return_value = changed_model

    payload = {"cache_timeout": 600}
    response = client.put(
        "/api/v1/semantic_view/2",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json["id"] == 2
    assert response.json["result"] == payload


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_null_values(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT with null values for both fields."""
    changed_model = MagicMock()
    changed_model.id = 1

    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.return_value = changed_model

    payload = {"description": None, "cache_timeout": None}
    response = client.put(
        "/api/v1/semantic_view/1",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json["result"] == payload


@SEMANTIC_LAYERS_APP
def test_put_semantic_view_empty_payload(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT with empty payload."""
    changed_model = MagicMock()
    changed_model.id = 1

    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticViewCommand",
    )
    mock_command.return_value.run.return_value = changed_model

    response = client.put(
        "/api/v1/semantic_view/1",
        json={},
    )

    assert response.status_code == 200


# =============================================================================
# SemanticLayerRestApi tests
# =============================================================================


@SEMANTIC_LAYERS_APP
def test_get_types(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /types returns registered semantic layer types."""
    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.name = "Snowflake Semantic Layer"
    mock_cls.description = "Connect to Snowflake."
    mock_cls.short_name = None
    mock_cls.logo_url = None

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    response = client.get("/api/v1/semantic_layer/types")

    assert response.status_code == 200
    result = response.json["result"]
    assert len(result) == 1
    assert result[0] == {
        "id": "snowflake",
        "name": "Snowflake Semantic Layer",
        "description": "Connect to Snowflake.",
        "short_name": None,
        "logo_url": None,
    }


@SEMANTIC_LAYERS_APP
def test_get_types_display_metadata(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """GET /types returns the provider's declared short name and logo URL."""

    class Declared:
        name = "Acme Semantic Layer"
        description = None
        short_name = "Acme"
        logo_url = "/api/v1/extensions/acme/analytics/logo.svg"

    class Undeclared:
        """Registered without the decorator, so it has no display metadata."""

        name = "Plain"
        description = None

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"acme": Declared, "plain": Undeclared},
        clear=True,
    )

    response = client.get("/api/v1/semantic_layer/types")

    assert response.status_code == 200
    assert response.json["result"] == [
        {
            "id": "acme",
            "name": "Acme Semantic Layer",
            "description": None,
            "short_name": "Acme",
            "logo_url": "/api/v1/extensions/acme/analytics/logo.svg",
        },
        {
            "id": "plain",
            "name": "Plain",
            "description": None,
            "short_name": None,
            "logo_url": None,
        },
    ]


@SEMANTIC_LAYERS_APP
def test_get_types_empty(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /types returns empty list when no types registered."""
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {},
        clear=True,
    )

    response = client.get("/api/v1/semantic_layer/types")

    assert response.status_code == 200
    assert response.json["result"] == []


@SEMANTIC_LAYERS_APP
def test_configuration_schema(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /schema/configuration returns schema without partial config."""
    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_configuration_schema.return_value = {"type": "object"}

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    response = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "snowflake"},
    )

    assert response.status_code == 200
    assert response.json["result"] == {"type": "object"}
    assert response.json["actions"] == []
    mock_cls.get_configuration_schema.assert_called_once_with(
        None, transport=ANY, readiness=ANY
    )


@SEMANTIC_LAYERS_APP
def test_configuration_schema_returns_actions(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Configuration schema reports the current user's provider actions."""
    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_configuration_schema.return_value = {"type": "object"}
    mock_cls.get_configuration_actions.return_value = [
        SemanticLayerAction(
            id="oauth2",
            label="Connect to Quiver",
            status="required",
            required=True,
        )
    ]
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"quiver": mock_cls},
        clear=True,
    )

    response = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "quiver"},
    )

    assert response.status_code == 200
    assert response.json["actions"] == [
        {
            "id": "oauth2",
            "label": "Connect to Quiver",
            "status": "required",
            "required": True,
            "message": None,
        }
    ]


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("changed", [False, True])
def test_edit_schema_uses_saved_credentials_only_for_unchanged_configuration(
    client: FlaskClient, full_api_access: None, mocker: MockerFixture, changed: bool
) -> None:
    """Restore masked secrets and scope OAuth status to the authorized saved layer."""
    from superset_core.semantic_layers.oauth2 import OAuth2Config

    from superset.extensions.storage.secrets import semantic_secret_resource
    from superset.semantic_layers.oauth2_client import _binding

    class Configuration(BaseModel):
        host: str
        client_secret: SecretStr

    oauth = OAuth2Config(
        authorization_url="https://issuer.example/authorize",
        token_url="https://issuer.example/token",  # noqa: S106
        client_id="client",
        resource_origins=("https://api.example",),
    )
    configuration = {"host": "https://api.example", "client_secret": "private-value"}
    layer = MagicMock(type="personal", configuration=json.dumps(configuration))
    identifier = str(uuid_lib.uuid4())
    provider = MagicMock(configuration_class=Configuration)
    provider.get_oauth2_config.return_value = oauth
    provider.get_configuration_schema.return_value = {"type": "object"}
    mocker.patch.dict("superset.semantic_layers.api.registry", {"personal": provider})
    from tests.unit_tests.extensions.storage.conftest import create_manifest

    mocker.patch.dict(
        "superset.semantic_layers.registry._extension_manifests",
        {"personal": create_manifest()},
    )
    mocker.patch("superset.semantic_layers.drafts.require_manager", return_value=42)
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )

    def read_tokens(key: str) -> dict[str, str | float]:
        assert semantic_secret_resource.get() == identifier
        return {"binding": _binding(oauth), "expires_at": time.time() + 3600}

    secrets = mocker.patch(
        "superset.extensions.storage.secrets.SecretsState.get", side_effect=read_tokens
    )
    credentials = mocker.patch(
        "superset.semantic_layers.oauth2_client.discovery_credentials", return_value={}
    )
    submitted = {**configuration, "client_secret": PASSWORD_MASK}
    if changed:
        submitted = {**configuration, "host": "https://other.example"}
    response = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={
            "type": "personal",
            "configuration": submitted,
            "semantic_layer_uuid": identifier,
        },
    )
    assert response.status_code == 200
    assert response.json["actions"][0]["status"] == (
        "required" if changed else "connected"
    )
    assert secrets.call_count == (0 if changed else 1)
    assert (
        credentials.call_args.args[1]["client_secret"].get_secret_value()
        == "private-value"
    )
    layer.raise_for_access.assert_called_once_with()
    assert "private-value" not in response.text


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("failure", ["manager", "missing", "type", "modify", "access"])
def test_edit_schema_refuses_unavailable_saved_configuration(
    client: FlaskClient, full_api_access: None, mocker: MockerFixture, failure: str
) -> None:
    """Saved credentials require both connection-management and object access."""
    layer = MagicMock(type="personal", configuration="{}")
    provider = MagicMock()
    provider.get_oauth2_config.return_value = None
    mocker.patch.dict("superset.semantic_layers.api.registry", {"personal": provider})
    manager = mocker.patch(
        "superset.semantic_layers.drafts.require_manager", return_value=42
    )
    modify = mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    lookup = mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )
    if failure == "manager":
        manager.side_effect = ValueError("Denied")
    elif failure == "missing":
        lookup.return_value = None
    elif failure == "type":
        layer.type = "other"
    elif failure == "modify":
        modify.return_value = False
    else:
        layer.raise_for_access.side_effect = SupersetSecurityException(
            SupersetError(
                message="Denied",
                error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                level=ErrorLevel.ERROR,
            )
        )
    response = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={
            "type": "personal",
            "configuration": {},
            "semantic_layer_uuid": str(uuid_lib.uuid4()),
        },
    )
    assert response.status_code == 400
    provider.get_configuration_schema.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("method", ["post", "put"])
@pytest.mark.parametrize(
    "payload",
    [
        [],
        "bad",
        {"configuration": []},
        {"configuration": {}, "type": []},
        {"configuration": {}, "semantic_layer_uuid": 42},
        {"configuration": {}, "semantic_layer_uuid": "bad"},
    ],
)
def test_malformed_private_drafts_return_400(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    method: str,
    payload: Any,
) -> None:
    """Malformed client JSON never escapes validation as a server error."""
    mocker.patch("superset.semantic_layers.drafts.require_manager", return_value=42)
    route = "/api/v1/semantic_layer/drafts"
    if method == "put":
        route += f"/{uuid_lib.uuid4()}"
    response = getattr(client, method)(route, json=payload)
    assert response.status_code == 400


@SEMANTIC_LAYERS_APP
def test_execute_private_draft_action(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    mocker: MockerFixture,
) -> None:
    """Authorization uses owned staged configuration and a host completion URL."""
    _, provider = action_provider
    provider.get_oauth2_config.return_value = None
    draft = MagicMock(type="personal", configuration='{"host":"staged"}')
    load = mocker.patch(
        "superset.semantic_layers.drafts.load_draft", return_value=draft
    )
    identifier = str(uuid_lib.uuid4())
    response = client.post(
        f"/api/v1/semantic_layer/drafts/{identifier}/actions/connect",
    )
    assert response.status_code == 200
    assert load.call_args.args[1] == identifier
    result = response.json["result"]
    provider.execute_configuration_action.assert_called_once_with(
        "connect",
        provider.configuration_class.model_validate.return_value,
        f"http://example.com/api/v1/semantic_layer/oauth2/complete/{result['tab_id']}",
    )


@SEMANTIC_LAYERS_APP
def test_private_draft_action_refuses_unavailable_draft(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    mocker: MockerFixture,
) -> None:
    """Missing, expired and other users' drafts cannot start authorization."""
    mocker.patch("superset.semantic_layers.drafts.load_draft", side_effect=ValueError)
    response = client.post(
        f"/api/v1/semantic_layer/drafts/{uuid_lib.uuid4()}/actions/connect",
    )
    assert response.status_code == 400
    action_provider[1].execute_configuration_action.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_private_draft_crud_success(
    client: FlaskClient, full_api_access: None, mocker: MockerFixture, method: str
) -> None:
    """Draft routes return identifiers and expiry while delegating owned mutations."""
    from datetime import datetime
    from types import SimpleNamespace

    identifier = str(uuid_lib.uuid4())
    draft = SimpleNamespace(
        uuid=identifier, expires_on=datetime(2026, 1, 1), base_generation=None
    )
    save = mocker.patch(
        "superset.semantic_layers.drafts.save_draft", return_value=draft
    )
    discard = mocker.patch("superset.semantic_layers.drafts.discard_draft")
    route = "/api/v1/semantic_layer/drafts"
    if method != "POST":
        route += f"/{identifier}"
    response = client.open(
        route, method=method, json={"type": "personal", "configuration": {}}
    )
    assert response.status_code == (201 if method == "POST" else 200)
    assert response.json["result"]["uuid"] == identifier
    if method == "DELETE":
        discard.assert_called_once_with(identifier)
        save.assert_not_called()
    else:
        save.assert_called_once()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_private_draft_masked_secret_refusal(
    client: FlaskClient, full_api_access: None, mocker: MockerFixture, method: str
) -> None:
    """Invalid masked credentials return actionable validation errors and roll back."""
    message = "Re-enter the credential before connecting."
    mocker.patch(
        "superset.semantic_layers.drafts.save_draft",
        side_effect=SemanticLayerInvalidError(message),
    )
    rollback = mocker.patch("superset.semantic_layers.api.db.session.rollback")
    route = "/api/v1/semantic_layer/drafts"
    if method == "PUT":
        route += f"/{uuid_lib.uuid4()}"
    response = client.open(
        route, method=method, json={"type": "personal", "configuration": {}}
    )
    assert response.status_code == 400
    assert response.json["message"] == message
    rollback.assert_called_once()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    "endpoint",
    [
        "draft",
        "draft-unknown",
        "actions",
        "actions/oauth2",
        "actions/unknown",
        "oauth2/oauth2",
        "oauth2/unknown",
    ],
)
def test_standard_oauth_action_routes(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    mocker: MockerFixture,
    endpoint: str,
) -> None:
    """Standard OAuth uses the host flow and rejects provider-specific action IDs."""
    from superset_core.semantic_layers.oauth2 import OAuth2Config

    layer, provider = action_provider
    provider.get_oauth2_config.return_value = OAuth2Config(
        authorization_url="https://issuer.example/authorize",
        token_url="https://issuer.example/token",  # noqa: S106
        client_id="client",
        resource_origins=("https://api.example",),
    )
    mocker.patch("superset.semantic_layers.drafts.load_draft", return_value=layer)
    start = mocker.patch(
        "superset.semantic_layers.oauth2_client.start_authorization",
        return_value="https://issuer.example/authorize",
    )
    mocker.patch(
        "superset.semantic_layers.oauth2_client.configuration_actions",
        return_value=[
            SemanticLayerAction(
                id="oauth2", label="Connect", status="required", required=True
            )
        ],
    )
    identifier = str(uuid_lib.uuid4())
    tab_id = str(uuid_lib.uuid4())
    if endpoint.startswith("draft"):
        action = "unknown" if endpoint.endswith("unknown") else "oauth2"
        route = f"/api/v1/semantic_layer/drafts/{identifier}/actions/{action}"
    else:
        route = f"/api/v1/semantic_layer/{identifier}/{endpoint}?tab_id={tab_id}"
    method = (
        "GET" if endpoint == "actions" or endpoint.startswith("oauth2/") else "POST"
    )
    response = client.open(route, method=method)
    expected = (
        400
        if endpoint.endswith("unknown")
        else 302
        if endpoint.startswith("oauth2/")
        else 200
    )
    assert response.status_code == expected
    if expected == 400 or endpoint == "actions":
        start.assert_not_called()
    else:
        start.assert_called_once()
    provider.execute_configuration_action.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    "case",
    ["draft", "saved", "denied", "error", "no-code", "invalid-state", "transport"],
)
def test_host_oauth_callback_routes(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    mocker: MockerFixture,
    case: str,
) -> None:
    """Callbacks consume state, recheck access, and conceal provider errors/tokens."""
    from flask import Response

    layer, _ = action_provider
    resource, tab_id = str(uuid_lib.uuid4()), str(uuid_lib.uuid4())
    consume = mocker.patch(
        "superset.semantic_layers.oauth2_client.consume_attempt",
        return_value={"resource": resource},
    )
    finish = mocker.patch(
        "superset.semantic_layers.oauth2_client.finish_authorization",
        return_value=tab_id,
    )
    mocker.patch("superset.semantic_layers.drafts.load_draft", return_value=layer)
    mocker.patch.object(
        SemanticLayerRestApi, "_action_layer", return_value=(layer, None)
    )
    if case == "draft":
        mocker.patch(
            "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid",
            return_value=None,
        )
    elif case == "denied":
        mocker.patch.object(
            SemanticLayerRestApi,
            "_action_layer",
            return_value=(None, Response(status=403)),
        )
    elif case == "invalid-state":
        consume.side_effect = ValueError("Invalid state")
    elif case == "transport":
        finish.side_effect = ProviderRequestError(ProviderRequestFailure.TIMEOUT)
    code = "private-code-sentinel"
    provider_error = "private-provider-error-sentinel"
    params = {"state": "one-use", "code": code}
    if case == "error":
        params["error"] = provider_error
    elif case == "no-code":
        del params["code"]
    response = client.get("/api/v1/semantic_layer/oauth2/callback", query_string=params)
    consume.assert_called_once_with("one-use")
    if case in {"denied", "invalid-state", "error", "no-code"}:
        finish.assert_not_called()
    else:
        finish.assert_called_once()
        assert finish.call_args.args[-1] == code
    assert response.status_code == (
        302 if case in {"draft", "saved"} else 403 if case == "denied" else 400
    )
    if response.status_code == 302:
        assert response.location.endswith(f"/oauth2/complete/{tab_id}")
    else:
        assert code not in response.text
        assert provider_error not in response.text


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    "failure", ["draft-type", "identifier-type", "configuration-type", "unmask"]
)
def test_schema_credential_binding_rejects_malformed_inputs(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    mocker: MockerFixture,
    failure: str,
) -> None:
    """Schema discovery refuses malformed or mismatched credential-resource bindings."""
    layer, provider = action_provider
    mocker.patch("superset.semantic_layers.drafts.require_manager", return_value=42)
    mocker.patch(
        "superset.commands.utils.current_user_can_modify_object", return_value=True
    )
    unmask = mocker.patch(
        "superset.commands.semantic_layer.update.unmask_stored_configuration",
        return_value={},
    )
    body: dict[str, Any] = {
        "type": "personal",
        "configuration": {},
        "semantic_layer_uuid": str(uuid_lib.uuid4()),
    }
    if failure == "draft-type":
        body = {"type": "personal", "draft_uuid": str(uuid_lib.uuid4())}
        mocker.patch(
            "superset.semantic_layers.drafts.load_draft",
            return_value=MagicMock(type="other"),
        )
    elif failure == "identifier-type":
        body["semantic_layer_uuid"] = 42
    elif failure == "configuration-type":
        body["configuration"] = []
    else:
        unmask.side_effect = SemanticLayerInvalidError("invalid")
    response = client.post("/api/v1/semantic_layer/schema/configuration", json=body)
    assert response.status_code == 400
    provider.get_configuration_schema.assert_not_called()


@SEMANTIC_LAYERS_APP
def test_configuration_schema_with_partial_config(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /schema/configuration enriches schema with partial config."""
    mock_config_obj = MagicMock()

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.configuration_class.model_json_schema.return_value = {
        "type": "object",
        "properties": {"account": {"type": "string"}},
    }
    mock_cls.configuration_class.model_validate.return_value = mock_config_obj
    mock_cls.get_configuration_schema.return_value = {
        "type": "object",
        "properties": {"database": {"enum": ["db1", "db2"]}},
    }

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )
    mocker.patch(
        "superset.semantic_layers.api.security_manager.can_access",
        return_value=True,
    )

    response = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "snowflake", "configuration": {"account": "test"}},
    )

    assert response.status_code == 200
    mock_cls.get_configuration_schema.assert_called_once_with(
        mock_config_obj, transport=ANY, readiness=ANY
    )


@SEMANTIC_LAYERS_APP
def test_configuration_schema_read_only_user_gets_static_schema(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Without write access the submitted configuration is not used at all."""
    mock_cls: MagicMock = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_configuration_schema.return_value = {"type": "object"}

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"metricflow": mock_cls},
        clear=True,
    )
    can_access: MagicMock = mocker.patch(
        "superset.semantic_layers.api.security_manager.can_access",
        side_effect=lambda permission, view: permission != "can_write",
    )

    response: TestResponse = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "metricflow", "configuration": {"admin_host": "example"}},
    )

    assert response.status_code == 200
    assert response.json["result"] == {"type": "object"}
    can_access.assert_any_call("can_write", "SemanticLayer")
    mock_cls.configuration_class.model_validate.assert_not_called()
    mock_cls.get_configuration_schema.assert_called_once_with(
        None, transport=ANY, readiness=ANY
    )


@SEMANTIC_LAYERS_APP
def test_configuration_schema_writer_gets_enriched_schema(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """With write access the submitted configuration enriches the schema."""
    mock_config_obj: MagicMock = MagicMock()
    mock_cls: MagicMock = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.configuration_class.model_json_schema.return_value = {"properties": {}}
    mock_cls.configuration_class.model_validate.return_value = mock_config_obj
    mock_cls.get_configuration_schema.return_value = {
        "type": "object",
        "properties": {"account": {"enum": ["a1"]}},
    }

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"metricflow": mock_cls},
        clear=True,
    )
    can_access: MagicMock = mocker.patch(
        "superset.semantic_layers.api.security_manager.can_access",
        return_value=True,
    )

    response: TestResponse = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "metricflow", "configuration": {"admin_host": "example"}},
    )

    assert response.status_code == 200
    assert response.json["result"]["properties"] == {"account": {"enum": ["a1"]}}
    can_access.assert_any_call("can_write", "SemanticLayer")
    mock_cls.get_configuration_schema.assert_called_once_with(
        mock_config_obj, transport=ANY, readiness=ANY
    )


@SEMANTIC_LAYERS_APP
def test_configuration_schema_with_invalid_partial_config(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test /schema/configuration returns schema when partial config fails."""
    from pydantic import ValidationError as PydanticValidationError

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.configuration_class.model_json_schema.return_value = {
        "type": "object",
        "properties": {},
    }
    mock_cls.configuration_class.model_validate.side_effect = (
        PydanticValidationError.from_exception_data(
            title="test",
            line_errors=[],
        )
    )
    mock_cls.get_configuration_schema.return_value = {"type": "object"}

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    response = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "snowflake", "configuration": {"bad": "data"}},
    )

    assert response.status_code == 200
    mock_cls.get_configuration_schema.assert_called_once_with(
        None, transport=ANY, readiness=ANY
    )


@SEMANTIC_LAYERS_APP
def test_configuration_schema_unknown_type(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /schema/configuration returns 400 for unknown type."""
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {},
        clear=True,
    )

    response = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "nonexistent"},
    )

    assert response.status_code == 400


@SEMANTIC_LAYERS_APP
def test_runtime_schema(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/schema/runtime returns runtime schema."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer = MagicMock()
    mock_layer.type = "snowflake"
    mock_layer.configuration = '{"account": "test"}'
    mock_layer.implementation.configuration = {"account": "test"}

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_runtime_schema.return_value = {"type": "object"}

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/schema/runtime",
        json={"runtime_data": {"database": "mydb"}},
    )

    assert response.status_code == 200
    assert response.json["result"] == {"type": "object"}
    mock_cls.get_runtime_schema.assert_called_once_with(
        {"account": "test"}, {"database": "mydb"}, transport=ANY, readiness=ANY
    )


@SEMANTIC_LAYERS_APP
def test_runtime_schema_no_body(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/schema/runtime works without a request body."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer = MagicMock()
    mock_layer.type = "snowflake"
    mock_layer.configuration = '{"account": "test"}'
    mock_layer.implementation.configuration = {"account": "test"}

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_runtime_schema.return_value = {"type": "object"}

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/schema/runtime",
    )

    assert response.status_code == 200
    mock_cls.get_runtime_schema.assert_called_once_with(
        {"account": "test"}, None, transport=ANY, readiness=ANY
    )


@SEMANTIC_LAYERS_APP
def test_runtime_schema_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/schema/runtime returns 404 when layer not found."""
    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = None

    response = client.post(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/schema/runtime",
    )

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_runtime_schema_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/schema/runtime returns 403 when access is denied."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer = MagicMock()
    mock_layer.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            message="You don't have access to this semantic layer.",
            level=ErrorLevel.ERROR,
        )
    )

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/schema/runtime",
    )

    assert response.status_code == 403
    mock_layer.raise_for_access.assert_called_once()


@SEMANTIC_LAYERS_APP
def test_runtime_schema_unknown_type(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/schema/runtime returns 400 for unknown type."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer = MagicMock()
    mock_layer.type = "unknown_type"

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {},
        clear=True,
    )

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/schema/runtime",
    )

    assert response.status_code == 400
    assert "Unknown type" in response.json["message"]


@SEMANTIC_LAYERS_APP
def test_runtime_schema_exception(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log safe failure locations without provider text or response changes."""
    caplog.set_level("DEBUG", logger="superset.semantic_layers.exceptions")
    test_uuid: str = str(uuid_lib.uuid4())
    mock_layer: MagicMock = MagicMock()
    mock_layer.type = "snowflake"
    mock_layer.configuration = '{"account": "test"}'
    mock_layer.implementation.configuration = {"account": "test"}

    mock_dao: MagicMock = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    mock_cls: MagicMock = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_runtime_schema.side_effect = ValueError("provider-private-detail")

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    response: TestResponse = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/schema/runtime",
    )

    assert response.status_code == 400
    assert response.json["message"] == "Unable to fetch semantic layer runtime schema."
    assert "provider-private-detail" not in response.get_data(as_text=True)
    assert "error=ValueError" in caplog.text
    assert "in runtime_schema" in caplog.text
    assert "provider-private-detail" not in caplog.text


@pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": False}}],
    indirect=True,
)
def test_runtime_schema_flag_off_returns_404(
    client: Any,
    full_api_access: None,
) -> None:
    response = client.post(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/schema/runtime",
    )
    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("with_draft", [False, True])
def test_post_semantic_layer(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    with_draft: bool,
) -> None:
    """Test POST / creates a semantic layer."""
    test_uuid = uuid_lib.uuid4()
    new_model = MagicMock()
    new_model.uuid = test_uuid

    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticLayerCommand",
    )
    mock_command.return_value.run.return_value = new_model

    payload: dict[str, Any] = {
        "name": "My Layer",
        "type": "snowflake",
        "configuration": {"account": "test"},
    }
    draft_uuid = uuid_lib.uuid4()
    if with_draft:
        payload["draft_uuid"] = str(draft_uuid)
    response = client.post("/api/v1/semantic_layer/", json=payload)

    assert response.status_code == 201
    assert response.json["result"]["uuid"] == str(test_uuid)
    expected = {**payload, "draft_uuid": draft_uuid} if with_draft else payload
    mock_command.assert_called_once_with(expected)


@SEMANTIC_LAYERS_APP
def test_post_semantic_layer_invalid(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / returns 422 when validation fails."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerInvalidError(
        "Unknown type: bad"
    )

    payload = {
        "name": "My Layer",
        "type": "bad",
        "configuration": {},
    }
    response = client.post("/api/v1/semantic_layer/", json=payload)

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
def test_post_semantic_layer_create_failed(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / returns 422 when creation fails."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerCreateFailedError()

    payload = {
        "name": "My Layer",
        "type": "snowflake",
        "configuration": {"account": "test"},
    }
    response = client.post("/api/v1/semantic_layer/", json=payload)

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
def test_post_semantic_layer_missing_required_fields(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / returns 400 when required fields are missing."""
    mocker.patch(
        "superset.semantic_layers.api.CreateSemanticLayerCommand",
    )

    response = client.post(
        "/api/v1/semantic_layer/",
        json={"name": "Only name"},
    )

    assert response.status_code == 400


@SEMANTIC_LAYERS_APP
def test_put_semantic_layer(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT /<uuid> updates a semantic layer."""
    test_uuid = uuid_lib.uuid4()
    changed_model = MagicMock()
    changed_model.uuid = test_uuid

    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticLayerCommand",
    )
    mock_command.return_value.run.return_value = changed_model

    payload = {"name": "Updated Name"}
    response = client.put(
        f"/api/v1/semantic_layer/{test_uuid}",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json["result"]["uuid"] == str(test_uuid)
    mock_command.assert_called_once_with(str(test_uuid), payload)


@SEMANTIC_LAYERS_APP
def test_put_semantic_layer_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT /<uuid> returns 404 when layer not found."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerNotFoundError()

    response = client.put(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}",
        json={"name": "New"},
    )

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_put_semantic_layer_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT /<uuid> returns 403 when the caller is not an editor."""

    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerForbiddenError()

    response = client.put(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}",
        json={"name": "New"},
    )

    assert response.status_code == 403


@SEMANTIC_LAYERS_APP
def test_put_semantic_layer_invalid(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT /<uuid> returns 422 when validation fails."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerInvalidError(
        "Name already exists"
    )

    response = client.put(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}",
        json={"name": "Duplicate"},
    )

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
def test_put_semantic_layer_update_failed(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test PUT /<uuid> returns 422 when update fails."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.UpdateSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerUpdateFailedError()

    response = client.put(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}",
        json={"name": "Test"},
    )

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
def test_put_semantic_layer_validation_error(
    client: Any,
    full_api_access: None,
) -> None:
    """Test PUT /<uuid> returns 400 when payload fails schema validation."""
    response = client.put(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}",
        json={"cache_timeout": "not_a_number"},
    )

    assert response.status_code == 400


@SEMANTIC_LAYERS_APP
def test_delete_semantic_layer(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE /<uuid> deletes a semantic layer."""
    test_uuid = str(uuid_lib.uuid4())
    mock_command = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticLayerCommand",
    )
    mock_command.return_value.run.return_value = None

    response = client.delete(f"/api/v1/semantic_layer/{test_uuid}")

    assert response.status_code == 200
    mock_command.assert_called_once_with(test_uuid)


@SEMANTIC_LAYERS_APP
def test_delete_semantic_layer_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE /<uuid> returns 404 when layer not found."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerNotFoundError()

    response = client.delete(f"/api/v1/semantic_layer/{uuid_lib.uuid4()}")

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_delete_semantic_layer_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE /<uuid> returns 403 when the caller is not an editor."""

    mock_command = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerForbiddenError()

    response = client.delete(f"/api/v1/semantic_layer/{uuid_lib.uuid4()}")

    assert response.status_code == 403


@SEMANTIC_LAYERS_APP
def test_delete_semantic_layer_with_views_is_refused(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A layer that still contains views is refused with the reason as a 422."""
    from superset.commands.semantic_layer.exceptions import (
        SemanticLayerDeleteViewsExistFailedError,
    )

    mock_command: MagicMock = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = (
        SemanticLayerDeleteViewsExistFailedError(3)
    )
    logger: MagicMock = mocker.patch("superset.semantic_layers.api.logger")

    response: TestResponse = client.delete(f"/api/v1/semantic_layer/{uuid_lib.uuid4()}")

    assert response.status_code == 422
    assert response.json == {
        "message": "This semantic layer still contains 3 semantic views. "
        "Delete them before deleting the semantic layer."
    }
    logger.error.assert_not_called()


def test_semantic_layer_delete_openapi_has_no_conflict() -> None:
    """A layer delete is refused while views exist, so it never returns 409."""
    api: SemanticLayerRestApi = object.__new__(SemanticLayerRestApi)
    operations: dict[str, Any] = {}
    api.operation_helper(
        path="/api/v1/semantic_layer/delete",
        operations=operations,
        methods=["DELETE"],
        func=api.delete,
    )
    responses: dict[Any, Any] = operations["delete"]["responses"]
    assert 409 not in responses
    assert "409" not in responses
    assert "semantic views" in responses[422]["description"]


@SEMANTIC_LAYERS_APP
def test_delete_semantic_layer_failed(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE /<uuid> returns 422 when deletion fails."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticLayerCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerDeleteFailedError()

    response = client.delete(f"/api/v1/semantic_layer/{uuid_lib.uuid4()}")

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    ("path", "command"),
    [
        ("/api/v1/semantic_view/1", "DeleteSemanticViewCommand"),
        ("/api/v1/semantic_view/?q=(1,2)", "BulkDeleteSemanticViewCommand"),
    ],
)
def test_semantic_delete_reports_dependents_as_conflict(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    path: str,
    command: str,
) -> None:
    """Every REST delete entry point returns the bounded conflict details."""
    import prison as rison_lib

    dependent: dict[str, str | int] = {
        "type": "chart",
        "id": 7,
        "name": "Revenue",
    }
    mock_command: MagicMock = mocker.patch(f"superset.semantic_layers.api.{command}")
    bulk: bool = command == "BulkDeleteSemanticViewCommand"
    mock_command.return_value.run.side_effect = SemanticDeleteDependentsError(
        25, [dependent], 24, 3, [2] if bulk else None
    )

    blocked_views: list[SemanticDeleteBlockerDetails] = [
        {
            "id": 2,
            "total": 25,
            "dependents": [dependent],
            "inaccessible_count": 24,
            "archived_count": 3,
        }
    ]
    mock_command.return_value.run.side_effect.blocked_views = blocked_views

    request_path: str = (
        f"/api/v1/semantic_view/?q={rison_lib.dumps([1, 2])}"
        if command == "BulkDeleteSemanticViewCommand"
        else path
    )
    response: TestResponse = client.delete(request_path)

    assert response.status_code == 409
    assert response.json["archived_count"] == 3
    assert response.json["total"] == 25
    assert response.json["dependents"] == [dependent]
    assert response.json["inaccessible_count"] == 24
    # Only bulk deletes name which selected views are blocked.
    assert response.json.get("blocked_view_ids") == ([2] if bulk else None)
    assert response.json.get("blocked_views") == (blocked_views if bulk else None)
    assert response.json["message"] == (
        "Semantic source is used by 25 dependent assets and cannot be deleted. "
        "Remove or repoint these assets before deleting the semantic source. "
        "3 dependent assets are archived. "
        "Go to Recently Archived to restore and repoint archived assets, "
        "or delete them permanently, or ask an admin for help."
    )


@pytest.mark.parametrize(
    ("api_class", "method"),
    [
        (SemanticViewRestApi, "delete"),
        (SemanticViewRestApi, "bulk_delete"),
    ],
)
def test_semantic_delete_openapi_conflict_schema(
    api_class: type[SemanticViewRestApi], method: str
) -> None:
    """The generated operation documents every field in the 409 response."""
    api: SemanticViewRestApi = object.__new__(api_class)
    operations: dict[str, Any] = {}
    api.operation_helper(
        path="/api/v1/semantic_source/delete",
        operations=operations,
        methods=["DELETE"],
        func=getattr(api, method),
    )
    schema: dict[str, Any] = operations["delete"]["responses"][409]["content"][
        "application/json"
    ]["schema"]
    assert set(schema["required"]) == {
        "message",
        "total",
        "dependents",
        "inaccessible_count",
        "archived_count",
    }
    assert schema["properties"]["dependents"]["maxItems"] == 20
    assert schema["properties"]["dependents"]["items"]["properties"]["type"][
        "enum"
    ] == ["chart", "dashboard", "alert", "report"]


@SEMANTIC_LAYERS_APP
def test_get_list_semantic_layers(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET / returns list of semantic layers."""
    layer1 = MagicMock()
    layer1.uuid = uuid_lib.uuid4()
    layer1.name = "Layer 1"
    layer1.description = "First"
    layer1.type = "snowflake"
    layer1.cache_timeout = None
    layer1.configuration = "{}"
    layer1.changed_on_delta_humanized.return_value = "1 day ago"

    layer2 = MagicMock()
    layer2.uuid = uuid_lib.uuid4()
    layer2.name = "Layer 2"
    layer2.description = None
    layer2.type = "snowflake"
    layer2.cache_timeout = 300
    layer2.configuration = '{"account": "test"}'
    layer2.changed_on_delta_humanized.return_value = "2 hours ago"

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {
            "snowflake": MagicMock(
                get_configuration_schema=lambda *, transport, readiness: {
                    "properties": {}
                }
            )
        },
        clear=True,
    )
    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_all.return_value = [layer1, layer2]

    response = client.get("/api/v1/semantic_layer/")

    assert response.status_code == 200
    result = response.json["result"]
    assert len(result) == 2
    assert result[0]["name"] == "Layer 1"
    assert result[1]["name"] == "Layer 2"
    assert result[1]["cache_timeout"] == 300
    assert result[1]["configuration"] == {"account": "test"}


@SEMANTIC_LAYERS_APP
def test_get_list_semantic_layers_empty(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET / returns empty list when no layers exist."""
    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_all.return_value = []

    response = client.get("/api/v1/semantic_layer/")

    assert response.status_code == 200
    assert response.json["result"] == []


@pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": False}}],
    indirect=True,
)
def test_get_list_semantic_layers_flag_off_returns_404(
    client: Any,
    full_api_access: None,
) -> None:
    response = client.get("/api/v1/semantic_layer/")
    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_get_semantic_layer(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /<uuid> returns a single semantic layer."""
    test_uuid = uuid_lib.uuid4()
    layer = MagicMock()
    layer.uuid = test_uuid
    layer.name = "My Layer"
    layer.description = "A layer"
    layer.type = "snowflake"
    layer.cache_timeout = 600
    layer.configuration = '{"account": "test"}'
    layer.changed_on_delta_humanized.return_value = "1 day ago"

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {
            "snowflake": MagicMock(
                get_configuration_schema=lambda *, transport, readiness: {
                    "properties": {}
                }
            )
        },
        clear=True,
    )
    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = layer

    response = client.get(f"/api/v1/semantic_layer/{test_uuid}")

    assert response.status_code == 200
    result = response.json["result"]
    assert result["uuid"] == str(test_uuid)
    assert result["name"] == "My Layer"
    assert result["type"] == "snowflake"
    assert result["cache_timeout"] == 600
    assert result["configuration"] == {"account": "test"}


@SEMANTIC_LAYERS_APP
def test_get_semantic_layer_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /<uuid> returns 404 when layer not found."""
    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = None

    response = client.get(f"/api/v1/semantic_layer/{uuid_lib.uuid4()}")

    assert response.status_code == 404


@pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": False}}],
    indirect=True,
)
def test_get_semantic_layer_flag_off_returns_404(
    client: Any,
    full_api_access: None,
) -> None:
    response = client.get(f"/api/v1/semantic_layer/{uuid_lib.uuid4()}")
    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_get_semantic_layer_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /<uuid> returns 403 when user lacks access to the layer."""
    test_uuid = uuid_lib.uuid4()
    layer = MagicMock()
    layer.uuid = test_uuid
    layer.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            message="You don't have access to this semantic layer.",
            level=ErrorLevel.ERROR,
        )
    )

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = layer

    response = client.get(f"/api/v1/semantic_layer/{test_uuid}")

    assert response.status_code == 403
    layer.raise_for_access.assert_called_once()


@SEMANTIC_LAYERS_APP
def test_serialize_layer_string_config(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test _serialize_layer handles string configuration (JSON)."""
    layer = MagicMock()
    layer.uuid = uuid_lib.uuid4()
    layer.name = "Layer"
    layer.description = None
    layer.type = "snowflake"
    layer.cache_timeout = None
    layer.configuration = '{"account": "test"}'
    layer.changed_on_delta_humanized.return_value = "1 day ago"

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {
            "snowflake": MagicMock(
                get_configuration_schema=lambda *, transport, readiness: {
                    "properties": {}
                }
            )
        },
        clear=True,
    )
    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = layer

    response = client.get(f"/api/v1/semantic_layer/{layer.uuid}")

    assert response.status_code == 200
    assert response.json["result"]["configuration"] == {"account": "test"}


@SEMANTIC_LAYERS_APP
def test_serialize_layer_dict_config(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test _serialize_layer handles dict configuration."""
    layer = MagicMock()
    layer.uuid = uuid_lib.uuid4()
    layer.name = "Layer"
    layer.description = None
    layer.type = "snowflake"
    layer.cache_timeout = None
    layer.configuration = {"account": "test"}
    layer.changed_on_delta_humanized.return_value = "1 day ago"

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {
            "snowflake": MagicMock(
                get_configuration_schema=lambda *, transport, readiness: {
                    "properties": {}
                }
            )
        },
        clear=True,
    )
    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = layer

    response = client.get(f"/api/v1/semantic_layer/{layer.uuid}")

    assert response.status_code == 200
    assert response.json["result"]["configuration"] == {"account": "test"}


@SEMANTIC_LAYERS_APP
def test_serialize_layer_none_config(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test _serialize_layer handles None configuration."""
    layer = MagicMock()
    layer.uuid = uuid_lib.uuid4()
    layer.name = "Layer"
    layer.description = None
    layer.type = "snowflake"
    layer.cache_timeout = None
    layer.configuration = None
    layer.changed_on_delta_humanized.return_value = "1 day ago"

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = layer

    response = client.get(f"/api/v1/semantic_layer/{layer.uuid}")

    assert response.status_code == 200
    assert response.json["result"]["configuration"] == {}


def test_mask_configuration_redacts_write_only_fields(mocker: MockerFixture) -> None:
    """Test _mask_configuration redacts properties the schema marks writeOnly."""
    layer = MagicMock()
    layer.type = "snowflake"

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_configuration_schema.return_value = {
        "properties": {
            "account": {"type": "string"},
            "password": {"type": "string", "writeOnly": True},
        },
    }
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    result = _mask_configuration(layer, {"account": "test", "password": "hunter2"})

    assert result == {"account": "test", "password": PASSWORD_MASK}


def test_mask_configuration_skips_falsy_secret_values(
    mocker: MockerFixture,
) -> None:
    """Test _mask_configuration leaves an unset write-only field alone."""
    layer = MagicMock()
    layer.type = "snowflake"

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_configuration_schema.return_value = {
        "properties": {"password": {"type": "string", "writeOnly": True}},
    }
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    result = _mask_configuration(layer, {"password": ""})

    assert result == {"password": ""}


def test_mask_configuration_no_write_only_properties(mocker: MockerFixture) -> None:
    """Test _mask_configuration is a no-op when the schema has no writeOnly fields."""
    layer = MagicMock()
    layer.type = "snowflake"

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_configuration_schema.return_value = {
        "properties": {"account": {"type": "string"}},
    }
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    config = {"account": "test"}
    result = _mask_configuration(layer, config)

    # The recursive masker returns a (defensively copied) equal mapping when
    # nothing is marked secret, rather than the same object.
    assert result == config


def test_mask_configuration_no_registered_class(mocker: MockerFixture) -> None:
    """Test _mask_configuration fails closed when the type has no connector."""
    layer = MagicMock()
    layer.type = "unregistered"

    mocker.patch.dict("superset.semantic_layers.api.registry", {}, clear=True)

    config = {"account": "test", "password": "hunter2"}
    result = _mask_configuration(layer, config)

    assert result == {"account": PASSWORD_MASK, "password": PASSWORD_MASK}


def test_mask_configuration_schema_error(mocker: MockerFixture) -> None:
    """Test _mask_configuration fails closed if the schema can't load."""
    layer = MagicMock()
    layer.type = "snowflake"

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_configuration_schema.side_effect = ValueError("boom")
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    config = {"account": "test", "password": "hunter2"}
    result = _mask_configuration(layer, config)

    assert result == {"account": PASSWORD_MASK, "password": PASSWORD_MASK}


@SEMANTIC_LAYERS_APP
def test_get_semantic_layer_masks_write_only_configuration(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /<uuid> redacts write-only configuration fields."""
    layer = MagicMock()
    layer.uuid = uuid_lib.uuid4()
    layer.name = "Layer"
    layer.description = None
    layer.type = "snowflake"
    layer.cache_timeout = None
    layer.configuration = {"account": "test", "password": "hunter2"}
    layer.changed_on_delta_humanized.return_value = "1 day ago"

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = layer

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.get_configuration_schema.return_value = {
        "properties": {"password": {"type": "string", "writeOnly": True}},
    }
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    response = client.get(f"/api/v1/semantic_layer/{layer.uuid}")

    assert response.status_code == 200
    configuration = response.json["result"]["configuration"]
    assert configuration["account"] == "test"
    assert configuration["password"] == PASSWORD_MASK


def test_infer_discriminators_injects_discriminator() -> None:
    """Test _infer_discriminators injects discriminator values."""
    from superset.semantic_layers.api import _infer_discriminators

    schema = {
        "$defs": {
            "VariantA": {"required": ["disc", "field_a"]},
        },
        "properties": {
            "auth": {
                "discriminator": {
                    "propertyName": "disc",
                    "mapping": {"a": "#/$defs/VariantA"},
                },
            },
        },
    }
    data = {"auth": {"field_a": "value"}}
    result = _infer_discriminators(schema, data)
    assert result["auth"]["disc"] == "a"


def test_infer_discriminators_no_match() -> None:
    """Test _infer_discriminators returns data unchanged when no match."""
    from superset.semantic_layers.api import _infer_discriminators

    schema = {
        "$defs": {
            "VariantA": {"required": ["disc", "field_a"]},
        },
        "properties": {
            "auth": {
                "discriminator": {
                    "propertyName": "disc",
                    "mapping": {"a": "#/$defs/VariantA"},
                },
            },
        },
    }
    data = {"auth": {"other": "value"}}
    result = _infer_discriminators(schema, data)
    assert "disc" not in result["auth"]


def test_infer_discriminators_skips_non_dict() -> None:
    """Test _infer_discriminators skips non-dict values."""
    from superset.semantic_layers.api import _infer_discriminators

    schema = {
        "$defs": {},
        "properties": {"auth": {"discriminator": {"propertyName": "disc"}}},
    }
    data = {"auth": "a string"}
    result = _infer_discriminators(schema, data)
    assert result == data


def test_infer_discriminators_skips_if_discriminator_present() -> None:
    """Test _infer_discriminators skips when discriminator already set."""
    from superset.semantic_layers.api import _infer_discriminators

    schema = {
        "$defs": {},
        "properties": {
            "auth": {
                "discriminator": {
                    "propertyName": "disc",
                    "mapping": {"a": "#/$defs/VariantA"},
                },
            },
        },
    }
    data = {"auth": {"disc": "a", "field_a": "value"}}
    result = _infer_discriminators(schema, data)
    assert result["auth"]["disc"] == "a"


def test_infer_discriminators_no_discriminator() -> None:
    """Test _infer_discriminators skips properties without discriminator."""
    from superset.semantic_layers.api import _infer_discriminators

    schema = {
        "$defs": {},
        "properties": {"auth": {"type": "object"}},
    }
    data = {"auth": {"key": "val"}}
    result = _infer_discriminators(schema, data)
    assert result == data


def test_parse_partial_config_strict_success() -> None:
    """Test _parse_partial_config returns config on strict validation."""
    from superset.semantic_layers.api import _parse_partial_config

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.configuration_class.model_json_schema.return_value = {
        "properties": {},
    }
    validated = MagicMock()
    mock_cls.configuration_class.model_validate.return_value = validated

    result = _parse_partial_config(mock_cls, {"key": "val"})
    assert result == validated


def test_parse_partial_config_falls_back_to_partial() -> None:
    """Test _parse_partial_config falls back to partial validation."""
    from pydantic import ValidationError as PydanticValidationError

    from superset.semantic_layers.api import _parse_partial_config

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.configuration_class.model_json_schema.return_value = {
        "properties": {},
    }
    partial_result = MagicMock()
    mock_cls.configuration_class.model_validate.side_effect = [
        PydanticValidationError.from_exception_data(title="test", line_errors=[]),
        partial_result,
    ]

    result = _parse_partial_config(mock_cls, {"key": "val"})
    assert result == partial_result


def test_parse_partial_config_returns_none_on_failure() -> None:
    """Test _parse_partial_config returns None when all validation fails."""
    from pydantic import ValidationError as PydanticValidationError

    from superset.semantic_layers.api import _parse_partial_config

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.configuration_class.model_json_schema.return_value = {
        "properties": {},
    }
    err = PydanticValidationError.from_exception_data(title="test", line_errors=[])
    mock_cls.configuration_class.model_validate.side_effect = err

    result = _parse_partial_config(mock_cls, {"key": "val"})
    assert result is None


@SEMANTIC_LAYERS_APP
def test_configuration_schema_enrichment_error_fallback(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test configuration_schema falls back when enrichment raises."""
    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.configuration_class.model_json_schema.return_value = {
        "properties": {},
    }
    mock_cls.configuration_class.model_validate.return_value = MagicMock()
    mock_cls.get_configuration_schema.side_effect = [
        RuntimeError("connection failed"),
        {"type": "object"},
    ]

    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )
    mocker.patch(
        "superset.semantic_layers.api.security_manager.can_access",
        return_value=True,
    )

    response = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "snowflake", "configuration": {"account": "test"}},
    )

    assert response.status_code == 200
    assert response.json["result"] == {"type": "object"}
    # The warning is a stable, user-friendly message; the exception detail
    # only goes to the server log.
    assert response.json["warning"] == (
        "Could not load metadata for this configuration; "
        "showing the default form. See the server logs for details."
    )
    assert mock_cls.get_configuration_schema.call_count == 2


@SEMANTIC_LAYERS_APP
def test_connections_list(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /connections/ returns combined database and layer list."""
    from datetime import datetime

    mock_db = MagicMock()
    mock_db.id = 1
    mock_db.uuid = uuid_lib.uuid4()
    mock_db.database_name = "PostgreSQL"
    mock_db.backend = "postgresql"
    mock_db.engine_information = {"oauth2_enabled": False}
    mock_db.allow_run_async = False
    mock_db.allow_dml = False
    mock_db.allow_file_upload = False
    mock_db.expose_in_sqllab = True
    mock_db.changed_on = datetime(2026, 1, 1)
    mock_db.changed_on_delta_humanized.return_value = "1 month ago"
    mock_db.changed_by = None

    mock_layer = MagicMock()
    mock_layer.uuid = uuid_lib.uuid4()
    mock_layer.name = "My Layer"
    mock_layer.type = "snowflake"
    mock_layer.description = "A layer"
    mock_layer.cache_timeout = None
    mock_layer.changed_on = datetime(2026, 2, 1)
    mock_layer.changed_on_delta_humanized.return_value = "1 day ago"
    mock_layer.changed_by = None

    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    db_query = MagicMock()
    db_query.options.return_value = db_query
    db_query.all.return_value = [mock_db]
    db_query.filter.return_value = db_query
    sl_query = MagicMock()
    sl_query.options.return_value = sl_query
    sl_query.all.return_value = [mock_layer]
    sl_query.filter.return_value = sl_query
    mock_db_session.query.side_effect = [db_query, sl_query]

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.name = "Snowflake"
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=True,
    )

    response = client.get("/api/v1/semantic_layer/connections/")

    assert response.status_code == 200
    database_rows = [
        row for row in response.json["result"] if row["source_type"] == "database"
    ]
    assert database_rows[0]["engine_information"] == {"oauth2_enabled": False}
    assert response.json["count"] == 2
    result = response.json["result"]
    assert len(result) == 2


def _connections_db_query_mock(mocker: MockerFixture) -> MagicMock:
    """Wire ``db.session`` for the database branch of /connections and enable
    the ``SEMANTIC_LAYERS`` feature flag (both are needed to reach the branch).

    Returns the mock database query so a test can assert whether the access
    filter was applied to it.
    """
    mock_db_session: MagicMock = mocker.patch("superset.semantic_layers.api.db.session")
    db_query: MagicMock = MagicMock()
    db_query.options.return_value = db_query
    db_query.filter.return_value = db_query
    db_query.all.return_value = []
    sl_query: MagicMock = MagicMock()
    sl_query.options.return_value = sl_query
    sl_query.filter.return_value = sl_query
    sl_query.all.return_value = []
    queries: dict[type[Database] | type[SemanticLayer], MagicMock] = {
        Database: db_query,
        SemanticLayer: sl_query,
    }

    def query_for_model(model: type[Database] | type[SemanticLayer]) -> MagicMock:
        return queries[model]

    mock_db_session.query.side_effect = query_for_model
    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled", return_value=True
    )
    return db_query


@SEMANTIC_LAYERS_APP
def test_connections_all_access_user_sees_all_databases(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A user with all-database access has the DB branch left unfiltered.

    With no name filter and full access, DatabaseFilter is a no-op, so no
    ``filter`` is applied to the database query -- the caller sees everything.
    """
    mocker.patch(
        "superset.databases.filters.security_manager.can_access_all_databases",
        return_value=True,
    )
    db_query: MagicMock = _connections_db_query_mock(mocker)

    response: TestResponse = client.get("/api/v1/semantic_layer/connections/")

    assert response.status_code == 200
    # No access predicate for a full-access caller (the default empty
    # EXTRA_DYNAMIC_QUERY_FILTERS also skips DatabaseFilter's dynamic block),
    # and no name filter was passed -- so no filter runs at all.
    db_query.filter.assert_not_called()


@SEMANTIC_LAYERS_APP
def test_connections_limited_user_access_filters_databases(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A user WITHOUT all-database access has the DB branch access-filtered.

    Reaching this ``can_read`` endpoint must not expose databases the caller
    cannot access. DatabaseFilter applies its access predicate to the database
    query -- the same scoping DatabaseRestApi uses. Reverting the fix (bare
    ``db.session.query(Database)``) makes this assertion fail.
    """
    mocker.patch(
        "superset.databases.filters.security_manager.can_access_all_databases",
        return_value=False,
    )
    perm_lookup: MagicMock = mocker.patch(
        "superset.databases.filters.security_manager.user_view_menu_names",
        return_value={"[example].(id:1)"},
    )
    mocker.patch(
        "superset.databases.filters.can_access_databases",
        return_value=set(),
    )
    db_query: MagicMock = _connections_db_query_mock(mocker)

    response: TestResponse = client.get("/api/v1/semantic_layer/connections/")

    assert response.status_code == 200
    db_query.filter.assert_called_once()
    # ...and it is the ACCESS predicate: DatabaseFilter consulted the caller's
    # database permissions to build it, not some incidental filter.
    perm_lookup.assert_called_once_with("database_access")


@SEMANTIC_LAYERS_APP
def test_connections_database_only(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /connections/ returns 404 when feature flag is disabled."""

    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=False,
    )

    response = client.get("/api/v1/semantic_layer/connections/")

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_connections_name_filter(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /connections/ with name filter."""
    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    db_query = MagicMock()
    db_query.options.return_value = db_query
    db_query.all.return_value = []
    db_query.filter.return_value = db_query
    sl_query = MagicMock()
    sl_query.options.return_value = sl_query
    sl_query.all.return_value = []
    sl_query.filter.return_value = sl_query
    mock_db_session.query.side_effect = [db_query, sl_query]

    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=True,
    )

    import prison as rison_lib

    q = rison_lib.dumps(
        {"filters": [{"col": "database_name", "opr": "ct", "value": "post"}]}
    )
    response = client.get(f"/api/v1/semantic_layer/connections/?q={q}")

    assert response.status_code == 200
    assert response.json["count"] == 0
    # Verify filter was applied to both queries
    db_query.filter.assert_called_once()
    sl_query.filter.assert_called_once()


@SEMANTIC_LAYERS_APP
def test_connections_sort_by_name(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /connections/ sorts by database_name."""
    from datetime import datetime

    mock_db = MagicMock()
    mock_db.id = 1
    mock_db.uuid = uuid_lib.uuid4()
    mock_db.database_name = "Zebra DB"
    mock_db.backend = "postgresql"
    mock_db.engine_information = {"oauth2_enabled": False}
    mock_db.allow_run_async = False
    mock_db.allow_dml = False
    mock_db.allow_file_upload = False
    mock_db.expose_in_sqllab = True
    mock_db.changed_on = datetime(2026, 1, 1)
    mock_db.changed_on_delta_humanized.return_value = "1 month ago"
    mock_db.changed_by = None

    mock_layer = MagicMock()
    mock_layer.uuid = uuid_lib.uuid4()
    mock_layer.name = "Alpha Layer"
    mock_layer.type = "snowflake"
    mock_layer.description = None
    mock_layer.cache_timeout = None
    mock_layer.changed_on = datetime(2026, 2, 1)
    mock_layer.changed_on_delta_humanized.return_value = "1 day ago"
    mock_layer.changed_by = None

    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    db_query = MagicMock()
    db_query.options.return_value = db_query
    db_query.all.return_value = [mock_db]
    sl_query = MagicMock()
    sl_query.options.return_value = sl_query
    sl_query.all.return_value = [mock_layer]
    mock_db_session.query.side_effect = [db_query, sl_query]

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.name = "Snowflake"
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=True,
    )

    import prison as rison_lib

    q = rison_lib.dumps({"order_column": "database_name", "order_direction": "asc"})
    response = client.get(f"/api/v1/semantic_layer/connections/?q={q}")

    assert response.status_code == 200
    database_rows = [
        row for row in response.json["result"] if row["source_type"] == "database"
    ]
    assert database_rows[0]["engine_information"] == {"oauth2_enabled": False}
    result = response.json["result"]
    assert result[0]["database_name"] == "Alpha Layer"
    assert result[1]["database_name"] == "Zebra DB"


@SEMANTIC_LAYERS_APP
def test_connections_source_type_filter(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /connections/ with source_type filter."""
    from datetime import datetime

    mock_db = MagicMock()
    mock_db.id = 1
    mock_db.uuid = uuid_lib.uuid4()
    mock_db.database_name = "PostgreSQL"
    mock_db.backend = "postgresql"
    mock_db.engine_information = {"oauth2_enabled": False}
    mock_db.allow_run_async = False
    mock_db.allow_dml = False
    mock_db.allow_file_upload = False
    mock_db.expose_in_sqllab = True
    mock_db.changed_on = datetime(2026, 1, 1)
    mock_db.changed_on_delta_humanized.return_value = "1 month ago"
    mock_db.changed_by = None

    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    db_query = MagicMock()
    db_query.options.return_value = db_query
    db_query.all.return_value = [mock_db]
    mock_db_session.query.return_value = db_query

    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=True,
    )

    import prison as rison_lib

    q = rison_lib.dumps(
        {"filters": [{"col": "source_type", "opr": "eq", "value": "database"}]}
    )
    response = client.get(f"/api/v1/semantic_layer/connections/?q={q}")

    assert response.status_code == 200
    database_rows = [
        row for row in response.json["result"] if row["source_type"] == "database"
    ]
    assert database_rows[0]["engine_information"] == {"oauth2_enabled": False}
    assert response.json["count"] == 1
    # Only one query call (for Database), not two
    mock_db_session.query.assert_called_once()


@SEMANTIC_LAYERS_APP
def test_connections_source_type_semantic_layer_only(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /connections/ with source_type=semantic_layer filter."""
    from datetime import datetime

    mock_layer = MagicMock()
    mock_layer.uuid = uuid_lib.uuid4()
    mock_layer.name = "My Layer"
    mock_layer.type = "snowflake"
    mock_layer.description = None
    mock_layer.cache_timeout = None
    mock_layer.changed_on = datetime(2026, 1, 1)
    mock_layer.changed_on_delta_humanized.return_value = "1 day ago"
    mock_layer.changed_by = None

    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    sl_query = MagicMock()
    sl_query.options.return_value = sl_query
    sl_query.all.return_value = [mock_layer]
    mock_db_session.query.return_value = sl_query

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.name = "Snowflake"
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=True,
    )

    import prison as rison_lib

    q = rison_lib.dumps(
        {
            "filters": [
                {"col": "source_type", "opr": "eq", "value": "semantic_layer"},
                {"col": "other_col", "opr": "eq", "value": "ignored"},
            ]
        }
    )
    response = client.get(f"/api/v1/semantic_layer/connections/?q={q}")

    assert response.status_code == 200
    assert response.json["count"] == 1
    result = response.json["result"][0]
    assert result["source_type"] == "semantic_layer"
    # Only one query (SemanticLayer), no Database query
    mock_db_session.query.assert_called_once()


@SEMANTIC_LAYERS_APP
def test_connections_semantic_layer_filters_by_perms(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /connections/ applies datasource_access perms to semantic layers."""
    from datetime import datetime

    mock_layer = MagicMock()
    mock_layer.uuid = uuid_lib.uuid4()
    mock_layer.name = "Restricted Layer"
    mock_layer.type = "snowflake"
    mock_layer.description = None
    mock_layer.cache_timeout = None
    mock_layer.changed_on = datetime(2026, 1, 1)
    mock_layer.changed_on_delta_humanized.return_value = "1 day ago"
    mock_layer.changed_by = None

    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    sl_query = MagicMock()
    sl_query.options.return_value = sl_query
    sl_query.filter.return_value = sl_query
    sl_query.all.return_value = [mock_layer]
    mock_db_session.query.return_value = sl_query

    mock_cls = MagicMock()
    mock_cls.get_oauth2_config.return_value = None
    mock_cls.name = "Snowflake"
    mocker.patch.dict(
        "superset.semantic_layers.api.registry",
        {"snowflake": mock_cls},
        clear=True,
    )

    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.semantic_layers.api.security_manager.can_access_all_datasources",
        return_value=False,
    )
    mocker.patch(
        "superset.semantic_layers.api.security_manager.user_view_menu_names",
        return_value=["[Restricted Layer]"],
    )

    import prison as rison_lib

    q = rison_lib.dumps(
        {
            "filters": [
                {"col": "source_type", "opr": "eq", "value": "semantic_layer"},
            ]
        }
    )
    response = client.get(f"/api/v1/semantic_layer/connections/?q={q}")

    assert response.status_code == 200
    assert response.json["count"] == 1
    sl_query.filter.assert_called()


# =============================================================================
# SemanticViewRestApi.post (bulk create) tests
# =============================================================================


@SEMANTIC_LAYERS_APP
def test_post_semantic_view_bulk_create(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / bulk creates semantic views."""
    new_model = MagicMock()
    new_model.uuid = uuid_lib.uuid4()
    new_model.name = "View 1"

    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )
    mock_command.return_value.run.return_value = new_model

    payload = {
        "views": [
            {
                "name": "View 1",
                "semantic_layer_uuid": str(uuid_lib.uuid4()),
                "configuration": {"database": "db1"},
            },
        ],
    }
    response = client.post("/api/v1/semantic_view/", json=payload)

    assert response.status_code == 201
    result = response.json["result"]
    assert len(result["created"]) == 1
    assert result["created"][0]["name"] == "View 1"


@SEMANTIC_LAYERS_APP
def test_post_semantic_view_empty_views(
    client: Any,
    full_api_access: None,
) -> None:
    """Test POST / returns 400 when no views provided."""
    response = client.post("/api/v1/semantic_view/", json={"views": []})

    assert response.status_code == 400


@SEMANTIC_LAYERS_APP
def test_post_semantic_view_validation_error(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / collects validation errors for individual views."""
    # Missing required field "semantic_layer_uuid"
    payload = {
        "views": [
            {"name": "Bad View"},
        ],
    }
    response = client.post("/api/v1/semantic_view/", json=payload)

    assert response.status_code == 422
    result = response.json["result"]
    assert len(result["errors"]) == 1
    assert result["errors"][0]["name"] == "Bad View"


@SEMANTIC_LAYERS_APP
def test_post_semantic_view_layer_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / collects layer-not-found errors."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticLayerNotFoundError()

    payload = {
        "views": [
            {
                "name": "View 1",
                "semantic_layer_uuid": str(uuid_lib.uuid4()),
                "configuration": {},
            },
        ],
    }
    response = client.post("/api/v1/semantic_view/", json=payload)

    assert response.status_code == 422
    result = response.json["result"]
    assert len(result["errors"]) == 1
    assert result["errors"][0]["error"] == "Semantic layer not found"


@SEMANTIC_LAYERS_APP
def test_post_semantic_view_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / collects forbidden errors instead of aborting the batch."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewForbiddenError()

    payload = {
        "views": [
            {
                "name": "View 1",
                "semantic_layer_uuid": str(uuid_lib.uuid4()),
                "configuration": {},
            },
        ],
    }
    response = client.post("/api/v1/semantic_view/", json=payload)

    assert response.status_code == 422
    result = response.json["result"]
    assert len(result["errors"]) == 1
    assert not result["created"]


@SEMANTIC_LAYERS_APP
def test_post_semantic_view_create_failed(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / collects create-failed errors."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewCreateFailedError()

    payload = {
        "views": [
            {
                "name": "View 1",
                "semantic_layer_uuid": str(uuid_lib.uuid4()),
                "configuration": {},
            },
        ],
    }
    response = client.post("/api/v1/semantic_view/", json=payload)

    assert response.status_code == 422
    result = response.json["result"]
    assert len(result["errors"]) == 1


@SEMANTIC_LAYERS_APP
def test_post_semantic_view_partial_success(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST / returns 201 with partial success (some created, some errors)."""
    new_model = MagicMock()
    new_model.uuid = uuid_lib.uuid4()
    new_model.name = "Good View"

    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = [
        new_model,
        SemanticLayerNotFoundError(),
    ]

    layer_uuid = str(uuid_lib.uuid4())
    payload = {
        "views": [
            {
                "name": "Good View",
                "semantic_layer_uuid": layer_uuid,
                "configuration": {},
            },
            {
                "name": "Bad View",
                "semantic_layer_uuid": layer_uuid,
                "configuration": {},
            },
        ],
    }
    response = client.post("/api/v1/semantic_view/", json=payload)

    assert response.status_code == 201
    result = response.json["result"]
    assert len(result["created"]) == 1
    assert len(result["errors"]) == 1


# =============================================================================
# SemanticViewRestApi.delete tests
# =============================================================================


@SEMANTIC_LAYERS_APP
def test_delete_semantic_view(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE /<pk> deletes a semantic view."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticViewCommand",
    )
    mock_command.return_value.run.return_value = None

    response = client.delete("/api/v1/semantic_view/1")

    assert response.status_code == 200
    mock_command.assert_called_once_with(1)


@SEMANTIC_LAYERS_APP
def test_delete_semantic_view_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE /<pk> returns 404 when view not found."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewNotFoundError()

    response = client.delete("/api/v1/semantic_view/999")

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_delete_semantic_view_failed(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE /<pk> returns 422 when deletion fails."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewDeleteFailedError()

    response = client.delete("/api/v1/semantic_view/1")

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
def test_delete_semantic_view_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE /<pk> returns 403 when user lacks ownership."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.DeleteSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewForbiddenError()

    response = client.delete("/api/v1/semantic_view/1")

    assert response.status_code == 403


def _bulk_views(count: int) -> dict[str, list[dict[str, Any]]]:
    layer_uuid = str(uuid_lib.uuid4())
    return {
        "views": [
            {"name": f"view_{i}", "semantic_layer_uuid": layer_uuid}
            for i in range(count)
        ]
    }


@pytest.mark.parametrize(
    "app",
    [
        {
            "FEATURE_FLAGS": {"SEMANTIC_LAYERS": True},
            "SEMANTIC_VIEW_BULK_CREATE_MAX_VIEWS": 2,
        }
    ],
    indirect=True,
)
def test_post_semantic_view_refuses_oversized_batch(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A batch over the configured cap is refused before any provider lookup."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )

    response: TestResponse = client.post("/api/v1/semantic_view/", json=_bulk_views(3))

    assert response.status_code == 400
    assert response.json is not None
    assert response.json["message"] == (
        "Too many views in one request: 3 provided, at most 2 allowed."
    )
    mock_command.assert_not_called()


@pytest.mark.parametrize(
    "app",
    [
        {
            "FEATURE_FLAGS": {"SEMANTIC_LAYERS": True},
            "SEMANTIC_VIEW_BULK_CREATE_MAX_VIEWS": 2,
        }
    ],
    indirect=True,
)
def test_post_semantic_view_accepts_batch_at_cap(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A batch exactly at the cap is processed."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )
    new_model = MagicMock()
    new_model.uuid = uuid_lib.uuid4()
    new_model.name = "view"
    mock_command.return_value.run.return_value = new_model

    response: TestResponse = client.post("/api/v1/semantic_view/", json=_bulk_views(2))

    assert response.status_code == 201
    assert mock_command.call_count == 2


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    "payload",
    [
        {"views": {"name": "orders"}},
        {"views": ["orders"]},
        {"views": [{"name": "orders"}, 1]},
    ],
)
def test_post_semantic_view_refuses_malformed_views(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    payload: Any,
) -> None:
    """``views`` must be a list of objects; anything else is refused unlooked-up."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )

    response: TestResponse = client.post("/api/v1/semantic_view/", json=payload)

    assert response.status_code == 400
    assert response.json is not None
    assert response.json["message"] == "Views must be a list of objects"
    mock_command.assert_not_called()


@pytest.mark.parametrize(
    "app",
    [
        {
            "FEATURE_FLAGS": {"SEMANTIC_LAYERS": True},
            "SEMANTIC_VIEW_BULK_CREATE_TIMEOUT": 10,
        }
    ],
    indirect=True,
)
def test_post_semantic_view_fails_remaining_views_after_deadline(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Views not started before the deadline fail with a typed timeout error."""
    clock = {"now": 0.0}
    mock_time = mocker.patch("superset.semantic_layers.api.time")
    mock_time.monotonic.side_effect = lambda: clock["now"]
    new_model = MagicMock()
    new_model.uuid = uuid_lib.uuid4()
    new_model.name = "view_0"

    def slow_lookup() -> MagicMock:
        # Land exactly on the deadline: a view starting then is not looked up.
        clock["now"] += 10.0
        return new_model

    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = slow_lookup
    log_warning = mocker.patch("superset.semantic_layers.api.logger.warning")

    response: TestResponse = client.post("/api/v1/semantic_view/", json=_bulk_views(3))

    assert response.status_code == 201
    assert response.json is not None
    result = response.json["result"]
    assert result["created"] == [{"uuid": str(new_model.uuid), "name": "view_0"}]
    timeout_message = (
        "Semantic view validation timed out before this view was checked. "
        "Retry it in a separate request."
    )
    assert result["errors"] == [
        {"name": "view_1", "error": timeout_message, "error_type": "TIMEOUT"},
        {"name": "view_2", "error": timeout_message, "error_type": "TIMEOUT"},
    ]
    assert mock_command.call_count == 1
    log_warning.assert_called_once()
    assert log_warning.call_args.args[1:] == (10, 2, 3)


@pytest.mark.parametrize(
    "app",
    [
        {
            "FEATURE_FLAGS": {"SEMANTIC_LAYERS": True},
            "SEMANTIC_VIEW_BULK_CREATE_TIMEOUT": 0,
        }
    ],
    indirect=True,
)
def test_post_semantic_view_all_views_timed_out(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """With no budget left, no lookup runs and the batch is unprocessable."""
    mock_command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand",
    )

    response: TestResponse = client.post("/api/v1/semantic_view/", json=_bulk_views(2))

    assert response.status_code == 422
    assert response.json is not None
    errors = response.json["result"]["errors"]
    assert [error["error_type"] for error in errors] == ["TIMEOUT", "TIMEOUT"]
    mock_command.assert_not_called()


@pytest.mark.parametrize(
    "app",
    [
        {
            "FEATURE_FLAGS": {"SEMANTIC_LAYERS": True},
            "SEMANTIC_VIEW_BULK_CREATE_TIMEOUT": 10,
        }
    ],
    indirect=True,
)
def test_post_semantic_view_retry_after_timeout_adds_remaining_views(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Resending a timed-out batch spends the budget only on views not yet added."""
    clock = {"now": 0.0}
    mock_time = mocker.patch("superset.semantic_layers.api.time")
    mock_time.monotonic.side_effect = lambda: clock["now"]

    def slow_lookup(name: str, configuration: dict[str, Any]) -> MagicMock:
        clock["now"] += 6.0
        return MagicMock()

    layer: MagicMock = MagicMock()
    layer.implementation.get_semantic_view.side_effect = slow_lookup
    mocker.patch(
        "superset.commands.semantic_layer.create.SemanticLayerDAO.find_by_uuid",
        return_value=layer,
    )
    mocker.patch(
        "superset.commands.semantic_layer.create.current_user_can_modify_object",
        return_value=True,
    )
    existing: set[str] = set()
    dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.create.SemanticViewDAO"
    )
    dao.validate_uniqueness.side_effect = lambda name, *_, **__: name not in existing
    dao.find_twin.return_value = None

    def create(attributes: dict[str, Any]) -> MagicMock:
        existing.add(attributes["name"])
        model = MagicMock()
        model.uuid = uuid_lib.uuid4()
        model.name = attributes["name"]
        return model

    dao.create.side_effect = create
    batch = _bulk_views(3)

    first: TestResponse = client.post("/api/v1/semantic_view/", json=batch)

    assert first.status_code == 201
    assert first.json is not None
    assert [view["name"] for view in first.json["result"]["created"]] == [
        "view_0",
        "view_1",
    ]
    assert [error["name"] for error in first.json["result"]["errors"]] == ["view_2"]

    retry: TestResponse = client.post("/api/v1/semantic_view/", json=batch)

    assert retry.status_code == 201
    assert retry.json is not None
    assert [view["name"] for view in retry.json["result"]["created"]] == ["view_2"]
    assert retry.json["result"]["errors"] == [
        {"name": name, "error": "Semantic view could not be created."}
        for name in ("view_0", "view_1")
    ]
    assert existing == {"view_0", "view_1", "view_2"}
    assert layer.implementation.get_semantic_view.call_count == 3


# =============================================================================
# SemanticViewRestApi.bulk_delete tests
# =============================================================================


@SEMANTIC_LAYERS_APP
def test_bulk_delete_semantic_view(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE / deletes multiple semantic views and returns a count message."""
    import prison as rison_lib

    mock_command = mocker.patch(
        "superset.semantic_layers.api.BulkDeleteSemanticViewCommand",
    )
    mock_command.return_value.run.return_value = None

    q = rison_lib.dumps([1, 2, 3])
    response = client.delete(f"/api/v1/semantic_view/?q={q}")

    assert response.status_code == 200
    assert "3" in response.json["message"]
    mock_command.assert_called_once_with([1, 2, 3])


@SEMANTIC_LAYERS_APP
def test_bulk_delete_semantic_view_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE / returns 404 when any id is missing."""
    import prison as rison_lib

    mock_command = mocker.patch(
        "superset.semantic_layers.api.BulkDeleteSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewNotFoundError()

    q = rison_lib.dumps([1, 999])
    response = client.delete(f"/api/v1/semantic_view/?q={q}")

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_bulk_delete_semantic_view_failed(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE / returns 422 when deletion fails."""
    import prison as rison_lib

    mock_command = mocker.patch(
        "superset.semantic_layers.api.BulkDeleteSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewDeleteFailedError()

    q = rison_lib.dumps([1, 2])
    response = client.delete(f"/api/v1/semantic_view/?q={q}")

    assert response.status_code == 422


@SEMANTIC_LAYERS_APP
def test_bulk_delete_semantic_view_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test DELETE / returns 403 when user lacks ownership."""
    import prison as rison_lib

    mock_command = mocker.patch(
        "superset.semantic_layers.api.BulkDeleteSemanticViewCommand",
    )
    mock_command.return_value.run.side_effect = SemanticViewForbiddenError()

    q = rison_lib.dumps([1, 2])
    response = client.delete(f"/api/v1/semantic_view/?q={q}")

    assert response.status_code == 403


def test_semantic_view_delete_invalid_pk_returns_404(
    client: Any,
    full_api_access: None,
) -> None:
    response = client.delete("/api/v1/semantic_view/not-an-int")
    assert response.status_code == 404


@pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": False}}],
    indirect=True,
)
def test_semantic_view_post_flag_off_returns_404(
    client: Any,
    full_api_access: None,
) -> None:
    response = client.post("/api/v1/semantic_view/", json={"views": []})
    assert response.status_code == 404


@pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": False}}],
    indirect=True,
)
def test_semantic_view_bulk_delete_flag_off_returns_404(
    client: Any,
    full_api_access: None,
) -> None:
    import prison as rison_lib

    q = rison_lib.dumps([1])
    response = client.delete(f"/api/v1/semantic_view/?q={q}")
    assert response.status_code == 404


# =============================================================================
# SemanticLayerRestApi.views tests
# =============================================================================


@SEMANTIC_LAYERS_APP
def test_get_views(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/views returns available views."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer: MagicMock = MagicMock()
    mock_layer.implementation.prepare_view_configuration.side_effect = (
        lambda name, config: config
    )
    mock_layer.uuid = uuid_lib.uuid4()

    mock_view1 = MagicMock()
    mock_view1.name = "View A"
    mock_view2 = MagicMock()
    mock_view2.name = "View B"
    mock_layer.implementation.get_semantic_views.return_value = [
        mock_view1,
        mock_view2,
    ]

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    mock_dao.get_semantic_views.return_value = []

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/views",
        json={"runtime_data": {"database": "mydb"}},
    )

    assert response.status_code == 200
    result = response.json["result"]
    assert len(result) == 2
    assert result[0]["name"] == "View A"
    assert result[0]["already_added"] is False
    assert result[1]["name"] == "View B"


@SEMANTIC_LAYERS_APP
def test_get_views_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/views returns 403 when access is denied."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer: MagicMock = MagicMock()
    mock_layer.implementation.prepare_view_configuration.side_effect = (
        lambda name, config: config
    )
    mock_layer.uuid = uuid_lib.uuid4()
    mock_layer.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            message="You don't have access to this semantic layer.",
            level=ErrorLevel.ERROR,
        )
    )

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/views",
        json={"runtime_data": {"database": "mydb"}},
    )

    assert response.status_code == 403
    mock_layer.raise_for_access.assert_called_once()
    mock_layer.implementation.get_semantic_views.assert_not_called()


@SEMANTIC_LAYERS_APP
def test_get_views_with_existing(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/views marks already-added views."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer: MagicMock = MagicMock()
    mock_layer.implementation.prepare_view_configuration.side_effect = (
        lambda name, config: config
    )
    mock_layer.uuid = uuid_lib.uuid4()

    mock_view = MagicMock()
    mock_view.name = "Existing View"
    mock_layer.implementation.get_semantic_views.return_value = [mock_view]

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    existing_view = MagicMock()
    existing_view.name = "Existing View"
    existing_view.configuration = '{"database": "mydb", "format_version": 2}'
    mock_layer.implementation.prepare_view_configuration.side_effect = None
    mock_layer.implementation.prepare_view_configuration.return_value = {
        "database": "mydb",
        "format_version": 2,
    }

    mock_dao.get_semantic_views.return_value = [existing_view]

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/views",
        json={"runtime_data": {"database": "mydb"}},
    )

    assert response.status_code == 200
    result = response.json["result"]
    assert len(result) == 1
    assert result[0]["name"] == "Existing View"
    assert result[0]["already_added"] is True


@SEMANTIC_LAYERS_APP
def test_get_views_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/views returns 404 when layer not found."""
    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = None

    response = client.post(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/views",
        json={},
    )

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_get_views_exception(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test POST /<uuid>/views returns 400 when implementation raises."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer: MagicMock = MagicMock()
    mock_layer.implementation.prepare_view_configuration.side_effect = (
        lambda name, config: config
    )
    mock_layer.uuid = uuid_lib.uuid4()
    mock_layer.implementation.get_semantic_views.side_effect = ValueError(
        "password=views-secret"
    )

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/views",
        json={"runtime_data": {}},
    )

    assert response.status_code == 400
    assert "Unable to fetch semantic views" in response.json["message"]
    assert "password=views-secret" not in caplog.text
    records: list[logging.LogRecord] = [
        record
        for record in caplog.records
        if record.name == "superset.semantic_layers.exceptions"
        and "Error fetching semantic views" in record.getMessage()
    ]
    assert len(records) == 1
    assert f"layer_uuid={mock_layer.uuid}" in records[0].getMessage()
    assert "in views" in records[0].getMessage()
    assert records[0].exc_info is None


@SEMANTIC_LAYERS_APP
def test_get_views_existing_dict_config(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test POST /<uuid>/views handles dict configuration on existing views."""
    test_uuid = str(uuid_lib.uuid4())
    mock_layer: MagicMock = MagicMock()
    mock_layer.implementation.prepare_view_configuration.side_effect = (
        lambda name, config: config
    )
    mock_layer.uuid = uuid_lib.uuid4()

    mock_view = MagicMock()
    mock_view.name = "View X"
    mock_layer.implementation.get_semantic_views.return_value = [mock_view]

    mock_dao = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
    mock_dao.find_by_uuid.return_value = mock_layer

    existing_view = MagicMock()
    existing_view.name = "View X"
    existing_view.configuration = {"key": "val"}  # dict, not string

    mock_dao.get_semantic_views.return_value = [existing_view]

    response = client.post(
        f"/api/v1/semantic_layer/{test_uuid}/views",
        json={"runtime_data": {"key": "val"}},
    )

    assert response.status_code == 200
    result = response.json["result"]
    assert result[0]["already_added"] is True


@pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": False}}],
    indirect=True,
)
def test_get_views_flag_off_returns_404(
    client: Any,
    full_api_access: None,
) -> None:
    response = client.post(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/views",
        json={},
    )
    assert response.status_code == 404


# =============================================================================
# SemanticViewRestApi.structure tests
# =============================================================================


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("verbose_name", ["Order date", None])
def test_get_semantic_view_structure(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    verbose_name: str | None,
) -> None:
    """Test GET /<pk>/structure returns dimensions and metrics."""
    mock_dim: Dimension = Dimension(
        "order_date",
        "order_date",
        pa.timestamp("us"),
        definition="ordered_at",
        description="Order date",
        verbose_name=verbose_name,
        grains=frozenset({Grains.DAY}),
    )

    mock_metric = MagicMock()
    mock_metric.name = "orders"
    mock_metric.type = "double"
    mock_metric.definition = "SIMPLE"
    mock_metric.description = "Order count"

    mock_view: MagicMock = MagicMock(
        implementation=MagicMock(selection_identity_version="cube-member-id-v1")
    )
    mock_view.get_time_grains.return_value = [
        {"duration": "P1D", "name": "Day", "function": ""}
    ]
    mock_view.name = "orders"
    mock_view.description = "All orders"
    mock_view.cache_timeout = 600
    mock_view.implementation.get_dimensions.return_value = {mock_dim}
    mock_view.implementation.get_metrics.return_value = {mock_metric}

    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    mock_db_session.query.return_value.filter_by.return_value.first.return_value = (
        mock_view
    )

    response = client.get("/api/v1/semantic_view/1/structure")

    assert response.status_code == 200
    result = response.json["result"]
    assert result["time_grains"] == [{"duration": "P1D", "name": "Day", "function": ""}]
    assert result["name"] == "orders"
    assert result["semantic_selection_version"] == "cube-member-id-v1"
    # The edit modal has no detail route to hydrate from, so these must ride
    # along with the structure or a saved description cannot be read back.
    assert result["description"] == "All orders"
    assert result["cache_timeout"] == 600
    assert len(result["dimensions"]) == 1
    assert result["dimensions"][0]["name"] == "order_date"
    assert result["dimensions"][0]["type"] == "timestamp[us]"
    assert result["dimensions"][0]["definition"] == "ordered_at"
    assert result["dimensions"][0]["description"] == "Order date"
    assert result["dimensions"][0]["grains"] == ["P1D"]
    assert result["dimensions"][0]["allows_default_grain"] is True
    assert result["dimensions"][0]["omitted_grain"] == "native"
    assert result["dimensions"][0]["ungrained_filter"] == "native"
    assert result["dimensions"][0]["verbose_name"] == verbose_name
    assert len(result["metrics"]) == 1
    assert result["metrics"][0]["name"] == "orders"
    assert result["metrics"][0]["type"] == "double"
    assert result["metrics"][0]["definition"] == "SIMPLE"
    assert result["metrics"][0]["description"] == "Order count"
    mock_view.raise_for_access.assert_called_once()


@SEMANTIC_LAYERS_APP
def test_get_semantic_view_structure_reports_grains_once(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A single catalog member exposes its grains and its display label."""
    dimensions: set[Dimension] = {
        Dimension(
            id="order_date",
            name="order_date",
            type=pa.date32(),
            grains=frozenset(
                {
                    Grains.DAY,
                    Grains.WEEK,
                    Grains.MONTH,
                    Grains.YEAR,
                    Grains.get("P2W", "Fortnight"),
                }
            ),
            verbose_name="Order date",
        )
    }
    mock_view: MagicMock = MagicMock()
    mock_view.get_time_grains.return_value = []
    mock_view.name = "orders"
    mock_view.description = None
    mock_view.cache_timeout = None
    mock_view.implementation.selection_identity_version = None
    mock_view.implementation.get_dimensions.return_value = dimensions
    mock_view.implementation.get_metrics.return_value = set()
    mock_db_session: MagicMock = mocker.patch("superset.semantic_layers.api.db.session")
    mock_db_session.query.return_value.filter_by.return_value.first.return_value = (
        mock_view
    )

    response: TestResponse = client.get("/api/v1/semantic_view/1/structure")

    assert response.status_code == 200
    assert len(response.json["result"]["dimensions"]) == 1
    assert response.json["result"]["dimensions"][0]["grains"] == [
        "P1D",
        "P1M",
        "P1W",
        "P1Y",
        "P2W",
    ]
    assert response.json["result"]["dimensions"][0]["verbose_name"] == "Order date"


@SEMANTIC_LAYERS_APP
def test_get_semantic_view_structure_not_found(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /<pk>/structure returns 404 when view not found."""
    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    mock_db_session.query.return_value.filter_by.return_value.first.return_value = None

    response = client.get("/api/v1/semantic_view/999/structure")

    assert response.status_code == 404


@pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": False}}],
    indirect=True,
)
def test_get_semantic_view_structure_feature_flag_off(
    client: Any,
    full_api_access: None,
) -> None:
    """Test GET /<pk>/structure returns 404 when feature flag is off."""
    response = client.get("/api/v1/semantic_view/1/structure")

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("method", ["get_dimensions", "get_metrics"])
def test_get_semantic_view_structure_implementation_error(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    method: str,
) -> None:
    """Log safe failure locations without provider text or response changes."""
    caplog.set_level("DEBUG", logger="superset.semantic_layers.exceptions")
    mock_view: MagicMock = MagicMock()
    getattr(mock_view.implementation, method).side_effect = RuntimeError(
        "provider-private-detail"
    )

    mock_db_session: MagicMock = mocker.patch("superset.semantic_layers.api.db.session")
    mock_db_session.query.return_value.filter_by.return_value.first.return_value = (
        mock_view
    )

    response: TestResponse = client.get("/api/v1/semantic_view/1/structure")

    assert response.status_code == 422
    assert response.json["message"] == "Unable to fetch semantic view structure."
    assert "provider-private-detail" not in response.get_data(as_text=True)
    assert "error=RuntimeError" in caplog.text
    assert "in structure" in caplog.text
    assert "provider-private-detail" not in caplog.text


@SEMANTIC_LAYERS_APP
def test_get_semantic_view_structure_no_grain(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /<pk>/structure handles dimensions without grain."""
    mock_dim: Dimension = Dimension("customer_id", "customer_id", pa.int64())

    mock_view: MagicMock = MagicMock(
        implementation=MagicMock(selection_identity_version=None)
    )
    mock_view.get_time_grains.return_value = []
    mock_view.name = "customers"
    mock_view.description = None
    mock_view.cache_timeout = None
    mock_view.implementation.get_dimensions.return_value = {mock_dim}
    mock_view.implementation.get_metrics.return_value = set()

    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    mock_db_session.query.return_value.filter_by.return_value.first.return_value = (
        mock_view
    )

    response = client.get("/api/v1/semantic_view/1/structure")

    assert response.status_code == 200
    result = response.json["result"]
    assert result["dimensions"][0]["grains"] == []
    assert result["dimensions"][0]["allows_default_grain"] is True
    assert result["dimensions"][0]["omitted_grain"] == "native"
    assert result["dimensions"][0]["ungrained_filter"] == "native"
    assert result["dimensions"][0]["verbose_name"] is None
    assert result["metrics"] == []
    assert result["time_grains"] == []
    assert result["semantic_selection_version"] is None
    # An unset description must come back as null, not be omitted: the modal
    # distinguishes "cleared" from "absent" when hydrating.
    assert result["description"] is None
    assert result["cache_timeout"] is None
    mock_view.raise_for_access.assert_called_once()


@SEMANTIC_LAYERS_APP
def test_get_semantic_view_structure_forbidden(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /<pk>/structure returns 403 when access is denied."""
    mock_view = MagicMock()
    access_error = MagicMock()
    access_error.message = "Forbidden"
    mock_view.raise_for_access.side_effect = SupersetSecurityException(access_error)

    mock_db_session = mocker.patch("superset.semantic_layers.api.db.session")
    mock_db_session.query.return_value.filter_by.return_value.first.return_value = (
        mock_view
    )

    response = client.get("/api/v1/semantic_view/1/structure")

    assert response.status_code == 403


@SEMANTIC_LAYERS_APP
def test_get_semantic_layer_feature_disabled(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Test GET /<uuid> returns 404 when the feature flag is disabled."""
    mocker.patch(
        "superset.semantic_layers.api.is_semantic_layers_enabled",
        return_value=False,
    )

    response = client.get(f"/api/v1/semantic_layer/{uuid_lib.uuid4()}")

    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize(
    "failure", ["discriminator", "custom_validator", "validator_runtime"]
)
def test_layer_validation_does_not_expose_secrets(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    operation: str,
    failure: str,
) -> None:
    """Real command validation cannot log submitted or restored credentials."""
    secret: str = uuid_lib.uuid4().hex

    class PasswordAuth(BaseModel):
        kind: Literal["password"]
        password: SecretStr

    class KeyAuth(BaseModel):
        kind: Literal["key"]
        key: SecretStr

    class Configuration(BaseModel):
        auth: Annotated[PasswordAuth | KeyAuth, Field(discriminator="kind")]

        @model_validator(mode="before")
        @classmethod
        def reject_custom_value(cls, value: Any) -> Any:
            if failure == "custom_validator":
                raise ValueError(f"Invalid credential: {value['auth']['password']}")
            return value

    layer: MagicMock = MagicMock()
    layer.configure_mock(
        type="validation_test",
        uuid=uuid_lib.uuid4(),
        configuration=json.dumps(
            {
                "auth": {
                    "kind": "invalid" if failure == "discriminator" else "password",
                    "password": secret,
                }
            }
        ),
    )
    dao: MagicMock = mocker.patch(
        f"superset.commands.semantic_layer.{operation}.SemanticLayerDAO"
    )
    dao.configure_mock(
        **{
            "find_by_uuid.return_value": layer,
            "validate_uniqueness.return_value": True,
            "validate_update_uniqueness.return_value": True,
        }
    )
    mocker.patch(
        f"superset.commands.semantic_layer.{operation}.current_user_can_modify_object",
        return_value=True,
    )
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None

    def validate_provider(configuration: dict[str, Any]) -> Configuration:
        """Model a validator exposing configuration in a non-Pydantic exception."""
        if failure == "validator_runtime":
            raise RuntimeError(f"bad {configuration}")
        return Configuration.model_validate(configuration)

    provider.__name__ = "ValidationTestProvider"
    provider.get_configuration_schema.return_value = Configuration.model_json_schema()
    provider.configuration_class.model_validate.configure_mock(
        side_effect=validate_provider
    )
    mocker.patch.dict(
        f"superset.commands.semantic_layer.{operation}.registry",
        {"validation_test": provider},
    )
    payload: dict[str, Any] = {
        "name": "Validation test",
        "configuration": {
            "auth": {
                "kind": "invalid" if failure == "discriminator" else "password",
                "password": (
                    PASSWORD_MASK
                    if operation == "update" and failure != "discriminator"
                    else secret
                ),
            }
        },
    }
    caplog.clear()
    response: TestResponse
    if operation == "update":
        response = client.put(f"/api/v1/semantic_layer/{layer.uuid}", json=payload)
    else:
        payload["type"] = "validation_test"
        response = client.post("/api/v1/semantic_layer/", json=payload)

    provider.from_configuration.assert_not_called()
    assert (
        provider.configuration_class.model_validate.call_args.args[0]["auth"][
            "password"
        ]
        == secret
    )
    assert response.status_code == 422
    assert secret not in response.get_data(as_text=True)
    assert secret not in caplog.text
    if failure == "validator_runtime":
        assert "ValidationTestProvider" in caplog.text
        assert "RuntimeError" in caplog.text
        assert "bad " not in caplog.text
        assert all(record.exc_info is None for record in caplog.records)
    formatter: logging.Formatter = logging.Formatter()
    record: logging.LogRecord
    for record in caplog.records:
        assert secret not in formatter.format(record)
        assert secret not in str(record.args)
    expected_detail: str = (
        "auth: union_tag_invalid"
        if failure == "discriminator"
        else "<root>: value_error"
    )
    expected_message: str = (
        "Provider rejected the configuration"
        if failure == "validator_runtime"
        else f"Invalid configuration: {expected_detail}"
    )
    assert response.json == {"message": expected_message}
    if failure == "validator_runtime":
        from superset.commands.semantic_layer.exceptions import (
            SemanticLayerInvalidError,
        )
        from superset.commands.semantic_layer.utils import validate_configuration

        with pytest.raises(SemanticLayerInvalidError) as exc_info:
            validate_configuration(
                provider, provider.configuration_class.model_validate.call_args.args[0]
            )
        assert exc_info.value.__cause__ is None
        assert exc_info.value.__suppress_context__ is True
    dao.create.assert_not_called()
    dao.update.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    "configuration",
    [
        {},
        {
            "accounts": [
                {"host": "b", "password": PASSWORD_MASK},
                {"host": "a", "password": PASSWORD_MASK},
            ]
        },
    ],
)
def test_put_rejects_empty_or_reordered_masked_configuration(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    configuration: dict[str, Any],
) -> None:
    """Invalid configuration edits return 422 before persisting any credentials."""
    layer: MagicMock = MagicMock()
    layer.configure_mock(
        type="test_provider",
        uuid=uuid_lib.uuid4(),
        configuration='{"accounts":[{"host":"a","password":"SECRET-A"},{"host":"b","password":"SECRET-B"}]}',
    )
    dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.update.SemanticLayerDAO"
    )
    dao.find_by_uuid.return_value = layer
    mocker.patch(
        "superset.commands.semantic_layer.update.current_user_can_modify_object",
        return_value=True,
    )
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.get_configuration_schema.return_value = {
        "properties": {
            "accounts": {
                "type": "array",
                "items": {
                    "properties": {
                        "host": {"type": "string"},
                        "password": {"writeOnly": True},
                    }
                },
            }
        }
    }
    provider.configuration_class.model_validate.side_effect = ValueError(
        "credentials required"
    )
    mocker.patch.dict(
        "superset.commands.semantic_layer.update.registry", {"test_provider": provider}
    )
    response: TestResponse = client.put(
        f"/api/v1/semantic_layer/{layer.uuid}", json={"configuration": configuration}
    )
    assert response.status_code == 422
    assert "SECRET-" not in response.get_data(as_text=True)
    if configuration:
        assert "Submit explicit credentials" in response.json["message"]
        provider.configuration_class.model_validate.assert_not_called()
    else:
        provider.configuration_class.model_validate.assert_called_once_with({})
    dao.update.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("guess", ["wrong-guess", "stored-token"])
@pytest.mark.parametrize("reuse_password", [False, True])
def test_put_masked_list_secret_replacements_are_not_an_equality_oracle(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    guess: str,
    reuse_password: bool,
) -> None:
    """Secret guesses have identical outcomes for masked and explicit updates."""
    layer: MagicMock = MagicMock()
    layer.configure_mock(
        type="oracle_test",
        uuid=uuid_lib.uuid4(),
        configuration='{"accounts":[{"host":"a","password":"stored-password","token":"stored-token"}]}',
    )
    dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.update.SemanticLayerDAO"
    )
    dao.find_by_uuid.return_value = layer
    dao.update.return_value = layer
    mocker.patch(
        "superset.commands.semantic_layer.update.current_user_can_modify_object",
        return_value=True,
    )
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.get_configuration_schema.return_value = {
        "properties": {
            "accounts": {
                "type": "array",
                "items": {
                    "properties": {
                        "host": {"type": "string"},
                        "password": {"writeOnly": True},
                        "token": {"writeOnly": True},
                    }
                },
            }
        }
    }
    mocker.patch.dict(
        "superset.commands.semantic_layer.update.registry", {"oracle_test": provider}
    )
    response: TestResponse = client.put(
        f"/api/v1/semantic_layer/{layer.uuid}",
        json={
            "configuration": {
                "accounts": [
                    {
                        "host": "a",
                        "password": PASSWORD_MASK
                        if reuse_password
                        else "explicit-password",
                        "token": guess,
                    }
                ]
            }
        },
    )
    if reuse_password:
        assert response.status_code == 422
        provider.configuration_class.model_validate.assert_not_called()
        dao.update.assert_not_called()
        assert response.json["message"] == (
            "This update changes the configuration while reusing a stored "
            "secret value (a masked field). Re-enter all credentials to confirm "
            "a configuration change."
        )
        return
    assert response.status_code == 200
    assert response.json == {"result": {"uuid": str(layer.uuid)}}
    provider.configuration_class.model_validate.assert_called_once_with(
        {"accounts": [{"host": "a", "password": "explicit-password", "token": guess}]}
    )
    dao.update.assert_called_once()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize(
    "lookup_result,lookup_error,unique,expected",
    [
        (
            None,
            None,
            True,
            "Couldn't validate this semantic view: it may not exist, "
            "or the semantic layer is unreachable.",
        ),
        (
            None,
            ValueError("secret"),
            True,
            "Couldn't validate this semantic view: it may not exist, "
            "or the semantic layer is unreachable.",
        ),
        (
            None,
            ConnectionError("secret"),
            True,
            "Couldn't validate this semantic view: it may not exist, "
            "or the semantic layer is unreachable.",
        ),
        (
            None,
            RuntimeError("secret"),
            True,
            "Couldn't validate this semantic view: it may not exist, "
            "or the semantic layer is unreachable.",
        ),
        (MagicMock(), None, False, "Semantic view could not be created."),
    ],
)
def test_post_semantic_view_provider_validation(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    lookup_result: MagicMock | None,
    lookup_error: Exception | None,
    unique: bool,
    expected: str,
) -> None:
    """Keep lookup and duplicate errors distinct without exposing provider secrets."""
    layer: MagicMock = MagicMock()
    layer.implementation.prepare_view_configuration.side_effect = lambda name, config: (
        config
    )
    layer.implementation.get_semantic_view.return_value = lookup_result
    layer.implementation.get_semantic_view.side_effect = lookup_error
    from superset.semantic_layers.registry import ContextualSemanticLayer

    implementation = layer.implementation
    layer.implementation = ContextualSemanticLayer(
        "host", implementation, str(uuid_lib.uuid4())
    )
    mocker.patch(
        "superset.commands.semantic_layer.create.SemanticLayerDAO.find_by_uuid",
        return_value=layer,
    )
    mocker.patch(
        "superset.commands.semantic_layer.create.current_user_can_modify_object",
        return_value=True,
    )
    dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.create.SemanticViewDAO"
    )
    dao.validate_uniqueness.return_value = unique
    dao.find_twin.return_value = None
    response: TestResponse = client.post(
        "/api/v1/semantic_view/",
        json={
            "views": [
                {
                    "name": "orders",
                    "semantic_layer_uuid": str(uuid_lib.uuid4()),
                    "configuration": {"db": "prod"},
                }
            ]
        },
    )
    assert response.status_code == 422
    assert response.json is not None
    assert response.json["result"] == {
        "created": [],
        "errors": [{"name": "orders", "error": expected}],
    }
    assert "secret" not in response.get_data(as_text=True)
    assert "secret" not in caplog.text
    dao.create.assert_not_called()
    if unique:
        implementation.get_semantic_view.assert_called_once_with(
            "orders", {"db": "prod"}
        )
    else:
        implementation.get_semantic_view.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("endpoint", ["structure", "runtime_schema"])
@pytest.mark.parametrize(
    "failure,status,expected",
    [
        ("HTTP_STATUS", 503, "MetricFlow request failed with HTTP 503."),
        ("TIMEOUT", None, "MetricFlow request exceeded its time budget."),
        ("UNREACHABLE", None, "MetricFlow endpoint could not be reached."),
        (None, None, "fixed"),
    ],
)
def test_metadata_endpoints_preserve_only_typed_transport_errors(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    endpoint: str,
    failure: str | None,
    status: int | None,
    expected: str,
) -> None:
    error: Exception = (
        ProviderRequestError(
            ProviderRequestFailure[failure], status=status, provider="MetricFlow"
        )
        if failure is not None
        # Looking like a transport message must not grant an untyped error passthrough.
        else ValueError(
            "MetricFlow request failed with HTTP 503. provider-private-detail"
        )
    )
    response: TestResponse
    if endpoint == "structure":
        view: MagicMock = MagicMock()
        view.implementation.get_dimensions.side_effect = error
        session: MagicMock = mocker.patch("superset.semantic_layers.api.db.session")
        session.query.return_value.filter_by.return_value.first.return_value = view
        response = client.get("/api/v1/semantic_view/1/structure")
        assert response.status_code == 422
        if failure is None:
            expected = "Unable to fetch semantic view structure."
    else:
        layer_uuid: str = str(uuid_lib.uuid4())
        layer: MagicMock = MagicMock()
        layer.type = "fixture"
        layer.configuration = '{"account": "fixture"}'
        dao: MagicMock = mocker.patch("superset.semantic_layers.api.SemanticLayerDAO")
        dao.find_by_uuid.return_value = layer
        provider: MagicMock = MagicMock()
        provider.get_oauth2_config.return_value = None
        provider.get_runtime_schema.side_effect = error
        mocker.patch.dict(
            "superset.semantic_layers.api.registry", {"fixture": provider}, clear=True
        )
        response = client.post(f"/api/v1/semantic_layer/{layer_uuid}/schema/runtime")
        assert response.status_code == 400
        if failure is None:
            expected = "Unable to fetch semantic layer runtime schema."
    assert response.json["message"] == expected
    assert "provider-private-detail" not in response.get_data(as_text=True)


@SEMANTIC_LAYERS_APP
def test_old_view_configuration_returns_actionable_structure_error(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    from superset_core.semantic_layers.errors import SemanticViewConfigurationError

    view: MagicMock = MagicMock(id=1, semantic_layer_uuid="layer")
    view.name = "saved"
    view.implementation.get_dimensions.side_effect = SemanticViewConfigurationError()
    session: MagicMock = mocker.patch("superset.semantic_layers.api.db.session")
    session.query.return_value.filter_by.return_value.first.return_value = view
    response: TestResponse = client.get("/api/v1/semantic_view/1/structure")
    assert response.status_code == 422
    assert response.json["error_type"] == "SemanticViewConfigurationError"
    assert "Re-select fields" in response.json["message"]
    assert "owner" in response.json["message"]
    assert "re-add" not in response.json["message"]


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("view_granted", [True, False])
def test_oauth2_start_checks_originating_view(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    view_granted: bool,
) -> None:
    """A view grant permits personal OAuth without granting its sibling views."""
    from superset.semantic_layers.models import SemanticView

    layer = SemanticLayer(
        uuid=uuid_lib.uuid4(),
        type="personal",
        configuration='{"host":"provider"}',
        perm="layer-permission",
    )
    view = SemanticView(
        uuid=uuid_lib.uuid4(), semantic_layer=layer, perm="view-permission"
    )
    mocker.patch("superset.semantic_layers.api.get_user_id", return_value=42)
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=False
    )
    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda permission, value: view_granted and value == view.perm,
    )
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )
    query = mocker.patch("superset.semantic_layers.api.db.session.query")
    query.return_value.filter.return_value.one_or_none.return_value = view
    provider = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.execute_configuration_action.return_value = SemanticLayerActionResult(
        "https://provider.example/authorize"
    )
    mocker.patch.dict("superset.semantic_layers.api.registry", {"personal": provider})
    tab_id = uuid_lib.uuid4()
    response = client.get(
        f"/api/v1/semantic_layer/{layer.uuid}/oauth2/connect"
        f"?view_uuid={view.uuid}&tab_id={tab_id}"
    )
    if view_granted:
        assert response.status_code == 302
        assert response.location == "https://provider.example/authorize"
        assert provider.execute_configuration_action.call_args.args[2] == (
            f"http://example.com/api/v1/semantic_layer/oauth2/complete/{tab_id}"
        )
        # The database lookup must bind the view to this layer.
        filters = query.return_value.filter.call_args.args
        assert filters[1].right.value == layer.uuid
    else:
        assert response.status_code == 403
        provider.execute_configuration_action.assert_not_called()


@SEMANTIC_LAYERS_APP
def test_oauth2_start_rejects_view_from_another_layer(
    client: FlaskClient, full_api_access: None, mocker: MockerFixture
) -> None:
    """A missing view/layer pair must not start an action using stored config."""
    mocker.patch("superset.semantic_layers.api.get_user_id", return_value=42)
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid",
        return_value=MagicMock(uuid=uuid_lib.uuid4()),
    )
    query = mocker.patch("superset.semantic_layers.api.db.session.query")
    query.return_value.filter.return_value.one_or_none.return_value = None
    response = client.get(
        f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/oauth2/connect"
        f"?view_uuid={uuid_lib.uuid4()}&tab_id={uuid_lib.uuid4()}"
    )
    assert response.status_code == 404


@SEMANTIC_LAYERS_APP
def test_oauth2_completion_contains_only_correlation_id(
    app: Any, client: FlaskClient, full_api_access: None, mocker: MockerFixture
) -> None:
    """The existing completion page notifies both supported transports."""
    from pathlib import Path

    from jinja2 import FileSystemLoader

    mocker.patch.object(
        app,
        "jinja_loader",
        FileSystemLoader(Path(__file__).resolve().parents[3] / "superset/templates"),
    )
    mocker.patch("superset.semantic_layers.api.get_user_id", return_value=42)
    tab_id = uuid_lib.uuid4()
    response = client.get(f"/api/v1/semantic_layer/oauth2/complete/{tab_id}")
    assert response.status_code == 200
    assert str(tab_id) in response.text
    assert "BroadcastChannel" in response.text
    assert "oauth2_auth_complete" in response.text
    assert "access_token" not in response.text


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("endpoint", ["schema/runtime", "views"])
def test_discovery_authentication_error(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    endpoint: str,
) -> None:
    """Provider auth failures reach discovery clients as actionable OAuth errors."""
    mocker.patch("superset.utils.core.get_user_id", return_value=42)
    mocker.patch("superset.security_manager.is_guest_user", return_value=False)
    layer = SemanticLayer(
        uuid=uuid_lib.uuid4(),
        type="personal",
        configuration="{}",
    )
    mocker.patch.object(SemanticLayer, "raise_for_access")
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )
    from superset_core.semantic_layers.context import ExecutionMethod

    provider = MagicMock(supported_execution_methods={ExecutionMethod.CONNECTION})
    provider.get_oauth2_config.return_value = None
    implementation = provider.from_configuration.return_value
    implementation.configuration = {}
    auth_error = SemanticLayerAuthenticationRequiredError("connect", "Connect first")
    provider.get_runtime_schema.side_effect = auth_error
    implementation.get_semantic_views.side_effect = auth_error
    mocker.patch.dict("superset.semantic_layers.api.registry", {"personal": provider})

    response = client.post(
        f"/api/v1/semantic_layer/{layer.uuid}/{endpoint}", json={"runtime_data": {}}
    )

    assert response.status_code == 403
    error = response.json["errors"][0]
    assert error["error_type"] == "OAUTH2_REDIRECT"
    assert f"/{layer.uuid}/oauth2/connect?" in error["extra"]["url"]
    assert uuid_lib.UUID(error["extra"]["tab_id"])
    provider.execute_configuration_action.assert_not_called()


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("partial", [False, True])
def test_bulk_create_preserves_oauth_and_committed_views(
    client: Any, full_api_access: None, mocker: MockerFixture, partial: bool
) -> None:
    """Authorization failures retain both recovery details and committed results."""
    error = OAuth2RedirectError("/connect", "flow", "/complete")
    created = MagicMock(uuid=uuid_lib.uuid4())
    created.name = "orders"
    command = mocker.patch(
        "superset.semantic_layers.api.CreateSemanticViewCommand"
    ).return_value
    command.run.side_effect = [created, error] if partial else [error]
    names = ["orders", "customers", "products"] if partial else ["orders"]
    response = client.post(
        "/api/v1/semantic_view/",
        json={
            "views": [
                {"name": name, "semantic_layer_uuid": str(uuid_lib.uuid4())}
                for name in names
            ]
        },
    )
    assert response.status_code == 403
    assert response.json["errors"][0]["extra"] == error.error.extra
    assert response.json["result"]["created"] == (
        [{"uuid": str(created.uuid), "name": "orders"}] if partial else []
    )
    assert command.run.call_count == (2 if partial else 1)


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("endpoint", ["schema", "actions"])
def test_personal_oauth_configuration_preserves_aliases(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    endpoint: str,
) -> None:
    """Discovery and action status can revalidate alias-only provider models."""
    from superset_core.semantic_layers.oauth2 import OAuth2Config

    class AliasedConfiguration(BaseModel):
        """Provider configuration accepting public aliases only."""

        host: str = Field(alias="providerHost")
        client_secret: SecretStr = Field(alias="clientSecret")

    configuration = {"providerHost": "https://api.example", "clientSecret": "private"}
    layer = MagicMock(
        type="personal", uuid=uuid_lib.uuid4(), configuration=configuration
    )
    provider = MagicMock(configuration_class=AliasedConfiguration)
    provider.get_oauth2_config.return_value = OAuth2Config(
        authorization_url="https://issuer.example/authorize",
        token_url="https://issuer.example/token",  # noqa: S106
        client_id="client",
        resource_origins=("https://api.example",),
    )
    provider.get_configuration_schema.return_value = {"type": "object"}
    mocker.patch.dict("superset.semantic_layers.api.registry", {"personal": provider})
    mocker.patch("superset.semantic_layers.api.get_user_id", return_value=42)
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )
    from tests.unit_tests.extensions.storage.conftest import create_manifest

    mocker.patch.dict(
        "superset.semantic_layers.registry._extension_manifests",
        {"personal": create_manifest()},
    )
    mocker.patch(
        "superset.extensions.storage.secrets.SecretsState.get", return_value=None
    )
    response = (
        client.post(
            "/api/v1/semantic_layer/schema/configuration",
            json={
                "type": "personal",
                "configuration": configuration,
            },
        )
        if endpoint == "schema"
        else client.get(f"/api/v1/semantic_layer/{layer.uuid}/actions")
    )
    assert response.status_code == 200
    actions = response.json["actions" if endpoint == "schema" else "result"]
    assert actions[0]["status"] == "required"
    assert all(
        isinstance(call.args[0], AliasedConfiguration)
        for call in provider.get_oauth2_config.call_args_list
    )


def test_configuration_discovery_invalid_credentials_keep_form_usable(
    mocker: MockerFixture,
) -> None:
    """Invalid grants use unresolved credentials without leaking values."""
    from superset_core.semantic_layers.config import SemanticCredentialReadiness

    from superset.semantic_layers.api import _enrich_configuration_schema

    class Configuration(BaseModel):
        """A parsed provider configuration."""

    provider = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.get_configuration_schema.return_value = {"type": "object"}
    mocker.patch(
        "superset.semantic_layers.oauth2_client.discovery_credentials",
        side_effect=ValueError("private-grant"),
    )
    result = _enrich_configuration_schema(
        provider,
        Configuration(),
        SemanticCredentialReadiness.RESOLVED,
    )
    assert result == ({"type": "object"}, None, None)
    assert provider.get_configuration_schema.call_args.kwargs["credentials"] is None
    assert provider.get_configuration_schema.call_args.kwargs["readiness"] == (
        SemanticCredentialReadiness.UNRESOLVED
    )


def test_configuration_schema_preserves_oauth_redirect(mocker: MockerFixture) -> None:
    """An explicit OAuth redirect must reach the API's structured error handler."""
    from superset_core.semantic_layers.config import SemanticCredentialReadiness

    from superset.semantic_layers.api import _enrich_configuration_schema

    error = OAuth2RedirectError("/connect", "flow", "/complete")
    provider = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.get_configuration_schema.side_effect = error
    with pytest.raises(OAuth2RedirectError) as raised:
        _enrich_configuration_schema(
            provider, None, SemanticCredentialReadiness.UNRESOLVED
        )
    assert raised.value is error


@SEMANTIC_LAYERS_APP
@pytest.mark.parametrize("endpoint", ["actions", "actions/connect", "oauth2/connect"])
def test_action_unexpected_failure_hides_provider_details(
    client: FlaskClient,
    full_api_access: None,
    action_provider: tuple[MagicMock, MagicMock],
    caplog: pytest.LogCaptureFixture,
    endpoint: str,
) -> None:
    """All saved-connection action boundaries suppress raw provider failures."""
    provider = action_provider[1]
    error = RuntimeError("private-provider-token-sentinel")
    provider.get_configuration_actions.side_effect = error
    provider.execute_configuration_action.side_effect = error
    path = f"/api/v1/semantic_layer/{uuid_lib.uuid4()}/{endpoint}"
    response = (
        client.post(path)
        if endpoint == "actions/connect"
        else client.get(path, query_string={"tab_id": str(uuid_lib.uuid4())})
    )
    assert response.status_code == 500
    assert response.json == {"error": "Fatal error"}
    assert "private-provider-token-sentinel" not in caplog.text
