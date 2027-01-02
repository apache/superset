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
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Literal, TypeAlias, TypedDict
from urllib.parse import quote, unquote

import isodate
import pyarrow as pa

from superset_core.semantic_layers.errors import (
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
)


class StandardGrainOption(TypedDict):
    """A duration offered on one dimension."""

    id: str
    kind: Literal["standard"]
    label: str
    duration: str


class _CalendarHint(TypedDict, total=False):
    """Optional key even under postponed evaluation of annotations."""

    nominal_duration: str


class CalendarGrainOption(_CalendarHint):
    """A governed calendar choice, without provider definition material."""

    id: str
    kind: Literal["calendar"]
    label: str


GrainOption: TypeAlias = StandardGrainOption | CalendarGrainOption
_CALENDAR: str = "calendar:"
_MAX_NAME_BYTES: int = 255


def _calendar_id(name: str) -> str:
    """Escape the exact UTF-8 name once, leaving only URI unreserved bytes."""
    if not isinstance(name, str) or not 0 < len(name.encode()) <= _MAX_NAME_BYTES:
        raise ValueError("Calendar names must occupy 1 to 255 UTF-8 bytes")
    return _CALENDAR + quote(name, safe="")


@dataclass(frozen=True)
class Grain:
    """
    A bucketing a dimension can be grouped or filtered at (e.g. day, month).

    Identity is the whole ``representation`` string: two grains are equal exactly
    when their representations are equal, and ``name`` is display-only. Cache
    keys, saved selections and API payloads carry the representation.

    Grammar:

    * An unprefixed representation is an ISO 8601 duration (``"P1D"``,
      ``"P1M"``). It means the provider's calendar bucket of that length.
    * ``calendar:<name>`` selects a provider-defined calendar on this member.
      Use ``Grain.calendar`` with the unescaped, case-sensitive model name.
    * ``native`` and ``reject`` are never grain representations; they are the
      ``GrainDefault`` values.

    Calendar semantics: a bucket's value (its label in results and in equality
    filters) is the period start, in the dimension's type. The week anchor is
    provider-defined and must be documented by the provider; ISO weeks starting
    on Monday are the recommended convention.

    The grain contract does not define time-zone or DST semantics. Bucket
    boundaries, the zone used to bucket TIMESTAMP values, and how naive range
    bounds compare with zone-aware columns follow the provider's own
    conventions, which the provider declares like its week start.

    Attributes:
        name: Human-readable name of the grain (e.g., "Second")
        representation: The sole selection ID, e.g. "P1D" or "calendar:retail".
        nominal_duration: Optional ISO display ordering hint, never a boundary.
        definition: Provider-only canonical boundary definition or revision.
            Absence means freshness is unknown, not that the ID is a cache key.
    """

    name: str
    representation: str
    nominal_duration: str | None = field(default=None, kw_only=True)
    definition: str | None = field(default=None, kw_only=True, repr=False)

    def __post_init__(self) -> None:
        """Reject aliases, unknown kinds and mixed standard/calendar metadata."""
        if not isinstance(self.representation, str):
            raise TypeError("Grain representation must be a string")
        if self.kind == "standard":
            isodate.parse_duration(self.representation)
            if self.nominal_duration is not None or self.definition is not None:
                raise ValueError("Only calendar grains have calendar metadata")
            return
        name: str | None = self.calendar_name
        if name is None or self.representation != _calendar_id(name):
            raise ValueError("Noncanonical calendar ID")
        if self.nominal_duration is not None:
            isodate.parse_duration(self.nominal_duration)
        if self.definition is not None and (
            not isinstance(self.definition, str) or not self.definition
        ):
            raise ValueError("Calendar definition must be a nonempty string")

    @classmethod
    def calendar(
        cls,
        name: str,
        *,
        label: str | None = None,
        nominal_duration: str | None = None,
        definition: str | None = None,
    ) -> Grain:
        """Declare a calendar using its native name, not its display title."""
        return cls(
            label or name,
            _calendar_id(name),
            nominal_duration=nominal_duration,
            definition=definition,
        )

    @property
    def kind(self) -> Literal["standard", "calendar"]:
        """Discriminate the two kinds without a second stored identity."""
        return "calendar" if self.representation.startswith(_CALENDAR) else "standard"

    @property
    def calendar_name(self) -> str | None:
        """Return the exact model keyword for provider dispatch."""
        if self.kind == "standard":
            return None
        if len(self.representation) > len(_CALENDAR) + 3 * _MAX_NAME_BYTES:
            raise ValueError("Calendar ID too long")
        return unquote(self.representation[len(_CALENDAR) :], errors="strict")

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Grain):
            return self.representation == other.representation
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.representation)


