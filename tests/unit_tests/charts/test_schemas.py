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

import inspect
from datetime import datetime
from typing import Any

import pandas as pd
import pytest
from flask import current_app
from jsonschema import validate as validate_json_schema
from jsonschema.exceptions import ValidationError as JSONSchemaValidationError
from marshmallow import fields as marshmallow_fields, Schema, ValidationError
from marshmallow.validate import OneOf
from pytest_mock import MockerFixture

from superset.charts import schemas as chart_schemas
from superset.charts.schemas import (
    AnnotationLayerSchema,
    chart_get_list_schema,
    ChartDataAdhocMetricSchema,
    ChartDataAggregateOptionsSchema,
    ChartDataBoxplotOptionsSchema,
    ChartDataExtrasSchema,
    ChartDataFilterSchema,
    ChartDataPivotOptionsSchema,
    ChartDataPostProcessingOperationSchema,
    ChartDataProphetOptionsSchema,
    ChartDataQueryObjectSchema,
    ChartDataResponseResult,
    ChartDataRollingOptionsSchema,
    ChartDataTimingSchema,
    ChartPostSchema,
    ChartPutSchema,
    DEFAULT_MAX_PROPHET_PERIODS,
    get_max_prophet_periods,
    get_prophet_time_grain_choices,
    get_time_grain_choices,
    MAX_VIZ_TYPE_LENGTH,
    MAX_VIZ_TYPE_ORDER_LENGTH,
)
from superset.utils.pandas_postprocessing.utils import PROPHET_TIME_GRAIN_MAP


@pytest.mark.parametrize("points", [20, 100, 500])
@pytest.mark.parametrize("bandwidth", [0.1, 1.0, 5.0])
def test_boxplot_schema_accepts_density_settings(points: int, bandwidth: float) -> None:
    """The documented density ranges match runtime validation."""
    options = {
        "whisker_type": "tukey",
        "density_points": points,
        "density_bandwidth": bandwidth,
    }
    assert ChartDataBoxplotOptionsSchema().load(options) == options


@pytest.mark.parametrize(
    "options",
    [{"whisker_type": "tukey"}, {"whisker_type": "tukey", "density_points": None}],
)
def test_boxplot_schema_does_not_enable_density_by_default(
    options: dict[str, object],
) -> None:
    """Loading a legacy request never injects a density point default."""
    assert ChartDataBoxplotOptionsSchema().load(options) == options


@pytest.mark.parametrize(
    "field,value",
    [
        ("density_points", 19),
        ("density_points", 501),
        ("density_points", 100.5),
        ("density_points", True),
        ("density_points", "100"),
        ("density_bandwidth", 0.05),
        ("density_bandwidth", 5.1),
        ("density_bandwidth", True),
        ("density_bandwidth", None),
        ("density_bandwidth", float("nan")),
        ("density_bandwidth", float("inf")),
    ],
)
def test_boxplot_schema_rejects_invalid_density_settings(
    field: str, value: object
) -> None:
    """Invalid limits and types cannot load through the boxplot schema."""
    with pytest.raises(ValidationError) as exc_info:
        ChartDataBoxplotOptionsSchema().load({"whisker_type": "tukey", field: value})
    assert field in exc_info.value.messages


def test_chart_get_list_schema_accepts_viz_type_display_order() -> None:
    validate_json_schema(
        instance={
            "order_column": "viz_type",
            "viz_type_order": ["slug_z", "slug_a"],
        },
        schema=chart_get_list_schema,
    )
    validate_json_schema(
        instance={"order_column": "viz_type", "viz_type_order": []},
        schema=chart_get_list_schema,
    )


@pytest.mark.parametrize(
    "viz_type_order",
    [
        "slug_a",
        [1],
        ["slug_a", "slug_a"],
        ["a" * (MAX_VIZ_TYPE_LENGTH + 1)],
        [f"slug_{index}" for index in range(MAX_VIZ_TYPE_ORDER_LENGTH + 1)],
    ],
)
def test_chart_get_list_schema_rejects_invalid_viz_type_display_order(
    viz_type_order: object,
) -> None:
    with pytest.raises(JSONSchemaValidationError):
        validate_json_schema(
            instance={
                "order_column": "viz_type",
                "viz_type_order": viz_type_order,
            },
            schema=chart_get_list_schema,
        )


