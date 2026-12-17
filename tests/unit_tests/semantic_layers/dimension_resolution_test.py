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

"""Declared defaults and unique catalog identities are order independent."""

from dataclasses import replace
from itertools import permutations

import pyarrow as pa
import pytest
from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    Grain,
    GrainDefault,
    Grains,
)

from superset.exceptions import QueryObjectValidationError
from superset.semantic_layers.dimension_resolution import (
    dimensions_by_name,
    DimensionUsage,
    grain_label,
    GrainSelectionError,
    resolve_dimensions,
    select_dimension,
)


@pytest.mark.parametrize("usage", list(DimensionUsage))
def test_declared_default_and_explicit_selection(usage: DimensionUsage) -> None:
    dimension: Dimension = Dimension(
        "private",
        "time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY, Grains.MONTH}),
        omitted_grain=Grains.MONTH,
        ungrained_filter=Grains.DAY,
    )
    expected: DimensionSelection = DimensionSelection(
        dimension, Grains.DAY if usage is DimensionUsage.FILTER else Grains.MONTH
    )
    assert resolve_dimensions([dimension], usage=usage) == {"time": expected}
    explicit: DimensionSelection = DimensionSelection(
        dimension, Grains.DAY if usage is DimensionUsage.FILTER else None
    )
    assert resolve_dimensions(
        [dimension], usage=usage, grouping_grains={"time": None}
    ) == {"time": explicit}


@pytest.mark.parametrize("usage", list(DimensionUsage))
@pytest.mark.parametrize(
    "field",
    [
        "id",
        "type",
        "definition",
        "description",
        "grains",
        "omitted_grain",
        "ungrained_filter",
        "allows_default_grain",
    ],
)
def test_conflicting_catalog_definitions_reject_for_every_usage(
    usage: DimensionUsage, field: str
) -> None:
    first: Dimension = Dimension(
        "a",
        "time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY, Grains.MONTH}),
        omitted_grain=Grains.DAY,
        ungrained_filter=Grains.DAY,
    )
    changed: dict[str, Dimension] = {
        "id": replace(first, id="b"),
        "type": replace(first, type=pa.date32()),
        "definition": replace(first, definition="other"),
        "description": replace(first, description="other"),
        "grains": replace(first, grains=frozenset({Grains.DAY})),
        "omitted_grain": replace(first, omitted_grain=Grains.MONTH),
        "ungrained_filter": replace(first, ungrained_filter=Grains.MONTH),
        "allows_default_grain": replace(first, allows_default_grain=False),
    }
    second: Dimension = changed[field]
    ordering: tuple[Dimension, ...]
    for ordering in permutations([first, second]):
        with pytest.raises(QueryObjectValidationError, match="ambiguous"):
            resolve_dimensions(ordering, usage=usage, names=[])


def test_metadata_retains_original_object_without_resolving_default() -> None:
    dimension: Dimension = Dimension(
        "a",
        "time",
        pa.timestamp("us"),
        omitted_grain=GrainDefault.REJECT,
        ungrained_filter=GrainDefault.REJECT,
    )
    assert dimensions_by_name([dimension, dimension])["time"] is dimension
    assert dimensions_by_name([]) == {}
    assert resolve_dimensions([dimension], usage=DimensionUsage.GROUP, names=[]) == {}
    with pytest.raises(QueryObjectValidationError, match="explicit time grain"):
        resolve_dimensions([dimension], usage=DimensionUsage.GROUP)


def test_missing_field_and_unsupported_grain_are_not_silently_dropped() -> None:
    dimension: Dimension = Dimension("a", "category", pa.string())
    with pytest.raises(QueryObjectValidationError, match="not supported"):
        resolve_dimensions([dimension], usage=DimensionUsage.GROUP, names=["missing"])
    with pytest.raises(QueryObjectValidationError, match="time grain"):
        resolve_dimensions(
            [dimension],
            usage=DimensionUsage.GROUP,
            grouping_grains={"category": Grains.DAY},
        )


_CHOICES: str = "Choose one of: P1D (Day), P1M (Month), P1Y (Year)."


def _metric_time() -> Dimension:
    return Dimension(
        "private",
        "metric_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.YEAR, Grains.DAY, Grains.MONTH}),
    )


