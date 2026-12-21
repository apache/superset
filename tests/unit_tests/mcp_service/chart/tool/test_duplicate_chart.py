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

"""Standalone copying uses native state and the existing creation paths."""

import importlib
from copy import deepcopy
from types import ModuleType
from typing import Any, TYPE_CHECKING
from unittest.mock import AsyncMock, Mock, PropertyMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from pytest_mock import MockerFixture

from superset.mcp_service.chart.chart_utils import DatasetValidationResult
from superset.mcp_service.chart.compile import CompileResult
from superset.mcp_service.chart.schemas import (
    DuplicateChartRequest,
    GenerateChartResponse,
)
from superset.mcp_service.common.error_schemas import DatasetContext
from superset.utils import json
from tests.unit_tests.mcp_service.chart.test_mixed_copy_merge import (
    mixed_yoy_percentage_config,
    mixed_yoy_percentage_form_data,
)
from tests.unit_tests.mcp_service.conftest import regular_user

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext

module = importlib.import_module("superset.mcp_service.chart.tool.duplicate_chart")


@pytest.fixture
def copy_env(mocker: MockerFixture) -> dict[str, Any]:
    """Mock IO/reference validation, not the native merge/context builders."""
    mocker.patch(
        "superset.mcp_service.auth.get_user_from_request",
        return_value=regular_user(id=1, username="admin"),
    )
    mocker.patch("superset.utils.log.DBEventLogger.log")
    data = mixed_yoy_percentage_form_data()
    data.update(
        slice_id=42, dashboards=[99], dashboardId=99, unknown_control={"keep": None}
    )
    source = Mock(
        id=42,
        uuid=uuid4(),
        datasource_id=22,
        datasource_type="table",
        viz_type="mixed_timeseries",
        slice_name="YoY mixed chart",
        params=json.dumps(data),
        description="Source description",
        cache_timeout=0,
    )
    lookup = mocker.patch.object(
        module, "find_chart_by_identifier", return_value=source
    )
    access = mocker.patch.object(
        module,
        "check_chart_data_access",
        return_value=DatasetValidationResult(True, 22, "Public data", []),
    )
    compile_check = mocker.patch.object(
        module, "_compile_chart", return_value=CompileResult(success=True)
    )
    validation = mocker.patch.object(
        module, "_validate_update_against_target", return_value=None
    )
    mocker.patch(
        "superset.mcp_service.chart.validation.dataset_validator.DatasetValidator.normalize_column_names",
        side_effect=lambda config, _, dataset_context=None: config,
    )
    mocker.patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    )
    mocker.patch(
        "superset.mcp_service.chart.validation.dataset_validator.DatasetValidator.normalize_metric_references",
        side_effect=lambda refs, _, dataset_context=None: (refs, None),
    )
    context = DatasetContext(
        id=22,
        table_name="events",
        schema=None,
        database_name="test",
        available_columns=[],
        available_metrics=[],
    )
    mocker.patch(
        "superset.mcp_service.chart.tool.update_chart.validate_semantic_view_config",
        return_value=(True, None, context),
    )
    mocker.patch(
        "superset.mcp_service.chart.tool.update_chart.build_context_from_explorable",
        return_value=context,
    )
    cache = mocker.patch.object(module, "MCPCreateFormDataCommand")
    cache.return_value.run.return_value = "new-cache-key"
    create = mocker.patch.object(module, "CreateChartCommand")
    create.return_value.run.return_value = Mock(id=123, uuid=uuid4())
    mocker.patch.object(
        module, "get_superset_base_url", return_value="http://localhost:8088"
    )
    return {
        "source": source,
        "data": data,
        "lookup": lookup,
        "access": access,
        "compile": compile_check,
        "validation": validation,
        "cache": cache,
        "create": create,
    }


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("override", [False, True])
async def test_copy_complete_native_state(
    copy_env: dict[str, Any], save: bool, override: bool
) -> None:
    """Only requested metrics, copy naming and identity differ from saved params."""
    env = copy_env
    before = env["source"].params
    config = mixed_yoy_percentage_config() if override else None
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42, config=config, save_chart=save, generate_preview=not save
        ),
        AsyncMock(),
    )
    assert response.success, response.error
    assert response.chart is not None
    assert response.chart.is_unsaved_state is not save
    assert response.chart.id == (123 if save else None)
    assert (response.chart.uuid is None) is (not save)
    expected = deepcopy(env["data"])
    for key in ("slice_id", "dashboardId", "dashboards"):
        expected.pop(key, None)
    expected["slice_name"] = "Copy of YoY mixed chart"
    if override:
        expected["metrics"] = ["new_primary", *expected["metrics"][1:]]
        expected["metrics_b"] = ["new_secondary"]
    if save:
        payload = env["create"].call_args.args[0]
        assert json.loads(payload["params"]) == expected
        assert payload["description"] == "Source description"
        assert payload["cache_timeout"] == 0
        assert set(payload) == {
            "slice_name",
            "viz_type",
            "datasource_id",
            "datasource_type",
            "params",
            "query_context",
            "description",
            "cache_timeout",
        }
        context = json.loads(payload["query_context"])
        assert len(context["queries"]) == 2
        assert context["queries"][0]["metrics"] == expected["metrics"]
        assert context["queries"][1]["metrics"] == expected["metrics_b"]
        assert "slice_id" not in context["form_data"]
        assert env["create"].call_args.kwargs == {"bind_query_context": True}
        env["create"].return_value.run.assert_called_once()
        assert "/123/data/" in response.api_endpoints["data"]
        expected["slice_id"] = 123
    else:
        env["create"].assert_not_called()
        assert not response.api_endpoints
        assert response.explore_url.endswith("?form_data_key=new-cache-key")
    assert response.form_data == expected
    cached = env["cache"].call_args.args[0]
    assert json.loads(cached.form_data) == expected
    assert cached.chart_id == (123 if save else 0)
    assert env["source"].params == before


