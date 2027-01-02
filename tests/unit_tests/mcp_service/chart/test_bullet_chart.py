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

"""Product-path coverage for typed ECharts Bullet MCP support."""

import asyncio
import math
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
import pytz
from dateutil import tz as dateutil_tz
from dateutil.zoneinfo import get_zonefile_instance
from pydantic import TypeAdapter, ValidationError

from superset.mcp_service.chart.chart_helpers import (
    build_query_dicts_from_form_data,
)
from superset.mcp_service.chart.chart_utils import (
    analyze_chart_capabilities,
    map_bullet_config,
    map_config_to_form_data,
    MCP_DASHBOARD_TIME_FILTER_SUBJECT,
    merge_update_form_data,
    validate_merged_bullet_form_data,
)
from superset.mcp_service.chart.compile import _compile_chart, CompileResult
from superset.mcp_service.chart.plugins.bullet import BulletChartPlugin
from superset.mcp_service.chart.preview_utils import (
    _generate_ascii_preview_from_data,
    _generate_vega_lite_preview_from_data,
    _javascript_number_string,
    BulletOutputError,
    generate_preview_from_form_data,
    resolve_bullet_render_model,
)
from superset.mcp_service.chart.query_result import (
    _chart_data_duration_text,
    _chart_data_temporal_number,
)
from superset.mcp_service.chart.schemas import (
    ASCIIPreview,
    BulletChartConfig,
    ChartConfig,
    ChartError,
    ChartInfo,
    DataColumn,
    GenerateChartRequest,
    GetChartPreviewRequest,
    UpdateChartPreviewRequest,
    UpdateChartRequest,
    VegaLitePreview,
    XYChartConfig,
)
from superset.mcp_service.chart.tool.generate_chart import generate_chart
from superset.mcp_service.chart.tool.get_chart_data import (
    _candidates_single_numeric,
    _VIZ_CATEGORY,
)
from superset.mcp_service.chart.tool.get_chart_preview import (
    ASCIIPreviewStrategy,
    TablePreviewStrategy,
    VegaLitePreviewStrategy,
)
from superset.mcp_service.chart.tool.get_chart_type_schema import (
    _get_chart_type_schema_impl,
    VALID_CHART_TYPES,
)
from superset.mcp_service.chart.tool.update_chart import (
    _build_preview_form_data,
    _build_update_payload,
    update_chart,
)
from superset.mcp_service.chart.tool.update_chart_preview import update_chart_preview
from superset.mcp_service.chart.validation.dataset_validator import (
    AmbiguousDatasetReferenceError,
    DatasetValidator,
)
from superset.mcp_service.chart.validation.pipeline import ValidationPipeline
from superset.mcp_service.common.error_schemas import DatasetContext
from superset.utils import json
from superset.utils.core import GenericDataType
from superset.utils.json import json_int_dttm_ser


def _reject_scalar_conversion(*_args: object, **_kwargs: object) -> Any:
    raise AssertionError("hostile query scalar method must not run")


class _PathHostileStr(str):
    __getitem__ = _reject_scalar_conversion
    __str__ = _reject_scalar_conversion


class _PathHostileEnum(str, Enum):
    FAILED = "warehouse unavailable"

    @property
    def value(self) -> str:
        """Reject the public descriptor while preserving Enum's stored value."""
        return _reject_scalar_conversion()

    __getitem__ = _reject_scalar_conversion
    __str__ = _reject_scalar_conversion


class _OutputHostileInt(int):
    __float__ = _reject_scalar_conversion
    __str__ = _reject_scalar_conversion


class _OutputHostileFloat(float):
    __float__ = _reject_scalar_conversion
    __str__ = _reject_scalar_conversion


class _OutputHostileStr(str):
    __str__ = _reject_scalar_conversion
    strip = _reject_scalar_conversion


class _OutputHostileDecimal(Decimal):
    __float__ = _reject_scalar_conversion
    __str__ = _reject_scalar_conversion


class _OutputSafeIntEnum(IntEnum):
    VALUE = 12


class _OutputSafeStrEnum(StrEnum):
    VALUE = "12.5"


_OutputSafeIntEnum.__float__ = _reject_scalar_conversion  # type: ignore[method-assign]
_OutputSafeIntEnum.__str__ = _reject_scalar_conversion  # type: ignore[method-assign]
_OutputSafeStrEnum.__float__ = _reject_scalar_conversion  # type: ignore[attr-defined]
_OutputSafeStrEnum.__str__ = _reject_scalar_conversion  # type: ignore[method-assign]


def _simple_metric(name: str = "revenue") -> dict[str, str]:
    return {"name": name, "aggregate": "SUM"}


def _tool_user() -> SimpleNamespace:
    return SimpleNamespace(id=1, username="admin", roles=[], groups=[])


def _orm_dataset() -> SimpleNamespace:
    def column(
        name: str, type_: str, *, temporal: bool = False, numeric: bool = False
    ) -> SimpleNamespace:
        return SimpleNamespace(
            column_name=name,
            type=type_,
            is_temporal=temporal,
            is_numeric=numeric,
            is_dttm=temporal,
            python_date_format=None,
        )

    return SimpleNamespace(
        id=7,
        table_name="sales",
        schema=None,
        main_dttm_col="OrderDate",
        database=SimpleNamespace(database_name="main", db_engine_spec=None),
        columns=[
            column("Revenue", "NUMERIC", numeric=True),
            column("Region", "VARCHAR"),
            column("Team", "VARCHAR"),
            column("Country", "VARCHAR"),
            column("region", "VARCHAR"),
            column("Status", "VARCHAR"),
            column("OrderDate", "TIMESTAMP", temporal=True),
            column("EventDate", "TIMESTAMP", temporal=True),
        ],
        metrics=[
            SimpleNamespace(
                metric_name="SavedRevenue",
                expression="SUM(Revenue)",
                description=None,
            )
        ],
    )


def test_bullet_discriminated_union_uses_exact_tag() -> None:
    config = TypeAdapter(ChartConfig).validate_python(
        {"chart_type": "bullet", "metric": _simple_metric()}
    )
    assert isinstance(config, BulletChartConfig)
    with pytest.raises(ValidationError):
        TypeAdapter(ChartConfig).validate_python(
            {"chart_type": "bullet_chart", "metric": _simple_metric()}
        )


def test_bullet_equal_dimension_aliases_are_order_independent_and_round_trip() -> None:
    for payload in (
        {
            "dimensions": [{"name": "Region", "label": "Market"}, "Team"],
            "groupby": ["Region", {"column_name": "Team"}],
        },
        {
            "groupby": ["Region", {"column": "Team"}],
            "dimensions": [{"name": "Region", "label": "Market"}, "Team"],
        },
    ):
        config = BulletChartConfig.model_validate(
            {"metric": _simple_metric(), **payload}
        )
        assert [dimension.name for dimension in config.dimensions or []] == [
            "Region",
            "Team",
        ]
        mapped = map_bullet_config(config)
        assert mapped["groupby"] == ["Region", "Team"]
        round_trip = BulletChartConfig.model_validate(mapped)
        assert [dimension.name for dimension in round_trip.dimensions or []] == [
            "Region",
            "Team",
        ]


def test_bullet_dimension_aliases_require_exact_physical_identity() -> None:
    """Schema-only alias resolution must not merge quoted case variants."""
    with pytest.raises(ValidationError, match="Conflicting Bullet dimension aliases"):
        BulletChartConfig.model_validate(
            {
                "metric": _simple_metric(),
                "dimensions": ["Region"],
                "groupby": ["region"],
            }
        )


@pytest.mark.parametrize(
    "request_payload",
    [
        {"dataset_id": 7},
        {"identifier": 9},
        {"dataset_id": 7, "form_data_key": "preview"},
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_bullet_request_models_reject_conflicting_dimension_aliases(
    request_payload: dict[str, object], reverse: bool
) -> None:
    aliases = [
        ("dimensions", [{"name": "Region"}, {"name": "Team"}]),
        ("groupby", ["Team", "Region"]),
    ]
    if reverse:
        aliases.reverse()
    config = {"chart_type": "bullet", "metric": _simple_metric(), **dict(aliases)}
    payload = {**request_payload, "config": config}
    request_type = (
        UpdateChartRequest
        if "identifier" in request_payload
        else (
            UpdateChartPreviewRequest
            if "form_data_key" in request_payload
            else GenerateChartRequest
        )
    )
    with pytest.raises(ValidationError, match="Conflicting Bullet dimension aliases"):
        request_type.model_validate(payload)


@pytest.mark.parametrize(
    "metric",
    [
        {"name": "revenue", "aggregate": "SUM", "label": "Revenue"},
        {"name": "saved_revenue", "saved_metric": True},
        {"sql_expression": "SUM(revenue) / COUNT(*)", "label": "Average"},
    ],
)
def test_bullet_accepts_simple_saved_and_sql_metrics(metric: dict[str, object]) -> None:
    config = BulletChartConfig(metric=metric)
    form_data = map_bullet_config(config)
    assert form_data["viz_type"] == "bullet"
    assert form_data["metric"]


def test_bullet_native_form_data_round_trip_is_semantically_stable() -> None:
    native = {
        "viz_type": "bullet",
        "datasource": "7__table",
        "metric": {
            "aggregate": "SUM",
            "column": {"column_name": "Revenue"},
            "expressionType": "SIMPLE",
            "label": "Total Revenue",
        },
        "groupby": ["Region", "Team"],
        "ranges": "100,250,500",
        "range_labels": "Minimum,Target,Stretch",
        "markers": "300",
        "marker_labels": "Plan",
        "marker_lines": "400",
        "marker_line_labels": "Forecast",
        "y_axis_format": "$,.0f",
        "show_labels": False,
        "show_legend": True,
        "row_limit": 250,
        "orderby": [["Region", True], ["Total Revenue", False]],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "Status",
                "operator": "==",
                "comparator": "Active",
            }
        ],
    }
    config = BulletChartConfig.model_validate(native)
    mapped = map_bullet_config(config)

    assert mapped["metric"]["label"] == "Total Revenue"
    assert mapped["groupby"] == ["Region", "Team"]
    assert mapped["ranges"] == "100,250,500"
    assert mapped["range_labels"] == "Minimum,Target,Stretch"
    assert mapped["markers"] == "300"
    assert mapped["marker_lines"] == "400"
    assert mapped["show_labels"] is False
    assert mapped["show_legend"] is True
    assert mapped["orderby"][0] == ["Region", True]
    assert mapped["orderby"][1][0]["label"] == "Total Revenue"
    assert mapped["adhoc_filters"][0]["subject"] == "Status"


def test_bullet_presentation_numbers_use_shortest_round_trip_safe_tokens() -> None:
    ranges = [1.2345678901234567, 1.7976931348623157e308]
    markers = [5e-324, -0.0]
    marker_lines = [9.876543210987654e-200]
    config = BulletChartConfig(
        metric=_simple_metric(),
        ranges=ranges,
        markers=markers,
        marker_lines=marker_lines,
        show_legend=True,
    )
    mapped = map_bullet_config(config)

    for key, expected in (
        ("ranges", ranges),
        ("markers", markers),
        ("marker_lines", marker_lines),
    ):
        tokens = mapped[key].split(",")
        assert [float(token) for token in tokens] == expected
        assert all(
            float(token).hex() == value.hex()
            for token, value in zip(tokens, expected, strict=True)
        )

    round_trip = BulletChartConfig.model_validate(mapped)
    assert round_trip.ranges == ranges
    assert round_trip.markers == markers
    assert round_trip.marker_lines == marker_lines

    model = resolve_bullet_render_model(
        [{"SUM(revenue)": 1.0}],
        mapped,
    )
    assert model.ranges == ranges
    assert model.markers == markers
    assert model.marker_lines == marker_lines
    assert (
        "1.7976931348623157e+308"
        in _generate_ascii_preview_from_data(
            [{"SUM(revenue)": 1.0}], mapped
        ).ascii_content
    )
    vega = _generate_vega_lite_preview_from_data([{"SUM(revenue)": 1.0}], mapped)
    assert vega.specification["layer"]


def test_bullet_native_saved_metric_and_legacy_metric_aliases() -> None:
    saved = BulletChartConfig.model_validate(
        {"viz_type": "bullet", "metric": "saved_revenue"}
    )
    legacy = BulletChartConfig.model_validate(
        {"viz_type": "bullet", "metric": "sum__revenue"}
    )
    assert saved.metric.saved_metric is True
    assert saved.metric.name == "saved_revenue"
    assert legacy.metric.name == "sum__revenue"
    assert legacy.metric.saved_metric is True


@pytest.mark.parametrize("metric_name", ["sum__num", "sum__SP_POP_TOTL"])
@pytest.mark.parametrize(
    ("request_type", "request_fields"),
    [
        (GenerateChartRequest, {"dataset_id": 7}),
        (UpdateChartRequest, {"identifier": 9}),
        (UpdateChartPreviewRequest, {"dataset_id": 7}),
    ],
)
def test_bullet_repository_metric_names_round_trip_as_saved_metrics_on_all_requests(
    metric_name: str,
    request_type: type[
        GenerateChartRequest | UpdateChartRequest | UpdateChartPreviewRequest
    ],
    request_fields: dict[str, object],
) -> None:
    request = request_type.model_validate(
        {**request_fields, "config": {"chart_type": "bullet", "metric": metric_name}}
    )
    config = request.config
    assert isinstance(config, BulletChartConfig)
    assert config.metric.saved_metric is True
    assert map_bullet_config(config)["metric"] == metric_name


@pytest.mark.parametrize(
    ("native_operator", "typed_operator", "round_trip_operator"),
    [
        ("EQUALS", "=", "=="),
        ("NOT_EQUALS", "!=", "!="),
        ("LESS_THAN", "<", "<"),
        ("LESS_THAN_OR_EQUAL", "<=", "<="),
        ("GREATER_THAN", ">", ">"),
        ("GREATER_THAN_OR_EQUAL", ">=", ">="),
        ("IN", "IN", "IN"),
        ("NOT_IN", "NOT IN", "NOT IN"),
        ("LIKE", "LIKE", "LIKE"),
        ("ILIKE", "ILIKE", "ILIKE"),
        ("IS_NULL", "IS NULL", "IS NULL"),
        ("IS_NOT_NULL", "IS NOT NULL", "IS NOT NULL"),
    ],
)
def test_bullet_native_filter_operator_names_round_trip(
    native_operator: str, typed_operator: str, round_trip_operator: str
) -> None:
    comparator: object
    if native_operator.startswith("IS_"):
        comparator = None
    elif native_operator in {"IN", "NOT_IN"}:
        comparator = ["North"]
    else:
        comparator = "North"
    config = BulletChartConfig.model_validate(
        {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "Region",
                    "operator": native_operator,
                    "comparator": comparator,
                }
            ],
        }
    )

    assert config.filters is not None
    assert config.filters[0].op == typed_operator
    mapped = map_bullet_config(config)
    assert mapped["adhoc_filters"][0]["operator"] == round_trip_operator


def test_bullet_legacy_label_only_saved_metric_adapter_is_strict_and_bounded() -> None:
    config = BulletChartConfig.model_validate(
        {"viz_type": "bullet", "metric": {"label": "sum__num"}}
    )
    assert config.metric.saved_metric is True
    assert map_bullet_config(config)["metric"] == "sum__num"

    with pytest.raises(ValidationError):
        BulletChartConfig.model_validate(
            {
                "viz_type": "bullet",
                "metric": {"label": "sum__num", "aggregate": "SUM"},
            }
        )
    with pytest.raises(ValidationError, match="at most 255"):
        BulletChartConfig.model_validate(
            {"viz_type": "bullet", "metric": {"label": "m" * 256}}
        )


@pytest.mark.parametrize(
    "metric",
    [
        "SavedRevenue",
        {
            "aggregate": "SUM",
            "column": {"column_name": "Revenue"},
            "expressionType": "SIMPLE",
            "label": "Simple Revenue",
        },
        {
            "aggregate": None,
            "column": None,
            "expressionType": "SQL",
            "sqlExpression": "SUM(Revenue)",
            "label": "SQL Revenue",
        },
    ],
)
def test_bullet_all_metric_shapes_round_trip_full_native_presentation(
    metric: object,
) -> None:
    native = {
        "viz_type": "bullet",
        "metric": metric,
        "groupby": ["Region"],
        "ranges": "50,100",
        "range_labels": "Low,High",
        "markers": "75",
        "marker_labels": "Plan",
        "marker_lines": "90",
        "marker_line_labels": "Forecast",
        "y_axis_format": "$,.0f",
        "show_labels": True,
        "show_legend": True,
    }
    mapped = map_bullet_config(BulletChartConfig.model_validate(native))
    assert validate_merged_bullet_form_data(mapped) is not None
    assert mapped["groupby"] == ["Region"]
    assert mapped["ranges"] == "50,100"
    assert mapped["marker_line_labels"] == "Forecast"


def test_bullet_rejects_invalid_roles_and_output_collisions() -> None:
    with pytest.raises(ValidationError, match="physical dimension"):
        BulletChartConfig(
            metric=_simple_metric(),
            dimensions=[{"name": "region", "aggregate": "COUNT"}],
        )
    with pytest.raises(ValidationError, match="Duplicate Bullet dimension"):
        BulletChartConfig(
            metric=_simple_metric(),
            dimensions=[{"name": "Region"}, {"name": "Region"}],
        )
    with pytest.raises(ValidationError, match="conflicts with a dimension"):
        BulletChartConfig(
            metric={"name": "revenue", "aggregate": "SUM", "label": "Region"},
            dimensions=[{"name": "Region", "label": "Friendly"}],
        )


def test_bullet_accepts_short_labels_and_rejects_bad_order_target() -> None:
    config = BulletChartConfig(
        metric=_simple_metric(), ranges=[1, 2], range_labels=["Only one"]
    )
    assert config.range_labels == ["Only one"]
    with pytest.raises(ValidationError, match="unknown: not_a_role"):
        BulletChartConfig(
            metric=_simple_metric(), dimensions=[], order_by=[{"column": "not_a_role"}]
        )


@pytest.mark.parametrize("empty_label", ["", " ", "\u200b", "<b></b>"])
@pytest.mark.parametrize(
    ("value_control", "label_control"),
    [
        ("ranges", "range_labels"),
        ("markers", "marker_labels"),
        ("marker_lines", "marker_line_labels"),
    ],
)
def test_bullet_sanitized_empty_labels_preserve_slots(
    empty_label: str, value_control: str, label_control: str
) -> None:
    """Empty annotations must not shift later labels to earlier values."""
    config = BulletChartConfig.model_validate(
        {
            "metric": _simple_metric(),
            value_control: [10, 20],
            label_control: [empty_label, "goal"],
        }
    )
    assert getattr(config, label_control) == ["", "goal"]
    mapped = map_bullet_config(config)
    assert mapped[value_control] == "10,20"
    assert mapped[label_control] == ",goal"


def test_bullet_dimension_labels_are_input_aliases_not_result_aliases() -> None:
    config = BulletChartConfig(
        metric={"name": "Revenue", "aggregate": "SUM", "label": "Total"},
        dimensions=[
            {"name": "Team", "label": "Region"},
            {"name": "Region", "label": "Market"},
        ],
        # The exact physical Region must win over Team's display label.
        order_by=[
            {"column": "Region", "ascending": True},
            {"column": "Revenue", "ascending": False},
        ],
    )
    form_data = map_bullet_config(config)
    assert form_data["groupby"] == ["Team", "Region"]
    assert form_data["orderby"] == [
        ["Region", True],
        [form_data["metric"], False],
    ]

    label_order = map_bullet_config(
        BulletChartConfig(
            metric=config.metric,
            dimensions=config.dimensions,
            order_by=[{"column": "Market"}],
        )
    )
    assert label_order["orderby"] == [["Region", False]]

    model = resolve_bullet_render_model(
        [{"Team": "Blue", "Region": "North", "Total": 10}], form_data
    )
    assert model.dimensions == ["Team", "Region"]
    assert [model.rows[0][name] for name in model.dimensions] == ["Blue", "North"]


def test_bullet_rejects_ambiguous_display_alias_for_ordering() -> None:
    with pytest.raises(ValidationError, match="ambiguous display alias"):
        BulletChartConfig(
            metric=_simple_metric(),
            dimensions=[
                {"name": "Region", "label": "Area"},
                {"name": "Team", "label": "area"},
            ],
            order_by=[{"column": "AREA"}],
        )


@pytest.mark.parametrize(
    ("metric", "order_target", "output"),
    [
        (
            {"name": "SavedRevenue", "saved_metric": True, "label": "Friendly"},
            "Friendly",
            "SavedRevenue",
        ),
        (
            {"name": "Revenue", "aggregate": "SUM", "label": "Simple Total"},
            "Revenue",
            "Simple Total",
        ),
        (
            {"sql_expression": "SUM(Revenue)", "label": "SQL Total"},
            "SQL Total",
            "SQL Total",
        ),
    ],
)
def test_bullet_metric_shapes_share_physical_dimension_output_contract(
    metric: dict[str, object], order_target: str, output: str
) -> None:
    config = BulletChartConfig(
        metric=metric,
        dimensions=[{"name": "Region", "label": "Market"}],
        order_by=[{"column": order_target}],
    )
    form_data = map_bullet_config(config)
    assert form_data["groupby"] == ["Region"]
    assert form_data["orderby"] == [[form_data["metric"], False]]
    model = resolve_bullet_render_model([{"Region": "North", output: 12}], form_data)
    assert model.metric_field == output
    assert model.dimensions == ["Region"]


