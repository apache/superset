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
from pydantic import BaseModel, Field
from superset_core.widgets import Widget, widget

from superset.widgets.registry import registry
from tests.unit_tests.widgets.series_widget import (
    series_widget,  # noqa: F401
    SeriesControls,
    WIDGET_TYPE,
)

pytestmark = pytest.mark.usefixtures("series_widget")


def _block(widget_type: str) -> type[Widget]:
    widget_cls = registry.get(widget_type)
    assert widget_cls is not None
    return widget_cls


def test_registry_lists_built_in_widget_types() -> None:
    ids = {cls.widget_type for cls in registry.values()}
    assert {"metric-tile", "ag-grid-table", "echarts"} <= ids


def test_core_contract_is_importable() -> None:
    # Extensions register widgets via exactly these two public symbols.
    assert Widget is not None
    assert callable(widget)


def test_duplicate_widget_type_raises_naming_both() -> None:
    @widget(widget_type="dup-test-widget", name="First")
    class First(Widget):
        controls_class = SeriesControls

    try:
        with pytest.raises(ValueError, match="already registered"):

            @widget(widget_type="dup-test-widget", name="Second")
            class Second(Widget):
                controls_class = SeriesControls
    finally:
        registry.pop("dup-test-widget", None)


def test_get_control_schema_base_shape() -> None:
    schema = _block(WIDGET_TYPE).get_control_schema(None, None)
    # Field order preserved (dataBinding before customize), $defs present.
    assert list(schema["properties"]) == [
        "dataBinding",
        "colorDimension",
        "customize",
    ]
    assert schema["required"] == ["dataBinding"]
    assert {"DataBinding", "Customization", "SeriesStyle"} <= set(schema["$defs"])


def test_get_control_schema_tolerates_invalid_values() -> None:
    # Partial / malformed control values during editing must not raise; the base
    # schema is returned instead.
    schema = _block(WIDGET_TYPE).get_control_schema(
        {"dataBinding": "not-an-object"}, None
    )
    assert "properties" in schema


def test_get_control_schema_accepts_camel_case_props() -> None:
    # node.props uses camelCase aliases; validation must accept them.
    schema = _block("metric-tile").get_control_schema(
        {"dataBinding": {"datasetId": 1, "metrics": ["count"]}, "decimals": 2}, None
    )
    assert "dataBinding" in schema["properties"]