@pytest.mark.parametrize(
    "field",
    [
        "dataset_id",
        "datasource_id",
        "view_id",
        "dashboard_id",
        "owners",
        "unknown",
        "datasource_type",
    ],
)
@pytest.mark.parametrize("save", [False, True])
def test_copy_rejects_unknown_top_level_fields(field: str, save: bool) -> None:
    """Normalization must not turn an apparent rebind into a silent copy."""
    with pytest.raises(ValidationError, match="Unknown field"):
        DuplicateChartRequest.model_validate(
            {"identifier": 42, "save_chart": save, field: 7}
        )


@pytest.mark.parametrize("identifier_key", ["identifier", "id", "chart_id"])
@pytest.mark.parametrize("name_key", ["chart_name", "name", "title", "slice_name"])
def test_copy_aliases(identifier_key: str, name_key: str) -> None:
    """Shared identifier/name aliases remain accepted by the unknown-field guard."""
    request = DuplicateChartRequest.model_validate(
        {identifier_key: 42, name_key: "Copy"}
    )
    assert request.identifier == 42
    assert request.chart_name == "Copy"


def test_copy_requires_output_or_save() -> None:
    """Output control is not the update tool's save switch."""
    with pytest.raises(ValidationError, match="At least one"):
        DuplicateChartRequest(identifier=42, generate_preview=False)


@pytest.mark.parametrize("source_type", ["query", "saved_query", "unknown"])
@pytest.mark.parametrize("save", [False, True])
async def test_copy_rejects_non_creation_family(
    copy_env: dict[str, Any], source_type: str, save: bool
) -> None:
    """Even exact copies use the creation family gate before datasource access."""
    copy_env["source"].datasource_type = source_type
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, save_chart=save), AsyncMock()
    )
    assert not response.success
    assert "Unsupported chart datasource type" in response.error.message
    copy_env["access"].assert_not_called()
    copy_env["cache"].assert_not_called()
    copy_env["create"].assert_not_called()


@pytest.mark.parametrize("params", [None, "{", "[]", "null", "{}"])
async def test_copy_rejects_corrupt_params(
    copy_env: dict[str, Any], params: str | None
) -> None:
    """Corrupt native state must not become a successful empty copy."""
    copy_env["source"].params = params
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    assert not response.success
    assert response.error.error_type == "ValidationError"
    copy_env["cache"].assert_not_called()
    copy_env["create"].assert_not_called()


@pytest.mark.parametrize("override", [False, True])
@pytest.mark.parametrize("save", [False, True])
async def test_copy_disabled_plugin_uses_creation_gate(
    copy_env: dict[str, Any], mocker: MockerFixture, override: bool, save: bool
) -> None:
    """The update exception for disabled in-place edits cannot create copies."""
    mocker.patch.object(module, "get_registry").return_value.get.return_value = None
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            config=mixed_yoy_percentage_config() if override else None,
            save_chart=save,
        ),
        AsyncMock(),
    )
    assert not response.success
    assert response.error.error_type == "chart_generation_error"
    assert response.error.error_code == "CHART_GENERATION_FAILED"
    copy_env["cache"].assert_not_called()
    copy_env["create"].assert_not_called()


@pytest.mark.parametrize("save", [False, True])
async def test_copy_access_denied(copy_env: dict[str, Any], save: bool) -> None:
    """Datasource authorization precedes revealing native params in either mode."""
    copy_env["access"].return_value = DatasetValidationResult(
        False, 22, None, [], "Not accessible"
    )
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, save_chart=save), AsyncMock()
    )
    assert not response.success
    assert response.error.error_type == "DatasetNotAccessible"
    copy_env["cache"].assert_not_called()
    copy_env["create"].assert_not_called()


async def test_copy_missing_source(copy_env: dict[str, Any]) -> None:
    """Filtered lookup absence retains the existing NotFound envelope."""
    copy_env["lookup"].return_value = None
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=str(uuid4())), AsyncMock()
    )
    assert response.error.error_type == "NotFound"
    copy_env["access"].assert_not_called()


@pytest.mark.parametrize("save", [False, True])
async def test_copy_cache_failure(copy_env: dict[str, Any], save: bool) -> None:
    """No bare-source fallback; post-save optional failures retain saved identity."""
    copy_env["cache"].return_value.run.side_effect = ValueError("cache unavailable")
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42, save_chart=save, generate_preview=not save
        ),
        AsyncMock(),
    )
    assert response.success is save
    if save:
        assert response.chart.id == 123
        assert response.warnings
    else:
        assert response.chart is None
        assert response.explore_url is None


async def test_copy_non_derivable_context(copy_env: dict[str, Any]) -> None:
    """Keep controls rather than bypass the guarded native context builder."""
    data = copy_env["data"]
    data["extra_form_data_b"] = {"time_range": "Last year"}
    copy_env["source"].params = json.dumps(data)
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, save_chart=True, generate_preview=False),
        AsyncMock(),
    )
    assert response.success
    assert copy_env["create"].call_args.args[0]["query_context"] is None
    assert "data" not in response.api_endpoints
    assert response.warnings
    assert response.form_data["extra_form_data_b"] == data["extra_form_data_b"]


@pytest.mark.parametrize("override", [False, True])
async def test_copy_semantic_context_version(
    copy_env: dict[str, Any], mocker: MockerFixture, override: bool
) -> None:
    """Transport the selection version to every query without table ID lookup."""
    env = copy_env
    env["source"].datasource_type = "semantic_view"
    env["data"].update(datasource="22__semantic_view", semantic_selection_version="v1")
    env["source"].params = json.dumps(env["data"])
    target: Mock = Mock(id=22)
    target.explorable.implementation.selection_identity_version = "v1"
    target.explorable.columns = []
    mocker.patch.object(module, "resolve_semantic_view", return_value=target)
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            config=mixed_yoy_percentage_config() if override else None,
            save_chart=True,
            generate_preview=False,
        ),
        AsyncMock(),
    )
    assert response.success, response.error
    context = json.loads(env["create"].call_args.args[0]["query_context"])
    assert context["datasource"] == {"id": 22, "type": "semantic_view"}
    assert all(
        query["extras"]["semantic_selection_version"] == "v1"
        for query in context["queries"]
    )
    env["access"].assert_not_called()