def test_get_time_grain_choices(app_context: None) -> None:
    """Test that get_time_grain_choices returns values with config addons"""
    # Save original config
    original_addons = current_app.config.get("TIME_GRAIN_ADDONS", {})

    try:
        # Test with no addons
        current_app.config["TIME_GRAIN_ADDONS"] = {}
        choices = get_time_grain_choices()
        # Should have at least the basic time grains
        assert "P1D" in choices
        assert "P1W" in choices
        assert "P1M" in choices
        assert "P1Y" in choices

        # Test with addons
        current_app.config["TIME_GRAIN_ADDONS"] = {
            "PT5M": "5 minutes",
            "P2W": "2 weeks",
        }
        choices = get_time_grain_choices()
        assert "PT5M" in choices
        assert "P2W" in choices
        assert "P1D" in choices  # Still has built-in choices
    finally:
        # Restore original config
        current_app.config["TIME_GRAIN_ADDONS"] = original_addons


def test_chart_data_timing_schema_validates_version(app_context: None) -> None:
    schema = ChartDataTimingSchema()
    payload = {
        "version": 1,
        "query": {
            "query_planning_ms": 1.0,
            "cache_resolution_ms": 2.0,
            "data_acquisition_ms": None,
            "payload_assembly_ms": 4.0,
            "total_ms": 10.0,
        },
    }

    assert schema.load(payload)["version"] == 1

    with pytest.raises(ValidationError) as exc_info:
        schema.load({**payload, "version": 2})
    assert "version" in exc_info.value.messages


def test_chart_data_response_is_cached_is_required_and_nullable() -> None:
    """Cache misses, including forced refreshes, return null in the response."""
    schema: ChartDataResponseResult = ChartDataResponseResult(only=("is_cached",))

    assert schema.load({"is_cached": None})["is_cached"] is None
    assert schema.load({"is_cached": True})["is_cached"] is True
    assert schema.load({"is_cached": False})["is_cached"] is False
    with pytest.raises(ValidationError):
        schema.load({})


def test_chart_data_response_timing_is_optional_but_never_null(
    app_context: None,
) -> None:
    timing_field = ChartDataResponseResult().fields["timing"]
    timing_payload = {
        "version": 1,
        "query": {
            "query_planning_ms": 1.0,
            "cache_resolution_ms": 2.0,
            "data_acquisition_ms": None,
            "payload_assembly_ms": 4.0,
            "total_ms": 10.0,
        },
    }

    assert timing_field.required is False
    assert timing_field.deserialize(timing_payload) == timing_payload
    with pytest.raises(ValidationError):
        timing_field.deserialize(None)


