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

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.orm.session import Session

from superset import db
from superset.utils import json


@pytest.fixture
def seeded(session: Session) -> dict[str, Any]:
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    SqlaTable.metadata.create_all(db.session.get_bind())
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name="sales",
        database=database,
        columns=[
            TableColumn(column_name="amount", type="INTEGER"),
            TableColumn(column_name="region", type="VARCHAR"),
            TableColumn(column_name="ds", type="TIMESTAMP"),
            TableColumn(column_name="double_amount", expression="amount * 2"),
        ],
        metrics=[
            SqlMetric(metric_name="revenue", expression="SUM(amount)"),
            SqlMetric(metric_name="rows", expression="COUNT(*)"),
        ],
    )
    db.session.add(table)
    db.session.flush()

    def chart(name: str, params: dict[str, Any]) -> Slice:
        obj = Slice(
            slice_name=name,
            datasource_id=table.id,
            datasource_type="table",
            viz_type="table",
            params=json.dumps(params),
        )
        db.session.add(obj)
        return obj

    groupby = chart("groupby chart", {"groupby": ["region"]})
    adhoc_metric = chart(
        "adhoc metric chart",
        {"metrics": [{"expressionType": "SQL", "sqlExpression": "SUM(amount)"}]},
    )
    adhoc_filter = chart(
        "adhoc filter chart",
        {"adhoc_filters": [{"expressionType": "SQL", "sqlExpression": "amount > 5"}]},
    )
    saved_metric = chart("saved metric chart", {"metrics": ["revenue"]})
    unrelated = chart("unrelated chart", {"groupby": ["ds"]})

    dashboard = Dashboard(
        dashboard_title="D1",
        slug="d1",
        json_metadata=json.dumps(
            {
                "native_filter_configuration": [
                    {
                        "id": "NATIVE_FILTER-1",
                        "name": "Region filter",
                        "targets": [
                            {"datasetId": table.id, "column": {"name": "region"}}
                        ],
                    }
                ]
            }
        ),
    )
    db.session.add(dashboard)
    db.session.flush()
    return {
        "table": table,
        "groupby": groupby,
        "adhoc_metric": adhoc_metric,
        "adhoc_filter": adhoc_filter,
        "saved_metric": saved_metric,
        "unrelated": unrelated,
        "dashboard": dashboard,
    }


def _post(client: Any, pk: int, body: Any) -> Any:
    return client.post(f"/api/v1/dataset/{pk}/column_usage", json=body)


@pytest.fixture
def allowed(mocker: Any) -> Any:
    from superset import security_manager

    mocker.patch.object(security_manager, "raise_for_editorship")
    mocker.patch.object(security_manager, "can_access_chart", return_value=True)
    mocker.patch.object(security_manager, "can_access_dashboard", return_value=True)
    return security_manager


def test_usage(
    client: Any, full_api_access: None, seeded: dict[str, Any], allowed: Any
) -> None:
    response = _post(client, seeded["table"].id, {"columns": ["amount", "region"]})
    assert response.status_code == 200, response.json
    result = response.json["result"]
    assert result["metrics"] == [
        {"metric_name": "revenue", "columns": {"amount": "possible"}}
    ]
    assert result["calculated_columns"] == [
        {"column_name": "double_amount", "columns": {"amount": "possible"}}
    ]
    assert {c["slice_name"]: c["columns"] for c in result["charts"]} == {
        "groupby chart": {"region": "exact"},
        "adhoc metric chart": {"amount": "possible"},
        "adhoc filter chart": {"amount": "possible"},
        "saved metric chart": {"amount": "possible"},
    }
    assert result["dashboards"] == [
        {
            "id": seeded["dashboard"].id,
            "title": "D1",
            "filters": ["Region filter"],
            "columns": {"region": "exact"},
        }
    ]


def test_inaccessible_objects_are_not_scanned_or_returned(
    client: Any, full_api_access: None, seeded: dict[str, Any], allowed: Any
) -> None:
    hidden = seeded["groupby"]
    allowed.can_access_chart.side_effect = lambda chart: chart.id != hidden.id
    allowed.can_access_dashboard.return_value = False
    response = _post(client, seeded["table"].id, {"columns": ["region"]})
    assert response.status_code == 200
    assert response.json["result"]["charts"] == []
    assert response.json["result"]["dashboards"] == []
    assert "D1" not in json.dumps(response.json)


def test_404(
    client: Any,
    full_api_access: None,
    seeded: dict[str, Any],
    allowed: Any,
    mocker: Any,
) -> None:
    assert _post(client, 99999, {"columns": ["a"]}).status_code == 404
    mocker.patch.object(allowed, "can_access_datasource", return_value=False)
    assert _post(client, seeded["table"].id, {"columns": ["a"]}).status_code == 404


def test_403_for_non_editors(
    client: Any, full_api_access: None, seeded: dict[str, Any], mocker: Any
) -> None:
    from superset import security_manager
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    mocker.patch.object(
        security_manager,
        "raise_for_editorship",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="nope",
                error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    )
    assert _post(client, seeded["table"].id, {"columns": ["a"]}).status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {"columns": []},
        {"columns": [f"c{i}" for i in range(501)]},
        {"columns": [1]},
        {"columns": [""]},
        {"columns": ["x" * 256]},
        {"columns": "amount"},
        {},
    ],
)
def test_400(
    client: Any, full_api_access: None, seeded: dict[str, Any], allowed: Any, body: Any
) -> None:
    assert _post(client, seeded["table"].id, body).status_code == 400


def test_non_json_body(
    client: Any, full_api_access: None, seeded: dict[str, Any], allowed: Any
) -> None:
    response = client.post(
        f"/api/v1/dataset/{seeded['table'].id}/column_usage",
        data="columns=amount",
        content_type="application/x-www-form-urlencoded",
    )
    assert response.status_code == 400


@pytest.mark.parametrize("app", [{"FAB_API_SWAGGER_UI": True}], indirect=True)
def test_openapi_spec_builds(client: Any, full_api_access: None) -> None:
    response = client.get("/api/v1/_openapi")
    assert response.status_code == 200, response.data[:300]
    assert "/api/v1/dataset/{pk}/column_usage" in response.json["paths"]
