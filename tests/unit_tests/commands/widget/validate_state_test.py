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

import pytest
from pytest_mock import MockerFixture

from superset.canvas.definition.ops import WidgetContentError
from superset.commands.base import BaseCommand
from superset.commands.widget.create import CreateWidgetCommand
from superset.commands.widget.delete import DeleteWidgetCommand
from superset.commands.widget.exceptions import (
    WidgetForbiddenError,
    WidgetInvalidError,
    WidgetNotFoundError,
    WidgetRevisionConflictError,
)
from superset.commands.widget.update import UpdateWidgetCommand

# Metric tiles: the widget API refuses new props for a widget of a structural
# type, such as markdown.
TILE = {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
SUM_TILE = {"dataBinding": {"datasetId": 1, "metrics": ["sum"]}}


def _assert_validate_leaves_state_unchanged(command: BaseCommand) -> None:
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command.__dict__ == before


def test_create_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    dao = mocker.patch("superset.commands.widget.create.WidgetDAO")
    dao.create.return_value = MagicMock()
    mocker.patch("superset.commands.widget.create.populate_subjects")
    mocker.patch(
        "superset.commands.widget.utils.entity_props",
        return_value=(TILE, 1),
    )
    submitted = {"widget_type": "metric-tile", "name": "Notes", "props": TILE}
    command = CreateWidgetCommand(submitted)

    _assert_validate_leaves_state_unchanged(command)
    assert command._properties == submitted  # noqa: SLF001

    CreateWidgetCommand.run.__wrapped__(command)
    created = dao.create.call_args.kwargs["attributes"]
    assert created["props"] == TILE
    assert created["schema_version"] == 1
    assert submitted == {
        "widget_type": "metric-tile",
        "name": "Notes",
        "props": TILE,
    }


def test_create_validate_leaves_state_unchanged_when_props_are_invalid(
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.commands.widget.create.populate_subjects")
    mocker.patch(
        "superset.commands.widget.utils.entity_props",
        side_effect=WidgetContentError("props", {"/props": ["nope"]}),
    )
    command = CreateWidgetCommand({"widget_type": "metric-tile", "props": {}})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(WidgetInvalidError):
        command.validate()

    assert command.__dict__ == before


def test_update_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    model = MagicMock(revision=3, widget_type="metric-tile", props=TILE)
    dao = mocker.patch("superset.commands.widget.update.WidgetDAO")
    dao.find_by_id.return_value = model
    dao.update.return_value = model
    mocker.patch("superset.commands.widget.update.security_manager")
    mocker.patch("superset.commands.widget.update.db")

    def fill(
        loaded: MagicMock, properties: dict[str, Any], exceptions: list[object]
    ) -> None:
        properties["editors"] = [loaded.id]

    mocker.patch("superset.commands.widget.update.compute_subjects", side_effect=fill)
    mocker.patch(
        "superset.commands.widget.utils.entity_props",
        return_value=(SUM_TILE, 2),
    )
    submitted = {"name": "Renamed", "props": SUM_TILE}
    command = UpdateWidgetCommand("abc", submitted, expected_revision=3)

    _assert_validate_leaves_state_unchanged(command)
    assert command._properties == submitted  # noqa: SLF001
    assert not hasattr(command, "_model")

    UpdateWidgetCommand.run.__wrapped__(command)
    written = dao.update.call_args.args[1]
    assert written["editors"] == [model.id]
    assert written["props"] == SUM_TILE
    assert written["schema_version"] == 2
    assert written["revision"] == 4
    assert submitted == {"name": "Renamed", "props": SUM_TILE}


def test_update_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.widget.update.WidgetDAO")
    dao.find_by_id.return_value = None
    command = UpdateWidgetCommand("missing", {"name": "Renamed"})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(WidgetNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_update_validate_leaves_state_unchanged_on_revision_conflict(
    mocker: MockerFixture,
) -> None:
    model = MagicMock(revision=4)
    dao = mocker.patch("superset.commands.widget.update.WidgetDAO")
    dao.find_by_id.return_value = model
    mocker.patch("superset.commands.widget.update.security_manager")
    command = UpdateWidgetCommand("abc", {"name": "Renamed"}, expected_revision=1)
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(WidgetRevisionConflictError):
        command.validate()

    assert command.__dict__ == before


def test_delete_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    model = MagicMock()
    dao = mocker.patch("superset.commands.widget.delete.WidgetDAO")
    dao.find_by_id.return_value = model
    mocker.patch("superset.commands.widget.delete.security_manager")
    command = DeleteWidgetCommand("abc")

    _assert_validate_leaves_state_unchanged(command)

    DeleteWidgetCommand.run.__wrapped__(command)
    dao.delete.assert_called_once_with([model])
    assert not hasattr(command, "_model")


def test_delete_validate_leaves_state_unchanged_when_forbidden(
    mocker: MockerFixture,
) -> None:
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    dao = mocker.patch("superset.commands.widget.delete.WidgetDAO")
    dao.find_by_id.return_value = MagicMock()
    security_manager = mocker.patch(
        "superset.commands.widget.delete.security_manager",
        new_callable=MagicMock,
    )

    def deny(*_args: object, **_kwargs: object) -> None:
        raise SupersetSecurityException(
            SupersetError(
                message="Not an editor",
                error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
                level=ErrorLevel.ERROR,
            )
        )

    # The patched manager is an AsyncMock, whose child calls swallow a
    # synchronous raise until awaited. Editorship is synchronous.
    security_manager.raise_for_editorship = MagicMock(side_effect=deny)
    command = DeleteWidgetCommand("abc")
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(WidgetForbiddenError):
        command.validate()

    assert command.__dict__ == before
