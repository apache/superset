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
"""Display metadata for unambiguous, selected datasource fields."""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any, Literal

from typing_extensions import NotRequired, TypedDict

from superset.utils.core import get_metric_name

logger = logging.getLogger(__name__)


class FieldCurrency(TypedDict):
    """Saved currency, without inferring a symbol or a locale position."""

    symbol: str
    symbolPosition: NotRequired[str]


class FieldMetadata(TypedDict):
    """Presentation hints, not values, SQL lineage or column-type inference."""

    role: Literal["metric", "dimension"]
    verbose_name: NotRequired[str]
    d3format: NotRequired[str]
    currency: NotRequired[FieldCurrency]


def _display_metadata(
    member: object, role: Literal["metric", "dimension"]
) -> FieldMetadata:
    """Copy only display attributes; expressions and descriptions never leave here."""
    result: FieldMetadata = {"role": role}
    name = getattr(member, "verbose_name", None)
    if isinstance(name, str) and name:
        result["verbose_name"] = name
    if role == "metric":
        spec = getattr(member, "d3format", None)
        if isinstance(spec, str) and spec:
            result["d3format"] = spec
        currency = getattr(member, "currency", None)
        if (
            isinstance(currency, dict)
            and isinstance(symbol := currency.get("symbol"), str)
            and symbol
        ):
            result["currency"] = {"symbol": symbol}
            position = currency.get("symbolPosition")
            if isinstance(position, str) and position:
                result["currency"]["symbolPosition"] = position
    return result


def bound_field_metadata(
    datasource: object, binding: dict[str, Any], colnames: list[str]
) -> dict[str, FieldMetadata]:
    """Use the already-authorized datasource, never a lookup by label or SQL.

    Only plain-string bindings with one selected output name qualify. An ad-hoc
    metric sharing that label, a metric/dimension collision, or a duplicate result
    name is ambiguous and gets no metadata. Colnames, not rows, preserve metadata
    for empty results. Column types remain authoritative in the separate coltypes.
    """
    # Display hints are optional and must never invalidate a successful query.
    # Semantic-view member properties perform provider discovery, not local reads.
    try:
        if getattr(datasource, "type", None) != "table":
            return {}
        return _table_field_metadata(datasource, binding, colnames)
    except Exception:  # pylint: disable=broad-except
        logger.debug("Unable to read Canvas field display metadata", exc_info=True)
        return {}


def _table_field_metadata(
    datasource: object, binding: dict[str, Any], colnames: list[str]
) -> dict[str, FieldMetadata]:
    """Read table display hints without treating legacy ad-hoc columns as names."""
    dimensions = [
        dimension
        for dimension in binding.get("dimensions") or []
        if isinstance(dimension, str) and dimension
    ]
    metrics = [
        metric for metric in binding.get("metrics") or [] if metric not in (None, "")
    ]
    selected = Counter([*dimensions, *(get_metric_name(metric) for metric in metrics)])
    returned = Counter(colnames)
    fields: dict[str, FieldMetadata] = {}
    sources: tuple[tuple[Literal["metric", "dimension"], str, str], ...] = (
        ("dimension", "columns", "column_name"),
        ("metric", "metrics", "metric_name"),
    )
    for role, attribute, name_attribute in sources:
        names = dimensions if role == "dimension" else metrics
        if not any(isinstance(name, str) and returned[name] for name in names):
            continue
        members = getattr(datasource, attribute, None) or []
        for member in members:
            name = getattr(member, name_attribute, None)
            if (
                isinstance(name, str)
                and name in names
                and selected[name] == returned[name] == 1
            ):
                fields[name] = _display_metadata(member, role)
    return fields
