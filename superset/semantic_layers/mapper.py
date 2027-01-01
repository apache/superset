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

"""
Functions for mapping `QueryObject` to semantic layers.

These functions validate and convert a `QueryObject` into one or more `SemanticQuery`,
which are then passed to semantic layer implementations for execution, returning a
single dataframe.

"""

import logging
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, tzinfo
from time import time as current_time
from typing import Any, cast, ParamSpec, TypeGuard, TypeVar
from zoneinfo import ZoneInfo

import isodate
import numpy as np
import pyarrow as pa
from flask_babel import gettext as _, ngettext
from superset_core.semantic_layers.types import (
    AdhocExpression,
    Dimension,
    DimensionSelection,
    Filter,
    FilterExpression,
    FilterValues,
    Grain,
    Grains,
    GroupLimit,
    Metric,
    Operator,
    OrderDirection,
    OrderTuple,
    OrFilter,
    PredicateType,
    SemanticQuery,
    SemanticResult,
)
from superset_core.semantic_layers.view import SemanticView, SemanticViewFeature

from superset.common.db_query_status import QueryStatus
from superset.common.query_object import QueryObject, selection_version_error
from superset.common.utils.time_range_utils import (
    get_since_until_from_query_object,
    get_since_until_from_time_range,
    get_time_range_from_filters,
)
from superset.connectors.sqla.models import BaseDatasource
from superset.constants import (
    EMPTY_STRING,
    NO_TIME_RANGE,
    NULL_STRING,
    SemanticCacheStatus,
)
from superset.exceptions import QueryObjectValidationError
from superset.models.helpers import QueryResult
from superset.result_set import stringify_extension_columns
from superset.semantic_layers import cache as semantic_cache
from superset.semantic_layers.cache import SemanticCacheOutcome
from superset.semantic_layers.cache_host import build_cache_configuration
from superset.semantic_layers.cache_policy import ContainmentCapabilities
from superset.semantic_layers.cache_repository import ViewMeta
from superset.semantic_layers.capabilities import supported_view_features
from superset.semantic_layers.dimension_resolution import (
    dimensions_by_name,
    DimensionUsage,
    grain_remedy,
    GrainSelectionError,
    resolve_dimensions,
    select_dimension,
    UnrelatedFieldsError,
)
from superset.semantic_layers.exceptions import (
    discover_dimensions,
    discover_metrics,
    DiscoveryTarget,
    execute_semantic_query,
    normalize_provider_request_errors,
    SemanticLayerQueryRejectedError,
)
from superset.semantic_layers.members import members_by_key
from superset.semantic_layers.ordering import (
    unselected_sort_metric,
    unselected_sort_metric_message,
    with_default_order,
)
from superset.superset_typing import (
    AdhocColumn,
    Column,
    FilterValues as QueryFilterValues,
)
from superset.utils.core import (
    FilterOperator,
    get_base_axis_labels,
    QueryObjectFilterClause,
    TIME_COMPARISON,
)
from superset.utils.date_parser import get_past_or_future, is_no_time_range

logger: logging.Logger = logging.getLogger(__name__)

OPERATOR_MAP = {
    FilterOperator.EQUALS.value: Operator.EQUALS,
    FilterOperator.NOT_EQUALS.value: Operator.NOT_EQUALS,
    FilterOperator.GREATER_THAN.value: Operator.GREATER_THAN,
    FilterOperator.LESS_THAN.value: Operator.LESS_THAN,
    FilterOperator.GREATER_THAN_OR_EQUALS.value: Operator.GREATER_THAN_OR_EQUAL,
    FilterOperator.LESS_THAN_OR_EQUALS.value: Operator.LESS_THAN_OR_EQUAL,
    FilterOperator.IN.value: Operator.IN,
    FilterOperator.NOT_IN.value: Operator.NOT_IN,
    FilterOperator.LIKE.value: Operator.LIKE,
    FilterOperator.NOT_LIKE.value: Operator.NOT_LIKE,
    # Case-insensitive matching is passed through to the provider, which
    # resolves it per its own collation rules. There is no capability flag for
    # this yet, so a provider that cannot express it will surface an error.
    FilterOperator.ILIKE.value: Operator.ILIKE,
    FilterOperator.NOT_ILIKE.value: Operator.NOT_ILIKE,
    FilterOperator.IS_NULL.value: Operator.IS_NULL,
    FilterOperator.IS_NOT_NULL.value: Operator.IS_NOT_NULL,
}

# Operators that compare raw values, so their operands bind to the full catalog.
RANGE_FILTER_OPERATORS: frozenset[str] = frozenset(
    {
        FilterOperator.GREATER_THAN.value,
        FilterOperator.LESS_THAN.value,
        FilterOperator.GREATER_THAN_OR_EQUALS.value,
        FilterOperator.LESS_THAN_OR_EQUALS.value,
    }
)

SUPPORTED_FILTER_OPERATORS = frozenset(OPERATOR_MAP) | {
    FilterOperator.TEMPORAL_RANGE.value
}


class SemanticQueryInputError(ValueError):
    """
    A query the semantic view cannot answer as written.

    Raised for selections, filters and time ranges the caller can correct,
    and reported as a 400 at the host boundary; any other exception from
    mapping is a backend fault. It subclasses ``ValueError`` so direct
    callers that catch ``ValueError`` keep working; the base can be dropped
    once those callers catch this type instead.
    """


ParserArguments = ParamSpec("ParserArguments")
Parsed = TypeVar("Parsed")


def _parse_time_input(
    parser: Callable[ParserArguments, Parsed],
    *args: ParserArguments.args,
    **kwargs: ParserArguments.kwargs,
) -> Parsed:
    """Report a date parser's ``ValueError`` as input the caller can correct."""
    try:
        return parser(*args, **kwargs)
    except ValueError as ex:
        raise SemanticQueryInputError(str(ex)) from ex


class ValidatedQueryObjectFilterClause(QueryObjectFilterClause):
    """
    A validated QueryObject filter clause with a string column name.

    The `col` in a `QueryObjectFilterClause` can be either a string (column name) or an
    adhoc column, but we only support the former in semantic layers.
    """

    # overwrite to narrow type; mypy complains about more restrictive typed dicts,
    # but the alternative would be to redefine the object
    col: str  # type: ignore[misc]
    op: str  # type: ignore[misc]


class ValidatedQueryObject(QueryObject):
    """
    A query object that has a datasource defined.
    """

    datasource: BaseDatasource

    # overwrite to narrow type; mypy complains about the assignment since the base type
    # allows adhoc filters, but we only support validated filters here
    filter: list[ValidatedQueryObjectFilterClause]  # type: ignore[assignment]
    series_columns: Sequence[str]  # type: ignore[assignment]
    series_limit_metric: str | None
    # ``_validate_metrics`` rejects adhoc metrics, so by this point every entry
    # is a member name that can key the mapping built by ``members_by_key``.
    metrics: list[str] | None  # type: ignore[assignment]


class IncompleteCalendarDefinitionError(Exception):
    """Execution is valid but there is no stable result identity."""


def calendar_operands(query: SemanticQuery) -> list[tuple[str, DimensionSelection]]:
    """Keep roles distinct when a grouping and a filter use the same field."""
    members: list[tuple[str, DimensionSelection]] = [
        ("group", member) for member in query.dimensions
    ]
    members.extend(
        ("order", member)
        for member, _ in query.order or []
        if isinstance(member, DimensionSelection)
    )
    filters: list[tuple[str, FilterExpression]] = [
        ("filter", item) for item in query.filters or ()
    ]
    if query.group_limit:
        members.extend(("limit", member) for member in query.group_limit.dimensions)
        filters.extend(
            ("limit_filter", item) for item in query.group_limit.filters or ()
        )
    role: str
    predicate: FilterExpression
    for role, predicate in filters:
        members.extend(
            (f"{role}:{leaf.operator.value}", leaf.column)
            for leaf in (
                predicate.filters if isinstance(predicate, OrFilter) else [predicate]
            )
            if isinstance(leaf.column, DimensionSelection)
        )
    return [
        (role, member)
        for role, member in members
        if member.grain and member.grain.kind == "calendar"
    ]


def _dispatch_semantic_query(
    datasource: BaseDatasource,
    dispatcher: Callable[[SemanticQuery], SemanticResult],
    query: SemanticQuery,
    *,
    force: bool = False,
    cacheable: bool = True,
    cache_timeout: int | None = None,
    row_count: bool = False,
) -> SemanticCacheOutcome:
    # Normalize before any store or reuse: a provider may return
    # ``SemanticResult(results=None)`` for zero rows, and a cached ``None``
    # table would break every later transformation of that entry. Order cannot
    # change a row count, so count dispatches skip the default order, and they
    # never reach the cache, whose descriptors assume the default was applied.
    def normalized_dispatcher(dispatched_query: SemanticQuery) -> SemanticResult:
        try:
            result: SemanticResult = execute_semantic_query(
                dispatcher,
                dispatched_query if row_count else with_default_order(dispatched_query),
            )
        except SemanticLayerQueryRejectedError as ex:
            # Operators list refusals (such as UNALIGNED_TIME_RANGE) by code.
            # Name the view and provider only, never filter values.
            logger.warning(
                "Semantic query rejected: code=%s view=%s provider=%s",
                ex.code.value,
                getattr(datasource, "name", None),
                getattr(getattr(datasource, "semantic_layer", None), "type", None),
            )
            raise
        return _coerce_empty_result(result, dispatched_query)

    if (
        row_count
        or not cacheable
        or not semantic_cache.semantic_cache_service.state.effective
        # Containment equality is by ID, not definition. Never reuse across
        # calendar revisions, even when the only dependency is a predicate.
        or calendar_operands(query)
    ):
        return semantic_cache.semantic_cache_service.execute_provider(
            query, normalized_dispatcher
        )
    cache_configuration: tuple[ViewMeta, ContainmentCapabilities] | None = (
        build_cache_configuration(datasource, cache_timeout=cache_timeout)
    )
    if cache_configuration is None:
        return semantic_cache.semantic_cache_service.execute_provider(
            query, normalized_dispatcher
        )
    meta: ViewMeta
    capabilities: ContainmentCapabilities
    meta, capabilities = cache_configuration
    return semantic_cache.semantic_cache_service.execute(
        meta,
        query,
        normalized_dispatcher,
        capabilities=capabilities,
        force=force,
    )