def test_minimal_object_validates_against_model() -> None:
    # datasetId + metrics are the only mandatory leaves; everything else is
    # optional, so this minimal object is a valid instance.
    SeriesControls.model_validate(
        {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
    )


def test_validate_control_values_passes_for_valid_props() -> None:
    errors = _block(WIDGET_TYPE).validate_control_values(
        {
            "dataBinding": {
                "datasetId": 1,
                "metrics": ["count"],
                "dimensions": ["gender"],
            },
            "colorDimension": "gender",
        }
    )
    assert errors == []


def test_validate_control_values_flags_color_dimension_not_grouped() -> None:
    # colorDimension names a dimension that isn't in dataBinding.dimensions —
    # the declarative cross-field rule must surface an actionable error.
    errors = _block(WIDGET_TYPE).validate_control_values(
        {
            "dataBinding": {
                "datasetId": 1,
                "metrics": ["count"],
                "dimensions": ["name"],
            },
            "colorDimension": "gender",
        }
    )
    assert errors
    assert any("colorDimension" in error["message"] for error in errors)


def test_validate_control_values_rejects_unknown_fields() -> None:
    # Pydantic ignores undeclared fields, so an invented prop would be stored
    # and silently do nothing.
    errors = _block(WIDGET_TYPE).validate_control_values(
        {
            "dataBinding": {
                "datasetId": 1,
                "metrics": ["count"],
                "timeGrain": "P1M",
                "orderBy": [{"field": "count", "direction": "desc"}],
            },
            "colour": "red",
        }
    )
    assert sorted(error["loc"] for error in errors) == [
        ["colour"],
        ["dataBinding", "orderBy", "0", "direction"],
        ["dataBinding", "timeGrain"],
    ]
    assert {error["message"] for error in errors} == {"Unknown field"}


def test_validate_control_values_empty_when_no_values() -> None:
    # Nothing to validate (required-field checks live elsewhere).
    assert _block(WIDGET_TYPE).validate_control_values(None) == []


def test_data_binding_declares_column_and_metric_controls() -> None:
    schema = _block(WIDGET_TYPE).get_control_schema(None, None)
    data_binding_props = schema["$defs"]["DataBinding"]["properties"]
    assert data_binding_props["dimensions"]["x-control"] == "column-multi"
    assert data_binding_props["metrics"]["x-control"] == "metric-multi"


def test_data_binding_filters_are_in_the_schema_and_validated() -> None:
    widget = _block(WIDGET_TYPE)
    schema = widget.get_control_schema(None, None)
    filters = schema["$defs"]["DataBinding"]["properties"]["filters"]
    assert "column" in filters["description"]
    assert "sql" in filters["description"]

    def binding(*filters: dict[str, Any]) -> dict[str, Any]:
        return {
            "dataBinding": {"datasetId": 1, "metrics": ["count"], "filters": filters}
        }

    valid = binding(
        {"column": "country", "op": "=", "value": "FR"},
        {"sql": "SUM(revenue) > 100", "clause": "HAVING"},
    )
    assert widget.validate_control_values(valid) == []
    values = widget.controls_class.model_validate(valid).model_dump(by_alias=True)
    assert values["dataBinding"]["filters"] == [
        {"column": "country", "op": "=", "value": "FR"},
        {"sql": "SUM(revenue) > 100", "clause": "HAVING"},
    ]

    # Explore's adhoc shape, and a bare column/value, are refused on write
    # rather than stored and skipped at query time.
    for shape in (
        {"clause": "WHERE", "expressionType": "SIMPLE"},
        {"country": "FR"},
        {"column": "country", "op": "=", "value": ["FR"]},
    ):
        errors = widget.validate_control_values(binding(shape))
        assert errors, shape
        assert errors[0]["loc"][:3] == ["dataBinding", "filters", "0"]
        # One shape is checked, the one the keys say, and the union tag
        # pydantic adds is not a level of the stored value.
        assert errors[0]["loc"][3:] in ([], ["column"]), errors
    errors = widget.validate_control_values(
        binding({"sql": "a > 1", "clause": "where"})
    )
    assert [error["loc"] for error in errors] == [
        ["dataBinding", "filters", "0", "clause"]
    ]


def test_color_dimension_declares_column_control() -> None:
    schema = _block(WIDGET_TYPE).get_control_schema(None, None)
    assert schema["properties"]["colorDimension"]["x-control"] == "column"


def test_data_binding_schema_is_unchanged_after_metric_control_extraction() -> None:
    # Golden fixture captured before DataBinding composed MetricControl, via
    # registry.get("metric-tile").get_control_schema(None, None). Guards
    # against both the MetricControl extraction and the field_order fix
    # regressing the served schema — checked at the same boundary the
    # Inspector consumes, not just raw model_json_schema().
    schema = _block("metric-tile").get_control_schema(None, None)
    data_binding = schema["$defs"]["DataBinding"]

    assert list(data_binding["properties"]) == [
        "datasetId",
        "metrics",
        "dimensions",
        "filters",
        "orderBy",
        "rowLimit",
    ]
    assert data_binding["required"] == ["datasetId", "metrics"]
    assert data_binding["properties"]["metrics"] == {
        "description": (
            "Metrics to fetch. Each entry is a string naming a saved metric "
            'on the dataset (e.g. "count"), OR an ad-hoc aggregate object, '
            "either "
            '{"expressionType": "SIMPLE", "column": {"column_name": "<col>"}, '
            '"aggregate": "SUM"|"AVG"|"COUNT"|"COUNT_DISTINCT"|"MIN"|"MAX", '
            '"label": "<optional display label>"} '
            'or {"expressionType": "SQL", "sqlExpression": "<raw SQL '
            'expression, e.g. \\"SUM(sales)\\">", '
            '"label": "<optional display label>"}. Do not pass a raw SQL '
            "string directly in place of an entry — a plain string is always "
            "looked up as a saved-metric name, not evaluated as an "
            "expression; a SQL expression must be wrapped in the "
            '{"expressionType": "SQL", ...} object above.'
        ),
        "items": {},
        "title": "Metrics",
        "type": "array",
        "x-control": "metric-multi",
        "x-language": "json",
    }
    assert data_binding["properties"]["datasetId"] == {
        "description": "Numeric id of the dataset to query.",
        "title": "Dataset ID",
        "type": "integer",
    }
    assert data_binding["properties"]["dimensions"] == {
        "description": "Columns to group by (the categories / series).",
        "items": {"type": "string"},
        "title": "Dimensions",
        "type": "array",
        "x-control": "column-multi",
    }
    assert data_binding["properties"]["rowLimit"] == {
        "default": 1000,
        "description": "Maximum number of rows to fetch.",
        "minimum": 1,
        "title": "Row limit",
        "type": "integer",
    }


def test_data_binding_schema_unchanged_via_mcp_boundary() -> None:
    from superset.mcp_service.widgets.tool.get_widget_control_schema import (
        _get_widget_control_schema_impl,
    )

    # dataBinding is mandatory, so the minimal-viable pruning inlines it
    # (recursing into its own mandatory leaves) rather than leaving a $ref
    # into $defs -- a different code path through schema_tools.py than the
    # REST/get_control_schema boundary above, so this exercises the field
    # order fix against progressive disclosure too.
    result = _get_widget_control_schema_impl("metric-tile")
    data_binding = result["properties"]["dataBinding"]
    assert list(data_binding["properties"]) == [
        "datasetId",
        "metrics",
        "dimensions",
        "filters",
        "orderBy",
        "rowLimit",
    ]


def test_widget_registration_raises_on_cyclic_dependency() -> None:
    class _CyclicControls(BaseModel):
        a: dict[str, Any] = Field(
            default_factory=dict,
            json_schema_extra={"x-dynamic": True, "x-dependsOn": ["b"]},
        )
        b: dict[str, Any] = Field(
            default_factory=dict,
            json_schema_extra={"x-dynamic": True, "x-dependsOn": ["a"]},
        )

    with pytest.raises(ValueError, match="Cyclic control dependency"):

        @widget(widget_type="cyclic-test-widget", name="Cyclic")
        class _Cyclic(Widget):
            controls_class = _CyclicControls

    # The widget must not remain half-registered after the failure.
    assert registry.get("cyclic-test-widget") is None


def test_widget_registration_does_not_run_enrichers() -> None:
    class _RuntimeControls(BaseModel):
        options: list[str] = Field(
            default_factory=list,
            json_schema_extra={"x-dynamic": True},
        )

    calls: list[bool] = []

    def _populate_options(
        _schema: dict[str, Any],
        node: dict[str, Any],
        _parsed: BaseModel | None,
        _series: list[str],
        _upstream: dict[str, Any],
    ) -> None:
        calls.append(True)
        node["enum"] = ["one"]

    @widget(widget_type="runtime-enricher-test-widget", name="Runtime enricher")
    class _RuntimeEnricher(Widget):
        controls_class = _RuntimeControls
        enrichers = {"options": _populate_options}

    try:
        assert calls == []

        schema = _RuntimeEnricher.get_control_schema(None, None)

        assert calls == [True]
        assert schema["properties"]["options"]["enum"] == ["one"]
    finally:
        registry.pop("runtime-enricher-test-widget", None)


def test_an_extension_widget_types_hooks_run_in_its_extension_context() -> None:
    """The host calls a widget type's hooks while requests run, after loading."""
    from superset.extensions.context import extension_context, get_context
    from tests.unit_tests.extensions.storage.conftest import create_manifest

    class _ProbeControls(BaseModel):
        options: list[str] = Field(
            default_factory=list,
            json_schema_extra={"x-dynamic": True},
        )

    seen: list[str] = []

    def _record(
        _schema: dict[str, Any],
        _node: dict[str, Any],
        _parsed: BaseModel | None,
        _series: list[str],
        _upstream: dict[str, Any],
    ) -> None:
        seen.append(get_context().extension.id)

    with extension_context(create_manifest("acme", "widgets")):

        @widget(widget_type="probe", name="Probe")
        class Probe(Widget):
            controls_class = _ProbeControls
            enrichers = {"options": _record}

            @classmethod
            def validate_control_values(
                cls, control_values: dict[str, Any] | None
            ) -> list[dict[str, Any]]:
                return [{"loc": [], "message": get_context().extension.id}]

    try:
        # A hook the type overrides, and one it inherits, both find it.
        assert Probe.validate_control_values({}) == [
            {"loc": [], "message": "acme.widgets"}
        ]
        Probe.get_control_schema(None, None)
        assert seen == ["acme.widgets"]
        assert registry["extensions.acme.widgets.probe"] is Probe
    finally:
        registry.pop("extensions.acme.widgets.probe", None)