def test_unsupported_grain_names_the_grain_and_the_supported_choices() -> None:
    """A grain refusal says what to change, in the values a request sends."""
    with pytest.raises(GrainSelectionError) as excinfo:
        select_dimension(_metric_time(), Grains.HOUR)
    assert str(excinfo.value) == (
        f"The time grain PT1H (Hour) isn't available for 'metric_time'. {_CHOICES}"
    )


def test_native_refusal_names_the_supported_choices() -> None:
    """A dimension that needs a bucket lists the buckets it accepts."""
    dimension: Dimension = replace(
        _metric_time(),
        allows_default_grain=False,
        omitted_grain=Grains.DAY,
        ungrained_filter=Grains.DAY,
    )
    with pytest.raises(GrainSelectionError) as excinfo:
        select_dimension(dimension, None)
    assert str(excinfo.value) == (
        f"'metric_time' needs a time grain in this query. {_CHOICES}"
    )


def test_required_grain_names_the_supported_choices() -> None:
    """A dimension with no default bucket lists the buckets to choose from."""
    dimension: Dimension = replace(
        _metric_time(),
        omitted_grain=GrainDefault.REJECT,
        ungrained_filter=GrainDefault.REJECT,
    )
    with pytest.raises(GrainSelectionError) as excinfo:
        select_dimension(dimension, GrainDefault.REJECT)
    assert str(excinfo.value) == (
        f"An explicit time grain is required for 'metric_time'. {_CHOICES}"
    )


def test_grain_refusal_without_choices_says_to_remove_the_grain() -> None:
    """With no grain to offer, the remedy is to drop the grain that was sent."""
    category: Dimension = Dimension("a", "category", pa.string())
    with pytest.raises(GrainSelectionError) as excinfo:
        select_dimension(category, Grains.DAY)
    assert str(excinfo.value) == (
        "The time grain P1D (Day) isn't available for 'category'. "
        "Remove the time grain."
    )


@pytest.mark.parametrize(
    ("allows_default_grain", "grain", "problem"),
    [
        # No grain was sent, so there is none to remove.
        (True, GrainDefault.REJECT, "An explicit time grain is required for 'raw'."),
        (False, None, "'raw' needs a time grain in this query."),
        (
            False,
            Grains.DAY,
            "The time grain P1D (Day) isn't available for 'raw'.",
        ),
    ],
)
def test_grain_refusal_with_nothing_to_choose_says_to_remove_the_dimension(
    allows_default_grain: bool, grain: Grain | GrainDefault | None, problem: str
) -> None:
    """A dimension that can't be bucketed or used raw can only be removed."""
    raw: Dimension = Dimension(
        "a",
        "raw",
        pa.timestamp("us"),
        allows_default_grain=allows_default_grain,
        omitted_grain=GrainDefault.REJECT,
        ungrained_filter=GrainDefault.REJECT,
    )
    with pytest.raises(GrainSelectionError) as excinfo:
        select_dimension(raw, grain)
    assert str(excinfo.value) == f"{problem} Remove 'raw' from the query."


def test_grain_choices_are_ordered_for_every_accepted_representation() -> None:
    """Listing grains must not fail on a duration calendar arithmetic refuses."""
    half_month: Grain = Grain("Half month", "P0.5M")
    dimension: Dimension = replace(
        _metric_time(),
        grains=frozenset({Grains.QUARTER, half_month, Grains.HOUR, Grains.WEEK}),
    )
    with pytest.raises(GrainSelectionError) as excinfo:
        select_dimension(dimension, Grains.DAY)
    assert str(excinfo.value).endswith(
        "Choose one of: PT1H (Hour), P1W (Week), P0.5M (Half month), P3M (Quarter)."
    )


def test_grain_text_in_a_refusal_is_bounded() -> None:
    """A request's own grain string is echoed, so an oversized one is cut."""
    oversized: Grain = Grains.get("P" + "0" * 5000 + "3D")
    with pytest.raises(GrainSelectionError) as excinfo:
        select_dimension(_metric_time(), oversized)
    assert len(str(excinfo.value)) < 200
    assert grain_label(Grain("x" * 100, "P2D")) == f"P2D ({'x' * 32})"
