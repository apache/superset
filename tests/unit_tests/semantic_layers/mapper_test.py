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

import re
from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, time, timezone
from itertools import permutations
from logging import LogRecord
from typing import Any, cast
from unittest.mock import MagicMock, Mock
from zoneinfo import ZoneInfo

import freezegun
import pandas as pd
import pyarrow as pa
import pytest
from freezegun import freeze_time
from pytest_mock import MockerFixture
from superset_core.semantic_layers.errors import (
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
    SemanticResultCompletenessReason,
)
from superset_core.semantic_layers.types import (
    AdhocExpression,
    Dimension,
    DimensionSelection,
    Filter,
    FilterExpression,
    Grain,
    GrainDefault,
    Grains,
    GroupLimit,
    Metric,
    Operator,
    OrderDirection,
    OrFilter,
    PredicateType,
    SemanticQuery,
    SemanticRequest,
    SemanticResult,
)
from superset_core.semantic_layers.view import SemanticView, SemanticViewFeature

from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_object import QueryObject
from superset.common.query_object_factory import QueryObjectFactory
from superset.constants import NO_TIME_RANGE
from superset.exceptions import QueryObjectValidationError
from superset.models.helpers import QueryResult
from superset.semantic_layers import mapper
from superset.semantic_layers.cache import SemanticCacheOutcome
from superset.semantic_layers.dimension_resolution import GrainSelectionError
from superset.semantic_layers.exceptions import (
    DiscoveryTarget,
    SemanticLayerQueryRejectedError,
)
from superset.semantic_layers.mapper import (
    _coerce_scalar_filter_value,
    _convert_query_object_filter,
    _convert_time_grain,
    _get_filters_from_extras,
    _get_filters_from_query_object,
    _get_grain_time_axis_column,
    _get_group_limit_filters,
    _get_group_limit_from_query_object,
    _get_order_from_query_object,
    _get_time_axis_column,
    _get_time_bounds,
    _get_time_filter,
    _normalize_column,
    _validate_filters,
    _validate_granularity,
    _validate_group_limit,
    _validate_metrics,
    _ViewMetadata,
    get_results,
    map_query_object,
    SemanticQueryInputError,
    validate_query_object,
    ValidatedQueryObject,
    ValidatedQueryObjectFilterClause,
)
from superset.superset_typing import (
    AdhocColumn,
    Metric as QueryMetric,
    OrderBy,
    QueryObjectDict,
)
from superset.utils.core import FilterOperator, QueryObjectFilterClause

# Alias for convenience
Feature = SemanticViewFeature


class OrderedDimensions(set[Dimension]):
    """Exercise every catalog order without violating the provider's set ABC."""

    def __init__(self, dimensions: tuple[Dimension, ...]) -> None:
        super().__init__(dimensions)
        self._ordered: tuple[Dimension, ...] = dimensions

    def __iter__(self) -> Iterator[Dimension]:
        return iter(self._ordered)


@pytest.mark.parametrize("ordering", list(permutations(range(4))))
@pytest.mark.parametrize("entry", ["validation", "mapping"])
@pytest.mark.parametrize("selected_grain", [None, "P1M"])
def test_default_resolution_exhausts_catalog_orders(
    mocker: MockerFixture,
    ordering: tuple[int, ...],
    entry: str,
    selected_grain: str | None,
) -> None:
    """Every seed exercises all 24 orders, including both name-map entry paths."""
    catalog: Dimension = Dimension(
        "event_time",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY, Grains.MONTH, Grains.YEAR}),
    )
    variants: tuple[Dimension, ...] = (
        catalog,
        *(Dimension(str(index), str(index), pa.string()) for index in range(3)),
    )
    raw: DimensionSelection = DimensionSelection(catalog)
    grouped: DimensionSelection = DimensionSelection(
        catalog, Grains.MONTH if selected_grain else None
    )
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView(
        OrderedDimensions(tuple(variants[index] for index in ordering)), set()
    )
    datasource.fetch_values_predicate = None
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["event_time"],
        metrics=[],
        extras={"time_grain_sqla": selected_grain},
        filters=[{"col": "event_time", "op": "==", "val": "2026-01-20"}],
        from_dttm=datetime(2026, 1, 15),
        to_dttm=datetime(2026, 2, 1),
        time_offsets=["1 month ago"],
        orderby=[("event_time", True)],
        series_columns=["event_time"],
        series_limit=2,
        inner_from_dttm=datetime(2025, 12, 15),
        inner_to_dttm=datetime(2026, 1, 1),
    )
    # Inspect the real validation call's input without replacing its behavior.
    if entry == "validation":
        axis_spy: MagicMock = mocker.spy(mapper, "_get_grain_time_axis_column")
        _validate_granularity(
            query,
            _ViewMetadata.from_view(
                datasource.implementation, DiscoveryTarget.of(datasource)
            ),
        )
        if selected_grain:
            assert axis_spy.call_args.args[1]["event_time"] is catalog
        else:
            axis_spy.assert_not_called()
        return

    queries: list[SemanticQuery] = map_query_object(query)
    assert len(queries) == 2
    for result, lower, upper in zip(
        queries,
        (datetime(2026, 1, 15), datetime(2025, 12, 15)),
        (datetime(2026, 2, 1), datetime(2026, 1, 1)),
        strict=True,
    ):
        assert result.dimensions == [grouped]
        assert result.order == [(grouped, OrderDirection.ASC)]
        assert result.filters == {
            Filter(PredicateType.WHERE, raw, Operator.EQUALS, datetime(2026, 1, 20)),
            Filter(PredicateType.WHERE, raw, Operator.GREATER_THAN_OR_EQUAL, lower),
            Filter(PredicateType.WHERE, raw, Operator.LESS_THAN, upper),
        }
        assert result.group_limit is not None
        assert result.group_limit.dimensions == [grouped]
        assert result.group_limit.filters == {
            Filter(PredicateType.WHERE, raw, Operator.EQUALS, datetime(2026, 1, 20)),
            Filter(
                PredicateType.WHERE,
                raw,
                Operator.GREATER_THAN_OR_EQUAL,
                datetime(2025, 12, 15),
            ),
            Filter(PredicateType.WHERE, raw, Operator.LESS_THAN, datetime(2026, 1, 1)),
        }


@pytest.mark.parametrize("axis", [True, False])
@pytest.mark.parametrize("ordering", [(0, 1), (1, 0)])
def test_default_grouping_uses_declared_fallback(
    mocker: MockerFixture, axis: bool, ordering: tuple[int, ...]
) -> None:
    """Default grouping follows the declared fallback in every catalog order."""
    catalog: Dimension = Dimension(
        "event_time",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.HOUR, Grains.DAY}),
        allows_default_grain=False,
        omitted_grain=Grains.HOUR,
        ungrained_filter=Grains.HOUR,
    )
    variants: tuple[Dimension, ...] = (
        catalog,
        Dimension("unused", "unused", pa.string()),
    )
    other: Dimension = Dimension("other", "other", pa.timestamp("us"))
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView(
        OrderedDimensions(tuple(variants[index] for index in ordering) + (other,)),
        set(),
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["event_time"],
        metrics=[],
        granularity="event_time" if axis else "other",
    )
    assert map_query_object(query)[0].dimensions == [
        DimensionSelection(catalog, Grains.HOUR)
    ]


@pytest.mark.parametrize("entry", ["validation", "mapping"])
@pytest.mark.parametrize("grain", [None, Grains.MONTH])
def test_ambiguous_catalog_names_are_rejected(
    mocker: MockerFixture, entry: str, grain: Grain | None
) -> None:
    """Duplicate catalog names remain ambiguous regardless of supported grains."""
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView(
        {
            Dimension(
                "a",
                "event_time",
                pa.timestamp("us"),
                grains=frozenset({grain}) if grain else frozenset(),
            ),
            Dimension(
                "b",
                "event_time",
                pa.timestamp("us"),
                grains=frozenset({grain}) if grain else frozenset(),
            ),
            Dimension("raw", "event_time", pa.timestamp("us")),
        },
        set(),
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource, columns=["event_time"], metrics=[]
    )
    entry_point: Callable[[ValidatedQueryObject], object] = (
        validate_query_object if entry == "validation" else map_query_object
    )
    with pytest.raises(QueryObjectValidationError, match="ambiguous"):
        entry_point(query)


class MockSemanticView:
    """
    Mock implementation of the SemanticView ABC surface.

    Deliberately exposes NO public ``metrics``/``dimensions`` attributes —
    the ABC declares only ``get_metrics()``/``get_dimensions()`` — so every
    test in this file exercises the method contract; mapper code that
    duck-types the undeclared attributes fails here (apache/superset#43886).
    """

    def __init__(
        self,
        dimensions: set[Dimension],
        metrics: set[Metric],
        features: frozenset[SemanticViewFeature],
    ):
        self._dimensions = dimensions
        self._metrics = metrics
        self.features = features

    selection_identity_version: str | None = None

    def validate_selection_version(self, version: object) -> None:
        return None

    def uid(self) -> str:
        return "mock_semantic_view"

    def get_dimensions(self) -> set[Dimension]:
        return self._dimensions

    def get_metrics(self) -> set[Metric]:
        return self._metrics

    def get_compatible_dimensions(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Dimension]:
        return self._dimensions


class AbcOnlyView(SemanticView):
    """Strictly ABC-compliant view: implements ONLY the abstract surface.

    Regression fixture for apache/superset#43886 — no ``metrics`` or
    ``dimensions`` attributes exist on it, so mapper code that duck-types
    those names (instead of
    calling the declared ``get_metrics()``/``get_dimensions()``) raises
    AttributeError here. A provider built exactly to the documented ABC
    used to 500 on its first chart query.
    """

    features: frozenset[SemanticViewFeature] = frozenset()
    name = "abc_only"

    def __init__(self, dimensions: set[Dimension], metrics: set[Metric]) -> None:
        # Name-mangled on purpose (unlike MockSemanticView's _-prefixed
        # storage): guarantees no duck-typable metrics/dimensions — or even
        # _metrics/_dimensions — attribute exists on this fixture.
        self.__dimensions = dimensions
        self.__metrics = metrics

    def uid(self) -> str:
        return "abc_only"

    def get_dimensions(self) -> set[Dimension]:
        return self.__dimensions

    def get_metrics(self) -> set[Metric]:
        return self.__metrics

    def get_values(
        self, dimension: DimensionSelection, filters: set[Filter] | None = None
    ) -> SemanticResult:
        raise NotImplementedError

    def get_table(self, query: SemanticQuery) -> SemanticResult:
        raise NotImplementedError

    def get_row_count(self, query: SemanticQuery) -> SemanticResult:
        raise NotImplementedError

    def get_compatible_metrics(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Metric]:
        raise NotImplementedError

    def get_compatible_dimensions(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Dimension]:
        return self.__dimensions


@pytest.fixture
def mock_datasource(mocker: MockerFixture) -> MagicMock:
    """
    Create a mock datasource with semantic view implementation.
    """
    datasource = mocker.Mock()

    time_dim: Dimension = Dimension(
        id="orders.order_date",
        name="order_date",
        type=pa.utf8(),
        description="Order date",
        definition="order_date",
    )
    category_dim = Dimension(
        id="products.category",
        name="category",
        type=pa.utf8(),
        description="Product category",
        definition="category",
    )
    region_dim = Dimension(
        id="customers.region",
        name="region",
        type=pa.utf8(),
        description="Customer region",
        definition="region",
    )

    sales_metric = Metric(
        id="orders.total_sales",
        name="total_sales",
        type=pa.float64(),
        definition="SUM(amount)",
        description="Total sales",
    )
    count_metric = Metric(
        id="orders.order_count",
        name="order_count",
        type=pa.int64(),
        definition="COUNT(*)",
        description="Order count",
    )

    implementation = MockSemanticView(
        dimensions={time_dim, category_dim, region_dim},
        metrics={sales_metric, count_metric},
        features=frozenset(
            {
                SemanticViewFeature.GROUP_LIMIT,
                SemanticViewFeature.GROUP_OTHERS,
            }
        ),
    )

    datasource.implementation = implementation
    datasource.fetch_values_predicate = None

    return datasource


@pytest.mark.parametrize(
    "input_grain, expected_grain",
    [
        ("PT1S", Grains.SECOND),
        ("PT1M", Grains.MINUTE),
        ("PT1H", Grains.HOUR),
        ("P1D", Grains.DAY),
        ("P1W", Grains.WEEK),
        ("P1M", Grains.MONTH),
        ("P1Y", Grains.YEAR),
        ("P3M", Grains.QUARTER),
        ("INVALID", None),
        ("", None),
    ],
)
def test_convert_date_time_grain(
    input_grain: str,
    expected_grain: Grain,
) -> None:
    """
    Test conversion of time grains (hour, minute, second).
    """
    assert _convert_time_grain(input_grain) == expected_grain


@pytest.mark.parametrize(
    "extras",
    [
        {},
        {"where": "", "having": None},
        {"where": None, "having": ""},
        {"time_grain_sqla": "P1D"},
    ],
)
def test_get_filters_from_extras_empty(extras: dict[str, str | None]) -> None:
    """Empty SQL clauses and unrelated extras introduce no filters."""
    assert _get_filters_from_extras(extras) == set()


@pytest.mark.parametrize(
    "extras",
    [
        {"where": "customer_id > 100"},
        {"having": "SUM(sales) > 1000"},
        {"where": "region = 'US'", "having": "COUNT(*) > 10"},
        {"where": " "},
    ],
)
def test_get_filters_from_extras_rejects_sql(extras: dict[str, str]) -> None:
    """Direct helper calls reject SQL text rather than producing ADHOC filters."""
    with pytest.raises(ValueError, match="SQL WHERE/HAVING.*semantic views"):
        _get_filters_from_extras(extras)


@pytest.mark.parametrize("entry", ["mapping", "validation", "execution"])
@pytest.mark.parametrize(
    "extras",
    [
        {"where": "customer_id > 100"},
        {"having": "SUM(sales) > 1000"},
        {"having": "SUM(sales) != 1000"},
        {"having": "MAX(category) NOT LIKE 'a%'"},
        {"having": "MAX(category) NOT ILIKE 'A%'"},
        {"where": "region = 'US'", "having": "COUNT(*) > 10"},
    ],
)
def test_mapper_entrypoints_reject_sql_extras(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
    entry: str,
    extras: dict[str, str],
) -> None:
    """Callers bypassing QueryObject.validate still cannot dispatch SQL extras."""
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        extras=extras,
    )
    dispatch: MagicMock = mocker.patch(
        "superset.semantic_layers.mapper._dispatch_semantic_query",
        side_effect=AssertionError("provider execution reached"),
    )
    mocker.patch.object(mock_datasource.implementation, "get_table", create=True)
    operation: Callable[[ValidatedQueryObject], object] = {
        "mapping": map_query_object,
        "validation": validate_query_object,
        "execution": get_results,
    }[entry]
    error_type: type[Exception] = (
        ValueError if entry == "mapping" else QueryObjectValidationError
    )
    with pytest.raises(error_type, match="SQL WHERE/HAVING.*semantic views"):
        operation(query)
    dispatch.assert_not_called()


def test_get_time_bounds_no_offset(mock_datasource: MagicMock) -> None:
    """
    Test time bounds without offset.
    """
    from_dttm = datetime(2025, 10, 15, 0, 0, 0)
    to_dttm = datetime(2025, 10, 22, 23, 59, 59)

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=from_dttm,
        to_dttm=to_dttm,
        metrics=["total_sales"],
        columns=["category"],
    )

    result_from, result_to = _get_time_bounds(query_object, None)

    assert result_from == from_dttm
    assert result_to == to_dttm


def test_get_time_filter_no_granularity(mock_datasource: MagicMock) -> None:
    """
    Test that no time filter is created without granularity.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity=None,
    )

    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    result = _get_time_filter(query_object, None, all_dimensions)

    assert result == set()


def test_get_time_filter_with_granularity(mock_datasource: MagicMock) -> None:
    """
    Test time filter creation with granularity.
    """
    from_dttm = datetime(2025, 10, 15, 0, 0, 0)
    to_dttm = datetime(2025, 10, 22, 23, 59, 59)

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=from_dttm,
        to_dttm=to_dttm,
        metrics=["total_sales"],
        columns=["order_date", "category"],
        granularity="order_date",
    )

    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    result = _get_time_filter(query_object, None, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=from_dttm,
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.LESS_THAN,
            value=to_dttm,
        ),
    }


def test_convert_query_object_filter_temporal_range() -> None:
    """Unknown temporal columns are skipped for rejected-filter reporting."""
    all_dimensions: dict[str, Dimension] = {}
    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": "Last 7 days",
    }

    assert _convert_query_object_filter(filter_, all_dimensions) is None


def test_convert_query_object_filter_in(mock_datasource: MagicMock) -> None:
    """
    Test conversion of IN filter.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.IN.value,
        "col": "category",
        "val": ["Electronics", "Books"],
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["category"]),
            operator=Operator.IN,
            value=frozenset({"Electronics", "Books"}),
        )
    }


def test_convert_query_object_filter_ilike(
    mock_datasource: MagicMock,
) -> None:
    """
    Case-insensitive operators map through to the provider, which resolves
    them per its own collation rules. Providers unable to express ILIKE should
    advertise that through a SemanticViewFeature rather than having the mapper
    reject the operator for every provider.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    for op, expected in (
        (FilterOperator.ILIKE.value, Operator.ILIKE),
        (FilterOperator.NOT_ILIKE.value, Operator.NOT_ILIKE),
    ):
        filter_: ValidatedQueryObjectFilterClause = {
            "op": op,
            "col": "category",
            "val": "%book%",
        }
        result = _convert_query_object_filter(filter_, all_dimensions)
        assert result is not None
        assert len(result) == 1
        converted: FilterExpression = next(iter(result))
        if expected == Operator.NOT_ILIKE:
            assert isinstance(converted, OrFilter)
            assert (
                Filter(
                    PredicateType.WHERE,
                    DimensionSelection(all_dimensions["category"]),
                    Operator.IS_NULL,
                    None,
                )
                in converted.filters
            )
            converted = next(
                leaf for leaf in converted.filters if leaf.operator == expected
            )
        assert isinstance(converted, Filter)
        assert converted.operator == expected
        assert converted.column == DimensionSelection(all_dimensions["category"])
        assert converted.value == "%book%"


def test_convert_query_object_filter_is_null(mock_datasource: MagicMock) -> None:
    """
    Test conversion of IS_NULL filter.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.IS_NULL.value,
        "col": "region",
        "val": None,
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["region"]),
            operator=Operator.IS_NULL,
            value=None,
        )
    }


@pytest.mark.parametrize(
    "op, expected",
    [
        (FilterOperator.IS_NULL, Operator.IS_NULL),
        (FilterOperator.IS_NOT_NULL, Operator.IS_NOT_NULL),
    ],
)
@pytest.mark.parametrize("col", ["region", "order_date"])
def test_map_query_object_null_filter_without_val(
    mock_datasource: MagicMock,
    op: FilterOperator,
    expected: Operator,
    col: str,
) -> None:
    """
    Unary NULL filters arrive without a ``val`` key, as the frontend sends them.
    """
    all_dimensions: dict[str, Dimension] = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        filters=[{"op": op.value, "col": col}],
    )

    query: SemanticQuery
    (query,) = map_query_object(query_object)

    assert query.filters == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions[col]),
            operator=expected,
            value=None,
        )
    }


@pytest.mark.parametrize(
    "op, filter_",
    [
        *(
            (op, filter_)
            for op in (
                FilterOperator.IN,
                FilterOperator.NOT_IN,
                FilterOperator.GREATER_THAN,
                FilterOperator.LIKE,
            )
            for filter_ in ({}, {"val": None})
        ),
        # An explicit null range stays a no-op; a range never sent is rejected.
        (FilterOperator.TEMPORAL_RANGE, {}),
    ],
)
def test_convert_query_object_filter_requires_value(
    mock_datasource: MagicMock,
    op: FilterOperator,
    filter_: dict[str, None],
) -> None:
    """
    A missing value is rejected, not turned into IS NULL or dropped.
    """
    all_dimensions: dict[str, Dimension] = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    clause: ValidatedQueryObjectFilterClause = {
        "op": op.value,
        "col": "region",
        **filter_,  # type: ignore[typeddict-item]
    }

    with pytest.raises(QueryObjectValidationError, match="required|Must specify"):
        _convert_query_object_filter(clause, all_dimensions)


def test_get_filters_from_query_object_basic(mock_datasource: MagicMock) -> None:
    """
    Test basic filter extraction from query object.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["order_date", "category"],
        granularity="order_date",
    )

    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    result = _get_filters_from_query_object(query_object, None, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=datetime(2025, 10, 15),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.LESS_THAN,
            value=datetime(2025, 10, 22),
        ),
    }


@pytest.mark.parametrize("clause", ["where", "having"])
def test_get_filters_from_query_object_with_extras(
    mock_datasource: MagicMock, clause: str
) -> None:
    """Main query filters reject SQL extras instead of forwarding them."""
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        extras={clause: "customer_id > 100"},
    )

    all_dimensions: dict[str, Dimension] = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    with pytest.raises(ValueError, match="SQL WHERE/HAVING.*semantic views"):
        _get_filters_from_query_object(query_object, None, all_dimensions)


def test_get_filters_from_query_object_with_fetch_values(
    mock_datasource: MagicMock,
) -> None:
    """
    Test filter extraction with fetch values predicate.
    """
    mock_datasource.fetch_values_predicate = "tenant_id = 123"

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        apply_fetch_values_predicate=True,
    )

    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    result = _get_filters_from_query_object(query_object, None, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=datetime(2025, 10, 15),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.LESS_THAN,
            value=datetime(2025, 10, 22),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=None,
            operator=Operator.ADHOC,
            value="tenant_id = 123",
        ),
    }


def test_get_order_from_query_object_metric(mock_datasource: MagicMock) -> None:
    """
    Test order extraction with metric.
    """
    all_metrics = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[("total_sales", False)],  # DESC
    )

    result = _get_order_from_query_object(query_object, all_metrics, all_dimensions)

    assert result == [(all_metrics["total_sales"], OrderDirection.DESC)]


def test_get_order_from_query_object_dimension(mock_datasource: MagicMock) -> None:
    """
    Test order extraction with dimension.
    """
    all_metrics = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[("category", True)],  # ASC
    )

    result = _get_order_from_query_object(query_object, all_metrics, all_dimensions)

    assert result == [(all_dimensions["category"], OrderDirection.ASC)]


def test_get_order_from_query_object_adhoc(mock_datasource: MagicMock) -> None:
    """
    Test order extraction with adhoc expression.
    """
    all_metrics = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[({"label": "custom_order", "sqlExpression": "RAND()"}, True)],
    )

    result = _get_order_from_query_object(query_object, all_metrics, all_dimensions)

    assert result == [
        (
            AdhocExpression(
                id="custom_order",
                definition="RAND()",
            ),
            OrderDirection.ASC,
        )
    ]


def test_get_group_limit_from_query_object_none(mock_datasource: MagicMock) -> None:
    """
    Test that None is returned with no columns.
    """
    all_metrics = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=[],  # No columns
    )

    result = _get_group_limit_from_query_object(
        query_object,
        all_metrics,
        all_dimensions=all_dimensions,
        ranking_dimensions=all_dimensions,
    )

    assert result is None


def test_get_group_limit_from_query_object_basic(mock_datasource: MagicMock) -> None:
    """
    Test basic group limit creation.
    """
    all_metrics = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category", "region"],
        series_columns=["category"],
        series_limit=10,
        series_limit_metric="total_sales",
        order_desc=True,
    )

    result = _get_group_limit_from_query_object(
        query_object,
        all_metrics,
        all_dimensions=all_dimensions,
        ranking_dimensions=all_dimensions,
    )

    assert result == GroupLimit(
        top=10,
        dimensions=[all_dimensions["category"]],
        metric=all_metrics["total_sales"],
        direction=OrderDirection.DESC,
        group_others=False,
        filters=None,
    )


def test_get_group_limit_from_query_object_with_group_others(
    mock_datasource: MagicMock,
) -> None:
    """
    Test group limit with group_others enabled.
    """
    all_metrics = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        series_columns=["category"],
        series_limit=5,
        series_limit_metric="total_sales",
        group_others_when_limit_reached=True,
    )

    result = _get_group_limit_from_query_object(
        query_object,
        all_metrics,
        all_dimensions=all_dimensions,
        ranking_dimensions=all_dimensions,
    )

    assert result
    assert result.group_others is True


@pytest.mark.parametrize(
    ("order_desc", "direction"),
    [(True, OrderDirection.DESC), (False, OrderDirection.ASC)],
)
def test_get_group_limit_without_sort_by_ranks_by_first_metric(
    mock_datasource: MagicMock, order_desc: bool, direction: OrderDirection
) -> None:
    """
    With no series limit metric ("Sort by" empty), the series are ranked by the
    first chart metric, as datasets do, instead of leaving the provider to rank
    them by name.
    """
    all_metrics: dict[str, Metric] = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions: dict[str, Dimension] = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    ranking: dict[str, DimensionSelection] = {
        name: DimensionSelection(dimension)
        for name, dimension in all_dimensions.items()
    }

    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["order_count", "total_sales"],
        columns=["category"],
        series_columns=["category"],
        series_limit=5,
        series_limit_metric=None,
        order_desc=order_desc,
    )

    result: GroupLimit | None = _get_group_limit_from_query_object(
        query_object,
        all_metrics,
        all_dimensions=all_dimensions,
        ranking_dimensions=ranking,
    )

    assert result == GroupLimit(
        top=5,
        dimensions=[ranking["category"]],
        metric=all_metrics["order_count"],
        direction=direction,
        group_others=False,
        filters=None,
    )


def test_get_group_limit_explicit_sort_by_wins_over_first_metric(
    mock_datasource: MagicMock,
) -> None:
    """
    An explicit "Sort by" metric still ranks the series, even when it is not the
    first chart metric.
    """
    all_metrics: dict[str, Metric] = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions: dict[str, Dimension] = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    ranking: dict[str, DimensionSelection] = {
        name: DimensionSelection(dimension)
        for name, dimension in all_dimensions.items()
    }

    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["order_count", "total_sales"],
        columns=["category"],
        series_columns=["category"],
        series_limit=5,
        series_limit_metric="total_sales",
        order_desc=False,
    )

    result: GroupLimit | None = _get_group_limit_from_query_object(
        query_object,
        all_metrics,
        all_dimensions=all_dimensions,
        ranking_dimensions=ranking,
    )

    assert result
    assert result.metric == all_metrics["total_sales"]
    assert result.direction == OrderDirection.ASC


def test_get_group_limit_without_sort_by_or_metrics_has_no_rank_metric(
    mock_datasource: MagicMock,
) -> None:
    """
    With neither a "Sort by" metric nor chart metrics there is nothing to rank by,
    so the group limit carries no metric, as before.
    """
    all_metrics: dict[str, Metric] = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions: dict[str, Dimension] = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    ranking: dict[str, DimensionSelection] = {
        name: DimensionSelection(dimension)
        for name, dimension in all_dimensions.items()
    }

    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=[],
        columns=["category"],
        series_columns=["category"],
        series_limit=5,
        series_limit_metric=None,
    )

    result: GroupLimit | None = _get_group_limit_from_query_object(
        query_object,
        all_metrics,
        all_dimensions=all_dimensions,
        ranking_dimensions=ranking,
    )

    assert result
    assert result.metric is None


def test_get_group_limit_filters_no_inner_bounds(mock_datasource: MagicMock) -> None:
    """
    Test that None is returned when no inner bounds.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        inner_from_dttm=None,
        inner_to_dttm=None,
        metrics=["total_sales"],
        columns=["category"],
    )

    result = _get_group_limit_filters(query_object, all_dimensions)

    assert result is None