class Grains:
    """Pre-defined common grains and a factory for provider-defined grains.

    Catalog support is declared on Dimension; query bucketing belongs to
    DimensionSelection. Neither display names nor duration ordering establish
    provider support or the default for an omitted request.
    """

    SECOND = Grain("Second", "PT1S")
    MINUTE = Grain("Minute", "PT1M")
    HOUR = Grain("Hour", "PT1H")
    DAY = Grain("Day", "P1D")
    WEEK = Grain("Week", "P1W")
    MONTH = Grain("Month", "P1M")
    QUARTER = Grain("Quarter", "P3M")
    YEAR = Grain("Year", "P1Y")

    _REGISTRY: dict[str, Grain] = {
        "PT1S": SECOND,
        "PT1M": MINUTE,
        "PT1H": HOUR,
        "P1D": DAY,
        "P1W": WEEK,
        "P1M": MONTH,
        "P3M": QUARTER,
        "P1Y": YEAR,
    }

    @classmethod
    def get(cls, representation: str, name: str | None = None) -> Grain:
        """Decode a canonical ID, never deriving provider metadata from input."""
        if grain := cls._REGISTRY.get(representation):
            return grain
        return Grain(name or representation, representation)

    @staticmethod
    def declare(grains: Iterable[Grain]) -> frozenset[Grain]:
        """Reject duplicate IDs before a dimension's frozen set can hide them."""
        declared: set[Grain] = set()
        grain: Grain
        for grain in grains:
            if grain in declared:
                raise ValueError("Duplicate grain ID on one dimension")
            declared.add(grain)
        return frozenset(declared)

    @staticmethod
    def _display_order(grain: Grain) -> tuple[float, bool, str]:
        """Group named peers after their standard, with irregular choices last."""
        named: bool = grain.kind == "calendar"
        hint: str | None = grain.nominal_duration if named else grain.representation
        if hint is None:
            return float("inf"), named, grain.representation
        # Match the host's approximate display order, including fractional months.
        duration: timedelta | isodate.Duration = isodate.parse_duration(hint)
        seconds: float = duration.total_seconds()
        if isinstance(duration, isodate.Duration):
            seconds += (
                float(duration.years) * 365.25 + float(duration.months) * 30.4375
            ) * 86400
        return seconds, named, grain.representation


class GrainDefault(enum.Enum):
    """A declared default that is not an explicit supported grain.

    NATIVE preserves provider-native behavior; it does not promise physical
    timestamp precision. REJECT requires the caller to make an explicit choice.
    """

    NATIVE = "native"
    REJECT = "reject"


