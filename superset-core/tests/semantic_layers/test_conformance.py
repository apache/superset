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

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date
from functools import partial
from pathlib import Path
from typing import cast, NoReturn, TYPE_CHECKING

import pyarrow as pa
import pytest
from superset_core.semantic_layers.errors import (
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
    SemanticResultCompletenessError,
    SemanticResultCompletenessReason,
)
from superset_core.semantic_layers.testing import SemanticProviderConformance
from superset_core.semantic_layers.types import (
    AggregationType,
    Dimension,
    DimensionSelection,
    Filter,
    FilterExpression,
    Grain,
    GrainDefault,
    Grains,
    Metric,
    Operator,
    OrderDirection,
    OrFilter,
    PredicateType,
    SemanticQuery,
    SemanticResult,
)
from superset_core.semantic_layers.view import SemanticView, SemanticViewFeature

if TYPE_CHECKING:
    from conformance_provider import Backend, QueryView

pytest_plugins: list[str] = ["superset_core.semantic_layers.testing"]


@pytest.fixture
def backend(semantic_layer_registration: None) -> "Backend":
    """Create independent backend state for each conformance test."""
    from conformance_provider import Backend

    return Backend()


@pytest.fixture
def semantic_view(backend: "Backend") -> "QueryView":
    """Bind the real SDK example view to its controlled backend."""
    from conformance_provider import QueryView

    return QueryView(backend)


@pytest.fixture
def semantic_reloaded_view(backend: "Backend") -> "QueryView":
    """Reconstruct metadata through the provider's public catalog methods."""
    from conformance_provider import QueryView

    return QueryView(backend)


@pytest.fixture
def semantic_query_cases(
    semantic_view: "QueryView",
) -> dict[str, tuple[SemanticQuery, pa.Table]]:
    """Expected answers are independent of the provider's query implementation."""
    category: DimensionSelection = DimensionSelection(
        next(d for d in semantic_view.get_dimensions() if d.name == "category")
    )
    month: DimensionSelection = DimensionSelection(
        next(d for d in semantic_view.get_dimensions() if d.name == "occurred"),
        Grains.MONTH,
    )
    total: Metric = next(m for m in semantic_view.get_metrics() if m.name == "total")
    count: Metric = next(
        m for m in semantic_view.get_metrics() if m.name == "row_count"
    )
    null: Filter = Filter(PredicateType.WHERE, category, Operator.IS_NULL, None)
    membership: Filter = Filter(
        PredicateType.WHERE, category, Operator.IN, frozenset({"A", "B"})
    )
    occurred: DimensionSelection = DimensionSelection(
        next(d for d in semantic_view.get_dimensions() if d.name == "occurred")
    )
    start: Filter = Filter(
        PredicateType.WHERE, occurred, Operator.GREATER_THAN_OR_EQUAL, date(2026, 2, 1)
    )
    cases: dict[str, tuple[SemanticQuery, pa.Table]] = {
        "identity": (
            SemanticQuery(
                [total, count], [category], order=[(total, OrderDirection.ASC)]
            ),
            pa.table(
                {
                    "category": pa.array([None, "A", "B", "C"], type=pa.string()),
                    "total": [4, 7, 8, 10],
                    "row_count": [2, 2, 1, 2],
                }
            ),
        ),
        "grain": (
            SemanticQuery([total], [month], order=[(month, OrderDirection.ASC)]),
            pa.table(
                {
                    "occurred": pa.array(
                        [date(2026, 1, 1), date(2026, 2, 1)], type=pa.date32()
                    ),
                    "total": [9, 20],
                }
            ),
        ),
        "null": (
            SemanticQuery([total], [category], filters={null}),
            pa.table({"category": pa.array([None], type=pa.string()), "total": [4]}),
        ),
        "not_null": (
            SemanticQuery(
                [total],
                [category],
                filters={
                    Filter(PredicateType.WHERE, category, Operator.IS_NOT_NULL, None)
                },
                order=[(total, OrderDirection.ASC)],
            ),
            pa.table({"category": ["A", "B", "C"], "total": [7, 8, 10]}),
        ),
        "or": (
            SemanticQuery(
                [total],
                [category],
                filters={OrFilter(frozenset({null, membership})), start},
                order=[(total, OrderDirection.ASC)],
            ),
            pa.table(
                {
                    "category": pa.array([None, "A", "B"], type=pa.string()),
                    "total": [1, 5, 8],
                }
            ),
        ),
        "order_limit": (
            SemanticQuery(
                [total], [category], order=[(total, OrderDirection.DESC)], limit=1
            ),
            pa.table({"category": ["C"], "total": [10]}),
        ),
    }
    case: str
    operator: Operator
    value: str | frozenset[str]
    categories: list[str | None]
    totals: list[int]
    for case, operator, value, categories, totals in (
        ("or_not_in", Operator.NOT_IN, frozenset({"A", "B"}), [None, "C"], [1, 6]),
        ("or_not_equals", Operator.NOT_EQUALS, "A", [None, "C", "B"], [1, 6, 8]),
        ("or_not_like", Operator.NOT_LIKE, "B%", [None, "A", "C"], [1, 5, 6]),
        ("or_not_ilike", Operator.NOT_ILIKE, "b%", [None, "A", "C"], [1, 5, 6]),
    ):
        cases[case] = (
            SemanticQuery(
                [total],
                [category],
                filters={
                    OrFilter(
                        frozenset(
                            {
                                null,
                                Filter(PredicateType.WHERE, category, operator, value),
                            }
                        )
                    ),
                    start,
                },
                order=[(total, OrderDirection.ASC)],
            ),
            pa.table(
                {"category": pa.array(categories, type=pa.string()), "total": totals}
            ),
        )
    return cases


@pytest.mark.parametrize(
    "case", ["or_not_in", "or_not_equals", "or_not_like", "or_not_ilike"]
)
def test_exclusion_or_results(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    case: str,
) -> None:
    """Exclusion groups retain NULLs while honoring the outer date constraint."""
    SemanticProviderConformance().test_query_outputs(
        case, semantic_view, semantic_query_cases
    )