def test_bullet_mapper_preserves_omission_and_honors_explicit_values() -> None:
    omitted = map_bullet_config(BulletChartConfig(metric=_simple_metric()))
    explicit = map_bullet_config(
        BulletChartConfig(
            metric=_simple_metric(),
            dimensions=[],
            filters=[],
            ranges=[],
            show_labels=False,
            show_legend=False,
            row_limit=42,
            time_range=None,
        )
    )
    for key in (
        "groupby",
        "adhoc_filters",
        "ranges",
        "show_labels",
        "show_legend",
        "time_range",
    ):
        assert key not in omitted
    # A new chart is bounded by the advertised schema default.
    assert omitted["row_limit"] == 10000
    assert explicit["groupby"] == []
    assert explicit["adhoc_filters"] == []
    assert explicit["ranges"] == ""
    assert explicit["show_labels"] is False
    assert explicit["show_legend"] is False
    assert explicit["row_limit"] == 42
    assert explicit["time_range"] is None


def test_bullet_registry_schema_and_recommendation_metadata() -> None:
    from superset.mcp_service.app import get_default_instructions
    from superset.mcp_service.chart.registry import display_name_for_viz_type, get

    plugin = get("bullet")
    assert plugin is not None
    assert plugin.resolve_viz_type(None) == "bullet"
    assert display_name_for_viz_type("bullet") == "Bullet Chart"
    assert "bullet" in VALID_CHART_TYPES
    discovered = _get_chart_type_schema_impl("bullet")
    assert discovered["chart_type"] == "bullet"
    assert discovered["examples"][0]["ranges"] == [100000, 250000, 500000]
    assert _VIZ_CATEGORY["bullet"] == "bullet"
    candidates = _candidates_single_numeric(
        DataColumn(
            name="Revenue",
            display_name="Revenue",
            data_type="numeric",
            sample_values=[1],
            null_count=0,
            unique_count=1,
        ),
        row_count=1,
    )
    assert "bullet chart" in candidates
    guidance = get_default_instructions()
    assert 'chart_type="bullet": Bullet Chart' in guidance
    assert "waterfall, gantt, bullet, bubble_v2, and interactive_pivot" in guidance


def test_bullet_dataset_normalization_canonicalizes_every_reference() -> None:
    from superset.mcp_service.chart.registry import get

    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[
            {"name": "Revenue", "type": "NUMERIC", "is_numeric": True},
            {"name": "Region", "type": "VARCHAR"},
            {"name": "OrderDate", "type": "TIMESTAMP", "is_temporal": True},
            {"name": "Status", "type": "VARCHAR"},
        ],
        available_metrics=[],
    )
    config = BulletChartConfig(
        metric={"name": "revenue", "aggregate": "SUM"},
        dimensions=[{"name": "region"}],
        temporal_column="orderdate",
        filters=[{"column": "status", "op": "=", "value": "active"}],
        order_by=[{"column": "region", "ascending": True}],
    )
    plugin = get("bullet")
    assert plugin is not None
    normalized = plugin.normalize_column_refs(config, context)
    assert normalized.metric.name == "Revenue"
    assert normalized.dimensions[0].name == "Region"
    assert normalized.temporal_column == "OrderDate"
    assert normalized.filters[0].column == "Status"
    assert normalized.order_by[0].column == "Region"
    assert normalized.model_fields_set == config.model_fields_set


@pytest.mark.parametrize(
    ("validate_first", "temporal_column"),
    [(True, '"orderdate"'), (False, '"orderdate"'), (False, "OrderDate")],
    ids=["generate", "direct", "direct-canonical-date"],
)
def test_bullet_delimited_columns_reach_mapped_form_data(
    validate_first: bool, temporal_column: str
) -> None:
    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[
            {"name": "amount", "type": "NUMERIC", "is_numeric": True},
            {"name": "Region", "type": "VARCHAR"},
            {"name": "Status", "type": "VARCHAR"},
            {"name": "OrderDate", "type": "TIMESTAMP", "is_temporal": True},
        ],
        available_metrics=[],
    )
    config = BulletChartConfig(
        chart_type="bullet",
        metric={"name": "[amount]", "aggregate": "SUM", "label": "[Total]"},
        dimensions=[{"name": '"region"', "label": "Area"}],
        temporal_column=temporal_column,
        filters=[{"column": "[status]", "op": "=", "value": "active"}],
        order_by=[{"column": "Area", "ascending": True}],
    )
    with (
        patch.object(DatasetValidator, "_get_dataset_context", return_value=context),
        patch.object(ValidationPipeline, "_get_dataset_context", return_value=context),
        patch.object(
            ValidationPipeline, "_validate_runtime", return_value=(True, None)
        ),
    ):
        if validate_first:
            validation = ValidationPipeline.validate_request_with_warnings(
                {"dataset_id": 7, "config": config.model_dump(exclude_unset=True)}
            )
            assert validation.is_valid
            assert validation.request is not None
            assert isinstance(validation.request.config, BulletChartConfig)
            config = validation.request.config
        form_data = map_config_to_form_data(
            config, dataset_id=7, temporal_columns={"OrderDate"}
        )
    assert form_data["metric"]["column"]["column_name"] == "amount"
    assert form_data["metric"]["label"] == "[Total]"
    assert form_data["groupby"] == ["Region"]
    assert form_data["orderby"] == [["Region", True]]
    assert [f["subject"] for f in form_data["adhoc_filters"]] == ["Status", "OrderDate"]
    assert form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "OrderDate"
    query = build_query_dicts_from_form_data(form_data, 7, "table")[0]
    assert query["metrics"] == [form_data["metric"]]
    assert query["columns"] == ["Region"]


def test_bullet_literal_dataset_names_win_over_unquoting() -> None:
    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[{"name": "[Area]"}, {"name": "area"}, {"name": "Total"}],
        available_metrics=[{"name": "[Total]"}, {"name": "Total"}],
    )
    config = BulletChartConfig(
        metric={"name": "[total]", "saved_metric": True},
        dimensions=[{"name": "[area]"}],
    )
    normalized = DatasetValidator.normalize_column_names(config, 7, context)
    form_data = map_bullet_config(normalized)
    assert form_data["metric"] == "[Total]"
    assert form_data["groupby"] == ["[Area]"]


@pytest.mark.parametrize("name", ["REVENUE", "[REVENUE]"])
def test_bullet_dataset_normalization_rejects_ambiguous_casefold_candidates(
    name: str,
) -> None:
    from superset.mcp_service.chart.registry import get

    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[
            {"name": "Revenue", "type": "NUMERIC", "is_numeric": True},
            {"name": "revenue", "type": "NUMERIC", "is_numeric": True},
        ],
        available_metrics=[],
    )
    plugin = get("bullet")
    assert plugin is not None
    config = BulletChartConfig(metric={"name": name, "aggregate": "SUM"})
    with pytest.raises(ValueError, match="'Revenue', 'revenue'"):
        plugin.normalize_column_refs(config, context)
    with patch.object(DatasetValidator, "_get_dataset_context", return_value=context):
        error = plugin.post_map_validate(config, {}, dataset_id=7)
    assert error is not None
    assert error.error_type == "ambiguous_bullet_reference"


def test_bullet_quoted_metric_with_duplicate_exact_columns_is_ambiguous() -> None:
    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[
            {"name": "amount", "type": "NUMERIC", "is_numeric": True},
            {"name": "amount", "type": "VARCHAR"},
        ],
        available_metrics=[],
    )
    config = BulletChartConfig(metric={"name": "[amount]", "aggregate": "SUM"})
    with (
        patch.object(DatasetValidator, "_get_dataset_context", return_value=context),
        pytest.raises(ValueError, match="ambiguous in dataset metadata"),
    ):
        map_config_to_form_data(config, dataset_id=7)


@pytest.mark.parametrize("name", ["status", "[status]"])
def test_bullet_numeric_output_constraint_rejects_text_min(name: str) -> None:
    from superset.mcp_service.chart.registry import get

    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[{"name": "status", "type": "VARCHAR"}],
        available_metrics=[],
    )
    plugin = get("bullet")
    assert plugin is not None
    config = BulletChartConfig(metric={"name": name, "aggregate": "MIN"})
    form_data: dict[str, Any] = {}
    with patch.object(DatasetValidator, "_get_dataset_context", return_value=context):
        error = plugin.post_map_validate(config, form_data, dataset_id=7)
    assert error is not None
    assert error.error_type == "non_numeric_bullet_metric"
    assert not form_data


@pytest.mark.parametrize("reverse_metadata", [False, True])
def test_bullet_exact_case_type_and_role_resolution_is_order_independent(
    reverse_metadata: bool,
) -> None:
    from superset.mcp_service.chart.registry import get

    columns = [
        {"name": "Revenue", "type": "NUMERIC", "is_numeric": True},
        {"name": "revenue", "type": "VARCHAR", "is_numeric": False},
        {"name": "Region", "type": "VARCHAR"},
    ]
    if reverse_metadata:
        columns.reverse()
    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=columns,
        available_metrics=[],
    )
    plugin = get("bullet")
    assert plugin is not None

    numeric = BulletChartConfig(metric={"name": "Revenue", "aggregate": "SUM"})
    text = BulletChartConfig(metric={"name": "revenue", "aggregate": "MIN"})
    with patch.object(DatasetValidator, "_get_dataset_context", return_value=context):
        assert plugin.post_map_validate(numeric, {}, dataset_id=7) is None
        error = plugin.post_map_validate(text, {}, dataset_id=7)
    assert error is not None
    assert error.error_type == "non_numeric_bullet_metric"

    roles = BulletChartConfig(
        metric={"name": "Revenue", "aggregate": "SUM"},
        dimensions=[{"name": "revenue"}, {"name": "Region"}],
        filters=[{"column": "revenue", "op": "=", "value": "retail"}],
        order_by=[{"column": "revenue", "ascending": True}],
    )
    normalized = plugin.normalize_column_refs(roles, context)
    assert normalized.metric.name == "Revenue"
    assert [dimension.name for dimension in normalized.dimensions or []] == [
        "revenue",
        "Region",
    ]
    assert normalized.filters
    assert normalized.filters[0].column == "revenue"
    assert normalized.order_by[0].column == "revenue"

    ambiguous = BulletChartConfig(metric={"name": "REVENUE", "aggregate": "SUM"})
    with pytest.raises(
        AmbiguousDatasetReferenceError, match="Bullet metric column reference"
    ):
        plugin.normalize_column_refs(ambiguous, context)


@pytest.mark.parametrize("reverse_metadata", [False, True])
def test_generic_aggregation_validation_uses_exact_case_before_type(
    reverse_metadata: bool,
) -> None:
    from superset.mcp_service.chart.schemas import PieChartConfig

    columns = [
        {"name": "Amount", "type": "BIGINT", "is_numeric": True},
        {"name": "amount", "type": "VARCHAR", "is_numeric": False},
    ]
    if reverse_metadata:
        columns.reverse()
    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=columns,
        available_metrics=[],
    )

    assert (
        DatasetValidator._validate_aggregations(
            [BulletChartConfig(metric={"name": "Amount", "aggregate": "SUM"}).metric],
            context,
        )
        == []
    )
    errors = DatasetValidator._validate_aggregations(
        [BulletChartConfig(metric={"name": "amount", "aggregate": "SUM"}).metric],
        context,
    )
    assert errors
    assert errors[0].error_type == "invalid_aggregation"

    ambiguous = DatasetValidator._validate_aggregations(
        [BulletChartConfig(metric={"name": "AMOUNT", "aggregate": "SUM"}).metric],
        context,
    )
    assert ambiguous
    assert ambiguous[0].error_type == "ambiguous_dataset_reference"

    valid, error = DatasetValidator.validate_against_dataset(
        PieChartConfig(
            dimension={"name": "amount"},
            metric={"name": "Amount", "aggregate": "SUM"},
        ),
        7,
        dataset_context=context,
    )
    assert valid is True
    assert error is None


@pytest.mark.parametrize(
    ("metric", "field"),
    [
        ({"name": "Revenue", "aggregate": "SUM", "label": "Simple"}, "Simple"),
        ({"name": "SavedRevenue", "saved_metric": True}, "SavedRevenue"),
        ({"sql_expression": "SUM(Revenue)", "label": "SQL Total"}, "SQL Total"),
    ],
)
def test_bullet_result_roles_are_exact_for_every_metric_shape(
    metric: dict[str, object], field: str
) -> None:
    form_data = map_bullet_config(BulletChartConfig(metric=metric))
    model = resolve_bullet_render_model([{field.swapcase(): "12.5"}], form_data)
    assert model.metric_field == field.swapcase()
    assert model.measures == [12.5]


@pytest.mark.parametrize(
    "rows, message",
    [
        ([{"other": 123}], "missing"),
        ([{"Revenue": "not a number"}], "non-numeric text"),
        ([{"Revenue": math.nan}], "NaN or infinite"),
        ([{"Revenue": math.inf}], "NaN or infinite"),
        ([{"Revenue": 1}, {}], "row 1.*missing"),
        ([{"REVENUE": 1, "revenue": 2}], "ambiguous"),
    ],
)
def test_bullet_result_validation_rejects_malformed_rows(
    rows: list[dict[str, object]], message: str
) -> None:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "amount", "aggregate": "SUM", "label": "Revenue"}
        )
    )
    with pytest.raises(BulletOutputError, match=message):
        resolve_bullet_render_model(rows, form_data)


def test_bullet_result_validation_accepts_null_and_numeric_strings() -> None:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "amount", "aggregate": "SUM", "label": "Revenue"},
            dimensions=[{"name": "Region"}],
        )
    )
    model = resolve_bullet_render_model(
        [
            {"Region": "North", "Revenue": None},
            {"Region": "South", "Revenue": " 4.25 "},
        ],
        form_data,
    )
    assert model.measures == [0.0, 4.25]


@pytest.mark.parametrize(
    ("presentation", "message"),
    [
        ({"markers": "Infinity"}, r"markers\[0\].*NaN or infinite"),
    ],
)
def test_bullet_result_validation_rejects_malformed_presentation(
    presentation: dict[str, object], message: str
) -> None:
    form_data = {
        **map_bullet_config(
            BulletChartConfig(metric={"name": "amount", "aggregate": "SUM"})
        ),
        **presentation,
    }
    with pytest.raises(BulletOutputError, match=message):
        resolve_bullet_render_model([{"SUM(amount)": 1}], form_data)


def test_bullet_compile_accepts_empty_ungrouped_result() -> None:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"}
        )
    )
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = {"queries": [{"data": []}]}
    with (
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result = _compile_chart(form_data, 7)
    assert result.success is True
    assert result.row_count == 0


def test_bullet_compile_inspects_top_level_and_query_error_envelopes() -> None:
    form_data = map_bullet_config(
        BulletChartConfig(metric={"name": "Revenue", "aggregate": "SUM"})
    )
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = {
        "status": "success",
        "queries": [{"status": "failed", "message": "warehouse timeout"}],
    }
    with (
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result = _compile_chart(form_data, 7)
    assert result.success is False
    assert result.error_obj is not None
    assert result.error_obj.error_type == "compile_error"
    assert "warehouse timeout" in result.error_obj.details


_MALFORMED_QUERY_ENVELOPES: list[object] = [
    None,
    [],
    {},
    {"queries": None},
    {"queries": []},
    {"queries": [None]},
    {"queries": [{}]},
    {"queries": [{"data": None}]},
    {"queries": [{"data": []}, {"data": "not-an-array"}]},
    {
        "queries": [
            {
                "data": [{"Revenue": 12}],
                "colnames": ["Revenue"],
                "coltypes": [],
            }
        ]
    },
]


def _compile_bullet_with_result(result: object) -> Any:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"}
        )
    )
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = result
    with (
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        return _compile_chart(form_data, 7)


@pytest.mark.parametrize("envelope", _MALFORMED_QUERY_ENVELOPES)
def test_bullet_compile_returns_stable_error_for_malformed_envelopes(
    envelope: object,
) -> None:
    result = _compile_bullet_with_result(envelope)
    assert result.success is False
    assert result.error_code == "CHART_COMPILE_FAILED"
    assert result.error_obj is not None
    assert result.error_obj.error_type == "compile_error"


@pytest.mark.parametrize(
    ("data", "expected_code", "expected_type"),
    [
        ([1], "CHART_COMPILE_FAILED", "compile_error"),
        (
            [{"Revenue": 10**10000}],
            "CHART_COMPILE_FAILED",
            "compile_error",
        ),
    ],
)
def test_bullet_compile_returns_malformed_output_for_bad_rows(
    data: list[object],
    expected_code: str,
    expected_type: str,
) -> None:
    result = _compile_bullet_with_result({"queries": [{"data": data}]})
    assert result.success is False
    assert result.error_code == expected_code
    assert result.error_obj is not None
    assert result.error_obj.error_type == expected_type


def test_bullet_query_builder_forwards_configured_roles_sort_and_limit() -> None:
    metric = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
            dimensions=[{"name": "Region"}],
            row_limit=25,
            order_by=[{"column": "Revenue", "ascending": False}],
        )
    )
    with patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="base",
    ):
        queries = build_query_dicts_from_form_data(metric, 7, "table")
    assert len(queries) == 1
    assert queries[0]["columns"] == ["Region"]
    assert queries[0]["metrics"] == [metric["metric"]]
    assert queries[0]["orderby"] == metric["orderby"]
    assert queries[0]["row_limit"] == 25


def test_bullet_compile_path_uses_groupby_metric_orderby_and_usable_result() -> None:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
            dimensions=[{"name": "Region"}],
            order_by=[{"column": "Revenue", "ascending": False}],
        )
    )
    context = MagicMock()
    factory = MagicMock()
    factory.create.return_value = context
    command = MagicMock()
    command.run.return_value = {
        "queries": [{"data": [{"Region": "North", "Revenue": "12.5"}]}]
    }
    with (
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result = _compile_chart(form_data, 7)
    query = factory.create.call_args.kwargs["queries"][0]
    assert query["columns"] == ["Region"]
    assert query["metrics"] == [form_data["metric"]]
    assert query["orderby"] == form_data["orderby"]
    assert result.success is True
    assert result.row_count == 1


def test_bullet_compile_projects_dataframe_timestamp_before_validation() -> None:
    from superset.dataframe import df_to_records

    dublin = dateutil_tz.gettz("Europe/Dublin")
    new_york = dateutil_tz.gettz("America/New_York")
    assert dublin is not None
    assert new_york is not None
    source_values = [
        pd.Timestamp("2024-01-02 03:04:05.123456789"),
        datetime(2024, 10, 27, 1, 30, tzinfo=dublin, fold=1),
        datetime(2024, 3, 10, 2, 30, tzinfo=new_york),
        datetime(2040, 7, 1, 12, tzinfo=new_york),
    ]
    # Preserve the instant selected by the producer timezone database.
    dublin_epoch_ms: float = source_values[1].timestamp() * 1000
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
            dimensions=[{"name": "Category"}],
        )
    )
    rows = df_to_records(
        pd.DataFrame(
            {
                "Category": pd.Series(source_values, dtype=object),
                "Revenue": range(1, len(source_values) + 1),
            }
        ),
        convert_big_integers=False,
    )
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = {"queries": [{"data": rows}]}
    captured: list[list[dict[str, Any]]] = []

    def validate(
        data: list[dict[str, Any]],
        config: dict[str, Any],
        *,
        validate_format: bool = True,
        bound_labels: bool = True,
    ) -> Any:
        """Capture the projected data while preserving render-model options."""
        captured.append(data)
        return resolve_bullet_render_model(
            data,
            config,
            validate_format=validate_format,
            bound_labels=bound_labels,
        )

    with (
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
        patch(
            "superset.mcp_service.chart.preview_utils.resolve_bullet_render_model",
            side_effect=validate,
        ),
    ):
        result = _compile_chart(form_data, 7)

    assert result.success is True
    assert [row["Category"] for row in captured[0]] == [
        1704164645123.456,
        dublin_epoch_ms,
        1710052200000.0,
        2224774800000.0,
    ]


def test_bullet_compile_projects_real_dataframe_durations_to_chart_data_wire() -> None:
    from superset.commands.chart.data.get_data_command import ChartDataCommand
    from superset.common.chart_data import ChartDataResultType
    from superset.dataframe import df_to_records
    from superset.utils import json

    source_values = [
        timedelta(0),
        timedelta(days=1, seconds=2, microseconds=3),
        pd.Timedelta(-1, unit="ns"),
        pd.Timedelta("1 days 00:00:02.000003004"),
        np.timedelta64(123456789, "ns"),
        np.timedelta64("NaT"),
    ]
    rows = df_to_records(
        pd.DataFrame(
            {
                "Duration": pd.Series(source_values, dtype=object),
                "Revenue": range(1, len(source_values) + 1),
            }
        ),
        convert_big_integers=False,
    )
    assert type(rows[4]["Duration"]) is pd.Timedelta
    assert rows[5]["Duration"] is None
    expected = [
        None
        if row["Duration"] is None
        else json.loads(json.dumps(row["Duration"], default=json.json_int_dttm_ser))
        for row in rows
    ]

    class _ProducerContext:
        result_type = ChartDataResultType.FULL

        def get_payload(self, **_kwargs: Any) -> dict[str, Any]:
            return {"queries": [{"data": rows, "rowcount": len(rows)}]}

    producer_result = ChartDataCommand(_ProducerContext()).run()  # type: ignore[arg-type]
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Duration"],
    }
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = producer_result
    captured: list[list[dict[str, Any]]] = []

    def validate(
        data: list[dict[str, Any]],
        config: dict[str, Any],
        *,
        validate_format: bool = True,
        bound_labels: bool = True,
    ) -> Any:
        """Capture the projected data while preserving render-model options."""
        captured.append(data)
        return resolve_bullet_render_model(
            data,
            config,
            validate_format=validate_format,
            bound_labels=bound_labels,
        )

    with (
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
        patch(
            "superset.mcp_service.chart.preview_utils.resolve_bullet_render_model",
            side_effect=validate,
        ),
    ):
        result = _compile_chart(form_data, 7)

    assert result.success is True
    assert [row["Duration"] for row in captured[0]] == expected


