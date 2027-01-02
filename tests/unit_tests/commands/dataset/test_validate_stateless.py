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

import pytest
from pytest_mock import MockerFixture

from superset.commands.dataset.columns.delete import DeleteDatasetColumnCommand
from superset.commands.dataset.delete import DeleteDatasetCommand
from superset.commands.dataset.duplicate import DuplicateDatasetCommand
from superset.commands.dataset.exceptions import (
    DatasetInvalidError,
    DatasetNotFoundError,
)
from superset.commands.dataset.importers.dispatcher import ImportDatasetsCommand
from superset.commands.dataset.importers.v0 import (
    ImportDatasetsCommand as ImportDatasetsCommandV0,
)
from superset.commands.dataset.metrics.delete import DeleteDatasetMetricCommand
from superset.commands.dataset.refresh import RefreshDatasetCommand
from superset.commands.dataset.update import UpdateDatasetCommand


def _assert_unchanged(command: Any) -> None:
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command.__dict__ == before


def test_delete_dataset_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    mocker.patch(
        "superset.commands.dataset.delete.DatasetDAO.find_by_ids",
        return_value=[mocker.MagicMock()],
    )
    mocker.patch(
        "superset.commands.dataset.delete.security_manager.raise_for_editorship"
    )
    _assert_unchanged(DeleteDatasetCommand([1]))


def test_delete_dataset_column_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.dataset.columns.delete.DatasetDAO.find_dataset_column",
        return_value=mocker.MagicMock(
            table=mocker.MagicMock(is_managed_externally=False)
        ),
    )
    mocker.patch(
        "superset.commands.dataset.columns.delete.security_manager.raise_for_editorship"
    )
    _assert_unchanged(DeleteDatasetColumnCommand(1, 2))


def test_delete_dataset_metric_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.dataset.metrics.delete.DatasetDAO.find_dataset_metric",
        return_value=mocker.MagicMock(
            table=mocker.MagicMock(is_managed_externally=False)
        ),
    )
    mocker.patch(
        "superset.commands.dataset.metrics.delete.security_manager.raise_for_editorship"
    )
    _assert_unchanged(DeleteDatasetMetricCommand(1, 2))


def test_refresh_dataset_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    mocker.patch(
        "superset.commands.dataset.refresh.DatasetDAO.find_by_id",
        return_value=mocker.MagicMock(is_managed_externally=False),
    )
    mocker.patch(
        "superset.commands.dataset.refresh.security_manager.raise_for_editorship"
    )
    command = RefreshDatasetCommand(1)
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command.metadata_refreshed is False
    assert command.__dict__ == before


def test_duplicate_dataset_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.dataset.duplicate.DatasetDAO.find_by_id",
        return_value=None,
    )
    mocker.patch(
        "superset.commands.utils.populate_subject_list",
        return_value=[],
    )
    command = DuplicateDatasetCommand({"base_model_id": 1, "table_name": "copy"})
    before = copy.deepcopy(command.__dict__)
    with pytest.raises(DatasetInvalidError):
        command.validate()
    assert command.__dict__ == before


def test_update_dataset_validate_restores_command_state(mocker: MockerFixture) -> None:
    database = mocker.MagicMock()
    database.id = 1
    database.allow_multi_catalog = False
    database.get_default_catalog.return_value = "catalog"

    dataset = mocker.MagicMock(is_managed_externally=False)
    dataset.database = database
    dataset.catalog = None
    dataset.schema = "public"
    dataset.table_name = "events"
    dataset.sql = None
    dataset.template_params = None
    dataset.editors = []
    dataset.viewers = []
    dataset.partition_column = None

    mocker.patch(
        "superset.commands.dataset.update.DatasetDAO.find_by_id",
        return_value=dataset,
    )
    mocker.patch(
        "superset.commands.dataset.update.DatasetDAO.validate_update_uniqueness",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship"
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)

    submitted = {"description": "notes"}
    command = UpdateDatasetCommand(1, submitted)
    command.validate()
    _model, properties = command._validated_model_and_properties()  # noqa: SLF001

    assert command._model is None  # noqa: SLF001
    assert command._properties == {  # noqa: SLF001
        "description": "notes",
        "override_columns": False,
    }
    assert properties["catalog"] == "catalog"
    assert "editors" in properties
    assert "catalog" not in submitted


def test_update_dataset_validate_restores_state_when_dataset_is_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.dataset.update.DatasetDAO.find_by_id",
        return_value=None,
    )
    command = UpdateDatasetCommand(1, {"description": "notes"})
    before = copy.deepcopy(command.__dict__)
    with pytest.raises(DatasetNotFoundError):
        command.validate()
    assert command.__dict__ == before


def test_import_datasets_v0_validate_does_not_store_configs() -> None:
    command = ImportDatasetsCommandV0({"ok.yaml": "databases: []\n"})
    before = copy.deepcopy(command.__dict__)
    command.validate()
    assert command._configs == {}  # noqa: SLF001
    assert command.__dict__ == before


def test_import_datasets_dispatcher_validate_is_stateless() -> None:
    _assert_unchanged(ImportDatasetsCommand({}))