def test_get_group_limit_filters_same_bounds(mock_datasource: MagicMock) -> None:
    """
    Test that None is returned when inner bounds equal outer bounds.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    from_dttm = datetime(2025, 10, 15)
    to_dttm = datetime(2025, 10, 22)

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=from_dttm,
        to_dttm=to_dttm,
        inner_from_dttm=from_dttm,  # Same
        inner_to_dttm=to_dttm,  # Same
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
    )

    result = _get_group_limit_filters(query_object, all_dimensions)

    assert result is None


def test_get_group_limit_filters_different_bounds(mock_datasource: MagicMock) -> None:
    """
    Test filter creation when inner bounds differ.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        inner_from_dttm=datetime(2025, 9, 22),  # Different (30 days)
        inner_to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
    )

    result = _get_group_limit_filters(query_object, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=datetime(2025, 9, 22),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.LESS_THAN,
            value=datetime(2025, 10, 22),
        ),
    }


@pytest.mark.parametrize("clause", ["where", "having"])
def test_get_group_limit_filters_with_extras(
    mock_datasource: MagicMock, clause: str
) -> None:
    """Separate group-limit filters reject SQL extras as the main query does."""
    all_dimensions: dict[str, Dimension] = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        inner_from_dttm=datetime(2025, 9, 22),
        inner_to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        extras={clause: "customer_id > 100"},
    )

    with pytest.raises(ValueError, match="SQL WHERE/HAVING.*semantic views"):
        _get_group_limit_filters(query_object, all_dimensions)


def test_map_query_object_basic(mock_datasource: MagicMock) -> None:
    """
    Test basic query object mapping.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        row_limit=100,
        row_offset=10,
    )

    result = map_query_object(query_object)

    assert result == [
        SemanticQuery(
            metrics=[
                Metric(
                    id="orders.total_sales",
                    name="total_sales",
                    type=pa.float64(),
                    definition="SUM(amount)",
                    description="Total sales",
                ),
            ],
            dimensions=[
                DimensionSelection(
                    Dimension(
                        id="products.category",
                        name="category",
                        type=pa.utf8(),
                        definition="category",
                        description="Product category",
                    )
                ),
            ],
            filters={
                Filter(
                    type=PredicateType.WHERE,
                    column=DimensionSelection(
                        Dimension(
                            id="orders.order_date",
                            name="order_date",
                            type=pa.utf8(),
                            definition="order_date",
                            description="Order date",
                        )
                    ),
                    operator=Operator.GREATER_THAN_OR_EQUAL,
                    value=datetime(2025, 10, 15, 0, 0),
                ),
                Filter(
                    type=PredicateType.WHERE,
                    column=DimensionSelection(
                        Dimension(
                            id="orders.order_date",
                            name="order_date",
                            type=pa.utf8(),
                            definition="order_date",
                            description="Order date",
                        )
                    ),
                    operator=Operator.LESS_THAN,
                    value=datetime(2025, 10, 22, 0, 0),
                ),
            },
            order=[],
            limit=100,
            offset=10,
            group_limit=None,
        )
    ]


@pytest.mark.parametrize("selected_grain", [None, "P1M"])
def test_map_query_object_preserves_order_while_deduplicating_columns(
    mock_datasource: MagicMock,
    selected_grain: str | None,
) -> None:
    """Requested order survives deterministic raw/explicit grain selection."""
    category: Dimension = Dimension("category", "category", pa.string())
    raw: Dimension = Dimension(
        "date.raw", "event_time", pa.timestamp("us"), grains=frozenset({Grains.MONTH})
    )
    month: DimensionSelection = DimensionSelection(raw, Grains.MONTH)
    mock_datasource.implementation = AbcOnlyView(
        OrderedDimensions((raw, category)), set()
    )
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=[],
        columns=["category", "event_time", "category"],
        granularity="event_time",
        extras={"time_grain_sqla": selected_grain},
    )

    result: list[SemanticQuery] = map_query_object(query_object)

    assert result[0].dimensions == [
        DimensionSelection(category),
        month if selected_grain else DimensionSelection(raw),
    ]


@pytest.mark.parametrize(
    "columns", [["region", "category"], ["region", "category", "region"]]
)
def test_map_query_object_keeps_requested_non_temporal_column_order(
    mock_datasource: MagicMock,
    columns: list[str | AdhocColumn],
) -> None:
    """Caller order wins over catalog order for distinct non-temporal columns."""
    category: Dimension = Dimension("category", "category", pa.string())
    region: Dimension = Dimension("region", "region", pa.string())
    mock_datasource.implementation = AbcOnlyView(
        OrderedDimensions((category, region)), set()
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=[],
        columns=columns,
    )

    result: list[SemanticQuery] = map_query_object(query)

    assert result[0].dimensions == [
        DimensionSelection(region),
        DimensionSelection(category),
    ]


def test_map_query_object_with_time_offsets(mock_datasource: MagicMock) -> None:
    """
    Test mapping with time offsets.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        time_offsets=["1 week ago", "1 month ago"],
    )

    result = map_query_object(query_object)

    # Should have 3 queries: main + 2 offsets
    assert len(result) == 3
    assert result[0].filters == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(
                Dimension(
                    id="orders.order_date",
                    name="order_date",
                    type=pa.utf8(),
                    definition="order_date",
                    description="Order date",
                )
            ),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=datetime(2025, 10, 15, 0, 0),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(
                Dimension(
                    id="orders.order_date",
                    name="order_date",
                    type=pa.utf8(),
                    definition="order_date",
                    description="Order date",
                )
            ),
            operator=Operator.LESS_THAN,
            value=datetime(2025, 10, 22, 0, 0),
        ),
    }
    assert result[1].filters == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(
                Dimension(
                    id="orders.order_date",
                    name="order_date",
                    type=pa.utf8(),
                    definition="order_date",
                    description="Order date",
                )
            ),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=datetime(2025, 10, 8, 0, 0),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(
                Dimension(
                    id="orders.order_date",
                    name="order_date",
                    type=pa.utf8(),
                    definition="order_date",
                    description="Order date",
                )
            ),
            operator=Operator.LESS_THAN,
            value=datetime(2025, 10, 15, 0, 0),
        ),
    }
    assert result[2].filters == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(
                Dimension(
                    id="orders.order_date",
                    name="order_date",
                    type=pa.utf8(),
                    definition="order_date",
                    description="Order date",
                )
            ),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=datetime(2025, 9, 15, 0, 0),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(
                Dimension(
                    id="orders.order_date",
                    name="order_date",
                    type=pa.utf8(),
                    definition="order_date",
                    description="Order date",
                )
            ),
            operator=Operator.LESS_THAN,
            value=datetime(2025, 9, 22, 0, 0),
        ),
    }


def _make_grain_catalog_datasource(
    mocker: MockerFixture,
    granularity_dim_grain: Grain | None,
    extra_dim_grain: Grain | None = None,
) -> MagicMock:
    """Datasource with native, Hour and Day support on one catalog member."""
    datasource = mocker.Mock()
    base = {
        "id": "orders.order_date",
        "name": "order_date",
        "type": pa.timestamp("us"),
        "description": "Order date",
        "definition": "order_date",
    }
    date_variants: set[Dimension] = {
        Dimension(**base, grains=frozenset({Grains.HOUR, Grains.DAY}))
    }
    category = Dimension(
        id="products.category",
        name="category",
        type=pa.utf8(),
        description="Product category",
        definition="category",
    )
    sales = Metric(
        id="orders.total_sales",
        name="total_sales",
        type=pa.float64(),
        definition="SUM(amount)",
        description="Total sales",
    )
    implementation = MockSemanticView(
        dimensions=date_variants | {category},
        metrics={sales},
        features=frozenset(),
    )
    datasource.implementation = implementation
    datasource.fetch_values_predicate = None
    return datasource


def test_map_query_object_selects_requested_grain(
    mocker: MockerFixture,
) -> None:
    """Only the requested grain is sent to the provider."""
    datasource: MagicMock = _make_grain_catalog_datasource(
        mocker, granularity_dim_grain=Grains.DAY
    )
    query_object = ValidatedQueryObject(
        datasource=datasource,
        metrics=["total_sales"],
        columns=["category", "order_date"],
        granularity="order_date",
        extras={"time_grain_sqla": "P1D"},
    )

    result = map_query_object(query_object)

    selected_grains = {dim.grain for dim in result[0].dimensions}
    assert selected_grains == {
        Grains.DAY,
        None,
    }  # day for order_date, None for category


def _sunburst_semantic_query(
    datasource: MagicMock, columns: list[str], **query_kwargs: Any
) -> ValidatedQueryObject:
    """
    The query a Sunburst saved from Explore sends to a semantic view, built by
    the shared Sunburst query builder from its daily-grained form data.
    """
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )

    [query] = build_query_objects_from_form_data(
        {
            "viz_type": "sunburst_v2",
            "columns": columns,
            "metric": "total_sales",
            "time_grain_sqla": "P1D",
            "temporal_columns_lookup": {"order_date": True},
        }
    )
    return ValidatedQueryObject(
        datasource=datasource,
        metrics=query["metrics"],
        columns=query["columns"],
        extras=query.get("extras") or {},
        **query_kwargs,
    )


def test_sunburst_grained_level_and_cross_filter_on_semantic_view(
    mocker: MockerFixture,
) -> None:
    """
    A Sunburst's grained temporal level reaches the semantic view as a column
    reference at the saved grain, and a cross-filter on one of its levels keeps a
    plain dimension name that the filter validator accepts.
    """
    datasource: MagicMock = _make_grain_catalog_datasource(
        mocker, granularity_dim_grain=Grains.DAY
    )
    query_object = _sunburst_semantic_query(
        datasource,
        ["order_date", "category"],
        filters=[{"col": "category", "op": "IN", "val": ["toys"]}],
    )
    assert query_object.columns[0] == {
        "timeGrain": "P1D",
        "columnType": "BASE_AXIS",
        "sqlExpression": "order_date",
        "label": "order_date",
        "expressionType": "SQL",
        "isColumnReference": True,
    }

    assert validate_query_object(query_object)
    [semantic_query] = map_query_object(query_object)
    grains = {dim.name: dim.grain for dim in semantic_query.dimensions}
    assert grains == {"order_date": Grains.DAY, "category": None}
    assert semantic_query.filters is not None
    filter_columns = set()
    for filter_ in semantic_query.filters:
        assert isinstance(filter_, Filter)
        assert filter_.column is not None
        filter_columns.add(filter_.column.name)
    assert filter_columns == {"category"}


def test_box_plot_grained_time_column_on_semantic_view(
    mocker: MockerFixture,
) -> None:
    """
    The server-built Box Plot query distributes across a semantic view's time
    dimension at the saved grain instead of refusing it as custom SQL.
    """
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )

    datasource: MagicMock = _make_grain_catalog_datasource(
        mocker, granularity_dim_grain=Grains.DAY
    )
    query: dict[str, Any]
    [query] = build_query_objects_from_form_data(
        {
            "datasource": "1__semantic_view",
            "viz_type": "box_plot",
            "columns": ["order_date"],
            "groupby": ["category"],
            "metrics": ["total_sales"],
            "time_grain_sqla": "P1D",
            "temporal_columns_lookup": {"order_date": True},
            "whiskerOptions": "Tukey / Outliers",
        }
    )
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        metrics=query["metrics"],
        columns=query["columns"],
        extras=query.get("extras") or {},
    )

    assert validate_query_object(query_object)
    semantic_query: SemanticQuery
    [semantic_query] = map_query_object(query_object)
    grains: dict[str, Grain | None] = {
        dim.name: dim.grain for dim in semantic_query.dimensions
    }
    assert grains == {"order_date": Grains.DAY, "category": None}


def test_sunburst_dormant_grain_on_categorical_levels_on_semantic_view(
    mocker: MockerFixture,
) -> None:
    """
    A Sunburst whose levels are all categorical drops its dormant grain instead
    of sending one the semantic view would reject for having no time column.
    """
    datasource: MagicMock = _make_grain_catalog_datasource(
        mocker, granularity_dim_grain=Grains.DAY
    )
    query_object = _sunburst_semantic_query(datasource, ["category"])

    assert "time_grain_sqla" not in query_object.extras
    assert validate_query_object(query_object)
    [semantic_query] = map_query_object(query_object)
    assert [dim.name for dim in semantic_query.dimensions] == ["category"]


def test_map_query_object_selects_native_default(
    mocker: MockerFixture,
) -> None:
    """Omitted grouping resolves the declared native default."""
    datasource: MagicMock = _make_grain_catalog_datasource(
        mocker, granularity_dim_grain=None
    )
    query_object = ValidatedQueryObject(
        datasource=datasource,
        metrics=["total_sales"],
        columns=["category", "order_date"],
        granularity="order_date",
        # No time_grain_sqla in extras
    )

    result = map_query_object(query_object)

    order_date_dims = [dim for dim in result[0].dimensions if dim.name == "order_date"]
    assert len(order_date_dims) == 1
    assert order_date_dims[0].grain is None


def test_map_query_object_rejects_unsupported_grain_without_native_default(
    mocker: MockerFixture,
) -> None:
    """Explicit unsupported grouping must not silently fall back."""
    datasource = mocker.Mock()
    base = {
        "id": "orders.order_date",
        "name": "order_date",
        "type": pa.timestamp("us"),
        "description": "Order date",
        "definition": "order_date",
    }
    # HOUR and DAY only — no grain=None, no MONTH.
    variants: set[Dimension] = {
        Dimension(
            **base,
            grains=frozenset({Grains.HOUR, Grains.DAY}),
            allows_default_grain=False,
            omitted_grain=Grains.HOUR,
            ungrained_filter=Grains.HOUR,
        )
    }
    sales = Metric(
        id="orders.total_sales",
        name="total_sales",
        type=pa.float64(),
        definition="SUM(amount)",
        description="Total sales",
    )
    implementation = MockSemanticView(
        dimensions=variants,
        metrics={sales},
        features=frozenset(),
    )
    datasource.implementation = implementation
    datasource.fetch_values_predicate = None

    query_object = ValidatedQueryObject(
        datasource=datasource,
        metrics=["total_sales"],
        columns=["order_date"],
        granularity="order_date",
        extras={"time_grain_sqla": "P1M"},  # MONTH — not in variants
    )

    with pytest.raises(
        QueryObjectValidationError,
        match=re.escape(
            "The time grain P1M (Month) isn't available for 'order_date'. "
            "Choose one of: PT1H (Hour), P1D (Day)."
        ),
    ):
        map_query_object(query_object)


def test_map_query_object_rejects_unsupported_grain_with_native_default(
    mocker: MockerFixture,
) -> None:
    """Explicit unsupported grouping must not silently fall back."""
    datasource = mocker.Mock()
    base = {
        "id": "orders.order_date",
        "name": "order_date",
        "type": pa.timestamp("us"),
        "description": "Order date",
        "definition": "order_date",
    }
    variants: set[Dimension] = {Dimension(**base, grains=frozenset({Grains.HOUR}))}
    sales = Metric(
        id="orders.total_sales",
        name="total_sales",
        type=pa.float64(),
        definition="SUM(amount)",
        description="Total sales",
    )
    implementation = MockSemanticView(
        dimensions=variants,
        metrics={sales},
        features=frozenset(),
    )
    datasource.implementation = implementation
    datasource.fetch_values_predicate = None

    query_object = ValidatedQueryObject(
        datasource=datasource,
        metrics=["total_sales"],
        columns=["order_date"],
        granularity="order_date",
        extras={"time_grain_sqla": "P1D"},  # DAY — not in variants
    )

    with pytest.raises(
        QueryObjectValidationError,
        match=re.escape(
            "The time grain P1D (Day) isn't available for 'order_date'. "
            "Choose one of: PT1H (Hour)."
        ),
    ):
        map_query_object(query_object)


def test_map_query_object_uses_native_default_for_non_axis_time_dim(
    mocker: MockerFixture,
) -> None:
    """Non-axis temporal dimensions retain their declared native default."""
    datasource = mocker.Mock()
    shipped_base = {
        "id": "shipments.shipped_at",
        "name": "shipped_at",
        "type": pa.timestamp("us"),
        "description": "Ship time",
        "definition": "shipped_at",
    }
    shipped_variants: set[Dimension] = {
        Dimension(**shipped_base, grains=frozenset({Grains.HOUR, Grains.DAY}))
    }
    order_date = Dimension(
        id="orders.order_date",
        name="order_date",
        type=pa.timestamp("us"),
        description="Order date",
        definition="order_date",
    )
    sales = Metric(
        id="orders.total_sales",
        name="total_sales",
        type=pa.float64(),
        definition="SUM(amount)",
        description="Total sales",
    )
    implementation = MockSemanticView(
        dimensions=shipped_variants | {order_date},
        metrics={sales},
        features=frozenset(),
    )
    datasource.implementation = implementation
    datasource.fetch_values_predicate = None

    query_object = ValidatedQueryObject(
        datasource=datasource,
        metrics=["total_sales"],
        columns=["order_date", "shipped_at"],
        granularity="order_date",
    )

    result = map_query_object(query_object)

    shipped_dims = [d for d in result[0].dimensions if d.name == "shipped_at"]
    assert len(shipped_dims) == 1
    assert shipped_dims[0].grain is None


def test_get_grain_time_axis_column_returns_granularity_when_set(
    mocker: MockerFixture,
) -> None:
    """Legacy path: ``granularity`` short-circuits scanning ``columns``."""
    qo = mocker.Mock()
    qo.granularity = "order_date"
    assert _get_grain_time_axis_column(qo, {}, ()) == "order_date"