def test_chart_data_prophet_options_schema_time_grain_validation(
    app_context: None,
) -> None:
    """Test that ChartDataProphetOptionsSchema validates time_grain choices"""
    schema = ChartDataProphetOptionsSchema()

    # Valid time grain should pass
    valid_data = {
        "time_grain": "P1D",
        "periods": 7,
        "confidence_interval": 0.8,
    }
    result = schema.load(valid_data)
    assert result["time_grain"] == "P1D"

    # Invalid time grain should fail
    invalid_data = {
        "time_grain": "invalid_grain",
        "periods": 7,
        "confidence_interval": 0.8,
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(invalid_data)
    assert "time_grain" in exc_info.value.messages
    assert "Must be one of" in str(exc_info.value.messages["time_grain"])

    # Empty time grain should fail (required field)
    missing_data = {
        "periods": 7,
        "confidence_interval": 0.8,
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(missing_data)
    assert "time_grain" in exc_info.value.messages


VALID_QUERY_CONTEXT = (
    '{"datasource": {"id": 1, "type": "table"}, "queries": [{"metrics": ["count"]}]}'
)


def test_chart_put_schema_query_context_json_validation(
    app_context: None,
) -> None:
    """ChartPutSchema.query_context must reject invalid JSON (parity with POST)."""
    schema = ChartPutSchema()

    # Valid, complete JSON passes
    assert (
        schema.load({"query_context": VALID_QUERY_CONTEXT})["query_context"]
        == VALID_QUERY_CONTEXT
    )

    # None is allowed (allow_none)
    assert schema.load({"query_context": None})["query_context"] is None

    # Invalid JSON is rejected
    with pytest.raises(ValidationError) as exc_info:
        schema.load({"query_context": "{not valid json"})
    assert "query_context" in exc_info.value.messages


def test_chart_put_schema_query_context_requires_datasource_and_queries(
    app_context: None,
) -> None:
    """apache/superset#35774: a query_context missing 'datasource' or 'queries'
    must be rejected at save time -- QueryContextFactory.create() requires both
    as keyword-only arguments, so a chart saved without them fails every
    subsequent read with a raw TypeError instead of a clear validation error."""
    schema = ChartPutSchema()

    with pytest.raises(ValidationError) as exc_info:
        schema.load({"query_context": '{"queries": [{"metrics": ["count"]}]}'})
    assert "query_context" in exc_info.value.messages

    with pytest.raises(ValidationError) as exc_info:
        schema.load({"query_context": '{"datasource": {"id": 1, "type": "table"}}'})
    assert "query_context" in exc_info.value.messages


def test_chart_post_schema_query_context_requires_datasource_and_queries(
    app_context: None,
) -> None:
    """Same required-fields validation as PUT, on the POST schema."""
    schema = ChartPostSchema()
    base = {
        "slice_name": "test",
        "datasource_id": 1,
        "datasource_type": "table",
    }

    with pytest.raises(ValidationError) as exc_info:
        schema.load({**base, "query_context": '{"queries": [{}]}'})
    assert "query_context" in exc_info.value.messages

    assert (
        schema.load({**base, "query_context": VALID_QUERY_CONTEXT})["query_context"]
        == VALID_QUERY_CONTEXT
    )


@pytest.mark.parametrize("name", [" \ufeff\t", "   ", "\t\n", "\u00a0"])
def test_chart_post_schema_rejects_blank_names(name: str, app_context: None) -> None:
    """POST rejects whitespace-only and BOM-only names."""
    with pytest.raises(ValidationError) as exc_info:
        ChartPostSchema().load(
            {"slice_name": name, "datasource_id": 1, "datasource_type": "table"}
        )

    assert exc_info.value.messages == {
        "slice_name": ["Name cannot consist of whitespace only."]
    }


@pytest.mark.parametrize("name", [" \ufeff\t", "   ", "\t\n", "\u00a0"])
def test_chart_put_schema_leaves_blank_names_to_the_command(
    name: str, app_context: None
) -> None:
    """PUT loads a blank name: UpdateChartCommand checks it only when it
    differs from the stored name, which the schema can't see."""
    assert ChartPutSchema().load({"slice_name": name})["slice_name"] == name


def test_chart_schema_preserves_whitespace_in_valid_name(app_context: None) -> None:
    """PUT retains empty names and valid chart names keep their whitespace."""
    name = "  Sales chart  "
    assert (
        ChartPostSchema().load(
            {"slice_name": name, "datasource_id": 1, "datasource_type": "table"}
        )["slice_name"]
        == name
    )
    assert ChartPutSchema().load({"slice_name": name})["slice_name"] == name
    assert ChartPutSchema().load({"slice_name": None})["slice_name"] is None
    assert ChartPutSchema().load({"slice_name": ""})["slice_name"] == ""


def test_chart_data_prophet_options_schema_periods_range(
    app_context: None,
) -> None:
    """`periods` must be a bounded positive integer."""
    schema = ChartDataProphetOptionsSchema()
    base = {"time_grain": "P1D", "confidence_interval": 0.8}

    # Valid value passes
    assert schema.load({**base, "periods": 7})["periods"] == 7

    # Inclusive boundaries are accepted
    assert schema.load({**base, "periods": 1})["periods"] == 1
    assert schema.load({**base, "periods": 10000})["periods"] == 10000

    # Zero rejected (at least one period must be forecast)
    with pytest.raises(ValidationError) as exc_info:
        schema.load({**base, "periods": 0})
    assert "periods" in exc_info.value.messages

    # Negative value rejected
    with pytest.raises(ValidationError) as exc_info:
        schema.load({**base, "periods": -1})
    assert "periods" in exc_info.value.messages

    # Excessively large value rejected (resource-exhaustion guard)
    with pytest.raises(ValidationError) as exc_info:
        schema.load({**base, "periods": 1_000_000})
    assert "periods" in exc_info.value.messages


def test_chart_data_rolling_options_schema_window_range(
    app_context: None,
) -> None:
    """`window` must be a bounded positive integer."""
    schema = ChartDataRollingOptionsSchema()
    # `columns` is required alongside `rolling_type`; both are parameters of
    # `rolling()` that have no default. This test is about `window`, so the
    # base payload just has to be otherwise valid.
    base = {"rolling_type": "mean", "columns": {"y": "y"}}

    # Valid value passes
    assert schema.load({**base, "window": 7})["window"] == 7

    # Inclusive boundaries are accepted
    assert schema.load({**base, "window": 1})["window"] == 1
    assert schema.load({**base, "window": 10000})["window"] == 10000

    # Zero window rejected (rolling requires window > 0)
    with pytest.raises(ValidationError) as exc_info:
        schema.load({**base, "window": 0})
    assert "window" in exc_info.value.messages

    # Excessively large window rejected
    with pytest.raises(ValidationError) as exc_info:
        schema.load({**base, "window": 1_000_000})
    assert "window" in exc_info.value.messages


def test_chart_data_query_object_schema_time_grain_sqla_validation(
    app_context: None,
) -> None:
    """Test that ChartDataQueryObjectSchema validates time_grain_sqla in extras"""
    schema = ChartDataQueryObjectSchema()

    # Valid time grain should pass (time_grain_sqla is in extras)
    valid_data = {
        "datasource": {"type": "table", "id": 1},
        "metrics": ["count"],
        "extras": {
            "time_grain_sqla": "P1W",
        },
    }
    result = schema.load(valid_data)
    assert "extras" in result
    assert result["extras"]["time_grain_sqla"] == "P1W"

    # Invalid time grain should fail
    invalid_data = {
        "datasource": {"type": "table", "id": 1},
        "metrics": ["count"],
        "extras": {
            "time_grain_sqla": "not_a_grain",
        },
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(invalid_data)
    assert "extras" in exc_info.value.messages
    assert "time_grain_sqla" in exc_info.value.messages["extras"]
    assert "Must be one of" in str(exc_info.value.messages["extras"]["time_grain_sqla"])

    # None should be allowed (allow_none=True)
    none_data = {
        "datasource": {"type": "table", "id": 1},
        "metrics": ["count"],
        "extras": {
            "time_grain_sqla": None,
        },
    }
    result = schema.load(none_data)
    assert result["extras"]["time_grain_sqla"] is None


def test_chart_data_query_object_schema_deprecated_fields_renamed(
    app_context: None,
) -> None:
    """Deprecated query object fields are renamed to their canonical names."""
    schema = ChartDataQueryObjectSchema()

    # groupby alone → becomes columns
    result = schema.load({"groupby": ["country_name"]})
    assert result.get("columns") == ["country_name"]
    assert "groupby" not in result

    # groupby overwrites columns when both are provided
    result = schema.load({"groupby": ["region"], "columns": ["country_name"]})
    assert result.get("columns") == ["region"]
    assert "groupby" not in result

    # empty groupby is discarded; existing columns is preserved
    result = schema.load({"groupby": [], "columns": ["country_name"]})
    assert result.get("columns") == ["country_name"]
    assert "groupby" not in result

    # null groupby is discarded; existing columns is preserved (allow_none=True)
    result = schema.load({"groupby": None, "columns": ["country_name"]})
    assert result.get("columns") == ["country_name"]
    assert "groupby" not in result

    # no groupby → columns passes through unchanged
    result = schema.load({"columns": ["country_name"]})
    assert result.get("columns") == ["country_name"]
    assert "groupby" not in result

    # granularity_sqla → granularity
    result = schema.load({"granularity_sqla": "ds"})
    assert result.get("granularity") == "ds"
    assert "granularity_sqla" not in result

    # timeseries_limit → series_limit
    result = schema.load({"timeseries_limit": 5})
    assert result.get("series_limit") == 5
    assert "timeseries_limit" not in result

    # timeseries_limit_metric → series_limit_metric
    result = schema.load({"timeseries_limit_metric": "count"})
    assert result.get("series_limit_metric") == "count"
    assert "timeseries_limit_metric" not in result


@pytest.mark.parametrize(
    "app",
    [{"TIME_GRAIN_ADDONS": {"PT7M": "7 minutes"}}],
    indirect=True,
)
def test_time_grain_validation_with_config_addons(app_context: None) -> None:
    """
    Test that custom TIME_GRAIN_ADDONS are accepted by ChartDataExtrasSchema
    (SQLA) but rejected by ChartDataProphetOptionsSchema (which only supports
    mapped Prophet grains).
    """
    # Custom addon grain is valid for SQLA time grain
    extras_schema = ChartDataExtrasSchema()
    extras_result = extras_schema.load({"time_grain_sqla": "PT7M"})
    assert extras_result["time_grain_sqla"] == "PT7M"

    # Custom addon grain is not supported by Prophet and should be rejected
    prophet_schema = ChartDataProphetOptionsSchema()
    custom_data = {
        "time_grain": "PT7M",
        "periods": 5,
        "confidence_interval": 0.9,
    }
    with pytest.raises(ValidationError) as exc_info:
        prophet_schema.load(custom_data)
    assert "time_grain" in exc_info.value.messages
    assert "Must be one of" in str(exc_info.value.messages["time_grain"])


def test_prophet_periods_within_bound(app_context: None) -> None:
    """Prophet periods within the configured bound are accepted"""
    schema = ChartDataProphetOptionsSchema()
    result = schema.load(
        {
            "time_grain": "P1D",
            "periods": 7,
            "confidence_interval": 0.8,
        }
    )
    assert result["periods"] == 7


def test_prophet_periods_over_max_rejected(app_context: None) -> None:
    """Prophet periods over the configured maximum raise a ValidationError"""
    schema = ChartDataProphetOptionsSchema()
    over_max = current_app.config.get("MAX_PROPHET_PERIODS", 10000) + 1
    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {
                "time_grain": "P1D",
                "periods": over_max,
                "confidence_interval": 0.8,
            }
        )
    assert "periods" in exc_info.value.messages


def test_prophet_periods_below_min_rejected(app_context: None) -> None:
    """Prophet periods below 1 raise a ValidationError"""
    schema = ChartDataProphetOptionsSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {
                "time_grain": "P1D",
                "periods": 0,
                "confidence_interval": 0.8,
            }
        )
    assert "periods" in exc_info.value.messages


def test_get_max_prophet_periods_coerces_string(app_context: None) -> None:
    """A string override (e.g. from an env var) is coerced to int, not crashed on"""
    original = current_app.config.get("MAX_PROPHET_PERIODS")
    try:
        current_app.config["MAX_PROPHET_PERIODS"] = "500"
        assert get_max_prophet_periods() == 500
    finally:
        if original is None:
            current_app.config.pop("MAX_PROPHET_PERIODS", None)
        else:
            current_app.config["MAX_PROPHET_PERIODS"] = original


def test_get_max_prophet_periods_invalid_falls_back(app_context: None) -> None:
    """Invalid or non-positive overrides fall back to the default bound"""
    original = current_app.config.get("MAX_PROPHET_PERIODS")
    try:
        for bad in ("not-a-number", -1, 0):
            current_app.config["MAX_PROPHET_PERIODS"] = bad
            assert get_max_prophet_periods() == DEFAULT_MAX_PROPHET_PERIODS
    finally:
        if original is None:
            current_app.config.pop("MAX_PROPHET_PERIODS", None)
        else:
            current_app.config["MAX_PROPHET_PERIODS"] = original


def test_prophet_periods_with_string_config_validates(app_context: None) -> None:
    """Validation works (no TypeError) when the config bound is a string"""
    original = current_app.config.get("MAX_PROPHET_PERIODS")
    try:
        current_app.config["MAX_PROPHET_PERIODS"] = "10"
        schema = ChartDataProphetOptionsSchema()
        result = schema.load(
            {"time_grain": "P1D", "periods": 7, "confidence_interval": 0.8}
        )
        assert result["periods"] == 7
        with pytest.raises(ValidationError):
            schema.load(
                {"time_grain": "P1D", "periods": 11, "confidence_interval": 0.8}
            )
    finally:
        if original is None:
            current_app.config.pop("MAX_PROPHET_PERIODS", None)
        else:
            current_app.config["MAX_PROPHET_PERIODS"] = original


def test_chart_external_url_accepts_https(app_context: None) -> None:
    """A valid https external_url is accepted"""
    schema = ChartPostSchema()
    result = schema.load(
        {
            "slice_name": "test",
            "datasource_id": 1,
            "datasource_type": "table",
            "external_url": "https://example.com/managed",
        }
    )
    assert result["external_url"] == "https://example.com/managed"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
    ],
)
def test_chart_external_url_rejects_non_http(app_context: None, url: str) -> None:
    """external_url rejects non-http(s) schemes"""
    schema = ChartPostSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {
                "slice_name": "test",
                "datasource_id": 1,
                "datasource_type": "table",
                "external_url": url,
            }
        )
    assert "external_url" in exc_info.value.messages


