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

"""Shared KPI/table control validation, schema discovery and operation paths."""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from unittest.mock import patch

import pytest
from pytest_mock import MockerFixture

from superset.widgets.builtin import AgGridTable, MetricTile
from superset.widgets.registry import registry

BINDING = {"datasetId": 1, "metrics": ["revenue"]}


@pytest.mark.parametrize("widget", [MetricTile, AgGridTable])
@pytest.mark.parametrize(
    "spec", [None, "", ".2s", "$.2s", ",.2f", ".1%", "SMART_NUMBER", "int"]
)
def test_classic_formats_validate_without_dataset_currency(
    widget: Any, spec: str | None
) -> None:
    """Formats are validated statically, including on ad-hoc metric bindings."""
    props = {
        "dataBinding": BINDING,
        "numberFormat": spec,
        "currencyFormat": {"symbol": "EUR"},
    }
    assert widget.validate_control_values(props) == []


@pytest.mark.parametrize(
    "widget, extra, location",
    [
        (MetricTile, {"numberFormat": ",$,.2s"}, ["numberFormat"]),
        (MetricTile, {"currencyFormat": {}}, ["currencyFormat", "symbol"]),
        (
            MetricTile,
            {"currencyFormat": {"symbol": "  "}},
            ["currencyFormat", "symbol"],
        ),
        (
            MetricTile,
            {"currencyFormat": {"symbol": None}},
            ["currencyFormat", "symbol"],
        ),
        (
            MetricTile,
            {"currencyFormat": {"symbol": "USD", "symbolPosition": "middle"}},
            ["currencyFormat", "symbolPosition"],
        ),
        (MetricTile, {"prefix": "$", "numberFormat": "$.2s"}, ["numberFormat"]),
        (
            MetricTile,
            {"suffix": "$", "currencyFormat": {"symbol": "USD"}},
            ["currencyFormat"],
        ),
        (
            AgGridTable,
            {"columnDefs": [{"field": "revenue", "numberFormat": "MMM YYYY"}]},
            ["columnDefs", "0", "numberFormat"],
        ),
        (
            AgGridTable,
            {"columnDefs": [{"field": "revenue", "currencyFormat": {}}]},
            ["columnDefs", "0", "currencyFormat", "symbol"],
        ),
        (
            AgGridTable,
            {
                "columnDefs": [
                    {
                        "field": "revenue",
                        "currencyFormat": {"symbol": "USD", "typo": True},
                    }
                ]
            },
            ["columnDefs", "0", "currencyFormat", "typo"],
        ),
    ],
)
def test_invalid_typed_formats_report_property_paths(
    widget: Any, extra: dict[str, Any], location: list[Any]
) -> None:
    assert (
        widget.validate_control_values({"dataBinding": BINDING, **extra})[0]["loc"]
        == location
    )


def test_legacy_props_and_grid_options_round_trip_without_format_defaults() -> None:
    props = {
        "dataBinding": BINDING,
        "columnDefs": [
            {
                "field": "revenue",
                "headerName": "Revenue",
                "width": 120,
                "cellStyle": {"color": "red"},
            }
        ],
    }
    assert AgGridTable.validate_control_values(props) == []
    assert AgGridTable.normalize_control_values(props) == props
    legacy = {"dataBinding": BINDING, "decimals": 2, "prefix": "$", "suffix": " total"}
    assert MetricTile.validate_control_values(legacy) == []
    assert MetricTile.normalize_control_values(legacy) == legacy


