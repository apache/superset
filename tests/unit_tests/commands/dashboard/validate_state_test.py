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

from superset.commands.base import BaseCommand
from superset.commands.dashboard.delete import DeleteDashboardCommand
from superset.commands.dashboard.exceptions import (
    DashboardDeleteFailedReportsExistError,
    DashboardForbiddenError,
    DashboardNotFoundError,
)
from superset.commands.dashboard.export_example import ExportExampleCommand
from superset.commands.dashboard.fave import AddFavoriteDashboardCommand
from superset.commands.dashboard.unfave import DelFavoriteDashboardCommand
from superset.commands.dashboard.update import (
    UpdateDashboardChartCustomizationsCommand,
    UpdateDashboardColorsConfigCommand,
    UpdateDashboardCommand,
    UpdateDashboardNativeFiltersCommand,
)


def _assert_validate_leaves_state_unchanged(command: BaseCommand) -> None:
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command.__dict__ == before


def _wire_update(mocker: MockerFixture, model: MagicMock) -> MagicMock:
    dao = mocker.patch("superset.commands.dashboard.update.DashboardDAO")
    dao.find_by_id.return_value = model
    dao.validate_update_slug_uniqueness.return_value = True
    mocker.patch("superset.commands.dashboard.update.security_manager")
    mocker.patch("superset.commands.dashboard.update.validate_tags")
    return dao


def test_update_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    model = MagicMock(id=1, tags=[], css="", is_managed_externally=False)
    dao = _wire_update(mocker, model)

    def fill(
        loaded: MagicMock, properties: dict[str, Any], exceptions: list[object]
    ) -> None:
        properties["editors"] = [loaded.id]

    mocker.patch(
        "superset.commands.dashboard.update.compute_subjects", side_effect=fill
    )
    submitted = {"dashboard_title": "Renamed"}
    command = UpdateDashboardCommand(1, submitted)

    _assert_validate_leaves_state_unchanged(command)
    assert command._properties == submitted  # noqa: SLF001

    mocker.patch("superset.commands.dashboard.update.db")
    UpdateDashboardCommand.run.__wrapped__(command)
    assert dao.update.call_args.args[1]["editors"] == [1]
    assert submitted == {"dashboard_title": "Renamed"}