@pytest.mark.parametrize(
    "version,sources",
    [(None, []), ("v1", [{"datasource": "99__semantic_view", "version": "v1"}])],
)
async def test_copy_unreliable_semantic_transport(
    copy_env: dict[str, Any],
    mocker: MockerFixture,
    version: str | None,
    sources: list[dict[str, str]],
) -> None:
    """Never certify missing or external selections with the target's version."""
    env = copy_env
    env["source"].datasource_type = "semantic_view"
    env["data"].update(
        datasource="22__semantic_view",
        semantic_selection_version=version,
        semantic_selection_sources=sources,
    )
    env["source"].params = json.dumps(env["data"])
    target: Mock = Mock(id=22)
    target.explorable.implementation.selection_identity_version = "v1"
    mocker.patch.object(module, "resolve_semantic_view", return_value=target)
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, save_chart=True, generate_preview=False),
        AsyncMock(),
    )
    assert response.success
    assert env["create"].call_args.args[0]["query_context"] is None
    assert "data" not in response.api_endpoints
    assert response.warnings


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("clear", [False, True])
async def test_copy_alias_replacement_matches_update(
    copy_env: dict[str, Any], save: bool, clear: bool
) -> None:
    """Omitted aliases survive; explicit family changes never resurrect old roles."""
    config = mixed_yoy_percentage_config(
        group_by=[] if clear else [{"name": "country"}],
        filters_secondary=[]
        if clear
        else [{"column": "sales", "op": ">", "value": 10}],
    )
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42, config=config, save_chart=save, generate_preview=not save
        ),
        AsyncMock(),
    )
    assert response.success, response.error
    assert (
        not {"columns", "series_columns", "where_b", "having_b"}
        & response.form_data.keys()
    )
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(response.form_data, "mixed_timeseries", 22)
    assert context is not None
    assert "region" not in context["queries"][0]["columns"]
    assert not context["queries"][1]["extras"].get("where")
    assert not context["queries"][1]["extras"].get("having")


@pytest.mark.parametrize("save", [False, True])
async def test_copy_compile_rejection_has_no_side_effects(
    copy_env: dict[str, Any], save: bool
) -> None:
    """Rejected retained query roles cannot be silently dropped or persisted."""
    copy_env["compile"].return_value = CompileResult(
        success=False, error="Invalid ranking metric"
    )
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, save_chart=save), AsyncMock()
    )
    assert not response.success
    copy_env["cache"].assert_not_called()
    copy_env["create"].assert_not_called()


@pytest.mark.parametrize("format_", ["ascii", "table", "vega_lite"])
async def test_copy_mixed_non_url_preview_uses_existing_renderer(
    copy_env: dict[str, Any], mocker: MockerFixture, format_: str
) -> None:
    """Non-URL Mixed output is allowed and preserves renderer errors."""
    from superset.mcp_service.chart.schemas import ChartError

    renderer = mocker.patch.object(
        module,
        "generate_preview_from_form_data",
        return_value=ChartError(
            error="Cannot render this data", error_type="PreviewError"
        ),
    )
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, preview_formats=[format_]), AsyncMock()
    )
    assert response.success
    assert format_ in response.preview_errors
    assert renderer.call_args.kwargs["form_data"] == response.form_data
    copy_env["create"].assert_not_called()


async def test_copy_post_save_renderer_failure_keeps_identity(
    copy_env: dict[str, Any], mocker: MockerFixture
) -> None:
    """A successful creation must not be reported as failed due to its preview."""
    mocker.patch(
        "superset.mcp_service.chart.tool.get_chart_preview._get_chart_preview_internal",
        side_effect=ValueError("render failed"),
    )
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, save_chart=True), AsyncMock()
    )
    assert response.success
    assert response.chart.id == 123
    assert "url" in response.preview_errors
    copy_env["create"].return_value.run.assert_called_once()


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("change_target", [False, True])
async def test_copy_semantic_reselection_proof_precedes_identity_rewrite(
    copy_env: dict[str, Any], mocker: MockerFixture, save: bool, change_target: bool
) -> None:
    """Recheck the exact certified source-bound candidate before naming the copy."""
    from superset.mcp_service.chart.schemas import TableChartConfig

    env = copy_env
    env["source"].datasource_type = "semantic_view"
    env["source"].viz_type = "table"
    env["source"].params = json.dumps(
        {
            "viz_type": "table",
            "datasource": "22__semantic_view",
            "slice_id": 42,
            "slice_name": "YoY mixed chart",
            "all_columns": ["old_member"],
            "query_mode": "raw",
            "semantic_selection_version": "old",
        }
    )
    target = Mock(id=22, form_data_datasource="22__semantic_view")
    target.explorable.implementation.selection_identity_version = "v1"
    target.explorable.columns = []
    mocker.patch.object(module, "resolve_semantic_view", return_value=target)
    refreshed = deepcopy(target)
    if change_target:
        refreshed.explorable.implementation.selection_identity_version = "v2"
    mocker.patch(
        "superset.mcp_service.chart.tool.update_chart.resolve_semantic_view",
        return_value=refreshed,
    )
    check = mocker.spy(module, "_check_reselection_target")
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            config=TableChartConfig(columns=[{"name": "member"}], filters=[]),
            save_chart=save,
            generate_preview=not save,
            chart_name="New title",
        ),
        AsyncMock(),
    )
    assert response.success is (not change_target), response.error
    check.assert_called_once()
    certified, candidate = check.call_args.args[1:]
    assert certified == candidate
    assert candidate["slice_id"] == 42
    assert candidate["slice_name"] == "YoY mixed chart"
    if change_target:
        assert response.error.message == "Semantic target changed"
        env["cache"].assert_not_called()
        env["create"].assert_not_called()
    else:
        assert response.form_data["slice_name"] == "New title"
        assert response.form_data["semantic_selection_version"] == "v1"
        assert response.form_data.get("slice_id") != 42


