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

SIP-99C: ``validate()`` checks the request and does not store what it loaded.
``run()`` loads that data itself.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.commands.base import BaseCommand
from superset.commands.chart.create import CreateChartCommand
from superset.commands.chart.delete import DeleteChartCommand
from superset.commands.chart.exceptions import (
    ChartAccessDeniedError,
    ChartForbiddenError,
    ChartNotFoundError,
    WarmUpCacheChartNotFoundError,
)
from superset.commands.chart.fave import AddFavoriteChartCommand
from superset.commands.chart.unfave import DelFavoriteChartCommand
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.chart.warm_up_cache import ChartWarmUpCacheCommand
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.models.slice import Slice
from superset.semantic_layers.access import SemanticLayersDisabledError

COMMANDS = "superset.commands.chart"


def _security_exception() -> SupersetSecurityException:
    return SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.CHART_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )


def _assert_state_unchanged(
    command: BaseCommand, error: type[Exception] | None = None
) -> None:
    before = copy.deepcopy(command.__dict__)
    if error:
        with pytest.raises(error):
            command.validate()
    else:
        assert command.validate() is None
    assert command.__dict__ == before


@pytest.fixture
def chart(mocker: MockerFixture) -> Any:
    return mocker.MagicMock(
        spec=Slice,
        id=1,
        dashboards=[],
        tags=[],
        datasource_id=7,
        datasource_type="table",
        is_managed_externally=False,
    )


@pytest.fixture
def create_command(mocker: MockerFixture) -> CreateChartCommand:
    module = f"{COMMANDS}.create"
    datasource = mocker.MagicMock()
    datasource.name = "my_table"
    mocker.patch(f"{module}.get_datasource_by_id", return_value=datasource)
    mocker.patch(f"{module}.raise_for_saved_query_ownership")
    mocker.patch(f"{module}.raise_for_chart_datasource_access")
    mocker.patch(f"{module}.security_manager.is_editor", return_value=True)
    mocker.patch(
        f"{module}.DashboardDAO.find_by_ids",
        return_value=[mocker.MagicMock(id=3, is_managed_externally=False)],
    )
    mocker.patch(
        f"{module}.populate_subjects",
        side_effect=lambda properties, exceptions: properties.update(editors=["me"]),
    )
    return CreateChartCommand(
        {
            "slice_name": "chart",
            "viz_type": "table",
            "datasource_id": 7,
            "datasource_type": "table",
            "dashboards": [3],
        }
    )


