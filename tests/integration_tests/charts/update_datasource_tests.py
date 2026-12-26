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
"""Chart updates keep a query context paired with its validated datasource."""

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from flask.testing import FlaskClient
from flask_appbuilder.security.sqla.models import User
from sqlalchemy.engine import Connection

from superset import db, security_manager
from superset.commands.chart.exceptions import ChartUpdateFailedError
from superset.commands.chart.update import UpdateChartCommand
from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database
from superset.models.slice import Slice
from superset.subjects.utils import get_user_subject
from superset.utils import json
from superset.utils.core import override_user


def _context(datasource_id: int, *, force: bool = False) -> str:
    """Build a context with an explicit datasource identity."""
    return json.dumps(
        {
            "datasource": {"id": datasource_id, "type": "table"},
            "queries": [],
            "force": force,
        }
    )


@pytest.fixture
def chart_sources(app_context: object) -> Iterator[tuple[Slice, SqlaTable]]:
    """Create an owned chart and two independent datasource identities."""
    admin: User = security_manager.find_user("admin")
    database: Database = Database(
        database_name="chart_update_race", sqlalchemy_uri="sqlite://"
    )
    first: SqlaTable = SqlaTable(table_name="chart_update_first", database=database)
    second: SqlaTable = SqlaTable(table_name="chart_update_second", database=database)
    db.session.add_all([database, first, second])
    db.session.flush()
    chart: Slice = Slice(
        slice_name="Datasource update chart",
        viz_type="table",
        datasource_id=first.id,
        datasource_type="table",
        query_context=_context(first.id),
        params="{}",
        editors=[get_user_subject(admin.id)],
    )
    db.session.add(chart)
    db.session.commit()
    try:
        with override_user(admin):
            yield chart, second
    finally:
        db.session.rollback()
        db.session.delete(chart)
        db.session.flush()
        db.session.delete(first)
        db.session.delete(second)
        db.session.flush()
        db.session.delete(database)
        db.session.commit()


@pytest.mark.parametrize(
    "context_only", [True, False], ids=["background-context", "explore-save"]
)
def test_update_rejects_datasource_changed_after_validation(
    chart_sources: tuple[Slice, SqlaTable], context_only: bool
) -> None:
    """A concurrent repoint wins without acquiring a lock during validation."""
    if db.engine.dialect.name == "sqlite":
        pytest.skip("SQLite serializes writers; use PostgreSQL/MySQL for interleaving")
    chart: Slice
    second: SqlaTable
    chart, second = chart_sources
    chart_id: int = chart.id
    second_id: int = second.id
    second_context: str = _context(second_id)
    properties: dict[str, object] = {
        "query_context": _context(chart.datasource_id, force=True)
    }
    assert properties["query_context"] != chart.query_context
    if context_only:
        properties["query_context_generation"] = True
    else:
        properties.update(
            datasource_id=chart.datasource_id,
            datasource_type="table",
            params='{"saved": "first"}',
        )
    command: UpdateChartCommand = UpdateChartCommand(chart_id, properties)

    load = command._validated_model_and_properties

    def validate_then_repoint() -> tuple[Slice, dict[str, Any]]:
        """Commit a second request after the first validates its loaded row."""
        validated = load()
        connection: Connection
        with db.engine.begin() as connection:
            connection.execute(
                sa.update(Slice.__table__)
                .where(Slice.id == chart_id)
                .values(
                    datasource_id=second_id,
                    query_context=second_context,
                    params='{"saved": "second"}',
                )
            )
        return validated

    with patch.object(
        command, "_validated_model_and_properties", side_effect=validate_then_repoint
    ):
        with pytest.raises(ChartUpdateFailedError, match="Chart changed; reload"):
            command.run()

    db.session.expire_all()
    stored: Slice = db.session.get(Slice, chart_id)
    assert stored.datasource_id == second_id
    assert stored.datasource_type == "table"
    assert stored.query_context == second_context
    assert stored.params == '{"saved": "second"}'


def test_repoint_without_query_context_clears_stored_context(
    chart_sources: tuple[Slice, SqlaTable],
) -> None:
    """Changing datasource without a replacement context clears the old one."""
    chart: Slice
    second: SqlaTable
    chart, second = chart_sources
    chart_id: int = chart.id
    second_id: int = second.id
    UpdateChartCommand(
        chart_id, {"datasource_id": second_id, "datasource_type": "table"}
    ).run()
    db.session.expire_all()
    stored: Slice = db.session.get(Slice, chart_id)
    assert stored.datasource_id == second_id
    assert stored.datasource_type == "table"
    assert stored.query_context is None


