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

"""Read currency metadata is additive and does not change mutation semantics."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from superset.mcp_service.dataset.schemas import (
    DatasetDiscoveryMetric,
    DatasetInfo,
    DatasetMetricDetail,
    DatasetMetricProperties,
    MetricCurrency,
    SqlMetricInfo,
)
from superset.mcp_service.semantic_layer.schemas import MetricInfo
from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

MODELS = [SqlMetricInfo, DatasetDiscoveryMetric, MetricInfo]


def metric(model: type[BaseModel], currency: object = None) -> BaseModel:
    """Build each discovery shape with its pre-existing required fields."""
    return model.model_validate(
        {
            "name": "amount",
            "metric_name": "amount",
            "verbose_name": None,
            "description": None,
            "d3format": ",.2f",
            "currency": currency,
        }
    )


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(
    "currency",
    [
        None,
        {},
        {"symbol": None},
        {"symbol": ""},
        {"symbol": "  \t"},
        {"symbol": 1},
        "broken",
        [],
    ],
)
def test_absent_currency_is_omitted(model: type[BaseModel], currency: object) -> None:
    """Invalid legacy metadata must not fail the whole discovery response."""
    result = metric(model, currency)
    assert "currency" not in result.model_dump()
    assert '"currency"' not in result.model_dump_json()
    assert result.model_dump()["d3format"] == ",.2f"


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("symbol", ["USD", "EUR", "AUTO", "tokens"])
def test_currency_discovery_schema_and_wire(
    model: type[BaseModel], symbol: str
) -> None:
    """Read schemas advertise an optional field and pass through configured symbols."""
    value = {"symbol": symbol, "symbolPosition": "suffix"}
    assert metric(model, value).model_dump()["currency"] == value
    assert metric(model, str(value)).model_dump()["currency"] == value
    schema = model.model_json_schema(mode="serialization")
    assert "currency" in schema["properties"]
    assert "currency" not in schema.get("required", [])


def test_currency_mutation_omission_and_clear_are_unchanged() -> None:
    """Read normalization does not turn an explicit clear into an omitted update."""
    assert MetricCurrency().model_fields_set == set()
    assert MetricCurrency(symbol=None).model_fields_set == {"symbol"}
    assert DatasetMetricDetail(metric_name="amount").model_dump()["currency"] is None
    assert DatasetMetricProperties(dataset_id=1, currency=None).updates() == {
        "currency": None
    }
    assert DatasetMetricProperties(dataset_id=1, currency={}).updates() == {
        "currency": {}
    }


@pytest.mark.parametrize("count", [25, 100, 200])
def test_currency_response_size_has_no_null_overhead(count: int) -> None:
    """The full dataset response grows only for metrics with configured currency."""
    absent = DatasetInfo(
        metrics=[SqlMetricInfo(metric_name=f"metric_{i}") for i in range(count)]
    )
    baseline = absent.model_dump(exclude={"metrics": {"__all__": {"currency"}}})
    assert get_response_size_bytes(absent) == get_response_size_bytes(baseline)
    present = DatasetInfo(
        metrics=[
            SqlMetricInfo(
                metric_name=f"metric_{i}",
                currency=MetricCurrency(symbol="USD", symbolPosition="prefix"),
            )
            for i in range(count)
        ]
    )
    growth = get_response_size_bytes(present) - get_response_size_bytes(absent)
    assert growth == count * len(
        ', "currency": {"symbol": "USD", "symbolPosition": "prefix"}'
    )


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("position", [None, "", "  ", 42])
def test_read_currency_requires_symbol_and_omits_empty_position(
    model: type[BaseModel], position: object
) -> None:
    """Wire metadata has a symbol and no placeholder position field."""
    result = metric(model, {"symbol": "AUTO", "symbolPosition": position})
    assert result.model_dump()["currency"] == {"symbol": "AUTO"}
    schema = model.model_json_schema(mode="serialization")["$defs"][
        "MetricCurrencyInfo"
    ]
    assert schema["required"] == ["symbol"]
    assert schema["properties"]["symbol"]["type"] == "string"


def test_currency_schema_import_does_not_import_orm_models() -> None:
    """The lightweight currency read schema must not import ORM models."""
    import subprocess
    import sys
    from pathlib import Path
    from textwrap import dedent

    # Isolate this module's imports from package-level Flask/MCP bootstrap.
    # Real submodules (including an accidental ORM import) still load from disk.
    script = dedent("""
        import sys
        from pathlib import Path
        from types import ModuleType
        root = Path(sys.argv[1])
        for name in ("superset", "superset.mcp_service",
                     "superset.mcp_service.common", "superset.mcp_service.utils"):
            package = ModuleType(name)
            package.__path__ = [str(root.joinpath(*name.split(".")))]
            sys.modules[name] = package
        from superset.mcp_service.common.metric_currency import MetricCurrencyInfo
        assert MetricCurrencyInfo(symbol="USD").model_dump() == {"symbol": "USD"}
        assert "superset.models" not in sys.modules
    """)
    # The script and repository path are local test constants, not user input.
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script, str(Path(__file__).resolve().parents[3])],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