@pytest.fixture
def update_command(mocker: MockerFixture, chart: Any) -> UpdateChartCommand:
    module = f"{COMMANDS}.update"
    datasource = mocker.MagicMock()
    datasource.name = "my_table"
    dashboard = mocker.MagicMock(id=3, is_managed_externally=False)
    mocker.patch(f"{module}.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(f"{module}.security_manager.raise_for_editorship")
    mocker.patch(f"{module}.security_manager.is_editor", return_value=True)
    mocker.patch(f"{module}.validate_tags")
    mocker.patch(f"{module}.get_datasource_by_id", return_value=datasource)
    mocker.patch(f"{module}.raise_for_saved_query_ownership")
    mocker.patch(f"{module}.raise_for_chart_datasource_access")
    mocker.patch(f"{module}.DashboardDAO.find_by_ids", return_value=[dashboard])
    mocker.patch(
        f"{module}.compute_subjects",
        side_effect=lambda model, properties, exceptions: properties.update(
            editors=["me"]
        ),
    )
    return UpdateChartCommand(
        1,
        {
            "slice_name": "renamed",
            "datasource_id": 7,
            "datasource_type": "table",
            "dashboards": [3],
            "tags": [5],
        },
    )


def test_create_validate_does_not_mutate_state(
    create_command: CreateChartCommand,
) -> None:
    _assert_state_unchanged(create_command)

    properties = create_command._validated_properties()
    assert properties["datasource_name"] == "my_table"
    assert [dashboard.id for dashboard in properties["dashboards"]] == [3]
    assert properties["editors"] == ["me"]


def test_create_validate_leaves_state_when_access_is_denied(
    mocker: MockerFixture, create_command: CreateChartCommand
) -> None:
    # The datasource name is already resolved when this check fails.
    mocker.patch(
        f"{COMMANDS}.create.raise_for_chart_datasource_access",
        side_effect=_security_exception(),
    )
    _assert_state_unchanged(create_command, ChartForbiddenError)


def test_create_run_does_not_mutate_payload(
    mocker: MockerFixture, create_command: CreateChartCommand
) -> None:
    module = f"{COMMANDS}.create"
    mocker.patch("superset.db")
    mocker.patch(f"{module}.g")
    mocker.patch(f"{module}.touch_dashboards")
    create = mocker.patch(f"{module}.ChartDAO.create")
    before = copy.deepcopy(create_command._properties)

    create_command.run()

    assert create_command._properties == before
    properties = create.call_args.kwargs["attributes"]
    assert properties["datasource_name"] == "my_table"
    assert "last_saved_at" in properties


def test_update_validate_does_not_mutate_state(
    update_command: UpdateChartCommand, chart: Any
) -> None:
    _assert_state_unchanged(update_command)

    model, properties, _ = update_command._validated_model_and_properties()
    assert model is chart
    assert properties["datasource_name"] == "my_table"
    assert [dashboard.id for dashboard in properties["dashboards"]] == [3]
    assert properties["editors"] == ["me"]


def test_update_validate_leaves_state_when_access_is_denied(
    mocker: MockerFixture, update_command: UpdateChartCommand
) -> None:
    mocker.patch(
        f"{COMMANDS}.update.raise_for_chart_datasource_access",
        side_effect=_security_exception(),
    )
    _assert_state_unchanged(update_command, ChartForbiddenError)


def test_update_run_does_not_mutate_payload(
    mocker: MockerFixture, update_command: UpdateChartCommand, chart: Any
) -> None:
    module = f"{COMMANDS}.update"
    mocker.patch("superset.db")
    mocker.patch(f"{module}.g")
    mocker.patch(f"{module}.touch_dashboards")
    mocker.patch.object(update_command, "_fence_values")
    update_tags = mocker.patch(f"{module}.update_tags")
    update = mocker.patch(f"{module}.ChartDAO.update")
    before = copy.deepcopy(update_command._properties)

    update_command.run()

    assert update_command._properties == before
    assert update_tags.call_args.args[-1] == [5]
    model, properties = update.call_args.args
    assert model is chart
    assert "tags" not in properties
    assert "last_saved_at" in properties


def test_delete_validate_does_not_mutate_state(
    mocker: MockerFixture, chart: Any
) -> None:
    module = f"{COMMANDS}.delete"
    mocker.patch(f"{module}.ChartDAO.find_by_ids", return_value=[chart])
    mocker.patch(f"{module}.ReportScheduleDAO.find_by_chart_ids", return_value=[])
    mocker.patch(f"{module}.security_manager.raise_for_editorship")
    command = DeleteChartCommand([1])

    _assert_state_unchanged(command)
    assert command._load_charts() == [chart]


def test_delete_validate_leaves_state_when_not_an_editor(
    mocker: MockerFixture, chart: Any
) -> None:
    module = f"{COMMANDS}.delete"
    mocker.patch(f"{module}.ChartDAO.find_by_ids", return_value=[chart])
    mocker.patch(f"{module}.ReportScheduleDAO.find_by_chart_ids", return_value=[])
    mocker.patch(
        f"{module}.security_manager.raise_for_editorship",
        side_effect=_security_exception(),
    )
    mocker.patch("superset.db")
    delete = mocker.patch(f"{module}.ChartDAO.delete")
    _assert_state_unchanged(DeleteChartCommand([1]), ChartForbiddenError)
    with pytest.raises(ChartForbiddenError):
        DeleteChartCommand([1]).run()
    delete.assert_not_called()


@pytest.mark.parametrize(
    ("module", "command_class", "dao_method"),
    [
        (f"{COMMANDS}.fave", AddFavoriteChartCommand, "add_favorite"),
        (f"{COMMANDS}.unfave", DelFavoriteChartCommand, "remove_favorite"),
    ],
)
def test_favorite_commands_do_not_mutate_state(
    mocker: MockerFixture,
    chart: Any,
    module: str,
    command_class: Callable[[int], AddFavoriteChartCommand | DelFavoriteChartCommand],
    dao_method: str,
) -> None:
    mocker.patch("superset.db")
    find_by_id = mocker.patch(f"{module}.ChartDAO.find_by_id", return_value=chart)
    access = mocker.patch(f"{module}.security_manager.raise_for_access")
    write = mocker.patch(f"{module}.ChartDAO.{dao_method}")

    _assert_state_unchanged(command_class(1))
    write.assert_not_called()
    command_class(1).run()
    write.assert_called_once_with(chart)

    access.side_effect = _security_exception()
    _assert_state_unchanged(command_class(1), ChartAccessDeniedError)
    with pytest.raises(ChartAccessDeniedError):
        command_class(1).run()
    write.assert_called_once_with(chart)
    find_by_id.return_value = None
    _assert_state_unchanged(command_class(1), ChartNotFoundError)


def test_warm_up_validate_does_not_mutate_state(
    mocker: MockerFixture, chart: Any
) -> None:
    module = f"{COMMANDS}.warm_up_cache"
    lookup = mocker.patch(f"{module}.db").session.query.return_value.filter_by
    lookup.return_value.scalar.return_value = chart
    access = mocker.patch(f"{module}.security_manager.raise_for_access")

    _assert_state_unchanged(ChartWarmUpCacheCommand(1, None, None))
    access.side_effect = _security_exception()
    _assert_state_unchanged(
        ChartWarmUpCacheCommand(1, None, None), ChartAccessDeniedError
    )
    warm_up = mocker.patch.object(ChartWarmUpCacheCommand, "_warm_up_non_legacy_cache")
    with pytest.raises(ChartAccessDeniedError):
        ChartWarmUpCacheCommand(1, None, None).run()
    warm_up.assert_not_called()
    lookup.return_value.scalar.return_value = None
    _assert_state_unchanged(
        ChartWarmUpCacheCommand(1, None, None), WarmUpCacheChartNotFoundError
    )


def test_warm_up_validate_rejects_disabled_semantic_layers(
    mocker: MockerFixture, chart: Any
) -> None:
    module = f"{COMMANDS}.warm_up_cache"
    chart.datasource_type = "semantic_view"
    lookup = mocker.patch(f"{module}.db").session.query.return_value.filter_by
    lookup.return_value.scalar.return_value = chart
    mocker.patch(f"{module}.is_semantic_layers_enabled", return_value=False)

    _assert_state_unchanged(
        ChartWarmUpCacheCommand(1, None, None), SemanticLayersDisabledError
    )


def test_warm_up_run_loads_the_chart_once(mocker: MockerFixture, chart: Any) -> None:
    module = f"{COMMANDS}.warm_up_cache"
    lookup = mocker.patch(f"{module}.db").session.query.return_value.filter_by
    lookup.return_value.scalar.return_value = chart
    mocker.patch(f"{module}.security_manager.raise_for_access")
    warm_up = mocker.patch.object(
        ChartWarmUpCacheCommand,
        "_warm_up_non_legacy_cache",
        return_value=(None, "success"),
    )
    command = ChartWarmUpCacheCommand(1, None, None)

    assert command.run()["chart_id"] == 1
    lookup.assert_called_once_with(id=1)
    warm_up.assert_called_once_with(chart)
    assert command._chart_or_id == 1
