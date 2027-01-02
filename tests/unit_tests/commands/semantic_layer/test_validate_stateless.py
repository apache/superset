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
"""``validate()`` must not leave command state changed.

SIP-99C: ``run()`` consumes what validation returns. A later ``validate()``
must not be required for that data to exist on the command.
"""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.commands.semantic_layer.create import CreateSemanticViewCommand
from superset.commands.semantic_layer.delete import (
    BulkDeleteSemanticViewCommand,
    DeleteSemanticLayerCommand,
    DeleteSemanticViewCommand,
)
from superset.commands.semantic_layer.exceptions import (
    SemanticLayerInvalidError,
    SemanticLayerNotFoundError,
    SemanticViewInvalidError,
    SemanticViewNotFoundError,
)
from superset.commands.semantic_layer.update import (
    ClearSemanticLayerCacheCommand,
    UpdateSemanticLayerCommand,
    UpdateSemanticViewCommand,
)
from superset.constants import PASSWORD_MASK


def _assert_unchanged(command: Any) -> None:
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command.__dict__ == before


def _view_layer(prepared: dict[str, Any]) -> MagicMock:
    layer = MagicMock()
    layer.implementation.prepare_view_configuration.return_value = prepared
    layer.implementation.get_semantic_view.return_value = MagicMock()
    return layer


def test_create_semantic_view_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    prepared = {"format_version": 2, "selections": []}
    mocker.patch(
        "superset.commands.semantic_layer.create.SemanticLayerDAO.find_by_uuid",
        return_value=_view_layer(prepared),
    )
    mocker.patch(
        "superset.commands.semantic_layer.create.SemanticViewDAO.validate_uniqueness",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.semantic_layer.create.current_user_can_modify_object",
        return_value=True,
    )
    submitted = {
        "name": "orders",
        "semantic_layer_uuid": "layer",
        "configuration": {"picker": "day"},
    }
    command = CreateSemanticViewCommand(submitted)

    _assert_unchanged(command)
    properties = command._validated_properties()  # noqa: SLF001

    assert command._properties == submitted  # noqa: SLF001
    assert properties["configuration"] == prepared
    assert submitted["configuration"] == {"picker": "day"}


def test_create_semantic_view_validate_restores_state_when_layer_is_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.semantic_layer.create.SemanticLayerDAO.find_by_uuid",
        return_value=None,
    )
    command = CreateSemanticViewCommand(
        {"name": "orders", "semantic_layer_uuid": "missing"}
    )
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SemanticLayerNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_create_semantic_view_validate_restores_state_when_configuration_is_invalid(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.semantic_layer.create.SemanticLayerDAO.find_by_uuid",
        return_value=_view_layer({}),
    )
    mocker.patch(
        "superset.commands.semantic_layer.create.current_user_can_modify_object",
        return_value=True,
    )
    command = CreateSemanticViewCommand(
        {
            "name": "orders",
            "semantic_layer_uuid": "layer",
            "configuration": "{not json",
        }
    )
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SemanticViewInvalidError):
        command.validate()

    assert command.__dict__ == before


def test_update_semantic_view_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    prepared = {"grain_config_version": 2, "dimensions": []}
    model = MagicMock()
    model.name = "saved"
    model.uuid = "view-uuid"
    model.semantic_layer_uuid = "layer-uuid"
    model.configuration = '{"dimensions": ["time__day"]}'
    model.semantic_layer.implementation.prepare_view_configuration.return_value = (
        prepared
    )
    model.semantic_layer.implementation.get_semantic_view.return_value = MagicMock()
    mocker.patch(
        "superset.commands.semantic_layer.update.SemanticViewDAO.find_by_id",
        return_value=model,
    )
    mocker.patch(
        "superset.commands.semantic_layer.update.SemanticViewDAO.validate_update_uniqueness",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.semantic_layer.update.current_user_can_modify_object",
        return_value=True,
    )
    submitted: dict[str, Any] = {"configuration": {"dimensions": []}}
    command = UpdateSemanticViewCommand(9, submitted)

    _assert_unchanged(command)
    loaded, properties = command._validated_model_and_properties()  # noqa: SLF001

    assert loaded is model
    assert command._properties == submitted  # noqa: SLF001
    assert properties["configuration"] == prepared
    assert submitted["configuration"] == {"dimensions": []}


def test_update_semantic_view_run_does_not_depend_on_validate_state(
    mocker: MockerFixture,
) -> None:
    model = MagicMock(configuration="{}")
    dao = mocker.patch("superset.commands.semantic_layer.update.SemanticViewDAO")
    dao.find_by_id.return_value = model
    dao.update.return_value = model
    mocker.patch(
        "superset.commands.semantic_layer.update.current_user_can_modify_object",
        return_value=True,
    )
    command = UpdateSemanticViewCommand(1, {"description": "Updated"})

    command.validate()
    assert not hasattr(command, "_model")
    assert command.run() is model
    dao.update.assert_called_once_with(model, attributes={"description": "Updated"})


