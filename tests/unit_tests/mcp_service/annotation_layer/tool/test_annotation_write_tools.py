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

"""Unit tests for the annotation layer / annotation MCP write tools."""

import importlib
from collections.abc import Iterator
from datetime import datetime
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from flask import Flask
from marshmallow import ValidationError as MarshmallowValidationError
from pydantic import ValidationError

from superset.commands.annotation_layer.annotation.exceptions import (
    AnnotationInvalidError,
    AnnotationNotFoundError,
)
from superset.commands.annotation_layer.exceptions import (
    AnnotationLayerDeleteIntegrityError,
    AnnotationLayerInvalidError,
    AnnotationLayerNameUniquenessValidationError,
    AnnotationLayerNotFoundError,
)
from superset.mcp_service.annotation_layer.schemas import (
    CreateAnnotationLayerRequest,
    CreateLayerAnnotationRequest,
)
from superset.mcp_service.app import mcp
from superset.utils import json

# Resolve module objects directly so patch.object targets the modules, not
# the functions re-exported through __init__.py.
create_layer_module = importlib.import_module(
    "superset.mcp_service.annotation_layer.tool.create_annotation_layer"
)
update_layer_module = importlib.import_module(
    "superset.mcp_service.annotation_layer.tool.update_annotation_layer"
)
delete_layer_module = importlib.import_module(
    "superset.mcp_service.annotation_layer.tool.delete_annotation_layer"
)
create_annotation_module = importlib.import_module(
    "superset.mcp_service.annotation_layer.tool.create_layer_annotation"
)
update_annotation_module = importlib.import_module(
    "superset.mcp_service.annotation_layer.tool.update_layer_annotation"
)
delete_annotation_module = importlib.import_module(
    "superset.mcp_service.annotation_layer.tool.delete_layer_annotation"
)


def make_layer(
    layer_id: int = 1, name: str = "Release events", descr: str = "Deploys"
) -> MagicMock:
    obj = MagicMock()
    obj.id = layer_id
    obj.name = name
    obj.descr = descr
    obj.changed_on = None
    obj.created_on = None
    return obj


def make_annotation(
    annotation_id: int = 42, layer_id: int = 1, short_descr: str = "Deploy v2"
) -> MagicMock:
    obj = MagicMock()
    obj.id = annotation_id
    obj.layer_id = layer_id
    obj.short_descr = short_descr
    obj.long_descr = "Deployment annotation"
    obj.start_dttm = datetime(2026, 1, 1)
    obj.end_dttm = datetime(2026, 1, 2)
    obj.json_metadata = None
    return obj


@pytest.fixture
def mcp_server() -> object:
    return mcp


@pytest.fixture(autouse=True)
def mock_auth() -> Iterator[Mock]:
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        mock_user = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


async def call(mcp_server: object, tool: str, request: dict) -> dict:
    async with Client(mcp_server) as client:
        result = await client.call_tool(tool, {"request": request})
    return json.loads(result.content[0].text)


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------


def test_create_layer_rejects_empty_and_overlong_name() -> None:
    with pytest.raises(ValidationError):
        CreateAnnotationLayerRequest(name="")
    with pytest.raises(ValidationError):
        CreateAnnotationLayerRequest(name="x" * 251)


def test_create_annotation_rejects_invalid_json_metadata() -> None:
    with pytest.raises(ValidationError, match="JSON not valid"):
        CreateLayerAnnotationRequest(
            layer_id=1,
            short_descr="Deploy",
            start_dttm="2026-01-01T00:00:00",
            end_dttm="2026-01-02T00:00:00",
            json_metadata="{not json",
        )


# ---------------------------------------------------------------------------
# create_annotation_layer
# ---------------------------------------------------------------------------


