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

"""Pure policy types for semantic containment caching.

OrFilter groups require identical canonical group sets on both queries. They
never participate in containment/subset proofs or leftover row filtering;
matching groups are strict predicates, which also preclude rollup reuse.
"""

from __future__ import annotations

import re

from superset_core.semantic_layers.types import (
    DimensionSelection,
    Filter,
    FilterExpression,
    Metric,
    Operator,
    OrFilter,
    PredicateType,
    SemanticQuery,
)

from superset.semantic_layers.cache_identity import SemanticCacheIdentityFactory
from superset.semantic_layers.cache_types import (
    CachedEntry as CachedEntry,
    ContainmentCapabilities as ContainmentCapabilities,
    PatternSemantics as PatternSemantics,
    ReuseDecision as ReuseDecision,
    ReuseMode as ReuseMode,
    ROLLUP_COMPATIBLE_AGGREGATIONS,
    SAFE_CONTAINMENT_CAPABILITIES as SAFE_CONTAINMENT_CAPABILITIES,
)
from superset.semantic_layers.ordering import with_default_order


def _comparable(left: object, right: object) -> bool:
    return type(left) is type(right) or (
        isinstance(left, (int, float))
        and not isinstance(left, bool)
        and isinstance(right, (int, float))
        and not isinstance(right, bool)
    )


def _range_contains(operator: Operator, bound: object, value: object) -> bool:
    if not _comparable(bound, value):
        return False
    if operator is Operator.GREATER_THAN:
        return bool(value > bound)  # type: ignore[operator]
    if operator is Operator.GREATER_THAN_OR_EQUAL:
        return bool(value >= bound)  # type: ignore[operator]
    if operator is Operator.LESS_THAN:
        return bool(value < bound)  # type: ignore[operator]
    if operator is Operator.LESS_THAN_OR_EQUAL:
        return bool(value <= bound)  # type: ignore[operator]
    return False


def compile_like_pattern(pattern: str, escape: str) -> re.Pattern[str]:
    """Compile a SQL LIKE pattern using the provider's escape character."""
    parts: list[str] = []
    index: int = 0
    while index < len(pattern):
        char: str = pattern[index]
        if char == escape and index + 1 < len(pattern):
            index += 1
            parts.append(re.escape(pattern[index]))
        elif char == "%":
            parts.append(".*")
            while index + 1 < len(pattern) and pattern[index + 1] == "%":
                index += 1
        elif char == "_":
            parts.append(".")
        else:
            parts.append(re.escape(char))
        index += 1
    return re.compile("^" + "".join(parts) + "$", re.DOTALL)


_RANGE_OPERATORS: frozenset[Operator] = frozenset(
    {
        Operator.GREATER_THAN,
        Operator.GREATER_THAN_OR_EQUAL,
        Operator.LESS_THAN,
        Operator.LESS_THAN_OR_EQUAL,
    }
)
_LOWER_BOUND_OPERATORS: frozenset[Operator] = frozenset(
    {Operator.GREATER_THAN, Operator.GREATER_THAN_OR_EQUAL}
)


def _is_empty_membership(value: object) -> bool:
    return isinstance(value, (set, frozenset, tuple)) and not value


def _implies_membership(new_filter: Filter, cached_values: object) -> bool:
    if not isinstance(cached_values, (set, frozenset, tuple)):
        return False
    if new_filter.operator is Operator.EQUALS:
        return any(
            _comparable(new_filter.value, cached_value)
            and new_filter.value == cached_value
            for cached_value in cached_values
        )
    if new_filter.operator is Operator.IN and isinstance(
        new_filter.value, (set, frozenset, tuple)
    ):
        return all(
            any(
                _comparable(new_value, cached_value) and new_value == cached_value
                for cached_value in cached_values
            )
            for new_value in new_filter.value
        )
    return False


def _implies_range(new_filter: Filter, cached_filter: Filter) -> bool:
    if new_filter.operator is Operator.EQUALS:
        return _range_contains(
            cached_filter.operator, cached_filter.value, new_filter.value
        )
    if new_filter.operator is Operator.IN and isinstance(
        new_filter.value, (set, frozenset, tuple)
    ):
        return all(
            _range_contains(cached_filter.operator, cached_filter.value, value)
            for value in new_filter.value
        )
    if new_filter.operator not in _RANGE_OPERATORS or not _range_contains(
        cached_filter.operator, cached_filter.value, new_filter.value
    ):
        return False
    cached_is_lower: bool = cached_filter.operator in _LOWER_BOUND_OPERATORS
    new_is_lower: bool = new_filter.operator in _LOWER_BOUND_OPERATORS
    return cached_is_lower is new_is_lower


def _implies_like(
    new_filter: Filter,
    cached_filter: Filter,
    pattern_semantics: PatternSemantics | None,
) -> bool:
    return (
        new_filter.operator is Operator.EQUALS
        and isinstance(new_filter.value, str)
        and isinstance(cached_filter.value, str)
        and pattern_semantics is not None
        and compile_like_pattern(
            cached_filter.value, pattern_semantics.escape
        ).fullmatch(new_filter.value)
        is not None
    )


