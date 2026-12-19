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
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.commands.annotation_layer.annotation.create import (
    CreateAnnotationCommand,
)
from superset.commands.annotation_layer.annotation.delete import (
    DeleteAnnotationCommand,
)
from superset.commands.annotation_layer.annotation.exceptions import (
    AnnotationInvalidError,
    AnnotationNotFoundError,
)
from superset.commands.annotation_layer.annotation.update import (
    UpdateAnnotationCommand,
)
from superset.commands.annotation_layer.delete import DeleteAnnotationLayerCommand
from superset.commands.annotation_layer.exceptions import (
    AnnotationLayerDeleteIntegrityError,
    AnnotationLayerInvalidError,
    AnnotationLayerNotFoundError,
)
from superset.commands.annotation_layer.update import UpdateAnnotationLayerCommand


def test_update_annotation_layer_validate_is_stateless(
    mocker: MockerFixture,
) -> None:
    layer = MagicMock()
    mocker.patch(
        "superset.commands.annotation_layer.update.AnnotationLayerDAO.find_by_id",
        return_value=layer,
    )
    mocker.patch(
        "superset.commands.annotation_layer.update.AnnotationLayerDAO.validate_update_uniqueness",
        return_value=True,
    )

    cmd = UpdateAnnotationLayerCommand(1, {"name": "Layer A", "descr": "desc"})
    before = deepcopy(cmd.__dict__)

    cmd.validate()
    assert cmd.__dict__ == before