def test_bullet_compile_accepts_transitionless_dateutil_dataframe_producer() -> None:
    from superset.commands.chart.data.get_data_command import ChartDataCommand
    from superset.common.chart_data import ChartDataResultType
    from superset.dataframe import df_to_records

    names = [
        "UTC",
        "GMT",
        "Universal",
        "Zulu",
        "EST",
        "HST",
        "MST",
        "Etc/GMT+1",
        "Etc/GMT-2",
    ]
    values = []
    for getter in (dateutil_tz.gettz, get_zonefile_instance().get):
        for name in names:
            timezone_value = getter(name)
            assert timezone_value is not None
            values.append(
                datetime(2040, 7, 1, 12, 34, 56, 123456, tzinfo=timezone_value)
            )
    rows = df_to_records(
        pd.DataFrame(
            {
                "Category": pd.Series(values, dtype=object),
                "Revenue": range(1, len(values) + 1),
            }
        ),
        convert_big_integers=False,
    )

    class _ProducerContext:
        result_type = ChartDataResultType.FULL

        def get_payload(self, **_kwargs: Any) -> dict[str, Any]:
            return {
                "queries": [
                    {
                        "data": rows,
                        "colnames": ["Category", "Revenue"],
                        "coltypes": [
                            GenericDataType.TEMPORAL,
                            GenericDataType.NUMERIC,
                        ],
                        "rowcount": len(rows),
                    }
                ]
            }

    producer_result = ChartDataCommand(_ProducerContext()).run()  # type: ignore[arg-type]
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
            dimensions=[{"name": "Category"}],
        )
    )
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = producer_result
    captured: list[list[dict[str, Any]]] = []

    def validate(
        data: list[dict[str, Any]],
        config: dict[str, Any],
        *,
        validate_format: bool = True,
        bound_labels: bool = True,
    ) -> Any:
        """Capture the projected data while preserving render-model options."""
        captured.append(data)
        return resolve_bullet_render_model(
            data,
            config,
            validate_format=validate_format,
            bound_labels=bound_labels,
        )

    with (
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
        patch(
            "superset.mcp_service.chart.preview_utils.resolve_bullet_render_model",
            side_effect=validate,
        ),
    ):
        result = _compile_chart(form_data, 7)

    assert result.success is True
    assert result.row_count == len(values)
    assert [row["Category"] for row in captured[0]] == [
        json_int_dttm_ser(value) for value in values
    ]


def test_bullet_unsaved_preview_path_returns_faithful_vega_spec() -> None:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={
                "name": "revenue_amount",
                "aggregate": "SUM",
                "label": "Total Revenue",
            },
            dimensions=[{"name": "Region"}, {"name": "Team"}],
            ranges=[100, 200],
            markers=[150],
            marker_lines=[175],
        )
    )
    preview = _generate_vega_lite_preview_from_data(
        [{"Region": "North", "Team": "Blue", "Total Revenue": 123}], form_data
    )
    specification = preview.specification
    assert specification["data"]["values"][0]["__mcp_bullet_category"] == (
        "North, Blue"
    )
    bar_layer = next(
        layer for layer in specification["layer"] if layer["mark"]["type"] == "bar"
    )
    assert bar_layer["encoding"]["x"]["field"] == "Total Revenue"
    assert bar_layer["encoding"]["y"]["field"] == "__mcp_bullet_row"
    assert [item["field"] for item in bar_layer["encoding"]["tooltip"]] == [
        "__mcp_bullet_category",
        "Total Revenue",
    ]
    assert bar_layer["encoding"]["tooltip"][0]["title"] == "Region, Team"
    assert {layer["mark"]["type"] for layer in specification["layer"]} == {
        "rect",
        "bar",
        "point",
        "rule",
        "text",
    }


def test_bullet_vega_internal_category_key_avoids_adversarial_row_aliases() -> None:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "value", "aggregate": "SUM", "label": "Metric"},
            dimensions=[{"name": "__mcp_bullet_category"}],
        )
    )
    preview = _generate_vega_lite_preview_from_data(
        [
            {
                "__mcp_bullet_category": "North",
                "__mcp_bullet_category_1": "occupied",
                "__mcp_bullet_row": "occupied",
                "Metric": 10,
            }
        ],
        form_data,
    )
    specification = preview.specification
    bar = next(
        layer for layer in specification["layer"] if layer["mark"]["type"] == "bar"
    )
    category_field = bar["encoding"]["tooltip"][0]["field"]
    assert category_field == "__mcp_bullet_category_2"
    assert specification["data"]["values"][0][category_field] == "North"
    assert bar["encoding"]["y"]["field"] == "__mcp_bullet_row_1"
    assert specification["data"]["values"][0]["__mcp_bullet_row_1"] == 0
    assert "transform" not in specification


def test_bullet_duration_categories_match_chart_data_wire_in_ascii_and_vega() -> None:
    values = [
        timedelta(0),
        timedelta(microseconds=-1),
        timedelta(days=1, seconds=2, microseconds=3),
        pd.Timedelta(0),
        pd.Timedelta(-1, unit="ns"),
        pd.Timedelta("1 days 00:00:02.000003004"),
        np.timedelta64(123456789, "ns"),
        np.timedelta64("NaT"),
    ]
    expected = []
    for value in values:
        projected, reason = _chart_data_duration_text(value)
        assert reason is None
        expected.append("null" if projected is None else projected)
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Duration"],
    }
    data = [
        {"Duration": value, "Revenue": index + 1} for index, value in enumerate(values)
    ]

    vega = _generate_vega_lite_preview_from_data(data, form_data).specification
    bar = next(layer for layer in vega["layer"] if layer["mark"]["type"] == "bar")
    category_field = bar["encoding"]["tooltip"][0]["field"]
    assert [row[category_field] for row in vega["data"]["values"]] == expected
    assert [row["Duration"] for row in vega["data"]["values"]] == [
        None if value == "null" else value for value in expected
    ]
    assert bar["encoding"]["tooltip"][0]["field"] == category_field

    ascii_preview = _generate_ascii_preview_from_data(data, form_data).ascii_content
    for value in expected:
        assert value[:20] in ascii_preview


def test_bullet_duration_category_rejects_subclass_without_hooks() -> None:
    class HostileTimedelta(timedelta):
        calls = 0

        def _call(self, *_args: object) -> Any:
            type(self).calls += 1
            raise AssertionError("duration hook executed")

        __abs__ = _call
        __eq__ = _call
        __lt__ = _call
        __str__ = _call

    with pytest.raises(BulletOutputError, match="unsupported value type"):
        resolve_bullet_render_model(
            [{"Duration": HostileTimedelta(seconds=1), "Revenue": 1}],
            {"metric": "Revenue", "groupby": ["Duration"]},
        )
    assert HostileTimedelta.calls == 0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (9007199254740993, "9007199254740992"),
        (9007199254740995, "9007199254740996"),
        (Decimal("1.0000000000000001"), "1"),
        (Decimal("1.0000000000000002"), "1.0000000000000002"),
        (Decimal("1e20"), "100000000000000000000"),
        (Decimal("1e21"), "1e+21"),
        (Decimal("1e-6"), "0.000001"),
        (Decimal("1e-7"), "1e-7"),
        (Decimal("1.7976931348623157e308"), "1.7976931348623157e+308"),
        (Decimal("1.7976931348623159e308"), "Infinity"),
        (Decimal("-1e309"), "-Infinity"),
        (10**400, "Infinity"),
        (Decimal("-0"), "0"),
    ],
)
def test_bullet_number_categories_match_node_ieee754_string_semantics(
    value: int | Decimal, expected: str
) -> None:
    assert _javascript_number_string(value) == expected


@pytest.mark.parametrize(
    "value",
    [float("inf"), Decimal("NaN"), Decimal("Infinity")],
)
def test_bullet_number_categories_reject_nonfinite_source_values(value: object) -> None:
    with pytest.raises(BulletOutputError, match="non-finite"):
        resolve_bullet_render_model(
            [{"Category": value, "Revenue": 1}],
            {"metric": "Revenue", "groupby": ["Category"]},
        )


def test_bullet_nan_category_retains_shared_null_normalization() -> None:
    model = resolve_bullet_render_model(
        [{"Category": float("nan"), "Revenue": 1}],
        {"metric": "Revenue", "groupby": ["Category"]},
    )
    assert model.rows[0]["Category"] is None


def test_bullet_number_category_boundaries_flow_through_ascii_and_vega() -> None:
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Category"],
    }
    values = [
        9007199254740993,
        Decimal("1.0000000000000001"),
        Decimal("1e20"),
        Decimal("1e21"),
        Decimal("1e-7"),
        Decimal("1.7976931348623159e308"),
        Decimal("-0"),
    ]
    expected = [
        "9007199254740992",
        "1",
        "100000000000000000000",
        "1e+21",
        "1e-7",
        "Infinity",
        "0",
    ]
    data = [
        {"Category": value, "Revenue": index + 1} for index, value in enumerate(values)
    ]

    vega = _generate_vega_lite_preview_from_data(data, form_data).specification
    category_field = next(
        layer for layer in vega["layer"] if layer["mark"]["type"] == "bar"
    )["encoding"]["tooltip"][0]["field"]
    assert [row[category_field] for row in vega["data"]["values"]] == expected
    assert "transform" not in vega
    tooltip = next(layer for layer in vega["layer"] if layer["mark"]["type"] == "bar")[
        "encoding"
    ]["tooltip"]
    assert tooltip[0] == {
        "field": category_field,
        "type": "nominal",
        "title": "Category",
    }
    assert all(item.get("field") != "Category" for item in tooltip)
    # Raw normalized dimensions stay available for inspection, while every
    # category labels use the frontend-coerced derived value.
    assert vega["data"]["values"][0]["Category"] == 9007199254740993
    assert vega["data"]["values"][1]["Category"] == Decimal("1.0000000000000001")

    ascii_preview = _generate_ascii_preview_from_data(data, form_data)
    for category in ("9007199254740992", "1e+21", "1e-7", "Infinity"):
        assert category in ascii_preview.ascii_content


def test_bullet_vega_tooltip_uses_joined_derived_numeric_category() -> None:
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Large integer", "Precise decimal"],
    }
    specification = _generate_vega_lite_preview_from_data(
        [
            {
                "Large integer": 9007199254740993,
                "Precise decimal": Decimal("1.0000000000000001"),
                "Revenue": 1,
            }
        ],
        form_data,
    ).specification
    bar = next(
        layer for layer in specification["layer"] if layer["mark"]["type"] == "bar"
    )
    category_field = bar["encoding"]["tooltip"][0]["field"]

    assert specification["data"]["values"][0][category_field] == ("9007199254740992, 1")
    assert bar["encoding"]["tooltip"][0] == {
        "field": category_field,
        "type": "nominal",
        "title": "Large integer, Precise decimal",
    }
    assert "transform" not in specification


def test_bullet_temporal_category_rejects_hostile_timezone_without_hooks() -> None:
    class _HostileTimezone(tzinfo):
        calls = 0

        def utcoffset(self, _value: datetime | None) -> None:
            type(self).calls += 1
            raise AssertionError("timezone hook invoked")

        def dst(self, _value: datetime | None) -> None:
            type(self).calls += 1
            raise AssertionError("timezone hook invoked")

        def tzname(self, _value: datetime | None) -> str | None:
            type(self).calls += 1
            raise AssertionError("timezone hook invoked")

    with pytest.raises(BulletOutputError, match="unsupported timezone"):
        resolve_bullet_render_model(
            [
                {
                    "Category": datetime(2026, 9, 2, tzinfo=_HostileTimezone()),
                    "Revenue": 1,
                }
            ],
            {"metric": "Revenue", "groupby": ["Category"]},
        )
    assert _HostileTimezone.calls == 0


def test_bullet_timestamp_categories_match_chart_data_wire_and_all_previews() -> None:
    zoneinfo_tz = ZoneInfo("America/New_York")
    pytz_tz = pytz.timezone("America/New_York")
    values = [
        pd.Timestamp("2024-01-02 03:04:05.123456789"),
        pd.Timestamp("2024-01-02 03:04:05.123456789", tz="UTC"),
        pd.Timestamp("2024-01-02 08:34:05.123456789+05:30"),
        pd.Timestamp(datetime(2024, 11, 3, 1, 30, tzinfo=zoneinfo_tz, fold=0)),
        pd.Timestamp(datetime(2024, 11, 3, 1, 30, tzinfo=zoneinfo_tz, fold=1)),
        pd.Timestamp(pytz_tz.localize(datetime(2024, 11, 3, 1, 30), is_dst=True)),
        pd.Timestamp(pytz_tz.localize(datetime(2024, 11, 3, 1, 30), is_dst=False)),
        pd.Timestamp("1969-12-31 23:59:59.999999999"),
        pd.Timestamp("1970-01-01 00:00:00.000000001"),
        np.datetime64("2024-01-02", "D"),
        np.datetime64("2024-01-02T03:04:05.123456789"),
        date(2024, 1, 2),
        pd.NaT,
        np.datetime64("NaT"),
    ]
    expected = [
        "1704164645123.456",
        "1704164645123.456",
        "1704164645123.456",
        "1730611800000",
        "1730615400000",
        "1730611800000",
        "1730615400000",
        "-0.0010000000000287557",
        "0",
        "1704153600000",
        "1704164645123.456",
        "1704153600000",
        "null",
        "null",
    ]
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Category"],
    }
    data = [
        {"Category": value, "Revenue": index + 1} for index, value in enumerate(values)
    ]

    # Exact pandas Timestamp values match Superset's production serializer,
    # including its pre-epoch/sub-millisecond float behavior.
    for value in values[:9]:
        number, reason = _chart_data_temporal_number(value)
        assert reason is None
        assert number == json_int_dttm_ser(value)

    vega = _generate_vega_lite_preview_from_data(data, form_data).specification
    bar = next(layer for layer in vega["layer"] if layer["mark"]["type"] == "bar")
    category_field = bar["encoding"]["tooltip"][0]["field"]
    assert [row[category_field] for row in vega["data"]["values"]] == expected
    assert bar["encoding"]["tooltip"][0]["field"] == category_field
    assert bar["encoding"]["tooltip"][0]["title"] == "Category"
    assert "transform" not in vega

    for row, category in zip(data, expected, strict=True):
        ascii_content = _generate_ascii_preview_from_data(
            [row], form_data
        ).ascii_content
        assert category[:20] in ascii_content


@pytest.mark.parametrize("microsecond", [0, 123456])
def test_bullet_dateutil_categories_preserve_chart_data_selected_instants(
    microsecond: int,
) -> None:
    dublin = dateutil_tz.gettz("Europe/Dublin")
    new_york = dateutil_tz.gettz("America/New_York")
    assert dublin is not None
    assert new_york is not None
    dateutil_values = [
        datetime(2024, 10, 27, 1, 30, 0, microsecond, tzinfo=dublin, fold=1),
        datetime(2024, 3, 10, 2, 30, 0, 123456, tzinfo=new_york),
        datetime(2040, 7, 1, 12, 0, 0, 123456, tzinfo=new_york),
        datetime(
            2024,
            3,
            10,
            2,
            30,
            0,
            123456,
            tzinfo=dateutil_tz.tzoffset("EDT", -4 * 3600),
        ),
        datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=dateutil_tz.UTC),
    ]
    equivalent_values = [
        datetime(2024, 3, 10, 6, 30, 0, 123456, tzinfo=timezone.utc),
        pytz.timezone("America/New_York").localize(
            datetime(2024, 3, 10, 1, 30, 0, 123456), is_dst=False
        ),
        datetime(
            2024,
            3,
            10,
            1,
            30,
            0,
            123456,
            tzinfo=ZoneInfo("America/New_York"),
        ),
    ]
    pandas_values = [pd.Timestamp(value) for value in dateutil_values[:3]]
    values = [*dateutil_values, *equivalent_values, *pandas_values]
    expected_numbers = [json_int_dttm_ser(value) for value in values]
    dublin_category: str = _javascript_number_string(
        dateutil_values[0].timestamp() * 1000
    )
    expected_categories = [
        dublin_category,
        "1710052200123.456",
        "2224774800123.456",
        "1710052200123.456",
        "-0.001",
        "1710052200123.456",
        "1710052200123.456",
        "1710052200123.456",
        dublin_category,
        "1710052200123.456",
        "2224774800123.456",
    ]
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Category"],
    }
    data = [
        {"Category": value, "Revenue": index + 1} for index, value in enumerate(values)
    ]

    for value, expected_number in zip(values, expected_numbers, strict=True):
        projected, reason = _chart_data_temporal_number(value)
        assert reason is None
        assert projected == expected_number

    vega = _generate_vega_lite_preview_from_data(data, form_data).specification
    bar = next(layer for layer in vega["layer"] if layer["mark"]["type"] == "bar")
    category_field = bar["encoding"]["tooltip"][0]["field"]
    assert [row[category_field] for row in vega["data"]["values"]] == (
        expected_categories
    )
    assert bar["encoding"]["tooltip"][0]["field"] == category_field

    for row, category in zip(data, expected_categories, strict=True):
        ascii_content = _generate_ascii_preview_from_data(
            [row], form_data
        ).ascii_content
        assert category[:20] in ascii_content


def test_bullet_pandas_timestamp_rejects_hostile_timezone_without_hooks() -> None:
    class _ArmedTimezone(tzinfo):
        armed = False
        calls = 0

        def _offset(self) -> timedelta:
            type(self).calls += 1
            if self.armed:
                raise AssertionError("timezone hook invoked")
            return timedelta(hours=1)

        def utcoffset(self, _value: datetime | None) -> timedelta:
            return self._offset()

        def dst(self, _value: datetime | None) -> timedelta:
            return timedelta(0)

        def tzname(self, _value: datetime | None) -> str:
            return "armed"

    hostile_tz = _ArmedTimezone()
    value = pd.Timestamp(datetime(2024, 1, 2, tzinfo=hostile_tz))
    _ArmedTimezone.calls = 0
    _ArmedTimezone.armed = True

    with pytest.raises(BulletOutputError, match="unsupported timezone"):
        resolve_bullet_render_model(
            [{"Category": value, "Revenue": 1}],
            {"metric": "Revenue", "groupby": ["Category"]},
        )
    assert _ArmedTimezone.calls == 0


def test_bullet_categories_match_frontend_string_coercion_and_preserve_values() -> None:
    identifier = UUID("12345678-1234-5678-1234-567812345678")
    values = [
        None,
        "",
        True,
        False,
        12.0,
        12.5,
        -0.0,
        Decimal("12.00"),
        Decimal("12.50"),
        date(2026, 9, 2),
        datetime(2026, 9, 2, 3, 4, 5, tzinfo=timezone.utc),
        datetime(
            2023,
            11,
            5,
            1,
            30,
            tzinfo=ZoneInfo("America/New_York"),
            fold=0,
        ),
        datetime(
            2023,
            11,
            5,
            1,
            30,
            tzinfo=ZoneInfo("America/New_York"),
            fold=1,
        ),
        time(3, 4, 5),
        identifier,
        "null",
        "true",
        12,
    ]
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Category"],
    }
    preview = _generate_vega_lite_preview_from_data(
        [
            {"Category": value, "Revenue": index + 1}
            for index, value in enumerate(values)
        ],
        form_data,
    )
    rows = preview.specification["data"]["values"]
    categories = [row["__mcp_bullet_category"] for row in rows]
    assert categories == [
        "null",
        "",
        "true",
        "false",
        "12",
        "12.5",
        "0",
        "12",
        "12.5",
        "1788307200000",
        "1788318245000",
        "1699162200000",
        "1699165800000",
        "03:04:05",
        str(identifier),
        "null",
        "true",
        "12",
    ]
    # Null, string, boolean, integral-float, Decimal, and integer collisions
    # are intentional display labels, but their row identities remain distinct.
    assert len({row["__mcp_bullet_row"] for row in rows}) == len(rows)
    assert categories.count("null") == 2
    assert categories.count("true") == 2
    assert categories.count("12") == 3
    assert rows[0]["Category"] is None
    assert rows[2]["Category"] is True
    assert rows[4]["Category"] == 12.0
    assert rows[7]["Category"] == Decimal("12.00")
    assert rows[9]["Category"] == 1788307200000.0
    assert rows[11]["Category"] == 1699162200000.0
    assert rows[12]["Category"] == 1699165800000.0

    ascii_preview = _generate_ascii_preview_from_data(
        [{"Category": None, "Revenue": 1}, {"Category": True, "Revenue": 2}],
        form_data,
    )
    assert "null" in ascii_preview.ascii_content
    assert "true" in ascii_preview.ascii_content


def test_bullet_category_text_is_bounded_without_truncation_collisions() -> None:
    with pytest.raises(BulletOutputError, match="size limit"):
        resolve_bullet_render_model(
            [{"Category": "x" * 2001, "Revenue": 1}],
            {"metric": "Revenue", "groupby": ["Category"]},
        )


@pytest.mark.parametrize("ranges", [None, "100"])
def test_grouped_empty_bullet_has_clear_no_data_without_fabricated_category(
    ranges: str | None,
) -> None:
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Region"],
    }
    if ranges is not None:
        form_data["ranges"] = ranges
    model = resolve_bullet_render_model([], form_data)
    assert model.rows == []
    assert model.measures == []
    assert model.dimensions == ["Region"]

    vega = _generate_vega_lite_preview_from_data([], form_data)
    assert vega.specification["data"]["values"] == []
    assert vega.specification["description"] == (
        "No data available for grouped Bullet chart"
    )
    ascii_preview = _generate_ascii_preview_from_data([], form_data)
    assert ascii_preview.ascii_content == ("No data available for grouped Bullet chart")


