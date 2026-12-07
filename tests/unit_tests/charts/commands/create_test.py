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
"""Transactional identity binding for caller-synthesized chart contexts."""

from typing import Any

import pytest
from flask import g
from flask_appbuilder.security.sqla.models import User
from pytest_mock import MockerFixture
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from superset.commands.chart.create import CreateChartCommand
from superset.commands.chart.exceptions import ChartCreateFailedError
from superset.commands.chart.query_context_builder import build_query_context_config
from superset.models.slice import Slice
from superset.utils import json
from tests.unit_tests.mcp_service.chart.test_mixed_copy_merge import mixed_yoy_percentage_form_data


@pytest.mark.parametrize("bind", [False, True])
def test_create_binds_context_before_hook(
    app: Any, session: Session, mocker: MockerFixture, bind: bool
) -> None:
    """Real DAO creation allocates a fresh ID before binding and creation hooks."""
    Slice.metadata.create_all(session.get_bind())
    user = User(
        username="copy_author",
        first_name="Copy",
        last_name="Author",
        email="copy@example.test",
    )
    session.add(user)
    session.flush()
    g.user = user
    params = mixed_yoy_percentage_form_data()
    context = build_query_context_config(params, "mixed_timeseries", 22)
    assert context is not None
    command = CreateChartCommand(
        {
            "slice_name": "Copy",
            "datasource_id": 22,
            "datasource_type": "table",
            "params": json.dumps(params),
            "query_context": json.dumps(context),
        },
        bind_query_context=bind,
    )
    mocker.patch.object(command, "validate")
    seen: list[dict[str, Any]] = []

    def after_create(chart: Slice, asset_type: str) -> None:
        """Capture exactly what ordinary creation hooks observe."""
        assert asset_type == "chart"
        seen.append(json.loads(chart.query_context))
        if bind:
            assert chart.id is not None
            assert seen[-1]["form_data"]["slice_id"] == chart.id

    mocker.patch.dict(app.config, {"AFTER_ASSET_CREATE": after_create})
    created = command.run()
    assert created.id is not None
    assert created.uuid is not None
    assert created.last_saved_by == user
    assert json.loads(created.query_context) == seen[0]
    if not bind:
        assert "slice_id" not in seen[0]["form_data"]
    assert "slice_id" not in json.loads(created.params)
    assert created.certified_by is None
    assert created.dashboards == []


def test_context_binding_failure_rolls_back_creation(
    session: Session, mocker: MockerFixture
) -> None:
    """A binding failure cannot leave a partially created chart row behind."""
    Slice.metadata.create_all(session.get_bind())
    user = User(
        username="copy_author",
        first_name="Copy",
        last_name="Author",
        email="copy@example.test",
    )
    session.add(user)
    session.commit()
    g.user = user
    command = CreateChartCommand(
        {
            "slice_name": "Copy",
            "datasource_id": 22,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "query_context": "{}",
        },
        bind_query_context=True,
    )
    mocker.patch.object(command, "validate")
    mocker.patch(
        "superset.commands.chart.query_context_builder.bind_slice_id",
        side_effect=SQLAlchemyError("invalid context"),
    )
    with pytest.raises(ChartCreateFailedError):
        command.run()
    assert session.query(Slice).count() == 0


def test_bound_mixed_yoy_percentage_copy_saved_data_endpoint(
    app: Any,
    session: Session,
    mocker: MockerFixture,
    tmp_path: Any,
    full_api_access: None,
) -> None:
    """Read a real saved two-query copy against a temporary SQLite datasource."""
    from unittest.mock import Mock

    from sqlalchemy import create_engine, text

    from superset import security_manager
    from superset.charts.data.api import ChartDataRestApi
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    Slice.metadata.create_all(session.get_bind())
    user = User(
        username="copy_reader",
        first_name="Copy",
        last_name="Reader",
        email="reader@example.test",
    )
    session.add(user)
    uri = f"sqlite:///{tmp_path / 'sales.db'}"
    engine = create_engine(uri)
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE sales (order_date DATETIME, sales FLOAT, region TEXT)")
        )
        connection.execute(
            text(
                "INSERT INTO sales VALUES ('2025-01-01', 100, 'West'), "
                "('2024-01-01', 80, 'West')"
            )
        )
    engine.dispose()
    dataset = SqlaTable(
        table_name="sales",
        database=Database(database_name="Copy data", sqlalchemy_uri=uri),
        columns=[
            TableColumn(column_name="order_date", type="DATETIME", is_dttm=True),
            TableColumn(column_name="sales", type="FLOAT"),
            TableColumn(column_name="region", type="TEXT"),
        ],
        metrics=[
            SqlMetric(metric_name=name, expression="SUM(sales)")
            for name in ("old_primary", "old_secondary", "ranking")
        ],
        main_dttm_col="order_date",
    )
    session.add(dataset)
    session.flush()
    g.user = user
    params = mixed_yoy_percentage_form_data()
    params.pop("dashboards", None)
    params["datasource"] = f"{dataset.id}__table"
    context = build_query_context_config(params, "mixed_timeseries", dataset.id)
    assert context is not None
    command = CreateChartCommand(
        {
            "slice_name": "YoY mixed chart copy",
            "datasource_id": dataset.id,
            "datasource_type": "table",
            "params": json.dumps(params),
            "query_context": json.dumps(context),
        },
        bind_query_context=True,
    )
    mocker.patch.object(security_manager, "raise_for_access")
    mocker.patch("superset.commands.chart.create.populate_subjects")
    created = command.run()
    api = ChartDataRestApi()
    api.datamodel = Mock()
    api.datamodel.get.return_value = created
    api._base_filters = []
    with app.test_request_context(f"/api/v1/chart/{created.id}/data/"):
        g.user = user
        response = api.get_data(created.id)
    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert len(payload["result"]) == 2
    stored = json.loads(created.query_context)
    assert stored["form_data"]["slice_id"] == created.id
    assert stored["queries"][0]["metrics"] == params["metrics"]
    assert stored["queries"][1]["metrics"] == params["metrics_b"]
    assert any(
        operator["operation"] == "compare"
        for operator in stored["queries"][1]["post_processing"]
    )


