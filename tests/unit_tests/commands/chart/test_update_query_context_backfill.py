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
"""Query-context-only chart updates through the real command and database.

Explore and report execution save a chart's query context in the background
when the chart has none, as a user who may not be an editor of the chart. Such
an update may fill in a missing context; replacing one the chart already has
needs editorship, like any other edit.
"""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import g
from flask_appbuilder import Model
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset.app import SupersetApp
from superset.charts.schemas import ChartPutSchema
from superset.commands.chart.exceptions import (
    ChartForbiddenError,
    ChartInvalidError,
    ChartQueryContextBasisChangedError,
)
from superset.commands.chart.update import UpdateChartCommand
from superset.connectors.sqla.models import SqlaTable
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.extensions import db
from superset.models.core import Database
from superset.models.slice import Slice
from superset.utils import json

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app",
    [
        {
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "FAB_CREATE_DB": False,
            "FAB_UPDATE_PERMS": False,
        }
    ],
    indirect=True,
)


def _not_an_editor() -> SupersetSecurityException:
    return SupersetSecurityException(
        SupersetError(
            message="User is not an editor of this chart",
            error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
            level=ErrorLevel.ERROR,
        )
    )


@pytest.fixture
def session(app: SupersetApp) -> Iterator[Session]:
    assert db.engine.url.get_backend_name() == "sqlite"
    assert not db.engine.url.database
    Model.metadata.create_all(db.engine)
    g.user = None
    try:
        yield db.session()
    finally:
        db.session.remove()
        Model.metadata.drop_all(db.engine)


@pytest.fixture
def editorship(mocker: MockerFixture) -> MagicMock:
    """A signed-in, non-guest user who can read the chart; editorship is set
    per test through ``side_effect``."""
    mocker.patch(
        "superset.commands.chart.update.security_manager.can_access_all_datasources",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.chart.update.security_manager.is_guest_user",
        return_value=False,
    )
    mocker.patch("superset.commands.chart.update.security_manager.raise_for_access")
    return mocker.patch(
        "superset.commands.chart.update.security_manager.raise_for_editorship"
    )


def _dataset(session: Session, name: str) -> SqlaTable:
    dataset = SqlaTable(
        table_name=name,
        database=Database(database_name=f"{name}_db", sqlalchemy_uri="sqlite://"),
    )
    session.add(dataset)
    session.commit()
    return dataset


def _context(dataset_id: int, columns: list[str]) -> str:
    return json.dumps(
        {
            "datasource": {"id": dataset_id, "type": "table"},
            "queries": [{"metrics": ["count"], "columns": columns}],
        }
    )


def _chart(session: Session, dataset: SqlaTable, query_context: str | None) -> int:
    chart = Slice(
        slice_name="Chart",
        datasource_type="table",
        datasource_id=dataset.id,
        viz_type="table",
        params=json.dumps({"metrics": ["count"], "groupby": ["region"]}),
        query_context=query_context,
    )
    session.add(chart)
    session.commit()
    return chart.id


def _query_context_update(query_context: str) -> dict[str, Any]:
    """The body Explore and reports send, as the REST handler loads it."""
    return ChartPutSchema().load(
        {"query_context": query_context, "query_context_generation": True}
    )


def _stored(session: Session, chart_id: int) -> str | None:
    session.expire_all()
    return session.query(Slice).filter_by(id=chart_id).one().query_context


@pytest.mark.parametrize("missing", [None, ""])
def test_non_editor_backfills_a_missing_query_context(
    session: Session, editorship: MagicMock, missing: str | None
) -> None:
    editorship.side_effect = _not_an_editor()
    dataset = _dataset(session, "ds")
    chart_id = _chart(session, dataset, missing)
    backfill = _context(dataset.id, ["region"])

    UpdateChartCommand(chart_id, _query_context_update(backfill)).run()

    editorship.assert_not_called()
    assert _stored(session, chart_id) == backfill


def test_non_editor_cannot_replace_a_stored_query_context(
    session: Session, editorship: MagicMock
) -> None:
    editorship.side_effect = _not_an_editor()
    dataset = _dataset(session, "ds")
    stored = _context(dataset.id, ["region"])
    chart_id = _chart(session, dataset, stored)

    with pytest.raises(ChartForbiddenError):
        UpdateChartCommand(
            chart_id, _query_context_update(_context(dataset.id, ["other"]))
        ).run()

    editorship.assert_called_once()
    assert _stored(session, chart_id) == stored


def test_editor_replaces_a_stored_query_context(
    session: Session, editorship: MagicMock
) -> None:
    dataset = _dataset(session, "ds")
    chart_id = _chart(session, dataset, _context(dataset.id, ["region"]))
    replacement = _context(dataset.id, ["other"])

    UpdateChartCommand(chart_id, _query_context_update(replacement)).run()

    editorship.assert_called_once()
    assert _stored(session, chart_id) == replacement


def test_non_editor_backfill_must_target_the_chart_datasource(
    session: Session, editorship: MagicMock
) -> None:
    editorship.side_effect = _not_an_editor()
    dataset = _dataset(session, "ds")
    other = _dataset(session, "other")
    chart_id = _chart(session, dataset, None)

    with pytest.raises(ChartInvalidError):
        UpdateChartCommand(
            chart_id, _query_context_update(_context(other.id, ["region"]))
        ).run()

    assert _stored(session, chart_id) is None


@pytest.mark.parametrize("with_basis", [False, True])
def test_backfill_does_not_overwrite_a_context_saved_after_validation(
    session: Session, editorship: MagicMock, mocker: MockerFixture, with_basis: bool
) -> None:
    """
    A backfill validated against a missing context does not replace one an
    editor saved before the backfill is written, whether or not it names the
    chart state it was built from (``query_context_basis_changed_on``, which
    Explore sends). The editor's save keeps ``changed_on``, as two saves in the
    same second do on a database that stores it in whole seconds, so only the
    stored query context tells them apart.
    """
    editorship.side_effect = _not_an_editor()
    dataset = _dataset(session, "ds")
    chart_id = _chart(session, dataset, None)
    saved_by_editor = _context(dataset.id, ["region"])
    body: dict[str, Any] = {
        "query_context": _context(dataset.id, ["other"]),
        "query_context_generation": True,
    }
    if with_basis:
        changed_on = session.query(Slice).filter_by(id=chart_id).one().changed_on
        body["query_context_basis_changed_on"] = changed_on.isoformat()
    validate = UpdateChartCommand._validated_model_and_properties
    table = Slice.__table__

    def validate_then_editor_saves(command: UpdateChartCommand) -> tuple[Any, ...]:
        validated = validate(command)
        session.execute(
            table.update()
            .where(table.c.id == chart_id)
            .values(query_context=saved_by_editor, changed_on=table.c.changed_on)
        )
        session.commit()
        return validated

    mocker.patch.object(
        UpdateChartCommand,
        "_validated_model_and_properties",
        autospec=True,
        side_effect=validate_then_editor_saves,
    )

    with pytest.raises(ChartQueryContextBasisChangedError):
        UpdateChartCommand(chart_id, ChartPutSchema().load(body)).run()

    assert _stored(session, chart_id) == saved_by_editor