def test_update_semantic_view_validate_restores_state_when_view_is_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.semantic_layer.update.SemanticViewDAO.find_by_id",
        return_value=None,
    )
    command = UpdateSemanticViewCommand(1, {"description": "Updated"})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SemanticViewNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_update_semantic_layer_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    model = MagicMock()
    model.name = "old"
    model.type = "snowflake"
    model.configuration = '{"password": "hunter2"}'
    restored = {"password": "hunter2"}
    dao = mocker.patch("superset.commands.semantic_layer.update.SemanticLayerDAO")
    dao.validate_update_uniqueness.return_value = True
    mocker.patch(
        "superset.commands.semantic_layer.update._load_modifiable_layer",
        return_value=model,
    )
    mocker.patch(
        "superset.commands.semantic_layer.update.unmask_stored_configuration",
        return_value=restored,
    )
    mocker.patch(
        "superset.commands.semantic_layer.update.validate_configuration",
    )
    mocker.patch.dict(
        "superset.commands.semantic_layer.update.registry",
        {"snowflake": MagicMock()},
        clear=True,
    )
    submitted = {"name": "old", "configuration": {"password": PASSWORD_MASK}}
    command = UpdateSemanticLayerCommand("layer-uuid", submitted)

    _assert_unchanged(command)
    loaded, properties, *_ = command._validated_model_and_properties()  # noqa: SLF001

    assert loaded is model
    assert command._properties == submitted  # noqa: SLF001
    assert properties["configuration"] == restored
    assert submitted["configuration"] == {"password": PASSWORD_MASK}


def test_update_semantic_layer_rename_locks_layer_and_views(
    mocker: MockerFixture,
) -> None:
    model = MagicMock()
    model.name = "old"
    model.uuid = "layer-uuid"
    dao = mocker.patch("superset.commands.semantic_layer.update.SemanticLayerDAO")
    dao.validate_update_uniqueness.return_value = True
    mocker.patch(
        "superset.commands.semantic_layer.update._load_modifiable_layer",
        return_value=model,
    )

    command = UpdateSemanticLayerCommand("layer-uuid", {"name": "new"})

    # The rename lock is taken by ``run()``, once validation has finished.
    command.validate()
    dao.lock_with_views.assert_not_called()

    command.run()
    dao.lock_with_views.assert_called_once_with("layer-uuid")


def test_update_semantic_layer_validate_restores_state_when_name_is_taken(
    mocker: MockerFixture,
) -> None:
    model = MagicMock()
    model.name = "old"
    mocker.patch(
        "superset.commands.semantic_layer.update._load_modifiable_layer",
        return_value=model,
    )
    mocker.patch(
        "superset.commands.semantic_layer.update.SemanticLayerDAO.validate_update_uniqueness",
        return_value=False,
    )
    command = UpdateSemanticLayerCommand("layer-uuid", {"name": "taken"})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SemanticLayerInvalidError):
        command.validate()

    assert command.__dict__ == before


def test_clear_semantic_layer_cache_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    security = mocker.patch(
        "superset.commands.semantic_layer.update.security_manager",
        new=MagicMock(),
    )
    security.is_guest_user.return_value = False
    security.can_access.return_value = True
    mocker.patch(
        "superset.commands.semantic_layer.update._load_modifiable_layer",
        return_value=MagicMock(),
    )

    _assert_unchanged(ClearSemanticLayerCacheCommand("layer-uuid"))


def test_clear_semantic_layer_cache_validate_restores_state_when_forbidden(
    mocker: MockerFixture,
) -> None:
    from superset.commands.semantic_layer.exceptions import SemanticLayerForbiddenError

    security = mocker.patch(
        "superset.commands.semantic_layer.update.security_manager",
        new=MagicMock(),
    )
    security.is_guest_user.return_value = True
    command = ClearSemanticLayerCacheCommand("layer-uuid")
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SemanticLayerForbiddenError):
        command.validate()

    assert command.__dict__ == before


def test_delete_semantic_layer_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    model = MagicMock()
    dao = mocker.patch("superset.commands.semantic_layer.delete.SemanticLayerDAO")
    dao.find_by_uuid.return_value = model
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.semantic_layer.delete._layer_view_states",
        return_value=(0, 0),
    )
    command = DeleteSemanticLayerCommand("layer-uuid")

    _assert_unchanged(command)
    assert command.run() is None
    dao.delete.assert_called_once_with([model])
    assert not hasattr(command, "_model")


def test_delete_semantic_layer_validate_restores_state_when_layer_is_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO.find_by_uuid",
        return_value=None,
    )
    command = DeleteSemanticLayerCommand("missing")
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SemanticLayerNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_delete_semantic_view_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    model = MagicMock()
    dao = mocker.patch("superset.commands.semantic_layer.delete.SemanticViewDAO")
    dao.find_by_id.return_value = model
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    mocker.patch("superset.commands.semantic_layer.delete._raise_for_dependents")
    command = DeleteSemanticViewCommand(42)

    _assert_unchanged(command)
    command.run()
    dao.delete.assert_called_once_with([model])
    assert not hasattr(command, "_model")


def test_delete_semantic_view_validate_restores_state_when_view_is_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO.find_by_id",
        return_value=None,
    )
    command = DeleteSemanticViewCommand(42)
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SemanticViewNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_bulk_delete_semantic_view_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    models = [MagicMock(), MagicMock()]
    dao = mocker.patch("superset.commands.semantic_layer.delete.SemanticViewDAO")
    dao.find_by_ids.return_value = models
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    mocker.patch("superset.commands.semantic_layer.delete._raise_for_dependents")
    command = BulkDeleteSemanticViewCommand([1, 2])

    _assert_unchanged(command)
    command.run()
    dao.delete.assert_called_once_with(models)
    assert not hasattr(command, "_models")


def test_bulk_delete_semantic_view_validate_restores_state_when_a_view_is_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO.find_by_ids",
        return_value=[MagicMock()],
    )
    command = BulkDeleteSemanticViewCommand([1, 2])
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SemanticViewNotFoundError):
        command.validate()

    assert command.__dict__ == before
