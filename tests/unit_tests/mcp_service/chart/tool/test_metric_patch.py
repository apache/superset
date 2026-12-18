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

"""Metric patches exercise tool normalization and native validation end to end."""

import importlib
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.mcp_service.chart.chart_utils import DatasetValidationResult
from superset.mcp_service.chart.compile import CompileResult
from superset.mcp_service.chart.schemas import (
    ColumnRef,
    DuplicateChartRequest,
    GenerateChartRequest,
    GenerateChartResponse,
    MixedTimeseriesChartConfig,
    UpdateChartRequest,
    XYChartConfig,
)
from superset.models.core import Database
from superset.utils import json
from tests.unit_tests.mcp_service.conftest import regular_user


@pytest.fixture
def metric_tool_env(mocker: MockerFixture) -> dict[str, Any]:
    """Isolate IO only; keep normalization, plugin and reference validation real."""
    dataset: SqlaTable = SqlaTable(
        id=22,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name="order_date", type="TIMESTAMP", is_dttm=True),
            TableColumn(column_name="sales", type="FLOAT"),
            TableColumn(column_name="latitude", type="FLOAT"),
            TableColumn(column_name="longitude", type="FLOAT"),
        ],
        metrics=[
            SqlMetric(
                metric_name=name,
                expression="SUM(sales)",
                verbose_name="Gross Margin" if name == "gross_margin" else None,
            )
            for name in (
                "old_primary",
                "old_secondary",
                "Revenue",
                "100",
                "gross_margin",
            )
        ],
    )
    source: Mock = Mock(
        id=42,
        uuid=uuid4(),
        datasource_id=22,
        datasource_type="table",
        datasource=dataset,
        slice_name="Metrics",
        description=None,
        cache_timeout=None,
    )
    mocker.patch(
        "superset.mcp_service.auth.get_user_from_request",
        return_value=regular_user(id=1, username="admin"),
    )
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset)
    mocker.patch("superset.mcp_service.auth.has_dataset_access", return_value=True)
    mocker.patch(
        "superset.mcp_service.auth.check_chart_data_access",
        return_value=DatasetValidationResult(True, 22, "events", []),
    )
    modules: dict[str, ModuleType] = {
        name: importlib.import_module(f"superset.mcp_service.chart.tool.{name}_chart")
        for name in ("duplicate", "update")
    }
    for module in modules.values():
        mocker.patch.object(module, "find_chart_by_identifier", return_value=source)
        mocker.patch.object(
            module, "_compile_chart", return_value=CompileResult(success=True)
        )
    mocker.patch.object(
        modules["duplicate"],
        "check_chart_data_access",
        return_value=DatasetValidationResult(True, 22, "events", []),
    )
    cache: Mock = mocker.patch.object(modules["duplicate"], "MCPCreateFormDataCommand")
    cache.return_value.run.return_value = "preview-key"
    preview: Mock = mocker.patch.object(
        modules["update"],
        "_create_preview_url",
        return_value=("http://localhost/explore/?form_data_key=key", "key", []),
    )
    create: Mock = mocker.patch.object(modules["duplicate"], "CreateChartCommand")
    create.return_value.run.return_value = source
    update: Mock = mocker.patch("superset.commands.chart.update.UpdateChartCommand")
    update.return_value.run.return_value = source
    # An unrelated disabled plugin must not participate in validating a patch.
    mocker.patch(
        "superset.mcp_service.chart.registry._filter_config",
        importlib.import_module(
            "superset.mcp_service.chart.registry"
        )._PluginFilterConfig(disabled_plugins=frozenset({"table"})),
    )
    return {
        "source": source,
        "modules": modules,
        "cache": cache,
        "preview": preview,
        "create": create,
        "update": update,
    }