async def test_copy_semantic_incomplete_reselection_refused(
    copy_env: dict[str, Any], mocker: MockerFixture
) -> None:
    """An override may not certify legacy selections implicitly retained by merge."""
    env = copy_env
    env["source"].datasource_type = "semantic_view"
    target: Mock = Mock(id=22)
    target.explorable.implementation.selection_identity_version = "v1"
    target.explorable.columns = []
    mocker.patch.object(module, "resolve_semantic_view", return_value=target)
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, config=mixed_yoy_percentage_config()),
        AsyncMock(),
    )
    assert not response.success
    assert response.error.message == "Complete semantic reselection is required"
    env["cache"].assert_not_called()
    env["create"].assert_not_called()


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("disabled", ["mixed_timeseries", "table"])
async def test_copy_cross_viz_enabled_target_rule(
    copy_env: dict[str, Any], app: Any, mocker: MockerFixture, save: bool, disabled: str
) -> None:
    """A disabled source can convert to an enabled type, never the converse."""
    from superset.mcp_service.chart import registry
    from superset.mcp_service.chart.schemas import TableChartConfig, UpdateChartRequest
    from superset.mcp_service.chart.tool.update_chart import _build_preview_form_data

    mocker.patch.object(registry, "_filter_config", registry._filter_config)
    registry.configure(disabled={disabled})
    config = TableChartConfig(columns=[{"name": "sales"}])
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42, config=config, save_chart=save, generate_preview=not save
        ),
        AsyncMock(),
    )
    assert response.success is (disabled == "mixed_timeseries")
    if response.success:
        expected = _build_preview_form_data(
            UpdateChartRequest(identifier=42, config=config), copy_env["source"], config
        )
        assert isinstance(expected, dict)
        for key in ("slice_id", "dashboardId", "dashboards"):
            expected.pop(key, None)
        expected["slice_name"] = "Copy of YoY mixed chart"
        if save:
            expected["slice_id"] = 123
        assert response.form_data == expected
        assert "metrics_b" not in response.form_data
    else:
        copy_env["cache"].assert_not_called()
        copy_env["create"].assert_not_called()


@pytest.mark.parametrize("save", [False, True])
async def test_copy_canonicalizes_source_envelope(
    copy_env: dict[str, Any], save: bool
) -> None:
    """Stored envelope fields do not select a different datasource or chart."""
    data = copy_env["data"]
    data.update(
        datasource="999__semantic_view",
        datasource_id=999,
        datasource_type="semantic_view",
        slice_id=888,
        viz_type="table",
    )
    copy_env["source"].params = json.dumps(data)
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42, save_chart=save, generate_preview=not save
        ),
        AsyncMock(),
    )
    assert response.success
    assert response.form_data["datasource"] == "22__table"
    assert response.form_data["viz_type"] == "mixed_timeseries"
    assert response.form_data.get("slice_id") != 888
    assert "datasource_id" not in response.form_data
    assert "datasource_type" not in response.form_data


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("suffix", ["", "_b"])
@pytest.mark.parametrize("clear", [False, True])
async def test_copy_filter_edit_preserves_native_time_window(
    copy_env: dict[str, Any], save: bool, suffix: str, clear: bool
) -> None:
    """Copy overrides preserve Explore's temporal comparator in both queries."""
    field = "filters_secondary" if suffix else "filters"
    config = mixed_yoy_percentage_config(
        **{field: [] if clear else [{"column": "region", "op": "=", "value": "East"}]}
    )
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, config=config, save_chart=save),
        AsyncMock(),
    )
    assert response.success, response.error
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(response.form_data, "mixed_timeseries", 22)
    assert context is not None
    for query in context["queries"]:
        assert any(
            f["op"] == "TEMPORAL_RANGE"
            and f["val"] == copy_env["data"]["adhoc_filters"][0]["comparator"]
            for f in query["filters"]
        )


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize(
    "field", ["orderby_b", "series_limit_metric_b", "timeseries_limit_metric_b"]
)
@pytest.mark.parametrize("clear", [False, True])
async def test_copy_query_b_replacement_blocks_primary_aliases(
    copy_env: dict[str, Any], save: bool, field: str, clear: bool
) -> None:
    """Copied Query B ordering/ranking never revives Query A's competing alias."""
    data = copy_env["data"]
    data.update(
        groupby_b=["region"],
        series_limit_b=1,
        series_limit_metric_b="old_secondary_rank",
        timeseries_limit_metric_b="old_secondary_rank",
        order_by_cols_b=['["sales", false]'],
    )
    copy_env["source"].params = json.dumps(data)
    value: object
    if field == "orderby_b":
        value = [] if clear else [["new_secondary", True]]
    else:
        value = None if clear else {"name": "new_secondary_rank", "saved_metric": True}
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            config=mixed_yoy_percentage_config(**{field: value}),
            save_chart=save,
        ),
        AsyncMock(),
    )
    assert response.success, response.error
    from superset.commands.chart.query_context_builder import build_query_context_config

    context = build_query_context_config(response.form_data, "mixed_timeseries", 22)
    assert context is not None
    primary, secondary = context["queries"]
    assert primary["series_limit_metric"] == "ranking"
    if field == "orderby_b":
        # The native builder defaults an empty ordering to B's own rank metric.
        assert secondary["orderby"] == (
            [["old_secondary_rank", False]] if clear else [["new_secondary", True]]
        )
    else:
        assert secondary.get("series_limit_metric") == (
            None if clear else "new_secondary_rank"
        )


@pytest.mark.parametrize("boundary", ["cache", "url", "finalize", "uuid"])
async def test_copy_post_commit_failure_never_loses_identity(
    copy_env: dict[str, Any], mocker: MockerFixture, boundary: str
) -> None:
    """Backend and response failures after commit must not invite a second write."""
    from unittest.mock import PropertyMock

    from redis.exceptions import ConnectionError as RedisConnectionError

    if boundary == "cache":
        copy_env["cache"].return_value.run.side_effect = RedisConnectionError(
            "private backend"
        )
    elif boundary == "uuid":
        created = copy_env["create"].return_value.run.return_value
        mocker.patch.object(
            type(created),
            "uuid",
            new_callable=PropertyMock,
            create=True,
            side_effect=RuntimeError("private backend"),
        )
    else:
        mocker.patch.object(
            module,
            "get_superset_base_url"
            if boundary == "url"
            else "finalize_generate_chart_response",
            side_effect=RuntimeError("private backend"),
        )
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, save_chart=True, generate_preview=False),
        AsyncMock(),
    )
    assert response.success
    assert response.chart.id == 123
    assert not response.chart.is_unsaved_state
    assert response.explore_url.endswith("?slice_id=123")
    assert response.warnings
    assert "private backend" not in response.model_dump_json()
    copy_env["create"].return_value.run.assert_called_once()


