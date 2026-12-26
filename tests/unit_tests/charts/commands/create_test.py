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

import importlib
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from flask import g
from flask_appbuilder.security.sqla.models import User
from freezegun import freeze_time
from pytest_mock import MockerFixture
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from superset.commands.chart.create import CreateChartCommand
from superset.commands.chart.exceptions import ChartCreateFailedError
from superset.commands.chart.query_context_builder import build_query_context_config
from superset.mcp_service.chart.schemas import ChartConfig, DuplicateChartRequest
from superset.models.slice import Slice
from superset.utils import json
from tests.unit_tests.mcp_service.chart.test_mixed_copy_merge import (
    mixed_yoy_percentage_config,
    mixed_yoy_percentage_form_data,
)


async def _save_copy_via_tool(
    source: Slice,
    config: ChartConfig | None,
    mocker: MockerFixture,
    session: Session,
) -> Slice:
    """Persist the real tool's payload, stubbing access, compilation and URL cache."""
    from superset.mcp_service.chart.chart_utils import DatasetValidationResult
    from superset.mcp_service.chart.compile import CompileResult

    module = importlib.import_module("superset.mcp_service.chart.tool.duplicate_chart")
    mocker.patch("superset.mcp_service.auth.get_user_from_request", return_value=g.user)
    mocker.patch("superset.mcp_service.auth.check_tool_permission", return_value=True)
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch.object(module, "find_chart_by_identifier", return_value=source)
    mocker.patch.object(
        module,
        "check_chart_data_access",
        return_value=DatasetValidationResult(True, source.datasource_id, "Data", []),
    )
    mocker.patch.object(
        module, "_compile_chart", return_value=CompileResult(success=True)
    )
    mocker.patch.object(
        module, "MCPCreateFormDataCommand"
    ).return_value.run.return_value = "copy-key"
    mocker.patch.object(
        module, "get_superset_base_url", return_value="http://localhost:8088"
    )
    before = source.params

    async def inline_worker(
        func: Callable[..., Awaitable[Any]],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *worker_options: Any,
    ) -> Any:
        """Keep the real tool/auth on the SQLite fixture connection's thread."""
        return await func(*args, **kwargs)

    mocker.patch("superset.mcp_service.worker.run_in_worker", side_effect=inline_worker)
    result = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=source.id, config=config, save_chart=True, generate_preview=False
        ),
        AsyncMock(),
    )
    assert result.success, result.error
    assert result.chart.id != source.id
    created = session.get(Slice, result.chart.id)
    assert created is not None
    assert source.params == before
    assert result.api_endpoints["data"].endswith(f"/{created.id}/data/")
    return created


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
    mocker.patch.object(
        command, "_validated_properties", return_value=command._properties.copy()
    )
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


def test_create_keeps_malformed_query_context(
    session: Session, mocker: MockerFixture
) -> None:
    """A query context that isn't valid JSON is stored as is, not rejected."""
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
    command = CreateChartCommand(
        {
            "slice_name": "Copy",
            "datasource_id": 22,
            "datasource_type": "table",
            "viz_type": "mixed_timeseries",
            "query_context": "{not json",
        },
        bind_query_context=True,
    )
    mocker.patch.object(
        command, "_validated_properties", return_value=command._properties.copy()
    )
    created = command.run()
    assert created.id is not None
    assert created.query_context == "{not json"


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
    mocker.patch.object(
        command, "_validated_properties", return_value=command._properties.copy()
    )
    mocker.patch(
        "superset.commands.chart.query_context_builder.bind_slice_id",
        side_effect=SQLAlchemyError("invalid context"),
    )
    with pytest.raises(ChartCreateFailedError):
        command.run()
    assert session.query(Slice).count() == 0