def test_bullet_preview_applies_default_band_and_every_presentation_control() -> None:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
            dimensions=[{"name": "Region"}],
            range_labels=["Baseline", "Capacity"],
            markers=[90],
            marker_labels=["Plan"],
            marker_lines=[105],
            marker_line_labels=["Forecast"],
            y_axis_format="$,.1f",
            show_labels=True,
            show_legend=True,
        )
    )
    preview = _generate_vega_lite_preview_from_data(
        [
            {"Region": "North", "Revenue": 100},
            {"Region": "South", "Revenue": 50},
        ],
        form_data,
    )
    bullet = preview.specification["usermeta"]["bullet"]
    assert bullet["metric"] == "Revenue"
    assert bullet["dimensions"] == ["Region"]
    assert bullet["ranges"] == pytest.approx([0, 110])
    assert bullet["range_labels"] == ["Baseline", "Capacity"]
    assert bullet["markers"] == [90.0]
    assert bullet["marker_labels"] == ["Plan"]
    assert bullet["marker_lines"] == [105.0]
    assert bullet["marker_line_labels"] == ["Forecast"]
    assert bullet["y_axis_format"] == "$,.1f"
    assert bullet["show_labels"] is True
    assert bullet["show_legend"] is True
    bar = next(
        layer
        for layer in preview.specification["layer"]
        if layer["mark"]["type"] == "bar"
    )
    range_tooltip = next(
        item for item in bar["encoding"]["tooltip"] if item.get("title") == "Range"
    )
    assert preview.specification["data"]["values"][0][range_tooltip["field"]] == (
        "Capacity"
    )
    assert any(
        layer["mark"]["type"] == "text" for layer in preview.specification["layer"]
    )
    assert any(
        encoding.get("color", {}).get("legend") == {"title": None}
        for layer in preview.specification["layer"]
        if isinstance((encoding := layer.get("encoding")), dict)
    )


@pytest.mark.parametrize(
    ("measure", "ranges", "labels", "expected"),
    [
        (100, [300, 100, 200], ["High", "Low", "Mid"], "Low"),
        (120.0, [300, 100, 200], ["High", "Low", "Mid"], "Mid"),
        (Decimal("450"), [300, 100, 200], ["High", "Low", "Mid"], "> High"),
        (-5, [10, -10, 0], ["Positive", "Negative", "Zero"], "Zero"),
        (0, [10, 0], ["Positive", "Zero"], "Zero"),
        (50, [100, 200], ["", "High"], None),
        (250, [100, 200], ["Low", ""], None),
    ],
)
def test_bullet_vega_measure_tooltip_matches_frontend_containing_range(
    measure: int | float | Decimal,
    ranges: list[int],
    labels: list[str],
    expected: str | None,
) -> None:
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "ranges": ",".join(str(value) for value in ranges),
        "range_labels": ",".join(labels),
    }
    specification = _generate_vega_lite_preview_from_data(
        [{"Revenue": measure}], form_data
    ).specification
    bar = next(
        layer for layer in specification["layer"] if layer["mark"]["type"] == "bar"
    )
    range_tooltip = [
        item for item in bar["encoding"]["tooltip"] if item.get("title") == "Range"
    ]

    if expected is None:
        assert range_tooltip == []
        assert all(
            not key.startswith("__mcp_bullet_range")
            for key in specification["data"]["values"][0]
        )
    else:
        assert len(range_tooltip) == 1
        range_field = range_tooltip[0]["field"]
        assert specification["data"]["values"][0][range_field] == expected


def test_bullet_vega_range_tooltip_is_grouped_per_row_and_collision_safe() -> None:
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Region"],
        "ranges": "100,200,300",
        "range_labels": "Low,Mid,High",
    }
    rows = [
        {
            "Region": "North",
            "Revenue": 100,
            "__mcp_bullet_range": "occupied",
            "__mcp_bullet_range_1": "occupied",
        },
        {
            "Region": "South",
            "Revenue": 120,
            "__mcp_bullet_range": "occupied",
            "__mcp_bullet_range_1": "occupied",
        },
        {
            "Region": "West",
            "Revenue": 350,
            "__mcp_bullet_range": "occupied",
            "__mcp_bullet_range_1": "occupied",
        },
    ]
    specification = _generate_vega_lite_preview_from_data(rows, form_data).specification
    bar = next(
        layer for layer in specification["layer"] if layer["mark"]["type"] == "bar"
    )
    range_tooltip = next(
        item for item in bar["encoding"]["tooltip"] if item.get("title") == "Range"
    )
    range_field = range_tooltip["field"]

    assert range_field == "__mcp_bullet_range_2"
    assert [row[range_field] for row in specification["data"]["values"]] == [
        "Low",
        "Mid",
        "> High",
    ]
    assert "transform" not in specification


def test_bullet_vega_omits_range_tooltip_for_frontend_default_labels() -> None:
    specification = _generate_vega_lite_preview_from_data(
        [{"Revenue": 5}],
        {"viz_type": "bullet", "metric": "Revenue", "ranges": "10,20"},
    ).specification
    bar = next(
        layer for layer in specification["layer"] if layer["mark"]["type"] == "bar"
    )
    assert all(item.get("title") != "Range" for item in bar["encoding"]["tooltip"])


def test_bullet_vega_preview_honors_range_colors() -> None:
    """The MCP preview must match what Explore actually renders for the
    saved chart: a custom `range_colors` entry wins over the default
    categorical legend ramp, same as Bullet/transformProps.ts."""
    specification = _generate_vega_lite_preview_from_data(
        [{"Revenue": 75}],
        {
            "viz_type": "bullet",
            "metric": "Revenue",
            "ranges": "50,100",
            "range_colors": ["#ff0000", "#00ff00"],
        },
    ).specification
    range_layers = [
        layer for layer in specification["layer"] if layer["mark"]["type"] == "rect"
    ]
    assert len(range_layers) == 2
    # Ranges are drawn largest-threshold-first (descending), so the first
    # layer is the "up to 100" band and the second is "up to 50".
    assert range_layers[0]["encoding"]["color"]["scale"]["range"] == ["#00ff00"]
    assert range_layers[1]["encoding"]["color"]["scale"]["range"] == ["#ff0000"]
    # The custom color rides on the same legend-bearing `datum` encoding an
    # uncolored range uses, never a fixed `value` that would skip the legend.
    for layer in range_layers:
        color = layer["encoding"]["color"]
        assert "value" not in color
        assert color["scale"]["domain"] == [color["datum"]]


def test_bullet_vega_preview_paints_custom_range_colors_at_full_strength() -> None:
    """Explore paints a custom `range_colors` band opaque, so the preview
    must not fade it with the faint ramp used for the default colors."""
    specification = _generate_vega_lite_preview_from_data(
        [{"Revenue": 75}],
        {
            "viz_type": "bullet",
            "metric": "Revenue",
            "ranges": "50,100",
            "range_colors": ["#000000", ""],
        },
    ).specification
    range_layers = [
        layer for layer in specification["layer"] if layer["mark"]["type"] == "rect"
    ]
    # Drawn largest-threshold-first: the uncolored "up to 100" band keeps the
    # faint default ramp, the custom black "up to 50" band is opaque.
    assert range_layers[0]["mark"]["opacity"] < 1
    assert range_layers[1]["mark"]["opacity"] == 1


def test_bullet_vega_preview_ignores_range_colors_without_ranges() -> None:
    """Hidden `range_colors` left over from cleared Ranges must not tint the
    synthesized band, matching Explore."""
    specification = _generate_vega_lite_preview_from_data(
        [{"Revenue": 100}],
        {
            "viz_type": "bullet",
            "metric": "Revenue",
            "ranges": "",
            "range_colors": ["#ff0000", "#00ff00"],
        },
    ).specification
    range_layers = [
        layer for layer in specification["layer"] if layer["mark"]["type"] == "rect"
    ]
    assert range_layers
    for layer in range_layers:
        assert "scale" not in layer["encoding"]["color"]


def test_bullet_vega_preview_custom_range_colors_keep_legend_entries() -> None:
    """A custom `range_colors` entry must not cost the range its legend
    entry: with `show_legend` on, every range still carries the same legend
    config as the metric bar and an uncolored range would."""
    specification = _generate_vega_lite_preview_from_data(
        [{"Revenue": 75}],
        {
            "viz_type": "bullet",
            "metric": "Revenue",
            "ranges": "50,100",
            "range_labels": "Low,High",
            "show_legend": True,
            "range_colors": ["#ff0000", "#00ff00"],
        },
    ).specification
    range_layers = [
        layer for layer in specification["layer"] if layer["mark"]["type"] == "rect"
    ]
    bar_layer = next(
        layer for layer in specification["layer"] if layer["mark"]["type"] == "bar"
    )
    assert bar_layer["encoding"]["color"]["legend"] == {"title": None}
    assert [layer["encoding"]["color"]["datum"] for layer in range_layers] == [
        "High: ≤ 100",
        "Low: ≤ 50",
    ]
    for layer in range_layers:
        assert layer["encoding"]["color"]["legend"] == {"title": None}


def test_bullet_vega_preview_falls_back_to_legend_color_without_range_colors() -> None:
    """No `range_colors` at all must preview identically to before this
    control existed: the default categorical legend-based color encoding."""
    specification = _generate_vega_lite_preview_from_data(
        [{"Revenue": 75}],
        {"viz_type": "bullet", "metric": "Revenue", "ranges": "50,100"},
    ).specification
    range_layers = [
        layer for layer in specification["layer"] if layer["mark"]["type"] == "rect"
    ]
    assert len(range_layers) == 2
    for layer in range_layers:
        assert "datum" in layer["encoding"]["color"]
        assert "value" not in layer["encoding"]["color"]


def test_bullet_vega_empty_range_tooltip_matches_grouping_semantics() -> None:
    presentation = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "ranges": "-1,1",
        "range_labels": "Negative,Positive",
    }
    ungrouped = _generate_vega_lite_preview_from_data([], presentation).specification
    grouped = _generate_vega_lite_preview_from_data(
        [], {**presentation, "groupby": ["Region"]}
    ).specification
    ungrouped_bar = next(
        layer for layer in ungrouped["layer"] if layer["mark"]["type"] == "bar"
    )
    grouped_bar = next(
        layer for layer in grouped["layer"] if layer["mark"]["type"] == "bar"
    )

    range_tooltip = next(
        item
        for item in ungrouped_bar["encoding"]["tooltip"]
        if item.get("title") == "Range"
    )
    assert ungrouped["data"]["values"][0][range_tooltip["field"]] == "Positive"
    assert all(
        item.get("title") != "Range" for item in grouped_bar["encoding"]["tooltip"]
    )
    assert grouped["data"]["values"] == []


def test_bullet_ascii_uses_shared_roles_labels_and_format() -> None:
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
            dimensions=[{"name": "Region"}],
            ranges=[100],
            range_labels=["Healthy"],
            markers=[80],
            marker_labels=["Plan"],
            marker_lines=[90],
            marker_line_labels=["Forecast"],
            y_axis_format="$,.0f",
            show_legend=True,
        )
    )
    preview = _generate_ascii_preview_from_data(
        [{"Region": "North", "Revenue": "75"}], form_data
    )
    assert "North" in preview.ascii_content
    assert "$75" in preview.ascii_content
    assert "Healthy" in preview.ascii_content
    assert "Plan" in preview.ascii_content
    assert "Forecast" in preview.ascii_content


@pytest.mark.parametrize("show_labels", [False, True])
def test_bullet_marker_line_labels_ignore_show_labels_like_frontend(
    show_labels: bool,
) -> None:
    config = BulletChartConfig(
        metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
        marker_lines=[90, 110],
        marker_line_labels=["Plan", "Stretch"],
        show_labels=show_labels,
    )
    form_data = map_bullet_config(config)
    round_trip = map_bullet_config(BulletChartConfig.model_validate(form_data))
    assert round_trip["marker_lines"] == "90,110"
    assert round_trip["marker_line_labels"] == "Plan,Stretch"

    vega = _generate_vega_lite_preview_from_data(
        [{"Revenue": 100}], form_data
    ).specification
    visible_text = [
        layer["encoding"]["text"]["value"]
        for layer in vega["layer"]
        if layer["mark"]["type"] == "text"
        and layer.get("encoding", {}).get("text", {}).get("value")
        in {"Plan", "Stretch"}
    ]
    assert visible_text == ["Plan", "Stretch"]

    ascii_preview = _generate_ascii_preview_from_data([{"Revenue": 100}], form_data)
    assert ascii_preview.ascii_content.count("line Plan") == 1
    assert ascii_preview.ascii_content.count("line Stretch") == 1


def test_bullet_unsaved_preview_handles_empty_and_error_results() -> None:
    dataset = SimpleNamespace(id=7)
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = {"queries": []}
    with (
        patch("superset.extensions.db.session.get", return_value=dataset),
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result = generate_preview_from_form_data(
            {"viz_type": "bullet", "metric": "count"}, 7, "table"
        )
    assert isinstance(result, ChartError)
    assert result.error_type == "UnsupportedFormat"


def test_bullet_unsaved_preview_rejects_embedded_query_error() -> None:
    dataset = SimpleNamespace(id=7)
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = {
        "queries": [{"status": "error", "error": "metric failed"}]
    }
    with (
        patch("superset.extensions.db.session.get", return_value=dataset),
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result = generate_preview_from_form_data(
            {"viz_type": "bullet", "metric": "count"}, 7, "vega_lite"
        )
    assert isinstance(result, ChartError)
    assert result.error_type == "QueryError"
    assert "metric failed" in result.error


def _unsaved_bullet_result_with_result(
    result: object, form_data: dict[str, Any] | None = None, format_: str = "vega_lite"
) -> ChartError | ASCIIPreview | VegaLitePreview:
    dataset = SimpleNamespace(id=7)
    factory = MagicMock()
    factory.create.return_value = MagicMock()
    command = MagicMock()
    command.run.return_value = result
    with (
        patch("superset.extensions.db.session.get", return_value=dataset),
        patch(
            "superset.common.query_context_factory.QueryContextFactory",
            return_value=factory,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        preview = generate_preview_from_form_data(
            form_data or {"viz_type": "bullet", "metric": "Revenue"}, 7, format_
        )
    assert isinstance(preview, (ChartError, ASCIIPreview, VegaLitePreview))
    return preview


def _unsaved_bullet_preview_with_result(result: object) -> ChartError:
    preview = _unsaved_bullet_result_with_result(result)
    assert isinstance(preview, ChartError)
    return preview


@pytest.mark.parametrize("envelope", _MALFORMED_QUERY_ENVELOPES)
def test_bullet_unsaved_preview_structures_malformed_envelopes(
    envelope: object,
) -> None:
    preview = _unsaved_bullet_preview_with_result(envelope)
    assert preview.error_type == "InvalidQueryResult"


def test_bullet_unsaved_preview_structures_oversized_numeric_output() -> None:
    preview = _unsaved_bullet_preview_with_result(
        {"queries": [{"data": [{"Revenue": 10**10000}]}]}
    )
    assert preview.error_type == "InvalidQueryResult"


def test_bullet_empty_saved_and_unsaved_vega_use_same_no_data_contract() -> None:
    envelope: dict[str, Any] = {"queries": [{"data": []}]}
    unsaved = _unsaved_bullet_result_with_result(envelope)
    saved = _saved_bullet_result_with_result(envelope, "vega_lite")
    assert isinstance(unsaved, VegaLitePreview)
    assert isinstance(saved, VegaLitePreview)
    for preview in (unsaved, saved):
        assert preview.specification["data"]["values"] == [
            {"Revenue": 0.0, "__mcp_bullet_category": "", "__mcp_bullet_row": 0}
        ]
        assert preview.specification["usermeta"]["bullet"]["ranges"] == [0.0, 0.0]

    chart = SimpleNamespace(
        id=9,
        params=__import__("json").dumps(
            {"viz_type": "bullet", "metric": "SavedRevenue"}
        ),
        viz_type="bullet",
        slice_name="Saved Bullet",
    )
    strategy = VegaLitePreviewStrategy(
        chart, GetChartPreviewRequest(identifier=9, format="vega_lite")
    )
    specification = strategy._create_vega_lite_spec([])
    assert specification["data"]["values"] == [
        {"SavedRevenue": 0.0, "__mcp_bullet_category": "", "__mcp_bullet_row": 0}
    ]


def _saved_bullet_result_with_result(
    result: object,
    format_: str,
    form_data: dict[str, Any] | None = None,
) -> ChartError | ASCIIPreview | VegaLitePreview:
    form_data = form_data or {"viz_type": "bullet", "metric": "Revenue"}
    chart = SimpleNamespace(
        id=9,
        params=__import__("json").dumps(form_data),
        viz_type="bullet",
        slice_name="Saved Bullet",
        datasource_id=7,
        datasource_type="table",
    )
    request = GetChartPreviewRequest(identifier=9, format=format_)
    strategy = (
        ASCIIPreviewStrategy(chart, request)
        if format_ == "ascii"
        else VegaLitePreviewStrategy(chart, request)
    )
    command = MagicMock()
    command.run.return_value = result
    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "build_query_context_from_form_data",
            return_value=MagicMock(),
        ),
        patch.object(strategy, "_authorize_guest_query"),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        preview = strategy.generate()
    assert isinstance(preview, (ChartError, ASCIIPreview, VegaLitePreview))
    return preview


def _saved_bullet_preview_with_result(result: object, format_: str) -> ChartError:
    preview = _saved_bullet_result_with_result(result, format_)
    assert isinstance(preview, ChartError)
    return preview


@pytest.mark.parametrize("message", ["short\ud800error", "é\ud800中" * 2000])
def test_bullet_query_paths_replacement_sanitize_surrogate_errors(
    message: str,
) -> None:
    envelope = {"error": message}
    compiled = _compile_bullet_with_result(envelope)
    unsaved = _unsaved_bullet_preview_with_result(envelope)
    saved = _saved_bullet_preview_with_result(envelope, "ascii")

    assert "\ud800" not in (compiled.error or "")
    assert "\ud800" not in unsaved.error
    assert "\ud800" not in saved.error
    assert len((compiled.error or "").encode("utf-8")) <= 2100
    assert len(unsaved.error.encode("utf-8")) <= 2100
    assert len(saved.error.encode("utf-8")) <= 2100


@pytest.mark.parametrize("format_", ["ascii", "vega_lite"])
@pytest.mark.parametrize("envelope", _MALFORMED_QUERY_ENVELOPES)
def test_bullet_saved_preview_structures_malformed_envelopes(
    envelope: object, format_: str
) -> None:
    preview = _saved_bullet_preview_with_result(envelope, format_)
    assert preview.error_type == "InvalidQueryResult"


@pytest.mark.parametrize("format_", ["ascii", "vega_lite"])
def test_bullet_saved_preview_structures_oversized_numeric_output(format_: str) -> None:
    preview = _saved_bullet_preview_with_result(
        {"queries": [{"data": [{"Revenue": 10**10000}]}]}, format_
    )
    assert preview.error_type == "InvalidQueryResult"


@pytest.mark.parametrize(
    "value",
    [
        _OutputHostileInt(12),
        _OutputHostileFloat(12.5),
        _OutputHostileStr("12.5"),
        _OutputHostileDecimal("12.5"),
    ],
    ids=["int-subclass", "float-subclass", "str-subclass", "decimal-subclass"],
)
def test_bullet_output_rejects_scalar_subclasses_on_every_query_path(
    value: object,
) -> None:
    envelope = {"queries": [{"data": [{"Revenue": value}]}]}
    compiled = _compile_bullet_with_result(envelope)
    unsaved = _unsaved_bullet_preview_with_result(envelope)
    saved = _saved_bullet_preview_with_result(envelope, "vega_lite")

    assert compiled.success is False
    assert compiled.error_code == "CHART_COMPILE_FAILED"
    assert unsaved.error_type == saved.error_type == "InvalidQueryResult"
    assert len((compiled.error or "").encode("utf-8")) <= 2000
    assert len(unsaved.error.encode("utf-8")) <= 2000
    assert len(saved.error.encode("utf-8")) <= 2000


@pytest.mark.parametrize(
    "value",
    [_OutputSafeIntEnum.VALUE, _OutputSafeStrEnum.VALUE],
    ids=["int-enum", "str-enum"],
)
def test_bullet_output_uses_enum_backing_without_conversion(value: object) -> None:
    model = resolve_bullet_render_model([{"Revenue": value}], {"metric": "Revenue"})
    assert model.measures == [12.0 if isinstance(value, IntEnum) else 12.5]


def test_bullet_dimension_rejects_custom_values_without_string_conversion() -> None:
    class HostileDimension:
        __repr__ = _reject_scalar_conversion
        __str__ = _reject_scalar_conversion

    with pytest.raises(BulletOutputError, match="unsupported value type"):
        resolve_bullet_render_model(
            [{"Region": HostileDimension(), "Revenue": 12}],
            {"metric": "Revenue", "groupby": ["Region"]},
        )


def test_bullet_rejects_dict_subclass_rows_without_invoking_overrides() -> None:
    class HostileRow(dict[str, object]):
        __contains__ = _reject_scalar_conversion
        __getitem__ = _reject_scalar_conversion
        __iter__ = _reject_scalar_conversion
        __len__ = _reject_scalar_conversion

    envelope = {"queries": [{"data": [HostileRow(Revenue=12)]}]}
    assert _compile_bullet_with_result(envelope).error_code == "CHART_COMPILE_FAILED"
    assert _unsaved_bullet_preview_with_result(envelope).error_type == (
        "InvalidQueryResult"
    )


def test_bullet_saved_table_preview_is_explicitly_unsupported() -> None:
    chart = SimpleNamespace(
        id=9,
        params=__import__("json").dumps(
            {"viz_type": "bullet", "metric": "SavedRevenue"}
        ),
        viz_type="bullet",
        slice_name="Saved Bullet",
    )
    result = TablePreviewStrategy(
        chart, GetChartPreviewRequest(identifier=9, format="table")
    ).generate()
    assert isinstance(result, ChartError)
    assert result.error_type == "UnsupportedFormat"


def test_bullet_capabilities_match_implemented_preview_and_data_roles() -> None:
    ungrouped = BulletChartConfig(metric=_simple_metric())
    grouped = BulletChartConfig(
        metric=_simple_metric(), dimensions=[{"name": "Region"}]
    )
    assert analyze_chart_capabilities("bullet", ungrouped).model_dump() == {
        "supports_interaction": True,
        "supports_real_time": False,
        "supports_drill_down": False,
        "supports_export": True,
        "optimal_formats": ["url", "vega_lite", "ascii"],
        "data_types": ["metric"],
    }
    assert analyze_chart_capabilities("bullet", grouped).data_types == [
        "metric",
        "categorical",
    ]


def test_bullet_saved_preview_uses_native_roles_aliases_and_overlays() -> None:
    form_data = {
        "viz_type": "bullet",
        "metric": {
            "aggregate": "SUM",
            "column": {"column_name": "revenue_amount"},
            "expressionType": "SIMPLE",
            "label": "Total Revenue",
        },
        "groupby": ["Region", "Team"],
        "ranges": "100,250",
        "markers": "200",
        "marker_lines": "225",
    }
    chart = SimpleNamespace(
        id=9,
        params=__import__("json").dumps(form_data),
        viz_type="bullet",
        slice_name="Saved Bullet",
    )
    strategy = VegaLitePreviewStrategy(
        chart,
        GetChartPreviewRequest(identifier=9, format="vega_lite"),
    )
    specification = strategy._create_vega_lite_spec(
        [{"Region": "North", "Team": "Blue", "Total Revenue": 123}]
    )

    assert specification["data"]["values"][0]["__mcp_bullet_category"] == (
        "North, Blue"
    )
    assert "transform" not in specification
    bar_layer = next(
        layer for layer in specification["layer"] if layer["mark"]["type"] == "bar"
    )
    assert bar_layer["encoding"]["x"]["field"] == "Total Revenue"
    assert bar_layer["encoding"]["y"]["field"] == "__mcp_bullet_row"
    range_layers = [
        layer for layer in specification["layer"] if layer["mark"]["type"] == "rect"
    ]
    assert range_layers
    assert all(
        layer["encoding"]["y"] == bar_layer["encoding"]["y"] for layer in range_layers
    )
    assert {layer["mark"]["type"] for layer in specification["layer"]} == {
        "rect",
        "bar",
        "point",
        "rule",
        "text",
    }


def test_bullet_saved_sql_metric_without_label_uses_expression_result_field() -> None:
    expression = "SUM(revenue) / COUNT(*)"
    preview = _generate_vega_lite_preview_from_data(
        [{"Region": "North", expression: 12.5}],
        {
            "viz_type": "bullet",
            "metric": {
                "expressionType": "SQL",
                "sqlExpression": expression,
            },
            "groupby": ["Region"],
            "ranges": "10,20",
        },
    )

    bar = next(
        layer
        for layer in preview.specification["layer"]
        if layer["mark"]["type"] == "bar"
    )
    assert bar["encoding"]["x"]["field"] == expression


def test_bullet_update_paths_preserve_omitted_native_state() -> None:
    existing = {
        "viz_type": "bullet",
        "metric": "old_metric",
        "groupby": ["Region"],
        "ranges": "10,20",
        "markers": "15",
        "show_labels": True,
        "show_legend": True,
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "Status",
                "operator": "==",
                "comparator": "Active",
            }
        ],
    }
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    request = UpdateChartRequest(
        identifier=9,
        config=BulletChartConfig(metric=_simple_metric("NewRevenue")),
        generate_preview=False,
    )
    payload = _build_update_payload(request, chart, request.config)
    assert isinstance(payload, dict)
    persisted = __import__("json").loads(payload["params"])
    assert persisted["metric"]["column"]["column_name"] == "NewRevenue"
    assert persisted["groupby"] == ["Region"]
    assert persisted["ranges"] == "10,20"
    assert persisted["markers"] == "15"
    assert persisted["show_labels"] is True
    assert persisted["adhoc_filters"] == existing["adhoc_filters"]

    preview = _build_preview_form_data(request, chart, request.config)
    assert isinstance(preview, dict)
    assert preview["ranges"] == "10,20"
    assert preview["show_legend"] is True


def test_bullet_update_paths_honor_explicit_clear_and_false() -> None:
    existing = {
        "viz_type": "bullet",
        "metric": "old_metric",
        "groupby": ["Region"],
        "ranges": "10,20",
        "show_labels": True,
        "adhoc_filters": [{"subject": "Status"}],
    }
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    config = BulletChartConfig(
        metric=_simple_metric(),
        dimensions=[],
        filters=[],
        ranges=[],
        show_labels=False,
    )
    request = UpdateChartRequest(identifier=9, config=config, generate_preview=False)
    payload = _build_update_payload(request, chart, config)
    assert isinstance(payload, dict)
    persisted = __import__("json").loads(payload["params"])
    assert persisted["groupby"] == []
    assert persisted["ranges"] == ""
    assert persisted["show_labels"] is False
    assert persisted["adhoc_filters"] == []


def _saved_bullet_with_filters() -> dict[str, object]:
    return {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "groupby": ["Region"],
        "time_range": "Last year",
        MCP_DASHBOARD_TIME_FILTER_SUBJECT: "OrderDate",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "Status",
                "operator": "==",
                "comparator": "Active",
            },
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "OrderDate",
                "operator": "TEMPORAL_RANGE",
                "comparator": "Last year",
            },
        ],
    }


