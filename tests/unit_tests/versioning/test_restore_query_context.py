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
"""Chart version restore and the chart's saved query context.

``query_context`` is not versioned, so a restore that rewrites the chart's
query definition must not leave the newer saved query behind.
"""

from collections.abc import Iterator
from datetime import datetime
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
import sqlalchemy as sa
from flask_appbuilder import Model
from sqlalchemy.orm import Session
from sqlalchemy_continuum import version_class

from superset import security_manager
from superset.app import SupersetApp
from superset.commands.chart.exceptions import ChartQueryContextBasisChangedError
from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.commands.chart.update import UpdateChartCommand
from superset.connectors.sqla.models import SqlaTable
from superset.extensions import db
from superset.models.core import Database
from superset.models.slice import Slice
from superset.models.sql_lab import SavedQuery
from superset.utils import json
from superset.versioning.queries import derive_version_uuid

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)

NEWER_QUERY_CONTEXT: str = json.dumps({"queries": [{"metrics": ["sum__newer"]}]})


@pytest.fixture(autouse=True)
def _stub_restore_content_recheck() -> Iterator[None]:
    """Stub the restored-content access re-check.

    The restore commands re-run the create/update data-access check on the
    snapshot being restored: they resolve its data source and re-authorize it,
    the way the update command does. That needs an authenticated request
    context and a resolvable data source, neither of which these engine tests
    set up — they already stub ``raise_for_editorship`` for the same reason.
    Stubbing the single resolution hook the re-check relies on turns it into a
    no-op, leaving the restore engine itself fully exercised.
    """
    from superset.commands.version_restore import BaseRestoreVersionCommand

    with patch.object(
        BaseRestoreVersionCommand, "_resolve_target_version", return_value=None
    ):
        yield


@pytest.fixture
def capture_session(app: SupersetApp) -> Iterator[Session]:
    """Keep native listeners while all metadata lives in disposable SQLite."""
    assert db.engine.url.get_backend_name() == "sqlite"
    assert not db.engine.url.database
    Model.metadata.create_all(db.engine)
    session: Session = db.session()
    yield session
    db.session.remove()
    Model.metadata.drop_all(db.engine)


def _latest_version(session: Session, entity: Any) -> UUID:
    shadow: Any = version_class(type(entity))
    transaction_id: int = session.scalar(
        sa.select(sa.func.max(shadow.transaction_id)).where(shadow.id == entity.id)
    )
    return derive_version_uuid(entity.uuid, transaction_id)


def _table(session: Session, name: str) -> SqlaTable:
    dataset: SqlaTable = SqlaTable(
        table_name=name,
        database=Database(database_name=f"{name}_db", sqlalchemy_uri="sqlite://"),
    )
    session.add(dataset)
    session.commit()
    return dataset


def _chart(session: Session, dataset: SqlaTable) -> Slice:
    chart: Slice = Slice(
        slice_name="chart",
        datasource_type="table",
        datasource_id=dataset.id,
        viz_type="table",
        params=json.dumps({"metrics": ["sum__older"]}),
        query_context=json.dumps({"queries": [{"metrics": ["sum__older"]}]}),
    )
    session.add(chart)
    session.commit()
    return chart


def _restore(session: Session, chart: Slice, version: UUID) -> Slice:
    assert chart.uuid is not None
    chart_uuid: UUID = chart.uuid
    with patch.object(security_manager, "raise_for_editorship"):
        RestoreChartVersionCommand(chart_uuid, version).run()
    session.expire_all()
    return session.query(Slice).filter_by(uuid=chart_uuid).one()


def test_restore_with_different_params_clears_query_context(
    capture_session: Session,
) -> None:
    """The newer saved query must not outlive the params it was built from."""
    chart: Slice = _chart(capture_session, _table(capture_session, "ds"))
    older: UUID = _latest_version(capture_session, chart)
    chart.params = json.dumps({"metrics": ["sum__newer"]})
    chart.query_context = NEWER_QUERY_CONTEXT
    capture_session.commit()

    restored: Slice = _restore(capture_session, chart, older)

    assert json.loads(restored.params) == {"metrics": ["sum__older"]}
    assert restored.query_context is None


def test_restore_with_different_viz_type_clears_query_context(
    capture_session: Session,
) -> None:
    chart: Slice = _chart(capture_session, _table(capture_session, "ds"))
    older: UUID = _latest_version(capture_session, chart)
    chart.viz_type = "pie"
    chart.query_context = NEWER_QUERY_CONTEXT
    capture_session.commit()

    restored: Slice = _restore(capture_session, chart, older)

    assert restored.viz_type == "table"
    assert restored.query_context is None


