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

"""Currency metadata shared by metric discovery and mutation schemas."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

from superset.mcp_service.utils.schema_utils import OmittedMeansUnchanged


class MetricCurrency(OmittedMeansUnchanged):
    """Currency formatting configuration for a metric."""

    symbol: str | None = Field(
        None,
        description="ISO 4217 code (e.g. USD, EUR), AUTO, or custom currency text.",
    )
    symbolPosition: str | None = Field(  # noqa: N815
        None,
        description="Where to render the symbol relative to the value "
        "(typically 'prefix' or 'suffix').",
    )


class MetricCurrencyInfo(BaseModel):
    """Configured read metadata, separate from mutation omission semantics."""

    symbol: str = Field(description="ISO 4217 code, AUTO, or custom currency text.")
    symbolPosition: str | None = Field(  # noqa: N815
        default=None,
        exclude_if=lambda value: value is None,
        description="Where to render the symbol relative to the value.",
    )


def normalize_metric_currency(value: object) -> MetricCurrencyInfo | None:
    """Read legacy currency metadata without inventing a symbol or failing discovery."""
    if isinstance(value, (MetricCurrency, MetricCurrencyInfo)):
        value = value.model_dump()
    if isinstance(value, str):
        # ORM model imports require an initialized app; ordinary schema
        # discovery must not import them just to describe this field.
        from superset.models.sql_types.base import parse_currency_string

        value = parse_currency_string(value)
    if not isinstance(value, dict):
        return None
    symbol = value.get("symbol")
    if not isinstance(symbol, str) or not symbol.strip():
        return None
    position = value.get("symbolPosition")
    return MetricCurrencyInfo(
        symbol=symbol,
        symbolPosition=position
        if isinstance(position, str) and position.strip()
        else None,
    )


# Read normalization must not affect mutation omission/clearing semantics.
DiscoveredMetricCurrency = Annotated[
    MetricCurrencyInfo | None, BeforeValidator(normalize_metric_currency)
]
