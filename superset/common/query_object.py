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
# pylint: disable=invalid-name
from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pprint import pformat
from typing import Any, cast, NamedTuple, TYPE_CHECKING

from dateutil.relativedelta import relativedelta
from flask import current_app
from flask_babel import gettext as _
from jinja2.exceptions import TemplateError
from pandas import DataFrame
from pandas.errors import DataError
from superset_core.semantic_layers.view import SemanticView as SemanticViewABC

from superset import feature_flag_manager
from superset.common.chart_data import ChartDataResultType
from superset.constants import TimeGrain
from superset.exceptions import (
    InvalidPostProcessingError,
    QueryClauseValidationException,
    QueryObjectValidationError,
)
from superset.extensions import event_logger
from superset.sql.parse import sanitize_clause, transpile_to_dialect
from superset.superset_typing import Column, Metric, OrderBy, QueryObjectDict
from superset.utils import json, pandas_postprocessing
from superset.utils.cache_keys import add_impersonation_cache_key_if_needed
from superset.utils.core import (
    ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE,
    DTTM_ALIAS,
    FilterOperator,
    find_duplicates,
    format_list,
    get_base_axis_columns,
    get_column_names,
    get_metric_names,
    get_x_axis_label,
    is_adhoc_metric,
    QueryObjectFilterClause,
)
from superset.utils.dates import get_zone
from superset.utils.hashing import hash_from_dict
from superset.utils.json import json_int_dttm_ser

if TYPE_CHECKING:
    from superset.connectors.sqla.models import BaseDatasource
    from superset.semantic_layers.models import SemanticView

logger = logging.getLogger(__name__)

# TODO: Type Metrics dictionary with TypedDict when it becomes a vanilla python type
#  https://github.com/python/mypy/issues/5288


class DeprecatedField(NamedTuple):
    old_name: str
    new_name: str


DEPRECATED_FIELDS = (
    DeprecatedField(old_name="granularity_sqla", new_name="granularity"),
    DeprecatedField(old_name="groupby", new_name="columns"),
    DeprecatedField(old_name="timeseries_limit", new_name="series_limit"),
    DeprecatedField(old_name="timeseries_limit_metric", new_name="series_limit_metric"),
)

DEPRECATED_EXTRAS_FIELDS = (
    DeprecatedField(old_name="where", new_name="where"),
    DeprecatedField(old_name="having", new_name="having"),
)

# Post-processing options that QueryObject resolves before calling the operation.
# They are not parameters of the pandas function and would otherwise be stripped
# by ``_drop_unsupported_options``.
_QUERY_OBJECT_RESOLVED_OPTIONS: dict[str, frozenset[str]] = {
    "resample": frozenset({"fill_time_range"}),
}


def selection_version_error(version: object) -> QueryObjectValidationError:
    """Return the user-facing refusal for a semantic selection version."""
    if version == "unverified-external-selections":
        return QueryObjectValidationError(
            _(
                "A dashboard filter or display control has "
                "incompatible semantic selections. Dynamic group-by "
                "is unsupported on versioned semantic views; remove "
                "this chart from that control's scope. For other "
                "filters or controls, reset and reselect fields or "
                "saved values. If it targets another semantic view, "
                "remove this chart from its scope."
            )
        )
    return QueryObjectValidationError(
        _(
            "Saved semantic selections use an older identity format. "
            "Reset and explicitly reselect the metrics and dimensions, "
            "then save the chart. Display titles cannot be recovered "
            "automatically. For API requests, select current member "
            "IDs and supply semantic_selection_version from "
            "datasource metadata or MCP list_metrics."
        )
    )