def test_get_grain_time_axis_column_finds_temporal_in_columns(
    mocker: MockerFixture,
) -> None:
    """Modern x_axis path: the sole temporal dim in ``columns`` is the axis."""
    all_dims = {
        "category": Dimension(
            id="products.category",
            name="category",
            type=pa.utf8(),
            definition="category",
        ),
        "order_date": Dimension(
            id="orders.order_date",
            name="order_date",
            type=pa.timestamp("us"),
            definition="order_date",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.columns = ["category", "order_date"]
    assert (
        _get_grain_time_axis_column(qo, all_dims, tuple(all_dims.values()))
        == "order_date"
    )


def test_get_grain_time_axis_column_skips_unknown_columns(
    mocker: MockerFixture,
) -> None:
    """A column not present in the semantic view is silently skipped."""
    all_dims = {
        "category": Dimension(
            id="products.category",
            name="category",
            type=pa.utf8(),
            definition="category",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.columns = ["does_not_exist", "category"]
    # No temporal dim in columns — returns None.
    assert _get_grain_time_axis_column(qo, all_dims, tuple(all_dims.values())) is None


def test_get_grain_time_axis_column_skips_unparseable_adhoc_columns(
    mocker: MockerFixture,
) -> None:
    """An adhoc column that ``_normalize_column`` rejects is silently skipped."""
    all_dims = {
        "order_date": Dimension(
            id="orders.order_date",
            name="order_date",
            type=pa.timestamp("us"),
            definition="order_date",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    # First column is an adhoc dict without ``isColumnReference`` — raises in
    # ``_normalize_column`` and the loop should keep going.
    qo.columns = [{"label": "unsupported", "sqlExpression": "lower(x)"}, "order_date"]
    assert (
        _get_grain_time_axis_column(qo, all_dims, tuple(all_dims.values()))
        == "order_date"
    )


def test_get_grain_time_axis_column_returns_none_on_multiple_temporal_columns(
    mocker: MockerFixture,
) -> None:
    """
    Ambiguity guard: with ``granularity`` unset and more than one temporal
    column selected, ``QueryObject`` alone cannot identify the x-axis
    (``form_data`` is not carried through). We return ``None`` rather than
    picking one arbitrarily, and the grain-application path falls back to
    raw variants for every column.
    """
    all_dims = {
        "created_at": Dimension(
            id="orders.created_at",
            name="created_at",
            type=pa.timestamp("us"),
            definition="created_at",
        ),
        "shipped_at": Dimension(
            id="orders.shipped_at",
            name="shipped_at",
            type=pa.timestamp("us"),
            definition="shipped_at",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.columns = ["created_at", "shipped_at"]
    assert _get_grain_time_axis_column(qo, all_dims, tuple(all_dims.values())) is None


def test_get_grain_time_axis_column_returns_none_when_no_temporal_columns(
    mocker: MockerFixture,
) -> None:
    """Without ``granularity`` and without a temporal column we return None."""
    all_dims = {
        "category": Dimension(
            id="products.category",
            name="category",
            type=pa.utf8(),
            definition="category",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.columns = ["category"]
    assert _get_grain_time_axis_column(qo, all_dims, tuple(all_dims.values())) is None


def test_convert_query_object_filter_unknown_operator(
    mock_datasource: MagicMock,
) -> None:
    """
    Test filter with unknown operator raises ValueError.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    filter_: ValidatedQueryObjectFilterClause = {
        "op": "UNKNOWN_OPERATOR",
        "col": "category",
        "val": "Electronics",
    }

    with pytest.raises(ValueError, match="Unsupported filter operator"):
        _convert_query_object_filter(filter_, all_dimensions)


def test_validate_query_object_undefined_metric_error(
    mock_datasource: MagicMock,
) -> None:
    """
    Test validation error for undefined metrics.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["undefined_metric"],
        columns=["order_date"],
    )

    with pytest.raises(QueryObjectValidationError) as captured:
        validate_query_object(query_object)
    assert str(captured.value) == (
        "Metrics not in this semantic view: 'undefined_metric'. They may have "
        "been removed or renamed in the semantic layer. Select available "
        "metrics or remove them."
    )


def test_validate_query_object_undefined_dimension_error(
    mock_datasource: MagicMock,
) -> None:
    """
    Test validation error for undefined dimensions.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["undefined_dimension"],
    )

    with pytest.raises(QueryObjectValidationError) as captured:
        validate_query_object(query_object)
    assert str(captured.value) == (
        "Dimensions not in this semantic view: 'undefined_dimension'. They may "
        "have been removed or renamed in the semantic layer. Select available "
        "dimensions or remove them."
    )


def test_validate_query_object_names_only_missing_members_in_chart_order(
    mock_datasource: MagicMock,
) -> None:
    """A chart saved before a metric was removed names exactly what is gone."""
    metrics: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["zeta_removed", "total_sales", "alpha_renamed", "zeta_removed"],
        columns=["category"],
    )
    captured: pytest.ExceptionInfo[QueryObjectValidationError]
    with pytest.raises(QueryObjectValidationError) as captured:
        validate_query_object(metrics)
    assert "view: 'zeta_removed', 'alpha_renamed'. They" in str(captured.value)
    assert "total_sales" not in str(captured.value)

    dimensions: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["region", "old_region", "category"],
    )
    with pytest.raises(QueryObjectValidationError) as captured:
        validate_query_object(dimensions)
    assert "not in this semantic view: 'old_region'. They" in str(captured.value)


@pytest.mark.parametrize(
    "selection,message",
    [
        pytest.param(
            {
                "columns": [
                    {
                        "columnType": "BASE_AXIS",
                        "isColumnReference": True,
                        "sqlExpression": "old_order_date",
                        "label": "old_order_date",
                        "expressionType": "SQL",
                    }
                ]
            },
            "Dimensions not in this semantic view: 'old_order_date'.",
            id="time-series-x-axis",
        ),
        pytest.param(
            {"granularity": "old_order_date"},
            "Dimensions not in this semantic view: 'old_order_date'.",
            id="legacy-time-column",
        ),
        pytest.param(
            {
                "series_limit_metric": "old_sales",
                "series_columns": ["category"],
                "series_limit": 10,
            },
            "Metrics not in this semantic view: 'old_sales'.",
            id="series-limit-metric",
        ),
        pytest.param(
            {
                "series_columns": ["old_region"],
                "columns": ["category"],
                "series_limit": 10,
            },
            "Dimensions not in this semantic view: 'old_region'.",
            id="series-column",
        ),
        pytest.param(
            {"orderby": [("old_sales", False), ("total_sales", True)]},
            "Sort members not in this semantic view: 'old_sales'.",
            id="order-by",
        ),
    ],
)
def test_validate_query_object_names_members_removed_from_any_role(
    mock_datasource: MagicMock,
    selection: dict[str, Any],
    message: str,
) -> None:
    """A saved chart names a removed member wherever the chart refers to it."""
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        **{"metrics": ["total_sales"], "columns": ["category"], **selection},
    )
    captured: pytest.ExceptionInfo[QueryObjectValidationError]
    with pytest.raises(QueryObjectValidationError) as captured:
        validate_query_object(query_object)
    assert str(captured.value).startswith(message)
    assert "removed or renamed in the semantic layer" in str(captured.value)


@pytest.mark.parametrize(
    "column",
    [
        pytest.param({"sqlExpression": "upper(category)", "label": "upper"}, id="sql"),
        pytest.param(
            {"isColumnReference": True, "sqlExpression": "", "label": "empty"},
            id="empty-reference",
        ),
        pytest.param(
            {"isColumnReference": True, "sqlExpression": None, "label": "none"},
            id="missing-reference",
        ),
    ],
)
def test_validate_query_object_still_refuses_true_adhoc_dimensions(
    mock_datasource: MagicMock, column: dict[str, Any]
) -> None:
    """Only named column references name a missing member; the rest stay refused."""
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=[cast(AdhocColumn, column)],
    )
    with pytest.raises(
        QueryObjectValidationError, match="Adhoc dimensions are not supported"
    ):
        validate_query_object(query_object)


def test_validate_query_object_text_groupings_ignore_time_grain(
    mock_datasource: MagicMock,
) -> None:
    """A field named order_date is still categorical when its metadata says text."""
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["order_date", "category"],
        extras={"time_grain_sqla": "P1D"},
    )
    assert validate_query_object(query_object)
    assert all(
        dimension.grain is None
        for dimension in map_query_object(query_object)[0].dimensions
    )


def test_validate_query_object_unsupported_time_grain_error(
    mocker: MockerFixture,
) -> None:
    """
    Test validation error for unsupported time grain.
    """
    mock_datasource: MagicMock = _make_grain_catalog_datasource(
        mocker, granularity_dim_grain=Grains.DAY
    )
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["order_date", "category"],
        granularity="order_date",
        extras={"time_grain_sqla": "P1Y"},  # Year grain not supported
    )

    with pytest.raises(
        QueryObjectValidationError,
        match=(
            "The time grain is not supported for the time column in the Semantic View."
        ),
    ):
        validate_query_object(query_object)


def test_validate_query_object_group_limit_not_supported_error(
    mocker: MockerFixture,
) -> None:
    """
    Test validation error when group limit not supported.
    """
    mock_datasource = mocker.Mock()
    time_dim: Dimension = Dimension(
        "order_date", "order_date", pa.utf8(), "order_date", "Date"
    )
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    sales_metric = Metric(
        "total_sales", "total_sales", pa.float64(), "SUM(amount)", "Sales"
    )

    mock_datasource.implementation = MockSemanticView(
        dimensions={time_dim, category_dim},
        metrics={sales_metric},
        features=frozenset(),  # No GROUP_LIMIT feature
    )

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["order_date", "category"],
        series_columns=["category"],
        series_limit=10,
    )

    with pytest.raises(
        QueryObjectValidationError, match="Group limit is not supported"
    ):
        validate_query_object(query_object)


def test_get_results_ignores_limit_without_series_columns(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep stored Pivot results unlimited without changing the cache input."""
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        series_columns=[],
        series_limit=2,
        series_limit_metric="total_sales",
    )
    rows: pd.DataFrame = pd.DataFrame(
        {"category": ["Books", "Clothing"], "total_sales": [500.0, 750.0]}
    )
    mock_datasource.implementation.get_table = mocker.Mock(
        return_value=SemanticResult(requests=[], results=pa.Table.from_pandas(rows))
    )

    with caplog.at_level("DEBUG", logger="superset.semantic_layers.mapper"):
        result: QueryResult = get_results(query_object)

    pd.testing.assert_frame_equal(result.df, rows)
    assert (
        mock_datasource.implementation.get_table.call_args.args[0].group_limit is None
    )
    assert query_object.series_limit == 2
    assert "Treating semantic series_limit=2 as 0" in caplog.text


def test_chart_data_command_replays_stored_limit_without_series_columns(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A chart-data command can run the old stored context unchanged."""
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        series_columns=[],
        series_limit=2,
        series_limit_metric="total_sales",
    )
    rows: pd.DataFrame = pd.DataFrame(
        {"category": ["Books", "Clothing"], "total_sales": [500.0, 750.0]}
    )
    mock_datasource.implementation.get_table = mocker.Mock(
        return_value=SemanticResult(requests=[], results=pa.Table.from_pandas(rows))
    )
    mock_datasource.get_query_result.side_effect = get_results
    mock_datasource.column_names = ["category", "total_sales"]
    mock_datasource.columns = []
    mock_datasource.type = "semantic_view"
    mock_datasource.cache_timeout = 0
    mock_datasource.get_extra_cache_keys.return_value = []
    mock_datasource.uid = "semantic-test"
    mock_datasource.changed_on = None
    mock_datasource.database = None
    query_context: QueryContext = QueryContext(
        datasource=mock_datasource,
        queries=[query_object],
        slice_=None,
        form_data=None,
        result_type=ChartDataResultType.FULL,
        result_format=ChartDataResultFormat.JSON,
        force=True,
        cache_values={"queries": [query_object.to_dict()]},
    )
    cache_key_before: str | None = query_context.query_cache_key(query_object)

    payload: dict[str, Any] = ChartDataCommand(query_context).run()

    assert payload["queries"][0]["data"] == [
        {"category": "Books", "total_sales": 500.0},
        {"category": "Clothing", "total_sales": 750.0},
    ]
    assert query_object.series_limit == 2
    assert query_context.query_cache_key(query_object) == cache_key_before


def test_validate_query_object_undefined_series_column_error(
    mock_datasource: MagicMock,
) -> None:
    """
    Test validation error for undefined series columns.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["order_date", "category"],
        series_columns=["undefined_column"],
        series_limit=10,
    )

    with pytest.raises(
        QueryObjectValidationError,
        match="Dimensions not in this semantic view: 'undefined_column'",
    ):
        validate_query_object(query_object)


@pytest.mark.parametrize(
    "filter_op, expected_operator",
    [
        ("==", Operator.EQUALS),
        ("!=", Operator.NOT_EQUALS),
        ("<", Operator.LESS_THAN),
        (">", Operator.GREATER_THAN),
        ("<=", Operator.LESS_THAN_OR_EQUAL),
        (">=", Operator.GREATER_THAN_OR_EQUAL),
    ],
)
def test_convert_query_object_filter(
    filter_op: str,
    expected_operator: Operator,
) -> None:
    """
    Test filter with different operators.
    """
    all_dimensions = {
        "category": Dimension("category", "category", pa.utf8(), "category", "Category")
    }

    filter_: ValidatedQueryObjectFilterClause = {
        "op": filter_op,
        "col": "category",
        "val": "Electronics",
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    expected: Filter = Filter(
        type=PredicateType.WHERE,
        column=DimensionSelection(all_dimensions["category"]),
        operator=expected_operator,
        value="Electronics",
    )
    expected_filters: set[FilterExpression] = (
        {
            OrFilter(
                frozenset(
                    {
                        expected,
                        Filter(
                            PredicateType.WHERE,
                            DimensionSelection(all_dimensions["category"]),
                            Operator.IS_NULL,
                            None,
                        ),
                    }
                )
            )
        }
        if filter_op == "!="
        else {expected}
    )
    assert result == expected_filters


def test_convert_query_object_filter_like() -> None:
    """
    Test filter with LIKE operator.
    """
    all_dimensions = {"name": Dimension("name", "name", pa.utf8(), "name", "Name")}

    filter_: ValidatedQueryObjectFilterClause = {
        "op": "LIKE",
        "col": "name",
        "val": "%test%",
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["name"]),
            operator=Operator.LIKE,
            value="%test%",
        )
    }


def test_convert_query_object_filter_coerces_integer_string_value() -> None:
    """Test scalar filter values are coerced to dimension type."""
    all_dimensions = {
        "birthyear": Dimension(
            "birthyear",
            "birthyear",
            pa.int64(),
            "birthyear",
            "Birthyear",
        )
    }

    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.GREATER_THAN_OR_EQUALS.value,
        "col": "birthyear",
        "val": "1982",
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["birthyear"]),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=1982,
        )
    }


def test_convert_query_object_filter_coerces_in_integer_values() -> None:
    """Test IN filter list values are coerced element-wise."""
    all_dimensions = {
        "order_id__amount": Dimension(
            "order_id__amount",
            "order_id__amount",
            pa.int64(),
            "order_id__amount",
            "Order amount",
        )
    }

    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.IN.value,
        "col": "order_id__amount",
        "val": ["58", "61"],
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_id__amount"]),
            operator=Operator.IN,
            value=frozenset({58, 61}),
        )
    }


def test_convert_query_object_filter_invalid_integer_value_raises() -> None:
    """Test invalid integer value raises a clear error."""
    all_dimensions = {
        "birthyear": Dimension(
            "birthyear",
            "birthyear",
            pa.int64(),
            "birthyear",
            "Birthyear",
        )
    }

    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.GREATER_THAN_OR_EQUALS.value,
        "col": "birthyear",
        "val": "nineteen-eighty-two",
    }

    with pytest.raises(
        ValueError,
        match="Invalid integer value 'nineteen-eighty-two' for filter column birthyear",
    ):
        _convert_query_object_filter(filter_, all_dimensions)


def test_get_results_without_time_offsets(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results without time offsets returns main query result.
    """
    # Create mock dataframe for main query
    main_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books", "Clothing"],
            "total_sales": [1000.0, 500.0, 750.0],
        }
    )

    # Mock the semantic view's get_table method
    mock_result = SemanticResult(
        requests=[
            SemanticRequest(
                type="SQL",
                definition="SELECT category, SUM(amount) FROM orders GROUP BY category",
            )
        ],
        results=pa.Table.from_pandas(main_df),
    )

    mock_datasource.implementation.get_table = mocker.Mock(return_value=mock_result)

    # Create query object without time offsets
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
    )

    # Call get_results
    result = get_results(query_object)

    assert result.df is not None
    assert "SQL" in result.query

    # Verify DataFrame matches main query result
    pd.testing.assert_frame_equal(result.df, main_df)


def test_date_resample_fills_gaps_through_get_results(
    mock_datasource: MagicMock, mocker: MockerFixture
) -> None:
    """Provider DATE results fill chart gaps without shifting the selected range."""
    mock_datasource.implementation._dimensions = {
        Dimension("orders.order_date", "order_date", pa.date32())
    }
    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[
            SemanticResult(
                requests=[],
                results=pa.table(
                    {
                        "order_date": pa.array(
                            [date(2026, 1, 5), date(2026, 1, 7)], type=pa.date32()
                        ),
                        "total_sales": [1, 3],
                    }
                ),
            ),
        ]
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2026, 1, 5),
        to_dttm=datetime(2026, 1, 8),
        metrics=["total_sales"],
        columns=["order_date"],
        granularity="order_date",
        post_processing=[
            {
                "operation": "pivot",
                "options": {
                    "index": ["order_date"],
                    "columns": [],
                    "aggregates": {
                        "total_sales": {"operator": "mean"},
                    },
                },
            },
            {
                "operation": "resample",
                "options": {"method": "asfreq", "rule": "1D", "fill_value": 0},
            },
            {"operation": "flatten"},
        ],
    )
    result: QueryResult = get_results(query)
    frame: pd.DataFrame = query.exec_post_processing(result.df)
    assert frame["total_sales"].tolist() == [1, 0, 3]
    assert frame["order_date"].dt.date.tolist() == [
        date(2026, 1, 5),
        date(2026, 1, 6),
        date(2026, 1, 7),
    ]
    main_query: SemanticQuery = mock_datasource.implementation.get_table.call_args_list[
        0
    ].args[0]
    assert main_query.filters is not None
    conditions: list[Filter] = [
        item for item in main_query.filters if isinstance(item, Filter)
    ]
    assert len(conditions) == len(main_query.filters)
    assert {(item.operator, item.value) for item in conditions} == {
        (Operator.GREATER_THAN_OR_EQUAL, datetime(2026, 1, 5)),
        (Operator.LESS_THAN, datetime(2026, 1, 8)),
    }


def test_get_results_with_single_time_offset(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results with a single time offset joins correctly.
    """
    # Create mock dataframes
    main_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books", "Clothing"],
            "total_sales": [1000.0, 500.0, 750.0],
        }
    )

    offset_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books", "Clothing"],
            "total_sales": [950.0, 480.0, 700.0],
        }
    )

    # Mock the semantic view's get_table method
    # It will be called twice: once for main, once for offset
    mock_main_result = SemanticResult(
        requests=[
            SemanticRequest(
                type="SQL",
                definition=(
                    "SELECT category, SUM(amount) FROM orders "
                    "WHERE date >= '2025-10-15' GROUP BY category"
                ),
            )
        ],
        results=pa.Table.from_pandas(main_df.copy()),
    )

    mock_offset_result = SemanticResult(
        requests=[
            SemanticRequest(
                type="SQL",
                definition=(
                    "SELECT category, SUM(amount) FROM orders "
                    "WHERE date >= '2025-10-08' GROUP BY category"
                ),
            )
        ],
        results=pa.Table.from_pandas(offset_df.copy()),
    )

    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[mock_main_result, mock_offset_result]
    )

    # Create query object with time offset
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        time_offsets=["1 week ago"],
    )

    # Call get_results
    result = get_results(query_object)

    # Verify result structure - QueryResult with query containing both SQL statements
    assert result.df is not None
    assert "SQL" in result.query

    # Verify DataFrame has both main and offset metrics
    expected_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books", "Clothing"],
            "total_sales": [1000.0, 500.0, 750.0],
            "total_sales__1 week ago": [950.0, 480.0, 700.0],
        }
    )

    pd.testing.assert_frame_equal(result.df, expected_df)


def test_get_results_with_multiple_time_offsets(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results with multiple time offsets joins all correctly.
    """
    # Create mock dataframes
    main_df = pd.DataFrame(
        {
            "region": ["US", "UK", "JP"],
            "order_count": [100, 50, 75],
        }
    )

    offset_1w_df = pd.DataFrame(
        {
            "region": ["US", "UK", "JP"],
            "order_count": [95, 48, 70],
        }
    )

    offset_1m_df = pd.DataFrame(
        {
            "region": ["US", "UK", "JP"],
            "order_count": [80, 40, 60],
        }
    )

    mock_main_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="MAIN QUERY")],
        results=pa.Table.from_pandas(main_df.copy()),
    )

    mock_offset_1w_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="OFFSET 1W QUERY")],
        results=pa.Table.from_pandas(offset_1w_df.copy()),
    )

    mock_offset_1m_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="OFFSET 1M QUERY")],
        results=pa.Table.from_pandas(offset_1m_df.copy()),
    )

    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[mock_main_result, mock_offset_1w_result, mock_offset_1m_result]
    )

    # Create query object with multiple time offsets
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["order_count"],
        columns=["region"],
        granularity="order_date",
        time_offsets=["1 week ago", "1 month ago"],
    )

    # Call get_results
    result = get_results(query_object)

    # Verify result structure - QueryResult with combined query strings
    assert result.df is not None
    assert "MAIN QUERY" in result.query
    assert "OFFSET 1W QUERY" in result.query
    assert "OFFSET 1M QUERY" in result.query

    # Verify DataFrame has all metrics
    expected_df = pd.DataFrame(
        {
            "region": ["US", "UK", "JP"],
            "order_count": [100, 50, 75],
            "order_count__1 week ago": [95, 48, 70],
            "order_count__1 month ago": [80, 40, 60],
        }
    )

    pd.testing.assert_frame_equal(result.df, expected_df)


def test_get_results_with_time_offset_and_no_dimensions(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Aggregate-only queries (no dimensions) with a time offset should not
    crash. Regression for ``IndexError: list index out of range`` inside
    pandas, which fired when ``main_df.merge(..., on=[])`` was attempted
    because the empty ``columns`` list left no join keys.
    """
    # Aggregate without group-by produces a single row per query.
    main_df = pd.DataFrame({"total_sales": [1000.0]})
    offset_df = pd.DataFrame({"total_sales": [950.0]})

    mock_main_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="SELECT SUM(amount)")],
        results=pa.Table.from_pandas(main_df.copy()),
    )
    mock_offset_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="SELECT SUM(amount)")],
        results=pa.Table.from_pandas(offset_df.copy()),
    )
    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[mock_main_result, mock_offset_result]
    )

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=[],
        granularity="order_date",
        time_offsets=["1 day ago"],
    )

    # No exception, and the offset value rides alongside the main one.
    result = get_results(query_object)
    expected_df = pd.DataFrame(
        {
            "total_sales": [1000.0],
            "total_sales__1 day ago": [950.0],
        }
    )
    pd.testing.assert_frame_equal(result.df, expected_df)


def test_get_results_with_empty_offset_result(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results handles empty offset results gracefully.
    """
    # Create mock dataframes
    main_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books"],
            "total_sales": [1000.0, 500.0],
        }
    )

    # Empty offset result
    offset_df = pd.DataFrame()

    mock_main_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="MAIN QUERY")],
        results=pa.Table.from_pandas(main_df.copy()),
    )

    mock_offset_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="OFFSET QUERY")],
        results=pa.Table.from_pandas(offset_df),
    )

    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[mock_main_result, mock_offset_result]
    )

    # Create query object with time offset
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        time_offsets=["1 week ago"],
    )

    # Call get_results
    result = get_results(query_object)

    # Verify result structure
    assert result.df is not None
    assert "MAIN QUERY" in result.query
    assert "OFFSET QUERY" in result.query

    # Verify DataFrame has NaN for missing offset data
    assert "total_sales__1 week ago" in result.df.columns
    assert result.df["total_sales__1 week ago"].isna().all()


def test_get_results_with_partial_offset_match(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results with partial matches in offset data (left join behavior).
    """
    # Main query has 3 categories
    main_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books", "Clothing"],
            "total_sales": [1000.0, 500.0, 750.0],
        }
    )

    # Offset query only has 2 categories (Books missing)
    offset_df = pd.DataFrame(
        {
            "category": ["Electronics", "Clothing"],
            "total_sales": [950.0, 700.0],
        }
    )

    mock_main_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="MAIN QUERY")],
        results=pa.Table.from_pandas(main_df.copy()),
    )

    mock_offset_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="OFFSET QUERY")],
        results=pa.Table.from_pandas(offset_df.copy()),
    )

    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[mock_main_result, mock_offset_result]
    )

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        time_offsets=["1 week ago"],
    )

    # Call get_results
    result = get_results(query_object)

    expected_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books", "Clothing"],
            "total_sales": [1000.0, 500.0, 750.0],
            "total_sales__1 week ago": [950.0, None, 700.0],
        }
    )

    pd.testing.assert_frame_equal(result.df, expected_df)


def test_get_results_with_multiple_dimensions(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results with multiple dimension columns in join.
    """
    # Create mock dataframes with multiple dimensions
    main_df = pd.DataFrame(
        {
            "category": ["Electronics", "Electronics", "Books"],
            "region": ["US", "UK", "US"],
            "total_sales": [1000.0, 800.0, 500.0],
        }
    )

    offset_df = pd.DataFrame(
        {
            "category": ["Electronics", "Electronics", "Books"],
            "region": ["US", "UK", "US"],
            "total_sales": [950.0, 780.0, 480.0],
        }
    )

    mock_main_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="MAIN QUERY")],
        results=pa.Table.from_pandas(main_df.copy()),
    )

    mock_offset_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="OFFSET QUERY")],
        results=pa.Table.from_pandas(offset_df.copy()),
    )

    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[mock_main_result, mock_offset_result]
    )

    # Create query object with multiple dimensions
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category", "region"],
        granularity="order_date",
        time_offsets=["1 week ago"],
    )

    # Call get_results
    result = get_results(query_object)

    # Verify DataFrame structure - join should be on both category and region
    expected_df = pd.DataFrame(
        {
            "category": ["Electronics", "Electronics", "Books"],
            "region": ["US", "UK", "US"],
            "total_sales": [1000.0, 800.0, 500.0],
            "total_sales__1 week ago": [950.0, 780.0, 480.0],
        }
    )

    pd.testing.assert_frame_equal(result.df, expected_df)


def test_get_results_handles_none_results(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Some semantic-layer driver implementations return ``SemanticResult(results=None)``
    when a query produces zero rows (for example, ``snowflake.connector``'s
    ``fetch_arrow_all``). ``get_results`` must coerce that to an empty Arrow table
    rather than crashing on ``None.to_pandas()``.
    """
    mock_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="SELECT 1")],
        results=None,
    )
    mock_datasource.implementation.get_table = mocker.Mock(return_value=mock_result)

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
    )

    result = get_results(query_object)

    assert result.df is not None
    assert result.df.empty
    assert set(result.df.columns) == {"category", "total_sales"}