@dataclass(frozen=True)
class _ViewMetadata:
    """One query's member observation, preserving provider iteration order."""

    metrics: tuple[Metric, ...]
    dimensions: tuple[Dimension, ...]

    @classmethod
    def from_view(cls, view: SemanticView, target: DiscoveryTarget) -> "_ViewMetadata":
        return cls(
            tuple(discover_metrics(lambda: view, target)),
            tuple(discover_dimensions(lambda: view, target)),
        )


@normalize_provider_request_errors()
def get_results(query_object: QueryObject) -> QueryResult:
    """
    Run 1+ queries based on `QueryObject` and return the results.

    :param query_object: The QueryObject containing query specifications
    :return: QueryResult compatible with Superset's query interface
    """
    if not query_object.datasource:
        raise ValueError("QueryObject must have a datasource defined.")
    query_object.validate_semantic_time_offsets()
    query_object = cast(ValidatedQueryObject, query_object)
    metadata: _ViewMetadata = _validation_metadata(query_object)

    # Track validation, translation and execution time, excluding discovery.
    start_time: float = current_time()
    # Step 1: Translate the main query followed by any time-offset queries.
    try:
        _validate_query_object(query_object, metadata)
        queries: list[SemanticQuery]
        skipped_filter_columns: frozenset[str]
        queries, skipped_filter_columns = _map_query_object(query_object, metadata)
    except SemanticQueryInputError as ex:
        raise QueryObjectValidationError(str(ex)) from ex

    semantic_view = query_object.datasource.implementation
    dispatcher = (
        semantic_view.get_row_count
        if query_object.is_rowcount
        else semantic_view.get_table
    )

    # Step 2: Execute the main query (first in the list)
    main_query = queries[0]
    main_outcome: SemanticCacheOutcome = _dispatch_semantic_query(
        query_object.datasource,
        dispatcher,
        main_query,
        force=query_object.force_query,
        # Row-count results share the query's logical identity but not its
        # shape: a cached table result would satisfy a row-count lookup (and
        # vice versa) and break server-side pagination. Containment reuse is
        # only defined over tabular results, so row-count dispatches bypass
        # the cache entirely. Nonzero row offsets cannot be reused either;
        # storing those pages would only evict usable first-page descriptors.
        cacheable=not query_object.is_rowcount and not query_object.row_offset,
        cache_timeout=query_object.cache_timeout,
        row_count=query_object.is_rowcount,
    )
    main_result: SemanticResult = main_outcome.result
    main_result = _coerce_empty_result(main_result, main_query)
    # One flag per dispatched semantic query, so the reported provenance
    # covers the offset queries and not only the main one.
    cache_hits: list[bool] = [main_outcome.cache_hit]

    main_df = stringify_extension_columns(main_result.results).to_pandas(
        integer_object_nulls=True,
    )

    # Collect all requests (SQL queries, HTTP requests, etc.) for troubleshooting
    all_requests = list(main_result.requests)

    # If no time offsets, return the main result as-is
    if not query_object.time_offsets or len(queries) <= 1:
        duration = timedelta(seconds=current_time() - start_time)
        return map_semantic_result_to_query_result(
            main_result,
            query_object,
            duration,
            metadata,
            semantic_cache_status=SemanticCacheStatus.from_hits(cache_hits),
            skipped_filter_columns=skipped_filter_columns,
        )

    # Get metric names from the main query
    # These are the columns that will be renamed with offset suffixes
    metric_names = [metric.name for metric in main_query.metrics]

    # Join keys are all columns except metrics
    # These will be used to match rows between main and offset DataFrames
    join_keys = [col for col in main_df.columns if col not in metric_names]

    # Step 3 & 4: Execute each time offset query and join results
    for offset_query, time_offset in zip(
        queries[1:],
        query_object.time_offsets,
        strict=False,
    ):
        # Execute the offset query
        outcome: SemanticCacheOutcome = _dispatch_semantic_query(
            query_object.datasource,
            dispatcher,
            offset_query,
            force=query_object.force_query,
            cacheable=not query_object.is_rowcount and not query_object.row_offset,
            cache_timeout=query_object.cache_timeout,
            row_count=query_object.is_rowcount,
        )
        cache_hits.append(outcome.cache_hit)
        result: SemanticResult = outcome.result
        result = _coerce_empty_result(result, offset_query)

        # Add this query's requests to the collection
        all_requests.extend(result.requests)

        offset_df = stringify_extension_columns(result.results).to_pandas(
            integer_object_nulls=True,
        )
        # A missing join match would upcast int64 offset metrics to float64.
        offset_df = offset_df.astype(
            {
                metric: object
                for metric in metric_names
                if metric in offset_df and offset_df[metric].dtype.kind == "i"
            }
        )

        # Handle empty results - add NaN columns directly instead of merging
        # This avoids dtype mismatch issues with empty DataFrames
        if offset_df.empty:
            # Add offset metric columns with NaN values directly to main_df
            for metric in metric_names:
                offset_col_name = TIME_COMPARISON.join([metric, time_offset])
                main_df[offset_col_name] = np.nan
        elif not join_keys:
            # No dimensions to join on — this is an aggregate-only query
            # (e.g. ``metrics: ["Orders Count"]`` with empty ``columns``),
            # which produces a single-row DataFrame. ``pandas.merge`` on an
            # empty ``on=`` list crashes with ``IndexError`` deep in the
            # join-indexer code, so we lift the offset metric values from
            # the first row of ``offset_df`` straight onto ``main_df``.
            for metric in metric_names:
                offset_col_name = TIME_COMPARISON.join([metric, time_offset])
                main_df[offset_col_name] = (
                    offset_df[metric].iloc[0] if metric in offset_df else np.nan
                )
        else:
            # Rename metric columns with time offset suffix
            # Format: "{metric_name}__{time_offset}"
            # Example: "revenue" -> "revenue__1 week ago"
            offset_df = offset_df.rename(
                columns={
                    metric: TIME_COMPARISON.join([metric, time_offset])
                    for metric in metric_names
                }
            )

            # Step 5: Perform left join on dimension columns
            # This preserves all rows from main_df and adds offset metrics
            # where they match
            main_df = main_df.merge(
                offset_df,
                on=join_keys,
                how="left",
                suffixes=("", "__duplicate"),
            )

            # Clean up any duplicate columns that might have been created
            # (shouldn't happen with proper join keys, but defensive programming)
            duplicate_cols = [
                col for col in main_df.columns if col.endswith("__duplicate")
            ]
            if duplicate_cols:
                main_df = main_df.drop(columns=duplicate_cols)

    # Convert final result to QueryResult
    semantic_result = SemanticResult(
        requests=all_requests,
        results=pa.Table.from_pandas(main_df),
    )
    duration = timedelta(seconds=current_time() - start_time)
    return map_semantic_result_to_query_result(
        semantic_result,
        query_object,
        duration,
        metadata,
        semantic_cache_status=SemanticCacheStatus.from_hits(cache_hits),
        skipped_filter_columns=skipped_filter_columns,
    )


def _coerce_empty_result(
    semantic_result: SemanticResult,
    query: SemanticQuery,
) -> SemanticResult:
    """
    Guard against ``SemanticResult.results is None``.

    Some semantic-layer driver implementations return ``None`` when a query
    produces zero rows (for example, ``snowflake.connector``'s
    ``fetch_arrow_all`` does this). Downstream consumers expect an Arrow table,
    so build an empty one with the columns implied by the query's dimensions
    and metrics.
    """
    if semantic_result.results is not None:
        return semantic_result

    columns = {
        **{dim.name: pa.array([], type=dim.type) for dim in query.dimensions},
        **{metric.name: pa.array([], type=metric.type) for metric in query.metrics},
    }
    return SemanticResult(
        requests=semantic_result.requests,
        results=pa.table(columns),
    )


def _cast_datetime_postprocessing_axes(
    table: pa.Table, query_object: QueryObject
) -> pa.Table:
    """Give resample and Prophet datetime axes without changing DATE series."""
    if not any(
        operation.get("operation") in {"resample", "prophet"}
        for operation in query_object.post_processing
    ):
        return table

    axis_labels: set[str | None] = {
        *get_base_axis_labels(query_object.columns),
        query_object.granularity,
    }
    index: int
    field: pa.Field
    for index, field in enumerate(table.schema):
        if field.name in axis_labels and pa.types.is_date(field.type):
            table = table.set_column(
                index,
                field.with_type(pa.timestamp("ms")),
                table.column(index).cast(pa.timestamp("ms")),
            )
    return table


