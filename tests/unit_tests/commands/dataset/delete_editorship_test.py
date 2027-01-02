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
"""
Deleting a dataset column or metric must check editorship on the dataset:
``TableColumn`` and ``SqlMetric`` have no ``editors`` relationship, so
checking the column/metric itself denies every non-admin user, including
the dataset's own editors.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset.commands.dataset.columns.delete import DeleteDatasetColumnCommand
from superset.commands.dataset.columns.exceptions import (
    DatasetColumnForbiddenError,
)
from superset.commands.dataset.metrics.delete import DeleteDatasetMetricCommand
from superset.commands.dataset.metrics.exceptions import (
    DatasetMetricForbiddenError,
    DatasetMetricNotFoundError,
)
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.daos.dataset import DatasetDAO
from superset.exceptions import SupersetSecurityException
from superset.extensions import db
from superset.models.core import Database


def _dataset(name: str) -> SqlaTable:
    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member
    database = Database(database_name=f"{name}_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    dataset = SqlaTable(
        table_name=name,
        database=database,
        schema="main",
        columns=[TableColumn(column_name="value", type="BIGINT")],
        metrics=[SqlMetric(metric_name="total", expression="SUM(value)")],
    )
    db.session.add(dataset)
    db.session.commit()
    return dataset


def _editor_only_for_dataset(resource: Any) -> None:
    """
    Mirror ``is_editor`` for a non-admin dataset editor: only a resource
    carrying an ``editors`` relationship (the dataset) can pass.
    """
    if not hasattr(resource, "editors"):
        raise SupersetSecurityException(MagicMock())


def _always_forbidden(resource: Any) -> None:
    raise SupersetSecurityException(MagicMock())


def test_dataset_editor_can_delete_column(
    mocker: MockerFixture, session: Session
) -> None:
    dataset = _dataset("editor_delete_column")
    column = dataset.columns[0]
    mocker.patch.object(DatasetDAO, "find_by_id", return_value=dataset)
    check = mocker.patch(
        "superset.commands.dataset.columns.delete"
        ".security_manager.raise_for_editorship",
        side_effect=_editor_only_for_dataset,
    )

    DeleteDatasetColumnCommand(dataset.id, column.id).run()

    check.assert_called_once_with(dataset)
    assert db.session.get(TableColumn, column.id) is None


def test_non_editor_cannot_delete_column(
    mocker: MockerFixture, session: Session
) -> None:
    dataset = _dataset("non_editor_delete_column")
    column = dataset.columns[0]
    mocker.patch.object(DatasetDAO, "find_by_id", return_value=dataset)
    mocker.patch(
        "superset.commands.dataset.columns.delete"
        ".security_manager.raise_for_editorship",
        side_effect=_always_forbidden,
    )

    with pytest.raises(DatasetColumnForbiddenError):
        DeleteDatasetColumnCommand(dataset.id, column.id).run()

    assert db.session.get(TableColumn, column.id) is not None


def test_dataset_editor_can_delete_metric(
    mocker: MockerFixture, session: Session
) -> None:
    dataset = _dataset("editor_delete_metric")
    metric = dataset.metrics[0]
    mocker.patch.object(DatasetDAO, "find_by_id", return_value=dataset)
    check = mocker.patch(
        "superset.commands.dataset.metrics.delete"
        ".security_manager.raise_for_editorship",
        side_effect=_editor_only_for_dataset,
    )

    DeleteDatasetMetricCommand(dataset.id, metric.id).run()

    check.assert_called_once_with(dataset)
    assert db.session.get(SqlMetric, metric.id) is None


def test_non_editor_cannot_delete_metric(
    mocker: MockerFixture, session: Session
) -> None:
    dataset = _dataset("non_editor_delete_metric")
    metric = dataset.metrics[0]
    mocker.patch.object(DatasetDAO, "find_by_id", return_value=dataset)
    mocker.patch(
        "superset.commands.dataset.metrics.delete"
        ".security_manager.raise_for_editorship",
        side_effect=_always_forbidden,
    )

    with pytest.raises(DatasetMetricForbiddenError):
        DeleteDatasetMetricCommand(dataset.id, metric.id).run()

    assert db.session.get(SqlMetric, metric.id) is not None


def test_metric_of_another_dataset_is_not_found(
    mocker: MockerFixture, session: Session
) -> None:
    dataset = _dataset("metric_scope_owner")
    other = _dataset("metric_scope_other")
    metric = other.metrics[0]
    mocker.patch.object(DatasetDAO, "find_by_id", return_value=dataset)
    mocker.patch(
        "superset.commands.dataset.metrics.delete"
        ".security_manager.raise_for_editorship",
        side_effect=_editor_only_for_dataset,
    )

    with pytest.raises(DatasetMetricNotFoundError):
        DeleteDatasetMetricCommand(dataset.id, metric.id).run()

    assert db.session.get(SqlMetric, metric.id) is not None


def test_column_of_externally_managed_dataset_is_not_deleted(
    mocker: MockerFixture, session: Session
) -> None:
    dataset = _dataset("external_delete_column")
    dataset.is_managed_externally = True
    db.session.commit()
    column = dataset.columns[0]
    mocker.patch.object(DatasetDAO, "find_by_id", return_value=dataset)
    mocker.patch(
        "superset.commands.dataset.columns.delete"
        ".security_manager.raise_for_editorship",
        side_effect=_editor_only_for_dataset,
    )

    with pytest.raises(DatasetColumnForbiddenError):
        DeleteDatasetColumnCommand(dataset.id, column.id).run()

    assert db.session.get(TableColumn, column.id) is not None


def test_metric_of_externally_managed_dataset_is_not_deleted(
    mocker: MockerFixture, session: Session
) -> None:
    dataset = _dataset("external_delete_metric")
    dataset.is_managed_externally = True
    db.session.commit()
    metric = dataset.metrics[0]
    mocker.patch.object(DatasetDAO, "find_by_id", return_value=dataset)
    mocker.patch(
        "superset.commands.dataset.metrics.delete"
        ".security_manager.raise_for_editorship",
        side_effect=_editor_only_for_dataset,
    )

    with pytest.raises(DatasetMetricForbiddenError):
        DeleteDatasetMetricCommand(dataset.id, metric.id).run()

    assert db.session.get(SqlMetric, metric.id) is not None