def test_get_results_no_datasource() -> None:
    """
    Test that get_results raises error when datasource is missing.
    """
    query_object = ValidatedQueryObject(
        datasource=None,
        metrics=["total_sales"],
        columns=["category"],
    )

    with pytest.raises(ValueError, match="QueryObject must have a datasource defined"):
        get_results(query_object)


def test_get_results_with_duplicate_columns(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results handles duplicate columns from merge gracefully.
    """
    # Create main dataframe
    main_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books"],
            "total_sales": [1000.0, 500.0],
        }
    )

    # Create offset dataframe with an extra column that will cause duplicate
    offset_df = pd.DataFrame(
        {
            "category": ["Electronics", "Books"],
            "total_sales": [950.0, 480.0],
            "category__duplicate": ["X", "Y"],  # Simulate a duplicate column
        }
    )

    mock_main_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="MAIN")],
        results=pa.Table.from_pandas(main_df.copy()),
    )

    mock_offset_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="OFFSET")],
        results=pa.Table.from_pandas(offset_df.copy()),
    )

    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[mock_main_result, mock_offset_result]
    )

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        time_offsets=["1 week ago"],
    )

    result = get_results(query_object)

    # Verify duplicate columns are dropped
    assert "category__duplicate" not in result.df.columns


def test_get_results_empty_requests(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results with empty requests list.
    """
    main_df = pd.DataFrame(
        {
            "category": ["Electronics"],
            "total_sales": [1000.0],
        }
    )

    mock_result = SemanticResult(
        requests=[],  # Empty requests
        results=pa.Table.from_pandas(main_df),
    )

    mock_datasource.implementation.get_table = mocker.Mock(return_value=mock_result)

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
    )

    result = get_results(query_object)

    # Query string should be empty when no requests
    assert result.query == ""


def test_normalize_column_adhoc_not_in_dimensions() -> None:
    """
    Test _normalize_column raises error for AdhocColumn with sqlExpression not in dims.
    """
    dimension_names = {"category", "region"}
    adhoc_column: AdhocColumn = {
        "isColumnReference": True,
        "sqlExpression": "unknown_dimension",
    }

    with pytest.raises(
        ValueError,
        match=(
            "Adhoc dimensions are not supported in Semantic Views. Choose a "
            "dimension defined in the semantic view, or use a dataset for custom "
            "SQL columns."
        ),
    ):
        _normalize_column(adhoc_column, dimension_names)


def test_normalize_column_adhoc_missing_sql_expression() -> None:
    """
    Test _normalize_column raises error for AdhocColumn without sqlExpression.
    """
    dimension_names = {"category", "region"}
    adhoc_column: AdhocColumn = {
        "isColumnReference": True,
    }

    with pytest.raises(ValueError, match="Adhoc dimensions are not supported"):
        _normalize_column(adhoc_column, dimension_names)


def test_normalize_column_adhoc_valid(mock_datasource: MagicMock) -> None:
    """
    Test _normalize_column with valid AdhocColumn reference.
    """
    dimension_names = {"category", "region"}
    adhoc_column: AdhocColumn = {
        "isColumnReference": True,
        "sqlExpression": "category",
    }

    result = _normalize_column(adhoc_column, dimension_names)
    assert result == "category"


def test_get_filters_from_query_object_with_filter_clauses(
    mock_datasource: MagicMock,
) -> None:
    """
    Test filter extraction with filter clauses including TEMPORAL_RANGE skip.
    """
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        filters=[
            {
                "op": FilterOperator.TEMPORAL_RANGE.value,
                "col": "order_date",
                "val": "Last 7 days",
            },
            {
                "op": FilterOperator.EQUALS.value,
                "col": "category",
                "val": "Electronics",
            },
        ],
    )

    all_dimensions: dict[str, Dimension] = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    result: set[FilterExpression] = _get_filters_from_query_object(
        query_object, None, all_dimensions
    )

    assert result == {
        Filter(
            PredicateType.WHERE,
            DimensionSelection(all_dimensions["order_date"]),
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2025, 10, 15),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(all_dimensions["order_date"]),
            Operator.LESS_THAN,
            datetime(2025, 10, 22),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(all_dimensions["category"]),
            Operator.EQUALS,
            "Electronics",
        ),
    }


def test_get_time_filter_unknown_granularity(mock_datasource: MagicMock) -> None:
    """
    Test _get_time_filter returns empty set when granularity is not in dimensions.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="unknown_time_column",  # Not in dimensions
    )

    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    result = _get_time_filter(query_object, None, all_dimensions)

    assert result == set()


def test_get_time_filter_missing_bounds(mock_datasource: MagicMock) -> None:
    """
    Test _get_time_filter returns empty set when time bounds are missing.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=None,  # Missing
        to_dttm=None,  # Missing
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
    )

    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    result = _get_time_filter(query_object, None, all_dimensions)

    assert result == set()


def test_get_time_bounds_with_offset_fallback_to_time_range(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test _get_time_bounds falls back to time_range parsing when bounds missing.
    """
    mocker.patch(
        "superset.semantic_layers.mapper.get_since_until_from_query_object",
        return_value=(datetime(2025, 10, 1), datetime(2025, 10, 15)),
    )

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=None,  # Missing
        to_dttm=None,  # Missing
        metrics=["total_sales"],
        columns=["category"],
        time_range="Last 14 days",
    )

    from_dttm, to_dttm = _get_time_bounds(query_object, "1 week ago")

    # Should have calculated offset bounds
    assert from_dttm is not None
    assert to_dttm is not None


def test_get_time_bounds_with_offset_no_bounds(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test _get_time_bounds returns None when no bounds available.
    """
    mocker.patch(
        "superset.semantic_layers.mapper.get_since_until_from_query_object",
        return_value=(None, None),
    )

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=None,
        to_dttm=None,
        metrics=["total_sales"],
        columns=["category"],
    )

    from_dttm, to_dttm = _get_time_bounds(query_object, "1 week ago")

    assert from_dttm is None
    assert to_dttm is None


def test_convert_query_object_filter_temporal_range_with_value() -> None:
    """
    Test conversion of TEMPORAL_RANGE filter with an explicit "start : end" value.
    """
    all_dimensions = {
        "order_date": Dimension(
            "order_date", "order_date", pa.timestamp("us"), "order_date", "Order date"
        )
    }
    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": "2025-01-01 : 2025-12-31",
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=datetime(2025, 1, 1),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.LESS_THAN,
            value=datetime(2025, 12, 31),
        ),
    }


@pytest.mark.parametrize(
    "time_range",
    [
        "Last week",
        "Last 7 days",
        "Last month",
        "Next 30 days",
        "previous calendar week",
        "previous calendar month",
        "previous calendar year",
        "Current day",
        "Current week",
    ],
)
def test_convert_query_object_filter_temporal_range_named_ranges(
    time_range: str,
) -> None:
    """
    Named time ranges must be parsed via the standard time-range parser rather than
    split on " : ". Previously these raised ``ValueError`` from
    ``"Last week".split(" : ")``.
    """
    all_dimensions = {
        "order_date": Dimension(
            "order_date", "order_date", pa.timestamp("us"), "order_date", "Order date"
        )
    }
    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": time_range,
    }

    with freezegun.freeze_time("2025-10-15"):
        result = _convert_query_object_filter(filter_, all_dimensions)

    assert result is not None
    assert {f.operator for f in result if isinstance(f, Filter)} == {
        Operator.GREATER_THAN_OR_EQUAL,
        Operator.LESS_THAN,
    }
    for f in result:
        assert isinstance(f, Filter)
        assert isinstance(f.value, datetime)


def test_convert_query_object_filter_temporal_range_no_filter() -> None:
    """
    A "No filter" value should produce no filters at all.
    """
    all_dimensions = {
        "order_date": Dimension(
            "order_date", "order_date", pa.timestamp("us"), "order_date", "Order date"
        )
    }
    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": "No filter",
    }

    assert _convert_query_object_filter(filter_, all_dimensions) is None


def test_convert_query_object_filter_temporal_range_coerces_date_bounds() -> None:
    """
    TEMPORAL_RANGE bounds should be coerced against the dimension's dtype so
    date/timestamp columns are not compared against raw strings.
    """
    all_dimensions = {
        "order_date": Dimension(
            "order_date", "order_date", pa.date32(), "order_date", "Order date"
        )
    }
    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": "2025-01-01 : 2025-12-31",
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=date(2025, 1, 1),
        ),
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.LESS_THAN,
            value=date(2025, 12, 31),
        ),
    }


def test_convert_query_object_filter_temporal_range_open_ended() -> None:
    """
    Open-ended TEMPORAL_RANGE bounds should emit only the bounded predicate.
    """
    all_dimensions = {
        "order_date": Dimension(
            "order_date", "order_date", pa.date32(), "order_date", "Order date"
        )
    }

    only_start: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": "2025-01-01 : ",
    }
    assert _convert_query_object_filter(only_start, all_dimensions) == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=date(2025, 1, 1),
        ),
    }

    only_end: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": " : 2025-12-31",
    }
    assert _convert_query_object_filter(only_end, all_dimensions) == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(all_dimensions["order_date"]),
            operator=Operator.LESS_THAN,
            value=date(2025, 12, 31),
        ),
    }

    empty: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": " : ",
    }
    assert _convert_query_object_filter(empty, all_dimensions) is None


def test_get_order_adhoc_with_none_sql_expression(mock_datasource: MagicMock) -> None:
    """
    Test order extraction skips adhoc expression with None sqlExpression.
    """
    all_metrics = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[
            ({"label": "custom", "sqlExpression": None}, True),  # None sqlExpression
        ],
    )

    result = _get_order_from_query_object(query_object, all_metrics, all_dimensions)

    # Should be empty - the adhoc with None sqlExpression is skipped
    assert result == []


def test_get_order_unknown_element(mock_datasource: MagicMock) -> None:
    """
    Test order extraction skips unknown elements.
    """
    all_metrics = {
        metric.name: metric for metric in mock_datasource.implementation.get_metrics()
    }
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[
            ("unknown_column", True),  # Not in dimensions or metrics
        ],
    )

    result = _get_order_from_query_object(query_object, all_metrics, all_dimensions)

    # Should be empty - unknown element is skipped
    assert result == []


def test_get_group_limit_filters_with_granularity_no_time_dimension(
    mock_datasource: MagicMock,
) -> None:
    """
    Test group limit filters when granularity doesn't match any dimension.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        inner_from_dttm=datetime(2025, 9, 22),
        inner_to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="unknown_time_col",  # Not in dimensions
    )

    result = _get_group_limit_filters(query_object, all_dimensions)

    # Should return None since no filters could be created
    assert result is None


def test_get_group_limit_filters_with_fetch_values_predicate(
    mock_datasource: MagicMock,
) -> None:
    """
    Test group limit filters include fetch values predicate.
    """
    mock_datasource.fetch_values_predicate = "tenant_id = 123"

    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        inner_from_dttm=datetime(2025, 9, 22),
        inner_to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        apply_fetch_values_predicate=True,
    )

    result = _get_group_limit_filters(query_object, all_dimensions)

    assert result is not None
    assert (
        Filter(
            type=PredicateType.WHERE,
            column=None,
            operator=Operator.ADHOC,
            value="tenant_id = 123",
        )
        in result
    )


def test_get_group_limit_filters_with_filter_clauses(
    mock_datasource: MagicMock,
) -> None:
    """
    Test group limit filters include converted filter clauses.
    """
    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        inner_from_dttm=datetime(2025, 9, 22),
        inner_to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        filter=[
            {
                "op": FilterOperator.TEMPORAL_RANGE.value,
                "col": "order_date",
                "val": "Last 7 days",
            },
            {
                "op": FilterOperator.EQUALS.value,
                "col": "category",
                "val": "Electronics",
            },
        ],
    )

    result = _get_group_limit_filters(query_object, all_dimensions)

    # Should return filters including time filters from inner bounds
    # TEMPORAL_RANGE should be skipped
    assert result is not None
    assert isinstance(result, set)
    assert len(result) >= 2  # At least inner time filters


def test_validate_query_object_no_datasource() -> None:
    """
    Test validate_query_object returns False when no datasource.
    """
    query_object = ValidatedQueryObject(
        datasource=None,
        metrics=["total_sales"],
        columns=["category"],
    )

    result = validate_query_object(query_object)

    assert result is False


def test_validate_metrics_adhoc_error(
    mocker: MockerFixture,
) -> None:
    """
    Test validation error for adhoc metrics.
    """
    mock_datasource = mocker.Mock()
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    sales_metric = Metric(
        "total_sales", "total_sales", pa.float64(), "SUM(amount)", "Sales"
    )

    mock_datasource.implementation = MockSemanticView(
        dimensions={category_dim},
        metrics={sales_metric},
        features=frozenset(),
    )

    # Manually create a query object with an adhoc metric
    query_object = mocker.Mock()
    query_object.datasource = mock_datasource
    query_object.metrics = [{"label": "adhoc", "sqlExpression": "SUM(x)"}]

    with pytest.raises(
        ValueError,
        match=(
            "Adhoc metrics are not supported in Semantic Views. Choose a metric "
            "defined in the semantic view, or use a dataset for custom SQL metrics."
        ),
    ):
        _validate_metrics(
            query_object,
            _ViewMetadata(
                tuple(mock_datasource.implementation.get_metrics()),
                tuple(mock_datasource.implementation.get_dimensions()),
            ),
        )


def test_validate_filters_adhoc_column_error(
    mocker: MockerFixture,
) -> None:
    """
    Test validation error for adhoc column in filter.
    """

    query_object = mocker.Mock()
    query_object.filter = [
        {
            "op": FilterOperator.EQUALS.value,
            "col": {"sqlExpression": "custom_col"},  # Adhoc column
            "val": "test",
        },
    ]

    with pytest.raises(ValueError, match="Adhoc columns are not supported"):
        _validate_filters(query_object, _ViewMetadata(metrics=(), dimensions=()))


def test_validate_filters_missing_operator_error(
    mocker: MockerFixture,
) -> None:
    """
    Test validation error for filter without operator.
    """

    query_object = mocker.Mock()
    query_object.filter = [
        {
            "op": None,  # Missing operator
            "col": "category",
            "val": "test",
        },
    ]

    with pytest.raises(ValueError, match="All filters must have an operator defined"):
        _validate_filters(query_object, _ViewMetadata(metrics=(), dimensions=()))


def test_validate_query_object_granularity_not_in_dimensions_error(
    mock_datasource: MagicMock,
) -> None:
    """
    Test validation error when time column not in dimensions.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        granularity="unknown_time_col",  # Not in dimensions
    )

    with pytest.raises(
        QueryObjectValidationError,
        match="Dimensions not in this semantic view: 'unknown_time_col'",
    ):
        validate_query_object(query_object)


def test_validate_query_object_adhoc_series_column_error(
    mock_datasource: MagicMock,
) -> None:
    """
    Test validation error for adhoc dimension in series columns.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        series_columns=[{"sqlExpression": "custom"}],  # Adhoc
        series_limit=10,
    )

    with pytest.raises(
        QueryObjectValidationError,
        match=(
            "Adhoc dimensions are not supported in series columns. Choose a "
            "dimension defined in the semantic view."
        ),
    ):
        validate_query_object(query_object)


def test_validate_query_object_series_limit_metric_not_string_error(
    mock_datasource: MagicMock,
) -> None:
    """
    Test validation error when series_limit_metric is not a string.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        series_columns=["category"],
        series_limit=10,
        series_limit_metric={"sqlExpression": "SUM(x)"},  # Not a string
    )

    with pytest.raises(
        QueryObjectValidationError,
        match="series limit metric must be defined in the Semantic View",
    ):
        validate_query_object(query_object)


def test_validate_query_object_group_others_not_supported_error(
    mocker: MockerFixture,
) -> None:
    """
    Test validation error when group_others feature not supported.
    """
    mock_datasource = mocker.Mock()
    time_dim: Dimension = Dimension(
        "order_date", "order_date", pa.utf8(), "order_date", "Date"
    )
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    sales_metric = Metric(
        "total_sales", "total_sales", pa.float64(), "SUM(amount)", "Sales"
    )

    mock_datasource.implementation = MockSemanticView(
        dimensions={time_dim, category_dim},
        metrics={sales_metric},
        # Has GROUP_LIMIT but not GROUP_OTHERS
        features=frozenset({SemanticViewFeature.GROUP_LIMIT}),
    )

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        series_columns=["category"],
        series_limit=10,
        group_others_when_limit_reached=True,  # Not supported
    )

    with pytest.raises(QueryObjectValidationError) as excinfo:
        validate_query_object(query_object)

    # The refusal names the chart option the user turned on and how to fix it.
    assert str(excinfo.value) == (
        'Group remaining as "Others" is not supported on this semantic view. '
        "Turn it off to continue."
    )


def test_validate_query_object_adhoc_orderby_not_supported_error(
    mocker: MockerFixture,
) -> None:
    """
    Test validation error when adhoc expressions in orderby not supported.
    """
    mock_datasource = mocker.Mock()
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    sales_metric = Metric(
        "total_sales", "total_sales", pa.float64(), "SUM(amount)", "Sales"
    )

    mock_datasource.implementation = MockSemanticView(
        dimensions={category_dim},
        metrics={sales_metric},
        features=frozenset(),  # No ADHOC_EXPRESSIONS_IN_ORDERBY
    )

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[
            ({"label": "custom", "sqlExpression": "RAND()"}, True),
        ],
    )

    with pytest.raises(
        QueryObjectValidationError,
        match="Adhoc expressions in order by are not supported",
    ):
        validate_query_object(query_object)


@pytest.mark.parametrize("include_unknown_name", [False, True])
def test_validate_query_object_supported_adhoc_orderby(
    mock_datasource: MagicMock,
    include_unknown_name: bool,
) -> None:
    """Accept supported expressions while still rejecting unknown named elements."""
    mock_datasource.implementation.features |= frozenset(
        {SemanticViewFeature.ADHOC_EXPRESSIONS_IN_ORDERBY}
    )
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[
            ({"label": "custom_order", "sqlExpression": "RAND()"}, True),
            ("undefined_column" if include_unknown_name else "category", False),
        ],
    )

    if include_unknown_name:
        with pytest.raises(
            QueryObjectValidationError, match="Sort members not in this semantic view"
        ):
            validate_query_object(query_object)
    else:
        validate_query_object(query_object)


def test_validate_query_object_orderby_undefined_element_error(
    mock_datasource: MagicMock,
) -> None:
    """
    Test validation error when orderby element not defined.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[
            ("undefined_column", True),  # Not in dimensions or metrics
        ],
    )

    with pytest.raises(
        QueryObjectValidationError, match="Sort members not in this semantic view"
    ):
        validate_query_object(query_object)


def _off_chart_sort_message(metric: str) -> str:
    return (
        f"Cannot sort by metric {metric} because it is not among the chart's "
        "metrics. Add it to the chart's metrics or change the sort."
    )


@pytest.mark.parametrize("metrics", [["total_sales"], [], None])
def test_validate_query_object_refuses_sort_by_metric_off_chart(
    mock_datasource: MagicMock,
    metrics: list[QueryMetric] | None,
) -> None:
    """A saved metric can order the rows only when the query selects it."""
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=metrics,
        columns=["category"],
        orderby=[("order_count", False)],
    )

    with pytest.raises(QueryObjectValidationError) as excinfo:
        validate_query_object(query_object)
    assert str(excinfo.value) == _off_chart_sort_message("order_count")


def test_validate_query_object_off_chart_sort_names_metric_by_label(
    mocker: MockerFixture,
) -> None:
    """The refusal names the metric as the chart shows it."""
    datasource = mocker.Mock()
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    sales_metric = Metric(
        "total_sales", "total_sales", pa.float64(), "SUM(amount)", "Sales"
    )
    count_metric = Metric(
        id="orders.order_count",
        name="order_count",
        type=pa.int64(),
        definition="COUNT(*)",
        verbose_name="Order count",
    )
    datasource.implementation = MockSemanticView(
        dimensions={category_dim},
        metrics={sales_metric, count_metric},
        features=frozenset(),
    )
    query_object = ValidatedQueryObject(
        datasource=datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[("order_count", False)],
    )

    with pytest.raises(QueryObjectValidationError) as excinfo:
        validate_query_object(query_object)
    assert str(excinfo.value) == _off_chart_sort_message("Order count")


def test_get_results_refuses_sort_by_metric_off_chart_before_dispatch(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """The host refuses for every provider; the provider is never asked."""
    mock_datasource.implementation.get_table = mocker.Mock()
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=[("total_sales", False), ("order_count", True)],
    )

    with pytest.raises(
        QueryObjectValidationError, match="Cannot sort by metric order_count"
    ):
        get_results(query_object)
    mock_datasource.implementation.get_table.assert_not_called()


@pytest.mark.parametrize(
    "orderby",
    [
        [("total_sales", False)],
        [("category", True), ("total_sales", False)],
    ],
)
def test_validate_query_object_accepts_sort_by_selected_member(
    mock_datasource: MagicMock,
    orderby: list[OrderBy],
) -> None:
    """Selected metrics and grouped dimensions remain valid order keys."""
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        orderby=orderby,
    )

    assert validate_query_object(query_object)


def test_paged_window_totals_sorted_by_another_metric_pass_the_guard(
    app_context: None,
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A paged table's "row limit" window sums only its percent metrics but
    keeps the page's order; the window read selects that order metric, so the
    host does not refuse it as an off-chart sort."""
    from superset.common.query_context_processor import QueryContextProcessor

    rows = pa.table(
        {"category": ["a", "b"], "total_sales": [3.0, 4.0], "order_count": [2, 1]}
    )
    mock_datasource.implementation.get_table = mocker.Mock(
        return_value=SemanticResult(requests=[], results=rows)
    )
    mock_datasource.get_query_result.side_effect = get_results
    mock_datasource.verbose_map = {}
    context = mocker.MagicMock()
    context.datasource = mock_datasource
    context.client_id = None
    window = QueryObject(
        datasource=mock_datasource,
        columns=["category"],
        metrics=["total_sales"],
        orderby=[("order_count", False)],
        row_limit=10,
        is_window_totals=True,
    )

    result = QueryContextProcessor(cast(QueryContext, context)).get_query_result(window)

    sent = mock_datasource.implementation.get_table.call_args.args[0]
    assert [metric.name for metric in sent.metrics] == ["total_sales", "order_count"]
    assert result.df.to_dict("records") == [{"total_sales": 7.0}]


def _shared_name_datasource(mocker: MockerFixture) -> Any:
    """A view whose ``status`` names both a dimension and a metric."""
    datasource = mocker.Mock()
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    shared_dim = Dimension("status", "status", pa.utf8(), "status", "Status")
    sales_metric = Metric(
        "total_sales", "total_sales", pa.float64(), "SUM(amount)", "Sales"
    )
    shared_metric = Metric("status", "status", pa.int64(), "MAX(status)", "Status")
    datasource.implementation = MockSemanticView(
        dimensions={category_dim, shared_dim},
        metrics={sales_metric, shared_metric},
        features=frozenset(),
    )
    return datasource


def test_validate_query_object_refuses_sort_by_name_shared_with_dimension(
    mocker: MockerFixture,
) -> None:
    """A name that is both a dimension and a metric orders by the metric, so an
    unselected one is refused like any other off-chart metric."""
    query_object = ValidatedQueryObject(
        datasource=_shared_name_datasource(mocker),
        metrics=["total_sales"],
        columns=["category"],
        orderby=[("status", True)],
    )

    with pytest.raises(QueryObjectValidationError) as excinfo:
        validate_query_object(query_object)
    assert str(excinfo.value) == _off_chart_sort_message("status")


def test_sort_by_selected_name_shared_with_dimension_orders_by_the_metric(
    mocker: MockerFixture,
) -> None:
    """The guard and the mapper agree: a shared name sorts by the metric."""
    query_object = ValidatedQueryObject(
        datasource=_shared_name_datasource(mocker),
        metrics=["total_sales", "status"],
        columns=["category"],
        orderby=[("status", True)],
    )

    assert validate_query_object(query_object)
    (query,) = map_query_object(query_object)
    assert query.order is not None
    assert [type(element) for element, _ in query.order] == [Metric]
    sort_element, _ = query.order[0]
    assert isinstance(sort_element, Metric)
    assert sort_element.name == "status"