def _saved_bullet_with_opaque_filters() -> dict[str, object]:
    return {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "groupby": ["Region"],
        MCP_DASHBOARD_TIME_FILTER_SUBJECT: "OrderDate",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SQL",
                "sqlExpression": "Status = 'Active'  ",
            },
            {
                "clause": "HAVING",
                "expressionType": "SIMPLE",
                "subject": "SavedRevenue",
                "operator": ">",
                "comparator": 100,
            },
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "OrderDate",
                "operator": "TEMPORAL_RANGE",
                "comparator": "No filter",
            },
        ],
    }


@pytest.mark.parametrize("binding_index", [0, 1, 2, None])
@pytest.mark.parametrize("preview_first", [False, True])
def test_bullet_omitted_filters_preserve_exact_native_sequence_at_every_position(
    binding_index: int | None, preview_first: bool
) -> None:
    opaque = _saved_bullet_with_opaque_filters()
    raw_filters = opaque["adhoc_filters"]
    assert isinstance(raw_filters, list)
    filters = list(raw_filters)
    binding = filters.pop()
    if binding_index is not None:
        filters.insert(binding_index, binding)
    existing = {**opaque, "adhoc_filters": filters}
    if binding_index is None:
        existing.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    config = BulletChartConfig(metric=_simple_metric("Revenue"))
    request = UpdateChartRequest(identifier=9, config=config)
    with patch(
        "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
        return_value=_orm_dataset(),
    ):
        if preview_first:
            merged = _build_preview_form_data(request, chart, config)
            assert isinstance(merged, dict)
        else:
            payload = _build_update_payload(request, chart, config)
            assert isinstance(payload, dict)
            merged = __import__("json").loads(payload["params"])

    assert merged["adhoc_filters"] == filters

    cached = map_config_to_form_data(config, dataset_id=7)
    merge_update_form_data(existing, cached, config)
    assert cached["adhoc_filters"] == filters


def test_bullet_temporal_binding_override_replaces_in_place() -> None:
    existing = _saved_bullet_with_opaque_filters()
    raw_filters = existing["adhoc_filters"]
    assert isinstance(raw_filters, list)
    filters = list(raw_filters)
    binding = filters.pop()
    filters.insert(1, binding)
    existing["adhoc_filters"] = filters
    config = BulletChartConfig(
        metric=_simple_metric(),
        temporal_column="EventDate",
        time_range="Last 30 days",
    )
    with patch(
        "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, dataset_id=7)
    merge_update_form_data(existing, mapped, config)

    assert mapped["adhoc_filters"][0] == filters[0]
    assert mapped["adhoc_filters"][2] == filters[2]
    assert mapped["adhoc_filters"][1]["subject"] == "EventDate"
    assert mapped["adhoc_filters"][1]["comparator"] == "Last 30 days"


@pytest.mark.parametrize(
    ("time_range", "expected_comparator"),
    [("Last 30 days", "Last 30 days"), (None, "No filter")],
)
@pytest.mark.parametrize("path", ["immediate", "preview_first", "cached"])
def test_bullet_time_range_only_updates_saved_subject_on_every_update_path(
    time_range: str | None, expected_comparator: str, path: str
) -> None:
    existing = _saved_bullet_with_filters()
    existing[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = "EventDate"
    existing_filters = existing["adhoc_filters"]
    assert isinstance(existing_filters, list)
    existing_filters[1] = {**existing_filters[1], "subject": "EventDate"}
    config = BulletChartConfig(metric=_simple_metric(), time_range=time_range)
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    request = UpdateChartRequest(identifier=9, config=config)

    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        if path == "immediate":
            payload = _build_update_payload(request, chart, config)
            assert isinstance(payload, dict)
            merged = __import__("json").loads(payload["params"])
        elif path == "preview_first":
            result = _build_preview_form_data(request, chart, config)
            assert isinstance(result, dict)
            merged = result
        else:
            merged = map_config_to_form_data(config, dataset_id=7)
            merge_update_form_data(existing, merged, config)

    assert merged[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "EventDate"
    assert [item["subject"] for item in merged["adhoc_filters"]] == [
        "Status",
        "EventDate",
    ]
    assert merged["adhoc_filters"][1]["comparator"] == expected_comparator


@pytest.mark.parametrize(
    ("time_range", "expected_comparator"),
    [("Last month", "Last month"), (None, "No filter")],
)
@pytest.mark.parametrize("path", ["immediate", "preview_first", "cached"])
def test_bullet_range_only_update_adopts_single_unmarked_native_binding(
    time_range: str | None, expected_comparator: str, path: str
) -> None:
    # Explore saved the time filter on a non-main column with no MCP marker.
    existing = _saved_bullet_with_filters()
    existing.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    existing_filters = existing["adhoc_filters"]
    assert isinstance(existing_filters, list)
    existing_filters[1] = {**existing_filters[1], "subject": "EventDate"}
    config = BulletChartConfig(metric=_simple_metric(), time_range=time_range)
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    request = UpdateChartRequest(identifier=9, config=config)

    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        if path == "immediate":
            payload = _build_update_payload(request, chart, config)
            assert isinstance(payload, dict)
            merged = __import__("json").loads(payload["params"])
        elif path == "preview_first":
            result = _build_preview_form_data(request, chart, config)
            assert isinstance(result, dict)
            merged = result
        else:
            merged = map_config_to_form_data(config, dataset_id=7)
            merge_update_form_data(existing, merged, config)

    assert merged[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "EventDate"
    assert [item["subject"] for item in merged["adhoc_filters"]] == [
        "Status",
        "EventDate",
    ]
    assert merged["adhoc_filters"][1]["comparator"] == expected_comparator


def test_bullet_range_only_update_keeps_several_unmarked_native_bindings() -> None:
    # Several unmarked native ranges are ambiguous, so none is adopted: the
    # saved predicates stay untouched and the dataset-default binding is added.
    existing = _saved_bullet_with_filters()
    existing.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    filters = existing["adhoc_filters"]
    assert isinstance(filters, list)
    filters[1] = {**filters[1], "subject": "EventDate"}
    filters.append({**filters[1], "comparator": "Last week"})
    saved = [dict(filter_) for filter_ in filters]
    config = BulletChartConfig(metric=_simple_metric(), time_range="Last month")
    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        mapped = map_config_to_form_data(config, dataset_id=7)
    merge_update_form_data(existing, mapped, config)

    assert mapped["adhoc_filters"][:3] == saved
    assert mapped["adhoc_filters"][3]["subject"] == "OrderDate"
    assert mapped["adhoc_filters"][3]["comparator"] == "Last month"
    assert mapped[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "OrderDate"


def test_bullet_subject_only_update_preserves_saved_active_range() -> None:
    existing = _saved_bullet_with_filters()
    config = BulletChartConfig(metric=_simple_metric(), temporal_column="EventDate")
    with patch(
        "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, dataset_id=7)
    merge_update_form_data(existing, mapped, config)
    assert mapped[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "EventDate"
    assert mapped["adhoc_filters"][1]["subject"] == "EventDate"
    assert mapped["adhoc_filters"][1]["comparator"] == "Last year"


def test_bullet_rejects_ambiguous_provenance_subject_operator_matches() -> None:
    existing = _saved_bullet_with_filters()
    filters = existing["adhoc_filters"]
    assert isinstance(filters, list)
    filters.append({**filters[1], "comparator": "Last month"})
    config = BulletChartConfig(metric=_simple_metric())
    with pytest.raises(ValueError, match="must match exactly one"):
        merge_update_form_data(existing, map_bullet_config(config), config)

    with pytest.raises(ValidationError, match="must match exactly one"):
        BulletChartConfig.model_validate(existing)


def test_bullet_omitted_filters_preserve_missing_native_filter_key() -> None:
    existing = {"viz_type": "bullet", "metric": "SavedRevenue"}
    config = BulletChartConfig(metric=_simple_metric())
    mapped = {
        "viz_type": "bullet",
        "metric": "new",
        MCP_DASHBOARD_TIME_FILTER_SUBJECT: "OrderDate",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "OrderDate",
                "operator": "TEMPORAL_RANGE",
                "comparator": "No filter",
            }
        ],
    }

    merge_update_form_data(existing, mapped, config)

    assert "adhoc_filters" not in mapped
    assert MCP_DASHBOARD_TIME_FILTER_SUBJECT not in mapped


@pytest.mark.parametrize("preview_first", [False, True])
def test_bullet_update_paths_preserve_opaque_filters_byte_for_byte(
    preview_first: bool,
) -> None:
    existing = _saved_bullet_with_opaque_filters()
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    config = BulletChartConfig(metric=_simple_metric("Revenue"))
    request = UpdateChartRequest(identifier=9, config=config)
    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        if preview_first:
            merged = _build_preview_form_data(request, chart, config)
            assert isinstance(merged, dict)
        else:
            payload = _build_update_payload(request, chart, config)
            assert isinstance(payload, dict)
            merged = __import__("json").loads(payload["params"])

    assert merged["adhoc_filters"] == existing["adhoc_filters"]
    assert validate_merged_bullet_form_data(merged, config) is not None


@pytest.mark.parametrize("preview_first", [False, True])
def test_bullet_update_from_other_viz_ignores_preserved_unmodeled_keys(
    preview_first: bool,
) -> None:
    """Registry-preserved presentation/time keys are not typed Bullet input."""
    existing = {
        "viz_type": "pie",
        "datasource": "7__table",
        "metric": "count",
        "groupby": ["region"],
        "color_scheme": "bnbColors",
        "number_format": ",d",
        "legendOrientation": "top",
        "date_format": "smart_date",
        "currency_format": {"symbol": "USD", "symbolPosition": "prefix"},
        "linear_color_scheme": "blue_white_yellow",
        "time_grain_sqla": "P1D",
        "url_params": {},
        "slice_id": 9,
    }
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Pie",
        params=__import__("json").dumps(existing),
    )
    config = BulletChartConfig(metric=_simple_metric("Revenue"))
    request = UpdateChartRequest(identifier=9, config=config)
    with patch(
        "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
        return_value=_orm_dataset(),
    ):
        if preview_first:
            merged = _build_preview_form_data(request, chart, config)
            assert isinstance(merged, dict)
        else:
            payload = _build_update_payload(request, chart, config)
            assert isinstance(payload, dict)
            merged = __import__("json").loads(payload["params"])

    assert merged["color_scheme"] == "bnbColors"
    assert merged["legendOrientation"] == "top"
    validated = validate_merged_bullet_form_data(merged, config)
    assert validated is not None
    assert validated.metric.name == "Revenue"
    # Unrelated typos remain rejected rather than silently dropped.
    with pytest.raises(ValidationError, match="Unknown field 'colour_scheme'"):
        validate_merged_bullet_form_data({**merged, "colour_scheme": "x"}, config)


def test_bullet_filter_provenance_keeps_strict_replacement_validation() -> None:
    existing = _saved_bullet_with_opaque_filters()
    config = BulletChartConfig(metric=_simple_metric(), filters=[])
    mapped = map_bullet_config(config)
    merge_update_form_data(existing, mapped, config)
    assert mapped["adhoc_filters"] == []

    # A native SQL filter cannot masquerade as an explicitly supplied typed
    # replacement: only omitted, provenance-preserved filters get that path.
    existing_filters = existing["adhoc_filters"]
    assert isinstance(existing_filters, list)
    mapped["adhoc_filters"] = [existing_filters[0]]
    with pytest.raises(ValidationError, match="expressionType='SIMPLE'"):
        validate_merged_bullet_form_data(mapped, config)


@pytest.mark.parametrize("preview_first", [False, True])
def test_bullet_saved_update_paths_preserve_omitted_user_filters_with_binding(
    preview_first: bool,
) -> None:
    existing = _saved_bullet_with_filters()
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    config = BulletChartConfig(metric=_simple_metric("Revenue"))
    request = UpdateChartRequest(identifier=9, config=config)
    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        if preview_first:
            merged = _build_preview_form_data(request, chart, config)
            assert isinstance(merged, dict)
        else:
            payload = _build_update_payload(request, chart, config)
            assert isinstance(payload, dict)
            merged = __import__("json").loads(payload["params"])

    assert merged["adhoc_filters"] == existing["adhoc_filters"]
    assert merged[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "OrderDate"


@pytest.mark.parametrize(
    ("filters", "expected_subjects"),
    [
        ([], []),
        (
            [{"column": "Status", "op": "=", "value": "Inactive"}],
            ["Status", "OrderDate"],
        ),
    ],
)
def test_bullet_filter_clear_and_replacement_are_authoritative(
    filters: list[dict[str, object]], expected_subjects: list[str]
) -> None:
    existing = _saved_bullet_with_filters()
    config = BulletChartConfig(metric=_simple_metric("Revenue"), filters=filters)
    mapped: dict[str, Any] = {"viz_type": "bullet", "metric": "new"}
    if filters:
        mapped["adhoc_filters"] = [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "Status",
                "operator": "==",
                "comparator": "Inactive",
            }
        ]
    merge_update_form_data(existing, mapped, config)
    assert [item["subject"] for item in mapped["adhoc_filters"]] == expected_subjects


def test_bullet_temporal_override_replaces_only_provenanced_binding() -> None:
    existing = _saved_bullet_with_filters()
    config = BulletChartConfig(
        metric=_simple_metric("Revenue"),
        temporal_column="EventDate",
        time_range="Last 30 days",
    )
    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        mapped = map_config_to_form_data(config, dataset_id=7)
    merge_update_form_data(existing, mapped, config)
    assert [item["subject"] for item in mapped["adhoc_filters"]] == [
        "Status",
        "EventDate",
    ]
    assert mapped["adhoc_filters"][1]["comparator"] == "Last 30 days"
    assert mapped[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "EventDate"


@pytest.mark.parametrize("path", ["immediate", "preview_first", "cached"])
def test_bullet_filter_only_update_ignores_mapper_temporal_fallback(path: str) -> None:
    existing = _saved_bullet_with_filters()
    config = BulletChartConfig(
        metric=_simple_metric(),
        filters=[{"column": "Status", "op": "=", "value": "Inactive"}],
    )
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    request = UpdateChartRequest(identifier=9, config=config)
    dataset = _orm_dataset()
    dataset.main_dttm_col = "EventDate"
    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=dataset,
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        if path == "immediate":
            payload = _build_update_payload(request, chart, config)
            assert isinstance(payload, dict)
            merged = __import__("json").loads(payload["params"])
        elif path == "preview_first":
            result = _build_preview_form_data(request, chart, config)
            assert isinstance(result, dict)
            merged = result
        else:
            merged = map_config_to_form_data(config, dataset_id=7)
            merge_update_form_data(existing, merged, config)

    assert merged[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "OrderDate"
    assert [filter_["subject"] for filter_ in merged["adhoc_filters"]] == [
        "Status",
        "OrderDate",
    ]
    assert merged["adhoc_filters"][1]["comparator"] == "Last year"


def test_xy_native_axis_change_replaces_obsolete_provenanced_binding() -> None:
    existing = {
        "viz_type": "echarts_timeseries_line",
        "x_axis": "OrderDate",
        "granularity_sqla": "OrderDate",
        MCP_DASHBOARD_TIME_FILTER_SUBJECT: "OrderDate",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "OrderDate",
                "operator": "TEMPORAL_RANGE",
                "comparator": "Last year",
            }
        ],
    }
    config = XYChartConfig(
        x={"name": "EventDate"},
        y=[_simple_metric()],
        filters=[{"column": "Status", "op": "=", "value": "Active"}],
    )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        mapped = map_config_to_form_data(config, dataset_id=7)
    merge_update_form_data(existing, mapped, config)

    assert mapped[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "EventDate"
    assert [filter_["subject"] for filter_ in mapped["adhoc_filters"]] == [
        "Status",
        "EventDate",
    ]
    assert mapped["adhoc_filters"][1]["comparator"] == "Last year"


def test_bullet_presentation_updates_are_atomic_and_comma_safe() -> None:
    with pytest.raises(ValidationError, match="cannot contain commas"):
        BulletChartConfig(
            metric=_simple_metric(), ranges=[1], range_labels=["Low, medium"]
        )

    partial = BulletChartConfig.model_validate(
        {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "ranges": "10,20,30",
            "range_labels": "Low,,High",
        }
    )
    assert partial.range_labels == ["Low", "", "High"]
    assert map_bullet_config(partial)["range_labels"] == "Low,,High"

    existing = {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "ranges": "10,20",
        "range_labels": "Low,High",
        "markers": "15,18",
        "marker_labels": "Plan,Stretch",
        "marker_lines": "12,16",
        "marker_line_labels": "Goal,Forecast",
    }
    preserved = BulletChartPlugin().merge_update_form_data(
        existing,
        map_bullet_config(BulletChartConfig(metric=_simple_metric())),
        BulletChartConfig(metric=_simple_metric()),
        dataset_rebind=False,
    )
    assert preserved is not None
    for control in ("range_labels", "marker_labels", "marker_line_labels"):
        assert preserved[control] == existing[control]
    config = BulletChartConfig(
        metric=_simple_metric(), ranges=[30], markers=[25], marker_lines=[28]
    )
    mapped = BulletChartPlugin().merge_update_form_data(
        existing, map_bullet_config(config), config, dataset_rebind=False
    )
    assert mapped is not None
    assert mapped["ranges"] == "30"
    assert mapped["range_labels"] == ""
    assert mapped["markers"] == "25"
    assert mapped["marker_labels"] == ""
    assert mapped["marker_lines"] == "28"
    assert mapped["marker_line_labels"] == ""
    assert validate_merged_bullet_form_data(mapped) is not None

    stale = dict(existing)
    stale["ranges"] = "10"
    assert validate_merged_bullet_form_data(stale) is not None


def test_bullet_update_preserves_range_colors_through_validation() -> None:
    """`range_colors` is Explore-only state the typed schema doesn't model
    (see `_BULLET_UNMODELED_NATIVE_KEYS`). An `update_chart` that only
    changes the metric on a Bullet saved with custom range colors must not
    choke validating the merged state merely because of their presence."""
    existing = {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "ranges": "50,100",
        "range_colors": ["#ff0000", "#00ff00"],
    }
    config = BulletChartConfig(metric=_simple_metric("profit"))
    merged = BulletChartPlugin().merge_update_form_data(
        existing, map_bullet_config(config), config, dataset_rebind=False
    )
    assert merged is not None
    assert merged["range_colors"] == ["#ff0000", "#00ff00"]
    validated = validate_merged_bullet_form_data(merged, config)
    assert validated is not None
    assert validated.metric.name == "profit"

    # An explicit empty override is itself a valid, unchanged value too.
    existing_cleared = {**existing, "range_colors": []}
    merged_cleared = BulletChartPlugin().merge_update_form_data(
        existing_cleared, map_bullet_config(config), config, dataset_rebind=False
    )
    assert merged_cleared is not None
    assert merged_cleared["range_colors"] == []
    assert validate_merged_bullet_form_data(merged_cleared, config) is not None


def test_bullet_update_keeps_range_colors_when_ranges_repeat_saved_value() -> None:
    """Repeating the saved thresholds leaves the bands unchanged, so their
    per-band colors survive; changing the thresholds still clears them."""
    existing = {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "ranges": "50,100",
        "range_colors": ["#ff0000", "#00ff00"],
    }
    same = BulletChartConfig(metric=_simple_metric("profit"), ranges=[50, 100])
    merged_same = BulletChartPlugin().merge_update_form_data(
        existing, map_bullet_config(same), same, dataset_rebind=False
    )
    assert merged_same is not None
    assert merged_same["range_colors"] == ["#ff0000", "#00ff00"]

    changed = BulletChartConfig(metric=_simple_metric("profit"), ranges=[10, 20])
    merged_changed = BulletChartPlugin().merge_update_form_data(
        existing, map_bullet_config(changed), changed, dataset_rebind=False
    )
    assert merged_changed is not None
    assert merged_changed["range_colors"] == []


def test_bullet_update_keeps_range_colors_for_equivalent_ranges_spelling() -> None:
    """Equivalent spellings of the saved thresholds are not a change."""
    for saved in ("50, 100", "50.0,100", "50,100,"):
        existing = {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "ranges": saved,
            "range_colors": ["#ff0000", "#00ff00"],
        }
        same = BulletChartConfig(metric=_simple_metric("profit"), ranges=[50, 100])
        merged = BulletChartPlugin().merge_update_form_data(
            existing, map_bullet_config(same), same, dataset_rebind=False
        )
        assert merged is not None
        assert merged["range_colors"] == ["#ff0000", "#00ff00"], saved


def test_mapping_other_registered_chart_type_is_unchanged() -> None:
    from superset.mcp_service.chart.schemas import PieChartConfig

    form_data = map_config_to_form_data(
        PieChartConfig(dimension={"name": "region"}, metric=_simple_metric("revenue"))
    )
    assert form_data["viz_type"] == "pie"
    assert form_data["groupby"] == ["region"]


@pytest.mark.asyncio
async def test_generate_chart_tool_emits_native_bullet_form_data() -> None:
    request = GenerateChartRequest(
        dataset_id=7,
        config=BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
            dimensions=[{"name": "Region"}],
            ranges=[100, 250],
            markers=[200],
        ),
        preview_formats=["url"],
    )
    validation_result = SimpleNamespace(
        is_valid=True,
        request=request,
        warnings={},
        error=None,
    )
    ctx = MagicMock()
    ctx.info = AsyncMock()
    ctx.debug = AsyncMock()
    ctx.warning = AsyncMock()
    ctx.error = AsyncMock()
    ctx.report_progress = AsyncMock()
    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=_tool_user(),
        ),
        patch(
            "superset.mcp_service.chart.validation.ValidationPipeline."
            "validate_request_with_warnings",
            return_value=validation_result,
        ),
        patch(
            "superset.mcp_service.chart.chart_utils.generate_explore_link",
            return_value=(
                "http://localhost:8088/explore/?form_data_key=bullet_preview_key"
            ),
        ),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=None),
    ):
        result = await generate_chart(request, ctx=ctx)

    assert result.success is True
    assert result.form_data["viz_type"] == "bullet"
    assert result.form_data["groupby"] == ["Region"]
    assert result.form_data["ranges"] == "100,250"
    assert result.form_data["markers"] == "200"


@pytest.mark.asyncio
async def test_generate_chart_creates_bullet_with_dimensions_omitted() -> None:
    """Exercise schema revalidation, normalization and creation without dimensions."""
    from superset.mcp_service.chart.compile import CompileResult

    raw_config = {
        "chart_type": "bullet",
        "metric": {"name": "sales", "aggregate": "SUM"},
        "ranges": [100000, 300000, 600000],
        "range_labels": ["Low", "Medium", "High"],
        "markers": [400000],
        "marker_labels": ["Target"],
        "show_labels": True,
    }
    assert "dimensions" not in raw_config
    assert BulletChartConfig.model_validate(raw_config).dimensions is None
    request = GenerateChartRequest(
        dataset_id=7, config=raw_config, save_chart=True, generate_preview=False
    )
    dataset_context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[{"name": "sales", "type": "NUMERIC", "is_numeric": True}],
        available_metrics=[],
    )
    dataset = MagicMock(id=7, datasource_name="sales", table_name="sales", sql=None)
    chart = SimpleNamespace(
        id=9, datasource_id=7, slice_name="Sales", viz_type="bullet", uuid=None
    )
    ctx = MagicMock()
    for method in ("info", "debug", "warning", "error", "report_progress"):
        setattr(ctx, method, AsyncMock())
    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request", return_value=_tool_user()
        ),
        patch.object(
            DatasetValidator, "_get_dataset_context", return_value=dataset_context
        ),
        patch.object(
            ValidationPipeline, "_validate_runtime", return_value=(True, None)
        ),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch(
            "superset.mcp_service.chart.tool.generate_chart.has_dataset_access",
            return_value=True,
        ),
        patch("superset.mcp_service.auth.has_dataset_access", return_value=True),
        patch(
            "superset.mcp_service.chart.tool.generate_chart._compile_chart",
            return_value=CompileResult(success=True, warnings=[]),
        ),
        patch("superset.commands.chart.create.CreateChartCommand") as command,
        patch("superset.db.session"),
        patch("superset.daos.chart.ChartDAO.find_by_id", return_value=chart),
        patch(
            "superset.mcp_service.chart.schemas.serialize_chart_object",
            return_value=ChartInfo(id=9, slice_name="Sales", viz_type="bullet"),
        ),
        patch(
            "superset.mcp_service.commands.create_form_data.MCPCreateFormDataCommand",
            return_value=MagicMock(run=MagicMock(return_value="bullet-key")),
        ),
    ):
        command.return_value.run.return_value = chart
        result = await generate_chart(request, ctx=ctx)

    assert result.success is True, result.error
    command.assert_called_once()
    persisted = __import__("json").loads(command.call_args.args[0]["params"])
    assert persisted.get("groupby", []) == []
    assert persisted["metric"]["column"]["column_name"] == "sales"
    assert persisted["ranges"] == "100000,300000,600000"
    assert persisted["show_labels"] is True