@dataclass(frozen=True)
class Dimension:
    """A unique catalog member with declared query capabilities.

    ``name`` is the stable selection key; changing its meaning requires a new
    SemanticView.selection_identity_version. ``id`` is provider-private and
    ``verbose_name`` is display-only. Dimension and metric names must be unique
    and disjoint. A query returns one column per selected member name.

    Terms: a *native* operand (``grain=None``) is the provider's own value of
    the member, with no bucketing added by Superset. A *grained* operand names
    one of ``grains``.

    * ``grains`` contains supported explicit buckets; an empty set grants none.
    * ``allows_default_grain`` permits every native operand: grouping, ordering
      and ranking by the native value, native filter leaves and native value
      lookups. When it is false only grained operands are accepted.
    * ``omitted_grain`` resolves a grouping request that names no grain:
      NATIVE (only when ``allows_default_grain``), REJECT or an allowed grain.
    * ``ungrained_filter`` resolves the operand of filters the host adds
      without a grain, such as dashboard time ranges and series-limit bounds,
      and of value lists: NATIVE (only when ``allows_default_grain``), REJECT
      or an allowed grain. Range filters take it from the catalog member, so
      a value narrowed by ``get_compatible_dimensions`` governs only
      non-range filters; value lists use the catalog member. A provider whose metrics
      answer a member only by whole periods refuses a range bound inside a
      period with ``UNALIGNED_TIME_RANGE``, judged from the query's metrics,
      whatever grain the range leaf carries.

    Filter semantics:

    * Range operators (``>``, ``>=``, ``<``, ``<=``) compare the member's raw
      value, whatever grain the leaf carries. A dashboard time range on a
      grain-only member therefore keeps mid-period rows; it never compares
      bucket starts.
    * Equality and membership operators on a grained leaf compare bucket
      labels: the value is a bucket start, as when a user clicks a bucket. On a
      native leaf they compare the native value.
    * A provider that cannot render a leaf with these semantics refuses it;
      a range bound inside a period the metrics answer only whole is refused
      with ``UNALIGNED_TIME_RANGE``.
    * Time zone and DST handling (bucket boundaries, the bucketing zone, naive
      bounds against zone-aware columns) are provider-declared conventions,
      not part of this contract; see ``Grain``.
    * Time-axis and series-limit ranges the host adds are half-open
      ``[start, end)`` datetime bounds, also for DATE members; other
      time-range filters on a DATE member carry ``date`` values. Explicit
      native predicates never inherit the omission defaults.

    Providers narrow capabilities for selected-metric context before execution.
    Metadata and display labels are excluded from equality; capabilities and
    defaults are included because they affect query meaning. Membership is by
    stable name and provider ID, not full dataclass equality: contextual support
    can be narrower than the catalog. Use ``catalog_selection`` to validate a
    caller operand against provider-owned metadata.
    """

    id: str
    name: str
    type: pa.DataType
    definition: str | None = None
    description: str | None = None
    grains: frozenset[Grain] = field(default_factory=frozenset)
    allows_default_grain: bool = True
    omitted_grain: Grain | GrainDefault = GrainDefault.NATIVE
    ungrained_filter: Grain | GrainDefault = GrainDefault.NATIVE
    verbose_name: str | None = field(default=None, compare=False)
    metadata: dict[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        """Reject mutable capabilities or defaults outside the declared envelope."""
        if not isinstance(self.grains, frozenset) or not all(
            isinstance(grain, Grain) for grain in self.grains
        ):
            raise ValueError("Dimension grains must be a frozenset of Grain values")
        if any(g.kind == "calendar" for g in self.grains) and not (
            pa.types.is_date(self.type) or pa.types.is_timestamp(self.type)
        ):
            raise ValueError("Calendar grains require a date or timestamp dimension")
        default: Grain | GrainDefault
        for default in (self.omitted_grain, self.ungrained_filter):
            if default is GrainDefault.REJECT:
                continue
            if default is GrainDefault.NATIVE and self.allows_default_grain:
                continue
            if isinstance(default, Grain) and default in self.grains:
                continue
            raise ValueError("Dimension default is outside its declared support")

    @property
    def grain_options(self) -> list[GrainOption]:
        """Project this member's supported choices without provider definitions."""
        labels: Counter[str] = Counter(g.name for g in self.grains)
        options: list[GrainOption] = []
        grain: Grain
        for grain in sorted(self.grains, key=Grains._display_order):
            key: str = grain.representation
            label: str = grain.name
            if grain.kind == "standard":
                options.append(
                    {"id": key, "kind": "standard", "label": label, "duration": key}
                )
                continue
            if labels[label] > 1:
                label = f"{label} ({grain.calendar_name})"
                while label in labels:
                    label += f" ({key})"
                labels[label] += 1
            option: CalendarGrainOption = {
                "id": key,
                "kind": "calendar",
                "label": label,
            }
            if grain.nominal_duration is not None:
                option["nominal_duration"] = grain.nominal_duration
            options.append(option)
        return options


@dataclass(frozen=True)
class DimensionSelection:
    """A catalog reference and explicit query bucketing, separate from metadata.

    None requests the native value, not an omitted host request. The host
    resolves omission from the declared defaults before constructing this value.
    Providers must still validate membership and current contextual support
    against their own catalog with ``catalog_selection``; a caller-supplied
    dimension is not authority to grant support.

    Raises ``TypeError`` when ``dimension`` is not a ``Dimension``, and
    ``SemanticQueryRejectedError`` with ``UNSUPPORTED_QUERY`` when the grain is
    outside the supplied dimension's envelope.
    """

    dimension: Dimension
    grain: Grain | None = None

    def __post_init__(self) -> None:
        """Reject selections outside the supplied capability envelope."""
        if not isinstance(self.dimension, Dimension):
            raise TypeError("DimensionSelection requires a catalog Dimension")
        if (self.grain is None and not self.dimension.allows_default_grain) or (
            self.grain is not None and self.grain not in self.dimension.grains
        ):
            raise SemanticQueryRejectedError(SemanticQueryErrorCode.UNSUPPORTED_QUERY)

    @property
    def name(self) -> str:
        """Return the stable result and selection name, without a grain suffix."""
        return self.dimension.name

    @property
    def type(self) -> pa.DataType:
        """Return the declared value type for result assembly."""
        return self.dimension.type


def catalog_selection(
    selection: DimensionSelection, dimensions: Iterable[Dimension]
) -> DimensionSelection:
    """Bind a caller selection to provider-owned identity and capability support.

    Full Dimension equality is not a membership check: a host can narrow the
    capability envelope. Validate the chosen grain against the catalog instead.

    Bind grouping, ordering and ranking operands against the dimensions
    narrowed for the query's metrics (``get_compatible_dimensions``). Bind
    range filter operands (``>``, ``>=``, ``<``, ``<=``), which compare raw
    values, against the full catalog: a time range stays valid on a dimension
    whose grains the metrics narrow. Every other filter operand, native or
    grained (equality, membership, pattern and null checks), binds like
    grouping operands.

    Every refusal (unknown or ambiguous member, unsupported grain, native
    operand where native selection is not allowed) raises
    ``SemanticQueryRejectedError`` with ``INVALID_QUERY``, so providers report
    forged operands consistently.
    """
    # Equal calendar IDs can carry conflicting revisions. Preserve multiplicity
    # for those requests, while repeated identical ISO entries bind as before.
    grain: Grain | None = selection.grain
    named: bool = grain is not None and grain.kind == "calendar"
    matches: list[Dimension] = [
        dimension for dimension in dimensions if dimension.name == selection.name
    ]
    # Unknown or ambiguous names, and an id the provider did not issue, refuse.
    if len(matches if named else set(matches)) != 1:
        raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_QUERY)
    dimension: Dimension = matches[0]
    if dimension.id != selection.dimension.id:
        raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_QUERY)
    if (selection.grain is None and not dimension.allows_default_grain) or (
        selection.grain is not None and selection.grain not in dimension.grains
    ):
        raise SemanticQueryRejectedError(SemanticQueryErrorCode.INVALID_QUERY)
    # An ID survives a definition change. Only the catalog owns its revision.
    if named:
        grain = next(candidate for candidate in dimension.grains if candidate == grain)
    return DimensionSelection(dimension, grain)