def test_restore_with_different_datasource_clears_query_context(
    capture_session: Session,
) -> None:
    """A context naming the newer datasource must not survive the repoint."""
    original: SqlaTable = _table(capture_session, "original")
    chart: Slice = _chart(capture_session, original)
    older: UUID = _latest_version(capture_session, chart)
    chart.datasource_id = _table(capture_session, "newer").id
    chart.query_context = NEWER_QUERY_CONTEXT
    capture_session.commit()

    restored: Slice = _restore(capture_session, chart, older)

    assert restored.datasource_id == original.id
    assert restored.query_context is None


def test_restore_with_different_datasource_type_clears_query_context(
    capture_session: Session,
) -> None:
    """A repoint to another datasource type with the same id still clears."""
    database: Database = Database(database_name="query_db", sqlalchemy_uri="sqlite://")
    capture_session.add(database)
    capture_session.flush()
    saved_query: SavedQuery = SavedQuery(
        label="saved", sql="select 1", db_id=database.id
    )
    capture_session.add(saved_query)
    capture_session.commit()
    chart: Slice = Slice(
        slice_name="chart",
        datasource_type="saved_query",
        datasource_id=saved_query.id,
        viz_type="table",
        query_context=json.dumps({"queries": [{"metrics": ["sum__older"]}]}),
    )
    capture_session.add(chart)
    capture_session.commit()
    older: UUID = _latest_version(capture_session, chart)
    dataset: SqlaTable = _table(capture_session, "ds")
    assert dataset.id == saved_query.id
    chart.datasource_type = "table"
    chart.query_context = NEWER_QUERY_CONTEXT
    capture_session.commit()

    restored: Slice = _restore(capture_session, chart, older)

    assert (restored.datasource_type, restored.datasource_id) == (
        "saved_query",
        saved_query.id,
    )
    assert restored.query_context is None


def test_restore_with_same_query_definition_keeps_query_context(
    capture_session: Session,
) -> None:
    """A restore that only changes presentation keeps a still-valid context."""
    chart: Slice = _chart(capture_session, _table(capture_session, "ds"))
    older: UUID = _latest_version(capture_session, chart)
    chart.slice_name = "renamed"
    chart.description = "newer description"
    capture_session.commit()
    saved_context: str | None = chart.query_context

    restored: Slice = _restore(capture_session, chart, older)

    assert restored.slice_name == "chart"
    assert restored.query_context == saved_context


def _background_query_context_save(chart_id: int, basis: dict[str, Any]) -> None:
    """Apply Explore's background ``query_context`` backfill for ``chart_id``."""
    with (
        patch.object(security_manager, "raise_for_access"),
        patch.object(security_manager, "is_guest_user", return_value=False),
        patch.object(security_manager, "can_access_all_datasources", return_value=True),
    ):
        UpdateChartCommand(
            chart_id,
            {
                "query_context": NEWER_QUERY_CONTEXT,
                "query_context_generation": True,
                **basis,
            },
        ).run()


def test_background_save_prepared_before_restore_does_not_undo_it(
    capture_session: Session,
) -> None:
    """A backfill built from pre-restore form data must not land after it.

    Explore opens a chart with no saved query context and builds one from the
    form data it loaded. A same-datasource restore then rewrites the params
    and clears the context. The backfill, arriving late, must not store the
    query the restore replaced.
    """
    chart: Slice = _chart(capture_session, _table(capture_session, "ds"))
    older: UUID = _latest_version(capture_session, chart)
    chart.params = json.dumps({"metrics": ["sum__newer"]})
    chart.query_context = None
    capture_session.commit()
    chart_id: int = chart.id
    # What Explore loaded, and what its backfill was prepared from.
    loaded_changed_on: datetime = chart.changed_on

    _restore(capture_session, chart, older)

    with pytest.raises(ChartQueryContextBasisChangedError):
        _background_query_context_save(
            chart_id, {"query_context_basis_changed_on": loaded_changed_on}
        )
    capture_session.expire_all()
    restored: Slice = capture_session.query(Slice).filter_by(id=chart_id).one()

    assert json.loads(restored.params) == {"metrics": ["sum__older"]}
    assert restored.query_context is None


def test_background_save_on_unchanged_chart_stores_query_context(
    capture_session: Session,
) -> None:
    """A backfill whose basis still matches the chart is stored as before."""
    chart: Slice = _chart(capture_session, _table(capture_session, "ds"))
    chart.query_context = None
    capture_session.commit()
    chart_id: int = chart.id
    loaded_changed_on: datetime = chart.changed_on

    _background_query_context_save(
        chart_id, {"query_context_basis_changed_on": loaded_changed_on}
    )
    capture_session.expire_all()
    saved: Slice = capture_session.query(Slice).filter_by(id=chart_id).one()

    assert saved.query_context == NEWER_QUERY_CONTEXT
