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

"""Resolve catalog capabilities into explicit query operands."""

from collections.abc import Iterable, Mapping
from enum import Enum
from typing import TypedDict

import pyarrow as pa
from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    Grain,
    GrainDefault,
    GrainOption,
    Grains,
    SemanticQueryRejectedError,
)
from typing_extensions import NotRequired

from superset.exceptions import QueryObjectValidationError


class DimensionUsage(Enum):
    """Distinguish implicit filter defaults from grouping defaults."""

    COMPATIBILITY = "compatibility"
    FILTER = "filter"
    GROUP = "group"
    ORDER = "order"
    SERIES_LIMIT = "series_limit"


class GrainSelectionError(QueryObjectValidationError):
    """The caller must choose a supported dimension/grain operand."""


class UnrelatedFieldsError(QueryObjectValidationError):
    """The query's context excludes a field the caller selected.

    It stays a validation error, so every caller that reports one keeps
    working, and carries the SDK's code for this refusal by value: a host may
    run with an SDK that predates the enum member.
    """

    code: str = "UNRELATED_FIELDS"


class AmbiguousDimensionError(QueryObjectValidationError):
    """A catalog contains conflicting definitions of the same public name."""


def dimensions_by_name(dimensions: Iterable[Dimension]) -> dict[str, Dimension]:
    """Validate unique names without resolving an unused field's default."""
    result: dict[str, Dimension] = {}
    dimension: Dimension
    for dimension in dimensions:
        previous: Dimension | None = result.get(dimension.name)
        if previous is not None and previous != dimension:
            raise AmbiguousDimensionError(
                f"Semantic dimension '{dimension.name}' has ambiguous definitions."
            )
        result[dimension.name] = dimension
    return result


_MAX_GRAIN_TEXT: int = 32


def _grain_order(grain: Grain) -> tuple[float, bool, str]:
    """Use the SDK's display order even in refusal messages."""
    return Grains._display_order(grain)


def grain_label(grain: Grain) -> str:
    """Show a grain as the value a request sends, then its display name."""
    representation: str = grain.representation[:_MAX_GRAIN_TEXT]
    if grain.name == grain.representation:
        return representation
    return f"{representation} ({grain.name[:_MAX_GRAIN_TEXT]})"


def grain_remedy(dimension: Dimension, *, grain_requested: bool) -> str:
    """Say what to change, given the grains the supplied dimension supports.

    ``grain_requested`` is whether the caller sent a grain that could be
    removed; without one, and with no grain to offer, only the dimension can go.
    """
    labels: list[str] = [
        grain_label(grain) for grain in sorted(dimension.grains, key=_grain_order)
    ]
    if labels:
        return f"Choose one of: {', '.join(labels)}."
    if grain_requested and dimension.allows_default_grain:
        return "Remove the time grain."
    return f"Remove '{dimension.name}' from the query."


def select_dimension(
    dimension: Dimension, grain: Grain | GrainDefault | None
) -> DimensionSelection:
    """Resolve a declared default or validate an explicit grain, including raw."""
    if grain is GrainDefault.REJECT:
        raise GrainSelectionError(
            f"An explicit time grain is required for '{dimension.name}'. "
            f"{grain_remedy(dimension, grain_requested=False)}"
        )
    if isinstance(grain, Grain):
        # Use the provider's declared label as well as its duration in operands.
        grain = next(
            (available for available in dimension.grains if available == grain), grain
        )
    try:
        return DimensionSelection(
            dimension, None if grain is GrainDefault.NATIVE else grain
        )
    except SemanticQueryRejectedError as ex:
        # The list is the supplied dimension's: the catalog's when the grain is
        # in no context, the narrower one for the query's metrics after that.
        requested: bool = isinstance(grain, Grain)
        problem: str = (
            f"The time grain {grain_label(grain)} isn't available for "
            f"'{dimension.name}'"
            if isinstance(grain, Grain)
            else f"'{dimension.name}' needs a time grain in this query"
        )
        raise GrainSelectionError(
            f"{problem}. {grain_remedy(dimension, grain_requested=requested)}"
        ) from ex


def resolve_dimensions(
    dimensions: Iterable[Dimension],
    *,
    usage: DimensionUsage,
    grouping_grains: Mapping[str, Grain | None] | None = None,
    names: Iterable[str] | None = None,
) -> dict[str, DimensionSelection]:
    """Select only used fields, keeping omitted and explicitly raw distinct."""
    catalog: dict[str, Dimension] = dimensions_by_name(dimensions)
    selected: dict[str, DimensionSelection] = {}
    name: str
    for name in catalog if names is None else names:
        if name not in catalog:
            raise GrainSelectionError(
                f"Semantic dimension '{name}' is not supported in this query."
            )
        dimension: Dimension = catalog[name]
        grain: Grain | GrainDefault | None = (
            dimension.ungrained_filter
            if usage is DimensionUsage.FILTER
            else dimension.omitted_grain
        )
        if (
            usage is not DimensionUsage.FILTER
            and grouping_grains
            and name in grouping_grains
        ):
            grain = grouping_grains[name]
        selected[name] = select_dimension(dimension, grain)
    return selected


class DimensionSupport(TypedDict):
    """Public support metadata, without provider IDs or private definitions."""

    grains: list[str]
    grain_options: NotRequired[list[GrainOption]]
    allows_default_grain: bool
    omitted_grain: str
    ungrained_filter: str


def has_grain_options(dimension: Dimension) -> bool:
    """Decide presence from the catalog, before metric-specific narrowing."""
    return bool(dimension.grains) or (
        pa.types.is_date(dimension.type)
        or pa.types.is_timestamp(dimension.type)
        or pa.types.is_time(dimension.type)
    )


def dimension_support(
    dimension: Dimension, catalog: Dimension | None = None
) -> DimensionSupport:
    """Project provider-declared support consistently for API and MCP consumers."""
    result: DimensionSupport = {
        "grains": sorted(
            grain.representation
            for grain in dimension.grains
            if grain.kind == "standard"
        ),
        "allows_default_grain": dimension.allows_default_grain,
        "omitted_grain": (
            dimension.omitted_grain.representation
            if isinstance(dimension.omitted_grain, Grain)
            else dimension.omitted_grain.value
        ),
        "ungrained_filter": (
            dimension.ungrained_filter.representation
            if isinstance(dimension.ungrained_filter, Grain)
            else dimension.ungrained_filter.value
        ),
    }
    if has_grain_options(catalog or dimension):
        result["grain_options"] = dimension.grain_options
    return result