class AggregationType(str, enum.Enum):
    """
    Aggregation function applied by a metric.

    Additivity (across an arbitrary set of grouping dimensions):
    * ``SUM``, ``COUNT``: fully additive — sub-group sums roll up via ``sum``.
    * ``MIN``, ``MAX``: roll up via ``min`` / ``max`` of sub-group values.
    * ``AVG``, ``COUNT_DISTINCT``, ``OTHER``: not safely roll-uppable from
      sub-aggregates without auxiliary data.
    """

    SUM = "SUM"
    COUNT = "COUNT"
    MIN = "MIN"
    MAX = "MAX"
    AVG = "AVG"
    COUNT_DISTINCT = "COUNT_DISTINCT"
    OTHER = "OTHER"


@dataclass(frozen=True)
class Metric:
    """
    An aggregated member of a semantic view.

    Member identity follows the same rule as :class:`Dimension`: ``name`` is the
    stable selection key, ``verbose_name`` is display only, and ``id`` is
    provider-private. Metric names must be unique within a view, and must not
    collide with dimension names, because the host resolves a selection against
    both member sets by ``name``.

    Attributes:
        id: Provider-private identifier; not part of the host contract.
        name: Stable selection key, unique within the view.
        type: Arrow type of the aggregated values.
        definition: Provider-specific expression, for display and debugging.
        description: Optional human-readable description.
        aggregation: Aggregation this metric applies, when the provider can
            declare it; ``None`` means "unspecified", not "none applied".
        verbose_name: Display label; ignored for equality.
        d3format: Optional display format hint; ignored for equality.
        metadata: Free-form provider metadata; ignored for equality.
    """

    id: str
    name: str
    type: pa.DataType

    definition: str
    description: str | None = None
    aggregation: AggregationType | None = None
    verbose_name: str | None = field(default=None, compare=False)
    d3format: str | None = field(default=None, compare=False)
    metadata: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class AdhocExpression:
    id: str
    definition: str