@pytest.mark.parametrize("url", ["https:foo", "http:bar", "https://", "//evil.com"])
def test_chart_external_url_rejects_non_absolute(app_context: None, url: str) -> None:
    """external_url rejects scheme-only / hostless / scheme-relative values"""
    schema = ChartPostSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {
                "slice_name": "test",
                "datasource_id": 1,
                "datasource_type": "table",
                "external_url": url,
            }
        )
    assert "external_url" in exc_info.value.messages


def test_chart_data_extras_rejects_system_sampling(app_context: None) -> None:
    """
    ``extras["system_sampling"]`` is a server-side marker (set by the samples
    query action) that routes physical-dataset sampling queries through the
    engine's bounded-read retry. It must never be settable through the
    chart-data API: this pins the schema's unknown-field rejection so a future
    ``unknown = INCLUDE`` (or an explicit field) cannot silently make an
    operator-limit-affecting flag client-controllable.
    """
    with pytest.raises(ValidationError) as exc_info:
        ChartDataExtrasSchema().load({"system_sampling": True})
    assert "system_sampling" in exc_info.value.messages


def _no_config_app(mocker: MockerFixture) -> None:
    """Make ``current_app.config`` raise as it does outside an app context."""
    app = mocker.MagicMock()
    type(app).config = mocker.PropertyMock(
        side_effect=RuntimeError("Working outside of application context.")
    )
    mocker.patch("superset.charts.schemas.current_app", app)