@pytest.mark.parametrize(
    ("explicit_context", "initially_null"),
    [(False, True), (True, True), (True, False)],
    ids=["omitted-context", "explicit-null", "identical-context"],
)
def test_repoint_persists_context_after_concurrent_save(
    chart_sources: tuple[Slice, SqlaTable], explicit_context: bool, initially_null: bool
) -> None:
    """A context must be written even when it equals the initially loaded value."""
    if db.engine.dialect.name == "sqlite":
        pytest.skip("SQLite serializes writers; use PostgreSQL/MySQL for interleaving")
    chart: Slice
    second: SqlaTable
    chart, second = chart_sources
    replacement_context: str | None = None if initially_null else _context(second.id)
    # A legacy row can already contain a context for the requested new source.
    chart.query_context = replacement_context
    db.session.commit()
    chart_id: int = chart.id
    first_context: str = _context(chart.datasource_id)
    second_id: int = second.id
    properties: dict[str, object] = {
        "datasource_id": second_id,
        "datasource_type": "table",
    }
    if explicit_context:
        properties["query_context"] = replacement_context
    command: UpdateChartCommand = UpdateChartCommand(chart_id, properties)

    load = command._validated_model_and_properties

    def validate_then_save_context() -> tuple[Slice, dict[str, Any]]:
        """Save a valid context for the old source through another connection."""
        validated = load()
        connection: Connection
        with db.engine.begin() as connection:
            connection.execute(
                sa.update(Slice.__table__)
                .where(Slice.id == chart_id)
                .values(query_context=first_context)
            )
        return validated

    with patch.object(
        command,
        "_validated_model_and_properties",
        side_effect=validate_then_save_context,
    ):
        command.run()
    db.session.expire_all()
    stored: Slice = db.session.get(Slice, chart_id)
    assert stored.datasource_id == second_id
    assert stored.query_context == replacement_context


@pytest.mark.parametrize(
    "change_params", [False, True], ids=["same-params", "new-params"]
)
@pytest.mark.parametrize("change_viz_type", [False, True], ids=["same-viz", "new-viz"])
def test_concurrent_save_keeps_requested_query_definition_together(
    chart_sources: tuple[Slice, SqlaTable],
    change_params: bool,
    change_viz_type: bool,
) -> None:
    """A save writes its entire supplied definition, including unchanged fields."""
    if db.engine.dialect.name == "sqlite":
        pytest.skip("SQLite serializes writers; use PostgreSQL/MySQL for interleaving")
    chart: Slice = chart_sources[0]
    chart_id: int = chart.id
    initial_params: str = json.dumps({"groupby": ["initial"]})
    initial_context: dict[str, object] = {
        "datasource": {"id": chart.datasource_id, "type": "table"},
        "queries": [{"columns": ["initial"], "metrics": ["count"]}],
    }
    chart.params = initial_params
    chart.query_context = json.dumps(initial_context)
    db.session.commit()
    requested_column: str = "requested" if change_params else "initial"
    requested_params: str = json.dumps({"groupby": [requested_column]})
    requested_context: str = json.dumps(
        {
            **initial_context,
            "queries": [{"columns": [requested_column], "metrics": ["count"]}],
        }
    )
    requested_viz_type: str = "echarts_timeseries_bar" if change_viz_type else "table"
    command: UpdateChartCommand = UpdateChartCommand(
        chart_id,
        {
            "slice_name": "Renamed chart",
            "params": requested_params,
            "viz_type": requested_viz_type,
            "query_context": requested_context,
        },
    )

    load = command._validated_model_and_properties

    def validate_then_save_definition() -> tuple[Slice, dict[str, Any]]:
        """Another writer commits P2/Q2 after this request validates P1/Q1."""
        validated = load()
        connection: Connection
        with db.engine.begin() as connection:
            connection.execute(
                sa.update(Slice.__table__)
                .where(Slice.id == chart_id)
                .values(
                    params=json.dumps({"groupby": ["concurrent"]}),
                    viz_type="pie",
                    query_context=json.dumps(
                        {
                            **initial_context,
                            "queries": [
                                {"columns": ["concurrent"], "metrics": ["count"]}
                            ],
                        }
                    ),
                    description="Concurrent description",
                )
            )
        return validated

    with patch.object(
        command,
        "_validated_model_and_properties",
        side_effect=validate_then_save_definition,
    ):
        command.run()

    connection: Connection
    with db.engine.connect() as connection:
        stored: sa.Row = connection.execute(
            sa.select(
                Slice.params,
                Slice.viz_type,
                Slice.query_context,
                Slice.description,
                Slice.slice_name,
            ).where(Slice.id == chart_id)
        ).one()
    assert tuple(stored) == (
        requested_params,
        requested_viz_type,
        requested_context,
        "Concurrent description",
        "Renamed chart",
    )


def test_background_save_round_trips_explore_changed_on(
    chart_sources: tuple[Slice, SqlaTable],
    test_client: "FlaskClient[Any]",
    login_as: Callable[..., None],
) -> None:
    """The ``changed_on`` Explore loads is accepted as is; an older one is not."""
    chart: Slice = chart_sources[0]
    chart.query_context = None
    db.session.commit()
    chart_id: int = chart.id
    context: str = _context(chart.datasource_id)
    login_as("admin")

    explore: Any = test_client.get(f"/api/v1/explore/?slice_id={chart_id}")
    assert explore.status_code == 200
    loaded_changed_on: str = explore.json["result"]["slice"]["changed_on"]

    def backfill(changed_on: str, query_context: str) -> Any:
        """Send Explore's background save, built from the chart at a given time."""
        return test_client.put(
            f"/api/v1/chart/{chart_id}",
            json={
                "query_context": query_context,
                "query_context_generation": True,
                "query_context_basis_changed_on": changed_on,
            },
        )

    accepted: Any = backfill(loaded_changed_on, context)
    assert accepted.status_code == 200, accepted.json

    older: datetime = datetime.fromisoformat(loaded_changed_on) - timedelta(days=1)
    refused: Any = backfill(
        older.isoformat(), _context(chart_sources[0].datasource_id, force=True)
    )
    assert refused.status_code == 422
    assert refused.json["reason"] == "query_context_basis_changed"

    db.session.expire_all()
    stored: Slice = db.session.get(Slice, chart_id)
    assert stored.query_context == context