class Operator(str, enum.Enum):
    """
    Comparison applied by a :class:`Filter`.

    **NULL semantics.** ``None`` is not a valid operand for a comparison
    operator. In SQL, ``= NULL``, ``!= NULL``, ``IN (NULL)`` and
    ``NOT IN (NULL)`` are never true, so a provider that renders or binds
    ``None`` through one of them silently drops every row the user asked for,
    with no error. Nullness is expressed with :attr:`IS_NULL` and
    :attr:`IS_NOT_NULL`, which take no operand.

    **Empty membership.** An empty collection follows SQL predicate semantics at
    the filter's position: :attr:`IN` with no values is FALSE and :attr:`NOT_IN`
    with no values is TRUE, for NULL values too. Filtering is applied before
    aggregation, so an ungrouped aggregate over no matching rows still returns one
    row (``COUNT`` is 0). Providers must not render an empty SQL list, which many
    dialects reject; render a constant or an equivalent native predicate instead.

    Splitting a ``None`` operand out into those predicates is the host's
    responsibility, so that every provider sees the same already-normalized
    filter set instead of reimplementing the rewrite. Mixed positive membership
    selections use :class:`OrFilter` to combine non-NULL membership with
    :attr:`IS_NULL`; providers must render both branches of the group.
    """

    EQUALS = "="
    NOT_EQUALS = "!="
    GREATER_THAN = ">"
    LESS_THAN = "<"
    GREATER_THAN_OR_EQUAL = ">="
    LESS_THAN_OR_EQUAL = "<="
    IN = "IN"
    NOT_IN = "NOT IN"
    LIKE = "LIKE"
    NOT_LIKE = "NOT LIKE"
    ILIKE = "ILIKE"
    NOT_ILIKE = "NOT ILIKE"
    IS_NULL = "IS NULL"
    IS_NOT_NULL = "IS NOT NULL"
    ADHOC = "ADHOC"


FilterValues = str | int | float | bool | datetime | date | time | timedelta | None


