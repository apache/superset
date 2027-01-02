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
# pylint: disable=too-many-lines
"""a collection of model-related helper classes and functions"""

from __future__ import annotations

import ast
import builtins
import copy
import dataclasses
import logging
import math
import re
import uuid
from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from enum import Enum
from functools import cache, partial
from typing import (
    Any,
    cast,
    ClassVar,
    Literal,
    NamedTuple,
    Optional,
    TYPE_CHECKING,
    TypedDict,
    Union,
)
from zoneinfo import ZoneInfo

import dateutil.parser
import humanize
import numpy as np
import pandas as pd
import pytz
import sqlalchemy as sa
import yaml
from dateutil.relativedelta import relativedelta
from flask import current_app as app, g
from flask_appbuilder import Model
from flask_appbuilder.models.decorators import renders
from flask_appbuilder.models.mixins import AuditMixin
from flask_appbuilder.security.sqla.models import User
from flask_babel import get_locale, lazy_gettext as _
from jinja2.exceptions import TemplateError, UndefinedError
from markupsafe import escape, Markup
from marshmallow import ValidationError
from pandas import DateOffset, Timedelta
from sqlalchemy import and_, Column, or_, UniqueConstraint
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import (
    declared_attr,
    Mapped,
    Mapper,
    Session,
    validates,
    with_loader_criteria,
)
from sqlalchemy.orm.session import ORMExecuteState
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import (
    ColumnClause,
    ColumnElement,
    Grouping,
    literal_column,
    TextClause,
)
from sqlalchemy.sql.expression import Label, Select, TextAsFrom
from sqlalchemy.sql.selectable import Alias, TableClause
from sqlalchemy_utils import UUIDType

from superset import db, is_feature_enabled, security_manager
from superset.advanced_data_type.types import AdvancedDataTypeResponse
from superset.common.db_query_status import QueryStatus
from superset.common.grouping_sets import (
    grouping_marker_label,
    grouping_sets_clause,
)
from superset.common.utils import dataframe_utils
from superset.common.utils.time_range_utils import (
    get_compared_filter_range,
    get_offset_custom_or_inherit,
    get_since_until_from_query_object,
    get_since_until_from_temporal_filter,
    get_time_offset_range,
    get_time_range_normalizer,
    get_zone_from_datasource,
    is_valid_date,
    is_valid_date_range,
)
from superset.connectors.sqla.partition_mapping import (
    build_mirrored_predicates,
    CLOCKS_GO_BACK_AT_MOST,
    clocks_go_back_too_far,
    failure_names_mirror_identifier,
    grain_bucket_width,
    holds_days_only,
    is_unmirrorable,
    LOWER_BOUND_OPERATORS,
    mirror_operator,
    normalize_mixed_numbers,
    PartitionMapping,
    raw_probe_value,
    resolve_partition_mapping,
    UNMIRRORABLE,
    UNMIRRORABLE_ESCAPING,
    UNMIRRORABLE_OFFSET,
    UPPER_BOUND_OPERATORS,
    value_round_trips,
)
from superset.constants import (
    CacheRegion,
    EMPTY_STRING,
    EPOCH_FORMATS,
    NULL_STRING,
    SKIP_VISIBILITY_FILTER_CLASSES,
    TimeGrain,
    UTC_LITERAL_KEY,
)
from superset.db_engine_specs.base import TimestampExpression
from superset.db_engine_specs.exceptions import SupersetDBAPIError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    AdvancedDataTypeResponseError,
    ColumnNotFoundException,
    InvalidPostProcessingError,
    OAuth2Error,
    OAuth2RedirectError,
    QueryClauseValidationException,
    QueryObjectValidationError,
    SupersetDisallowedSQLFunctionException,
    SupersetDisallowedSQLTableException,
    SupersetErrorException,
    SupersetErrorsException,
    SupersetException,
    SupersetGenericDBErrorException,
    SupersetParseError,
    SupersetSecurityException,
    SupersetSyntaxErrorException,
    SupersetTemplateException,
    TimeOffsetQueryFailedException,
)
from superset.extensions import feature_flag_manager
from superset.jinja_context import (
    BaseTemplateProcessor,
    JinjaTemplateProcessor,
    safe_proxy,
)
from superset.sql.metric_normalization import normalize_custom_metric
from superset.sql.parse import (
    is_atomic_expression,
    is_constant_expression,
    sanitize_clause,
    SQLScript,
    SQLStatement,
    Table,
)
from superset.superset_typing import (
    AdhocColumn,
    AdhocMetric,
    Column as ColumnTyping,
    FilterValue,
    FilterValues,
    Metric,
    OrderBy,
    QueryObjectDict,
    TimeWindow,
)
from superset.utils import core as utils, json
from superset.utils.core import (
    DateColumn,
    DTTM_ALIAS,
    FilterOperator,
    GenericDataType,
    get_base_axis_columns,
    get_base_axis_labels,
    get_column_name,
    get_column_names,
    get_metric_names,
    get_non_base_axis_columns,
    get_user_id,
    get_x_axis_label,
    is_adhoc_column,
    MediumText,
    normalize_dttm_col,
    QueryObjectFilterClause,
    remove_duplicates,
    SqlExpressionType,
    TIME_COMPARISON,
)
from superset.utils.date_parser import (
    get_past_or_future,
    is_constant_human_timedelta,
    move_elapsed,
    normalize_time_delta,
    resolve_wall_time,
    shift_range,
    TimeDeltaAmbiguousError,
    to_instant,
)
from superset.utils.dates import (
    datetime_to_epoch,
    is_date_only_format,
    is_iso_python_date_format,
    normalize_time_bound,
)
from superset.utils.jinja_blocks import strip_delimited
from superset.utils.rls import (
    apply_rls,
    get_disallowed_tables,
    get_predicates_for_table,
    get_rls_schema,
    get_unqualified_table_schemas,
    has_qualified_table_entry,
    qualify_table,
    reads_unqualified_table,
    RLSSchema,
    SearchPath,
)
from superset.utils.temporal_semantics import (
    BucketLabels,
    can_split_hours,
    CONFIG_DEFAULT_KEY,
    FEATURE_FLAG,
    is_hour_or_less,
    parse_dataset_zone,
    RepeatedHourError,
    repeats_an_hour,
    resolve_temporal_semantics,
    SPLIT_HOURS_KEY,
    TemporalSemantics,
    utc_to_local,
)
from superset.utils.timing_metrics import timed


class ValidationResultDict(TypedDict):
    """Type for validation result objects returned by validate_expression."""

    valid: bool
    errors: list[dict[str, Any]]


if TYPE_CHECKING:
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.db_engine_specs import BaseEngineSpec
    from superset.models.core import Database

logger = logging.getLogger(__name__)

VIRTUAL_TABLE_ALIAS = "virtual_table"
SERIES_LIMIT_SUBQ_ALIAS = "series_limit"
SERIES_LIMIT_NULL_SUBQ_ALIAS = "series_limit_null"
# Constant marker carried by the series-limit ranking subquery: a matched
# top series whose value is NULL is indistinguishable from an unmatched row
# by the series column alone.
SERIES_LIMIT_MATCH_COLUMN = "superset_series_limit_match__"
# Whether a ranked top series contains a NULL in any series dimension. The
# ranking subquery is joined a second time on this flag so that only
# NULL-containing tuples pay for a null-safe comparison (see the join below).
SERIES_LIMIT_HAS_NULL_COLUMN = "superset_series_limit_has_null__"

# Offset join column suffix used for joining offset results
OFFSET_JOIN_COLUMN_SUFFIX = "__offset_join_column_"


def is_date_column_type(
    db_engine_spec: type["BaseEngineSpec"],
    column_type: str | None,
    db_extra: dict[str, Any] | None = None,
) -> bool:
    """Return whether a temporal column's type holds dates with no time of day."""
    sqla_type = db_engine_spec.get_sqla_column_type(column_type, db_extra=db_extra)
    return isinstance(sqla_type, sa.Date)


def resolve_python_date_format(
    column_name: str,
    python_date_format: str | None,
    db_extra: dict[str, Any] | None = None,
) -> str | None:
    """A column's own date format, or the one its database's extra sets for it."""
    return python_date_format or (db_extra or {}).get(
        "python_date_format_by_column_name", {}
    ).get(column_name)


def is_date_only_text_column(
    db_engine_spec: type["BaseEngineSpec"],
    column_type: str | None,
    python_date_format: str | None,
    db_extra: dict[str, Any] | None = None,
) -> bool:
    """
    Return whether a text column holds dates with no time of day, and is compared
    with bounds that hold none either.

    Engines whose ``convert_dttm`` answers for text, such as SQLite, compare it
    with bounds that keep their time of day, so it isn't one there.
    """
    if not column_type or not is_date_only_format(python_date_format):
        return False
    if not db_engine_spec.is_string_column_type(column_type, db_extra=db_extra):
        return False
    return not db_engine_spec.convert_dttm(
        column_type, datetime(2000, 1, 1), db_extra=db_extra
    )


def get_effective_hours_offset(
    db_engine_spec: type["BaseEngineSpec"],
    column_type: str | None,
    offset_hours: float,
    db_extra: dict[str, Any] | None = None,
    python_date_format: str | None = None,
) -> float:
    """
    Return the dataset offset a temporal column can represent: only whole days
    for a ``DATE`` column, or for text in a date-only ``python_date_format``.
    """
    if is_date_column_type(
        db_engine_spec, column_type, db_extra=db_extra
    ) or is_date_only_text_column(
        db_engine_spec, column_type, python_date_format, db_extra=db_extra
    ):
        # int() deliberately truncates toward zero; // would turn -1h into -24h.
        return int(offset_hours / 24) * 24
    return offset_hours


# Right suffix used for joining offset results
R_SUFFIX = "__right_suffix"


def build_like_predicate(
    expr: ColumnElement[Any],
    search: str,
) -> ColumnElement[Any]:
    """
    Build a case-insensitive containment predicate for ``expr``.

    Uses ``contains(..., autoescape=True)`` rather than a raw ``LIKE ...
    ESCAPE`` clause because BigQuery's GoogleSQL dialect has no ESCAPE
    keyword and rejects it outright; ``contains()`` lets each dialect's
    compiler render wildcard-escaping in its own supported syntax (BigQuery's
    compiler swaps in backslash-escaping instead of an ESCAPE clause).

    ``lower(expr) LIKE lower('%term%')`` is used rather than ``ILIKE`` because
    the latter is not portable across engines.

    ``lower()`` is only defined for string types on strict engines (e.g.
    PostgreSQL), so non-string expressions (numeric, boolean, date, or
    untyped) are cast to a string first. String columns are left untouched.
    """
    if not isinstance(expr.type, sa.String):
        # A bare VARCHAR is invalid where a length is required (Oracle renders
        # VARCHAR2, Db2 VARCHAR(None)); MSSQL needs NVARCHAR to keep characters
        # outside the database code page.
        cast_type = (
            sa.String()
            .with_variant(sa.String(4000), "oracle")
            .with_variant(sa.String(32672), "ibm_db_sa")
            .with_variant(sa.Unicode(), "mssql")
        )
        expr = sa.cast(expr, cast_type)
    return _ContainsSearch(sa.func.lower(expr), search.lower())


class _ContainsSearch(ColumnElement[bool]):
    """
    ``expr LIKE '%term%'`` with the term's wildcards escaped.

    Rendering is deferred to compile time so ClickHouse can be special-cased:
    its SQLAlchemy compiler rejects the ``ESCAPE`` clause that
    ``contains(..., autoescape=True)`` emits. The compiled output is the
    grouped ``contains()`` expression, so it is identical to calling
    ``contains()`` directly on every other dialect.
    """

    inherit_cache = True
    type = sa.Boolean()
    _is_implicitly_boolean = True
    _traverse_internals = [
        ("expr", visitors.InternalTraversal.dp_clauseelement),
        ("term", visitors.InternalTraversal.dp_string),
    ]

    def __init__(self, expr: ColumnElement[Any], term: str) -> None:
        super().__init__()
        self.expr = expr
        self.term = term

    @property
    def _from_objects(self) -> list[Any]:
        return self.expr._from_objects


@compiles(_ContainsSearch)
def _compile_contains_search(element: _ContainsSearch, compiler: Any, **kw: Any) -> str:
    predicate = element.expr.contains(element.term, autoescape=True)
    return compiler.process(predicate.self_group(), **kw)


@compiles(_ContainsSearch, "clickhousedb")
def _compile_contains_search_clickhouse(
    element: _ContainsSearch, compiler: Any, **kw: Any
) -> str:
    # ClickHouse's LIKE has no ESCAPE clause; backslash is its native escape.
    term = element.term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return compiler.process(element.expr.contains(term).self_group(), **kw)


def build_native_like_predicate(
    expr: ColumnElement[Any], search: str, engine_spec: type["BaseEngineSpec"]
) -> ColumnElement[Any]:
    """Build the internal native search predicate with dialect-specific literals."""
    from superset.db_engine_specs.clickhouse import ClickHouseBaseEngineSpec
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    lowered = sa.func.lower(expr)
    if engine_spec.engine == "bigquery":
        # STRPOS has no LIKE escape layer: trailing backslashes remain plain data.
        return sa.func.strpos(lowered, sa.func.lower(sa.literal(search))) > 0
    if issubclass(engine_spec, ClickHouseBaseEngineSpec):
        # ClickHouse compilers reject LIKE ... ESCAPE; position() matches the term
        # as plain data, like STRPOS above.
        return sa.func.position(lowered, sa.func.lower(sa.literal(search))) > 0
    escaped = search.replace("/", "//").replace("%", "/%").replace("_", "/_")
    if issubclass(engine_spec, MssqlEngineSpec):
        # SQL Server and its derivatives treat '[' as a wildcard-class opener.
        escaped = escaped.replace("[", "/[")
    return lowered.like(sa.func.lower(sa.literal("%" + escaped + "%")), escape="/")


def _validate_literal_filter_value(operator: str, value: Any) -> None:
    """Reject malformed private predicates before SQLAlchemy receives them."""
    list_operators = {
        utils.FilterOperator.IN,
        utils.FilterOperator.NOT_IN,
        utils.FilterOperator.CONTAINS_ANY,
        utils.FilterOperator.CONTAINS_ALL,
    }
    if operator in list_operators:
        if not isinstance(value, (list, tuple)) or not value:
            raise QueryObjectValidationError(
                _(
                    "Literal membership filters require "
                    "a non-empty list of scalar values"
                )
            )
        values = value
    else:
        values = [value]
    if any(
        item is not None
        and (
            type(item) not in (str, bool, int, float)
            or (isinstance(item, float) and not math.isfinite(item))
        )
        for item in values
    ):
        raise QueryObjectValidationError(_("Literal filters require scalar values"))


def _is_parenthesized(sqla_col: ColumnElement) -> bool:
    """
    Return ``True`` when ``sqla_col`` is already wrapped in a ``Grouping``.

    Calculated columns are parenthesized at the converter level
    (``Grouping(literal_column(...))``), optionally behind a ``Label``. This
    guards the filter-loop wrap below from adding a redundant second
    ``Grouping`` (``((expr))``) for adhoc columns that reference a saved
    calculated column.
    """
    return isinstance(sqla_col, Grouping) or (
        isinstance(sqla_col, Label) and isinstance(sqla_col.element, Grouping)
    )


def grouped_literal_column(
    expression: str,
    type_: Any = None,
    unwrap_atomic: bool = False,
    engine: str = "base",
) -> ColumnElement:
    """
    Embed a calculated-column SQL expression wrapped in parentheses.

    The parentheses keep a low-precedence operator inside the expression (a
    bare ``OR``, or ``+`` next to a ``*`` in a time-grain or epoch template)
    from leaking into the surrounding SQL. A trailing single-line comment
    (``--``, ``#``, or Snowflake's ``//``) would otherwise swallow the closing
    parenthesis (``(... -- x)`` -> unclosed paren), so the expression is ended
    with a newline when it may contain one.

    With ``unwrap_atomic``, an expression that is already a single operand (a
    bare column, one function call, or already parenthesized; see
    ``is_atomic_expression``, parsed with ``engine``'s dialect) is embedded as
    is, so the time-grain and epoch templates don't render ``DATE((f(ds)))``.
    """
    if unwrap_atomic and is_atomic_expression(expression, engine):
        return literal_column(expression, type_=type_)
    if any(marker in expression for marker in ("--", "#", "//")):
        expression = f"{expression}\n"
    return Grouping(literal_column(expression, type_=type_))


def _normalize_mssql_virtual_dataset_sql(
    sql: str, parsed_script: SQLScript, engine: str
) -> str:
    """Remove SQL Server ordering that is invalid inside a derived table."""
    if engine != "mssql" or not parsed_script.statements:
        return sql

    statement = parsed_script.statements[0]
    if not isinstance(statement, SQLStatement):
        return sql

    return (
        parsed_script.format()
        if statement.remove_unbounded_top_level_order_by()
        else sql
    )


def _as_wall_clock(series: pd.Series) -> pd.Series:
    """
    Return a datetime series as local wall-clock readings, dropping any
    timezone. Series of other dtypes are returned unchanged.
    """
    if isinstance(series.dtype, pd.DatetimeTZDtype):
        return series.dt.tz_localize(None)
    return series


class _TemporalColumnMetadata(NamedTuple):
    """Temporal metadata resolved from a physical dataset column."""

    is_temporal: bool = False
    python_date_format: str | None = None


@dataclasses.dataclass(frozen=True, eq=False)
class _SqlTimeColumn:
    """Keep raw bucket values and row labels separate from their display settings."""

    values: pd.Index
    index: pd.Index
    display: DateColumn
    shifted_in_sql: bool

    def __deepcopy__(self, _memo: dict[int, Any]) -> _SqlTimeColumn:
        """Pandas can share the immutable indexes when it copies frame attributes."""
        return self


def _get_temporal_physical_column_metadata(
    datasource: Any, column_name: str | None
) -> _TemporalColumnMetadata:
    """Resolve temporal metadata using the physical column's precedence rules."""
    if not column_name or not hasattr(datasource, "get_column"):
        return _TemporalColumnMetadata()
    column = datasource.get_column(column_name.strip())
    if not column:
        return _TemporalColumnMetadata()
    if isinstance(column, dict):
        declared_is_dttm = column.get("is_dttm")
        is_temporal = (
            bool(declared_is_dttm)
            if declared_is_dttm is not None
            else column.get("type_generic") == GenericDataType.TEMPORAL
        )
        python_date_format = column.get("python_date_format")
    else:
        is_temporal_property = getattr(column, "is_temporal", None)
        if is_temporal_property is not None:
            is_temporal = bool(is_temporal_property)
        else:
            declared_is_dttm = getattr(column, "is_dttm", None)
            is_temporal = (
                bool(declared_is_dttm)
                if declared_is_dttm is not None
                else getattr(column, "type_generic", None) == GenericDataType.TEMPORAL
            )
        python_date_format = getattr(column, "python_date_format", None)
    return _TemporalColumnMetadata(
        is_temporal=is_temporal,
        python_date_format=(str(python_date_format) if python_date_format else None),
    )


def _temporal_axis_parse_error(column_name: str) -> QueryObjectValidationError:
    """Build the user-facing error for an unparseable temporal join axis."""
    return QueryObjectValidationError(
        _(
            "Unable to align time comparison because temporal axis "
            "'%(column)s' contains values that cannot be parsed as datetimes. "
            "Update the column's datetime format or choose a valid temporal "
            "column.",
            column=column_name,
        )
    )


def _apply_temporal_join_format(
    series: pd.Series,
    column_name: str,
    datetime_format: str | None,
) -> pd.Series:
    """Apply a dataset column's declared datetime format to working values."""
    if not datetime_format:
        return series
    working_df = pd.DataFrame({column_name: series.copy()})
    normalize_dttm_col(
        working_df,
        (
            DateColumn(
                col_label=column_name,
                timestamp_format=datetime_format,
            ),
        ),
    )
    return working_df[column_name]


def _parse_temporal_join_values(series: pd.Series, column_name: str) -> pd.Series:
    """Parse working temporal values and wrap pandas parser-policy errors."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return series
    try:
        return pd.to_datetime(series, errors="coerce", format="mixed")
    except ValueError as ex:
        if "Mixed timezones" in str(ex):
            # pandas 3 refuses to unify a column of strings carrying different
            # fixed UTC offsets into a single dtype; parsed element-by-element
            # it still yields each value's own tz-aware Timestamp (object
            # dtype), which the wall-clock fallback in this function's caller
            # (`_coerce_temporal_join_series`) already knows how to normalize.
            return series.map(
                lambda value: pd.NaT if pd.isna(value) else pd.to_datetime(value)
            )
        raise _temporal_axis_parse_error(column_name) from ex
    except TypeError as ex:
        raise _temporal_axis_parse_error(column_name) from ex


def _retry_temporal_join_values_at_wider_resolution(
    series: pd.Series,
    column_name: str,
    datetime_format: str | None,
) -> pd.Series:
    """Retry valid values outside pandas' nanosecond datetime range."""
    resolution = (
        datetime_format.removeprefix("epoch_")
        if datetime_format in EPOCH_FORMATS
        else "s"
    )
    try:
        if datetime_format and datetime_format not in EPOCH_FORMATS:
            parsed_values = [
                datetime.strptime(str(value), datetime_format)
                if pd.notna(value)
                else None
                for value in series
            ]
        else:
            parsed_values = series
        converted = pd.Series(
            pd.array(parsed_values, dtype=f"datetime64[{resolution}]"),
            index=series.index,
            name=series.name,
        )
    except (OverflowError, TypeError, ValueError) as ex:
        raise _temporal_axis_parse_error(column_name) from ex
    if (series.notna() & converted.isna()).any():
        raise _temporal_axis_parse_error(column_name)
    return converted


def _coerce_temporal_join_series(
    series: pd.Series,
    column_name: str,
    datetime_format: str | None = None,
) -> pd.Series:
    """Parse a temporal join series losslessly and normalize it to wall clocks."""
    if series.isna().all():
        return series

    converted = _apply_temporal_join_format(series, column_name, datetime_format)
    converted = _parse_temporal_join_values(converted, column_name)
    if (series.notna() & converted.isna()).any():
        converted = _retry_temporal_join_values_at_wider_resolution(
            series, column_name, datetime_format
        )

    if isinstance(converted.dtype, pd.DatetimeTZDtype):
        return converted.dt.tz_localize(None)
    if pd.api.types.is_datetime64_any_dtype(converted):
        return converted

    def as_wall_clock(value: Any) -> pd.Timestamp:
        if pd.isna(value):
            return pd.NaT
        timestamp = pd.Timestamp(value)
        return timestamp.tz_localize(None) if timestamp.tzinfo else timestamp

    return converted.map(as_wall_clock)


def _has_multiple_utc_offsets(series: pd.Series) -> bool:
    """Return whether every value is timezone-aware and offsets differ."""
    utc_offsets: set[timedelta | None] = set()
    for value in series.dropna():
        try:
            timestamp = pd.Timestamp(value)
        except (TypeError, ValueError):
            return False
        if timestamp.tzinfo is None:
            return False
        utc_offsets.add(timestamp.utcoffset())
    return len(utc_offsets) > 1


def _elapsed_offset(
    datasource: object, offset: str | None, time_grain: str | None
) -> Callable[[Any, int], Any] | None:
    """
    A function that moves a local label by an offset in hours, minutes or seconds,
    forward or back (1 or -1), as the compared range was moved.

    ``None`` when labels move with the clock: without a zone, or by days and longer,
    or in buckets longer than an hour, which can have a clock change inside.
    """
    zone = get_zone_from_datasource(datasource)
    if zone is None or not offset or (time_grain and not is_hour_or_less(time_grain)):
        return None
    try:
        parts = normalize_time_delta(offset)
    except TimeDeltaAmbiguousError:
        return None
    if not parts.keys() <= {"hours", "minutes", "seconds"}:
        return None
    delta = timedelta(**parts)

    def move(label: Any, sign: int) -> Any:
        if pd.isna(label) or not isinstance(label, datetime):
            return label
        return pd.Timestamp(move_elapsed(label, sign * delta, zone))

    return move


def _shift_grainless_temporal_source(
    source: pd.Series,
    offset: str,
    delta: DateOffset | None,
    zone: ZoneInfo | None = None,
) -> pd.Series:
    """
    Shift a temporal join source after validating free-form anchors.

    In a ``zone``, a phrase such as "1 day 24 hours ago" moves each value as
    ``shift_range`` moved the bounds of the compared query.
    """
    if delta is None and not is_constant_human_timedelta(offset):
        raise QueryObjectValidationError(
            _("Time Grain must be specified when using Time Comparison.")
        )
    if source.isna().all():
        return source.map(lambda value: pd.NaT)
    if delta is not None:
        return source + delta

    def shift(value: pd.Timestamp) -> pd.Timestamp:
        if pd.isna(value):
            return value
        truncated = value.floor("s").to_pydatetime()
        if zone is not None:
            moved, _until = shift_range(truncated, None, offset, zone)
            return value + (moved.replace(tzinfo=None) - truncated) if moved else value
        return value + (get_past_or_future(offset, truncated) - truncated)

    return source.map(shift)


def _move_past_clock_gaps(
    shifted: pd.Series, compared: pd.Series, zone: ZoneInfo
) -> pd.Series:
    """
    ``shifted`` with each local time that clocks in ``zone`` skip moved forward,
    as ``shift_range`` moved the bounds of the compared query.

    A skipped time that is in ``compared`` stays. Only values that are not instants
    have one, such as the midnight of a ``DATE`` column.
    """
    stored = set(compared.dropna())

    def move(value: Any) -> Any:
        if pd.isna(value) or not isinstance(value, datetime) or value in stored:
            return value
        label = pd.Timestamp(value).floor("s").to_pydatetime()
        return value + (resolve_wall_time(label, zone).replace(tzinfo=None) - label)

    return shifted.map(move)


#: Returned by `ExploreMixin._as_probe_input` when the engine cannot render a
#: filter value as a literal. A sentinel rather than `None`, because `None` is a
#: filter value in its own right.
_UNRENDERABLE = object()

#: `_UNMIRRORABLE` is `UNMIRRORABLE`, imported from
#: `superset.connectors.sqla.partition_mapping` so the preview path can
#: recognise the same object. Kept under the private name here because it
#: appears throughout this module, and separate from `_UNRENDERABLE` because the
#: two decline for different reasons: that one is an engine that cannot render a
#: literal at all, which is worth a warning, and this one is an ordinary filter
#: the mirror has to stay quiet about.
#:
#: `_UNMIRRORABLE_OFFSET` and `_UNMIRRORABLE_ESCAPING` are the same decline
#: with the reasons the preview needs to explain them -- a bound in a time
#: frame the transform would discard, and a value the driver and the engine
#: would not spell the same way. `is_unmirrorable` recognises any of them.
_UNMIRRORABLE = UNMIRRORABLE
_UNMIRRORABLE_OFFSET = UNMIRRORABLE_OFFSET
_UNMIRRORABLE_ESCAPING = UNMIRRORABLE_ESCAPING


def _is_temporal_column(col: Optional["TableColumn"]) -> bool:
    """
    Whether the engine compares ``col`` as a date or timestamp.

    By generic type rather than the ``is_dttm`` flag alone, as
    `ExploreMixin._engine_literal_resolution` reads it -- and not on a column
    stored as text, which that flag can also mark. There the engine compares
    the text with the text, so nothing is cast to an instant.
    """
    if col is None or not col.type or col.type_generic != GenericDataType.TEMPORAL:
        return False
    stored = col.db_engine_spec.get_column_spec(col.type, db_extra=col.db_extra)
    return stored is None or stored.generic_type != GenericDataType.STRING


def _instant_from_filter_value(value: Any) -> Optional[datetime]:
    """
    The instant a filter value denotes, or `None` if it denotes none.

    Only ISO 8601 is read, because it is the one format whose meaning is not a
    guess. A general parser reads ``'06/07/2026'`` as a date and ``'tomorrow'``
    as an instant, and a mirror derived from the wrong one of day and month is
    precisely the silent narrowing `ExploreMixin._mirror_probe_input` exists to
    prevent.

    Declining to read a value is therefore an answer, not a failure, and the
    caller has to treat it as one: on a column the engine compares more coarsely
    than the value carries, a value this cannot place cannot be mirrored at all.

    A value that is already a `datetime` -- an ungrained equality, as
    drill-to-detail builds -- is returned as it is, so that the same filter
    cannot mirror differently depending on which of the two shapes it arrived
    in. That asymmetry is what let the string case go unnoticed.

    An offset is kept rather than dropped, so the caller can see it and decline.
    """
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class LiteralResolution(Enum):
    """
    How much of a `datetime` survives into an engine's SQL literal for a column.

    A mirror has to describe a range no narrower than the predicate it stands in
    for, so the probe's bounds have to be widened to whatever the engine's own
    literal resolves to -- see `ExploreMixin._engine_literal_resolution`.
    """

    #: The literal carries the full value, so the bounds need no widening.
    FULL = "full"
    #: The literal is floored to the second.
    SECOND = "second"
    #: The literal is a bare date; the time of day is absent entirely.
    DAY = "day"


#: Instant `ExploreMixin._column_literal_resolution` measures a column at when
#: there is no particular value to measure. It carries both a time of day and a
#: sub-second part on purpose: `_engine_literal_resolution` detects what an
#: engine throws away by rendering two instants and comparing the text, and a
#: probe at midnight with no remainder leaves it nothing to detect.
_RESOLUTION_REFERENCE_INSTANT = datetime(2026, 1, 1, 12, 0, 0, 500000)


class CachedTimeOffset(TypedDict):
    """Result type for time offset processing"""

    df: pd.DataFrame
    queries: list[str]
    cache_keys: list[str | None]


# Keys used to filter QueryObjectDict for get_sqla_query parameters
SQLA_QUERY_KEYS = {
    "apply_fetch_values_predicate",
    "columns",
    "extras",
    "filter",
    "from_dttm",
    "granularity",
    "groupby",
    "inner_from_dttm",
    "inner_to_dttm",
    "is_rowcount",
    "is_timeseries",
    "is_window_totals",
    "metrics",
    "orderby",
    "order_desc",
    "to_dttm",
    "series_columns",
    "series_limit",
    "series_limit_metric",
    "group_others_when_limit_reached",
    "grouping_sets",
    "row_limit",
    "row_offset",
    "timeseries_limit",
    "timeseries_limit_metric",
    "time_shift",
}


def _unwrap_select_clause(sql: str, engine: str, *, orderby: bool = False) -> str:
    """Remove an intact synthetic prefix, or extract a rewritten clause from its AST.

    Preserve source SQL when the prefix is intact: regenerating unmodified
    dialect-specific expressions can change their semantics. RLS and comment
    normalization can move comments before the prefix; use the parsed clause
    in that case, never a keyword search through the formatted text.
    """
    prefix = "SELECT 1 ORDER BY " if orderby else "SELECT "
    if sql.startswith(prefix):
        return sql[len(prefix) :].strip()
    return SQLStatement(sql, engine).format_select_clause(
        orderby=orderby, apply_dialect=False
    )


def validate_adhoc_subquery(
    sql: str,
    database: Database,
    catalog: str | None,
    default_schema: str,
    engine: str,
) -> str:
    """
    Check if adhoc SQL contains sub-queries or nested sub-queries with table.

    If sub-queries are allowed, the adhoc SQL is modified to insert any applicable RLS
    predicates to it.

    :param sql: adhoc sql expression
    :raise SupersetSecurityException if sql contains sub-queries or
    nested sub-queries with table
    """
    parsed_statement = SQLStatement(sql, engine)
    rls_applied = False
    wrapped = False
    if parsed_statement.has_subquery():
        if not is_feature_enabled("ALLOW_ADHOC_SUBQUERY"):
            raise SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.ADHOC_SUBQUERY_NOT_ALLOWED_ERROR,
                    message=_("Custom SQL fields cannot contain sub-queries."),
                    level=ErrorLevel.ERROR,
                )
            )

        # Scope traversal needs a query root to find tables inside bare expressions
        # such as MAX((SELECT ...)), including Query-backed adhoc columns.
        if not parsed_statement.is_select() and not parsed_statement.is_set_operation():
            parsed_statement = SQLStatement(f"SELECT {sql}", engine)
            wrapped = True

        # enforce RLS rules in any relevant tables
        rls_schema = get_rls_schema(database, catalog, default_schema, sql)
        rls_applied = apply_rls(database, catalog, rls_schema, parsed_statement)

    # Only regenerate the SQL if RLS predicates were actually applied;
    # unnecessary round-tripping through sqlglot can alter dialect-specific
    # syntax.
    if not rls_applied:
        return sql
    if wrapped:
        return parsed_statement.format_select_clause()
    return parsed_statement.format()


def _unwrap_rewritten_expression(sql: str, engine: str, *, predicate: bool) -> str:
    """Take a rewritten expression back out of the synthetic statement around it.

    A select-list expression comes from the projection, a predicate from the
    ``WHERE``. A predicate that parsed as more than one condition cannot be put
    back as one, and is refused.
    """
    statement = SQLStatement(sql, engine)
    if not predicate:
        return statement.format_select_clause()
    try:
        return statement.format_where_clause()
    except SupersetParseError as ex:
        raise QueryObjectValidationError(
            _("Custom SQL fields cannot be safely rewritten with RLS filters.")
        ) from ex


def validate_stored_expression_at_query_time(
    expression: str,
    database: Database,
    catalog: str | None,
    schema: str | None,
    engine: str,
    *,
    predicate: bool = False,
) -> str:
    """
    Validate a stored column/metric expression at the point of use, applying the
    same sub-query policy and RLS injection as adhoc expressions. Only the
    dataset update path validates on save; v1 import
    (``superset/commands/dataset/importers/v1/``) and dataset duplication
    (``superset/commands/dataset/duplicate.py``) persist expressions as-is, and
    rows written before the save-time check was added were never validated at
    all. Jinja templating also rewrites the expression after save. The query
    sink is therefore the reliable place to enforce the policy.

    A parse failure is ambiguous: the expression may use dialect-specific syntax
    sqlglot cannot handle (e.g. ``DATE_ADD(ds, 1)`` on MySQL), it may be a
    fragment that only parses inside a select list (``DISTINCT <expr>``), or it
    may be unparseable precisely because something was appended to it. Before
    falling back to the raw expression, the synthetic ``SELECT <expr>`` form and
    the permissive dialect are used as detectors, so a sub-query or a second
    statement sitting next to benign-but-unparseable syntax is still caught.
    Only when no detector can parse the expression is validation skipped (and
    logged), matching the pre-gate behaviour for such expressions.

    A disallowed sub-query is surfaced as ``QueryObjectValidationError`` (a
    chart-level 400) to match the adhoc sinks, rather than a raw 403.

    :param predicate: the expression is a boolean condition embedded in a
        ``WHERE`` or ``HAVING``. It is parsed in that position, as
        ``SELECT 1 WHERE <expr>``, because a select list reads differently in
        some dialects: T-SQL takes ``name = <expr>`` there as an alias, which
        would turn a comparison into ``<expr> AS name`` once regenerated.
    """
    default_schema = schema or ""
    if not predicate:
        try:
            return validate_adhoc_subquery(
                expression, database, catalog, default_schema, engine
            )
        except SupersetSecurityException as ex:
            raise QueryObjectValidationError(ex.message) from ex
        except SupersetParseError:
            pass

    # Select-list fragments may only parse with a SELECT wrapper. Preserve any RLS
    # rewrite in the engine dialect, but do not embed SQL rendered in another dialect.
    wrapped = f"SELECT 1 WHERE {expression}" if predicate else f"SELECT {expression}"
    for dialect in (engine, "base"):
        try:
            if len(SQLScript(wrapped, dialect).statements) > 1:
                raise QueryObjectValidationError(
                    _("Custom SQL fields cannot be parsed as a single SQL statement.")
                )
            validated = validate_adhoc_subquery(
                wrapped, database, catalog, default_schema, dialect
            )
        except SupersetParseError:
            continue
        except SupersetSecurityException as ex:
            raise QueryObjectValidationError(ex.message) from ex
        if validated != wrapped:
            if dialect != engine:
                raise QueryObjectValidationError(
                    _("Custom SQL fields cannot be safely rewritten with RLS filters.")
                )
            return _unwrap_rewritten_expression(validated, engine, predicate=predicate)
        return expression

    logger.warning("Skipping query-time validation of unparseable stored expression")
    return expression


def validate_rendered_expression(
    expression: str,
    database: Database,
    catalog: str | None,
    schema: str | None,
) -> str:
    """
    Apply the stored-expression validation policy to a rendered expression.

    Query-time counterpart to ``validate_stored_expression``: it runs on the
    already-rendered expression that is embedded via ``literal_column`` and
    applies the same policy, failing closed on unparseable results.

    :param expression: the rendered expression
    :returns: the expression to embed, possibly rewritten with RLS predicates
    :raises QueryObjectValidationError: on multi-statement, set-operation,
        disallowed sub-query, or sanitization failures -- matching the
        ``QueryObjectValidationError`` contract callers already expect from
        ``validate_stored_expression_at_query_time``, rather than letting a
        raw ``SupersetSecurityException`` escape uncaught.
    """
    engine = database.backend
    wrapped = f"SELECT {expression}"

    try:
        parsed = SQLStatement(wrapped, engine)
    except SupersetParseError as ex:
        raise QueryObjectValidationError(
            _("Custom SQL fields cannot be parsed as a single SQL statement.")
        ) from ex

    if parsed.is_set_operation():
        raise QueryObjectValidationError(
            _("Custom SQL fields cannot contain set operations.")
        )

    try:
        wrapped = validate_adhoc_subquery(
            wrapped, database, catalog, schema or "", engine
        )
    except SupersetSecurityException as ex:
        raise QueryObjectValidationError(ex.message) from ex
    try:
        wrapped = sanitize_clause(wrapped, engine)
    except QueryClauseValidationException as ex:
        raise QueryObjectValidationError(ex.message) from ex

    return _unwrap_select_clause(wrapped, engine)


def json_to_dict(json_str: str) -> dict[Any, Any]:
    """
    Parse a stored JSON string, treating an empty value as ``{}``.

    The value must be valid JSON: anything else, trailing commas included,
    raises ``json.JSONDecodeError``.
    """
    if not json_str:
        return {}
    return json.loads(json_str)


def parse_template_params(value: str | dict[str, Any] | None) -> dict[str, Any]:
    """
    Read a dataset's ``template_params`` the way query execution does.

    Execution merges ``json_to_dict(template_params)`` into the Jinja context,
    so authorizing what a templated SQL reads must parse with that same
    function to see the same values. Anything other than a JSON object is
    rejected rather than coerced: execution would read such a value
    differently (``dict.update`` also accepts a list of key/value pairs), so
    no access decision based on it could be trusted.

    :raises ValueError: if ``value`` is neither empty nor a JSON object
    """
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    if not isinstance(value, str):
        raise ValueError("Template parameters must be a JSON object")
    params = json_to_dict(value)
    if not isinstance(params, dict):
        raise ValueError("Template parameters must be a JSON object")
    return params


def _canonical_template_params(value: str | dict[str, Any] | None) -> str | None:
    """Canonical JSON for ``template_params``, or ``None`` if unreadable.

    Serializing the parsed value makes the comparison type-sensitive the way
    Jinja is -- ``1``, ``true`` and ``1.0`` are distinct even though Python
    considers the dicts equal -- while ``sort_keys`` keeps it insensitive to
    key order and whitespace.
    """
    try:
        return json.dumps(parse_template_params(value), sort_keys=True)
    except ValueError:
        return None


def template_params_equivalent(
    left: str | dict[str, Any] | None,
    right: str | dict[str, Any] | None,
) -> bool:
    """Whether two ``template_params`` render the same values.

    Compared as execution reads them (see ``parse_template_params``), so
    re-serialized JSON with the same values is equivalent, but values of
    different JSON types are not. An unreadable value on either side is never
    equivalent, so callers re-authorize rather than skip (fail closed).
    """
    left_canonical = _canonical_template_params(left)
    return left_canonical is not None and left_canonical == _canonical_template_params(
        right
    )


def template_params_for_access_check(params: dict[str, Any]) -> dict[str, Any]:
    """Drop names the template processor takes as its own keyword arguments.

    A define/repoint access check renders the SQL with the submitted
    ``template_params``; the names in ``RESERVED_TEMPLATE_PARAM_NAMES`` are
    taken by the processor as constructor keyword arguments rather than exposed
    as Jinja variables, so execution never sees them in the render context.
    Dropping them here keeps the authorized render matching the executed one.
    Every other name, including ``database``, ``query`` and ``table``, is
    rendered at execution and so is kept here.
    """
    from superset.jinja_context import (  # pylint: disable=import-outside-toplevel
        RESERVED_TEMPLATE_PARAM_NAMES,
    )

    return {k: v for k, v in params.items() if k not in RESERVED_TEMPLATE_PARAM_NAMES}


UUID_NATIVE_TYPE_RE: re.Pattern[str] = re.compile(
    r"\b(uuid|uniqueidentifier)\b", re.IGNORECASE
)


#: Operators that compare an array column against whole array literal(s)
#: rather than element-wise. Named because two places have to agree on the set:
#: the branch that builds those literals, and the partition mirror that has to
#: record the same literal rather than the raw filter value.
_ARRAY_LITERAL_OPERATORS = {
    utils.FilterOperator.EQUALS,
    utils.FilterOperator.NOT_EQUALS,
    utils.FilterOperator.IN,
    utils.FilterOperator.NOT_IN,
}

#: Operators that compare a grained temporal column against displayed bucket
#: labels, which pandas shifts for display (Hours offset or dataset timezone).
_DISPLAYED_BUCKET_OPERATORS = {
    utils.FilterOperator.EQUALS,
    utils.FilterOperator.NOT_EQUALS,
    utils.FilterOperator.IN,
    utils.FilterOperator.NOT_IN,
    utils.FilterOperator.GREATER_THAN,
    utils.FilterOperator.LESS_THAN,
    utils.FilterOperator.GREATER_THAN_OR_EQUALS,
    utils.FilterOperator.LESS_THAN_OR_EQUALS,
}

#: Grains whose label is the last day of the bucket.
_WEEK_ENDING_GRAINS = {TimeGrain.WEEK_ENDING_SATURDAY, TimeGrain.WEEK_ENDING_SUNDAY}


#: ``[start, end)`` in naive UTC. ``None`` is an open end.
UtcRange = tuple[Optional[datetime], Optional[datetime]]


def _bucket_start(label_wall: datetime, width: relativedelta) -> datetime:
    """Where the bucket ``label_wall`` starts: at midnight, if it holds whole days."""
    if width.years or width.months or width.days:
        return label_wall.replace(hour=0, minute=0, second=0, microsecond=0)
    return label_wall


def bucket_label_wall_time(
    value: Any, zone: Optional[ZoneInfo] = None
) -> Optional[datetime]:
    """
    The naive wall-clock time a displayed bucket label names, or ``None``.

    A label arrives as epoch milliseconds of its wall time (drill-to-detail and
    cross-filters), a naive datetime or a naive ISO string. A value with a UTC
    offset names an instant, which is read in ``zone``. Without one it is no label.
    """
    if value is None or isinstance(value, bool):
        return None
    parsed: Optional[datetime]
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) or (
        isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value)
    ):
        try:
            parsed = datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        parsed = parsed.replace(tzinfo=None)
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        if zone is None:
            return None
        parsed = parsed.astimezone(zone).replace(tzinfo=None)
    return parsed.replace(fold=0)


def _wall_time_to_utc(wall: datetime, fold: int, zone: ZoneInfo) -> datetime:
    """The naive UTC time of the first or second (``fold``) ``wall`` in ``zone``."""
    aware = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
    return aware.replace(tzinfo=None)


def utc_ranges_on_either_side(
    wall: datetime, zone: ZoneInfo
) -> tuple[list[UtcRange], list[UtcRange]]:
    """
    The ``[start, end)`` ranges, naive UTC, in which the clock in ``zone`` shows a
    time before ``wall``, and those in which it shows ``wall`` or later.

    ``None`` is an open end. Clocks that go back show an earlier time again, so when
    ``wall`` is in the hour that repeats, each side is two ranges: 01:45 of the
    first pass is after 01:30, and 01:15 of the second pass, which follows it, is
    before.
    """
    first, second = (_wall_time_to_utc(wall, fold, zone) for fold in (0, 1))
    if first == second:
        return [(None, first)], [(first, None)]
    # Clocks change between the two readings, forward if the second is earlier.
    low, high = sorted((first, second))
    offset = low.replace(tzinfo=timezone.utc).astimezone(zone).utcoffset()
    before, change = low, high
    while change - before > timedelta(seconds=1):
        middle = before + timedelta(seconds=(change - before).total_seconds() // 2)
        if middle.replace(tzinfo=timezone.utc).astimezone(zone).utcoffset() == offset:
            before = middle
        else:
            change = middle
    if second < first or change == second:
        start = change if second < first else first
        return [(None, start)], [(start, None)]
    return [(None, first), (change, second)], [(first, change), (second, None)]


def grain_bucket_utc_ranges(
    label_wall: datetime, width: relativedelta, zone: ZoneInfo
) -> list[tuple[datetime, datetime]]:
    """
    The ``[start, end)`` ranges, naive UTC, holding the bucket ``label_wall``.

    A local day can be 23, 24 or 25 hours long, so the end is the next local
    boundary converted on its own, never ``start + 24h``. A wall time that
    happens twice is read at both occurrences, because a chart counts both
    passes under one label.
    """
    calendar = bool(width.years or width.months or width.days)
    label_wall = _bucket_start(label_wall, width)
    to_utc = partial(_wall_time_to_utc, zone=zone)
    span = timedelta(hours=width.hours, minutes=width.minutes, seconds=width.seconds)
    # Only a label that happens twice has a second pass to read, and that pass
    # ends at its own end. An unambiguous label ends at the first occurrence of
    # the end wall time.
    repeated = to_utc(label_wall, 1) > to_utc(label_wall, 0)
    folds = (0, 1) if repeated else (0,)
    if not calendar and span <= timedelta(hours=1):
        # One offset covers the whole bucket, so its end is its start plus its
        # width. Converting the end wall time instead would run past the
        # repeated hour into the second pass. The exceptions are Lord Howe Island,
        # whose clocks move by 30 minutes, and the Chatham Islands, whose clocks
        # move at a quarter to the hour. On two days a year their filter on an
        # hour or half-hour bucket near the change is off by part of the bucket.
        spans = sorted(
            {(to_utc(label_wall, f), to_utc(label_wall, f) + span) for f in folds}
        )
    else:
        spans = sorted(
            {(to_utc(label_wall, f), to_utc(label_wall + width, f)) for f in folds}
        )
    merged: list[tuple[datetime, datetime]] = []
    for start, end in spans:
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def parse_array_literal(value: Any) -> list[Any]:
    """
    Parse a user-entered array literal (e.g. ``['a', 'b']`` or ``[1, 2]``) into a
    list of elements, for the whole-array (column-level) array operators.

    Accepts either an actual list/tuple, a bracketed literal string (parsed with
    ``ast.literal_eval``), or a plain scalar (wrapped into a single-element list).
    Falls back to a single-element list when the string is not a valid literal.
    """
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = ast.literal_eval(stripped)
            except (ValueError, SyntaxError):
                parsed = None
            if isinstance(parsed, (list, tuple)):
                return list(parsed)
    return [value]


def keep_null_rows(
    sqla_col: Any,
    negated_cond: Any,
    db_engine_spec: builtins.type[BaseEngineSpec],
) -> Any:
    """
    Make a negated predicate keep the rows where ``sqla_col`` is NULL.

    SQL three-valued logic evaluates ``NULL != 'a'``, ``NULL NOT LIKE 'a%'`` and
    similar negations to NULL, which a WHERE clause treats as false, so a bare
    negated filter would also drop NULL rows although it only names the values to
    exclude. The NULL check is built through the engine spec so engines with their
    own NULL syntax are honored, and it must be given the column the filter names
    (before any string cast applied for pattern matching).

    :param sqla_col: the filtered column expression
    :param negated_cond: the negated predicate built for ``sqla_col``
    :param db_engine_spec: engine spec of the database being queried
    :return: ``sqla_col IS NULL OR negated_cond``
    """
    return or_(
        db_engine_spec.handle_null_filter(sqla_col, utils.FilterOperator.IS_NULL),
        negated_cond,
    )


def coerce_array_values(
    values: list[Any], element_type: Optional[utils.GenericDataType]
) -> list[Any]:
    """
    Coerce array-element ``values`` to the array column's element type so the
    emitted literal matches the column. Array columns map to a SQLAlchemy
    ``String`` type, so values arrive as strings and would otherwise build
    string literals (e.g. ``array('5')``) that fail against a numeric array on
    the server. Numeric elements are cast to numbers and boolean elements to
    booleans; every other element type (string, temporal, enum, unknown) is left
    untouched.

    :param values: element values entered for an array filter
    :param element_type: the array's element :class:`GenericDataType`, or None
    :return: the coerced values
    """
    if element_type == utils.GenericDataType.NUMERIC:
        return [utils.cast_to_num(v) if isinstance(v, str) else v for v in values]
    if element_type == utils.GenericDataType.BOOLEAN:
        return [utils.cast_to_boolean(v) if isinstance(v, str) else v for v in values]
    return values


def is_uuid_native_type(native_type: Optional[str]) -> bool:
    """
    Return True if a native column type represents a UUID.

    Engines such as PostgreSQL and ClickHouse expose native UUID column types
    (e.g. ``UUID``, ``Nullable(UUID)``) that map to ``GenericDataType.STRING``
    yet reject LIKE/ILIKE against the raw column, so these columns need an
    explicit cast to string before pattern matching. SQL Server's equivalent
    native type is ``uniqueidentifier``, which is matched too. The match is
    on whole words so unrelated types that merely contain one of these as a
    substring (e.g. a hypothetical ``uuidish`` type) aren't misclassified.
    """
    return native_type is not None and bool(
        UUID_NATIVE_TYPE_RE.search(native_type.strip())
    )


def needs_string_cast_for_like(
    generic_type: Optional[utils.GenericDataType],
    native_type: Optional[str],
    sqla_type: Any,
) -> bool:
    """
    Return True if a column must be cast to a string before LIKE/ILIKE.

    Non-string columns always need the cast. Native UUID columns (see issue
    #41795), TIME columns and INTERVAL columns report
    ``GenericDataType.STRING`` but are rejected by LIKE/ILIKE without a cast
    on engines such as PostgreSQL (``operator does not exist: time ~~*
    unknown``) and DuckDB. TIME and INTERVAL are recognized by their
    SQLAlchemy type, so an adhoc column that refers to such a dataset column,
    which has no native type here, is caught too.
    """
    return (
        generic_type != utils.GenericDataType.STRING
        or is_uuid_native_type(native_type)
        or isinstance(sqla_type, (sa.types.Time, sa.types.Interval))
    )


def convert_uuids(obj: Any) -> Any:
    """
    Convert UUID objects to str so we can use yaml.safe_dump
    """
    if isinstance(obj, uuid.UUID):
        return str(obj)

    if isinstance(obj, list):
        return [convert_uuids(el) for el in obj]

    if isinstance(obj, dict):
        return {k: convert_uuids(v) for k, v in obj.items()}

    return obj


class UUIDMixin:  # pylint: disable=too-few-public-methods
    # A plain `uuid = sa.Column(...)` class attribute resolves to `Any` (or
    # the raw `Column[Any]` descriptor) under mypy unless the whole class
    # hierarchy happens to be loaded together in the same run -- so a
    # scoped, per-PR mypy check silently lets an unnarrowed `.uuid` read
    # through even though the column is nullable, and only a full-repo
    # sweep catches the mismatch later (see #44789 and its predecessors
    # #44394/#44424/#44648). The `@declared_attr` + explicit `Mapped[...]`
    # return annotation used by `created_by_fk`/`changed_by_fk` above makes
    # the type deterministic regardless of what else mypy is checking.
    @declared_attr
    def uuid(self) -> Mapped[Optional[uuid.UUID]]:  # pylint: disable=arguments-renamed
        return sa.Column(
            UUIDType(binary=True), primary_key=False, unique=True, default=uuid.uuid4
        )

    @validates("uuid")
    def _coerce_uuid(self, key: str, value: Any) -> Any:  # noqa: ARG002
        """Coerce well-formed UUID strings to ``uuid.UUID`` on assignment;
        pass everything else through untouched.

        **Why coerce.** ``UUIDType`` only converts at SQL bind / SQL
        result time. Importers and ad-hoc construction
        (``SqlMetric(uuid="…string…")``) leave the in-memory attribute
        as a ``str`` until the next DB round-trip refreshes it. With
        SQLAlchemy-Continuum versioning attached to a child mapper
        (``TableColumn`` / ``SqlMetric``), the post-INSERT attribute-
        expire behaviour changes enough that the refresh doesn't happen
        before the caller reads the attribute — breaking equality
        assertions like ``test_import_dataset``'s
        ``metric.uuid == uuid.UUID(...)`` because str ≠ UUID. Coercing
        defensively here makes the in-memory attribute always a UUID
        regardless of provenance.

        **Why the non-UUID-string escape hatch.** Tightening this
        validator to raise on non-UUID strings would break a small set
        of existing unit tests that use human-readable placeholder
        strings as fixture uuids (e.g.
        ``test_dashboard_schemas.py``'s ``"dashboard-uuid-7"`` and
        analogous placeholders in importer tests). The fixtures use
        these placeholders for legibility — they're only ever compared
        by string equality, never written to a real database. Letting
        them through unchanged keeps the fixtures working at the cost
        of deferring "real" UUID malformation to the SQL bind layer,
        which raises a clearer "invalid input syntax for type uuid"
        error keyed to the actual column.

        **Tightening path** (if amin M1 is ever revisited): replace
        the ``return value`` in the ``except`` branch with
        ``raise ValueError(f"Invalid UUID: {value!r}")``, then run the
        unit test suite and migrate any remaining placeholder fixtures
        to ``uuid.uuid4()`` (use
        ``rg '''SqlMetric\\(uuid="[^"]*"|"dashboard-uuid|"slice-uuid'''``
        to find them). The full migration touches ~5–10 fixture files
        and is non-breaking outside tests.
        """
        if isinstance(value, str):
            try:
                return uuid.UUID(value)
            except ValueError:
                return value
        return value

    @property
    def short_uuid(self) -> str:
        return str(self.uuid)[:8]


class ChildMultipleResultsFound(MultipleResultsFound):
    """
    An ambiguous lookup raised while importing a *child* object.

    ``ImportExportMixin.import_from_dict`` matches an incoming payload against
    existing rows with a disjunction (unique-constraint match OR uuid match), so
    a single payload entry can match two different DB rows — one by name and one
    by uuid. When that happens for a top-level object it is raised before any
    mutation, and callers may legitimately recover by skipping or returning the
    existing row (see ``superset/commands/importers/v1/examples.py``).

    When it happens for a *child* (``parent is not None``) the parent's fields
    have already been updated and earlier siblings have already been imported,
    so recovering by "returning the existing row" would report success over a
    half-applied import. This subclass lets callers tell the two cases apart and
    abort the transaction for the child case. It intentionally subclasses
    ``MultipleResultsFound`` so existing ``except MultipleResultsFound`` handlers
    keep working.
    """


class ImportExportMixin(UUIDMixin):
    export_parent: Optional[str] = None
    # The name of the attribute
    # with the SQL Alchemy back reference

    export_children: list[str] = []
    # List of (str) names of attributes
    # with the SQL Alchemy forward references

    export_fields: list[str] = []
    # The names of the attributes
    # that are available for import and export

    extra_import_fields: list[str] = []
    # Additional fields that should be imported,
    # even though they were not exported

    __mapper__: Mapper

    @classmethod
    def _unique_constraints(cls) -> list[set[str]]:
        """Get all (single column and multi column) unique constraints"""
        unique = [
            {c.name for c in u.columns}
            for u in cls.__table_args__  # type: ignore
            if isinstance(u, UniqueConstraint)
        ]
        unique.extend({c.name} for c in cls.__table__.columns if c.unique)  # type: ignore
        return unique

    @classmethod
    def parent_foreign_key_mappings(cls) -> dict[str, str]:
        """Get a mapping of foreign name to the local name of foreign keys"""
        parent_rel = cls.__mapper__.relationships.get(cls.export_parent)
        if parent_rel:
            return {
                local.name: remote.name
                for (local, remote) in parent_rel.local_remote_pairs
            }
        return {}

    @classmethod
    def export_schema(
        cls, recursive: bool = True, include_parent_ref: bool = False
    ) -> dict[str, Any]:
        """Export schema as a dictionary"""
        parent_excludes = set()
        if not include_parent_ref:
            parent_ref = cls.__mapper__.relationships.get(cls.export_parent)
            if parent_ref:
                parent_excludes = {column.name for column in parent_ref.local_columns}

        def formatter(column: sa.Column) -> str:
            return (
                f"{str(column.type)} Default ({column.default.arg})"
                if column.default
                else str(column.type)
            )

        schema: dict[str, Any] = {
            column.name: formatter(column)
            for column in cls.__table__.columns  # type: ignore
            if (column.name in cls.export_fields and column.name not in parent_excludes)
        }
        if recursive:
            for column in cls.export_children:
                child_class = cls.__mapper__.relationships[column].argument.class_
                schema[column] = [
                    child_class.export_schema(
                        recursive=recursive, include_parent_ref=include_parent_ref
                    )
                ]
        return schema

    @classmethod
    def _prepare_import_dict(
        cls, dict_rep: dict[Any, Any], parent: Optional[Any] = None
    ) -> dict[Any, Any]:
        """Drop the fields that aren't imported and set the parent's keys, in place"""
        parent_refs = cls.parent_foreign_key_mappings()
        export_fields = (
            set(cls.export_fields)
            | set(cls.extra_import_fields)
            | set(parent_refs.keys())
            | {"uuid"}
        )

        # Remove fields that should not get imported
        for k in list(dict_rep):
            if k not in export_fields and k not in parent_refs:
                del dict_rep[k]

        if not parent:
            if cls.export_parent:
                for prnt in parent_refs.keys():
                    if prnt not in dict_rep:
                        raise RuntimeError(f"{cls.__name__}: Missing field {prnt}")
        else:
            # Set foreign keys to parent obj
            for k, v in parent_refs.items():
                dict_rep[k] = getattr(parent, v)
        return dict_rep

    @classmethod
    def find_existing_from_dict(
        cls,
        dict_rep: dict[Any, Any],
        parent: Optional[Any] = None,
        allow_reparenting: bool = False,
    ) -> Any:
        """The object ``import_from_dict`` updates for ``dict_rep``, or ``None``"""
        dict_rep = cls._prepare_import_dict(dict(dict_rep), parent)
        parent_refs = cls.parent_foreign_key_mappings()
        filters = []  # Using these filters to check if obj already exists

        if not allow_reparenting:
            # Add filter for parent obj
            filters.extend(
                [getattr(cls, k) == dict_rep.get(k) for k in parent_refs.keys()]
            )

        # Add filter for unique constraints
        ucs = [
            and_(
                *[
                    getattr(cls, k) == dict_rep.get(k)
                    for k in cs
                    if dict_rep.get(k) is not None
                ]
            )
            for cs in cls._unique_constraints()
        ]
        filters.append(or_(*ucs))

        # Check if object already exists in DB, break if more than one is found
        try:
            obj_query = db.session.query(cls).filter(and_(*filters))
            return obj_query.one_or_none()
        except MultipleResultsFound as ex:
            # Now that children carry a ``uuid``, this match is a disjunction
            # (name-match OR uuid-match), so a payload child can match one DB row
            # by name and a different one by uuid — e.g. metrics renamed/swapped
            # in the UI, then an older export re-imported with overwrite.
            #
            # That stays a hard error on purpose. Resolving it by preferring the
            # uuid match would rename the uuid-matched row while the name-matched
            # row still holds that name, trading this clear failure for an opaque
            # ``UNIQUE constraint failed: (table_id, <name>)`` at the next flush.
            #
            # The two cases are not equally recoverable, so they are raised as
            # distinct types:
            #
            # * ``parent is None`` (top-level object) — nothing has been mutated
            #   yet, so a caller may legitimately skip or fall back to the
            #   existing row. See the legacy NULL-schema handling in
            #   ``superset/commands/dataset/importers/v1/utils.py`` (including
            #   its ``deleted_at`` rollback) and the ``continue`` in
            #   ``superset/commands/importers/v1/examples.py`` (issue #16051).
            # * ``parent is not None`` (child object) — the parent's scalar
            #   fields were already updated and earlier siblings were already
            #   imported, so there is no "unmodified row" to fall back to.
            #   Raising ``ChildMultipleResultsFound`` lets the dataset importer
            #   fail the import atomically (the command's transaction rolls
            #   back) instead of reporting success over a half-applied state.
            logger.error(
                "Error importing %s \n %s \n %s",
                cls.__name__,
                str(obj_query),
                yaml.safe_dump(dict_rep),
                exc_info=True,
            )
            if parent is not None:
                raise ChildMultipleResultsFound(
                    f"{cls.__name__} matches more than one existing row under "
                    f"its parent {type(parent).__name__}"
                ) from ex
            raise

    @classmethod
    def import_from_dict(  # noqa: C901
        # pylint: disable=too-many-arguments
        cls,
        dict_rep: dict[Any, Any],
        parent: Optional[Any] = None,
        recursive: bool = True,
        sync: Optional[list[str]] = None,
        allow_reparenting: bool = False,
    ) -> Any:
        """Import obj from a dictionary"""
        if sync is None:
            sync = []
        new_children = {c: dict_rep[c] for c in cls.export_children if c in dict_rep}
        cls._prepare_import_dict(dict_rep, parent)
        obj = cls.find_existing_from_dict(dict_rep, parent, allow_reparenting)

        # A child ``uuid`` is globally unique, but the match above is scoped to
        # this ``parent`` (and also matches on name). Importing a config as a
        # clone — e.g. a dataset re-imported under an edited uuid while the
        # original still exists — can leave the incoming child uuid owned by a
        # different row. Writing it, whether on INSERT (new obj) or on an
        # overwrite UPDATE (obj matched by name), would violate the ``uuid``
        # unique constraint at flush. Drop the incoming uuid whenever it belongs
        # to some other row so ``UUIDMixin`` keeps/assigns a distinct one,
        # reverting to the pre-uuid-export behavior for that clone.
        if parent is not None and "uuid" in dict_rep:
            if dict_rep["uuid"] is None:
                # The child import schemas accept ``uuid: null``. On the
                # overwrite UPDATE that would write a literal NULL over an
                # existing child's uuid — silently, since the column is nullable
                # and ``unique`` permits repeated NULLs — leaving a child no
                # folder can reference and no export can round-trip.
                del dict_rep["uuid"]
            else:
                # Known limitation: this lookup goes through the normal session
                # visibility filter, so for child classes that are soft-deletable
                # it cannot see a soft-deleted owner of the incoming uuid. In
                # practice the children that matter here (``TableColumn`` /
                # ``SqlMetric``) are not soft-deletable; the only soft-deletable
                # child registered anywhere is ``SqlaTable`` via ``Database``'s
                # ``export_children = ["tables"]`` (the v0 legacy path), which is
                # reachable only from a hand-crafted v0 file. There a colliding
                # uuid owned by a soft-deleted dataset would be kept and fail on
                # the unique constraint at flush rather than being dropped here.
                #
                # Skip the lookup on the common idempotent re-import, where the
                # name-matched ``obj`` already owns the incoming uuid: the guard
                # would keep it anyway, so the query is pure waste on that path.
                if obj is None or str(obj.uuid) != str(dict_rep["uuid"]):
                    uuid_owner = (
                        db.session.query(cls)
                        .filter(cls.uuid == dict_rep["uuid"])
                        .first()
                    )
                    if uuid_owner is not None and uuid_owner is not obj:
                        del dict_rep["uuid"]

        if not obj:
            is_new_obj = True
            # Create new DB object
            obj = cls(**dict_rep)
            logger.debug("Importing new %s %s", obj.__tablename__, str(obj))
            if cls.export_parent and parent:
                setattr(obj, cls.export_parent, parent)
            db.session.add(obj)
        else:
            is_new_obj = False
            logger.debug("Updating %s %s", obj.__tablename__, str(obj))
            # Update columns
            for k, v in dict_rep.items():
                setattr(obj, k, v)

        # Recursively create children
        if recursive:
            for child in cls.export_children:
                argument = cls.__mapper__.relationships[child].argument
                child_class = (
                    argument.class_ if hasattr(argument, "class_") else argument
                )
                added = []
                for c_obj in new_children.get(child, []):
                    added.append(
                        child_class.import_from_dict(
                            dict_rep=c_obj, parent=obj, sync=sync
                        )
                    )
                # If children should get synced, delete the ones that did not
                # get updated.
                if child in sync and not is_new_obj:
                    back_refs = child_class.parent_foreign_key_mappings()
                    delete_filters = [
                        getattr(child_class, k) == getattr(obj, back_refs.get(k))
                        for k in back_refs.keys()
                    ]
                    to_delete = set(
                        db.session.query(child_class).filter(and_(*delete_filters))
                    ).difference(set(added))
                    for o in to_delete:
                        logger.debug("Deleting %s %s", child, str(obj))
                        db.session.delete(o)

        return obj

    def export_to_dict(
        self,
        recursive: bool = True,
        include_parent_ref: bool = False,
        include_defaults: bool = False,
        export_uuids: bool = False,
    ) -> dict[Any, Any]:
        """Export obj to dictionary"""
        export_fields = set(self.export_fields)
        if export_uuids:
            export_fields.add("uuid")
            if "id" in export_fields:
                export_fields.remove("id")

        cls = self.__class__
        parent_excludes = set()
        if recursive and not include_parent_ref:
            parent_ref = cls.__mapper__.relationships.get(cls.export_parent)
            if parent_ref:
                parent_excludes = {c.name for c in parent_ref.local_columns}
        dict_rep = {
            # Convert c.name to str to handle SQLAlchemy's quoted_name type
            # which is not YAML-serializable
            str(c.name): getattr(self, c.name)
            for c in cls.__table__.columns  # type: ignore
            if (
                c.name in export_fields
                and c.name not in parent_excludes
                and (
                    include_defaults
                    or (
                        getattr(self, c.name) is not None
                        and (not c.default or getattr(self, c.name) != c.default.arg)
                    )
                )
            )
        }

        # sort according to export_fields using DSU (decorate, sort, undecorate)
        order = {field: i for i, field in enumerate(self.export_fields)}
        decorated_keys = [(order.get(k, len(order)), k) for k in dict_rep]
        decorated_keys.sort()
        dict_rep = {k: dict_rep[k] for _, k in decorated_keys}

        if recursive:
            for cld in self.export_children:
                # sorting to make lists of children stable
                dict_rep[cld] = sorted(
                    [
                        child.export_to_dict(
                            recursive=recursive,
                            include_parent_ref=include_parent_ref,
                            include_defaults=include_defaults,
                            export_uuids=export_uuids,
                        )
                        for child in getattr(self, cld)
                    ],
                    key=lambda k: sorted(str(k.items())),
                )

        return convert_uuids(dict_rep)

    def override(self, obj: Any) -> None:
        """Overrides the plain fields of the dashboard."""
        for field in obj.__class__.export_fields:
            setattr(self, field, getattr(obj, field))

    def copy(self) -> Any:
        """Creates a copy of the dashboard without relationships."""
        new_obj = self.__class__()
        new_obj.override(self)
        return new_obj

    def alter_params(self, **kwargs: Any) -> None:
        params = self.params_dict
        params.update(kwargs)
        self.params = json.dumps(params)

    def remove_params(self, param_to_remove: str) -> None:
        params = self.params_dict
        params.pop(param_to_remove, None)
        self.params = json.dumps(params)

    def reset_ownership(self) -> None:
        """object will belong to the current user"""
        from superset.subjects.utils import (
            get_default_viewers_for_new_asset,
            get_user_subject,
        )

        # Reset the audit pointers. When a Flask request context is
        # available we explicitly stamp the current user, otherwise we
        # leave the attributes unset so Flask-AppBuilder's column
        # defaults fill them in on save. An explicit assignment is
        # required because once the ``created_by`` / ``changed_by``
        # relationships are configured (which happens eagerly on models
        # registered with SQLAlchemy-Continuum), setting them to
        # ``None`` propagates to the FK column and suppresses the
        # ``default=`` callable.
        self.editors = []
        if g and hasattr(g, "user") and g.user:
            self.created_by = g.user
            self.changed_by = g.user
            user_subject = get_user_subject(g.user.id)
            if user_subject:
                self.editors = [user_subject]
            # Only dashboards and charts have ``viewers``; this mixin also
            # serves datasets, which have editors only. Defaults never replace
            # viewers already present on the instance, matching the create
            # commands' "explicit viewers win" rule.
            if hasattr(self, "viewers") and not self.viewers:  # type: ignore[has-type]
                self.viewers = get_default_viewers_for_new_asset(g.user.id)
        else:
            self.created_by = None
            self.changed_by = None

    @property
    def params_dict(self) -> dict[Any, Any]:
        return json_to_dict(self.params)

    @property
    def template_params_dict(self) -> dict[Any, Any]:
        return json_to_dict(self.template_params)  # type: ignore


def _user(user: User) -> str:
    if not user:
        return ""
    return escape(user)


def format_time_humanized(timestamp: datetime) -> str:
    """Humanize *timestamp* against the server's naive-local clock.

    Module-level rather than a mixin method so values projected outside an
    entity (the archive list reads ``deleted_at`` in a bare column query) can
    be humanized identically. The subtraction uses ``datetime.now()`` because
    the audit columns and ``deleted_at`` are stamped with it; humanizing here,
    on the clock that did the stamping, is what spares every client from
    guessing the server's timezone.
    """
    locale = str(get_locale())
    time_diff = datetime.now() - timestamp
    # Skip activation for 'en' locale as it's humanize's default locale
    if locale == "en":
        return humanize.naturaltime(time_diff)
    try:
        humanize.i18n.activate(locale)
        try:
            return humanize.naturaltime(time_diff)
        finally:
            # humanize's activation is thread-local, so there is no
            # cross-request contamination between workers -- but without the
            # finally, a naturaltime failure would leave the locale active
            # for whatever request this thread serves next.
            humanize.i18n.deactivate()
    except Exception as e:
        logger.warning("Locale '%s' is not supported in humanize: %s", locale, e)
        return humanize.naturaltime(time_diff)


class AuditMixinNullable(AuditMixin):
    """Altering the AuditMixin to use nullable fields

    Allows creating objects programmatically outside of CRUD
    """

    created_on = sa.Column(sa.DateTime, default=datetime.now, nullable=True)
    changed_on = sa.Column(
        sa.DateTime, default=datetime.now, onupdate=datetime.now, nullable=True
    )

    @declared_attr
    def created_by_fk(self) -> Mapped[Optional[int]]:  # pylint: disable=arguments-renamed
        return sa.Column(
            sa.Integer,
            sa.ForeignKey("ab_user.id"),
            default=get_user_id,
            nullable=True,
        )

    @declared_attr
    def changed_by_fk(self) -> Mapped[Optional[int]]:  # pylint: disable=arguments-renamed
        return sa.Column(
            sa.Integer,
            sa.ForeignKey("ab_user.id"),
            default=get_user_id,
            onupdate=get_user_id,
            nullable=True,
        )

    @property
    def created_by_name(self) -> str:
        if self.created_by:
            return escape(f"{self.created_by}")
        return ""

    @property
    def changed_by_name(self) -> str:
        if self.changed_by:
            return escape(f"{self.changed_by}")
        return ""

    @renders("created_by")
    def creator(self) -> Union[Markup, str]:
        return _user(self.created_by)

    @property
    def changed_by_(self) -> Union[Markup, str]:
        return _user(self.changed_by)

    @renders("changed_on")
    def changed_on_(self) -> Markup:
        return Markup(f'<span class="no-wrap">{self.changed_on}</span>')  # noqa: S704

    @renders("changed_on")
    def changed_on_delta_humanized(self) -> str:
        return self.changed_on_humanized

    @renders("changed_on")
    def changed_on_dttm(self) -> float:
        return datetime_to_epoch(self.changed_on)

    @renders("created_on")
    def created_on_delta_humanized(self) -> str:
        return self.created_on_humanized

    @renders("changed_on")
    def changed_on_utc(self) -> str:
        # Convert naive datetime to UTC
        return self.changed_on.astimezone(pytz.utc).strftime("%Y-%m-%dT%H:%M:%S.%f%z")

    def _format_time_humanized(self, timestamp: datetime) -> str:
        return format_time_humanized(timestamp)

    @property
    def changed_on_humanized(self) -> str:
        return self._format_time_humanized(self.changed_on)

    @property
    def created_on_humanized(self) -> str:
        return self._format_time_humanized(self.created_on)

    @renders("changed_on")
    def modified(self) -> Markup:
        return Markup(f'<span class="no-wrap">{self.changed_on_humanized}</span>')  # noqa: S704


# Shared sentinel for "no bypass requested" — returned by
# ``_collect_bypass_classes`` on the common path so every primary SELECT
# does not allocate a fresh empty set. ``frozenset`` so accidental
# mutation by a caller is a TypeError, not silent corruption.
_NO_BYPASS: frozenset[type] = frozenset()


@dataclasses.dataclass(frozen=True)
class SqlExpressionContext:
    """Database context required to validate and render a SQL expression."""

    engine: str
    schema: str
    template_processor: BaseTemplateProcessor | None


class SoftDeleteMixin:
    """Mixin that adds soft-delete support to a SQLAlchemy model.

    Adds a nullable ``deleted_at`` column. When set, the row is treated as
    deleted and excluded from standard ORM queries via a global
    ``do_orm_execute`` listener registered at app init.

    Delete commands route through ``BaseDAO.delete()``, which detects
    the mixin and calls ``soft_delete()`` to mark the row as deleted
    (without removing it). ``BaseDAO.hard_delete()`` is the permanent
    hard-deletion path; it bypasses the mixin and calls
    ``session.delete()`` directly.

    The listener can be bypassed per-entity, either for one statement (via
    ``execution_options``) or for a session-scoped block (via
    ``session.info`` / the ``skip_visibility_filter`` context manager).
    See ``_add_soft_delete_filter`` for the precise semantics.

    Subclass registry: every concrete subclass registers itself in
    ``_registered_subclasses`` via ``__init_subclass__``. The listener
    iterates this cached list rather than walking ``__subclasses__()``
    on every primary SELECT — important because the listener fires on
    every ORM query in the app, and the walk grows with each adopted
    entity.
    """

    _registered_subclasses: ClassVar[list[type[SoftDeleteMixin]]] = []

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # Cache the subclass once, sorted by qualname so the listener's
        # ``with_loader_criteria`` options attach in a deterministic
        # order across processes (stable compiled-statement cache key).
        if cls in SoftDeleteMixin._registered_subclasses:
            return
        SoftDeleteMixin._registered_subclasses.append(cls)
        SoftDeleteMixin._registered_subclasses.sort(key=lambda c: c.__qualname__)

    deleted_at = sa.Column(sa.DateTime, nullable=True, index=True)

    @hybrid_property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @is_deleted.expression  # type: ignore
    def is_deleted(cls) -> ColumnElement:  # noqa: N805
        return cls.deleted_at.is_not(None)

    @classmethod
    def where_not_deleted(cls) -> ColumnElement:
        """Return a SQL WHERE clause that excludes soft-deleted rows.

        Returns a ``ColumnElement`` (a SQL expression), not a Python bool —
        use this in a query's ``.filter(...)`` call. The name reflects the
        intent ("WHERE NOT deleted") rather than reading like a predicate.
        """
        return cls.deleted_at.is_(None)

    def soft_delete(self) -> None:
        """Mark this object as soft-deleted."""
        # Naive datetime, mirroring AuditMixinNullable.changed_on. PR #33693
        # reverted a UTC migration on the audit columns; if/when those move
        # to UTC-aware, this assignment should follow.
        self.deleted_at = datetime.now()

    def restore(self) -> None:
        """Clear the soft-delete marker, making this object active again."""
        self.deleted_at = None


def _collect_bypass_classes(execute_state: ORMExecuteState) -> frozenset[type]:
    """Union of bypass class sets from per-query and per-session sources.

    Per-query: ``execution_options[SKIP_VISIBILITY_FILTER_CLASSES]`` — set
    by ``BaseDAO.find_by_id(skip_visibility_filter=True)``,
    ``find_existing_for_import``, ``raise_for_editorship``, etc., for
    narrow one-statement bypass.

    Per-session: ``session.info[SKIP_VISIBILITY_FILTER_CLASSES]`` — set by
    ``BaseDeletedStateFilter.apply`` and the ``skip_visibility_filter``
    context manager, for request-scoped bypass across multiple queries
    issued on the same session (e.g., FAB list endpoints that build a
    count query plus an inner+outer pair, where per-query options are
    stripped between count and outer fetch).

    Returns the shared empty ``_NO_BYPASS`` sentinel when neither source
    has a bypass set — the common case for every ORM SELECT in the app —
    so the listener's hot path does not allocate per-call empty sets.
    """
    per_query = execute_state.execution_options.get(SKIP_VISIBILITY_FILTER_CLASSES)
    per_session = execute_state.session.info.get(SKIP_VISIBILITY_FILTER_CLASSES)
    if not per_query and not per_session:
        return _NO_BYPASS
    return frozenset(per_query or ()) | frozenset(per_session or ())


def _should_attach_soft_delete_criteria(execute_state: ORMExecuteState) -> bool:
    """The event classes where the listener attaches loader criteria.

    Column loads are excluded: they re-execute against already-loaded
    parents to refresh specific attribute values; the soft-delete
    criteria isn't meaningful at that level and would add noise.

    Relationship loads ARE included. The Bayer canonical pattern
    excludes them on the assumption that
    ``with_loader_criteria(..., propagate_to_loaders=True)`` carries
    the criteria from the parent statement to its relationship loads
    automatically. In practice this propagation isn't reliable when
    the criteria targets a class that doesn't appear in the parent
    statement (e.g., loading a ``Dashboard`` whose listener-attached
    criteria targets ``Slice`` — Slice never appears in the parent
    query, and the criteria doesn't always reach the
    ``dashboard.slices`` lazy load). Re-attaching on the
    relationship-load event closes that gap. The resulting WHERE
    clause may have ``deleted_at IS NULL`` twice when propagation
    DOES work — harmless redundancy, idempotent SQL.

    Gated by the temporary ``SOFT_DELETE`` rollout flag: while it is
    off, no criteria are attached, so soft-deleted rows (which the delete path
    does not create while the flag is off) are not filtered. The flag and this
    gate are removed once soft delete is stable.
    """
    return (
        execute_state.is_select
        and not execute_state.is_column_load
        and is_feature_enabled("SOFT_DELETE")
    )


def _all_soft_delete_subclasses() -> list[type[SoftDeleteMixin]]:
    """The cached subclass registry maintained by
    ``SoftDeleteMixin.__init_subclass__``. Returned in a stable
    qualname-sorted order so SQLAlchemy's compiled-statement cache key
    is deterministic across processes.

    Assumes all soft-deletable models have been imported by the time
    the listener fires. Superset imports models eagerly at app init via
    ``superset.models``; if that ever changes to lazy import, the
    listener would silently stop filtering un-imported classes — but
    since registration happens at class-definition time, the cache is
    automatically updated as new subclasses are introduced (including
    test-defined synthetic subclasses).
    """
    return SoftDeleteMixin._registered_subclasses


def _add_soft_delete_filter(execute_state: ORMExecuteState) -> None:
    """Global ``do_orm_execute`` listener that automatically excludes
    soft-deleted rows from every ORM SELECT.

    Uses SQLAlchemy's recommended soft-delete pattern
    (``do_orm_execute`` + ``with_loader_criteria`` — see
    https://github.com/sqlalchemy/sqlalchemy/issues/7973#issuecomment-1112561295).

    Which statements get the criteria is decided by
    ``_should_attach_soft_delete_criteria`` -- and note that relationship
    loads are deliberately INCLUDED (only column loads are skipped).
    ``propagate_to_loaders`` alone does not reliably cover lazy loads and
    can leak soft-deleted rows through them; that predicate's own docstring
    explains why at length. Defer to it.

    Per-class scoping: the listener iterates concrete ``SoftDeleteMixin``
    subclasses and attaches a ``with_loader_criteria`` only for those
    NOT in the request's bypass set. A bypass for ``Dashboard`` therefore
    does not unhide soft-deleted ``Slice`` or ``SqlaTable`` rows in the
    same statement. Each criteria is a concrete SQL expression rather
    than a callable, so SQLAlchemy compiles it normally (passing a
    callable triggers ``DeferredLambdaElement`` parsing, which does not
    support Python control flow like ``if cls in bypass``).

    Opt-out:

    * **One statement**: attach
      ``execution_options(_skip_visibility_filter_classes={Model})`` to a
      Query, or pass ``skip_visibility_filter=True`` to ``BaseDAO``
      methods (which translate the boolean into a one-class set
      internally).
    * **Session-scoped**: set
      ``session.info[SKIP_VISIBILITY_FILTER_CLASSES] = {Model, ...}`` or
      use the ``skip_visibility_filter`` context manager. Survives FAB's
      inner/outer query reconstruction (and any future framework that
      strips per-query options).

    Performance: the listener attaches one ``with_loader_criteria``
    option per non-bypassed ``SoftDeleteMixin`` subclass to every
    primary SELECT, including queries that don't reference any
    soft-deletable entity. SQLAlchemy no-ops the criteria when the
    targeted class isn't in the statement, so the cost is small per
    query, but linear in the number of soft-delete classes. At ~10
    entities this is still negligible on typical endpoints; profile
    before adding many more.
    """
    if not _should_attach_soft_delete_criteria(execute_state):
        return

    bypass_classes = _collect_bypass_classes(execute_state)

    for cls in _all_soft_delete_subclasses():
        if cls in bypass_classes:
            continue
        # Pass the criteria as a lambda — SQLAlchemy adapts the column
        # reference to whatever alias the class wears at each occurrence
        # in the statement (critical for FAB's outer/inner reconstruction
        # and any other code that aliases the same model under different
        # names). A concrete SQL expression — ``cls.where_not_deleted()``
        # — would render as the raw ``slices.deleted_at`` even when the
        # statement actually aliases ``slices AS chart``, producing
        # ``Unknown column 'slices.deleted_at' in 'on clause'``. The
        # lambda's body is trivial so the ``DeferredLambdaElement``
        # parser handles it without issue; complex control flow inside
        # the lambda is what trips the parser, not simple attribute
        # access.
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(
                cls,
                lambda c: c.deleted_at.is_(None),
                include_aliases=True,
            )
        )


@contextmanager
def skip_visibility_filter(session: Session, *classes: type) -> Iterator[None]:
    """Bypass the soft-delete listener for the given classes within this
    session for the duration of the ``with`` block.

    Adds ``classes`` to ``session.info[SKIP_VISIBILITY_FILTER_CLASSES]``
    on entry and removes them on exit, restoring the prior state. Nesting
    is safe: an inner block only removes the classes *it* added, so the
    outer block's bypass remains in effect.

    Usage::

        with skip_visibility_filter(session, Dashboard):
            return session.query(Dashboard).filter_by(uuid=u).first()

    Prefer this over manually setting ``session.info`` so the cleanup is
    guaranteed even on exceptions. Calling with no classes is a no-op
    (the block runs with no bypass added).
    """
    bypass = session.info.setdefault(SKIP_VISIBILITY_FILTER_CLASSES, set())
    added = set(classes) - bypass
    bypass.update(added)
    try:
        yield
    finally:
        bypass -= added


class QueryResult:  # pylint: disable=too-few-public-methods
    """Object returned by the query interface"""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        df: pd.DataFrame,
        query: str,
        duration: timedelta,
        applied_template_filters: Optional[list[str]] = None,
        applied_filter_columns: Optional[list[ColumnTyping]] = None,
        rejected_filter_columns: Optional[list[ColumnTyping]] = None,
        status: str = QueryStatus.SUCCESS,
        error_message: Optional[str] = None,
        errors: Optional[list[dict[str, Any]]] = None,
        from_dttm: Optional[datetime] = None,
        to_dttm: Optional[datetime] = None,
        sql_shifted_temporal_labels: set[str] | None = None,
        semantic_cache_status: Optional[str] = None,
    ) -> None:
        self.df = df
        self.query = query
        self.duration = duration
        self.applied_template_filters = applied_template_filters or []
        self.applied_filter_columns = applied_filter_columns or []
        self.rejected_filter_columns = rejected_filter_columns or []
        self.status = status
        self.error_message = error_message
        self.errors = errors or []
        self.from_dttm = from_dttm
        self.to_dttm = to_dttm
        self.sql_shifted_temporal_labels = (
            set()
            if sql_shifted_temporal_labels is None
            else sql_shifted_temporal_labels
        )
        # A ``SemanticCacheStatus`` value, or None for non-semantic sources.
        self.semantic_cache_status: Optional[str] = semantic_cache_status
        self.sql_rowcount = len(self.df.index) if not self.df.empty else 0


class ExtraJSONMixin:
    """Mixin to add an `extra` column (JSON) and utility methods"""

    extra_json = sa.Column(MediumText(), default="{}")

    @property
    def extra(self) -> dict[str, Any]:
        try:
            return json.loads(self.extra_json or "{}") or {}
        except (TypeError, json.JSONDecodeError) as exc:
            logger.error(
                "Unable to load an extra json: %r. Leaving empty.", exc, exc_info=True
            )
            return {}

    @extra.setter
    def extra(self, extras: dict[str, Any]) -> None:
        self.extra_json = json.dumps(extras)

    def set_extra_json_key(self, key: str, value: Any) -> None:
        extra = self.extra
        extra[key] = value
        self.extra_json = json.dumps(extra)

    @validates("extra_json")
    def ensure_extra_json_is_not_none(
        self,
        _: str,
        value: Optional[dict[str, Any]],
        **kwargs: Any,
    ) -> Any:
        if value is None:
            return "{}"
        return value


_EXTRA_DICT_CACHE_UNSET = object()


class CertificationMixin:
    """Mixin to add extra certification fields"""

    extra = sa.Column(sa.Text, default="{}")

    def get_extra_dict(self) -> dict[str, Any]:
        # Cache the parsed ``extra`` payload on the instance, keyed by the raw
        # string it was parsed from, so callers reading multiple
        # certification/warning properties off the same object don't each
        # trigger their own ``json.loads``. The cache is transient (not a
        # mapped column) and self-invalidates whenever ``extra`` changes.
        cache_raw = getattr(self, "_extra_dict_cache_raw", _EXTRA_DICT_CACHE_UNSET)
        if cache_raw is _EXTRA_DICT_CACHE_UNSET or cache_raw != self.extra:
            try:
                self._extra_dict_cache = json.loads(self.extra)
            except (TypeError, json.JSONDecodeError):
                self._extra_dict_cache = {}
            self._extra_dict_cache_raw = self.extra
        return self._extra_dict_cache

    @property
    def is_certified(self) -> bool:
        return bool(self.get_extra_dict().get("certification"))

    @is_certified.setter
    def is_certified(self, value: Optional[bool]) -> None:
        if value is False:
            self._update_extra(lambda extra: extra.pop("certification", None))

    @property
    def certified_by(self) -> Optional[str]:
        return self.get_extra_dict().get("certification", {}).get("certified_by")

    @certified_by.setter
    def certified_by(self, value: Optional[str]) -> None:
        self._update_certification("certified_by", value)

    @property
    def certification_details(self) -> Optional[str]:
        return self.get_extra_dict().get("certification", {}).get("details")

    @certification_details.setter
    def certification_details(self, value: Optional[str]) -> None:
        self._update_certification("details", value)

    @property
    def warning_markdown(self) -> Optional[str]:
        return self.get_extra_dict().get("warning_markdown")

    @warning_markdown.setter
    def warning_markdown(self, value: Optional[str]) -> None:
        def update(extra: dict[str, Any]) -> None:
            if value:
                extra["warning_markdown"] = value
            else:
                extra.pop("warning_markdown", None)

        self._update_extra(update)

    def _update_extra(self, update: Callable[[dict[str, Any]], None]) -> None:
        extra = dict(self.get_extra_dict())
        update(extra)
        self.extra = json.dumps(extra)

    def _update_certification(self, key: str, value: Optional[str]) -> None:
        def update(extra: dict[str, Any]) -> None:
            certification = dict(extra.get("certification") or {})
            if value:
                certification[key] = value
            else:
                certification.pop(key, None)
            if certification:
                extra["certification"] = certification
            else:
                extra.pop("certification", None)

        self._update_extra(update)


def clone_model(
    target: Model,
    ignore: Optional[list[str]] = None,
    keep_relations: Optional[list[str]] = None,
    **kwargs: Any,
) -> Model:
    """
    Clone a SQLAlchemy model. By default will only clone naive column attributes.
    To include relationship attributes, use `keep_relations`.
    """
    ignore = ignore or []

    table = target.__table__
    primary_keys = table.primary_key.columns.keys()
    data = {
        attr: getattr(target, attr)
        for attr in list(table.columns.keys()) + (keep_relations or [])
        if attr not in primary_keys and attr not in ignore
    }
    data.update(kwargs)

    return target.__class__(**data)


# todo(hugh): centralize where this code lives
class QueryStringExtended(NamedTuple):
    applied_template_filters: Optional[list[str]]
    applied_filter_columns: list[ColumnTyping]
    rejected_filter_columns: list[ColumnTyping]
    labels_expected: list[str]
    prequeries: list[str]
    sql: str
    sql_shifted_temporal_labels: set[str]

    @property
    def full_sql(self) -> str:
        """The prequeries and the main query as one displayable statement."""
        return ";\n\n".join([*self.prequeries, self.sql]) + ";"


class SqlaQuery(NamedTuple):
    applied_template_filters: list[str]
    applied_filter_columns: list[ColumnTyping]
    rejected_filter_columns: list[ColumnTyping]
    cte: Optional[str]
    extra_cache_keys: list[Any]
    labels_expected: list[str]
    prequeries: list[str]
    sqla_query: Select
    sql_shifted_temporal_labels: set[str]


#: Key in ``extras`` that builds buckets of an hour or less as instants. Internal.
_INSTANT_BUCKETS_KEY = "_instant_buckets"

WEEK_GRAINS = (
    TimeGrain.WEEK_STARTING_SUNDAY,
    TimeGrain.WEEK_ENDING_SATURDAY,
    TimeGrain.WEEK,
    TimeGrain.WEEK_STARTING_MONDAY,
    TimeGrain.WEEK_ENDING_SUNDAY,
)


def _epoch_value(dttm: datetime, units_per_second: int) -> int:
    """
    ``dttm`` as an integer epoch count at ``units_per_second`` resolution.

    Computed from the timedelta components rather than
    ``int(dttm.timestamp()) * units_per_second``: truncating to whole
    seconds first threw away the sub-second part of every epoch_ms /
    epoch_us bound, so a millisecond bound was always second-aligned.
    The result rounds up (ceils) at the column's resolution: this
    value is only ever a filter bound, compared as ``col >= bound``
    and ``col < bound``, and the ceiling is the integer that keeps
    both comparisons exact when the bound falls between two column
    values -- flooring would let ``col >= bound`` admit the value
    just below the bound and ``col < bound`` drop it. Bounds that
    land exactly on the column's resolution are unchanged, so
    1969-12-31 23:59:59.5 is still -500 epoch_ms (and 0 epoch_s, as
    the old truncating conversion gave). A naive ``dttm`` is read as
    UTC, matching how Superset treats timezone-naive datetimes
    internally; ``timestamp()`` would apply the local timezone instead.
    """
    if dttm.tzinfo is None:
        dttm = dttm.replace(tzinfo=timezone.utc)
    delta = dttm - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * units_per_second - (
        -delta.microseconds * units_per_second // 1_000_000
    )


class ExploreMixin:  # pylint: disable=too-many-public-methods
    """
    Allows any flask_appbuilder.Model (Query, Table, etc.)
    to be used to power a chart inside /explore
    """

    sqla_aggregations = {
        "COUNT_DISTINCT": lambda column_name: sa.func.COUNT(sa.distinct(column_name)),
        "COUNT": sa.func.COUNT,
        "SUM": sa.func.SUM,
        "AVG": sa.func.AVG,
        "MIN": sa.func.MIN,
        "MAX": sa.func.MAX,
    }
    fetch_values_predicate = None

    normalize_columns = False

    @property
    def type(self) -> str:
        raise NotImplementedError()

    @property
    def db_extra(self) -> Optional[dict[str, Any]]:
        raise NotImplementedError()

    @property
    def database_id(self) -> int:
        raise NotImplementedError()

    @property
    def metrics(self) -> list[Any]:
        return []

    @property
    def uid(self) -> str:
        raise NotImplementedError()

    @property
    def is_rls_supported(self) -> bool:
        raise NotImplementedError()

    @property
    def cache_timeout(self) -> int | None:
        raise NotImplementedError()

    @property
    def column_names(self) -> list[str]:
        raise NotImplementedError()

    @property
    def offset(self) -> float:
        raise NotImplementedError()

    @property
    def main_dttm_col(self) -> Optional[str]:
        raise NotImplementedError()

    @property
    def always_filter_main_dttm(self) -> Optional[bool]:
        return False

    @property
    def dttm_cols(self) -> list[str]:
        raise NotImplementedError()

    @property
    def db_engine_spec(self) -> builtins.type["BaseEngineSpec"]:
        raise NotImplementedError()

    @property
    def database(self) -> Database:
        raise NotImplementedError()

    @property
    def catalog(self) -> str:
        raise NotImplementedError()

    @property
    def schema(self) -> str:
        raise NotImplementedError()

    @property
    def sql(self) -> str:
        raise NotImplementedError()

    @property
    def columns(self) -> list[Any]:
        raise NotImplementedError()

    def get_extra_cache_keys(self, query_obj: QueryObjectDict) -> list[Hashable]:
        raise NotImplementedError()

    def get_template_processor(self, /, **kwargs: Any) -> BaseTemplateProcessor:
        raise NotImplementedError()

    def get_dataset_timezone(self) -> str | None:
        """
        The IANA zone configured on this dataset, or ``None``.

        The ``timezone`` column wins. ``extra["timezone"]`` is the older way to
        set a zone and applies while the column is ``NULL``. An empty string is a
        dataset that has opted out of a zone, also of the deployment default.
        ``extra`` is arbitrary user-supplied JSON. Anything but a string or ``null``
        there is an unusable name, so it is read as no zone too.
        """
        column_value = getattr(self, "timezone", None)
        if isinstance(column_value, str):
            return column_value.strip()

        extra = getattr(self, "extra_dict", None)
        if not isinstance(extra, dict):
            return None
        extra_value = extra.get("timezone")
        return (
            extra_value if extra_value is None or isinstance(extra_value, str) else ""
        )

    def _has_valid_dataset_timezone(self) -> bool:
        """
        Whether the dataset timezone resolves. ``normalize_dttm_col`` applies the
        Hours offset instead when it does not, so filters must invert it too.
        """
        return parse_dataset_zone(self.get_dataset_timezone()) is not None

    def _zone_name_replaces_sql_offset(self) -> bool:
        """
        Whether the stored zone name keeps the Hours offset out of time buckets in SQL.

        With the feature flag off any name does, usable or not. ``normalize_dttm_col``
        then adds the offset to the labels when the name does not resolve.
        """
        if feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
            return self._has_valid_dataset_timezone()
        return bool(self.get_dataset_timezone())

    @property
    def temporal_semantics(self) -> "TemporalSemantics":
        """
        The resolved answer to "how is this dataset bucketed?".

        Every consumer must read this rather than the zone, the deployment default,
        the feature flag or the Hours offset, so that surfaces cannot disagree. It
        is resolved per call because the flag and the default live in config.

        With the feature flag off it reports no zone, which does not mean that none
        applies: ``get_dataset_timezone`` still converts labels and filter bounds in
        pandas, and then replaces the Hours offset.
        """
        enabled = feature_flag_manager.is_feature_enabled(FEATURE_FLAG)
        engine_supports = False
        if enabled:
            try:
                engine_supports = bool(
                    self.database.db_engine_spec.supports_timezone_bucketing
                )
            except (AttributeError, NotImplementedError, SupersetException):
                # A datasource without a usable database must still render; it
                # has no SQL-side bucketing.
                logger.debug("No engine for %s time buckets", type(self).__name__)

        return resolve_temporal_semantics(
            dataset_zone_name=self.get_dataset_timezone() if enabled else None,
            deployment_default=app.config.get(CONFIG_DEFAULT_KEY),
            offset_hours=getattr(self, "offset", 0) or 0,
            engine_supports_bucketing=engine_supports,
            feature_enabled=enabled,
        )

    def _effective_timezone_name(self) -> Optional[str]:
        """
        The zone used for time range bounds and labels, or ``None``.

        Falls back to the dataset's own zone when none resolves. With the feature
        flag off that zone still applies to bounds and labels, as it did before SQL
        bucketing existed.
        """
        semantics = self.temporal_semantics
        if semantics.zone is not None:
            return semantics.zone_name
        return self.get_dataset_timezone()

    def _displayed_bucket_inversion(
        self,
        *,
        shifted: bool,
        engine_shifts_in_sql: bool,
        date_column: bool,
    ) -> tuple[float, Optional[str]]:
        """
        ``(hours, zone)`` that turn a displayed bucket label back into the value
        the grouped expression holds.

        With a resolved zone only the zone has to be undone. Otherwise engines
        without SQL shifts add the Hours offset in pandas, and a valid dataset zone
        replaces that offset.
        """
        if shifted is False:
            return 0, None
        semantics = self.temporal_semantics
        if semantics.zone is not None:
            # A DATE column has no time of day for a zone to move.
            return 0, None if date_column else semantics.zone_name
        if self._has_valid_dataset_timezone():
            return 0, None if date_column else self.get_dataset_timezone()
        if engine_shifts_in_sql and not self._zone_name_replaces_sql_offset():
            return 0, None
        return self.offset or 0, None

    def _grain_bucket_range_clause(  # noqa: C901  # pylint: disable=too-many-arguments
        self,
        *,
        time_col: "TableColumn",
        op: utils.FilterOperator,
        val: Any,
        width: relativedelta,
        template_processor: Optional[BaseTemplateProcessor] = None,
    ) -> Optional[ColumnElement]:
        """
        A filter on displayed bucket labels, as ranges on the bare column.

        Comparing the bucketed expression to one instant would wrap the column and
        miss rows on 23 and 25 hour days. Returns ``None`` when a label cannot be
        read, so the caller keeps the comparison it had.
        """
        zone = self.temporal_semantics.zone
        if zone is None:
            return None
        multi = op in {utils.FilterOperator.IN, utils.FilterOperator.NOT_IN}
        if multi is not isinstance(val, (list, tuple)):
            return None
        values = list(val) if multi else [val]
        with_null = multi and any(v is None or v == NULL_STRING for v in values)
        if with_null:
            values = [v for v in values if v is not None and v != NULL_STRING]
        labels = [bucket_label_wall_time(value, zone) for value in values]
        ordered = op in {
            utils.FilterOperator.GREATER_THAN_OR_EQUALS,
            utils.FilterOperator.GREATER_THAN,
            utils.FilterOperator.LESS_THAN,
            utils.FilterOperator.LESS_THAN_OR_EQUALS,
        }
        spans: list[Sequence[UtcRange]]
        try:
            if ordered and labels[0]:
                # Buckets are ordered by their label, which is where they start.
                edge = _bucket_start(labels[0], width)
                if op in {
                    utils.FilterOperator.GREATER_THAN,
                    utils.FilterOperator.LESS_THAN_OR_EQUALS,
                }:
                    edge += width
                earlier, later = utc_ranges_on_either_side(edge, zone)
                spans = [
                    earlier
                    if op
                    in {
                        utils.FilterOperator.LESS_THAN,
                        utils.FilterOperator.LESS_THAN_OR_EQUALS,
                    }
                    else later
                ]
            else:
                spans = [
                    grain_bucket_utc_ranges(label, width, zone) if label else []
                    for label in labels
                ]
        except (OverflowError, ValueError):
            # A date at the edge of the calendar, such as 9999-12-31.
            return None
        if not spans or not all(spans):
            return None
        col, literal = self._time_filter_operand(
            time_col,
            self.convert_tbl_column_to_sqla_col(
                time_col, template_processor=template_processor
            ),
        )
        between = partial(self._utc_range_clause, col, time_col, literal)

        clauses = [
            clause
            for label_spans in spans
            for start, end in label_spans
            if (clause := between(start, end)) is not None
        ]
        selected = clauses[0] if len(clauses) == 1 else or_(*clauses)
        if with_null:
            is_null = col.is_(None)
            if op == utils.FilterOperator.NOT_IN:
                return and_(~is_null, ~selected)
            return or_(is_null, selected)
        if op in {utils.FilterOperator.NOT_EQUALS, utils.FilterOperator.NOT_IN}:
            # Only the listed buckets are excluded; NULL rows stay.
            return keep_null_rows(col, ~selected, self.db_engine_spec)
        return selected

    def _utc_range_clause(
        self,
        col: ColumnElement,
        time_col: "TableColumn",
        literal: Callable[[datetime, "TableColumn"], str],
        start_dttm: Optional[datetime],
        end_dttm: Optional[datetime],
    ) -> Optional[ColumnElement]:
        """``col >= start AND col < end`` for bounds already in the frame of ``col``."""
        clauses = []
        if start_dttm:
            clauses.append(
                col
                >= self.db_engine_spec.get_text_clause(literal(start_dttm, time_col))
            )
        if end_dttm:
            clauses.append(
                col < self.db_engine_spec.get_text_clause(literal(end_dttm, time_col))
            )
        if not clauses:
            return None
        return and_(True, *clauses)

    def get_fetch_values_predicate(
        self,
        template_processor: Optional[  # pylint: disable=unused-argument
            BaseTemplateProcessor
        ] = None,
    ) -> TextClause:
        return self.fetch_values_predicate

    def get_sqla_row_level_filters(
        self,
        template_processor: Optional[BaseTemplateProcessor] = None,  # pylint: disable=unused-argument
        include_global_guest_rls: bool = True,  # pylint: disable=unused-argument
    ) -> list[TextClause]:
        # TODO: We should refactor this mixin and remove this method
        # as it exists in the BaseDatasource and is not applicable
        # for datasources of type query
        return []

    def _resolve_denylist_schema(
        self,
        sql: str,
        disallowed_tables: Iterable[str] = (),
        script: SQLScript | None = None,
    ) -> RLSSchema | None:
        """
        Resolve the effective default schema for ``DISALLOWED_SQL_TABLES``
        checks, memoized per datasource instance.

        An explicit datasource schema wins only on engines that can switch
        schemas per query. Otherwise the schema is resolved through the query-aware
        ``get_default_schema_for_query`` (not
        the static ``get_default_schema``) so the value matches what the engine
        uses at runtime -- honoring dynamic-schema engines and URI/connect-arg
        schema rules -- exactly like the SQL Lab / executor denylist gate.

        The result is cached on the instance so adhoc-expression validation,
        which runs once per selected column/metric/order-by, resolves the schema
        at most once instead of issuing a fallback inspector round-trip per
        expression.

        A datasource without a schema on a dynamic-schema engine still reads
        unqualified tables through the connection's search path, so when the
        denylist has a schema-qualified entry and the SQL reads an unqualified
        table, that search path is used instead, resolving each table it's asked
        about once (see ``get_unqualified_table_schemas``). Bare entries match
        whatever the schema, so a bare-name denylist never connects for it.

        :param disallowed_tables: The denylist entries being checked
        :param script: The parsed SQL being checked
        """
        if self.schema and self.db_engine_spec.supports_dynamic_schema:
            return self.schema
        if not hasattr(self, "_denylist_default_schema"):
            catalog = self.catalog or self.database.get_default_catalog()
            self._denylist_default_schema = self.database.resolve_query_default_schema(
                sql, self.schema, catalog
            )
        schema = self._denylist_default_schema
        if (
            schema
            or not has_qualified_table_entry(disallowed_tables)
            or (script is not None and not reads_unqualified_table(script.statements))
        ):
            return schema
        if not hasattr(self, "_denylist_connection_schemas"):
            self._denylist_connection_schemas = get_unqualified_table_schemas(
                self.database,
                self.catalog or self.database.get_default_catalog(),
                schema,
            )
        return self._denylist_connection_schemas

    def _process_sql_expression(
        self,
        expression: Optional[str],
        context: SqlExpressionContext,
    ) -> Optional[str]:
        return self._process_validated_sql_expression(expression, context)

    @staticmethod
    def _render_sql_expression_template(
        expression: str,
        template_processor: BaseTemplateProcessor,
    ) -> str:
        """Render Jinja in an adhoc SQL expression, mapping template failures
        (e.g. ``UndefinedError``) to ``QueryObjectValidationError``."""
        try:
            return template_processor.process_template(expression)
        except (
            TemplateError,
            SupersetSyntaxErrorException,
            SupersetTemplateException,
        ) as ex:
            if isinstance(ex, TemplateError):
                error_msg = ex.message
            elif isinstance(ex, SupersetSyntaxErrorException):
                error_msg = str(ex.errors[0].message if ex.errors else ex)
            else:  # SupersetTemplateException
                error_msg = str(ex)
            raise QueryObjectValidationError(
                _(
                    "Error in jinja expression in adhoc SQL expression: %(msg)s",
                    msg=error_msg,
                )
            ) from ex

    def _process_metric_sql_expression(
        self,
        expression: Optional[str],
        context: SqlExpressionContext,
    ) -> Optional[str]:
        if context.template_processor and expression:
            expression = self._render_sql_expression_template(
                expression, context.template_processor
            )
        if not expression:
            return expression

        expression = validate_adhoc_subquery(
            expression,
            self.database,
            self.catalog,
            context.schema,
            context.engine,
        )
        normalized_metric = normalize_custom_metric(
            expression,
            context.engine,
            self.database.db_engine_spec,
        )
        return self._process_validated_sql_expression(
            normalized_metric.expression,
            context,
            preserve_source=normalized_metric.may_preserve_source,
            render_template=False,
            validate_subquery=False,
        )

    def _process_validated_sql_expression(  # noqa: C901
        self,
        expression: Optional[str],
        context: SqlExpressionContext,
        *,
        preserve_source: bool = False,
        render_template: bool = True,
        validate_subquery: bool = True,
    ) -> Optional[str]:
        if render_template and context.template_processor and expression:
            expression = self._render_sql_expression_template(
                expression, context.template_processor
            )
        if expression:
            if validate_subquery:
                expression = validate_adhoc_subquery(
                    expression,
                    self.database,
                    self.catalog,
                    context.schema,
                    context.engine,
                )
            source_expression = expression
            try:
                expression = sanitize_clause(expression, context.engine)
            except QueryClauseValidationException as ex:
                raise QueryObjectValidationError(ex.message) from ex
            if preserve_source:
                expression = source_expression.rstrip().rstrip(";").rstrip()
            # Adhoc expressions are user-controlled SQL that ends up inside a
            # `literal_column(...)`. Apply the operator-configured
            # `DISALLOWED_SQL_FUNCTIONS` / `DISALLOWED_SQL_TABLES` gates at the
            # validation step so a dangerous function call (e.g. `version()`,
            # `pg_read_file(...)`, `query_to_xml(...)`) is rejected before the
            # expression is incorporated into the final SQL. This complements
            # the same gate applied at query-execution time and gives the
            # adhoc-expression path defense in depth.
            # Keep URL-backend entries as well as the spec's inherited entries;
            # an alias such as `doris` has a different canonical engine name.
            disallowed_functions = (
                self.database.db_engine_spec.get_disallowed_sql_functions()
            ) | set(
                app.config.get("DISALLOWED_SQL_FUNCTIONS", {}).get(context.engine, ())
            )
            disallowed_tables = app.config["DISALLOWED_SQL_TABLES"].get(
                context.engine, set()
            )
            if disallowed_functions or disallowed_tables:
                # `_process_select_expression` (and siblings) pre-wraps the
                # input with `SELECT ...`; other callers pass bare
                # expressions. Detect and don't double-wrap, otherwise
                # `SELECT SELECT ...` fails the sqlglot parse.
                sql_to_check = (
                    expression
                    if SQLStatement(expression, context.engine).is_select()
                    else f"SELECT {expression}"
                )
                parsed = SQLScript(sql_to_check, engine=context.engine)
                if disallowed_functions and parsed.check_functions_present(
                    disallowed_functions
                ):
                    raise SupersetDisallowedSQLFunctionException(disallowed_functions)
                if disallowed_tables:
                    # Report only the tables actually found in the expression,
                    # mirroring the canonical execution-time gate in
                    # `superset.sql_lab._validate_query` so the user-facing
                    # error doesn't echo the operator's full denylist. Honors
                    # schema-qualified denylist entries (e.g.
                    # ``information_schema.tables``) and resolves unqualified
                    # references against the same runtime schema the SQL Lab /
                    # executor gate resolves them to (via the query-aware
                    # resolver, not the static inspector default), so both
                    # surfaces enforce the denylist consistently.
                    effective_schema = self._resolve_denylist_schema(
                        sql_to_check, disallowed_tables, parsed
                    )
                    found_tables = get_disallowed_tables(
                        self.database, parsed, disallowed_tables, effective_schema
                    )
                    if found_tables:
                        raise SupersetDisallowedSQLTableException(found_tables)
        return expression

    def _process_select_expression(
        self,
        expression: Optional[str],
        engine: str,
        schema: str,
        template_processor: Optional[BaseTemplateProcessor],
    ) -> Optional[str]:
        """
        Validate and process an adhoc expression used as a column or metric.

        This requires prefixing the expression with a dummy SELECT statement, so it can
        be properly parsed and validated.
        """
        if expression:
            expression = f"SELECT {expression}"

        context = SqlExpressionContext(engine, schema, template_processor)
        if processed := self._process_sql_expression(expression, context):
            return _unwrap_select_clause(processed, engine)

        return None

    def _process_metric_select_expression(
        self,
        expression: Optional[str],
        engine: str,
        schema: str,
        template_processor: Optional[BaseTemplateProcessor],
    ) -> Optional[str]:
        """Validate and normalize an ad hoc metric used in SELECT."""
        if expression:
            expression = f"SELECT {expression}"

        context = SqlExpressionContext(engine, schema, template_processor)
        if processed := self._process_metric_sql_expression(expression, context):
            return _unwrap_select_clause(processed, engine)
        return None

    def _process_orderby_expression(
        self,
        expression: Optional[str],
        engine: str,
        schema: str,
        template_processor: Optional[BaseTemplateProcessor],
    ) -> Optional[str]:
        """
        Validate and process an ORDER BY clause expression.

        This requires prefixing the expression with a dummy SELECT statement, so it can
        be properly parsed and validated.
        """
        if expression:
            expression = f"SELECT 1 ORDER BY {expression}"

        context = SqlExpressionContext(engine, schema, template_processor)
        if processed := self._process_sql_expression(expression, context):
            return _unwrap_select_clause(processed, engine, orderby=True)

        return None

    def _process_metric_orderby_expression(
        self,
        expression: Optional[str],
        engine: str,
        schema: str,
        template_processor: Optional[BaseTemplateProcessor],
    ) -> Optional[str]:
        """Validate and normalize an ad hoc metric used in ORDER BY."""
        if expression:
            expression = f"SELECT 1 ORDER BY {expression}"

        context = SqlExpressionContext(engine, schema, template_processor)
        if processed := self._process_metric_sql_expression(expression, context):
            return _unwrap_select_clause(processed, engine, orderby=True)
        return None

    def make_sqla_column_compatible(
        self, sqla_col: ColumnElement, label: Optional[str] = None
    ) -> ColumnElement:
        """Takes a sqlalchemy column object and adds label info if supported by engine.
        :param sqla_col: sqlalchemy column instance
        :param label: alias/label that column is expected to have
        :return: either a sql alchemy column or label instance if supported by engine
        """
        label_expected = label or sqla_col.name
        db_engine_spec = self.db_engine_spec
        # add quotes to tables
        if db_engine_spec.get_allows_alias_in_select(self.database):
            label = db_engine_spec.make_label_compatible(label_expected, self.database)
            sqla_col = sqla_col.label(label)
        sqla_col.key = label_expected
        return sqla_col

    @staticmethod
    def _apply_cte(sql: str, cte: Optional[str]) -> str:
        """
        Append a CTE before the SELECT statement if defined

        :param sql: SELECT statement
        :param cte: CTE statement
        :return:
        """
        if cte:
            sql = f"{cte}\n{sql}"
        return sql

    def _build_sqla_query(self, query_obj: QueryObjectDict, **kwargs: Any) -> SqlaQuery:
        """
        The query of ``query_obj``, with a repeated hour as two buckets if it has one
        and the caller accepts that.

        :param kwargs: arguments of ``get_sqla_query`` that no request can set
        """
        # Filter out keys that aren't parameters to get_sqla_query
        filtered_query_obj = {
            k: v for k, v in query_obj.items() if k in SQLA_QUERY_KEYS
        }
        try:
            return self.get_sqla_query(**cast(Any, filtered_query_obj), **kwargs)
        except RepeatedHourError:
            extras = {**(query_obj.get("extras") or {}), _INSTANT_BUCKETS_KEY: True}
            return self.get_sqla_query(
                **cast(Any, {**filtered_query_obj, "extras": extras}), **kwargs
            )

    def get_query_str_extended(
        self,
        query_obj: QueryObjectDict,
        mutate: bool = True,
        mirror_partition_filters: bool = True,
    ) -> QueryStringExtended:
        sqlaq = self._build_sqla_query(
            query_obj, mirror_partition_filters=mirror_partition_filters
        )
        sql = self.database.compile_sqla_query(
            sqlaq.sqla_query,
            catalog=self.catalog,
            schema=self.schema,
            is_virtual=bool(self.sql),
        )
        sql = self._apply_cte(sql, sqlaq.cte)

        if mutate:
            sql = self.database.mutate_sql_based_on_config(sql)
        return QueryStringExtended(
            applied_template_filters=sqlaq.applied_template_filters,
            applied_filter_columns=sqlaq.applied_filter_columns,
            rejected_filter_columns=sqlaq.rejected_filter_columns,
            labels_expected=sqlaq.labels_expected,
            prequeries=sqlaq.prequeries,
            sql=sql,
            sql_shifted_temporal_labels=sqlaq.sql_shifted_temporal_labels,
        )

    def _normalize_prequery_result_type(
        self,
        row: pd.Series,
        dimension: str,
        columns_by_name: dict[str, "TableColumn"],
    ) -> Union[str, int, float, bool, str]:
        """
        Convert a prequery result type to its equivalent Python type.

        Some databases like Druid will return timestamps as strings, but do not perform
        automatic casting when comparing these strings to a timestamp. For cases like
        this we convert the value via the appropriate SQL transform.

        :param row: A prequery record
        :param dimension: The dimension name
        :param columns_by_name: The mapping of columns by name
        :return: equivalent primitive python type
        """

        value = row[dimension]

        if isinstance(value, np.generic):
            value = value.item()

        column_ = columns_by_name.get(dimension)
        db_extra: dict[str, Any] = self.database.get_extra()

        if column_ is None:
            # Column not found, return value as-is
            pass
        elif isinstance(column_, dict):
            if (
                column_.get("type")
                and column_.get("is_temporal")
                and isinstance(value, str)
            ):
                sql = self.db_engine_spec.convert_dttm(
                    column_.get("type"), dateutil.parser.parse(value), db_extra=None
                )

                if sql:
                    value = self.db_engine_spec.get_text_clause(sql)
        else:
            if column_.type and column_.is_temporal and isinstance(value, str):
                sql = self.db_engine_spec.convert_dttm(
                    column_.type, dateutil.parser.parse(value), db_extra=db_extra
                )

                if sql:
                    value = self.db_engine_spec.get_text_clause(sql)
        return value

    def make_orderby_compatible(
        self, select_exprs: list[ColumnElement], orderby_exprs: list[ColumnElement]
    ) -> None:
        """
        If needed, make sure aliases for selected columns are not used in
        `ORDER BY`.

        In some databases (e.g. Presto), `ORDER BY` clause is not able to
        automatically pick the source column if a `SELECT` clause alias is named
        the same as a source column. In this case, we update the SELECT alias to
        another name to avoid the conflict.
        """
        if self.db_engine_spec.allows_alias_to_source_column:
            return

        def is_alias_used_in_orderby(col: ColumnElement) -> bool:
            if not isinstance(col, Label):
                return False
            regexp = re.compile(f"\\(.*\\b{re.escape(col.name)}\\b.*\\)", re.IGNORECASE)
            return any(regexp.search(str(x)) for x in orderby_exprs)

        # Iterate through selected columns, if column alias appears in orderby
        # use another `alias`. The final output columns will still use the
        # original names, because they are updated by `labels_expected` after
        # querying.
        for col in select_exprs:
            if is_alias_used_in_orderby(col):
                col.name = f"{col.name}__"

    def rename_shadowing_aliases(self, qry: Select) -> None:
        """
        Rename SELECT aliases that would shadow a source column, in place.

        Some engines (e.g. ClickHouse) resolve an identifier to a SELECT alias
        before a source column of the same name, in every clause. With an alias
        like `DATE_TRUNC('day', ts) AS ts`, a `WHERE ts >= ...` then filters on
        the truncated value and a `GROUP BY DATE_TRUNC('day', ts)` truncates the
        alias again. An alias is renamed when it names a column of the
        datasource, or a column its own expression reads, and its expression is
        not simply that column. The final output columns keep their names, as
        they are updated by `labels_expected` after querying.
        """
        if not self.db_engine_spec.select_alias_shadows_source_column:
            return

        try:
            column_names = set(self.column_names)
        except NotImplementedError:
            column_names = set()

        def expression_text(element: ColumnElement) -> str | None:
            try:
                return str(element.compile(compile_kwargs={"literal_binds": True}))
            except Exception:  # pylint: disable=broad-except
                return None

        quotes = "\"`'"
        selects = [e for e in visitors.iterate(qry) if isinstance(e, Select)]
        taken = column_names | {
            col.name
            for select in selects
            for col in select.selected_columns
            if isinstance(col, Label) and isinstance(col.name, str)
        }
        for select in selects:
            for col in select.selected_columns:
                if not isinstance(col, Label) or not isinstance(col.name, str):
                    continue
                name = col.name
                selected = col.type.column_expression(col.element)
                expression = expression_text(
                    col.element if selected is None else selected
                )
                if expression is None or expression.strip().strip(quotes) == name:
                    continue
                unquoted = re.sub(f"[{quotes}]", "", expression)
                reads_it = re.search(rf"(?<![\w.]){re.escape(name)}(?!\w)", unquoted)
                if name in column_names or reads_it:
                    col.name = self._unused_alias(name, taken)

    @staticmethod
    def _unused_alias(name: str, taken: set[str]) -> str:
        alias = f"{name}__"
        while alias in taken:
            alias += "_"
        taken.add(alias)
        return alias

    def _raise_for_disallowed_sql(self, sql: str) -> None:
        """
        Mirror the DISALLOWED_SQL_* gate that sql_lab.execute_sql_statement
        enforces so both query surfaces honour the same denylist.
        """
        engine = self.db_engine_spec.engine
        disallowed_functions = self.db_engine_spec.get_disallowed_sql_functions()
        disallowed_tables = app.config["DISALLOWED_SQL_TABLES"].get(engine, set())
        if not (disallowed_functions or disallowed_tables):
            return

        parsed_script = SQLScript(sql, engine=engine)
        if disallowed_functions and parsed_script.check_functions_present(
            disallowed_functions
        ):
            raise SupersetDisallowedSQLFunctionException(disallowed_functions)
        if disallowed_tables:
            # Report only the tables actually found in the query, mirroring the
            # canonical execution-time gate so the user-facing error doesn't
            # echo the operator's full denylist. Honors schema-qualified
            # denylist entries (e.g. ``information_schema.tables``) and resolves
            # unqualified references against the same runtime schema the SQL Lab
            # / executor gate resolves them to (via the query-aware resolver,
            # not the static inspector default), so both surfaces enforce the
            # denylist consistently.
            effective_schema = self._resolve_denylist_schema(
                sql, disallowed_tables, parsed_script
            )
            found_tables = get_disallowed_tables(
                self.database, parsed_script, disallowed_tables, effective_schema
            )
            if found_tables:
                raise SupersetDisallowedSQLTableException(found_tables)

    def query(self, query_obj: QueryObjectDict) -> QueryResult:
        """
        Executes the query and returns a dataframe.

        This method is the unified entry point for query execution across all
        datasource types (Query, SqlaTable, etc.).
        """
        qry_start_dttm = datetime.now()
        with timed("datasource.query.sql_generation"):
            query_str_ext = self.get_query_str_extended(query_obj)
        sql = query_str_ext.sql

        self._raise_for_disallowed_sql(sql)

        status = QueryStatus.SUCCESS
        errors = None
        error_message = None

        def assign_column_label(df: pd.DataFrame) -> Optional[pd.DataFrame]:
            """
            Some engines change the case or generate bespoke column names, either by
            default or due to lack of support for aliasing. This function ensures that
            the column names in the DataFrame correspond to what is expected by
            the viz components.
            Sometimes a query may also contain only order by columns that are not used
            as metrics or groupby columns, but need to present in the SQL `select`,
            filtering by `labels_expected` make sure we only return columns users want.
            :param df: Original DataFrame returned by the engine
            :return: Mutated DataFrame
            """
            labels_expected = executed[-1].labels_expected
            if df is None:
                return df
            if df.empty and len(df.columns) < len(labels_expected):
                # Nothing to label, e.g. a result without columns.
                return df
            # An empty result is labelled too: it still carries the names the
            # engine gave its columns, which can differ from the expected labels
            # (e.g. aliases renamed by `make_orderby_compatible`).
            if len(df.columns) < len(labels_expected):
                raise QueryObjectValidationError(
                    _("Db engine did not return all queried columns")
                )
            if len(df.columns) > len(labels_expected):
                df = df.iloc[:, 0 : len(labels_expected)]
            df.columns = labels_expected
            return df

        extras = query_obj.get("extras") or {}
        system_sampling = bool(extras.get("system_sampling")) and not self.sql

        def run_query(query_sql: str) -> Optional[pd.DataFrame]:
            return self.database.get_df(
                query_sql,
                self.catalog,
                self.schema,
                mutator=assign_column_label,
            )

        # The statements actually sent, last one last. The partition mirror
        # recovery can replace the first, and the labels `assign_column_label`
        # expects and the SQL reported below have to be those of the statement
        # that ran, whether or not it succeeded.
        executed = [query_str_ext]

        try:
            if system_sampling:
                # System-authored sampling over a physical table (e.g. the
                # Samples tab): when the engine rejects the statement with a
                # read-limit error, retry once with the engine's bounded-read
                # override so a partial sample is returned instead of an error.
                df = self.database.run_with_sampling_read_limit_retry(sql, run_query)
            else:
                df = self._run_recovering_partition_mirror(
                    query_obj, executed, run_query
                )
        except Exception as ex:  # pylint: disable=broad-except
            # Re-raise SupersetErrorException (includes OAuth2RedirectError)
            # to bubble up to API layer
            if isinstance(ex, (SupersetErrorException, SupersetErrorsException)):
                raise
            df = pd.DataFrame()
            status = QueryStatus.FAILED
            logger.warning(
                "Query %s on schema %s failed",
                executed[-1].sql,
                self.schema,
                exc_info=True,
            )
            db_engine_spec = self.db_engine_spec
            errors = [
                dataclasses.asdict(error)
                for error in db_engine_spec.extract_errors(
                    ex, database_name=self.database.unique_name
                )
            ]
            error_message = utils.error_msg_from_exception(ex)

        query_str_ext = executed[-1]
        sql = query_str_ext.sql

        return QueryResult(
            applied_template_filters=query_str_ext.applied_template_filters,
            applied_filter_columns=query_str_ext.applied_filter_columns,
            rejected_filter_columns=query_str_ext.rejected_filter_columns,
            status=status,
            df=df,
            duration=datetime.now() - qry_start_dttm,
            query=sql,
            errors=errors,
            error_message=error_message,
            sql_shifted_temporal_labels=query_str_ext.sql_shifted_temporal_labels,
        )

    def _run_recovering_partition_mirror(
        self,
        query_obj: QueryObjectDict,
        executed: list[QueryStringExtended],
        run_query: Callable[[str], Optional[pd.DataFrame]],
    ) -> Optional[pd.DataFrame]:
        """
        Run the statement in ``executed[-1]``, once more without its partition
        filter mirror if the warehouse rejected the mirror.

        Used for every statement except system-authored sampling of a physical
        table (the Samples tab), which has its own retry and does not get this
        one.

        The unmirrored statement is appended to ``executed`` before it runs, so
        a caller sees what was last sent even when that attempt fails too. A
        failure that is not attributed to the mirror is re-raised unchanged; if
        the retry itself fails, that failure is the one raised. The unmirrored
        statement goes through the disallowed SQL check first, and is refused
        the way the first statement would have been.
        """
        try:
            return run_query(executed[-1].sql)
        except Exception as failure:  # pylint: disable=broad-except
            unmirrored = self._query_without_rejected_partition_mirror(
                query_obj, executed[-1], failure
            )
            if unmirrored is None:
                raise
            logger.warning(
                "The warehouse rejected the partition filter mirror; retrying "
                "without it: %s",
                utils.error_msg_from_exception(failure),
            )
            # A fresh render, so it is checked like the first statement rather
            # than trusted to say the same thing. This is the caller's job, not
            # the decision method's, which never raises.
            self._raise_for_disallowed_sql(unmirrored.sql)
            executed.append(unmirrored)
            return run_query(unmirrored.sql)

    def _query_without_rejected_partition_mirror(
        self,
        query_obj: QueryObjectDict,
        query_str: QueryStringExtended,
        failure: Exception,
    ) -> Optional[QueryStringExtended]:
        """
        The statement to run instead of one the warehouse rejected because of
        its partition filter mirror, or ``None`` when the failure is not that.

        A mirror is an optimisation the original predicates already cover, so
        dropping it returns the same rows (given the invariant the mapping
        assumes), only slower. The resolver reads the
        dataset's cached columns, which still list a partition column that was
        dropped or renamed at the source, so the warehouse can reject a
        statement for a column the chart never selects.

        Only a warehouse failure is attributed to the mirror: a raw driver
        error, or a ``SupersetDBAPIError`` an engine spec mapped one into.
        Everything else Superset raises on this path -- its own timeouts,
        security, cancellation, validation and OAuth errors -- is control flow
        and is never retried, as is a ``BaseException`` such as a worker
        deadline. A warehouse failure is retried when its message names an
        identifier the mirror emitted, whatever the underlying cause: a driver
        timeout, a resource limit or a permission error whose message does not
        mention those identifiers is left alone, but one that does -- by
        echoing the SQL, say -- also gets the unpruned run.

        Never raises: anything that goes wrong while deciding leaves the
        original failure to surface.
        """
        if isinstance(failure, SupersetException) and not isinstance(
            failure, SupersetDBAPIError
        ):
            return None
        try:
            mapping = resolve_partition_mapping(cast("SqlaTable", self))
            if mapping is None or not failure_names_mirror_identifier(
                cast("SqlaTable", self),
                mapping,
                utils.error_msg_from_exception(failure),
            ):
                return None
            unmirrored = self.get_query_str_extended(
                query_obj, mirror_partition_filters=False
            )
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not rebuild the query without its partition filter mirror",
                exc_info=True,
            )
            return None
        # Identical SQL means no mirror was emitted, so there is nothing to drop.
        return unmirrored if unmirrored.sql != query_str.sql else None

    def exc_query(self, qry: Any) -> QueryResult:
        """
        Deprecated: Use query() instead.
        This method is kept for backward compatibility.
        """
        return self.query(qry)

    def _python_date_format(self, column: str | None) -> str | None:
        """Return the column's configured ``python_date_format`` (e.g. ``epoch_s``
        or a strftime pattern), or ``None`` if the column declares no format.
        Reads from either a column object or a dict, matching ``_is_dttm``."""
        if not hasattr(self, "get_column") or not (col := self.get_column(column)):
            return None
        fmt = (
            col.get("python_date_format")
            if isinstance(col, dict)
            else getattr(col, "python_date_format", None)
        )
        return str(fmt) if fmt else None

    def _is_date_only_column(self, column: str | None) -> bool:
        """Return whether the column holds dates with no time of day (such as
        ``DATE``), which the dataset timezone must not move. Reads from either
        a column object or a dict, matching ``_python_date_format``."""
        if not hasattr(self, "get_column") or not (col := self.get_column(column)):
            return False
        column_type = (
            col.get("type") if isinstance(col, dict) else getattr(col, "type", None)
        )
        # Not ``self._holds_dates``: tests bind this method to stand-in objects.
        return ExploreMixin._holds_dates(
            self, column_type, self._python_date_format(column)
        )

    def _holds_dates(self, column_type: str | None, pdf: str | None) -> bool:
        """
        Whether a column of this type and ``python_date_format`` has no time of day.

        Text such as ``2026-03-08`` counts once a zone resolves. Without one it
        keeps being read as midnight UTC.
        """
        spec = self.db_engine_spec
        if is_date_column_type(spec, column_type, db_extra=self.db_extra):
            return True
        semantics = getattr(self, "temporal_semantics", None)
        if not isinstance(semantics, TemporalSemantics) or semantics.zone is None:
            return False
        sqla_type = spec.get_sqla_column_type(column_type, db_extra=self.db_extra)
        return spec.has_no_time_of_day(sa.column("c", sqla_type), pdf)

    def _collect_dttm_labels(
        self, query_object: QueryObject
    ) -> tuple[tuple[str, str | None], ...]:
        """``(label, python_date_format)`` for the columns whose values should be
        normalized to datetimes: base-axis / granularity columns (aggregated
        charts), plus raw/unaggregated temporal columns that declare a
        ``python_date_format``. The raw columns are gated on the declared format
        rather than ``is_dttm`` alone so a plain integer column is not misread as
        nanosecond timestamps. The format is resolved here with a single column
        lookup per label so callers need not look it up again."""

        def _resolve(label: str | None) -> tuple[bool, str | None]:
            """``(is_dttm, python_date_format)`` from one ``get_column`` lookup."""
            if not hasattr(self, "get_column") or not (col := self.get_column(label)):
                return False, None
            if isinstance(col, dict):
                fmt = col.get("python_date_format")
                return bool(col.get("is_dttm")), str(fmt) if fmt else None
            fmt = getattr(col, "python_date_format", None)
            return bool(col.is_dttm), str(fmt) if fmt else None

        labels: list[tuple[str, str | None]] = []
        seen: set[str] = set()
        for label in [
            *get_base_axis_labels(query_object.columns),
            query_object.granularity,
        ]:
            if not label or label in seen:
                continue
            is_dttm, fmt = _resolve(label)
            if is_dttm:
                labels.append((label, fmt))
                seen.add(label)
        for label in get_column_names(query_object.columns):
            if label in seen:
                continue
            is_dttm, fmt = _resolve(label)
            if is_dttm and fmt:
                labels.append((label, fmt))
                seen.add(label)
        return tuple(labels)

    def _offset_only_dttm_cols(
        self,
        df: pd.DataFrame,
        query_object: QueryObject,
        already_collected: set[str],
        sql_shifted_temporal_labels: set[str] | None = None,
    ) -> list[DateColumn]:
        """``DateColumn`` entries that only need the dataset HOURS OFFSET (and any
        time shift) applied, for temporal columns the database already returns as
        native datetimes.

        The dataset offset must apply to *every* temporal column a query returns,
        not just the selected time column. ``_collect_dttm_labels`` only covers
        columns that need parsing (a declared ``python_date_format``) or the
        base-axis / granularity column; a second temporal column returned as a
        native datetime would otherwise keep its raw, un-offset value. Columns
        arriving as plain integers/strings without a declared format are skipped,
        since they cannot be safely interpreted as datetimes.
        See https://github.com/apache/superset/issues/23167.
        """
        # A resolved zone replaces the Hours offset for every temporal column.
        semantics = getattr(self, "temporal_semantics", None)
        zone_replaces_offset = (
            isinstance(semantics, TemporalSemantics) and semantics.zone is not None
        )
        dataset_offset = 0 if zone_replaces_offset else self.offset
        if not (dataset_offset or query_object.time_shift) or not hasattr(
            self, "get_column"
        ):
            return []

        sql_shifted_temporal_labels = sql_shifted_temporal_labels or set()
        extra: list[DateColumn] = []
        for label in df.columns:
            if label in already_collected or label == DTTM_ALIAS:
                continue
            if not pd.api.types.is_datetime64_any_dtype(df[label]):
                continue
            column_obj = self.get_column(label)
            if not column_obj:
                continue
            is_dttm = (
                column_obj.get("is_dttm")
                if isinstance(column_obj, dict)
                else getattr(column_obj, "is_dttm", False)
            )
            if is_dttm:
                extra.append(
                    DateColumn(
                        timestamp_format=None,
                        offset=(
                            0
                            if label in sql_shifted_temporal_labels
                            else dataset_offset
                        ),
                        time_shift=query_object.time_shift,
                        col_label=label,
                    )
                )
                already_collected.add(label)
        return extra

    def normalize_df(  # noqa: C901
        self,
        df: pd.DataFrame,
        query_object: QueryObject,
        sql_shifted_temporal_labels: set[str] | None = None,
        *,
        keep_exact_integers: bool = False,
        retain_sql_buckets: bool = False,
    ) -> pd.DataFrame:
        """
        Normalize the dataframe by converting datetime columns and ensuring
        numerical metrics.

        :param df: The dataframe to normalize
        :param query_object: The query object with metadata about columns
        :param sql_shifted_temporal_labels: labels already shifted in generated SQL
        :param keep_exact_integers: leave nullable integer dimension columns holding
            values beyond ``JS_MAX_INTEGER`` as exact Python integers instead of
            rounding them to float64; only for frames that are not processed further
        :param retain_sql_buckets: retain raw temporal columns for inherited comparisons
        :return: Normalized dataframe
        """
        # Only discovery's internal opt-in (exactly True) restores raw columns.
        preserve_literal = query_object.extras.get("preserve_literal_values") is True
        literal_columns = {
            name: df[name].copy()
            for name in query_object.column_names
            if preserve_literal and name in df
        }
        instants: set[str] = getattr(sql_shifted_temporal_labels, "instants", set())
        sql_shifted_temporal_labels = sql_shifted_temporal_labels or set()
        labels = self._collect_dttm_labels(query_object)

        # ``get_dataset_timezone`` lives on ``ExploreMixin``; datasource doubles
        # that bind only a subset of mixin methods onto a plain object (as some
        # unit tests do) won't have it, so fall back to "not configured" rather
        # than raising.
        get_timezone = getattr(self, "_effective_timezone_name", None) or getattr(
            self, "get_dataset_timezone", None
        )
        dataset_timezone = get_timezone() if get_timezone else None
        # A resolved zone replaces the legacy Hours offset entirely.
        semantics = getattr(self, "temporal_semantics", None)
        zone_resolved = (
            isinstance(semantics, TemporalSemantics) and semantics.zone is not None
        )
        dataset_offset = 0 if zone_resolved else self.offset
        dttm_cols = [
            DateColumn(
                timestamp_format=fmt,
                offset=0 if label in sql_shifted_temporal_labels else dataset_offset,
                time_shift=query_object.time_shift,
                # A label in the set is already local; converting it again would
                # shift it twice.
                timezone=(
                    None if label in sql_shifted_temporal_labels else dataset_timezone
                ),
                date_only=bool(dataset_timezone)
                and label not in sql_shifted_temporal_labels
                and self._is_date_only_column(label),
                col_label=label,
            )
            for label, fmt in labels
        ]

        if DTTM_ALIAS in df:
            dttm_cols.append(
                DateColumn.get_legacy_time_column(
                    timestamp_format=self._python_date_format(query_object.granularity),
                    offset=(
                        0
                        if DTTM_ALIAS in sql_shifted_temporal_labels
                        else dataset_offset
                    ),
                    time_shift=query_object.time_shift,
                    timezone=(
                        None
                        if DTTM_ALIAS in sql_shifted_temporal_labels
                        else dataset_timezone
                    ),
                    date_only=bool(dataset_timezone)
                    and DTTM_ALIAS not in sql_shifted_temporal_labels
                    and self._is_date_only_column(query_object.granularity),
                )
            )

        dttm_cols.extend(
            self._offset_only_dttm_cols(
                df,
                query_object,
                {col.col_label for col in dttm_cols},
                sql_shifted_temporal_labels,
            )
        )

        # A bucket that is an instant keeps its offset, also under a custom label. It is
        # a timestamp, whatever the format of the column.
        dttm_cols = [col for col in dttm_cols if col.col_label not in instants] + [
            DateColumn(col_label=label, timezone=dataset_timezone, keep_offset=True)
            for label in sorted(instants)
        ]

        # Build format map from detected datetime formats stored in dataset columns
        format_map: dict[str, str] = {}
        if hasattr(self, "columns"):
            for col in self.columns:
                if hasattr(col, "datetime_format") and col.datetime_format:
                    format_map[col.column_name] = col.datetime_format

        time_offsets = query_object.time_offsets or []
        time_grain = self.get_time_grain(query_object) if time_offsets else None
        inherited_buckets = (
            "inherit" in time_offsets
            and time_grain
            and any(
                bound is not None and bound.utcoffset() is not None
                for bound in (query_object.from_dttm, query_object.to_dttm)
            )
        )
        day_buckets = time_grain == TimeGrain.DAY and (dataset_timezone or self.offset)
        if retain_sql_buckets or inherited_buckets or day_buckets:
            retained_labels = {column.col_label for column in dttm_cols}
            dttm_cols.extend(
                column
                for column in self._sql_bucket_axis_columns(
                    query_object, dataset_timezone, sql_shifted_temporal_labels
                )
                if column.col_label in df and column.col_label not in retained_labels
            )
            self._retain_sql_time_columns(
                df, dttm_cols, sql_shifted_temporal_labels, format_map=format_map
            )

        normalize_dttm_col(
            df=df,
            dttm_cols=tuple(dttm_cols),
            format_map=format_map if format_map else None,
        )

        # Convert metrics to numerical values if enforced
        if getattr(self, "enforce_numerical_metrics", True):
            dataframe_utils.df_metrics_to_num(df, query_object)

        # Nullable integer dimensions beyond JS_MAX_INTEGER are set aside and put
        # back below: ``infer_objects`` would round them to float64.
        exact_columns = (
            {
                col: df[col]
                for col in dataframe_utils.lossy_integer_columns(df, query_object)
            }
            if keep_exact_integers
            else {}
        )

        # ``mask`` + ``infer_objects`` rather than ``replace``, which emits a
        # FutureWarning about deprecated silent downcasting on object columns.
        df = df.mask(df.isin([np.inf, -np.inf])).infer_objects()
        for col, series in exact_columns.items():
            df[col] = series
        # Native choices need the stored grouping scalars: infer_objects can
        # round nullable large integers, and mask hides nonfinite values. The
        # opt-in is part of extras, so it also partitions the dataframe cache.
        for name, values in literal_columns.items():
            df[name] = values

        return df

    def get_query_result(self, query_object: QueryObject) -> QueryResult:
        """
        Execute query and return results with full processing pipeline.

        This method handles:
        1. Query execution via self.query()
        2. DataFrame normalization
        3. Time offset processing (if applicable)
        4. Post-processing operations

        :param query_object: The query configuration
        :return: QueryResult with processed dataframe
        """
        # Execute the base query
        result = self.query(query_object.to_dict())
        query = result.query + ";\n\n" if result.query else ""

        # Process the dataframe if not empty
        df = result.df
        if not df.empty:
            # Normalize datetime columns and metrics
            with timed("datasource.query.normalize"):
                df = self.normalize_df(
                    df,
                    query_object,
                    result.sql_shifted_temporal_labels,
                    keep_exact_integers=dataframe_utils.can_keep_exact_integers(
                        query_object
                    ),
                )

            # Process time offsets if requested
            if query_object.time_offsets:
                # Process time offsets using the datasource's own method
                # Note: caching is disabled here as we don't have query context
                with timed("datasource.query.time_offsets"):
                    time_offsets = self.processing_time_offsets(
                        df, query_object, cache_key_fn=None, cache_timeout_fn=None
                    )
                df = time_offsets["df"]
                queries = time_offsets["queries"]
                query += ";\n\n".join(queries)
                query += ";\n\n"

            # Execute post-processing operations
            try:
                if query_object.post_processing:
                    with timed("datasource.query.post_processing"):
                        df = query_object.exec_post_processing(df)
                else:
                    df = query_object.exec_post_processing(df)
            except InvalidPostProcessingError as ex:
                raise QueryObjectValidationError(ex.message) from ex

        # Update result with processed data
        result.df = df
        result.query = query
        result.from_dttm = query_object.from_dttm
        result.to_dttm = query_object.to_dttm

        return result

    def processing_time_offsets(  # pylint: disable=too-many-locals,too-many-statements # noqa: C901
        self,
        df: pd.DataFrame,
        query_object: QueryObject,
        cache_key_fn: Callable[[QueryObject, str, Any], str | None] | None = None,
        cache_timeout_fn: Callable[[], int] | None = None,
        force_cache: bool = False,
    ) -> CachedTimeOffset:
        """
        Process time offsets for time comparison feature.

        This method handles both relative time offsets (e.g., "1 week ago") and
        absolute date range offsets (e.g., "2015-01-03 : 2015-01-04").

        :param df: The main dataframe
        :param query_object: The query object with time offset configuration
        :param cache_key_fn: Optional function to generate cache keys
        :param cache_timeout_fn: Optional function to get cache timeout
        :param force_cache: Whether to force cache refresh
        :return: CachedTimeOffset with processed dataframe and queries
        """
        # Import here to avoid circular dependency
        # pylint: disable=import-outside-toplevel
        from superset.common.utils.query_cache_manager import QueryCacheManager

        queries: list[str] = []
        cache_keys: list[str | None] = []
        offset_dfs: dict[str, pd.DataFrame] = {}
        alignment_offsets: dict[str, str] = {}

        try:
            outer_from_dttm, outer_to_dttm = get_since_until_from_query_object(
                query_object
            )
        except (ValidationError, ValueError) as ex:
            raise QueryObjectValidationError(str(ex)) from ex
        if not outer_from_dttm or not outer_to_dttm:
            raise QueryObjectValidationError(
                _(
                    "An enclosed time range (both start and end) must be specified "
                    "when using a Time Comparison."
                )
            )

        time_grain = self.get_time_grain(query_object)
        metric_names = get_metric_names(query_object.metrics)
        # use columns that are not metrics as join keys
        join_keys = [col for col in df.columns if col not in metric_names]
        index = (get_base_axis_labels(query_object.columns) or [DTTM_ALIAS])[0]
        sql_buckets = df.attrs.get("_sql_time_columns", {}).get(index)

        # The main query's row limit/offset select a page of groups under the
        # main period's ordering. Re-applying that limit to an offset query
        # ranks groups by the offset period instead, so a group on the main
        # page can fall outside the offset page and join to a null comparison
        # value even though the offset period has data for it. The offset
        # query therefore runs without a limit or ordering, restricted to the
        # groups already on the main page so it stays bounded -- but only
        # when every non-time dimension on the main frame actually got its
        # IN filter. When such a dimension cannot be filtered (an adhoc
        # column, the series column under "group others", an inexact float
        # group, or no dimension besides the time axis), dropping the limit
        # would pull every group in the offset period, so those queries keep
        # the previous ``row_limit + row_offset`` cap (and its ordering) as
        # the bound. A dimension the offset query groups by but the main
        # frame does not carry is different: it stays in the offset grouping
        # (dropping it would group the offset period coarser than the query
        # asks and the rows would not line up), it has no main-page values
        # to filter on, and the cap is sized in main-frame groups, so it
        # must not force the cap back on either -- the IN filters on the
        # main-frame dimensions bound the query, the way the time axis
        # needs no IN filter.
        # A full-range comparison also keeps groups that only exist in the
        # offset period, so it cannot be restricted that way either and
        # likewise keeps the cap below.
        group_filters: list[QueryObjectFilterClause] = []
        offset_bounded_by_groups = False
        if (
            (query_object.row_limit or query_object.row_offset)
            and not getattr(query_object, "time_compare_full_range", False)
            and not df.empty
        ):
            series_columns = {
                col
                for col in (query_object.series_columns or [])
                if isinstance(col, str)
            }
            # A metric that aggregates across groups (a ratio-to-total
            # window or subquery, say) would get a different denominator if
            # the offset query were restricted to the main page's groups in
            # its WHERE clause, while the main page's denominator covers
            # every group before its row limit applies. Such metrics keep
            # the capped, unrestricted offset query instead of silently
            # changing value; detection is conservative, so a false
            # positive only falls back to the previous behaviour.
            saved_metric_expressions = {
                metric.metric_name: metric.expression
                for metric in getattr(self, "metrics", []) or []
            }
            metric_expressions = [
                metric.get("sqlExpression") or ""
                if isinstance(metric, dict)
                else saved_metric_expressions.get(metric) or ""
                if isinstance(metric, str)
                else ""
                for metric in query_object.metrics or []
            ]
            aggregates_across_groups = any(
                re.search(r"\bover\s*\(|\bselect\b", expression, re.IGNORECASE)
                for expression in metric_expressions
            )
            dimensions = [
                col
                for col in query_object.columns or []
                if not (
                    col == index
                    or col == query_object.granularity
                    or (isinstance(col, dict) and col.get("columnType") == "BASE_AXIS")
                )
            ]
            unfiltered_dimension = not dimensions
            oversized_in_list = False
            for col in dimensions:
                if not isinstance(col, str):
                    unfiltered_dimension = True
                    continue
                if col not in df.columns:
                    # Grouped by the offset query but absent from the main
                    # frame, so there are no main-page values to bound it
                    # with. It stays in the clone's columns below; it does
                    # not make the query unbounded as long as every
                    # main-frame dimension got its filter (and at least one
                    # filter exists, checked below).
                    continue
                # With "group others" the main frame holds a synthetic
                # "Others" series that no stored value matches.
                if (
                    query_object.group_others_when_limit_reached
                    and col in series_columns
                ):
                    unfiltered_dimension = True
                    continue
                # A time column grouped with no time grain is in the main
                # frame as datetimes; its main-period values never match
                # the offset period, so an IN filter on it would empty
                # the comparison. Leave it unfiltered and keep the cap.
                if pd.api.types.is_datetime64_any_dtype(df[col]):
                    unfiltered_dimension = True
                    continue
                try:
                    values = list(dict.fromkeys(df[col].tolist()))
                except TypeError:
                    unfiltered_dimension = True
                    continue
                # A nullable integer column arrives as float64, which cannot
                # represent every integer at or above 2**53: the frame holds
                # a rounded value that no stored integer equals, so an IN
                # filter on it would exclude the very group it means to keep
                # and its comparison value would join to null. Leave such a
                # column unfiltered -- the offset rows still join on the same
                # float keys -- and keep the row cap as the bound.
                if any(
                    isinstance(value, float)
                    and (
                        not math.isfinite(value)
                        or (value.is_integer() and abs(value) >= 2**53)
                    )
                    for value in values
                ):
                    unfiltered_dimension = True
                    continue
                oversized_in_list = oversized_in_list or len(values) > 1000
                group_filters.append(
                    {
                        "col": col,
                        "op": FilterOperator.IN,
                        "val": [None if pd.isna(value) else value for value in values],
                    }
                )
            # Oracle rejects IN lists longer than 1,000 items, so a main
            # page wider than that cannot be expressed as IN filters at all;
            # drop them and keep the capped offset query rather than fail.
            if aggregates_across_groups or oversized_in_list:
                group_filters = []
                unfiltered_dimension = True
            offset_bounded_by_groups = bool(group_filters) and not unfiltered_dimension

        for offset in query_object.time_offsets:
            # Clone per offset so filter and time-bound mutations never leak
            # across offsets.
            query_object_clone = copy.copy(query_object)
            query_object_clone.filter = copy.deepcopy(query_object.filter)
            # The offset query keeps the main query's grouping, so the
            # clauses filtering those groups (extras where/having) travel
            # with the clone too, deep-copied so offset processing cannot
            # mutate the original query's extras.
            query_object_clone.extras = copy.deepcopy(query_object.extras)
            temporal_col: str | None = None
            try:
                original_offset = offset
                is_date_range_offset = self.is_valid_date_range(offset)

                shift_from_dttm, shift_to_dttm = outer_from_dttm, outer_to_dttm
                if offset == "inherit":
                    temporal_col = self._get_temporal_column_for_filter(
                        query_object, get_x_axis_label(query_object.columns)
                    )
                    shift_from_dttm, shift_to_dttm = self._inherit_time_bounds(
                        outer_from_dttm,
                        outer_to_dttm,
                        next(
                            (
                                col
                                for col in self.columns
                                if col.column_name == temporal_col
                            ),
                            None,
                        ),
                    )
                if not is_date_range_offset and (
                    self.is_valid_date(offset) or offset == "inherit"
                ):
                    offset = self.get_offset_custom_or_inherit(
                        offset,
                        shift_from_dttm,
                        shift_to_dttm,
                    )
                query_object_clone.from_dttm, query_object_clone.to_dttm = (
                    get_time_offset_range(
                        offset,
                        shift_from_dttm,
                        shift_to_dttm,
                        get_zone_from_datasource(self),
                    )
                )
                if is_date_range_offset:
                    # For date range offsets, we must NOT set inner bounds
                    # These create additional WHERE clauses that conflict with our
                    # date range
                    query_object_clone.inner_from_dttm = None
                    query_object_clone.inner_to_dttm = None
                else:
                    if (
                        original_offset == "inherit"
                        and time_grain
                        and (
                            outer_from_dttm.utcoffset() is not None
                            or outer_to_dttm.utcoffset() is not None
                        )
                    ):
                        alignment_offsets[offset] = self._inherit_alignment_offset(
                            shift_from_dttm,
                            cast(datetime, query_object_clone.from_dttm),
                            time_grain,
                            sql_buckets,
                            query_object,
                        )
                    query_object_clone.inner_from_dttm = outer_from_dttm
                    query_object_clone.inner_to_dttm = outer_to_dttm

                x_axis_label = get_x_axis_label(query_object.columns)
                query_object_clone.granularity = (
                    query_object_clone.granularity or x_axis_label
                )

            except (ValidationError, ValueError) as ex:
                # Reversed bounds raise a bare ``ValueError``, while a range
                # the parser cannot read raises ``TimeRangeParseFailError``, a
                # marshmallow ``ValidationError``. The date-range branch is
                # reachable with the second, since ``is_valid_date_range``
                # splits the offset on ``:`` while the parser wants ``" : "``.
                raise QueryObjectValidationError(str(ex)) from ex

            query_object_clone.time_offsets = []
            query_object_clone.post_processing = []

            if is_date_range_offset and feature_flag_manager.is_feature_enabled(
                "DATE_RANGE_TIMESHIFTS_ENABLED"
            ):
                # Remove any existing temporal filters that might conflict
                query_object_clone.filter = [
                    flt
                    for flt in query_object_clone.filter
                    if not (flt.get("op") == FilterOperator.TEMPORAL_RANGE)
                ]

                # Determine the temporal column with multiple fallback strategies
                temporal_col = self._get_temporal_column_for_filter(
                    query_object, x_axis_label
                )

                # Always add a temporal filter for date range offsets
                if temporal_col:
                    new_temporal_filter: QueryObjectFilterClause = {
                        "col": temporal_col,
                        "op": FilterOperator.TEMPORAL_RANGE,
                        "val": (
                            f"{query_object_clone.from_dttm} : "
                            f"{query_object_clone.to_dttm}"
                        ),
                    }
                    query_object_clone.filter.append(new_temporal_filter)

                else:
                    # This should rarely happen with proper fallbacks
                    raise QueryObjectValidationError(
                        _(
                            "Unable to identify temporal column for date range time comparison."  # noqa: E501
                            "Please ensure your dataset has a properly configured time column."  # noqa: E501
                        )
                    )

            else:
                # RELATIVE OFFSET: Original logic for non-date-range offsets
                # The comparison is not using a temporal column so we need to modify
                # the temporal filter so we run the query with the correct time range
                if not dataframe_utils.is_datetime_series(df.get(index)):
                    # Find and update temporal filters
                    for flt in query_object_clone.filter:
                        if flt.get(
                            "op"
                        ) == FilterOperator.TEMPORAL_RANGE and isinstance(
                            flt.get("val"), str
                        ):
                            if (
                                original_offset == "inherit"
                                and flt.get("col") == temporal_col
                                and (
                                    outer_from_dttm.utcoffset() is not None
                                    or outer_to_dttm.utcoffset() is not None
                                )
                            ):
                                flt["val"] = (
                                    f"{query_object_clone.from_dttm} : "
                                    f"{query_object_clone.to_dttm}"
                                )
                                continue
                            time_range = cast(str, flt.get("val"))
                            (
                                new_outer_from_dttm,
                                new_outer_to_dttm,
                            ) = get_compared_filter_range(
                                time_range=time_range,
                                column=str(flt.get("col")),
                                offset=offset,
                                datasource=self,
                            )
                            flt["val"] = f"{new_outer_from_dttm} : {new_outer_to_dttm}"
                else:
                    # Match against the column of the existing TEMPORAL_RANGE
                    # filter rather than the X-axis label so adhoc Custom SQL
                    # x-axes (label != underlying time column) still get shifted.
                    temporal_col = self._get_temporal_column_for_filter(
                        query_object, x_axis_label
                    )

                    # Update any existing temporal filters to match our shifted range
                    for flt in query_object_clone.filter:
                        if (
                            flt.get("op") == FilterOperator.TEMPORAL_RANGE
                            and flt.get("col") == temporal_col
                        ):
                            flt["val"] = (
                                f"{query_object_clone.from_dttm} : "
                                f"{query_object_clone.to_dttm}"
                            )

            # Remove non-temporal x-axis filters (but keep temporal ones)
            query_object_clone.filter = [
                flt
                for flt in query_object_clone.filter
                if not (
                    flt.get("col") == x_axis_label
                    and flt.get("op") != FilterOperator.TEMPORAL_RANGE
                )
            ]

            # Bound the offset query to the main page's groups (see
            # ``group_filters`` above) instead of limiting its rows. The clone
            # is reused across offsets, so drop any copy added for a previous
            # offset before adding it again. These filters are part of the
            # query, so they must be in place before the cache key is built.
            query_object_clone.filter = [
                flt for flt in query_object_clone.filter if flt not in group_filters
            ]
            query_object_clone.filter = copy.deepcopy(query_object_clone.filter)
            query_object_clone.filter.extend(copy.deepcopy(group_filters))
            if (
                query_object.row_limit or query_object.row_offset
            ) and not offset_bounded_by_groups:
                # Not every dimension could be bounded to the main page (see
                # ``group_filters`` above), so keep the previous bound: the
                # main window's size as a cap under the chart's ordering.
                # This can still drop a main-page group that ranks lower in
                # the offset period, exactly as before, but it never pulls
                # every group in the period.
                query_object_clone.row_limit = (
                    query_object.row_limit + (query_object.row_offset or 0)
                    if query_object.row_limit
                    else app.config["ROW_LIMIT"]
                )
                query_object_clone.row_offset = 0
            else:
                query_object_clone.row_limit = None
                query_object_clone.row_offset = 0
                query_object_clone.orderby = []

            # Continue with the rest of the method (caching, execution, etc.)
            cached_time_offset_key = (
                offset if offset == original_offset else f"{offset}_{original_offset}"
            )
            if df.attrs.get("_sql_time_columns"):
                cached_time_offset_key += "_sql_buckets_v2"

            cache_key = None
            if cache_key_fn:
                cache_key = cache_key_fn(
                    query_object_clone,
                    cached_time_offset_key,
                    time_grain,
                )

            cache = QueryCacheManager.get(cache_key, CacheRegion.DATA, force_cache)

            if cache.is_loaded and (
                not df.attrs.get("_sql_time_columns")
                or cache.df.attrs.get("_sql_time_columns")
                or cache.df.attrs.get("_empty_time_comparison")
            ):
                offset_dfs[offset] = cache.df
                queries.append(cache.query)
                cache_keys.append(cache_key)
                continue

            query_object_clone_dct = query_object_clone.to_dict()

            # rename metrics: SUM(value) => SUM(value) 1 year ago
            metrics_mapping = {
                metric: TIME_COMPARISON.join([metric, original_offset])
                for metric in metric_names
            }

            # Call the unified query method on the datasource
            result = self.query(query_object_clone_dct)
            if result.status == QueryStatus.FAILED:
                raise TimeOffsetQueryFailedException(
                    result.error_message or _("Time comparison query failed")
                )

            queries.append(result.query)
            cache_keys.append(None)

            offset_metrics_df = result.df
            if offset_metrics_df.empty:
                offset_metrics_df = pd.DataFrame(
                    {
                        col: [np.nan]
                        for col in join_keys + list(metrics_mapping.values())
                    }
                )
                offset_metrics_df.attrs["_empty_time_comparison"] = True
            else:
                # 1. normalize df, set dttm column
                normalization_options = (
                    {"retain_sql_buckets": True}
                    if offset in alignment_offsets or df.attrs.get("_sql_time_columns")
                    else {}
                )
                offset_metrics_df = self.normalize_df(
                    offset_metrics_df,
                    query_object_clone,
                    result.sql_shifted_temporal_labels,
                    **normalization_options,
                )

                # 2. rename extra query columns
                offset_metrics_df = offset_metrics_df.rename(columns=metrics_mapping)

            # cache df and query if caching is enabled
            if cache_key and cache_timeout_fn:
                value = {
                    "df": offset_metrics_df,
                    "query": result.query,
                }
                cache.set(
                    key=cache_key,
                    value=value,
                    timeout=cache_timeout_fn(),
                    datasource_uid=self.uid,
                    region=CacheRegion.DATA,
                )
            offset_dfs[offset] = offset_metrics_df

        if offset_dfs:
            x_axis_columns = get_base_axis_columns(query_object.columns)
            x_axis_expression = (
                x_axis_columns[0].get("sqlExpression")
                if x_axis_columns and isinstance(x_axis_columns[0], dict)
                else None
            )
            x_axis_metadata = _get_temporal_physical_column_metadata(
                self,
                x_axis_expression if isinstance(x_axis_expression, str) else None,
            )
            df = self.join_offset_dfs(
                df,
                offset_dfs,
                time_grain,
                join_keys,
                full_range=getattr(query_object, "time_compare_full_range", False),
                x_axis_label=get_x_axis_label(query_object.columns),
                x_axis_is_temporal=x_axis_metadata.is_temporal,
                x_axis_datetime_format=x_axis_metadata.python_date_format,
                alignment_offsets=alignment_offsets,
            )

        return CachedTimeOffset(df=df, queries=queries, cache_keys=cache_keys)

    @staticmethod
    def get_time_grain(query_object: QueryObject) -> Any | None:
        if (
            query_object.columns
            and len(query_object.columns) > 0
            and isinstance(query_object.columns[0], dict)
        ):
            # If the time grain is in the columns it will be the first one
            # and it will be of AdhocColumn type
            return query_object.columns[0].get("timeGrain")

        return query_object.extras.get("time_grain_sqla")

    def is_valid_date(self, date_string: str) -> bool:
        return is_valid_date(date_string)

    def is_valid_date_range(self, date_range: str) -> bool:
        return is_valid_date_range(date_range)

    def _inherit_alignment_offset(  # noqa: C901
        self,
        start: datetime,
        previous_start: datetime,
        grain: str,
        sql_buckets: _SqlTimeColumn | None,
        query_object: QueryObject,
    ) -> str:
        """Measure displacement in the buckets returned by the SQL time axis."""
        zone = get_zone_from_datasource(self)
        local_buckets = sql_buckets is not None and sql_buckets.shifted_in_sql
        if local_buckets:
            axis_column = (get_base_axis_columns(query_object.columns) or [DTTM_ALIAS])[
                0
            ]
            axis = (
                axis_column.get("sqlExpression")
                if isinstance(axis_column, dict)
                else axis_column
            )
            if axis == DTTM_ALIAS:
                axis = query_object.granularity
            axis_col = next(
                (column for column in self.columns if column.column_name == axis),
                None,
            )
            # A resolved zone replaces the Hours offset.
            if zone is not None:
                # The buckets are on the wall clock of the zone, except for dates,
                # which no zone moves.
                if not self._is_date_only_column(axis):
                    start = start.astimezone(zone).replace(tzinfo=None)
                    previous_start = previous_start.astimezone(zone).replace(
                        tzinfo=None
                    )
            elif self.offset:
                hour_offset = timedelta(
                    hours=get_effective_hours_offset(
                        self.db_engine_spec,
                        axis_col.type if axis_col else None,
                        self.offset,
                        db_extra=self.db_extra,
                        python_date_format=resolve_python_date_format(
                            axis_col.column_name,
                            axis_col.python_date_format,
                            self.db_extra,
                        )
                        if axis_col
                        else None,
                    )
                )
                start += hour_offset
                previous_start += hour_offset
        calendar_months: dict[str, int] = {
            TimeGrain.MONTH: 1,
            TimeGrain.QUARTER: 3,
            TimeGrain.QUARTER_YEAR: 3,
            TimeGrain.YEAR: 12,
        }
        if months := calendar_months.get(grain):
            midpoint_delta = (start - previous_start) / 2
            start += midpoint_delta
            previous_start += midpoint_delta
            current_month = start.year * 12 + (start.month - 1) // months * months
            previous_month = (
                previous_start.year * 12 + (previous_start.month - 1) // months * months
            )
            return f"{current_month - previous_month} months ago"
        if grain in (
            TimeGrain.WEEK,
            TimeGrain.WEEK_STARTING_MONDAY,
            TimeGrain.WEEK_ENDING_SUNDAY,
            TimeGrain.WEEK_STARTING_SUNDAY,
            TimeGrain.WEEK_ENDING_SATURDAY,
        ):
            week_start = (
                6
                if grain
                in (TimeGrain.WEEK_STARTING_SUNDAY, TimeGrain.WEEK_ENDING_SATURDAY)
                else 0
            )
            if grain == TimeGrain.WEEK and sql_buckets is not None:
                valid_buckets = sql_buckets.values.dropna()
                if len(valid_buckets) and isinstance(valid_buckets[0], datetime):
                    week_start = valid_buckets[0].weekday()
            current_week = start.date() - timedelta(
                days=(start.weekday() - week_start) % 7
            )
            previous_week = previous_start.date() - timedelta(
                days=(previous_start.weekday() - week_start) % 7
            )
            return f"{(current_week - previous_week).days} days ago"
        try:
            width = (
                pd.Timedelta(minutes=30)
                if grain == TimeGrain.HALF_HOUR
                else pd.Timedelta(grain)
            )
            current_bucket = pd.Timestamp(start).floor(width)
            previous_bucket = pd.Timestamp(previous_start).floor(width)
            if zone is not None and local_buckets and is_hour_or_less(grain):
                # As ``_elapsed_offset`` moves the labels.
                current_bucket = to_instant(current_bucket, zone)
                previous_bucket = to_instant(previous_bucket, zone)
            seconds = (current_bucket - previous_bucket).total_seconds()
        except ValueError:
            seconds = (start - previous_start).total_seconds()
        return f"{int(seconds)} seconds ago"

    def _inherit_time_bounds(
        self,
        start: datetime,
        end: datetime,
        time_col: Optional["TableColumn"] = None,
    ) -> tuple[datetime, datetime]:
        """Resolve explicit inherited periods in the SQL filter's coordinate frame."""
        if start.utcoffset() is None and end.utcoffset() is None:
            return start, end
        if time_col is None:
            main_column = getattr(self, "main_dttm_col", None)
            time_col = next(
                (col for col in self.columns if col.column_name == main_column),
                next((col for col in self.columns if col.is_dttm), None),
            )
        sql_start, sql_end = self.adjust_time_bounds(start, end, time_col)
        # Both inputs are enclosed. UTC tags prevent naive dataset settings from
        # being applied a second time to the shifted comparison window.
        return (
            cast(datetime, sql_start).replace(tzinfo=timezone.utc),
            cast(datetime, sql_end).replace(tzinfo=timezone.utc),
        )

    def get_offset_custom_or_inherit(
        self,
        offset: str,
        outer_from_dttm: datetime,
        outer_to_dttm: datetime,
    ) -> str:
        return get_offset_custom_or_inherit(
            offset, outer_from_dttm, outer_to_dttm, get_zone_from_datasource(self)
        )

    def _get_temporal_column_for_filter(  # noqa: C901
        self, query_object: QueryObject, x_axis_label: str | None
    ) -> str | None:
        """
        Helper method to reliably determine the temporal column for filtering.

        This method tries multiple strategies to find the correct temporal column:
        1. Use the column from existing TEMPORAL_RANGE filter
        2. Use explicitly set granularity
        3. Use x_axis_label if it exists

        :param query_object: The query object
        :param x_axis_label: The x-axis label from the query
        :return: The name of the temporal column, or None if not found
        """
        # Strategy 1: Use the column from existing TEMPORAL_RANGE filter
        if query_object.filter:
            for flt in query_object.filter:
                if flt.get("op") == FilterOperator.TEMPORAL_RANGE:
                    col = flt.get("col")
                    if isinstance(col, str):
                        return col
                    elif isinstance(col, dict) and col.get("sqlExpression"):
                        return str(col.get("label") or col.get("sqlExpression"))

        # Strategy 2: Use explicitly set granularity
        if query_object.granularity:
            return query_object.granularity

        # Strategy 3: Use x_axis_label if it exists
        if x_axis_label:
            return x_axis_label

        return None

    def _process_date_range_offset(
        self,
        offset_df: pd.DataFrame,
        join_keys: list[str],
        x_axis_label: str | None = None,
        x_axis_is_temporal: bool = False,
    ) -> tuple[pd.DataFrame, list[str]]:
        """Process date range offset data and return modified DataFrame and keys."""
        temporal_cols = ["ds", "__timestamp", "dttm"]
        if (
            x_axis_label in join_keys
            and x_axis_label in offset_df
            and (
                x_axis_is_temporal
                or dataframe_utils.is_datetime_series(offset_df[x_axis_label])
            )
        ):
            temporal_cols.append(cast(str, x_axis_label))
        non_temporal_join_keys = [key for key in join_keys if key not in temporal_cols]
        metric_columns = [
            col
            for col in offset_df.columns
            if col not in temporal_cols and col not in non_temporal_join_keys
        ]

        if non_temporal_join_keys:
            # The offset window spans many rows per series, so total it per series
            # to keep a single comparison value for each row of the main frame.
            if metric_columns:
                offset_df = offset_df.groupby(
                    non_temporal_join_keys, as_index=False, dropna=False
                ).agg(
                    {
                        col: (
                            (lambda values: values.sum(min_count=1))
                            if pd.api.types.is_numeric_dtype(offset_df[col])
                            else "first"
                        )
                        for col in metric_columns
                    }
                )
            return offset_df, non_temporal_join_keys

        if metric_columns:
            aggregated_values = {}
            for col in metric_columns:
                if pd.api.types.is_numeric_dtype(offset_df[col]):
                    aggregated_values[col] = offset_df[col].sum()
                else:
                    aggregated_values[col] = (
                        offset_df[col].iloc[0] if not offset_df.empty else None
                    )

            offset_df = pd.DataFrame([aggregated_values])

        return offset_df, []

    def _apply_cleanup_logic(
        self,
        df: pd.DataFrame,
        offset: str,
        time_grain: str | None,
        join_keys: list[str],
        is_date_range_offset: bool,
    ) -> pd.DataFrame:
        """Apply appropriate cleanup logic based on offset type."""
        if time_grain and not is_date_range_offset:
            if join_keys:
                col = df.pop(join_keys[0])
                df.insert(0, col.name, col)

            df.drop(
                list(df.filter(regex=f"{OFFSET_JOIN_COLUMN_SUFFIX}|{R_SUFFIX}")),
                axis=1,
                inplace=True,
            )
        elif is_date_range_offset:
            df.drop(
                list(df.filter(regex=f"{R_SUFFIX}")),
                axis=1,
                inplace=True,
            )
        else:
            df.drop(
                list(df.filter(regex=f"{OFFSET_JOIN_COLUMN_SUFFIX}|{R_SUFFIX}")),
                axis=1,
                inplace=True,
            )

        return df

    def _determine_join_keys(
        self,
        df: pd.DataFrame,
        offset_df: pd.DataFrame,
        offset: str,
        time_grain: str | None,
        join_keys: list[str],
        is_date_range_offset: bool,
        join_column_producer: Any,
        x_axis_label: str | None = None,
        x_axis_is_temporal: bool = False,
        x_axis_datetime_format: str | None = None,
        resolved_week_offset: DateOffset | None = None,
    ) -> tuple[pd.DataFrame, list[str]]:
        """Determine appropriate join keys and modify DataFrames if needed."""
        if time_grain and not is_date_range_offset:
            # When there are no join keys (e.g., totals query with columns=[]),
            # check if the first column is a datetime before attempting to use it
            # for join column generation. If it's not a datetime (e.g., only metric
            # columns exist), fall back to empty join keys which will trigger the
            # __temp_join_key__ mechanism in _perform_join.
            if not join_keys and len(df.columns) > 0:
                first_col_dtype = df.iloc[:, 0].dtype
                if not pd.api.types.is_datetime64_any_dtype(first_col_dtype):
                    return offset_df, []

            column_name = OFFSET_JOIN_COLUMN_SUFFIX + offset

            # Add offset join columns for relative time offsets
            self.add_offset_join_column(
                df,
                column_name,
                time_grain,
                offset,
                join_column_producer,
                resolved_week_offset,
            )
            self.add_offset_join_column(
                offset_df, column_name, time_grain, None, join_column_producer
            )
            return offset_df, [column_name, *join_keys[1:]]

        elif is_date_range_offset:
            return self._process_date_range_offset(
                offset_df, join_keys, x_axis_label, x_axis_is_temporal
            )

        else:
            return self._align_offset_without_time_grain(
                df,
                offset_df,
                offset,
                join_keys,
                x_axis_label,
                x_axis_is_temporal,
                x_axis_datetime_format,
            )

    def _align_offset_without_time_grain(
        self,
        df: pd.DataFrame,
        offset_df: pd.DataFrame,
        offset: str,
        join_keys: list[str],
        x_axis_label: str | None = None,
        x_axis_is_temporal: bool = False,
        x_axis_datetime_format: str | None = None,
    ) -> tuple[pd.DataFrame, list[str]]:
        """
        Determine join keys for a relative offset when no time grain is set.

        Without a time grain there is no truncated join column, but the two
        series can still be aligned exactly: shifting the main series'
        timestamps by the offset delta lands them on the offset series' raw
        timestamps (normalize_time_delta returns a negative delta for "... ago"
        offsets). Timestamps without an exact counterpart in the offset series
        produce nulls, mirroring the grain-based join, and null timestamps in
        the two series join to each other (both stringify to "NaT"). When
        there is no temporal join key the original join keys are used as-is.

        The shift is computed on wall-clock time, with any timezone dropped for
        the duration of the alignment. The offset query's own time range was
        shifted the same way -- ``get_past_or_future`` reads naive timestamps
        -- so the rows it returns carry the source wall clock, and matching on
        it is what aligns the two series. Re-localizing the result would only
        reintroduce the DST edge cases that wall-clock arithmetic sidesteps:
        shifting onto a skipped or repeated local hour raises out of pandas. A
        single reading of a repeated hour aligns by wall clock. Distinct raw
        values that normalize to the same working key are rejected because
        they would fan out the merge; the error identifies a daylight-saving
        fold when their UTC offsets differ.

        A string-backed x-axis is parsed only when its physical dataset column
        declares temporal metadata. Its configured datetime format is applied
        to working join values without changing the displayed columns.

        Month, quarter, and year offsets shift via ``DateOffset``, which clamps
        to a valid calendar day (e.g. Mar 29, 30, and 31 all shift back one
        month to Feb 28), so on daily/irregular data several end-of-month rows
        can align to the same offset timestamp. This mirrors the inherent
        ambiguity of "the same day N months ago" without a time grain to
        truncate against.
        """
        # Prefer the query's temporal x-axis when it is a join key; otherwise
        # use the first datetime join key.
        candidate_keys = sorted(join_keys, key=lambda key: key != x_axis_label)
        temporal_join_key = next(
            (
                key
                for key in candidate_keys
                if key in df.columns
                and key in offset_df.columns
                and (
                    pd.api.types.is_datetime64_any_dtype(df[key])
                    or (key == x_axis_label and x_axis_is_temporal)
                )
            ),
            None,
        )
        if not temporal_join_key:
            return offset_df, join_keys

        source_values = df[temporal_join_key]
        offset_values = offset_df[temporal_join_key]
        raw_offset_values = offset_values.copy()
        remaining_keys = [key for key in join_keys if key != temporal_join_key]
        raw_duplicate_mask = offset_df.duplicated(
            subset=[temporal_join_key, *remaining_keys], keep=False
        )
        if x_axis_is_temporal and (
            not pd.api.types.is_datetime64_any_dtype(source_values)
            or not pd.api.types.is_datetime64_any_dtype(offset_values)
        ):
            if x_axis_datetime_format is None and any(
                pd.api.types.is_numeric_dtype(values) and values.notna().any()
                for values in (source_values, offset_values)
            ):
                # A numeric temporal axis without a declared format cannot be
                # interpreted, so retain the pre-alignment raw-key join.
                return offset_df, join_keys
            source_values = _coerce_temporal_join_series(
                source_values,
                temporal_join_key,
                x_axis_datetime_format,
            )
            offset_values = _coerce_temporal_join_series(
                offset_values,
                temporal_join_key,
                x_axis_datetime_format,
            )

        source = _as_wall_clock(source_values)

        try:
            delta: DateOffset | None = DateOffset(**normalize_time_delta(offset))
        except (ValueError, TimeDeltaAmbiguousError):
            delta = None

        column_name = OFFSET_JOIN_COLUMN_SUFFIX + offset
        if elapsed := _elapsed_offset(self, offset, None):
            shifted = source.map(lambda value: elapsed(value, 1))
        else:
            zone = get_zone_from_datasource(self)
            shifted = _shift_grainless_temporal_source(source, offset, delta, zone)
            if zone is not None:
                shifted = _move_past_clock_gaps(
                    shifted, _as_wall_clock(offset_values), zone
                )

        # Join on string values so that mismatched key dtypes (e.g. an empty
        # offset series materializes its join keys as NaN floats) cannot break
        # the merge.
        df[column_name] = shifted.map(str)
        offset_df[column_name] = _as_wall_clock(offset_values).map(str)

        actual_join_keys = [column_name, *remaining_keys]
        normalized_duplicate_mask = offset_df.duplicated(
            subset=actual_join_keys, keep=False
        )
        introduced_duplicate_mask = normalized_duplicate_mask & ~raw_duplicate_mask
        if introduced_duplicate_mask.any():
            if _has_multiple_utc_offsets(raw_offset_values[normalized_duplicate_mask]):
                message = _(
                    "Unable to align time comparison because the offset series "
                    "contains an ambiguous daylight-saving fold for the same "
                    "dimensions and local time. Add a Time Grain or filter the "
                    "source to one UTC offset."
                )
            else:
                message = _(
                    "Unable to align time comparison because the temporal axis "
                    "contains distinct values that normalize to the same instant "
                    "for the same dimensions. Standardize the source values or "
                    "add a Time Grain."
                )
            raise QueryObjectValidationError(message)
        return offset_df, actual_join_keys

    def _perform_join(
        self,
        df: pd.DataFrame,
        offset_df: pd.DataFrame,
        actual_join_keys: list[str],
        how: Literal["left", "right", "inner", "outer"] = "left",
    ) -> pd.DataFrame:
        """Perform the appropriate join operation."""
        if actual_join_keys:
            return dataframe_utils.left_join_df(
                left_df=df,
                right_df=offset_df,
                join_keys=actual_join_keys,
                rsuffix=R_SUFFIX,
                how=how,
            )
        else:
            temp_key = "__temp_join_key__"
            df[temp_key] = 1
            offset_df[temp_key] = 1

            result_df = dataframe_utils.left_join_df(
                left_df=df,
                right_df=offset_df,
                join_keys=[temp_key],
                rsuffix=R_SUFFIX,
                how=how,
            )

            # Remove temporary join keys
            result_df.drop(columns=[temp_key], inplace=True, errors="ignore")
            result_df.drop(
                columns=[f"{temp_key}{R_SUFFIX}"], inplace=True, errors="ignore"
            )
            return result_df

    def join_offset_dfs(
        self,
        df: pd.DataFrame,
        offset_dfs: dict[str, pd.DataFrame],
        time_grain: str | None,
        join_keys: list[str],
        full_range: bool = False,
        x_axis_label: str | None = None,
        x_axis_is_temporal: bool = False,
        x_axis_datetime_format: str | None = None,
        alignment_offsets: dict[str, str] | None = None,
    ) -> pd.DataFrame:
        """
        Join offset DataFrames with the main DataFrame.

        :param df: The main DataFrame.
        :param offset_dfs: A list of offset DataFrames.
        :param time_grain: The time grain used to calculate the temporal join key.
        :param join_keys: The keys to join on.
        :param full_range: When True, time-shifted (offset) series keep their full
            time range instead of being truncated to the main series' range. This
            uses an outer join so offset-only rows (e.g. the rest of a prior day when
            the current day is still in progress) are preserved.
        :param x_axis_label: The query's temporal x-axis label, used to pick the
            temporal join key when no time grain is set.
        :param x_axis_is_temporal: Whether physical-column metadata declares the
            x-axis temporal.
        :param x_axis_datetime_format: The physical x-axis column's configured
            Python datetime format.
        :param alignment_offsets: Bucket shifts that differ from SQL window durations.
        """
        join_column_producer = app.config["TIME_GRAIN_JOIN_COLUMN_PRODUCERS"].get(
            time_grain
        )
        original_columns = list(df.columns)

        # Resolve SQL-coordinate comparisons before display-clock comparisons so
        # an ordinary offset never changes coordinates merely because inherit is used.
        sql_bucket_offsets = {
            offset
            for offset in offset_dfs
            if not join_column_producer
            and join_keys
            and (
                (alignment_offsets and offset in alignment_offsets)
                or (
                    time_grain == TimeGrain.DAY
                    and df.attrs.get("_sql_time_columns")
                    and not self.is_valid_date_range(offset)
                )
            )
        }
        ordered_offsets = sorted(
            offset_dfs, key=lambda offset: offset not in sql_bucket_offsets
        )
        for offset in ordered_offsets:
            offset_df = offset_dfs[offset]
            display_metadata = df.attrs.get("_sql_time_columns", {})
            use_sql_buckets = offset in sql_bucket_offsets
            offset = (alignment_offsets or {}).get(offset, offset)
            is_date_range_offset = self.is_valid_date_range(
                offset
            ) and feature_flag_manager.is_feature_enabled(
                "DATE_RANGE_TIMESHIFTS_ENABLED"
            )

            # Resolved once per offset, from the main series, and reused for
            # both the join column and (if needed) the full-range coalesce
            # below so the two cannot drift apart. Skipped entirely when a
            # custom join_column_producer is configured: that path bypasses
            # all built-in offset parsing (including normalize_time_delta),
            # so resolving here could raise on an offset the producer itself
            # never needs to parse.
            resolved_week_offset = (
                None
                if join_column_producer
                else self._resolve_week_grain_offset(df, time_grain, offset)
            )

            if use_sql_buckets:
                df = self._inherit_join_frame(df)
                offset_df = self._inherit_join_frame(offset_df)
            offset_df, actual_join_keys = self._determine_join_keys(
                df,
                offset_df,
                offset,
                time_grain,
                join_keys,
                is_date_range_offset,
                join_column_producer,
                x_axis_label,
                x_axis_is_temporal,
                x_axis_datetime_format,
                resolved_week_offset,
            )

            # The full-range option is only meaningful for relative offsets aligned
            # on a temporal join column (time_grain set). Date-range offsets and the
            # grain-less path keep the existing left-join behavior. An empty offset
            # result is replaced by a one-row all-NaN placeholder in
            # processing_time_offsets, so it is detected by its join key, not .empty.
            use_outer_join = (
                full_range
                and bool(time_grain)
                and not is_date_range_offset
                and bool(join_keys)
                and bool(offset_df[join_keys[0]].notna().any())
            )
            how: Literal["left", "outer"] = "outer" if use_outer_join else "left"

            df = self._perform_join(df, offset_df, actual_join_keys, how=how)

            if use_outer_join:
                df = self._coalesce_offset_index(
                    df, offset, join_keys, resolved_week_offset, time_grain
                )

            if use_sql_buckets:
                df = self._restore_inherit_display(df, display_metadata)

            df = self._apply_cleanup_logic(
                df, offset, time_grain, join_keys, is_date_range_offset
            )

            if not time_grain or is_date_range_offset:
                # The grain-less and date-range joins index on the non-temporal
                # join keys, which reset_index moves to the front; restore the
                # original column order so the next offset's join column is still
                # built from the time column.
                df = df[
                    [col for col in original_columns if col in df.columns]
                    + [col for col in df.columns if col not in original_columns]
                ]

            if not use_sql_buckets and display_metadata:
                df.attrs["_sql_time_columns"] = display_metadata

        column_order = list(
            dict.fromkeys(
                original_columns
                + [column for frame in offset_dfs.values() for column in frame.columns]
                + list(df.columns)
            )
        )
        column_order = [column for column in column_order if column in df.columns]
        if list(df.columns) != column_order:
            df = df[column_order]
        return df

    def _sql_bucket_axis_columns(
        self,
        query_object: QueryObject,
        dataset_timezone: str | None,
        shifted_labels: set[str],
    ) -> list[DateColumn]:
        """Resolve grained SQL axes using their source expression and result label."""
        columns = []
        for axis in get_base_axis_columns(query_object.columns):
            if not isinstance(axis, dict) or not axis.get("timeGrain"):
                continue
            label = get_column_name(axis)
            source = axis["sqlExpression"].strip()
            metadata = _get_temporal_physical_column_metadata(self, source)
            if not metadata.is_temporal and label not in shifted_labels:
                continue
            columns.append(
                DateColumn(
                    col_label=label,
                    timestamp_format=metadata.python_date_format,
                    offset=0 if label in shifted_labels else self.offset,
                    time_shift=query_object.time_shift,
                    # A label in the set was already localized in SQL, so
                    # relabelling it would apply the zone twice.
                    timezone=None if label in shifted_labels else dataset_timezone,
                    date_only=bool(dataset_timezone)
                    and label not in shifted_labels
                    and self._is_date_only_column(source),
                )
            )
        return columns

    @staticmethod
    def _retain_sql_time_columns(
        df: pd.DataFrame,
        columns: list[DateColumn],
        shifted_labels: set[str],
        *,
        format_map: dict[str, str] | None = None,
    ) -> None:
        """Retain SQL bucket identities before applying dataset display settings."""
        retained = {}
        for date_column in columns:
            name = date_column.col_label
            if name not in df:
                continue
            raw = df[[name]].copy()
            normalize_dttm_col(
                raw,
                (
                    DateColumn(
                        col_label=name,
                        timestamp_format=date_column.timestamp_format,
                    ),
                ),
                format_map=format_map,
            )
            retained[name] = _SqlTimeColumn(
                values=pd.Index(raw[name], copy=True),
                index=df.index.copy(deep=True),
                display=dataclasses.replace(date_column, timestamp_format=None),
                shifted_in_sql=name in shifted_labels,
            )
        df.attrs["_sql_time_columns"] = retained

    @staticmethod
    def _inherit_join_frame(frame: pd.DataFrame) -> pd.DataFrame:
        """Recover retained SQL buckets without inferring display-time DST folds."""
        result = frame.copy()
        metadata = frame.attrs.get("_sql_time_columns", {})
        for name, bucket in metadata.items():
            if name in result:
                result[name] = pd.Series(bucket.values, index=bucket.index).reindex(
                    frame.index
                )
        result.attrs = {}
        return result

    @staticmethod
    def _restore_inherit_display(
        frame: pd.DataFrame, metadata: dict[str, _SqlTimeColumn]
    ) -> pd.DataFrame:
        """Render coalesced UTC buckets with the query results' display settings."""
        retained = {}
        for name, bucket in metadata.items():
            if name not in frame:
                continue
            retained[name] = dataclasses.replace(
                bucket,
                values=pd.Index(frame[name], copy=True),
                index=frame.index.copy(deep=True),
            )
            normalize_dttm_col(frame, (bucket.display,))
        frame.attrs["_sql_time_columns"] = retained
        return frame

    def _coalesce_offset_index(
        self,
        df: pd.DataFrame,
        offset: str,
        join_keys: list[str],
        resolved_week_offset: DateOffset | None = None,
        time_grain: str | None = None,
    ) -> pd.DataFrame:
        """
        Rebuild the temporal x-axis after an outer join with an offset DataFrame.

        Offset-only rows (those with no matching row in the main series) have a null
        x-axis value because the join happens on the normalized offset join column,
        not the raw temporal column. Their real timestamp lives in the suffixed
        right-hand column, expressed in the offset's own time range (e.g. "yesterday
        15:00"). Shifting it forward by the offset places it on the main series'
        axis (e.g. "today 15:00") so the comparison line spans the full period.

        Under a Week grain, ``resolved_week_offset`` is the same whole-week shift
        used to build the join column (see ``_resolve_week_grain_offset``); reusing
        it here instead of the raw calendar offset keeps this reconstructed axis
        value aligned to the same weekday the join matched on.
        """
        x_axis = join_keys[0]
        offset_x_axis = f"{x_axis}{R_SUFFIX}"
        if x_axis not in df.columns or offset_x_axis not in df.columns:
            return df

        if elapsed := _elapsed_offset(self, offset, time_grain):
            shifted = df[offset_x_axis].map(lambda value: elapsed(value, -1))
            df[x_axis] = df[x_axis].fillna(shifted)
            return df
        if resolved_week_offset is not None:
            forward_shift = resolved_week_offset
        else:
            # normalize_time_delta returns a negative delta for "... ago"
            # offsets, so subtracting it shifts the historical timestamp
            # forward onto the main axis.
            try:
                forward_shift = DateOffset(**normalize_time_delta(offset))
            except (ValueError, TimeDeltaAmbiguousError):
                return df

        shifted = df[offset_x_axis] - forward_shift
        df[x_axis] = df[x_axis].fillna(shifted)
        return df

    @staticmethod
    def _resolve_week_grain_offset(
        df: pd.DataFrame,
        time_grain: str | None,
        time_offset: str | None,
    ) -> DateOffset | None:
        """
        Resolve a relative time offset applied under a Week grain to a single
        whole-week ``DateOffset`` shared by every row of ``df``.

        A calendar month/quarter/year is not a whole number of weeks, so
        applying the raw calendar shift independently to each row rounds to a
        different number of weeks depending on how many leap days or
        month-length differences happen to fall inside that particular row's
        span. Two main-series rows exactly one grain apart can then round to
        *different* whole-week counts, colliding onto the same shifted date
        (or skipping one). Resolving the shift once, from a single reference
        date, and reusing that constant for every row keeps rows exactly as
        many whole weeks apart as they started -- matching the offset
        series' own real week-start dates, which are always aligned to the
        grain's weekday.

        Returns ``None`` when the offset does not apply (no offset, a date
        range, or a non-Week grain), in which case callers fall back to the
        original per-call calendar-offset behavior.
        """
        if (
            not time_grain
            or time_grain not in WEEK_GRAINS
            or not time_offset
            or ExploreMixin.is_valid_date_range_static(time_offset)
            or df.empty
        ):
            return None

        reference_column = df.iloc[:, 0]
        reference_values = reference_column[
            reference_column.apply(
                lambda value: hasattr(value, "strftime") and pd.notna(value)
            )
        ]
        if reference_values.empty:
            return None

        # The reference must be picked by value, not row position: two rows
        # exactly one grain apart can shift by calendar spans that differ by
        # up to a whole week (depending on how many leap days fall inside
        # each row's own span), so whichever row happened to land first
        # would make the resolved constant depend on DataFrame row order.
        # The minimum is deterministic for a given set of dates regardless
        # of ordering.
        reference = reference_values.min()
        calendar_offset = DateOffset(**normalize_time_delta(time_offset))
        calendar_shifted = reference + calendar_offset
        # Timedelta.days floors toward negative infinity, which would round
        # e.g. an 83-hour ("< half a week") shift down to a full week instead
        # of zero; dividing by a one-day Timedelta keeps the exact fraction.
        exact_days = (calendar_shifted - reference) / Timedelta(days=1)
        weeks = round(exact_days / 7)
        if abs(exact_days) < 7:
            # A sub-week offset (e.g. "3 days ago", "5 days ago") is not the
            # weekday-drift case this resolution exists to fix -- it does not
            # touch a calendar unit wider than a week, so per-row rounding
            # cannot disagree between rows. Checking ``weeks == 0`` here is
            # not enough: ``round()`` rounds to the nearest whole week rather
            # than toward zero, so a 4-6 day offset already rounds to a
            # nonzero week count (e.g. ``round(-5 / 7) == -1``) and would
            # slip past that guard. Comparing the exact day count against a
            # full week instead catches every sub-week offset. Returning a
            # whole-week DateOffset here would override the raw per-row
            # calendar shift, leaving every row shifted by the wrong number
            # of days instead of the offset actually requested. Returning
            # None restores that raw per-row behavior.
            return None
        return DateOffset(days=weeks * 7)

    def add_offset_join_column(
        self,
        df: pd.DataFrame,
        name: str,
        time_grain: str,
        time_offset: str | None = None,
        join_column_producer: Any = None,
        resolved_week_offset: DateOffset | None = None,
    ) -> None:
        """
        Adds an offset join column to the provided DataFrame.

        The function modifies the DataFrame in-place.

        :param df: pandas DataFrame to which the offset join column will be added.
        :param name: The name of the new column to be added.
        :param time_grain: The time grain used to calculate the new column.
        :param time_offset: The time offset used to calculate the new column.
        :param join_column_producer: A function to generate the join column.
        :param resolved_week_offset: Under a Week grain, the single whole-week
            ``DateOffset`` to apply to every row (see
            ``_resolve_week_grain_offset``). Computed from ``df`` when not
            supplied, so callers that already resolved it for this same
            ``df`` and ``time_offset`` (e.g. to also reuse it in
            ``_coalesce_offset_index``) can pass it through instead of
            recomputing it.
        """
        if join_column_producer:
            df[name] = df.apply(lambda row: join_column_producer(row, 0), axis=1)
        elif elapsed := _elapsed_offset(self, time_offset, time_grain):
            df[name] = df.apply(lambda row: str(elapsed(row.iloc[0], 1)), axis=1)
        else:
            if resolved_week_offset is None:
                resolved_week_offset = self._resolve_week_grain_offset(
                    df, time_grain, time_offset
                )
            df[name] = df.apply(
                lambda row: self.generate_join_column(
                    row, 0, time_grain, time_offset, resolved_week_offset
                ),
                axis=1,
            )

    @staticmethod
    def _week_join_key(value: Any, time_grain: str) -> str:
        """
        Return the week join key for ``value`` under a Week grain.

        The key is formatted from the value's grain bucket date, not the
        value itself. ``%U``/``%W`` number the days before the year's
        first Sunday/Monday as week 00 of the new year, but those days
        belong to the previous year's last bucket (for week-starting
        grains) or the new year's first bucket (for week-ending grains,
        via the trailing Dec 29-31 days). Keying a shifted date directly
        therefore produces a week-00 key that no bucket row ever carries,
        and the year-boundary comparison value silently joins to nothing.
        Bucket-aligned values are their own bucket date, so this only
        changes keys in those boundary windows. The bucket step is done
        on the wall-clock value so tz-aware timestamps key by calendar
        day across DST transitions.
        """
        if time_grain == TimeGrain.WEEK_STARTING_SUNDAY:
            fmt, delta = "%Y-W%U", -((value.weekday() - 6) % 7)
        elif time_grain == TimeGrain.WEEK_ENDING_SATURDAY:
            fmt, delta = "%Y-W%U", (5 - value.weekday()) % 7
        elif time_grain == TimeGrain.WEEK_ENDING_SUNDAY:
            fmt, delta = "%Y-W%W", (6 - value.weekday()) % 7
        else:  # WEEK and WEEK_STARTING_MONDAY
            fmt, delta = "%Y-W%W", -value.weekday()

        # Bucket arithmetic must be wall-clock: on tz-aware values a
        # timedelta counts 24-hour periods rather than calendar days, so
        # a week containing a DST change lands an hour short and keys
        # into the previous week.
        naive = value.replace(tzinfo=None) if getattr(value, "tzinfo", None) else value
        try:
            bucket = naive + timedelta(days=delta)
        except (OverflowError, ValueError):
            # Bucket date is outside the representable range (e.g. the
            # first days of year 1); keep the direct key for those values.
            bucket = value
        return bucket.strftime(fmt)

    @staticmethod
    def generate_join_column(
        row: pd.Series,
        column_index: int,
        time_grain: str,
        time_offset: str | None = None,
        resolved_week_offset: DateOffset | None = None,
    ) -> str:
        value = row.iloc[column_index]

        if hasattr(value, "strftime"):
            if time_offset and not ExploreMixin.is_valid_date_range_static(time_offset):
                if resolved_week_offset is not None:
                    value = value + resolved_week_offset
                else:
                    value = value + DateOffset(**normalize_time_delta(time_offset))

            if time_grain in WEEK_GRAINS:
                return ExploreMixin._week_join_key(value, time_grain)

            if time_grain == TimeGrain.MONTH:
                return value.strftime("%Y-%m")

            if time_grain == TimeGrain.QUARTER:
                return value.strftime("%Y-Q") + str(value.quarter)

            if time_grain == TimeGrain.YEAR:
                return value.strftime("%Y")

            if time_grain == TimeGrain.DAY and pd.notna(value):
                return value.strftime("%Y-%m-%d")

        return str(value)

    @staticmethod
    def is_valid_date_range_static(date_range: str) -> bool:
        """Static version of is_valid_date_range for use in static methods"""
        return is_valid_date_range(date_range)

    def get_rendered_sql(
        self,
        template_processor: Optional[BaseTemplateProcessor] = None,
    ) -> str:
        """
        Render sql with template engine (Jinja).
        """
        if not self.sql:
            return ""

        sql = self.sql.strip("\t\r\n; ")
        if template_processor:
            try:
                sql = template_processor.process_template(sql)
            except UndefinedError as ex:
                # Raised when a template references an undefined value, e.g.
                # indexing into an empty list returned by `filter_values()`
                # when no dashboard filter is active for that column.
                raise QueryObjectValidationError(
                    _(
                        "Virtual dataset template error: %(msg)s",
                        msg=str(ex),
                    )
                ) from ex
            except (
                TemplateError,
                SupersetSyntaxErrorException,
                SupersetTemplateException,
            ) as ex:
                if isinstance(ex, TemplateError):
                    error_msg = ex.message
                elif isinstance(ex, SupersetSyntaxErrorException):
                    error_msg = str(ex.errors[0].message if ex.errors else ex)
                else:  # SupersetTemplateException
                    error_msg = str(ex)

                raise QueryObjectValidationError(
                    _(
                        "Error while rendering virtual dataset query: %(msg)s",
                        msg=error_msg,
                    )
                ) from ex
            except TypeError as ex:
                # Raised when a Python builtin invoked from within the template
                # receives an unexpected type, e.g. `"','".join(filter_values(...))`
                # where `filter_values()` returns non-string values (numeric filter
                # values) and `str.join` fails with "expected str instance, int
                # found". These are not TemplateError/UndefinedError, so they would
                # otherwise escape as an unhandled 500.
                raise QueryObjectValidationError(
                    _(
                        "Error while rendering virtual dataset query: %(msg)s",
                        msg=str(ex),
                    )
                ) from ex

        script = SQLScript(sql, engine=self.db_engine_spec.engine)
        if len(script.statements) > 1:
            raise QueryObjectValidationError(
                _("Virtual dataset query cannot consist of multiple statements")
            )

        if not sql:
            raise QueryObjectValidationError(_("Virtual dataset query cannot be empty"))
        return sql

    def text(self, clause: str) -> TextClause:
        return self.db_engine_spec.get_text_clause(clause)

    def _get_rls_schema(self) -> RLSSchema:
        """
        Resolve RLS tables with the same schema policy as SQL expressions.

        The search path a dataset without a schema is read through is kept on the
        instance, so its cache key and the query itself look each table up on it
        once between them, rather than each connecting to the database.
        """
        key = (self.catalog, self.schema)
        if (cached := getattr(self, "_rls_search_path", None)) and cached[0] == key:
            return cached[1]
        rls_schema = get_rls_schema(
            self.database,
            self.catalog,
            self.schema,
            self.sql or "",
            self.template_params_dict,
        )
        if isinstance(rls_schema, SearchPath):
            self._rls_search_path = (key, rls_schema)
        return rls_schema

    def _get_filter_column(
        self,
        name: str,
        columns_by_name: dict[str, "TableColumn"],
    ) -> Optional["TableColumn"]:
        """Resolve real names before the first matching verbose filter label."""
        col = columns_by_name.get(name)
        if col is not None:
            return col
        return next((col for col in self.columns if col.verbose_name == name), None)

    def _get_adhoc_column_rls_expression(
        self,
        col: AdhocColumn,
        rendered_sql: str,
        render: Callable[[str], str | None],
    ) -> str | None:
        """Query-backed adhoc columns execute their rendered SQL literally."""
        return rendered_sql

    def _get_query_sql_expressions(  # noqa: C901
        self,
        query_obj: QueryObjectDict,
        template_processor: BaseTemplateProcessor,
        granularity: str | None,
        removed_filters: list[str],
        opaque_templates: list[str],
        prequery_objs: list[QueryObjectDict],
    ) -> list[str]:
        """Render SQL-bearing chart fields without building a chart or its prequeries.

        Render each source expression once, matching execution, but through
        ``render_for_discovery`` so no macro runs before the cache lookup. An
        expression that needs a macro is recorded in ``opaque_templates``. An
        adhoc column that resolves to saved metadata also renders that column's
        expression. A series-limit prequery is appended to ``prequery_objs``.
        """
        columns_by_name = {col.column_name: col for col in self.columns}
        columns = {name: col.expression for name, col in columns_by_name.items()}
        metrics = {metric.metric_name: metric.expression for metric in self.metrics}
        selected_columns = query_obj.get("columns") or []
        selected_metrics = query_obj.get("metrics") or []
        adhoc_columns_by_label = {
            col.get("label"): col
            for col in selected_columns
            if utils.is_adhoc_column(col)
        }
        metric_labels = {utils.get_metric_name(metric) for metric in selected_metrics}
        expressions: list[str] = []

        def render(expression: str) -> str | None:
            """Render like execution without running macros; None when opaque."""
            # Only FROM's removals may skip filter columns: execution renders
            # FROM first, so they are a subset of its own and collection can
            # only over-include. Removals made by a chart expression are
            # discarded for the same reason.
            removed = list(removed_filters)
            try:
                return template_processor.render_for_discovery(expression)
            except Exception:  # pylint: disable=broad-except  # noqa: BLE001
                # Opaque (a stubbed macro was used) or invalid: either way the
                # SQL execution produces is unknown here.
                opaque_templates.append(expression)
                return None
            finally:
                removed_filters[:] = removed

        def add_expression(expression: str) -> None:
            """Render source SQL, preserving literal Jinja in its output."""
            if (rendered := render(expression)) is not None:
                expressions.append(rendered)

        def add(value: Any, metric: bool = False) -> None:
            """Resolve stored references in the namespace used by the query sink."""
            if isinstance(value, str):
                references = metrics if metric else columns
                # Saved columns without expressions are quoted identifiers.
                # Unknown selection strings have a separate SQL fallback below.
                if expression := references.get(value):
                    add_expression(expression)
            elif isinstance(value, dict):
                if (sql := value.get("sqlExpression")) and (
                    sql := render(sql)
                ) is not None:
                    if not metric:
                        sql = self._get_adhoc_column_rls_expression(
                            cast(AdhocColumn, value), sql, render
                        )
                    if sql:
                        expressions.append(sql)
                add(value.get("column"))
                add(value.get("column_name"))

        def add_orderby(value: Any) -> None:
            """ORDER BY prefers selected labels before stored metric/column names."""
            if isinstance(value, str):
                if value in metric_labels:
                    # Selected metrics have already been collected.
                    return
                if value in adhoc_columns_by_label:
                    add(adhoc_columns_by_label[value])
                    return
            add(
                value,
                metric=utils.is_adhoc_metric(value)
                or (isinstance(value, str) and value in metrics),
            )

        def add_filter(value: Any) -> None:
            """Filters accept verbose column names before stored metric names."""
            # Execution renders adhoc/metric SQL before checking removal, but
            # delays saved-column SQL until after that check.
            if not isinstance(value, str):
                add(value)
            elif value == utils.DTTM_ALIAS and query_obj.get("is_timeseries", True):
                if value not in removed_filters and granularity not in removed_filters:
                    add(granularity)
            elif (col := self._get_filter_column(value, columns_by_name)) is not None:
                if value not in removed_filters and col.expression:
                    add_expression(col.expression)
            elif value in metrics:
                add(value, metric=True)
            elif value in adhoc_columns_by_label:
                add(adhoc_columns_by_label[value])

        effective_columns = query_obj.get("groupby") or [
            col for col in selected_columns if col != utils.DTTM_ALIAS
        ]
        # ORDER BY metrics can enable grouping even without selected metrics.
        need_groupby = bool(
            query_obj.get("metrics") is not None
            or query_obj.get("groupby")
            or any(
                utils.is_adhoc_metric(cast(Metric, value))
                or (
                    isinstance(value, str)
                    and (
                        value in metric_labels
                        or (value in metrics and value not in adhoc_columns_by_label)
                    )
                )
                for value, _ascending in query_obj.get("orderby") or []
            )
        )
        # Grouped execution labels unknown strings with their rendered SQL.
        rendered_groupby: dict[str, str | None] = {}
        for value in effective_columns:
            if isinstance(value, str) and value not in columns:
                # GROUP BY executes unknown strings as SQL. Detail selections
                # quote them before rendering, unlike saved bare column names.
                if not need_groupby:
                    add_expression(self.database.quote_identifier(value))
                elif (rendered := render(value)) is not None:
                    rendered_groupby[value] = rendered
                    expressions.append(rendered)
            else:
                add(value)
        for metric_value in selected_metrics:
            add(metric_value, metric=True)
        for orderby_value, _ascending in query_obj.get("orderby") or []:
            add_orderby(orderby_value)
        # FROM templates remove filters before execution renders time/filter
        # columns. Discovery runs the request-only filter readers for real, so
        # their removals reach this collector. A macro aborts the render early,
        # recording fewer removals, which only over-includes expressions.
        if self.sql:
            try:
                template_processor.render_for_discovery(self.sql.strip("\t\r\n; "))
            except Exception:  # pylint: disable=broad-except  # noqa: BLE001, S110
                pass
        collect_time_column = query_obj.get("is_timeseries", True) or (
            granularity not in removed_filters
            and utils.DTTM_ALIAS not in removed_filters
        )
        if collect_time_column:
            add(granularity)
        if (
            granularity
            and self.always_filter_main_dttm
            and self.main_dttm_col in self.dttm_cols
            and self.main_dttm_col != granularity
            and self.main_dttm_col not in removed_filters
        ):
            add(self.main_dttm_col)
        for flt in query_obj.get("filter") or []:
            if all(flt.get(key) for key in ("col", "op")):
                add_filter(flt["col"])
        extras = query_obj.get("extras") or {}
        for key in ("where", "having"):
            if extras.get(key):
                add_expression(extras[key])
        if (
            query_obj.get("apply_fetch_values_predicate")
            and self.fetch_values_predicate
        ):
            add_expression(self.fetch_values_predicate)
        series_limit = query_obj.get("series_limit") or (
            query_obj.get("timeseries_limit")
            if query_obj.get("is_timeseries", True)
            else 0
        )
        series_columns = {
            self.db_engine_spec.make_label_compatible(name)
            for name in utils.get_column_names(query_obj.get("series_columns"))
        }

        def get_groupby_label(value: Any) -> str | None:
            """The label grouped execution gives a selection; None when unknown."""
            if not isinstance(value, str) or value in columns or value == granularity:
                return utils.get_column_name(value)
            # Execution labels unknown strings with their processed SQL.
            engine = self.database.backend
            if (rendered := rendered_groupby.get(value)) is None:
                return None
            try:
                sql = f"SELECT {rendered}"
                if SQLStatement(sql, engine).has_subquery():
                    # RLS rewrites the subquery, and so the label, per viewer.
                    return None
                return _unwrap_select_clause(sanitize_clause(sql, engine), engine)
            except Exception:  # pylint: disable=broad-except  # noqa: BLE001
                return None

        def is_series_groupby(value: Any) -> bool:
            label = get_groupby_label(value)
            return (
                label is None
                or self.db_engine_spec.make_label_compatible(label) in series_columns
            )

        has_series_groupby = bool(
            need_groupby
            and effective_columns
            and (
                (query_obj.get("is_timeseries", True) and not series_columns)
                or (
                    series_columns
                    # Without aliases execution names columns by their SQL.
                    and (
                        not self.db_engine_spec.get_allows_alias_in_select(
                            self.database
                        )
                        or any(is_series_groupby(value) for value in effective_columns)
                    )
                )
            )
        )
        if series_limit and has_series_groupby:
            # The join planner builds its own time filter without checking
            # removal. Prequeries rebuild a normal query and honor removal.
            if (
                not collect_time_column
                and self.db_engine_spec.allows_joins
                and self.db_engine_spec.allows_subqueries
                and not self.db_engine_spec.time_groupby_inline
            ):
                add(granularity)
            series_limit_metric = query_obj.get("series_limit_metric") or query_obj.get(
                "timeseries_limit_metric"
            )
            add(series_limit_metric, metric=True)
            if not (
                self.db_engine_spec.allows_joins
                and self.db_engine_spec.allows_subqueries
            ):
                # Execution runs a prequery for the top series, which renders
                # these templates again with its own context (row limit,
                # columns), so collect it as execution builds it.
                prequery_objs.append(
                    {
                        "is_timeseries": False,
                        "row_limit": series_limit,
                        "metrics": selected_metrics,
                        "granularity": granularity,
                        "groupby": query_obj.get("groupby") or [],
                        "filter": query_obj.get("filter") or [],
                        # The series metric is rendered by the main query.
                        "orderby": []
                        if series_limit_metric
                        else query_obj.get("orderby") or [],
                        "extras": extras,
                        # Grouped execution selects ``groupby or columns``
                        # without the timestamp pseudo column.
                        "columns": get_non_base_axis_columns(effective_columns),
                        "order_desc": True,
                    }
                )
        return expressions

    def _get_cache_key_template_processor(
        self, query_obj: QueryObjectDict, removed_filters: list[str]
    ) -> BaseTemplateProcessor:
        """Build a template processor with the chart query's execution context."""
        extras = query_obj.get("extras") or {}
        granularity = query_obj.get("granularity")
        if granularity is not None and granularity not in self.dttm_cols:
            granularity = self.main_dttm_col
        template_kwargs = {
            key: query_obj.get(key)
            for key in (
                "columns",
                "groupby",
                "metrics",
                "row_limit",
                "row_offset",
                "filter",
            )
        }
        template_kwargs.update(
            time_column=granularity,
            time_grain=extras.get("time_grain_sqla"),
            table_columns=[col.column_name for col in self.columns],
        )
        template_kwargs.update(self.template_params_dict)
        template_kwargs.update(removed_filters=removed_filters, applied_filters=[])
        return self.get_template_processor(**template_kwargs)

    def _get_query_rls_cache_keys(
        self,
        query_obj: QueryObjectDict,
        default_schema: str | None = None,
        resolve_catalog: Callable[[], str | None] | None = None,
        resolve_schema: Callable[[], RLSSchema] | None = None,
        template_processor: BaseTemplateProcessor | None = None,
    ) -> list[str]:
        """Collect expression-only RLS rules without building or executing SQL.

        Only subquery expressions need table discovery. Reuse the
        datasource SQL's resolved schema, or resolve it once for physical datasets.
        Do not exclude the dataset's own id: an independent expression subquery is
        not constrained by the outer query's RLS.

        Expressions render with the chart query's template context, unless the
        caller passes the ``template_processor`` its own query renders them with.
        """
        from superset.utils.rls import (
            _get_cache_identity,
            collect_rls_predicates_for_sql,
        )

        if not query_obj or not is_feature_enabled("ALLOW_ADHOC_SUBQUERY"):
            return []
        resolve_catalog = resolve_catalog or cache(self.database.get_default_catalog)
        resolve_schema = resolve_schema or cache(self._get_rls_schema)
        granularity = query_obj.get("granularity")
        if granularity is not None and granularity not in self.dttm_cols:
            granularity = self.main_dttm_col
        removed_filters: list[str] = []
        if template_processor is None:
            template_processor = self._get_cache_key_template_processor(
                query_obj, removed_filters
            )
        predicates: set[str] = set()
        opaque_templates: list[str] = []
        prequery_objs: list[QueryObjectDict] = []
        for expression in self._get_query_sql_expressions(
            query_obj,
            template_processor,
            granularity,
            removed_filters,
            opaque_templates,
            prequery_objs,
        ):
            sql = f"SELECT {expression}"
            try:
                parsed = SQLStatement(sql, self.db_engine_spec.engine)
            except SupersetParseError:
                # The collector supplies a per-user failure key for unparseable SQL.
                pass
            else:
                if not parsed.has_subquery():
                    continue
            # A query root lets scope traversal find tables in scalar expressions
            # and select-list fragments such as DISTINCT (SELECT ...). Execution
            # applies every rule, global guest rules included, to these tables.
            predicates.update(
                collect_rls_predicates_for_sql(
                    sql,
                    self.database,
                    self.catalog,
                    default_schema,
                    include_global_guest_rls=True,
                    resolve_catalog=resolve_catalog,
                    resolve_schema=resolve_schema if default_schema is None else None,
                )
            )
        if opaque_templates:
            # A macro may generate SQL that cannot be known without running it.
            # Match the collector's parse-failure isolation policy rather than
            # running it before a cache lookup or sharing an unknown scope.
            predicates.add(
                f"rls-predicate-parse-failed-for-user-{_get_cache_identity()}"
            )
        for prequery_obj in prequery_objs:
            predicates.update(
                self._get_query_rls_cache_keys(
                    prequery_obj, default_schema, resolve_catalog, resolve_schema
                )
            )
        return sorted(predicates)

    def get_from_clause(
        self, template_processor: Optional[BaseTemplateProcessor] = None
    ) -> tuple[Union[TableClause, Alias], Optional[str]]:
        """
        Return where to select the columns and metrics from. Either a physical table
        or a virtual table with it's own subquery. If the FROM is referencing a
        CTE, the CTE is returned as the second value in the return tuple.

        For virtual datasets, RLS filters from underlying tables are applied to
        prevent RLS bypass.
        """
        from_sql = self.get_rendered_sql(template_processor) + "\n"
        parsed_script = SQLScript(from_sql, engine=self.db_engine_spec.engine)
        if parsed_script.has_mutation():
            raise QueryObjectValidationError(
                _("Virtual dataset query must be read-only")
            )

        # Authorize tables a request-time Jinja value resolved beyond the
        # dataset's declared SQL (the dataset-level grant does not cover them).
        self._authorize_request_resolved_tables(parsed_script)

        # Apply RLS filters to virtual dataset SQL to prevent RLS bypass
        # For each table referenced in the virtual dataset, apply its RLS filters
        if parsed_script.statements:
            default_schema = self._get_rls_schema()
            # Only a dataset applies its own RLS and the global guest rules on
            # the outer WHERE, so only a dataset leaves them out of its inner
            # SQL. Other subclasses (e.g. a SQL Lab Query) apply no RLS outside,
            # and their ``id`` is not a dataset id: excluding it would drop the
            # RLS of whichever dataset shares that number. Imported locally to
            # avoid a circular import with the connectors package.
            from superset.connectors.sqla.models import SqlaTable

            dataset = self if isinstance(self, SqlaTable) else None
            is_dataset = dataset is not None
            self_id = dataset.id if dataset is not None else None
            try:
                rls_applied = False
                for statement in parsed_script.statements:
                    if apply_rls(
                        self.database,
                        self.catalog,
                        default_schema,
                        statement,
                        exclude_dataset_id=self_id,
                        include_global_guest_rls=not is_dataset,
                    ):
                        rls_applied = True

                # Only regenerate the SQL if RLS predicates were actually applied.
                # Unnecessary round-tripping through sqlglot can alter SQL in
                # dialect-specific ways (e.g. dropping column aliases, rewriting
                # Redshift-specific syntax) and break virtual dataset queries.
                if rls_applied:
                    from_sql = parsed_script.format()

            except (OAuth2RedirectError, OAuth2Error):
                # the user has to sign in to the database to look up the tables
                raise
            except Exception as ex:  # pylint: disable=broad-except
                # A caught DB error can leave db.session in "pending rollback"
                # state, which would poison unrelated queries later in this request.
                db.session.rollback()  # pylint: disable=consider-using-transaction

                # RLS injection failures fail closed: only continue when it is
                # positively confirmed that no RLS predicates apply to the
                # referenced tables; any other outcome aborts the query.
                try:
                    rls_required = any(
                        get_predicates_for_table(
                            candidate,
                            self.database,
                            self.database.get_default_catalog(),
                            # at least as strict as apply_rls(): a dataset's
                            # inner SQL gets its own RLS and the global guest
                            # rules in sub-queries only; any other SQL gets
                            # every rule everywhere
                            exclude_dataset_id=(
                                None if statement.has_subquery() else self_id
                            ),
                            include_global_guest_rls=(
                                not is_dataset or statement.has_subquery()
                            ),
                            any_schema=any_schema,
                        )
                        for statement in parsed_script.statements
                        for table in statement.tables
                        for candidate, any_schema in qualify_table(
                            self.database, table, self.catalog, default_schema
                        )
                    )
                except Exception:  # pylint: disable=broad-except
                    # This retry queries db.session again and rebuilds an
                    # engine, so it can re-poison the session the outer handler
                    # just rolled back. Roll back again: failing closed below
                    # raises QueryObjectValidationError, which callers catch
                    # and carry on from, and the continue-path keeps running
                    # this query outright.
                    #
                    # Unconditional, mirroring the outer handler, rather than
                    # gated on the exception being a SQLAlchemyError: this code
                    # issues DB work and can then surface an unrelated error
                    # (rendering an RLS clause, say) on a session the DB work
                    # already poisoned. The outer handler has itself already
                    # rolled back unconditionally by this point, so there is no
                    # pending work left for this one to discard.
                    db.session.rollback()  # pylint: disable=consider-using-transaction
                    rls_required = True
                if rls_required:
                    raise QueryObjectValidationError(
                        _(
                            "Row-level security could not be applied to the "
                            "virtual dataset query, so it cannot be run "
                            "securely: %(msg)s",
                            msg=str(ex),
                        )
                    ) from ex
                logger.warning(
                    "RLS application to virtual dataset SQL failed, but no "
                    "predicates apply to its tables; continuing: %s",
                    ex,
                )

        from_sql = _normalize_mssql_virtual_dataset_sql(
            from_sql, parsed_script, self.db_engine_spec.engine
        )

        # Give unaliased expressions the name the engine reported for them
        # (e.g. Trino's ``_col0``), so the outer query can reference the
        # dataset columns synced from those names.
        from_sql = self.db_engine_spec.alias_unnamed_projections(from_sql)

        cte = self.db_engine_spec.get_cte_query(from_sql)
        from_clause = (
            sa.table(self.db_engine_spec.cte_alias)
            if cte
            else TextAsFrom(self.text(from_sql), []).alias(VIRTUAL_TABLE_ALIAS)
        )

        return from_clause, cte

    @staticmethod
    def _qualified_tables(
        script: SQLScript, catalog: Optional[str], schema: Optional[str]
    ) -> set[Table]:
        """Every table referenced by ``script``, qualified with the dataset's
        catalog/schema so the two parses in
        ``_authorize_request_resolved_tables`` compare like for like."""
        return {
            table.qualify(catalog=catalog, schema=schema)
            for statement in script.statements
            for table in statement.tables
        }

    @staticmethod
    def _declared_table_sentinel() -> str:
        """A random, unpredictable placeholder identifier substituted for a
        request-controllable Jinja expression when building the declared-table
        set. Randomness matters: a caller must not be able to name a real table
        that collides with the placeholder and thereby drop it from the set. The
        ``superset_declared_`` prefix + ``uuid4`` hex format lives here so both
        the render path (``_render_declared_sql``) and the static fallback
        (``_neutralize_jinja``) stay identical."""
        return f"superset_declared_{uuid.uuid4().hex}"

    @staticmethod
    def _neutralize_jinja(sql: str) -> str:
        """
        Static fallback for ``_declared_tables`` when the stored SQL cannot be
        rendered: replace every Jinja expression, block, and comment with a
        benign placeholder so the remaining SQL can be parsed for the tables the
        dataset references. A ``{{ ... }}`` expression becomes
        ``_declared_table_sentinel()`` (so a templated ``FROM``/``JOIN`` target
        does not vanish and silently reduce the set); ``{% ... %}`` control
        blocks and ``{# ... #}`` comments are dropped. Unlike the render path
        this neutralizes identity macros too, so an identity-parameterized table
        may then read as request-introduced; that is the conservative
        (fail-closed) outcome only reached when rendering is unavailable.
        """
        placeholder = ExploreMixin._declared_table_sentinel()
        sql = strip_delimited(sql, "{{", "}}", placeholder)
        sql = strip_delimited(sql, "{%", "%}", " ")
        sql = strip_delimited(sql, "{#", "#}", " ")
        return sql

    def _render_declared_sql(
        self, raw_sql: str, *, discovery: bool = False
    ) -> Optional[str]:
        """
        Render the stored SQL with only the request-controllable macros
        (``JinjaTemplateProcessor.REQUEST_CONTROLLABLE_MACROS``) replaced by a
        neutral sentinel, while identity macros (``current_user*``) and
        author-baked macros
        (``dataset``/``metric``) render with their real values. Tables keyed off
        identity (e.g. ``tenant_{{ current_username() }}.sales``) therefore
        resolve to the same name as the live render and are not mistaken for a
        request-introduced table; only tables a request value can steer differ.

        With ``discovery``, every other macro is stubbed as in
        ``render_for_discovery``, so no macro opens a connection; a template
        using one fails the render.

        Returns ``None`` when a template processor is unavailable or the render
        fails, so the caller falls back to static neutralization.
        """
        try:
            processor = self.get_template_processor()
        except Exception:  # pylint: disable=broad-except  # noqa: BLE001
            return None

        sentinel = self._declared_table_sentinel()
        stub = partial(safe_proxy, lambda *_args, **_kwargs: sentinel)

        # Override the request-controllable macros in place. ``set_context``
        # re-installs the real macros, so mutate the already-built context
        # directly. The value must stay a ``safe_proxy`` partial to pass the
        # template context validation applied by ``process_template``.
        context = processor._context  # pylint: disable=protected-access
        for macro_name in JinjaTemplateProcessor.REQUEST_CONTROLLABLE_MACROS & set(
            context
        ):
            context[macro_name] = stub

        try:
            if discovery:
                return processor.render_for_discovery(
                    raw_sql,
                    overrides=dict.fromkeys(
                        JinjaTemplateProcessor.REQUEST_CONTROLLABLE_MACROS, stub
                    ),
                )
            return processor.process_template(raw_sql)
        except Exception:  # pylint: disable=broad-except  # noqa: BLE001
            return None

    def _parse_qualified_tables(
        self, sql: Optional[str], catalog: Optional[str], schema: Optional[str]
    ) -> Optional[set[Table]]:
        """Parse ``sql`` and return its qualified tables, or ``None`` if it is
        missing or cannot be parsed."""
        if sql is None:
            return None
        try:
            script = SQLScript(sql, engine=self.db_engine_spec.engine)
        except Exception:  # pylint: disable=broad-except  # noqa: BLE001
            return None
        return self._qualified_tables(script, catalog, schema)

    def _declared_tables(
        self,
        raw_sql: str,
        catalog: Optional[str],
        schema: Optional[str],
        *,
        discovery: bool = False,
    ) -> Optional[set[Table]]:
        """
        Tables the dataset SQL references independently of any request value.
        Prefers rendering with only request-controllable macros neutralized (so
        identity-parameterized tables keep their real name); falls back to
        static neutralization of all Jinja when that render is unavailable.
        Returns ``None`` when neither parse succeeds, signalling the caller to
        treat every rendered table as request-resolved (fail closed).
        ``discovery`` is passed to ``_render_declared_sql``.
        """
        rendered = self._parse_qualified_tables(
            self._render_declared_sql(raw_sql, discovery=discovery), catalog, schema
        )
        if rendered is not None:
            return rendered
        return self._parse_qualified_tables(
            self._neutralize_jinja(raw_sql), catalog, schema
        )

    def _authorize_request_resolved_tables(self, parsed_script: SQLScript) -> None:
        """
        Access-check any table the rendered SQL resolves to that the dataset does
        not declare statically. Non-templated SQL resolves to exactly the
        declared tables (already covered by the dataset-level grant), so it is
        skipped; only tables a request-time value can introduce are checked,
        using the same strict per-table authorization SQL Lab applies to raw
        queries. Fails closed on any table that cannot be resolved or authorized.

        ``ExploreMixin`` also backs SQL Lab ``Query`` objects, so this covers a
        query-backed chart too; that is consistent with (not duplicated by) the
        SQL Lab execute path, which enforces the same ``force_dataset_match``
        per-table check.
        """
        raw_sql = getattr(self, "sql", None)
        if not parsed_script.statements or not isinstance(raw_sql, str):
            return
        # ``{#...#}`` comments are intentionally not treated as templating here:
        # a comment introduces no table, so a comment-only dataset is correctly
        # skipped (``_neutralize_jinja`` still strips them for the declared-set
        # parse).
        if "{{" not in raw_sql and "{%" not in raw_sql:
            return

        # Fail closed on a rendered statement whose table references cannot be
        # trusted for the declared-vs-rendered comparison below, mirroring the
        # strict ``force_dataset_match`` handling in
        # ``SecurityManager.raise_for_access``:
        #  * ``has_unparseable_statement``: an ``exp.Command`` from dynamic SQL
        #    (or a non-sqlglot engine) hides its tables from both parses, so the
        #    per-table check would silently authorize nothing.
        #  * ``changes_default_schema``: a ``USE``/``SET SCHEMA``/``search_path``
        #    change rebinds how unqualified names resolve, so qualifying the two
        #    parses with the dataset's schema no longer compares like for like.
        if (
            parsed_script.has_unparseable_statement
            or parsed_script.changes_default_schema()
        ):
            raise SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
                    message=_(
                        "The virtual dataset query could not be safely parsed, so "
                        "the tables it references cannot be resolved. Qualify "
                        "tables explicitly and avoid dynamic SQL or statements "
                        "that change the default schema (e.g. USE, search_path)."
                    ),
                    level=ErrorLevel.ERROR,
                )
            )

        # Without a request-controllable macro, the declared render neutralizes
        # nothing, so it would resolve to exactly the rendered tables and leave
        # nothing to authorize. Skip the second render/parse entirely in that
        # (common) case; a substring match is intentionally loose (a table named
        # after a macro just does the harmless extra work).
        if not any(
            macro in raw_sql
            for macro in JinjaTemplateProcessor.REQUEST_CONTROLLABLE_MACROS
        ):
            return

        catalog = self.catalog
        schema = self.schema or self.database.get_default_schema(catalog) or None

        rendered_tables = self._qualified_tables(parsed_script, catalog, schema)
        declared_tables = self._declared_tables(raw_sql, catalog, schema)
        # ``None`` means the declared set could not be determined, so every
        # rendered table is treated as request-resolved (fail closed).
        request_resolved = (
            rendered_tables
            if declared_tables is None
            else rendered_tables - declared_tables
        )

        for table in request_resolved:
            security_manager.raise_for_access(
                database=self.database,
                table=table,
                force_dataset_match=True,
            )

    def adhoc_metric_to_sqla(
        self,
        metric: AdhocMetric,
        columns_by_name: dict[str, "TableColumn"],  # pylint: disable=unused-argument
        template_processor: Optional[BaseTemplateProcessor] = None,
        processed: bool = False,
    ) -> ColumnElement:
        """
        Turn an adhoc metric into a sqlalchemy column.

        :param dict metric: Adhoc metric definition
        :param dict columns_by_name: Columns for the current table
        :param template_processor: template_processor instance
        :param bool processed: Whether the sqlExpression has already been processed
        :returns: The metric defined as a sqlalchemy column
        :rtype: sqlalchemy.sql.column
        """
        expression_type = metric.get("expressionType")
        try:
            label = utils.get_metric_name(metric)
        except ValueError as ex:
            raise QueryObjectValidationError(str(ex)) from ex

        if expression_type == utils.AdhocMetricExpressionType.SIMPLE:
            aggregate: Any = metric.get("aggregate")
            metric_column = metric.get("column") or {}
            column_name = cast(str, metric_column.get("column_name"))
            sqla_column = sa.column(
                self.db_engine_spec.prepare_identifier(
                    column_name,
                    # SQL Lab ``Query`` datasources carry exact cursor column names.
                    exact_case=getattr(self, "is_virtual", True),
                )
            )

            if isinstance(aggregate, str) and aggregate in self.sqla_aggregations:
                sqla_metric = self.sqla_aggregations[aggregate](sqla_column)
            elif isinstance(aggregate, str) and (
                extended_func := self.db_engine_spec.get_extended_aggregation_func(
                    aggregate
                )
            ):
                sqla_metric = extended_func(sqla_column)
            elif (
                isinstance(aggregate, str)
                and aggregate in utils.EXTENDED_METRIC_AGGREGATES
            ):
                raise QueryObjectValidationError(
                    _(
                        "The %(aggregate)s aggregate is not supported on this database",
                        aggregate=aggregate,
                    )
                )
            else:
                raise QueryObjectValidationError(_("Adhoc metric aggregate is invalid"))
        elif expression_type == utils.AdhocMetricExpressionType.SQL:
            expression: Any = metric.get("sqlExpression")
            if not isinstance(expression, str) or not expression.strip():
                raise QueryObjectValidationError(
                    _("Adhoc metric SQL expression is invalid")
                )

            if not processed:
                expression = self._process_metric_select_expression(
                    expression=expression,
                    engine=self.database.backend,
                    schema=self.schema,
                    template_processor=template_processor,
                )

            sqla_metric = literal_column(expression)
        else:
            raise QueryObjectValidationError("Adhoc metric expressionType is invalid")

        return self.make_sqla_column_compatible(sqla_metric, label)

    @property
    def template_params_dict(self) -> dict[Any, Any]:
        return {}

    @staticmethod
    def filter_values_handler(  # pylint: disable=too-many-arguments  # noqa: C901
        values: Optional[FilterValues],
        operator: str,
        target_generic_type: utils.GenericDataType,
        target_native_type: Optional[str] = None,
        is_list_target: bool = False,
        db_engine_spec: Optional[
            builtins.type["BaseEngineSpec"]
        ] = None,  # fix(hughhh): Optional[Type[BaseEngineSpec]]
        db_extra: Optional[dict[str, Any]] = None,
        temporal_offset_hours: float = 0,
        temporal_timezone: Optional[str] = None,
    ) -> Optional[FilterValues]:
        if values is None:
            return None

        temporal_comparison_operators: set[utils.FilterOperator] = {
            utils.FilterOperator.EQUALS,
            utils.FilterOperator.NOT_EQUALS,
            utils.FilterOperator.IN,
            utils.FilterOperator.NOT_IN,
            utils.FilterOperator.GREATER_THAN,
            utils.FilterOperator.LESS_THAN,
            utils.FilterOperator.GREATER_THAN_OR_EQUALS,
            utils.FilterOperator.LESS_THAN_OR_EQUALS,
        }

        def handle_temporal_value(value: FilterValue) -> FilterValue | ColumnElement:
            if (
                operator not in temporal_comparison_operators
                or target_generic_type != utils.GenericDataType.TEMPORAL
                or target_native_type is None
                or db_engine_spec is None
            ):
                return value

            if isinstance(value, (float, int)) and not isinstance(value, bool):
                epoch_ms: float = value
            elif isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value):
                epoch_ms = int(value)
            else:
                return value

            try:
                dttm = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).replace(
                    tzinfo=None
                )
            except (OverflowError, OSError, ValueError):
                return value

            temporal_sql = db_engine_spec.convert_dttm(
                target_type=target_native_type,
                dttm=dttm,
                db_extra=db_extra,
            )
            return literal_column(temporal_sql) if temporal_sql is not None else value

        def timezone_to_utc(wall_time: datetime, fold: int) -> datetime:
            """Convert a naive label in the dataset timezone back to naive UTC."""
            assert temporal_timezone
            return (
                wall_time.replace(tzinfo=ZoneInfo(temporal_timezone), fold=fold)
                .astimezone(timezone.utc)
                .replace(tzinfo=None)
            )

        def shift_temporal_value(  # noqa: C901
            value: Optional[FilterValue], fold: int = 0
        ) -> Optional[FilterValue | ColumnElement]:
            """
            Undo the display-only shift before comparing an unshifted bucket.

            A bucket label is either moved into the dataset timezone or, without
            one, moved by the Hours offset (see ``normalize_dttm_col``).

            :param fold: 1 for the second pass of an hour that happens twice
            """
            if (
                not (temporal_offset_hours or temporal_timezone)
                or target_generic_type != GenericDataType.TEMPORAL
            ):
                return value
            if isinstance(value, bool) or value is None:
                return value
            delta = timedelta(hours=temporal_offset_hours)

            def undo(wall_time: datetime) -> datetime:
                return (
                    timezone_to_utc(wall_time, fold)
                    if temporal_timezone
                    else wall_time - delta
                )

            if isinstance(value, (int, float)) or (
                isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value)
            ):
                try:
                    wall_time = datetime.fromtimestamp(
                        float(value) / 1000, tz=timezone.utc
                    ).replace(tzinfo=None)
                    shift_ms = (undo(wall_time) - wall_time) // timedelta(
                        milliseconds=1
                    )
                except (OverflowError, OSError, ValueError):
                    return value
                if isinstance(value, str):
                    return str(int(value) + shift_ms)
                return value + shift_ms
            if isinstance(value, datetime):
                parsed = value
            else:
                try:
                    parsed = datetime.fromisoformat(value)
                except (TypeError, ValueError):
                    return value
            if temporal_timezone and parsed.tzinfo is not None:
                # An aware value already names an instant.
                return value
            try:
                shifted = undo(parsed)
            except OverflowError:
                return value
            if (
                db_extra
                and db_extra.get(UTC_LITERAL_KEY)
                and target_native_type
                and db_engine_spec
                and (
                    literal := db_engine_spec.convert_dttm(
                        target_native_type, shifted, db_extra=db_extra
                    )
                )
            ):
                return literal_column(literal)
            return (
                shifted if isinstance(value, datetime) else shifted.isoformat(sep=" ")
            )

        def handle_single_value(
            value: Optional[FilterValue], fold: int = 0
        ) -> Optional[FilterValue]:
            if operator == utils.FilterOperator.TEMPORAL_RANGE:
                return value
            value = shift_temporal_value(value, fold)
            if isinstance(value, str):
                value = value.strip("\t\n")

                if (
                    target_generic_type == utils.GenericDataType.NUMERIC
                    and operator
                    not in {
                        utils.FilterOperator.ILIKE,
                        utils.FilterOperator.LIKE,
                        utils.FilterOperator.NOT_ILIKE,
                        utils.FilterOperator.NOT_LIKE,
                    }
                ):
                    # For backwards compatibility and edge cases
                    # where a column data type might have changed
                    return utils.cast_to_num(value)
                if value == NULL_STRING:
                    return None
                if value == EMPTY_STRING:
                    return ""
                value = handle_temporal_value(value)
            elif value is not None:
                value = handle_temporal_value(value)
            if target_generic_type == utils.GenericDataType.BOOLEAN:
                boolean_value = utils.cast_to_boolean(value)
                if db_engine_spec is not None:
                    return db_engine_spec.coerce_boolean_for_sql(boolean_value)
                return boolean_value
            return value

        if isinstance(values, (list, tuple)):
            handled = [handle_single_value(v) for v in values]
            if temporal_timezone and feature_flag_manager.is_feature_enabled(
                FEATURE_FLAG
            ):
                # A local time that happens twice stands for two instants.
                known = {str(v) for v in handled}
                handled += [
                    second
                    for second in (handle_single_value(v, fold=1) for v in values)
                    if str(second) not in known
                ]
            values = handled
        else:
            values = handle_single_value(values)
        if is_list_target and not isinstance(values, (tuple, list)):
            values = [values]
        elif not is_list_target and isinstance(values, (tuple, list)):
            values = values[0] if values else None
        return values

    def get_query_str(self, query_obj: QueryObjectDict) -> str:
        return self.get_query_str_extended(query_obj).full_sql

    def _get_series_orderby(
        self,
        series_limit_metric: Metric,
        metrics_by_name: dict[str, "SqlMetric"],
        columns_by_name: dict[str, "TableColumn"],
        template_processor: Optional[BaseTemplateProcessor] = None,
    ) -> Column:
        if utils.is_adhoc_metric(series_limit_metric):
            assert isinstance(series_limit_metric, dict)
            ob = self.adhoc_metric_to_sqla(
                series_limit_metric,
                columns_by_name,
                template_processor=template_processor,
            )
        elif (
            isinstance(series_limit_metric, str)
            and series_limit_metric in metrics_by_name
        ):
            ob = metrics_by_name[series_limit_metric].get_sqla_col(
                template_processor=template_processor
            )
        else:
            raise QueryObjectValidationError(
                _("Metric '%(metric)s' does not exist", metric=series_limit_metric)
            )
        return ob

    def _reapply_query_filters(
        self,
        qry: Select,
        apply_fetch_values_predicate: bool,
        template_processor: Optional[BaseTemplateProcessor],
        granularity: str | None,
        time_filters: list[ColumnElement],
        where_clause_and: list[ColumnElement],
        having_clause_and: list[ColumnElement],
    ) -> Select:
        """
        Re-apply WHERE and HAVING clauses to a reconstructed query.

        When group_others_when_limit_reached=True, the query is reconstructed
        with sa.select(), losing previously applied filters. This method
        re-applies those filters to maintain query correctness.

        The WHERE clause includes: user filters, RLS filters, extra WHERE
        clauses, and time range filters accumulated in where_clause_and
        and time_filters.

        :param qry: The reconstructed SQLAlchemy Select object
        :param apply_fetch_values_predicate: Whether to apply fetch values predicate
        :param template_processor: Template processor for dynamic filters
        :param granularity: Time granularity (if None, time_filters not applied)
        :param time_filters: Time-based filter conditions
        :param where_clause_and: Accumulated WHERE clause conditions
        :param having_clause_and: Accumulated HAVING clause conditions
        :return: The query with filters re-applied
        """
        if apply_fetch_values_predicate and self.fetch_values_predicate:
            qry = qry.where(
                self.get_fetch_values_predicate(template_processor=template_processor)
            )

        if granularity:
            if time_filters or where_clause_and:
                qry = qry.where(and_(*(time_filters + where_clause_and)))
        else:
            all_filters = time_filters + where_clause_and
            if all_filters:
                qry = qry.where(and_(*all_filters))

        if having_clause_and:
            qry = qry.having(and_(*having_clause_and))

        return qry

    def adhoc_column_to_sqla(
        self,
        col: AdhocColumn,
        force_type_check: bool = False,
        template_processor: Optional[BaseTemplateProcessor] = None,
        apply_dataset_offset: bool = False,
        sql_shifted_temporal_labels: set[str] | None = None,
    ) -> tuple[ColumnElement, Optional[GenericDataType]]:
        raise NotImplementedError()

    def _get_top_groups(
        self,
        df: pd.DataFrame,
        dimensions: list[str],
        groupby_exprs: dict[str, Any],
        columns_by_name: dict[str, "TableColumn"],
    ) -> ColumnElement:
        groups = []
        for _unused, row in df.iterrows():
            group = []
            for dimension in dimensions:
                value = self._normalize_prequery_result_type(
                    row,
                    dimension,
                    columns_by_name,
                )

                if pd.isna(value):
                    # A NULL group in the prequery result (None, NaN, NaT
                    # or pd.NA depending on the column type): ``= NULL``
                    # never matches, so compare with IS NULL.
                    group.append(groupby_exprs[dimension].is_(None))
                else:
                    group.append(groupby_exprs[dimension] == value)
            groups.append(and_(*group))

        return or_(*groups)

    def _groupby_clause_exprs(self, groupby_exprs: Iterable[Any]) -> list[Any]:
        """
        Return the expressions to emit in the GROUP BY clause.

        A bare constant (e.g. a Custom SQL dimension of ``'Other'``) never changes
        how rows are grouped, and several engines reject it as a GROUP BY key
        (PostgreSQL: ``non-integer constant in GROUP BY``; an integer constant is
        read as a select-list ordinal). Such keys are omitted here; the SELECT
        list still carries them under their label.

        Constants are only omitted while at least one other key remains. If every
        key is constant the keys are left untouched: whether GROUP BY can be
        dropped then depends on the query aggregating, which is not known here.
        """
        keys = list(groupby_exprs)
        non_constant = [key for key in keys if not self._is_constant_groupby_expr(key)]
        return non_constant or keys

    def _is_constant_groupby_expr(self, expr: Any) -> bool:
        """
        Whether a GROUP BY key is provably a bare constant.

        Only raw SQL text (``literal_column``, as built for Custom SQL and
        calculated columns) is inspected; any other SQLAlchemy construct is
        reported as non-constant without being compiled.
        """
        while isinstance(expr, (Label, Grouping)):
            expr = expr.element
        return (
            isinstance(expr, ColumnClause)
            and expr.is_literal
            and is_constant_expression(expr.name, self.database.backend)
        )

    def _apply_series_others_grouping(
        self,
        select_exprs: list[Any],
        groupby_all_columns: dict[str, Any],
        groupby_series_columns: dict[str, Any],
        condition_factory: Callable[[str, Any], Any],
    ) -> tuple[list[Any], dict[str, Any]]:
        """
        Apply "Others" grouping to series columns in both SELECT and GROUP BY clauses.

        This method encapsulates the common logic for replacing series columns with
        CASE expressions that group remaining series into an "Others" category when
        the series limit is reached.

        Args:
            select_exprs: List of SELECT expressions to modify
            groupby_all_columns: Dict of GROUP BY columns to modify
            groupby_series_columns: Dict of series columns to apply Others grouping to
            condition_factory: Function that takes (col_name, original_expr) and returns
                the condition for when to keep original value vs use "Others"

        Returns:
            Tuple of (modified_select_exprs, modified_groupby_all_columns)
        """
        # Modify SELECT expressions
        modified_select_exprs = []
        for expr in select_exprs:
            if hasattr(expr, "name") and expr.name in groupby_series_columns:
                # Create condition for this column using the factory function
                condition = condition_factory(expr.name, expr)

                # Create CASE expression: condition true -> original, else "Others"
                case_expr = sa.case((condition, expr), else_=sa.literal("Others"))
                case_expr = self.make_sqla_column_compatible(case_expr, expr.name)
                modified_select_exprs.append(case_expr)
            else:
                modified_select_exprs.append(expr)

        # Modify GROUP BY expressions
        modified_groupby_all_columns = {}
        for col_name, gby_expr in groupby_all_columns.items():
            if col_name in groupby_series_columns:
                # Create condition for this column using the factory function
                condition = condition_factory(col_name, gby_expr)

                # Create CASE expression for groupby
                case_expr = sa.case(
                    (condition, gby_expr),
                    else_=sa.literal("Others"),
                )
                # Don't apply make_sqla_column_compatible to GROUP BY expressions.
                # When make_sqla_column_compatible adds a label to the expression,
                # it can cause SQLAlchemy to incorrectly render string literals
                # without quotes in the GROUP BY clause (e.g., "ELSE Others"
                # instead of "ELSE 'Others'")
                modified_groupby_all_columns[col_name] = case_expr
            else:
                modified_groupby_all_columns[col_name] = gby_expr

        return modified_select_exprs, modified_groupby_all_columns

    def literal_db_extra(self) -> Optional[dict[str, Any]]:
        """
        ``db_extra`` for a bound literal, flagged when SQL groups by the zone.

        PostgreSQL reads a plain literal in the session time zone, so a zoned query
        asks for one that names UTC. Other engines keep their SQL, because their
        literals can drop the fraction of a second.
        """
        semantics = self.temporal_semantics
        if semantics.zone is None or not semantics.sql_bucketing:
            return self.db_extra
        return {**(self.db_extra or {}), UTC_LITERAL_KEY: True}

    def _remap_series_others_orderby_exprs(
        self,
        orderby_exprs: list[ColumnElement],
        orderby_is_column: list[bool],
        select_exprs: list[Any],
        groupby_all_columns: dict[str, Any],
        groupby_series_columns: dict[str, Any],
    ) -> list[ColumnElement]:
        """
        Point column-based ORDER BY clauses at the CASE expressions built for Others.

        When `_apply_series_others_grouping` wraps a series column in a CASE
        expression, any ORDER BY entry targeting that column must reference the
        wrapped expression (or its alias) rather than the unwrapped source
        column so GROUP BY validation succeeds and rows sort with "Others".
        """
        if self.db_engine_spec.get_allows_alias_in_select(self.database):
            series_exprs = {
                expr.name: expr
                for expr in select_exprs
                if hasattr(expr, "name") and expr.name in groupby_series_columns
            }
        else:
            series_exprs = {
                col_name: expr
                for col_name, expr in groupby_all_columns.items()
                if col_name in groupby_series_columns
            }
        return [
            series_exprs[col.name]
            if is_col and hasattr(col, "name") and col.name in series_exprs
            else col
            for col, is_col in zip(orderby_exprs, orderby_is_column, strict=False)
        ]

    def _apply_orderby_and_limits(  # pylint: disable=too-many-arguments
        self,
        qry: Select,
        select_exprs: list[Any],
        orderby_exprs: list[ColumnElement],
        orderby: list[OrderBy],
        row_limit: Optional[int],
        row_offset: Optional[int],
        use_grouping_sets: bool,
        quote: Callable[[str], str],
    ) -> Select:
        """Apply ORDER BY, LIMIT, and OFFSET clauses to a query."""
        db_engine_spec = self.db_engine_spec
        self.make_orderby_compatible(select_exprs, orderby_exprs)

        for col, (_orig_col, ascending) in zip(orderby_exprs, orderby, strict=False):  # noqa: B007
            if not db_engine_spec.allows_alias_in_orderby and isinstance(col, Label):
                # if engine does not allow using SELECT alias in ORDER BY
                # revert to the underlying column
                col = col.element

            if (
                db_engine_spec.get_allows_alias_in_select(self.database)
                and db_engine_spec.allows_hidden_cc_in_orderby
                and col.name in [select_col.name for select_col in select_exprs]
            ):
                col = literal_column(quote(col.name))
            direction = sa.asc if ascending else sa.desc
            qry = qry.order_by(direction(col))

        # A GROUPING SETS query computes a bounded set of rollup levels; applying
        # a row LIMIT is both unnecessary and unparseable by some SQL parsers
        # (LIMIT after a GROUPING SETS GROUP BY), so skip it for that path.
        if row_limit and not use_grouping_sets:
            qry = qry.limit(row_limit)
        if row_offset and db_engine_spec.supports_offset:
            qry = qry.offset(row_offset)

        return qry

    def dttm_sql_literal(self, dttm: datetime, col: "TableColumn") -> str:
        """Convert datetime object to a SQL expression string"""

        sql = (
            self.db_engine_spec.convert_dttm(
                col.type, dttm, db_extra=self.literal_db_extra()
            )
            if col.type
            else None
        )

        if sql:
            return sql

        tf = col.python_date_format

        # Fallback to the default format (if defined).
        if not tf and self.db_extra:
            tf = self.db_extra.get("python_date_format_by_column_name", {}).get(
                col.column_name
            )

        if tf:
            if tf in EPOCH_FORMATS:
                return str(_epoch_value(dttm, EPOCH_FORMATS[tf]))
            return f"'{dttm.strftime(tf)}'"

        return f"""'{dttm.strftime("%Y-%m-%d %H:%M:%S.%f")}'"""

    def _mirror_probe_value(self, dttm: datetime, col: Optional["TableColumn"]) -> Any:
        """
        ``dttm`` in the mapped column's own stored representation.

        The predicate this mirror stands in for compares the column against
        `dttm_sql_literal(dttm, col)`, so the transform has to be probed with
        the same value. On a column stored as an epoch integer, ``T`` is a
        function of an integer: probing it with a `datetime` either returns
        something unrelated to the partition keys or raises, and a raise costs
        the dataset its pruning silently.

        Only the ``python_date_format`` branches of `dttm_sql_literal` are
        reproduced, because only those produce a *value*. `convert_dttm` yields
        engine-specific SQL text, which cannot be bound as a parameter; its own
        divergence from the probe is handled by widening the bounds instead
        (`_engine_literal_resolution`).

        In `dttm_sql_literal`'s own order, though: it asks ``convert_dttm``
        first and reaches the format only when the engine answers nothing. A
        column can carry both -- a TIMESTAMP with a ``%Y%m%d``
        ``python_date_format``, or an entry in
        ``python_date_format_by_column_name`` -- and applying the format
        unconditionally probed a value the real predicate never compares.
        ``event_time >= '2026-01-01 00:00:00'`` mirrored as
        ``partition_col >= '20260101'``, and a January 15 row keyed
        ``2026-01-15`` sorts below that string, so the chart lost a row the
        filter keeps.

        Where the engine does answer, the `datetime` is returned unchanged and
        the widening path takes over -- which is exactly what already happens
        for every temporal column that carries no format at all.

        Except at midnight on a column that holds only days, where the engine
        compares the day itself (``'2026-01-01'`` on SQLite, ``DATE
        '2026-01-01'`` on Trino) and the probe has to be handed the same `date`.
        The `datetime` binds as ``'2026-01-01 00:00:00.000000'``, so on a text
        key ``p = CAST(event_date AS TEXT)`` mirrored by
        ``CAST(:value AS TEXT)`` the mirror asked for
        ``p >= '2026-01-01 00:00:00.000000'``. That sorts above the key
        ``'2026-01-01'``, and every January 1 row the filter keeps was dropped.
        """
        if col is None:
            return dttm

        if col.type and self.db_engine_spec.convert_dttm(
            col.type, dttm, db_extra=self.db_extra
        ):
            # The format is unreachable in `dttm_sql_literal` for this column,
            # so reproducing it here would describe a different bound.
            if dttm.time() == time.min and holds_days_only(col):
                return dttm.date()
            return dttm

        tf = col.python_date_format
        if not tf and self.db_extra:
            tf = self.db_extra.get("python_date_format_by_column_name", {}).get(
                col.column_name
            )
        if not tf:
            return dttm

        if tf in EPOCH_FORMATS:
            return _epoch_value(dttm, EPOCH_FORMATS[tf])
        return dttm.strftime(tf)

    def _engine_literal_resolution(
        self, dttm: datetime, col: Optional["TableColumn"]
    ) -> LiteralResolution:
        """
        How much of ``dttm`` survives into this engine's literal for ``col``.

        The real predicate compares `dttm_sql_literal(dttm, col)`, so whatever
        that literal throws away is a bound the engine never sees. A mirror
        derived from the full precision then describes a *narrower* range than
        the predicate it stands in for -- and narrower means it drops rows the
        filter keeps.

        Two things get thrown away in practice:

        - the sub-second part. SQLite renders a timestamp with
          ``timespec="seconds"``.
        - the time of day entirely. Every engine spec with a ``types.Date``
          branch renders ``dttm.date().isoformat()``, so Presto, Trino,
          BigQuery and some two dozen others answer `DATE '2026-01-01'` for a
          bound of 10:00 -- and `T(DATE '2026-01-01')` is below the mirror's
          own lower bound, so the whole first day is dropped.

        Detected rather than enumerated per engine, because the branch depends
        on the column's type as well as the spec: instants differing only in the
        part under test render as the same text exactly when the engine has
        thrown that part away.

        The day test uses two fixed times of day rather than ``dttm`` and one
        alternative, so a bound that happens to sit on the hour the alternative
        uses cannot read as "no time at all". Neither probe sits at midnight on
        purpose: SQLite renders a DATE column at exactly midnight as a bare
        date, so a midnight probe would differ from its alternative for a
        reason that has nothing to do with resolution.

        Likewise both sub-second probes carry a non-zero remainder. Comparing
        against ``dttm`` truncated to the second looks like the obvious test and
        is wrong for the same formatting-boundary reason.

        A non-temporal column has no answer here, and asking anyway gets a wrong
        one. SQLite's ``convert_dttm`` renders for ``types.String`` as well as
        for the date types, so a ``VARCHAR`` mapped column reads as
        second-resolution -- and a filter value that happens to *look* like an
        instant then has its bound rounded as though the engine had truncated
        it. On a VARCHAR ``code`` mapped onto a VARCHAR ``p`` by ``:value``,
        ``code < '2026-07-06T10:08:11.500000'`` was mirrored as
        ``p <= '2026-07-06 10:08:12.000000'``; a space sorts before ``T``, so a
        row holding ``2026-07-06T09:00:00`` fell outside the mirror while
        matching the filter.

        The guard lives here rather than in each caller so this and
        `_column_literal_resolution` cannot disagree about which column is
        coarse -- which is the same reason that helper delegates to this one.

        "Temporal" is the column's generic type, not just its ``is_dttm`` flag.
        `get_time_filter` renders a bound through ``convert_dttm`` for any
        ``DATE`` column, flagged or not, so a ``DATE`` column left unflagged
        still compares a bare day -- and skipping the resolution check there
        would hand the probe 10:00 for a bound the engine reads as midnight.
        """
        if col is None or not col.type or col.type_generic != GenericDataType.TEMPORAL:
            return LiteralResolution.FULL

        def render(moment: datetime) -> Optional[str]:
            return self.db_engine_spec.convert_dttm(
                col.type, moment, db_extra=self.db_extra
            )

        try:
            early = render(dttm.replace(hour=1, minute=2, second=3, microsecond=444444))
            late = render(
                dttm.replace(hour=22, minute=33, second=44, microsecond=555555)
            )
            if early is not None and early == late:
                return LiteralResolution.DAY

            # Flooring to the second is a no-op on a bound that has no
            # sub-second part, so there is nothing to detect.
            if not dttm.microsecond:
                return LiteralResolution.FULL

            first = render(dttm.replace(microsecond=111111))
            second = render(dttm.replace(microsecond=222222))
        except Exception:  # pylint: disable=broad-except  # noqa: BLE001
            return LiteralResolution.FULL

        if first is not None and first == second:
            return LiteralResolution.SECOND
        return LiteralResolution.FULL

    def _round_bounds_outward(
        self,
        start_dttm: Optional[datetime],
        end_dttm: Optional[datetime],
        col: Optional["TableColumn"],
    ) -> tuple[Optional[datetime], Optional[datetime]]:
        """
        The bounds widened to whatever the engine's literal actually resolves to.

        Rounding outward is never narrower than the predicate being mirrored,
        which is the only property the mirror has to hold.
        """
        resolutions = {
            self._engine_literal_resolution(bound, col)
            for bound in (start_dttm, end_dttm)
            if bound is not None
        }

        if LiteralResolution.DAY in resolutions:
            # The engine compares a bare date, so the real predicate's lower
            # bound is the start of that day and its upper bound admits the
            # whole of the day before. Anything finer excludes rows it keeps.
            if start_dttm is not None:
                start_dttm = start_dttm.replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
            if end_dttm is not None and end_dttm != end_dttm.replace(
                hour=0, minute=0, second=0, microsecond=0
            ):
                end_dttm = end_dttm.replace(
                    hour=0, minute=0, second=0, microsecond=0
                ) + timedelta(days=1)
        elif LiteralResolution.SECOND in resolutions:
            if start_dttm is not None:
                start_dttm = start_dttm.replace(microsecond=0)
            if end_dttm is not None and end_dttm.microsecond:
                end_dttm = end_dttm.replace(microsecond=0) + timedelta(seconds=1)

        return start_dttm, end_dttm

    def _literal_is_coarser_than(
        self, dttm: datetime, col: Optional["TableColumn"]
    ) -> bool:
        """
        Whether the engine's literal for ``dttm`` throws away part of it.

        Unlike a range, an equality cannot be widened outward, so the only safe
        answer when the engine compares less than the full value is to decline
        the mirror.
        """
        resolution = self._engine_literal_resolution(dttm, col)
        if resolution is LiteralResolution.DAY:
            return dttm != dttm.replace(hour=0, minute=0, second=0, microsecond=0)
        if resolution is LiteralResolution.SECOND:
            return bool(dttm.microsecond)
        return False

    def _column_literal_resolution(
        self, col: Optional["TableColumn"]
    ) -> LiteralResolution:
        """
        How much of *any* value this engine compares on ``col``.

        `_engine_literal_resolution` answers about a particular instant, which
        is what a mirror derived from one needs. Two callers have no instant to
        ask about -- the summary the Explore glyph reads, and a filter value
        `_instant_from_filter_value` cannot read as an instant at all -- and
        both need the column's own answer. Through one helper so that the glyph
        and the query path cannot disagree about which column is coarse, which
        is the same reason `mirrorable_operators` is computed once.

        A non-temporal column has no answer, and asking anyway gets a wrong one:
        SQLite's ``convert_dttm`` renders for ``types.String`` as well as for the
        date types, so a reference instant makes a ``VARCHAR`` mapped column look
        second-resolution -- and ``country = 'US'``, the text half of this
        feature, reads as a value the engine compares coarsely.

        That guard is `_engine_literal_resolution`'s, not this function's. It
        used to be here, on the belief that the per-instant callers never met
        the case because they arrive only with a value that parsed as an
        instant -- which is untrue of a text column holding ISO-shaped text,
        where the value parses and the column is still not temporal.
        """
        return self._engine_literal_resolution(_RESOLUTION_REFERENCE_INSTANT, col)

    def _round_bound_outward(
        self,
        instant: datetime,
        col: Optional["TableColumn"],
        *,
        is_upper: bool,
    ) -> datetime:
        """
        One bound widened to whatever the engine resolves ``col`` to.

        `_round_bounds_outward` answers for a since/until pair, because a time
        range is the shape it was written for. A single comparison is one end of
        such a pair with the other end absent, and the widening is per-end
        already -- a lower bound moves back, an upper bound forward.

        Narrowing the return type is the other half of the point: a bound handed
        in non-`None` comes back non-`None`, and saying so here saves every
        caller from re-establishing it.
        """
        start_dttm, end_dttm = self._round_bounds_outward(
            None if is_upper else instant,
            instant if is_upper else None,
            col,
        )
        rounded = end_dttm if is_upper else start_dttm
        return rounded if rounded is not None else instant

    def _in_column_number_type(self, value: Any, col: Optional["TableColumn"]) -> Any:
        """
        A numeric ``value`` in the number type the mapped column stores.

        The engine compares a number against the column in the column's own
        domain, so ``n = '1.0'`` on an integer ``n`` matches the row holding
        ``1``. `filter_values_handler` hands over ``1.0``, though, and a
        transform whose output depends on the representation --
        ``CAST(:value AS TEXT)`` answers ``'1.0'`` where the row's key is
        ``'1'`` -- then mirrors to a partition value no matching row holds.
        Probing at the value the column would hold keeps ``T(col) = T(v)``.

        Integer columns only. A non-integral value on an integer column is
        returned unchanged -- it matches no row, so its mirror cannot drop one.

        Nothing is converted for an approximate or exact decimal column, even
        though ``1`` and ``1.0`` are the same number to a ``REAL``. What the
        transform sees is the *literal*, and how an engine renders one is not
        something the engine spec exposes: on PostgreSQL ``CAST(1.0 AS TEXT)``
        is ``'1.0'`` while the ``REAL`` column holding that value renders as
        ``'1'``, so coercing the value to ``float`` mirrored onto a partition
        key no matching row holds -- the same failure this helper exists to
        stop, in the other direction. A ``DECIMAL`` column says it louder,
        since its text also depends on a scale the spec does not carry. For
        both, the rendering stays the owner's assumption, like
        ``p = T(mapped_col)`` itself.
        """
        if (
            col is None
            or not col.type
            or isinstance(value, bool)
            or not isinstance(value, (int, float, Decimal))
        ):
            return value
        try:
            column_spec = self.db_engine_spec.get_column_spec(
                col.type, db_extra=self.db_extra
            )
        except Exception:  # pylint: disable=broad-except  # noqa: BLE001
            return value
        if column_spec is None:
            return value
        sqla_type = column_spec.sqla_type
        type_class = sqla_type if isinstance(sqla_type, type) else type(sqla_type)
        if issubclass(type_class, sa.Integer):
            if isinstance(value, int):
                return value
            try:
                return int(value) if value == int(value) else value
            except (OverflowError, ValueError):
                # Infinity and NaN have no integer, and match no integer row.
                return value
        return value

    def _mirror_probe_input(
        self,
        operator: utils.FilterOperator,
        value: Any,
        col: Optional["TableColumn"],
    ) -> Any:
        """
        ``value`` in the representation the mirror may probe the transform at.

        A simple filter on a temporal column carries a *string*.
        `filter_values_handler` rewrites only an all-digit value, which it reads
        as epoch milliseconds, so ``'2026-07-06 10:08:11'`` reaches here exactly
        as the chart author typed it and is bound as text. The engine compares
        that text against the column under its own cast, and on a ``DATE``
        column the cast drops the time of day: the filter keeps the whole of
        2026-07-06 while a mirror probed at 10:08:11 keeps one instant of it,
        which is narrower than the predicate it stands in for.

        So the text is read back into the instant it denotes -- the only way
        `_engine_literal_resolution`, which answers about a `datetime`, reaches
        a filter value at all -- and where the engine compares less of that
        instant than the filter carries, what to do about it is a property of
        the *operator*:

        * a bound rounds outward, through the helper the range collector uses.
          Reading one extra bucket at the edge is the trade this feature makes
          everywhere else too -- see `mirror_operator` -- and the original
          predicate is still in the query to exclude the rows that bucket adds.
        * an equality, or one member of an ``IN`` list, has nowhere to widen to.
          These entries are ``AND``-ed onto the query, so "or the day either
          side" is not something this sink can express, and the request is
          declined with `_UNMIRRORABLE`. The query is then correct and unpruned,
          which is the one failure mode this feature is allowed.

        An instant carrying a UTC offset is declined for every operator, a
        bound included. Rounding one outward would first have to place it in the
        frame the partition column was written in, and guessing that frame is
        how a mirror ends up a whole offset narrower than the filter -- see the
        load-bearing assumption in
        `superset.connectors.sqla.partition_mapping`.

        A *string* `_instant_from_filter_value` cannot read at all is declined on
        the same terms, and for the same reason one more step back: there is no
        instant to round. ``'07/06/2026 10:08:11'`` is not ISO 8601, so the
        parser leaves it alone -- and Postgres casts that same text to a DATE and
        keeps the whole of July 6 while the probe, handed the string verbatim,
        evaluates the transform at 10:08:11 and asks for a partition key no row
        holds. That is exactly the narrowing the ISO-only parser was written to
        prevent, reached through a value it declines to read, so the decline has
        to travel with it. Which costs a non-ISO *date* its pruning too, because
        telling July 6 from June 7 is the guess that started this.

        Only a string. `_as_probe_input` has already run, so the engine SQL
        `filter_values_handler` returns for an epoch-millisecond bound arrives
        here as a `RawProbeValue` rather than text -- and that literal was
        rendered by the engine at the engine's own resolution, so it is the one
        thing on this path with nothing left to resolve. The escaping gate has
        run too, on the value as it arrived; a string this method *returns* is a
        fresh one, which is why `evaluate_transform` asks again.

        On a temporal column a string is never probed as the text it arrived
        as, even where the engine compares the whole instant. The engine casts
        the text to the column's type before comparing, so the filter matches
        the *instant* -- but ``CAST(:value AS TEXT)`` handed the text answers
        in the author's spelling, not the column's. On Postgres
        ``t == '2026-07-06T10:08:11'`` matches the row whose text key is
        ``'2026-07-06 10:08:11'``, and ``d == '2026-01-08T00:00:00'`` on a
        ``DATE`` column -- what drill-by sends at the "Original value" grain --
        matches the key ``'2026-01-08'``; probed verbatim, both mirrored onto a
        key no row holds. So the instant is probed, through
        `_mirror_probe_value` like any other: a `datetime`, or the `date` itself
        on a column holding only days. A string that is not ISO 8601 has no
        instant to probe, and declines here too.

        On any other column the string is the value the engine compares, and is
        returned exactly as it arrived.
        """
        value = self._in_column_number_type(value, col)
        parsed = _instant_from_filter_value(value)
        if parsed is None:
            if isinstance(value, str) and _is_temporal_column(col):
                return _UNMIRRORABLE
            return value

        # Ahead of the full-resolution return: a transform such as
        # `CAST(:value AS TIMESTAMP)` drops the offset, so even an engine that
        # compares the whole instant would probe it in the wrong frame. Its own
        # reason, because mapping a column the engine compares in full -- the
        # advice the resolution decline carries -- does not help here.
        if parsed.tzinfo is not None:
            return _UNMIRRORABLE_OFFSET

        if isinstance(value, str) and not _is_temporal_column(col):
            return value

        if self._engine_literal_resolution(parsed, col) is LiteralResolution.FULL:
            return self._mirror_probe_value(parsed, col)

        if operator in LOWER_BOUND_OPERATORS:
            instant = self._round_bound_outward(parsed, col, is_upper=False)
        elif operator in UPPER_BOUND_OPERATORS:
            instant = self._round_bound_outward(parsed, col, is_upper=True)
        elif self._literal_is_coarser_than(parsed, col):
            return _UNMIRRORABLE
        else:
            instant = parsed

        return self._mirror_probe_value(instant, col)

    def _collect_partition_mirror_range(
        self,
        mapping: Optional["PartitionMapping"],
        sink: list[tuple[utils.FilterOperator, Any]],
        column_name: str,
        start_dttm: Optional[sa.DateTime],
        end_dttm: Optional[sa.DateTime],
        widen_bounds_by: Optional[relativedelta] = None,
    ) -> None:
        """
        Record a time range for mirroring onto the partition column.

        The bounds are adjusted first, by the same helper `get_time_filter` uses:
        the mirrored predicate has to describe the same instants as the
        timestamp predicate it stands in for, or the pruning is wrong by exactly
        the dataset's timezone offset -- silently.

        Either bound may be `None` for an open-ended range, in which case only
        the bound that exists is mirrored.

        Both bounds are recorded with the operators the real predicate uses,
        `>=` and `<`. Relaxing the strict one is `mirror_operator`'s job, at the
        single point where an operator becomes SQL -- which is also the point
        the preview endpoint goes through.

        `widen_bounds_by` is one grain bucket width, passed when the filter this
        stands in for compares a *truncated* column. The real predicate then
        keeps rows the raw bounds exclude, and widening both ends by one bucket
        is the smallest range guaranteed to contain all of them -- see the "Time
        grains" section of `superset.connectors.sqla.partition_mapping`.

        A widened range can also be wide enough to fail `_bounds_are_ordered`
        against a tighter filter on the same column. That fails open -- no
        mirroring, no pruning, no dropped rows.
        """
        if mapping is None or column_name != mapping.mapped_column:
            return
        if not mapping.mirrors(utils.FilterOperator.TEMPORAL_RANGE):
            return

        # Resolve the column so the offset adjustment sees the same type
        # `get_time_filter` does -- an offset the column's type cannot represent
        # is dropped, and the mirrored bounds have to agree with the originals.
        mapped_col = next(
            (col for col in self.columns if col.column_name == column_name), None
        )
        # The probe is the bound in the column's stored text, which describes a
        # text comparison. Where `get_time_filter` parses the column instead,
        # that text doesn't stand for the predicate, so don't mirror (no
        # pruning, no dropped rows).
        if mapped_col is not None and self.string_time_filter_template(mapped_col):
            return
        start_dttm, end_dttm = self.adjust_time_bounds(start_dttm, end_dttm, mapped_col)

        # Adjust first, then widen. `adjust_time_bounds` moves the naive UI
        # bounds into the frame the column is *stored* in, and the grain
        # truncation in the real predicate happens in that same frame, so the
        # bucket width has to be added there too. The two commute for the
        # hour-offset branch but not for the `ZoneInfo` one, where widening
        # across a DST boundary first lands an hour out.
        if widen_bounds_by is not None:
            if start_dttm is not None:
                start_dttm -= widen_bounds_by
            if end_dttm is not None:
                end_dttm += widen_bounds_by

        # Then round outward, to whatever the engine's literal resolves to.
        start_dttm, end_dttm = self._round_bounds_outward(
            start_dttm, end_dttm, mapped_col
        )

        # Converted last. The widening and rounding above are `datetime`
        # arithmetic, and the stored representation may be an integer.
        if start_dttm is not None:
            sink.append(
                (
                    utils.FilterOperator.GREATER_THAN_OR_EQUALS,
                    self._mirror_probe_value(start_dttm, mapped_col),
                )
            )
        if end_dttm is not None:
            sink.append(
                (
                    utils.FilterOperator.LESS_THAN,
                    self._mirror_probe_value(end_dttm, mapped_col),
                )
            )

    def _array_mirror_probe_value(
        self,
        value: Any,
        operator: utils.FilterOperator,
        element_type: Optional[utils.GenericDataType],
        db_engine_spec: builtins.type["BaseEngineSpec"],
    ) -> Any:
        """
        The array literal the real predicate compares, ready to probe with.

        On an array column the predicate is not built from `eq` at all: the
        branch below reads the raw `val`, parses the pasted literal into
        elements, coerces them to the array's element type and asks the engine
        spec for its own array syntax. Mirroring `eq` would probe the transform
        at a value the query never compares, so this reproduces that chain
        instead -- the mirror then probes exactly what the predicate holds.

        The result is SQL text rather than a value, because an array literal is
        an expression; `RawProbeValue` carries it and `build_probe_sql`
        substitutes rather than binds. Returns `None` when the engine spec
        claims multi-value columns without implementing a literal for them, or
        when an element has no literal the dialect can render -- a nested array
        such as ``[[1, 2]]`` -- which costs the query its pruning and nothing
        else.

        An element the driver and the engine would not spell the same way
        declines with `_UNMIRRORABLE_ESCAPING` instead, which the preview can
        explain. It has to be asked here: once the elements are inside the
        engine's own array syntax there is no single value left for
        `value_round_trips` to compare a parse against.
        """

        def literal(entry: Any) -> Any:
            elements = coerce_array_values(parse_array_literal(entry), element_type)
            if not all(
                value_round_trips(self.database, element) for element in elements
            ):
                return _UNMIRRORABLE_ESCAPING
            return raw_probe_value(
                self.database,
                db_engine_spec.array_literal(elements),
            )

        try:
            if operator in {utils.FilterOperator.IN, utils.FilterOperator.NOT_IN}:
                candidates = (
                    list(value) if isinstance(value, (list, tuple)) else [value]
                )
                members = tuple(literal(candidate) for candidate in candidates)
                # One element's problem is the whole list's, for the reason
                # `mirror_probe_request` gives: mirroring the rest would be
                # narrower than the filter.
                return next(
                    (member for member in members if is_unmirrorable(member)),
                    members,
                )
            return literal(value)
        except (NotImplementedError, sa.exc.CompileError):
            return None

    def _as_probe_input(self, value: Any) -> Any:
        """
        ``value`` in a form `build_probe_sql` can put into the probe.

        `filter_values_handler` returns engine SQL rather than a value for an
        epoch-millisecond bound on a temporal column -- what drill-to-detail and
        cross-filters send -- and SQL cannot be the value of a bind parameter.
        Carrying it as text lets the probe substitute it instead, exactly as the
        preview path's own coercion does and as an array literal needs.

        Text rather than the expression itself also matters for caching: the
        probe cache keys on `repr` of each value, and a `ColumnClause`'s default
        `repr` carries its memory address, so every request would miss.

        Returns `_UNRENDERABLE` when the engine cannot render the literal, which
        costs the query its pruning and nothing else -- the same thing the probe
        itself does on failure.

        Rendering is only half of what has to hold about a literal: whether the
        engine reads the rendered text back as the value the filter compares is
        asked separately, by `mirror_probe_request` through
        `partition_mapping.value_round_trips`.
        """

        def rendered(entry: Any) -> Any:
            if isinstance(entry, ColumnElement):
                return raw_probe_value(self.database, entry)
            return entry

        try:
            if isinstance(value, (list, tuple)):
                return type(value)(rendered(item) for item in value)
            return rendered(value)
        except Exception:  # pylint: disable=broad-except  # noqa: BLE001
            logger.warning(
                "Could not render a filter value for the partition mirror; "
                "queries will not prune",
                exc_info=True,
            )
            return _UNRENDERABLE

    def _collect_partition_mirror_filter(
        self,
        mapping: Optional["PartitionMapping"],
        sink: list[tuple[utils.FilterOperator, Any]],
        column_name: str,
        operator: utils.FilterOperator,
        value: Any,
    ) -> None:
        """
        Record a structured filter for mirroring onto the partition column.

        Only operators the mapping declares safe are recorded; see the operator
        matrix in `superset.connectors.sqla.partition_mapping`.

        The value itself is resolved by `mirror_probe_request`, which the preview
        endpoint calls too so that the two cannot answer differently.
        """
        if mapping is None or column_name != mapping.mapped_column:
            return
        if not mapping.mirrors(operator):
            return

        mapped_col = next(
            (col for col in self.columns if col.column_name == column_name), None
        )
        probe_value = self.mirror_probe_request(operator, value, mapped_col)
        if is_unmirrorable(probe_value):
            return
        sink.append((operator, probe_value))

    def mirror_probe_request(
        self,
        operator: utils.FilterOperator,
        value: Any,
        col: Optional["TableColumn"],
    ) -> Any:
        """
        ``value`` as the mirror may probe the transform at, or an `Unmirrorable`.

        The whole of what has to happen to a filter value before it can be
        probed, in one place because two callers need it: the chart query path,
        and the dataset editor's preview endpoint. The preview used to coerce the
        value and then probe it directly, so it reported a mirror for a request
        the chart path declines -- an owner was shown a valid predicate on a
        `DATE` mapped column whose equality filters never mirror at all.

        Routing per *value* rather than per Python type is what makes a bound
        widen and an equality decline whichever shape the value arrived in -- a
        `datetime` from drill-to-detail, or the raw string a simple filter binds.
        """
        # A decline the caller already made, passed through: the array branch
        # and the preview's own coercion both answer with an `Unmirrorable` of
        # their own, and re-reading it as a filter value here would lose the
        # reason the preview is about to explain.
        if is_unmirrorable(value):
            return value

        # First, and ahead of anything that reads the value as an instant: a
        # value `filter_values_handler` already turned into engine SQL is
        # carried as text from here on, and the probe has to receive exactly
        # that literal -- it is what the real predicate compares, so there is
        # nothing left to resolve about it. Idempotent, so a caller that has
        # already rendered its own values may still come through here.
        value = self._as_probe_input(value)
        if value is _UNRENDERABLE:
            return UNMIRRORABLE

        # Then, before any of the resolution rules: whether this database's
        # driver and engine would write the value down the same way. They do
        # not always -- see `partition_mapping.literal_round_trips` -- and a
        # value they disagree about is either probed as something nobody
        # filtered on or, where it closes its own quote, read as SQL. Its own
        # reason, because nothing about the column, the operator or the
        # transform is what went wrong, so none of the advice the resolution
        # branch carries applies.
        #
        # One member is the whole list's problem, as below: mirroring the rest
        # would be narrower than the filter.
        candidates = value if isinstance(value, (list, tuple)) else [value]
        if not all(
            value_round_trips(self.database, candidate) for candidate in candidates
        ):
            return UNMIRRORABLE_ESCAPING

        if operator == utils.FilterOperator.IN:
            if not isinstance(value, (list, tuple)) or not value:
                return UNMIRRORABLE
            if any(item is None for item in value):
                # A `None` in the list widens the real predicate to
                # `col IS NULL OR col IN (...)`. Mirroring only the non-null
                # members would be *narrower* than the original filter and
                # would drop rows it keeps. Checked before the conversion
                # below, which passes a `None` straight through and could not
                # be told apart from a value afterwards.
                return UNMIRRORABLE
            members = tuple(
                self._mirror_probe_input(operator, item, col) for item in value
            )
            if declined := next(
                (member for member in members if is_unmirrorable(member)), None
            ):
                # One member the engine compares more coarsely than the mirror
                # can be built from is the whole list's problem: dropping just
                # that member is the same narrowing the `None` guard above
                # refuses. So the list declines entire, carrying the first
                # member's reason -- the one an owner reading the preview would
                # have to fix first anyway.
                return declined
            return members

        if value is None:
            return UNMIRRORABLE
        return self._mirror_probe_input(operator, value, col)

    def _build_partition_mirror_predicates(
        self,
        mapping: "PartitionMapping",
        requests: list[tuple[utils.FilterOperator, Any]],
    ) -> list[ColumnElement]:
        """
        Resolve collected mirror requests into predicates on the partition column.

        Requests are deduplicated first: a chart can reach both collection points
        for the same column -- a `granularity` time filter *and* a
        `TEMPORAL_RANGE` ad-hoc filter on the same column is a routine Explore
        configuration -- and emitting the predicate twice is harmless SQL but
        makes "View query" surprising.
        """
        if not requests:
            return []

        deduped: list[tuple[utils.FilterOperator, Any]] = []
        seen: set[Any] = set()
        for operator, value in requests:
            # Keyed on the operator the mirror is *emitted* with, not the one
            # collected: a strict bound and its non-strict twin on the same
            # value build the same predicate, so they are the same request.
            key = (
                mirror_operator(operator),
                value if isinstance(value, Hashable) else repr(value),
            )
            if key not in seen:
                seen.add(key)
                deduped.append((operator, value))

        # Fail open. A mirror is only ever an optimisation the original
        # predicate already covers, so anything unexpected while building one
        # -- a third-party dialect shaped differently from SQLAlchemy's own was
        # the case that found this -- costs the query its pruning, not the
        # chart.
        try:
            return build_mirrored_predicates(cast("SqlaTable", self), mapping, deduped)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not build the partition filter mirror; the query will not prune",
                exc_info=True,
            )
            return []

    def is_calendar_date_column(
        self, time_col: Optional["TableColumn"], *, target_type: str | None = None
    ) -> bool:
        """Match calendar semantics to the representation used by SQL literals."""
        column_type = target_type or (time_col.type if time_col is not None else None)
        if column_type:
            sqla_type = self.db_engine_spec.get_sqla_column_type(column_type)
            if isinstance(sqla_type, sa.Date) and not isinstance(
                sqla_type, sa.DateTime
            ):
                return True
            # Native datetime conversion takes precedence over a string format,
            # just as it does in dttm_sql_literal.
            if self.db_engine_spec.convert_dttm(
                column_type, datetime(2000, 1, 1), db_extra=self.db_extra
            ):
                return False
        if time_col is None:
            return False
        return is_date_only_format(
            resolve_python_date_format(
                time_col.column_name, time_col.python_date_format, self.db_extra
            )
        )

    def adjust_time_bounds(
        self,
        start_dttm: Optional[sa.DateTime],
        end_dttm: Optional[sa.DateTime],
        time_col: Optional["TableColumn"] = None,
        *,
        target_type: str | None = None,
    ) -> tuple[Optional[sa.DateTime], Optional[sa.DateTime]]:
        """
        Apply the dataset's time-boundary adjustments to a pair of bounds.

        Explicit timestamp offsets identify instants and bypass Hour Offset.
        Explicit DATE bounds retain their calendar date. Naive bounds keep the
        dataset timezone or legacy Hour Offset interpretation described below.

        A configured `extra.timezone` (an IANA name, DST-aware) takes
        precedence: naive UI boundaries are interpreted in that zone and
        converted to UTC for comparison with UTC-stored data. When no timezone
        is configured, fall back to the legacy "Hour Offset" field instead:
        displayed values are shifted by +offset hours (see normalize_df /
        DateColumn in superset.utils.core), but the time filter compares raw
        stored values, so bounds are shifted by -offset to stay consistent with
        what's displayed (#104810).

        Extracted so callers that need the *adjusted* bounds for something other
        than building the clause -- partition filter mirroring resolves them
        against the engine -- see exactly the instants the clause compares
        against, rather than a copy of this logic that can drift.
        """
        tz = None
        if dataset_timezone := self._effective_timezone_name():
            tz = parse_dataset_zone(dataset_timezone)
            if tz is None:
                logger.warning(
                    "Invalid timezone %r in dataset extra; falling back to Hour "
                    "Offset if configured",
                    dataset_timezone,
                )
        column_type = target_type or (time_col.type if time_col is not None else None)
        is_date = self.is_calendar_date_column(time_col, target_type=target_type)
        sql_type = (
            self.db_engine_spec.get_sqla_column_type(column_type)
            if column_type
            else None
        )
        dates_stay = isinstance(sql_type, sa.Date) and not isinstance(
            sql_type, sa.DateTime
        )
        if self._holds_dates(
            column_type, time_col.python_date_format if time_col is not None else None
        ):
            # A resolved zone does not move a date kept as text either.
            is_date = dates_stay = True
        in_sql = feature_flag_manager.is_feature_enabled(FEATURE_FLAG)
        offset_hours: float = 0
        if tz is None and (offset_hours := getattr(self, "offset", 0) or 0):
            offset_hours = get_effective_hours_offset(
                self.db_engine_spec,
                column_type,
                offset_hours,
                db_extra=self.db_extra,
                python_date_format=resolve_python_date_format(
                    time_col.column_name, time_col.python_date_format, self.db_extra
                )
                if time_col is not None
                else None,
            )
        return (
            normalize_time_bound(
                start_dttm,
                dataset_timezone=tz,
                offset_hours=offset_hours,
                is_date=is_date and (dates_stay or start_dttm.utcoffset() is not None),
                snap_to_day=in_sql,
            )
            if start_dttm is not None
            else None,
            normalize_time_bound(
                end_dttm,
                dataset_timezone=tz,
                offset_hours=offset_hours,
                is_date=is_date and (dates_stay or end_dttm.utcoffset() is not None),
                snap_to_day=in_sql,
            )
            if end_dttm is not None
            else None,
        )

    def _refuse_merged_hours(
        self,
        buckets: Iterable[tuple[Any, Any]],
        ranges: Iterable[tuple[Any, Any]],
        columns_by_name: dict[str, "TableColumn"],
        can_split: bool,
    ) -> None:
        """
        Raise when a bucket would count two different hours as one: it is an hour
        or less, and clocks go back within the time range.

        :param buckets: the column and the time grain of each bucket
        :param ranges: the column and the ``(since, until)`` of each time range
        :param can_split: whether the caller accepts such buckets as instants
        """
        semantics = self.temporal_semantics
        zone = semantics.zone
        if zone is None or not semantics.sql_bucketing or not repeats_an_hour(zone):
            return
        for column, grain in buckets:
            time_col = columns_by_name.get(column)
            if not is_hour_or_less(grain) or (
                time_col is not None
                and self._holds_dates(time_col.type, time_col.python_date_format)
            ):
                continue
            bounds = [bound for name, bound in ranges if name == column]
            sinces = [to_instant(since, zone) for since, _until in bounds if since]
            untils = [to_instant(until, zone) for _since, until in bounds if until]
            if repeats_an_hour(
                zone, max(sinces, default=None), min(untils, default=None)
            ):
                # A local bucket has no UTC offset that could tell the hours apart.
                split = (
                    can_split
                    and self.db_engine_spec.supports_timezone_instants
                    and can_split_hours(zone, cast(str, grain))
                )
                error = RepeatedHourError if split else QueryObjectValidationError
                raise error(
                    _(
                        "Cannot group %(column)s by an hour or less in the time zone "
                        "%(zone)s when its time range includes a day on which clocks "
                        "go back: two different hours would be counted as one. Set a "
                        "time range on %(column)s without such a day, or choose a "
                        "longer time grain.",
                        column=column,
                        zone=semantics.zone_name,
                    )
                )

    def get_time_filter(  # pylint: disable=too-many-arguments
        self,
        time_col: "TableColumn",
        start_dttm: Optional[sa.DateTime],
        end_dttm: Optional[sa.DateTime],
        time_grain: Optional[str] = None,
        label: Optional[str] = "__time",
        template_processor: Optional[BaseTemplateProcessor] = None,
    ) -> Optional[ColumnElement]:
        col = (
            time_col.get_timestamp_expression(
                time_grain=time_grain,
                label=label,
                template_processor=template_processor,
            )
            if time_grain
            else self.convert_tbl_column_to_sqla_col(
                time_col, label=label, template_processor=template_processor
            )
        )

        if time_grain and self._sql_buckets_are_local(time_col):
            # The expression holds local buckets, so the bounds stay local too.
            zone = self.temporal_semantics.zone
            start_dttm, end_dttm = (
                bound.astimezone(zone).replace(tzinfo=None)
                if bound is not None and bound.utcoffset() is not None
                else bound
                for bound in (start_dttm, end_dttm)
            )
            return self._utc_range_clause(
                col, time_col, self._timestamp_sql_literal, start_dttm, end_dttm
            )

        if time_grain and self._sql_buckets_have_hours_offset(start_dttm, end_dttm):
            # The labels include the Hours offset, so the bucket must include it too:
            # moving the bounds instead would cut the edges of a day or a month.
            col = time_col.get_timestamp_expression(
                time_grain=time_grain,
                label=label,
                template_processor=template_processor,
                apply_dataset_offset=True,
            )
        else:
            start_dttm, end_dttm = self.adjust_time_bounds(
                start_dttm, end_dttm, time_col
            )
        col, literal = self._time_filter_operand(time_col, col, bool(time_grain))
        return self._utc_range_clause(col, time_col, literal, start_dttm, end_dttm)

    def _sql_buckets_have_hours_offset(self, *bounds: datetime | None) -> bool:
        """
        Whether ``bounds`` are labels of buckets that the engine shifted by the
        Hours offset. A bound with a UTC offset is an instant, not a label.
        """
        return bool(
            feature_flag_manager.is_feature_enabled(FEATURE_FLAG)
            and self.db_engine_spec.supports_temporal_column_shift
            and (getattr(self, "offset", 0) or 0) != 0
            and self.temporal_semantics.zone is None
            and not self._has_valid_dataset_timezone()
            and all(bound is None or bound.utcoffset() is None for bound in bounds)
        )

    def _sql_buckets_are_local(self, time_col: Optional["TableColumn"]) -> bool:
        """Whether a grained expression of ``time_col`` holds local wall time."""
        semantics = self.temporal_semantics
        return (
            semantics.zone is not None
            and semantics.sql_bucketing
            and not self._has_no_time_of_day(time_col)
        )

    def _has_no_time_of_day(self, time_col: Optional["TableColumn"]) -> bool:
        return time_col is not None and self._holds_dates(
            time_col.type, time_col.python_date_format
        )

    def _time_filter_operand(
        self,
        time_col: "TableColumn",
        col: ColumnElement,
        already_parsed: bool = False,
    ) -> tuple[ColumnElement, Callable[[datetime, "TableColumn"], str]]:
        """
        What a time filter on ``time_col`` compares, and how it writes its bounds.

        :param already_parsed: ``col`` is a time bucket, which parsed the column
        """
        if string_to_timestamp := self.string_time_filter_template(time_col):
            if not already_parsed:
                col = TimestampExpression(string_to_timestamp, col, type_=sa.DateTime())
            return col, self._timestamp_sql_literal
        return col, self.dttm_sql_literal

    def string_time_filter_template(self, time_col: "TableColumn") -> str | None:
        """
        The engine's conversion for a time range filter on ``time_col``, when it
        is a string column whose ``python_date_format`` doesn't sort as text.

        Text in a non-ISO format such as ``%d/%m/%Y`` doesn't sort in date
        order, so comparing it against bounds rendered in that format matches
        rows from other years. Where the engine can parse the column
        (`BaseEngineSpec.get_string_to_timestamp_template`), the filter compares
        timestamps instead. ISO formats, epoch formats and non-string columns
        keep the plain comparison, as do engines without a conversion.
        """
        pdf = time_col.python_date_format
        if not pdf or pdf in EPOCH_FORMATS or is_iso_python_date_format(pdf):
            return None
        # The same test the grain path uses before parsing the column.
        if not self.db_engine_spec.is_string_column_type(
            time_col.type, db_extra=self.db_extra
        ):
            return None
        return self.db_engine_spec.get_string_to_timestamp_template(pdf)

    def _timestamp_sql_literal(self, dttm: datetime, col: "TableColumn") -> str:
        """
        ``dttm`` as a ``TIMESTAMP`` (without time zone) literal, the type the
        parsed column has. A ``TIMESTAMP WITH TIME ZONE`` bound would make the
        engine compare both in the session time zone, where a DST gap can
        collapse a range.
        """
        if is_date_only_format(col.python_date_format):
            # The parsed value starts the finest unit the format holds (day, month
            # or year); cut the bound to it, as the text comparison of an ISO
            # column in that layout does.
            held = set(re.findall(r"%(.)", col.python_date_format or ""))
            dttm = dttm.replace(hour=0, minute=0, second=0, microsecond=0)
            if not held & set("djV"):
                dttm = dttm.replace(day=1)
                if not held & set("mbB"):
                    dttm = dttm.replace(month=1)
        return f"""CAST('{dttm.strftime("%Y-%m-%d %H:%M:%S.%f")}' AS TIMESTAMP)"""

    def _where_time_window(
        self,
        qry: Select,
        time_window: TimeWindow | None,
        cols: dict[str, "TableColumn"],
        template_processor: BaseTemplateProcessor,
    ) -> Select:
        """``qry`` limited to ``time_window`` (column, start, end), if any."""
        if time_window is None:
            return qry
        time_column, since, until = time_window
        time_filter = self.get_time_filter(
            time_col=cols[time_column],
            start_dttm=since,
            end_dttm=until,
            template_processor=template_processor,
        )
        return qry.where(time_filter) if time_filter is not None else qry

    def values_for_column(  # pylint: disable=too-many-locals # noqa: C901
        self,
        column_name: str,
        limit: int = 10000,
        denormalize_column: bool = False,
        array_elements: bool = False,
        search: str | None = None,
        time_window: TimeWindow | None = None,
    ) -> list[Any]:
        # denormalize column name before querying for values
        # unless disabled in the dataset configuration
        db_dialect = self.database.get_dialect()
        column_name_ = (
            self.database.db_engine_spec.denormalize_name(db_dialect, column_name)
            if denormalize_column
            else column_name
        )
        cols = {col.column_name: col for col in self.columns}
        target_col = cols[column_name_]
        tp = self.get_template_processor()
        tbl, cte = self.get_from_clause(tp)

        db_engine_spec = self.database.db_engine_spec
        value_expr = target_col.get_sqla_col(template_processor=tp)
        # For element-level operators (Contains any / Contains all) on a
        # multi-value (array) column, suggest the distinct **elements** rather
        # than distinct whole arrays by expanding the array first (e.g. ClickHouse
        # arrayJoin). Only when the engine supports arrays and the column is
        # actually an array column; otherwise fall back to whole-value suggestions.
        if array_elements and db_engine_spec.supports_multivalue_columns:
            col_spec = db_engine_spec.get_column_spec(native_type=target_col.type)
            if col_spec and col_spec.generic_type == GenericDataType.MULTI_VALUE:
                value_expr = db_engine_spec.array_explode(value_expr)

        qry = (
            sa.select(
                # The alias (label) here is important because some dialects will
                # automatically add a random alias to the projection because of the
                # call to DISTINCT; others will uppercase the column names. This
                # gives us a deterministic column name in the dataframe.
                value_expr.label("column_values")
            )
            .select_from(tbl)
            .distinct()
        )
        if search:
            qry = qry.where(build_like_predicate(value_expr, search))

        if limit:
            qry = qry.limit(limit)

        if self.fetch_values_predicate:
            qry = qry.where(self.get_fetch_values_predicate(template_processor=tp))

        qry = self._where_time_window(qry, time_window, cols, tp)

        rls_filters = self.get_sqla_row_level_filters(template_processor=tp)
        if rls_filters:
            qry = qry.where(and_(*rls_filters))

        with self.database.get_sqla_engine(
            catalog=self.catalog, schema=self.schema
        ) as engine:
            sql = str(qry.compile(engine, compile_kwargs={"literal_binds": True}))
            sql = self._apply_cte(sql, cte)

            # pylint: disable=protected-access
            if engine.dialect.identifier_preparer._double_percents:
                sql = sql.replace("%%", "%")

            sql = self.database.mutate_sql_based_on_config(sql)

            try:
                with engine.connect() as con:

                    def run_query(query_sql: str) -> pd.DataFrame:
                        return pd.read_sql_query(sql=self.text(query_sql), con=con)

                    if not self.sql:
                        # Physical-table dataset: the filter-values statement is
                        # generated by Superset, so a read-limit rejection (e.g.
                        # ClickHouse max_rows_to_read) is retried once with the
                        # engine's bounded-read override. Virtual datasets embed
                        # user-authored SQL and stay governed by operator read
                        # limits.
                        df = self.database.run_with_sampling_read_limit_retry(
                            sql, run_query
                        )
                    else:
                        df = run_query(sql)
                    # replace NaN with None to ensure it can be serialized to JSON
                    df = df.replace({np.nan: None})
                    return self._as_displayed(target_col, df["column_values"].to_list())
            except Exception as ex:
                # Both the connection checkout (e.g. a broken semantic-layer
                # backend failing its on-connect metadata query) and the
                # query itself can raise a raw DBAPI/SQLAlchemy error here.
                # Surface it as a typed, WARNING-level 4xx instead of letting
                # it escape as an unhandled 500 -- the cause is almost always
                # the datasource's own backend/config, not Superset's.
                # Connection-error templates that need context (hostname,
                # port, username) only the connection test supplies fall back
                # to the driver's own message inside ``extract_errors``.
                message = self.database.db_engine_spec.extract_errors(
                    ex, database_name=self.database.unique_name
                )[0].message
                raise SupersetGenericDBErrorException(
                    message, level=ErrorLevel.WARNING
                ) from ex

    def _as_displayed(self, column: "TableColumn", values: list[Any]) -> list[Any]:
        """
        Distinct values of ``column`` as a chart shows them.

        A filter reads a picked timestamp in the dataset zone. Text and epoch values
        are compared as they are stored, so they are returned as they are stored.
        """
        zone = self.temporal_semantics.zone
        if zone is None or not column.is_dttm or self._has_no_time_of_day(column):
            return values
        # An hour that happens twice shows the same local time for two instants.
        return list(
            dict.fromkeys(
                utc_to_local(value, zone) if isinstance(value, datetime) else value
                for value in values
            )
        )

    def validate_expression(
        self,
        expression: str,
        expression_type: SqlExpressionType = SqlExpressionType.WHERE,
    ) -> ValidationResultDict:
        """
        Validate a SQL expression against this datasource.

        :param expression: SQL expression to validate
        :param expression_type: Type of expression (column, metric, where, having)
        :return: Dict with validation result and any errors
        """

        from superset.sql_validators.base import SQLValidationAnnotation

        try:
            # Process template
            tp = self.get_template_processor()
            processed_expression = self._process_expression_template(expression, tp)

            # Apply the same parsing policy used for stored adhoc column and
            # metric expressions (single statement, no set operations, and no
            # sub-queries unless ALLOW_ADHOC_SUBQUERY is enabled), so expression
            # validation follows one policy across the query pipeline. Imported
            # locally to avoid a circular import with the connectors package.
            from superset.connectors.sqla.models import validate_stored_expression

            validate_stored_expression(
                self.database, self.catalog, self.schema or "", processed_expression
            )
            # Validate the query-time form of the expression, the one a chart
            # query would embed. A WHERE or HAVING expression is a condition,
            # and is parsed as one.
            if processed_expression:
                processed_expression = self._validate_stored_expression(
                    processed_expression,
                    predicate=expression_type
                    in (SqlExpressionType.WHERE, SqlExpressionType.HAVING),
                )

            # Build validation query
            tbl, cte = self.get_from_clause(tp)
            validation_query = self._build_validation_query(
                processed_expression, expression_type
            )

            # Execute validation
            return self._execute_validation_query(
                validation_query, tbl, cte or "", tp, processed_expression
            )
        except Exception as ex:
            # Convert any exception to validation error format
            error_msg = str(getattr(ex, "orig", ex))
            return ValidationResultDict(
                valid=False,
                errors=[
                    SQLValidationAnnotation(
                        message=error_msg,
                        line_number=1,
                        start_column=0,
                        end_column=len(expression),
                    ).to_dict()
                ],
            )

    def _process_expression_template(
        self, expression: str, tp: Optional[BaseTemplateProcessor]
    ) -> str:
        """Process expression through template processor. Raises on error."""
        if not tp:
            return expression

        if hasattr(tp, "process_template"):
            return tp.process_template(expression)
        return expression

    def _build_validation_query(
        self, expression: str, expression_type: SqlExpressionType
    ) -> Select:
        """Build validation query based on expression type. Raises on error."""
        if expression_type == SqlExpressionType.COLUMN:
            return sa.select(sa.literal_column(expression).label("test_col"))
        elif expression_type == SqlExpressionType.METRIC:
            return sa.select(sa.literal_column(expression).label("test_metric"))
        elif expression_type == SqlExpressionType.WHERE:
            return sa.select(sa.literal(1)).where(sa.text(expression))
        elif expression_type == SqlExpressionType.HAVING:
            dummy_col = sa.literal("A").label("dummy")
            return (
                sa.select(dummy_col)
                .group_by(sa.text("dummy"))
                .having(sa.text(expression))
            )
        else:
            raise ValueError(f"Unsupported expression type: {expression_type}")

    def _execute_validation_query(
        self,
        validation_query: Select,
        tbl: TableClause | Alias,
        cte: str,
        tp: Optional[BaseTemplateProcessor],
        expression: str,
    ) -> ValidationResultDict:
        """Execute validation query and return result."""
        # Add FROM clause and prevent execution
        validation_query = validation_query.select_from(tbl).where(sa.literal(False))

        # Apply row-level security filters
        rls_filters = self.get_sqla_row_level_filters(template_processor=tp)
        if rls_filters:
            validation_query = validation_query.where(and_(*rls_filters))

        with self.database.get_sqla_engine() as engine:
            sql = str(
                validation_query.compile(engine, compile_kwargs={"literal_binds": True})
            )
            sql = self._apply_cte(sql, cte)

            sql = self.database.mutate_sql_based_on_config(sql)

            # Execute to validate without fetching data
            with engine.connect() as con:
                con.execute(self.text(sql))

            return ValidationResultDict(valid=True, errors=[])

    def _validate_stored_expression(
        self, expression: str, *, predicate: bool = False
    ) -> str:
        return validate_stored_expression_at_query_time(
            expression,
            self.database,
            self.catalog,
            self.schema,
            self.db_engine_spec.engine,
            predicate=predicate,
        )

    def get_timestamp_expression(
        self,
        column: dict[str, Any],
        time_grain: Optional[str],
        label: Optional[str] = None,
        template_processor: Optional[BaseTemplateProcessor] = None,
    ) -> Union[TimestampExpression, Label]:
        """
        Return a SQLAlchemy Core element representation of self to be used in a query.

        :param column: column object
        :param time_grain: Optional time grain, e.g. P1Y
        :param label: alias/label that column is expected to have
        :param template_processor: template processor
        :return: A TimeExpression object wrapped in a Label if supported by db
        """
        label = label or utils.DTTM_ALIAS
        column_spec = self.db_engine_spec.get_column_spec(column.get("type"))
        type_ = column_spec.sqla_type if column_spec else sa.DateTime
        col = sa.column(column.get("column_name"), type_=type_)

        if template_processor:
            expression = template_processor.process_template(column["column_name"])
            expression = self._validate_stored_expression(expression)
            col = grouped_literal_column(
                expression,
                type_=type_,
                unwrap_atomic=True,
                engine=self.db_engine_spec.engine,
            )

        time_expr = self.db_engine_spec.get_timestamp_expr(col, None, time_grain)
        return self.make_sqla_column_compatible(time_expr, label)

    def convert_tbl_column_to_sqla_col(
        self,
        tbl_column: "TableColumn",
        label: Optional[str] = None,
        template_processor: Optional[BaseTemplateProcessor] = None,
    ) -> Column:
        label = label or tbl_column.column_name
        db_engine_spec = self.db_engine_spec
        column_spec = db_engine_spec.get_column_spec(
            tbl_column.type, db_extra=self.db_extra
        )
        type_ = column_spec.sqla_type if column_spec else None
        if expression := tbl_column.expression:
            if template_processor:
                try:
                    expression = template_processor.process_template(expression)
                except UndefinedError as ex:
                    raise QueryObjectValidationError(
                        _(
                            "Calculated column template error: %(msg)s",
                            msg=str(ex),
                        )
                    ) from ex
                except (
                    TemplateError,
                    SupersetSyntaxErrorException,
                    SupersetTemplateException,
                ) as ex:
                    if isinstance(ex, TemplateError):
                        error_msg = ex.message
                    elif isinstance(ex, SupersetSyntaxErrorException):
                        error_msg = str(ex.errors[0].message if ex.errors else ex)
                    else:  # SupersetTemplateException
                        error_msg = str(ex)
                    raise QueryObjectValidationError(
                        _(
                            "Error while rendering calculated column "
                            "expression: %(msg)s",
                            msg=error_msg,
                        )
                    ) from ex
                if expression != tbl_column.expression:
                    # Re-check the rendered expression before embedding it.
                    expression = validate_rendered_expression(
                        expression, self.database, self.catalog, self.schema
                    )
            expression = self._validate_stored_expression(expression)
            # Parenthesize calculated-column expressions so a bare boolean
            # operator (e.g. OR) inside the expression cannot leak into the
            # surrounding operator precedence when the column is used in a
            # SELECT/GROUP BY/ORDER BY, series-limit prequery, or JOIN ON.
            col = grouped_literal_column(expression, type_=type_)
        else:
            col = sa.column(
                db_engine_spec.prepare_identifier(
                    cast(str, tbl_column.column_name),
                    # SQL Lab ``Query`` datasources carry exact cursor column names.
                    exact_case=getattr(self, "is_virtual", True),
                ),
                type_=type_,
            )
        col = self.make_sqla_column_compatible(col, label)
        return col

    def get_sqla_query(  # pylint: disable=too-many-arguments,too-many-locals,too-many-branches,too-many-statements  # noqa: C901
        self,
        apply_fetch_values_predicate: bool = False,
        columns: Optional[list[Column]] = None,
        extras: Optional[dict[str, Any]] = None,
        filter: Optional[  # pylint: disable=redefined-builtin
            list[utils.QueryObjectFilterClause]
        ] = None,
        from_dttm: Optional[datetime] = None,
        granularity: Optional[str] = None,
        groupby: Optional[list[Column]] = None,
        inner_from_dttm: Optional[datetime] = None,
        inner_to_dttm: Optional[datetime] = None,
        is_rowcount: bool = False,
        is_timeseries: bool = True,
        is_window_totals: bool = False,
        metrics: Optional[list[Metric]] = None,
        orderby: Optional[list[OrderBy]] = None,
        order_desc: bool = True,
        to_dttm: Optional[datetime] = None,
        series_columns: Optional[list[Column]] = None,
        series_limit: Optional[int] = None,
        series_limit_metric: Optional[Metric] = None,
        group_others_when_limit_reached: bool = False,
        grouping_sets: Optional[list[list[str]]] = None,
        row_limit: Optional[int] = None,
        row_offset: Optional[int] = None,
        timeseries_limit: Optional[int] = None,
        timeseries_limit_metric: Optional[Metric] = None,
        time_shift: Optional[str] = None,
        execute_prequeries: bool = True,
        # Set False by callers that want the SQL's *shape* rather than the SQL
        # a chart would run -- `get_extra_cache_keys`, which reaches this before
        # the chart cache is even consulted. The mirrors cost a synchronous
        # warehouse probe, and they contribute nothing to `extra_cache_keys`.
        # Not in `SQLA_QUERY_KEYS`, so no request payload can set it.
        mirror_partition_filters: bool = True,
    ) -> SqlaQuery:
        """Build a chart query, optionally omitting execution of series prequeries.

        Cache-key extraction disables prequeries: only template side effects are
        needed, not the top-series rows used to constrain an executed chart.
        """
        if granularity not in self.dttm_cols and granularity is not None:
            granularity = self.main_dttm_col

        extras = extras or {}
        time_grain = extras.get("time_grain_sqla")

        # DB-specifc quoting for identifiers
        with self.database.get_sqla_engine() as engine:
            quote = engine.dialect.identifier_preparer.quote

        template_kwargs = {
            "columns": columns,
            "groupby": groupby,
            "metrics": metrics,
            "row_limit": row_limit,
            "row_offset": row_offset,
            "time_column": granularity,
            "time_grain": time_grain,
            "table_columns": [col.column_name for col in self.columns],
            "filter": filter,
        }
        columns = columns or []
        groupby = groupby or []
        rejected_adhoc_filters_columns: list[Union[str, ColumnTyping]] = []
        applied_adhoc_filters_columns: list[Union[str, ColumnTyping]] = []
        db_engine_spec = self.db_engine_spec
        series_column_labels = [
            db_engine_spec.make_label_compatible(column, self.database)
            for column in utils.get_column_names(
                columns=series_columns or [],
            )
        ]
        # deprecated, to be removed in 2.0
        if is_timeseries and timeseries_limit:
            series_limit = timeseries_limit
        series_limit_metric = series_limit_metric or timeseries_limit_metric
        template_kwargs.update(self.template_params_dict)
        extra_cache_keys: list[Any] = []
        template_kwargs["extra_cache_keys"] = extra_cache_keys
        removed_filters: list[str] = []
        applied_template_filters: list[str] = []
        template_kwargs["removed_filters"] = removed_filters
        template_kwargs["applied_filters"] = applied_template_filters
        template_processor = self.get_template_processor(**template_kwargs)
        prequeries: list[str] = []
        split_hours = bool((extras or {}).get(_INSTANT_BUCKETS_KEY))
        sql_shifted_temporal_labels: set[str] = BucketLabels(split_hours)
        orderby = orderby or []
        need_groupby = bool(metrics is not None or groupby)
        metrics = metrics or []

        # For backward compatibility
        if granularity not in self.dttm_cols and granularity is not None:
            granularity = self.main_dttm_col

        columns_by_name: dict[str, "TableColumn"] = {
            col.column_name: col for col in self.columns
        }

        metrics_by_name: dict[str, "SqlMetric"] = {
            m.metric_name: m for m in self.metrics
        }

        if not granularity and is_timeseries:
            raise QueryObjectValidationError(
                _(
                    "Datetime column not provided as part table configuration "
                    "and is required by this type of chart"
                )
            )
        if not metrics and not columns and not groupby:
            raise QueryObjectValidationError(_("Empty query?"))

        metrics_exprs: list[ColumnElement] = []
        for metric in metrics:
            if utils.is_adhoc_metric(metric):
                assert isinstance(metric, dict)
                metrics_exprs.append(
                    self.adhoc_metric_to_sqla(
                        metric=metric,
                        columns_by_name=columns_by_name,
                        template_processor=template_processor,
                    )
                )
            elif isinstance(metric, str) and metric in metrics_by_name:
                metrics_exprs.append(
                    metrics_by_name[metric].get_sqla_col(
                        template_processor=template_processor
                    )
                )
            else:
                raise QueryObjectValidationError(
                    _("Metric '%(metric)s' does not exist", metric=metric)
                )

        if metrics_exprs:
            main_metric_expr = metrics_exprs[0]
        else:
            main_metric_expr, label = literal_column("COUNT(*)"), "ccount"
            main_metric_expr = self.make_sqla_column_compatible(main_metric_expr, label)

        # To ensure correct handling of the ORDER BY labeling we need to reference the
        # metric instance if defined in the SELECT clause.
        # use the key of the ColumnClause for the expected label
        metrics_exprs_by_label = {m.key: m for m in metrics_exprs}
        metrics_exprs_by_expr = {str(m): m for m in metrics_exprs}
        adhoc_columns_by_label: dict[str, AdhocColumn] = {}
        for selected in columns:
            if not utils.is_adhoc_column(selected):
                continue
            selected_label = selected.get("label")
            if isinstance(selected_label, str) and selected_label:
                adhoc_columns_by_label[selected_label] = selected

        # Since orderby may use adhoc metrics, too; we need to process them first
        orderby_exprs: list[ColumnElement] = []
        orderby_is_column: list[bool] = []
        for orig_col, ascending in orderby:  # noqa: B007
            col: Union[AdhocMetric, ColumnElement] = orig_col
            is_column_ref = False
            if isinstance(col, dict):
                # process a copy, as the dict is shared with `QueryObject.orderby`
                # and `QueryContext.cache_values`; writing the processed expression
                # back would change the cache key of a rehydrated query context
                col = cast(AdhocMetric, dict(col))
                if col.get("sqlExpression"):
                    col["sqlExpression"] = self._process_metric_orderby_expression(
                        expression=col["sqlExpression"],
                        engine=self.database.backend,
                        schema=self.schema,
                        template_processor=template_processor,
                    )
                if utils.is_adhoc_metric(col):
                    # add adhoc sort by column to columns_by_name if not exists
                    # Pass the template processor so a SIMPLE adhoc metric that
                    # references a calculated column has that column's Jinja
                    # expression rendered, matching SELECT/WHERE/GROUP BY. This
                    # is a no-op for the SQL expression type, whose
                    # `sqlExpression` was already rendered above; `processed`
                    # only guards that branch.
                    col = self.adhoc_metric_to_sqla(
                        col,
                        columns_by_name,
                        template_processor=template_processor,
                        processed=True,
                    )
                    # use the existing instance, if possible
                    col = metrics_exprs_by_expr.get(str(col), col)
                    need_groupby = True
            elif col in metrics_exprs_by_label:
                col = metrics_exprs_by_label[col]
                need_groupby = True
            elif isinstance(col, str) and col in adhoc_columns_by_label:
                col, _unused = self.adhoc_column_to_sqla(
                    col=adhoc_columns_by_label[col],
                    template_processor=template_processor,
                    apply_dataset_offset=True,
                    sql_shifted_temporal_labels=sql_shifted_temporal_labels,
                )
                is_column_ref = True
            elif col in metrics_by_name:
                col = metrics_by_name[col].get_sqla_col(
                    template_processor=template_processor
                )
                need_groupby = True
            elif col in columns_by_name:
                col = self.convert_tbl_column_to_sqla_col(
                    columns_by_name[col], template_processor=template_processor
                )
                is_column_ref = True

            if isinstance(col, ColumnElement):
                orderby_exprs.append(col)
                orderby_is_column.append(is_column_ref)
            else:
                # Could not convert a column reference to valid ColumnElement
                raise QueryObjectValidationError(
                    _("Unknown column used in orderby: %(col)s", col=orig_col)
                )

        select_exprs: list[Union[Column, Label]] = []
        groupby_all_columns = {}
        groupby_series_columns = {}

        # filter out the pseudo column  __timestamp from columns
        columns = [col for col in columns if col != utils.DTTM_ALIAS]
        dttm_col = columns_by_name.get(granularity) if granularity else None

        if need_groupby:
            # dedup columns while preserving order
            columns = groupby or columns
            # Series-limit columns the level does not group by (a rollup level
            # of a grouping-sets fallback) still rank the join subquery, so
            # every level is limited to the same top series. They are resolved
            # like any column but neither selected nor grouped on.
            selected_labels = {
                db_engine_spec.make_label_compatible(name, self.database)
                for name in utils.get_column_names(columns=columns)
            }
            join_only_series_columns = (
                [
                    col
                    for col in series_columns or []
                    if db_engine_spec.make_label_compatible(
                        utils.get_column_name(col), self.database
                    )
                    not in selected_labels
                ]
                if series_limit and extras.get("series_limit_all_levels")
                else []
            )
            for selected, joins_only in [
                *((col, False) for col in columns),
                *((col, True) for col in join_only_series_columns),
            ]:
                if isinstance(selected, str):
                    # if groupby field/expr equals granularity field/expr
                    if selected == granularity:
                        table_col = columns_by_name[selected]
                        outer = table_col.get_timestamp_expression(
                            time_grain=time_grain,
                            label=selected,
                            template_processor=template_processor,
                            apply_dataset_offset=True,
                            sql_shifted_temporal_labels=sql_shifted_temporal_labels,
                        )
                    # if groupby field equals a selected column
                    elif selected in columns_by_name:
                        outer = self.convert_tbl_column_to_sqla_col(
                            columns_by_name[selected],
                            template_processor=template_processor,
                        )
                    else:
                        selected = self._process_select_expression(
                            expression=selected,
                            engine=self.database.backend,
                            schema=self.schema,
                            template_processor=template_processor,
                        )
                        outer = literal_column(f"({selected})")
                        outer = self.make_sqla_column_compatible(outer, selected)
                else:
                    outer, _unused = self.adhoc_column_to_sqla(
                        col=selected,
                        template_processor=template_processor,
                        apply_dataset_offset=True,
                        sql_shifted_temporal_labels=sql_shifted_temporal_labels,
                    )
                if joins_only:
                    groupby_series_columns[outer.name] = outer
                    continue
                groupby_all_columns[outer.name] = outer
                if (
                    is_timeseries and not series_column_labels
                ) or outer.name in series_column_labels:
                    groupby_series_columns[outer.name] = outer
                select_exprs.append(outer)
            if extras.get("series_limit_all_levels"):
                # The ranked subquery breaks metric ties by these columns, so
                # every level must list them in the same order to keep the same
                # groups: the series columns' order, as the native query uses.
                rank = {label: i for i, label in enumerate(series_column_labels)}
                groupby_series_columns = dict(
                    sorted(
                        groupby_series_columns.items(),
                        key=lambda item: rank.get(item[0], len(rank)),
                    )
                )
        elif columns:
            for selected in columns:
                # Resolve a known column directly to its ``TableColumn`` so that
                # multi-part identifiers (e.g. a BigQuery STRUCT field registered
                # with a dotted ``column_name`` such as ``a.b.c``) are quoted per
                # segment, matching the chart/groupby selection path above.
                # Without this, a registered string column falls through to the
                # ``quote()`` + ``_process_select_expression`` (sqlglot
                # ``sanitize_clause``) path below, which re-serializes the merged
                # identifier into a table-qualified form that no longer matches
                # ``columns_by_name`` and is emitted via ``literal_column``
                # as a single quoted name — breaking drill to detail / samples
                # queries on nested columns.
                # The guard fires for every registered physical column, not only
                # dotted ones; that is intentional — for a plain name like ``id``
                # the resolved column produces SQL identical to the fallback path.
                if isinstance(selected, str) and selected in columns_by_name:
                    select_exprs.append(
                        self.convert_tbl_column_to_sqla_col(
                            columns_by_name[selected],
                            label=selected,
                            template_processor=template_processor,
                        )
                    )
                    continue
                if is_adhoc_column(selected):
                    # Delegate to ``adhoc_column_to_sqla`` (same path as the
                    # ``need_groupby`` branch) so calculated columns are resolved
                    # via metadata lookup and their expression is inlined
                    # (#34784).
                    outer, _unused = self.adhoc_column_to_sqla(
                        col=selected,
                        template_processor=template_processor,
                        apply_dataset_offset=True,
                        sql_shifted_temporal_labels=sql_shifted_temporal_labels,
                    )
                    select_exprs.append(outer)
                    continue
                if isinstance(selected, str):
                    selected = self._process_select_expression(
                        expression=quote(selected),
                        engine=self.database.backend,
                        schema=self.schema,
                        template_processor=template_processor,
                    )
                    select_exprs.append(
                        self.make_sqla_column_compatible(
                            literal_column(selected), selected
                        )
                    )
            metrics_exprs = []

        time_filters = []

        # Partition filter mapping: mirror requests are collected here as
        # `(operator, value)` pairs and resolved in a single probe round trip
        # after the filter loop, rather than emitted inline at each of the eight
        # append sites. `None` when the dataset has no usable mapping.
        partition_mapping = resolve_partition_mapping(cast("SqlaTable", self))
        partition_mirror: list[tuple[utils.FilterOperator, Any]] = []
        # Requests derived from the main time window are collected a second
        # time against the *inner* window, because the series-limit ranking
        # subquery filters that window instead. On a time comparison the two
        # differ: `processing_time_offsets` shifts `from_dttm`/`to_dttm` to the
        # comparison period and leaves `inner_*` on the original. A mirror from
        # the outer window then demands partition keys from a period the
        # subquery's own time filter excludes, the ranking comes back empty, and
        # the join drops the comparison series entirely.
        partition_mirror_inner: list[tuple[utils.FilterOperator, Any]] = []

        # Process FROM clause early to populate removed_filters from virtual dataset
        # templates before we decide whether to add time filters
        tbl, cte = self.get_from_clause(template_processor)

        if self.temporal_semantics.sql_bucketing and not split_hours:
            buckets = [
                (col.get("sqlExpression"), col.get("timeGrain"))
                for col in columns
                if utils.is_adhoc_column(col)
                # Not a category that kept the time grain of an earlier axis.
                and get_column_name(col) in sql_shifted_temporal_labels
            ]
            if is_timeseries or granularity in columns:
                buckets.append((granularity, time_grain))
            self._refuse_merged_hours(
                buckets,
                [
                    (granularity, (from_dttm, to_dttm)),
                    *(
                        (
                            get_column_name(flt["col"]),
                            get_since_until_from_temporal_filter(
                                time_range=cast(str, flt["val"]),
                                column=get_column_name(flt["col"]),
                                time_shift=time_shift,
                                extras=extras,
                                datasource=self,
                            ),
                        )
                        for flt in filter or []
                        if flt.get("op") == utils.FilterOperator.TEMPORAL_RANGE
                        and isinstance(flt.get("val"), str)
                    ),
                ],
                columns_by_name,
                can_split=bool((extras or {}).get(SPLIT_HOURS_KEY)),
            )

        if granularity:
            if granularity not in columns_by_name or not dttm_col:
                raise QueryObjectValidationError(
                    _(
                        'Time column "%(col)s" does not exist in dataset',
                        col=granularity,
                    )
                )

            if is_timeseries:
                timestamp = dttm_col.get_timestamp_expression(
                    time_grain=time_grain,
                    template_processor=template_processor,
                    apply_dataset_offset=True,
                    sql_shifted_temporal_labels=sql_shifted_temporal_labels,
                )
                # always put timestamp as the first column
                select_exprs.insert(0, timestamp)
                groupby_all_columns[timestamp.name] = timestamp

            # Use main dttm column to support index with secondary dttm columns.
            if (
                self.always_filter_main_dttm
                and self.main_dttm_col in self.dttm_cols
                and self.main_dttm_col != dttm_col.column_name
                and self.main_dttm_col not in removed_filters
            ):
                _main_dttm_filter = self.get_time_filter(
                    time_col=columns_by_name[self.main_dttm_col],
                    start_dttm=from_dttm,
                    end_dttm=to_dttm,
                    template_processor=template_processor,
                )
                if _main_dttm_filter is not None:
                    time_filters.append(_main_dttm_filter)
                    # This block filters `main_dttm_col`, a *different* column
                    # from `dttm_col`. Checking only `dttm_col` below would miss
                    # it when the mapping tracks the main datetime column.
                    self._collect_partition_mirror_range(
                        partition_mapping,
                        partition_mirror,
                        self.main_dttm_col,
                        from_dttm,
                        to_dttm,
                    )
                    # Outer query only, and deliberately no inner counterpart.
                    # The series-limit subquery's time predicate is built on
                    # `dttm_col` (see `inner_time_filter` below), which this
                    # branch has already established is a *different* column
                    # from `main_dttm_col` -- so the subquery never carries a
                    # `main_dttm_col` predicate for a mirror to stand in for.
                    # Collecting one anyway made it the only predicate
                    # narrowing the ranking to a window nothing else in that
                    # subquery mentions, and which series came back "top"
                    # changed just because mapping was enabled.

            # Check if time filter should be skipped because it was handled in template.
            # Check both the actual column name and __timestamp alias
            should_skip_time_filter = (
                dttm_col.column_name in removed_filters
                or utils.DTTM_ALIAS in removed_filters
            )

            if not should_skip_time_filter:
                time_filter_column = self.get_time_filter(
                    time_col=dttm_col,
                    start_dttm=from_dttm,
                    end_dttm=to_dttm,
                    template_processor=template_processor,
                )
                if time_filter_column is not None:
                    time_filters.append(time_filter_column)
                    self._collect_partition_mirror_range(
                        partition_mapping,
                        partition_mirror,
                        dttm_col.column_name,
                        from_dttm,
                        to_dttm,
                    )
                    # The bounds the series-limit subquery's own time filter
                    # uses, which is the same expression it builds below --
                    # but only when it builds one. On a `time_groupby_inline`
                    # engine (ClickHouse, Databend, Elasticsearch, Kusto) the
                    # subquery is left unfiltered in time on purpose, so a
                    # mirror here would be the one predicate narrowing it to a
                    # window nothing else in that query mentions: the ranking
                    # would be computed over a different span from the one the
                    # engine was asked for, and which series come back "top"
                    # could change just because mapping is enabled.
                    #
                    # The window-*independent* filter mirrors are collected
                    # into both sinks above and stay -- those correspond to
                    # `where_clause_and`, which the subquery does receive.
                    if not db_engine_spec.time_groupby_inline:
                        self._collect_partition_mirror_range(
                            partition_mapping,
                            partition_mirror_inner,
                            dttm_col.column_name,
                            inner_from_dttm or from_dttm,
                            inner_to_dttm or to_dttm,
                        )

        # Always remove duplicates by column name, as sometimes `metrics_exprs`
        # can have the same name as a groupby column (e.g. when users use
        # raw columns as custom SQL adhoc metric).
        select_exprs = remove_duplicates(
            select_exprs + metrics_exprs, key=lambda x: x.name
        )

        # GROUPING SETS collapse (SIP.md, phase 3b): when the request supplies
        # rollup levels via `grouping_sets` and the engine supports it, compute
        # every level in one query and tag each row with GROUPING() markers so
        # the caller can split the result back per level. Strictly opt-in: with
        # `grouping_sets` unset the query is byte-identical to before.
        use_grouping_sets = bool(
            grouping_sets
            and groupby_all_columns
            and db_engine_spec.supports_grouping_sets
        )
        # Both the GROUPING() marker labels and the `grouping_sets` level
        # definitions sent by the frontend (see buildQuery.ts) are expressed in
        # terms of the column's logical/requested label (``.key``), not the
        # engine-mutated SQL alias (``.name``). BigQuery, for example, mangles
        # labels containing spaces (e.g. a Custom SQL column named "Test Row")
        # into something like "Test_Row_a1b2c3" for `.name`, while `.key` keeps
        # the original "Test Row". Keying by `.name` here would silently drop
        # such columns from every rollup level (the `col in ...` guard below),
        # producing an invalid ``GROUP BY GROUPING SETS`` clause that omits a
        # selected, non-aggregated column.
        groupby_columns_by_label = {
            gby_expr.key: gby_expr for gby_expr in groupby_all_columns.values()
        }
        if use_grouping_sets:
            # Route the marker through `make_sqla_column_compatible` like every
            # other selected column: the SQL-level alias is engine-mutated if
            # required (e.g. BigQuery rejects aliases with spaces), while
            # `.key` keeps the unmutated marker label so it lines up with the
            # `groupby_columns_by_label` keys above and with what the frontend
            # looks for when splitting the combined result back per level.
            select_exprs = select_exprs + [
                self.make_sqla_column_compatible(
                    sa.func.grouping(gby_expr), grouping_marker_label(label)
                )
                for label, gby_expr in groupby_columns_by_label.items()
            ]

        # Expected output columns
        labels_expected = [c.key for c in select_exprs]

        # Order by columns are "hidden" columns, some databases require them
        # always be present in SELECT if an aggregation function is used
        if not db_engine_spec.allows_hidden_orderby_agg:
            select_exprs = remove_duplicates(select_exprs + orderby_exprs)

        qry = sa.select(*select_exprs)

        if groupby_all_columns:
            if use_grouping_sets:
                gs_levels = [
                    [
                        groupby_columns_by_label[col]
                        for col in level
                        if col in groupby_columns_by_label
                    ]
                    for level in grouping_sets or []
                ]
                qry = qry.group_by(grouping_sets_clause(gs_levels))
            else:
                qry = qry.group_by(
                    *self._groupby_clause_exprs(groupby_all_columns.values())
                )

        where_clause_and: list[ColumnElement] = []
        having_clause_and: list[ColumnElement] = []

        for flt in filter or []:
            if not all(flt.get(s) for s in ["col", "op"]):
                continue
            flt_col = flt["col"]
            val = flt.get("val")
            flt_grain = flt.get("grain")
            filter_grain = flt_grain
            adhoc_filter_column: AdhocColumn | None = None
            op = utils.FilterOperator(flt["op"].upper())
            col_obj: Optional["TableColumn"] = None
            sqla_col: Optional[Column] = None
            adhoc_generic_type: Optional[GenericDataType] = None
            is_metric_filter = (
                False  # Track if this is a filter on a metric (needs HAVING clause)
            )
            # Track whether ``sqla_col`` was built from an adhoc expression
            # (inline dict or referenced by label), so it can be parenthesized
            # to guard operator precedence regardless of how it was referenced.
            is_adhoc_sqla_col = False
            # Native type of a dataset column an adhoc filter column refers to,
            # used to write temporal filter values as engine literals.
            adhoc_native_type: str | None = None
            axis_column = (
                adhoc_columns_by_label.get(flt_col)
                if flt_grain and isinstance(flt_col, str)
                else None
            )
            if flt_col == utils.DTTM_ALIAS and is_timeseries and dttm_col:
                col_obj = dttm_col
            elif (
                axis_column
                and axis_column.get("columnType") == "BASE_AXIS"
                and axis_column.get("timeGrain") == flt_grain
            ):
                # A filter on the x-axis label with the axis grain selects a
                # bucket of that axis. Compare against the axis column of this
                # query, which carries any Time Column override, so the filter
                # matches exactly the rows the axis groups into the bucket.
                adhoc_filter_column = axis_column
                sqla_col, adhoc_generic_type = self.adhoc_column_to_sqla(
                    col=axis_column,
                    template_processor=template_processor,
                    apply_dataset_offset=op != utils.FilterOperator.TEMPORAL_RANGE,
                )
                if axis_tbl_column := columns_by_name.get(axis_column["sqlExpression"]):
                    adhoc_native_type = axis_tbl_column.type
                    if op == utils.FilterOperator.TEMPORAL_RANGE:
                        # Range bounds need the axis's underlying column,
                        # including any Time Column override.
                        col_obj = axis_tbl_column
                elif isinstance(val, (int, float)) and not isinstance(val, bool):
                    # An expression axis has no native type to write an engine
                    # literal for: compare the naive ISO datetime instead of
                    # the epoch milliseconds of the bucket.
                    try:
                        val = (
                            datetime.fromtimestamp(val / 1000, tz=timezone.utc)
                            .replace(tzinfo=None)
                            .isoformat()
                        )
                    except (OverflowError, OSError, ValueError) as ex:
                        raise QueryObjectValidationError(
                            _(
                                "Invalid temporal filter value for column %(column)s",
                                column=get_column_name(flt_col),
                            )
                        ) from ex
                applied_adhoc_filters_columns.append(flt_col)
                is_adhoc_sqla_col = True
            elif is_adhoc_column(flt_col):
                adhoc_filter_column = cast(AdhocColumn, flt_col)
                if flt_col.get("columnType") == "BASE_AXIS":
                    filter_grain = flt_col.get("timeGrain")
                try:
                    sqla_col, adhoc_generic_type = self.adhoc_column_to_sqla(
                        cast("AdhocColumn", flt_col),
                        force_type_check=True,
                        template_processor=template_processor,
                        apply_dataset_offset=op != utils.FilterOperator.TEMPORAL_RANGE,
                    )
                    applied_adhoc_filters_columns.append(flt_col)
                    is_adhoc_sqla_col = True
                except ColumnNotFoundException:
                    rejected_adhoc_filters_columns.append(flt_col)
                    continue
            else:
                # Drill-to-detail filters can use verbose labels. Share their
                # resolution order with the RLS cache-key collector.
                col_obj = self._get_filter_column(cast(str, flt_col), columns_by_name)
                if (
                    col_obj is None
                    and isinstance(flt_col, str)
                    and flt_col in metrics_by_name
                ):
                    # Convert metric to SQLA column expression
                    sqla_col = metrics_by_name[flt_col].get_sqla_col(
                        template_processor=template_processor
                    )
                    is_metric_filter = True
                elif (
                    col_obj is None
                    and isinstance(flt_col, str)
                    and flt_col in adhoc_columns_by_label
                ):
                    adhoc_filter_column = adhoc_columns_by_label[flt_col]
                    if adhoc_filter_column.get("columnType") == "BASE_AXIS":
                        filter_grain = adhoc_filter_column.get("timeGrain")
                    sqla_col, _unused = self.adhoc_column_to_sqla(
                        col=adhoc_filter_column,
                        template_processor=template_processor,
                        apply_dataset_offset=op != utils.FilterOperator.TEMPORAL_RANGE,
                    )
                    if isinstance(sqla_col, ColumnElement):
                        applied_adhoc_filters_columns.append(flt_col)
                        is_adhoc_sqla_col = True

            # Check if this filter should be skipped because it was handled in
            # template. Special handling for __timestamp alias: check both the
            # alias and the actual column name
            filter_col_name = get_column_name(flt_col)
            should_skip_filter = filter_col_name in removed_filters
            if not should_skip_filter and flt_col == utils.DTTM_ALIAS and col_obj:
                # For __timestamp, also check if the actual datetime column was
                # removed
                should_skip_filter = col_obj.column_name in removed_filters

            if should_skip_filter:
                # Skip generating SQLA filter when the jinja template handles it.
                continue

            # Determine which clause list to use: HAVING for metrics, WHERE for columns
            # Metric filters use HAVING clause because they involve aggregate functions
            target_clause_list = (
                having_clause_and if is_metric_filter else where_clause_and
            )

            if col_obj or sqla_col is not None:
                if sqla_col is not None:
                    pass
                elif col_obj and filter_grain:
                    sqla_col = col_obj.get_timestamp_expression(
                        time_grain=filter_grain,
                        template_processor=template_processor,
                        # Bucket comparisons must use the grouping expression.
                        # Range bounds are shifted separately by get_time_filter.
                        apply_dataset_offset=op != utils.FilterOperator.TEMPORAL_RANGE,
                    )
                elif col_obj:
                    sqla_col = self.convert_tbl_column_to_sqla_col(
                        tbl_column=col_obj, template_processor=template_processor
                    )
                # Parenthesize adhoc SQL-expression columns (referenced inline
                # or by label) to prevent operator-precedence issues (e.g. an OR
                # in the expression breaking surrounding AND filters). Same
                # pattern as the extras.where wrapping added in PR #38183.
                # Registered calculated columns are already parenthesized by the
                # converters (convert_tbl_column_to_sqla_col / get_sqla_col), so
                # they no longer need wrapping here; the _is_parenthesized guard
                # avoids a redundant double-wrap for adhoc columns that reference
                # a saved calculated column.
                if (
                    sqla_col is not None
                    and is_adhoc_sqla_col
                    and not _is_parenthesized(sqla_col)
                ):
                    sqla_col = Grouping(sqla_col)
                col_type = col_obj.type if col_obj else adhoc_native_type
                col_spec = db_engine_spec.get_column_spec(native_type=col_type)
                is_multivalue_col = bool(
                    col_spec and col_spec.generic_type == GenericDataType.MULTI_VALUE
                )
                # Element type of an array column (e.g. Array(Int32) -> NUMERIC),
                # used to coerce filter values before building array expressions.
                array_element_type = (
                    db_engine_spec.get_array_element_type(col_type)
                    if is_multivalue_col
                    else None
                )
                is_list_target = op in (
                    utils.FilterOperator.IN,
                    utils.FilterOperator.NOT_IN,
                    utils.FilterOperator.CONTAINS_ANY,
                    utils.FilterOperator.CONTAINS_ALL,
                )

                col_advanced_data_type = col_obj.advanced_data_type if col_obj else ""

                if col_spec and not col_advanced_data_type:
                    target_generic_type = col_spec.generic_type
                elif adhoc_generic_type is not None and not col_advanced_data_type:
                    # Adhoc columns have no TableColumn metadata; fall back to
                    # the generic type resolved by adhoc_column_to_sqla so
                    # filter values get coerced to match the SQL expression
                    # (e.g. numeric IN-lists stay unquoted when the expression
                    # casts to BIGINT).
                    target_generic_type = adhoc_generic_type
                else:
                    target_generic_type = GenericDataType.STRING
                # Literal discovery predicates preserve whitespace and sentinel-like
                # strings. Keep values as SQLAlchemy data, never SQL/Jinja text.
                literal_filter = flt.get("is_literal") is True
                if literal_filter:
                    _validate_literal_filter_value(op, val)
                # Adhoc aliases absent from dataset metadata are not normalized
                # by _collect_dttm_labels, so their buckets have no pandas offset.
                offset_column = (
                    columns_by_name.get(utils.get_column_name(adhoc_filter_column))
                    if adhoc_filter_column
                    else col_obj
                )
                # Grained comparisons select a bucket whose label pandas shifted
                # for display, so the compared value must undo that shift.
                displayed_bucket_shifted = bool(
                    filter_grain
                    and offset_column is not None
                    and offset_column.is_dttm
                    and op in _DISPLAYED_BUCKET_OPERATORS
                )
                offset_hours, offset_zone = self._displayed_bucket_inversion(
                    shifted=displayed_bucket_shifted,
                    engine_shifts_in_sql=db_engine_spec.supports_temporal_column_shift,
                    date_column=self._has_no_time_of_day(offset_column),
                )
                if (
                    not filter_grain
                    and op in _DISPLAYED_BUCKET_OPERATORS
                    and self.temporal_semantics.zone is not None
                    and col_obj is not None
                    and col_obj.is_dttm
                    and not self._has_no_time_of_day(col_obj)
                ):
                    # Row-level results show this column in the dataset zone, so a
                    # naive value picked there is local.
                    offset_zone = self.temporal_semantics.zone_name
                # A zone-bucketed label is a RANGE of the bare column, not an
                # equality with one instant: see `_grain_bucket_range_clause`.
                bucket_time_col = col_obj
                if bucket_time_col is None and adhoc_filter_column is not None:
                    bucket_time_col = columns_by_name.get(
                        adhoc_filter_column.get("sqlExpression") or ""
                    )
                bucket_width = grain_bucket_width(filter_grain, db_engine_spec.engine)
                if (
                    displayed_bucket_shifted
                    and offset_zone is not None
                    and self.temporal_semantics.sql_bucketing
                    and bucket_time_col is not None
                    and bucket_time_col.is_dttm
                    and bucket_width is not None
                    # Labels its buckets with their last day, not their first.
                    and filter_grain not in _WEEK_ENDING_GRAINS
                    and literal_filter is False
                    and (
                        bucket_range := self._grain_bucket_range_clause(
                            time_col=bucket_time_col,
                            op=op,
                            val=val,
                            width=bucket_width,
                            template_processor=template_processor,
                        )
                    )
                    is not None
                ):
                    target_clause_list.append(bucket_range)
                    continue
                buckets_are_local = (
                    displayed_bucket_shifted
                    and self._sql_buckets_are_local(offset_column)
                )
                eq = (
                    val
                    if literal_filter
                    else self.filter_values_handler(
                        values=val,
                        operator=op,
                        target_generic_type=target_generic_type,
                        # A bucket made in the zone is a naive local timestamp, so
                        # the label is compared as it is.
                        target_native_type=(
                            "TIMESTAMP" if buckets_are_local else col_type
                        ),
                        is_list_target=is_list_target,
                        db_engine_spec=db_engine_spec,
                        db_extra=self.literal_db_extra(),
                        temporal_offset_hours=offset_hours,
                        temporal_timezone=None if buckets_are_local else offset_zone,
                    )
                )
                if op in {
                    utils.FilterOperator.IN,
                    utils.FilterOperator.NOT_IN,
                } and not isinstance(eq, (tuple, list)):
                    # A missing or null value (``val`` absent or ``None``)
                    # leaves ``eq`` as ``None``. Reject it before any branch
                    # (advanced data types, array columns, plain IN) uses it,
                    # rather than dropping the filter, which would widen the
                    # results.
                    raise QueryObjectValidationError(
                        _(
                            "Filter value is required for the IN / NOT IN "
                            "operator on column %(column)s",
                            column=get_column_name(flt_col),
                        )
                    )

                if literal_filter and target_generic_type == GenericDataType.BOOLEAN:
                    # Spark/Databricks drivers bind Python booleans as integers.
                    # Keep the engine's explicit SQL boolean representation while
                    # avoiding the legacy string/sentinel normalization above.
                    if isinstance(eq, (list, tuple)):
                        eq = [
                            db_engine_spec.coerce_boolean_for_sql(value)
                            if type(value) is bool
                            else value
                            for value in eq
                        ]
                    elif type(eq) is bool:
                        eq = db_engine_spec.coerce_boolean_for_sql(eq)

                # Hoisted above the mirror collection below, which has to
                # record the values the real predicate *binds*. SQLAlchemy
                # infers an `IN` bind's type from the first element, so a mixed
                # int/float list has to be widened before binding or every
                # later float is truncated (see #33206). The `IN` branch did
                # this itself, 100-odd lines down and by rebinding `eq` -- so
                # the mirror had already copied the unwidened values and probed
                # the transform at a number the query never compares.
                #
                # Scoped to the operators whose branch did it, so that moving
                # the call changes when it runs and not what it applies to:
                # `CONTAINS_ANY`/`CONTAINS_ALL` are list targets too and were
                # never widened. Literal filters skip it as that branch did:
                # their `IN` binds each member as its own typed literal, and
                # widening would round an exact integer above 2^53.
                if (
                    not literal_filter
                    and target_generic_type == utils.GenericDataType.NUMERIC
                    and op in {utils.FilterOperator.IN, utils.FilterOperator.NOT_IN}
                    and isinstance(eq, (list, tuple))
                ):
                    eq = normalize_mixed_numbers(eq)

                # Mirror onto the partition column. This single site covers
                # ad-hoc filters, dashboard native filters and cross-filters,
                # because they all arrive as entries in `filter`. `eq` rather
                # than the raw `val`: it is the value the real predicate binds,
                # which is only true because every rewrite of `eq` -- the
                # literal boolean coercion and the numeric widening above --
                # runs before this rather than inside the branches below.
                # `TEMPORAL_RANGE` is collected in its own branch below, where
                # the range has been resolved into a pair of bounds.
                #
                # A grain makes the real predicate compare the *truncated*
                # column, so the raw value no longer describes the rows it
                # matches: drill-to-detail sends `==` on a bucket start, which
                # every row in the bucket satisfies once truncated. Mirroring it
                # raw would keep only the bucket's first instant.
                #
                # Grained ranges do mirror, by widening (see the TEMPORAL_RANGE
                # branch below). The same trick is deferred rather than unsafe
                # here: `==` on a bucket would have to become a two-sided range,
                # which needs a monotonic transform -- `EQUALS` mirrors without
                # one today -- and a parse back into a datetime; and a grained
                # `IN` would need a union of buckets, which this sink cannot
                # express because its entries are AND-ed.
                if (
                    col_obj is not None
                    and op != utils.FilterOperator.TEMPORAL_RANGE
                    and not filter_grain
                ):
                    mirror_value: Any = eq
                    if is_multivalue_col and op in _ARRAY_LITERAL_OPERATORS:
                        # The array branch below never looks at `eq`; it builds
                        # an engine array literal out of the raw `val`. Mirror
                        # that same literal, or nothing.
                        mirror_value = self._array_mirror_probe_value(
                            val, op, array_element_type, db_engine_spec
                        )

                    # Window-independent, so both sinks get it. The subquery
                    # filters a different time window but the same everything
                    # else, and this filter is in `where_clause_and` for both.
                    for sink in (partition_mirror, partition_mirror_inner):
                        self._collect_partition_mirror_filter(
                            partition_mapping,
                            sink,
                            col_obj.column_name,
                            op,
                            mirror_value,
                        )

                # Get ADVANCED_DATA_TYPES from config when needed
                ADVANCED_DATA_TYPES = app.config.get("ADVANCED_DATA_TYPES", {})  # noqa: N806

                if (
                    col_advanced_data_type != ""
                    and feature_flag_manager.is_feature_enabled(
                        "ENABLE_ADVANCED_DATA_TYPES"
                    )
                    and col_advanced_data_type in ADVANCED_DATA_TYPES
                ):
                    values = eq if is_list_target else [eq]  # type: ignore
                    bus_resp: AdvancedDataTypeResponse = ADVANCED_DATA_TYPES[
                        col_advanced_data_type
                    ].translate_type(
                        {
                            "type": col_advanced_data_type,
                            "values": values,
                        }
                    )
                    if bus_resp["error_message"]:
                        raise AdvancedDataTypeResponseError(
                            _(bus_resp["error_message"])
                        )

                    translated_filter = ADVANCED_DATA_TYPES[
                        col_advanced_data_type
                    ].translate_filter(sqla_col, op, bus_resp["values"])
                    # Negations keep NULL rows unless the operand itself is NULL,
                    # which a plugin may translate on its own (``IS NOT NULL``).
                    if (op == utils.FilterOperator.NOT_EQUALS and eq is not None) or (
                        op == utils.FilterOperator.NOT_IN
                        and isinstance(eq, (list, tuple))
                        and all(value is not None for value in eq)
                    ):
                        translated_filter = keep_null_rows(
                            sqla_col, translated_filter, db_engine_spec
                        )
                    target_clause_list.append(translated_filter)
                elif is_multivalue_col and op in _ARRAY_LITERAL_OPERATORS:
                    # Whole-array (column-level) comparison against array
                    # literal(s). The value is a pasted array literal like
                    # ``['a', 'b']`` (parsed into elements): ``col = ['a', 'b']``
                    # for = / !=; for IN / NOT IN each entered value is one such
                    # array literal (``col IN (['a'], ['b'])``).
                    if op in {
                        utils.FilterOperator.EQUALS,
                        utils.FilterOperator.NOT_EQUALS,
                    }:
                        literal = db_engine_spec.array_literal(
                            coerce_array_values(
                                parse_array_literal(val), array_element_type
                            )
                        )
                        if op == utils.FilterOperator.NOT_EQUALS:
                            cond = keep_null_rows(
                                sqla_col, sqla_col != literal, db_engine_spec
                            )
                        else:
                            cond = sqla_col == literal
                    else:
                        candidates: list[Any] = (
                            list(val) if isinstance(val, (list, tuple)) else [val]
                        )
                        cond = sqla_col.in_(
                            [
                                db_engine_spec.array_literal(
                                    coerce_array_values(
                                        parse_array_literal(candidate),
                                        array_element_type,
                                    )
                                )
                                for candidate in candidates
                            ]
                        )
                        if op == utils.FilterOperator.NOT_IN:
                            cond = keep_null_rows(sqla_col, ~cond, db_engine_spec)
                    target_clause_list.append(cond)
                elif op in {
                    utils.FilterOperator.IN,
                    utils.FilterOperator.NOT_IN,
                }:
                    # CONTAINS_ANY/CONTAINS_ALL also produce a list ``eq`` (they
                    # are in ``is_list_target``), but are element-level array ops
                    # handled by their own branch below — not IN.
                    # Non-list values were rejected right after
                    # ``filter_values_handler`` above.
                    assert isinstance(eq, (tuple, list))
                    if len(eq) == 0:
                        raise QueryObjectValidationError(
                            _("Filter value list cannot be empty")
                        )

                    # A non-literal `eq` was already normalized where it was
                    # produced, so that the partition mirror could record the
                    # same values this binds -- see the comment there. A literal
                    # `eq` skips that widening and is bound member by member.

                    if literal_filter:
                        # Each literal keeps its SQL type; a mixed numeric list must
                        # not inherit the type of its first bind parameter.
                        values_without_none = [
                            value
                            if isinstance(value, ColumnElement)
                            else sa.literal(value)
                            for value in eq
                            if value is not None
                        ]
                        literal_condition = sqla_col.in_(values_without_none)
                        if any(v is None for v in eq):
                            literal_condition = or_(
                                sqla_col.is_(None), literal_condition
                            )
                        target_clause_list.append(
                            ~literal_condition
                            if op == utils.FilterOperator.NOT_IN
                            else literal_condition
                        )
                        continue
                    if len(eq) > len(
                        eq_without_none := [x for x in eq if x is not None]
                    ):
                        is_null_cond = sqla_col.is_(None)
                        if eq:
                            cond = or_(is_null_cond, sqla_col.in_(eq_without_none))
                        else:
                            cond = is_null_cond
                        if op == utils.FilterOperator.NOT_IN:
                            cond = ~cond
                    else:
                        cond = sqla_col.in_(eq)
                        if op == utils.FilterOperator.NOT_IN:
                            # ``NULL NOT IN (...)`` is not true (three-valued
                            # logic), so a plain negation would also drop NULL
                            # rows. Only the listed values are meant to be
                            # excluded, so keep NULL rows unless NULL itself is
                            # in the list (handled above).
                            cond = or_(
                                db_engine_spec.handle_null_filter(
                                    sqla_col, utils.FilterOperator.IS_NULL
                                ),
                                ~cond,
                            )
                    target_clause_list.append(cond)
                elif op in {
                    utils.FilterOperator.IS_NULL,
                    utils.FilterOperator.IS_NOT_NULL,
                }:
                    target_clause_list.append(
                        db_engine_spec.handle_null_filter(sqla_col, op)
                    )
                elif op in {
                    utils.FilterOperator.IS_EMPTY,
                    utils.FilterOperator.IS_NOT_EMPTY,
                }:
                    # Element-level array operators: length(col) == 0 / > 0.
                    if target_generic_type != GenericDataType.MULTI_VALUE:
                        raise QueryObjectValidationError(
                            _(
                                "The %(op)s operator is only supported for "
                                "multi-value (array) columns.",
                                op=op,
                            )
                        )
                    length_expr = db_engine_spec.array_length(sqla_col)
                    if op == utils.FilterOperator.IS_EMPTY:
                        target_clause_list.append(length_expr == 0)
                    else:
                        target_clause_list.append(length_expr > 0)
                elif op in {
                    utils.FilterOperator.LENGTH_EQUALS,
                    utils.FilterOperator.LENGTH_GREATER_THAN,
                    utils.FilterOperator.LENGTH_LESS_THAN,
                    utils.FilterOperator.LENGTH_GREATER_THAN_OR_EQUALS,
                    utils.FilterOperator.LENGTH_LESS_THAN_OR_EQUALS,
                }:
                    # Length filter: compare the array's element count to a
                    # number, e.g. length(col) > 2.
                    if target_generic_type != GenericDataType.MULTI_VALUE:
                        raise QueryObjectValidationError(
                            _(
                                "The %(op)s operator is only supported for "
                                "multi-value (array) columns.",
                                op=op,
                            )
                        )
                    number = utils.cast_to_num(eq)  # type: ignore[arg-type]
                    if number is None:
                        raise QueryObjectValidationError(
                            _("The Length filter requires a numeric value.")
                        )
                    length_expr = db_engine_spec.array_length(sqla_col)
                    length_comparisons = {
                        utils.FilterOperator.LENGTH_EQUALS: length_expr == number,
                        utils.FilterOperator.LENGTH_GREATER_THAN: length_expr > number,
                        utils.FilterOperator.LENGTH_LESS_THAN: length_expr < number,
                        utils.FilterOperator.LENGTH_GREATER_THAN_OR_EQUALS: length_expr
                        >= number,
                        utils.FilterOperator.LENGTH_LESS_THAN_OR_EQUALS: length_expr
                        <= number,
                    }
                    target_clause_list.append(length_comparisons[op])
                elif op == utils.FilterOperator.IS_TRUE:
                    target_clause_list.append(
                        db_engine_spec.handle_boolean_filter(sqla_col, op, True)
                    )
                elif op == utils.FilterOperator.IS_FALSE:
                    target_clause_list.append(
                        db_engine_spec.handle_boolean_filter(sqla_col, op, False)
                    )
                else:
                    if (
                        op
                        not in {
                            utils.FilterOperator.EQUALS,
                            utils.FilterOperator.NOT_EQUALS,
                        }
                        and eq is None
                    ):
                        raise QueryObjectValidationError(
                            _(
                                "Must specify a value for filters "
                                "with comparison operators"
                            )
                        )
                    if op in {
                        utils.FilterOperator.EQUALS,
                        utils.FilterOperator.NOT_EQUALS,
                        utils.FilterOperator.GREATER_THAN,
                        utils.FilterOperator.LESS_THAN,
                        utils.FilterOperator.GREATER_THAN_OR_EQUALS,
                        utils.FilterOperator.LESS_THAN_OR_EQUALS,
                    }:
                        comparison = db_engine_spec.handle_comparison_filter(
                            sqla_col, op, eq
                        )
                        # ``!= NULL`` already means IS NOT NULL; any other operand
                        # only excludes its own value, so NULL rows stay.
                        if op == utils.FilterOperator.NOT_EQUALS and eq is not None:
                            comparison = keep_null_rows(
                                sqla_col, comparison, db_engine_spec
                            )
                        target_clause_list.append(comparison)
                    elif op in {
                        utils.FilterOperator.ILIKE,
                        utils.FilterOperator.LIKE,
                        utils.FilterOperator.NOT_LIKE,
                        utils.FilterOperator.NOT_ILIKE,
                    }:
                        # An adhoc column has no native type here, so fall
                        # back to the SQLAlchemy type of the expression, which
                        # carries the dataset column's type when it refers to one.
                        like_sqla_type = (
                            col_spec.sqla_type
                            if col_spec
                            else getattr(sqla_col, "type", None)
                        )
                        # NULL rows are identified on the column itself, not on
                        # its string cast.
                        null_check_col = sqla_col
                        if needs_string_cast_for_like(
                            target_generic_type, col_type, like_sqla_type
                        ):
                            sqla_col = sa.cast(sqla_col, sa.String)

                        if op == utils.FilterOperator.LIKE:
                            target_clause_list.append(sqla_col.like(eq))
                        elif op == utils.FilterOperator.ILIKE:
                            if literal_filter:
                                if (
                                    target_generic_type != GenericDataType.STRING
                                    or not isinstance(eq, str)
                                ):
                                    raise QueryObjectValidationError(
                                        _(
                                            "Literal substring filters require "
                                            "a string column and value"
                                        )
                                    )
                                target_clause_list.append(
                                    build_native_like_predicate(
                                        sqla_col, eq, db_engine_spec
                                    )
                                )
                            else:
                                target_clause_list.append(sqla_col.ilike(eq))
                        elif op == utils.FilterOperator.NOT_LIKE:
                            target_clause_list.append(
                                keep_null_rows(
                                    null_check_col,
                                    sqla_col.not_like(eq),
                                    db_engine_spec,
                                )
                            )
                        else:
                            target_clause_list.append(
                                keep_null_rows(
                                    null_check_col,
                                    sqla_col.not_ilike(eq),
                                    db_engine_spec,
                                )
                            )
                    elif op in {
                        utils.FilterOperator.CONTAINS_ANY,
                        utils.FilterOperator.CONTAINS_ALL,
                    }:
                        # Element-level array membership. Enforce the target is
                        # actually a multi-value (array) column (only classified
                        # MULTI_VALUE on an array-capable engine), guarding against
                        # payloads that bypass the UI gating.
                        if target_generic_type != GenericDataType.MULTI_VALUE:
                            raise QueryObjectValidationError(
                                _(
                                    "The %(op)s operator is only supported for "
                                    "multi-value (array) columns.",
                                    op=op,
                                )
                            )
                        array_values: list[Any] = coerce_array_values(
                            list(eq) if isinstance(eq, (list, tuple)) else [eq],
                            array_element_type,
                        )
                        if op == utils.FilterOperator.CONTAINS_ANY:
                            target_clause_list.append(
                                db_engine_spec.array_contains_any(
                                    sqla_col, array_values
                                )
                            )
                        else:
                            target_clause_list.append(
                                db_engine_spec.array_contains_all(
                                    sqla_col, array_values
                                )
                            )
                    elif (
                        op == utils.FilterOperator.TEMPORAL_RANGE
                        and isinstance(eq, str)
                        and col_obj is not None
                    ):
                        _since, _until = get_since_until_from_temporal_filter(
                            time_range=eq,
                            column=get_column_name(flt_col),
                            time_shift=time_shift,
                            extras=extras,
                            datasource=self,
                            time_range_normalizer=get_time_range_normalizer(
                                self, col_obj.column_name
                            ),
                        )
                        _temporal_filter = self.get_time_filter(
                            time_col=col_obj,
                            start_dttm=_since,
                            end_dttm=_until,
                            time_grain=flt_grain,
                            label=sqla_col.key,
                            template_processor=template_processor,
                        )
                        if _temporal_filter is not None:
                            target_clause_list.append(_temporal_filter)
                            # A grained range truncates the column before
                            # comparing, so a row in the final partial bucket
                            # satisfies `DATE_TRUNC(...) < until` while the raw
                            # upper bound excludes it. Which direction a grain
                            # rounds is not knowable from the duration -- "week
                            # ending Saturday" rounds forward -- but the
                            # displacement is bounded by the
                            # grain's own bucket width either way, so widening
                            # both bounds by one bucket is never narrower than
                            # the real predicate. A grain whose SQL an operator
                            # supplied has no width we know, and still skips.
                            #
                            #
                            # A local bucket is longer than its width in UTC when
                            # clocks go back in it, such as a day of 25 hours.
                            widen_by = grain_bucket_width(
                                flt_grain, db_engine_spec.engine
                            )
                            if (
                                widen_by is not None
                                and self.temporal_semantics.sql_bucketing
                                and not self.temporal_semantics.needs_no_conversion
                            ):
                                widen_by = (
                                    None
                                    if clocks_go_back_too_far(
                                        (_since, _until),
                                        widen_by,
                                        self.temporal_semantics.zone,
                                    )
                                    else widen_by + CLOCKS_GO_BACK_AT_MOST
                                )
                            if not flt_grain or widen_by is not None:
                                # Both sinks, with the *same* bounds. These come
                                # from the filter's own `_since`/`_until`, and
                                # `processing_time_offsets` rewrites that
                                # filter's value to the shifted window -- so the
                                # shifted filter is itself in `where_clause_and`
                                # and reaches the subquery unchanged. Mirroring
                                # it to the inner window instead would make the
                                # mirror disagree with the predicate it stands
                                # in for, which is the one thing a mirror may
                                # never do.
                                for sink in (
                                    partition_mirror,
                                    partition_mirror_inner,
                                ):
                                    self._collect_partition_mirror_range(
                                        partition_mapping,
                                        sink,
                                        col_obj.column_name,
                                        _since,
                                        _until,
                                        widen_bounds_by=widen_by,
                                    )
                    else:
                        raise QueryObjectValidationError(
                            _("Invalid filter operation type: %(op)s", op=op)
                        )
            else:
                # col_obj is None and sqla_col is None - column not found!
                # Silently skip - this can happen for removed columns or invalid filters
                pass
        where_clause_and += self.get_sqla_row_level_filters(template_processor)
        if extras:
            where = extras.get("where")
            if where:
                where = self._process_select_expression(
                    expression=where,
                    engine=self.database.backend,
                    schema=self.schema,
                    template_processor=template_processor,
                )
                where_clause_and += [Grouping(self.text(where))]
            having = extras.get("having")
            if having:
                having = self._process_select_expression(
                    expression=having,
                    engine=self.database.backend,
                    schema=self.schema,
                    template_processor=template_processor,
                )
                having_clause_and += [Grouping(self.text(having))]

        # The mirrors go on last, so the snapshot taken here is everything the
        # outer query and the series-limit ranking subquery agree about: row
        # level security, the extras `where`, every filter. The two disagree
        # about exactly the mirrors, and subtracting them again later is not an
        # option -- `==` on a SQLAlchemy expression builds a new expression
        # rather than answering a question, so the list cannot be filtered by
        # identity.
        where_clause_and_without_mirrors = list(where_clause_and)
        inner_partition_mirror_predicates: list[Any] = []
        if partition_mapping is not None and mirror_partition_filters:
            partition_mirror_predicates = self._build_partition_mirror_predicates(
                partition_mapping,
                partition_mirror,
            )
            # Reused rather than rebuilt when both windows ask for the same
            # thing, which is every query that is not a time comparison.
            # Building twice costs a second probe round trip.
            inner_partition_mirror_predicates = (
                partition_mirror_predicates
                if partition_mirror_inner == partition_mirror
                else self._build_partition_mirror_predicates(
                    partition_mapping,
                    partition_mirror_inner,
                )
            )
            where_clause_and += partition_mirror_predicates

        if apply_fetch_values_predicate and self.fetch_values_predicate:
            qry = qry.where(
                self.get_fetch_values_predicate(template_processor=template_processor)
            )

        if granularity:
            if time_filters or where_clause_and:
                qry = qry.where(and_(*(time_filters + where_clause_and)))
        elif where_clause_and:
            qry = qry.where(and_(*where_clause_and))
        if having_clause_and:
            qry = qry.having(and_(*having_clause_and))

        def _reconstruct_others_query(
            condition_factory: Callable[[str, Any], Any],
        ) -> tuple[Select, list[Any], dict[str, Any], list[ColumnElement]]:
            updated_select_exprs, updated_groupby_columns = (
                self._apply_series_others_grouping(
                    select_exprs,
                    groupby_all_columns,
                    groupby_series_columns,
                    condition_factory,
                )
            )
            rebuilt_qry = sa.select(*updated_select_exprs)
            if updated_groupby_columns:
                rebuilt_qry = rebuilt_qry.group_by(
                    *self._groupby_clause_exprs(updated_groupby_columns.values())
                )
            rebuilt_qry = self._reapply_query_filters(
                rebuilt_qry,
                apply_fetch_values_predicate,
                template_processor,
                granularity,
                time_filters,
                where_clause_and,
                having_clause_and,
            )
            updated_orderby_exprs = self._remap_series_others_orderby_exprs(
                orderby_exprs,
                orderby_is_column,
                updated_select_exprs,
                updated_groupby_columns,
                groupby_series_columns,
            )
            return (
                rebuilt_qry,
                updated_select_exprs,
                updated_groupby_columns,
                updated_orderby_exprs,
            )

        def _ranked_limit_subquery(
            tbl: Any,
            groupby_columns: dict[str, Any],
            limit: int,
            order_expr: Optional[ColumnElement],
            null_safe: bool,
        ) -> Select:
            """Build the subquery keeping the top ``limit`` groups ranked by metric.

            Shared by the series-limit and rollup row-limit paths so the inner
            aliases, time filter, ranking direction and NULL markers stay in sync.
            """
            # Some dialects require ORDER BY expressions to also be selected;
            # others (e.g. Vertica) require a unique inner alias.
            inner_main_metric_expr = self.make_sqla_column_compatible(
                main_metric_expr, "mme_inner__"
            )
            inner_groupby_exprs = []
            inner_select_exprs = []
            for gby_name, gby_obj in groupby_columns.items():
                inner = self.make_sqla_column_compatible(gby_obj, gby_name + "__")
                inner_groupby_exprs.append(inner)
                inner_select_exprs.append(inner)
            inner_select_exprs += [inner_main_metric_expr]
            if null_safe:
                inner_select_exprs.append(
                    self.make_sqla_column_compatible(
                        sa.literal(1), SERIES_LIMIT_MATCH_COLUMN
                    )
                )
                inner_select_exprs.append(
                    self.make_sqla_column_compatible(
                        # MAX() makes this an aggregate: a bare expression over
                        # the group-by expressions is rejected by MySQL under
                        # ONLY_FULL_GROUP_BY.
                        sa.func.max(
                            sa.case(
                                (
                                    or_(
                                        *(
                                            (
                                                inner.element
                                                if isinstance(inner, Label)
                                                else inner
                                            ).is_(None)
                                            for inner in inner_groupby_exprs
                                        )
                                    ),
                                    1,
                                ),
                                else_=0,
                            )
                        ),
                        SERIES_LIMIT_HAS_NULL_COLUMN,
                    )
                )
            subq = sa.select(*inner_select_exprs).select_from(tbl)
            inner_time_filter = []
            if dttm_col and not db_engine_spec.time_groupby_inline:
                _inner_filter = self.get_time_filter(
                    time_col=dttm_col,
                    start_dttm=inner_from_dttm or from_dttm,
                    end_dttm=inner_to_dttm or to_dttm,
                    template_processor=template_processor,
                )
                if _inner_filter is not None:
                    inner_time_filter = [_inner_filter]
            # The mirrors swapped for the inner window's own, since the time
            # filter just built describes that window.
            subq = subq.where(
                and_(
                    *(
                        where_clause_and_without_mirrors
                        + inner_partition_mirror_predicates
                        + inner_time_filter
                    )
                )
            )
            subq = subq.group_by(*self._groupby_clause_exprs(inner_groupby_exprs))
            ob = inner_main_metric_expr if order_expr is None else order_expr
            direction = sa.desc if order_desc else sa.asc
            # The group columns break metric ties at the cutoff: the subquery is
            # joined twice below, and without a deterministic order each join
            # could pick different winners among tied groups.
            subq = subq.order_by(direction(ob), *inner_groupby_exprs)
            return subq.limit(limit)

        def _null_safe_ranked_join(
            tbl: Any, subq: Select, groupby_columns: dict[str, Any]
        ) -> tuple[Any, ColumnElement]:
            """Join the ranked subquery back NULL-safe, returning the joined table
            and a predicate true exactly for rows in a kept group.

            A NULL group can rank in the top groups, and plain ``=`` never matches
            NULL. ``IS NOT DISTINCT FROM`` is not an option: PostgreSQL cannot hash
            or merge join on it (~20x slower nested loop) and some engines lack it.
            So join twice: a plain-equality hash join for non-NULL groups, and a
            portable ``= OR both IS NULL`` join gated on a has-NULL flag for NULL
            groups.
            """
            subq_alias = subq.alias(SERIES_LIMIT_SUBQ_ALIAS)
            null_subq_alias = subq.alias(SERIES_LIMIT_NULL_SUBQ_ALIAS)
            on_clause = [
                gby_obj == subq_alias.c[gby_name + "__"]
                for gby_name, gby_obj in groupby_columns.items()
            ]
            null_on_clause = [
                sa.case(
                    (
                        or_(
                            *(gby_obj.is_(None) for gby_obj in groupby_columns.values())
                        ),
                        1,
                    ),
                    else_=2,
                )
                == null_subq_alias.c[SERIES_LIMIT_HAS_NULL_COLUMN],
                *(
                    or_(
                        gby_obj == null_subq_alias.c[gby_name + "__"],
                        and_(
                            gby_obj.is_(None),
                            null_subq_alias.c[gby_name + "__"].is_(None),
                        ),
                    )
                    for gby_name, gby_obj in groupby_columns.items()
                ),
            ]
            tbl = tbl.join(subq_alias, and_(*on_clause), isouter=True).join(
                null_subq_alias, and_(*null_on_clause), isouter=True
            )
            # A row matched a kept group iff either join's marker survived;
            # checking a series column cannot tell a matched NULL group from an
            # unmatched row (and engines filling unmatched columns with type
            # defaults instead of NULL would keep every group).
            match = or_(
                subq_alias.c[SERIES_LIMIT_MATCH_COLUMN] == 1,
                null_subq_alias.c[SERIES_LIMIT_MATCH_COLUMN] == 1,
            )
            return tbl, match

        # Bound a GROUPING SETS rollup to the chart's row limit (#47655): join the
        # top `row_limit` leaf groups back under every level (see UPDATING.md).
        if (
            use_grouping_sets
            and row_limit
            and not series_limit
            and groupby_all_columns
            and db_engine_spec.allows_joins
            and db_engine_spec.allows_subqueries
        ):
            leaf_subq = _ranked_limit_subquery(
                tbl, groupby_all_columns, row_limit, None, null_safe=True
            )
            tbl, leaf_match = _null_safe_ranked_join(
                tbl, leaf_subq, groupby_all_columns
            )
            qry = qry.where(leaf_match)

        if series_limit and groupby_series_columns:
            if db_engine_spec.allows_joins and db_engine_spec.allows_subqueries:
                ob = None
                if series_limit_metric:
                    ob = self._get_series_orderby(
                        series_limit_metric=series_limit_metric,
                        metrics_by_name=metrics_by_name,
                        columns_by_name=columns_by_name,
                        template_processor=template_processor,
                    )
                # Engines whose joins only accept plain equalities (Druid)
                # cannot run the NULL-safe second join; they keep the single
                # plain-equality join, without the marker columns.
                null_safe_series_join = getattr(
                    db_engine_spec, "supports_series_limit_null_join", True
                )
                subq = _ranked_limit_subquery(
                    tbl,
                    groupby_series_columns,
                    series_limit,
                    ob,
                    null_safe_series_join,
                )

                if null_safe_series_join:
                    tbl, match = _null_safe_ranked_join(
                        tbl, subq, groupby_series_columns
                    )
                    if group_others_when_limit_reached:

                        def _create_join_condition(col_name: str, expr: Any) -> Any:
                            return match

                        qry, select_exprs, groupby_all_columns, orderby_exprs = (
                            _reconstruct_others_query(_create_join_condition)
                        )
                    else:
                        qry = qry.where(match)
                else:
                    # Single plain-equality join: LEFT JOIN when grouping others,
                    # INNER JOIN otherwise. A NULL-containing top series does not
                    # match and folds into "Others" (or is dropped) -- the tradeoff
                    # for engines that cannot run the second join.
                    subq_alias = subq.alias(SERIES_LIMIT_SUBQ_ALIAS)
                    on_clause = [
                        gby_obj == subq_alias.c[gby_name + "__"]
                        for gby_name, gby_obj in groupby_series_columns.items()
                    ]
                    tbl = tbl.join(
                        subq_alias,
                        and_(*on_clause),
                        isouter=group_others_when_limit_reached,
                    )
                    if group_others_when_limit_reached:

                        def _create_join_condition(col_name: str, expr: Any) -> Any:
                            # The subquery keys its columns by the expected label,
                            # which differs from the SQL alias when shortened.
                            subq_col = subq_alias.c[col_name + "__"]
                            return subq_col.is_not(None)

                        qry, select_exprs, groupby_all_columns, orderby_exprs = (
                            _reconstruct_others_query(_create_join_condition)
                        )
            else:
                prequery_orderby = orderby
                if series_limit_metric:
                    prequery_orderby = [
                        (
                            self._get_series_orderby(
                                series_limit_metric=series_limit_metric,
                                metrics_by_name=metrics_by_name,
                                columns_by_name=columns_by_name,
                                template_processor=template_processor,
                            ),
                            not order_desc,
                        )
                    ]

                if execute_prequeries:
                    # run prequery to get top groups
                    prequery_obj: QueryObjectDict = {
                        "is_timeseries": False,
                        "row_limit": series_limit,
                        "metrics": metrics,
                        "granularity": granularity,
                        "groupby": groupby,
                        "from_dttm": inner_from_dttm or from_dttm,
                        "to_dttm": inner_to_dttm or to_dttm,
                        "filter": filter or [],
                        "orderby": prequery_orderby,
                        "extras": extras,
                        "columns": get_non_base_axis_columns(columns),
                        "order_desc": True,
                    }

                    result = self.query(prequery_obj)
                    prequeries.append(result.query)
                    dimensions = [
                        c
                        for c in result.df.columns
                        if c not in metrics and c in groupby_series_columns
                    ]
                    top_groups = self._get_top_groups(
                        result.df, dimensions, groupby_series_columns, columns_by_name
                    )

                    if group_others_when_limit_reached:
                        # Apply Others grouping using the refactored method
                        def _create_top_groups_condition(
                            col_name: str, expr: Any
                        ) -> Any:
                            return top_groups

                        qry, select_exprs, groupby_all_columns, orderby_exprs = (
                            _reconstruct_others_query(_create_top_groups_condition)
                        )
                    else:
                        # Original behavior: filter to only top groups
                        qry = qry.where(top_groups)

        qry = self._apply_orderby_and_limits(
            qry,
            select_exprs,
            orderby_exprs,
            orderby,
            row_limit,
            row_offset,
            use_grouping_sets,
            quote,
        )

        qry = qry.select_from(tbl)
        self.rename_shadowing_aliases(qry)

        if is_rowcount:
            if not db_engine_spec.allows_subqueries:
                raise QueryObjectValidationError(
                    _("Database does not support subqueries")
                )
            label = "rowcount"
            col = self.make_sqla_column_compatible(literal_column("COUNT(*)"), label)
            qry = sa.select(col).select_from(qry.alias("rowcount_qry"))
            labels_expected = [label]
        elif is_window_totals:
            # The denominators of "Row limit" percentages on a paged chart: each
            # metric summed over the same ordered, limited rows the pages are
            # cut from. SUM skips NULLs, as the unpaged sum treats them as 0.
            # The SUM keeps the engine's result type: on SQL Server an INT total
            # above 2**31 - 1 raises an overflow error rather than a wrong value.
            if not db_engine_spec.allows_subqueries:
                raise QueryObjectValidationError(
                    _("Database does not support subqueries")
                )
            if not db_engine_spec.get_allows_alias_in_select(self.database):
                # The outer SUMs reference the inner metrics by their alias.
                raise QueryObjectValidationError(
                    _(
                        "Percentages over the row limit of a paged table are "
                        "not supported on this database."
                    )
                )
            # Reference the inner metrics by their (engine-adjusted) alias, not
            # through the derived table's column collection: engines that add
            # ORDER BY expressions to SELECT can select a dimension twice under
            # one name, which that collection refuses to build. A column bound
            # to the derived table is quoted and escaped once by the compiler.
            window = qry.alias("window_qry")
            sums = [
                self.make_sqla_column_compatible(
                    sa.func.sum(sa.column(metric.name, _selectable=window)),
                    metric.key,
                )
                for metric in metrics_exprs
            ]
            qry = sa.select(*sums).select_from(window)
            labels_expected = [metric.key for metric in metrics_exprs]

        filter_columns = [
            col
            for flt in filter or []
            if (col := flt.get("col")) and not is_adhoc_column(col)
        ]
        column_names = self.column_names if filter_columns else []
        rejected_filter_columns = [
            col
            for col in filter_columns
            if col not in column_names and col not in applied_template_filters
        ] + rejected_adhoc_filters_columns

        applied_filter_columns = [
            col
            for col in filter_columns
            if col in column_names or col in applied_template_filters
        ] + applied_adhoc_filters_columns

        return SqlaQuery(
            applied_template_filters=applied_template_filters,
            cte=cte,
            applied_filter_columns=applied_filter_columns,
            rejected_filter_columns=rejected_filter_columns,
            extra_cache_keys=extra_cache_keys,
            labels_expected=labels_expected,
            sqla_query=qry,
            prequeries=prequeries,
            sql_shifted_temporal_labels=sql_shifted_temporal_labels,
        )
