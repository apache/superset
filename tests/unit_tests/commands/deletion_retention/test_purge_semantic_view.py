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
"""Purging an archived semantic view detaches charts and drops its permission."""

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm.session import Session

from superset import security_manager
from superset.commands.deletion_retention.purge_cascade import (
    cascade_hard_delete,
    CascadeResult,
)
from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database
from superset.models.helpers import skip_visibility_filter
from superset.models.slice import Slice
from superset.reports.models import ReportSchedule
from superset.semantic_layers.models import SemanticLayer, SemanticView


@pytest.fixture
def session_engine(tmp_path: Path) -> Engine:
    """File-backed SQLite with working SAVEPOINTs, as the purge needs."""
    engine: Engine = create_engine(f"sqlite:///{tmp_path / 'purge.db'}")

    @event.listens_for(engine, "connect")
    def _disable_pysqlite_transactions(dbapi_connection: Any, _: Any) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _emit_begin(connection: Any) -> None:
        connection.exec_driver_sql("BEGIN")

    return engine


def _archived_view_with_chart(session: Session) -> tuple[SemanticView, Slice, Slice]:
    """An archived view with one chart, and a dataset chart sharing its id."""
    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    layer: SemanticLayer = SemanticLayer(name="layer", type="test", configuration="{}")
    session.add(layer)
    session.flush()
    view: SemanticView = SemanticView(
        name="view", semantic_layer_uuid=layer.uuid, configuration="{}"
    )
    session.add(view)
    session.flush()
    database: Database = Database(database_name="examples", sqlalchemy_uri="sqlite://")
    dataset: SqlaTable = SqlaTable(
        id=view.id, table_name="same_id", database=database, schema="public"
    )
    session.add(dataset)
    session.flush()
    chart: Slice = Slice(
        slice_name="on view",
        datasource_type="semantic_view",
        datasource_id=view.id,
        viz_type="table",
        query_context='{"datasource": {"id": %d, "type": "semantic_view"}}' % view.id,
    )
    bystander: Slice = Slice(
        slice_name="on dataset",
        datasource_type="table",
        datasource_id=dataset.id,
        viz_type="table",
    )
    session.add_all([chart, bystander])
    session.flush()
    view.deleted_at = datetime(2020, 1, 1)
    session.commit()
    return view, chart, bystander


def _purge(session: Session, view: SemanticView) -> CascadeResult:
    result: CascadeResult = cascade_hard_delete(
        session, view, enforce_window=False, require_archived=True
    )
    session.commit()
    session.expire_all()
    return result


def test_purge_detaches_view_charts_and_drops_permission(
    session: Session, app_context: None
) -> None:
    """The view's chart is kept and detached; a same-id dataset chart is not."""
    view: SemanticView
    chart: Slice
    bystander: Slice
    view, chart, bystander = _archived_view_with_chart(session)
    view_id: int = view.id
    perm: str = view.perm
    assert security_manager.find_permission_view_menu("datasource_access", perm)
    bystander_before: tuple[Any, ...] = (bystander.datasource_id, bystander.perm)

    result: CascadeResult = _purge(session, view)

    assert result.purged
    with skip_visibility_filter(session, SemanticView):
        assert session.get(SemanticView, view_id) is None
    kept: Slice = session.get(Slice, chart.id)
    assert (kept.datasource_id, kept.perm, kept.schema_perm) == (None, None, None)
    # The data endpoint replays the saved context; it must not name the old id.
    assert kept.query_context is None
    assert (
        session.get(Slice, bystander.id).datasource_id,
        session.get(Slice, bystander.id).perm,
    ) == bystander_before
    assert security_manager.find_permission_view_menu("datasource_access", perm) is None


def test_purge_is_blocked_while_a_report_uses_the_view(
    session: Session, app_context: None
) -> None:
    """An active schedule on the view's chart blocks the purge."""
    view: SemanticView
    chart: Slice
    view, chart, _ = _archived_view_with_chart(session)
    session.execute(
        ReportSchedule.__table__.insert().values(  # pylint: disable=no-member
            type="Report",
            name="Weekly",
            crontab="0 0 * * *",
            active=True,
            chart_id=chart.id,
            creation_method="alerts_reports",
        )
    )
    session.commit()
    view_id: int = view.id

    result: CascadeResult = _purge(session, view)

    assert not result.purged
    assert result.blocked_reason_code == "report_schedule"
    table: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    assert (
        session.execute(
            sa.select(table.c.id).where(table.c.id == view_id)
        ).scalar_one_or_none()
        == view_id
    )