def test_post_processing_builtin_op_does_not_read_config(
    mocker: MockerFixture,
) -> None:
    """A built-in operation validates without dereferencing ``current_app``.

    Chart query schemas are loaded in places that have no app context (for
    example OpenAPI spec generation), so validating a built-in must not depend
    on one.
    """
    _no_config_app(mocker)
    schema = ChartDataPostProcessingOperationSchema()

    assert schema.load({"operation": "aggregate"})["operation"] == "aggregate"


def test_post_processing_unknown_op_outside_app_context(
    mocker: MockerFixture,
) -> None:
    """Outside an app context an unknown operation is a ValidationError.

    The missing config is treated as "no extra ops registered" rather than
    surfacing a RuntimeError to the caller.
    """
    _no_config_app(mocker)
    schema = ChartDataPostProcessingOperationSchema()

    with pytest.raises(ValidationError) as exc_info:
        schema.load({"operation": "not_a_real_op"})
    assert "operation" in exc_info.value.messages


def _custom_op(df: pd.DataFrame, **options: object) -> pd.DataFrame:
    """Named callable registered as an extra op — used in tests only."""
    return df


@pytest.mark.parametrize(
    "app",
    [{"EXTRA_PANDAS_POSTPROCESSING_OPS": [_custom_op]}],
    indirect=True,
)
def test_post_processing_extra_op_is_accepted(app_context: None) -> None:
    """An op registered via EXTRA_PANDAS_POSTPROCESSING_OPS validates by name."""
    schema = ChartDataPostProcessingOperationSchema()

    assert schema.load({"operation": "_custom_op"})["operation"] == "_custom_op"