def test_update_annotation_layer_run_and_errors(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.db.session")
    layer = MagicMock()
    updated_layer = MagicMock()
    find_mock = mocker.patch(
        "superset.commands.annotation_layer.update.AnnotationLayerDAO.find_by_id",
        return_value=layer,
    )
    unique_mock = mocker.patch(
        "superset.commands.annotation_layer.update.AnnotationLayerDAO.validate_update_uniqueness",
        return_value=True,
    )
    update_mock = mocker.patch(
        "superset.commands.annotation_layer.update.AnnotationLayerDAO.update",
        return_value=updated_layer,
    )

    cmd = UpdateAnnotationLayerCommand(1, {"name": "Layer A"})
    assert cmd.run() is updated_layer
    update_mock.assert_called_once_with(layer, {"name": "Layer A"})

    find_mock.return_value = None
    with pytest.raises(AnnotationLayerNotFoundError):
        UpdateAnnotationLayerCommand(1, {"name": "Layer A"}).validate()

    find_mock.return_value = layer
    unique_mock.return_value = False
    with pytest.raises(AnnotationLayerInvalidError):
        UpdateAnnotationLayerCommand(1, {"name": "Duplicate"}).validate()


def test_delete_annotation_layer_validate_is_stateless(
    mocker: MockerFixture,
) -> None:
    layers = [MagicMock(), MagicMock()]
    mocker.patch(
        "superset.commands.annotation_layer.delete.AnnotationLayerDAO.find_by_ids",
        return_value=layers,
    )
    mocker.patch(
        "superset.commands.annotation_layer.delete.AnnotationLayerDAO.has_annotations",
        return_value=False,
    )

    cmd = DeleteAnnotationLayerCommand([1, 2])
    before = deepcopy(cmd.__dict__)

    cmd.validate()
    assert cmd.__dict__ == before


def test_delete_annotation_layer_run_and_errors(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.db.session")
    layers = [MagicMock(), MagicMock()]
    find_mock = mocker.patch(
        "superset.commands.annotation_layer.delete.AnnotationLayerDAO.find_by_ids",
        return_value=layers,
    )
    has_ann_mock = mocker.patch(
        "superset.commands.annotation_layer.delete.AnnotationLayerDAO.has_annotations",
        return_value=False,
    )
    delete_mock = mocker.patch(
        "superset.commands.annotation_layer.delete.AnnotationLayerDAO.delete",
    )

    DeleteAnnotationLayerCommand([1, 2]).run()
    delete_mock.assert_called_once_with(layers)

    find_mock.return_value = [layers[0]]
    with pytest.raises(AnnotationLayerNotFoundError):
        DeleteAnnotationLayerCommand([1, 2]).validate()

    find_mock.return_value = layers
    has_ann_mock.return_value = True
    with pytest.raises(AnnotationLayerDeleteIntegrityError):
        DeleteAnnotationLayerCommand([1, 2]).validate()


def test_create_annotation_validate_is_stateless(
    mocker: MockerFixture,
) -> None:
    layer = MagicMock()
    mocker.patch(
        "superset.commands.annotation_layer.annotation.create.AnnotationLayerDAO.find_by_id",
        return_value=layer,
    )
    mocker.patch(
        "superset.commands.annotation_layer.annotation.create.AnnotationDAO.validate_update_uniqueness",
        return_value=True,
    )

    payload = {
        "layer": 1,
        "short_descr": "Release v1",
        "start_dttm": datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
        "end_dttm": datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc),
    }
    cmd = CreateAnnotationCommand(payload)
    before = deepcopy(cmd.__dict__)

    cmd.validate()
    assert cmd.__dict__ == before


def test_create_annotation_run_and_errors(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.db.session")
    layer = MagicMock()
    created = MagicMock()
    find_layer_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.create.AnnotationLayerDAO.find_by_id",
        return_value=layer,
    )
    unique_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.create.AnnotationDAO.validate_update_uniqueness",
        return_value=True,
    )
    create_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.create.AnnotationDAO.create",
        return_value=created,
    )

    payload = {
        "layer": 1,
        "short_descr": "Release v1",
        "start_dttm": datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
        "end_dttm": datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc),
    }
    cmd = CreateAnnotationCommand(payload)
    before = deepcopy(cmd.__dict__)

    assert cmd.run() is created
    assert cmd.__dict__ == before
    create_mock.assert_called_once_with(
        attributes={
            "layer": layer,
            "short_descr": "Release v1",
            "start_dttm": datetime(2026, 1, 1, 12, 0),
            "end_dttm": datetime(2026, 1, 2, 12, 0),
        }
    )

    with pytest.raises(AnnotationLayerNotFoundError):
        CreateAnnotationCommand({"short_descr": "No layer"}).validate()

    find_layer_mock.return_value = None
    with pytest.raises(AnnotationLayerNotFoundError):
        CreateAnnotationCommand({"layer": 999, "short_descr": "Missing"}).validate()

    find_layer_mock.return_value = layer
    unique_mock.return_value = False
    with pytest.raises(AnnotationInvalidError):
        CreateAnnotationCommand(
            {
                "layer": 1,
                "short_descr": "Dup",
                "start_dttm": datetime(2026, 1, 3, 12, 0, tzinfo=timezone.utc),
                "end_dttm": datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
            }
        ).validate()


def test_update_annotation_validate_is_stateless(
    mocker: MockerFixture,
) -> None:
    existing_layer = MagicMock()
    new_layer = MagicMock()
    annotation = MagicMock(
        layer_id=1,
        layer=existing_layer,
        start_dttm=datetime(2026, 1, 1, 0, 0),
        end_dttm=datetime(2026, 1, 5, 0, 0),
    )
    mocker.patch(
        "superset.commands.annotation_layer.annotation.update.AnnotationDAO.find_by_id",
        return_value=annotation,
    )
    mocker.patch(
        "superset.commands.annotation_layer.annotation.update.AnnotationLayerDAO.find_by_id",
        return_value=new_layer,
    )
    mocker.patch(
        "superset.commands.annotation_layer.annotation.update.AnnotationDAO.validate_update_uniqueness",
        return_value=True,
    )

    cmd_with_layer = UpdateAnnotationCommand(
        10,
        {
            "layer": 2,
            "short_descr": "Updated",
            "start_dttm": datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc),
        },
        layer_id=1,
    )
    before_with_layer = deepcopy(cmd_with_layer.__dict__)
    cmd_with_layer.validate()
    assert cmd_with_layer.__dict__ == before_with_layer

    cmd_without_layer = UpdateAnnotationCommand(10, {"short_descr": "Only desc"})
    before_without_layer = deepcopy(cmd_without_layer.__dict__)
    cmd_without_layer.validate()
    assert cmd_without_layer.__dict__ == before_without_layer


