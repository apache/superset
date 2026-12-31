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

from types import SimpleNamespace
from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType


def test_a_binding_reports_each_columns_type(mocker: MockerFixture) -> None:
    from superset.canvas.data import run_binding

    mocker.patch("superset.charts.schemas.ChartDataQueryContextSchema")
    command = mocker.patch(
        "superset.commands.chart.data.get_data_command.ChartDataCommand"
    )
    command.return_value.run.return_value = {
        "queries": [
            {
                "data": [{"ds": 1706659200000, "count": 3}],
                "colnames": ["ds", "count"],
                "coltypes": [2, 0],
            }
        ]
    }

    data = run_binding({"datasetId": 1, "metrics": ["count"]})

    assert data.coltypes == {"ds": 2, "count": 0}


@pytest.mark.parametrize(
    "currency", [None, {}, {"symbol": None}, {"symbol": 42}, "invalid"]
)
def test_absent_or_malformed_currency_does_not_invent_metadata(
    currency: object,
) -> None:
    from superset.canvas.field_metadata import bound_field_metadata

    metric = SimpleNamespace(metric_name="total", currency=currency)
    result = bound_field_metadata(
        SimpleNamespace(type="table", metrics=[metric]),
        {"metrics": ["total"]},
        ["total"],
    )
    assert result == {"total": {"role": "metric"}}


@pytest.mark.parametrize("symbol", ["USD", "EUR", "AUTO", "credits"])
def test_only_display_metadata_of_selected_fields_is_returned(symbol: str) -> None:
    from superset.canvas.field_metadata import bound_field_metadata

    metric = SimpleNamespace(
        metric_name="total",
        verbose_name="Total",
        d3format=",.2f",
        currency={"symbol": symbol, "symbolPosition": "prefix", "extra": "not copied"},
        expression="SUM(secret)",
        description="not copied",
    )
    column = SimpleNamespace(
        column_name="region", verbose_name="Region", expression="secret"
    )
    source = SimpleNamespace(type="table", metrics=[metric], columns=[column])
    binding = {"metrics": ["total"], "dimensions": ["region"]}
    assert bound_field_metadata(source, binding, ["region", "total"]) == {
        "region": {"role": "dimension", "verbose_name": "Region"},
        "total": {
            "role": "metric",
            "verbose_name": "Total",
            "d3format": ",.2f",
            "currency": {"symbol": symbol, "symbolPosition": "prefix"},
        },
    }
    assert bound_field_metadata(source, binding, ["region"]) == {
        "region": {"role": "dimension", "verbose_name": "Region"}
    }
    assert bound_field_metadata(source, {}, ["total", "region"]) == {}
    assert bound_field_metadata(source, binding, []) == {}


@pytest.mark.parametrize(
    "binding, colnames",
    [
        (
            {
                "metrics": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "SUM(x)",
                        "label": "total",
                    }
                ]
            },
            ["total"],
        ),
        ({"dimensions": ["total"], "metrics": ["total"]}, ["total"]),
        (
            {"metrics": ["total", {"expressionType": "SQL", "sqlExpression": "total"}]},
            ["total"],
        ),
        ({"metrics": ["total"]}, ["total", "total"]),
        ({"metrics": ["total"]}, ["renamed_total"]),
    ],
)
def test_ambiguous_or_adhoc_output_names_do_not_inherit(
    binding: dict[str, Any], colnames: list[str]
) -> None:
    from superset.canvas.field_metadata import bound_field_metadata

    source = SimpleNamespace(
        type="table",
        metrics=[SimpleNamespace(metric_name="total", d3format="$.2f")],
        columns=[SimpleNamespace(column_name="total", verbose_name="Dimension")],
    )
    assert bound_field_metadata(source, binding, colnames) == {}


def test_dimension_metric_catalog_collision_uses_the_binding_role() -> None:
    from superset.canvas.field_metadata import bound_field_metadata

    source = SimpleNamespace(
        type="table",
        metrics=[SimpleNamespace(metric_name="total", d3format="$.2f")],
        columns=[SimpleNamespace(column_name="total", verbose_name="Dimension")],
    )
    assert bound_field_metadata(source, {"dimensions": ["total"]}, ["total"]) == {
        "total": {"role": "dimension", "verbose_name": "Dimension"}
    }
    assert bound_field_metadata(source, {"metrics": ["total"]}, ["total"]) == {
        "total": {"role": "metric", "d3format": "$.2f"}
    }


def test_empty_query_results_keep_field_metadata(mocker: MockerFixture) -> None:
    from superset.canvas.data import run_binding

    source = SimpleNamespace(
        type="table",
        metrics=[SimpleNamespace(metric_name="total", currency={"symbol": "USD"})],
    )
    schema = mocker.patch("superset.charts.schemas.ChartDataQueryContextSchema")
    schema.return_value.load.return_value.datasource = source
    command = mocker.patch(
        "superset.commands.chart.data.get_data_command.ChartDataCommand"
    )
    command.return_value.run.return_value = {
        "queries": [{"data": [], "colnames": ["total"], "coltypes": [0]}]
    }
    data = run_binding({"datasetId": 1, "metrics": ["total"]})
    assert data.rows == []
    assert data.fields == {"total": {"role": "metric", "currency": {"symbol": "USD"}}}
    assert data.coltypes == {"total": 0}