@pytest.mark.parametrize("aggregate", ["MEDIAN", "STDDEV_SAMP", "VAR_SAMP"])
def test_chart_data_adhoc_metric_schema_accepts_extended_aggregates(
    app_context: None, aggregate: str
) -> None:
    """
    The chart-data REST schema's ``aggregate`` enum must stay in sync with
    ``EXTENDED_METRIC_AGGREGATES``, otherwise Swagger/generated clients
    reject requests using these compiler-supported aggregates.
    """
    schema = ChartDataAdhocMetricSchema()
    result = schema.load(
        {
            "expressionType": "SIMPLE",
            "aggregate": aggregate,
            "column": {"column_name": "value"},
        }
    )
    assert result["aggregate"] == aggregate


@pytest.mark.parametrize("operation", ["escape_separator", "unescape_separator"])
def test_post_processing_operation_schema_rejects_string_helpers(
    app_context: None, operation: str
) -> None:
    """`escape_separator`/`unescape_separator` are internal str -> str helpers,
    not DataFrame post-processing operations, and shouldn't validate as one."""
    schema = ChartDataPostProcessingOperationSchema()
    with pytest.raises(ValidationError):
        schema.load({"operation": operation, "options": {}})


def test_prophet_schema_advertises_only_resolvable_grains(app_context: None) -> None:
    """The grains the Prophet field advertises are exactly those prophet() maps.

    Asserted against the field's own validator rather than the helper, so that
    re-pointing it at the wider ``get_time_grain_choices()`` fails here.
    """
    field = ChartDataProphetOptionsSchema().fields["time_grain"]
    advertised = {
        choice
        for validator in field.validators
        if isinstance(validator, OneOf)
        for choice in validator.choices
    }
    assert advertised == set(PROPHET_TIME_GRAIN_MAP)
    assert advertised == set(get_prophet_time_grain_choices())


def test_prophet_choices_exclude_an_addon_the_shared_helper_includes(
    app_context: None,
) -> None:
    """A TIME_GRAIN_ADDONS key stays in ``get_time_grain_choices()``, not Prophet's.

    Asserted on the helpers, which is where the narrowing lives. A field's
    ``OneOf`` choices are evaluated once, when the schema module is imported, so
    the addon set here does not reach the field; the field-level guarantee is
    covered by ``test_prophet_schema_advertises_only_resolvable_grains``.
    """
    original_addons = current_app.config.get("TIME_GRAIN_ADDONS", {})

    try:
        current_app.config["TIME_GRAIN_ADDONS"] = {"PT7M": "7 minute"}

        # The shared helper still advertises the addon - it is not narrowed.
        assert "PT7M" in get_time_grain_choices()

        # Prophet does not, because it has no frequency to resolve it to.
        assert "PT7M" not in get_prophet_time_grain_choices()

        # The field rejects it as well, whatever TIME_GRAIN_ADDONS holds at
        # import time, because its choices come from the map.
        with pytest.raises(ValidationError) as exc_info:
            ChartDataProphetOptionsSchema().load(
                {"time_grain": "PT7M", "periods": 7, "confidence_interval": 0.8}
            )
        assert "time_grain" in exc_info.value.messages
    finally:
        current_app.config["TIME_GRAIN_ADDONS"] = original_addons