@pytest.mark.parametrize("operation", ["add", "set_props"])
@pytest.mark.parametrize(
    "widget, field, invalid, valid",
    [
        (MetricTile, "numberFormat", ",$,.2s", "$.2s"),
        (AgGridTable, "numberFormat", ",$,.2s", "$.2s"),
        (AgGridTable, "dateFormat", "MMM YYYY", "%b %Y"),
    ],
)
def test_canvas_operations_use_the_typed_format_boundary(
    operation: str,
    widget: Any,
    field: str,
    invalid: str,
    valid: str,
    mocker: MockerFixture,
) -> None:
    from superset.canvas.definition.ops import apply_operations, OperationError
    from superset.canvas.definition.schemas import empty_definition
    from superset.canvas.definition.validation import DefinitionValidationError
    from tests.unit_tests.canvas.fixtures import FakeResolver, ops

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    doc = empty_definition()
    doc["root"]["children"] = ["chart"]
    doc["nodes"]["chart"] = {"widgetId": "saved", "layout": {}}
    resolver = FakeResolver()
    resolver.props["saved"] = {"dataBinding": BINDING}
    mocker.patch.object(
        resolver,
        "widget_types",
        side_effect=lambda ids: {widget_id: widget.widget_type for widget_id in ids},
    )

    def format_props(spec: str) -> dict[str, Any]:
        """Select the widget-level number or column-level date control."""
        return {
            "dataBinding": BINDING,
            **(
                {"numberFormat": spec}
                if field == "numberFormat"
                else {"columnDefs": [{"field": "month", "dateFormat": spec}]}
            ),
        }

    original = deepcopy(doc)
    change = {
        "op": operation,
        "props": format_props(invalid),
    }
    change.update(
        {"id": "chart"}
        if operation == "set_props"
        else {"widgetType": widget.widget_type}
    )
    with patch.dict(registry, {widget.widget_type: widget}):
        with pytest.raises(
            (OperationError, DefinitionValidationError),
            match="/props/"
            + (
                "numberFormat" if field == "numberFormat" else "columnDefs/0/dateFormat"
            ),
        ):
            apply_operations(
                doc,
                ops(change),
                widget_types={widget.widget_type: widget},
                resolver=resolver,
            )
        assert doc == original
        change["props"] = format_props(valid)
        apply_operations(
            doc,
            ops(change),
            widget_types={widget.widget_type: widget},
            resolver=resolver,
        )


@pytest.mark.parametrize("widget", [MetricTile, AgGridTable])
def test_mcp_schema_exposes_explicit_symbols_and_format_examples(widget: Any) -> None:
    from superset.mcp_service.widgets.tool.get_widget_control_schema import (
        _get_widget_control_schema_impl,
    )

    with patch(
        "superset.mcp_service.widgets.tool.get_widget_control_schema.resolve_widget",
        return_value=widget,
    ):
        result = _get_widget_control_schema_impl(
            widget.widget_type, paths=["numberFormat", "currencyFormat"]
        )
    subtrees = result["subtrees"]
    assert "$.2s" in subtrees["numberFormat"]["description"]
    assert "explicit symbol" in subtrees["currencyFormat"]["description"]
    schema = widget.get_control_schema(for_mcp=True)
    assert schema["$defs"]["DisplayCurrency"]["required"] == ["symbol"]
    assert "numberFormat" not in schema.get("required", [])


@pytest.mark.parametrize("affix", ["€", "£", " USD", "EUR", "GBP", " total", "%", " "])
@pytest.mark.parametrize("position", ["prefix", "suffix"])
def test_any_affix_conflicts_with_explicit_currency(affix: str, position: str) -> None:
    """Typed currency owns the symbol channel, regardless of the affix text."""
    props = {
        "dataBinding": BINDING,
        position: affix,
        "currencyFormat": {"symbol": "EUR"},
    }
    [error] = MetricTile.validate_control_values(props)
    assert error["loc"] == ["currencyFormat"]
    assert "remove the affix or currencyFormat" in error["message"]


@pytest.mark.parametrize("alias", ["$,.f", "$f", "$,f", "$,.0", "$,.1"])
@pytest.mark.parametrize("position", ["prefix", "suffix"])
def test_registered_dollar_aliases_conflict_with_literal_dollar_affixes(
    alias: str, position: str
) -> None:
    """Accepted aliases are normalized before directive detection, not parsed raw."""
    props = {"dataBinding": BINDING, position: "$", "numberFormat": alias}
    [error] = MetricTile.validate_control_values(props)
    assert error["loc"] == ["numberFormat"]
    # Only keys the payload carries are named.
    assert "currencyFormat" not in error["message"]
    assert "numberFormat without a currency directive" in error["message"]