class PredicateType(enum.Enum):
    """
    The stage a filter applies to.

    ``HAVING`` is reserved. The host does not send HAVING predicates for chart
    data, and a provider may reject one.
    """

    WHERE = "WHERE"
    HAVING = "HAVING"


@dataclass(frozen=True, order=True)
class Filter:
    type: PredicateType
    column: DimensionSelection | Metric | None
    operator: Operator
    value: FilterValues | tuple[FilterValues, ...] | frozenset[FilterValues]


@dataclass(frozen=True)
class OrFilter:
    """A parenthesized disjunction of at least two leaves in one predicate stage.

    Query filter collections combine their members with AND. A group is one member
    of that collection and combines its leaves with OR. Nested groups are unsupported.
    Providers must render these groups in query and group-limit filters. Sort leaves
    deterministically when rendering, keeping each bound value paired with its
    predicate; frozenset iteration order is not stable across processes.
    """

    filters: frozenset[Filter]

    def __post_init__(self) -> None:
        """Reject mutable, empty, nested, or mixed WHERE/HAVING groups."""
        if not isinstance(self.filters, frozenset) or len(self.filters) < 2:
            raise ValueError("OrFilter requires a frozenset of at least two leaves")
        if not all(isinstance(leaf, Filter) for leaf in self.filters):
            raise ValueError("OrFilter only accepts Filter leaves")
        if len({leaf.type for leaf in self.filters}) != 1:
            raise ValueError("OrFilter leaves must share one predicate stage")


FilterExpression: TypeAlias = Filter | OrFilter


class OrderDirection(enum.Enum):
    ASC = "ASC"
    DESC = "DESC"


OrderTuple: TypeAlias = tuple[
    Metric | DimensionSelection | AdhocExpression, OrderDirection
]


@dataclass(frozen=True)
class GroupLimit:
    """
    Limit query to top/bottom N combinations of specified dimensions.

    The `filters` parameter allows specifying separate filter constraints for the
    group limit subquery. This is useful when you want to determine the top N groups
    using different criteria (e.g., a different time range) than the main query.

    For example, you might want to find the top 10 products by sales over the last
    30 days, but then show daily sales for those products over the last 7 days.
    """

    dimensions: list[DimensionSelection]
    top: int
    metric: Metric | None
    direction: OrderDirection = OrderDirection.DESC
    group_others: bool = False
    filters: set[FilterExpression] | None = None


@dataclass(frozen=True)
class SemanticRequest:
    """
    Represents a request made to obtain semantic results.

    This could be a SQL query, an HTTP request, etc.
    """

    type: str
    definition: str


@dataclass(frozen=True)
class SemanticResult:
    """
    Represents the results of a semantic query.

    This includes any requests (SQL queries, HTTP requests) that were performed in order
    to obtain the results, in order to help troubleshooting.

    **Count results.** A row count is one row with one integer column named
    ``rowcount``, holding the size of the requested result window (see
    :class:`SemanticQuery`). The host preserves the provider's column name;
    Superset's table consumers read ``data[0].rowcount``, so a different name
    does not supply their pagination total. An empty window is the cell ``0``:
    not an empty table, ``None`` or a missing column. A count that cannot be
    established exactly is an error
    (``superset_core.semantic_layers.errors.SemanticResultCompletenessError``,
    as incomplete or unverified), never an estimate, the length of a fetched
    page or a zero standing in for "unknown".

    **Value lists.** A distinct-value result has one column, named after the
    dimension. ``SemanticView.get_values`` must return the complete matching
    distinct domain or raise ``SemanticResultCompletenessError``. Consumers
    may rely on that complete-or-raise contract when the call succeeds; this
    result type carries no separate completeness-evidence field. A provider
    must raise if its own page size, transport cap or other ceiling may have
    omitted matching values.

    ``get_values`` takes no limit. The host obtains the complete filtered set,
    sorts it and then applies its suggestion limit. For a positive limit, a
    successful host list shorter than it is the complete matching set; an empty
    one then means no value matches. A list exactly as long as the limit may
    have been cut and does not prove that more values exist. Providers must not silently
    return a bounded subset through ``get_values``; a bounded suggestion API
    with different completeness semantics is not defined by this signature.

    These guarantees belong to one observation. A count and a page fetched
    separately may see different source states; nothing here promises a snapshot
    across requests, and ordering is not isolation.
    """

    requests: list[SemanticRequest]
    results: pa.Table