@pytest.mark.parametrize(
    ("aliases", "expected"),
    [
        ({"dimensions": None}, []),
        ({"groupby": None}, []),
        ({"dimensions": None, "groupby": None}, []),
        ({"dimensions": None, "groupby": ["Region"]}, ["Region"]),
        ({"dimensions": ["Region"], "groupby": None}, ["Region"]),
        ({"dimensions": [], "groupby": None}, []),
    ],
)
def test_bullet_null_dimension_alias_is_absent(
    aliases: dict[str, Any], expected: list[str]
) -> None:
    """Null aliases neither conflict with nor shadow a populated hierarchy."""
    config = BulletChartConfig.model_validate({"metric": _simple_metric(), **aliases})
    assert [column.name for column in config.dimensions or []] == expected
    if not expected and aliases.get("dimensions") != []:
        assert "dimensions" not in config.model_fields_set


@pytest.mark.parametrize("dataset_rebind", [False])
@pytest.mark.parametrize("order_by", [[], [{"column": "Region", "ascending": True}]])
@pytest.mark.parametrize("sql_dimension", [False, True])
def test_update_chart_preview_tool_preserves_omitted_bullet_state(
    order_by: list[dict[str, Any]],
    dataset_rebind: bool,
    sql_dimension: bool,
) -> None:
    dimension: str | dict[str, Any] = (
        {
            "expressionType": "SQL",
            "sqlExpression": "UPPER(Region)",
            "label": "RegionUpper",
        }
        if sql_dimension
        else "Region"
    )
    if sql_dimension and order_by:
        order_by = [{"column": "RegionUpper", "ascending": True}]
    request = UpdateChartPreviewRequest(
        form_data_key="previous_bullet_key",
        dataset_id=7,
        config=BulletChartConfig(metric=_simple_metric("revenue"), order_by=order_by),
        generate_preview=False,
    )
    dataset = _orm_dataset()
    previous: dict[str, Any] = {
        "datasource": "6__table" if dataset_rebind else "7__table",
        "viz_type": "bullet",
        "metric": "old_metric",
        "groupby": [dimension, "Team"],
        "ranges": "100,250",
        "show_labels": True,
        MCP_DASHBOARD_TIME_FILTER_SUBJECT: "OrderDate",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SQL",
                "sqlExpression": "Status = 'Active'  ",
            },
            {
                "clause": "HAVING",
                "expressionType": "SIMPLE",
                "subject": "SavedRevenue",
                "operator": ">",
                "comparator": 100,
            },
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "OrderDate",
                "operator": "TEMPORAL_RANGE",
                "comparator": "No filter",
            },
        ],
    }
    if dataset_rebind:
        previous["adhoc_filters"] = previous["adhoc_filters"][1:]
    link = MagicMock(
        return_value="http://localhost:8088/explore/?form_data_key=new_bullet_key"
    )
    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=_tool_user(),
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart_preview._find_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart_preview."
            "_get_previous_form_data",
            return_value=previous,
        ),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch(
            "superset.mcp_service.chart.tool.update_chart_preview.has_dataset_access",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart_preview.validate_and_compile",
            return_value=SimpleNamespace(success=True),
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart_preview."
            "generate_explore_link",
            link,
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart_preview."
            "analyze_chart_capabilities",
            return_value=None,
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart_preview."
            "analyze_chart_semantics",
            return_value=None,
        ),
    ):
        result = asyncio.run(update_chart_preview(request, ctx=MagicMock()))

    assert result["success"] is True, result
    preview_form_data = link.call_args.args[1]
    assert preview_form_data["metric"]["column"]["column_name"] == "Revenue"
    assert preview_form_data["groupby"] == [dimension, "Team"]
    assert preview_form_data["ranges"] == "100,250"
    assert preview_form_data["show_labels"] is True
    assert preview_form_data["adhoc_filters"] == previous["adhoc_filters"]

    if order_by:
        assert preview_form_data["orderby"] == [[dimension, True]]


@pytest.mark.asyncio
@pytest.mark.parametrize("dimensions", [[], ["Region"]])
@pytest.mark.parametrize("sort_update", [False, True])
@pytest.mark.parametrize("aliases", [{}, {"dimensions": None}, {"groupby": None}])
async def test_update_chart_tool_persists_native_bullet_round_trip(
    dimensions: list[str], aliases: dict[str, Any], sort_update: bool
) -> None:
    """Omitted/null dimensions preserve both empty and populated saved hierarchies."""
    existing = {
        "viz_type": "bullet",
        "metric": "old_metric",
        "groupby": dimensions,
        "ranges": "100,250",
        "range_labels": "Low",
        "show_legend": True,
    }
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
        viz_type="bullet",
        uuid="bullet-uuid",
    )
    updated_chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        viz_type="bullet",
        uuid="bullet-uuid",
    )
    command = MagicMock()
    command.return_value.run.return_value = updated_chart
    request = UpdateChartRequest(
        identifier=9,
        config={
            "chart_type": "bullet",
            "metric": _simple_metric("NewRevenue"),
            **aliases,
            **(
                {"order_by": [{"column": "Region", "ascending": True}]}
                if sort_update and dimensions
                else {}
            ),
        },
        generate_preview=False,
        preview_formats=[],
    )
    ctx = MagicMock()
    ctx.warning = AsyncMock()
    ctx.error = AsyncMock()
    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=_tool_user(),
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart.find_chart_by_identifier",
            return_value=chart,
        ),
        patch(
            "superset.mcp_service.auth.check_chart_data_access",
            return_value=SimpleNamespace(is_valid=True, error=None),
        ),
        patch.object(
            DatasetValidator,
            "normalize_column_names",
            side_effect=lambda config, dataset_id: config,
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart."
            "_validate_update_against_dataset",
            return_value=None,
        ),
        patch("superset.commands.chart.update.UpdateChartCommand", command),
        patch(
            "superset.mcp_service.chart.tool.update_chart.analyze_chart_capabilities",
            return_value=None,
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart.analyze_chart_semantics",
            return_value=None,
        ),
    ):
        result = await update_chart(request, ctx=ctx)

    assert result.success is True
    payload = command.call_args.args[1]
    persisted = __import__("json").loads(payload["params"])
    assert persisted["metric"]["column"]["column_name"] == "NewRevenue"
    assert persisted["groupby"] == dimensions
    assert persisted["ranges"] == "100,250"
    assert persisted["range_labels"] == "Low"
    assert persisted["show_legend"] is True

    if sort_update and dimensions:
        assert persisted["orderby"] == [["Region", True]]


def test_bullet_exact_case_dimensions_survive_normalization_and_query() -> None:
    from superset.mcp_service.chart.registry import get

    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[
            {"name": "Revenue", "type": "NUMERIC", "is_numeric": True},
            {"name": "Region", "type": "VARCHAR"},
            {"name": "region", "type": "VARCHAR"},
        ],
        available_metrics=[],
    )
    config = BulletChartConfig(
        metric={"name": "Revenue", "aggregate": "SUM", "label": "REGION"},
        dimensions=[{"name": "Region"}, {"name": "region"}],
        order_by=[{"column": "Region"}, {"column": "region"}],
    )
    plugin = get("bullet")
    assert plugin is not None
    normalized = plugin.normalize_column_refs(config, context)
    assert [item.column for item in normalized.order_by] == ["Region", "region"]
    form_data = map_bullet_config(normalized)
    assert build_query_dicts_from_form_data(form_data, 7, "table")[0]["columns"] == [
        "Region",
        "region",
    ]
    model = resolve_bullet_render_model(
        [{"Region": "North", "region": "South", "REGION": 42}],
        form_data,
    )
    assert model.dimensions == ["Region", "region"]
    assert model.metric_field == "REGION"
    with pytest.raises(
        AmbiguousDatasetReferenceError, match="Bullet dimension reference 'rEgIoN'"
    ):
        plugin.normalize_column_refs(
            BulletChartConfig(metric=_simple_metric(), dimensions=[{"name": "rEgIoN"}]),
            context,
        )
    with pytest.raises(ValidationError, match="ambiguous"):
        BulletChartConfig(
            metric=_simple_metric(),
            dimensions=[{"name": "Region"}, {"name": "region"}],
            order_by=[{"column": "REGION"}],
        )


@pytest.mark.parametrize(
    "ambiguous_config,role",
    [
        ({"dimensions": [{"name": "rEgIoN"}]}, "dimension"),
        ({"dimensions": [{"name": "[rEgIoN]"}]}, "dimension"),
        (
            {"filters": [{"column": "rEgIoN", "operator": "=", "value": "North"}]},
            "filter column",
        ),
        ({"temporal_column": "oRdErEd_At"}, "temporal column"),
    ],
)
def test_bullet_normalization_raises_named_ambiguity_error(
    ambiguous_config: dict[str, Any], role: str
) -> None:
    """Normalization must propagate Bullet ambiguity, not warn and carry on.

    ``_normalize_column_names`` re-raises only named normalization errors and
    downgrades every other ``ValueError`` to a warning, returning the original
    request. A bare ``ValueError`` here would leave the unresolved reference in
    place, which is exactly the silent field selection the canonicalization
    exists to prevent.
    """
    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[
            {"name": "Revenue", "type": "NUMERIC", "is_numeric": True},
            {"name": "Region", "type": "VARCHAR"},
            {"name": "region", "type": "VARCHAR"},
            {"name": "Ordered_At", "type": "TIMESTAMP", "is_temporal": True},
            {"name": "ordered_at", "type": "TIMESTAMP", "is_temporal": True},
        ],
        available_metrics=[],
    )
    request = GenerateChartRequest.model_validate(
        {
            "dataset_id": 7,
            "config": {
                "chart_type": "bullet",
                "metric": {"name": "Revenue", "aggregate": "SUM"},
                **ambiguous_config,
            },
        }
    )

    with pytest.raises(AmbiguousDatasetReferenceError) as excinfo:
        ValidationPipeline._normalize_column_names(
            request, context, typed_config=request.config
        )

    error = excinfo.value
    assert error.reference_kind == f"Bullet {role}"
    assert len(error.matches) > 1
    assert "differ only by case" in str(error)
    # Callers that predate the named exception catch ValueError; the subclass
    # keeps them working while making the pipeline re-raise.
    assert isinstance(error, ValueError)


def test_bullet_ignores_foreign_sort_flag_after_master_merge() -> None:
    form_data = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "groupby": ["Region"],
        "sort_by_metric": True,
        "orderby": [["Region", True]],
    }
    query = build_query_dicts_from_form_data(form_data, 7, "table")[0]
    assert query["orderby"] == [["Region", True]]


@pytest.mark.parametrize(
    "rebind, viz_type, target",
    [
        (False, "bullet", "Missing"),
        (True, "bullet", "Region"),
        (False, "table", "Region"),
    ],
)
def test_bullet_deferred_sort_rejects_unknown_or_unavailable_hierarchy(
    rebind: bool,
    viz_type: str,
    target: str,
) -> None:
    """Deferral must not allow unknown roles or inherit from another contract."""
    config = BulletChartConfig(metric=_simple_metric(), order_by=[{"column": target}])
    with pytest.raises(ValueError, match="unknown"):
        BulletChartPlugin().resolve_update_config(
            config,
            {"viz_type": viz_type, "groupby": ["Region"]},
            dataset_rebind=rebind,
        )
    with pytest.raises(ValueError, match="unknown"):
        map_config_to_form_data(config)


def test_bullet_deferred_sort_resolves_saved_dimension_before_metric_alias() -> None:
    """A saved physical dimension takes precedence over a metric input alias."""
    config = BulletChartConfig(
        metric={"name": "Revenue", "aggregate": "SUM", "label": "Total"},
        order_by=[{"column": "Revenue"}, {"column": "Total"}],
    )
    resolved = BulletChartPlugin().resolve_update_config(
        config,
        {"viz_type": "bullet", "groupby": ["Revenue"]},
        dataset_rebind=False,
    )
    mapped = map_bullet_config(resolved)
    assert mapped["orderby"] == [["Revenue", False], [mapped["metric"], False]]
    with pytest.raises(ValueError, match="duplicate outputs"):
        map_bullet_config(config)


@pytest.mark.parametrize("control", ["ranges", "markers", "marker_lines"])
@pytest.mark.parametrize("value", ["10, nope, , NaN,20", "nope, NaN"])
def test_saved_bullet_numeric_controls_drop_non_numeric_tokens(
    control: str, value: str
) -> None:
    """Native previews and unrelated updates retain Explore's lenient tokens."""
    form_data = {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "groupby": [],
        control: value,
        "show_legend": True,
    }
    expected = [10.0, 20.0] if value.startswith("10") else []
    model = resolve_bullet_render_model([{"SavedRevenue": 5}], form_data)
    assert getattr(model, control) == (
        expected or [0.0, 5.5] if control == "ranges" else expected
    )
    native = BulletChartConfig.model_validate(form_data)
    assert getattr(native, control) == expected
    with pytest.raises(ValidationError):
        BulletChartConfig.model_validate(
            {"metric": _simple_metric(), control: ["nope"]}
        )
    config = BulletChartConfig(
        metric={"name": "SavedRevenue", "saved_metric": True}, show_legend=False
    )
    chart = SimpleNamespace(
        id=1,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(form_data),
    )
    request = UpdateChartRequest(identifier=1, config=config)
    with patch(
        "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
        return_value=None,
    ):
        payload = _build_update_payload(request, chart, config)
    assert isinstance(payload, dict)
    merged = __import__("json").loads(payload["params"])
    validated = validate_merged_bullet_form_data(merged, config)
    assert validated is not None
    assert getattr(validated, control) == expected
    assert merged[control] == value


def test_bullet_schema_error_hint_does_not_require_matching_label_counts() -> None:
    """General validation guidance must not contradict per-index label fallback."""
    from superset.mcp_service.chart.plugins.bullet import BulletChartPlugin

    hint = BulletChartPlugin().schema_error_hint()
    assert hint is not None
    assert hint.details is not None
    assert "must align" not in hint.details
    assert "optional" in hint.details.lower()
    BulletChartConfig(
        metric=_simple_metric(),
        ranges=[10, 20],
        range_labels=["Low"],
        markers=[12],
        marker_labels=["Plan", "Ignored"],
    )