async def test_copy_override_compiles_once(copy_env: dict[str, Any]) -> None:
    """Static update validation precedes a single final creation compilation."""
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, config=mixed_yoy_percentage_config()),
        AsyncMock(),
    )
    assert response.success
    assert copy_env["validation"].call_args.kwargs == {"run_compile_check": False}
    copy_env["compile"].assert_called_once()


async def test_copy_unmodeled_type_error_is_creation_guidance(
    copy_env: dict[str, Any],
) -> None:
    """No-config refusal names the unsupported type, not Python's NoneType."""
    copy_env["source"].viz_type = "word_cloud"
    response = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    assert not response.success
    assert "word_cloud" in response.error.message
    assert "chart creation" in response.error.message
    assert "NoneType" not in response.error.message
    copy_env["create"].assert_not_called()
    copy_env["cache"].assert_not_called()


@pytest.mark.parametrize("operation", ["update", "duplicate"])
@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize(
    "case",
    [
        "range_b",
        "clear_b",
        "neutral_b",
        "column_a",
        "column_b",
        "column_and_range_b",
        "filters_a",
        "filters_b",
        "native_range_b",
        "native_empty_b",
        "native_null_b",
        "native_predicate_b",
    ],
)
async def test_mixed_temporal_intent_reaches_queries(
    copy_env: dict[str, Any],
    mocker: MockerFixture,
    operation: str,
    save: bool,
    case: str,
) -> None:
    """Real mapping distinguishes explicit time edits from neutral inferred bindings."""
    from superset.commands.chart.query_context_builder import build_query_context_config
    from superset.mcp_service.chart.schemas import UpdateChartRequest

    data = copy_env["data"]
    original_range = data["adhoc_filters"][0]["comparator"]
    expected = [("order_date", original_range), ("order_date", original_range)]
    overrides: dict[str, Any] = {}
    if case in {"range_b", "clear_b", "neutral_b", "column_and_range_b"}:
        value = {"clear_b": None, "neutral_b": "No filter"}.get(case, "Last year")
        overrides["time_range_b"] = value
        expected[1] = ("order_date", value or "No filter")
    if case in {"column_a", "column_b", "column_and_range_b"}:
        index = 0 if case == "column_a" else 1
        overrides["temporal_column" if index == 0 else "granularity_sqla_b"] = (
            "ship_date"
        )
        expected[index] = ("ship_date", expected[index][1])
    if case in {"filters_a", "filters_b"}:
        # A categorical axis causes the mapper to infer a neutral main-date
        # binding. It is not an instruction to clear either saved time window.
        data.update(x_axis="region", granularity_sqla=None, time_grain_sqla=None)
        overrides.update(x={"name": "region"})
        overrides["filters" if case == "filters_a" else "filters_secondary"] = []
    if case == "native_range_b":
        overrides["adhoc_filters_b"] = [
            {**data["adhoc_filters_b"][0], "comparator": "No filter"}
        ]
        expected[1] = ("order_date", "No filter")
    if case in {"native_empty_b", "native_null_b", "native_predicate_b"}:
        overrides["adhoc_filters_b"] = None if case == "native_null_b" else []
        if case == "native_predicate_b":
            overrides["adhoc_filters_b"] = [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "region",
                    "operator": "IN",
                    "comparator": ["west"],
                }
            ]
        expected[1] = ("order_date", None)
    copy_env["source"].params = json.dumps(data)
    before = copy_env["source"].params
    mocker.patch(
        "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
        return_value=Mock(main_dttm_col="order_date"),
    )
    mocker.patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        side_effect=lambda column, *args, **kwargs: (
            column in {"order_date", "ship_date"}
        ),
    )
    config = mixed_yoy_percentage_config(**overrides)
    if operation == "duplicate":
        result = await module.duplicate_chart(
            DuplicateChartRequest(
                identifier=42, config=config, save_chart=save, generate_preview=not save
            ),
            AsyncMock(),
        )
        assert result.success, result.error
        actual = (
            json.loads(copy_env["create"].call_args.args[0]["params"])
            if save
            else json.loads(copy_env["cache"].call_args.args[0].form_data)
        )
    else:
        update = importlib.import_module("superset.mcp_service.chart.tool.update_chart")
        mocker.patch.object(
            update, "find_chart_by_identifier", return_value=copy_env["source"]
        )
        mocker.patch(
            "superset.mcp_service.auth.check_chart_data_access",
            return_value=copy_env["access"].return_value,
        )
        mocker.patch.object(
            update, "_validate_update_against_target", return_value=None
        )
        cache = mocker.patch.object(
            update,
            "_create_preview_url",
            return_value=("http://localhost/explore/?form_data_key=key", "key", []),
        )
        write = mocker.patch("superset.commands.chart.update.UpdateChartCommand")
        write.return_value.run.return_value = copy_env["source"]
        result = await update.update_chart(
            UpdateChartRequest(
                identifier=42,
                config=config,
                generate_preview=not save,
                preview_formats=[],
            ),
            AsyncMock(),
        )
        assert result.success, result.error
        actual = (
            json.loads(write.call_args.args[1]["params"])
            if save
            else cache.call_args.args[1]
        )
    assert copy_env["source"].params == before
    context = build_query_context_config(actual, "mixed_timeseries", 22)
    assert context is not None
    for query, (column, comparator) in zip(context["queries"], expected, strict=True):
        temporal = [f for f in query["filters"] if f["op"] == "TEMPORAL_RANGE"]
        assert temporal == (
            [{"col": column, "op": "TEMPORAL_RANGE", "val": comparator}]
            if comparator is not None
            else []
        )
    if case in {"native_empty_b", "native_null_b", "native_predicate_b"}:
        assert context["queries"][1]["filters"] == (
            [{"col": "region", "op": "IN", "val": ["west"]}]
            if case == "native_predicate_b"
            else []
        )