@pytest.mark.parametrize("tool", ["duplicate", "update"])
@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize(
    ("metric_name", "canonical"),
    [("revenue", "Revenue"), ("  gRoSs MaRgIn  ", "gross_margin")],
)
@pytest.mark.parametrize(
    "shape", ["xy", "mixed", "inherited", "same_label_sql", "geographic"]
)
async def test_metric_tool_real_validation(
    metric_tool_env: dict[str, Any],
    tool: str,
    save: bool,
    shape: str,
    metric_name: str,
    canonical: str,
) -> None:
    """Both tools accept query-local labels and normalize refs with Table disabled."""
    env: dict[str, Any] = metric_tool_env
    native: dict[str, Any] = {
        "datasource": "22__table",
        "viz_type": "echarts_timeseries_line",
        "x_axis": "order_date",
        "metrics": ["old_primary"],
        "adhoc_filters": [],
        "unknown_control": {"keep": True},
    }
    replacements: list[dict[str, Any]] = [
        {"old": "old_primary", "new": {"name": metric_name, "saved_metric": True}}
    ]
    if shape not in {"xy", "geographic"}:
        native["viz_type"] = "mixed_timeseries"
        replacements[0]["query"] = "A"
        if shape != "inherited":
            native["metrics_b"] = ["old_secondary"]
        replacements.append(
            {
                "query": "B",
                "old": "old_primary" if shape == "inherited" else "old_secondary",
                "new": {"name": metric_name, "saved_metric": True},
            }
        )
    if shape == "same_label_sql":
        for entry, expression in zip(
            replacements, ["SUM(sales)", "AVG(sales)"], strict=True
        ):
            entry["new"] = {"sql_expression": expression, "label": "Value"}
    if shape == "geographic":
        native = {
            "viz_type": "deck_scatter",
            "datasource": "22__table",
            "mcp_geographic": True,
            "spatial": {"type": "latlong", "latCol": "latitude", "lonCol": "longitude"},
            "point_radius_fixed": {"type": "metric", "value": "old_primary"},
            "unknown_control": {"keep": True},
        }
    env["source"].viz_type = native["viz_type"]
    env["source"].params = json.dumps(native)
    before: str = env["source"].params
    request: DuplicateChartRequest | UpdateChartRequest = (
        DuplicateChartRequest(
            identifier=42,
            replace_metrics=replacements,
            save_chart=save,
            generate_preview=not save,
        )
        if tool == "duplicate"
        else UpdateChartRequest(
            identifier=42,
            replace_metrics=replacements,
            generate_preview=not save,
            preview_formats=[],
        )
    )
    response: GenerateChartResponse = await getattr(
        env["modules"][tool], f"{tool}_chart"
    )(request, AsyncMock())
    assert response.success, response.error
    if tool == "duplicate":
        candidate: dict[str, Any] = json.loads(
            env["create"].call_args.args[0]["params"]
            if save
            else env["cache"].call_args.args[0].form_data
        )
    else:
        candidate = (
            json.loads(env["update"].call_args.args[1]["params"])
            if save
            else env["preview"].call_args.args[1]
        )
    assert candidate["unknown_control"] == native["unknown_control"]
    if shape == "geographic":
        assert candidate["point_radius_fixed"] == {"type": "metric", "value": canonical}
        assert candidate["spatial"] == native["spatial"]
    elif shape == "same_label_sql":
        assert candidate["metrics"][0]["sqlExpression"] == "SUM(sales)"
        assert candidate["metrics_b"][0]["sqlExpression"] == "AVG(sales)"
    else:
        assert candidate["metrics"] == [canonical]
        if shape not in {"xy", "geographic"}:
            assert candidate["metrics_b"] == [canonical]
    assert env["source"].params == before