def test_validate_query_object_series_limit_metric_may_be_off_chart(
    mock_datasource: MagicMock,
) -> None:
    """Box Plot's series limit ranks groups by any metric; it is not a sort.

    The ranking metric travels as ``series_limit_metric`` and becomes the
    group limit's metric, never an order key, so the Sort by guard does not
    apply to it.
    """
    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["order_date", "category"],
        series_columns=["category"],
        series_limit=5,
        series_limit_metric="order_count",
        orderby=[],
    )

    assert validate_query_object(query_object)
    [query] = map_query_object(query_object)
    assert query.group_limit is not None
    assert query.group_limit.metric is not None
    assert query.group_limit.metric.name == "order_count"
    assert [metric.name for metric in query.metrics] == ["total_sales"]
    assert not query.order


def test_get_results_with_is_rowcount(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """
    Test get_results uses get_row_count when is_rowcount is True.
    """
    main_df = pd.DataFrame({"count": [100]})

    mock_result = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="SELECT COUNT(*)")],
        results=pa.Table.from_pandas(main_df),
    )

    mock_datasource.implementation.get_row_count = mocker.Mock(return_value=mock_result)
    mock_datasource.implementation.get_table = mocker.Mock()

    query_object = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        is_rowcount=True,
    )

    result = get_results(query_object)

    # Should have called get_row_count, not get_table
    mock_datasource.implementation.get_row_count.assert_called_once()
    mock_datasource.implementation.get_table.assert_not_called()
    pd.testing.assert_frame_equal(result.df, main_df)


@pytest.mark.parametrize(
    "is_rowcount, expected_order",
    [(False, [("orders.order_date", OrderDirection.ASC)]), (True, None)],
    ids=["table", "row-count"],
)
def test_default_order_applies_to_table_dispatches_only(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
    is_rowcount: bool,
    expected_order: list[tuple[str, OrderDirection]] | None,
) -> None:
    """Order cannot change a row count, so a count query is sent unordered."""
    order_date: Dimension = Dimension(
        id="orders.order_date",
        name="order_date",
        type=pa.date32(),
        definition="order_date",
    )
    view: MockSemanticView = mock_datasource.implementation
    view._dimensions = {order_date}
    result: SemanticResult = SemanticResult(
        requests=[], results=pa.table({"total_sales": [1.0]})
    )
    provider: Mock = mocker.Mock(return_value=result)
    setattr(view, "get_row_count" if is_rowcount else "get_table", provider)
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["order_date"],
        is_rowcount=is_rowcount,
    )

    get_results(query_object)

    received: SemanticQuery = provider.call_args.args[0]
    assert (
        [
            (
                element.dimension.id
                if isinstance(element, DimensionSelection)
                else element.id,
                direction,
            )
            for element, direction in received.order
        ]
        if received.order
        else None
    ) == expected_order


def test_get_filters_from_query_object_with_filter_loop(
    mocker: MockerFixture,
) -> None:
    """
    Test _get_filters_from_query_object processes filter array correctly.
    """
    time_dim: Dimension = Dimension(
        "order_date", "order_date", pa.utf8(), "order_date", "Date"
    )
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    all_dimensions = {"order_date": time_dim, "category": category_dim}

    query_object = mocker.Mock()
    query_object.granularity = "order_date"
    query_object.from_dttm = datetime(2025, 10, 15)
    query_object.to_dttm = datetime(2025, 10, 22)
    query_object.extras = {}
    query_object.apply_fetch_values_predicate = False
    query_object.datasource = mocker.Mock()
    query_object.datasource.fetch_values_predicate = None
    query_object.filter = [
        # TEMPORAL_RANGE filter - should be skipped when granularity is set
        {
            "op": FilterOperator.TEMPORAL_RANGE.value,
            "col": "order_date",
            "val": "Last 7 days",
        },
        # EQUALS filter - should be converted
        {
            "op": FilterOperator.EQUALS.value,
            "col": "category",
            "val": "Electronics",
        },
    ]

    result = _get_filters_from_query_object(query_object, None, all_dimensions)

    # Should have filters: time range filters + category equals filter
    assert isinstance(result, set)
    # Check that we have a category filter
    category_filters = [
        f
        for f in result
        if isinstance(f, Filter)
        and f.column
        and f.column.name == "category"
        and f.operator == Operator.EQUALS
    ]
    assert len(category_filters) == 1


def test_convert_query_object_filter_temporal_range_non_string_value() -> None:
    """
    Test TEMPORAL_RANGE filter returns None when value is not a string.
    """
    all_dimensions = {
        "order_date": Dimension(
            "order_date", "order_date", pa.utf8(), "order_date", "Order date"
        )
    }
    filter_: ValidatedQueryObjectFilterClause = {
        "op": FilterOperator.TEMPORAL_RANGE.value,
        "col": "order_date",
        "val": ["2025-01-01", "2025-12-31"],  # List instead of string
    }

    result = _convert_query_object_filter(filter_, all_dimensions)

    # Should return None because value is not a string
    assert result is None


def test_get_group_limit_filters_with_filter_loop(
    mocker: MockerFixture,
) -> None:
    """
    Test _get_group_limit_filters processes filter array correctly.
    """
    time_dim: Dimension = Dimension(
        "order_date", "order_date", pa.utf8(), "order_date", "Date"
    )
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    all_dimensions = {"order_date": time_dim, "category": category_dim}

    query_object = mocker.Mock()
    query_object.granularity = "order_date"
    query_object.inner_from_dttm = datetime(2025, 9, 22)
    query_object.inner_to_dttm = datetime(2025, 10, 22)
    query_object.extras = {}
    query_object.apply_fetch_values_predicate = False
    query_object.datasource = mocker.Mock()
    query_object.datasource.fetch_values_predicate = None
    query_object.filter = [
        # TEMPORAL_RANGE filter - should be skipped when granularity is set
        {
            "op": FilterOperator.TEMPORAL_RANGE.value,
            "col": "order_date",
            "val": "Last 7 days",
        },
        # EQUALS filter - should be converted
        {
            "op": FilterOperator.EQUALS.value,
            "col": "category",
            "val": "Electronics",
        },
    ]

    result = _get_group_limit_filters(query_object, all_dimensions)

    assert result is not None
    assert isinstance(result, set)
    # Check that we have a category filter
    category_filters = [
        f
        for f in result
        if isinstance(f, Filter)
        and f.column
        and f.column.name == "category"
        and f.operator == Operator.EQUALS
    ]
    assert len(category_filters) == 1


def test_validate_filters_empty(mocker: MockerFixture) -> None:
    """
    Test _validate_filters with empty filter list (the loop doesn't run).
    """

    query_object = mocker.Mock()
    query_object.filter = []  # Empty filter list

    # Should not raise any error
    _validate_filters(query_object, _ViewMetadata(metrics=(), dimensions=()))


def test_validate_granularity_valid(mocker: MockerFixture) -> None:
    """
    Test _validate_granularity with valid granularity and time grain.
    """

    mock_datasource = mocker.Mock()
    time_dim: Dimension = Dimension(
        "order_date",
        "order_date",
        pa.timestamp("us"),
        "order_date",
        "Date",
        frozenset({Grains.DAY}),
    )

    mock_datasource.implementation = MockSemanticView(
        dimensions={time_dim}, metrics=set(), features=frozenset()
    )

    query_object = mocker.Mock()
    query_object.datasource = mock_datasource
    query_object.granularity = "order_date"
    query_object.columns = []
    query_object.extras = {"time_grain_sqla": "P1D"}

    # Should not raise any error - valid granularity with supported time grain
    _validate_granularity(
        query_object,
        _ViewMetadata(
            tuple(mock_datasource.implementation.get_metrics()),
            tuple(mock_datasource.implementation.get_dimensions()),
        ),
    )


def test_validate_group_limit_valid(mocker: MockerFixture) -> None:
    """
    Test _validate_group_limit with valid group limit settings.
    """

    mock_datasource = mocker.Mock()
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    sales_metric = Metric(
        "total_sales", "total_sales", pa.float64(), "SUM(amount)", "Sales"
    )

    mock_datasource.implementation = MockSemanticView(
        dimensions={category_dim},
        metrics={sales_metric},
        features=frozenset(
            {SemanticViewFeature.GROUP_LIMIT, SemanticViewFeature.GROUP_OTHERS}
        ),
    )

    query_object = mocker.Mock()
    query_object.datasource = mock_datasource
    query_object.series_limit = 10
    query_object.series_columns = ["category"]
    query_object.series_limit_metric = "total_sales"
    query_object.group_others_when_limit_reached = True

    # Should not raise any error - all settings are valid
    _validate_group_limit(
        query_object,
        _ViewMetadata(
            tuple(mock_datasource.implementation.get_metrics()),
            tuple(mock_datasource.implementation.get_dimensions()),
        ),
    )


def test_get_filters_from_query_object_filter_returns_none(
    mocker: MockerFixture,
) -> None:
    """
    Test _get_filters_from_query_object when _convert_query_object_filter returns None.
    This covers the branch where the filter conversion fails and loop continues.
    """
    time_dim: Dimension = Dimension(
        "order_date", "order_date", pa.utf8(), "order_date", "Date"
    )
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    all_dimensions = {"order_date": time_dim, "category": category_dim}

    # Create mock query object with a filter that will return None
    query_object = mocker.Mock()
    query_object.granularity = "order_date"
    query_object.from_dttm = datetime(2025, 10, 15)
    query_object.to_dttm = datetime(2025, 10, 22)
    query_object.extras = {}
    query_object.apply_fetch_values_predicate = False
    query_object.datasource = mocker.Mock()
    query_object.datasource.fetch_values_predicate = None
    query_object.filter = [
        # A known dimension with no time constraint legitimately returns None.
        {
            "op": FilterOperator.TEMPORAL_RANGE.value,
            "col": "category",
            "val": "No filter",
        },
        # Valid filter - will be converted
        {
            "op": FilterOperator.EQUALS.value,
            "col": "category",
            "val": "Electronics",
        },
    ]

    result = _get_filters_from_query_object(query_object, None, all_dimensions)

    # Only the time bounds and nontrivial category predicate remain.
    assert isinstance(result, set)
    # Check that we have a category filter
    category_filters = [
        f
        for f in result
        if isinstance(f, Filter)
        and f.column
        and f.column.name == "category"
        and f.operator == Operator.EQUALS
    ]
    assert len(category_filters) == 1


def test_get_group_limit_filters_filter_returns_none(
    mocker: MockerFixture,
) -> None:
    """
    Test _get_group_limit_filters when _convert_query_object_filter returns None.
    This covers the branch where the filter conversion fails and loop continues.
    """
    time_dim: Dimension = Dimension(
        "order_date", "order_date", pa.utf8(), "order_date", "Date"
    )
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    all_dimensions = {"order_date": time_dim, "category": category_dim}

    query_object = mocker.Mock()
    query_object.granularity = "order_date"
    query_object.inner_from_dttm = datetime(2025, 9, 22)
    query_object.inner_to_dttm = datetime(2025, 10, 22)
    query_object.extras = {}
    query_object.apply_fetch_values_predicate = False
    query_object.datasource = mocker.Mock()
    query_object.datasource.fetch_values_predicate = None
    query_object.filter = [
        # An unknown column reaches conversion and returns None, even with time bounds.
        {
            "op": FilterOperator.EQUALS.value,
            "col": "unknown_column",
            "val": "test",
        },
        # Valid filter - will be converted
        {
            "op": FilterOperator.EQUALS.value,
            "col": "category",
            "val": "Electronics",
        },
    ]

    result = _get_group_limit_filters(query_object, all_dimensions)

    assert result is not None
    assert isinstance(result, set)
    # Check that we have a category filter
    category_filters = [
        f
        for f in result
        if isinstance(f, Filter)
        and f.column
        and f.column.name == "category"
        and f.operator == Operator.EQUALS
    ]
    assert len(category_filters) == 1


def test_validate_filters_with_valid_filters(mocker: MockerFixture) -> None:
    """
    Test _validate_filters with valid filters that pass validation.
    This covers the branch where the loop completes without raising.
    """

    query_object: MagicMock = mocker.MagicMock()
    query_object.datasource.implementation.get_dimensions.return_value = {
        Dimension("category", "category", pa.string()),
        Dimension("region", "region", pa.string()),
    }
    query_object.datasource.implementation.get_metrics.return_value = set()
    query_object.filter = [
        {
            "op": FilterOperator.EQUALS.value,
            "col": "category",  # String column, not dict
            "val": "test",
        },
        {
            "op": FilterOperator.IN.value,  # Has operator
            "col": "region",
            "val": ["US", "UK"],
        },
    ]

    # Should not raise any error - filters are valid
    _validate_filters(
        query_object,
        _ViewMetadata.from_view(
            query_object.datasource.implementation,
            DiscoveryTarget.of(query_object.datasource),
        ),
    )


def test_get_group_limit_filters_granularity_missing_inner_from(
    mocker: MockerFixture,
) -> None:
    """
    Test _get_group_limit_filters with granularity but missing inner_from_dttm.
    Covers branch 704->729 where time_dimension exists but inner_from_dttm is None.
    """
    time_dim: Dimension = Dimension(
        "order_date", "order_date", pa.utf8(), "order_date", "Date"
    )
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    all_dimensions = {"order_date": time_dim, "category": category_dim}

    # Create mock query object with granularity but missing inner_from_dttm
    query_object = mocker.Mock()
    query_object.granularity = "order_date"  # Granularity is set
    query_object.inner_from_dttm = None  # Missing inner_from
    query_object.inner_to_dttm = datetime(2025, 10, 22)  # But inner_to exists
    query_object.extras = {}
    query_object.apply_fetch_values_predicate = False
    query_object.datasource = mocker.Mock()
    query_object.datasource.fetch_values_predicate = None
    query_object.filter = []

    result = _get_group_limit_filters(query_object, all_dimensions)

    # Should return None since no filters were added (time filters require both bounds)
    assert result is None


def test_get_group_limit_filters_granularity_missing_inner_to(
    mocker: MockerFixture,
) -> None:
    """
    Test _get_group_limit_filters with granularity but missing inner_to_dttm.
    Covers branch 704->729 where time_dimension exists but inner_to_dttm is None.
    """
    time_dim: Dimension = Dimension(
        "order_date", "order_date", pa.utf8(), "order_date", "Date"
    )
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    all_dimensions = {"order_date": time_dim, "category": category_dim}

    # Create mock query object with granularity but missing inner_to_dttm
    query_object = mocker.Mock()
    query_object.granularity = "order_date"  # Granularity is set
    query_object.inner_from_dttm = datetime(2025, 9, 22)  # inner_from exists
    query_object.inner_to_dttm = None  # But missing inner_to
    query_object.extras = {}
    query_object.apply_fetch_values_predicate = False
    query_object.datasource = mocker.Mock()
    query_object.datasource.fetch_values_predicate = None
    query_object.filter = []

    result = _get_group_limit_filters(query_object, all_dimensions)

    # Should return None since no filters were added (time filters require both bounds)
    assert result is None


def test_get_group_limit_filters_no_time_axis(
    mocker: MockerFixture,
) -> None:
    """
    Test _get_group_limit_filters when no time axis can be identified.

    Without a granularity, temporal column in ``columns``, or a TEMPORAL_RANGE
    filter, ``_get_time_axis_column`` returns ``None`` and the inner-bound
    filters are not emitted.
    """
    category_dim = Dimension("category", "category", pa.utf8(), "category", "Category")
    all_dimensions = {"category": category_dim}

    query_object = mocker.Mock()
    query_object.granularity = None
    query_object.columns = []
    query_object.inner_from_dttm = datetime(2025, 9, 22)
    query_object.inner_to_dttm = datetime(2025, 10, 22)
    query_object.extras = {}
    query_object.apply_fetch_values_predicate = False
    query_object.datasource = mocker.Mock()
    query_object.datasource.fetch_values_predicate = None
    query_object.filter = []

    result = _get_group_limit_filters(query_object, all_dimensions)

    assert result is None


# ---------------------------------------------------------------------------
# _coerce_scalar_filter_value: per-dtype branches
# ---------------------------------------------------------------------------


def _dim(dtype: pa.DataType, name: str = "d") -> Dimension:
    return Dimension(name, name, dtype, name, name.capitalize())


def test_coerce_none_returns_none() -> None:
    assert _coerce_scalar_filter_value(None, _dim(pa.int64())) is None


def test_coerce_unsupported_dtype_passes_through() -> None:
    # utf8 (and any dtype not branched in the function) returns the value as-is.
    assert _coerce_scalar_filter_value("abc", _dim(pa.utf8())) == "abc"


@pytest.mark.parametrize(
    "raw,expected",
    [
        (True, True),
        (False, False),
        (1, True),
        (0, False),
        (1.0, True),
        (0.0, False),
        ("true", True),
        ("T", True),
        (" 1 ", True),
        ("yes", True),
        ("Y", True),
        ("on", True),
        ("false", False),
        ("F", False),
        ("0", False),
        ("no", False),
        ("N", False),
        ("off", False),
    ],
)
def test_coerce_boolean(raw: Any, expected: bool) -> None:
    assert _coerce_scalar_filter_value(raw, _dim(pa.bool_())) is expected


@pytest.mark.parametrize("raw", ["maybe", 2, 0.5, -1])
def test_coerce_boolean_invalid_raises(raw: Any) -> None:
    with pytest.raises(ValueError, match="Invalid boolean value"):
        _coerce_scalar_filter_value(raw, _dim(pa.bool_()))


def test_coerce_integer_passthrough() -> None:
    assert _coerce_scalar_filter_value(42, _dim(pa.int64())) == 42


def test_coerce_integer_accepts_integer_valued_float() -> None:
    # JSON round-trips can turn an int into ``42.0``; accept losslessly.
    assert _coerce_scalar_filter_value(42.0, _dim(pa.int64())) == 42


def test_coerce_integer_rejects_bool() -> None:
    # bool is a subclass of int; we explicitly reject it.
    with pytest.raises(ValueError, match="Invalid integer value"):
        _coerce_scalar_filter_value(True, _dim(pa.int64()))


def test_coerce_integer_rejects_non_integer_float() -> None:
    with pytest.raises(ValueError, match="Invalid integer value"):
        _coerce_scalar_filter_value(1.5, _dim(pa.int64()))


def test_coerce_integer_rejects_other_types() -> None:
    raw: Any = [1]
    with pytest.raises(ValueError, match="Invalid integer value"):
        _coerce_scalar_filter_value(raw, _dim(pa.int64()))


@pytest.mark.parametrize(
    "dtype",
    [pa.float64(), pa.decimal128(10, 2)],
)
def test_coerce_floating_or_decimal(dtype: pa.DataType) -> None:
    assert _coerce_scalar_filter_value(1, _dim(dtype)) == 1.0
    assert _coerce_scalar_filter_value(1.5, _dim(dtype)) == 1.5
    assert _coerce_scalar_filter_value(" 2.5 ", _dim(dtype)) == 2.5


def test_coerce_floating_rejects_bool() -> None:
    with pytest.raises(ValueError, match="Invalid numeric value"):
        _coerce_scalar_filter_value(True, _dim(pa.float64()))


def test_coerce_floating_invalid_string_raises() -> None:
    with pytest.raises(ValueError, match="Invalid numeric value"):
        _coerce_scalar_filter_value("not-a-number", _dim(pa.float64()))


def test_coerce_floating_rejects_other_types() -> None:
    raw: Any = [1.0]
    with pytest.raises(ValueError, match="Invalid numeric value"):
        _coerce_scalar_filter_value(raw, _dim(pa.float64()))


def test_coerce_date_from_datetime() -> None:
    out = _coerce_scalar_filter_value(datetime(2025, 1, 2, 12, 0), _dim(pa.date32()))
    assert out == date(2025, 1, 2)


def test_coerce_date_passthrough() -> None:
    out = _coerce_scalar_filter_value(date(2025, 1, 2), _dim(pa.date32()))
    assert out == date(2025, 1, 2)


def test_coerce_date_from_iso_string() -> None:
    out = _coerce_scalar_filter_value(" 2025-01-02 ", _dim(pa.date32()))
    assert out == date(2025, 1, 2)


def test_coerce_date_invalid_string_raises() -> None:
    with pytest.raises(ValueError, match="Invalid date value"):
        _coerce_scalar_filter_value("not-a-date", _dim(pa.date32()))


def test_coerce_date_rejects_other_types() -> None:
    with pytest.raises(ValueError, match="Invalid date value"):
        _coerce_scalar_filter_value(20250102, _dim(pa.date32()))


def test_coerce_timestamp_from_datetime_passthrough() -> None:
    dt = datetime(2025, 1, 2, 3, 4, 5)
    # Naive dtype: returned as-is, still naive.
    assert _coerce_scalar_filter_value(dt, _dim(pa.timestamp("us"))) == dt


def test_coerce_timestamp_from_date() -> None:
    out = _coerce_scalar_filter_value(date(2025, 1, 2), _dim(pa.timestamp("us")))
    assert out == datetime(2025, 1, 2, 0, 0)


def test_coerce_timestamp_from_iso_string_with_z() -> None:
    out = _coerce_scalar_filter_value("2025-01-02T03:04:05Z", _dim(pa.timestamp("us")))
    assert out == datetime.fromisoformat("2025-01-02T03:04:05+00:00")


def test_coerce_timestamp_invalid_string_raises() -> None:
    with pytest.raises(ValueError, match="Invalid timestamp value"):
        _coerce_scalar_filter_value("not-a-ts", _dim(pa.timestamp("us")))


def test_coerce_timestamp_rejects_other_types() -> None:
    with pytest.raises(ValueError, match="Invalid timestamp value"):
        _coerce_scalar_filter_value(1234567890, _dim(pa.timestamp("us")))


def test_coerce_timestamp_tz_aware_dtype_attaches_tz_to_naive_datetime() -> None:
    dt = datetime(2025, 1, 2, 3, 4, 5)
    out = _coerce_scalar_filter_value(dt, _dim(pa.timestamp("us", tz="UTC")))
    assert out == datetime(2025, 1, 2, 3, 4, 5, tzinfo=ZoneInfo("UTC"))


def test_coerce_timestamp_tz_aware_dtype_converts_aware_datetime() -> None:
    dt = datetime(2025, 1, 2, 12, 0, tzinfo=timezone.utc)
    out = _coerce_scalar_filter_value(
        dt, _dim(pa.timestamp("us", tz="America/New_York"))
    )
    # 12:00 UTC == 07:00 in New York
    assert out == datetime(2025, 1, 2, 7, 0, tzinfo=ZoneInfo("America/New_York"))


def test_coerce_timestamp_tz_aware_dtype_attaches_tz_to_date() -> None:
    out = _coerce_scalar_filter_value(
        date(2025, 1, 2), _dim(pa.timestamp("us", tz="UTC"))
    )
    assert out == datetime(2025, 1, 2, 0, 0, tzinfo=ZoneInfo("UTC"))


def test_coerce_timestamp_tz_aware_dtype_parses_string_with_tz() -> None:
    out = _coerce_scalar_filter_value(
        "2025-01-02T03:04:05", _dim(pa.timestamp("us", tz="UTC"))
    )
    # Naive string gets UTC attached.
    assert out == datetime(2025, 1, 2, 3, 4, 5, tzinfo=ZoneInfo("UTC"))


def test_coerce_time_passthrough() -> None:
    out = _coerce_scalar_filter_value(time(3, 4, 5), _dim(pa.time64("us")))
    assert out == time(3, 4, 5)


def test_coerce_time_from_iso_string() -> None:
    out = _coerce_scalar_filter_value(" 03:04:05 ", _dim(pa.time64("us")))
    assert out == time(3, 4, 5)


def test_coerce_time_invalid_string_raises() -> None:
    with pytest.raises(ValueError, match="Invalid time value"):
        _coerce_scalar_filter_value("not-a-time", _dim(pa.time64("us")))


def test_coerce_time_rejects_other_types() -> None:
    with pytest.raises(ValueError, match="Invalid time value"):
        _coerce_scalar_filter_value(123, _dim(pa.time64("us")))


# ---------------------------------------------------------------------------
# _get_time_axis_column — resolves the temporal column the offset applies to
# ---------------------------------------------------------------------------


def test_get_time_axis_column_returns_granularity_when_set(
    mocker: MockerFixture,
) -> None:
    """Legacy path: ``granularity`` short-circuits the rest of the lookup."""
    qo = mocker.Mock()
    qo.granularity = "order_date"
    assert _get_time_axis_column(qo, {}) == "order_date"


