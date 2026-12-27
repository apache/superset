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

import enum
from abc import ABC, abstractmethod
from dataclasses import dataclass

from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    Filter,
    Metric,
    SemanticQuery,
    SemanticResult,
)


@dataclass(frozen=True)
class CompatibilityEvidence:
    """Finite authority for member suggestions, separate from grain permissions.

    ``known`` covers every metric profile; ``partial`` includes only exclusions
    proven by complete profiles; ``unknown`` supplies no member exclusions.
    Lifetime is the remaining duration at this call, never the original TTL.
    The host owns generation identity and must subtract its processing time.
    """

    quality: str
    valid_for_ms: int

    def __post_init__(self) -> None:
        if self.quality not in ("known", "partial", "unknown"):
            raise ValueError("Invalid compatibility evidence quality")
        if type(self.valid_for_ms) is not int or self.valid_for_ms < 0:
            raise ValueError("Compatibility lifetime must be non-negative milliseconds")


# TODO (betodealmeida): move to the extension JSON
class SemanticViewFeature(enum.Enum):
    """
    Custom features supported by semantic layers.
    """

    # Reserved for import compatibility: no SDK query shape supports this feature.
    # Declaring it does not grant adhoc column expressions in the host.
    ADHOC_COLUMN_EXPRESSIONS = "ADHOC_COLUMN_EXPRESSIONS"
    ADHOC_EXPRESSIONS_IN_ORDERBY = "ADHOC_EXPRESSIONS_IN_ORDERBY"
    GROUP_LIMIT = "GROUP_LIMIT"
    GROUP_OTHERS = "GROUP_OTHERS"
    # Non-negative row offsets with a positive finite limit. Providers retain
    # responsibility for ordering and rejecting unsupported query shapes.
    ROW_OFFSET = "ROW_OFFSET"