@pytest.mark.parametrize("tool", ["duplicate", "update"])
@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize(
    "ref",
    [
        {"name": "Revenue", "aggregate": "SUM"},
        {"name": "missing", "saved_metric": True},
        {"name": "order_date", "aggregate": "SUM"},
    ],
)
async def test_metric_tool_rejects_invalid_refs(
    metric_tool_env: dict[str, Any],
    tool: str,
    save: bool,
    ref: dict[str, Any],
) -> None:
    """Ordinary ref/aggregation errors happen before cache or persistence."""
    env: dict[str, Any] = metric_tool_env
    env["source"].viz_type = "echarts_timeseries_line"
    env["source"].params = json.dumps(
        {
            "viz_type": "echarts_timeseries_line",
            "x_axis": "order_date",
            "metrics": ["old_primary"],
        }
    )
    replacements: list[dict[str, Any]] = [{"old": "old_primary", "new": ref}]
    request: DuplicateChartRequest | UpdateChartRequest = (
        DuplicateChartRequest(
            identifier=42, replace_metrics=replacements, save_chart=save
        )
        if tool == "duplicate"
        else UpdateChartRequest(
            identifier=42, replace_metrics=replacements, generate_preview=not save
        )
    )
    response: GenerateChartResponse = await getattr(
        env["modules"][tool], f"{tool}_chart"
    )(request, AsyncMock())
    assert not response.success
    assert response.error is not None
    for key in ("cache", "preview", "create", "update"):
        env[key].assert_not_called()


@pytest.mark.parametrize("tool", ["duplicate", "update"])
@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("override", ["__time_range", "__time_col"])
async def test_primary_range_override_refused_before_io(
    metric_tool_env: dict[str, Any],
    tool: str,
    save: bool,
    override: str,
) -> None:
    """Neither tool caches or writes a comparator edit defeated by legacy bounds."""
    from tests.unit_tests.mcp_service.chart.test_mixed_copy_merge import (
        mixed_yoy_percentage_config,
        mixed_yoy_percentage_form_data,
    )

    env: dict[str, Any] = metric_tool_env
    source: dict[str, Any] = mixed_yoy_percentage_form_data()
    source["extra_filters"] = [
        {
            "col": override,
            "op": "==",
            "val": "2024-01-01 : 2025-01-01"
            if override == "__time_range"
            else "order_date",
        }
    ]
    env["source"].viz_type = "mixed_timeseries"
    env["source"].params = json.dumps(source)
    config: MixedTimeseriesChartConfig = mixed_yoy_percentage_config(
        time_range="2024-01-01 : 2024-04-01"
    )
    request: DuplicateChartRequest | UpdateChartRequest = (
        DuplicateChartRequest(identifier=42, config=config, save_chart=save)
        if tool == "duplicate"
        else UpdateChartRequest(identifier=42, config=config, generate_preview=not save)
    )
    response: GenerateChartResponse = await getattr(
        env["modules"][tool], f"{tool}_chart"
    )(request, AsyncMock())
    assert not response.success
    assert response.error is not None
    assert "A-only" in response.error.details or "A-only" in response.error.message
    for key in ("cache", "preview", "create", "update"):
        env[key].assert_not_called()


@pytest.mark.parametrize("tool", ["duplicate", "update"])
@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize(
    "new",
    [
        {"name": "Revenue", "saved_metric": True},
        {"name": "100", "saved_metric": True},
        {"name": "sales", "aggregate": "SUM"},
        {"sql_expression": "SUM(sales)", "label": "Revenue"},
    ],
)
async def test_legacy_radius_replacement_through_tool(
    metric_tool_env: dict[str, Any],
    tool: str,
    save: bool,
    new: dict[str, Any],
) -> None:
    """Both tools validate and publish legacy radius edits in their native shape."""
    from superset.mcp_service.chart.chart_utils import create_metric_object
    from superset.mcp_service.chart.plugins.geographic import DeckScatterChartPlugin
    from superset.mcp_service.chart.schemas import MetricReplacement

    env: dict[str, Any] = metric_tool_env
    native: dict[str, Any] = {
        "viz_type": "deck_scatter",
        "datasource": "22__table",
        "mcp_geographic": True,
        "spatial": {"type": "latlong", "latCol": "latitude", "lonCol": "longitude"},
        "point_radius_fixed": "old_primary",
        "unknown_control": {"keep": True},
    }
    env["source"].viz_type = native["viz_type"]
    env["source"].params = json.dumps(native)
    before: str = env["source"].params
    replacement: MetricReplacement = MetricReplacement(old="old_primary", new=new)
    request: DuplicateChartRequest | UpdateChartRequest = (
        DuplicateChartRequest(
            identifier=42,
            replace_metrics=[replacement],
            save_chart=save,
            generate_preview=not save,
        )
        if tool == "duplicate"
        else UpdateChartRequest(
            identifier=42,
            replace_metrics=[replacement],
            generate_preview=not save,
            preview_formats=[],
        )
    )
    response: GenerateChartResponse = await getattr(
        env["modules"][tool], f"{tool}_chart"
    )(request, AsyncMock())
    assert response.success, response.error
    if tool == "duplicate":
        candidate: dict[str, Any] = json.loads(
            env["create"].call_args.args[0]["params"]
            if save
            else env["cache"].call_args.args[0].form_data
        )
    else:
        candidate = (
            json.loads(env["update"].call_args.args[1]["params"])
            if save
            else env["preview"].call_args.args[1]
        )
    expected: dict[str, Any] | str = create_metric_object(replacement.new)
    assert candidate["point_radius_fixed"] == {"type": "metric", "value": expected}
    plugin: DeckScatterChartPlugin = DeckScatterChartPlugin()
    assert plugin.result_metrics(candidate) == [expected]
    queries: list[dict[str, Any]] | None = plugin.build_query_dicts(
        candidate, viz_type="deck_scatter", engine="", row_limit=None, order_desc=None
    )
    assert queries is not None
    assert queries[0]["metrics"] == [expected]
    assert candidate["spatial"] == native["spatial"]
    assert candidate["unknown_control"] == native["unknown_control"]
    assert env["source"].params == before