@dataclass(frozen=True)
class SemanticQuery:
    """
    Represents a semantic query.

    **Ordering applies before limit and offset.** A provider must sort the full
    result set by ``order`` and only then apply ``offset`` and ``limit``.
    Truncating first and sorting the truncated page returns a different, and
    wrong, answer. ``order`` entries are ``(member, direction)`` pairs whose
    member must be defined by the view; an adhoc expression is only a valid
    order key for a view declaring ``ADHOC_EXPRESSIONS_IN_ORDERBY``. NULL placement
    and the order of rows tied on every order key are provider-defined.

    **Default chronological order.** When ``order`` is empty (``None`` or
    ``[]``) and ``dimensions`` includes a date, timestamp or time dimension, the
    host sorts ascending by the first such dimension in ``dimensions`` (by list
    position, not ``SemanticView.preferred_temporal_dimension``), before
    ``offset`` and ``limit``. The SDK does not specify NULL placement or tie
    order; a provider's placement is kept as returned, and a cache-served rollup
    keeps the provider's rows but may order NULL and tied rows differently.
    The host applies this default both to the ``get_table`` query it sends the
    provider and to results it serves from its cache. It is a default, never a
    prefix: a non-empty ``order`` is used exactly as given. A ``get_table`` call
    therefore receives an empty ``order`` only when no temporal dimension is
    selected, and may then return rows in any order. ``get_row_count`` gets no
    default, since order cannot change a count.

    **What a count counts.** The *matching result* of a query is its rows at
    the requested grain after ``filters``, grouping and ``group_limit``, before
    ``order``, ``offset`` and ``limit``. The *requested result window* is that
    result, ordered, with ``offset`` rows skipped and at most ``limit`` rows
    kept. A row count is the number of rows in the requested result window. For
    a matching result of 123 rows: no limit and no offset counts 123;
    ``limit=50`` counts 50; ``limit=50, offset=100`` counts 23; ``limit=50,
    offset=150`` counts 0. ``limit=None`` means no limit and an absent or ``0``
    ``offset`` means no offset, so a query with neither counts its whole
    matching result; that unrestricted total is the count of no other query.
    Rows are rows of the result, never underlying facts or metric values:
    10,000 facts that aggregate to 12 groups count 12. A count validates the
    same shape ``get_table`` would, the shape being members, ``filters``,
    ``group_limit``, ``limit`` and ``offset`` but not ``order``, so a query the
    table would reject, such as an offset on a view without ``ROW_OFFSET``, is
    rejected by the count as well, and a count is accepted whenever the table
    query would be; a count never widens what may be asked.

    ``group_limit`` is a separate ranking, with its own metric, direction and
    optional filters.

    Attributes:
        metrics: Selected metrics, resolved by ``name``.
        dimensions: Selected dimensions with explicit bucketing, one per name.
        filters: Predicate set; see :class:`Operator` for NULL handling.
        order: Sort keys applied before ``offset``/``limit``.
        limit: Maximum rows to return after ordering, or ``None`` for no limit.
        offset: Rows to skip after ordering, before ``limit``.
        group_limit: Optional top/bottom-N restriction over dimension groups.
        selection_identity_version: Identity format of the saved selection this
            query was built from, validated against the view.
    """

    metrics: list[Metric]
    dimensions: list[DimensionSelection]
    filters: set[FilterExpression] | None = None
    order: list[OrderTuple] | None = None
    limit: int | None = None
    offset: int | None = None
    group_limit: GroupLimit | None = None
    selection_identity_version: str | None = None