def map_semantic_result_to_query_result(
    semantic_result: SemanticResult,
    query_object: ValidatedQueryObject,
    duration: timedelta,
    metadata: _ViewMetadata | None = None,
    *,
    semantic_cache_status: SemanticCacheStatus = SemanticCacheStatus.MISS,
    skipped_filter_columns: Collection[str] = (),
) -> QueryResult:
    """
    Convert a SemanticResult to a QueryResult.

    :param semantic_result: Result from the semantic layer
    :param query_object: Original QueryObject (for passthrough attributes)
    :param duration: Time taken to execute the query
    :param metadata: Member snapshot used to validate and execute this query
    :param skipped_filter_columns: Dashboard filter columns that the query's
        metrics and dimensions cannot combine with, so they were not applied
    :return: QueryResult compatible with Superset's query interface
    """
    # Get the query string from requests (typically one or more SQL queries)
    query_str = ""
    if semantic_result.requests:
        # Join all requests for display (could be multiple for time comparisons)
        query_str = "\n\n".join(
            f"-- {req.type}\n{req.definition}" for req in semantic_result.requests
        )

    applied_names: set[str] = {
        dimension.name
        for dimension in (
            metadata.dimensions
            if metadata is not None
            else discover_dimensions(
                lambda: query_object.datasource.implementation,
                DiscoveryTarget.of(query_object.datasource),
            )
        )
    } - set(skipped_filter_columns)
    filter_columns: list[Column] = [filter_["col"] for filter_ in query_object.filter]

    return QueryResult(
        # Core data
        df=stringify_extension_columns(
            _cast_datetime_postprocessing_axes(semantic_result.results, query_object)
        ).to_pandas(integer_object_nulls=True),
        query=query_str,
        duration=duration,
        # Template filters - not applicable to semantic layers
        # (semantic layers don't use Jinja templates)
        applied_template_filters=None,
        # Dashboard (isExtra) filters on columns the view lacks, or that the
        # query's metrics cannot combine with, are reported as rejected;
        # chart-defined ones were refused during validation and mapping.
        applied_filter_columns=[
            column
            for column in filter_columns
            if isinstance(column, str) and column in applied_names
        ],
        rejected_filter_columns=[
            column
            for column in filter_columns
            if not isinstance(column, str) or column not in applied_names
        ],
        # Status - always success if we got here
        # (errors would raise exceptions before reaching this point)
        status=QueryStatus.SUCCESS,
        error_message=None,
        errors=None,
        # Time range - pass through from original query_object
        from_dttm=query_object.from_dttm,
        to_dttm=query_object.to_dttm,
        semantic_cache_status=semantic_cache_status.value,
    )


def _normalize_column(column: str | AdhocColumn, dimension_names: set[str]) -> str:
    """
    Normalize a column to its dimension name.

    Columns can be either:
    - A string (dimension name directly)
    - An AdhocColumn with isColumnReference=True and sqlExpression containing the
      dimension name
    """
    if isinstance(column, str):
        return column

    # Handle column references (e.g., from time-series charts)
    if column.get("isColumnReference") and (sql_expr := column.get("sqlExpression")):
        if sql_expr in dimension_names:
            return sql_expr

    raise SemanticQueryInputError(
        "Adhoc dimensions are not supported in Semantic Views. Choose a "
        "dimension defined in the semantic view, or use a dataset for custom "
        "SQL columns."
    )


def _refuse_unreachable_dimensions(
    names: Sequence[object],
    catalog: dict[str, Dimension],
    contextual: dict[str, Dimension],
    *,
    has_metrics: bool,
) -> None:
    """Refuse fields the query's context excludes, saying what to change.

    A provider that narrows the catalog for the query instead of refusing
    never reaches its own wording, so the host names the fields. The host sees
    only that the context lacks a name: the wording follows providers that
    narrow by the selected metrics. A name the catalog lacks is a different
    problem, left to dimension resolution.
    """
    unreachable: list[str] = list(
        dict.fromkeys(
            name
            for name in names
            if isinstance(name, str) and name in catalog and name not in contextual
        )
    )
    if not unreachable:
        return
    fields: str = ", ".join(f"'{name}'" for name in unreachable)
    if has_metrics:
        raise UnrelatedFieldsError(
            ngettext(
                "%(fields)s can't be reached from the selected metrics. "
                "Remove it, or choose a dimension these metrics share.",
                "%(fields)s can't be reached from the selected metrics. "
                "Remove them, or choose dimensions these metrics share.",
                len(unreachable),
                fields=fields,
            )
        )
    raise UnrelatedFieldsError(
        ngettext(
            "%(fields)s can't be combined with the other selected fields. "
            "Remove it, or choose fields the semantic view relates.",
            "%(fields)s can't be combined with the other selected fields. "
            "Remove them, or choose fields the semantic view relates.",
            len(unreachable),
            fields=fields,
        )
    )


def map_query_object(query_object: ValidatedQueryObject) -> list[SemanticQuery]:
    """Map a query using a fresh observation of the provider's metadata."""
    metadata: _ViewMetadata = _ViewMetadata.from_view(
        query_object.datasource.implementation,
        DiscoveryTarget.of(query_object.datasource),
    )
    return _map_query_object(query_object, metadata)[0]


def _map_query_object(
    query_object: ValidatedQueryObject, metadata: _ViewMetadata
) -> tuple[list[SemanticQuery], frozenset[str]]:
    """Use the same members for the main query and every time comparison.

    Also return the dashboard filter columns skipped because the provider says
    the query's metrics and dimensions cannot combine with them.
    """
    view_metrics: tuple[Metric, ...] = metadata.metrics
    view_dimensions: tuple[Dimension, ...] = metadata.dimensions

    all_metrics: dict[str, Metric] = members_by_key(view_metrics)
    all_dimensions: dict[str, Dimension] = dimensions_by_name(view_dimensions)

    validate_filter_columns(query_object.filter, all_dimensions, all_metrics)

    # Normalize columns (may be dicts with isColumnReference=True for time-series)
    dimension_names = set(all_dimensions.keys())
    normalized_column_order: list[str] = list(
        dict.fromkeys(
            _normalize_column(column, dimension_names)
            for column in query_object.columns
        )
    )
    normalized_columns: set[str] = set(normalized_column_order)

    metrics = [all_metrics[metric] for metric in (query_object.metrics or [])]

    grouping_grains: dict[str, Grain | None] = _grouping_grains(
        query_object, all_dimensions, view_dimensions, normalized_columns
    )
    grouping_dimensions: dict[str, DimensionSelection] = resolve_dimensions(
        view_dimensions,
        usage=DimensionUsage.GROUP,
        grouping_grains=grouping_grains,
        names=normalized_column_order,
    )
    filter_time_axis: str | None = _get_time_axis_column(query_object, all_dimensions)
    # Catalog capabilities are a union. The provider declares the narrower
    # support for this metric/dimension combination before operands are emitted.
    if (
        normalized_columns
        or query_object.filter
        or query_object.orderby
        or query_object.series_columns
        or filter_time_axis
    ):
        view_dimensions = tuple(
            execute_semantic_query(
                query_object.datasource.implementation.get_compatible_dimensions,
                set(metrics),
                set(grouping_dimensions.values()),
            )
        )
    contextual_dimensions: dict[str, Dimension] = dimensions_by_name(view_dimensions)
    # Dashboard (isExtra) column filters and cross-filters the context excludes
    # are skipped and reported, as for fields the view lacks; the chart's own
    # predicates and dashboard time ranges fail closed.
    skipped_filter_columns: set[str] = set()
    filter_: ValidatedQueryObjectFilterClause
    for filter_ in query_object.filter:
        if (
            filter_["col"] in all_dimensions
            and filter_["col"] not in contextual_dimensions
            and not _is_sent_no_op_time_range(filter_)
        ):
            # A skipped time range would leave all-time results under an
            # indicator that cannot show it as incompatible, so it refuses.
            if (
                filter_.get("isExtra")
                and filter_["op"] != FilterOperator.TEMPORAL_RANGE.value
            ):
                skipped_filter_columns.add(filter_["col"])
                continue
            raise SemanticQueryInputError(
                f"The filter on '{filter_['col']}' can't be combined with the "
                "selected metrics and dimensions. Remove the filter, or filter "
                "on a dimension they share."
            )
    # Range operands compare raw values, so they bind against the catalog's
    # definition of each field the context keeps, not its narrowed grains.
    range_dimensions: dict[str, Dimension] = {
        name: all_dimensions.get(name, dimension)
        for name, dimension in contextual_dimensions.items()
    }
    order_names: list[str] = [
        element
        for element, _ascending in query_object.orderby
        if isinstance(element, str) and element not in all_metrics
    ]
    # Before the time-bounds refusal, so a grouped time column is named too.
    _refuse_unreachable_dimensions(
        [
            *normalized_column_order,
            *order_names,
            *(query_object.series_columns if query_object.series_limit else []),
        ],
        all_dimensions,
        contextual_dimensions,
        has_metrics=bool(metrics),
    )
    catalog_names: frozenset[str] = frozenset(all_dimensions)
    all_dimensions = contextual_dimensions
    # Time bounds on an excluded time column refuse, whoever supplied them.
    time_axis_excluded: bool = bool(
        filter_time_axis
        and filter_time_axis not in all_dimensions
        and any(
            bound is not None
            for bound in (
                query_object.from_dttm,
                query_object.to_dttm,
                query_object.inner_from_dttm,
                query_object.inner_to_dttm,
            )
        )
    )
    if time_axis_excluded and filter_time_axis not in catalog_names:
        # A column the view lacks is not an unrelated field.
        raise QueryObjectValidationError(
            "The time column is not supported in this query."
        )
    if time_axis_excluded:
        raise UnrelatedFieldsError(
            _(
                "The time range on '%(column)s' can't be combined with the "
                "selected metrics and dimensions. Remove the time range, use "
                "a different time column, or choose fields that share "
                "'%(column)s'.",
                column=filter_time_axis,
            )
        )
    validate_filter_columns(query_object.filter, all_dimensions, all_metrics)
    grouping_dimensions = resolve_dimensions(
        view_dimensions,
        usage=DimensionUsage.GROUP,
        grouping_grains=grouping_grains,
        names=normalized_column_order,
    )
    dimensions: list[DimensionSelection] = list(grouping_dimensions.values())
    order: list[OrderTuple] = _get_order_from_query_object(
        query_object,
        all_metrics,
        resolve_dimensions(
            view_dimensions,
            usage=DimensionUsage.ORDER,
            grouping_grains=grouping_grains,
            names=order_names,
        ),
    )
    limit = query_object.row_limit
    offset = query_object.row_offset

    group_limit = _get_group_limit_from_query_object(
        query_object,
        all_metrics,
        all_dimensions=all_dimensions,
        range_dimensions=range_dimensions,
        view_dimensions=view_dimensions,
        ranking_dimensions=resolve_dimensions(
            view_dimensions,
            usage=DimensionUsage.SERIES_LIMIT,
            grouping_grains=grouping_grains,
            names=query_object.series_columns if query_object.series_limit else [],
        ),
    )

    offset_axis_column: str | None = _get_time_axis_column(query_object, all_dimensions)
    queries = []
    for time_offset in [None] + query_object.time_offsets:
        filters = _get_filters_from_query_object(
            query_object,
            time_offset,
            all_dimensions,
            is_time_series=offset_axis_column in normalized_columns,
            view_dimensions=view_dimensions,
            range_dimensions=range_dimensions,
        )
        queries.append(
            SemanticQuery(
                metrics=metrics,
                dimensions=dimensions,
                filters=filters,
                order=order,
                limit=limit,
                offset=offset,
                group_limit=group_limit,
                selection_identity_version=query_object.extras.get(
                    "semantic_selection_version"
                ),
            )
        )

    if calendar_operands(queries[0]) and (
        query_object.time_offsets
        or any(
            op and op.get("operation") == "prophet"
            for op in query_object.post_processing or []
        )
    ):
        raise GrainSelectionError(
            "Time comparisons and forecasts require a standard time grain."
        )
    return queries, frozenset(skipped_filter_columns)