@pytest.mark.parametrize("grain", ["PT5S", "PT30S", "PT6H", "PT0.5H", "P0.25Y"])
def test_prophet_accepts_every_mapped_grain(app_context: None, grain: str) -> None:
    """Grains that resolve in the map load through the schema."""
    result = ChartDataProphetOptionsSchema().load(
        {"time_grain": grain, "periods": 7, "confidence_interval": 0.8}
    )
    assert result["time_grain"] == grain


def test_post_processing_option_schemas_match_their_functions(
    app_context: None,
) -> None:
    """Every documented post-processing option must be a real parameter.

    `QueryObject.exec_post_processing` dispatches with
    `getattr(pandas_postprocessing, operation)(df, **options)`, and the
    per-operation `options` dict is passed through unvalidated. So a field
    that appears in one of these schemas but not in the corresponding
    function signature is published in the OpenAPI spec as a valid option
    while raising `TypeError: <op>() got an unexpected keyword argument` --
    an HTTP 500 -- for any client that sends it.

    `ChartDataSortOptionsSchema` documented a required `columns` dict and an
    `aggregates` field, neither of which `sort()` accepts, and
    `ChartDataProphetOptionsSchema` documented `monthly_seasonality` where
    `prophet()` takes `daily_seasonality`.

    Only this direction is asserted. A parameter the schema omits is a
    documentation gap that still works when sent; a field the schema adds is
    a 500.
    """
    import inspect

    from marshmallow import Schema

    from superset.charts import schemas as chart_schemas
    from superset.utils import pandas_postprocessing

    # Keyed without underscores so that, say, `ChartDataGeohashDecodeOptionsSchema`
    # reaches `geohash_decode`. Resolving by a bare `getattr` on the lowercased
    # class name would miss every underscored operation, and missing ones would
    # be skipped silently rather than reported.
    operations = {
        name.replace("_", ""): name
        for name, _ in inspect.getmembers(pandas_postprocessing, inspect.isfunction)
    }

    mismatches = {}
    unresolved = []
    for name, schema_cls in vars(chart_schemas).items():
        if not (
            inspect.isclass(schema_cls)
            and issubclass(schema_cls, Schema)
            and name.startswith("ChartData")
            and name.endswith("OptionsSchema")
            # the base class the per-operation schemas derive from
            and schema_cls
            is not chart_schemas.ChartDataPostProcessingOperationOptionsSchema  # noqa: E501
        ):
            continue
        operation = operations.get(
            name[len("ChartData") : -len("OptionsSchema")].lower()
        )
        if operation is None:
            unresolved.append(name)
            continue
        function = getattr(pandas_postprocessing, operation)
        # `validate_column_args` wraps the operation; the signature worth
        # checking is the wrapped function's, not the decorator's `**options`.
        wrapped = function
        for cell in function.__closure__ or ():
            if inspect.isfunction(cell.cell_contents):
                wrapped = cell.cell_contents
        accepted = set(inspect.signature(wrapped).parameters) - {"df"}
        if undocumented := sorted(set(schema_cls().fields) - accepted):
            mismatches[f"{name} -> {operation}()"] = undocumented

    assert not unresolved, (
        "option schemas that could not be matched to a post-processing "
        f"operation, so they went unchecked: {unresolved}"
    )
    assert not mismatches, (
        "schema fields that the post-processing function does not accept "
        f"(each is a 500 for any client following the OpenAPI spec): {mismatches}"
    )


def test_schema_attributes_are_fields_not_tuples(app_context: None) -> None:
    """A trailing comma must not silently disable a field declaration.

    `groupby = (fields.List(...),)` is a one-element tuple, not a `Field`.
    Marshmallow only collects `Field` instances, so such an attribute is
    dropped from the schema entirely: it never reaches the OpenAPI spec and
    its `required=True` is never applied. Three declarations in this module
    had picked up that stray comma -- `ChartDataAggregateOptionsSchema.groupby`,
    `ChartDataRollingOptionsSchema.columns` and
    `ChartDataPivotOptionsSchema.index` -- each of them the parameter its
    post-processing operation cannot run without.
    """
    disabled: dict[str, list[str]] = {}
    for name, schema_cls in vars(chart_schemas).items():
        if not (inspect.isclass(schema_cls) and issubclass(schema_cls, Schema)):
            continue
        for attribute, value in vars(schema_cls).items():
            if isinstance(value, tuple) and any(
                isinstance(item, marshmallow_fields.Field) for item in value
            ):
                disabled.setdefault(name, []).append(attribute)

    assert not disabled, (
        "schema attributes wrapped in a tuple, so marshmallow ignores them "
        f"and they never reach the OpenAPI spec: {disabled}"
    )