@pytest.mark.parametrize("tool", ["duplicate", "update"])
@pytest.mark.parametrize("technical_collision", [False, True])
@pytest.mark.parametrize("name", [" gross margin ", " GROSS MARGIN "])
async def test_metric_tool_rejects_ambiguous_display_names(
    metric_tool_env: dict[str, Any], tool: str, technical_collision: bool, name: str
) -> None:
    """An ambiguous saved alias fails before either preview or persistence."""
    env = metric_tool_env
    other_name = "Gross Margin" if technical_collision else "net_margin"
    env["source"].datasource.metrics.append(
        SqlMetric(
            metric_name=other_name, verbose_name="Gross Margin", expression="SUM(sales)"
        )
    )
    env["source"].viz_type = "echarts_timeseries_line"
    env["source"].params = json.dumps(
        {
            "viz_type": "echarts_timeseries_line",
            "x_axis": "order_date",
            "metrics": ["Revenue"],
        }
    )
    replacements = [{"old": "Revenue", "new": {"name": name, "saved_metric": True}}]
    request = (
        DuplicateChartRequest(identifier=42, replace_metrics=replacements)
        if tool == "duplicate"
        else UpdateChartRequest(identifier=42, replace_metrics=replacements)
    )
    response = await getattr(env["modules"][tool], f"{tool}_chart")(
        request, AsyncMock()
    )
    assert not response.success
    assert response.error is not None
    assert "ambiguous" in response.error.message.lower()
    assert "gross_margin" in response.error.details
    assert other_name in response.error.details
    for key in ("cache", "preview", "create", "update"):
        env[key].assert_not_called()