def _get_filters_from_query_object(
    query_object: ValidatedQueryObject,
    time_offset: str | None,
    all_dimensions: dict[str, Dimension],
    *,
    is_time_series: bool = False,
    view_dimensions: tuple[Dimension, ...] = (),
    range_dimensions: dict[str, Dimension] | None = None,
) -> set[FilterExpression]:
    """
    Extract all filters from the query object, including time range filters.

    This simplifies the complexity of from_dttm/to_dttm/inner_from_dttm/inner_to_dttm
    by converting all time constraints into filters. ``range_dimensions`` holds
    the catalog definitions that range operands bind against.
    """
    filters: set[FilterExpression] = set()

    # 1. Add fetch values predicate if present
    if (
        query_object.apply_fetch_values_predicate
        and query_object.datasource.fetch_values_predicate
    ):
        filters.add(
            Filter(
                type=PredicateType.WHERE,
                column=None,
                operator=Operator.ADHOC,
                value=query_object.datasource.fetch_values_predicate,
            )
        )

    # 2. Add time range filter based on from_dttm/to_dttm
    # For time offsets, this automatically calculates the shifted bounds
    time_filters: set[Filter] = _get_time_filter(
        query_object,
        time_offset,
        range_dimensions if range_dimensions is not None else all_dimensions,
    )
    filters.update(time_filters)

    # 3. Add filters from query_object.extras (WHERE and HAVING clauses)
    extras_filters = _get_filters_from_extras(query_object.extras)
    filters.update(extras_filters)

    replaced_time_axis: str | None = (
        _get_time_axis_column(query_object, all_dimensions) if time_filters else None
    )
    filters.update(
        _get_adhoc_filters(
            query_object,
            all_dimensions,
            replaced_time_axis,
            replace_all_axis_ranges=time_offset is not None and is_time_series,
            time_shift=time_offset if not is_time_series else None,
            view_dimensions=view_dimensions,
            range_dimensions=range_dimensions,
        )
    )

    return filters


def _get_adhoc_filters(
    query_object: ValidatedQueryObject,
    all_dimensions: dict[str, Dimension],
    replaced_time_axis: str | None,
    *,
    replace_all_axis_ranges: bool = False,
    time_shift: str | None = None,
    view_dimensions: tuple[Dimension, ...] = (),
    range_dimensions: dict[str, Dimension] | None = None,
) -> set[FilterExpression]:
    """Replace axis predicates with the factory-derived bounds.

    Match its original expression before parsing: relative clocks, time shifts
    and custom anchors can make a second evaluation differ from those bounds.
    Time-series offsets and separate inner-bound queries replace all ranges on
    the selected axis. Non-series offsets shift remaining temporal ranges
    independently, matching the SQL-dataset comparison paths.
    """
    replaced_range: str | None = (
        _parse_time_input(
            get_time_range_from_filters,
            query_object.time_range,
            query_object.filter,
            query_object.columns,
        )
        if replaced_time_axis is not None
        else None
    )
    filters: set[FilterExpression] = set()
    converted: set[FilterExpression] | None
    for filter_ in query_object.filter:
        if (
            replaced_time_axis is not None
            and filter_["op"] == FilterOperator.TEMPORAL_RANGE.value
            and filter_["col"] == replaced_time_axis
            and (replace_all_axis_ranges or filter_.get("val") == replaced_range)
        ):
            continue
        converted = _convert_query_object_filter(
            filter_,
            all_dimensions,
            time_shift=time_shift,
            view_dimensions=view_dimensions,
            range_dimensions=range_dimensions,
        )
        if converted:
            filters.update(converted)
    return filters


def _get_filters_from_extras(extras: dict[str, Any]) -> set[Filter]:
    """Reject SQL extras even when callers bypass QueryObject validation."""
    if extras.get("where") or extras.get("having"):
        raise SemanticQueryInputError(
            _(
                "SQL WHERE/HAVING expressions are not supported for semantic "
                "views. Remove the SQL clause or use a semantic dimension filter."
            )
        )
    return set()


def _get_time_axis_column(
    query_object: ValidatedQueryObject,
    all_dimensions: dict[str, Dimension],
) -> str | None:
    """
    Determine which selected column is the time-axis (the one a time offset
    applies to).

    Legacy time-series charts encode this as ``query_object.granularity``.
    Modern x-axis charts leave that empty and put the temporal column in
    ``query_object.columns`` instead. Aggregate-only charts that just use a
    ``TEMPORAL_RANGE`` adhoc filter (e.g. for time comparisons) carry the
    temporal column only in ``query_object.filter``; we fall back to that so
    the offset-aware filter path can still find a column to shift.
    """
    if query_object.granularity:
        return query_object.granularity

    dimension_names = set(all_dimensions.keys())

    def is_temporal(name: str) -> bool:
        dim = all_dimensions.get(name)
        return dim is not None and (
            pa.types.is_timestamp(dim.type)
            or pa.types.is_date(dim.type)
            or pa.types.is_time(dim.type)
        )

    for column in query_object.columns or []:
        try:
            name = _normalize_column(column, dimension_names)
        except SemanticQueryInputError:
            continue
        if is_temporal(name):
            return name

    # Last resort: a TEMPORAL_RANGE filter (the shape produced by adhoc
    # time-range filters on aggregate-only charts) carries the temporal
    # column name in its ``col`` field.
    for filter_ in query_object.filter or []:
        if filter_.get("op") != FilterOperator.TEMPORAL_RANGE.value or not isinstance(
            filter_.get("val"), str
        ):
            continue
        col = filter_.get("col")
        if isinstance(col, str) and is_temporal(col):
            return col

    return None


def _get_time_filter(
    query_object: ValidatedQueryObject,
    time_offset: str | None,
    all_dimensions: dict[str, Dimension],
) -> set[Filter]:
    """
    Create a time range filter from the query object.

    This handles both regular queries and time offset queries, simplifying the
    complexity of from_dttm/to_dttm/inner_from_dttm/inner_to_dttm by using the
    same time bounds for both the main query and series limit subqueries.

    The time column is resolved via ``_get_time_axis_column`` so that
    aggregate-only charts that only reference the temporal column inside a
    ``TEMPORAL_RANGE`` adhoc filter still get offset-aware bounds applied.
    """
    filters: set[Filter] = set()

    time_axis_column = _get_time_axis_column(query_object, all_dimensions)
    if not time_axis_column:
        return filters

    time_dimension = all_dimensions.get(time_axis_column)
    if not time_dimension:
        return filters

    # Get the appropriate time bounds based on whether this is a time offset query
    from_dttm, to_dttm = _get_time_bounds(query_object, time_offset)

    if not from_dttm or not to_dttm:
        return filters

    # Create a filter with >= and < operators
    return {
        Filter(
            type=PredicateType.WHERE,
            column=select_dimension(time_dimension, time_dimension.ungrained_filter),
            operator=Operator.GREATER_THAN_OR_EQUAL,
            value=from_dttm,
        ),
        Filter(
            type=PredicateType.WHERE,
            column=select_dimension(time_dimension, time_dimension.ungrained_filter),
            operator=Operator.LESS_THAN,
            value=to_dttm,
        ),
    }


