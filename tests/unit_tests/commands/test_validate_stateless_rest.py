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

SIP-99C: ``validate()`` checks access and does not store what it loaded.
``run()`` loads that data itself.
"""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from superset.commands.annotation_layer.exceptions import AnnotationLayerNotFoundError
from superset.commands.annotation_layer.export import ExportAnnotationLayersCommand
from superset.commands.chart.exceptions import ChartNotFoundError
from superset.commands.chart.export import ExportChartsCommand
from superset.commands.exceptions import CommandException, CommandInvalidError
from superset.commands.export.models import ExportModelsCommand
from superset.commands.importers.v1 import ImportModelsCommand
from superset.commands.importers.v1.assets import ImportAssetsCommand
from superset.commands.purge import PurgeArchivedCommand, SoftDeleteBinding
from superset.commands.query.delete import DeleteSavedQueryCommand
from superset.commands.query.exceptions import SavedQueryNotFoundError
from superset.commands.tasks.exceptions import TaskInvalidError
from superset.commands.tasks.submit import SubmitTaskCommand
from superset.daos.base import BaseDAO


def _assert_unchanged(command: Any) -> None:
    before = dict(command.__dict__)
    snapshots = {
        key: copy.deepcopy(value)
        for key, value in before.items()
        if isinstance(value, (dict, list, set))
    }
    command.validate()
    assert command.__dict__.keys() == before.keys()
    for key, value in before.items():
        if key in snapshots:
            assert command.__dict__[key] == snapshots[key]
        else:
            assert command.__dict__[key] is value


class _ExportThingsCommand(ExportModelsCommand):
    dao = BaseDAO
    not_found = CommandException

    @staticmethod
    def _file_name(model: Any) -> str:
        return "thing.yaml"

    @staticmethod
    def _file_content(model: Any) -> str:
        return ""


def test_export_models_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    model = MagicMock()
    mocker.patch.object(_ExportThingsCommand.dao, "find_by_ids", return_value=[model])

    command = _ExportThingsCommand([1])
    _assert_unchanged(command)
    assert command._validated_models() == [model]
    assert "_models" not in command.__dict__


def test_export_annotation_layers_run_requires_annotation_read(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.annotation_layer.export.security_manager.can_access",
        return_value=False,
    )
    find_by_ids = mocker.patch.object(
        ExportAnnotationLayersCommand.dao, "find_by_ids", return_value=[MagicMock()]
    )

    command = ExportAnnotationLayersCommand([1])
    before = dict(command.__dict__)
    with pytest.raises(AnnotationLayerNotFoundError):
        command.validate()
    assert command.__dict__ == before
    with pytest.raises(AnnotationLayerNotFoundError):
        next(command.run())
    find_by_ids.assert_not_called()


def test_export_models_validate_leaves_state_when_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(_ExportThingsCommand.dao, "find_by_ids", return_value=[])

    command = _ExportThingsCommand([1])
    before = dict(command.__dict__)
    with pytest.raises(CommandException):
        command.validate()
    assert command.__dict__ == before


def test_delete_saved_query_validate_does_not_mutate_state(
    mocker: MockerFixture,
) -> None:
    model = MagicMock()
    mocker.patch(
        "superset.commands.query.delete.SavedQueryDAO.find_by_ids",
        return_value=[model],
    )

    command = DeleteSavedQueryCommand([1])
    _assert_unchanged(command)
    assert command._validated_models() == [model]
    assert "_models" not in command.__dict__


def test_delete_saved_query_validate_leaves_state_when_missing(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.query.delete.SavedQueryDAO.find_by_ids",
        return_value=[],
    )

    command = DeleteSavedQueryCommand([1])
    before = dict(command.__dict__)
    with pytest.raises(SavedQueryNotFoundError):
        command.validate()
    assert command.__dict__ == before


def test_submit_task_validate_does_not_mutate_state() -> None:
    command = SubmitTaskCommand(
        {"task_type": "superset.query_object_v1", "scope": "shared"}
    )
    _assert_unchanged(command)
    assert command._validated_scope() == "shared"
    assert command._properties["scope"] == "shared"


def test_submit_task_validate_does_not_normalize_scope_onto_properties() -> None:
    command = SubmitTaskCommand({"task_type": "superset.query_object_v1"})
    _assert_unchanged(command)
    assert command._validated_scope() == "private"
    assert "scope" not in command._properties


def test_submit_task_validate_leaves_state_when_invalid() -> None:
    command = SubmitTaskCommand({})
    before = copy.deepcopy(command.__dict__)
    with pytest.raises(TaskInvalidError):
        command.validate()
    assert command.__dict__ == before


def test_import_models_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    mocker.patch.object(ImportModelsCommand, "_get_uuids", return_value=set())
    mocker.patch(
        "superset.commands.importers.v1.load_metadata",
        return_value={"version": "1.0.0", "type": "model"},
    )
    mocker.patch(
        "superset.commands.importers.v1.load_configs",
        return_value={"models/thing.yaml": {"uuid": str(uuid4())}},
    )

    command = ImportModelsCommand({"metadata.yaml": "version: 1.0.0\n"})
    _assert_unchanged(command)
    configs, warnings = command._validated_configs()
    assert "models/thing.yaml" in configs
    assert warnings == []
    assert "_configs" not in command.__dict__
    assert command.warnings == []


def test_import_assets_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    mocker.patch(
        "superset.commands.importers.v1.assets.load_metadata",
        return_value={"version": "1.0.0", "type": "assets"},
    )
    mocker.patch(
        "superset.commands.importers.v1.assets.load_configs",
        return_value={},
    )
    mocker.patch("superset.commands.importers.v1.assets.validate_metadata_type")

    command = ImportAssetsCommand({"metadata.yaml": "version: 1.0.0\n"})
    _assert_unchanged(command)
    configs, warnings = command._validated_configs()
    assert configs == {}
    assert warnings == []
    assert "_configs" not in command.__dict__
    assert command.warnings == []


def test_purge_archived_validate_does_not_mutate_state(mocker: MockerFixture) -> None:
    model = MagicMock()
    model.deleted_at = object()
    dao = MagicMock()
    dao.find_by_id.return_value = model
    mocker.patch("superset.commands.purge.is_feature_enabled", return_value=True)
    mocker.patch("superset.commands.purge.security_manager.raise_for_editorship")

    command = PurgeArchivedCommand(
        str(uuid4()),
        SoftDeleteBinding(
            dao=dao,
            not_found=CommandException,
            forbidden=CommandException,
            delete_failed=CommandException,
        ),
    )
    _assert_unchanged(command)
    assert command._validated_model() is model
    assert "_model" not in command.__dict__


def test_export_models_run_honors_a_validate_override(mocker: MockerFixture) -> None:
    """A subclass that only overrides validate() still has that check run."""

    class RefusingExport(_ExportThingsCommand):
        def validate(self) -> None:  # type: ignore[override]
            raise CommandException()

    find_by_ids = mocker.patch.object(
        RefusingExport.dao, "find_by_ids", return_value=[MagicMock()]
    )

    with pytest.raises(CommandException):
        next(RefusingExport([1]).run())

    find_by_ids.assert_not_called()


def test_export_charts_run_honors_a_validate_override(mocker: MockerFixture) -> None:
    """Chart export run() still goes through a validate() override."""

    class RefusingCharts(ExportChartsCommand):
        def validate(self) -> None:  # type: ignore[override]
            raise ChartNotFoundError()

    find_by_ids = mocker.patch.object(
        ExportChartsCommand.dao, "find_by_ids", return_value=[MagicMock()]
    )

    with pytest.raises(ChartNotFoundError):
        next(RefusingCharts([1]).run())

    find_by_ids.assert_not_called()


def test_import_models_run_honors_a_validate_override(mocker: MockerFixture) -> None:
    """A subclass that only overrides validate() still has that check run."""

    class RefusingImport(ImportModelsCommand):
        def validate(self) -> None:  # type: ignore[override]
            raise CommandInvalidError("refused")

    load_configs = mocker.patch("superset.commands.importers.v1.load_configs")
    command = RefusingImport({"metadata.yaml": "version: 1.0.0\n"})

    with pytest.raises(CommandInvalidError, match="refused"):
        ImportModelsCommand.run.__wrapped__(command)

    load_configs.assert_not_called()