@pytest.fixture
def semantic_metric_tool_env(
    metric_tool_env: dict[str, Any], mocker: MockerFixture
) -> dict[str, Any]:
    """Keep semantic validation and mapping real, replacing only IO boundaries."""
    env = metric_tool_env
    source = env["source"]
    view = Mock(id=source.datasource_id, columns=source.datasource.columns)
    view.name = view.datasource_name = view.table_name = "events"
    view.implementation.selection_identity_version = None
    view.metrics = [
        SqlMetric(metric_name="revenue", expression="revenue"),
        SqlMetric(
            metric_name="gross_margin", verbose_name="Gross Margin", expression="margin"
        ),
    ]
    source.datasource = view
    source.datasource_type = "semantic_view"
    source.viz_type = "echarts_timeseries_line"
    source.params = json.dumps(
        {
            "viz_type": source.viz_type,
            "datasource": "22__semantic_view",
            "x_axis": "order_date",
            "metrics": ["revenue"],
        }
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch(
        "superset.daos.dataset.DatasetDAO.find_by_id",
        side_effect=AssertionError("Semantic references must not query table metadata"),
    )
    module = importlib.import_module("superset.mcp_service.chart.tool.generate_chart")
    env["modules"]["generate"] = module
    mocker.patch.object(
        module, "_compile_chart", return_value=CompileResult(success=True)
    )
    create = mocker.patch("superset.commands.chart.create.CreateChartCommand")
    create.return_value.run.return_value = source
    mocker.patch("superset.extensions.db.session.refresh")
    mocker.patch(
        "superset.mcp_service.chart.schemas.serialize_chart_object", return_value=None
    )
    cache = mocker.patch(
        "superset.mcp_service.commands.create_form_data.MCPCreateFormDataCommand"
    )
    cache.return_value.run.return_value = "semantic-key"
    env["generate_create"] = create
    return env


def _semantic_metric_request(
    tool: str, mode: str, name: str
) -> GenerateChartRequest | DuplicateChartRequest | UpdateChartRequest:
    """Build equivalent saved-metric inputs through each public request schema."""
    config = {
        "chart_type": "xy",
        "x": {"name": "order_date"},
        "y": [{"name": name, "saved_metric": True}],
    }
    edits: dict[str, Any] = (
        {"config": config}
        if mode == "config"
        else {
            "replace_metrics": [
                {"old": "revenue", "new": {"name": name, "saved_metric": True}}
            ]
        }
    )
    if tool == "generate":
        return GenerateChartRequest.model_validate(
            {
                "view_id": 22,
                "config": config,
                "save_chart": True,
                "generate_preview": False,
            }
        )
    elif tool == "duplicate":
        return DuplicateChartRequest.model_validate(
            dict(identifier=42, save_chart=True, generate_preview=False, **edits)
        )
    else:
        return UpdateChartRequest.model_validate(
            dict(identifier=42, generate_preview=False, **edits)
        )


@pytest.mark.parametrize(
    ("tool", "mode"),
    [
        ("generate", "config"),
        ("update", "config"),
        ("duplicate", "config"),
        ("update", "replace"),
        ("duplicate", "replace"),
    ],
)
@pytest.mark.parametrize(
    ("name", "canonical"),
    [
        ("Gross Margin", "gross_margin"),
        (" gRoSs MaRgIn ", "gross_margin"),
        (" revenue ", "revenue"),
    ],
)
async def test_semantic_metric_tools_persist_canonical_names(
    semantic_metric_tool_env: dict[str, Any],
    tool: str,
    mode: str,
    name: str,
    canonical: str,
) -> None:
    """Public semantic tool paths persist canonical identity, not display aliases."""
    env = semantic_metric_tool_env
    request = _semantic_metric_request(tool, mode, name)
    response = await getattr(env["modules"][tool], f"{tool}_chart")(
        request, AsyncMock()
    )
    assert response.success, response.error
    command = env[
        {"generate": "generate_create", "duplicate": "create", "update": "update"}[tool]
    ]
    payload = command.call_args.args[1 if tool == "update" else 0]
    form_data = json.loads(payload["params"])
    assert form_data["metrics"] == [canonical]
    assert form_data["datasource"] == "22__semantic_view"


@pytest.mark.parametrize(
    ("tool", "mode"),
    [
        ("generate", "config"),
        ("update", "config"),
        ("duplicate", "config"),
        ("update", "replace"),
        ("duplicate", "replace"),
    ],
)
async def test_semantic_metric_tools_reject_ambiguous_display_names(
    semantic_metric_tool_env: dict[str, Any], tool: str, mode: str
) -> None:
    """Ambiguous aliases list candidates before any semantic chart is persisted."""
    env = semantic_metric_tool_env
    env["source"].datasource.metrics.append(
        SqlMetric(
            metric_name="net_margin", verbose_name="Gross Margin", expression="net"
        )
    )
    request = _semantic_metric_request(tool, mode, "Gross Margin")
    response = await getattr(env["modules"][tool], f"{tool}_chart")(
        request, AsyncMock()
    )
    assert not response.success
    assert response.error is not None
    assert response.error.error_code == "AMBIGUOUS_DATASET_REFERENCE"
    assert "gross_margin" in response.error.details
    assert "net_margin" in response.error.details
    for key in ("generate_create", "create", "update"):
        env[key].assert_not_called()


@pytest.mark.parametrize("alias", ["Gross Margin", "GROSS_MARGIN"])
@pytest.mark.parametrize("tool", ["generate", "duplicate", "update"])
async def test_dataset_metric_alias_duplicates_fail_before_save(
    metric_tool_env: dict[str, Any], tool: str, alias: str, mocker: MockerFixture
) -> None:
    """Canonicalizing two aliases of one metric must not save a broken chart."""
    env = metric_tool_env
    env["source"].viz_type = "echarts_timeseries_line"
    env["source"].params = json.dumps(
        {
            "viz_type": "echarts_timeseries_line",
            "x_axis": "order_date",
            "metrics": ["Revenue"],
        }
    )
    request = _semantic_metric_request(tool, "config", alias)
    if tool == "generate":
        request = request.model_copy(update={"view_id": None, "dataset_id": 22})
        env["modules"]["generate"] = importlib.import_module(
            "superset.mcp_service.chart.tool.generate_chart"
        )
    generate_create = mocker.patch("superset.commands.chart.create.CreateChartCommand")
    assert isinstance(request.config, XYChartConfig)
    request.config.y.append(ColumnRef(name="gross_margin", saved_metric=True))
    response = await getattr(env["modules"][tool], f"{tool}_chart")(
        request, AsyncMock()
    )
    assert not response.success
    assert response.error is not None
    assert response.error.error_code == "VALIDATION_ERROR"
    assert "Duplicate column/metric labels:" in response.error.details
    generate_create.assert_not_called()
    for key in ("cache", "preview", "create", "update"):
        env[key].assert_not_called()


@pytest.mark.parametrize("alias", ["Gross Margin", "GROSS_MARGIN"])
@pytest.mark.parametrize("tool", ["generate", "duplicate", "update"])
async def test_semantic_metric_alias_duplicates_fail_before_save(
    semantic_metric_tool_env: dict[str, Any], tool: str, alias: str
) -> None:
    """Semantic tool normalization errors retain an actionable duplicate diagnosis."""
    env = semantic_metric_tool_env
    request = _semantic_metric_request(tool, "config", alias)
    assert isinstance(request.config, XYChartConfig)
    request.config.y.append(ColumnRef(name="gross_margin", saved_metric=True))
    response = await getattr(env["modules"][tool], f"{tool}_chart")(
        request, AsyncMock()
    )
    assert not response.success
    assert response.error is not None
    assert response.error.error_code == "VALIDATION_ERROR"
    assert "Duplicate column/metric labels:" in response.error.details
    for key in ("generate_create", "cache", "preview", "create", "update"):
        env[key].assert_not_called()


@pytest.mark.parametrize("key", ["series_limit_metric_b", "timeseries_limit_metric_b"])
async def test_dataset_mixed_limit_metric_display_name(
    metric_tool_env: dict[str, Any], key: str
) -> None:
    """Dataset copies canonicalize Query B limit metrics as well as its measures."""
    env = metric_tool_env
    env["source"].viz_type = "mixed_timeseries"
    env["source"].params = json.dumps(
        {
            "viz_type": "mixed_timeseries",
            "x_axis": "order_date",
            "metrics": ["Revenue"],
            "metrics_b": ["gross_margin"],
        }
    )
    request = DuplicateChartRequest.model_validate(
        {
            "identifier": 42,
            "save_chart": True,
            "generate_preview": False,
            "config": {
                "chart_type": "mixed_timeseries",
                "x": {"name": "order_date"},
                "y": [{"name": "Revenue", "saved_metric": True}],
                "y_secondary": [{"name": "Gross Margin", "saved_metric": True}],
                key: {"name": "Gross Margin", "saved_metric": True},
            },
        }
    )
    response = await env["modules"]["duplicate"].duplicate_chart(request, AsyncMock())
    assert response.success, response.error
    form_data = json.loads(env["create"].call_args.args[0]["params"])
    assert form_data[key] == "gross_margin"