@pytest.mark.parametrize(
    "mutation",
    ["empty_membership", "wrong_operator", "missing_outer", "missing_null_result"],
)
def test_exclusion_witness_rejects_weak_fixtures(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    """A weaker fixture must fail validation before the provider is called."""
    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["or_not_in"]
    group: OrFilter = next(
        item for item in query.filters or set() if isinstance(item, OrFilter)
    )
    outer: set[FilterExpression] = set(query.filters or set()) - {group}
    selected: Filter = next(
        leaf for leaf in group.filters if leaf.operator == Operator.NOT_IN
    )
    if mutation == "empty_membership":
        group = OrFilter(
            (group.filters - {selected}) | {replace(selected, value=frozenset())}
        )
    elif mutation == "wrong_operator":
        group = OrFilter(
            (group.filters - {selected}) | {replace(selected, operator=Operator.IN)}
        )
    elif mutation == "missing_outer":
        outer = set()
    else:
        expected = expected.slice(1)
    query = replace(query, filters={group, *outer})

    def must_not_execute(query: SemanticQuery) -> NoReturn:
        raise RuntimeError("invalid fixture reached provider execution")

    monkeypatch.setattr(semantic_view, "get_table", must_not_execute)
    with pytest.raises(AssertionError):
        SemanticProviderConformance().test_query_outputs(
            "or_not_in", semantic_view, {"or_not_in": (query, expected)}
        )


@pytest.fixture
def semantic_capability_cases(
    semantic_view: "QueryView",
) -> dict[str, tuple[SemanticQuery, pa.Table]]:
    """ROW_OFFSET must skip the highest group after ordering."""
    category: DimensionSelection = DimensionSelection(
        next(d for d in semantic_view.get_dimensions() if d.name == "category")
    )
    total: Metric = next(m for m in semantic_view.get_metrics() if m.name == "total")
    return {
        "ROW_OFFSET": (
            SemanticQuery(
                [total],
                [category],
                order=[(total, OrderDirection.DESC)],
                limit=1,
                offset=1,
            ),
            pa.table({"category": ["B"], "total": [8]}),
        )
    }


def _error_operation(method: str, kind: str) -> SemanticResult:
    """Drive each actual provider entry point with controlled backend failures."""
    from conformance_provider import Backend, QueryView

    source: Backend = Backend()
    source.fault = kind == "fault"
    if kind in {"incomplete", "unverified"}:
        reason: SemanticResultCompletenessReason = (
            "incomplete" if kind == "incomplete" else "unverified"
        )
        source.completeness = reason
    view: QueryView = QueryView(source)
    dimension: DimensionSelection = DimensionSelection(
        next(d for d in view.get_dimensions() if d.name == "category")
    )
    if kind == "refusal":
        dimension = DimensionSelection(Dimension("invalid", "invalid", pa.string()))
    query: SemanticQuery = SemanticQuery(metrics=[], dimensions=[dimension])
    if method == "get_values":
        return view.get_values(dimension)
    if method == "get_row_count":
        return view.get_row_count(query)
    return view.get_table(query)


@pytest.fixture
def semantic_error_cases(
    semantic_layer_registration: None,
) -> dict[str, Callable[[], SemanticResult]]:
    """The suite checks real methods, not closures that directly raise SDK errors."""
    return {
        f"{method}:{kind}": partial(_error_operation, method, kind)
        for method in ("get_table", "get_values", "get_row_count")
        for kind in ("refusal", "fault", "incomplete", "unverified")
    }


@pytest.fixture
def semantic_make_view(backend: "Backend") -> Callable[[str], SemanticView]:
    """Keep construction in the adapter, independent of pending SDK signatures."""
    from conformance_provider import QueryView

    def make(token: str) -> SemanticView:
        return QueryView(backend, token)

    return make


@pytest.fixture
def semantic_change_catalog(backend: "Backend") -> Callable[[], None]:
    """Each source edit changes the discoverable member selection names."""

    def change() -> None:
        backend.revision += 1

    return change


@pytest.fixture
def semantic_provider_class() -> tuple[str, str]:
    """Import and schema checks run in a clean interpreter."""
    return "example_provider", "ExampleLayer"


@pytest.fixture
def semantic_capped_values(
    semantic_layer_registration: None,
) -> tuple[SemanticView, DimensionSelection, frozenset[object], int]:
    """Four distinct categories, NULL included, behind a ceiling of three."""
    from conformance_provider import Backend, QueryView

    source: Backend = Backend()
    source.cap = 3
    view: QueryView = QueryView(source)
    category: DimensionSelection = DimensionSelection(
        next(d for d in view.get_dimensions() if d.name == "category")
    )
    return view, category, frozenset({None, "A", "B", "C"}), 3


@pytest.fixture
def semantic_capped_table(
    semantic_layer_registration: None,
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
) -> tuple[SemanticView, SemanticQuery, pa.Table, int]:
    """The four-row identity result behind a ceiling of three rows."""
    from conformance_provider import Backend, QueryView

    source: Backend = Backend()
    source.cap = 3
    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["identity"]
    return QueryView(source), query, expected, 3


@pytest.fixture
def semantic_requirement_cases(
    semantic_layer_registration: None,
) -> dict[str, tuple[SemanticView, SemanticQuery, SemanticQueryErrorCode]]:
    """A running total without a time range, over a backend that must not run."""
    from conformance_provider import Backend, CumulativeView

    source: Backend = Backend()
    source.fault = True
    view: CumulativeView = CumulativeView(source)
    running: Metric = next(m for m in view.get_metrics() if m.name == "running_total")
    month: DimensionSelection = DimensionSelection(
        next(d for d in view.get_dimensions() if d.name == "occurred"), Grains.MONTH
    )
    return {
        "running_total": (
            view,
            SemanticQuery([running], [month]),
            SemanticQueryErrorCode.TIME_RANGE_REQUIRED,
        )
    }


class TestExampleConformance(SemanticProviderConformance):
    """Run the reusable SDK suite against the SDK-only example adapter."""


@pytest.mark.parametrize(
    "violation",
    [
        "import flask",
        "open('/conformance-schema-must-not-read')",
        "__import__('socket').create_connection(('localhost', 1))",
        "transport.request('Test', 'GET', 'https://example.test', "
        "budget=RequestBudget(deadline=1.0, max_bytes=1))",
    ],
)
def test_isolation_rejects_caught_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, violation: str
) -> None:
    """A provider swallowing the tripwire exception must still fail its lane."""
    module: Path = tmp_path / "bad_schema_provider.py"
    module.write_text(
        "from superset_core.semantic_layers.config import SemanticCredentialReadiness\n"
        "from superset_core.semantic_layers.transport import "
        "ProviderTransport, RequestBudget\n"
        "class Layer:\n"
        "    @classmethod\n"
        "    def get_configuration_schema(cls, configuration: object = None, *, "
        "transport: ProviderTransport, readiness: SemanticCredentialReadiness) "
        "-> dict[str, object]:\n"
        "        assert readiness is SemanticCredentialReadiness.UNRESOLVED\n"
        "        try:\n"
        f"            {violation}\n"
        "        except (ImportError, AssertionError):\n"
        "            pass\n"
        "        return {}\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    suite: SemanticProviderConformance = SemanticProviderConformance()
    with pytest.raises(AssertionError, match="AssertionError"):
        suite.test_imports_and_static_schema(("bad_schema_provider", "Layer"))


@pytest.mark.parametrize("lane", ["query", "capability"])
def test_multirow_fixture_requires_explicit_order(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    lane: str,
) -> None:
    """The kit must not turn an incidental backend row order into an SDK rule."""
    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["identity"]
    query = replace(query, order=None)
    suite: SemanticProviderConformance = SemanticProviderConformance()
    operation: Callable[[], None]
    if lane == "query":
        operation = partial(
            suite.test_query_outputs,
            "identity",
            semantic_view,
            {"identity": (query, expected)},
        )
    else:
        operation = partial(
            suite.test_advertised_capabilities,
            SemanticViewFeature.ROW_OFFSET,
            semantic_view,
            {"ROW_OFFSET": (replace(query, offset=1, limit=2), expected.slice(1))},
        )
    with pytest.raises(AssertionError, match="explicit order"):
        operation()


@pytest.mark.parametrize("lane", ["query", "capability"])
@pytest.mark.parametrize("variant", ["reordered", "nonnullable"])
def test_query_allows_equivalent_column_layout(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    variant: str,
    lane: str,
    semantic_capability_cases: dict[str, tuple[SemanticQuery, pa.Table]],
) -> None:
    """Column layout and field nullability are not provider obligations."""
    original: Callable[[SemanticQuery], SemanticResult] = semantic_view.get_table

    def get_table(query: SemanticQuery) -> SemanticResult:
        result: SemanticResult = original(query)
        table: pa.Table = result.results
        if variant == "reordered":
            table = table.select(list(reversed(table.column_names)))
        else:
            table = table.cast(
                pa.schema(
                    [
                        field.with_nullable(table.column(field.name).null_count > 0)
                        for field in table.schema
                    ]
                )
            )
        return replace(result, results=table)

    monkeypatch.setattr(semantic_view, "get_table", get_table)
    suite: SemanticProviderConformance = SemanticProviderConformance()
    if lane == "query":
        suite.test_query_outputs("order_limit", semantic_view, semantic_query_cases)
    else:
        suite.test_advertised_capabilities(
            SemanticViewFeature.ROW_OFFSET, semantic_view, semantic_capability_cases
        )


@pytest.mark.parametrize(
    "error_type", [TypeError, AttributeError, NameError, AssertionError, KeyError]
)
def test_fault_lane_rejects_programming_errors(error_type: type[Exception]) -> None:
    """Broken provider/fixture code is not evidence of backend fault handling."""

    def broken_operation() -> SemanticResult:
        raise error_type("broken provider")

    with pytest.raises(AssertionError, match="programming error"):
        SemanticProviderConformance().test_error_categories(
            "get_table", "fault", {"get_table:fault": broken_operation}
        )


@pytest.mark.parametrize(
    "feature",
    [
        SemanticViewFeature.ADHOC_EXPRESSIONS_IN_ORDERBY,
    ],
)
def test_adhoc_capability_requires_expression(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    feature: SemanticViewFeature,
) -> None:
    """A plain query cannot witness an advertised expression capability."""
    semantic_view.features = frozenset({feature})
    with pytest.raises(AssertionError, match="AdhocExpression"):
        SemanticProviderConformance().test_advertised_capabilities(
            feature, semantic_view, {feature.value: semantic_query_cases["order_limit"]}
        )


def test_generation_lane_uses_required_string_tokens(
    backend: "Backend", semantic_change_catalog: Callable[[], None]
) -> None:
    """Conformance must not invent tokenless construction absent from the SDK."""
    from conformance_provider import QueryView

    def make(token: str) -> SemanticView:
        assert isinstance(token, str), "factory requires a string token"
        return QueryView(backend, token)

    SemanticProviderConformance().test_metadata_generation(
        make, semantic_change_catalog
    )


@pytest.mark.parametrize("variant", ["type", "value", "order", "duplicate"])
def test_query_comparison_preserves_typed_ordered_values(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    variant: str,
) -> None:
    """Relaxing layout must still catch corrupt answers and duplicate columns."""
    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["identity"]
    actual: pa.Table = expected
    if variant == "type":
        actual = expected.set_column(
            1, "total", expected.column("total").cast(pa.float64())
        )
    elif variant == "value":
        actual = expected.set_column(1, "total", pa.array([4, 6, 7, 99]))
    elif variant == "order":
        actual = expected.take([3, 2, 1, 0])
    else:
        actual = expected.append_column("total", expected.column("total"))

    def get_table(query: SemanticQuery) -> SemanticResult:
        return SemanticResult(requests=[], results=actual)

    monkeypatch.setattr(semantic_view, "get_table", get_table)
    diagnostic: str = {
        "type": "total: expected",
        "value": "total: expected",
        "order": "category: expected",
        "duplicate": "duplicate result columns",
    }[variant]
    with pytest.raises(AssertionError, match=diagnostic):
        SemanticProviderConformance().test_query_outputs(
            "identity", semantic_view, {"identity": (query, expected)}
        )


@pytest.mark.parametrize("group_first", [False, True])
@pytest.mark.parametrize(
    ("case", "mutation"),
    [
        ("or", mutation)
        for mutation in (
            "drop_parentheses",
            "drop_comparisons",
            "one_in_value",
            "drop_group",
        )
    ]
    + [
        (case, mutation)
        for case in ("or_not_in", "or_not_equals", "or_not_like", "or_not_ilike")
        for mutation in (
            "drop_parentheses",
            "drop_comparisons",
            "drop_null",
            "drop_group",
        )
    ],
)
def test_or_witness_rejects_provider_mutations(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    mutation: str,
    group_first: bool,
) -> None:
    """Real SQLite results expose lost grouping, exclusions, NULLs and IN values."""
    import conformance_provider

    predicate: Callable[[FilterExpression, list[object]], str] = (
        conformance_provider._predicate
    )
    get_table: Callable[[SemanticQuery], SemanticResult] = semantic_view.get_table

    def mutated_predicate(
        expression: FilterExpression, parameters: list[object]
    ) -> str:
        if mutation == "drop_null" and isinstance(expression, OrFilter):
            return predicate(
                next(
                    leaf
                    for leaf in expression.filters
                    if leaf.operator != Operator.IS_NULL
                ),
                parameters,
            )
        if (
            mutation == "one_in_value"
            and isinstance(expression, Filter)
            and expression.operator == Operator.IN
        ):
            assert isinstance(expression.value, frozenset)
            expression = replace(
                expression, value=frozenset({next(iter(expression.value))})
            )
        rendered: str = predicate(expression, parameters)
        if mutation == "drop_parentheses" and isinstance(expression, OrFilter):
            return rendered[1:-1]
        return rendered

    class OrderedFilters(set[FilterExpression]):
        """Exercise both legal orders of the top-level conjunction."""

        def __iter__(self) -> Iterator[FilterExpression]:
            return iter(
                sorted(
                    super().__iter__(),
                    key=lambda item: isinstance(item, OrFilter),
                    reverse=group_first,
                )
            )

    def mutated_table(query: SemanticQuery) -> SemanticResult:
        query = replace(query, filters=OrderedFilters(query.filters or set()))
        if mutation == "drop_group":
            query = replace(
                query,
                filters={
                    item
                    for item in query.filters or set()
                    if not isinstance(item, OrFilter)
                },
            )
        if mutation == "drop_comparisons":
            query = replace(
                query,
                filters={
                    item
                    for item in query.filters or set()
                    if isinstance(item, OrFilter)
                    or item.operator in {Operator.IS_NULL, Operator.IS_NOT_NULL}
                },
            )
        return get_table(query)

    monkeypatch.setattr(conformance_provider, "_predicate", mutated_predicate)
    monkeypatch.setattr(semantic_view, "get_table", mutated_table)
    with pytest.raises(AssertionError, match="expected"):
        SemanticProviderConformance().test_query_outputs(
            case, semantic_view, semantic_query_cases
        )


@pytest.mark.parametrize("include_case", [False, True])
def test_grain_lane_skips_categorical_only_catalog(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    include_case: bool,
) -> None:
    """Categorical providers need neither a fabricated grain nor a grain fixture."""
    dimensions: set[Dimension] = {
        dimension
        for dimension in semantic_view.get_dimensions()
        if dimension.name == "category"
    }

    def categorical_dimensions() -> set[Dimension]:
        return dimensions

    def must_not_execute(query: SemanticQuery) -> SemanticResult:
        raise AssertionError("skipped grain case reached provider execution")

    monkeypatch.setattr(semantic_view, "get_dimensions", categorical_dimensions)
    monkeypatch.setattr(semantic_view, "get_table", must_not_execute)
    cases: dict[str, tuple[SemanticQuery, pa.Table]] = (
        {"grain": semantic_query_cases["identity"]} if include_case else {}
    )
    with pytest.raises(pytest.skip.Exception, match="no grain-bearing dimension"):
        SemanticProviderConformance().test_query_outputs("grain", semantic_view, cases)


def test_adhoc_column_lane_skips_without_an_sdk_shape(
    semantic_view: "QueryView",
) -> None:
    """Advertising a feature cannot require a query that violates SDK typing."""
    semantic_view.features = frozenset({SemanticViewFeature.ADHOC_COLUMN_EXPRESSIONS})
    with pytest.raises(pytest.skip.Exception, match="no SDK query shape yet"):
        SemanticProviderConformance().test_advertised_capabilities(
            SemanticViewFeature.ADHOC_COLUMN_EXPRESSIONS, semantic_view, {}
        )


@pytest.mark.parametrize("mutation", ["empty", "shrunken", "replaced"])
def test_generation_rejects_lost_catalog_members(
    backend: "Backend",
    semantic_change_catalog: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    """A changed catalog must retain existing members as the fixture adds one."""
    from conformance_provider import QueryView

    def make(token: str) -> SemanticView:
        view: QueryView = QueryView(backend, token)
        dimensions: set[Dimension] = view.get_dimensions()
        if backend.revision:

            def broken_dimensions() -> set[Dimension]:
                if mutation == "empty":
                    return set()
                if mutation == "shrunken":
                    return {
                        dimension
                        for dimension in dimensions
                        if dimension.name != "category"
                    }
                return {Dimension("replacement", "replacement", pa.string())}

            monkeypatch.setattr(view, "get_dimensions", broken_dimensions)
            if mutation == "empty":

                def broken_metrics() -> set[Metric]:
                    return set()

                monkeypatch.setattr(view, "get_metrics", broken_metrics)
        return view

    with pytest.raises(AssertionError, match="retain existing members"):
        SemanticProviderConformance().test_metadata_generation(
            make, semantic_change_catalog
        )


@pytest.mark.parametrize(
    ("mutation", "diagnostic"),
    [
        ("no_outer", "outer AND comparison"),
        ("equals", "IN and IS_NULL leaves"),
        ("one_value", "at least two non-NULL values"),
        ("null_value", "at least two non-NULL values"),
    ],
)
def test_or_lane_rejects_non_host_fixture_shapes(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
    diagnostic: str,
) -> None:
    """Fixture validation rejects weak witnesses before provider execution."""
    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["or"]
    group: OrFilter = next(
        item for item in query.filters or set() if isinstance(item, OrFilter)
    )
    outer: set[FilterExpression] = {
        item for item in query.filters or set() if isinstance(item, Filter)
    }
    if mutation == "no_outer":
        outer = set()
    else:
        selected: Filter = next(
            leaf for leaf in group.filters if leaf.operator == Operator.IN
        )
        replacement: Filter
        if mutation == "equals":
            replacement = replace(selected, operator=Operator.EQUALS, value="A")
        else:
            replacement = replace(
                selected,
                value=frozenset({"A"})
                if mutation == "one_value"
                else frozenset({"A", None}),
            )
        group = OrFilter((group.filters - {selected}) | {replacement})
    query = replace(query, filters={group, *outer})

    def must_not_execute(query: SemanticQuery) -> SemanticResult:
        raise AssertionError("invalid fixture reached provider execution")

    monkeypatch.setattr(semantic_view, "get_table", must_not_execute)
    with pytest.raises(AssertionError, match=diagnostic):
        SemanticProviderConformance().test_query_outputs(
            "or", semantic_view, {"or": (query, expected)}
        )


@pytest.mark.parametrize("preferred", [None, "occurred"])
def test_temporal_preference_accepts_optional_name_and_grains(
    semantic_view: "QueryView",
    semantic_reloaded_view: "QueryView",
    preferred: str | None,
) -> None:
    """An optional preference names the unique temporal catalog member."""
    semantic_view.preferred_temporal_dimension = preferred
    semantic_reloaded_view.preferred_temporal_dimension = preferred
    SemanticProviderConformance().test_catalog_identity(
        semantic_view, semantic_reloaded_view
    )


@pytest.mark.parametrize("preferred", ["missing", "category", "private-day", "", 42])
@pytest.mark.parametrize("on_reload", [False, True])
def test_temporal_preference_rejects_invalid_declarations(
    semantic_view: "QueryView",
    semantic_reloaded_view: "QueryView",
    monkeypatch: pytest.MonkeyPatch,
    preferred: object,
    on_reload: bool,
) -> None:
    """Both catalog snapshots must declare an exposed temporal selection name."""
    monkeypatch.setattr(
        semantic_reloaded_view, "preferred_temporal_dimension", preferred
    )
    if not on_reload:
        monkeypatch.setattr(semantic_view, "preferred_temporal_dimension", preferred)
    with pytest.raises(AssertionError, match="preferred_temporal_dimension"):
        SemanticProviderConformance().test_catalog_identity(
            semantic_view, semantic_reloaded_view
        )


def test_temporal_preference_rejects_changed_default_on_equivalent_reload(
    semantic_view: "QueryView", semantic_reloaded_view: "QueryView"
) -> None:
    """Reloading an unchanged catalog must not change its default selection."""
    semantic_view.preferred_temporal_dimension = "occurred"
    with pytest.raises(AssertionError, match="preferred_temporal_dimension"):
        SemanticProviderConformance().test_catalog_identity(
            semantic_view, semantic_reloaded_view
        )


@pytest.mark.parametrize(
    "temporal_type",
    [
        pa.date32(),
        pa.date64(),
        pa.timestamp("us", tz="UTC"),
        pa.time32("s"),
        pa.time64("us"),
    ],
)
def test_temporal_preference_accepts_portable_temporal_types(
    semantic_view: "QueryView",
    semantic_reloaded_view: "QueryView",
    monkeypatch: pytest.MonkeyPatch,
    temporal_type: pa.DataType,
) -> None:
    """Portable temporal eligibility matches the host, not a vendor's base-date rule."""
    dimensions: set[Dimension] = {Dimension("private", "T.DATE", temporal_type)}
    view: SemanticView
    for view in (semantic_view, semantic_reloaded_view):
        view.preferred_temporal_dimension = "T.DATE"
        monkeypatch.setattr(view, "get_dimensions", lambda: dimensions)
    SemanticProviderConformance().test_catalog_identity(
        semantic_view, semantic_reloaded_view
    )


@pytest.mark.parametrize(
    "mutation,operator",
    [
        ("drop_nulls", Operator.NOT_IN),
        ("swap", Operator.IN),
        ("swap", Operator.NOT_IN),
        ("ignore", Operator.IN),
        ("zero_rows", Operator.IN),
        ("wrong_scalar", Operator.IN),
        ("null_count", Operator.IN),
    ],
)
def test_empty_membership_rejects_provider_mutations(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
    operator: Operator,
) -> None:
    """Reject lost NULLs, inverted constants, no-row answers and wrong scalars."""
    import conformance_provider

    predicate: Callable[[FilterExpression, list[object]], str] = (
        conformance_provider._predicate
    )
    get_table: Callable[[SemanticQuery], SemanticResult] = semantic_view.get_table

    def mutated_predicate(
        expression: FilterExpression, parameters: list[object]
    ) -> str:
        if not (isinstance(expression, Filter) and expression.value == frozenset()):
            return predicate(expression, parameters)
        if mutation == "drop_nulls" and expression.operator == Operator.NOT_IN:
            return "category IS NOT NULL"
        if mutation == "swap":
            return "(1 = 1)" if expression.operator == Operator.IN else "(1 = 0)"
        if mutation == "ignore":
            return "(1 = 1)"
        return predicate(expression, parameters)

    def mutated_table(query: SemanticQuery) -> SemanticResult:
        result: SemanticResult = get_table(query)
        if (
            mutation in {"wrong_scalar", "null_count"}
            and not query.dimensions
            and any(
                isinstance(item, Filter)
                and item.operator == Operator.IN
                and item.value == frozenset()
                for item in query.filters or set()
            )
        ):
            column: str = "total" if mutation == "wrong_scalar" else "row_count"
            if column not in result.results.column_names:
                return result
            value: int | None = 0 if mutation == "wrong_scalar" else None
            field: pa.Field = result.results.schema.field(column)
            return replace(
                result,
                results=result.results.set_column(
                    result.results.schema.get_field_index(column),
                    field,
                    pa.array([value], type=field.type),
                ),
            )
        if mutation == "zero_rows" and any(
            isinstance(item, Filter) and item.value == frozenset()
            for item in query.filters or set()
        ):
            return replace(result, results=result.results.slice(0, 0))
        return result

    monkeypatch.setattr(conformance_provider, "_predicate", mutated_predicate)
    monkeypatch.setattr(semantic_view, "get_table", mutated_table)
    with pytest.raises(
        AssertionError,
        match="row_count: a count of no rows is 0"
        if mutation == "null_count"
        else None,
    ):
        SemanticProviderConformance().test_empty_membership(
            operator, semantic_view, semantic_query_cases
        )


@pytest.mark.parametrize("operator", [Operator.IN, Operator.NOT_IN])
def test_or_group_witness_rejects_dropped_empty_leaf(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    operator: Operator,
) -> None:
    """A provider that treats an empty leaf as the opposite constant must fail."""
    import conformance_provider

    predicate: Callable[[FilterExpression, list[object]], str] = (
        conformance_provider._predicate
    )

    def inverted(expression: FilterExpression, parameters: list[object]) -> str:
        if isinstance(expression, Filter) and expression.value == frozenset():
            return "(1 = 1)" if expression.operator == Operator.IN else "(1 = 0)"
        return predicate(expression, parameters)

    monkeypatch.setattr(conformance_provider, "_predicate", inverted)
    with pytest.raises(AssertionError):
        SemanticProviderConformance().test_empty_membership_in_or_group(
            operator, semantic_view, semantic_query_cases
        )


@pytest.mark.parametrize("grain", [None, Grains.DAY, Grains.MONTH])
@pytest.mark.parametrize("selected_temporal", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_temporal_preference_checks_catalog_type(
    semantic_view: "QueryView",
    semantic_reloaded_view: "QueryView",
    monkeypatch: pytest.MonkeyPatch,
    grain: Grain | None,
    selected_temporal: bool,
    reverse: bool,
) -> None:
    """Grain support and catalog order cannot change temporal eligibility."""
    dimensions: list[Dimension] = [
        Dimension(
            "selected",
            "occurred",
            pa.date32() if selected_temporal else pa.string(),
            grains=frozenset({grain}) if grain else frozenset(),
        ),
        Dimension("other", "other", pa.date32()),
    ]
    if reverse:
        dimensions.reverse()
    view: SemanticView
    for view in (semantic_view, semantic_reloaded_view):
        view.preferred_temporal_dimension = "occurred"
        monkeypatch.setattr(view, "get_dimensions", lambda: dimensions)
    if selected_temporal:
        SemanticProviderConformance().test_catalog_identity(
            semantic_view, semantic_reloaded_view
        )
    else:
        with pytest.raises(AssertionError, match="preferred_temporal_dimension"):
            SemanticProviderConformance().test_catalog_identity(
                semantic_view, semantic_reloaded_view
            )


@pytest.mark.parametrize("operand", ["narrowed", "unknown_id", "unsupported_grain"])
def test_query_operands_bind_by_catalog_identity(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    operand: str,
) -> None:
    """Fixture operands bind by name and provider ID, not full equality.

    Selected-metric context can narrow a dimension's capabilities, so a
    narrowed operand is valid; an unknown identity or a grain the catalog does
    not support is not.
    """
    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["grain"]
    selection: DimensionSelection = query.dimensions[0]
    dimension: Dimension = selection.dimension
    grain: Grain | None = selection.grain
    if operand == "narrowed":
        dimension = replace(
            dimension,
            allows_default_grain=False,
            omitted_grain=GrainDefault.REJECT,
            ungrained_filter=GrainDefault.REJECT,
        )
    elif operand == "unknown_id":
        dimension = replace(dimension, id="not-in-catalog")
    else:
        # A caller-widened envelope cannot grant a grain the catalog lacks.
        dimension = replace(dimension, grains=dimension.grains | {Grains.YEAR})
        grain = Grains.YEAR
    bound: DimensionSelection = DimensionSelection(dimension, grain)
    cases: dict[str, tuple[SemanticQuery, pa.Table]] = {
        "grain": (
            replace(
                query,
                dimensions=[bound],
                order=[(bound, direction) for _, direction in query.order or []],
            ),
            expected,
        )
    }
    if operand == "narrowed":
        SemanticProviderConformance().test_query_outputs("grain", semantic_view, cases)
    else:
        with pytest.raises(AssertionError, match="catalog"):
            SemanticProviderConformance().test_query_outputs(
                "grain", semantic_view, cases
            )


@pytest.mark.parametrize(
    "semantics, code, accepted",
    [
        ("range_raw", "UNALIGNED_TIME_RANGE", True),
        ("range_raw", "UNSUPPORTED_QUERY", True),
        ("range_raw", "INVALID_QUERY", False),
        ("equals_bucket", "UNALIGNED_TIME_RANGE", False),
        ("in_bucket", "UNALIGNED_TIME_RANGE", False),
    ],
)
def test_grained_filter_refusal_codes(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    semantics: str,
    code: str,
    accepted: bool,
) -> None:
    """A provider that cannot answer a range off its buckets may say so.

    ``UNALIGNED_TIME_RANGE`` is a valid refusal of a range leaf only; equality
    and membership still compare bucket labels, so it does not excuse them.
    """
    from superset_core.semantic_layers.errors import SemanticQueryRejectedError

    get_table: Callable[[SemanticQuery], SemanticResult] = semantic_view.get_table

    assert not semantic_query_cases["grain"][0].filters

    def refusing(query: SemanticQuery) -> SemanticResult:
        # Refuse only the kit's grained leaf; its native probe is answered.
        if any(
            isinstance(item, Filter)
            and isinstance(item.column, DimensionSelection)
            and item.column.grain is not None
            for item in query.filters or set()
        ):
            raise SemanticQueryRejectedError(code)
        return get_table(query)

    monkeypatch.setattr(semantic_view, "get_table", refusing)
    check: Callable[[], None] = partial(
        SemanticProviderConformance().test_grained_filter_semantics,
        semantics,
        semantic_view,
        semantic_query_cases,
    )
    if accepted:
        check()
    else:
        with pytest.raises(AssertionError, match="may only be refused"):
            check()


@pytest.mark.parametrize("code", ["UNALIGNED_TIME_RANGE", "UNSUPPORTED_QUERY"])
def test_range_raw_native_probe_may_be_refused(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    """A provider that groups natively may still compare ranges only by period.

    Native grouping does not mean raw-precision ranges: a month-only metric can
    group by its native member yet refuse a mid-month native range bound too.
    """
    from superset_core.semantic_layers.errors import SemanticQueryRejectedError

    get_table: Callable[[SemanticQuery], SemanticResult] = semantic_view.get_table

    def refusing(query: SemanticQuery) -> SemanticResult:
        if query.filters:
            raise SemanticQueryRejectedError(code)
        return get_table(query)

    monkeypatch.setattr(semantic_view, "get_table", refusing)
    SemanticProviderConformance().test_grained_filter_semantics(
        "range_raw", semantic_view, semantic_query_cases
    )


def _without_native_selection(
    semantic_view: "QueryView", monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make the query's metrics answer only whole months, so no native probe runs."""
    compatible: Callable[..., set[Dimension]] = semantic_view.get_compatible_dimensions

    def months_only(*args: object) -> set[Dimension]:
        return {
            replace(
                dimension,
                allows_default_grain=False,
                omitted_grain=Grains.MONTH,
                ungrained_filter=Grains.MONTH,
            )
            if dimension.name == "occurred"
            else dimension
            for dimension in compatible(*args)
        }

    monkeypatch.setattr(semantic_view, "get_compatible_dimensions", months_only)


def test_range_raw_without_native_reference_still_compares_raw_values(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A correct provider passes when the kit cannot probe the native member."""
    _without_native_selection(semantic_view, monkeypatch)
    SemanticProviderConformance().test_grained_filter_semantics(
        "range_raw", semantic_view, semantic_query_cases
    )


def test_range_raw_rejects_whole_bucket_retention_without_native_reference(
    semantic_view: "QueryView",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Comparing truncated values keeps the whole first bucket; the kit must fail it."""
    _without_native_selection(semantic_view, monkeypatch)
    get_table: Callable[[SemanticQuery], SemanticResult] = semantic_view.get_table

    def whole_buckets(query: SemanticQuery) -> SemanticResult:
        # Every row is in or after the first bucket, so ignoring a bound inside
        # it is exactly what truncating both sides of ``>=`` would return.
        return get_table(
            replace(
                query,
                filters={
                    item
                    for item in query.filters or set()
                    if not (
                        isinstance(item, Filter)
                        and isinstance(item.column, DimensionSelection)
                        and item.column.grain is not None
                        and item.operator == Operator.GREATER_THAN_OR_EQUAL
                    )
                }
                or None,
            )
        )

    monkeypatch.setattr(semantic_view, "get_table", whole_buckets)
    with pytest.raises(AssertionError, match="range_raw"):
        SemanticProviderConformance().test_grained_filter_semantics(
            "range_raw", semantic_view, semantic_query_cases
        )


def test_late_bound_uses_the_first_bucket_end_when_buckets_are_sparse() -> None:
    """January and March buckets: the bound must fall in January, not February."""
    from superset_core.semantic_layers import testing

    occurred: Dimension = Dimension(
        "private-day", "occurred", pa.date32(), grains=frozenset({Grains.MONTH})
    )
    month: DimensionSelection = DimensionSelection(occurred, Grains.MONTH)
    total: Metric = Metric("total", "total", pa.int64(), definition="SUM(amount)")
    query: SemanticQuery = SemanticQuery([total], [month])
    expected: pa.Table = pa.table(
        {
            "occurred": pa.array(
                [date(2026, 1, 1), date(2026, 3, 1)], type=pa.date32()
            ),
            "total": [9, 20],
        }
    )

    class Truncating:
        """Compares month starts on both sides, so it keeps January whole."""

        def get_table(self, query: SemanticQuery) -> SemanticResult:
            leaf: Filter
            (leaf,) = [
                item for item in query.filters or set() if isinstance(item, Filter)
            ]
            assert isinstance(leaf.value, date)
            bound: date = leaf.value.replace(day=1)
            return SemanticResult(
                requests=[],
                results=expected.filter(
                    pa.array(
                        [
                            start >= bound
                            for start in [date(2026, 1, 1), date(2026, 3, 1)]
                        ]
                    )
                ),
            )

    with pytest.raises(AssertionError, match="range_raw"):
        testing._assert_late_bound_trims_bucket(
            Truncating(),
            query,
            expected,
            month,
            [date(2026, 1, 1), date(2026, 3, 1)],
        )


def _lookup_error(name: str) -> pytest.FixtureLookupError:
    """Build pytest's missing-fixture error without a live fixture request.

    Its constructor reads the fixture stack from a real request, which these
    direct calls do not have; the kit only reads ``argname``.
    """
    error: pytest.FixtureLookupError = pytest.FixtureLookupError.__new__(
        pytest.FixtureLookupError
    )
    error.argname = name
    return error


class _Fixtures:
    """Stand-in for ``pytest.FixtureRequest`` serving only the given fixtures."""

    def __init__(self, **values: object) -> None:
        self.values: dict[str, object] = values

    def getfixturevalue(self, name: str) -> object:
        if name not in self.values:
            raise _lookup_error(name)
        return self.values[name]


def _fixtures(**values: object) -> pytest.FixtureRequest:
    """Adapt the minimal lookup stand-in at the test-only request boundary."""
    return cast(pytest.FixtureRequest, _Fixtures(**values))


@pytest.mark.parametrize(
    "check",
    [
        "test_value_lists_are_not_truncated",
        "test_unbounded_table_is_not_truncated",
        "test_member_requirements_refuse",
    ],
)
def test_opt_in_checks_skip_without_their_fixture(check: str) -> None:
    """Providers that supply no fixture for a new check are not newly failed."""
    suite: SemanticProviderConformance = SemanticProviderConformance()
    arguments: list[object] = (
        ["get_table"] if check == "test_member_requirements_refuse" else []
    )
    with pytest.raises(pytest.skip.Exception, match="not supplied"):
        getattr(suite, check)(*arguments, _fixtures())


def test_opt_in_lookup_keeps_broken_fixture_errors() -> None:
    """A supplied fixture whose own dependency is missing still errors."""

    class Broken:
        def getfixturevalue(self, name: str) -> object:
            raise _lookup_error("backend")

    with pytest.raises(pytest.FixtureLookupError):
        SemanticProviderConformance().test_value_lists_are_not_truncated(
            cast(pytest.FixtureRequest, Broken())
        )


def _capped_view(backend: "Backend", silently: bool) -> "QueryView":
    """A view whose ceiling of three either raises or silently cuts results."""
    from conformance_provider import QueryView

    class Cutting(QueryView):
        def get_table(self, query: SemanticQuery) -> SemanticResult:
            if query.limit is None or query.limit > 3:
                query = replace(query, limit=3)
            return super().get_table(query)

    backend.cap = 3
    return Cutting(backend) if silently else QueryView(backend)


@pytest.mark.parametrize("silently", [False, True])
def test_value_list_check_rejects_silent_truncation(
    backend: "Backend", silently: bool
) -> None:
    """Three of four values with no completeness error fails; raising passes."""
    view: QueryView = _capped_view(backend, silently)
    category: DimensionSelection = DimensionSelection(
        next(d for d in view.get_dimensions() if d.name == "category")
    )
    request: pytest.FixtureRequest = _fixtures(
        semantic_capped_values=(view, category, frozenset({None, "A", "B", "C"}), 3)
    )
    suite: SemanticProviderConformance = SemanticProviderConformance()
    if silently:
        with pytest.raises(AssertionError, match="truncated"):
            suite.test_value_lists_are_not_truncated(request)
    else:
        suite.test_value_lists_are_not_truncated(request)


def test_value_list_check_accepts_the_whole_domain(backend: "Backend") -> None:
    """A provider whose result fits under its ceiling passes without raising."""
    from conformance_provider import QueryView

    view: QueryView = QueryView(backend)
    category: DimensionSelection = DimensionSelection(
        next(d for d in view.get_dimensions() if d.name == "category")
    )
    SemanticProviderConformance().test_value_lists_are_not_truncated(
        _fixtures(
            semantic_capped_values=(
                view,
                category,
                frozenset({None, "A", "B", "C"}),
                3,
            )
        )
    )


@pytest.mark.parametrize("mutation", ["not_above_cap", "no_null", "duplicate"])
def test_value_list_check_rejects_weak_fixtures_and_duplicates(
    backend: "Backend", mutation: str
) -> None:
    """The fixture must exceed the ceiling with NULL; values must be distinct."""
    from conformance_provider import QueryView

    view: QueryView = QueryView(backend)
    category: DimensionSelection = DimensionSelection(
        next(d for d in view.get_dimensions() if d.name == "category")
    )
    expected: frozenset[object] = frozenset({None, "A", "B", "C"})
    cap: int = 3
    if mutation == "not_above_cap":
        cap = 4
    elif mutation == "no_null":
        expected = frozenset({"A", "B", "C", "D"})
    else:

        class Doubling(QueryView):
            def get_values(
                self, dimension: DimensionSelection, filters: set[Filter] | None = None
            ) -> SemanticResult:
                result: SemanticResult = super().get_values(dimension, filters)
                return replace(
                    result, results=pa.concat_tables([result.results, result.results])
                )

        view = Doubling(backend)
    with pytest.raises(AssertionError):
        SemanticProviderConformance().test_value_lists_are_not_truncated(
            _fixtures(semantic_capped_values=(view, category, expected, cap))
        )


@pytest.mark.parametrize("limit", [None, 10])
@pytest.mark.parametrize("silently", [False, True])
def test_unbounded_table_check_rejects_silent_truncation(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    silently: bool,
    limit: int | None,
) -> None:
    """Three of four rows, with no limit or a limit above the cap, fails.

    Raising ``SemanticResultCompletenessError`` passes.
    """
    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["identity"]
    query = replace(query, limit=limit)
    view: QueryView = _capped_view(backend, silently)
    request: pytest.FixtureRequest = _fixtures(
        semantic_capped_table=(view, query, expected, 3)
    )
    suite: SemanticProviderConformance = SemanticProviderConformance()
    if silently:
        with pytest.raises(AssertionError):
            suite.test_unbounded_table_is_not_truncated(request)
    else:
        suite.test_unbounded_table_is_not_truncated(request)


@pytest.mark.parametrize("limit", [None, 10])
@pytest.mark.parametrize(
    "code",
    [
        SemanticQueryErrorCode.RESULT_LIMIT_EXCEEDED,
        SemanticQueryErrorCode.UNSUPPORTED_QUERY,
    ],
)
def test_unbounded_table_check_handles_precount_refusals(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    code: SemanticQueryErrorCode,
    limit: int | None,
) -> None:
    """Only a pre-count ceiling refusal satisfies the capped-table contract."""
    from conformance_provider import QueryView

    class Refusing(QueryView):
        def get_table(self, query: SemanticQuery) -> SemanticResult:
            raise SemanticQueryRejectedError(code)

    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["identity"]
    request: pytest.FixtureRequest = _fixtures(
        semantic_capped_table=(
            Refusing(backend),
            replace(query, limit=limit),
            expected,
            3,
        )
    )
    suite: SemanticProviderConformance = SemanticProviderConformance()
    if code == SemanticQueryErrorCode.RESULT_LIMIT_EXCEEDED:
        suite.test_unbounded_table_is_not_truncated(request)
    else:
        with pytest.raises(SemanticQueryRejectedError) as caught:
            suite.test_unbounded_table_is_not_truncated(request)
        assert caught.value.code == code


@pytest.mark.parametrize("mutation", ["limited", "not_above_cap"])
def test_unbounded_table_check_rejects_weak_fixtures(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    mutation: str,
) -> None:
    """The fixture query must be unlimited and its answer above the ceiling."""
    from conformance_provider import QueryView

    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["identity"]
    cap: int = 3
    if mutation == "limited":
        query = replace(query, limit=2)
    else:
        cap = 4
    with pytest.raises(AssertionError):
        SemanticProviderConformance().test_unbounded_table_is_not_truncated(
            _fixtures(semantic_capped_table=(QueryView(backend), query, expected, cap))
        )


@pytest.mark.parametrize("variant", ["column_name", "wrong_value", "two_rows"])
@pytest.mark.parametrize("case", ["identity", "order_limit"])
def test_row_count_check_rejects_bad_counts(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    variant: str,
    case: str,
) -> None:
    """A COUNT column, an unwindowed total or extra rows fail the count check."""
    from conformance_provider import QueryView

    class Miscounting(QueryView):
        def get_row_count(self, query: SemanticQuery) -> SemanticResult:
            rows: int = super().get_row_count(query).results.column(0)[0].as_py()
            if variant == "column_name":
                return SemanticResult([], pa.table({"COUNT": [rows]}))
            if variant == "wrong_value":
                total: int = (
                    super()
                    .get_row_count(replace(query, limit=None, offset=None))
                    .results.column(0)[0]
                    .as_py()
                )
                # The unrestricted total is the window count only when unlimited.
                if query.limit is None:
                    total += 1
                return SemanticResult([], pa.table({"rowcount": [total]}))
            return SemanticResult([], pa.table({"rowcount": [rows, rows]}))

    with pytest.raises(AssertionError, match="rowcount|row count"):
        SemanticProviderConformance().test_row_count_counts_the_result(
            case, Miscounting(backend), semantic_query_cases
        )


def test_row_count_check_skips_providers_that_refuse_counts(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
) -> None:
    """A provider that does not count says so with UNSUPPORTED_QUERY."""
    from conformance_provider import QueryView

    class NoCounts(QueryView):
        def get_row_count(self, query: SemanticQuery) -> SemanticResult:
            raise SemanticQueryRejectedError(SemanticQueryErrorCode.UNSUPPORTED_QUERY)

    with pytest.raises(pytest.skip.Exception, match="UNSUPPORTED_QUERY"):
        SemanticProviderConformance().test_row_count_counts_the_result(
            "identity", NoCounts(backend), semantic_query_cases
        )


@pytest.mark.parametrize(
    "variant, message",
    [
        ("duplicate_buckets", "repeats a bucket"),
        ("extra_column", "expected columns"),
        ("wrong_type", "reads timestamp"),
        ("refused", "refused as UNSUPPORTED_QUERY"),
    ],
)
def test_declared_grain_check_rejects_bad_decoding(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    variant: str,
    message: str,
) -> None:
    """Every declared grain must decode one distinct bucket column."""
    from conformance_provider import QueryView

    class Misdecoding(QueryView):
        def get_table(self, query: SemanticQuery) -> SemanticResult:
            quarter: bool = any(d.grain == Grains.QUARTER for d in query.dimensions)
            if not quarter:
                return super().get_table(query)
            if variant == "refused":
                raise SemanticQueryRejectedError(
                    SemanticQueryErrorCode.UNSUPPORTED_QUERY
                )
            month: list[DimensionSelection] = [
                replace(d, grain=Grains.MONTH) if d.grain else d
                for d in query.dimensions
            ]
            result: pa.Table = (
                super().get_table(replace(query, dimensions=month, order=None)).results
            )
            index: int = result.column_names.index("occurred")
            if variant == "duplicate_buckets":
                return SemanticResult(
                    [],
                    result.set_column(
                        index,
                        "occurred",
                        pa.array([date(2026, 1, 1)] * result.num_rows, pa.date32()),
                    ),
                )
            if variant == "wrong_type":
                return SemanticResult(
                    [],
                    result.set_column(
                        index,
                        "occurred",
                        result.column("occurred").cast(pa.timestamp("s")),
                    ),
                )
            return SemanticResult(
                [],
                result.append_column("occurred__month", result.column("occurred")),
            )

    with pytest.raises(AssertionError, match=message):
        SemanticProviderConformance().test_declared_grains_decode(
            Misdecoding(backend), semantic_query_cases
        )


def test_declared_grain_check_skips_empty_context_grains(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
) -> None:
    """A compatible member with no declared grains is unverified."""
    from conformance_provider import QueryView

    class NoGrains(QueryView):
        def get_compatible_dimensions(
            self, metrics: set[Metric], dimensions: set[DimensionSelection]
        ) -> set[Dimension]:
            return {
                replace(dimension, grains=frozenset())
                for dimension in super().get_compatible_dimensions(metrics, dimensions)
            }

        def get_table(self, query: SemanticQuery) -> SemanticResult:
            raise AssertionError("no declared grain should reach execution")

    with pytest.raises(pytest.skip.Exception, match="declares none in context"):
        SemanticProviderConformance().test_declared_grains_decode(
            NoGrains(backend), semantic_query_cases
        )


def test_declared_grain_check_accepts_equal_order_keys(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
) -> None:
    """An order key equal to, but not the same object as, the grouping passes.

    The regrained query must not keep ordering by the fixture's old grain.
    """
    from conformance_provider import QueryView

    class Strict(QueryView):
        def get_table(self, query: SemanticQuery) -> SemanticResult:
            if any(
                member not in [*query.dimensions, *query.metrics]
                for member, _ in query.order or []
            ):
                raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_QUERY)
            return super().get_table(query)

    query: SemanticQuery
    expected: pa.Table
    query, expected = semantic_query_cases["grain"]
    month: DimensionSelection = query.dimensions[0]
    copy: DimensionSelection = DimensionSelection(month.dimension, month.grain)
    assert copy == month
    assert copy is not month
    SemanticProviderConformance().test_declared_grains_decode(
        Strict(backend),
        {"grain": (replace(query, order=[(copy, OrderDirection.ASC)]), expected)},
    )


@pytest.mark.parametrize("stage", ["where_on_member", "having"])
def test_declared_grain_check_skips_totals_for_selective_filters(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    stage: str,
) -> None:
    """Filters that select per grain exempt the grand-total comparison."""
    from superset_core.semantic_layers import testing

    query: SemanticQuery = semantic_query_cases["grain"][0]
    target: DimensionSelection = query.dimensions[0]
    total: Metric = query.metrics[0]
    leaf: Filter = (
        Filter(
            PredicateType.WHERE,
            DimensionSelection(target.dimension),
            Operator.GREATER_THAN_OR_EQUAL,
            date(2026, 2, 1),
        )
        if stage == "where_on_member"
        else Filter(PredicateType.HAVING, total, Operator.GREATER_THAN, 10)
    )
    assert not testing._keeps_totals({leaf}, target)
    category: DimensionSelection = DimensionSelection(
        Dimension("private-category", "category", pa.string())
    )
    other: Filter = Filter(PredicateType.WHERE, category, Operator.IS_NOT_NULL, None)
    assert testing._keeps_totals({other}, target)


@pytest.mark.parametrize(
    "dtype, fixture_values, actual_values, wrong",
    [
        (pa.float64(), [0.1, 0.2, 0.3], [0.6], [0.7]),
        (pa.float32(), [0.1, 0.2, 0.3], [0.6], [0.7]),
        (pa.float64(), [0.1, 0.2, -0.3], [0.0], [0.1]),
        (pa.float64(), [0.0], [0.1, 0.2, -0.3, 0.25, -0.25], [0.1]),
        (pa.float64(), [1e308, -1e308], [0.0], [1e308]),
    ],
)
def test_declared_grain_check_tolerates_float_summation_order(
    dtype: pa.DataType,
    fixture_values: list[float],
    actual_values: list[float],
    wrong: list[float],
) -> None:
    """Float totals regrouped in another order compare within precision."""
    from superset_core.semantic_layers import testing

    total: Metric = Metric(
        "total", "total", dtype, "SUM(x)", aggregation=AggregationType.SUM
    )
    fixture: pa.Table = pa.table({"total": pa.array(fixture_values, dtype)})
    testing._assert_additive_totals(
        "float", [total], pa.table({"total": pa.array(actual_values, dtype)}), fixture
    )
    with pytest.raises(AssertionError, match="total"):
        testing._assert_additive_totals(
            "float", [total], pa.table({"total": pa.array(wrong, dtype)}), fixture
        )


@pytest.mark.parametrize("refused", ["some", "all"])
@pytest.mark.parametrize("precount", [False, True])
def test_declared_grain_check_reports_unverified_grains(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
    refused: str,
    precount: bool,
) -> None:
    """Budget refusals warn, and skip the check when no grain was verified."""
    from conformance_provider import QueryView

    class Budgeted(QueryView):
        def get_table(self, query: SemanticQuery) -> SemanticResult:
            grains: set[Grain] = {Grains.QUARTER}
            if refused == "all":
                grains.add(Grains.MONTH)
            if any(d.grain in grains for d in query.dimensions):
                if precount:
                    raise SemanticQueryRejectedError(
                        SemanticQueryErrorCode.RESULT_LIMIT_EXCEEDED
                    )
                raise SemanticResultCompletenessError("unverified")
            return super().get_table(query)

    suite: SemanticProviderConformance = SemanticProviderConformance()
    if refused == "all":
        with pytest.raises(pytest.skip.Exception, match="unverified at"):
            suite.test_declared_grains_decode(Budgeted(backend), semantic_query_cases)
    else:
        with pytest.warns(UserWarning, match="unverified at Quarter"):
            suite.test_declared_grains_decode(Budgeted(backend), semantic_query_cases)


def test_declared_grain_check_compares_additive_totals(
    backend: "Backend",
    semantic_query_cases: dict[str, tuple[SemanticQuery, pa.Table]],
) -> None:
    """Re-bucketing an additive metric must not change its grand total."""
    from conformance_provider import QueryView

    class Dropping(QueryView):
        def get_table(self, query: SemanticQuery) -> SemanticResult:
            if any(d.grain == Grains.QUARTER for d in query.dimensions):
                query = replace(
                    query,
                    filters={
                        Filter(
                            PredicateType.WHERE,
                            DimensionSelection(
                                next(
                                    d
                                    for d in self.get_dimensions()
                                    if d.name == "occurred"
                                )
                            ),
                            Operator.GREATER_THAN_OR_EQUAL,
                            date(2026, 2, 1),
                        )
                    },
                )
            return super().get_table(query)

    with pytest.raises(AssertionError, match="total"):
        SemanticProviderConformance().test_declared_grains_decode(
            Dropping(backend), semantic_query_cases
        )


@pytest.mark.parametrize("variant", ["permissive", "unstable"])
def test_selection_identity_check_rejects_unenforced_versions(
    backend: "Backend", variant: str
) -> None:
    """A declared version must refuse other versions and survive reloads."""
    from conformance_provider import QueryView

    class Permissive(QueryView):
        def validate_selection_version(self, version: object) -> None:
            return None

    class Renamed(QueryView):
        selection_identity_version: str | None = "example-v2"

    view: QueryView = (
        Permissive(backend) if variant == "permissive" else QueryView(backend)
    )
    reloaded: QueryView = Renamed(backend) if variant == "unstable" else view
    with pytest.raises(AssertionError, match="selection_identity_version"):
        SemanticProviderConformance().test_selection_identity_version(view, reloaded)


def test_selection_identity_check_skips_undeclared_versions(
    backend: "Backend",
) -> None:
    """Views without a declared version are not checked."""
    from conformance_provider import QueryView

    class Unversioned(QueryView):
        selection_identity_version: str | None = None

    view: QueryView = Unversioned(backend)
    with pytest.raises(pytest.skip.Exception, match="selection_identity_version"):
        SemanticProviderConformance().test_selection_identity_version(view, view)


@pytest.mark.parametrize("method", ["get_table", "get_row_count"])
@pytest.mark.parametrize("variant", ["runs", "wrong_code", "not_a_requirement"])
def test_requirement_check_rejects_unbounded_execution(
    semantic_requirement_cases: dict[
        str, tuple[SemanticView, SemanticQuery, SemanticQueryErrorCode]
    ],
    method: str,
    variant: str,
) -> None:
    """Running the query, or refusing with another code, fails the check."""
    from conformance_provider import Backend, CumulativeView, QueryView

    view: SemanticView
    query: SemanticQuery
    code: SemanticQueryErrorCode
    view, query, code = semantic_requirement_cases["running_total"]
    if variant == "runs":

        class Unbounded(CumulativeView):
            def get_table(self, query: SemanticQuery) -> SemanticResult:
                return QueryView.get_table(
                    self,
                    replace(
                        query,
                        metrics=[m for m in self.get_metrics() if m.name == "total"],
                    ),
                )

        view = Unbounded(Backend())
    elif variant == "wrong_code":

        class Miscoded(CumulativeView):
            def get_table(self, query: SemanticQuery) -> SemanticResult:
                raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_QUERY)

        view = Miscoded(Backend())
    else:
        code = SemanticQueryErrorCode.INVALID_FILTER
    with pytest.raises(AssertionError):
        SemanticProviderConformance().test_member_requirements_refuse(
            method,
            _fixtures(
                semantic_requirement_cases={"running_total": (view, query, code)}
            ),
        )