def test_get_time_axis_column_finds_temporal_in_columns(
    mocker: MockerFixture,
) -> None:
    """Modern x_axis path: first temporal dim from ``columns`` wins."""
    all_dims = {
        "category": Dimension(
            id="products.category",
            name="category",
            type=pa.utf8(),
            definition="category",
        ),
        "order_date": Dimension(
            id="orders.order_date",
            name="order_date",
            type=pa.timestamp("us"),
            definition="order_date",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.columns = ["category", "order_date"]
    qo.filter = []
    assert _get_time_axis_column(qo, all_dims) == "order_date"


def test_get_time_axis_column_finds_temporal_in_temporal_range_filter(
    mocker: MockerFixture,
) -> None:
    """
    Aggregate-only charts that only reference the temporal column inside a
    ``TEMPORAL_RANGE`` adhoc filter (no granularity, empty ``columns``) are
    still resolvable so the offset-aware filter path can shift the bounds.
    """
    all_dims = {
        "order_date": Dimension(
            id="orders.order_date",
            name="order_date",
            type=pa.timestamp("us"),
            definition="order_date",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.columns = []
    qo.filter = [
        # A non-TEMPORAL_RANGE filter is skipped so the loop reaches the
        # TEMPORAL_RANGE entry that follows it.
        {"col": "status", "op": FilterOperator.EQUALS.value, "val": "completed"},
        {
            "col": "order_date",
            "op": FilterOperator.TEMPORAL_RANGE.value,
            "val": "2020-01-01 : 2020-12-31",
        },
    ]
    assert _get_time_axis_column(qo, all_dims) == "order_date"


def test_get_time_axis_column_ignores_temporal_range_on_non_temporal_col(
    mocker: MockerFixture,
) -> None:
    """Defensive: a TEMPORAL_RANGE filter on a non-temporal column is not
    used as the time axis (malformed payload)."""
    all_dims = {
        "category": Dimension(
            id="products.category",
            name="category",
            type=pa.utf8(),
            definition="category",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.columns = []
    qo.filter = [
        {
            "col": "category",
            "op": FilterOperator.TEMPORAL_RANGE.value,
            "val": "2020-01-01 : 2020-12-31",
        },
    ]
    assert _get_time_axis_column(qo, all_dims) is None


def test_get_time_axis_column_returns_none_when_no_temporal_signal(
    mocker: MockerFixture,
) -> None:
    """Without ``granularity``, a temporal column in ``columns``, or a
    ``TEMPORAL_RANGE`` filter we return ``None`` and the caller skips."""
    all_dims = {
        "category": Dimension(
            id="products.category",
            name="category",
            type=pa.utf8(),
            definition="category",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.columns = ["category"]
    qo.filter = []
    assert _get_time_axis_column(qo, all_dims) is None


def test_get_time_axis_column_skips_unparseable_adhoc_columns(
    mocker: MockerFixture,
) -> None:
    """An adhoc column that ``_normalize_column`` rejects is silently skipped."""
    all_dims = {
        "order_date": Dimension(
            id="orders.order_date",
            name="order_date",
            type=pa.timestamp("us"),
            definition="order_date",
        ),
    }
    qo = mocker.Mock()
    qo.granularity = None
    qo.filter = []
    # First column is an adhoc dict without ``isColumnReference`` — raises in
    # ``_normalize_column`` and the loop should keep going.
    qo.columns = [
        {"label": "unsupported", "sqlExpression": "lower(x)"},
        "order_date",
    ]
    assert _get_time_axis_column(qo, all_dims) == "order_date"


# ---------------------------------------------------------------------------
# Time-offset application via TEMPORAL_RANGE adhoc filter
# ---------------------------------------------------------------------------


def test_map_query_object_shifts_time_offset_via_temporal_range_filter(
    mocker: MockerFixture,
) -> None:
    """
    Regression: an aggregate-only modern SV chart that carries the time
    column only inside a ``TEMPORAL_RANGE`` adhoc filter (no granularity, no
    temporal entry in ``columns``) used to emit identical main + offset
    queries because ``_get_time_filter`` short-circuited on empty granularity
    and the TEMPORAL_RANGE filter was passed through verbatim. The fix
    routes the time column through ``_get_time_axis_column`` so the offset
    bounds are computed and the TEMPORAL_RANGE pass-through is skipped.
    """
    datasource = mocker.Mock()
    order_date = Dimension(
        id="orders.order_date",
        name="order_date",
        type=pa.timestamp("us"),
        description="Order date",
        definition="order_date",
    )
    status = Dimension(
        id="orders.status",
        name="status",
        type=pa.utf8(),
        description="Order status",
        definition="status",
    )
    count_metric = Metric(
        id="orders.count",
        name="count",
        type=pa.int64(),
        definition="count",
        description="Order count",
    )
    implementation = MockSemanticView(
        dimensions={order_date, status},
        metrics={count_metric},
        features=frozenset(),
    )
    datasource.implementation = implementation
    datasource.fetch_values_predicate = None

    query_object = ValidatedQueryObject(
        datasource=datasource,
        from_dttm=datetime(2020, 1, 1),
        to_dttm=datetime(2020, 12, 31),
        metrics=["count"],
        columns=["status"],
        # granularity intentionally NOT set — the modern x_axis SV shape.
        filters=[
            {
                "col": "order_date",
                "op": FilterOperator.TEMPORAL_RANGE.value,
                "val": "2020-01-01 : 2020-12-31",
            }
        ],
        time_offsets=["1 month ago"],
    )

    queries = map_query_object(query_object)
    assert len(queries) == 2
    main_query, offset_query = queries[0], queries[1]

    def time_filter_bounds(query: SemanticQuery) -> tuple[datetime, datetime]:
        assert query.filters is not None
        gte = next(
            f.value
            for f in query.filters or ()
            if isinstance(f, Filter)
            and f.column is not None
            and f.column.name == "order_date"
            and f.operator == Operator.GREATER_THAN_OR_EQUAL
        )
        lt = next(
            f.value
            for f in query.filters or ()
            if isinstance(f, Filter)
            and f.column is not None
            and f.column.name == "order_date"
            and f.operator == Operator.LESS_THAN
        )
        assert isinstance(gte, datetime)
        assert isinstance(lt, datetime)
        return gte, lt

    main_gte, main_lt = time_filter_bounds(main_query)
    offset_gte, offset_lt = time_filter_bounds(offset_query)

    assert main_gte == datetime(2020, 1, 1)
    assert main_lt == datetime(2020, 12, 31)

    # The offset bounds are shifted backwards by one month on both ends.
    # Compare against ``get_past_or_future`` rather than hand-rolled date math
    # so the assertion doesn't entangle the regression with "1 month ago"
    # quirks (e.g. Dec 31 − 1 month → Nov 30, not Dec 1).
    from superset.utils.date_parser import get_past_or_future

    assert offset_gte == get_past_or_future("1 month ago", datetime(2020, 1, 1))
    assert offset_lt == get_past_or_future("1 month ago", datetime(2020, 12, 31))
    assert offset_gte != main_gte
    assert offset_lt != main_lt


def test_get_group_limit_filters_uses_time_axis_from_temporal_range(
    mocker: MockerFixture,
) -> None:
    """
    Regression: the group-limit subquery used to gate its inner-bound time
    filter and its ``TEMPORAL_RANGE`` skip on ``query_object.granularity``.
    A modern aggregate-only chart carries the temporal column only inside a
    ``TEMPORAL_RANGE`` adhoc filter, so under time comparison the group-limit
    subquery either got no time bounds at all or picked up the *outer* bounds
    via the pass-through — never the inner bounds. Now both paths resolve the
    temporal column via ``_get_time_axis_column``.
    """
    order_date = Dimension(
        id="orders.order_date",
        name="order_date",
        type=pa.timestamp("us"),
        description="Order date",
        definition="order_date",
    )
    status = Dimension(
        id="orders.status",
        name="status",
        type=pa.utf8(),
        description="Order status",
        definition="status",
    )
    all_dimensions = {"order_date": order_date, "status": status}

    datasource = mocker.Mock()
    datasource.fetch_values_predicate = None

    query_object = ValidatedQueryObject(
        datasource=datasource,
        from_dttm=datetime(2020, 1, 1),
        to_dttm=datetime(2020, 12, 31),
        inner_from_dttm=datetime(2019, 12, 1),
        inner_to_dttm=datetime(2020, 11, 30),
        metrics=["count"],
        columns=["status"],
        # granularity intentionally NOT set — the modern x_axis SV shape.
        filters=[
            {
                "col": "order_date",
                "op": FilterOperator.TEMPORAL_RANGE.value,
                "val": "2020-01-01 : 2020-12-31",
            }
        ],
    )

    result = _get_group_limit_filters(query_object, all_dimensions)

    assert result is not None
    order_date_bounds = {
        (f.operator, f.value)
        for f in result
        if isinstance(f, Filter)
        and f.column is not None
        and f.column.name == "order_date"
    }
    # Inner bounds — not the outer 2020-01-01 / 2020-12-31 — must be present,
    # and the outer TEMPORAL_RANGE pass-through must be skipped.
    assert order_date_bounds == {
        (Operator.GREATER_THAN_OR_EQUAL, datetime(2019, 12, 1)),
        (Operator.LESS_THAN, datetime(2020, 11, 30)),
    }


def test_get_filters_from_query_object_preserves_open_ended_temporal_range(
    mocker: MockerFixture,
) -> None:
    """
    Regression: the ``TEMPORAL_RANGE`` skip in ``_get_filters_from_query_object``
    must not drop one-sided ranges. ``_get_time_filter`` only emits bounds when
    both ``from_dttm`` and ``to_dttm`` resolve, so an open-ended range like
    ``"2020-01-01 : "`` needs to fall through to ``_convert_query_object_filter``
    (which emits the single bounded predicate). Otherwise the query silently
    widens the scan.
    """
    order_date = Dimension(
        id="orders.order_date",
        name="order_date",
        type=pa.timestamp("us"),
        description="Order date",
        definition="order_date",
    )
    all_dimensions = {"order_date": order_date}

    datasource = mocker.Mock()
    datasource.fetch_values_predicate = None

    query_object = ValidatedQueryObject(
        datasource=datasource,
        from_dttm=datetime(2020, 1, 1),
        to_dttm=None,  # open-ended → ``_get_time_filter`` returns nothing
        metrics=["count"],
        columns=[],
        filters=[
            {
                "col": "order_date",
                "op": FilterOperator.TEMPORAL_RANGE.value,
                "val": "2020-01-01 : ",
            }
        ],
        extras={},
    )

    result = _get_filters_from_query_object(query_object, None, all_dimensions)

    assert result == {
        Filter(
            type=PredicateType.WHERE,
            column=DimensionSelection(order_date),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=datetime(2020, 1, 1),
        ),
    }


def test_mapper_accepts_grain_column_built_by_tabular_query(
    mock_datasource: MagicMock,
) -> None:
    """The BASE_AXIS column that ``build_query_dict`` emits for ``time_grain``
    must survive ``_normalize_column``.

    That helper rejects any adhoc dimension lacking ``isColumnReference``, so
    without the flag every semantic-view query carrying a time grain raised
    "Adhoc dimensions are not supported in Semantic Views."
    """
    from superset.common.tabular_query import build_query_dict

    query_dict = build_query_dict(
        metrics=["total_sales"],
        dimensions=["order_date"],
        time_grain="P1D",
        grain_column="order_date",
    )
    base_axis = query_dict["columns"][0]
    assert base_axis["columnType"] == "BASE_AXIS"

    all_dimensions = {
        dim.name: dim for dim in mock_datasource.implementation.get_dimensions()
    }
    assert _normalize_column(base_axis, set(all_dimensions)) == "order_date"


def test_abc_only_provider_validates_and_maps(mocker: MockerFixture) -> None:
    """apache/superset#43886 regression: a provider implementing ONLY the SemanticView
    ABC — the abstract methods, no undeclared attributes — must pass
    validation and mapping. The mapper used to read bare
    ``.metrics``/``.dimensions`` and crash with AttributeError (an HTTP 500
    on the first chart query) for exactly such a provider."""
    datasource = mocker.Mock()
    category = Dimension("category", "category", pa.utf8(), "category", "Category")
    sales = Metric("total_sales", "total_sales", pa.float64(), "SUM(amount)", "Sales")
    datasource.implementation = AbcOnlyView(dimensions={category}, metrics={sales})
    query_object = ValidatedQueryObject(
        datasource=datasource,
        metrics=["total_sales"],
        columns=["category"],
    )

    assert validate_query_object(query_object)
    queries = map_query_object(query_object)

    assert {metric.name for metric in queries[0].metrics} == {"total_sales"}
    assert {dim.name for dim in queries[0].dimensions} == {"category"}


def test_ordering_on_ungrouped_dimension_keeps_default(mocker: MockerFixture) -> None:
    """Ranking non-grouped dimensions retains deterministic default resolution."""
    raw: Dimension = Dimension(
        "raw", "event_time", pa.timestamp("us"), grains=frozenset({Grains.MONTH})
    )
    category: Dimension = Dimension("category", "category", pa.string())
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({raw, category}, set())
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["category"],
        metrics=[],
        orderby=[("event_time", True)],
    )
    result: SemanticQuery = map_query_object(query)[0]
    assert result.dimensions == [DimensionSelection(category)]
    assert result.order == [(DimensionSelection(raw), OrderDirection.ASC)]


@pytest.mark.parametrize("secondary_column", ["event_time", "shipped_at"])
@pytest.mark.parametrize("date_only", [False, True])
def test_resolution_preserves_independent_temporal_predicates(
    mocker: MockerFixture, secondary_column: str, date_only: bool
) -> None:
    """Offset queries replace every range on their selected time axis."""
    temporal_type: pa.DataType = pa.date32() if date_only else pa.timestamp("us")
    raw: Dimension = Dimension(
        "raw", "event_time", temporal_type, grains=frozenset({Grains.MONTH})
    )
    month: DimensionSelection = DimensionSelection(raw, Grains.MONTH)
    shipped: Dimension = Dimension("shipped", "shipped_at", temporal_type)
    secondary: Dimension = raw if secondary_column == "event_time" else shipped
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({raw, shipped}, set())
    datasource.fetch_values_predicate = None
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["event_time"],
        metrics=[],
        extras={"time_grain_sqla": "P1M"},
        from_dttm=datetime(2026, 1, 15),
        to_dttm=datetime(2026, 2, 1),
        time_offsets=["1 month ago"],
        series_columns=["event_time"],
        series_limit=2,
        inner_from_dttm=datetime(2025, 12, 15),
        inner_to_dttm=datetime(2026, 1, 1),
        filters=[
            {
                "col": "event_time",
                "op": "TEMPORAL_RANGE",
                "val": "2026-01-15 : 2026-02-01",
            },
            {
                "col": secondary_column,
                "op": "TEMPORAL_RANGE",
                "val": "2026-01-20 : 2026-01-25",
            },
        ],
    )
    secondary_lower: date | datetime = (
        date(2026, 1, 20) if date_only else datetime(2026, 1, 20)
    )
    secondary_upper: date | datetime = (
        date(2026, 1, 25) if date_only else datetime(2026, 1, 25)
    )
    independent: set[Filter] = {
        Filter(
            PredicateType.WHERE,
            DimensionSelection(secondary),
            Operator.GREATER_THAN_OR_EQUAL,
            secondary_lower,
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(secondary),
            Operator.LESS_THAN,
            secondary_upper,
        ),
    }
    results: list[SemanticQuery] = map_query_object(query)
    index: int
    for index, (result, lower, upper) in enumerate(
        zip(
            results,
            (datetime(2026, 1, 15), datetime(2025, 12, 15)),
            (datetime(2026, 2, 1), datetime(2026, 1, 1)),
            strict=True,
        )
    ):
        assert result.dimensions == [month]
        expected_independent: set[Filter] = (
            set() if index and secondary_column == "event_time" else independent
        )
        assert result.filters == expected_independent | {
            Filter(
                PredicateType.WHERE,
                DimensionSelection(raw),
                Operator.GREATER_THAN_OR_EQUAL,
                lower,
            ),
            Filter(
                PredicateType.WHERE, DimensionSelection(raw), Operator.LESS_THAN, upper
            ),
        }
        assert result.group_limit is not None
        expected_inner_independent: set[Filter] = (
            set() if secondary_column == "event_time" else independent
        )
        assert result.group_limit.filters == expected_inner_independent | {
            Filter(
                PredicateType.WHERE,
                DimensionSelection(raw),
                Operator.GREATER_THAN_OR_EQUAL,
                datetime(2025, 12, 15),
            ),
            Filter(
                PredicateType.WHERE,
                DimensionSelection(raw),
                Operator.LESS_THAN,
                datetime(2026, 1, 1),
            ),
        }


def test_aggregate_only_offset_shifts_secondary_temporal_range(
    mocker: MockerFixture,
) -> None:
    """Non-series comparisons shift each authored temporal range independently."""
    event_time: Dimension = Dimension("time", "event_time", pa.timestamp("us"))
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({event_time}, set())
    datasource.fetch_values_predicate = None
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=[],
        metrics=[],
        from_dttm=datetime(2026, 1, 15),
        to_dttm=datetime(2026, 2, 1),
        time_offsets=["1 month ago"],
        filters=[
            {
                "col": "event_time",
                "op": "TEMPORAL_RANGE",
                "val": "2026-01-15 : 2026-02-01",
            },
            {
                "col": "event_time",
                "op": "TEMPORAL_RANGE",
                "val": "2026-01-20 : 2026-01-25",
            },
        ],
    )

    base: SemanticQuery
    comparison: SemanticQuery
    base, comparison = map_query_object(query)
    assert base.filters == {
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2026, 1, 15),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.LESS_THAN,
            datetime(2026, 2, 1),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2026, 1, 20),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.LESS_THAN,
            datetime(2026, 1, 25),
        ),
    }
    assert comparison.filters == {
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2025, 12, 15),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.LESS_THAN,
            datetime(2026, 1, 1),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2025, 12, 20),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.LESS_THAN,
            datetime(2025, 12, 25),
        ),
    }


@pytest.mark.parametrize("invalid_value", [None, 42])
def test_invalid_temporal_range_cannot_claim_another_columns_bounds(
    mocker: MockerFixture, invalid_value: int | None
) -> None:
    """Factory bounds from a valid range stay on that range's temporal column."""
    event_time: Dimension = Dimension("time", "event_time", pa.timestamp("us"))
    shipped_at: Dimension = Dimension("shipped", "shipped_at", pa.timestamp("us"))
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({event_time, shipped_at}, set())
    datasource.fetch_values_predicate = None
    factory: QueryObjectFactory = QueryObjectFactory(
        {"ROW_LIMIT": 1000}, mocker.MagicMock()
    )
    query: QueryObject = factory.create(
        parent_result_type=ChartDataResultType.FULL,
        datasource_model_instance=datasource,
        columns=[],
        metrics=[],
        filters=[
            {"col": "event_time", "op": "TEMPORAL_RANGE", "val": invalid_value},
            {
                "col": "shipped_at",
                "op": "TEMPORAL_RANGE",
                "val": "2026-01-15 : 2026-02-01",
            },
        ],
    )
    assert validate_query_object(query)
    result: SemanticQuery = map_query_object(query)[0]
    assert result.filters == {
        Filter(
            PredicateType.WHERE,
            DimensionSelection(shipped_at),
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2026, 1, 15),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(shipped_at),
            Operator.LESS_THAN,
            datetime(2026, 2, 1),
        ),
    }


def test_time_series_offset_with_multiple_temporal_dimensions(
    mocker: MockerFixture,
) -> None:
    """Selected offset axis is a series even when grain selection is ambiguous."""
    event_time: Dimension = Dimension("time", "event_time", pa.timestamp("us"))
    shipped_at: Dimension = Dimension("shipped", "shipped_at", pa.timestamp("us"))
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({event_time, shipped_at}, set())
    datasource.fetch_values_predicate = None
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["event_time", "shipped_at"],
        metrics=[],
        from_dttm=datetime(2026, 1, 15),
        to_dttm=datetime(2026, 2, 1),
        time_offsets=["1 month ago"],
        filters=[
            {
                "col": "event_time",
                "op": "TEMPORAL_RANGE",
                "val": "2026-01-15 : 2026-02-01",
            },
            {
                "col": "event_time",
                "op": "TEMPORAL_RANGE",
                "val": "2026-01-20 : 2026-01-25",
            },
        ],
    )
    comparison: SemanticQuery = map_query_object(query)[1]
    assert comparison.filters == {
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2025, 12, 15),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(event_time),
            Operator.LESS_THAN,
            datetime(2026, 1, 1),
        ),
    }


@pytest.mark.parametrize("explicit_range", [False, True])
@pytest.mark.parametrize("time_shift", [None, "1 day ago"])
def test_replaced_relative_range_uses_factory_identity(
    mocker: MockerFixture, explicit_range: bool, time_shift: str | None
) -> None:
    """Clock movement and legacy shifts cannot reintroduce the unshifted range."""
    raw: Dimension = Dimension("raw", "event_time", pa.timestamp("us"))
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({raw}, set())
    datasource.implementation.features = frozenset({SemanticViewFeature.GROUP_LIMIT})
    datasource.fetch_values_predicate = None
    factory: QueryObjectFactory = QueryObjectFactory(
        {"ROW_LIMIT": 1000}, mocker.MagicMock()
    )
    expression: str = 'DATEADD(DATETIME("now"), -7, day) : now'
    query: QueryObject
    with freezegun.freeze_time("2026-01-25 12:00:00") as clock:
        query = factory.create(
            parent_result_type=ChartDataResultType.FULL,
            datasource_model_instance=datasource,
            columns=["event_time"],
            metrics=[],
            time_range=expression if explicit_range else None,
            time_shift=time_shift,
            time_offsets=["1 month ago"],
            series_columns=["event_time"],
            series_limit=2,
            inner_from_dttm=datetime(2025, 12, 18, 12),
            inner_to_dttm=datetime(2025, 12, 25, 12),
            filters=[
                {"col": "event_time", "op": "TEMPORAL_RANGE", "val": expression},
                {
                    "col": "event_time",
                    "op": "TEMPORAL_RANGE",
                    "val": "2025-12-01 : 2026-02-01",
                },
            ],
        )
        assert validate_query_object(query)
        assert query.from_dttm is not None
        assert query.to_dttm is not None
        lower: datetime = query.from_dttm
        upper: datetime = query.to_dttm
        clock.tick(2)
        results: list[SemanticQuery] = map_query_object(query)
    day_shift: int = 1 if time_shift else 0
    independent: set[Filter] = {
        Filter(
            PredicateType.WHERE,
            DimensionSelection(raw),
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2025, 12, 1),
        ),
        Filter(
            PredicateType.WHERE,
            DimensionSelection(raw),
            Operator.LESS_THAN,
            datetime(2026, 2, 1),
        ),
    }
    assert lower.day == 18 - day_shift
    assert upper.day == 25 - day_shift
    index: int
    for index, (result, start, end) in enumerate(
        zip(
            results,
            (lower, lower.replace(year=2025, month=12)),
            (upper, upper.replace(year=2025, month=12)),
            strict=True,
        )
    ):
        expected_independent: set[Filter] = set() if index else independent
        assert result.filters == expected_independent | {
            Filter(
                PredicateType.WHERE,
                DimensionSelection(raw),
                Operator.GREATER_THAN_OR_EQUAL,
                start,
            ),
            Filter(
                PredicateType.WHERE, DimensionSelection(raw), Operator.LESS_THAN, end
            ),
        }
        assert result.group_limit is not None
        assert result.group_limit.filters == {
            Filter(
                PredicateType.WHERE,
                DimensionSelection(raw),
                Operator.GREATER_THAN_OR_EQUAL,
                datetime(2025, 12, 18, 12),
            ),
            Filter(
                PredicateType.WHERE,
                DimensionSelection(raw),
                Operator.LESS_THAN,
                datetime(2025, 12, 25, 12),
            ),
        }


