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

"""Opt-in pytest support for provider tests without a Superset application.

Load before test collection with ``pytest -p superset_core.semantic_layers.testing``.
Install ``apache-superset-core[testing]`` for pytest support; importing the
provider SDK itself does not require pytest.

A conformance pass is not an accuracy pass. The suite checks that a provider
keeps the SDK contract on the data its own fixtures supply; expected answers
come from those fixtures, never from the provider under test, and the suite
cannot tell whether a live backend computes the right numbers.
"""

import math
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, timedelta
from itertools import count
from typing import Any, NoReturn, Protocol, TypeAlias, TypeVar
from unittest.mock import create_autospec, MagicMock

import isodate
import pyarrow as pa
import pyarrow.compute as pc
import pytest
from pydantic import BaseModel

from superset_core.semantic_layers import decorators
from superset_core.semantic_layers.config import SemanticCredentialReadiness
from superset_core.semantic_layers.errors import (
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
    SemanticResultCompletenessError,
)
from superset_core.semantic_layers.layer import SemanticLayer
from superset_core.semantic_layers.transport import ProviderTransport
from superset_core.semantic_layers.types import (
    AdhocExpression,
    AggregationType,
    catalog_selection,
    Dimension,
    DimensionSelection,
    Filter,
    FilterExpression,
    Grain,
    GrainDefault,
    Metric,
    Operator,
    OrFilter,
    PredicateType,
    SemanticQuery,
    SemanticResult,
)
from superset_core.semantic_layers.view import SemanticView, SemanticViewFeature

_T = TypeVar("_T")


class _TableSource(Protocol):
    """The part of a view the range-bound checks call."""

    def get_table(self, query: SemanticQuery) -> SemanticResult: ...


_DimensionContract: TypeAlias = tuple[
    str, frozenset[Grain], bool, Grain | GrainDefault, Grain | GrainDefault
]
_Catalog: TypeAlias = tuple[set[str], set[_DimensionContract]]
# Valid refusals of a range leaf a provider cannot compare raw.
_RANGE_REFUSALS: frozenset[SemanticQueryErrorCode] = frozenset(
    {
        SemanticQueryErrorCode.UNSUPPORTED_QUERY,
        SemanticQueryErrorCode.UNALIGNED_TIME_RANGE,
    }
)


def _registration(
    id: str,
    name: str,
    description: str | None = None,
    short_name: str | None = None,
    logo: str | None = None,
) -> Callable[[_T], _T]:
    """Set display metadata without registering the class with any host.

    ``logo`` is accepted but neither validated nor resolved, so ``logo_url`` is
    always ``None`` here: resolving it needs a host. Unlike the host, this stub
    rejects unknown arguments, so provider tests catch misspelled ones.
    """

    def decorate(provider: _T) -> _T:
        # The decorator adds metadata; the input type need not declare it.
        setattr(provider, "name", name)  # noqa: B010
        setattr(provider, "description", description)  # noqa: B010
        # Match the host: blank or non-text short names are dropped.
        cleaned: str = short_name.strip() if isinstance(short_name, str) else ""
        setattr(provider, "short_name", cleaned or None)  # noqa: B010
        setattr(provider, "logo_url", None)  # noqa: B010
        return provider

    return decorate