def test_update_annotation_run_and_errors(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.db.session")
    existing_layer = MagicMock()
    new_layer = MagicMock()
    updated = MagicMock()
    annotation = MagicMock(
        layer_id=1,
        layer=existing_layer,
        start_dttm=datetime(2026, 1, 1, 0, 0),
        end_dttm=datetime(2026, 1, 5, 0, 0),
    )
    find_ann_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.update.AnnotationDAO.find_by_id",
        return_value=annotation,
    )
    find_layer_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.update.AnnotationLayerDAO.find_by_id",
        return_value=new_layer,
    )
    unique_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.update.AnnotationDAO.validate_update_uniqueness",
        return_value=True,
    )
    update_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.update.AnnotationDAO.update",
        return_value=updated,
    )

    cmd = UpdateAnnotationCommand(
        10,
        {
            "layer": 2,
            "short_descr": "Updated",
            "start_dttm": datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc),
        },
        layer_id=1,
    )
    before = deepcopy(cmd.__dict__)
    assert cmd.run() is updated
    assert cmd.__dict__ == before
    update_mock.assert_called_once_with(
        annotation,
        {
            "layer": new_layer,
            "short_descr": "Updated",
            "start_dttm": datetime(2026, 1, 2, 0, 0),
        },
    )

    find_ann_mock.return_value = None
    with pytest.raises(AnnotationNotFoundError):
        UpdateAnnotationCommand(10, {"short_descr": "x"}).validate()

    find_ann_mock.return_value = annotation
    with pytest.raises(AnnotationNotFoundError):
        UpdateAnnotationCommand(10, {"short_descr": "x"}, layer_id=999).validate()

    find_layer_mock.return_value = None
    with pytest.raises(AnnotationLayerNotFoundError):
        UpdateAnnotationCommand(10, {"layer": 999, "short_descr": "x"}).validate()

    find_layer_mock.return_value = new_layer
    unique_mock.return_value = False
    with pytest.raises(AnnotationInvalidError):
        UpdateAnnotationCommand(
            10,
            {
                "layer": 2,
                "short_descr": "dup",
                "start_dttm": datetime(2026, 1, 10, 0, 0, tzinfo=timezone.utc),
            },
        ).validate()


def test_delete_annotation_validate_is_stateless(
    mocker: MockerFixture,
) -> None:
    annotations = [MagicMock(layer_id=1), MagicMock(layer_id=1)]
    mocker.patch(
        "superset.commands.annotation_layer.annotation.delete.AnnotationDAO.find_by_ids",
        return_value=annotations,
    )

    cmd = DeleteAnnotationCommand([1, 2], layer_id=1)
    before = deepcopy(cmd.__dict__)

    cmd.validate()
    assert cmd.__dict__ == before


def test_delete_annotation_run_and_errors(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.db.session")
    annotations = [MagicMock(layer_id=1), MagicMock(layer_id=1)]
    find_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.delete.AnnotationDAO.find_by_ids",
        return_value=annotations,
    )
    delete_mock = mocker.patch(
        "superset.commands.annotation_layer.annotation.delete.AnnotationDAO.delete",
    )

    DeleteAnnotationCommand([1, 2], layer_id=1).run()
    delete_mock.assert_called_once_with(annotations)

    find_mock.return_value = [annotations[0]]
    with pytest.raises(AnnotationNotFoundError):
        DeleteAnnotationCommand([1, 2], layer_id=1).validate()

    find_mock.return_value = [MagicMock(layer_id=1), MagicMock(layer_id=2)]
    with pytest.raises(AnnotationNotFoundError):
        DeleteAnnotationCommand([1, 2], layer_id=1).validate()