@pytest.mark.parametrize("save", [False, True])
async def test_duplicate_metric_patch_uses_validated_native_candidate(
    copy_env: dict[str, Any], mocker: MockerFixture, save: bool
) -> None:
    """Pure swaps never rebuild unrelated native controls in either product path."""
    validation = mocker.patch.object(
        module, "_validate_metric_patch_against_target", return_value=None
    )
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            replace_metrics=[
                {
                    "old": "old_secondary",
                    "new": {"name": "new_secondary", "saved_metric": True},
                }
            ],
            save_chart=save,
            generate_preview=not save,
        ),
        AsyncMock(),
    )
    assert response.success, response.error
    validation.assert_called_once()
    assert response.form_data["metrics_b"] == ["new_secondary"]
    assert response.form_data["metrics"] == copy_env["data"]["metrics"]
    assert response.form_data["comparison_type_b"] == "percentage"
    assert response.form_data["adhoc_filters"] == copy_env["data"]["adhoc_filters"]
    assert json.loads(copy_env["source"].params) == copy_env["data"]


@pytest.mark.parametrize("save", [False, True])
async def test_duplicate_invalid_metric_patch_has_no_side_effects(
    copy_env: dict[str, Any], save: bool
) -> None:
    """A collision errors before query extraction can deduplicate metric outputs."""
    response = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            replace_metrics=[
                {"old": "old_primary", "new": {"name": "sales", "aggregate": "SUM"}}
            ],
            save_chart=save,
            generate_preview=not save,
        ),
        AsyncMock(),
    )
    assert not response.success
    assert "duplicate metric label" in response.error.message
    copy_env["create"].assert_not_called()
    copy_env["cache"].assert_not_called()


@pytest.fixture
def snapshot_env(copy_env: dict[str, Any], mocker: MockerFixture) -> dict[str, Any]:
    """Use the real Explore cache writer/reader and provenance, not a handoff stub."""
    from cachelib import SimpleCache

    from superset.extensions import cache_manager
    from superset.mcp_service.commands.create_form_data import MCPCreateFormDataCommand

    snapshot_module: ModuleType = importlib.import_module(
        "superset.mcp_service.chart.duplicate_snapshot"
    )
    cache: SimpleCache = SimpleCache()
    mocker.patch.object(
        type(cache_manager),
        "explore_form_data_cache",
        new_callable=PropertyMock,
        return_value=cache,
    )
    mocker.patch.object(module, "MCPCreateFormDataCommand", MCPCreateFormDataCommand)
    read_access: Mock = mocker.patch(
        "superset.commands.explore.form_data.get.check_access"
    )
    mocker.patch("superset.commands.explore.form_data.create.check_access")
    mocker.patch(
        "superset.commands.explore.form_data.create.get_user_id", return_value=1
    )
    mocker.patch.object(
        snapshot_module.DatasetDAO, "find_by_id", return_value=Mock(id=22)
    )
    mocker.patch.object(snapshot_module, "has_dataset_access", return_value=True)
    validate: Mock = mocker.patch.object(
        module, "_validate_metric_patch_against_target", return_value=None
    )
    return {
        **copy_env,
        "actual_cache": cache,
        "read_access": read_access,
        "snapshot_validation": validate,
    }


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("rename", [False, True])
@pytest.mark.parametrize("changed", [False, True])
async def test_snapshot_save_and_replay_exact_bytes(
    snapshot_env: dict[str, Any], save: bool, rename: bool, changed: bool
) -> None:
    """Preview settings and metadata stay frozen; only the model name may differ."""
    env: dict[str, Any] = snapshot_env
    preview: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    assert preview.success, preview.error
    key: str | None = preview.form_data_key
    state: dict[str, Any] = deepcopy(env["actual_cache"].get(key))
    assert state["duplicate_preview"]["basis"]["params"] == env["source"].params
    if changed:
        env["source"].params = json.dumps(
            {"viz_type": "table", "metrics": ["new_live_metric"]}
        )
        env["source"].slice_name = "Changed source"
        env["source"].description = "Changed description"
        env["source"].cache_timeout = 900
    env["compile"].reset_mock()
    response: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=str(env["source"].uuid),
            form_data_key=key,
            save_chart=save,
            generate_preview=False,
            chart_name="Saved name" if rename else None,
        ),
        AsyncMock(),
    )
    assert response.success, response.error
    assert response.chart is not None
    assert preview.chart is not None
    assert response.chart.slice_name == (
        "Saved name" if rename else preview.chart.slice_name
    )
    assert response.chart.description == "Source description"
    assert response.chart.cache_timeout == 0
    assert env["actual_cache"].get(key) == state
    assert (
        any("source chart changed" in warning for warning in response.warnings)
        is changed
    )
    env["read_access"].assert_called_once()
    if save:
        payload: dict[str, Any] = env["create"].call_args.args[0]
        assert payload["params"] == state["form_data"]
        assert payload["slice_name"] == response.chart.slice_name
        assert response.chart.id == 123
        env["snapshot_validation"].assert_called_once()
        assert (
            env["actual_cache"].get(response.form_data_key).get("duplicate_preview")
            is None
        )
    else:
        env["create"].assert_not_called()
        env["compile"].assert_not_called()
        assert response.form_data == json.loads(state["form_data"])
        assert response.form_data_key == key
        assert response.explore_url == preview.explore_url