@pytest.mark.parametrize(
    "override,time_edit",
    [(False, None), (True, None), (True, "2025-01-01 : 2026-01-01")],
)
async def test_bound_mixed_yoy_percentage_copy_saved_data_endpoint(
    app: Any,
    session: Session,
    mocker: MockerFixture,
    tmp_path: Any,
    full_api_access: None,
    override: bool,
    time_edit: str | None,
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
                "INSERT INTO sales VALUES ('2025-01-15 12:00:00', 100, 'West'), "
                "('2024-01-15 12:00:00', 80, 'West')"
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
            for name in (
                "old_primary",
                "old_secondary",
                "new_primary",
                "new_secondary",
                "ranking",
            )
        ],
        main_dttm_col="order_date",
    )
    session.add(dataset)
    session.flush()
    g.user = user
    params = mixed_yoy_percentage_form_data()
    params.pop("dashboards", None)
    params["datasource"] = f"{dataset.id}__table"
    source = Slice(
        slice_name="YoY mixed chart",
        viz_type="mixed_timeseries",
        datasource_id=dataset.id,
        datasource_type="table",
        params=json.dumps(params),
    )
    session.add(source)
    session.flush()
    mocker.patch.object(security_manager, "raise_for_access")
    mocker.patch("superset.commands.chart.create.populate_subjects")
    # The SQL assertions below read ``query``, which chart-data responses only
    # carry for roles with "can view query on Dashboard".
    can_access = security_manager.can_access
    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda permission, view: (
            (permission, view) == ("can_view_query", "Dashboard")
            or can_access(permission, view)
        ),
    )
    created = await _save_copy_via_tool(
        source,
        mixed_yoy_percentage_config(
            **({"time_range_b": time_edit} if time_edit else {})
        )
        if override
        else None,
        mocker,
        session,
    )
    api = ChartDataRestApi()
    api.datamodel = Mock()
    api.datamodel.get.return_value = created
    api._base_filters = []
    with (
        freeze_time("2026-02-15"),
        app.test_request_context(f"/api/v1/chart/{created.id}/data/"),
    ):
        g.user = user
        response = api.get_data(created.id)
    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert len(payload["result"]) == 2
    assert all(result["data"] for result in payload["result"]), json.dumps(payload)
    assert (
        payload["result"][0]["data"][0]["new_primary" if override else "old_primary"]
        == 100
    )
    stored = json.loads(created.query_context)
    assert stored["form_data"]["slice_id"] == created.id
    assert stored["queries"][0]["metrics"] == (
        ["new_primary", *params["metrics"][1:]] if override else params["metrics"]
    )
    assert stored["queries"][1]["metrics"] == (
        ["new_secondary"] if override else params["metrics_b"]
    )
    for index, query in enumerate(stored["queries"]):
        comparator = (
            time_edit
            if index == 1 and time_edit
            else params["adhoc_filters"][0]["comparator"]
        )
        assert any(
            f["op"] == "TEMPORAL_RANGE" and f["val"] == comparator
            for f in query["filters"]
        )
    if time_edit:
        # Validate executed SQL, not merely a top-level range ignored by SQL.
        assert "2026-01-01" in payload["result"][1]["query"]
        assert "2026-02-01" not in payload["result"][1]["query"]
    assert any(
        operator["operation"] == "compare"
        and operator["options"]["compare_type"] == "percentage"
        for operator in stored["queries"][1]["post_processing"]
    )