def _get_time_bounds(
    query_object: ValidatedQueryObject,
    time_offset: str | None,
) -> tuple[datetime | None, datetime | None]:
    """
    Get the appropriate time bounds for the query.

    For regular queries (time_offset is None), returns from_dttm/to_dttm.
    For time offset queries, calculates the shifted bounds.

    This simplifies the inner_from_dttm/inner_to_dttm complexity by using
    the same bounds for both main queries and series limit subqueries (Option 1).
    """
    if time_offset is None:
        # Main query: use from_dttm/to_dttm directly
        return query_object.from_dttm, query_object.to_dttm

    # Time offset query: calculate shifted bounds
    # Use from_dttm/to_dttm if available, otherwise try to get from time_range
    outer_from = query_object.from_dttm
    outer_to = query_object.to_dttm

    if not outer_from or not outer_to:
        # Fall back to parsing time_range if from_dttm/to_dttm not set
        outer_from, outer_to = _parse_time_input(
            get_since_until_from_query_object, query_object
        )

    if not outer_from or not outer_to:
        return None, None

    # Apply the offset to both bounds
    offset_from: datetime = _parse_time_input(
        get_past_or_future, time_offset, outer_from
    )
    offset_to: datetime = _parse_time_input(get_past_or_future, time_offset, outer_to)

    return offset_from, offset_to


def _resolve_filter_grain(
    dimension: Dimension,
    raw_value: QueryFilterValues | None,
    filter_grain: str | None,
    explicit_grain: bool,
) -> tuple[DimensionSelection, QueryFilterValues | None]:
    """Resolve filter intent independently of the query's grouping grain."""
    grain: Grain | None = _convert_time_grain(filter_grain)
    if explicit_grain and filter_grain is not None and grain is None:
        raise GrainSelectionError("The filter time grain is not supported.")
    selection: DimensionSelection = select_dimension(
        dimension, grain if explicit_grain else dimension.ungrained_filter
    )
    if filter_grain:
        if (
            isinstance(raw_value, (int, float))
            and not isinstance(raw_value, bool)
            and (
                pa.types.is_timestamp(dimension.type)
                or pa.types.is_date(dimension.type)
            )
        ):
            # Chart-data temporal records use Unix milliseconds, not seconds.
            raw_value = datetime.fromtimestamp(raw_value / 1000, tz=ZoneInfo("UTC"))
            if _timestamp_target_tz(dimension.type) is None:
                raw_value = raw_value.replace(tzinfo=None)

    return selection, raw_value


def _convert_query_object_filter(
    filter_: ValidatedQueryObjectFilterClause,
    all_dimensions: dict[str, Dimension],
    *,
    time_shift: str | None = None,
    view_dimensions: tuple[Dimension, ...] = (),
    range_dimensions: dict[str, Dimension] | None = None,
) -> set[FilterExpression] | None:
    """
    Convert a QueryObject filter dict to a semantic layer Filter.

    Range operands bind against ``range_dimensions`` (catalog definitions);
    bucket and value operands bind against the query's ``all_dimensions``.
    """
    operator_str = filter_["op"]

    # Handle simple column filters
    col = filter_.get("col")
    # Incompatible columns are included in rejected_filter_columns. A sent
    # "No filter" range constrains nothing, so it needs no grain or support.
    if col not in all_dimensions or _is_sent_no_op_time_range(filter_):
        return None

    is_range: bool = operator_str == FilterOperator.TEMPORAL_RANGE.value
    if is_range and "val" not in filter_:
        # Dropping a range that was never sent would widen the results.
        raise QueryObjectValidationError("Must specify a value for this comparison.")

    catalog_dimension: Dimension = (
        range_dimensions[col]
        if range_dimensions is not None
        and (is_range or operator_str in RANGE_FILTER_OPERATORS)
        else all_dimensions[col]
    )
    dimension: DimensionSelection

    # Clients omit ``val`` for unary operators (IS NULL, IS NOT NULL); other
    # operators treat a missing value as ``None``, as native datasets do.
    raw_value: QueryFilterValues | None = filter_.get("val")
    dimension, raw_value = _resolve_filter_grain(
        catalog_dimension, raw_value, filter_.get("grain"), "grain" in filter_
    )

    if is_range:
        return _convert_temporal_range_filter(raw_value, dimension, time_shift)

    operator: Operator | None = OPERATOR_MAP.get(operator_str)
    if not operator:
        # Unknown operator - raise error to prevent unauthorized access
        raise SemanticQueryInputError(f"Unsupported filter operator: {operator_str}")

    value: FilterValues | frozenset[FilterValues]
    if operator in {Operator.IN, Operator.NOT_IN}:
        value = _coerce_list_filter_value(raw_value, dimension)
    elif operator in {Operator.IS_NULL, Operator.IS_NOT_NULL}:
        value = None
    else:
        # Match the native datasource's scalar handling of collection inputs.
        scalar: FilterValues = (
            (raw_value[0] if raw_value else None)
            if isinstance(raw_value, (list, tuple))
            else raw_value
        )
        value = _coerce_scalar_filter_value(scalar, dimension)
        if value is None and operator not in {Operator.EQUALS, Operator.NOT_EQUALS}:
            raise QueryObjectValidationError(
                "Must specify a value for this comparison."
            )

    return _normalize_user_filter(
        Filter(
            type=PredicateType.WHERE,
            column=dimension,
            operator=operator,
            value=value,
        )
    )


def _convert_temporal_range_filter(
    raw_value: QueryFilterValues | None,
    dimension: DimensionSelection,
    time_shift: str | None,
) -> set[FilterExpression] | None:
    """Convert a TEMPORAL_RANGE value to bound filters; no range means none."""
    if not isinstance(raw_value, str) or raw_value == NO_TIME_RANGE:
        return None
    start: datetime | None
    end: datetime | None
    start, end = _parse_time_input(
        get_since_until_from_time_range,
        time_range=raw_value,
        time_shift=time_shift,
    )
    filters: set[FilterExpression] = set()
    if start is not None:
        filters.add(
            Filter(
                type=PredicateType.WHERE,
                column=dimension,
                operator=Operator.GREATER_THAN_OR_EQUAL,
                value=_coerce_scalar_filter_value(start, dimension),
            )
        )
    if end is not None:
        filters.add(
            Filter(
                type=PredicateType.WHERE,
                column=dimension,
                operator=Operator.LESS_THAN,
                value=_coerce_scalar_filter_value(end, dimension),
            )
        )
    return filters or None


def _coerce_list_filter_value(
    raw_value: QueryFilterValues | None, dimension: DimensionSelection
) -> FilterValues | frozenset[FilterValues]:
    """Coerce an IN / NOT IN value, rejecting a missing one like native datasets.

    A missing list must not become IS NULL, which would narrow the results.
    """
    if raw_value is None:
        raise QueryObjectValidationError(
            "Filter value is required for the IN / NOT IN operator."
        )
    # Coerce before deduplicating: equal raw values (0 and False) may differ
    # in validity for the selected dimension's type.
    return (
        frozenset(_coerce_scalar_filter_value(item, dimension) for item in raw_value)
        if isinstance(raw_value, (list, tuple))
        else _coerce_scalar_filter_value(raw_value, dimension)
    )


def _normalize_user_filter(filter_: Filter) -> set[FilterExpression]:
    """Normalize user NULL selections and preserve NULL rows in exclusions.

    An empty ``IN`` is FALSE and an empty ``NOT IN`` is TRUE, NULL rows included,
    at the filter's position in the query. Providers render the constant.
    """
    negated: bool = filter_.operator in {Operator.NOT_EQUALS, Operator.NOT_IN}
    null_filter: Filter = replace(
        filter_,
        operator=Operator.IS_NOT_NULL if negated else Operator.IS_NULL,
        value=None,
    )
    if filter_.value is not None and filter_.operator in {
        Operator.NOT_EQUALS,
        Operator.NOT_LIKE,
        Operator.NOT_ILIKE,
    }:
        return {
            OrFilter(
                frozenset({filter_, replace(null_filter, operator=Operator.IS_NULL)})
            )
        }
    if filter_.operator in {Operator.EQUALS, Operator.NOT_EQUALS}:
        return {null_filter} if filter_.value is None else {filter_}
    if filter_.operator not in {Operator.IN, Operator.NOT_IN}:
        return {filter_}

    values: frozenset[FilterValues] = (
        frozenset(filter_.value)
        if isinstance(filter_.value, (tuple, frozenset))
        else frozenset({filter_.value})
    )
    if not values:
        return {replace(filter_, value=values)}
    if None not in values:
        # User exclusions keep unselected NULL rows, like ordinary datasets.
        # Keep SDK NOT_IN leaf semantics intact for providers and cache reuse.
        if filter_.operator == Operator.NOT_IN:
            return {
                OrFilter(
                    frozenset(
                        {filter_, replace(null_filter, operator=Operator.IS_NULL)}
                    )
                )
            }
        return {filter_}

    non_null_values: frozenset[FilterValues] = values - {None}
    if not non_null_values:
        return {null_filter}
    comparison: Filter = replace(filter_, value=non_null_values)
    if negated:
        return {comparison, null_filter}
    return {OrFilter(frozenset({comparison, null_filter}))}


def _timestamp_target_tz(dtype: pa.DataType) -> tzinfo | None:
    tz_name: str | None = getattr(dtype, "tz", None)
    try:
        return ZoneInfo(tz_name) if tz_name else None
    except ValueError as ex:
        raise RuntimeError("Invalid timezone in semantic dimension metadata") from ex


def _align_tz(dt: datetime, target_tz: tzinfo | None) -> datetime:
    if target_tz is None:
        return dt
    if dt.tzinfo is None:
        return dt.replace(tzinfo=target_tz)
    return dt.astimezone(target_tz)