@pytest.fixture
def semantic_layer_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Allow provider imports during a test without initializing a host.

    Request this fixture before importing modules that use ``@semantic_layer``;
    top-level provider imports in test modules run before fixtures. The fixture
    replaces only the SDK decorator, and pytest restores it after the test.
    Decorated classes retain their assigned name and description, as in the host.
    Already-imported aliases are not patched. It does not emulate registration,
    namespacing, duplicate detection or extension lifecycle. Test those in a host
    integration lane. Use in isolated provider test processes, not a live host.
    """
    monkeypatch.setattr(decorators, "semantic_layer", _registration)


# Keep test data and provider construction in the provider's own fixtures. This
# suite consumes the real SDK types rather than a copy of a factory signature.
class SemanticProviderConformance:
    """Subclass in a ``Test...`` class and supply the documented provider fixtures.

    Query fixtures seed discriminating data and provide independent expected
    Arrow tables for identity, grain, NULL, grouped OR, and order-before-limit.
    Empty IN/NOT IN cases are derived from the identity fixture.
    Error fixtures call real provider methods against controlled backend outcomes.
    See the provider author guide for every fixture and the limits of this suite.
    """

    def test_catalog_identity(
        self, semantic_view: SemanticView, semantic_reloaded_view: SemanticView
    ) -> None:
        """Stable selections survive reloads without ambiguous catalog members."""
        assert semantic_view.uid()
        assert semantic_view.uid() == semantic_reloaded_view.uid()
        assert _catalog(semantic_view) == _catalog(semantic_reloaded_view)
        view: SemanticView
        for view in (semantic_view, semantic_reloaded_view):
            preferred: str | None = view.preferred_temporal_dimension
            if preferred is not None:
                assert isinstance(preferred, str), (
                    "preferred_temporal_dimension must be a string or None"
                )
                selected: Dimension | None = next(
                    (
                        dimension
                        for dimension in view.get_dimensions()
                        if dimension.name == preferred
                    ),
                    None,
                )
                assert selected is not None, (
                    "preferred_temporal_dimension must name an exposed dimension"
                )
                assert (
                    pa.types.is_date(selected.type)
                    or pa.types.is_timestamp(selected.type)
                    or pa.types.is_time(selected.type)
                ), (
                    "preferred_temporal_dimension must name "
                    "an exposed temporal dimension selected by the host"
                )
        assert (
            semantic_view.preferred_temporal_dimension
            == semantic_reloaded_view.preferred_temporal_dimension
        ), "preferred_temporal_dimension must remain stable on equivalent reload"

    @pytest.mark.parametrize(
        "case",
        [
            "identity",
            "grain",
            "null",
            "not_null",
            "or",
            "or_not_in",
            "or_not_equals",
            "or_not_like",
            "or_not_ilike",
            "order_limit",
        ],
    )
    def test_query_outputs(
        self,
        case: str,
        semantic_view: SemanticView,
        semantic_query_cases: Mapping[str, tuple[SemanticQuery, pa.Table]],
    ) -> None:
        """Compare executed results, including column names and row order."""
        if case == "grain" and not any(
            dimension.grains for dimension in semantic_view.get_dimensions()
        ):
            pytest.skip("grain: catalog declares no grain-bearing dimension")
        query: SemanticQuery
        expected: pa.Table
        query, expected = semantic_query_cases[case]
        assert expected.num_rows > 0, (
            f"{case} must distinguish a correct result from no data"
        )
        assert query.order or expected.num_rows == 1, (
            f"{case}: multi-row fixtures need explicit order"
        )
        catalog: set[Dimension] = semantic_view.get_dimensions()
        selection: DimensionSelection
        for selection in query.dimensions:
            # Bind by name and provider ID: context support may be narrower.
            try:
                bound: DimensionSelection = catalog_selection(selection, catalog)
            except SemanticQueryRejectedError:
                raise AssertionError(
                    f"{case}: {selection.name} is not a catalog member at its grain"
                ) from None
            _assert_calendar_type(bound, expected)
        assert set(query.metrics) <= semantic_view.get_metrics()
        if case == "grain":
            assert any(dimension.grain is not None for dimension in query.dimensions)
        elif case in {"null", "not_null"}:
            operator: Operator = (
                Operator.IS_NULL if case == "null" else Operator.IS_NOT_NULL
            )
            assert any(
                isinstance(item, Filter) and item.operator == operator
                for item in query.filters or set()
            )
        elif case == "or":
            _assert_normalized_or_witness(query)
        elif case in {"or_not_in", "or_not_equals", "or_not_like", "or_not_ilike"}:
            exclusion: Operator = {
                "or_not_in": Operator.NOT_IN,
                "or_not_equals": Operator.NOT_EQUALS,
                "or_not_like": Operator.NOT_LIKE,
                "or_not_ilike": Operator.NOT_ILIKE,
            }[case]
            _assert_normalized_or_witness(query, exclusion)
            group: OrFilter = next(
                item for item in query.filters or set() if isinstance(item, OrFilter)
            )
            member: DimensionSelection | Metric | None = next(
                iter(group.filters)
            ).column
            assert member is not None, "exclusion fixture requires a member"
            assert member in query.dimensions, (
                "exclusion fixture must group by the filtered dimension"
            )
            assert 0 < expected.column(member.name).null_count < expected.num_rows, (
                "exclusion fixture must retain NULL and non-NULL groups"
            )
        elif case == "order_limit":
            assert query.order
            assert query.limit is not None
            assert query.limit > 0
            full: SemanticResult = semantic_view.get_table(
                replace(query, limit=None, offset=None)
            )
            assert full.results.num_rows > query.limit, "seed more rows than the limit"
            _assert_result_equal(
                full.results.slice(query.offset or 0, query.limit), expected
            )
        result: SemanticResult = semantic_view.get_table(query)
        _assert_result_equal(result.results, expected)
        assert set(result.results.column_names) == {
            d.name for d in query.dimensions
        } | {m.name for m in query.metrics}

    @pytest.mark.parametrize(
        "forgery", ["widened_grain", "forged_native", "narrowed_out"]
    )
    def test_refuses_forged_grain(
        self,
        forgery: str,
        semantic_view: SemanticView,
        semantic_query_cases: Mapping[str, tuple[SemanticQuery, pa.Table]],
    ) -> None:
        """A caller-widened capability is not authority: re-bind to the catalog.

        ``narrowed_out`` selects a grain the catalog declares but the query's
        metrics do not support, so grouping must bind against narrowed context.
        """
        if "grain" not in semantic_query_cases:
            pytest.skip("grain: no grain fixture")
        query: SemanticQuery = semantic_query_cases["grain"][0]
        target: DimensionSelection | None = next(
            (selection for selection in query.dimensions if selection.grain), None
        )
        if target is None:
            pytest.skip("grain: fixture selects no grained dimension")
        assert target is not None  # pytest.skip raises; narrows for type checkers
        catalog: Dimension | None = next(
            (
                dimension
                for dimension in semantic_view.get_dimensions()
                if dimension.name == target.name
            ),
            None,
        )
        assert catalog is not None, f"{target.name} is not a catalog member"
        forged: DimensionSelection
        if forgery == "widened_grain":
            # A valid duration the catalog does not declare for this member.
            extra: Grain = next(
                grain
                for grain in (Grain("Forged", f"P{days}D") for days in count(13))
                if grain not in catalog.grains
            )
            forged = DimensionSelection(
                replace(target.dimension, grains=target.dimension.grains | {extra}),
                extra,
            )
        elif forgery == "forged_native":
            if catalog.allows_default_grain:
                pytest.skip("forged_native: the dimension allows native grouping")
            forged = DimensionSelection(
                replace(target.dimension, allows_default_grain=True)
            )
        else:
            context: Dimension | None = next(
                (
                    dimension
                    for dimension in semantic_view.get_compatible_dimensions(
                        set(query.metrics), set()
                    )
                    if dimension.name == target.name
                ),
                None,
            )
            assert context is not None, f"{target.name} is not compatible"
            excluded: list[Grain] = sorted(
                catalog.grains - context.grains, key=lambda grain: grain.representation
            )
            if not excluded:
                pytest.skip("narrowed_out: the metrics narrow out no grain")
            forged = DimensionSelection(catalog, excluded[0])
        forged_query: SemanticQuery = replace(
            query,
            dimensions=[
                forged if selection is target else selection
                for selection in query.dimensions
            ],
            order=None,
            limit=None,
            offset=None,
            group_limit=None,
        )
        with pytest.raises(SemanticQueryRejectedError):
            semantic_view.get_table(forged_query)
        with pytest.raises(SemanticQueryRejectedError):
            semantic_view.get_row_count(forged_query)

    @pytest.mark.parametrize("semantics", ["range_raw", "equals_bucket", "in_bucket"])
    def test_grained_filter_semantics(
        self,
        semantics: str,
        semantic_view: SemanticView,
        semantic_query_cases: Mapping[str, tuple[SemanticQuery, pa.Table]],
    ) -> None:
        """Grained ranges compare raw values; grained equality compares buckets.

        Derived from the ``grain`` case, filtering its grained temporal member at
        the grouping grain. ``range_raw`` adds a ``>=`` bound inside the first
        bucket. Where the member allows native selection, the bound is the
        bucket's second distinct native value and the grained result must equal
        the same bound on the native leaf: comparing bucket starts with the
        bound drops the first bucket, truncating both sides keeps it whole.
        Without a native reference, calendars skip the range check because
        their period end cannot be inferred. For standard grains without a
        reference the bound is one second (one day for DATE members) after the
        bucket starts and the bucket must survive, and a second bound in the
        bucket's last second (last day) must drop or change the bucket, which
        keeping it whole would not. Later buckets must be unchanged either way.
        ``equals_bucket`` keeps the first bucket and ``in_bucket`` a strict
        subset of buckets. The grain fixture's first bucket must hold at least
        two distinct native values, after its first second (first day), and
        rows before its last second (last day) whose removal changes its
        metrics. A provider that cannot render a leaf with these
        semantics may refuse it with ``UNSUPPORTED_QUERY``; a range leaf also
        with ``UNALIGNED_TIME_RANGE`` (its bound falls inside a bucket).
        """
        if "grain" not in semantic_query_cases:
            pytest.skip("grain: no grain fixture")
        query: SemanticQuery
        expected: pa.Table
        query, expected = semantic_query_cases["grain"]
        target: DimensionSelection | None = next(
            (
                selection
                for selection in query.dimensions
                if selection.grain
                and (
                    pa.types.is_date(selection.type)
                    or pa.types.is_timestamp(selection.type)
                )
            ),
            None,
        )
        if target is None:
            pytest.skip("grain: fixture selects no grained temporal dimension")
        assert target is not None  # pytest.skip raises; narrows for type checkers
        assert query.limit is None, "grained filter cases need an unlimited fixture"
        assert query.offset is None, "grained filter cases need an unpaged fixture"
        assert query.group_limit is None, (
            "grained filter cases need a grain fixture without a group limit"
        )
        # DATE and TIMESTAMP columns read back as date and datetime values.
        buckets: list[date | None] = expected.column(target.name).to_pylist()
        starts: list[date] = sorted({value for value in buckets if value is not None})
        if len(starts) < 2:
            pytest.skip("grained filter: grain fixture has fewer than two buckets")
        first: date = starts[0]
        catalog: Dimension = next(
            dimension
            for dimension in semantic_view.get_dimensions()
            if dimension.name == target.name
        )
        leaf: Filter
        keep: set[date]
        native: SemanticResult | None = None
        if semantics == "range_raw":
            bound: date | None
            bound, native = _splitting_bound(
                semantic_view, query, target, catalog, starts
            )
            if bound is None or (
                native is None and target.grain and target.grain.kind == "calendar"
            ):
                pytest.skip("range_raw: no finer bound or no calendar native reference")
            assert bound is not None  # pytest.skip raises; narrows for type checkers
            leaf = Filter(
                PredicateType.WHERE, target, Operator.GREATER_THAN_OR_EQUAL, bound
            )
            keep = set(starts[1:])
        elif semantics == "equals_bucket":
            leaf = Filter(PredicateType.WHERE, target, Operator.EQUALS, first)
            keep = {first}
        else:
            # Every other bucket from the second: a strict subset, never all.
            keep = set(starts[1::2])
            leaf = Filter(PredicateType.WHERE, target, Operator.IN, frozenset(keep))
        try:
            actual: pa.Table = semantic_view.get_table(
                replace(query, filters={*(query.filters or set()), leaf})
            ).results
        except SemanticQueryRejectedError as error:
            code: SemanticQueryErrorCode = error.code
            allowed: frozenset[SemanticQueryErrorCode] = (
                _RANGE_REFUSALS
                if semantics == "range_raw"
                else frozenset({SemanticQueryErrorCode.UNSUPPORTED_QUERY})
            )
            assert code in allowed, (
                f"{semantics}: a valid grained filter may only be refused as "
                f"{' or '.join(sorted(item.value for item in allowed))}, got {code}"
            )
            return
        mask: list[bool] = [value in keep for value in buckets]
        if semantics != "range_raw":
            _assert_result_equal(actual, expected.filter(pa.array(mask)))
            return
        values: list[date | None] = actual.column(target.name).to_pylist()
        _assert_result_equal(
            actual.filter(pa.array([value != first for value in values])),
            expected.filter(pa.array(mask)),
        )
        assert first in values, (
            "range_raw: the first bucket vanished, so the range leaf compared "
            "bucket starts with the bound instead of raw values"
        )
        if native is not None:
            # Equal to the raw leaf: comparing buckets would keep the whole bucket.
            _assert_result_equal(actual, native.results)
        else:
            _assert_late_bound_trims_bucket(
                semantic_view, query, expected, target, starts
            )

    def test_grain_defaults_consistent(self, semantic_view: SemanticView) -> None:
        """Declared defaults stay inside each member's grains, also when narrowed.

        Narrowed by each metric in turn, a dimension may drop grains or native
        selection but never add them, and its defaults must still be selectable.
        """
        catalog: dict[str, Dimension] = {
            dimension.name: dimension for dimension in semantic_view.get_dimensions()
        }
        dimension: Dimension
        for dimension in catalog.values():
            try:
                replace(dimension)  # re-runs the declared-envelope validation
            except ValueError as error:
                raise AssertionError(f"{dimension.name}: {error}") from None
        metric: Metric
        for metric in semantic_view.get_metrics():
            for dimension in semantic_view.get_compatible_dimensions({metric}, set()):
                where: str = f"{dimension.name} narrowed by {metric.name}"
                declared: Dimension | None = catalog.get(dimension.name)
                assert declared is not None, f"{where} is not a catalog member"
                assert dimension.id == declared.id, f"{where}: changes its id"
                assert dimension.grains <= declared.grains, (
                    f"{where}: grains widen the catalog"
                )
                assert declared.allows_default_grain or not (
                    dimension.allows_default_grain
                ), f"{where}: widens native selection"
                try:
                    replace(dimension)
                except ValueError as error:
                    raise AssertionError(f"{where}: {error}") from None

    @pytest.mark.parametrize("operator", [Operator.IN, Operator.NOT_IN])
    def test_empty_membership(
        self,
        operator: Operator,
        semantic_view: SemanticView,
        semantic_query_cases: Mapping[str, tuple[SemanticQuery, pa.Table]],
    ) -> None:
        """Empty IN is FALSE and empty NOT IN is TRUE where the filter sits.

        Derived from the ``identity`` case. The filtered member is the one with a
        NULL group, so an empty NOT IN that drops NULL rows fails.
        """
        query: SemanticQuery
        expected: pa.Table
        query, expected = semantic_query_cases["identity"]
        dimension: DimensionSelection | None = next(
            (d for d in query.dimensions if expected.column(d.name).null_count),
            None,
        )
        assert dimension is not None, (
            "identity fixture requires a NULL group to witness empty NOT IN"
        )
        empty: Filter = Filter(PredicateType.WHERE, dimension, operator, frozenset())
        filters: set[FilterExpression] = set(query.filters or set())
        grouped: SemanticResult = semantic_view.get_table(
            replace(query, filters={*filters, empty})
        )
        _assert_result_equal(
            grouped.results,
            expected if operator == Operator.NOT_IN else expected.slice(0, 0),
        )
        if not query.metrics:
            return
        # Without grouping, SQL still aggregates zero input rows into one row.
        # Keep the fixture's other fields, such as its selection identity version.
        ungrouped: SemanticQuery = replace(
            query,
            dimensions=[],
            filters={*filters, empty},
            order=None,
            limit=None,
            offset=None,
            group_limit=None,
        )
        actual: pa.Table = semantic_view.get_table(ungrouped).results
        if operator == Operator.NOT_IN:
            unfiltered: SemanticQuery = replace(ungrouped, filters=filters or None)
            _assert_result_equal(actual, semantic_view.get_table(unfiltered).results)
            return
        assert actual.num_rows == 1, (
            "an ungrouped aggregate over an empty IN returns one row"
        )
        metric: Metric
        for metric in query.metrics:
            value: object = actual.column(metric.name)[0].as_py()
            if metric.aggregation in _COUNTS:
                assert value == 0, f"{metric.name}: a count of no rows is 0"
            elif metric.aggregation in _NULL_WHEN_EMPTY:
                assert value is None, f"{metric.name}: aggregate of no rows is NULL"

    @pytest.mark.parametrize("operator", [Operator.IN, Operator.NOT_IN])
    def test_empty_membership_in_or_group(
        self,
        operator: Operator,
        semantic_view: SemanticView,
        semantic_query_cases: Mapping[str, tuple[SemanticQuery, pa.Table]],
    ) -> None:
        """Inside an OR group, empty IN is a FALSE leaf and empty NOT IN a TRUE one.

        Derived from the ``or`` case: a FALSE leaf leaves the group unchanged, and
        a TRUE leaf makes the group match every row, as if it were removed.
        """
        query: SemanticQuery
        expected: pa.Table
        query, expected = semantic_query_cases["or"]
        _assert_normalized_or_witness(query)
        group: OrFilter = next(
            item for item in query.filters or set() if isinstance(item, OrFilter)
        )
        leaf: Filter = next(iter(group.filters))
        empty: Filter = replace(leaf, operator=operator, value=frozenset())
        others: set[FilterExpression] = set(query.filters or set()) - {group}
        widened: SemanticQuery = replace(
            query, filters={*others, OrFilter(group.filters | {empty})}
        )
        actual: pa.Table = semantic_view.get_table(widened).results
        if operator == Operator.IN:
            _assert_result_equal(actual, expected)
            return
        without_group: pa.Table = semantic_view.get_table(
            replace(query, filters=others or None)
        ).results
        _assert_result_equal(actual, without_group)

    @pytest.mark.parametrize("method", ["get_table", "get_values", "get_row_count"])
    @pytest.mark.parametrize("kind", ["refusal", "fault", "incomplete", "unverified"])
    def test_error_categories(
        self,
        method: str,
        kind: str,
        semantic_error_cases: Mapping[str, Callable[[], SemanticResult]],
    ) -> None:
        """Refusals and completeness are typed; operational faults stay faults."""
        operation: Callable[[], SemanticResult] = semantic_error_cases[
            f"{method}:{kind}"
        ]
        error: pytest.ExceptionInfo[Exception]
        # Operational fault classes are provider-owned; classify the caught error below.
        with pytest.raises(Exception) as error:  # noqa: PT011
            operation()
        if kind == "refusal":
            assert isinstance(error.value, SemanticQueryRejectedError)
            assert isinstance(error.value.code, SemanticQueryErrorCode)
        elif kind in {"incomplete", "unverified"}:
            assert isinstance(error.value, SemanticResultCompletenessError)
            assert error.value.reason == kind
        else:
            assert not isinstance(
                error.value,
                (TypeError, AttributeError, NameError, AssertionError, KeyError),
            ), f"Fault fixture raised a programming error: {error.value!r}"
            assert not isinstance(
                error.value,
                (SemanticQueryRejectedError, SemanticResultCompletenessError),
            )

    @pytest.mark.parametrize("feature", list(SemanticViewFeature))
    def test_advertised_capabilities(
        self,
        feature: SemanticViewFeature,
        semantic_view: SemanticView,
        semantic_capability_cases: Mapping[str, tuple[SemanticQuery, pa.Table]],
    ) -> None:
        """Exercise each representable advertised feature independently."""
        if feature == SemanticViewFeature.ADHOC_COLUMN_EXPRESSIONS:
            pytest.skip("ADHOC_COLUMN_EXPRESSIONS: no SDK query shape yet")
        if feature not in semantic_view.features:
            pytest.skip(f"Provider does not advertise {feature.value}")
        query: SemanticQuery
        expected: pa.Table
        query, expected = semantic_capability_cases[feature.value]
        assert expected.num_rows > 0
        assert query.order or expected.num_rows == 1, (
            f"{feature.value}: multi-row fixtures need explicit order"
        )
        if feature == SemanticViewFeature.ROW_OFFSET:
            assert query.offset is not None
            assert query.offset > 0
            assert query.limit is not None
            assert query.limit > 0
        elif feature in {
            SemanticViewFeature.GROUP_LIMIT,
            SemanticViewFeature.GROUP_OTHERS,
        }:
            assert query.group_limit is not None
            if feature == SemanticViewFeature.GROUP_OTHERS:
                assert query.group_limit.group_others
        elif feature == SemanticViewFeature.ADHOC_EXPRESSIONS_IN_ORDERBY:
            assert any(
                isinstance(member, AdhocExpression) for member, _ in query.order or []
            ), "ADHOC_EXPRESSIONS_IN_ORDERBY requires an AdhocExpression order key"
        _assert_result_equal(semantic_view.get_table(query).results, expected)

    def test_value_lists_are_not_truncated(
        self, request: pytest.FixtureRequest
    ) -> None:
        """A value list past the provider's own ceiling is whole or raises.

        Opt-in: supply ``semantic_capped_values`` as ``(view, selection,
        expected_values, cap)``, where ``view`` is configured with its own page
        size, transport cap or ceiling of ``cap`` values and ``expected_values``
        is the whole distinct domain, with more than ``cap`` members. Include
        ``None`` when the member has NULL values. ``get_values`` must return
        exactly that domain or raise ``SemanticResultCompletenessError``.
        """
        view: SemanticView
        selection: DimensionSelection
        expected: frozenset[object]
        cap: int
        view, selection, expected, cap = _fixture_tuple(
            request, "semantic_capped_values", 4
        )
        assert len(expected) > cap > 0, (
            "capped value fixture must hold more distinct values than the cap"
        )
        try:
            result: SemanticResult = view.get_values(selection)
        except SemanticResultCompletenessError:
            return
        assert result.results.column_names == [selection.name], (
            f"value list must have one column named {selection.name}"
        )
        values: list[object] = result.results.column(0).to_pylist()
        assert len(values) == len(set(values)), "value list repeats a value"
        missing: set[object] = set(expected) - set(values)
        assert not missing, (
            f"value list silently truncated: {len(values)} of {len(expected)} "
            f"values with no completeness error; missing {sorted(map(repr, missing))}"
        )
        assert set(values) == set(expected), (
            f"value list returned values outside the domain: {values}"
        )

    def test_unbounded_table_is_not_truncated(
        self, request: pytest.FixtureRequest
    ) -> None:
        """A result past the provider's own ceiling is whole or raises.

        Opt-in: supply ``semantic_capped_table`` as ``(view, query, expected,
        cap)``, where ``view`` is configured with its own row ceiling of ``cap``,
        ``query`` has no offset and either no limit or a limit above ``cap``,
        and ``expected`` has more than ``cap`` rows. ``get_table`` must return
        ``expected``, raise ``SemanticResultCompletenessError``, or refuse with
        ``RESULT_LIMIT_EXCEEDED`` before returning rows: a provider ceiling is
        never a limit the caller asked for.
        """
        view: SemanticView
        query: SemanticQuery
        expected: pa.Table
        cap: int
        view, query, expected, cap = _fixture_tuple(request, "semantic_capped_table", 4)
        assert not query.offset, "capped table fixture must request no offset"
        assert expected.num_rows > cap > 0, (
            "capped table fixture must expect more rows than the cap"
        )
        assert query.limit is None or query.limit >= expected.num_rows, (
            "capped table fixture limit must not cut the expected rows"
        )
        assert query.order, "capped table: multi-row fixtures need explicit order"
        try:
            result: SemanticResult = view.get_table(query)
        except SemanticResultCompletenessError:
            return
        except SemanticQueryRejectedError as error:
            # A window known to exceed the ceiling is refused before any rows.
            if error.code != SemanticQueryErrorCode.RESULT_LIMIT_EXCEEDED:
                raise
            return
        assert result.results.num_rows == expected.num_rows, (
            f"result silently truncated: {result.results.num_rows} of "
            f"{expected.num_rows} rows with no completeness error"
        )
        _assert_result_equal(result.results, expected)

    @pytest.mark.parametrize("case", ["identity", "order_limit", "grain"])
    def test_row_count_counts_the_result(
        self,
        case: str,
        semantic_view: SemanticView,
        semantic_query_cases: Mapping[str, tuple[SemanticQuery, pa.Table]],
    ) -> None:
        """A count is one ``rowcount`` integer equal to the result window's rows.

        Derived from the query cases: the expected count is the fixture's own
        row count. A provider that refuses counts with ``UNSUPPORTED_QUERY``,
        or cannot establish one exactly, skips: that is unverified coverage.
        """
        if case == "grain" and not any(
            dimension.grains for dimension in semantic_view.get_dimensions()
        ):
            pytest.skip("grain: catalog declares no grain-bearing dimension")
        query: SemanticQuery
        expected: pa.Table
        query, expected = semantic_query_cases[case]
        try:
            row_count: SemanticResult = semantic_view.get_row_count(query)
        except SemanticQueryRejectedError as error:
            if error.code != SemanticQueryErrorCode.UNSUPPORTED_QUERY:
                raise
            pytest.skip("row count: provider refuses counts as UNSUPPORTED_QUERY")
        except SemanticResultCompletenessError as error:
            pytest.skip(f"row count: provider reports the count {error.reason}")
        table: pa.Table = row_count.results
        assert table.column_names == ["rowcount"], (
            f"{case}: a row count is one column named rowcount, "
            f"got {table.column_names}"
        )
        assert table.num_rows == 1, f"{case}: a row count is one row"
        assert pa.types.is_integer(table.schema.field("rowcount").type), (
            f"{case}: rowcount must be an integer column"
        )
        value: object = table.column("rowcount")[0].as_py()
        assert value == expected.num_rows, (
            f"{case}: row count {value} differs from the result window's "
            f"{expected.num_rows} rows"
        )

    def test_declared_grains_decode(
        self,
        semantic_view: SemanticView,
        semantic_query_cases: Mapping[str, tuple[SemanticQuery, pa.Table]],
    ) -> None:
        """Every grain the query context allows decodes one distinct bucket column.

        Derived from the ``grain`` case: its grained member is regrouped, without
        order, at each grain ``get_compatible_dimensions`` returns for the
        query's metrics and other dimensions. Each result must name exactly the
        selected members, read the member at the fixture's type and repeat no
        bucket. Unless the query filters on that member, on a metric or in the
        HAVING stage, ``SUM`` and ``COUNT`` metrics must keep the fixture's
        grand total (floating-point totals approximately). A grain refused
        with ``SemanticResultCompletenessError`` or ``RESULT_LIMIT_EXCEEDED``
        is unverified, not failed: it is reported as a warning, or the check
        skips when every grain is. An empty set of context grains also skips.
        Any other refusal of a declared grain fails.
        """
        if "grain" not in semantic_query_cases:
            pytest.skip("grain: no grain fixture")
        query: SemanticQuery
        expected: pa.Table
        query, expected = semantic_query_cases["grain"]
        target: DimensionSelection | None = next(
            (selection for selection in query.dimensions if selection.grain), None
        )
        if target is None:
            pytest.skip("grain: fixture selects no grained dimension")
        assert target is not None  # pytest.skip raises; narrows for type checkers
        if query.limit is not None or query.offset or query.group_limit:
            pytest.skip("declared grains: grain fixture is limited or ranked")
        others: set[DimensionSelection] = {
            selection for selection in query.dimensions if selection is not target
        }
        context: Dimension | None = next(
            (
                dimension
                for dimension in semantic_view.get_compatible_dimensions(
                    set(query.metrics), others
                )
                if dimension.name == target.name
            ),
            None,
        )
        assert context is not None, f"{target.name} is not compatible"
        if not context.grains:
            pytest.skip(f"declared grains: {target.name} declares none in context")
        keeps_totals: bool = _keeps_totals(query.filters, target)
        names: list[str] = [
            *(selection.name for selection in query.dimensions),
            *(metric.name for metric in query.metrics),
        ]
        unverified: list[str] = []
        grain: Grain
        for grain in sorted(context.grains, key=lambda item: item.representation):
            label: str = f"{target.name} at {grain.name} ({grain.representation})"
            regrained: DimensionSelection = DimensionSelection(context, grain)
            try:
                actual: pa.Table = semantic_view.get_table(
                    replace(
                        query,
                        dimensions=[
                            regrained if selection is target else selection
                            for selection in query.dimensions
                        ],
                        # Row order is not compared; old order keys name the old grain.
                        order=None,
                    )
                ).results
            except (
                SemanticResultCompletenessError,
                SemanticQueryRejectedError,
            ) as error:
                unverified.append(f"{grain.name} ({_grain_refusal(label, error)})")
                continue
            assert sorted(actual.column_names) == sorted(names), (
                f"{label}: expected columns {names}, got {actual.column_names}"
            )
            _assert_calendar_type(regrained, actual)
            assert actual.schema.field(target.name).type == (
                expected.schema.field(target.name).type
            ), (
                f"{label}: reads {actual.schema.field(target.name).type}, "
                f"the grain fixture reads {expected.schema.field(target.name).type}"
            )
            keys: list[tuple[object, ...]] = list(
                zip(
                    *(
                        actual.column(selection.name).to_pylist()
                        for selection in query.dimensions
                    ),
                    strict=True,
                )
            )
            assert len(keys) == len(set(keys)), f"{label}: repeats a bucket"
            if keeps_totals:
                _assert_additive_totals(label, query.metrics, actual, expected)
        if unverified:
            message: str = (
                f"declared grains: {target.name} unverified at {', '.join(unverified)}"
            )
            if len(unverified) == len(context.grains):
                pytest.skip(message)
            warnings.warn(message, stacklevel=1)

    def test_selection_identity_version(
        self, semantic_view: SemanticView, semantic_reloaded_view: SemanticView
    ) -> None:
        """A declared identity version is stable and refuses any other version.

        Opt-in by declaration: views whose ``selection_identity_version`` is
        ``None`` skip. ``validate_selection_version`` must accept the declared
        version and raise ``ValueError`` for a missing or different one.
        """
        version: str | None = semantic_view.selection_identity_version
        if version is None:
            pytest.skip("selection_identity_version: view declares none")
        assert isinstance(version, str), (
            "selection_identity_version must be a string or None"
        )
        assert semantic_reloaded_view.selection_identity_version == version, (
            "selection_identity_version must remain stable on equivalent reload"
        )
        semantic_view.validate_selection_version(version)
        stale: object
        for stale in (None, f"{version}-stale"):
            try:
                semantic_view.validate_selection_version(stale)
            except ValueError:
                continue
            raise AssertionError(
                f"selection_identity_version {version!r} accepted a saved "
                f"selection made under {stale!r}"
            )

    @pytest.mark.parametrize("method", ["get_table", "get_row_count"])
    def test_member_requirements_refuse(
        self, method: str, request: pytest.FixtureRequest
    ) -> None:
        """A query missing a member's requirement is refused, not executed.

        Opt-in: supply ``semantic_requirement_cases`` mapping a label to
        ``(view, query, code)``, where ``query`` selects a member that needs a
        time range or time dimension it lacks and ``code`` is
        ``TIME_RANGE_REQUIRED`` or ``TIME_DIMENSION_REQUIRED``. Back ``view``
        with a backend that refuses as the real one does, or fails if a query
        would execute, so running the query cannot pass. A count may also
        refuse as ``UNSUPPORTED_QUERY``.
        """
        cases: Mapping[
            str, tuple[SemanticView, SemanticQuery, SemanticQueryErrorCode]
        ] = _optional_fixture(request, "semantic_requirement_cases")
        assert cases, "requirement fixture must supply at least one case"
        label: str
        view: SemanticView
        query: SemanticQuery
        code: SemanticQueryErrorCode
        for label, (view, query, code) in cases.items():
            assert code in _REQUIREMENT_CODES, (
                f"{label}: requirement code must be one of "
                f"{' or '.join(sorted(item.value for item in _REQUIREMENT_CODES))}"
            )
            allowed: set[SemanticQueryErrorCode] = {code}
            if method == "get_row_count":
                allowed.add(SemanticQueryErrorCode.UNSUPPORTED_QUERY)
            try:
                getattr(view, method)(query)
            except SemanticQueryRejectedError as error:
                refusal: SemanticQueryErrorCode = error.code
                assert refusal in allowed, (
                    f"{label}: {method} refused as {refusal.value}, "
                    f"expected {code.value}"
                )
                continue
            raise AssertionError(
                f"{label}: {method} ran a query whose member requirement is "
                f"unmet instead of refusing it as {code.value}"
            )

    def test_metadata_generation(
        self,
        semantic_make_view: Callable[[str], SemanticView],
        semantic_change_catalog: Callable[[], None],
    ) -> None:
        """Changed generations cannot reuse a stale catalog.

        The change fixture must add a member on each call. Factories and transport
        stay provider-owned; uncached legacy providers may report a None token.
        """
        first: SemanticView = semantic_make_view("generation-a")
        before: _Catalog = _catalog(first)
        assert first.metadata_cache_token in {None, "generation-a"}
        semantic_change_catalog()
        second: SemanticView = semantic_make_view("generation-b")
        after: _Catalog = _catalog(second)
        assert before[0] <= after[0], "Generation change must retain existing members"
        assert before[1] <= after[1], "Generation change must retain existing members"
        assert after != before, "Catalog change fixture must add a member"
        assert second.metadata_cache_token in {None, "generation-b"}
        # A captured view must never claim a later discovery token.
        assert first.metadata_cache_token in {None, "generation-a"}

    def test_imports_and_static_schema(
        self, semantic_provider_class: tuple[str, str]
    ) -> None:
        """Import in a fresh interpreter; reject host imports and schema I/O."""
        import os
        import subprocess
        import sys

        # Fixed interpreter/code; provider metadata is argv, never shell text.
        completed: subprocess.CompletedProcess[str] = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-c",
                "from superset_core.semantic_layers.testing import _check_isolation; "
                "import sys; _check_isolation(*sys.argv[1:])",
                *semantic_provider_class,
            ],
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr


_COUNTS: frozenset[AggregationType] = frozenset(
    {AggregationType.COUNT, AggregationType.COUNT_DISTINCT}
)
_NULL_WHEN_EMPTY: frozenset[AggregationType] = frozenset(
    {
        AggregationType.SUM,
        AggregationType.MIN,
        AggregationType.MAX,
        AggregationType.AVG,
    }
)


_ADDITIVE: frozenset[AggregationType] = frozenset(
    {AggregationType.SUM, AggregationType.COUNT}
)
# Relative rounding allowance by float width: half, single and double precision.
_FLOAT_TOLERANCE: dict[int, float] = {16: 1e-2, 32: 1e-5, 64: 1e-9}
_REQUIREMENT_CODES: frozenset[SemanticQueryErrorCode] = frozenset(
    {
        SemanticQueryErrorCode.TIME_RANGE_REQUIRED,
        SemanticQueryErrorCode.TIME_DIMENSION_REQUIRED,
    }
)


def _optional_fixture(request: pytest.FixtureRequest, name: str) -> Any:
    """Return an opt-in fixture, or skip when the provider does not supply it.

    A supplied fixture whose own dependencies are missing still errors.
    """
    try:
        return request.getfixturevalue(name)
    except pytest.FixtureLookupError as error:
        if error.argname != name:
            raise
        pytest.skip(f"{name}: fixture not supplied (opt-in check)")


def _fixture_tuple(
    request: pytest.FixtureRequest, name: str, size: int
) -> tuple[Any, ...]:
    """Return an opt-in tuple fixture of ``size`` items, or skip without it."""
    value: object = _optional_fixture(request, name)
    message: str = f"{name} must be a tuple of {size} items; see the testing guide"
    assert isinstance(value, tuple), message
    assert len(value) == size, message
    return value


def _keeps_totals(
    filters: set[FilterExpression] | None, target: DimensionSelection
) -> bool:
    """Whether regrouping ``target`` must keep additive grand totals.

    Filters on the regrouped member, on a metric, without a member, or in the
    HAVING stage select differently per grain, so totals may change.
    """
    expression: FilterExpression
    for expression in filters or set():
        leaf: Filter
        for leaf in (
            expression.filters if isinstance(expression, OrFilter) else {expression}
        ):
            if (
                leaf.type != PredicateType.WHERE
                or not isinstance(leaf.column, DimensionSelection)
                or leaf.column.name == target.name
            ):
                return False
    return True


def _grain_refusal(
    label: str, error: SemanticResultCompletenessError | SemanticQueryRejectedError
) -> str:
    """Describe incomplete or past-the-ceiling results; any other refusal fails."""
    if isinstance(error, SemanticResultCompletenessError):
        return error.reason
    if error.code != SemanticQueryErrorCode.RESULT_LIMIT_EXCEEDED:
        raise AssertionError(
            f"{label}: the query context declares this grain, "
            f"but the query was refused as {error.code.value}"
        ) from None
    return error.code.value


def _assert_additive_totals(
    label: str, metrics: Sequence[Metric], actual: pa.Table, expected: pa.Table
) -> None:
    """Compare ``SUM`` and ``COUNT`` grand totals, floating-point ones approximately.

    Summation order differs by grain, so float totals may differ by rounding.
    The tolerance scales with the column's precision and with the sum of the
    absolute values on both sides, so cancelling terms near zero still compare.
    """
    metric: Metric
    for metric in metrics:
        if metric.aggregation not in _ADDITIVE:
            continue
        total: object = pc.sum(actual.column(metric.name)).as_py()
        want: object = pc.sum(expected.column(metric.name)).as_py()
        same: bool = total == want
        column: pa.ChunkedArray = expected.column(metric.name)
        if (
            pa.types.is_floating(column.type)
            and isinstance(total, (int, float))
            and isinstance(want, (int, float))
        ):
            tolerance: float = _FLOAT_TOLERANCE.get(column.type.bit_width, 1e-9)
            # Both sides: a fixture bucket may cancel terms a finer grain splits.
            magnitude: float = float(pc.sum(pc.abs(column)).as_py() or 0.0) + float(
                pc.sum(pc.abs(actual.column(metric.name))).as_py() or 0.0
            )
            # An overflowing magnitude would accept any total; compare exactly.
            same = (
                math.isclose(
                    total, want, rel_tol=tolerance, abs_tol=tolerance * magnitude
                )
                if math.isfinite(magnitude)
                else total == want
            )
        assert same, (
            f"{label}: {metric.name} total {total} differs from the grain "
            f"fixture's total {want}"
        )


def _assert_normalized_or_witness(
    query: SemanticQuery, operator: Operator = Operator.IN
) -> None:
    """Require a normalized comparison/NULL group and an outer comparison."""
    groups: list[OrFilter] = [
        item for item in query.filters or set() if isinstance(item, OrFilter)
    ]
    assert len(groups) == 1, (
        f"or fixture requires one normalized {operator.value}/NULL group"
    )
    group: OrFilter = groups[0]
    membership: list[Filter] = [
        leaf for leaf in group.filters if leaf.operator == operator
    ]
    nulls: list[Filter] = [
        leaf for leaf in group.filters if leaf.operator == Operator.IS_NULL
    ]
    message: str = f"or fixture requires {operator.value} and IS_NULL leaves"
    assert len(group.filters) == 2, message
    assert len(membership) == 1, message
    assert len(nulls) == 1, message
    selected: Filter = membership[0]
    assert selected.column is not None, "or fixture leaves must select the same member"
    assert selected.column == nulls[0].column, (
        "or fixture leaves must select the same member"
    )
    if operator in {Operator.IN, Operator.NOT_IN}:
        assert isinstance(selected.value, frozenset), (
            "or fixture membership requires a frozenset"
        )
        assert len(selected.value) >= 2, (
            "or fixture membership requires at least two non-NULL values"
        )
        assert None not in selected.value, (
            "or fixture membership requires at least two non-NULL values"
        )
    else:
        assert selected.value is not None, (
            "or fixture comparison requires a non-NULL value"
        )
        if operator in {Operator.NOT_LIKE, Operator.NOT_ILIKE}:
            assert isinstance(selected.value, str), (
                "or fixture pattern requires a string"
            )
            assert any(char in selected.value for char in "%_"), (
                "or fixture pattern requires a wildcard"
            )
    assert any(
        isinstance(item, Filter)
        and item.type == selected.type
        and item.operator not in {Operator.IS_NULL, Operator.IS_NOT_NULL}
        for item in query.filters or set()
    ), "or fixture requires an outer AND comparison"


def _assert_calendar_type(selection: DimensionSelection, table: pa.Table) -> None:
    """Even a matching fixture cannot substitute a label for a native start."""
    if selection.grain is not None and selection.grain.kind == "calendar":
        assert table.schema.field(selection.name).type == selection.type, (
            f"{selection.name} bucket type must be {selection.type}"
        )


def _assert_result_equal(actual: pa.Table, expected: pa.Table) -> None:
    """Compare named typed columns and row order, not field order/nullability."""
    assert len(actual.column_names) == len(set(actual.column_names)), (
        "duplicate result columns"
    )
    assert set(actual.column_names) == set(expected.column_names), (
        f"Expected columns {expected.column_names}, got {actual.column_names}"
    )
    name: str
    for name in expected.column_names:
        assert actual.column(name).equals(expected.column(name)), (
            f"{name}: expected {expected.column(name).to_pylist()}, "
            f"got {actual.column(name).to_pylist()}; "
            f"expected schema {expected.schema}, got {actual.schema}"
        )


def _assert_late_bound_trims_bucket(
    view: _TableSource,
    query: SemanticQuery,
    expected: pa.Table,
    target: DimensionSelection,
    starts: list[date],
) -> None:
    """Without a native reference, bound in the first bucket's last unit.

    Comparing raw values drops or shrinks the first bucket; comparing bucket
    starts (truncating both sides) keeps it whole, which fails. The bucket's end
    comes from its grain, so a fixture that skips a period cannot place the bound
    in the gap.
    """
    assert target.grain is not None  # callers pass the grained target
    assert query.metrics, "range_raw: the grain fixture must select a metric"
    first: date = starts[0]
    late: date = (
        first
        + isodate.parse_duration(target.grain.representation)
        - (timedelta(days=1) if pa.types.is_date(target.type) else timedelta(seconds=1))
    )
    leaf: Filter = Filter(
        PredicateType.WHERE, target, Operator.GREATER_THAN_OR_EQUAL, late
    )
    try:
        trimmed: pa.Table = view.get_table(
            replace(query, filters={*(query.filters or set()), leaf})
        ).results
    except SemanticQueryRejectedError as error:
        refusal: SemanticQueryErrorCode = error.code
        assert refusal in _RANGE_REFUSALS, (
            "range_raw: a valid grained range may only be refused as "
            f"{' or '.join(sorted(item.value for item in _RANGE_REFUSALS))}, "
            f"got {refusal}"
        )
        return
    first_rows: pa.Table = expected.filter(
        pa.array([value == first for value in expected.column(target.name).to_pylist()])
    )
    kept: pa.Table = trimmed.filter(
        pa.array([value == first for value in trimmed.column(target.name).to_pylist()])
    )
    assert kept.num_rows == 0 or not all(
        kept.column(name).equals(first_rows.column(name))
        for name in first_rows.column_names
        if name != target.name
    ), (
        "range_raw: a bound in the first bucket's last unit left the bucket "
        "whole, so the range leaf compared bucket starts, not raw values"
    )


def _splitting_bound(
    view: SemanticView,
    query: SemanticQuery,
    target: DimensionSelection,
    catalog: Dimension,
    starts: list[date],
) -> tuple[date | None, SemanticResult | None]:
    """Choose a ``>=`` bound inside the first bucket that splits its rows.

    When the query's metrics allow native grouping, group the query by the
    native member to find the first bucket's raw values, bound at the second
    distinct one, and return the native-leaf result for that bound. Otherwise,
    or when the provider refuses a native probe as ``UNSUPPORTED_QUERY`` (the
    native range leaf also as ``UNALIGNED_TIME_RANGE``), return one unit after
    the bucket starts and no result.
    """
    first: date = starts[0]
    fallback: date = first + (
        timedelta(days=1) if pa.types.is_date(target.type) else timedelta(seconds=1)
    )
    unprobed: tuple[date | None, None] = (
        fallback if fallback < starts[1] else None,
        None,
    )
    context: Dimension | None = next(
        (
            dimension
            for dimension in view.get_compatible_dimensions(set(query.metrics), set())
            if dimension.name == target.name
        ),
        None,
    )
    if context is None or not context.allows_default_grain:
        return unprobed
    try:
        probe: pa.Table = view.get_table(
            replace(
                query,
                dimensions=[
                    DimensionSelection(context) if selection is target else selection
                    for selection in query.dimensions
                ],
                order=None,
            )
        ).results
    except SemanticQueryRejectedError as error:
        if error.code != SemanticQueryErrorCode.UNSUPPORTED_QUERY:
            raise
        return unprobed
    raw: list[date] = sorted(
        {
            value
            for value in probe.column(target.name).to_pylist()
            if value is not None and first <= value < starts[1]
        }
    )
    assert len(raw) >= 2, (
        "range_raw: the grain fixture's first bucket needs at least two distinct "
        "native values, so a bound inside it can split its rows"
    )
    leaf: Filter = Filter(
        PredicateType.WHERE,
        DimensionSelection(catalog),
        Operator.GREATER_THAN_OR_EQUAL,
        raw[1],
    )
    try:
        return raw[1], view.get_table(
            replace(query, filters={*(query.filters or set()), leaf})
        )
    except SemanticQueryRejectedError as error:
        # Native grouping does not imply raw-precision ranges (a month-only
        # metric may group natively yet answer ranges only by whole periods).
        if error.code not in _RANGE_REFUSALS:
            raise
        return unprobed


def _catalog(view: SemanticView) -> _Catalog:
    """Validate unique stable catalog keys without using private IDs as keys."""
    metrics: set[Metric] = view.get_metrics()
    dimensions: set[Dimension] = view.get_dimensions()
    metric_names: set[str] = {metric.name for metric in metrics}
    dimension_names: set[str] = {dimension.name for dimension in dimensions}
    assert len(metric_names) == len(metrics), "duplicate metric selection names"
    assert len(dimension_names) == len(dimensions), (
        "duplicate dimension selection names"
    )
    assert not metric_names.intersection(dimension_names)
    return metric_names, {
        (
            dimension.name,
            dimension.grains,
            dimension.allows_default_grain,
            dimension.omitted_grain,
            dimension.ungrained_filter,
        )
        for dimension in dimensions
    }


def _check_isolation(module_name: str, class_name: str) -> None:
    """Child-process check; it must never execute inside a running host."""
    import builtins
    import importlib
    import io
    import os
    import socket
    import sys
    from importlib.abc import MetaPathFinder
    from importlib.machinery import ModuleSpec
    from types import ModuleType

    attempted: list[str] = []

    class NoHost(MetaPathFinder):
        """Refuse host imports even when a provider catches ImportError."""

        def find_spec(
            self,
            fullname: str,
            path: Sequence[str] | None,
            target: ModuleType | None = None,
        ) -> ModuleSpec | None:
            if fullname.split(".")[0] in {"superset", "flask", "flask_appbuilder"}:
                attempted.append(fullname)
                raise ImportError(
                    f"Provider import graph reached host/framework module {fullname}"
                )
            return None

    def no_io(*args: object, **kwargs: object) -> NoReturn:
        attempted.append("schema I/O")
        raise AssertionError("Configuration schema attempted I/O")

    transport: MagicMock = create_autospec(ProviderTransport, instance=True)
    transport.request.side_effect = no_io
    patch: pytest.MonkeyPatch
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "meta_path", [NoHost(), *sys.meta_path])
        patch.setattr(decorators, "semantic_layer", _registration)
        provider: type[SemanticLayer[BaseModel, SemanticView]] = getattr(
            importlib.import_module(module_name), class_name
        )
        # Imports are complete before blocking file access; importing dependency
        # modules is not provider discovery. Both no-configuration forms are checked.
        patch.setattr(builtins, "open", no_io)
        patch.setattr(io, "open", no_io)
        patch.setattr(os, "open", no_io)
        patch.setattr(socket, "create_connection", no_io)
        patch.setattr(socket, "getaddrinfo", no_io)
        patch.setattr(socket.socket, "connect", no_io)
        patch.setattr(socket.socket, "connect_ex", no_io)
        assert isinstance(
            provider.get_configuration_schema(
                transport=transport,
                readiness=SemanticCredentialReadiness.UNRESOLVED,
            ),
            dict,
        )
        assert isinstance(
            provider.get_configuration_schema(
                None,
                transport=transport,
                readiness=SemanticCredentialReadiness.UNRESOLVED,
            ),
            dict,
        )
    assert not attempted, attempted