def test_dollar_fill_is_not_a_currency_directive() -> None:
    assert (
        MetricTile.validate_control_values(
            {"dataBinding": BINDING, "prefix": "$", "numberFormat": "$>12,.2f"}
        )
        == []
    )


def test_column_null_is_preserved_and_currency_has_no_code_hint() -> None:
    """Null opts out; omission inherits. Both survive the shared write boundary."""
    props = {
        "dataBinding": BINDING,
        "currencyFormat": {"symbol": "USD"},
        "columnDefs": [{"field": "count", "currencyFormat": None}],
    }
    assert AgGridTable.validate_control_values(props) == []
    assert AgGridTable.normalize_control_values(props) == props
    schema = AgGridTable.get_control_schema(for_mcp=True)
    assert "x-control" not in schema["properties"]["currencyFormat"]
    assert (
        "x-control"
        not in schema["$defs"]["TableColumnDisplayControls"]["properties"][
            "currencyFormat"
        ]
    )


@pytest.mark.parametrize("version", [1, 2, 3])
@pytest.mark.parametrize(
    "number_format,currency_format", [("$.2s", {"symbol": "USD"}), ("MMM YYYY", {})]
)
def test_v4_drops_preexisting_inert_column_formats(
    version: int, number_format: str, currency_format: dict[str, str]
) -> None:
    """Old valid or invalid keys stay inert and editable after read upgrades."""
    from superset_core.canvas import StoredWidget

    from superset.canvas.definition.placements import upgrade_entities

    props = {
        "dataBinding": BINDING,
        "inheritMetricFormats": False,
        "columnDefs": [
            {
                "field": "revenue",
                "numberFormat": number_format,
                "currencyFormat": currency_format,
                "width": 120,
                "dateFormat": "MMM YYYY",
            }
        ],
    }
    original = deepcopy(props)
    entity = StoredWidget("ag-grid-table", version, "Revenue", props)
    upgraded = upgrade_entities({"table": entity}, {"ag-grid-table": AgGridTable})[
        "table"
    ]
    assert upgraded.schema_version == 4
    assert upgraded.props["columnDefs"] == [{"field": "revenue", "width": 120}]
    assert props == original
    assert AgGridTable.validate_control_values(upgraded.props) == []
    assert AgGridTable.normalize_control_values(upgraded.props) == upgraded.props
    assert AgGridTable.upgrade_props(upgraded.props, 4) == upgraded.props
    authored = {
        "dataBinding": BINDING,
        "columnDefs": [{"field": "revenue", "numberFormat": "$.2s"}],
    }
    assert AgGridTable.upgrade_props(authored, 4) == authored


@pytest.mark.parametrize(
    "spec",
    [
        None,
        "",
        "  ",
        "%b %Y",
        "%Y-%m-%d",
        "%-d %B",
        "%Q",
        "%% %H:%M",
        "smart_date",
        "smart_date_verbose",
        "smart_date_detailed",
        " smart_date ",
    ],
)
def test_table_date_formats_validate_and_normalize(spec: str | None) -> None:
    """Table dates share d3-time directives and named Superset formatters."""
    props = {
        "dataBinding": BINDING,
        "columnDefs": [{"field": "month", "dateFormat": spec}],
    }
    assert AgGridTable.validate_control_values(props) == []
    expected = spec.strip() or None if spec is not None else None
    assert (
        AgGridTable.normalize_control_values(props)["columnDefs"][0]["dateFormat"]
        == expected
    )


@pytest.mark.parametrize(
    "spec",
    [
        "MMM YYYY",
        "{yyyy}-{MM}",
        "%D",
        "%F",
        "%h",
        "%K",
        "%Y %K",
        "%",
        "%Y%",
        123,
        "%Y" * 65,
    ],
)
def test_invalid_table_date_formats_report_the_column_path(spec: Any) -> None:
    """Reject other format dialects and unsupported strftime shortcuts."""
    errors = AgGridTable.validate_control_values(
        {"dataBinding": BINDING, "columnDefs": [{"field": "month", "dateFormat": spec}]}
    )
    assert errors[0]["loc"] == ["columnDefs", "0", "dateFormat"]