def _coerce_scalar_filter_value(  # noqa: C901 — type dispatch, complexity is inherent
    value: FilterValues, dimension: Dimension | DimensionSelection
) -> FilterValues:
    if isinstance(value, str):
        if value == NULL_STRING:
            return None
        if value == EMPTY_STRING:
            value = ""
    if value is None:
        return None

    dtype = dimension.type

    if pa.types.is_boolean(dtype):
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            parsed = value.strip().lower()
            if parsed in {"true", "t", "1", "yes", "y", "on"}:
                return True
            if parsed in {"false", "f", "0", "no", "n", "off"}:
                return False
        raise SemanticQueryInputError(
            f"Invalid boolean value {value!r} for filter column {dimension.name}"
        )

    if pa.types.is_integer(dtype):
        if isinstance(value, bool):
            raise SemanticQueryInputError(
                f"Invalid integer value {value!r} for filter column {dimension.name}"
            )
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError as ex:
                raise SemanticQueryInputError(
                    f"Invalid integer value {value!r} for filter column "
                    f"{dimension.name}"
                ) from ex
        raise SemanticQueryInputError(
            f"Invalid integer value {value!r} for filter column {dimension.name}"
        )

    if pa.types.is_floating(dtype) or pa.types.is_decimal(dtype):
        # Decimal dimensions are coerced through ``float`` because ``FilterValues``
        # does not include ``Decimal``. That is lossless for the common case
        # (≤ ~15 significant digits) and matches how downstream semantic-view
        # implementations consume numeric filters; high-precision decimals would
        # need a wider ``FilterValues`` union and propagation through the cache's
        # comparability checks.
        if isinstance(value, bool):
            raise SemanticQueryInputError(
                f"Invalid numeric value {value!r} for filter column {dimension.name}"
            )
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError as ex:
                raise SemanticQueryInputError(
                    f"Invalid numeric value {value!r} for filter column "
                    f"{dimension.name}"
                ) from ex
        raise SemanticQueryInputError(
            f"Invalid numeric value {value!r} for filter column {dimension.name}"
        )

    if pa.types.is_date(dtype):
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.strip()).date()
            except ValueError as ex:
                raise SemanticQueryInputError(
                    f"Invalid date value {value!r} for filter column {dimension.name}"
                ) from ex
        raise SemanticQueryInputError(
            f"Invalid date value {value!r} for filter column {dimension.name}"
        )

    if pa.types.is_timestamp(dtype):
        target_tz = _timestamp_target_tz(dtype)
        if isinstance(value, datetime):
            return _align_tz(value, target_tz)
        if isinstance(value, date):
            return _align_tz(datetime.combine(value, time.min), target_tz)
        if isinstance(value, str):
            normalized = value.strip().replace("Z", "+00:00")
            try:
                return _align_tz(datetime.fromisoformat(normalized), target_tz)
            except ValueError as ex:
                raise SemanticQueryInputError(
                    f"Invalid timestamp value {value!r} for filter column "
                    f"{dimension.name}"
                ) from ex
        raise SemanticQueryInputError(
            f"Invalid timestamp value {value!r} for filter column {dimension.name}"
        )

    if pa.types.is_time(dtype):
        if isinstance(value, time):
            return value
        if isinstance(value, str):
            try:
                return time.fromisoformat(value.strip())
            except ValueError as ex:
                raise SemanticQueryInputError(
                    f"Invalid time value {value!r} for filter column {dimension.name}"
                ) from ex
        raise SemanticQueryInputError(
            f"Invalid time value {value!r} for filter column {dimension.name}"
        )

    return value


def _get_order_from_query_object(
    query_object: ValidatedQueryObject,
    all_metrics: dict[str, Metric],
    all_dimensions: dict[str, DimensionSelection],
) -> list[OrderTuple]:
    order: list[OrderTuple] = []
    for element, ascending in query_object.orderby:
        direction = OrderDirection.ASC if ascending else OrderDirection.DESC

        # adhoc
        if isinstance(element, dict):
            if element["sqlExpression"] is not None:
                order.append(
                    (
                        AdhocExpression(
                            id=element["label"] or element["sqlExpression"],
                            definition=element["sqlExpression"],
                        ),
                        direction,
                    )
                )
        elif element in all_dimensions:
            order.append((all_dimensions[element], direction))
        elif element in all_metrics:
            order.append((all_metrics[element], direction))

    return order


def _get_group_limit_from_query_object(
    query_object: ValidatedQueryObject,
    all_metrics: dict[str, Metric],
    *,
    all_dimensions: dict[str, Dimension],
    ranking_dimensions: dict[str, DimensionSelection],
    view_dimensions: tuple[Dimension, ...] = (),
    range_dimensions: dict[str, Dimension] | None = None,
) -> GroupLimit | None:
    if query_object.series_limit > 0 and not query_object.series_columns:
        logger.debug(
            "Treating semantic series_limit=%s as 0 without series columns",
            query_object.series_limit,
        )
        return None

    # no limit
    if query_object.series_limit == 0 or not query_object.columns:
        return None

    dimensions: list[DimensionSelection] = [
        ranking_dimensions[dim_id] for dim_id in query_object.series_columns
    ]
    top = query_object.series_limit
    # Like datasets, rank by the first chart metric when no "Sort by" metric is
    # set; only a query with no metrics leaves the ranking to the provider.
    rank_metric_name: str | None = query_object.series_limit_metric or next(
        iter(query_object.metrics or []), None
    )
    metric = all_metrics[rank_metric_name] if rank_metric_name else None
    direction = OrderDirection.DESC if query_object.order_desc else OrderDirection.ASC
    group_others = query_object.group_others_when_limit_reached

    # Check if we need separate filters for the group limit subquery
    # This happens when inner_from_dttm/inner_to_dttm differ from from_dttm/to_dttm
    group_limit_filters: set[FilterExpression] | None = _get_group_limit_filters(
        query_object,
        all_dimensions,
        view_dimensions=view_dimensions,
        range_dimensions=range_dimensions,
    )

    return GroupLimit(
        dimensions=dimensions,
        top=top,
        metric=metric,
        direction=direction,
        group_others=group_others,
        filters=group_limit_filters,
    )


def _get_group_limit_filters(
    query_object: ValidatedQueryObject,
    all_dimensions: dict[str, Dimension],
    *,
    view_dimensions: tuple[Dimension, ...] = (),
    range_dimensions: dict[str, Dimension] | None = None,
) -> set[FilterExpression] | None:
    """
    Get separate filters for the group limit subquery if needed.

    This is used when inner_from_dttm/inner_to_dttm differ from from_dttm/to_dttm,
    which happens during time comparison queries. The group limit subquery may need
    different time bounds to determine the top N groups.

    Returns None if the group limit should use the same filters as the main query.
    """
    # Check if inner time bounds are explicitly set and differ from outer bounds
    if (
        query_object.inner_from_dttm is None
        or query_object.inner_to_dttm is None
        or (
            query_object.inner_from_dttm == query_object.from_dttm
            and query_object.inner_to_dttm == query_object.to_dttm
        )
    ):
        # No separate bounds needed - use the same filters as the main query
        return None

    # Create separate filters for the group limit subquery
    filters: set[FilterExpression] = set()
    time_bounds_emitted = False

    # Add time range filter using inner bounds. The temporal column is resolved
    # via ``_get_time_axis_column`` so aggregate-only charts that carry the
    # time column only in a ``TEMPORAL_RANGE`` adhoc filter still get the
    # group-limit subquery scoped to the inner bounds instead of falling
    # through to the outer bounds.
    time_axis_column: str | None = _get_time_axis_column(query_object, all_dimensions)
    time_dimension: Dimension | None
    if time_axis_column and (
        time_dimension := (
            range_dimensions if range_dimensions is not None else all_dimensions
        ).get(time_axis_column)
    ):
        filters.update(
            {
                Filter(
                    type=PredicateType.WHERE,
                    column=select_dimension(
                        time_dimension, time_dimension.ungrained_filter
                    ),
                    operator=Operator.GREATER_THAN_OR_EQUAL,
                    value=query_object.inner_from_dttm,
                ),
                Filter(
                    type=PredicateType.WHERE,
                    column=select_dimension(
                        time_dimension, time_dimension.ungrained_filter
                    ),
                    operator=Operator.LESS_THAN,
                    value=query_object.inner_to_dttm,
                ),
            }
        )
        time_bounds_emitted = True

    # Add fetch values predicate if present
    if (
        query_object.apply_fetch_values_predicate
        and query_object.datasource.fetch_values_predicate
    ):
        filters.add(
            Filter(
                type=PredicateType.WHERE,
                column=None,
                operator=Operator.ADHOC,
                value=query_object.datasource.fetch_values_predicate,
            )
        )

    # Add filters from query_object.extras (WHERE and HAVING clauses)
    extras_filters = _get_filters_from_extras(query_object.extras)
    filters.update(extras_filters)

    filters.update(
        _get_adhoc_filters(
            query_object,
            all_dimensions,
            time_axis_column if time_bounds_emitted else None,
            replace_all_axis_ranges=time_bounds_emitted,
            view_dimensions=view_dimensions,
            range_dimensions=range_dimensions,
        )
    )

    return filters if filters else None