class QueryObject:  # pylint: disable=too-many-instance-attributes
    """
    The query objects are constructed on the client.
    """

    annotation_layers: list[dict[str, Any]]
    applied_time_extras: dict[str, str]
    apply_fetch_values_predicate: bool
    cache_timeout: int | None
    columns: list[Column]
    datasource: BaseDatasource | None
    extras: dict[str, Any]
    filter: list[QueryObjectFilterClause]
    force_query: bool
    from_dttm: datetime | None
    granularity: str | None
    grouping_sets: list[list[str]]
    inner_from_dttm: datetime | None
    inner_to_dttm: datetime | None
    is_rowcount: bool
    is_timeseries: bool
    is_window_totals: bool
    metrics: list[Metric] | None
    order_desc: bool
    orderby: list[OrderBy]
    post_processing: list[dict[str, Any]]
    result_type: ChartDataResultType | None
    row_limit: int | None
    row_offset: int
    series_columns: list[Column]
    series_limit: int
    series_limit_metric: Metric | None
    time_offsets: list[str]
    time_compare_full_range: bool
    time_shift: str | None
    time_range: str | None
    to_dttm: datetime | None

    def __init__(  # pylint: disable=too-many-locals, too-many-arguments
        self,
        *,
        annotation_layers: list[dict[str, Any]] | None = None,
        applied_time_extras: dict[str, str] | None = None,
        apply_fetch_values_predicate: bool = False,
        cache_timeout: int | None = None,
        columns: list[Column] | None = None,
        datasource: BaseDatasource | None = None,
        extras: dict[str, Any] | None = None,
        filters: list[QueryObjectFilterClause] | None = None,
        force_query: bool = False,
        granularity: str | None = None,
        is_rowcount: bool = False,
        is_timeseries: bool | None = None,
        is_window_totals: bool | None = False,
        metrics: list[Metric] | None = None,
        order_desc: bool = True,
        orderby: list[OrderBy] | None = None,
        post_processing: list[dict[str, Any] | None] | None = None,
        row_limit: int | None = None,
        row_offset: int | None = None,
        series_columns: list[Column] | None = None,
        series_limit: int = 0,
        series_limit_metric: Metric | None = None,
        group_others_when_limit_reached: bool = False,
        grouping_sets: list[list[str]] | None = None,
        time_range: str | None = None,
        time_shift: str | None = None,
        **kwargs: Any,
    ):
        self._set_annotation_layers(annotation_layers)
        self.applied_time_extras = applied_time_extras or {}
        self.apply_fetch_values_predicate = apply_fetch_values_predicate or False
        # Resolved chart/custom/datasource cache timeout; None until the query
        # context processor resolves it.
        self.cache_timeout = cache_timeout
        self.columns = columns or []
        self.datasource = datasource
        self.extras = extras or {}
        self.filter = filters or []
        self.force_query = force_query
        self.granularity = granularity
        self.is_rowcount = is_rowcount
        self._set_is_timeseries(is_timeseries)
        # The column sums of the first ``row_limit`` rows: the denominators of
        # "Row limit" percentages when the chart is paged (see
        # ``normalize_contribution_totals``).
        self.is_window_totals = bool(is_window_totals)
        self._set_metrics(metrics)
        self.order_desc = order_desc
        self.orderby = orderby or []
        self._set_post_processing(post_processing)
        self.row_limit = row_limit
        self.row_offset = row_offset or 0
        self._init_series_columns(series_columns, metrics, is_timeseries)
        self.series_limit = series_limit
        self.series_limit_metric = series_limit_metric
        self.group_others_when_limit_reached = group_others_when_limit_reached
        self.grouping_sets = grouping_sets or []
        self.time_range = time_range
        # TEMPORAL_RANGE filters whose range the query context factory moved
        # into ``time_range`` (see ``QueryContextFactory._apply_granularity``).
        # Not part of the query; kept so request-dependent Jinja macros see the
        # request as it was sent. ``cache_key`` keys whether the list is empty,
        # only when a template could read the request. Code that reassigns
        # ``time_range`` must clear the list, since it describes the old range.
        self.folded_time_range_filters: list[QueryObjectFilterClause] = []
        self.time_shift = time_shift
        self.from_dttm = kwargs.get("from_dttm")
        self.to_dttm = kwargs.get("to_dttm")
        self.result_type = kwargs.get("result_type")
        # Per-query forced-refresh idempotency nonce (the async task's UUID). Set
        # on the async read-back so a re-issued force reads the warmed result the
        # task cached instead of recomputing; see QueryContextProcessor.
        self.force_nonce = kwargs.get("force_nonce")
        self.time_offsets = kwargs.get("time_offsets", [])
        self.time_compare_full_range = kwargs.get("time_compare_full_range", False)
        self.inner_from_dttm = kwargs.get("inner_from_dttm")
        self.inner_to_dttm = kwargs.get("inner_to_dttm")
        self._rename_deprecated_fields(kwargs)
        self._move_deprecated_extra_fields(kwargs)

    def _set_annotation_layers(
        self, annotation_layers: list[dict[str, Any]] | None
    ) -> None:
        self.annotation_layers = [
            layer
            for layer in (annotation_layers or [])
            # formula annotations don't affect the payload, hence can be dropped
            if layer["annotationType"] != "FORMULA"
        ]

    def _set_is_timeseries(self, is_timeseries: bool | None) -> None:
        # is_timeseries is True if time column is in either columns or groupby
        # (both are dimensions)
        self.is_timeseries = (
            is_timeseries if is_timeseries is not None else DTTM_ALIAS in self.columns
        )

    def _set_metrics(self, metrics: list[Metric] | None = None) -> None:
        # Support metric reference/definition in the format of
        #   1. 'metric_name'   - name of predefined metric
        #   2. { label: 'label_name' }  - legacy format for a predefined metric
        #   3. { expressionType: 'SIMPLE' | 'SQL', ... } - adhoc metric
        # Keys that only ever appear on an ad-hoc metric definition. A dict
        # carrying one of these but missing `expressionType` is a malformed
        # ad-hoc metric, not a legacy predefined-metric reference, and must
        # not be silently collapsed to its label, which would later be
        # misread as a request for a saved metric of that name.
        adhoc_metric_keys = {"sqlExpression", "aggregate", "column"}

        def normalize_metric(metric: Metric) -> Metric:
            if isinstance(metric, str) or is_adhoc_metric(metric):
                return metric
            if adhoc_metric_keys & metric.keys():
                raise QueryObjectValidationError(
                    _(
                        "Invalid ad-hoc metric %(label)s: `expressionType` is missing",
                        label=metric.get("label"),
                    )
                )
            return metric["label"]  # type: ignore

        self.metrics = metrics and [normalize_metric(x) for x in metrics]

    def _set_post_processing(
        self, post_processing: list[dict[str, Any] | None] | None
    ) -> None:
        self.post_processing = [
            self._drop_unsupported_options(post_proc)
            for post_proc in post_processing or []
            if post_proc
        ]

    @staticmethod
    def _drop_unsupported_options(post_proc: dict[str, Any]) -> dict[str, Any]:
        """
        Drop options that the post-processing operation no longer accepts.

        A chart's ``query_context`` is written when the chart is saved and is
        never rewritten afterwards, while Explore rebuilds the query from
        ``form_data`` at every render. A chart saved by an older version of
        Superset can therefore reference an option that has since been removed
        from the operation. ``exec_post_processing`` passes the stored options
        as keyword arguments, so that option raises a bare ``TypeError`` on
        every path that replays the stored ``query_context`` -- the chart data
        endpoint, alerts and reports, thumbnails, CSV export -- while the same
        chart still renders correctly in Explore.

        Comparing against the signature avoids a hard-coded list of removed
        option names, which would need extending at each release.

        Only the built-in operations in ``pandas_postprocessing.__all__`` are
        inspected. The module also exposes helpers, imported submodules and
        typing aliases, none of which are operations; and options belonging to a
        callable registered through ``EXTRA_PANDAS_POSTPROCESSING_OPS`` are the
        operator's to manage, so both are passed through untouched.
        """
        operation = post_proc.get("operation")
        function = (
            getattr(pandas_postprocessing, operation, None)
            if isinstance(operation, str) and operation in pandas_postprocessing.__all__
            else None
        )
        if function is None:
            # A missing, unknown or operator-registered operation is left
            # untouched, so that exec_post_processing either dispatches it or
            # reports it as InvalidPostProcessingError.
            return post_proc

        # ``function`` is only resolved when ``operation`` is a known builtin name.
        assert isinstance(operation, str)

        parameters = inspect.signature(function).parameters
        if any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        ):
            return post_proc

        # `exec_post_processing` calls the operation as `operation(df, **options)`,
        # so an option can only reach a parameter that a caller may fill by
        # keyword. That excludes the first parameter, which receives the
        # DataFrame positionally, and any positional-only or `*args` parameter.
        keyword_parameters = {
            name
            for position, (name, parameter) in enumerate(parameters.items())
            if position > 0
            and parameter.kind
            in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
        }
        # Options that QueryObject resolves itself before invoking the operation
        # (e.g. ``fill_time_range`` → ``time_range_start`` / ``time_range_end``).
        # They are not kwargs of the pandas function, but must survive until
        # ``exec_post_processing``.
        keyword_parameters |= _QUERY_OBJECT_RESOLVED_OPTIONS.get(operation, frozenset())

        options = post_proc.get("options") or {}
        unsupported = {key for key in options if key not in keyword_parameters}
        if not unsupported:
            return post_proc

        # Logged at info: a chart saved before the option was removed hits this
        # on every render, so a warning would repeat for as long as the chart
        # is not resaved, without anything new to report.
        logger.info(
            "Dropping unsupported option(s) %s of post-processing operation "
            "`%s`. The chart's stored query_context predates the current "
            "signature of that operation.",
            sorted(unsupported),
            operation,
        )
        return {
            **post_proc,
            "options": {
                key: value
                for key, value in options.items()
                if key in keyword_parameters
            },
        }

    def _init_series_columns(
        self,
        series_columns: list[Column] | None,
        metrics: list[Metric] | None,
        is_timeseries: bool | None,
    ) -> None:
        if series_columns:
            self.series_columns = series_columns
        elif is_timeseries and metrics:
            self.series_columns = self.columns
        else:
            self.series_columns = []

    def _rename_deprecated_fields(self, kwargs: dict[str, Any]) -> None:
        # rename deprecated fields
        # Logged at info: a chart saved before the field was renamed hits this
        # on every render, so a warning would repeat for as long as the chart
        # is not resaved, without anything new to report.
        for field in DEPRECATED_FIELDS:
            if field.old_name in kwargs:
                logger.info(
                    "The field `%s` is deprecated, please use `%s` instead.",
                    field.old_name,
                    field.new_name,
                )
                value = kwargs[field.old_name]
                if value:
                    if hasattr(self, field.new_name):
                        logger.info(
                            "The field `%s` is already populated, "
                            "replacing value with contents from `%s`.",
                            field.new_name,
                            field.old_name,
                        )
                    setattr(self, field.new_name, value)

    def _move_deprecated_extra_fields(self, kwargs: dict[str, Any]) -> None:
        # move deprecated extras fields to extras
        # Logged at info: same rationale as `_rename_deprecated_fields` above.
        for field in DEPRECATED_EXTRAS_FIELDS:
            if field.old_name in kwargs:
                logger.info(
                    "The field `%s` is deprecated and should "
                    "be passed to `extras` via the `%s` property.",
                    field.old_name,
                    field.new_name,
                )
                value = kwargs[field.old_name]
                if value:
                    if hasattr(self.extras, field.new_name):
                        logger.info(
                            "The field `%s` is already populated in "
                            "`extras`, replacing value with contents "
                            "from `%s`.",
                            field.new_name,
                            field.old_name,
                        )
                    self.extras[field.new_name] = value

    @property
    def metric_names(self) -> list[str]:
        """Return metrics names (labels), coerce adhoc metrics to strings."""
        return get_metric_names(
            self.metrics or [],
            (
                self.datasource.verbose_map
                if self.datasource and hasattr(self.datasource, "verbose_map")
                else None
            ),
        )

    @property
    def is_datasource_metadata_request(self) -> bool:
        """Whether this query asks only for datasource metadata and selects nothing.

        Column and time grain options are answered from the datasource itself;
        a query that also names members, filters or a time column is a selection.
        The query's own result type is used: one that leaves it unset keeps the
        selection checks even when its context asks for metadata.
        """
        return self.result_type in ChartDataResultType.datasource_metadata() and not (
            self.metrics
            or self.columns
            or self.orderby
            or self.filter
            or self.granularity
            or self.series_columns
            or self.series_limit_metric
        )

    @property
    def column_names(self) -> list[str]:
        """Return column names (labels). Gives priority to groupbys if both groupbys
        and metrics are non-empty, otherwise returns column labels."""
        return get_column_names(self.columns)

    def validate(
        self, raise_exceptions: bool | None = True
    ) -> QueryObjectValidationError | None:
        """Validate query object"""
        try:
            self.validate_semantic_time_offsets()
            self._validate_semantic_view_extras()
            if self.datasource and self.datasource.type == "semantic_view":
                implementation: SemanticViewABC = cast(
                    "SemanticView", self.datasource
                ).implementation
                version: object = self.extras.get("semantic_selection_version")
                try:
                    # Column and time grain options select no members, so there
                    # is no saved selection identity to check.
                    if not self.is_datasource_metadata_request:
                        implementation.validate_selection_version(version)
                except ValueError as ex:
                    raise selection_version_error(version) from ex
                if self.filter:
                    # Validate before result-cache access, including old entries
                    # computed while non-dimension predicates were discarded.
                    # avoid circular import: mapper imports QueryObject.
                    from superset.semantic_layers.exceptions import (
                        discover_dimensions,
                        discover_metrics,
                        DiscoveryTarget,
                    )
                    from superset.semantic_layers.mapper import validate_filter_columns

                    target: DiscoveryTarget = DiscoveryTarget.of(self.datasource)
                    dimension_names: set[str] = {
                        dimension.name
                        for dimension in discover_dimensions(
                            lambda: implementation, target
                        )
                    }
                    metric_names: set[str] = {
                        metric.name
                        for metric in discover_metrics(lambda: implementation, target)
                    }
                    validate_filter_columns(self.filter, dimension_names, metric_names)
            self._validate_there_are_no_missing_series()
            self._validate_no_have_duplicate_labels()
            self._validate_time_offsets()
            self._sanitize_filters()
            return None
        except QueryObjectValidationError as ex:
            if raise_exceptions:
                raise
            return ex

    def validate_semantic_time_offsets(self) -> None:
        """Refuse unsupported comparisons before provider discovery or cache reads."""
        if (
            self.time_offsets
            and self.datasource
            and self.datasource.type == "semantic_view"
        ):
            # Import here to avoid the semantic model/QueryObject import cycle.
            from superset_core.semantic_layers.errors import SemanticQueryErrorCode

            from superset.semantic_layers.exceptions import (
                SemanticLayerQueryRejectedError,
            )

            raise SemanticLayerQueryRejectedError(
                SemanticQueryErrorCode.UNSUPPORTED_QUERY,
                message=_(
                    "Time comparison is not yet supported on semantic views. "
                    "Remove the time shift and try again."
                ),
            )

    def _validate_semantic_view_extras(self) -> None:
        """Reject unsupported SQL clauses before resolving a semantic provider."""
        if (
            self.datasource
            and self.datasource.type == "semantic_view"
            and (self.extras.get("where") or self.extras.get("having"))
        ):
            raise QueryObjectValidationError(
                _(
                    "SQL WHERE/HAVING expressions are not supported for semantic "
                    "views. Remove the SQL clause or use a semantic dimension filter."
                )
            )

    def _validate_no_have_duplicate_labels(self) -> None:
        try:
            all_labels = self.metric_names + self.column_names
        except ValueError as ex:
            raise QueryObjectValidationError(
                _("Invalid metric or column: %(error)s", error=str(ex))
            ) from ex
        if len(set(all_labels)) < len(all_labels):
            dup_labels = find_duplicates(all_labels)
            raise QueryObjectValidationError(
                _(
                    "Duplicate column/metric labels: %(labels)s. Please make "
                    "sure all columns and metrics have a unique label.",
                    labels=format_list(dup_labels),
                )
            )

    def _validate_time_offsets(self) -> None:
        """Validate time_offsets configuration"""
        if not self.time_offsets:
            return

        for offset in self.time_offsets:
            # Check if this is a date range offset (YYYY-MM-DD : YYYY-MM-DD format)
            if self._is_valid_date_range(offset):
                if not feature_flag_manager.is_feature_enabled(
                    "DATE_RANGE_TIMESHIFTS_ENABLED"
                ):
                    raise QueryObjectValidationError(
                        "Date range timeshifts are not enabled. "
                        "Please contact your administrator to enable the "
                        "DATE_RANGE_TIMESHIFTS_ENABLED feature flag."
                    )

    def _is_valid_date_range(self, date_range: str) -> bool:
        """Check if string is a valid date range in YYYY-MM-DD : YYYY-MM-DD format"""
        try:
            # Attempt to parse the string as a date range in the format
            # YYYY-MM-DD:YYYY-MM-DD
            start_date, end_date = date_range.split(":")
            datetime.strptime(start_date.strip(), "%Y-%m-%d")
            datetime.strptime(end_date.strip(), "%Y-%m-%d")
            return True
        except ValueError:
            # If parsing fails, it's not a valid date range in the format
            # YYYY-MM-DD:YYYY-MM-DD
            return False

    def _sanitize_filters(self) -> None:
        from superset.jinja_context import get_template_processor

        needs_transpilation = self.extras.get("transpile_to_dialect", False)

        for param in ("where", "having"):
            clause = self.extras.get(param)
            if clause and self.datasource:
                try:
                    database = self.datasource.database
                    processor = get_template_processor(database, self.datasource)
                    try:
                        clause = processor.process_template(clause, force=True)
                    except TemplateError as ex:
                        raise QueryObjectValidationError(
                            _(
                                "Error in jinja expression in WHERE clause: %(msg)s",
                                msg=ex.message,
                            )
                        ) from ex

                    engine = database.db_engine_spec.engine

                    if needs_transpilation:
                        # source_engine=engine ensures idempotency: this
                        # method can run more than once (validate() is called
                        # from both raise_for_access and get_df_payload), so
                        # the second pass must be able to re-parse the
                        # dialect-specific output (e.g. BigQuery backticks)
                        # produced by the first pass.
                        clause = transpile_to_dialect(
                            clause, engine, source_engine=engine, identify=True
                        )

                    sanitized_clause = sanitize_clause(clause, engine)
                    self.extras[param] = sanitized_clause
                except QueryClauseValidationException as ex:
                    raise QueryObjectValidationError(ex.message) from ex

    def _validate_there_are_no_missing_series(self) -> None:
        missing_series = [col for col in self.series_columns if col not in self.columns]
        if missing_series:
            raise QueryObjectValidationError(
                _(
                    "The following entries in `series_columns` are missing "
                    "in `columns`: %(columns)s. ",
                    columns=format_list([str(col) for col in missing_series]),
                )
            )

    def to_dict(self) -> QueryObjectDict:
        query_object_dict: QueryObjectDict = {
            "apply_fetch_values_predicate": self.apply_fetch_values_predicate,
            "cache_timeout": self.cache_timeout,
            "columns": self.columns,
            "extras": self.extras,
            "filter": self.filter,
            "force_query": self.force_query,
            "from_dttm": self.from_dttm,
            "granularity": self.granularity,
            "inner_from_dttm": self.inner_from_dttm,
            "inner_to_dttm": self.inner_to_dttm,
            "is_rowcount": self.is_rowcount,
            "is_timeseries": self.is_timeseries,
            "metrics": self.metrics,
            "order_desc": self.order_desc,
            "orderby": self.orderby,
            "post_processing": self.post_processing,
            "row_limit": self.row_limit,
            "row_offset": self.row_offset,
            "series_columns": self.series_columns,
            "series_limit": self.series_limit,
            "series_limit_metric": self.series_limit_metric,
            "group_others_when_limit_reached": self.group_others_when_limit_reached,
            "grouping_sets": self.grouping_sets,
            "to_dttm": self.to_dttm,
            "time_shift": self.time_shift,
            "time_compare_full_range": self.time_compare_full_range,
        }
        # Only when set, so the dict (and the cache key) of every other query
        # stays as it was before the flag existed.
        if self.is_window_totals:
            query_object_dict["is_window_totals"] = True
        return query_object_dict

    def __repr__(self) -> str:
        # we use `print` or `logging` output QueryObject
        return json.dumps(
            self.to_dict(),
            sort_keys=True,
            default=str,
        )

    def cache_key(self, **extra: Any) -> str:  # noqa: C901
        """
        The cache key is made out of the key/values from to_dict(), plus any
        other key/values in `extra`
        We remove datetime bounds that are hard values, and replace them with
        the use-provided inputs to bounds, which may be time-relative (as in
        "5 days ago" or "now").
        """
        # Cast to dict[str, Any] for mutation operations
        cache_dict: dict[str, Any] = dict(self.to_dict())
        cache_dict.update(extra)

        def sort_key(value: Any) -> tuple[str, str]:
            return type(value).__name__, str(value)

        if "extra_cache_keys" in cache_dict:
            # Order carries no meaning here (an unordered set of opaque
            # Jinja url_param()-derived values), but hash_from_dict only
            # sorts dict keys, not list values, so an unsorted list makes
            # the cache key depend on Python's per-process hash-randomized
            # set iteration order (see SqlaTable.get_extra_cache_keys).
            # Normalize once here so every producer of extra_cache_keys is
            # safe by construction. Sort on (type name, str value) rather
            # than a bare str() so values that stringify identically but
            # differ in type (e.g. 1 and "1") still sort deterministically
            # instead of falling back to input order.
            cache_dict["extra_cache_keys"] = sorted(
                cache_dict["extra_cache_keys"], key=sort_key
            )

        # IN / NOT IN are set membership, so ``IN [a, b]`` and ``IN [b, a]``
        # return the same rows; key them alike so a value picked in another
        # order still hits the cache. Copies only: the executed filter keeps
        # its order. A template can read that order (``filter_values('x')[0]``),
        # so skip this when the datasource cannot rule that out. Reordering is
        # detected on the sort keys, not ``==``, since ``1 == 1.0 == True``.
        # Lists that mix value types keep their order: SQLAlchemy types an IN
        # bind from its first value, so ``[1, 1.5]`` renders ``IN (1, 1)`` while
        # ``[1.5, 1]`` renders ``IN (1.5, 1)``. Strings count as two types,
        # ASCII and not: the first value picks ``String`` or ``Unicode``, and on
        # SQL Server only ``Unicode`` gets the ``N'...'`` prefix. A configured
        # SQL_QUERY_MUTATOR also sees the original order; one that reads it is
        # not supported here.
        def literal_kind(value: Any) -> tuple[type, bool | None]:
            return type(value), (value.isascii() if isinstance(value, str) else None)

        set_ops = {FilterOperator.IN, FilterOperator.NOT_IN}
        normalized_filter: list[Any] = []
        reordered = False
        for flt in self.filter:
            val = flt.get("val")
            if (
                str(flt.get("op")).upper() in set_ops
                and isinstance(val, list)
                and len({literal_kind(value) for value in val}) == 1
            ):
                keys = [sort_key(value) for value in val]
                if keys != sorted(keys):
                    reordered = True
                    normalized_filter.append({**flt, "val": sorted(val, key=sort_key)})
                    continue
            normalized_filter.append(flt)
        if reordered and not self._template_may_read_request():
            cache_dict["filter"] = normalized_filter

        # Force refresh and timeout control cache reads and retention, not the
        # logical result identity.
        cache_dict.pop("force_query", None)
        cache_dict.pop("cache_timeout", None)

        # TODO: the below KVs can all be cleaned up and moved to `to_dict()` at some
        #  predetermined point in time when orgs are aware that the previously
        #  cached results will be invalidated.
        if not self.apply_fetch_values_predicate:
            del cache_dict["apply_fetch_values_predicate"]
        if self.datasource:
            cache_dict["datasource"] = self.datasource.uid
        if self.result_type:
            cache_dict["result_type"] = self.result_type
        if self.time_range:
            cache_dict["time_range"] = self.time_range
        # A range the factory folded out of a TEMPORAL_RANGE filter is keyed
        # as ``time_range`` above, like an explicit one, but the request did not
        # send it as ``time_range``: ``get_time_filter()`` renders "No filter"
        # for this query and the range for an explicit one. Key the two apart
        # when a template could tell, and only then, so other keys stay as
        # they were.
        if self.folded_time_range_filters and self._template_may_read_request():
            cache_dict["time_range_from_filter"] = True
        if self.post_processing:
            # Exclude contribution_totals from post_processing as it's computed at
            # runtime and varies per request, which would cause cache key mismatches
            post_processing_for_cache = []
            for pp in self.post_processing:
                pp_copy = dict(pp)
                if pp_copy.get("operation") == "contribution" and "options" in pp_copy:
                    options = dict(pp_copy["options"])
                    # Remove contribution_totals as it's dynamically calculated
                    options.pop("contribution_totals", None)
                    pp_copy["options"] = options
                post_processing_for_cache.append(pp_copy)
            cache_dict["post_processing"] = post_processing_for_cache
        if self.time_offsets:
            cache_dict["time_offsets"] = self.time_offsets

        # Resolved bounds are normally excluded so a relative range ("Last 7
        # days") keeps one key as time passes; ``time_range`` stands in for them.
        # Without it — a caller that passes the range only as a TEMPORAL_RANGE
        # filter, which ``_apply_granularity`` then removes — they are all that
        # distinguishes one range from another.
        for key in ["from_dttm", "to_dttm"]:
            bound = cache_dict.pop(key)
            if bound is not None and not self.time_range:
                cache_dict[key] = bound

        annotation_fields = [
            "annotationType",
            "descriptionColumns",
            "intervalEndColumn",
            "name",
            "overrides",
            "sourceType",
            "timeColumn",
            "titleColumn",
            "value",
        ]
        annotation_layers = [
            {field: layer[field] for field in annotation_fields if field in layer}
            for layer in self.annotation_layers
        ]
        # only add to key if there are annotations present that affect the payload
        if annotation_layers:
            cache_dict["annotation_layers"] = annotation_layers

        # Add an impersonation key to cache if impersonation is enabled on the db
        # or if the CACHE_QUERY_BY_USER flag is on or per_user_caching is enabled on
        #  the database
        try:
            add_impersonation_cache_key_if_needed(self.datasource.database, cache_dict)  # type: ignore
        except AttributeError:
            # datasource or database do not exist
            pass

        cache_key = hash_from_dict(
            cache_dict, default=json_int_dttm_ser, ignore_nan=True
        )
        # Log QueryObject cache key generation for debugging
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "QueryObject CACHE KEY generated: %s from dict with keys: %s",
                cache_key,
                sorted(cache_dict.keys()),
            )
        return cache_key

    def _template_may_read_request(self) -> bool:
        """
        Whether a template rendered for this cache entry could read the
        request's form data (``filter_values()``, ``get_time_filter()``, ...),
        and so see what this query object's own fields do not, such as the
        order of filter values. True unless the datasource can rule it out
        (``filter_value_order_may_matter``: templating off, or no Jinja in its
        templatable statements), and always True with a chart-backed annotation
        layer: its source chart runs inside this request, where those macros
        read this request's form data, and its records are cached on this
        entry. Also True with time offsets: the comparison queries can render
        expressions this query does not, and their rows are cached on this
        entry too.
        """
        if self.time_offsets or any(
            layer.get("sourceType") in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE
            for layer in self.annotation_layers
        ):
            return True
        may_matter = getattr(self.datasource, "filter_value_order_may_matter", None)
        if may_matter is None:
            return True
        try:
            return bool(may_matter(self.to_dict()))
        except Exception:  # pylint: disable=broad-except
            logger.debug(
                "Could not check whether a template reads the request; "
                "keying on the request as sent",
                exc_info=True,
            )
            return True

    def exec_post_processing(self, df: DataFrame) -> DataFrame:
        """
        Perform post processing operations on DataFrame.

        :param df: DataFrame returned from database model.
        :return: new DataFrame to which all post processing operations have been
                 applied
        :raises InvalidPostProcessingError: If the post processing operation
                 is incorrect
        """
        logger.debug("post_processing: \n %s", pformat(self.post_processing))
        with event_logger.log_context(f"{self.__class__.__name__}.post_processing"):
            for post_process in self.post_processing:
                operation = post_process.get("operation")
                if not operation:
                    raise InvalidPostProcessingError(
                        _("`operation` property of post processing object undefined")
                    )
                # ``OPERATIONS`` is the authoritative list of built-in operations;
                # excludes escape_separator/unescape_separator (str -> str helpers
                # used by flatten, not DataFrame post-processing operations).
                is_builtin = operation in pandas_postprocessing.OPERATIONS
                if is_builtin:
                    func = getattr(pandas_postprocessing, operation)
                else:
                    extra_ops = pandas_postprocessing.build_extra_ops_map(
                        current_app.config.get("EXTRA_PANDAS_POSTPROCESSING_OPS", [])
                    )
                    if operation not in extra_ops:
                        raise InvalidPostProcessingError(
                            _(
                                "Unsupported post processing operation: %(operation)s",
                                operation=operation,
                            )
                        )
                    func = extra_ops[operation]
                options = post_process.get("options", {})
                if operation == "resample":
                    options = self._resolve_resample_options(options, df)
                elif operation == "tree_rows":
                    options = self._resolve_tree_rows_options(options)
                df = self._exec_operation(func, operation, is_builtin, df, options)
            return df

    @staticmethod
    def _exec_operation(
        func: Callable[..., DataFrame],
        operation: str,
        is_builtin: bool,
        df: DataFrame,
        options: dict[str, Any],
    ) -> DataFrame:
        """
        Run one post-processing operation, reporting a bad request as one.

        An operation is driven entirely by the request's ``options`` dict, which
        ``ChartDataPostProcessingOperationSchema`` accepts as an untyped
        ``fields.Dict``. Nothing validates an option before it reaches pandas,
        so a malformed one surfaces as whatever pandas raises. Those are
        bad-request failures, and left unwrapped they reach
        ``app.errorhandler(Exception)``, which answers 500.

        ``ImportError`` is deliberately not among them: a missing optional
        dependency, such as scipy for a ``rolling`` ``win_type``, is a
        deployment matter rather than a bad request.

        :param func: The operation to run.
        :param operation: Its name, for the message and to tell the two kinds
                          of operation apart.
        :param is_builtin: Whether ``func`` is a built-in operation rather than
                           one registered through
                           ``EXTRA_PANDAS_POSTPROCESSING_OPS``.
        :param df: DataFrame to run the operation on.
        :param options: Options for the operation, straight from the request.
        :return: DataFrame with the operation applied
        :raises InvalidPostProcessingError: If the options are unusable
        """
        try:
            return func(df, **options)
        except (AttributeError, DataError, KeyError, TypeError, ValueError) as ex:
            if not is_builtin:
                # The operation came from ``EXTRA_PANDAS_POSTPROCESSING_OPS``,
                # which the operator owns and this code cannot reason about. A
                # failure inside it is a fault in that operation rather than a
                # malformed request, so leave it to the error handler.
                raise
            # The caller turns this into a message on the response without
            # logging it, and these types are broad enough to also cover a
            # genuine fault in a built-in operation, so keep the traceback.
            logger.warning(
                "Post-processing operation %s failed and was reported as a bad request",
                operation,
                exc_info=True,
            )
            if isinstance(ex, KeyError):
                # Every KeyError a built-in operation raises names a column or
                # MultiIndex level the options asked for and the result does
                # not have. `str(KeyError)` is only the repr'd key, which alone
                # reads as a bare quoted string.
                raise InvalidPostProcessingError(
                    _(
                        "The `%(operation)s` post-processing operation "
                        "references a column or level that is not in the query "
                        "result: %(name)s",
                        operation=operation,
                        name=ex.args[0] if ex.args else ex,
                    )
                ) from ex
            raise InvalidPostProcessingError(
                _(
                    "The `%(operation)s` post-processing operation failed: %(message)s",
                    operation=operation,
                    message=str(ex),
                )
            ) from ex

    def _is_resample_calendar_column(self) -> bool:
        """Resolve physical temporal metadata for legacy and base-axis charts."""
        if self.datasource is None:
            return False
        names = [self.granularity or get_x_axis_label(self.columns)]
        if not self.granularity:
            names.extend(
                col.get("sqlExpression")
                for col in get_base_axis_columns(self.columns)[:1]
                if isinstance(col, dict)
            )
        time_col = next(
            (col for col in self.datasource.columns if col.column_name in names), None
        )
        is_calendar = getattr(self.datasource, "is_calendar_date_column", None)
        return bool(callable(is_calendar) and is_calendar(time_col))

    def _is_tree_date_column(self, column: Any, is_calendar: Any) -> bool:
        """Return whether tree-level metadata describes a plain calendar DATE."""
        if column is None:
            return False
        if callable(is_calendar):
            return bool(is_calendar(column))
        column_type = getattr(column, "type", None)
        if not isinstance(column_type, str):
            return False
        normalized = column_type.strip().lower()
        return (
            normalized == "date"
            or normalized.startswith("date32")
            or normalized.startswith("date64")
        )

    def _resolve_tree_rows_options(self, options: dict[str, Any]) -> dict[str, Any]:
        """Annotate tree levels whose ``time_column`` is a calendar DATE column."""
        if self.datasource is None:
            return options
        levels = options.get("levels")
        if not isinstance(levels, list):
            return options

        is_calendar = getattr(self.datasource, "is_calendar_date_column", None)
        columns_by_name = {
            cast(str, col.column_name): col for col in self.datasource.columns
        }
        resolved_levels: list[Any] = []
        changed = False
        for level in levels:
            if (
                isinstance(level, dict)
                and "is_date" not in level
                and isinstance(time_column := level.get("time_column"), str)
                and time_column
                and self._is_tree_date_column(
                    columns_by_name.get(time_column), is_calendar
                )
            ):
                resolved_levels.append({**level, "is_date": True})
                changed = True
            else:
                resolved_levels.append(level)
        if not changed:
            return options
        return {**options, "levels": resolved_levels}

    def _resample_display_bound(
        self, bound: datetime | None, df: DataFrame
    ) -> datetime | None:
        """Align explicit instants with a datasource's normalized display frame."""
        if bound is None or bound.utcoffset() is None or self.datasource is None:
            return bound
        if self._is_resample_calendar_column():
            return bound.replace(tzinfo=None)
        get_timezone = getattr(self.datasource, "get_dataset_timezone", None)
        dataset_timezone = get_timezone() if callable(get_timezone) else None
        if (zone := get_zone(dataset_timezone)) is not None:
            return bound.astimezone(zone).replace(tzinfo=None)
        # normalize_dttm_col applies the legacy display offset after reading
        # UTC timestamps. Padding must use that same frame, exactly once.
        offset = getattr(self.datasource, "offset", 0) or 0
        if index_timezone := getattr(df.index, "tz", None):
            return (
                bound.astimezone(timezone.utc) + timedelta(hours=offset)
            ).astimezone(index_timezone)
        return bound.astimezone(timezone.utc).replace(tzinfo=None) + timedelta(
            hours=offset
        )

    def _resolve_resample_options(
        self, options: dict[str, Any], df: DataFrame
    ) -> dict[str, Any]:
        """
        Translate the `fill_time_range` flag into explicit resample boundaries.

        Clients cannot supply the boundaries themselves because time ranges may be
        expressed in natural language (e.g. `Last week`) and are only resolved into
        concrete datetimes server side. Client-supplied ``time_range_start`` /
        ``time_range_end`` are ignored in favor of the query's resolved bounds.

        :param options: Options of the `resample` post processing operation.
        :return: Options with the boundaries of the queried time range applied.
        """
        if not options.get("fill_time_range"):
            return options

        resolved = {
            key: value
            for key, value in options.items()
            if key not in ("fill_time_range", "time_range_start", "time_range_end")
        }
        resolved["time_range_start"] = self._resample_display_bound(self.from_dttm, df)
        resolved["time_range_end"] = self._last_complete_period_bound(
            self._resample_display_bound(self.to_dttm, df), df
        )
        return resolved

    def _last_complete_period_bound(
        self, bound: datetime | None, df: DataFrame
    ) -> datetime | None:
        """
        Keep ``exclude_incomplete_period`` from being undone by the padding.

        Filling the entire time range would add the current period again, as an
        empty or zero point. A period is complete once its start is at least one
        time grain ago, so later starts are cut off. Without a known width for the
        grain the series just ends with its last row.
        """
        if bound is None or not self.extras.get("exclude_incomplete_period"):
            return bound
        # pylint: disable=import-outside-toplevel
        from superset.common.utils.time_range_utils import get_dataset_now
        from superset.connectors.sqla.partition_mapping import grain_bucket_width
        from superset.models.helpers import WEEK_GRAINS

        grain = next(
            (
                column["timeGrain"]
                for column in get_base_axis_columns(self.columns)
                if isinstance(column, dict) and column.get("timeGrain")
            ),
            self.extras.get("time_grain_sqla"),
        )
        if not grain:
            return bound
        database = getattr(self.datasource, "database", None)
        width = grain_bucket_width(grain, getattr(database, "backend", ""))
        if width is None:
            return None
        if grain in (TimeGrain.WEEK_ENDING_SATURDAY, TimeGrain.WEEK_ENDING_SUNDAY):
            # These label a week with its last day.
            width = relativedelta(days=1)
        # The same clock as the filter of the query, which reads it as the time
        # shown: a dataset offset is already part of it.
        now = get_dataset_now(self.datasource) or datetime.now()
        if bound.tzinfo:
            now = now.replace(tzinfo=timezone.utc).astimezone(bound.tzinfo)
        last_start = now - width
        if grain in WEEK_GRAINS and not df.index.empty:
            # A weekly rule labels its bins with one day of the week. Anywhere
            # else in the last complete week, the bound would fall into the bin
            # of the current one. The rows tell which day weeks are labelled with.
            last_start = last_start.replace(hour=0, minute=0, second=0, microsecond=0)
            last_start -= timedelta(
                days=(last_start.weekday() - df.index.max().weekday()) % 7
            )
        # The bound is exclusive, and a period that ends right now is complete.
        return min(bound, last_start + timedelta(microseconds=1))