@pytest.mark.parametrize("widget_type", ["echarts", "ag-grid-table", "metric-tile"])
@pytest.mark.parametrize("version", [1, 2, 3])
@pytest.mark.parametrize("spec", ["%b %Y", "MMM YYYY", None])
@pytest.mark.parametrize("snake_case", [False, True])
def test_v4_drops_all_inert_column_formats_and_preserves_current_controls(
    widget_type: str, version: int, spec: str | None, snake_case: bool
) -> None:
    """Every querying widget shares a linear, nonmutating v1-to-v4 chain."""
    widget = registry[widget_type]
    column = {
        "field": "month",
        "width": 120,
        "number_format" if snake_case else "numberFormat": "$.2s",
        "currency_format" if snake_case else "currencyFormat": {"symbol": "EUR"},
    }
    props = {
        "dataBinding": BINDING,
        "columnDefs": [{**column, "dateFormat": spec, "date_format": spec}],
    }
    original = deepcopy(props)
    upgraded = widget.upgrade_props(props, version)
    expected = {"field": "month", "width": 120}
    assert upgraded["columnDefs"] == [expected]
    assert props == original
    assert widget.upgrade_props(upgraded, 3) == upgraded
    assert widget.upgrade_props(upgraded, 4) == upgraded
    assert widget.upgrade_props(props, 4) == props


def test_table_date_schema_explains_temporal_only_opt_in() -> None:
    """MCP and UI expose the same opt-in control and UTC rules."""
    schema = AgGridTable.get_control_schema(for_mcp=True)
    description = schema["$defs"]["TableColumnDisplayControls"]["properties"][
        "dateFormat"
    ]["description"]
    assert "%b %Y" in description
    assert "temporal" in description
    assert "UTC" in description


@pytest.mark.parametrize(
    "widget_type, expected",
    [
        (
            "metric-tile",
            [
                "dataBinding",
                "numberFormat",
                "currencyFormat",
                "decimals",
                "prefix",
                "suffix",
                "label",
                "inheritMetricFormats",
            ],
        ),
        (
            "ag-grid-table",
            [
                "dataBinding",
                "numberFormat",
                "currencyFormat",
                "columnDefs",
                "inheritMetricFormats",
            ],
        ),
        (
            "echarts",
            [
                "dataBinding",
                "echartsOptions",
                "chartType",
                "customize",
                "chrome",
                "inheritMetricFormats",
            ],
        ),
    ],
)
@pytest.mark.parametrize("for_mcp", [False, True])
def test_served_control_order_leads_with_the_required_data_control(
    widget_type: str, expected: list[str], for_mcp: bool
) -> None:
    """Inherited format fields do not displace the required Data control."""
    schema = registry[widget_type].get_control_schema(for_mcp=for_mcp)
    if for_mcp:
        # Agents are not served the hidden compatibility flag.
        expected = [name for name in expected if name != "inheritMetricFormats"]
    assert list(schema["properties"]) == expected
    assert schema["required"] == ["dataBinding"]


@pytest.mark.parametrize("widget_type", ["metric-tile", "ag-grid-table"])
def test_shared_format_descriptions_hold_at_every_level(widget_type: str) -> None:
    """Tiles, tables and table columns serve one number and currency format
    text, so it names no single level; the table says what its own are for."""
    schema = registry[widget_type].controls_class.model_json_schema(by_alias=True)
    levels = [schema["properties"]]
    if widget_type == "ag-grid-table":
        levels.append(schema["$defs"]["TableColumnDisplayControls"]["properties"])
        assert (
            "defaults for its metric columns"
            in schema["properties"]["columnDefs"]["description"]
        )
    for properties in levels:
        for key in ("numberFormat", "currencyFormat"):
            text = properties[key]["description"]
            assert "legacy decimals" not in text
            assert "columnDefs" not in text
            assert "On tables" not in text