@pytest.mark.parametrize("override", [False, True])
async def test_bound_semantic_copy_saved_data_endpoint(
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
    config = None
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
    source = Slice(
        slice_name="Semantic source",
        viz_type="mixed_timeseries",
        datasource_id=7,
        datasource_type="semantic_view",
        params=json.dumps(params),
    )
    session.add(source)
    session.flush()
    mocker.patch.object(SemanticView, "raise_for_access")
    mocker.patch("superset.security_manager.raise_for_access")
    mocker.patch("superset.commands.chart.create.populate_subjects")
    created = await _save_copy_via_tool(source, config, mocker, session)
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


@pytest.mark.parametrize("identifier_kind", ["id", "numeric_string", "uuid"])
@pytest.mark.parametrize("save", [False, True])
async def test_duplicate_hidden_chart_uses_real_visibility_filter(
    app: Any,
    session: Session,
    mocker: MockerFixture,
    identifier_kind: str,
    save: bool,
) -> None:
    """Dataset grants do not bypass the real DAO's chart viewer restrictions."""
    from unittest.mock import PropertyMock

    from superset import security_manager
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.chart import ChartDAO
    from superset.mcp_service.chart.chart_helpers import find_chart_by_identifier
    from superset.models.core import Database
    from superset.subjects.models import Subject
    from superset.subjects.types import SubjectType

    Slice.metadata.create_all(session.get_bind())
    caller = User(
        username="caller",
        first_name="Copy",
        last_name="Caller",
        email="caller@example.test",
    )
    viewer = User(
        username="viewer",
        first_name="Chart",
        last_name="Viewer",
        email="viewer@example.test",
    )
    database = Database(database_name="visibility", sqlalchemy_uri="sqlite://")
    session.add_all([caller, viewer, database])
    session.flush()
    table = SqlaTable(table_name="public_data", database_id=database.id)
    session.add(table)
    session.flush()
    viewer_subject = Subject(label="viewer", type=SubjectType.USER, user_id=viewer.id)
    source = Slice(
        slice_name="Restricted chart",
        viz_type="mixed_timeseries",
        datasource_id=table.id,
        datasource_type="table",
        params=json.dumps(mixed_yoy_percentage_form_data()),
        viewers=[viewer_subject],
    )
    session.add(source)
    session.flush()
    g.user = caller
    mocker.patch.object(
        security_manager, "can_access_all_datasources", return_value=False
    )
    mocker.patch.object(security_manager, "get_accessible_databases", return_value=[])
    mocker.patch.object(
        security_manager,
        "user_view_menu_names",
        side_effect=lambda permission: (
            {table.perm} if permission == "datasource_access" else set()
        ),
    )
    mocker.patch.dict(app.config, {"EXTRA_ACCESS_QUERY_FILTERS": {}})
    identifier = {
        "id": source.id,
        "numeric_string": str(source.id),
        "uuid": str(source.uuid),
    }[identifier_kind]
    assert ChartDAO.find_by_id(source.id, skip_base_filter=True) is source
    assert find_chart_by_identifier(identifier) is None
    # Removing only the viewer restriction exposes the same chart via the
    # dataset grant, proving the restriction -- not a missing row -- hid it.
    source.viewers = []
    session.flush()
    assert find_chart_by_identifier(identifier) is source
    source.viewers = [viewer_subject]
    session.flush()

    module = importlib.import_module("superset.mcp_service.chart.tool.duplicate_chart")
    mocker.patch("superset.mcp_service.auth.get_user_from_request", return_value=caller)
    mocker.patch("superset.mcp_service.auth.check_tool_permission", return_value=True)
    mocker.patch("superset.utils.log.DBEventLogger.log")
    params = mocker.patch.object(
        Slice,
        "params",
        new_callable=PropertyMock,
        side_effect=AssertionError("Hidden chart params must not be read"),
    )
    access = mocker.patch.object(module, "check_chart_data_access")
    cache = mocker.patch.object(module, "MCPCreateFormDataCommand")
    create = mocker.patch.object(module, "CreateChartCommand")

    async def inline_worker(
        func: Callable[..., Awaitable[Any]],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *worker_options: Any,
    ) -> Any:
        """Run the real tool/auth on the SQLite fixture connection's thread."""
        return await func(*args, **kwargs)

    mocker.patch("superset.mcp_service.worker.run_in_worker", side_effect=inline_worker)
    result = await module.duplicate_chart(
        DuplicateChartRequest(identifier=identifier, save_chart=save), AsyncMock()
    )
    assert not result.success
    assert result.error.error_type == "NotFound"
    params.assert_not_called()
    access.assert_not_called()
    cache.assert_not_called()
    create.assert_not_called()