def test_required_post_processing_options_are_documented(app_context: None) -> None:
    """The parameters these operations cannot run without must be published.

    `aggregate()`, `rolling()` and `pivot()` each take a parameter with no
    default; a client cannot call them successfully without it, so it has to
    appear in the spec.
    """
    assert "groupby" in ChartDataAggregateOptionsSchema().fields
    assert ChartDataAggregateOptionsSchema().fields["groupby"].required

    assert "index" in ChartDataPivotOptionsSchema().fields
    assert ChartDataPivotOptionsSchema().fields["index"].required

    assert "columns" in ChartDataRollingOptionsSchema().fields
    assert ChartDataRollingOptionsSchema().fields["columns"].required


def test_pivot_rejects_an_empty_index(app_context: None) -> None:
    """An empty `index` must be rejected at the schema boundary.

    `metadata={"minLength": 1}` is inert: metadata is not a validator, and
    `minLength` is the OpenAPI keyword for strings, not arrays (`minItems`).
    So the schema accepted `index=[]` while `pivot()` raises "Pivot operation
    requires at least one index".
    """
    with pytest.raises(ValidationError) as exc_info:
        ChartDataPivotOptionsSchema().load({"index": [], "aggregates": {}})
    assert "index" in exc_info.value.messages

    # a non-empty list still loads
    assert ChartDataPivotOptionsSchema().load(
        {"index": ["__timestamp"], "aggregates": {}}
    )["index"] == ["__timestamp"]


def test_aggregate_accepts_an_empty_groupby(app_context: None) -> None:
    """`groupby: []` is the global-aggregation case, not a malformed request.

    `aggregate()` branches on it explicitly -- an empty `groupby` groups the
    frame as a whole via `df.groupby(lambda _: True)` -- and the frontend's
    `aggregateOperator` emits `groupby: []` verbatim for every non-`LAST_VALUE`
    aggregation. A lower bound on this field would publish `minItems: 1` and
    so document Superset's own request as invalid.
    """
    assert (
        ChartDataAggregateOptionsSchema().load({"groupby": [], "aggregates": {}})[
            "groupby"
        ]
        == []
    )


def test_annotation_layer_schema_filters_override(app_context: None) -> None:
    """The ``filters`` override is an opt-in marker and only accepts null."""
    schema = AnnotationLayerSchema()
    layer: dict[str, Any] = {
        "name": "Problem orders",
        "show": True,
        "showMarkers": False,
        "sourceType": "table",
        "value": 1,
    }

    loaded = schema.load({**layer, "overrides": {"filters": None}})
    assert loaded["overrides"] == {"filters": None}
    assert schema.load({**layer, "overrides": None})["overrides"] is None
    assert "overrides" not in schema.load(layer)

    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {**layer, "overrides": {"filters": [{"col": "a", "op": "==", "val": 1}]}}
        )
    assert "overrides" in exc_info.value.messages


def test_filter_grain_null_selects_the_native_value(app_context: None) -> None:
    """`grain: null` asks for the native value; an omitted grain uses the default."""
    explicit: dict[str, object] = ChartDataFilterSchema().load(
        {"col": "event_time", "op": "==", "val": "2026-01-15", "grain": None}
    )
    assert "grain" in explicit
    assert explicit["grain"] is None
    assert "grain" not in ChartDataFilterSchema().load(
        {"col": "event_time", "op": "==", "val": "2026-01-15"}
    )


def test_put_schema_takes_only_a_naive_basis_changed_on(app_context: None) -> None:
    """The basis is compared with a naive column, so it can't carry an offset."""
    changed_on: str = "2026-12-22T10:00:00.123456"
    loaded: dict[str, object] = ChartPutSchema().load(
        {"query_context_basis_changed_on": changed_on}
    )
    assert loaded["query_context_basis_changed_on"] == datetime.fromisoformat(
        changed_on
    )
    for offset in ("Z", "+02:00"):
        with pytest.raises(ValidationError) as error:
            ChartPutSchema().load(
                {"query_context_basis_changed_on": f"{changed_on}{offset}"}
            )
        assert "query_context_basis_changed_on" in error.value.messages


def test_chart_data_response_documents_annotation_data_by_layer() -> None:
    """Annotation data is keyed by layer name; only native layers carry columns."""
    annotation_data = ChartDataResponseResult().fields["annotation_data"]
    assert isinstance(annotation_data, marshmallow_fields.Dict)
    assert isinstance(annotation_data.value_field, marshmallow_fields.Nested)
    layer_schema = annotation_data.value_field.schema
    assert layer_schema.validate({"records": [], "rejected_filter_columns": []}) == {}
    assert layer_schema.validate({"columns": ["start_dttm"], "records": []}) == {}
    assert "records" in layer_schema.validate({"columns": []})