@pytest.mark.parametrize(
    "bad",
    ["expired", "unmarked", "source", "saved", "datasource", "kind", "envelope"],
)
async def test_invalid_snapshot_never_rebuilds(
    snapshot_env: dict[str, Any], bad: str
) -> None:
    """Invalid handoffs cannot silently save a newly reconstructed candidate."""
    env: dict[str, Any] = snapshot_env
    preview: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    key: str | None = preview.form_data_key
    state: dict[str, Any] = env["actual_cache"].get(key)
    if bad == "expired":
        env["actual_cache"].delete(key)
    else:
        if bad == "unmarked":
            state.pop("duplicate_preview")
        elif bad == "source":
            state["duplicate_preview"]["source_id"] = 900
        elif bad == "saved":
            state["chart_id"] = 123
        elif bad == "datasource":
            state["datasource_id"] = 900
        elif bad == "kind":
            state["duplicate_preview"]["kind"] = "generate-chart"
        elif bad == "envelope":
            state.pop("datasource_type")
        env["actual_cache"].set(key, state)
    env["compile"].reset_mock()
    response: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            form_data_key=key,
            save_chart=True,
            generate_preview=False,
        ),
        AsyncMock(),
    )
    assert not response.success
    assert response.error is not None
    assert "fresh duplicate preview" in response.error.message
    env["create"].assert_not_called()
    env["compile"].assert_not_called()


async def test_cache_owner_and_changed_on_are_not_snapshot_policies(
    snapshot_env: dict[str, Any],
) -> None:
    """Authorized key holders may save repeatedly; changed_on is not a basis change."""
    env: dict[str, Any] = snapshot_env
    preview: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    key: str | None = preview.form_data_key
    state: dict[str, Any] = env["actual_cache"].get(key)
    state["owner"] = 999
    env["actual_cache"].set(key, state)
    env["source"].changed_on = "changed only by an Explore read"
    for _ in range(2):
        response: GenerateChartResponse = await module.duplicate_chart(
            DuplicateChartRequest(
                identifier=42,
                form_data_key=key,
                save_chart=True,
                generate_preview=False,
            ),
            AsyncMock(),
        )
        assert response.success, response.error
        assert not any(
            "source chart changed" in warning for warning in response.warnings
        )
    assert env["create"].call_count == 2


@pytest.mark.parametrize("save", [False, True])
def test_key_disallows_config_and_metric_replay(save: bool) -> None:
    """A key is a snapshot handoff, never another configuration merge."""
    for changes in (
        {"config": mixed_yoy_percentage_config()},
        {
            "replace_metrics": [
                {"old": "old", "new": {"name": "new", "saved_metric": True}}
            ]
        },
    ):
        with pytest.raises(ValidationError, match="fresh duplicate preview"):
            DuplicateChartRequest(
                identifier=42, form_data_key="key", save_chart=save, **changes
            )


@pytest.mark.parametrize("denied", ["cache", "source", "dataset", "plugin"])
async def test_snapshot_rechecks_existing_access_and_creation_contract(
    snapshot_env: dict[str, Any], mocker: MockerFixture, denied: str
) -> None:
    """Key possession cannot bypass resource access or creation enablement."""
    env: dict[str, Any] = snapshot_env
    preview: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    snapshot_module: ModuleType = importlib.import_module(
        "superset.mcp_service.chart.duplicate_snapshot"
    )
    if denied == "cache":
        env["read_access"].side_effect = module.MCPValidationError("Access denied")
    elif denied == "source":
        env["lookup"].return_value = None
    elif denied == "dataset":
        mocker.patch.object(snapshot_module, "has_dataset_access", return_value=False)
    else:
        mocker.patch.object(
            snapshot_module, "get_registry"
        ).return_value.get.return_value = None
    response: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            form_data_key=preview.form_data_key,
            save_chart=True,
            generate_preview=False,
        ),
        AsyncMock(),
    )
    assert not response.success
    assert response.error is not None
    env["create"].assert_not_called()


async def test_snapshot_source_rebind_does_not_rebind_copy(
    snapshot_env: dict[str, Any],
) -> None:
    """The original snapshot target remains authoritative after a source rebind."""
    env: dict[str, Any] = snapshot_env
    preview: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    env["source"].datasource_id = 900
    env["source"].viz_type = "table"
    response: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            form_data_key=preview.form_data_key,
            save_chart=True,
            generate_preview=False,
        ),
        AsyncMock(),
    )
    assert response.success, response.error
    payload: dict[str, Any] = env["create"].call_args.args[0]
    assert payload["datasource_id"] == 22
    assert payload["viz_type"] == "mixed_timeseries"
    assert response.chart is not None
    assert response.chart.datasource_id == 22
    assert any("source chart changed" in warning for warning in response.warnings)


async def test_cache_update_drops_duplicate_handoff(
    snapshot_env: dict[str, Any], mocker: MockerFixture
) -> None:
    """Ordinary Explore edits cannot retain a duplicate's server-authored provenance."""
    from superset.commands.explore.form_data.parameters import CommandParameters
    from superset.commands.explore.form_data.update import UpdateFormDataCommand

    env: dict[str, Any] = snapshot_env
    preview: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    mocker.patch("superset.commands.explore.form_data.update.check_access")
    mocker.patch(
        "superset.commands.explore.form_data.update.get_user_id", return_value=1
    )
    mocker.patch(
        "superset.commands.explore.form_data.update.session", {"_id": "connection"}
    )
    new_key: str | None = UpdateFormDataCommand(
        CommandParameters(
            key=preview.form_data_key,
            datasource_id=22,
            form_data=json.dumps(preview.form_data),
        )
    ).run()
    assert new_key != preview.form_data_key
    assert "duplicate_preview" not in env["actual_cache"].get(new_key)
    response: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42, form_data_key=new_key, save_chart=True),
        AsyncMock(),
    )
    assert not response.success
    assert response.error is not None
    env["create"].assert_not_called()