@pytest.mark.parametrize("ordering", list(permutations(range(4))))
def test_temporal_range_named_bounds_remain_raw_at_selected_grain(
    mocker: MockerFixture, ordering: tuple[int, ...]
) -> None:
    """Relative named range bounds remain raw while grouping uses the selected grain."""
    catalog: Dimension = Dimension(
        "metric_time",
        "metric_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY, Grains.MONTH, Grains.YEAR}),
    )
    variants: tuple[Dimension, ...] = (
        catalog,
        *(Dimension(str(index), str(index), pa.string()) for index in range(3)),
    )
    raw: DimensionSelection = DimensionSelection(catalog)
    day: DimensionSelection = DimensionSelection(catalog, Grains.DAY)
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView(
        OrderedDimensions(tuple(variants[index] for index in ordering)), set()
    )
    datasource.fetch_values_predicate = None
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["metric_time"],
        metrics=[],
        extras={"time_grain_sqla": "P1D"},
        filters=[
            {
                "col": "metric_time",
                "op": FilterOperator.TEMPORAL_RANGE.value,
                "val": "Last week",
            }
        ],
    )

    with freeze_time("2026-09-28 15:04:05"):
        results: list[SemanticQuery] = map_query_object(query)

    assert len(results) == 1
    assert results[0].dimensions == [day]
    assert results[0].filters == {
        Filter(
            PredicateType.WHERE,
            raw,
            Operator.GREATER_THAN_OR_EQUAL,
            datetime(2026, 9, 21),
        ),
        Filter(PredicateType.WHERE, raw, Operator.LESS_THAN, datetime(2026, 9, 28)),
    }


@pytest.mark.parametrize("ordering", list(permutations(range(3))))
def test_bounds_use_declared_implicit_grain_without_native_permission(
    mocker: MockerFixture, ordering: tuple[int, ...]
) -> None:
    """Authored, offset and inner bounds resolve the declared implicit filter grain."""
    catalog: Dimension = Dimension(
        "event_time",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY, Grains.MONTH, Grains.YEAR}),
        allows_default_grain=False,
        omitted_grain=Grains.DAY,
        ungrained_filter=Grains.DAY,
    )
    variants: tuple[Dimension, ...] = (
        catalog,
        *(Dimension(str(index), str(index), pa.string()) for index in range(2)),
    )
    day: DimensionSelection = DimensionSelection(catalog, Grains.DAY)
    month: DimensionSelection = DimensionSelection(catalog, Grains.MONTH)
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView(
        OrderedDimensions(tuple(variants[index] for index in ordering)), set()
    )
    datasource.fetch_values_predicate = None
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["event_time"],
        metrics=[],
        extras={"time_grain_sqla": "P1M"},
        from_dttm=datetime(2026, 1, 15),
        to_dttm=datetime(2026, 2, 1),
        time_offsets=["1 month ago"],
        series_columns=["event_time"],
        series_limit=2,
        inner_from_dttm=datetime(2025, 12, 15),
        inner_to_dttm=datetime(2026, 1, 1),
        filters=[
            {
                "col": "event_time",
                "op": FilterOperator.TEMPORAL_RANGE.value,
                "val": "2026-01-15 : 2026-02-01",
            }
        ],
    )

    results: list[SemanticQuery] = map_query_object(query)

    assert len(results) == 2
    for result, lower, upper in zip(
        results,
        (datetime(2026, 1, 15), datetime(2025, 12, 15)),
        (datetime(2026, 2, 1), datetime(2026, 1, 1)),
        strict=True,
    ):
        assert result.dimensions == [month]
        assert result.filters == {
            Filter(PredicateType.WHERE, day, Operator.GREATER_THAN_OR_EQUAL, lower),
            Filter(PredicateType.WHERE, day, Operator.LESS_THAN, upper),
        }
        assert result.group_limit is not None
        assert result.group_limit.dimensions == [month]
        assert result.group_limit.filters == {
            Filter(
                PredicateType.WHERE,
                day,
                Operator.GREATER_THAN_OR_EQUAL,
                datetime(2025, 12, 15),
            ),
            Filter(PredicateType.WHERE, day, Operator.LESS_THAN, datetime(2026, 1, 1)),
        }


@pytest.mark.parametrize("offset", [None, -1, 0, 2])
@pytest.mark.parametrize("limit", [None, 0, 2])
def test_row_offset_mapping_without_advertised_capability(
    mock_datasource: MagicMock, offset: int | None, limit: int | None
) -> None:
    """Keep direct callers provider-local even when UI support is absent."""
    mock_datasource.implementation.features = frozenset()
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        row_offset=offset,
        row_limit=limit,
        orderby=[("category", True)],
    )

    queries: list[SemanticQuery] = map_query_object(query_object)

    assert len(queries) == 1
    assert queries[0].offset == (offset or 0)
    assert queries[0].limit == limit
    assert queries[0].order is not None
    assert queries[0].order[0][1] == OrderDirection.ASC
    assert isinstance(queries[0].order[0][0], DimensionSelection)
    assert queries[0].order[0][0].name == "category"


@pytest.mark.parametrize("offset", [0, 2])
def test_unadvertised_offset_reaches_provider(
    mock_datasource: MagicMock, mocker: MockerFixture, offset: int
) -> None:
    """Keep first and later page offsets for capable providers."""
    mock_datasource.implementation.features = frozenset()
    result: SemanticResult = SemanticResult(
        requests=[], results=pa.table({"category": ["third"], "total_sales": [3.0]})
    )
    execute: Mock = mocker.Mock(return_value=result)
    mock_datasource.implementation.get_table = execute
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        row_offset=offset,
        row_limit=2,
    )

    get_results(query_object)

    execute.assert_called_once()
    assert execute.call_args.args[0].offset == offset
    assert execute.call_args.args[0].limit == 2


def _offset_query_object(mock_datasource: MagicMock) -> ValidatedQueryObject:
    return ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        time_offsets=["1 week ago"],
        cache_timeout=60,
    )


def _outcome(cache_hit: bool) -> SemanticCacheOutcome:
    frame: pd.DataFrame = pd.DataFrame({"category": ["Books"], "total_sales": [1.0]})
    return SemanticCacheOutcome(
        SemanticResult(
            requests=[SemanticRequest(type="SQL", definition="Q")],
            results=pa.Table.from_pandas(frame),
        ),
        cache_hit=cache_hit,
    )


@pytest.mark.parametrize(
    ("main_hit", "offset_hit", "expected_status"),
    [
        (True, True, "HIT"),
        (False, False, "MISS"),
        (True, False, "MIXED"),
        (False, True, "MIXED"),
    ],
)
def test_get_results_reports_provenance_across_offset_queries(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
    main_hit: bool,
    offset_hit: bool,
    expected_status: str,
) -> None:
    """A time-comparison chart dispatches one semantic query per offset; the
    reported provenance must cover all of them, not only the main query."""
    mock_datasource.implementation.get_table = mocker.Mock()
    dispatch: MagicMock = mocker.patch(
        "superset.semantic_layers.mapper._dispatch_semantic_query",
        side_effect=[_outcome(main_hit), _outcome(offset_hit)],
    )

    result: QueryResult = get_results(_offset_query_object(mock_datasource))

    assert result.semantic_cache_status == expected_status
    assert dispatch.call_count == 2


def test_get_results_passes_resolved_cache_timeout_to_every_dispatch(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    mock_datasource.implementation.get_table = mocker.Mock()
    dispatch: MagicMock = mocker.patch(
        "superset.semantic_layers.mapper._dispatch_semantic_query",
        side_effect=[_outcome(False), _outcome(False)],
    )

    get_results(_offset_query_object(mock_datasource))

    assert [call.kwargs["cache_timeout"] for call in dispatch.call_args_list] == [
        60,
        60,
    ]


@pytest.mark.parametrize("entrypoint", ["results", "validate", "map"])
def test_mapper_fetches_metadata_once(
    mock_datasource: MagicMock, mocker: MockerFixture, entrypoint: str
) -> None:
    """Validation and execution use one observation of each metadata collection."""
    provider: MockSemanticView = mock_datasource.implementation
    metrics: MagicMock = mocker.spy(provider, "get_metrics")
    dimensions: MagicMock = mocker.spy(provider, "get_dimensions")
    mocker.patch.object(
        provider,
        "get_table",
        create=True,
        return_value=SemanticResult(
            requests=[],
            results=pa.table({"category": ["Books"], "total_sales": [10.0]}),
        ),
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        filters=[{"col": "category", "op": "==", "val": "Books"}],
        series_columns=["category"],
        series_limit=2,
        series_limit_metric="total_sales",
        orderby=[("total_sales", False)],
        row_limit=10,
    )
    if entrypoint == "results":
        result: QueryResult = get_results(query)
        assert result.df.to_dict("records") == [
            {"category": "Books", "total_sales": 10.0}
        ]
    elif entrypoint == "validate":
        assert validate_query_object(query)
    else:
        mapped: list[SemanticQuery] = map_query_object(query)
        assert [metric.name for metric in mapped[0].metrics] == ["total_sales"]
    assert (metrics.call_count, dimensions.call_count) == (1, 1)


def test_execution_reuses_members_but_next_query_fetches_fresh_metadata(
    mock_datasource: MagicMock, mocker: MockerFixture
) -> None:
    """A second observation cannot change mapping midway or leak to another query."""
    provider: MockSemanticView = mock_datasource.implementation
    original_metrics: set[Metric] = provider.get_metrics()
    original_dimensions: set[Dimension] = provider.get_dimensions()
    metrics: MagicMock = mocker.patch.object(
        provider, "get_metrics", side_effect=[original_metrics, set()]
    )
    dimensions: MagicMock = mocker.patch.object(
        provider, "get_dimensions", side_effect=[original_dimensions, set()]
    )
    execute: MagicMock = mocker.patch.object(
        provider,
        "get_table",
        create=True,
        return_value=SemanticResult(
            requests=[],
            results=pa.table({"category": ["Books"], "total_sales": [10.0]}),
        ),
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource, metrics=["total_sales"], columns=["category"]
    )
    result: QueryResult = get_results(query)
    assert result.df.to_dict("records") == [{"category": "Books", "total_sales": 10.0}]
    with pytest.raises(
        QueryObjectValidationError, match="Metrics not in this semantic view"
    ):
        get_results(query)
    assert (metrics.call_count, dimensions.call_count) == (2, 2)
    execute.assert_called_once()


def test_execution_rejects_stale_selection_before_metadata_fetch(
    mock_datasource: MagicMock, mocker: MockerFixture
) -> None:
    provider: MockSemanticView = mock_datasource.implementation
    metrics: MagicMock = mocker.spy(provider, "get_metrics")
    dimensions: MagicMock = mocker.spy(provider, "get_dimensions")
    mocker.patch.object(
        provider,
        "validate_selection_version",
        side_effect=ValueError("stale selection"),
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource, metrics=["total_sales"], columns=["category"]
    )
    refused: pytest.ExceptionInfo[QueryObjectValidationError]
    with pytest.raises(
        QueryObjectValidationError, match="explicitly reselect"
    ) as refused:
        get_results(query)
    assert str(refused.value.__cause__) == "stale selection"
    metrics.assert_not_called()
    dimensions.assert_not_called()


def test_required_comparison_completeness_failure_rejects_main_result(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A complete main query cannot hide an incomplete required comparison."""
    from superset.exceptions import SemanticResultCompletenessError

    main: SemanticResult = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="fixture")],
        results=pa.table({"category": ["Books"], "total_sales": [10.0]}),
    )
    mock_datasource.implementation.get_table = mocker.Mock(
        side_effect=[main, SemanticResultCompletenessError("incomplete")]
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        time_offsets=["1 week ago"],
    )
    with pytest.raises(SemanticResultCompletenessError):
        get_results(query)
    assert mock_datasource.implementation.get_table.call_count == 2


@pytest.mark.parametrize(
    "dispatch, offsets",
    [("get_table", []), ("get_table", ["1 week ago"]), ("get_row_count", [])],
    ids=["table", "comparison", "row-count"],
)
@pytest.mark.parametrize("reason", ["incomplete", "unverified"])
def test_public_provider_completeness_error_becomes_host_error(
    mock_datasource: MagicMock,
    mocker: MockerFixture,
    dispatch: str,
    offsets: list[str],
    reason: SemanticResultCompletenessReason,
) -> None:
    """A provider following the public contract gets the host's client error."""
    from superset_core.semantic_layers import errors as core_errors

    from superset.exceptions import SemanticResultCompletenessError

    main: SemanticResult = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="fixture")],
        results=pa.table({"category": ["Books"], "total_sales": [10.0]}),
    )
    failure: core_errors.SemanticResultCompletenessError = (
        core_errors.SemanticResultCompletenessError(reason)
    )
    setattr(
        mock_datasource.implementation,
        dispatch,
        mocker.Mock(side_effect=[main, failure] if offsets else [failure]),
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        from_dttm=datetime(2025, 10, 15),
        to_dttm=datetime(2025, 10, 22),
        metrics=["total_sales"],
        columns=["category"],
        granularity="order_date",
        time_offsets=offsets,
        is_rowcount=dispatch == "get_row_count",
    )
    with pytest.raises(SemanticResultCompletenessError) as excinfo:
        get_results(query)
    assert excinfo.value.reason == reason
    assert excinfo.value.__cause__ is failure


@pytest.mark.parametrize("missing_grain", [False, True])
def test_sunburst_two_explicit_temporal_levels(
    mocker: MockerFixture, missing_grain: bool
) -> None:
    """Every explicitly grained hierarchy level is selected and validated."""
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )

    dimensions: set[Dimension] = {
        Dimension(
            "order_date",
            "order_date",
            pa.timestamp("us"),
            grains=frozenset({Grains.DAY}),
        ),
        Dimension(
            "ship_date",
            "ship_date",
            pa.timestamp("us"),
            grains=frozenset() if missing_grain else frozenset({Grains.DAY}),
        ),
    }
    datasource = mocker.MagicMock()
    datasource.implementation = AbcOnlyView(dimensions, set())
    datasource.fetch_values_predicate = None
    [query] = build_query_objects_from_form_data(
        {
            "viz_type": "sunburst_v2",
            "columns": ["order_date", "ship_date"],
            "time_grain_sqla": "P1D",
            "temporal_columns_lookup": {"order_date": True, "ship_date": True},
        }
    )
    query_object = ValidatedQueryObject(
        datasource=datasource,
        columns=query["columns"],
        metrics=[],
        extras=query["extras"],
    )
    if missing_grain:
        with pytest.raises(QueryObjectValidationError, match="not supported"):
            validate_query_object(query_object)
    else:
        assert validate_query_object(query_object)
        [semantic] = map_query_object(query_object)
        assert [(d.name, d.grain) for d in semantic.dimensions] == [
            ("order_date", Grains.DAY),
            ("ship_date", Grains.DAY),
        ]


@pytest.mark.parametrize("group_limit", [False, True])
@pytest.mark.parametrize("value", [1785542400000, "2026-08-01T00:00:00"])
def test_sunburst_semantic_drill_uses_explicit_filter_grain(
    mocker: MockerFixture, value: int | str, group_limit: bool
) -> None:
    """Detail/drill filters compare their explicit bucket independently of grouping."""
    raw: Dimension = Dimension(
        "order.raw", "order_date", pa.timestamp("us"), grains=frozenset({Grains.MONTH})
    )
    monthly: DimensionSelection = DimensionSelection(raw, Grains.MONTH)
    datasource = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({raw}, set())
    datasource.fetch_values_predicate = None
    query = ValidatedQueryObject(
        datasource=datasource,
        columns=["order_date"],
        metrics=[],
        filters=[{"col": "order_date", "op": "==", "val": value, "grain": "P1M"}],
        series_limit=1 if group_limit else 0,
        series_columns=["order_date"] if group_limit else [],
        from_dttm=datetime(2026, 7, 1),
        to_dttm=datetime(2026, 10, 1),
        inner_from_dttm=datetime(2026, 8, 1) if group_limit else None,
        inner_to_dttm=datetime(2026, 9, 1) if group_limit else None,
    )
    [semantic] = map_query_object(query)
    expected = Filter(
        PredicateType.WHERE, monthly, Operator.EQUALS, datetime(2026, 8, 1)
    )
    assert semantic.filters is not None
    assert expected in semantic.filters
    equality_filters = set()
    for f in semantic.filters:
        assert isinstance(f, Filter)
        if f.operator == Operator.EQUALS:
            equality_filters.add(f)
    assert equality_filters == {expected}
    if group_limit:
        assert semantic.group_limit is not None
        assert semantic.group_limit.filters is not None
        assert expected in semantic.group_limit.filters
    assert semantic.dimensions == [DimensionSelection(raw)]


def test_semantic_drill_rejects_unsupported_filter_grain(mocker: MockerFixture) -> None:
    """A missing provider grain must not silently become an instant filter."""
    raw = Dimension("order.raw", "order_date", pa.timestamp("us"))
    datasource = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({raw}, set())
    datasource.fetch_values_predicate = None
    query = ValidatedQueryObject(
        datasource=datasource,
        columns=["order_date"],
        metrics=[],
        filters=[
            {"col": "order_date", "op": "==", "val": "2026-08-01", "grain": "P1M"}
        ],
    )
    with pytest.raises(
        QueryObjectValidationError,
        match=re.escape(
            "The time grain P1M (Month) isn't available for 'order_date'. "
            "Remove the time grain."
        ),
    ):
        map_query_object(query)


def test_semantic_drill_epoch_filter_keeps_timezone_aware_grain(
    mocker: MockerFixture,
) -> None:
    """An epoch-ms drill bucket on a tz-aware grain keeps its UTC instant."""
    dtype = pa.timestamp("us", tz="America/New_York")
    raw: Dimension = Dimension(
        "order.raw", "order_date", dtype, grains=frozenset({Grains.MONTH})
    )
    monthly: DimensionSelection = DimensionSelection(raw, Grains.MONTH)
    datasource = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({raw}, set())
    datasource.fetch_values_predicate = None
    query = ValidatedQueryObject(
        datasource=datasource,
        columns=["order_date"],
        metrics=[],
        filters=[
            {"col": "order_date", "op": "==", "val": 1785542400000, "grain": "P1M"}
        ],
    )
    [semantic] = map_query_object(query)
    # 2026-08-01T00:00Z, not 2026-08-01T00:00 local time.
    assert semantic.filters == {
        Filter(
            PredicateType.WHERE,
            monthly,
            Operator.EQUALS,
            datetime(2026, 7, 31, 20, tzinfo=ZoneInfo("America/New_York")),
        )
    }


@pytest.mark.parametrize("metadata", [{}, {"temporal_columns_lookup": None}])
def test_legacy_sunburst_dashboard_grain_reaches_semantic_mapper(
    mocker: MockerFixture, metadata: dict[str, Any]
) -> None:
    """A pre-lookup saved Sunburst still groups its single temporal dimension."""
    from superset.common.form_data_query_context import (
        build_query_objects_from_form_data,
    )

    datasource: MagicMock = _make_grain_catalog_datasource(
        mocker, granularity_dim_grain=Grains.DAY
    )
    [query] = build_query_objects_from_form_data(
        {
            "viz_type": "sunburst_v2",
            "columns": ["order_date", "category"],
            "metric": "total_sales",
            "time_grain_sqla": "P1D",
            **metadata,
        }
    )
    query_object = ValidatedQueryObject(
        datasource=datasource,
        columns=query["columns"],
        metrics=query["metrics"],
        extras=query.get("extras", {}),
    )
    assert validate_query_object(query_object)
    [semantic_query] = map_query_object(query_object)
    assert {dim.name: dim.grain for dim in semantic_query.dimensions} == {
        "order_date": Grains.DAY,
        "category": None,
    }


def _dormant_grain_datasource(mocker: MockerFixture, dtype: pa.DataType) -> MagicMock:
    datasource: MagicMock = mocker.MagicMock()
    datasource.uid = "test_semantic_view"
    datasource.database = None
    datasource.fetch_values_predicate = None
    datasource.implementation = MockSemanticView(
        dimensions={
            Dimension("segment.id", "segment", dtype),
            Dimension(
                "date.raw",
                "event_time",
                pa.timestamp("us"),
                grains=frozenset({Grains.DAY, Grains.MONTH}),
            ),
        },
        metrics={Metric("revenue", "revenue", pa.float64(), "SUM(revenue)")},
        features=frozenset(),
    )
    return datasource


@pytest.mark.parametrize("grain", ["P1D", "P1M"])
@pytest.mark.parametrize("dtype", [pa.string(), pa.int64(), pa.bool_()])
@pytest.mark.parametrize(
    "shape", ["axis", "axis-only", "reference", "query", "legacy", "metric-only"]
)
def test_dormant_grain_preserves_non_temporal_grouping(
    mocker: MockerFixture, grain: str, dtype: pa.DataType, shape: str
) -> None:
    """Default, saved and dashboard grains cannot change categorical grouping."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, dtype)
    columns: list[str | AdhocColumn] = ["segment"]
    if shape in {"axis", "axis-only", "reference"}:
        columns = [
            {
                "sqlExpression": "segment",
                "label": "segment",
                "isColumnReference": True,
                "timeGrain": grain,
                "columnType": "BASE_AXIS"
                if shape in {"axis", "axis-only"}
                else "SERIES",
            }
        ]
    elif shape == "metric-only":
        columns = []
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=columns,
        metrics=["revenue"],
        granularity="segment" if shape == "legacy" else None,
        extras={} if shape == "axis-only" else {"time_grain_sqla": grain},
    )
    saved: QueryObjectDict = deepcopy(query.to_dict())
    cache_key: str = query.cache_key()
    assert validate_query_object(query)
    mapped: SemanticQuery = map_query_object(query)[0]
    assert [
        (dimension.dimension.id, dimension.grain) for dimension in mapped.dimensions
    ] == ([] if shape == "metric-only" else [("segment.id", None)])
    assert [metric.id for metric in mapped.metrics] == ["revenue"]
    assert query.to_dict() == saved
    assert query.cache_key() == cache_key


@pytest.mark.parametrize("grain", ["P1D", "P1M", "PT1H"])
@pytest.mark.parametrize("attached", [True, False])
def test_dormant_grain_keeps_temporal_validation(
    mocker: MockerFixture, grain: str, attached: bool
) -> None:
    """Only supported temporal grains reach the provider; raw bounds stay raw."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.string())
    columns: list[str | AdhocColumn] = ["event_time", "segment"]
    if attached:
        columns = [
            {
                "sqlExpression": name,
                "label": name,
                "columnType": "BASE_AXIS",
                "isColumnReference": True,
                "timeGrain": grain,
            }
            for name in ["event_time", "segment"]
        ]
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=columns,
        metrics=["revenue"],
        extras={"time_grain_sqla": grain},
        from_dttm=datetime(2026, 1, 1),
        to_dttm=datetime(2026, 2, 1),
    )
    if grain == "PT1H":
        with pytest.raises(
            QueryObjectValidationError,
            match=(
                "The time grain is not supported for the time column "
                "in the Semantic View"
            ),
        ):
            validate_query_object(query)
        return
    assert validate_query_object(query)
    mapped: SemanticQuery = map_query_object(query)[0]
    assert [
        (dimension.dimension.id, dimension.grain) for dimension in mapped.dimensions
    ] == [
        ("date.raw", Grains.DAY if grain == "P1D" else Grains.MONTH),
        ("segment.id", None),
    ]
    assert mapped.filters is not None
    conditions: list[Filter] = [
        condition for condition in mapped.filters if isinstance(condition, Filter)
    ]
    assert len(conditions) == len(mapped.filters) == 2
    assert all(
        isinstance(condition.column, DimensionSelection)
        and condition.column.grain is None
        for condition in conditions
    )
    assert {
        condition.column.dimension.id
        if isinstance(condition.column, DimensionSelection)
        else None
        for condition in conditions
    } == {"date.raw"}
    assert {condition.value for condition in conditions} == {
        datetime(2026, 1, 1),
        datetime(2026, 2, 1),
    }