@pytest.mark.parametrize(
    "categories",
    [
        [None, "null"],
        [True, "true"],
        [12, "12"],
        ["North, Blue", "North, Blue"],
    ],
)
def test_bullet_vega_colliding_labels_keep_distinct_rows(categories: list[Any]) -> None:
    """Display text must not collapse separate query rows onto one band."""
    preview = _generate_vega_lite_preview_from_data(
        [
            {"Region": category, "Revenue": index + 1}
            for index, category in enumerate(categories)
        ],
        {"viz_type": "bullet", "metric": "Revenue", "groupby": ["Region"]},
    )
    spec = preview.specification
    bar = next(layer for layer in spec["layer"] if layer["mark"]["type"] == "bar")
    row_field = bar["encoding"]["y"]["field"]
    label_field = bar["encoding"]["tooltip"][0]["field"]
    values = spec["data"]["values"]
    assert len({row[row_field] for row in values}) == len(categories)
    assert row_field != label_field
    assert values[0][label_field] == values[1][label_field]
    assert "labelExpr" in bar["encoding"]["y"]["axis"]
    assert all(layer["encoding"]["y"]["field"] == row_field for layer in spec["layer"])


def test_bullet_vega_translates_signed_smart_number_in_axis_and_tooltip() -> None:
    """Explore pseudo-formats require valid D3 format projections."""
    preview = _generate_vega_lite_preview_from_data(
        [{"Revenue": 1234}],
        {
            "viz_type": "bullet",
            "metric": "Revenue",
            "y_axis_format": "SMART_NUMBER_SIGNED",
        },
    )
    bar = next(
        layer
        for layer in preview.specification["layer"]
        if layer["mark"]["type"] == "bar"
    )
    assert bar["encoding"]["x"]["axis"]["format"] == "+~s"
    assert bar["encoding"]["tooltip"][1]["format"] == "+~s"


def test_bullet_time_range_update_replaces_unmarked_native_binding() -> None:
    existing: dict[str, object] = {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "groupby": ["Region"],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "OrderDate",
                "operator": "TEMPORAL_RANGE",
                "comparator": "Last year",
            }
        ],
    }
    for time_range in ("Last 30 days", "Last 7 days"):
        config = BulletChartConfig(metric=_simple_metric(), time_range=time_range)
        with (
            patch(
                "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
                return_value=_orm_dataset(),
            ),
            patch(
                "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
                return_value=True,
            ),
        ):
            merged = map_config_to_form_data(config, dataset_id=7)
        merge_update_form_data(existing, merged, config)

        assert [
            (item["subject"], item["comparator"]) for item in merged["adhoc_filters"]
        ] == [("OrderDate", time_range)]
        assert merged[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "OrderDate"
        # The next update sees the recorded provenance and a single binding.
        existing = {**merged}


async def _run_saved_bullet_update(
    existing: dict[str, Any], config: dict[str, Any], *, dataset_id: int | None = None
) -> dict[str, Any]:
    chart = SimpleNamespace(
        id=9,
        datasource_id=6 if dataset_id else 7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
        viz_type="bullet",
        uuid="bullet-uuid",
    )
    updated_chart = SimpleNamespace(
        id=9,
        datasource_id=dataset_id or 7,
        slice_name="Saved Bullet",
        viz_type="bullet",
        uuid="bullet-uuid",
    )
    command = MagicMock()
    command.return_value.run.return_value = updated_chart
    request = UpdateChartRequest(
        identifier=9,
        config={"chart_type": "bullet", **config},
        dataset_id=dataset_id,
        generate_preview=False,
        preview_formats=[],
    )
    ctx = MagicMock()
    ctx.warning = AsyncMock()
    ctx.error = AsyncMock()
    with (
        patch("superset.mcp_service.auth.has_dataset_access", return_value=True),
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=_tool_user(),
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart.find_chart_by_identifier",
            return_value=chart,
        ),
        patch(
            "superset.mcp_service.auth.check_chart_data_access",
            return_value=SimpleNamespace(is_valid=True, error=None),
        ),
        patch(
            "superset.mcp_service.chart.compile._compile_chart",
            return_value=CompileResult(success=True),
        ) as compile_chart,
        patch(
            "superset.daos.dataset.DatasetDAO.find_by_id", return_value=_orm_dataset()
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch("superset.commands.chart.update.UpdateChartCommand", command),
        patch(
            "superset.mcp_service.chart.tool.update_chart.analyze_chart_capabilities",
            return_value=None,
        ),
        patch(
            "superset.mcp_service.chart.tool.update_chart.analyze_chart_semantics",
            return_value=None,
        ),
    ):
        result = await update_chart(request, ctx=ctx)

    assert result.success is True, result
    persisted = __import__("json").loads(command.call_args.args[1]["params"])
    assert compile_chart.call_args.args[0] == persisted
    return persisted


@pytest.mark.asyncio
async def test_saved_bullet_clearing_dimensions_drops_their_sorts_only() -> None:
    metric_sort = ["SavedRevenue", False]
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "groupby": ["Region"],
            "orderby": [["Region", True], metric_sort],
        },
        {"metric": _simple_metric("Revenue"), "dimensions": []},
    )

    assert persisted["groupby"] == []
    assert persisted["orderby"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("metric_key", ["metric", "metrics"])
@pytest.mark.parametrize("adhoc", [False, True])
@pytest.mark.parametrize("metric_source", ["saved", "new"])
async def test_saved_bullet_removed_dimension_keeps_colliding_metric_sort(
    metric_key: str, adhoc: bool, metric_source: str
) -> None:
    """Only final metric output labels survive dimension removal."""
    saved_label = "Revenue" if metric_source == "saved" else "OldRevenue"
    saved_metric = {"label": saved_label} if adhoc else saved_label
    metric_sort = ["Revenue", False]
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            metric_key: [saved_metric] if metric_key == "metrics" else saved_metric,
            "groupby": ["revenue", "Country", "Region"],
            "orderby": [metric_sort, ["Country", True], ["Region", True]],
        },
        {
            "metric": {
                **_simple_metric(),
                "label": "NewRevenue" if metric_source == "saved" else "Revenue",
            },
            "dimensions": [{"name": "Country"}],
        },
    )

    assert persisted["groupby"] == ["Country"]
    assert persisted["orderby"] == (
        [metric_sort, ["Country", True]]
        if metric_source == "new"
        else [["Country", True]]
    )


def test_bullet_sanitized_rows_keep_exact_source_metric() -> None:
    plugin = BulletChartPlugin()
    form_data = {"viz_type": "bullet", "metric": "Revenue", "groupby": ["Region"]}

    rows, error = plugin.sanitize_data_rows(
        [
            {"Region": "North", "Revenue": 9007199254740993, "Other": "x"},
            {"Region": "South", "Revenue": "9007199254740993", "Other": "y"},
            {"Region": "East", "Revenue": Decimal("1.10"), "Other": "z"},
        ],
        form_data,
    )

    assert error is None
    assert [row["Revenue"] for row in rows] == [
        9007199254740993,
        "9007199254740993",
        Decimal("1.10"),
    ]
    assert [row["Region"] for row in rows] == ["North", "South", "East"]
    assert all(row["Other"] is None for row in rows)


@pytest.mark.parametrize(
    ("aggregate", "output"),
    [
        (None, "SUM(Revenue)"),
        ("STDDEV", "STDDEV_SAMP(Revenue)"),
        ("VAR", "VAR_SAMP(Revenue)"),
    ],
)
def test_bullet_output_roles_match_mapped_aggregate(
    aggregate: str | None, output: str
) -> None:
    """Validation and mapping agree on defaulted and aliased metric outputs."""
    metric = {"name": "Revenue"}
    if aggregate is not None:
        metric["aggregate"] = aggregate
    config = BulletChartConfig(
        metric=metric,
        dimensions=[{"name": "Revenue"}],
        order_by=[{"column": output, "ascending": False}],
    )
    mapped = map_bullet_config(config)
    assert mapped["metric"]["label"] == output
    assert mapped["orderby"] == [[mapped["metric"], False]]


@pytest.mark.asyncio
async def test_saved_bullet_removes_only_exact_obsolete_dimension_sort() -> None:
    """Case-distinct dimensions retain only their exact final output sorts."""
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "groupby": ["Region", "region"],
            "orderby": [["Region", True], ["region", False]],
        },
        {"metric": _simple_metric(), "dimensions": [{"name": "region"}]},
    )
    assert persisted["orderby"] == [["region", False]]


@pytest.mark.parametrize("path", ["save", "preview"])
def test_bullet_presentation_update_preserves_query_metadata(path: str) -> None:
    """Save and preview retain omitted SQL template inputs on the same dataset."""
    existing = {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "url_params": {"region": "EU"},
    }
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    config = BulletChartConfig(
        metric={"name": "SavedRevenue", "saved_metric": True}, show_labels=True
    )
    request = UpdateChartRequest(identifier=9, config=config, generate_preview=False)
    if path == "save":
        payload = _build_update_payload(request, chart, config)
        assert isinstance(payload, dict)
        merged = __import__("json").loads(payload["params"])
    else:
        merged = _build_preview_form_data(request, chart, config)
    assert isinstance(merged, dict)
    assert merged["url_params"] == {"region": "EU"}


@pytest.mark.parametrize("field", ["Revenue.total", "Revenue[total]", r"Revenue\total"])
def test_bullet_vega_metric_references_literal_result_key(field: str) -> None:
    """Vega field paths escape punctuation without changing literal result keys."""
    preview = _generate_vega_lite_preview_from_data(
        [{"Region": "North", field: 10}],
        {"viz_type": "bullet", "metric": field, "groupby": ["Region"]},
    )
    assert isinstance(preview, VegaLitePreview)
    spec = preview.specification
    escaped = "".join("\\" + char if char in ".[]\\" else char for char in field)
    bar = next(layer for layer in spec["layer"] if layer["mark"]["type"] == "bar")
    assert bar["encoding"]["x"]["field"] == escaped
    assert bar["encoding"]["tooltip"][1]["field"] == escaped
    assert spec["data"]["values"][0][field] == 10


@pytest.mark.parametrize("role", ["ranges", "markers", "marker_lines"])
def test_bullet_native_thresholds_use_javascript_number_tokens(role: str) -> None:
    """Saved threshold strings follow the frontend Number tokenizer grammar."""
    model = resolve_bullet_render_model(
        [{"Revenue": 10}],
        {
            "viz_type": "bullet",
            "metric": "Revenue",
            role: "0x64,0b11,0o10,1_000,+0x10,-0b1,1e2,.5,1.,NaN,inf,"
            "\ufeff0x10\ufeff,\u008520,\x1c30,١٠",
        },
    )
    assert getattr(model, role) == [100, 3, 8, 100, 0.5, 1, 16]


@pytest.mark.asyncio
@pytest.mark.parametrize("native_metric_sort", [False, True])
async def test_saved_bullet_replaced_metric_prunes_sort_with_omitted_hierarchy(
    native_metric_sort: bool,
) -> None:
    """Metric replacement prunes stale native sorts after restoring dimensions."""
    old_metric = map_bullet_config(
        BulletChartConfig(metric={**_simple_metric(), "label": "OldRevenue"})
    )["metric"]
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": old_metric,
            "groupby": ["Region"],
            "orderby": [
                [old_metric if native_metric_sort else "OldRevenue", False],
                ["Region", True],
            ],
        },
        {"metric": _simple_metric()},
    )
    assert persisted["orderby"] == [["Region", True]]


@pytest.mark.parametrize("value", ["1_000", "１２３", "١٢٣", "\x1c100"])
def test_bullet_metric_rejects_decimal_only_strings(value: str) -> None:
    """Compilation and previews reject spellings that JavaScript Number rejects."""
    rows = [{"Revenue": value}]
    result = _compile_bullet_with_result({"queries": [{"data": rows}]})
    assert result.success is False
    assert result.error_obj is not None
    assert result.error_obj.error_type == "MalformedBulletOutput"
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "amount", "aggregate": "SUM", "label": "Revenue"}
        )
    )
    with pytest.raises(BulletOutputError, match="non-numeric text"):
        resolve_bullet_render_model(rows, form_data)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("1e3", 1000),
        ("\ufeff+4.25\u00a0", 4.25),
        ("0x64", 100),
        ("0b101", 5),
        ("0o10", 8),
        ("1.000000000000000001", 1),
    ],
)
def test_bullet_metric_accepts_javascript_numeric_strings(
    value: str, expected: float
) -> None:
    """Finite browser number spellings remain compatible with exact wire strings."""
    model = resolve_bullet_render_model([{"Revenue": value}], {"metric": "Revenue"})
    assert model.measures == [expected]


@pytest.mark.parametrize("inert_first", [True, False])
def test_bullet_native_temporal_range_keeps_its_own_subject(inert_first: bool) -> None:
    """An inert temporal placeholder cannot steal an active range's subject."""
    filters = [
        {
            "expressionType": "SIMPLE",
            "subject": "OrderDate",
            "operator": "TEMPORAL_RANGE",
            "comparator": "No filter",
        },
        {
            "expressionType": "SIMPLE",
            "subject": "ShipDate",
            "operator": "TEMPORAL_RANGE",
            "comparator": "Last 30 days",
        },
    ]
    config = BulletChartConfig.model_validate(
        {
            "viz_type": "bullet",
            "metric": "Revenue",
            "adhoc_filters": filters if inert_first else filters[::-1],
        }
    )
    assert config.temporal_column == "ShipDate"
    assert config.time_range == "Last 30 days"
    mapped = map_bullet_config(config)
    temporal = [
        item for item in mapped["adhoc_filters"] if item["operator"] == "TEMPORAL_RANGE"
    ]
    assert [(item["subject"], item["comparator"]) for item in temporal] == [
        ("ShipDate", "Last 30 days")
    ]


@pytest.mark.parametrize(
    "extra",
    [
        {"temporal_column": "OrderDate"},
        {"time_range": "Last year"},
        {
            "adhoc_filters": [
                {
                    "expressionType": "SIMPLE",
                    "subject": "OrderDate",
                    "operator": "TEMPORAL_RANGE",
                    "comparator": "Last year",
                },
                {
                    "expressionType": "SIMPLE",
                    "subject": "ShipDate",
                    "operator": "TEMPORAL_RANGE",
                    "comparator": "Last 30 days",
                },
            ]
        },
    ],
)
def test_bullet_native_temporal_ranges_reject_lossy_typed_adaptation(
    extra: dict[str, Any],
) -> None:
    """The typed temporal pair cannot silently overwrite another predicate."""
    native = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "adhoc_filters": [
            {
                "expressionType": "SIMPLE",
                "subject": "ShipDate",
                "operator": "TEMPORAL_RANGE",
                "comparator": "Last 30 days",
            }
        ],
    }
    with pytest.raises(ValidationError, match="temporal"):
        BulletChartConfig.model_validate({**native, **extra})


@pytest.mark.parametrize(
    "format_", [".1000000000e", ".1000000000f", ".1000000000g", ".1000000000s", ".21e"]
)
def test_bullet_format_precision_is_bounded_before_formatter_runs(format_: str) -> None:
    """Small zero-valued results cannot trigger unbounded format allocation."""
    with patch(
        "superset.mcp_service.chart.preview_utils._format_bullet_number"
    ) as formatter:
        with pytest.raises(BulletOutputError) as failure:
            resolve_bullet_render_model(
                [{"Revenue": 0}], {"metric": "Revenue", "y_axis_format": format_}
            )
    assert failure.value.error_type == "UnsupportedFormat"
    formatter.assert_not_called()


def test_bullet_format_accepts_bounded_precision() -> None:
    """The frontend's maximum fixed/exponential precision remains usable."""
    model = resolve_bullet_render_model(
        [{"Revenue": 0}], {"metric": "Revenue", "y_axis_format": ".20e"}
    )
    assert model.y_axis_format == ".20e"


@pytest.mark.asyncio
async def test_saved_bullet_labels_update_preserves_url_params() -> None:
    """Query metadata must survive schema validation, compilation and persistence."""
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "url_params": {"region": "EU"},
        },
        {
            "metric": {"name": "SavedRevenue", "saved_metric": True},
            "show_labels": True,
        },
    )
    assert persisted["url_params"] == {"region": "EU"}
    assert persisted["show_labels"] is True


@pytest.mark.asyncio
async def test_saved_bullet_labels_update_preserves_sql_hierarchy() -> None:
    """Inherited Explore dimensions remain native, not typed physical columns."""
    dimension = {
        "expressionType": "SQL",
        "sqlExpression": "UPPER(Region)",
        "label": "RegionUpper",
    }
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "groupby": [dimension],
            "orderby": [[dimension, True]],
        },
        {
            "metric": {"name": "SavedRevenue", "saved_metric": True},
            "show_labels": True,
        },
    )
    assert persisted["groupby"] == [dimension]
    assert persisted["orderby"] == [[dimension, True]]
    query = build_query_dicts_from_form_data(persisted, 7, "table")[0]
    assert query["columns"] == [dimension]
    assert query["orderby"] == [[dimension, True]]


@pytest.mark.asyncio
@pytest.mark.parametrize("metric_change", [False, True])
@pytest.mark.parametrize("sort_target", [None, "", "metric", "RegionUpper"])
@pytest.mark.parametrize("aliases", [{}, {"dimensions": None}, {"groupby": None}])
async def test_saved_bullet_sql_hierarchy_update_with_explicit_sort(
    metric_change: bool, sort_target: str | None, aliases: dict[str, Any]
) -> None:
    """Sort and metric updates preserve SQL dimensions through the native contract."""
    dimension = {
        "expressionType": "SQL",
        "sqlExpression": "UPPER(Region)",
        "label": "RegionUpper",
    }
    metric: dict[str, Any] = (
        {"name": "Revenue", "aggregate": "SUM"}
        if metric_change
        else {"name": "SavedRevenue", "saved_metric": True}
    )
    metric_label = "SUM(Revenue)" if metric_change else "SavedRevenue"
    config: dict[str, Any] = {"metric": metric, **aliases}
    if sort_target is not None:
        config["order_by"] = (
            [{"column": metric_label if sort_target == "metric" else sort_target}]
            if sort_target
            else []
        )
    persisted = await _run_saved_bullet_update(
        {"viz_type": "bullet", "metric": "SavedRevenue", "groupby": [dimension]},
        config,
    )
    assert persisted["groupby"] == [dimension]
    query = build_query_dicts_from_form_data(persisted, 7, "table")[0]
    assert query["columns"] == [dimension]
    if sort_target:
        target = persisted["metric"] if sort_target == "metric" else dimension
        assert persisted["orderby"] == query["orderby"] == [[target, False]]
    elif sort_target == "":
        assert persisted["orderby"] == []
        assert not query.get("orderby")


@pytest.mark.parametrize("dimension_field", ["dimensions", "groupby"])
@pytest.mark.parametrize(
    "dimension",
    [
        {
            "expressionType": "SQL",
            "sqlExpression": "UPPER(Region)",
            "label": "RegionUpper",
        },
        {"sql_expression": "UPPER(Region)", "label": "RegionUpper"},
    ],
)
def test_bullet_update_rejects_caller_sql_dimension_with_metric_sort(
    dimension_field: str,
    dimension: dict[str, str],
) -> None:
    """Providing a sort does not make a caller-authored SQL dimension acceptable."""
    with pytest.raises(ValidationError):
        UpdateChartRequest(
            identifier=9,
            config={
                "chart_type": "bullet",
                "metric": {"name": "SavedRevenue", "saved_metric": True},
                dimension_field: [dimension],
                "order_by": [{"column": "SavedRevenue"}],
            },
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("dataset_id", [None])
@pytest.mark.parametrize("expression_type", ["SIMPLE", "SQL"])
async def test_saved_bullet_metric_sort_rebinds_same_label_expression(
    dataset_id: int | None, expression_type: str
) -> None:
    """An inherited output sort must execute the replacement metric expression."""
    old_metric = {
        "expressionType": expression_type,
        "label": "Amount",
        **(
            {"column": {"column_name": "OldRevenue"}, "aggregate": "SUM"}
            if expression_type == "SIMPLE"
            else {"sqlExpression": "SUM(OldRevenue)"}
        ),
    }
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": old_metric,
            "groupby": ["Region"],
            "orderby": [[old_metric, False]],
        },
        {"metric": {"name": "Revenue", "aggregate": "SUM", "label": "Amount"}},
        dataset_id=dataset_id,
    )
    assert persisted["orderby"] == [[persisted["metric"], False]]
    query = build_query_dicts_from_form_data(persisted, 7, "table")[0]
    assert query["orderby"] == [[persisted["metric"], False]]


def test_bullet_native_hierarchy_still_validates_against_dataset() -> None:
    """Excluding inherited roles from typed validation cannot hide missing columns."""
    from superset.mcp_service.chart.compile import validate_and_compile

    config = BulletChartConfig(metric=_simple_metric(), show_labels=True)
    form_data = {**map_bullet_config(config), "groupby": ["MissingRegion"]}
    validated = validate_merged_bullet_form_data(form_data, config)
    assert validated is not None
    result = validate_and_compile(
        validated, form_data, _orm_dataset(), run_compile_check=False
    )
    assert not result.success
    assert result.error_obj is not None
    assert "MissingRegion" in result.error_obj.message


def test_bullet_native_metadata_and_dimensions_do_not_weaken_typed_authoring() -> None:
    """Native-only state cannot be newly supplied through the typed config surface."""
    with pytest.raises(ValidationError, match="url_params"):
        BulletChartConfig.model_validate(
            {"metric": _simple_metric(), "url_params": {"region": "EU"}}
        )
    dimension = {
        "expressionType": "SQL",
        "sqlExpression": "UPPER(Region)",
        "label": "RegionUpper",
    }
    with pytest.raises(ValidationError):
        BulletChartConfig.model_validate(
            {"metric": _simple_metric(), "dimensions": [dimension]}
        )
    config = BulletChartConfig(metric=_simple_metric(), dimensions=[])
    with pytest.raises(ValidationError):
        validate_merged_bullet_form_data(
            {**map_bullet_config(config), "groupby": [dimension]}, config
        )