def test_update_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.dashboard.update.DashboardDAO")
    dao.find_by_id.return_value = None
    command = UpdateDashboardCommand(1, {"dashboard_title": "Renamed"})
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(DashboardNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_colors_validate_does_not_store_the_dashboard(mocker: MockerFixture) -> None:
    model = MagicMock(
        id=1,
        tags=[],
        css=None,
        is_managed_externally=False,
        json_metadata="{}",
    )
    _wire_update(mocker, model)
    mocker.patch("superset.commands.dashboard.update.compute_subjects")
    command = UpdateDashboardColorsConfigCommand(
        1, {"color_scheme_domain": ["#ffffff"]}
    )

    _assert_validate_leaves_state_unchanged(command)
    assert command._model is None  # noqa: SLF001


def test_native_filters_validate_does_not_store_the_dashboard(
    mocker: MockerFixture,
) -> None:
    model = MagicMock(
        id=1,
        tags=[],
        css=None,
        is_managed_externally=False,
        params_dict={},
    )
    _wire_update(mocker, model)
    mocker.patch("superset.commands.dashboard.update.compute_subjects")
    mocker.patch(
        "superset.commands.dashboard.update.feature_flag_manager.is_feature_enabled",
        return_value=False,
    )
    command = UpdateDashboardNativeFiltersCommand(1, {"modified": []})

    _assert_validate_leaves_state_unchanged(command)
    assert command._model is None  # noqa: SLF001


def test_chart_customizations_validate_does_not_store_the_dashboard(
    mocker: MockerFixture,
) -> None:
    model = MagicMock(id=1, tags=[], css=None, is_managed_externally=False)
    _wire_update(mocker, model)
    mocker.patch("superset.commands.dashboard.update.compute_subjects")
    command = UpdateDashboardChartCustomizationsCommand(
        1, {"chart_customization_config": []}
    )

    _assert_validate_leaves_state_unchanged(command)
    assert command._model is None  # noqa: SLF001


def test_delete_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    models = [MagicMock(), MagicMock()]
    dao = mocker.patch("superset.commands.dashboard.delete.DashboardDAO")
    dao.find_by_ids.return_value = models
    mocker.patch(
        "superset.commands.dashboard.delete.ReportScheduleDAO.find_by_dashboard_ids",
        return_value=[],
    )
    mocker.patch("superset.commands.dashboard.delete.security_manager")
    command = DeleteDashboardCommand([1, 2])

    _assert_validate_leaves_state_unchanged(command)

    DeleteDashboardCommand.run.__wrapped__(command)
    dao.delete.assert_called_once_with(models)
    assert not hasattr(command, "_models")


def test_delete_validate_leaves_state_unchanged_when_reports_block_it(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.dashboard.delete.DashboardDAO")
    dao.find_by_ids.return_value = [MagicMock()]
    report = MagicMock()
    report.name = "Nightly"
    mocker.patch(
        "superset.commands.dashboard.delete.ReportScheduleDAO.find_by_dashboard_ids",
        return_value=[report],
    )
    command = DeleteDashboardCommand([1])
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(DashboardDeleteFailedReportsExistError):
        command.validate()

    assert command.__dict__ == before


def test_add_favorite_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    dashboard = MagicMock()
    dao = mocker.patch("superset.commands.dashboard.fave.DashboardDAO")
    dao.get_by_id_or_slug.return_value = dashboard
    command = AddFavoriteDashboardCommand(7)

    _assert_validate_leaves_state_unchanged(command)

    AddFavoriteDashboardCommand.run.__wrapped__(command)
    dao.add_favorite.assert_called_once_with(dashboard)
    assert not hasattr(command, "_dashboard")


def test_add_favorite_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.dashboard.fave.DashboardDAO")
    dao.get_by_id_or_slug.side_effect = DashboardNotFoundError()
    command = AddFavoriteDashboardCommand(7)
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(DashboardNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_del_favorite_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    dashboard = MagicMock()
    dao = mocker.patch("superset.commands.dashboard.unfave.DashboardDAO")
    dao.get_by_id_or_slug.return_value = dashboard
    command = DelFavoriteDashboardCommand(7)

    _assert_validate_leaves_state_unchanged(command)

    DelFavoriteDashboardCommand.run.__wrapped__(command)
    dao.remove_favorite.assert_called_once_with(dashboard)
    assert not hasattr(command, "_dashboard")


def test_export_example_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    dashboard = MagicMock(slices=[], json_metadata="{}")
    dao = mocker.patch("superset.commands.dashboard.export_example.DashboardDAO")
    dao.find_by_id.return_value = dashboard
    command = ExportExampleCommand(1, export_data=False)

    _assert_validate_leaves_state_unchanged(command)
    assert command._validated_dashboard() is dashboard  # noqa: SLF001
    assert not hasattr(command, "_dashboard")


def test_export_example_validate_leaves_state_unchanged_when_missing(
    mocker: MockerFixture,
) -> None:
    dao = mocker.patch("superset.commands.dashboard.export_example.DashboardDAO")
    dao.find_by_id.return_value = None
    command = ExportExampleCommand(4)
    before = copy.deepcopy(command.__dict__)

    with pytest.raises(DashboardNotFoundError):
        command.validate()

    assert command.__dict__ == before


def test_update_run_honors_a_validate_override(mocker: MockerFixture) -> None:
    """A subclass that only overrides validate() still has that check run."""

    class RefusingUpdate(UpdateDashboardCommand):
        def validate(self) -> None:  # type: ignore[override]
            raise DashboardForbiddenError()

    model = MagicMock(id=1, tags=[], css="", is_managed_externally=False)
    dao = _wire_update(mocker, model)
    mocker.patch("superset.commands.dashboard.update.compute_subjects")
    mocker.patch("superset.commands.dashboard.update.db")

    with pytest.raises(DashboardForbiddenError):
        RefusingUpdate.run.__wrapped__(
            RefusingUpdate(1, {"dashboard_title": "Renamed"})
        )

    dao.update.assert_not_called()
