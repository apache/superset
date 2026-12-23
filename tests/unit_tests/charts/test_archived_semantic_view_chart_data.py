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
"""Archived semantic sources are explained only after chart visibility checks."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session
from werkzeug.test import TestResponse

from superset import security_manager
from superset.charts.data.api import ChartDataRestApi
from superset.models.slice import Slice
from superset.semantic_layers.access import CHART_VIEW_UNAVAILABLE_MESSAGE
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.utils import json

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app",
    [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True, "SOFT_DELETE": True}}],
    indirect=True,
)


@pytest.fixture
def archived_chart(session: Session, mocker: MockerFixture) -> Slice:
    """Persist the actual archived relationship without provider or role callbacks."""
    Slice.metadata.create_all(session.get_bind())
    mocker.patch.object(ChartDataRestApi.datamodel, "_session", session)
    layer_uuid: UUID = uuid4()
    session.execute(
        SemanticLayer.__table__.insert().values(
            uuid=layer_uuid, name="layer", type="test", configuration={}
        )
    )
    session.execute(
        SemanticView.__table__.insert().values(
            id=71,
            uuid=UUID(int=71),
            name="view",
            semantic_layer_uuid=layer_uuid,
            configuration={},
            deleted_at=datetime(2025, 1, 1),
        )
    )
    payload: dict[str, Any] = {
        "datasource": {"id": 71, "type": "semantic_view"},
        "queries": [{}],
        "form_data": {"slice_id": 17},
    }
    session.execute(
        Slice.__table__.insert().values(
            id=17,
            slice_name="chart",
            datasource_id=71,
            datasource_type="semantic_view",
            viz_type="table",
            params="{}",
            query_context=json.dumps(payload),
        )
    )
    session.commit()
    chart: Slice | None = session.get(Slice, 17)
    assert chart is not None
    assert chart.semantic_view is None
    return chart


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize(
    "allowed", [True, False], ids=["visible-chart", "hidden-chart"]
)
def test_archived_view_message_requires_chart_access(
    client: FlaskClient,
    archived_chart: Slice,
    full_api_access: None,
    mocker: MockerFixture,
    method: str,
    allowed: bool,
) -> None:
    """Both routes retain 404 and use the real chart filter before explaining it."""
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=allowed
    )
    mocker.patch.object(security_manager, "can_view_all_charts", return_value=allowed)
    mocker.patch.object(security_manager, "user_view_menu_names", return_value=set())
    mocker.patch.object(
        security_manager, "get_accessible_databases", return_value=set()
    )
    response: TestResponse = (
        client.get("/api/v1/chart/17/data/")
        if method == "GET"
        else client.post(
            "/api/v1/chart/data", json=json.loads(archived_chart.query_context)
        )
    )
    assert response.status_code == 404
    assert response.json == {
        "message": CHART_VIEW_UNAVAILABLE_MESSAGE if allowed else "Not found"
    }


@pytest.mark.parametrize("slice_id", [17, "17", 17.0])
def test_uuid_source_and_supported_chart_identifiers(
    client: FlaskClient,
    archived_chart: Slice,
    full_api_access: None,
    mocker: MockerFixture,
    slice_id: int | str | float,
) -> None:
    """The message does not depend on internal datasource IDs or chart ID spelling."""
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    )
    payload: dict[str, Any] = json.loads(archived_chart.query_context)
    payload["datasource"]["id"] = str(UUID(int=71))
    payload["form_data"]["slice_id"] = slice_id
    response: TestResponse = client.post("/api/v1/chart/data", json=payload)
    assert response.status_code == 404
    assert response.json == {"message": CHART_VIEW_UNAVAILABLE_MESSAGE}


@pytest.mark.parametrize(
    "form_data",
    [
        pytest.param(None, id="none"),
        pytest.param({}, id="empty"),
        pytest.param([], id="list"),
        pytest.param("invalid", id="string"),
        pytest.param({"slice_id": 999}, id="missing-chart"),
        pytest.param({"slice_id": []}, id="list-id"),
        pytest.param({"slice_id": {}}, id="dict-id"),
    ],
)
def test_chartless_missing_source_stays_generic(
    client: FlaskClient,
    archived_chart: Slice,
    full_api_access: None,
    mocker: MockerFixture,
    form_data: object,
) -> None:
    """Naming an archived datasource alone does not disclose its lifecycle state."""
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    )
    payload: dict[str, Any] = json.loads(archived_chart.query_context)
    payload["form_data"] = form_data
    response: TestResponse = client.post("/api/v1/chart/data", json=payload)
    assert response.status_code == 404
    assert response.json == {"message": "Not found"}


def test_purged_chart_without_saved_context_keeps_its_response(
    client: FlaskClient,
    session: Session,
    archived_chart: Slice,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Purge detaches the chart and clears the context before datasource lookup."""
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    )
    session.execute(
        Slice.__table__.update()
        .where(Slice.id == 17)
        .values(datasource_id=None, query_context=None)
    )
    session.commit()
    response: TestResponse = client.get("/api/v1/chart/17/data/")
    assert response.status_code == 400
    assert response.json == {
        "message": "Chart has no query context saved. Please save the chart again."
    }


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_missing_ordinary_datasource_stays_generic(
    client: FlaskClient,
    session: Session,
    archived_chart: Slice,
    full_api_access: None,
    mocker: MockerFixture,
    method: str,
) -> None:
    """An ordinary dataset with the same numeric ID is not a semantic source."""
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    )
    payload: dict[str, Any] = json.loads(archived_chart.query_context)
    payload["datasource"]["type"] = "table"
    session.execute(
        Slice.__table__.update()
        .where(Slice.id == 17)
        .values(datasource_type="table", query_context=json.dumps(payload))
    )
    session.commit()
    response: TestResponse = (
        client.get("/api/v1/chart/17/data/")
        if method == "GET"
        else client.post("/api/v1/chart/data", json=payload)
    )
    assert response.status_code == 404
    assert response.json == {"message": "Not found"}


def test_live_view_with_missing_requested_source_stays_generic(
    client: FlaskClient,
    session: Session,
    archived_chart: Slice,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A missing requested source does not imply the chart's live view is gone."""
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    )
    session.execute(
        SemanticView.__table__.update()
        .where(SemanticView.id == 71)
        .values(deleted_at=None)
    )
    session.commit()
    session.expire_all()
    assert archived_chart.semantic_view is not None
    payload: dict[str, Any] = json.loads(archived_chart.query_context)
    payload["datasource"]["id"] = 999
    response: TestResponse = client.post("/api/v1/chart/data", json=payload)
    assert response.status_code == 404
    assert response.json == {"message": "Not found"}


def test_archived_chart_with_missing_table_source_stays_generic(
    client: FlaskClient,
    archived_chart: Slice,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A missing non-semantic source is not explained by the chart's view."""
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    )
    payload: dict[str, Any] = json.loads(archived_chart.query_context)
    payload["datasource"] = {"id": 999, "type": "table"}
    response: TestResponse = client.post("/api/v1/chart/data", json=payload)
    assert response.status_code == 404
    assert response.json == {"message": "Not found"}
