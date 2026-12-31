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
"""Save-time validation for a chart's declared secondary datasource."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture

from superset.commands.chart.create import CreateChartCommand
from superset.commands.chart.exceptions import ChartForbiddenError, ChartInvalidError
from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.chart.utils import resolve_trusted_secondary_for_save
from superset.commands.exceptions import DatasourceNotFoundValidationError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.models.slice import Slice
from superset.utils import json


def _security_exception() -> SupersetSecurityException:
    return SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            message="No datasource access",
            level=ErrorLevel.ERROR,
        )
    )


def _secondary_params(
    *, enabled: bool = True, datasource: str = "12__table"
) -> dict[str, object]:
    return {
        "use_secondary_dataset": enabled,
        "datasource_b": datasource,
        "metrics_b": ["count"],
    }


def _prepare_create_dependencies(mocker: MockerFixture) -> None:
    datasource = MagicMock()
    datasource.name = "primary"
    mocker.patch(
        "superset.commands.chart.create.get_datasource_by_id",
        return_value=datasource,
    )
    mocker.patch("superset.commands.chart.create.raise_for_saved_query_ownership")
    mocker.patch("superset.commands.chart.create.raise_for_chart_datasource_access")
    mocker.patch(
        "superset.commands.chart.create.DashboardDAO.find_by_ids", return_value=[]
    )
    mocker.patch("superset.commands.chart.create.populate_subjects")


def _create_command(params: dict[str, object]) -> CreateChartCommand:
    return CreateChartCommand(
        {
            "datasource_id": 1,
            "datasource_type": "table",
            "slice_name": "Mixed chart",
            "viz_type": "mixed_timeseries",
            "params": json.dumps(params),
        }
    )


def _prepare_update_dependencies(
    mocker: MockerFixture,
    *,
    params: dict[str, object] | None = None,
    viz_type: str = "mixed_timeseries",
) -> Slice:
    chart = Slice(
        id=10,
        datasource_id=1,
        datasource_type="table",
        slice_name="Mixed chart",
        viz_type=viz_type,
        params=json.dumps(params or _secondary_params()),
        secondary_datasource_id=12,
        secondary_datasource_type="table",
        is_managed_externally=False,
    )
    chart.tags = []
    chart.dashboards = []
    mocker.patch(
        "superset.commands.chart.update.ChartDAO.find_by_id", return_value=chart
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.chart.update.compute_subjects")
    mocker.patch("superset.commands.chart.update.validate_tags")
    return chart


def test_resolve_trusted_secondary_authorizes_before_returning(
    mocker: MockerFixture,
) -> None:
    datasource = MagicMock()
    lookup = mocker.patch(
        "superset.commands.utils.get_datasource_by_id", return_value=datasource
    )
    authorize = mocker.patch(
        "superset.commands.chart.utils.raise_for_chart_datasource_access"
    )

    assert resolve_trusted_secondary_for_save(
        _secondary_params(), "mixed_timeseries"
    ) == (12, "table")

    lookup.assert_called_once_with(12, "table")
    authorize.assert_called_once_with(datasource)


def test_resolve_trusted_secondary_rejects_unowned_saved_query(
    mocker: MockerFixture,
) -> None:
    datasource = MagicMock()
    mocker.patch(
        "superset.commands.utils.get_datasource_by_id", return_value=datasource
    )
    mocker.patch(
        "superset.commands.chart.utils.raise_for_saved_query_ownership",
        side_effect=ChartForbiddenError(),
    )
    authorize = mocker.patch(
        "superset.commands.chart.utils.raise_for_chart_datasource_access"
    )

    with pytest.raises(ChartForbiddenError):
        resolve_trusted_secondary_for_save(_secondary_params(), "mixed_timeseries")

    authorize.assert_not_called()


def test_resolve_trusted_secondary_propagates_missing_datasource(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.utils.get_datasource_by_id",
        side_effect=DatasourceNotFoundValidationError(),
    )
    authorize = mocker.patch(
        "superset.commands.chart.utils.raise_for_chart_datasource_access"
    )

    with pytest.raises(DatasourceNotFoundValidationError):
        resolve_trusted_secondary_for_save(_secondary_params(), "mixed_timeseries")

    authorize.assert_not_called()


def test_resolve_trusted_secondary_propagates_access_denial(
    mocker: MockerFixture,
) -> None:
    datasource = MagicMock()
    mocker.patch(
        "superset.commands.utils.get_datasource_by_id", return_value=datasource
    )
    mocker.patch(
        "superset.commands.chart.utils.raise_for_chart_datasource_access",
        side_effect=_security_exception(),
    )

    with pytest.raises(SupersetSecurityException):
        resolve_trusted_secondary_for_save(_secondary_params(), "mixed_timeseries")


@pytest.mark.parametrize(
    "params,viz_type",
    [
        pytest.param(_secondary_params(enabled=False), "mixed_timeseries", id="off"),
        pytest.param(_secondary_params(), "table", id="other-viz"),
        pytest.param(None, "mixed_timeseries", id="no-params"),
    ],
)
def test_resolve_trusted_secondary_skips_lookup_without_declaration(
    mocker: MockerFixture,
    params: dict[str, object] | None,
    viz_type: str,
) -> None:
    lookup = mocker.patch("superset.commands.utils.get_datasource_by_id")
    authorize = mocker.patch(
        "superset.commands.chart.utils.raise_for_chart_datasource_access"
    )

    assert resolve_trusted_secondary_for_save(params, viz_type) is None

    lookup.assert_not_called()
    authorize.assert_not_called()


def test_create_persists_authorized_secondary(mocker: MockerFixture) -> None:
    _prepare_create_dependencies(mocker)
    params = _secondary_params()
    resolver = mocker.patch(
        "superset.commands.chart.create.resolve_trusted_secondary_for_save",
        return_value=(12, "table"),
    )
    command = _create_command(params)

    command.validate()

    resolver.assert_called_once_with(params, "mixed_timeseries")
    assert command._properties["secondary_datasource_id"] == 12
    assert command._properties["secondary_datasource_type"] == "table"


def test_create_overwrites_client_secondary_columns_when_disabled(
    mocker: MockerFixture,
) -> None:
    _prepare_create_dependencies(mocker)
    command = _create_command(_secondary_params(enabled=False))
    command._properties["secondary_datasource_id"] = 999
    command._properties["secondary_datasource_type"] = "semantic_view"
    mocker.patch(
        "superset.commands.chart.create.resolve_trusted_secondary_for_save",
        return_value=None,
    )

    command.validate()

    assert command._properties["secondary_datasource_id"] is None
    assert command._properties["secondary_datasource_type"] is None


def test_create_maps_secondary_access_denial_to_chart_forbidden(
    mocker: MockerFixture,
) -> None:
    _prepare_create_dependencies(mocker)
    mocker.patch(
        "superset.commands.chart.create.resolve_trusted_secondary_for_save",
        side_effect=_security_exception(),
    )

    with pytest.raises(ChartForbiddenError):
        _create_command(_secondary_params()).validate()


def test_create_collects_secondary_validation_error(
    mocker: MockerFixture,
) -> None:
    _prepare_create_dependencies(mocker)
    missing = DatasourceNotFoundValidationError()
    mocker.patch(
        "superset.commands.chart.create.resolve_trusted_secondary_for_save",
        side_effect=missing,
    )

    with pytest.raises(ChartInvalidError) as exc_info:
        _create_command(_secondary_params()).validate()

    assert missing in exc_info.value._exceptions


def test_update_persists_changed_secondary(mocker: MockerFixture) -> None:
    _prepare_update_dependencies(mocker)
    params = _secondary_params(datasource="14__semantic_view")
    resolver = mocker.patch(
        "superset.commands.chart.update.resolve_trusted_secondary_for_save",
        return_value=(14, "semantic_view"),
    )
    command = UpdateChartCommand(10, {"params": json.dumps(params)})

    command.validate()

    resolver.assert_called_once_with(params, "mixed_timeseries")
    assert command._properties["secondary_datasource_id"] == 14
    assert command._properties["secondary_datasource_type"] == "semantic_view"


@pytest.mark.parametrize(
    "properties,expected_viz_type",
    [
        pytest.param(
            {"params": json.dumps(_secondary_params(enabled=False))},
            "mixed_timeseries",
            id="switch-off",
        ),
        pytest.param({"viz_type": "table"}, "table", id="viz-type-changed"),
    ],
)
def test_update_clears_secondary_when_no_longer_declared(
    mocker: MockerFixture,
    properties: dict[str, object],
    expected_viz_type: str,
) -> None:
    chart = _prepare_update_dependencies(mocker)
    resolver = mocker.patch(
        "superset.commands.chart.update.resolve_trusted_secondary_for_save",
        return_value=None,
    )
    command = UpdateChartCommand(chart.id, properties)

    command.validate()

    expected_params = (
        _secondary_params(enabled=False)
        if "params" in properties
        else _secondary_params()
    )
    resolver.assert_called_once_with(expected_params, expected_viz_type)
    assert command._properties["secondary_datasource_id"] is None
    assert command._properties["secondary_datasource_type"] is None


def test_update_title_only_preserves_secondary_without_reauthorization(
    mocker: MockerFixture,
) -> None:
    chart = _prepare_update_dependencies(mocker)
    resolver = mocker.patch(
        "superset.commands.chart.update.resolve_trusted_secondary_for_save"
    )
    command = UpdateChartCommand(chart.id, {"slice_name": "Renamed"})

    command.validate()

    resolver.assert_not_called()
    assert "secondary_datasource_id" not in command._properties
    assert "secondary_datasource_type" not in command._properties
    assert chart.secondary_datasource_ref == (12, "table")


def test_update_maps_secondary_access_denial_to_chart_forbidden(
    mocker: MockerFixture,
) -> None:
    chart = _prepare_update_dependencies(mocker)
    mocker.patch(
        "superset.commands.chart.update.resolve_trusted_secondary_for_save",
        side_effect=_security_exception(),
    )

    with pytest.raises(ChartForbiddenError):
        UpdateChartCommand(
            chart.id, {"params": json.dumps(_secondary_params())}
        ).validate()


def test_update_collects_secondary_validation_error(
    mocker: MockerFixture,
) -> None:
    chart = _prepare_update_dependencies(mocker)
    missing = DatasourceNotFoundValidationError()
    mocker.patch(
        "superset.commands.chart.update.resolve_trusted_secondary_for_save",
        side_effect=missing,
    )

    with pytest.raises(ChartInvalidError) as exc_info:
        UpdateChartCommand(
            chart.id, {"params": json.dumps(_secondary_params())}
        ).validate()

    assert missing in exc_info.value._exceptions


@pytest.mark.parametrize("datasource_b", ["12__foo", "12__query"])
def test_resolve_trusted_secondary_rejects_unsupported_type(
    mocker: MockerFixture, datasource_b: str
) -> None:
    """An unsupported type is a validation error, raised before any lookup."""
    lookup = mocker.patch("superset.commands.utils.get_datasource_by_id")

    with pytest.raises(ValidationError):
        resolve_trusted_secondary_for_save(
            {"use_secondary_dataset": True, "datasource_b": datasource_b},
            "mixed_timeseries",
        )

    lookup.assert_not_called()


def test_restore_is_refused_without_secondary_access(mocker: MockerFixture) -> None:
    """A restore cannot bring back a secondary the restoring user cannot read."""
    mocker.patch(
        "superset.commands.chart.restore_version.resolve_trusted_secondary_for_save",
        side_effect=_security_exception(),
    )
    command = RestoreChartVersionCommand(uuid4(), uuid4())

    with pytest.raises(ChartForbiddenError):
        command._after_revert(mocker.MagicMock(), None)