@pytest.mark.parametrize("shape", ["query", "axis", "legacy", "legacy-unselected"])
@pytest.mark.parametrize("unknown", ["type", "reference"])
def test_dormant_grain_still_refuses_unknown_metadata(
    mocker: MockerFixture, shape: str, unknown: str
) -> None:
    """An unknown type or unresolved reference is not a known categorical field."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.null())
    name: str = "segment" if unknown == "type" else "missing"
    columns: list[str | AdhocColumn] = [] if shape == "legacy-unselected" else [name]
    if shape == "axis":
        columns = [
            {
                "sqlExpression": name,
                "label": name,
                "columnType": "BASE_AXIS",
                "isColumnReference": True,
                "timeGrain": "P1D",
            }
        ]
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=columns,
        metrics=["revenue"],
        granularity=name if shape.startswith("legacy") else None,
        extras={"time_grain_sqla": "P1D"},
    )
    expected: str
    if unknown == "reference":
        # Every shape of a reference to a missing member names the member.
        expected = "Dimensions not in this semantic view: 'missing'"
    elif shape == "query":
        expected = "A time column must be specified when a time grain is provided"
    else:
        expected = (
            "The time grain is not supported for the time column in the Semantic View"
        )
    with pytest.raises(QueryObjectValidationError, match=expected):
        validate_query_object(query)


@pytest.mark.parametrize("dtype", [pa.date32(), pa.time64("us"), pa.timestamp("us")])
def test_dormant_grain_retains_each_temporal_type(
    mocker: MockerFixture, dtype: pa.DataType
) -> None:
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.string())
    datasource.implementation._dimensions = {
        replace(dimension, type=dtype) if dimension.name == "event_time" else dimension
        for dimension in datasource.implementation.get_dimensions()
    }
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["event_time"],
        metrics=["revenue"],
        extras={"time_grain_sqla": "P1M"},
    )
    assert validate_query_object(query)
    assert map_query_object(query)[0].dimensions[0].grain == Grains.MONTH


def test_dormant_grain_replays_stored_chart_context(mocker: MockerFixture) -> None:
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.string())
    datasource.implementation.get_table = mocker.Mock(
        return_value=SemanticResult(
            requests=[],
            results=pa.table(
                {"segment": ["Books", "Clothing"], "revenue": [500.0, 750.0]}
            ),
        )
    )
    datasource.get_query_result.side_effect = get_results
    datasource.column_names = ["segment", "revenue"]
    datasource.columns = []
    datasource.type = "semantic_view"
    datasource.cache_timeout = 0
    datasource.get_extra_cache_keys.return_value = []
    datasource.changed_on = None
    datasource.database = None
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=[
            {
                "sqlExpression": "segment",
                "label": "segment",
                "columnType": "BASE_AXIS",
                "isColumnReference": True,
                "timeGrain": "P1M",
            }
        ],
        metrics=["revenue"],
        extras={"time_grain_sqla": "P1M"},
    )
    context: QueryContext = QueryContext(
        datasource=datasource,
        queries=[query],
        slice_=None,
        form_data=None,
        result_type=ChartDataResultType.FULL,
        result_format=ChartDataResultFormat.JSON,
        force=True,
        cache_values={"queries": [query.to_dict()]},
    )
    before: str | None = context.query_cache_key(query)
    payload: dict[str, Any] = ChartDataCommand(context).run()
    assert payload["queries"][0]["data"] == [
        {"segment": "Books", "revenue": 500.0},
        {"segment": "Clothing", "revenue": 750.0},
    ]
    assert context.query_cache_key(query) == before
    assert query.extras["time_grain_sqla"] == "P1M"
    assert (
        datasource.implementation.get_table.call_args.args[0].dimensions[0].grain
        is None
    )


@pytest.mark.parametrize("columns", [[], ["segment"]])
def test_dormant_grain_ignores_filter_only_temporal_axis(
    mocker: MockerFixture, columns: list[str | AdhocColumn]
) -> None:
    """A time-range axis is not a temporal grouping, including metric-only queries."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.string())
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=columns,
        metrics=["revenue"],
        granularity="event_time",
        extras={"time_grain_sqla": "PT1H"},
        from_dttm=datetime(2026, 1, 1),
        to_dttm=datetime(2026, 2, 1),
    )
    assert validate_query_object(query)
    mapped: SemanticQuery = map_query_object(query)[0]
    assert [dimension.name for dimension in mapped.dimensions] == columns
    assert all(dimension.grain is None for dimension in mapped.dimensions)
    assert mapped.filters is not None
    conditions: list[Filter] = [
        condition for condition in mapped.filters if isinstance(condition, Filter)
    ]
    assert len(conditions) == len(mapped.filters) == 2
    assert all(
        isinstance(condition.column, DimensionSelection)
        and condition.column.grain is None
        for condition in conditions
    )
    assert {
        condition.column.dimension.id
        if isinstance(condition.column, DimensionSelection)
        else None
        for condition in conditions
    } == {"date.raw"}


@pytest.mark.parametrize("dtype", [pa.string(), pa.int64()])
@pytest.mark.parametrize("shape", ["axis", "legacy"])
@pytest.mark.parametrize("grain", ["P1M", "PT1H"])
def test_dormant_grain_preserves_advertised_variants(
    mocker: MockerFixture, dtype: pa.DataType, shape: str, grain: str
) -> None:
    """A non-temporal default type cannot hide an advertised grain variant."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, dtype)
    datasource.implementation._dimensions = {
        replace(dimension, grains=frozenset({Grains.DAY, Grains.MONTH}))
        if dimension.name == "segment"
        else dimension
        for dimension in datasource.implementation.get_dimensions()
    }
    columns: list[str | AdhocColumn] = ["segment"]
    if shape == "axis":
        columns = [
            {
                "sqlExpression": "segment",
                "isColumnReference": True,
                "columnType": "BASE_AXIS",
                "timeGrain": grain,
            }
        ]
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=columns,
        metrics=["revenue"],
        granularity="segment" if shape == "legacy" else None,
        extras={"time_grain_sqla": grain},
    )
    if grain == "PT1H":
        with pytest.raises(
            QueryObjectValidationError,
            match="The time grain is not supported for the time column",
        ):
            validate_query_object(query)
        return
    assert validate_query_object(query)
    mapped: SemanticQuery = map_query_object(query)[0]
    assert [
        (dimension.dimension.id, dimension.grain) for dimension in mapped.dimensions
    ] == [
        ("segment.id", Grains.MONTH),
    ]


@pytest.mark.parametrize("columns", [[], ["segment"], ["event_time", "segment"]])
@pytest.mark.parametrize("bounds", ["none", "start", "end", "both"])
def test_categorical_legacy_grain_refuses_time_bounds(
    mocker: MockerFixture, columns: list[str | AdhocColumn], bounds: str
) -> None:
    """Refuse bounded categorical axes with a grain; grainless bounds are separate."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.string())
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=columns,
        metrics=["revenue"],
        granularity="segment",
        extras={"time_grain_sqla": "P1M"},
        from_dttm=datetime(2026, 1, 1) if bounds in {"start", "both"} else None,
        to_dttm=datetime(2026, 2, 1) if bounds in {"end", "both"} else None,
    )
    if bounds != "none":
        with pytest.raises(
            QueryObjectValidationError,
            match="The time grain is not supported for the time column",
        ):
            validate_query_object(query)
        return
    assert validate_query_object(query)
    mapped: SemanticQuery = map_query_object(query)[0]
    assert [dimension.name for dimension in mapped.dimensions] == columns
    assert all(dimension.grain is None for dimension in mapped.dimensions)
    assert not mapped.filters


def test_query_grain_on_text_variants_requires_temporal_axis(
    mocker: MockerFixture,
) -> None:
    """Advertised text variants do not infer an axis for a query-level grain."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.string())
    datasource.implementation._dimensions = {
        replace(dimension, grains=frozenset({Grains.MONTH}))
        if dimension.name == "segment"
        else dimension
        for dimension in datasource.implementation.get_dimensions()
    }
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["segment"],
        metrics=["revenue"],
        extras={"time_grain_sqla": "P1M"},
    )
    with pytest.raises(
        QueryObjectValidationError,
        match="A time column must be specified when a time grain is provided",
    ):
        validate_query_object(query)


def test_categorical_legacy_attached_grain_refuses_time_bounds(
    mocker: MockerFixture,
) -> None:
    """An attached-only grain must not bypass the categorical legacy refusal."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.string())
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=[
            {
                "sqlExpression": "segment",
                "isColumnReference": True,
                "columnType": "BASE_AXIS",
                "timeGrain": "P1M",
            },
            "event_time",
        ],
        metrics=["revenue"],
        granularity="segment",
        from_dttm=datetime(2026, 1, 1),
        to_dttm=datetime(2026, 2, 1),
    )
    with pytest.raises(
        QueryObjectValidationError,
        match="The time grain is not supported for the time column",
    ):
        validate_query_object(query)


@pytest.mark.parametrize("attached", [False, True])
def test_dormant_grain_launch_shapes_keep_dashboard_time_range(
    mocker: MockerFixture, attached: bool
) -> None:
    """Real launch shapes keep date predicates without a categorical legacy axis."""
    datasource: MagicMock = _dormant_grain_datasource(mocker, pa.string())
    datasource.type = "semantic_view"
    columns: list[str | AdhocColumn] = ["segment"]
    if attached:
        columns = [
            {
                "sqlExpression": "segment",
                "isColumnReference": True,
                "columnType": "BASE_AXIS",
                "timeGrain": "P1M",
            }
        ]
    factory: QueryObjectFactory = QueryObjectFactory(
        {"ROW_LIMIT": 1000, "SAMPLES_ROW_LIMIT": 1000}, mocker.MagicMock()
    )
    query: QueryObject = factory.create(
        parent_result_type=ChartDataResultType.FULL,
        datasource_model_instance=datasource,
        columns=columns,
        metrics=["revenue"],
        extras={"time_grain_sqla": "P1M"},
        time_range="2026-01-01 : 2026-02-01",
        filters=[
            {
                "col": "event_time",
                "op": "TEMPORAL_RANGE",
                "val": "2026-01-01 : 2026-02-01",
                "isExtra": True,
            }
        ],
    )
    assert query.granularity is None
    assert query.from_dttm == datetime(2026, 1, 1)
    assert query.to_dttm == datetime(2026, 2, 1)
    assert validate_query_object(query)
    mapped: SemanticQuery = map_query_object(cast(ValidatedQueryObject, query))[0]
    assert [
        (dimension.dimension.id, dimension.grain) for dimension in mapped.dimensions
    ] == [
        ("segment.id", None),
    ]
    assert mapped.filters is not None
    conditions: list[Filter] = [
        condition for condition in mapped.filters if isinstance(condition, Filter)
    ]
    assert len(conditions) == len(mapped.filters) == 2
    assert all(
        isinstance(condition.column, DimensionSelection)
        and condition.column.grain is None
        for condition in conditions
    )
    assert {
        condition.column.dimension.id
        if isinstance(condition.column, DimensionSelection)
        else None
        for condition in conditions
    } == {"date.raw"}
    assert {condition.value for condition in conditions} == {
        datetime(2026, 1, 1),
        datetime(2026, 2, 1),
    }


@pytest.mark.parametrize(
    "declarations",
    [None, 7, "GROUP_LIMIT", ["GROUP_LIMIT"], {SemanticViewFeature.GROUP_LIMIT: True}],
)
def test_group_limit_requires_projected_enum_grant(
    mock_datasource: MagicMock,
    declarations: object,
) -> None:
    """Malformed declarations and strings cannot grant group limiting."""
    mock_datasource.implementation.features = declarations
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=mock_datasource,
        metrics=["total_sales"],
        columns=["category"],
        series_columns=["category"],
        series_limit=10,
    )
    with pytest.raises(
        QueryObjectValidationError, match="Group limit is not supported"
    ):
        validate_query_object(query)


def test_axis_range_matches_the_factory_for_a_categorical_axis(
    app_context: None,
) -> None:
    """The mapper selects the axis range with the factory's arguments.

    It passes on master by design: it guards the shared selection signature.
    """
    from types import SimpleNamespace

    from superset.semantic_layers.mapper import _get_adhoc_filters

    query = QueryObject(
        columns=[
            {
                "columnType": "BASE_AXIS",
                "label": "category",
                "sqlExpression": "category",
            }
        ],
        filters=[{"col": "order_date", "op": "TEMPORAL_RANGE", "val": "Last week"}],
    )
    query.datasource = cast(
        Any,
        SimpleNamespace(
            columns=[
                SimpleNamespace(column_name="order_date", is_dttm=True),
                SimpleNamespace(column_name="category", is_dttm=False),
            ]
        ),
    )
    dimensions = {
        "order_date": Dimension("orders.order_date", "order_date", pa.date32())
    }
    assert (
        _get_adhoc_filters(cast(ValidatedQueryObject, query), dimensions, "order_date")
        == set()
    )


def test_axis_range_matches_the_factory_for_a_temporal_axis(
    app_context: None,
) -> None:
    """The mapper takes the x-axis column's range, not another column's.

    The x-axis label has no filter of its own and another column's range comes
    first: master's rule picks that range, so the axis predicate would survive
    next to the factory's bounds. The factory's arguments (x-axis, column
    types, declined answer) pick the range on the column the axis reads.
    """
    from types import SimpleNamespace

    from superset.semantic_layers.mapper import _get_adhoc_filters

    axis: dict[str, str] = {"label": "day", "sqlExpression": "order_date"}
    query = QueryObject(
        columns=[cast(Any, {"columnType": "BASE_AXIS", **axis})],
        filters=[
            {"col": "ship_date", "op": "TEMPORAL_RANGE", "val": "Last week"},
            {"col": "order_date", "op": "TEMPORAL_RANGE", "val": "Last month"},
        ],
    )
    query.x_axis = cast(Any, {"expressionType": "SQL", **axis})
    query.datasource = cast(
        Any,
        SimpleNamespace(
            columns=[
                SimpleNamespace(column_name="order_date", is_dttm=True),
                SimpleNamespace(column_name="ship_date", is_dttm=True),
            ]
        ),
    )
    dimensions = {
        "order_date": Dimension("orders.order_date", "order_date", pa.date32()),
        "ship_date": Dimension("orders.ship_date", "ship_date", pa.date32()),
    }
    filters = _get_adhoc_filters(
        cast(ValidatedQueryObject, query), dimensions, "order_date"
    )
    assert {
        condition.column.dimension.id
        for condition in filters
        if isinstance(condition, Filter) and condition.column
    } == {"orders.ship_date"}


class ContextView(AbcOnlyView):
    """A view whose metric/dimension context narrows the catalog."""

    def __init__(
        self,
        dimensions: set[Dimension],
        contextual: set[Dimension] | Exception,
    ) -> None:
        super().__init__(dimensions, set())
        self._contextual: set[Dimension] | Exception = contextual

    def get_compatible_dimensions(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Dimension]:
        if isinstance(self._contextual, Exception):
            raise self._contextual
        return self._contextual


def _no_filter_query(
    mocker: MockerFixture, view: SemanticView, val: str | None
) -> ValidatedQueryObject:
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = view
    datasource.fetch_values_predicate = None
    return ValidatedQueryObject(
        datasource=datasource,
        columns=["region"],
        metrics=[],
        filters=[
            {"col": "event_time", "op": FilterOperator.TEMPORAL_RANGE.value, "val": val}
        ],
    )


_REGION: Dimension = Dimension("region", "region", pa.string())


@pytest.mark.parametrize("val", [NO_TIME_RANGE, None, "2026-01-01 : 2026-02-01"])
def test_no_filter_range_on_context_excluded_column(
    mocker: MockerFixture, val: str | None
) -> None:
    """Explore's default "No filter" range is dropped; a real range is refused."""
    event_time: Dimension = Dimension("event_time", "event_time", pa.timestamp("us"))
    query: ValidatedQueryObject = _no_filter_query(
        mocker, ContextView({event_time, _REGION}, {_REGION}), val
    )

    if val not in (NO_TIME_RANGE, None):
        with pytest.raises(
            SemanticQueryInputError,
            match="The filter on 'event_time' can't be combined .* Remove the filter",
        ):
            map_query_object(query)
        return
    result: SemanticQuery
    (result,) = map_query_object(query)
    assert not result.filters


@pytest.mark.parametrize("val", [NO_TIME_RANGE, None, "2026-01-01 : 2026-02-01"])
def test_no_filter_range_needs_no_grain(mocker: MockerFixture, val: str | None) -> None:
    """A "No filter" range constrains nothing, so a REJECT filter needs no grain."""
    event_time: Dimension = Dimension(
        "event_time",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY}),
        allows_default_grain=False,
        omitted_grain=GrainDefault.REJECT,
        ungrained_filter=GrainDefault.REJECT,
    )
    catalog: set[Dimension] = {event_time, _REGION}
    query: ValidatedQueryObject = _no_filter_query(
        mocker, ContextView(catalog, catalog), val
    )

    if val not in (NO_TIME_RANGE, None):
        with pytest.raises(GrainSelectionError, match="explicit time grain"):
            map_query_object(query)
        return
    result: SemanticQuery
    (result,) = map_query_object(query)
    assert not result.filters


def test_compatible_dimension_rejection_is_classified(mocker: MockerFixture) -> None:
    """The context lookup surfaces provider rejections like every query call."""
    query: ValidatedQueryObject = _no_filter_query(
        mocker,
        ContextView({_REGION}, SemanticQueryRejectedError("UNRELATED_FIELDS")),
        NO_TIME_RANGE,
    )

    with pytest.raises(SemanticLayerQueryRejectedError) as excinfo:
        map_query_object(query)
    assert excinfo.value.code == SemanticQueryErrorCode.UNRELATED_FIELDS


def test_query_rejection_logs_code_view_and_provider(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Operators can list refusals by code; the line carries no filter values."""
    datasource: MagicMock = mocker.MagicMock()
    datasource.name = "orders_view"
    datasource.semantic_layer.type = "metricflow"
    query: MagicMock = mocker.MagicMock(name="query-2024-01-31-secret")
    dispatcher: Mock = mocker.Mock(
        side_effect=SemanticQueryRejectedError("UNALIGNED_TIME_RANGE")
    )

    with caplog.at_level("WARNING"), pytest.raises(SemanticLayerQueryRejectedError):
        mapper._dispatch_semantic_query(datasource, dispatcher, query, row_count=True)

    record: LogRecord
    (record,) = [r for r in caplog.records if r.name == mapper.logger.name]
    assert record.levelname == "WARNING"
    assert record.getMessage() == (
        "Semantic query rejected: code=UNALIGNED_TIME_RANGE "
        "view=orders_view provider=metricflow"
    )


def test_missing_range_value_reported_before_grain(mocker: MockerFixture) -> None:
    """A range sent without a value names the missing value, not the grain."""
    event_time: Dimension = Dimension(
        "event_time",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY}),
        allows_default_grain=False,
        omitted_grain=GrainDefault.REJECT,
        ungrained_filter=GrainDefault.REJECT,
    )
    catalog: set[Dimension] = {event_time, _REGION}
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = ContextView(catalog, catalog)
    datasource.fetch_values_predicate = None
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=["region"],
        metrics=[],
        filters=[{"col": "event_time", "op": FilterOperator.TEMPORAL_RANGE.value}],
    )

    with pytest.raises(QueryObjectValidationError, match="Must specify a value"):
        map_query_object(query)


@pytest.mark.parametrize("axis_filtered", [False, True])
def test_offset_query_bounds_the_x_axis_as_the_main_query_does(
    mocker: MockerFixture, axis_filtered: bool
) -> None:
    """An offset query bounds the x-axis only when the main query does.

    Without a time range, a temporal x-axis without a filter of its own is
    unbounded in the main query, so the offset query must not bound it with
    the range of another column's filter; with its own filter, the offset
    query bounds it with that range, shifted.
    """
    from types import SimpleNamespace

    order_date: Dimension = Dimension("order_date", "order_date", pa.timestamp("us"))
    ship_date: Dimension = Dimension("ship_date", "ship_date", pa.timestamp("us"))
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({order_date, ship_date}, set())
    datasource.fetch_values_predicate = None
    datasource.columns = [
        SimpleNamespace(column_name="order_date", is_dttm=True),
        SimpleNamespace(column_name="ship_date", is_dttm=True),
    ]
    ship_range: QueryObjectFilterClause = {
        "col": "ship_date",
        "op": "TEMPORAL_RANGE",
        "val": "2024-01-01 : 2024-02-01",
    }
    axis_range: QueryObjectFilterClause = {
        "col": "order_date",
        "op": "TEMPORAL_RANGE",
        "val": "2024-03-01 : 2024-04-01",
    }
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=[
            {
                "columnType": "BASE_AXIS",
                "isColumnReference": True,
                "sqlExpression": "order_date",
                "label": "order_date",
            }
        ],
        metrics=[],
        filters=[ship_range, axis_range] if axis_filtered else [ship_range],
        time_offsets=["1 week ago"],
    )
    # The query object factory sets the form data x-axis after construction.
    query.x_axis = "order_date"
    _, offset = map_query_object(query)
    axis_bounds = {
        (filter_.operator, filter_.value)
        for filter_ in offset.filters
        if isinstance(filter_, Filter)
        and filter_.column.dimension.name == "order_date"
        and filter_.value in (datetime(2024, 2, 23), datetime(2024, 3, 25))
    }
    assert {
        filter_.column.dimension.name
        for filter_ in offset.filters
        if isinstance(filter_, Filter)
    } == ({"ship_date", "order_date"} if axis_filtered else {"ship_date"})
    assert axis_bounds == (
        {
            (Operator.GREATER_THAN_OR_EQUAL, datetime(2024, 2, 23)),
            (Operator.LESS_THAN, datetime(2024, 3, 25)),
        }
        if axis_filtered
        else set()
    )


def test_mapper_reads_the_column_types_the_query_recorded(
    mocker: MockerFixture,
) -> None:
    """The time comparison reuses the column types read when the query was
    created rather than reading them again: each read of a semantic view's
    columns asks its provider."""
    from types import SimpleNamespace

    from superset.common.utils import time_range_utils

    order_date: Dimension = Dimension("order_date", "order_date", pa.timestamp("us"))
    ship_date: Dimension = Dimension("ship_date", "ship_date", pa.timestamp("us"))
    datasource: MagicMock = mocker.MagicMock()
    datasource.implementation = AbcOnlyView({order_date, ship_date}, set())
    datasource.fetch_values_predicate = None
    datasource.columns = [
        SimpleNamespace(column_name="order_date", is_dttm=True),
        SimpleNamespace(column_name="ship_date", is_dttm=True),
    ]
    column_types_read = mocker.spy(time_range_utils, "get_column_types")
    ship_range: QueryObjectFilterClause = {
        "col": "ship_date",
        "op": "TEMPORAL_RANGE",
        "val": "2024-01-01 : 2024-02-01",
    }
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=[
            {
                "columnType": "BASE_AXIS",
                "isColumnReference": True,
                "sqlExpression": "order_date",
                "label": "order_date",
            }
        ],
        metrics=[],
        filters=[ship_range],
        time_offsets=["1 week ago"],
    )
    query.x_axis = "order_date"
    query.column_types = {"order_date": True, "ship_date": True}
    _, offset = map_query_object(query)
    assert {
        filter_.column.dimension.name
        for filter_ in offset.filters
        if isinstance(filter_, Filter)
    } == {"ship_date"}
    column_types_read.assert_not_called()


@pytest.mark.parametrize(
    "temporal,grains,remedy",
    [
        (
            True,
            frozenset({Grains.MONTH, Grains.DAY}),
            "Choose one of: P1D (Day), P1M (Month).",
        ),
        (False, frozenset(), "Remove the time grain."),
    ],
)
@pytest.mark.parametrize("explicit_column", [False, True])
def test_validate_granularity_names_remedy(
    mocker: MockerFixture,
    temporal: bool,
    grains: frozenset[Grain],
    remedy: str,
    explicit_column: bool,
) -> None:
    """Both chart-data validation refusals reuse the dimension's grain remedy."""
    dimension: Dimension = Dimension(
        "event_time",
        "event_time",
        pa.timestamp("us") if temporal else pa.string(),
        "event_time",
        "Event time",
        grains,
    )
    query: MagicMock = mocker.MagicMock()
    query.granularity = "event_time"
    query.columns = (
        [
            {
                "columnType": "BASE_AXIS",
                "isColumnReference": True,
                "sqlExpression": "event_time",
                "timeGrain": "PT1H",
            }
        ]
        if explicit_column
        else ["event_time"]
    )
    query.extras = {} if explicit_column else {"time_grain_sqla": "PT1H"}
    query.from_dttm = datetime(2026, 1, 1)
    query.to_dttm = datetime(2026, 2, 1)
    with pytest.raises(QueryObjectValidationError, match=re.escape(remedy)):
        _validate_granularity(query, _ViewMetadata(metrics=(), dimensions=(dimension,)))