@pytest.mark.parametrize("override", [False, True])
def test_bound_semantic_copy_saved_data_endpoint(
    app: Any,
    session: Session,
    mocker: MockerFixture,
    full_api_access: None,
    semantic_layers_enabled: None,
    override: bool,
) -> None:
    """Replay both saved queries through the real version gate and provider mapper."""
    from unittest.mock import Mock, PropertyMock

    import pyarrow as pa
    from superset_core.semantic_layers.types import Dimension, SemanticResult

    from superset.charts.data.api import ChartDataRestApi
    from superset.mcp_service.chart.chart_helpers import (
        _query_semantic_selection_version,
    )
    from superset.mcp_service.chart.chart_utils import (
        map_config_to_form_data,
        merge_form_data_for_update,
    )
    from superset.mcp_service.chart.schemas import MixedTimeseriesChartConfig
    from superset.semantic_layers.models import SemanticView
    from tests.unit_tests.semantic_layers.selection_identity_test import IdentityView

    provider = IdentityView()
    provider.dimensions = {Dimension(id="region", name="region", type=pa.string())}
    execute = mocker.patch.object(
        provider,
        "get_table",
        return_value=SemanticResult(
            results=pa.table({"region": ["West"], "Orders.b": [2.0]}), requests=[]
        ),
    )
    view = SemanticView(id=7, name="Orders", configuration="{}")
    mocker.patch.object(
        SemanticView, "implementation", new_callable=PropertyMock, return_value=provider
    )
    mocker.patch(
        "superset.common.query_context_factory.DatasourceDAO.get_datasource",
        return_value=view,
    )
    mocker.patch("superset.common.query_context.QueryContext.raise_for_access")
    mocker.patch("superset.security_manager.raise_for_unsupported_guest_rls")
    mocker.patch(
        "superset.common.query_context_processor.QueryContextProcessor.query_cache_key",
        return_value="copy-version-test",
    )
    mocker.patch(
        "superset.common.query_context_processor.QueryContextProcessor.get_cache_timeout",
        return_value=-1,
    )
    Slice.metadata.create_all(session.get_bind())
    user = User(
        username="semantic_copy",
        first_name="Copy",
        last_name="Author",
        email="semantic@example.test",
    )
    session.add(user)
    session.flush()
    g.user = user
    params = {
        "viz_type": "mixed_timeseries",
        "datasource": "7__semantic_view",
        "x_axis": "region",
        "metrics": ["Orders.b"],
        "metrics_b": ["Orders.b"],
        "semantic_selection_version": "cube-member-id-v1",
    }
    if override:
        config = MixedTimeseriesChartConfig.model_validate(
            {
                "x": {"name": "region"},
                "y": [{"name": "Orders.b", "saved_metric": True}],
                "y_secondary": [{"name": "Orders.b", "saved_metric": True}],
                "show_legend": False,
            }
        )
        mocker.patch(
            "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
            return_value=False,
        )
        params = merge_form_data_for_update(
            params, map_config_to_form_data(config), config
        )
    context = build_query_context_config(params, "mixed_timeseries", 7, "semantic_view")
    assert context is not None
    for query in context["queries"]:
        query.setdefault("extras", {})["semantic_selection_version"] = (
            _query_semantic_selection_version(params, None)
        )
    command = CreateChartCommand(
        {
            "slice_name": "Semantic copy",
            "datasource_id": 7,
            "datasource_type": "semantic_view",
            "params": json.dumps(params),
            "query_context": json.dumps(context),
        },
        bind_query_context=True,
    )
    mocker.patch.object(command, "validate")
    created = command.run()
    api = ChartDataRestApi()
    api.datamodel = Mock()
    api.datamodel.get.return_value = created
    api._base_filters = []
    with app.test_request_context(f"/api/v1/chart/{created.id}/data/"):
        g.user = user
        response = api.get_data(created.id)
    assert response.status_code == 200, response.get_json()
    assert len(response.get_json()["result"]) == 2
    assert execute.call_count == 2
    assert all(
        call.args[0].selection_identity_version == "cube-member-id-v1"
        for call in execute.call_args_list
    )
    assert all(
        query["extras"]["semantic_selection_version"] == "cube-member-id-v1"
        for query in json.loads(created.query_context)["queries"]
    )