@pytest.mark.parametrize("number_format", ["DURATION", "MEMORY_BINARY"])
def test_bullet_raw_validation_skips_formatter_but_keeps_numeric_checks(
    number_format: str,
) -> None:
    """Unsupported preview presets cannot hide invalid metric output."""
    form_data = {"metric": "Revenue", "y_axis_format": number_format}
    result = {"queries": [{"data": [{"Revenue": "not numeric"}]}]}
    plugin = BulletChartPlugin()
    normalized = plugin.normalize_query_result(result, form_data)
    assert isinstance(normalized, ChartError)
    assert normalized.error_type == "MalformedBulletOutput"
    rows, error = plugin.sanitize_data_rows(result["queries"][0]["data"], form_data)
    assert rows == []
    assert error is not None
    assert error.error_type == "MalformedBulletOutput"
    with pytest.raises(BulletOutputError) as failure:
        resolve_bullet_render_model([{"Revenue": 1024}], form_data)
    assert failure.value.error_type == "UnsupportedFormat"


@pytest.mark.parametrize(
    ("groupby", "field"),
    [
        ("Region", "Region"),
        (["Region"], "Region"),
        ({"expressionType": "SQL", "sqlExpression": "UPPER(Region)"}, "UPPER(Region)"),
        (
            [{"expressionType": "SQL", "sqlExpression": "UPPER(Region)"}],
            "UPPER(Region)",
        ),
    ],
)
def test_bullet_saved_groupby_follows_native_ensure_is_array_and_label(
    groupby: Any, field: str
) -> None:
    """Scalar and unlabeled SQL groupings read/export/preview like Explore."""
    form_data = {"viz_type": "bullet", "metric": "SavedRevenue", "groupby": groupby}
    rows = [{field: "EU", "SavedRevenue": 75}, {field: "US", "SavedRevenue": 50}]

    model = resolve_bullet_render_model(rows, form_data)
    assert model.dimensions == [field]
    exposed, error = BulletChartPlugin().sanitize_data_rows(rows, form_data)
    assert error is None
    assert [row[field] for row in exposed] == ["EU", "US"]
    ascii_preview = _generate_ascii_preview_from_data(rows, form_data)
    assert "EU" in ascii_preview.ascii_content
    assert "US" in ascii_preview.ascii_content


@pytest.mark.asyncio
async def test_saved_bullet_scalar_groupby_resolves_sort_update() -> None:
    """A scalar saved hierarchy is one dimension, not one per character."""
    persisted = await _run_saved_bullet_update(
        {"viz_type": "bullet", "metric": "SavedRevenue", "groupby": "Region"},
        {
            "metric": {"name": "SavedRevenue", "saved_metric": True},
            "order_by": [{"column": "Region", "ascending": True}],
        },
    )
    assert persisted["groupby"] == ["Region"]
    assert persisted["orderby"] == [["Region", True]]


@pytest.mark.parametrize("path", ["merge", "save"])
def test_bullet_labels_update_preserves_native_query_context(path: str) -> None:
    """Presentation-only updates keep inherited dashboard/native predicates."""
    extra_form_data = {
        "filters": [{"col": "Region", "op": "IN", "val": ["EU"]}],
        "time_range": "Last year",
    }
    extra_filters = [{"col": "Region", "op": "in", "val": ["EU"]}]
    existing = {
        "viz_type": "bullet",
        "datasource": "7__table",
        "metric": "SavedRevenue",
        "groupby": ["Region"],
        "extra_form_data": extra_form_data,
        "extra_filters": extra_filters,
    }
    config = BulletChartConfig(
        metric={"name": "SavedRevenue", "saved_metric": True}, show_labels=True
    )
    if path == "merge":
        merged = BulletChartPlugin().merge_update_form_data(
            existing, map_bullet_config(config), config, dataset_rebind=False
        )
        assert merged is not None
        assert validate_merged_bullet_form_data(merged, config) is not None
    else:
        chart = SimpleNamespace(
            id=9,
            datasource_id=7,
            slice_name="Saved Bullet",
            params=__import__("json").dumps(existing),
        )
        request = UpdateChartRequest(
            identifier=9, config=config, generate_preview=False
        )
        merged = _build_preview_form_data(request, chart, config)
        assert isinstance(merged, dict)
    assert merged["extra_form_data"] == extra_form_data
    assert merged["extra_filters"] == extra_filters
    assert merged["show_labels"] is True


@pytest.mark.parametrize("goal", [60, 80])
def test_bullet_ascii_shows_targets_with_default_label_toggles(goal: int) -> None:
    """Ranges and markers stay visible when show_labels/show_legend are false."""
    form_data = map_bullet_config(
        BulletChartConfig(
            metric={"name": "Revenue", "aggregate": "SUM", "label": "Revenue"},
            ranges=[100],
            markers=[goal],
        )
    )
    assert "show_labels" not in form_data
    assert "show_legend" not in form_data
    content = _generate_ascii_preview_from_data(
        [{"Revenue": 75}], form_data
    ).ascii_content
    assert "range Range: 100" in content
    assert f"marker Marker: {goal}" in content


@pytest.mark.asyncio
async def test_saved_bullet_labels_update_keeps_sql_dimension_label_sort() -> None:
    """A sort on a Custom SQL dimension's output alias is not a physical column."""
    dimension = {
        "expressionType": "SQL",
        "sqlExpression": "UPPER(Region)",
        "label": "RegionUpper",
    }
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "groupby": [dimension],
            "orderby": [["RegionUpper", True]],
        },
        {
            "metric": {"name": "SavedRevenue", "saved_metric": True},
            "show_labels": True,
        },
    )
    assert persisted["groupby"] == [dimension]
    assert persisted["orderby"] == [["RegionUpper", True]]


def test_bullet_native_validation_resolves_sort_by_adhoc_column_label() -> None:
    """Compile validation mirrors get_sqla_query's labelled adhoc-column lookup."""
    from superset.mcp_service.chart.compile import _native_reference_error

    dimension = {
        "expressionType": "SQL",
        "sqlExpression": "UPPER(Region)",
        "label": "RegionUpper",
    }
    context = DatasetContext(
        id=7,
        table_name="sales",
        database_name="main",
        available_columns=[{"name": "Region", "type": "VARCHAR"}],
        available_metrics=[{"name": "SavedRevenue"}],
    )
    form_data = {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "groupby": [dimension],
        "orderby": [["RegionUpper", True]],
    }
    with patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="base",
    ):
        for strict in (False, True):
            assert (
                _native_reference_error(
                    form_data, context, 7, strict_all_form_refs=strict
                )
                is None
            )
            # An alias that is not a selected column still fails closed.
            missing = {**form_data, "orderby": [["Missing", True]]}
            assert (
                _native_reference_error(
                    missing, context, 7, strict_all_form_refs=strict
                )
                is not None
            )


@pytest.mark.asyncio
async def test_saved_bullet_labels_update_keeps_independent_ranking_metric() -> None:
    """A saved metric that ranks but is not displayed survives role-preserving
    updates, so ``row_limit: 1`` still selects the same top category."""
    sales = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "Revenue"},
        "aggregate": "SUM",
        "label": "SUM(Revenue)",
    }
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": sales,
            "groupby": ["Region"],
            "orderby": [["SavedRevenue", False]],
            "row_limit": 1,
        },
        {"metric": _simple_metric("Revenue"), "show_labels": True},
    )
    assert persisted["orderby"] == [["SavedRevenue", False]]
    assert persisted["row_limit"] == 1
    query = build_query_dicts_from_form_data(persisted, 7, "table")[0]
    assert query["orderby"] == [["SavedRevenue", False]]


@pytest.mark.asyncio
async def test_saved_bullet_restated_dimensions_keep_independent_sort() -> None:
    """Restating the saved hierarchy does not re-author the inherited sort."""
    sales = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "Revenue"},
        "aggregate": "SUM",
        "label": "SUM(Revenue)",
    }
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": sales,
            "groupby": ["Region"],
            "orderby": [["SavedRevenue", False]],
        },
        {
            "metric": _simple_metric("Revenue"),
            "dimensions": [{"name": "Region"}],
            "show_labels": True,
        },
    )
    assert persisted["groupby"] == ["Region"]
    assert persisted["orderby"] == [["SavedRevenue", False]]


def test_bullet_update_merge_row_limit_omission_and_explicit_value() -> None:
    """An omitted limit keeps the saved value; an explicit one replaces it."""
    from superset.mcp_service.chart.chart_utils import merge_chart_form_data

    saved = {"viz_type": "bullet", "metric": "SUM(Revenue)", "row_limit": 15000}
    omitted = BulletChartConfig(metric=_simple_metric(), show_labels=True)
    merged = merge_chart_form_data(saved, map_bullet_config(omitted), omitted)
    assert merged["row_limit"] == 15000

    explicit = BulletChartConfig(metric=_simple_metric(), row_limit=25)
    merged = merge_chart_form_data(saved, map_bullet_config(explicit), explicit)
    assert merged["row_limit"] == 25

    unbounded = {"viz_type": "bullet", "metric": "SUM(Revenue)"}
    merged = merge_chart_form_data(unbounded, map_bullet_config(omitted), omitted)
    assert merged["row_limit"] == 10000


@pytest.mark.asyncio
async def test_saved_bullet_labels_update_persists_native_query_context() -> None:
    """The saved update path persists and compiles the inherited predicates."""
    extra_form_data = {"filters": [{"col": "Region", "op": "IN", "val": ["EU"]}]}
    persisted = await _run_saved_bullet_update(
        {
            "viz_type": "bullet",
            "metric": "SavedRevenue",
            "extra_form_data": extra_form_data,
            "extra_filters": [{"col": "Region", "op": "in", "val": ["EU"]}],
        },
        {
            "metric": {"name": "SavedRevenue", "saved_metric": True},
            "show_labels": True,
        },
    )
    assert persisted["extra_form_data"] == extra_form_data
    assert persisted["extra_filters"] == [{"col": "Region", "op": "in", "val": ["EU"]}]


def test_saved_bullet_params_without_viz_type_keep_native_hierarchy() -> None:
    """A Bullet saved without params.viz_type keeps its omitted hierarchy."""
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        viz_type="bullet",
        params=__import__("json").dumps(
            {"metric": "SavedRevenue", "groupby": ["Region"]}
        ),
    )
    request = UpdateChartRequest(
        identifier=9,
        config=BulletChartConfig(metric=_simple_metric("Revenue")),
        generate_preview=False,
    )
    payload = _build_update_payload(request, chart, request.config)
    assert isinstance(payload, dict)
    assert __import__("json").loads(payload["params"])["groupby"] == ["Region"]


def test_bullet_null_time_subject_marker_validates_with_filters() -> None:
    """An explicit subject clear is not an authored column, even with filters."""
    config = BulletChartConfig(
        metric=_simple_metric("Revenue"),
        temporal_column=None,
        filters=[{"column": "Status", "op": "=", "value": "Active"}],
    )
    form_data = {
        **map_bullet_config(config),
        MCP_DASHBOARD_TIME_FILTER_SUBJECT: None,
    }

    assert validate_merged_bullet_form_data(form_data, config) is not None


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("range_labels", ["r" * 200] * 100),
        ("marker_labels", ["m" * 200] * 100),
        ("marker_line_labels", ["l" * 200] * 100),
        ("ranges", [-2.2250738585072014e-308] * 100),
        ("markers", [-2.2250738585072014e-308] * 100),
        ("marker_lines", [-2.2250738585072014e-308] * 100),
    ],
)
def test_bullet_schema_maximum_presentation_controls_render(
    field: str, values: list[Any]
) -> None:
    """Every config the schema accepts must survive the joined native control."""
    config = BulletChartConfig(metric=_simple_metric(), **{field: values})
    mapped = map_bullet_config(config)
    assert len(mapped[field]) > 2000

    model = resolve_bullet_render_model([{"SUM(revenue)": 1.0}], mapped)
    assert getattr(model, field) == values


def test_bullet_native_order_aliases_are_concatenated_not_shadowed() -> None:
    config = BulletChartConfig.model_validate(
        {
            "viz_type": "bullet",
            "metric": "sales",
            "groupby": ["region"],
            "orderby": [],
            "order_by_cols": ['["sales", false]'],
            "row_limit": 1,
        }
    )
    assert [(item.column, item.ascending) for item in config.order_by] == [
        ("sales", False)
    ]

    both = BulletChartConfig.model_validate(
        {
            "viz_type": "bullet",
            "metric": "sales",
            "groupby": ["region"],
            "order_by_cols": ['["region", true]'],
            "orderby": [["sales", False]],
        }
    )
    assert [(item.column, item.ascending) for item in both.order_by] == [
        ("region", True),
        ("sales", False),
    ]


@pytest.mark.parametrize(
    ("request_cls", "extra"),
    [
        (GenerateChartRequest, {"dataset_id": 7}),
        (UpdateChartRequest, {"identifier": 7}),
        (UpdateChartPreviewRequest, {"dataset_id": 7, "form_data_key": "k"}),
    ],
)
def test_bullet_native_numeric_controls_parse_alike_on_request_paths(
    request_cls: Any, extra: dict[str, Any]
) -> None:
    native = {
        "viz_type": "bullet",
        "metric": "Revenue",
        "markers": "0x64",
        "ranges": "10, oops, 20",
    }
    direct = BulletChartConfig.model_validate(native)
    request = request_cls.model_validate({**extra, "config": native})
    assert isinstance(request.config, BulletChartConfig)
    assert request.config.markers == direct.markers == [100.0]
    assert request.config.ranges == direct.ranges == [10.0, 20.0]

    # Typed requests keep strict float validation for newly authored lists.
    with pytest.raises(ValidationError):
        request_cls.model_validate(
            {
                **extra,
                "config": {
                    "chart_type": "bullet",
                    "metric": "Revenue",
                    "markers": "0x64",
                },
            }
        )


@pytest.mark.parametrize("preview_first", [False, True])
def test_bullet_saved_update_filter_clear_drops_time_binding_marker(
    preview_first: bool,
) -> None:
    existing = _saved_bullet_with_filters()
    assert existing[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "OrderDate"
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    config = BulletChartConfig(metric=_simple_metric("Revenue"), filters=[])
    request = UpdateChartRequest(identifier=9, config=config)
    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        if preview_first:
            merged = _build_preview_form_data(request, chart, config)
            assert isinstance(merged, dict)
        else:
            payload = _build_update_payload(request, chart, config)
            assert isinstance(payload, dict)
            merged = __import__("json").loads(payload["params"])

    assert merged.get("adhoc_filters", []) == []
    assert MCP_DASHBOARD_TIME_FILTER_SUBJECT not in merged
    assert validate_merged_bullet_form_data(merged, config) is not None


def test_bullet_explicit_filters_and_range_without_saved_binding_keep_range() -> None:
    """A range sent with filters is not dropped when no saved binding exists."""
    existing = {
        "viz_type": "bullet",
        "metric": "SavedRevenue",
        "adhoc_filters": [],
    }
    config = BulletChartConfig(
        metric=_simple_metric(),
        filters=[{"column": "region", "op": "=", "value": "North"}],
        time_range="Last month",
    )
    with (
        patch(
            "superset.mcp_service.chart.chart_utils._find_dataset_by_id_or_uuid",
            return_value=_orm_dataset(),
        ),
        patch(
            "superset.mcp_service.chart.chart_utils._is_temporal_for_dashboard_binding",
            return_value=True,
        ),
    ):
        mapped = map_config_to_form_data(config, dataset_id=7)
    merge_update_form_data(existing, mapped, config)

    filters = mapped["adhoc_filters"]
    assert [f["subject"] for f in filters] == ["region", "OrderDate"]
    assert filters[1]["operator"] == "TEMPORAL_RANGE"
    assert filters[1]["comparator"] == "Last month"
    assert mapped[MCP_DASHBOARD_TIME_FILTER_SUBJECT] == "OrderDate"


def test_bullet_raw_rows_keep_shared_limit_for_long_dimension_text() -> None:
    """The preview label bound does not reject raw get-data/export rows."""
    form_data = {"viz_type": "bullet", "metric": "SavedRevenue", "groupby": ["Region"]}
    long_value = "x" * 2001
    rows = [{"Region": long_value, "SavedRevenue": 75}]
    result = {"queries": [{"data": rows}]}

    plugin = BulletChartPlugin()
    assert plugin.normalize_query_result(result, form_data) is result
    exposed, error = plugin.sanitize_data_rows(rows, form_data)
    assert error is None
    assert exposed == [{"Region": long_value, "SavedRevenue": 75}]
    # Rendered labels keep the bound.
    assert isinstance(plugin.ascii_preview(rows, form_data, 80), ChartError)
    with pytest.raises(BulletOutputError, match="exceeds the size limit"):
        resolve_bullet_render_model(rows, form_data)


@pytest.mark.parametrize("label", [None, "", "Total Revenue"])
@pytest.mark.parametrize("sort_alias", ["orderby", "order_by_cols"])
def test_bullet_native_sql_metric_sort_uses_metric_output_label(
    label: str | None, sort_alias: str
) -> None:
    """Native SQL metric sorts share the metric's fallback output label."""
    metric = {"expressionType": "SQL", "sqlExpression": "SUM(revenue)"}
    if label is not None:
        metric["label"] = label
    entry = [metric, False]
    native: dict[str, Any] = {
        "viz_type": "bullet",
        "metric": metric,
        sort_alias: [json.dumps(entry)] if sort_alias == "order_by_cols" else [entry],
    }

    config = BulletChartConfig.model_validate(native)
    output_label = label or "SUM(revenue)"
    assert config.metric.label == output_label
    assert config.order_by[0].column == output_label
    mapped = map_bullet_config(config)
    assert mapped["metric"]["label"] == output_label
    assert mapped["orderby"] == [[mapped["metric"], False]]


@pytest.mark.parametrize(
    "saved_groupby,collision",
    [
        (["year"], "year"),
        (
            [
                {
                    "expressionType": "SQL",
                    "sqlExpression": "EXTRACT(YEAR FROM ordered_at)",
                    "label": "order_year",
                }
            ],
            "order_year",
        ),
    ],
)
def test_bullet_partial_metric_update_rejects_inherited_dimension_collision(
    saved_groupby: list[Any], collision: str
) -> None:
    """A metric-only update must not alias the metric to an inherited dimension.

    Omitted ``dimensions`` keep the saved hierarchy, so the metric output label
    is checked against that final hierarchy rather than only authored roles.
    """
    existing = {
        "viz_type": "bullet",
        "metric": "old_metric",
        "groupby": saved_groupby,
    }
    chart = SimpleNamespace(
        id=9,
        datasource_id=7,
        slice_name="Saved Bullet",
        params=__import__("json").dumps(existing),
    )
    config = BulletChartConfig(
        metric={"name": "revenue", "aggregate": "SUM", "label": collision}
    )
    request = UpdateChartRequest(identifier=9, config=config, generate_preview=False)

    payload = _build_update_payload(request, chart, config)
    assert isinstance(payload, dict)
    persisted = __import__("json").loads(payload["params"])
    preview = _build_preview_form_data(request, chart, config)
    assert isinstance(preview, dict)
    for merged in (persisted, preview):
        # Both update paths keep the saved hierarchy beside the new metric.
        assert merged["groupby"] == saved_groupby
        with pytest.raises(ValueError, match="conflicts with a dimension"):
            BulletChartPlugin().validate_merged_form_data(
                merged, None, update_config=config
            )


def test_bullet_partial_metric_update_keeps_distinct_inherited_hierarchy() -> None:
    existing = {"viz_type": "bullet", "metric": "old_metric", "groupby": ["year"]}
    config = BulletChartConfig(
        metric={"name": "revenue", "aggregate": "SUM", "label": "Total"}
    )
    merged = {**existing, **map_bullet_config(config), "groupby": ["year"]}

    assert validate_merged_bullet_form_data(merged, config) is not None


def test_validation_pipeline_reports_ambiguous_bullet_reference_error_code() -> None:
    """The pipeline itself fails closed with the ambiguity error contract."""
    context = DatasetContext(
        id=7,
        table_name="sales",
        schema=None,
        database_name="main",
        available_columns=[
            {"name": "Revenue", "type": "NUMERIC", "is_numeric": True},
            {"name": "Region", "type": "VARCHAR"},
            {"name": "region", "type": "VARCHAR"},
        ],
        available_metrics=[],
    )
    request_data = {
        "dataset_id": 7,
        "config": {
            "chart_type": "bullet",
            "metric": {"name": "Revenue", "aggregate": "SUM"},
            "dimensions": [{"name": "rEgIoN"}],
        },
    }
    with (
        patch.object(ValidationPipeline, "_get_dataset_context", return_value=context),
        patch.object(
            ValidationPipeline, "_validate_runtime", return_value=(True, None)
        ),
    ):
        result = ValidationPipeline.validate_request_with_warnings(request_data)

    assert result.is_valid is False
    assert result.error is not None
    assert result.error.error_code == "AMBIGUOUS_COLUMN_REFERENCE"
    assert result.error.error_type == "ambiguous_column_reference"
    assert "differ only by case" in result.error.details


def test_bullet_ranges_update_resets_stale_range_colors() -> None:
    """Replacing `ranges` without `range_colors` must not re-apply the old
    per-band colors by position to the new thresholds."""
    from superset.mcp_service.chart.chart_utils import merge_bullet_form_data

    existing = {
        "viz_type": "bullet",
        "ranges": "50,100",
        "range_colors": ["#ff0000", "#00ff00"],
    }
    replaced = {"viz_type": "bullet", "ranges": "100,200,300"}
    merge_bullet_form_data(existing, replaced)
    assert replaced["range_colors"] == []

    untouched = {"viz_type": "bullet"}
    merge_bullet_form_data(existing, untouched)
    assert untouched["range_colors"] == ["#ff0000", "#00ff00"]