def implies(
    new_filter: Filter,
    cached_filter: Filter,
    *,
    pattern_semantics: PatternSemantics | None = None,
) -> bool:
    """Return whether the new predicate proves the cached predicate."""
    if (
        new_filter.type is not cached_filter.type
        or new_filter.column != cached_filter.column
    ):
        return False
    new_op: Operator = new_filter.operator
    cached_op: Operator = cached_filter.operator
    new_value: object = new_filter.value
    cached_value: object = cached_filter.value
    if (
        new_op is cached_op
        and _comparable(new_value, cached_value)
        and new_value == cached_value
    ):
        return True
    if cached_op is Operator.IS_NULL:
        return False
    if cached_op is Operator.IS_NOT_NULL:
        # An empty NOT IN is TRUE for NULL rows, so it proves no NULL exclusion.
        return new_op is not Operator.IS_NULL and not (
            new_op is Operator.NOT_IN and _is_empty_membership(new_value)
        )
    if cached_op is Operator.EQUALS:
        return (
            new_op is Operator.EQUALS
            and _comparable(new_value, cached_value)
            and new_value == cached_value
        )
    if cached_op is Operator.IN:
        return _implies_membership(new_filter, cached_value)
    if cached_op in _RANGE_OPERATORS:
        return _implies_range(new_filter, cached_filter)
    if cached_op is Operator.LIKE:
        return _implies_like(new_filter, cached_filter, pattern_semantics)
    return False


def _supports_filter(
    filter_: Filter,
    capabilities: ContainmentCapabilities,
) -> bool:
    operator: Operator = filter_.operator
    if operator in {
        Operator.EQUALS,
        Operator.NOT_EQUALS,
        *_RANGE_OPERATORS,
    }:
        return capabilities.comparisons
    if operator in {Operator.IN, Operator.NOT_IN}:
        return capabilities.membership
    if operator in {Operator.IS_NULL, Operator.IS_NOT_NULL}:
        return capabilities.nulls
    if operator in {Operator.LIKE, Operator.NOT_LIKE}:
        return capabilities.pattern_semantics is not None
    return False


def _strict_filters(
    filters: frozenset[FilterExpression],
) -> frozenset[FilterExpression]:
    return frozenset(
        filter_
        for filter_ in filters
        if isinstance(filter_, OrFilter)
        or filter_.type is PredicateType.HAVING
        or filter_.operator is Operator.ADHOC
    )


def _same_filter(left: Filter, right: Filter) -> bool:
    """Require compatible literal types even when dataclass equality matches."""
    return left == right and _comparable(left.value, right.value)


def _filter_decision(
    query: SemanticQuery,
    entry: CachedEntry,
    capabilities: ContainmentCapabilities,
) -> frozenset[Filter] | None:
    requested: frozenset[FilterExpression] = frozenset(query.filters or set())
    cached: frozenset[FilterExpression] = entry.filters
    requested_strict: frozenset[FilterExpression] = _strict_filters(requested)
    cached_strict: frozenset[FilterExpression] = _strict_filters(cached)
    if requested_strict != cached_strict:
        return None
    # Dataclass equality preserves full member definitions but conflates True/1.
    # Canonical equality additionally preserves each operand's literal type.
    if SemanticCacheIdentityFactory.filters(
        set(requested_strict)
    ) != SemanticCacheIdentityFactory.filters(set(cached_strict)):
        return None

    requested_where: frozenset[Filter] = frozenset(
        filter_
        for filter_ in requested - requested_strict
        if isinstance(filter_, Filter)
    )
    cached_where: frozenset[Filter] = frozenset(
        filter_ for filter_ in cached - cached_strict if isinstance(filter_, Filter)
    )
    for cached_filter in cached_where:
        if any(
            _same_filter(cached_filter, requested_filter)
            for requested_filter in requested_where
        ):
            continue
        if not any(
            _supports_filter(requested_filter, capabilities)
            and _supports_filter(cached_filter, capabilities)
            and implies(
                requested_filter,
                cached_filter,
                pattern_semantics=capabilities.pattern_semantics,
            )
            for requested_filter in requested_where
        ):
            return None

    leftovers: frozenset[Filter] = frozenset(
        filter_
        for filter_ in requested_where
        if not any(
            _same_filter(filter_, cached_filter) for cached_filter in cached_where
        )
    )
    # Cached time axes contain bucket starts, not the raw values used by WHERE.
    grained_columns: set[str] = {
        dimension.name for dimension in entry.dimensions if dimension.grain is not None
    }
    if any(
        not isinstance(leftover.column, DimensionSelection)
        or leftover.column.grain is not None
        or leftover.column.name in grained_columns
        or leftover.column not in entry.dimensions
        or not _supports_filter(leftover, capabilities)
        for leftover in leftovers
    ):
        return None
    return leftovers