@pytest.mark.parametrize("save", [False, True])
async def test_metric_patch_cannot_certify_stale_semantic_fields(
    copy_env: dict[str, Any], mocker: MockerFixture, save: bool
) -> None:
    """Replacing one metric does not prove complete reselection of retained fields."""
    env: dict[str, Any] = copy_env
    env["source"].datasource_type = "semantic_view"
    target: Mock = Mock(id=22)
    target.explorable.implementation.selection_identity_version = "v1"
    target.explorable.columns = []
    mocker.patch.object(module, "resolve_semantic_view", return_value=target)
    response: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            replace_metrics=[
                {
                    "query": "B",
                    "old": "old_secondary",
                    "new": {"name": "new_secondary", "saved_metric": True},
                }
            ],
            save_chart=save,
            generate_preview=not save,
        ),
        AsyncMock(),
    )
    assert not response.success
    assert response.error is not None
    assert response.error.message == "Complete semantic reselection is required"
    env["create"].assert_not_called()
    env["cache"].assert_not_called()


@pytest.mark.parametrize("replace_metric", [False, True])
async def test_sunburst_preview_is_normalized_before_snapshot(
    snapshot_env: dict[str, Any],
    mocker: MockerFixture,
    replace_metric: bool,
) -> None:
    """Legacy exact and metric-patched copies save without a snapshot repair loop."""
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.mcp_service.chart.tool.update_chart import (
        _validate_metric_patch_against_target,
    )
    from superset.models.core import Database

    env: dict[str, Any] = snapshot_env
    dataset: SqlaTable = SqlaTable(
        id=22,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[TableColumn(column_name="Region", type="TEXT")],
        metrics=[
            SqlMetric(metric_name=name, expression="SUM(sales)")
            for name in ("Revenue", "Profit")
        ],
    )
    mocker.patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset)
    mocker.patch("superset.mcp_service.auth.has_dataset_access", return_value=True)
    mocker.patch.object(
        module,
        "_validate_metric_patch_against_target",
        _validate_metric_patch_against_target,
    )
    env["source"].datasource = dataset
    env["source"].viz_type = "sunburst_v2"
    env["source"].params = json.dumps(
        {
            "viz_type": "sunburst_v2",
            "datasource": "22__table",
            "columns": ["region"],
            "metric": "revenue",
        }
    )
    source_before: str = env["source"].params
    preview: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            replace_metrics=[
                {"old": "revenue", "new": {"name": "Profit", "saved_metric": True}}
            ]
            if replace_metric
            else None,
        ),
        AsyncMock(),
    )
    assert preview.success, preview.error
    cached: dict[str, Any] = deepcopy(env["actual_cache"].get(preview.form_data_key))
    candidate: dict[str, Any] = json.loads(cached["form_data"])
    assert candidate["columns"] == ["Region"]
    assert candidate["metric"] == ("Profit" if replace_metric else "Revenue")
    saved: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42,
            form_data_key=preview.form_data_key,
            save_chart=True,
            generate_preview=False,
        ),
        AsyncMock(),
    )
    assert saved.success, saved.error
    assert env["create"].call_args.args[0]["params"] == cached["form_data"]
    assert env["actual_cache"].get(preview.form_data_key) == cached
    assert env["source"].params == source_before


async def test_snapshot_save_rejects_semantic_version_drift_without_restamping(
    snapshot_env: dict[str, Any],
    mocker: MockerFixture,
) -> None:
    """The ordinary semantic mapper rejects old reviewed selections at compilation."""
    from unittest.mock import MagicMock

    from superset.mcp_service.chart.compile import _compile_chart
    from superset.mcp_service.chart.datasource_resolver import ChartDatasource
    from superset.mcp_service.chart.tool.update_chart import (
        _validate_metric_patch_against_target,
    )
    from superset.semantic_layers.mapper import validate_query_object
    from superset.utils.core import DatasourceType
    from tests.unit_tests.semantic_layers.selection_identity_test import IdentityView

    env: dict[str, Any] = snapshot_env
    implementation: IdentityView = IdentityView()
    view: MagicMock = MagicMock(
        id=22,
        type="semantic_view",
        implementation=implementation,
        columns=[],
        metrics=[Mock(metric_name="Orders.b", expression="Orders.b", description=None)],
        column_names=[],
        main_dttm_col=None,
        database=None,
    )
    target: ChartDatasource = ChartDatasource(
        view, DatasourceType.SEMANTIC_VIEW, 22, "Orders"
    )
    env["source"].datasource_type = "semantic_view"
    env["source"].viz_type = "big_number_total"
    env["source"].params = json.dumps(
        {
            "viz_type": "big_number_total",
            "datasource": "22__semantic_view",
            "metric": "Orders.b",
            "semantic_selection_version": implementation.selection_identity_version,
        }
    )
    for path in (
        "superset.mcp_service.chart.tool.duplicate_chart",
        "superset.mcp_service.chart.tool.update_chart",
        "superset.mcp_service.chart.duplicate_snapshot",
    ):
        mocker.patch(path + ".resolve_semantic_view", return_value=target)
    mocker.patch.object(
        module,
        "_validate_metric_patch_against_target",
        _validate_metric_patch_against_target,
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(module, "_compile_chart", _compile_chart)
    command: Mock = mocker.patch(
        "superset.commands.chart.data.get_data_command.ChartDataCommand"
    )

    def execute() -> dict[str, Any]:
        """Keep ordinary semantic validation; isolate only provider execution."""
        context: QueryContext = command.call_args.args[0]
        for query in context.queries:
            validate_query_object(query)
        return {"queries": [{"data": [{"Orders.b": 10}]}]}

    command.return_value.run.side_effect = execute
    preview: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(identifier=42), AsyncMock()
    )
    assert preview.success, preview.error
    cached: dict[str, Any] = deepcopy(env["actual_cache"].get(preview.form_data_key))
    implementation.selection_identity_version = "cube-member-id-v2"
    write_cache: Mock = mocker.spy(module.MCPCreateFormDataCommand, "run")
    saved: GenerateChartResponse = await module.duplicate_chart(
        DuplicateChartRequest(
            identifier=42, form_data_key=preview.form_data_key, save_chart=True
        ),
        AsyncMock(),
    )
    assert not saved.success
    assert saved.error is not None
    assert "reselect" in saved.error.details
    env["create"].assert_not_called()
    write_cache.assert_not_called()
    assert env["actual_cache"].get(preview.form_data_key) == cached
    assert (
        json.loads(cached["form_data"])["semantic_selection_version"]
        == "cube-member-id-v1"
    )