@patch.object(create_layer_module, "CreateAnnotationLayerCommand")
@pytest.mark.asyncio
async def test_create_annotation_layer_success(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.return_value = make_layer()

    data = await call(
        mcp_server,
        "create_annotation_layer",
        {"name": "Release events", "descr": "Deploys"},
    )

    assert data["id"] == 1
    assert data["name"] == "Release events"
    mock_command_cls.assert_called_once_with(
        {"name": "Release events", "descr": "Deploys"}
    )


@patch.object(create_layer_module, "CreateAnnotationLayerCommand")
@pytest.mark.asyncio
async def test_create_annotation_layer_duplicate_name(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.side_effect = AnnotationLayerInvalidError(
        exceptions=[AnnotationLayerNameUniquenessValidationError()]
    )

    data = await call(mcp_server, "create_annotation_layer", {"name": "Existing"})

    assert data["error_type"] == "ValidationError"
    assert "unique" in data["error"]


# ---------------------------------------------------------------------------
# update_annotation_layer
# ---------------------------------------------------------------------------


@patch.object(update_layer_module, "UpdateAnnotationLayerCommand")
@pytest.mark.asyncio
async def test_update_annotation_layer_partial_descr_only(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.return_value = make_layer(descr="New")

    data = await call(mcp_server, "update_annotation_layer", {"id": 1, "descr": "New"})

    assert data["descr"] == "New"
    # Partial update: name is not sent to the command.
    mock_command_cls.assert_called_once_with(1, {"descr": "New"})


@patch.object(update_layer_module, "UpdateAnnotationLayerCommand")
@pytest.mark.asyncio
async def test_update_annotation_layer_clear_descr_with_null(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.return_value = make_layer(descr=None)

    data = await call(mcp_server, "update_annotation_layer", {"id": 1, "descr": None})

    assert data["descr"] is None
    mock_command_cls.assert_called_once_with(1, {"descr": None})


@patch.object(update_layer_module, "UpdateAnnotationLayerCommand")
@pytest.mark.asyncio
async def test_update_annotation_layer_not_found(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.side_effect = AnnotationLayerNotFoundError()

    data = await call(
        mcp_server, "update_annotation_layer", {"id": 999, "name": "Nope"}
    )

    assert data["error_type"] == "not_found"


@pytest.mark.asyncio
async def test_update_annotation_layer_no_fields(mcp_server: object) -> None:
    data = await call(mcp_server, "update_annotation_layer", {"id": 1})
    assert data["error_type"] == "ValidationError"


@pytest.mark.asyncio
async def test_update_annotation_layer_null_name(mcp_server: object) -> None:
    data = await call(mcp_server, "update_annotation_layer", {"id": 1, "name": None})
    assert data["error_type"] == "ValidationError"


# ---------------------------------------------------------------------------
# delete_annotation_layer
# ---------------------------------------------------------------------------


@patch.object(delete_layer_module, "DeleteAnnotationLayerCommand")
@pytest.mark.asyncio
async def test_delete_annotation_layer_success(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    data = await call(mcp_server, "delete_annotation_layer", {"id": 1})

    assert data["success"] is True
    assert data["deleted_id"] == 1
    mock_command_cls.assert_called_once_with([1])


@patch.object(delete_layer_module, "DeleteAnnotationLayerCommand")
@pytest.mark.asyncio
async def test_delete_annotation_layer_not_found(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.side_effect = AnnotationLayerNotFoundError()

    data = await call(mcp_server, "delete_annotation_layer", {"id": 999})

    assert data["success"] is False
    assert data["error_type"] == "not_found"


@patch.object(delete_layer_module, "DeleteAnnotationLayerCommand")
@pytest.mark.asyncio
async def test_delete_annotation_layer_with_annotations(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.side_effect = (
        AnnotationLayerDeleteIntegrityError()
    )

    data = await call(mcp_server, "delete_annotation_layer", {"id": 1})

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "annotations" in data["error"]


# ---------------------------------------------------------------------------
# create_layer_annotation
# ---------------------------------------------------------------------------


@patch.object(create_annotation_module, "CreateAnnotationCommand")
@pytest.mark.asyncio
async def test_create_layer_annotation_success(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.return_value = make_annotation()

    data = await call(
        mcp_server,
        "create_layer_annotation",
        {
            "layer_id": 1,
            "short_descr": "Deploy v2",
            "start_dttm": "2026-01-01T00:00:00",
            "end_dttm": "2026-01-02T00:00:00",
            "json_metadata": '{"color": "red"}',
        },
    )

    assert data["id"] == 42
    assert data["layer_id"] == 1
    properties = mock_command_cls.call_args.args[0]
    assert properties["layer"] == 1
    assert properties["short_descr"] == "Deploy v2"
    assert properties["start_dttm"] == datetime(2026, 1, 1)
    assert properties["json_metadata"] == '{"color": "red"}'


@patch.object(create_annotation_module, "CreateAnnotationCommand")
@pytest.mark.asyncio
async def test_create_layer_annotation_layer_not_found(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.side_effect = AnnotationLayerNotFoundError()

    data = await call(
        mcp_server,
        "create_layer_annotation",
        {
            "layer_id": 999,
            "short_descr": "Deploy",
            "start_dttm": "2026-01-01T00:00:00",
            "end_dttm": "2026-01-02T00:00:00",
        },
    )

    assert data["error_type"] == "not_found"


@patch.object(create_annotation_module, "CreateAnnotationCommand")
@pytest.mark.asyncio
async def test_create_layer_annotation_invalid_dates(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.side_effect = AnnotationInvalidError(
        exceptions=[
            MarshmallowValidationError(
                ["End date must be after start date"], field_name="start_dttm"
            )
        ]
    )

    data = await call(
        mcp_server,
        "create_layer_annotation",
        {
            "layer_id": 1,
            "short_descr": "Deploy",
            "start_dttm": "2026-01-02T00:00:00",
            "end_dttm": "2026-01-01T00:00:00",
        },
    )

    assert data["error_type"] == "ValidationError"
    assert "End date" in data["error"]


# ---------------------------------------------------------------------------
# update_layer_annotation
# ---------------------------------------------------------------------------


@patch.object(update_annotation_module, "UpdateAnnotationCommand")
@pytest.mark.asyncio
async def test_update_layer_annotation_partial(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.return_value = make_annotation()

    data = await call(
        mcp_server,
        "update_layer_annotation",
        {"layer_id": 1, "annotation_id": 42, "long_descr": "Updated"},
    )

    assert data["id"] == 42
    # Partial update scoped to the layer, mirroring the REST update.
    mock_command_cls.assert_called_once_with(
        42, {"long_descr": "Updated", "layer": 1}, layer_id=1
    )


@patch.object(update_annotation_module, "UpdateAnnotationCommand")
@pytest.mark.asyncio
async def test_update_layer_annotation_not_in_layer(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.side_effect = AnnotationNotFoundError()

    data = await call(
        mcp_server,
        "update_layer_annotation",
        {"layer_id": 2, "annotation_id": 42, "long_descr": "Updated"},
    )

    assert data["error_type"] == "not_found"


@pytest.mark.asyncio
async def test_update_layer_annotation_no_fields(mcp_server: object) -> None:
    data = await call(
        mcp_server,
        "update_layer_annotation",
        {"layer_id": 1, "annotation_id": 42},
    )
    assert data["error_type"] == "ValidationError"


@pytest.mark.asyncio
async def test_update_layer_annotation_null_start_dttm(
    mcp_server: object,
) -> None:
    data = await call(
        mcp_server,
        "update_layer_annotation",
        {"layer_id": 1, "annotation_id": 42, "start_dttm": None},
    )
    assert data["error_type"] == "ValidationError"


# ---------------------------------------------------------------------------
# delete_layer_annotation
# ---------------------------------------------------------------------------


@patch.object(delete_annotation_module, "DeleteAnnotationCommand")
@pytest.mark.asyncio
async def test_delete_layer_annotation_success(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    data = await call(
        mcp_server,
        "delete_layer_annotation",
        {"layer_id": 1, "annotation_id": 42},
    )

    assert data["success"] is True
    assert data["deleted_id"] == 42
    assert data["layer_id"] == 1
    mock_command_cls.assert_called_once_with([42], layer_id=1)


@patch.object(delete_annotation_module, "DeleteAnnotationCommand")
@pytest.mark.asyncio
async def test_delete_layer_annotation_not_found(
    mock_command_cls: MagicMock, mcp_server: object
) -> None:
    mock_command_cls.return_value.run.side_effect = AnnotationNotFoundError()

    data = await call(
        mcp_server,
        "delete_layer_annotation",
        {"layer_id": 1, "annotation_id": 999},
    )

    assert data["success"] is False
    assert data["error_type"] == "not_found"


# ---------------------------------------------------------------------------
# RBAC: every write tool requires can_write on Annotation, mirroring the
# REST APIs (class_permission_name="Annotation", write for post/put/delete).
# ---------------------------------------------------------------------------

WRITE_TOOL_REQUESTS = [
    ("create_annotation_layer", {"name": "Denied"}),
    ("update_annotation_layer", {"id": 1, "name": "Denied"}),
    ("delete_annotation_layer", {"id": 1}),
    (
        "create_layer_annotation",
        {
            "layer_id": 1,
            "short_descr": "Denied",
            "start_dttm": "2026-01-01T00:00:00",
            "end_dttm": "2026-01-02T00:00:00",
        },
    ),
    (
        "update_layer_annotation",
        {"layer_id": 1, "annotation_id": 42, "long_descr": "Denied"},
    ),
    ("delete_layer_annotation", {"layer_id": 1, "annotation_id": 42}),
]


@pytest.mark.parametrize("tool,payload", WRITE_TOOL_REQUESTS)
@pytest.mark.asyncio
async def test_write_tool_rbac_denied(
    tool: str, payload: dict, mcp_server: object, app: Flask
) -> None:
    """A caller lacking can_write on Annotation is rejected before the
    tool body runs."""
    app.config["MCP_RBAC_ENABLED"] = True
    try:
        mock_sm = MagicMock()
        mock_sm.can_access = MagicMock(return_value=False)
        with patch("superset.mcp_service.auth.security_manager", mock_sm):
            async with Client(mcp_server) as client:
                with pytest.raises(ToolError):
                    await client.call_tool(tool, {"request": payload})
        mock_sm.can_access.assert_called_with("can_write", "Annotation")
    finally:
        app.config.pop("MCP_RBAC_ENABLED", None)