def _reuse_mode(query: SemanticQuery, entry: CachedEntry) -> ReuseMode | None:
    # Compare selections by identity and grain, not by the narrowed grain
    # support the metric context gave each catalog dimension.
    requested_dimensions: frozenset[str] = frozenset(
        map(SemanticCacheIdentityFactory.dimension, query.dimensions)
    )
    cached_dimensions: frozenset[str] = frozenset(
        map(SemanticCacheIdentityFactory.dimension, entry.dimensions)
    )
    requested_metrics: frozenset[Metric] = frozenset(query.metrics)
    if not requested_metrics.issubset(entry.metrics):
        return None
    if requested_dimensions == cached_dimensions:
        return (
            ReuseMode.EXACT if requested_metrics == entry.metrics else ReuseMode.PROJECT
        )
    if not requested_dimensions < cached_dimensions:
        return None
    return (
        ReuseMode.ROLLUP
        if all(
            metric.aggregation in ROLLUP_COMPATIBLE_AGGREGATIONS
            for metric in query.metrics
        )
        else None
    )


def select_reuse(
    query: SemanticQuery,
    entry: CachedEntry,
    capabilities: ContainmentCapabilities,
) -> ReuseDecision | None:
    """Prove descriptor compatibility; transformation checks rollup row bounds.

    Descriptors do not contain the post-filter, post-rollup cardinality needed
    to prove that a limited result can be served without cutting rows.
    """
    # Compare the order the rows were cut by, defaults included: two unordered
    # queries can default to different temporal dimensions.
    order_compatible: bool = (
        SemanticCacheIdentityFactory.order(with_default_order(query).order)
        == entry.order_key
    )
    query_offset: int = query.offset or 0
    pagination_compatible: bool = (
        query_offset == 0
        and entry.offset == 0
        and (
            entry.limit is None
            or (query.limit is not None and query.limit <= entry.limit)
        )
    )
    group_limit_compatible: bool = (
        SemanticCacheIdentityFactory.group_limit(query.group_limit)
        == entry.group_limit_key
    )
    if not pagination_compatible or not group_limit_compatible:
        return None
    leftovers: frozenset[Filter] | None = _filter_decision(query, entry, capabilities)
    mode: ReuseMode | None = _reuse_mode(query, entry)
    if leftovers is None or mode is None:
        return None
    # EXACT and PROJECT keep the cached row order. A rollup comes from an
    # unlimited entry and is re-sorted by the default order, so the order the
    # entry was stored in does not matter. The transform must refuse a limited
    # rollup if it would cut rows under provider-defined NULL/tie ordering.
    if mode is not ReuseMode.ROLLUP and not order_compatible:
        return None
    if mode is ReuseMode.ROLLUP and query.order:
        return None
    if mode is ReuseMode.ROLLUP and _strict_filters(frozenset(query.filters or set())):
        return None
    if query.group_limit is not None and leftovers:
        return None
    if entry.limit is not None and (leftovers or mode is ReuseMode.ROLLUP):
        return None
    return ReuseDecision(mode=mode, leftover_filters=leftovers)


def eligible_reuse_mode(
    query: SemanticQuery,
    entry: CachedEntry,
    capabilities: ContainmentCapabilities = SAFE_CONTAINMENT_CAPABILITIES,
) -> ReuseMode | None:
    """Return only the transformation mode for an eligible candidate."""
    decision: ReuseDecision | None = select_reuse(query, entry, capabilities)
    return decision.mode if decision else None


def rank_reuse_decisions(
    query: SemanticQuery,
    entries: list[CachedEntry],
    capabilities: ContainmentCapabilities = SAFE_CONTAINMENT_CAPABILITIES,
) -> list[tuple[ReuseDecision, CachedEntry]]:
    """Rank entries with the reuse proof already calculated for each one."""
    priorities: dict[ReuseMode, int] = {
        ReuseMode.EXACT: 0,
        ReuseMode.PROJECT: 1,
        ReuseMode.ROLLUP: 2,
    }
    candidates: list[tuple[ReuseDecision, CachedEntry]] = []
    for entry in entries:
        decision: ReuseDecision | None = select_reuse(query, entry, capabilities)
        if decision is not None:
            candidates.append((decision, entry))
    return sorted(
        candidates,
        key=lambda candidate: (
            priorities[candidate[0].mode],
            -candidate[1].timestamp,
        ),
    )


def rank_eligible_entries(
    query: SemanticQuery,
    entries: list[CachedEntry],
    capabilities: ContainmentCapabilities = SAFE_CONTAINMENT_CAPABILITIES,
) -> list[tuple[ReuseMode, CachedEntry]]:
    """Rank eligible candidates by transformation cost and freshness."""
    return [
        (decision.mode, entry)
        for decision, entry in rank_reuse_decisions(query, entries, capabilities)
    ]