def test_metadata_is_not_read_before_query_authorization(mocker: MockerFixture) -> None:
    from superset.canvas.data import run_binding
    from superset.exceptions import SupersetSecurityException

    mocker.patch("superset.charts.schemas.ChartDataQueryContextSchema")
    command = mocker.patch(
        "superset.commands.chart.data.get_data_command.ChartDataCommand"
    )
    command.return_value.validate.side_effect = SupersetSecurityException(
        SupersetError(
            message="Access denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )
    metadata = mocker.patch("superset.widgets.data.bound_field_metadata")
    with pytest.raises(SupersetSecurityException):
        run_binding({"datasetId": 1, "metrics": ["total"]})
    command.return_value.run.assert_not_called()
    metadata.assert_not_called()


def test_rest_and_preview_schemas_describe_the_shared_metadata() -> None:
    import inspect

    import yaml

    from superset.canvas.api import CanvasRestApi
    from superset.mcp_service.canvas.schemas import PreviewWidgetResponse

    doc = inspect.getdoc(CanvasRestApi.get_placement_data)
    assert doc is not None
    spec = yaml.safe_load(doc.split("---", 1)[1])
    properties = spec["post"]["responses"][200]["content"]["application/json"][
        "schema"
    ]["properties"]["result"]["properties"]["datasets"]["items"]["properties"]
    field = properties["fields"]["additionalProperties"]
    assert field["required"] == ["role"]
    assert field["properties"]["role"]["enum"] == ["metric", "dimension"]
    assert set(field["properties"]) == {"role", "verbose_name", "d3format", "currency"}
    assert properties["coltypes"]["additionalProperties"]["type"] == "integer"
    schema = PreviewWidgetResponse.model_json_schema()
    assert schema["$defs"]["FieldMetadata"]["required"] == ["role"]
    assert "fields" not in schema.get("required", [])


@pytest.mark.parametrize("dimension", [{"label": "region"}, [], None, "", 42])
def test_non_string_dimensions_do_not_break_display_hints(dimension: object) -> None:
    """Legacy ad-hoc dimensions are not saved column names or collision keys."""
    from superset.canvas.field_metadata import bound_field_metadata

    source = SimpleNamespace(
        type="table",
        columns=[SimpleNamespace(column_name="region", verbose_name="Region")],
    )
    assert bound_field_metadata(
        source, {"dimensions": [dimension, "region"]}, ["region"]
    ) == {"region": {"role": "dimension", "verbose_name": "Region"}}
    assert bound_field_metadata(source, {"dimensions": [dimension]}, ["region"]) == {}


@pytest.mark.parametrize("source_type", ["semantic_view", None])
def test_non_table_metadata_does_not_discover_provider_members(
    source_type: str | None, mocker: MockerFixture
) -> None:
    """Even named query outputs must not trigger semantic provider discovery."""
    from superset.canvas.data import run_binding

    source = mocker.MagicMock(spec=["type", "columns", "metrics"], type=source_type)
    columns = mocker.PropertyMock(side_effect=AssertionError("columns discovered"))
    metrics = mocker.PropertyMock(side_effect=AssertionError("metrics discovered"))
    type(source).columns = columns
    type(source).metrics = metrics
    schema = mocker.patch("superset.charts.schemas.ChartDataQueryContextSchema")
    schema.return_value.load.return_value.datasource = source
    command = mocker.patch(
        "superset.commands.chart.data.get_data_command.ChartDataCommand"
    )
    rows = [{"region": "east", "total": 3}]
    command.return_value.run.return_value = {
        "queries": [{"data": rows, "colnames": ["region", "total"], "coltypes": [1, 0]}]
    }
    result = run_binding(
        {"datasetId": 1, "dimensions": ["region"], "metrics": ["total"]}
    )
    assert result.rows == rows
    assert result.coltypes == {"region": 1, "total": 0}
    assert result.fields == {}
    columns.assert_not_called()
    metrics.assert_not_called()


@pytest.mark.parametrize("attribute", ["type", "columns", "metrics"])
def test_optional_metadata_read_failure_does_not_fail_a_query(
    attribute: str, mocker: MockerFixture
) -> None:
    """A metadata read failure drops all hints, never the successful query rows."""
    from superset.canvas.data import run_binding

    source = mocker.MagicMock(
        spec=["type", "columns", "metrics"],
        type="table",
        columns=[SimpleNamespace(column_name="region", verbose_name="Region")],
        metrics=[SimpleNamespace(metric_name="total", verbose_name="Total")],
    )
    failed = mocker.PropertyMock(side_effect=RuntimeError("metadata unavailable"))
    setattr(type(source), attribute, failed)
    schema = mocker.patch("superset.charts.schemas.ChartDataQueryContextSchema")
    schema.return_value.load.return_value.datasource = source
    command = mocker.patch(
        "superset.commands.chart.data.get_data_command.ChartDataCommand"
    )
    rows = [{"region": "east", "total": 3}]
    command.return_value.run.return_value = {
        "queries": [{"data": rows, "colnames": ["region", "total"], "coltypes": [1, 0]}]
    }
    result = run_binding(
        {"datasetId": 1, "dimensions": ["region"], "metrics": ["total"]}
    )
    assert result.rows == rows
    assert result.fields == {}
    failed.assert_called_once()