def _grouping_grains(
    query_object: ValidatedQueryObject,
    all_dimensions: dict[str, Dimension],
    view_dimensions: tuple[Dimension, ...],
    normalized_columns: set[str],
) -> dict[str, Grain | None]:
    """Combine legacy ISO operands and the explicit per-field selection once."""
    validate_grain_slots(query_object)
    grain: Grain | None = _convert_time_grain(
        query_object.extras.get("time_grain_sqla")
    )
    time_axis_column: str | None = _get_grain_time_axis_column(
        query_object, all_dimensions, view_dimensions
    )
    grouping_grains: dict[str, Grain | None] = (
        {time_axis_column: grain}
        if grain is not None
        and time_axis_column is not None
        and time_axis_column in normalized_columns
        else {}
    )
    operands: dict[str, Grain | None]
    for operands in (
        _explicit_column_grains(query_object, all_dimensions, view_dimensions),
        _explicit_dimension_grains(query_object, normalized_columns),
    ):
        if any(
            key in grouping_grains and grouping_grains[key] != value
            for key, value in operands.items()
        ):
            raise GrainSelectionError("Conflicting time grains for one field.")
        grouping_grains.update(operands)
    return grouping_grains


def validate_grain_slots(query: QueryObject) -> None:
    """Only the per-member map accepts named IDs, even on a dormant axis."""
    values: list[Any] = [query.extras.get("time_grain_sqla")]
    values.extend(
        column.get("timeGrain") for column in query.columns if isinstance(column, dict)
    )
    values.extend(item.get("grain") for item in query.filter)
    value: Any
    for value in values:
        if value is not None and value != "":
            grain: Grain | None = _convert_time_grain(value)
            if grain is None or grain.kind != "standard":
                raise GrainSelectionError(
                    "Use an ISO time grain or select a calendar in dimension_grains."
                )


def validate_mapped_grains(query: QueryObject) -> list[SemanticQuery]:
    """Validate all operands against the query's own metrics before a cache hit."""
    bound: ValidatedQueryObject = cast(ValidatedQueryObject, query)
    metadata: _ViewMetadata = _validation_metadata(bound)
    try:
        _validate_query_object(bound, metadata)
        return _map_query_object(bound, metadata)[0]
    except SemanticQueryInputError as ex:
        raise QueryObjectValidationError(str(ex)) from ex


def _explicit_dimension_grains(
    query_object: ValidatedQueryObject, selected_names: set[str]
) -> dict[str, Grain | None]:
    """Read explicit SDK operands, keeping native distinct from omitted intent."""
    explicit: object = query_object.extras.get("dimension_grains", {})
    if not isinstance(explicit, dict) or not explicit.keys() <= selected_names:
        raise GrainSelectionError("dimension_grains requires selected dimensions.")
    grains: dict[str, Grain | None] = {}
    name: str
    duration: str | None
    for name, duration in explicit.items():
        if duration is not None and not isinstance(duration, str):
            raise GrainSelectionError(f"The time grain for '{name}' is not supported.")
        grain: Grain | None = _convert_time_grain(duration)
        if duration is not None and grain is None:
            raise GrainSelectionError(f"The time grain for '{name}' is not supported.")
        grains[name] = grain
    return grains


def _is_temporal_dimension(dimension: Dimension) -> bool:
    """Use the grain axis's Arrow date, time and timestamp classification."""
    return (
        pa.types.is_timestamp(dimension.type)
        or pa.types.is_date(dimension.type)
        or pa.types.is_time(dimension.type)
    )


def _is_non_temporal_column(
    column: str | AdhocColumn,
    all_dimensions: dict[str, Dimension],
    view_dimensions: tuple[Dimension, ...],
) -> bool:
    """A known non-temporal field is dormant only without advertised grains."""
    name: str = _normalize_column(column, set(all_dimensions))
    dimension: Dimension | None = all_dimensions.get(name)
    return (
        dimension is not None
        and isinstance(dimension.type, pa.DataType)
        and not pa.types.is_null(dimension.type)
        and not _is_temporal_dimension(dimension)
        and not any(
            variant.name == name and variant.grains for variant in view_dimensions
        )
    )


def _explicit_column_grains(
    query_object: ValidatedQueryObject,
    all_dimensions: dict[str, Dimension],
    view_dimensions: tuple[Dimension, ...],
) -> dict[str, Grain | None]:
    """Read applicable grains attached to physical BASE_AXIS references."""
    dimension_names: set[str] = set(all_dimensions)
    grains: dict[str, Grain | None] = {}
    column: str | AdhocColumn
    for column in query_object.columns or []:
        if (
            isinstance(column, dict)
            and column.get("columnType") == "BASE_AXIS"
            and column.get("isColumnReference") is True
            and column.get("timeGrain")
            and not _is_non_temporal_column(column, all_dimensions, view_dimensions)
        ):
            name: str = _normalize_column(column, dimension_names)
            grain: Grain | None = _convert_time_grain(column["timeGrain"])
            if grains.setdefault(name, grain) != grain:
                raise GrainSelectionError("Conflicting time grains for one field.")
    return grains


def _get_grain_time_axis_column(
    query_object: ValidatedQueryObject,
    all_dimensions: dict[str, Dimension],
    view_dimensions: tuple[Dimension, ...],
) -> str | None:
    """
    Determine which selected column is the time-axis (the one a time grain
    applies to).

    Legacy time-series charts encode this as ``query_object.granularity``;
    modern x-axis charts leave that empty and put the temporal column in
    ``query_object.columns`` instead, with the grain on
    ``extras["time_grain_sqla"]``. In that case we only claim an axis when
    the selected columns include exactly one temporal dimension — otherwise
    which one is the x-axis is ambiguous from the ``QueryObject`` alone
    (form_data's ``x_axis`` is not available here). Returning ``None`` on
    ambiguity lets each column keep its own omission default rather than
    silently applying the grain to whichever
    temporal column happens to be iterated first.
    """
    if query_object.granularity:
        return (
            None
            if _is_non_temporal_column(
                query_object.granularity, all_dimensions, view_dimensions
            )
            else query_object.granularity
        )

    dimension_names = set(all_dimensions.keys())
    temporal_columns: set[str] = set()
    for column in query_object.columns or []:
        try:
            name = _normalize_column(column, dimension_names)
        except SemanticQueryInputError:
            continue
        dim = all_dimensions.get(name)
        if dim is None:
            continue
        if _is_temporal_dimension(dim):
            temporal_columns.add(name)

    if len(temporal_columns) == 1:
        return next(iter(temporal_columns))
    return None


def _convert_time_grain(time_grain: str | None) -> Grain | None:
    """
    Convert a time grain string (ISO 8601 duration) to a Grain instance.

    Returns None when ``time_grain`` is None or empty (no grain selected).
    """
    if not time_grain:
        return None
    try:
        return Grains.get(time_grain)
    except (TypeError, ValueError, OverflowError, isodate.ISO8601Error):
        return None


def validate_query_object(
    query_object: QueryObject,
) -> TypeGuard[ValidatedQueryObject]:
    """
    Validate that the `QueryObject` is compatible with the `SemanticView`.

    If some semantic view implementation supports these features we should add an
    attribute to the `SemanticViewImplementation` to indicate support for them.
    """
    if not query_object.datasource:
        return False

    validated: ValidatedQueryObject = cast(ValidatedQueryObject, query_object)
    metadata: _ViewMetadata = _validation_metadata(validated)
    try:
        _validate_query_object(validated, metadata)
    except SemanticQueryInputError as ex:
        raise QueryObjectValidationError(str(ex)) from ex
    return True


def _validation_metadata(query_object: ValidatedQueryObject) -> _ViewMetadata:
    """Check member identity before fetching metadata for validation."""
    view: SemanticView = query_object.datasource.implementation
    version: object = query_object.extras.get("semantic_selection_version")
    try:
        view.validate_selection_version(version)
    except ValueError as ex:
        raise selection_version_error(version) from ex
    return _ViewMetadata.from_view(view, DiscoveryTarget.of(query_object.datasource))


def _validate_query_object(
    query_object: ValidatedQueryObject, metadata: _ViewMetadata
) -> None:
    validate_grain_slots(query_object)
    _get_filters_from_extras(query_object.extras)
    _validate_metrics(query_object, metadata)
    _validate_dimensions(query_object, metadata)
    _validate_filters(query_object, metadata)
    _validate_granularity(query_object, metadata)
    _validate_group_limit(query_object, metadata)
    _validate_orderby(query_object, metadata)


def _validate_metrics(
    query_object: ValidatedQueryObject, metadata: _ViewMetadata
) -> None:
    """
    Make sure metrics are defined in the semantic view.
    """

    if any(not isinstance(metric, str) for metric in (query_object.metrics or [])):
        raise SemanticQueryInputError(
            "Adhoc metrics are not supported in Semantic Views. Choose a metric "
            "defined in the semantic view, or use a dataset for custom SQL "
            "metrics."
        )

    metric_names: set[str] = {metric.name for metric in metadata.metrics}
    _refuse_missing_metrics(query_object.metrics or [], metric_names)


def _missing_members(selected: Sequence[str], available: Collection[str]) -> str | None:
    """Name the selected members a view no longer has, once each, in chart order."""
    missing: list[str] = [
        name for name in dict.fromkeys(selected) if name not in available
    ]
    return ", ".join(f"'{name}'" for name in missing) or None


def _refuse_missing_metrics(
    selected: Sequence[str], available: Collection[str]
) -> None:
    """Explain metrics a saved chart uses that the view no longer has."""
    if missing := _missing_members(selected, available):
        raise SemanticQueryInputError(
            _(
                "Metrics not in this semantic view: %(names)s. They may have been "
                "removed or renamed in the semantic layer. Select available "
                "metrics or remove them.",
                names=missing,
            )
        )