class SemanticView(ABC):
    """
    Abstract base class for semantic views.

    Implementations own translation and execution; the rules the host relies on
    are fixed here so every provider agrees on them:

    - **Member identity.** ``Metric.name`` and ``Dimension.name`` are the stable
      selection keys; ``verbose_name`` is display only and ``id`` is
      provider-private. See :class:`~superset_core.semantic_layers.types.Metric`.
      A provider that changes what ``name`` means declares a new
      :attr:`selection_identity_version`.
    - **Grain selection.** Catalog dimensions are unique by name and declare
      supported grains and omission defaults. Query operands compose a catalog
      Dimension with an explicit grain or native selection. Compatibility
      results narrow support to selected metrics and configured restrictions.
    - **NULL in filters.** ``None`` is never a comparison operand; splitting
      nullness into ``IS_NULL``/``IS_NOT_NULL`` is the host's responsibility.
      Mixed positive membership uses grouped OR predicates, which every
      provider must render; see :class:`~superset_core.semantic_layers.types.Operator`.
    - **Ordering before limit.** ``order`` is applied to the full result set
      before ``offset`` and ``limit``. The host gives an unordered ``get_table``
      query that selects a temporal dimension a default chronological order. See
      :class:`~superset_core.semantic_layers.types.SemanticQuery`.
    - **Counts and value lists.** A row count is the size of the requested
      result window, after ``offset`` and ``limit``, never the unrestricted
      total of a windowed query or a count of underlying facts. ``get_values``
      returns the complete filtered distinct set or raises; the host applies
      its suggestion limit afterwards. Exactness is never approximated: what
      cannot be verified raises. See
      :class:`~superset_core.semantic_layers.types.SemanticQuery` and
      :class:`~superset_core.semantic_layers.types.SemanticResult`.

    Catalog dimension and metric names must be unique and disjoint. Query
    selections reference one catalog dimension per result name. Providers reject
    unknown members and unsupported grains using SemanticQueryRejectedError;
    caller-supplied metadata never overrides authoritative contextual support.
    """

    # Defaults to no optional features: providers opt in by overriding, and
    # consumers can rely on the attribute existing and degrade to the
    # conservative (Saved-only) picker for views that declare nothing.
    features: frozenset[SemanticViewFeature] = frozenset()
    selection_identity_version: str | None = None
    # The host uses this exposed temporal dimension as Explore's default.
    # Providers that do not declare one retain the existing column-order fallback.
    preferred_temporal_dimension: str | None = None

    def validate_selection_version(self, version: object) -> None:
        """Reject selections made under a different member identity contract.

        Raises ``ValueError`` for a version mismatch. This selection guard is
        separate from provider execution: callers must handle it at the selection
        boundary, not classify arbitrary execution ``ValueError`` as a refusal.
        """
        if (
            self.selection_identity_version is not None
            and version != self.selection_identity_version
        ):
            raise ValueError(
                "Saved semantic selections use an older identity format. "
                "Reset the chart selections, explicitly reselect its metrics "
                "and dimensions, and save the chart. Display titles cannot be "
                "automatically mapped to member IDs."
            )

    # Optional display name. Hosts may supply their own label when it is empty;
    # identity always comes from uid(), never from this presentation field.
    name: str = ""

    @property
    def metadata_cache_token(self) -> str | None:
        """Return the ``cache_token`` these members were discovered under.

        Providers echo the token passed to ``from_configuration``;
        legacy views return None. Report the token captured with the members, never
        a later one. The host keys its caches on its own metadata generation, not
        on this value.
        """
        return None

    @abstractmethod
    def uid(self) -> str:
        """
        Returns a unique identifier for the semantic view.
        """

    @abstractmethod
    def get_dimensions(self) -> set[Dimension]:
        """
        Get the dimensions defined in the semantic view.
        """

    @abstractmethod
    def get_metrics(self) -> set[Metric]:
        """
        Get the metrics defined in the semantic view.
        """

    @abstractmethod
    def get_values(
        self,
        dimension: DimensionSelection,
        filters: set[Filter] | None = None,
    ) -> SemanticResult:
        """
        Return distinct values for a dimension.

        Name the value column exactly ``dimension.name``, not
        ``dimension.dimension.id`` or its display label. The host looks up that
        name for nonempty results; its legacy single-column fallback and
        empty-result handling are unchanged.

        Raise ``superset_core.semantic_layers.errors.SemanticResultCompletenessError``
        when the result is incomplete or its completeness cannot be verified;
        never return a partial result instead.
        Do not drop ``filters`` and retry when a filtered request is incomplete.

        The result is the whole distinct domain of the dimension under
        ``filters``, not a provider-limited subset. Consumers may rely on this
        complete-or-raise contract; no separate evidence field is required.
        This signature takes no limit. The host sorts the complete result and
        applies its suggestion limit afterwards, returning values up to that
        limit. A shorter successful host list is complete under the filters;
        reaching the limit may mean that the host cut the list.

        A page size, transport cap or hard-coded ceiling of the provider's own
        is not a bound the caller asked for. If it may have cut the result,
        raise ``SemanticResultCompletenessError`` rather than returning it.
        A separate bounded-suggestion API must not be improvised here. Values
        come in no promised order unless the provider documents one applied
        to the complete result before any cut.

        Raise SemanticQueryRejectedError for deliberate input rejection, such as a
        search filter the dimension cannot apply; the host returns it to the user
        as a client error with host-owned guidance. Leave operational and
        unexpected failures unclassified; the host reports them as server errors.
        The host never retries a failed request without its ``filters``.
        """

    @abstractmethod
    def get_table(self, query: SemanticQuery) -> SemanticResult:
        """
        Execute a semantic query and return the results.

        Raise SemanticQueryRejectedError for deliberate input rejection.
        Leave operational and unexpected failures unclassified.

        Sort by ``query.order`` before applying ``query.offset`` and
        ``query.limit``; truncating before sorting returns the wrong rows. Name
        each result column after the member that produced it. NULL placement and
        the order of rows tied on every order key are provider-defined.

        Raise ``superset_core.semantic_layers.errors.SemanticResultCompletenessError``
        when the result is incomplete or its completeness cannot be verified;
        never return a partial result instead.
        """

    @abstractmethod
    def get_row_count(self, query: SemanticQuery) -> SemanticResult:
        """
        Execute a query and return the number of rows the result would have.

        Count the requested result window: the rows of the filtered, grouped
        result that remain after ``query.offset`` and ``query.limit``, as
        :class:`~superset_core.semantic_layers.types.SemanticQuery` defines it,
        under the same validation of the query's shape, ``order`` aside, that
        ``get_table`` applies. Return one row with one integer column named
        ``rowcount`` (see
        :class:`~superset_core.semantic_layers.types.SemanticResult`); an empty
        window has ``rowcount`` equal to ``0``. The unrestricted total is the
        count only of a query with neither limit nor offset; for any other
        query it may be a different number and must not be returned as the count.
        A total may be turned into the window count arithmetically only when it
        describes exactly this query's
        matching result, with every filter, grouping and group limit applied.

        Raise SemanticQueryRejectedError for deliberate input rejection.

        Raise ``superset_core.semantic_layers.errors.SemanticResultCompletenessError``
        (``"incomplete"`` or ``"unverified"``) when the count cannot be established
        exactly within the provider's budgets: never an estimate, the length of a
        fetched page or a zero standing in for "unknown". Never return a partial
        result instead.
        """

    def get_compatibility_evidence(self) -> CompatibilityEvidence | None:
        """Return cache-only freshness evidence; None preserves legacy behavior.

        Opted-in providers return unknown after expiry or incomplete discovery.
        The host bounds its cached Explore compatibility responses for this
        immutable catalog snapshot by the lifetime; direct projection calls,
        such as the MCP tools, are not bounded. This method must not query the
        upstream or renew the lifetime.
        """
        return None

    @abstractmethod
    def get_compatible_metrics(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Metric]:
        """
        Return metrics compatible with the selected dimensions.
        """

    @abstractmethod
    def get_compatible_dimensions(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Dimension]:
        """
        Return unique dimensions with support narrowed to the selected query context.

        Intersect selected metrics and configured restrictions; do not silently
        select a grain or use an unrestricted catalog union for query validation.

        The host calls this while mapping every chart query that groups, orders
        or filters on a dimension, so it is on the execution path: keep it cheap
        and deterministic, and refuse or fail as ``get_table`` would. Each
        returned member must keep its catalog ``name`` and ``id`` (otherwise
        ``catalog_selection`` refuses every operand) and may only drop grains
        or native selection. When narrowing removes a default grain, re-derive
        ``omitted_grain`` and ``ungrained_filter`` inside the narrowed support,
        or ``Dimension`` raises ``ValueError``. Empty ``selected_metrics`` means
        no metric constrains the answer: return the dimensions compatible with
        ``selected_dimensions`` alone.
        """
