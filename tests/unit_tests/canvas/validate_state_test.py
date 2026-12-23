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

import copy
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from superset.commands.canvas.convert_dashboard import ConvertDashboardToCanvasCommand
from superset.commands.canvas.create import CreateCanvasCommand
from superset.commands.canvas.delete import DeleteCanvasCommand
from superset.commands.canvas.exceptions import (
    CanvasInvalidError,
    CanvasNotFoundError,
)
from superset.commands.canvas.placement_data import GetPlacementDataCommand
from superset.commands.canvas.restore_version import RestoreCanvasVersionCommand
from superset.commands.canvas.update import UpdateCanvasCommand
from tests.unit_tests.canvas.fixtures import FakeResolver


def _assert_validate_leaves_state_unchanged(command: Any) -> None:
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command.__dict__ == before


def test_create_validate_does_not_mutate_state(
    mocker: MockerFixture, widget_types: FakeResolver
) -> None:
    dao = mocker.patch("superset.commands.canvas.create.CanvasDAO")
    dao.create.return_value = MagicMock()

    def fill(properties: dict[str, Any], exceptions: list[object]) -> None:
        properties["editors"] = [7]

    mocker.patch("superset.commands.canvas.create.populate_subjects", side_effect=fill)
    mocker.patch("superset.commands.canvas.create.validate_metadata")
    submitted = {"title": "Exec overview"}
    command = CreateCanvasCommand(submitted)

    _assert_validate_leaves_state_unchanged(command)
    assert command._properties == submitted  # noqa: SLF001

    CreateCanvasCommand.run.__wrapped__(command)  # noqa: SLF001
    created = dao.create.call_args.kwargs["attributes"]
    assert created["editors"] == [7]
    assert created["revision"] == 1
    assert submitted == {"title": "Exec overview"}


def test_create_validate_leaves_state_unchanged_when_invalid(
    mocker: MockerFixture, widget_types: FakeResolver
) -> None:
    mocker.patch("superset.commands.canvas.create.populate_subjects")
    command = CreateCanvasCommand({"title": "x", "definition": {"version": 2}})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(CanvasInvalidError):
        command.validate()

    assert command.__dict__ == before


def test_update_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    model = MagicMock(id=1)
    dao = mocker.patch("superset.commands.canvas.update.CanvasDAO")
    dao.find_by_id.return_value = model
    dao.update.return_value = model
    mocker.patch(
        "superset.commands.canvas.update.security_manager", new_callable=MagicMock
    )
    mocker.patch("superset.commands.canvas.update.raise_if_managed_externally")
    mocker.patch("superset.commands.canvas.update.validate_metadata")

    def fill(
        loaded: MagicMock,
        properties: dict[str, Any],
        exceptions: list[object],
    ) -> None:
        properties["editors"] = [loaded.id]

    mocker.patch("superset.commands.canvas.update.compute_subjects", side_effect=fill)
    submitted = {"title": "Renamed"}
    command = UpdateCanvasCommand(1, submitted)

    _assert_validate_leaves_state_unchanged(command)
    assert command._properties == submitted  # noqa: SLF001
    assert not hasattr(command, "_model")

    UpdateCanvasCommand._update.__wrapped__(command)  # noqa: SLF001
    assert dao.update.call_args.args[1]["editors"] == [model.id]
    assert submitted == {"title": "Renamed"}


def test_update_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.canvas.update.CanvasDAO")
    dao.find_by_id.return_value = None
    command = UpdateCanvasCommand(1, {"title": "Renamed"})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(CanvasNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_delete_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    models = [MagicMock(), MagicMock()]
    dao = mocker.patch("superset.commands.canvas.delete.CanvasDAO")
    dao.find_by_ids.return_value = models
    mocker.patch(
        "superset.commands.canvas.delete.security_manager", new_callable=MagicMock
    )
    command = DeleteCanvasCommand([1, 2])

    _assert_validate_leaves_state_unchanged(command)
    assert not hasattr(command, "_models")

    DeleteCanvasCommand.run.__wrapped__(command)  # noqa: SLF001
    dao.delete.assert_called_once_with(models)


def test_delete_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.canvas.delete.CanvasDAO")
    dao.find_by_ids.return_value = [MagicMock()]
    command = DeleteCanvasCommand([1, 2])
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(CanvasNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_placement_data_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    canvas = MagicMock(id=100)
    dao = mocker.patch("superset.commands.canvas.placement_data.CanvasDAO")
    dao.find_by_id_or_uuid.return_value = canvas
    dao.load.return_value = {
        "nodes": {"chart": {"props": {"dataBinding": {"datasetId": 1}}}}
    }
    mocker.patch(
        "superset.commands.canvas.placement_data.source_of", return_value="dataset"
    )
    query = mocker.patch(
        "superset.commands.canvas.placement_data.run_binding",
        return_value=MagicMock(),
    )
    command = GetPlacementDataCommand("100", "chart", [])

    _assert_validate_leaves_state_unchanged(command)
    assert not hasattr(command, "_binding")

    command.run()
    query.assert_called_once_with({"datasetId": 1}, [])


def test_placement_data_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.canvas.placement_data.CanvasDAO")
    dao.find_by_id_or_uuid.return_value = None
    command = GetPlacementDataCommand("100", "chart", [])
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(CanvasNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_restore_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    canvas = MagicMock(id=9, is_managed_externally=False)
    mocker.patch(
        "superset.commands.canvas.restore_version.capture_enabled", return_value=True
    )
    dao = mocker.patch("superset.commands.canvas.restore_version.CanvasDAO")
    dao.find_by_id_or_uuid.return_value = canvas
    mocker.patch(
        "superset.commands.canvas.restore_version.security_manager",
        new_callable=MagicMock,
    )
    command = RestoreCanvasVersionCommand(uuid4(), uuid4())

    _assert_validate_leaves_state_unchanged(command)
    assert not hasattr(command, "_canvas_id")


def test_restore_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.canvas.restore_version.capture_enabled", return_value=True
    )
    dao = mocker.patch("superset.commands.canvas.restore_version.CanvasDAO")
    dao.find_by_id_or_uuid.return_value = None
    command = RestoreCanvasVersionCommand(uuid4(), uuid4())
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(CanvasNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_convert_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    dashboard = MagicMock()
    mocker.patch(
        "superset.commands.canvas.convert_dashboard.DashboardDAO.get_by_id_or_slug",
        return_value=dashboard,
    )
    command = ConvertDashboardToCanvasCommand("sales")

    _assert_validate_leaves_state_unchanged(command)
    assert not hasattr(command, "_dashboard")