def _refuse_missing_dimensions(
    selected: Sequence[str], available: Collection[str]
) -> None:
    """Explain dimensions a saved chart uses that the view no longer has."""
    if missing := _missing_members(selected, available):
        raise SemanticQueryInputError(
            _(
                "Dimensions not in this semantic view: %(names)s. They may have "
                "been removed or renamed in the semantic layer. Select available "
                "dimensions or remove them.",
                names=missing,
            )
        )


def _selected_member(column: str | AdhocColumn, dimension_names: set[str]) -> str:
    """The member a column names, even one the view no longer has.

    Time-series charts send their axis as a column reference. Name a missing one
    rather than calling it an adhoc expression; real SQL expressions stay refused.
    """
    if isinstance(column, dict) and column.get("isColumnReference"):
        sql_expr: object = column.get("sqlExpression")
        if isinstance(sql_expr, str) and sql_expr:
            return sql_expr
    return _normalize_column(column, dimension_names)


def _validate_dimensions(
    query_object: ValidatedQueryObject, metadata: _ViewMetadata
) -> None:
    """
    Make sure all dimensions are defined in the semantic view.
    """
    dimension_names: set[str] = {dimension.name for dimension in metadata.dimensions}
    _refuse_missing_dimensions(
        [_selected_member(column, dimension_names) for column in query_object.columns],
        dimension_names,
    )


def validate_filter_columns(
    filters: Sequence[QueryObjectFilterClause | ValidatedQueryObjectFilterClause],
    dimension_names: Collection[str],
    metric_names: Collection[str],
) -> None:
    """Refuse chart-defined predicates on metrics or on columns the view lacks.

    Dashboard (``isExtra``) filters on fields absent from the view are skipped
    and reported. Chart-defined filters on catalog fields excluded by the
    current metric/dimension context are refused later, so their predicates
    cannot silently disappear; dashboard column filters are skipped and
    reported, while dashboard time ranges are refused. A
    "No filter" time range constrains nothing, so missing columns are allowed;
    chart-defined metric filters remain unsupported.
    """
    for filter_ in filters:
        column: Column = filter_["col"]
        if (
            not isinstance(column, str)
            or column in dimension_names
            or filter_.get("isExtra")
        ):
            continue
        if column in metric_names:
            raise QueryObjectValidationError(
                _(
                    "Filter column '%(column)s' is a metric; semantic views only "
                    "filter on dimensions. Select a dimension or remove the filter.",
                    column=column,
                )
            )
        if _is_no_op_time_range(filter_):
            continue
        raise QueryObjectValidationError(
            _(
                "Filter column '%(column)s' is not in this semantic view. Select a "
                "dimension or remove the filter.",
                column=column,
            )
        )


def _is_no_op_time_range(
    filter_: QueryObjectFilterClause | ValidatedQueryObjectFilterClause,
) -> bool:
    """Whether a filter is a time range that applies no bounds."""
    value: object = filter_.get("val")
    return filter_.get("op") == FilterOperator.TEMPORAL_RANGE.value and (
        value is None or (isinstance(value, str) and is_no_time_range(value))
    )


def _is_sent_no_op_time_range(filter_: ValidatedQueryObjectFilterClause) -> bool:
    """Whether a sent range applies no bounds; an omitted value still raises."""
    return "val" in filter_ and _is_no_op_time_range(filter_)


def _validate_filters(
    query_object: ValidatedQueryObject, metadata: _ViewMetadata
) -> None:
    """
    Make sure all filters are valid.
    """
    for filter_ in query_object.filter:
        if isinstance(filter_["col"], dict):
            raise SemanticQueryInputError(
                "Adhoc columns are not supported in Semantic View filters."
            )
        if not filter_.get("op"):
            raise SemanticQueryInputError("All filters must have an operator defined.")
    if query_object.filter:
        dimension_names: set[str] = {
            dimension.name for dimension in metadata.dimensions
        }
        metric_names: set[str] = {metric.name for metric in metadata.metrics}
        validate_filter_columns(query_object.filter, dimension_names, metric_names)


def _validate_granularity(
    query_object: ValidatedQueryObject, metadata: _ViewMetadata
) -> None:
    """
    Make sure time column and time grain are valid.
    """
    view_dimensions: tuple[Dimension, ...] = metadata.dimensions
    all_dimensions: dict[str, Dimension] = dimensions_by_name(view_dimensions)
    dimension_names = set(all_dimensions.keys())

    if legacy_time_column := query_object.granularity:
        _refuse_missing_dimensions([legacy_time_column], dimension_names)

    column_grains: dict[str, Grain | None] = _explicit_column_grains(
        query_object, all_dimensions, view_dimensions
    )
    time_grain: str | None = query_object.extras.get("time_grain_sqla")
    if legacy_time_column and _is_non_temporal_column(
        legacy_time_column, all_dimensions, view_dimensions
    ):
        if (
            query_object.from_dttm is not None or query_object.to_dttm is not None
        ) and (
            time_grain
            or any(
                isinstance(column, dict)
                and column.get("timeGrain")
                and _normalize_column(column, dimension_names) == legacy_time_column
                for column in query_object.columns
            )
        ):
            raise QueryObjectValidationError(
                "The time grain is not supported for the time column in the "
                "Semantic View. "
                + grain_remedy(all_dimensions[legacy_time_column], grain_requested=True)
            )
        time_grain = None
    if time_grain and (
        (
            legacy_time_column
            and pa.types.is_null(all_dimensions[legacy_time_column].type)
        )
        or not all(
            _is_non_temporal_column(column, all_dimensions, view_dimensions)
            for column in query_object.columns
        )
    ):
        time_column: str | None = _get_grain_time_axis_column(
            query_object, all_dimensions, view_dimensions
        )
        if not time_column and not column_grains:
            raise SemanticQueryInputError(
                "A time column must be specified when a time grain is provided."
            )
        if time_column:
            column_grains.setdefault(time_column, _convert_time_grain(time_grain))

    for time_column, grain in column_grains.items():
        supported_time_grains: frozenset[Grain] = all_dimensions[time_column].grains
        if grain not in supported_time_grains:
            raise QueryObjectValidationError(
                "The time grain is not supported for the time column in the "
                "Semantic View. "
                + grain_remedy(all_dimensions[time_column], grain_requested=True)
            )


def _validate_group_limit(
    query_object: ValidatedQueryObject, metadata: _ViewMetadata
) -> None:
    """
    Validate group limit related features in the query object.
    """
    features: frozenset[SemanticViewFeature] = supported_view_features(
        getattr(query_object.datasource.implementation, "features", None)
    )

    # no limit
    if query_object.series_limit == 0:
        return

    if query_object.series_limit > 0 and not query_object.series_columns:
        return

    if query_object.series_columns and SemanticViewFeature.GROUP_LIMIT not in features:
        raise SemanticQueryInputError(
            "Group limit is not supported in this Semantic View."
        )

    if any(not isinstance(col, str) for col in query_object.series_columns):
        raise SemanticQueryInputError(
            "Adhoc dimensions are not supported in series columns. Choose a "
            "dimension defined in the semantic view."
        )

    metric_names: set[str] = {metric.name for metric in metadata.metrics}
    if query_object.series_limit_metric and not isinstance(
        query_object.series_limit_metric, str
    ):
        raise SemanticQueryInputError(
            "The series limit metric must be defined in the Semantic View."
        )
    if query_object.series_limit_metric:
        _refuse_missing_metrics([query_object.series_limit_metric], metric_names)

    dimension_names: set[str] = {dimension.name for dimension in metadata.dimensions}
    _refuse_missing_dimensions(query_object.series_columns, dimension_names)

    if (
        query_object.group_others_when_limit_reached
        and SemanticViewFeature.GROUP_OTHERS not in features
    ):
        raise SemanticQueryInputError(
            _(
                'Group remaining as "Others" is not supported on this semantic '
                "view. Turn it off to continue."
            )
        )


def _validate_orderby(
    query_object: ValidatedQueryObject, metadata: _ViewMetadata
) -> None:
    """
    Validate order by elements in the query object.
    """
    features: frozenset[SemanticViewFeature] = supported_view_features(
        getattr(query_object.datasource.implementation, "features", None)
    )

    if (
        any(not isinstance(element, str) for element, _ in query_object.orderby)
        and SemanticViewFeature.ADHOC_EXPRESSIONS_IN_ORDERBY not in features
    ):
        raise SemanticQueryInputError(
            "Adhoc expressions in order by are not supported in this Semantic View."
        )

    elements: list[str] = [
        element
        for element, _ascending in query_object.orderby
        if isinstance(element, str)
    ]
    metric_names: set[str] = {metric.name for metric in metadata.metrics}
    dimension_names: set[str] = {dimension.name for dimension in metadata.dimensions}
    if missing := _missing_members(elements, metric_names | dimension_names):
        raise SemanticQueryInputError(
            _(
                "Sort members not in this semantic view: %(names)s. They may have "
                "been removed or renamed in the semantic layer. Choose another "
                "sort or remove it.",
                names=missing,
            )
        )

    # Refuse here so every provider refuses an unselected metric the same way.
    # A name that is also a dimension orders by the metric (``_map_query_object``
    # resolves order names that are metrics as metrics), so it is checked too.
    # Charts that also copy their series limit metric into ``orderby``
    # (``normalizeOrderBy``) are checked.
    unselected_name: str | None = unselected_sort_metric(
        query_object.orderby,
        selected_metrics=query_object.metrics or [],
        metric_names=metric_names,
    )
    if unselected_name is not None:
        unselected: Metric = next(
            metric for metric in metadata.metrics if metric.name == unselected_name
        )
        raise SemanticQueryInputError(
            unselected_sort_metric_message(unselected.verbose_name or unselected.name)
        )
