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

from superset.commands.theme.create import CreateThemeCommand
from superset.commands.theme.delete import DeleteThemeCommand
from superset.commands.theme.exceptions import (
    SystemThemeProtectedError,
    ThemeInvalidError,
    ThemeNotFoundError,
)
from superset.commands.theme.set_system_theme import (
    SetSystemDarkThemeCommand,
    SetSystemDefaultThemeCommand,
)
from superset.commands.theme.update import UpdateThemeCommand


def _assert_validate_leaves_state_unchanged(command: Any) -> None:
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command.__dict__ == before


def _regular_theme() -> MagicMock:
    return MagicMock(
        id=1,
        is_system=False,
        is_system_default=False,
        is_system_dark=False,
    )


def test_create_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    dao = mocker.patch("superset.commands.theme.create.ThemeDAO")
    dao.create.return_value = MagicMock()

    def fill(
        properties: dict[str, Any],
        exceptions: list[object],
        include_viewers: bool = False,
    ) -> None:
        properties["editors"] = [7]

    mocker.patch("superset.commands.theme.create.populate_subjects", side_effect=fill)
    submitted = {"theme_name": "Renamed"}
    command = CreateThemeCommand(submitted)

    _assert_validate_leaves_state_unchanged(command)
    assert command._properties == submitted  # noqa: SLF001

    CreateThemeCommand.run.__wrapped__(command)
    created = dao.create.call_args.kwargs["attributes"]
    assert created["editors"] == [7]
    assert created["is_system"] is False
    assert submitted == {"theme_name": "Renamed"}


def test_create_validate_leaves_state_unchanged_when_invalid(
    mocker: MockerFixture,
) -> None:
    from marshmallow import ValidationError

    mocker.patch(
        "superset.commands.theme.create.populate_subjects",
        side_effect=lambda properties, exceptions, **kwargs: exceptions.append(
            ValidationError("no editors")
        ),
    )
    command = CreateThemeCommand({"theme_name": "Renamed"})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(ThemeInvalidError):
        command.validate()

    assert command.__dict__ == before


def test_update_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    model = _regular_theme()
    dao = mocker.patch("superset.commands.theme.update.ThemeDAO")
    dao.find_by_id.return_value = model
    dao.update.return_value = model
    mocker.patch("superset.commands.theme.update.security_manager")

    def fill(
        loaded: MagicMock,
        properties: dict[str, Any],
        exceptions: list[object],
        include_viewers: bool = True,
    ) -> None:
        properties["editors"] = [loaded.id]

    mocker.patch("superset.commands.theme.update.compute_subjects", side_effect=fill)
    submitted = {"theme_name": "Renamed"}
    command = UpdateThemeCommand(1, submitted)

    _assert_validate_leaves_state_unchanged(command)
    assert command._properties == submitted  # noqa: SLF001
    assert not hasattr(command, "_model")

    UpdateThemeCommand.run.__wrapped__(command)
    assert dao.update.call_args.args[1]["editors"] == [model.id]
    assert submitted == {"theme_name": "Renamed"}


def test_update_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.theme.update.ThemeDAO")
    dao.find_by_id.return_value = None
    command = UpdateThemeCommand(1, {"theme_name": "Renamed"})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(ThemeNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_delete_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    models = [_regular_theme(), _regular_theme()]
    dao = mocker.patch("superset.commands.theme.delete.ThemeDAO")
    dao.find_by_ids.return_value = models
    mocker.patch("superset.commands.theme.delete.security_manager")
    mocker.patch.object(DeleteThemeCommand, "_dissociate_dashboards")
    command = DeleteThemeCommand([1, 2])

    _assert_validate_leaves_state_unchanged(command)

    DeleteThemeCommand.run.__wrapped__(command)
    dao.delete.assert_called_once_with(models)
    assert "_models" not in command.__dict__
    assert "_dashboard_usage" not in command.__dict__


def test_delete_validate_leaves_state_unchanged_when_protected(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.theme.delete.ThemeDAO")
    dao.find_by_ids.return_value = [MagicMock(is_system=True)]
    command = DeleteThemeCommand([1])
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(SystemThemeProtectedError):
        command.validate()

    assert command.__dict__ == before


def test_get_dashboard_usage_loads_themes_itself(mocker: MockerFixture) -> None:
    theme = _regular_theme()
    theme.id = 5
    dao = mocker.patch("superset.commands.theme.delete.ThemeDAO")
    dao.find_by_ids.return_value = [theme]
    mocker.patch("superset.commands.theme.delete.security_manager")
    query = mocker.patch("superset.commands.theme.delete.db.session.query")
    query.return_value.filter.return_value.all.return_value = [(5, "Sales")]
    command = DeleteThemeCommand([5])

    _assert_validate_leaves_state_unchanged(command)
    assert command.get_dashboard_usage() == {5: ["Sales"]}
    assert "_dashboard_usage" not in command.__dict__


def test_get_dashboard_usage_is_empty_when_delete_is_refused(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.theme.delete.ThemeDAO")
    dao.find_by_ids.return_value = []
    command = DeleteThemeCommand([5])

    assert command.get_dashboard_usage() == {}


def test_set_system_default_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    theme = MagicMock()
    dao = mocker.patch("superset.commands.theme.set_system_theme.ThemeDAO")
    dao.find_by_id.return_value = theme
    session = mocker.patch("superset.commands.theme.set_system_theme.db.session")
    command = SetSystemDefaultThemeCommand(1)

    _assert_validate_leaves_state_unchanged(command)
    assert not hasattr(command, "_theme")

    SetSystemDefaultThemeCommand.run.__wrapped__(command)
    assert theme.is_system_default is True
    session.add.assert_called_once_with(theme)


def test_set_system_dark_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    theme = MagicMock()
    dao = mocker.patch("superset.commands.theme.set_system_theme.ThemeDAO")
    dao.find_by_id.return_value = theme
    session = mocker.patch("superset.commands.theme.set_system_theme.db.session")
    command = SetSystemDarkThemeCommand(2)

    _assert_validate_leaves_state_unchanged(command)
    assert not hasattr(command, "_theme")

    SetSystemDarkThemeCommand.run.__wrapped__(command)
    assert theme.is_system_dark is True
    session.add.assert_called_once_with(theme)


def test_set_system_default_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.theme.set_system_theme.ThemeDAO")
    dao.find_by_id.return_value = None
    command = SetSystemDefaultThemeCommand(999)
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(ThemeNotFoundError):
        command.validate()

    assert command.__dict__ == before
