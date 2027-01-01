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
from __future__ import annotations

import builtins
import logging
from collections import defaultdict
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cache
from typing import Any, cast, Optional, TYPE_CHECKING, Union
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import pandas as pd
import sqlalchemy as sa
from flask import current_app
from flask_appbuilder import Model
from flask_babel import gettext as __, lazy_gettext as _
from jinja2.exceptions import TemplateError, UndefinedError
from markupsafe import escape, Markup
from sqlalchemy import (
    and_,
    Boolean,
    Column,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    inspect,
    Integer,
    or_,
    String,
    Table as DBTable,
    Text,
)
from sqlalchemy.engine.base import Connection
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import (
    backref,
    declared_attr,
    foreign,
    Mapped,
    Query,
    reconstructor,
    relationship,
    RelationshipProperty,
)
from sqlalchemy.orm.mapper import Mapper
from sqlalchemy.schema import Index, UniqueConstraint
from sqlalchemy.sql import column, ColumnElement, literal_column, quoted_name, table
from sqlalchemy.sql.elements import ColumnClause, TextClause
from sqlalchemy.sql.expression import Label
from sqlalchemy.sql.selectable import Alias, TableClause
from sqlalchemy.types import JSON
from superset_core.common.models import Dataset as CoreDataset

from superset import db, is_feature_enabled, security_manager
from superset.charts.query_mode import is_tree_query_mode
from superset.common.db_query_status import QueryStatus
from superset.connectors.sqla.partition_mapping import (
    contains_jinja,
    declares_array_type,
    epoch_mapping_refusal,
    equality_mirrors_safely,
    has_active_advanced_data_type,
    is_transform_active,
    known_mirror_verdict,
    mirrorable_operators,
    MirrorVerdictScope,
    partition_mapping_supported,
    raw_instant_refusal,
    resolve_partition_mapping,
    value_round_trips,
)
from superset.connectors.sqla.utils import (
    _has_jinja_markers,
    get_columns_description,
    get_physical_table_metadata,
    get_virtual_table_metadata,
)
from superset.constants import EPOCH_FORMATS
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    reuse_discovered_default_schema,
    TimestampExpression,
)
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    ColumnNotFoundException,
    DatasetInvalidPermissionEvaluationException,
    QueryClauseValidationException,
    QueryObjectValidationError,
    SupersetException,
    SupersetGenericDBErrorException,
    SupersetParseError,
    SupersetSecurityException,
    SupersetSyntaxErrorException,
    SupersetTemplateException,
)
from superset.explorables.base import TimeGrainDict
from superset.explorables.capabilities import (
    declared_capabilities,
    ExplorableCapabilities,
    project_operation_flags,
    sql_capabilities,
)
from superset.jinja_context import (
    BaseTemplateProcessor,
    DEFAULT_PROCESSORS,
    ExtraCache,
    get_template_processor,
    get_template_processors,
    JinjaTemplateProcessor,
)
from superset.models.annotations import Annotation
from superset.models.core import Database
from superset.models.helpers import (
    _is_temporal_column,
    AuditMixinNullable,
    CertificationMixin,
    ExploreMixin,
    get_effective_hours_offset,
    grouped_literal_column,
    ImportExportMixin,
    QueryResult,
    resolve_python_date_format,
    SoftDeleteMixin,
    SQLA_QUERY_KEYS,
    validate_adhoc_subquery,
    validate_rendered_expression,
    validate_stored_expression_at_query_time,
)
from superset.models.slice import Slice
from superset.models.sql_types.base import CurrencyType
from superset.sql.metric_normalization import normalize_custom_metric
from superset.sql.parse import sanitize_clause, SQLStatement, Table
from superset.subjects.models import sqlatable_editors, Subject
from superset.superset_typing import (
    AdhocColumn,
    AdhocMetric,
    DatasetColumnData,
    DatasetMetricData,
    ExplorableData,
    Metric,
    QueryObjectDict,
    ResultSetColumnType,
    TimeWindow,
)
from superset.utils import core as utils, json
from superset.utils.backports import StrEnum
from superset.utils.jinja_blocks import strip_jinja_blocks
from superset.utils.sqlalchemy_events import (
    DeleteListenerDeclaration,
    DeleteListenerEffect,
    register_delete_listener,
)
from superset.utils.temporal_semantics import (
    BucketLabels,
    is_hour_or_less,
    TemporalSemantics,
)

if TYPE_CHECKING:
    from superset.utils.rls import RLSSchema

config = current_app.config  # Backward compatibility for tests
metadata = Model.metadata  # pylint: disable=no-member
logger = logging.getLogger(__name__)
VIRTUAL_TABLE_ALIAS = "virtual_table"
# Chart cache key marker for results whose query embedded the query-time form
# of a fetch values predicate. Change the version when that form changes.
FETCH_VALUES_PREDICATE_QUERY_TIME_CACHE_KEY = "fetch_values_predicate_query_time:1"

# a non-exhaustive set of additive metrics
ADDITIVE_METRIC_TYPES = {
    "count",
    "sum",
    "doubleSum",
}
ADDITIVE_METRIC_TYPES_LOWER = {op.lower() for op in ADDITIVE_METRIC_TYPES}


@dataclass
class MetadataResult:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)


def _default_unset_column_flags(column: TableColumn) -> None:
    """Default *column*'s ``groupby`` and ``filterable`` flags when unset.

    A column sync runs this on every column the source reports. A newly
    discovered column, or a legacy row whose flags were never written,
    gets both enabled; a flag the dataset owner turned off stays off.
    """
    if column.groupby is None:
        column.groupby = True
    if column.filterable is None:
        column.filterable = True


def _is_calculated_column(column: TableColumn) -> bool:
    """Return whether *column* is a user-defined virtual column.

    ``fetch_metadata`` keeps calculated columns that the source table does
    not list. Engine specs such as Trino also store an ``expression`` on
    expanded nested ``ROW`` fields, whose name is the dotted path (e.g.
    ``metadata.uuid``) and whose expression is always that same path
    quoted per-part (e.g. ``"metadata"."uuid"``). Those are still physical
    columns: if the source no longer lists them they must be dropped so
    chart cache keys invalidate. A user-authored calculated column can
    also have a dotted name, so the dot alone cannot be the signal; only
    drop columns whose expression matches Trino's quoted-path pattern for
    its own name. See #43918.
    """
    if not column.expression:
        return False
    name = column.column_name or ""
    quoted_path = ".".join(f'"{part}"' for part in name.split("."))
    return column.expression != quoted_path


def _without_shadowed_nested_fields(
    new_columns: list[ResultSetColumnType],
    old_columns_by_name: dict[str, TableColumn],
) -> list[ResultSetColumnType]:
    """Drop expanded nested fields named like an existing calculated column.

    Such calculated columns (e.g. ``calendar.day`` on a BigQuery STRUCT) are
    user-defined and must keep their expression; ``fetch_metadata`` adds them
    back with the other calculated columns.
    """
    return [
        col
        for col in new_columns
        if not (
            col.get("nested_field")
            and (old_column := old_columns_by_name.get(col["column_name"]))
            and _is_calculated_column(old_column)
        )
    ]


METRIC_FORM_DATA_PARAMS = [
    "metric",
    "metric_2",
    "metrics",
    "metrics_b",
    "percent_metrics",
    "secondary_metric",
    "size",
    "timeseries_limit_metric",
    "x",
    "y",
]

COLUMN_FORM_DATA_PARAMS = [
    "all_columns",
    "all_columns_x",
    "columns",
    "entity",
    "groupby",
    "order_by_cols",
    "series",
]

# Display controls exclude filter and sort dependencies, which still belong in
# the full-access dataset payload but must not contribute chart display labels.
DISPLAY_METRIC_LIST_PARAMS = (
    "metrics",
    "metrics_b",
    "percent_metrics",
    "tooltip_metrics",
)
DISPLAY_METRIC_PARAMS = (
    "metric",
    "metric_2",
    "secondary_metric",
    "size",
    "x",
    "y",
    "left_metric",
    "right_metric",
    "open",
    "close",
    "high",
    "low",
)
DISPLAY_COLUMN_LIST_PARAMS = (
    "all_columns",
    "columns",
    "groupby",
    "groupby_b",
    "groupbyRows",
    "groupbyColumns",
    "series_columns",
    "tooltip_columns",
)
DISPLAY_COLUMN_PARAMS = (
    "all_columns_x",
    "all_columns_y",
    "entity",
    "series",
    "x_axis",
    "source",
    "target",
    "source_category",
    "target_category",
    "column",
    "start_time",
    "end_time",
    "y_axis",
    "dimension",
)
# These controls accept either one column or a legacy list of columns.
DISPLAY_COLUMN_MIXED_PARAMS = ("all_columns_x", "series")

DisplayReference = str | dict[str, Any]
ChartDisplayReferences = tuple[list[DisplayReference], list[DisplayReference]]


def _authored_display_label(reference: dict[str, Any]) -> str | None:
    """Return an explicitly authored adhoc label without interpreting SQL."""
    label = reference.get("label")
    if (
        reference.get("hasCustomLabel") is True
        and isinstance(label, str)
        and label.strip()
    ):
        return label
    return None


def _physical_display_column(reference: dict[str, Any]) -> str | None:
    """Recognize only explicit, exact physical-column references."""
    label = reference.get("label")
    if (
        (
            reference.get("isColumnReference") is True
            or reference.get("columnType") == "BASE_AXIS"
        )
        and isinstance(label, str)
        and label.strip()
        and reference.get("sqlExpression") == label
    ):
        return label
    return None


def _column_param_name(column_: Any) -> str | None:
    """Return the column name a ``COLUMN_FORM_DATA_PARAMS`` entry refers to.

    Entries are not uniformly shaped. Most params hold plain column names or
    adhoc-column dicts, but ``order_by_cols`` holds ``[column, ascending]``
    pairs -- canonically JSON *strings* (``'["col", false]'``), though older
    writers persisted them as real lists. A raw list reaching ``set.update()``
    raises ``TypeError: unhashable type: 'list'`` and 500s
    ``GET /api/v1/dashboard/<id>/datasets``, which leaves the whole dashboard
    without datasource metadata. Mirror the tolerance that
    ``superset.common.form_data_query_context`` already applies: accept the
    pair in either encoding and take the column half, which may itself be an
    adhoc column. A string that is not valid JSON is a plain column name
    (bracketed names such as ``[Revenue]`` are legal). Any other shape yields
    ``None`` and is skipped rather than crashing the request.
    """
    if utils.is_adhoc_column(column_):
        return utils.get_column_name(column_)
    if isinstance(column_, str):
        # A JSON-encoded ``[column, ascending]`` pair, or a plain column name.
        if column_.startswith("["):
            try:
                parsed = json.loads(column_)
            except (TypeError, ValueError):
                return column_
            return (
                _column_param_name(parsed[0])
                if parsed and isinstance(parsed, list)
                else None
            )
        return column_
    if isinstance(column_, (list, tuple)):
        return _column_param_name(column_[0]) if column_ else None
    return None


def _timezone_bucketed_timestamp_expr(
    db_engine_spec: type[BaseEngineSpec],
    semantics: TemporalSemantics,
    col: ColumnClause,
    pdf: str | None,
    time_grain: str | None,
    label: str,
    labels: set[str] | None,
) -> TimestampExpression:
    """
    The time-grain expression for a dataset whose time zone resolved.

    Adds ``label`` to ``labels`` when its values are final: local wall clock, or dates,
    that pandas must not convert.

    A dataset with its own zone is refused on an engine without a verified SQL path.
    The query refuses buckets that would count a repeated hour as one.
    """
    col_type = getattr(col, "type", None)
    if db_engine_spec.has_no_time_of_day(col, pdf):
        # A zone does not move a date.
        if labels is not None:
            labels.add(label)
        return db_engine_spec.get_timestamp_expr(col, pdf, time_grain)
    if (
        not time_grain
        or semantics.zone is None
        # Stored values are UTC, so UTC buckets need no engine support. An engine
        # that has it still names the zone, because truncating a zone-aware column
        # otherwise follows the session time zone.
        or (semantics.needs_no_conversion and not semantics.sql_bucketing)
    ):
        return db_engine_spec.get_timestamp_expr(col, pdf, time_grain)
    if pdf not in EPOCH_FORMATS and (
        col_type is None or isinstance(col_type, sa.types.NullType)
    ):
        # A column of unknown type is read as naive UTC, as its filters read it.
        col = sa.type_coerce(col, DateTime())

    engine = db_engine_spec.engine_name or db_engine_spec.engine
    if semantics.refuses_buckets:
        raise QueryObjectValidationError(
            _(
                "This dataset has the time zone %(zone)s, but Superset cannot group "
                "by time in a time zone on %(engine)s. Remove the time zone of this "
                "dataset, or set it to UTC.",
                zone=semantics.zone_name,
                engine=engine,
            )
        )

    split_hours = (
        isinstance(labels, BucketLabels)
        and labels.split_hours
        and is_hour_or_less(time_grain)
    )
    try:
        if split_hours:
            cast(BucketLabels, labels).instants.add(label)
            return db_engine_spec.get_timezone_instant_expr(
                col, pdf, time_grain, semantics.zone
            )
        expression = db_engine_spec.get_timezone_timestamp_expr(
            col, pdf, time_grain, semantics.zone
        )
    except (ValueError, SupersetException) as ex:
        raise QueryObjectValidationError(
            _(
                "Cannot group by %(grain)s in the time zone %(zone)s on %(engine)s: "
                "%(message)s",
                grain=time_grain,
                zone=semantics.zone_name,
                engine=engine,
                message=str(ex),
            )
        ) from ex
    if labels is not None:
        labels.add(label)
    return expression


class DatasourceKind(StrEnum):
    VIRTUAL = "virtual"
    PHYSICAL = "physical"


class BaseDatasource(
    AuditMixinNullable,
    ImportExportMixin,
):  # pylint: disable=too-many-public-methods
    """A common interface to objects that are queryable
    (tables and datasources)"""

    # ---------------------------------------------------------------
    # class attributes to define when deriving BaseDatasource
    # ---------------------------------------------------------------
    __tablename__: str | None = None  # {connector_name}_datasource
    baselink: str | None = None  # url portion pointing to ModelView endpoint

    # Used to do code highlighting when displaying the query in the UI
    query_language: str | None = None

    # Only some datasources support Row Level Security
    is_rls_supported: bool = False

    # Datasources that can return raw row samples (anything backed by a SQL
    # table can; semantic-layer abstractions cannot, since they only expose
    # pre-defined metrics and dimensions).
    supports_samples: bool = True

    # Datasources that can answer "drill to detail" requests — i.e. fetch the
    # raw rows underlying a chart cell. Conceptually similar to ``samples``
    # but kept as a separate capability so the two can diverge.
    supports_drill_to_detail: bool = True

    @property
    def name(self) -> str:
        # can be a Column or a property pointing to one
        raise NotImplementedError()

    # ---------------------------------------------------------------

    # Columns
    id = Column(Integer, primary_key=True)
    description = Column(Text)
    default_endpoint = Column(Text)
    is_featured = Column(Boolean, default=False)  # TODO deprecating
    filter_select_enabled = Column(Boolean, default=True)
    offset = Column(Float, default=0)
    _cache_timeout = Column("cache_timeout", Integer)
    params = Column(String(1000))
    perm = Column(String(1000))
    schema_perm = Column(String(1000))
    catalog_perm = Column(String(1000), nullable=True, default=None)
    is_managed_externally = Column(Boolean, nullable=False, default=False)
    external_url = Column(Text, nullable=True)

    sql: str | None = None
    update_from_object_fields: list[str]

    extra_import_fields = ["is_managed_externally", "external_url"]

    @property
    def cache_timeout(self) -> int | None:
        """
        Get the cache timeout for this datasource.

        Implements the Explorable protocol by handling the fallback chain:
        1. Datasource-specific timeout (if set)
        2. Database default timeout (if no datasource timeout)
        3. None (use system default)

        This allows each datasource to override caching, while falling back
        to database-level defaults when appropriate.
        """
        if self._cache_timeout is not None:
            return self._cache_timeout

        # database should always be set, but that's not true for v0 import
        if self.database:
            return self.database.cache_timeout

        return None

    @cache_timeout.setter
    def cache_timeout(self, value: int | None) -> None:
        """Set the datasource-specific cache timeout."""
        self._cache_timeout = value

    def has_drill_by_columns(self, column_names: list[str]) -> bool:
        """
        Check if the specified columns support drill-by operations.

        For SQL datasources, drill-by is supported on columns that are marked
        as groupable in the metadata. This allows users to navigate from
        aggregated views to detailed data by grouping on these dimensions.

        :param column_names: List of column names to check
        :return: True if all columns support drill-by, False otherwise
        """
        if not column_names:
            return False

        # Get all groupable column names for this datasource
        drillable_columns = {
            row[0]
            for row in db.session.query(TableColumn.column_name)
            .filter(TableColumn.table_id == self.id)
            .filter(TableColumn.groupby)
            .all()
        }

        # Check if all requested columns are drillable
        return set(column_names).issubset(drillable_columns)

    def get_compatible_metrics(
        self,
        selected_metrics: list[str],
        selected_dimensions: list[str],
    ) -> list[str]:
        """
        SQL datasets have no compatibility constraints — return all metrics.
        """
        return [m.metric_name for m in self.metrics]

    def get_compatible_dimensions(
        self,
        selected_metrics: list[str],
        selected_dimensions: list[str],
    ) -> list[str]:
        """
        SQL datasets have no compatibility constraints — return all columns.
        """
        return [c.column_name for c in self.columns]

    def get_time_grains(self) -> list[TimeGrainDict]:
        """
        Get available time granularities from the database.

        Implements the Explorable protocol by delegating to the database's
        time grain definitions. Each database engine spec defines its own
        set of supported time grains.

        :return: List of time grain dictionaries with name, function, and duration
        """
        return [
            {
                "name": grain.name,
                "function": grain.function,
                "duration": grain.duration,
            }
            for grain in (self.database.grains() or [])
        ]

    @property
    def kind(self) -> DatasourceKind:
        return DatasourceKind.VIRTUAL if self.sql else DatasourceKind.PHYSICAL

    @property
    def is_virtual(self) -> bool:
        return self.kind == DatasourceKind.VIRTUAL

    @declared_attr
    def slices(self) -> Mapped[list["Slice"]]:
        return relationship(
            "Slice",
            overlaps="table",
            primaryjoin=lambda: and_(
                foreign(Slice.datasource_id) == self.id,
                foreign(Slice.datasource_type) == self.type,
            ),
        )

    columns: list[TableColumn] = []
    metrics: list[SqlMetric] = []

    @property
    def type(self) -> str:
        raise NotImplementedError()

    @property
    def uid(self) -> str:
        """Unique id across datasource types"""
        return f"{self.id}__{self.type}"

    @property
    def column_names(self) -> list[str]:
        return sorted([c.column_name for c in self.columns], key=lambda x: x or "")

    @property
    def columns_types(self) -> dict[str, str]:
        return {c.column_name: c.type for c in self.columns}

    @property
    def main_dttm_col(self) -> str:
        return "timestamp"

    @property
    def datasource_name(self) -> str:
        raise NotImplementedError()

    @property
    def connection(self) -> str | None:
        """String representing the context of the Datasource"""
        return None

    @property
    def catalog(self) -> str | None:
        """String representing the catalog of the Datasource (if it applies)"""
        return None

    @property
    def schema(self) -> str | None:
        """String representing the schema of the Datasource (if it applies)"""
        return None

    @property
    def filterable_column_names(self) -> list[str]:
        return sorted([c.column_name for c in self.columns if c.filterable])

    @property
    def dttm_cols(self) -> list[str]:
        return []

    @property
    def url(self) -> str:
        return f"/{self.baselink}/edit/{self.id}"

    @property
    def explore_url(self) -> str:
        if self.default_endpoint:
            return self.default_endpoint
        return f"/explore/?datasource_type={self.type}&datasource_id={self.id}"

    @property
    def column_formats(self) -> dict[str, str | None]:
        return {m.metric_name: m.d3format for m in self.metrics if m.d3format}

    def add_missing_metrics(self, metrics: list[SqlMetric]) -> None:
        existing_metrics = {m.metric_name for m in self.metrics}
        for metric in metrics:
            if metric.metric_name not in existing_metrics:
                metric.table_id = self.id
                db.session.add(metric)
                self.metrics.append(metric)

    @property
    def short_data(self) -> dict[str, Any]:
        """Data representation of the datasource sent to the frontend"""
        return {
            "edit_url": self.url,
            "id": self.id,
            "uid": self.uid,
            "catalog": self.catalog,
            "schema": self.schema or None,
            "name": self.name,
            "type": self.type,
            "connection": self.connection,
            "creator": str(self.created_by),
        }

    @property
    def select_star(self) -> str | None:
        pass

    @property
    def order_by_choices(self) -> list[tuple[str, str]]:
        choices = []
        # self.column_names return sorted column_names
        for column_name in self.column_names:
            column_name = str(column_name or "")
            choices.append(
                (json.dumps([column_name, True]), f"{column_name} " + __("[asc]"))
            )
            choices.append(
                (json.dumps([column_name, False]), f"{column_name} " + __("[desc]"))
            )
        return choices

    @property
    def verbose_map(self) -> dict[str, str]:
        verb_map = {"__timestamp": "Time"}

        for o in self.metrics:
            if o.metric_name not in verb_map:
                verb_map[o.metric_name] = o.verbose_name or o.metric_name

        for o in self.columns:
            if o.column_name not in verb_map:
                verb_map[o.column_name] = o.verbose_name or o.column_name

        return verb_map

    @property
    def data(self) -> ExplorableData:
        """Data representation of the datasource sent to the frontend"""
        flags: dict[str, Any] = {
            "supports_samples": self.supports_samples,
            "supports_drill_to_detail": self.supports_drill_to_detail,
        }
        project_operation_flags(flags, declared_capabilities(self))
        database_data = self.database.data  # pylint: disable=no-member
        return {
            # simple fields
            "id": self.id,
            "uid": self.uid,
            "column_formats": self.column_formats,
            "description": self.description,
            "database": database_data,
            "parent": {"name": database_data["name"]},
            "default_endpoint": self.default_endpoint,
            "filter_select": self.filter_select_enabled,  # TODO deprecate
            "filter_select_enabled": self.filter_select_enabled,
            "name": self.name,
            "datasource_name": self.datasource_name,
            "table_name": self.datasource_name,
            "type": self.type,
            "catalog": self.catalog,
            "schema": self.schema or None,
            "offset": self.offset,
            "cache_timeout": self.cache_timeout,
            "params": self.params,
            "perm": self.perm,
            "edit_url": self.url,
            # sqla-specific
            "sql": self.sql,
            # one to many
            "columns": [cast(DatasetColumnData, o.data) for o in self.columns],
            "metrics": [cast(DatasetMetricData, o.data) for o in self.metrics],
            "folders": self.folders,
            # TODO deprecate, move logic to JS
            "order_by_choices": self.order_by_choices,
            "verbose_map": self.verbose_map,
            "select_star": self.select_star,
            "supports_samples": flags["supports_samples"],
            "supports_drill_to_detail": flags["supports_drill_to_detail"],
        }

    @staticmethod
    def _extract_query_columns(query: dict[str, Any]) -> set[str] | None:
        """Extract metadata dependencies from one serialized query object."""
        column_names: set[str] = set()
        # This only collects metadata dependencies, so retaining both fields is
        # safer than reproducing conflicting schema/factory precedence rules.
        for query_field in ("columns", "groupby"):
            columns = query.get(query_field)
            if not isinstance(columns, list):
                continue
            try:
                column_names.update(
                    utils.get_column_name(column_) for column_ in columns
                )
            except (TypeError, ValueError):
                return None

        # QueryContextFactory may replace a temporal x-axis with granularity.
        # Keeping both names is conservative and avoids dropping its metadata.
        for query_field in ("granularity", "granularity_sqla"):
            if isinstance(granularity := query.get(query_field), str):
                column_names.add(granularity)

        return column_names

    @staticmethod
    def _extract_form_data_columns(
        form_data: Any,
        currency_code_column: str | None,
        has_query_columns: bool,
    ) -> set[str]:
        """Extract columns that QueryContextFactory adds using form data."""
        if not isinstance(form_data, dict):
            return set()

        column_names: set[str] = set()
        tooltip_contents = form_data.get("tooltip_contents")
        if isinstance(tooltip_contents, list):
            for item in tooltip_contents:
                if isinstance(item, str):
                    column_names.add(item)
                elif (
                    isinstance(item, dict)
                    and item.get("item_type") == "column"
                    and isinstance(column_name := item.get("column_name"), str)
                ):
                    column_names.add(column_name)

        currency_format = form_data.get("currency_format")
        if (
            (has_query_columns or column_names)
            and currency_code_column
            and form_data.get("viz_type") == "pivot_table_v2"
            and isinstance(currency_format, dict)
            and currency_format.get("symbol") == "AUTO"
        ):
            column_names.add(currency_code_column)

        return column_names

    @classmethod
    def _extract_query_context_columns(
        cls,
        query_context: str | None,
        currency_code_column: str | None = None,
    ) -> set[str] | None:
        """Extract column names from a serialized query context."""
        if not query_context:
            return None

        try:
            payload = json.loads(query_context)
        except json.JSONDecodeError:
            logger.exception("Malformed JSON in slice's query context")
            return None

        if not isinstance(payload, dict):
            return None

        queries = payload.get("queries")
        if not isinstance(queries, list):
            return None

        column_names: set[str] = set()
        for query in queries:
            if not isinstance(query, dict):
                continue
            if (query_columns := cls._extract_query_columns(query)) is None:
                return None
            column_names.update(query_columns)

        column_names.update(
            cls._extract_form_data_columns(
                payload.get("form_data"),
                currency_code_column,
                bool(column_names),
            )
        )

        return column_names or None

    @staticmethod
    def _query_output_references(
        query_context: str | None,
    ) -> ChartDisplayReferences:
        """Collect query outputs for full-access metadata, including sort fields.

        These references must not authorize chart labels: viewers can regenerate
        the query context, and plugins add dependencies that they do not display.
        """
        columns: list[DisplayReference] = []
        metrics: list[DisplayReference] = []
        try:
            payload = json.loads(query_context or "{}")
        except (TypeError, ValueError):
            return columns, metrics
        if not isinstance(payload, dict) or not isinstance(
            queries := payload.get("queries"), list
        ):
            return columns, metrics
        for query in queries:
            if not isinstance(query, dict):
                continue
            for name, target in (
                ("columns", columns),
                ("groupby", columns),
                ("metrics", metrics),
            ):
                if isinstance(references := query.get(name), list):
                    target.extend(
                        item for item in references if isinstance(item, (str, dict))
                    )
        return columns, metrics

    @staticmethod
    def _active_display_form_data(
        form_data: dict[str, Any], viz_type: str | None
    ) -> dict[str, Any]:
        """Exclude table controls retained while their query mode is hidden."""
        if is_tree_query_mode({**form_data, "viz_type": viz_type}):
            return (
                {"columns": form_data["tree_columns"]}
                if "tree_columns" in form_data
                else {}
            )
        if viz_type not in ("table", "ag-grid-table", "handlebars"):
            return form_data
        mode = form_data.get("query_mode")
        if viz_type == "handlebars" and mode not in ("raw", "aggregate"):
            # Handlebars' extractQueryFields retains both modes when unspecified.
            params: tuple[str, ...] = ("all_columns", "columns", "groupby", "metrics")
            return {name: form_data[name] for name in params if name in form_data}
        if mode not in ("raw", "aggregate"):
            # Match both table plugins' getQueryMode for legacy saved charts.
            mode = "raw" if form_data.get("all_columns") else "aggregate"
        params = (
            ("all_columns", "columns")
            if mode == "raw"
            else ("groupby", "metrics", "percent_metrics")
        )
        return {
            name: form_data[name]
            for name in params
            if name in form_data
            and (viz_type != "handlebars" or name != "percent_metrics")
        }

    @classmethod
    def _form_display_references(
        cls, form_data: dict[str, Any], viz_type: str | None
    ) -> ChartDisplayReferences:
        """Collect recognized saved display controls without reading SQL.

        List controls require lists. The single-column controls ``series`` and
        ``all_columns_x`` also support their established legacy list shapes.
        Control names are shared across visualizations, not validated against
        each plugin's control panel or rendered fields.
        """
        columns: list[DisplayReference] = []
        metrics: list[DisplayReference] = []
        column_params: tuple[str, ...] = DISPLAY_COLUMN_PARAMS
        if viz_type == "tree_chart":
            column_params += ("id", "parent", "name")
        for target, list_params, single_params in (
            (columns, DISPLAY_COLUMN_LIST_PARAMS, column_params),
            (metrics, DISPLAY_METRIC_LIST_PARAMS, DISPLAY_METRIC_PARAMS),
        ):
            for name in list_params:
                if isinstance(references := form_data.get(name), list):
                    target.extend(
                        item for item in references if isinstance(item, (str, dict))
                    )
            for name in single_params:
                if isinstance(value := form_data.get(name), (str, dict)):
                    target.append(value)
        for name in DISPLAY_COLUMN_MIXED_PARAMS:
            if isinstance(references := form_data.get(name), list):
                columns.extend(
                    item for item in references if isinstance(item, (str, dict))
                )

        # Tooltip contents are explicit display references. Passing no currency
        # column excludes the query-only currency-formatting dependency.
        columns.extend(sorted(cls._extract_form_data_columns(form_data, None, False)))
        return columns, metrics

    @staticmethod
    def _saved_display_form_data(slc: Slice) -> dict[str, Any]:
        """Read saved display controls without model-derived form-data overrides."""
        try:
            form_data = json.loads(slc.params or "{}")
        except (TypeError, ValueError):
            return {}
        return form_data if isinstance(form_data, dict) else {}

    @classmethod
    def _slice_display_references(cls, slc: Slice) -> ChartDisplayReferences:
        """Collect label references from editor-controlled saved display controls.

        Query context is viewer-writable and cannot expand the label allowlist.
        Filter, sort, granularity and expression-internal dependencies are not
        display controls, even when plugins include them in query outputs.
        Query-mode pruning applies to table, AG Grid and Handlebars; other
        plugins retain recognized controls even if a legacy or imported chart
        saved fields that its visualization no longer uses.
        """
        form_data = cls._saved_display_form_data(slc)
        viz_type = slc.viz_type or form_data.get("viz_type")
        return cls._form_display_references(
            cls._active_display_form_data(form_data, viz_type), viz_type
        )

    def data_for_slices(  # pylint: disable=too-many-locals  # noqa: C901
        self, slices: list[Slice]
    ) -> dict[str, Any]:
        """
        The representation of the datasource containing only the required data
        to render the provided slices.

        Used to reduce the payload when loading a dashboard.
        """
        # Cast to dict[str, Any] since we'll be mutating with del and .update()
        data = cast(dict[str, Any], self.data)
        metric_names = set()
        column_names = set()
        authored_labels: dict[str, str] = {}
        for slc in slices:
            form_data = slc.form_data
            # pull out all required metrics from the form_data
            for metric_param in METRIC_FORM_DATA_PARAMS:
                for metric in utils.as_list(form_data.get(metric_param) or []):
                    metric_names.add(utils.get_metric_name(metric, data["verbose_map"]))
                    if utils.is_adhoc_metric(metric):
                        column_ = metric.get("column") or {}
                        if column_name := column_.get("column_name"):
                            column_names.add(column_name)

            # Columns used in query filters
            column_names.update(
                filter_["subject"]
                for filter_ in form_data.get("adhoc_filters") or []
                if filter_.get("clause") == "WHERE" and filter_.get("subject")
            )

            # columns used by Filter Box
            column_names.update(
                filter_config["column"]
                for filter_config in form_data.get("filter_configs") or []
                if "column" in filter_config
            )

            query_context_column_names = self._extract_query_context_columns(
                slc.query_context,
                currency_code_column=getattr(self, "currency_code_column", None),
            )
            if query_context_column_names is not None:
                column_names.update(query_context_column_names)
            else:
                _columns = [
                    name
                    for column_param in COLUMN_FORM_DATA_PARAMS
                    for column_ in utils.as_list(form_data.get(column_param) or [])
                    if (name := _column_param_name(column_)) is not None
                ]
                column_names.update(_columns)

            # Full-access metadata retains hidden controls and query-only
            # dependencies. Only saved display controls supply authored labels.
            viz_type = slc.viz_type or self._saved_display_form_data(slc).get(
                "viz_type"
            )
            display_columns, display_metrics = self._form_display_references(
                form_data, viz_type
            )
            if is_tree_query_mode({**form_data, "viz_type": viz_type}):
                tree_columns, _ = self._slice_display_references(slc)
                display_columns.extend(tree_columns)
                # API-created charts can omit mirrors, but child queries still
                # need the storage formats of their IDs and links.
                levels = form_data.get("levels")
                if isinstance(levels, list):
                    column_names.update(
                        level[field]
                        for level in levels
                        if isinstance(level, dict)
                        for field in ("id_column", "parent_column")
                        if isinstance(level.get(field), str)
                    )
            for references in (display_columns, display_metrics):
                for reference in references:
                    if isinstance(reference, dict) and (
                        label := _authored_display_label(reference)
                    ):
                        authored_labels.setdefault(label, label)
            query_columns, query_metrics = self._query_output_references(
                slc.query_context
            )
            display_columns.extend(query_columns)
            display_metrics.extend(query_metrics)
            for references, names in (
                (display_columns, column_names),
                (display_metrics, metric_names),
            ):
                for reference in references:
                    if isinstance(reference, str):
                        names.add(reference)
            for reference in display_columns:
                if isinstance(reference, dict) and (
                    column_name := _physical_display_column(reference)
                ):
                    column_names.add(column_name)

        filtered_metrics = [
            metric
            for metric in data["metrics"]
            if metric["metric_name"] in metric_names
            or metric["verbose_name"] in metric_names
        ]

        filtered_columns: list[dict[str, Any]] = []
        column_types: set[utils.GenericDataType] = set()
        for column_ in cast(list[dict[str, Any]], data["columns"]):  # type: ignore[assignment]
            column_dict = cast(dict[str, Any], column_)
            generic_type = column_dict.get("type_generic")
            if generic_type is not None:
                column_types.add(generic_type)
            if column_dict["column_name"] in column_names:
                filtered_columns.append(column_dict)

        data["column_types"] = list(column_types)
        del data["description"]
        data.update({"metrics": filtered_metrics})
        data.update({"columns": filtered_columns})

        all_columns = {
            column_["column_name"]: column_["verbose_name"] or column_["column_name"]
            for column_ in filtered_columns
        }
        verbose_map = {"__timestamp": "Time"}
        verbose_map.update(
            {
                metric["metric_name"]: metric["verbose_name"] or metric["metric_name"]
                for metric in filtered_metrics
            }
        )
        verbose_map.update(all_columns)
        # Dataset labels take precedence when an authored label collides with
        # a saved field name, matching the dashboard frontend's merge order.
        data["verbose_map"] = {**authored_labels, **verbose_map}
        data["column_names"] = set(all_columns.values()) | set(self.column_names)

        return data

    def external_metadata(self) -> list[ResultSetColumnType]:
        """Returns column information from the external system"""
        raise NotImplementedError()

    def get_query_str(self, query_obj: QueryObjectDict) -> str:
        """Returns a query as a string

        This is used to be displayed to the user so that they can
        understand what is taking place behind the scene
        """
        raise NotImplementedError()

    def query(self, query_obj: QueryObjectDict) -> QueryResult:
        """Executes the query and returns a dataframe

        query_obj is a dictionary representing Superset's query interface.
        Should return a ``superset.models.helpers.QueryResult``
        """
        raise NotImplementedError()

    @staticmethod
    def default_query(qry: Query) -> Query:
        return qry

    def get_column(self, column_name: str | None) -> TableColumn | None:
        if not column_name:
            return None
        for col in self.columns:
            if col.column_name == column_name:
                return col
        return None

    @staticmethod
    def get_fk_many_from_list(
        object_list: list[Any],
        fkmany: list[Column],
        fkmany_class: builtins.type[TableColumn | SqlMetric],
        key_attr: str,
    ) -> list[Column]:
        """Update ORM one-to-many list from object list

        Used for syncing metrics and columns using the same code"""

        object_dict = {o.get(key_attr): o for o in object_list}

        # delete fks that have been removed
        fkmany = [o for o in fkmany if getattr(o, key_attr) in object_dict]

        # sync existing fks
        for fk in fkmany:
            obj = object_dict.get(getattr(fk, key_attr))
            if obj:
                for attr in fkmany_class.update_from_object_fields:
                    setattr(fk, attr, obj.get(attr))

        # create new fks
        new_fks = []
        orm_keys = [getattr(o, key_attr) for o in fkmany]
        for obj in object_list:
            key = obj.get(key_attr)
            if key not in orm_keys:
                del obj["id"]
                orm_kwargs = {}
                for k in obj:
                    if k in fkmany_class.update_from_object_fields and k in obj:
                        orm_kwargs[k] = obj[k]
                new_obj = fkmany_class(**orm_kwargs)
                new_fks.append(new_obj)
        fkmany += new_fks
        return fkmany

    def update_from_object(self, obj: dict[str, Any]) -> None:
        """Update datasource from a data structure

        The UI's table editor crafts a complex data structure that
        contains most of the datasource's properties as well as
        an array of metrics and columns objects. This method
        receives the object from the UI and syncs the datasource to
        match it. Since the fields are different for the different
        connectors, the implementation uses ``update_from_object_fields``
        which can be defined for each connector and
        defines which fields should be synced. Note that this replaces rather
        than merges: a key omitted from ``obj`` clears the field rather than
        leaving it untouched."""
        for attr in self.update_from_object_fields:
            setattr(self, attr, obj.get(attr))

        # editors is the source of truth for access control
        if "editors" in obj:
            self.editors = obj.get("editors", [])

        # Syncing metrics
        metrics = (
            self.get_fk_many_from_list(
                obj["metrics"], self.metrics, SqlMetric, "metric_name"
            )
            if "metrics" in obj
            else []
        )
        self.metrics = metrics

        # Syncing columns
        self.columns = (
            self.get_fk_many_from_list(
                obj["columns"], self.columns, TableColumn, "column_name"
            )
            if "columns" in obj
            else []
        )

    def get_extra_cache_keys(
        self,
        query_obj: QueryObjectDict,  # pylint: disable=unused-argument
    ) -> list[Hashable]:
        """If a datasource needs to provide additional keys for calculation of
        cache keys, those can be provided via this method

        :param query_obj: The dict representation of a query object (QueryObjectDict
            structure expected)
        :return: list of keys
        """
        return []

    def filter_value_order_may_matter(
        self,
        query_obj: QueryObjectDict,  # pylint: disable=unused-argument
    ) -> bool:
        """Whether the order of IN filter values could reach the executed SQL.

        True unless a datasource can rule it out, so a datasource that does
        not override this keeps the value order in its cache keys.

        :param query_obj: The dict representation of a query object
        :return: True if the value order must stay in the cache key
        """
        return True

    def __hash__(self) -> int:
        return hash(self.uid)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, BaseDatasource):
            return NotImplemented
        return self.uid == other.uid

    def raise_for_access(self) -> None:
        """
        Raise an exception if the user cannot access the resource.

        :raises SupersetSecurityException: If the user cannot access the resource
        """

        security_manager.raise_for_access(datasource=self)

    @classmethod
    def get_datasource_by_name(
        cls,
        datasource_name: str,
        catalog: str | None,
        schema: str,
        database_name: str,
    ) -> BaseDatasource | None:
        raise NotImplementedError()

    def get_template_processor(self, /, **kwargs: Any) -> BaseTemplateProcessor:
        raise NotImplementedError()

    def text(self, clause: str) -> TextClause:
        raise NotImplementedError()

    def get_sqla_row_level_filters(
        self,
        template_processor: Optional[BaseTemplateProcessor] = None,
        include_global_guest_rls: bool = True,
    ) -> list[TextClause]:
        """
        Return the appropriate row level security filters for this table and the
        current user.

        :param template_processor: The template processor to apply to the filters.
        :param include_global_guest_rls: Whether to include global (unscoped) guest
            RLS filters. Set to False for underlying tables in virtual datasets to
            prevent double application of global guest rules. Dataset-scoped guest
            rules are always included regardless of this parameter.
        :returns: A list of SQL clauses to be ANDed together.
        """
        template_processor = template_processor or self.get_template_processor()

        all_filters: list[TextClause] = []
        filter_groups: dict[Union[int, str], list[TextClause]] = defaultdict(list)
        try:
            for filter_ in security_manager.get_rls_filters(self):
                clause = self.text(
                    f"({template_processor.process_template(filter_.clause)})"
                )
                if filter_.group_key:
                    filter_groups[filter_.group_key].append(clause)
                else:
                    all_filters.append(clause)

            if is_feature_enabled("EMBEDDED_SUPERSET"):
                for rule in security_manager.get_guest_rls_filters(self):
                    if not include_global_guest_rls and not rule.get("dataset"):
                        continue
                    clause = self.text(
                        f"({template_processor.process_template(rule['clause'])})"
                    )
                    all_filters.append(clause)

            grouped_filters = [or_(*clauses) for clauses in filter_groups.values()]
            all_filters.extend(grouped_filters)
            return all_filters
        except (TemplateError, SupersetSyntaxErrorException) as ex:
            msg = getattr(ex, "message", str(ex))
            raise QueryObjectValidationError(
                _(
                    "Error in jinja expression in RLS filters: %(msg)s",
                    msg=msg,
                )
            ) from ex


class AnnotationDatasource(BaseDatasource):
    """Dummy object so we can query annotations using 'Viz' objects just like
    regular datasources.
    """

    cache_timeout = 0
    changed_on = None
    type = "annotation"
    column_names = [
        "created_on",
        "changed_on",
        "id",
        "start_dttm",
        "end_dttm",
        "layer_id",
        "short_descr",
        "long_descr",
        "json_metadata",
        "created_by_fk",
        "changed_by_fk",
    ]

    def query(self, query_obj: QueryObjectDict) -> QueryResult:
        error_message = None
        qry = db.session.query(Annotation)
        qry = qry.filter(Annotation.layer_id == query_obj["filter"][0]["val"])
        if query_obj["from_dttm"]:
            qry = qry.filter(Annotation.start_dttm >= query_obj["from_dttm"])
        if query_obj["to_dttm"]:
            qry = qry.filter(Annotation.end_dttm <= query_obj["to_dttm"])
        status = QueryStatus.SUCCESS
        try:
            with db.engine.connect() as con:
                df = pd.read_sql_query(qry.statement, con)
        except Exception as ex:  # pylint: disable=broad-except
            df = pd.DataFrame()
            status = QueryStatus.FAILED
            logger.exception(ex)
            error_message = utils.error_msg_from_exception(ex)
        return QueryResult(
            status=status,
            df=df,
            duration=timedelta(0),
            query="",
            error_message=error_message,
        )

    def get_query_str(self, query_obj: QueryObjectDict) -> str:
        raise NotImplementedError()

    def values_for_column(
        self,
        column_name: str,
        limit: int = 10000,
        denormalize_column: bool = False,
        array_elements: bool = False,
        search: str | None = None,
        time_window: TimeWindow | None = None,
    ) -> list[Any]:
        raise NotImplementedError()


def validate_stored_expression(
    database: Database,
    catalog: str | None,
    schema: str | None,
    expression: str | None,
) -> None:
    """
    Apply the adhoc-expression validator to a stored column or metric expression.

    Wrapping in a synthetic ``SELECT <expr>`` reuses the column-position parser
    rules already enforced for adhoc expressions, so the same policy on
    sub-queries, set operations, and multi-statement SQL applies to stored
    expressions when they are saved.

    Balanced Jinja blocks (``{{ ... }}``, ``{% ... %}``, ``{# ... #}``) are
    replaced with a numeric placeholder before parsing so the surrounding SQL
    is still inspected; structural attacks smuggled in the non-templated
    portion of an otherwise-templated expression are still rejected.
    Expressions whose substituted skeleton is unparseable (typically due to
    ``{% if %}`` control-flow templating) fall back to deferring validation
    to query time, when the template processor has a real context.
    """
    if not expression:
        return
    skeleton = strip_jinja_blocks(expression, " NULL ")
    contains_jinja = skeleton != expression
    engine = database.backend
    wrapped = f"SELECT {skeleton}"

    try:
        parsed = SQLStatement(wrapped, engine)
    except SupersetParseError as ex:
        if contains_jinja:
            return
        raise SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.ADHOC_SUBQUERY_NOT_ALLOWED_ERROR,
                message=_(
                    "Custom SQL fields cannot be parsed as a single SQL statement."
                ),
                level=ErrorLevel.ERROR,
            )
        ) from ex

    if parsed.is_set_operation():
        raise SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.ADHOC_SUBQUERY_NOT_ALLOWED_ERROR,
                message=_("Custom SQL fields cannot contain set operations."),
                level=ErrorLevel.ERROR,
            )
        )

    validate_adhoc_subquery(
        wrapped,
        database,
        catalog,
        schema or "",
        engine,
    )
    sanitize_clause(wrapped, engine)


class TableColumn(AuditMixinNullable, ImportExportMixin, CertificationMixin, Model):
    """ORM object for table columns, each table can have multiple columns"""

    __tablename__ = "table_columns"
    __table_args__ = (
        UniqueConstraint("table_id", "column_name"),
        # The migrated unique constraint is (column_name, table_id), which
        # can't serve lookups on table_id alone.
        Index("ix_table_columns_table_id", "table_id"),
    )
    # SPIKE (full-Continuum): Continuum-versioned
    # again, with audit-field exclusions to suppress the per-column-per-save
    # noise rows that ADR-004 flagged as Failure 3. ``changed_on`` refreshes
    # on every parent dataset save even when the column itself wasn't user-
    # edited; capturing it produced one shadow row per column per save with
    # no user signal.
    __versioned__: dict[str, Any] = {
        "exclude": ["changed_on", "created_on", "changed_by_fk", "created_by_fk"]
    }

    id = Column(Integer, primary_key=True)
    column_name = Column(String(255), nullable=False)
    verbose_name = Column(String(1024))
    is_active = Column(Boolean, default=True)
    type = Column(Text)
    advanced_data_type = Column(String(255))
    groupby = Column(Boolean, default=True)
    filterable = Column(Boolean, default=True)
    description = Column(utils.MediumText())
    table_id = Column(Integer, ForeignKey("tables.id", ondelete="CASCADE"))
    is_dttm = Column(Boolean, default=False)
    expression = Column(utils.MediumText())
    python_date_format = Column(String(255))
    datetime_format = Column(String(100))
    extra = Column(Text)
    # Partition filter mapping (§ PARTITION_FILTER_MAPPING). The transform is a
    # SQL expression containing a `:value` placeholder; filters on this column
    # are mirrored onto the dataset's `partition_column` as
    # `partition_column <op> <transform evaluated at :value>`.
    partition_value_transform = Column(Text)
    # Whether the transform preserves ordering. Range operators (and time
    # ranges) are only mirrored when it does; see the operator matrix in
    # `superset.connectors.sqla.partition_mapping`.
    #
    # Nullable, like every other boolean on this model. The legacy datasource
    # editor saves through `update_from_object`, which writes `obj.get(attr)`
    # for every field in `update_from_object_fields` -- so any field its payload
    # omits is written as NULL. A NOT NULL column here fails that save outright.
    # Readers coerce with `bool(...)`, so NULL means "not declared", which is
    # the safe direction: ranges stop mirroring rather than mirroring unsoundly.
    partition_transform_is_monotonic = Column(
        Boolean, default=False, server_default=sa.false()
    )

    table: Mapped["SqlaTable"] = relationship(
        "SqlaTable",
        back_populates="columns",
        cascade_backrefs=False,
    )

    export_fields = [
        "table_id",
        "column_name",
        "verbose_name",
        "is_dttm",
        "is_active",
        "type",
        "advanced_data_type",
        "groupby",
        "filterable",
        "expression",
        "description",
        "python_date_format",
        "datetime_format",
        "extra",
        "partition_value_transform",
        "partition_transform_is_monotonic",
    ]

    update_from_object_fields = [s for s in export_fields if s not in ("table_id",)]
    export_parent = "table"

    def __init__(self, **kwargs: Any) -> None:
        """
        Construct a TableColumn object.

        Historically a TableColumn object (from an ORM perspective) was tightly bound to
        a SqlaTable object, however with the introduction of the Query datasource this
        is no longer true, i.e., the SqlaTable relationship is optional. Tableless
        Query columns retain exact result-set names, just like virtual dataset columns.

        Now the TableColumn is either directly associated with the Database object (
        which is unknown to the ORM) or indirectly via the SqlaTable object (courtesy of
        the ORM) depending on the context.
        """

        self._database: Database | None = kwargs.pop("database", None)
        super().__init__(**kwargs)

    @reconstructor
    def init_on_load(self) -> None:
        """
        Construct a TableColumn object when invoked via the SQLAlchemy ORM.
        """

        self._database = None

    def __repr__(self) -> str:
        return str(self.column_name)

    @property
    def is_boolean(self) -> bool:
        """
        Check if the column has a boolean datatype.
        """
        return self.type_generic == utils.GenericDataType.BOOLEAN

    @property
    def is_numeric(self) -> bool:
        """
        Check if the column has a numeric datatype.
        """
        return self.type_generic == utils.GenericDataType.NUMERIC

    @property
    def is_string(self) -> bool:
        """
        Check if the column has a string datatype.
        """
        return self.type_generic == utils.GenericDataType.STRING

    @property
    def is_temporal(self) -> bool:
        """
        Check if the column has a temporal datatype. If column has been set as
        temporal/non-temporal (`is_dttm` is True or False respectively), return that
        value. This usually happens during initial metadata fetching or when a column
        is manually set as temporal (for this `python_date_format` needs to be set).
        """
        if self.is_dttm is not None:
            return self.is_dttm
        return self.type_generic == utils.GenericDataType.TEMPORAL

    @property
    def effective_datetime_format(self) -> str | None:
        """
        Get the datetime format for this column with fallback logic.

        Returns the stored datetime_format if available. This format is detected
        during dataset creation/sync and used for consistent datetime parsing.
        Falls back to None if no format is stored, triggering runtime detection.
        """
        return self.datetime_format

    @property
    def database(self) -> Database:
        return self.table.database if self.table else self._database  # type: ignore

    @property
    def db_engine_spec(self) -> builtins.type[BaseEngineSpec]:
        return self.database.db_engine_spec

    @property
    def db_extra(self) -> dict[str, Any]:
        return self.database.get_extra()

    @property
    def type_generic(self) -> utils.GenericDataType | None:
        if self.is_dttm:
            return utils.GenericDataType.TEMPORAL

        return (
            column_spec.generic_type
            if (
                column_spec := self.db_engine_spec.get_column_spec(
                    self.type,
                    db_extra=self.db_extra,
                )
            )
            else None
        )

    def _validate_stored_expression(self, expression: str) -> str:
        table = self.table
        return validate_stored_expression_at_query_time(
            expression,
            self.database,
            table.catalog if table else None,
            table.schema if table else None,
            self.db_engine_spec.engine,
        )

    def get_sqla_col(
        self,
        label: str | None = None,
        template_processor: BaseTemplateProcessor | None = None,
    ) -> Column:
        label = label or self.column_name
        db_engine_spec = self.db_engine_spec
        column_spec = db_engine_spec.get_column_spec(self.type, db_extra=self.db_extra)
        type_ = column_spec.sqla_type if column_spec else None
        if expression := self.expression:
            if template_processor:
                try:
                    expression = template_processor.process_template(expression)
                except UndefinedError as ex:
                    raise QueryObjectValidationError(
                        _(
                            "Error in jinja expression in column expression: %(msg)s",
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
                            "Error in jinja expression in column expression: %(msg)s",
                            msg=error_msg,
                        )
                    ) from ex
                if expression != self.expression:
                    # Re-check the rendered expression before embedding it.
                    expression = validate_rendered_expression(
                        expression,
                        self.database,
                        self.table.catalog if self.table else None,
                        self.table.schema if self.table else None,
                    )
            expression = self._validate_stored_expression(expression)
            # Parenthesize calculated-column expressions so a bare boolean
            # operator (e.g. OR) inside the expression cannot leak into the
            # surrounding operator precedence (e.g. COUNT(DISTINCT ...)).
            col = grouped_literal_column(expression, type_=type_)
        else:
            col = column(
                db_engine_spec.prepare_identifier(
                    cast(str, self.column_name),
                    exact_case=not self.table or self.table.is_virtual,
                ),
                type_=type_,
            )
        col = self.database.make_sqla_column_compatible(col, label)
        return col

    @property
    def datasource(self) -> RelationshipProperty:
        return self.table

    def get_timestamp_expression(  # noqa: C901
        self,
        time_grain: str | None,
        label: str | None = None,
        template_processor: BaseTemplateProcessor | None = None,
        apply_dataset_offset: bool = False,
        sql_shifted_temporal_labels: set[str] | None = None,
    ) -> TimestampExpression | Label:
        """
        Return a SQLAlchemy Core element representation of self to be used in a query.

        :param time_grain: Optional time grain, e.g. P1Y
        :param label: alias/label that column is expected to have
        :param template_processor: template processor
        :param apply_dataset_offset: shift the selected axis before truncation
        :param sql_shifted_temporal_labels: labels shifted before truncation
        :return: A TimeExpression object wrapped in a Label if supported by db
        """
        label = label or utils.DTTM_ALIAS

        pdf = self.python_date_format
        is_epoch = pdf in EPOCH_FORMATS
        db_engine_spec = self.db_engine_spec
        column_spec = db_engine_spec.get_column_spec(self.type, db_extra=self.db_extra)
        # An unrecognized native type is not evidence of a native timestamp.
        # For a bare-year (``%Y``) column on an engine that implements the
        # bare-year conversion, the ``DateTime`` fallback would make the
        # column look temporal and skip that conversion in
        # ``get_timestamp_expr``, handing the raw year to the grain function.
        # Engines without the conversion keep the fallback: there the bare
        # year already works as-is (e.g. BigQuery truncates it through
        # ``DATETIME_TRUNC``), and dropping the type would leave the grain
        # template's ``{func}`` placeholder unsubstituted.
        type_ = (
            column_spec.sqla_type
            if column_spec
            else (
                None
                if pdf == "%Y" and db_engine_spec.supports_year_to_dttm()
                else DateTime
            )
        )
        if not self.expression and not time_grain and not is_epoch:
            sqla_col = column(
                db_engine_spec.prepare_identifier(
                    cast(str, self.column_name),
                    exact_case=not self.table or self.table.is_virtual,
                ),
                type_=type_,
            )
            return self.database.make_sqla_column_compatible(sqla_col, label)
        if expression := self.expression:
            if template_processor:
                try:
                    expression = template_processor.process_template(expression)
                except UndefinedError as ex:
                    raise QueryObjectValidationError(
                        _(
                            "Error in jinja expression in datetime column: %(msg)s",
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
                            "Error in jinja expression in datetime column: %(msg)s",
                            msg=error_msg,
                        )
                    ) from ex
                if expression != self.expression:
                    # Re-check the rendered expression before embedding it.
                    expression = validate_rendered_expression(
                        expression,
                        self.database,
                        self.table.catalog if self.table else None,
                        self.table.schema if self.table else None,
                    )
            expression = self._validate_stored_expression(expression)
            # Parenthesized for the same reason as in ``get_sqla_col``: the
            # time-range and time-grain filters, the time-grain and epoch
            # templates and the dataset offset shift all embed the expression.
            # A single operand (bare column, one function call) is left as is.
            col = grouped_literal_column(
                expression,
                type_=type_,
                unwrap_atomic=True,
                engine=self.db_engine_spec.engine,
            )
        else:
            col = column(
                db_engine_spec.prepare_identifier(
                    cast(str, self.column_name),
                    exact_case=not self.table or self.table.is_virtual,
                ),
                type_=type_,
            )
        semantics = self.table.temporal_semantics if self.table else None
        if semantics is not None and not semantics.is_unchanged:
            # A resolved zone replaces the Hours offset, so there is no shift here.
            time_expr = _timezone_bucketed_timestamp_expr(
                self.db_engine_spec,
                semantics,
                col,
                pdf,
                time_grain,
                label,
                sql_shifted_temporal_labels,
            )
            return self.database.make_sqla_column_compatible(time_expr, label)
        if (
            apply_dataset_offset
            and time_grain
            and self.table
            and self.db_engine_spec.supports_temporal_column_shift
            and (offset_hours := self.table.offset or 0)
            # The stored zone, not the resolved one: with the feature flag off it is
            # still applied in pandas, and the offset must not be added to it.
            and not self.table._has_valid_dataset_timezone()
        ):
            effective_offset_hours = get_effective_hours_offset(
                self.db_engine_spec,
                self.type,
                offset_hours,
                db_extra=self.db_extra,
                python_date_format=resolve_python_date_format(
                    self.column_name, pdf, self.db_extra
                ),
            )
            if effective_offset_hours:
                # Text and epochs are converted before the shift; the grain then
                # truncates the shifted timestamp.
                col = self.db_engine_spec.get_temporal_column_shift_expr(
                    self.db_engine_spec.get_parsed_temporal_column_expr(col, pdf),
                    effective_offset_hours,
                )
                if is_epoch:
                    # Already converted; the grain must not convert it again.
                    pdf = None
            if sql_shifted_temporal_labels is not None:
                sql_shifted_temporal_labels.add(label)
        time_expr = self.db_engine_spec.get_timestamp_expr(col, pdf, time_grain)
        return self.database.make_sqla_column_compatible(time_expr, label)

    @property
    def data(self) -> dict[str, Any]:
        attrs = (
            "advanced_data_type",
            "certification_details",
            "certified_by",
            "column_name",
            "description",
            "expression",
            "filterable",
            "groupby",
            "id",
            "uuid",
            "is_certified",
            "is_dttm",
            "python_date_format",
            "type",
            "type_generic",
            "verbose_name",
            "warning_markdown",
            "partition_value_transform",
            "partition_transform_is_monotonic",
        )

        return {s: getattr(self, s) for s in attrs if hasattr(self, s)}


class SqlMetric(AuditMixinNullable, ImportExportMixin, CertificationMixin, Model):
    """ORM object for metrics, each table can have multiple metrics"""

    __tablename__ = "sql_metrics"
    __table_args__ = (
        UniqueConstraint("table_id", "metric_name"),
        # The migrated unique constraint is (metric_name, table_id), which
        # can't serve lookups on table_id alone.
        Index("ix_sql_metrics_table_id", "table_id"),
    )
    # SPIKE: same audit-field exclusions as TableColumn (see above).
    __versioned__: dict[str, Any] = {
        "exclude": ["changed_on", "created_on", "changed_by_fk", "created_by_fk"]
    }

    id = Column(Integer, primary_key=True)
    metric_name = Column(String(255), nullable=False)
    verbose_name = Column(String(1024))
    metric_type = Column(String(32))
    description = Column(utils.MediumText())
    d3format = Column(String(128))
    currency = Column(CurrencyType, nullable=True)
    warning_text = Column(Text)
    table_id = Column(Integer, ForeignKey("tables.id", ondelete="CASCADE"))
    expression = Column(utils.MediumText(), nullable=False)
    extra = Column(Text)

    table: Mapped["SqlaTable"] = relationship(
        "SqlaTable",
        back_populates="metrics",
        cascade_backrefs=False,
    )

    export_fields = [
        "metric_name",
        "verbose_name",
        "metric_type",
        "table_id",
        "expression",
        "description",
        "d3format",
        "currency",
        "extra",
        "warning_text",
    ]
    update_from_object_fields = [s for s in export_fields if s != "table_id"]
    export_parent = "table"

    def __repr__(self) -> str:
        return str(self.metric_name)

    def _validate_stored_expression(self, expression: str) -> str:
        return validate_stored_expression_at_query_time(
            expression,
            self.table.database,
            self.table.catalog,
            self.table.schema,
            self.table.db_engine_spec.engine,
        )

    def get_sqla_col(
        self,
        label: str | None = None,
        template_processor: BaseTemplateProcessor | None = None,
    ) -> Column:
        label = label or self.metric_name
        expression = self.expression
        if template_processor:
            try:
                expression = template_processor.process_template(expression)
            except UndefinedError as ex:
                raise QueryObjectValidationError(
                    _(
                        "Error in jinja expression in metric expression: %(msg)s",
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
                        "Error in jinja expression in metric expression: %(msg)s",
                        msg=error_msg,
                    )
                ) from ex
            if expression != self.expression:
                # Re-check the rendered expression before embedding it.
                expression = validate_rendered_expression(
                    expression,
                    self.table.database,
                    self.table.catalog,
                    self.table.schema,
                )

        if expression:
            expression = self._validate_stored_expression(expression)
        normalized_metric = normalize_custom_metric(
            expression,
            self.table.database.backend,
            self.table.database.db_engine_spec,
        )
        sqla_col: ColumnClause = literal_column(normalized_metric.expression)
        return self.table.database.make_sqla_column_compatible(sqla_col, label)

    @property
    def perm(self) -> str | None:
        return (
            ("{parent_name}.[{obj.metric_name}](id:{obj.id})").format(
                obj=self, parent_name=self.table.full_name
            )
            if self.table
            else None
        )

    def get_perm(self) -> str | None:
        return self.perm

    @property
    def data(self) -> dict[str, Any]:
        attrs = (
            "certification_details",
            "certified_by",
            "currency",
            "d3format",
            "description",
            "expression",
            "id",
            "uuid",
            "is_certified",
            "metric_name",
            "warning_markdown",
            "warning_text",
            "verbose_name",
        )

        return {s: getattr(self, s) for s in attrs}


# Key in `SqlaTable.extra` set when an owner explicitly clears the default
# datetime column, so metadata syncs don't pick a new one. Setting a column
# again removes it.
MAIN_DTTM_COL_CLEARED_KEY = "main_dttm_col_cleared"


class SqlaTable(
    CoreDataset,
    SoftDeleteMixin,
    BaseDatasource,
    ExploreMixin,
):  # pylint: disable=too-many-public-methods
    """An ORM object for SqlAlchemy table references"""

    type = "table"
    query_language = "sql"
    is_rls_supported = True
    columns: Mapped[list[TableColumn]] = relationship(
        TableColumn,
        back_populates="table",
        cascade="all, delete-orphan",
        cascade_backrefs=False,
        passive_deletes=True,
    )
    metrics: Mapped[list[SqlMetric]] = relationship(
        SqlMetric,
        back_populates="table",
        cascade="all, delete-orphan",
        cascade_backrefs=False,
        passive_deletes=True,
    )
    metric_class = SqlMetric
    column_class = TableColumn
    __tablename__ = "tables"
    # Exclude M2M association relationships: Continuum only captures FK columns on
    # association INSERTs (not the auto-increment id), which breaks the NOT NULL PK.
    # deleted_at is deletion-state metadata (SoftDeleteMixin), tracked by soft
    # delete, not content versioning; it is also absent from the tables_version
    # shadow table, so leaving it in would fail every capture INSERT.
    # Audit columns are auto-bumped on every save. Excluding them lets
    # Continuum's is_modified() return False on no-op saves (e.g. owners-only
    # edits) so we don't create empty version rows. version_transaction.user_id
    # / issued_at preserve "who/when".
    # The perm-string class (perm / schema_perm / catalog_perm) is derived
    # security state, not user-authored content: permission maintenance
    # rewrites it in bulk, and versioning it produced phantom transactions
    # flooding the activity stream (one "updated" row per touched entity
    # with no user edit — surfaced by the version-history UI).
    # Excluding it also means a restore can't resurrect stale permission
    # strings; the live, derived values stay authoritative.
    __versioned__: dict[str, Any] = {
        "exclude": [
            "owners",
            "editors",
            "row_level_security_filters",
            "changed_on",
            "created_on",
            "changed_by_fk",
            "created_by_fk",
            "perm",
            "schema_perm",
            "catalog_perm",
            "deleted_at",
        ]
    }

    # Note this uniqueness constraint is not part of the physical schema, i.e., it does
    # not exist in the migrations, but is required by `import_from_dict` to ensure the
    # correct filters are applied in order to identify uniqueness.
    #
    # The reason it does not physically exist is MySQL, PostgreSQL, etc. have a
    # different interpretation of uniqueness when it comes to NULL which is problematic
    # given the schema is optional.
    __table_args__ = (
        UniqueConstraint("database_id", "catalog", "schema", "table_name"),
    )

    table_name = Column(String(250), nullable=False)
    main_dttm_col = Column(String(250))
    currency_code_column = Column(String(250))
    database_id = Column(Integer, ForeignKey("dbs.id"), nullable=False)
    fetch_values_predicate = Column(Text)
    editors = relationship(
        Subject,
        secondary=sqlatable_editors,
        passive_deletes=True,
    )

    database: Database = relationship(
        "Database",
        backref=backref(
            "tables",
            cascade="all, delete-orphan",
            # SQLAlchemy 2.0 behavior: assigning `table.database` no longer
            # cascades the SqlaTable into the Database's session; callers must
            # add objects to a session explicitly.
            cascade_backrefs=False,
        ),
        foreign_keys=[database_id],
    )
    schema = Column(String(255))
    catalog = Column(String(256), nullable=True, default=None)
    sql = Column(utils.MediumText())
    is_sqllab_view = Column(Boolean, default=False)
    template_params = Column(Text)
    extra = Column(Text)
    # IANA zone the dataset is bucketed and filtered in. ``extra["timezone"]`` is
    # used while this is empty; see ``ExploreMixin.get_dataset_timezone``.
    timezone = Column(String(255), nullable=True, default=None)
    normalize_columns = Column(Boolean, default=False)
    always_filter_main_dttm = Column(Boolean, default=False)
    folders = Column(JSON, nullable=True)
    # Physical column the engine partitions on. Filters on the effective mapped
    # column are mirrored onto it so the engine can prune partitions.
    partition_column = Column(String(250))
    # Explicit override for the column whose filters are mirrored. NULL means
    # "follow `main_dttm_col`", so re-pointing the default datetime column moves
    # the mapping with it.
    partition_mapped_column = Column(String(250))

    baselink = "tablemodelview"

    export_fields = [
        "table_name",
        "main_dttm_col",
        "currency_code_column",
        "description",
        "default_endpoint",
        "database_id",
        "offset",
        "cache_timeout",
        "catalog",
        "schema",
        "sql",
        "params",
        "template_params",
        "filter_select_enabled",
        "fetch_values_predicate",
        "extra",
        "timezone",
        "normalize_columns",
        "always_filter_main_dttm",
        "folders",
        "partition_column",
        "partition_mapped_column",
    ]
    update_from_object_fields = [f for f in export_fields if f != "database_id"]
    export_parent = "database"
    export_children = ["metrics", "columns"]

    sqla_aggregations = {
        "COUNT_DISTINCT": lambda column_name: sa.func.COUNT(sa.distinct(column_name)),
        "COUNT": sa.func.COUNT,
        "SUM": sa.func.SUM,
        "AVG": sa.func.AVG,
        "MIN": sa.func.MIN,
        "MAX": sa.func.MAX,
    }

    @property
    def explorable_capabilities(self) -> ExplorableCapabilities:
        """Describe operations without changing source-owned access checks."""
        return sql_capabilities(
            samples=self.supports_samples,
            drill_to_detail=self.supports_drill_to_detail,
        )

    def __repr__(self) -> str:  # pylint: disable=invalid-repr-returned
        return self.name

    @property
    def db_extra(self) -> dict[str, Any]:
        return self.database.get_extra()

    @property
    def db_engine_spec(self) -> __builtins__.type[BaseEngineSpec]:
        return self.database.db_engine_spec

    @property
    def connection(self) -> str:
        return str(self.database)

    @property
    def description_markeddown(self) -> str:
        return utils.markdown(self.description or "")

    @property
    def datasource_name(self) -> str:
        return self.table_name

    @property
    def datasource_type(self) -> str:
        return self.type

    @property
    def database_name(self) -> str:
        return self.database.name

    @classmethod
    def get_datasource_by_name(
        cls,
        datasource_name: str,
        catalog: str | None,
        schema: str | None,
        database_name: str,
    ) -> SqlaTable | None:
        schema = schema or None
        query = (
            db.session.query(cls)
            .join(Database)
            .filter(cls.table_name == datasource_name)
            .filter(Database.database_name == database_name)
            .filter(cls.catalog == catalog)
        )
        # Handling schema being '' or None, which is easier to handle
        # in python than in the SQLA query in a multi-dialect way
        for tbl in query.all():
            if schema == (tbl.schema or None):
                return tbl
        return None

    @property
    def link(self) -> Markup:
        name = escape(self.name)
        url = escape(self.explore_url)
        anchor = f'<a target="_blank" href="{url}">{name}</a>'
        return Markup(anchor)  # noqa: S704

    def get_catalog_perm(self) -> str | None:
        """Returns catalog permission if present, database one otherwise."""
        return security_manager.get_catalog_perm(
            self.database.database_name,
            self.catalog,
        )

    def get_schema_perm(self) -> str | None:
        """Returns schema permission if present, database one otherwise."""
        return security_manager.get_schema_perm(
            self.database.database_name,
            self.catalog,
            self.schema or None,
        )

    def get_perm(self) -> str:
        """
        Return this dataset permission name
        :return: dataset permission name
        :raises DatasetInvalidPermissionEvaluationException: When database is missing
        """
        if self.database is None:
            raise DatasetInvalidPermissionEvaluationException()
        return f"[{self.database}].[{self.table_name}](id:{self.id})"

    @hybrid_property
    def name(self) -> str:  # pylint: disable=invalid-overridden-method
        return self.schema + "." + self.table_name if self.schema else self.table_name

    @property
    def full_name(self) -> str:
        return utils.get_datasource_full_name(
            self.database,
            self.table_name,
            catalog=self.catalog,
            schema=self.schema,
        )

    @property
    def dttm_cols(self) -> list[str]:
        l = [c.column_name for c in self.columns if c.is_dttm]  # noqa: E741
        if self.main_dttm_col and self.main_dttm_col not in l:
            # Only treat ``main_dttm_col`` as a datetime column when the column it
            # points to is actually temporal. A column whose "Is Temporal" flag was
            # removed must not keep being reported as a datetime column just because
            # it is still referenced by ``main_dttm_col`` (#30510). When the column
            # is not present on the dataset, fall back to the legacy behavior of
            # trusting ``main_dttm_col``.
            main_dttm_column: TableColumn | None = next(
                (c for c in self.columns if c.column_name == self.main_dttm_col),
                None,
            )
            if main_dttm_column is None or main_dttm_column.is_dttm:
                l.append(self.main_dttm_col)
        return l

    @property
    def num_cols(self) -> list[str]:
        return [c.column_name for c in self.columns if c.is_numeric]

    @property
    def any_dttm_col(self) -> str | None:
        cols = self.dttm_cols
        return cols[0] if cols else None

    @property
    def html(self) -> str:
        df = pd.DataFrame((c.column_name, c.type) for c in self.columns)
        df.columns = ["field", "type"]
        return df.to_html(
            index=False,
            classes=("dataframe table table-striped table-bordered table-condensed"),
        )

    @property
    def sql_url(self) -> str:
        # `Database.sql_url` returns `/sqllab/?dbid=N` — the base
        # already carries a query string, so the historical string concat
        # `+ "?table_name=" + str(...)` produced a second literal `?` and
        # corrupted the query parser. Parse + append + re-encode so
        # `table_name` is a real query param. `urlencode(quote_via=quote)`
        # delegates per-value escaping to `quote(safe="")`, which encodes
        # `/`, `&`, `=`, `#`, space, etc. — load-bearing for table names
        # containing those characters (regression tested).
        parts = urlsplit(self.database.sql_url)
        query = parse_qsl(parts.query, keep_blank_values=True)
        query.append(("table_name", str(self.table_name)))
        return urlunsplit(
            (
                parts.scheme,
                parts.netloc,
                parts.path,
                urlencode(query, quote_via=quote),
                parts.fragment,
            )
        )

    def external_metadata(self) -> list[ResultSetColumnType]:
        # todo(yongjie): create a physical table column type in a separate PR
        if self.sql:
            return get_virtual_table_metadata(dataset=self)
        return get_physical_table_metadata(
            database=self.database,
            table=Table(self.table_name, self.schema or None, self.catalog),
            normalize_columns=self.normalize_columns,
        )

    @property
    def time_column_grains(self) -> dict[str, Any]:
        return {
            "time_columns": self.dttm_cols,
            "time_grains": [grain.name for grain in self.database.grains()],
        }

    @property
    def select_star(self) -> str | None:
        # show_cols and latest_partition set to false to avoid
        # the expensive cost of inspecting the DB
        return self.database.select_star(
            Table(self.table_name, self.schema or None, self.catalog),
            show_cols=False,
            latest_partition=False,
        )

    @property
    def health_check_message(self) -> str | None:
        check = current_app.config["DATASET_HEALTH_CHECK"]
        return check(self) if check else None

    @property
    def granularity_sqla(self) -> list[tuple[Any, Any]]:
        return utils.choicify(self.dttm_cols)

    @property
    def time_grain_sqla(self) -> list[tuple[Any, Any]]:
        return [(g.duration, g.name) for g in self.database.grains() or []]

    @property
    def data(self) -> ExplorableData:
        data_ = super().data
        # Editors gate the "Edit dataset" action in Explore. They are serialized
        # with the same compact subject shape the dataset REST API exposes
        # (``editors.id`` / ``editors.label`` / ``editors.type``) so both
        # payloads can be consumed by the same frontend code.
        data_["editors"] = [
            {"id": editor.id, "label": editor.label, "type": editor.type}
            for editor in self.editors
        ]
        if self.type == "table":
            data_["granularity_sqla"] = self.granularity_sqla
            data_["time_grain_sqla"] = self.time_grain_sqla
            data_["main_dttm_col"] = self.main_dttm_col
            data_["currency_code_column"] = self.currency_code_column
            data_["fetch_values_predicate"] = self.fetch_values_predicate
            data_["template_params"] = self.template_params
            data_["is_sqllab_view"] = self.is_sqllab_view
            data_["health_check_message"] = self.health_check_message
            data_["extra"] = self.extra
            data_["timezone"] = self.timezone
            # Also from the older key or the deployment default. ``None`` with the
            # feature flag off.
            data_["effective_timezone"] = self.temporal_semantics.zone_name
            data_["always_filter_main_dttm"] = self.always_filter_main_dttm
            data_["normalize_columns"] = self.normalize_columns
            data_["partition_column"] = self.partition_column
            data_["partition_mapped_column"] = self.partition_mapped_column
            data_["partition_filter_mapping"] = self.partition_filter_mapping_summary
        return data_

    @property
    def partition_value_transform_default(self) -> str | None:
        """
        Transform the dataset editor pre-fills for a temporal mapped column.

        Engine syntax, so it comes from the engine spec rather than the editor:
        `unix_timestamp(:value)` is Hive-family and does not parse on Postgres,
        Trino or BigQuery. `None` means offer no pre-fill.
        """
        return self.db_engine_spec.partition_value_transform_default

    @property
    def partition_filter_mapping(self) -> dict[str, Any] | None:
        """
        `partition_filter_mapping_summary` under the name its payload uses.

        FAB resolves a `show_columns` entry as an attribute name, and the key
        Explore's indicator reads is `partition_filter_mapping` -- the dataset
        editor spreads this endpoint's result straight onto the chart's
        datasource, so the two names have to be the same one.
        """
        return self.partition_filter_mapping_summary

    @property
    def supports_partition_filter_mapping(self) -> bool:
        """
        Whether the editor should offer partition filter mapping for this dataset.

        A structural property of the engine, not of the dataset: mirroring a
        filter onto a partition column only prunes work on engines whose tables
        are laid out as partition directories (Hive-family). The editor reads it
        off the dataset payload so the dropdown never appears on an engine where
        the concept does not exist.
        """
        return self.db_engine_spec.supports_partition_filter_mapping

    @property
    def partition_filter_mapping_summary(self) -> dict[str, Any] | None:
        """
        Self-contained summary of the mapping for the Explore indicator.

        Deliberately not a lookup into `columns`: `data_for_slices` prunes
        columns no chart references, and the partition column is typically
        referenced by none of them, so anything reading it out of
        `datasource.columns` would work in Explore and break on dashboards.

        The indicator has to answer "would *this* filter be mirrored", which the
        mapped column alone cannot decide -- the query path also gates on the
        filter's operator, and range operators only mirror under a monotonic
        transform. So the summary carries the applicability contract rather than
        just the column names, and `mirrorable_operators` comes from the same
        helper `PartitionMapping.mirrors` uses; the operator matrix is not
        restated on the client.

        `active` is the save path's own verdict rather than an approximation of
        it. A transform that fails validation -- one missing `:value`, one that
        does not parse -- is saved inactive on purpose, so a cheaper signal here
        would advertise a mapping that never mirrors a filter. The parse this
        costs is memoized on `(transform, engine)` in `is_transform_active`, and
        datasets without a partition column never reach it. The advanced data
        type bail-out is not part of that verdict, so it is checked here as
        `resolve_partition_mapping` checks it.

        Gated by `partition_mapping_supported`, the same check
        `resolve_partition_mapping` makes: with the flag off, or on an engine
        that does not support partition filter mapping, nothing is mirrored, so
        reporting an active mapping would have the Explore indicator promise a
        predicate the query never carries.
        """
        if not self.partition_column or not partition_mapping_supported(self):
            return None

        columns_by_name = {column.column_name: column for column in self.columns}
        mapped_column_name = self.partition_mapped_column or self.main_dttm_col
        mapped_column = columns_by_name.get(mapped_column_name or "")
        transform = mapped_column.partition_value_transform if mapped_column else None
        partition_column = columns_by_name.get(self.partition_column)
        safety_refusal = epoch_mapping_refusal(
            self, mapped_column_name, self.partition_column, transform
        ) or raw_instant_refusal(
            self, mapped_column_name, self.partition_column, transform, probe=False
        )
        active = bool(
            not safety_refusal
            and partition_column is not None
            and not declares_array_type(partition_column.type)
            and not contains_jinja(partition_column.expression)
            and mapped_column is not None
            and mapped_column_name != self.partition_column
            and is_transform_active(transform, self.database.backend)
            and not has_active_advanced_data_type(mapped_column)
        )
        is_monotonic = bool(
            mapped_column is not None and mapped_column.partition_transform_is_monotonic
        )
        evaluable = (
            known_mirror_verdict(
                MirrorVerdictScope(self, mapped_column_name, self.partition_column),
                transform,
            )
            if active and transform
            else None
        )
        return {
            "partition_column": self.partition_column,
            "mapped_column": mapped_column_name,
            "active": active,
            "safety_refusal": safety_refusal,
            # Whether the last chart or preview of this mapping produced a mirror.
            # `active` is the save path's own verdict and deliberately stays
            # that -- a parse, which a misspelled function clears happily -- so
            # a second, weaker claim carries what only the engine can answer.
            # `None` means nothing has probed yet, which is honest on a cold
            # cache and is not `False`: reporting a working mapping as broken
            # until a chart runs trades one wrong claim for another.
            "evaluable": evaluable,
            # The transform `evaluable` above is a verdict *about*. The dataset
            # editor applies a stored refusal only while the expression in the
            # box still is this one -- without it, reopening a dataset whose
            # stored transform had failed and then fixing the transform left the
            # banner reporting the old failure against the new text.
            "evaluated_transform": transform if active else None,
            "is_monotonic": is_monotonic,
            # How much of a value this engine compares on the mapped column, so
            # the Explore indicator can replay the gates it otherwise cannot
            # see. On a column compared at day resolution an equality carrying a
            # time of day is declined, and so is any value the server cannot
            # read as an instant, whatever its operator; without this the glyph
            # would promise pruning the query does not do. Through the same
            # helper the query path uses, for the same reason
            # `mirrorable_operators` is.
            "literal_resolution": self._column_literal_resolution(mapped_column).value,
            # Whether the engine compares the mapped column as a date or
            # timestamp. There a string the server cannot read as ISO 8601 is
            # declined at every resolution -- the instant is what is probed, and
            # it has none -- which `literal_resolution` alone cannot tell the
            # glyph: a TIMESTAMP and a VARCHAR both compare the full value.
            "mapped_column_is_temporal": _is_temporal_column(mapped_column),
            # Which characters this database's driver and engine would not
            # spell the same way, for the same reason and read by the same
            # glyph: a filter value carrying one is declined by the query path
            # (see `partition_mapping.literal_round_trips`), and the glyph has
            # no way to work that out for itself -- it is a property of the
            # renderer and lexer pair, not of the value. Reported as the
            # characters rather than as one flag so an engine that disagrees
            # about only one of them, as Postgres does about the backslash,
            # does not cost the other its glyph. Asked through the query path's
            # own function, at the two characters that can end a literal early.
            "unmirrorable_value_chars": [
                character
                for character in ("'", "\\")
                if not value_round_trips(self.database, f"a{character}b")
            ],
            # What the glyph and the time range control promise, so empty until
            # the engine has confirmed the mapping. `evaluable` keeps saying
            # whether it was refused or just not asked yet, but this is the field
            # every promise reads, and a probe on this path would put a warehouse
            # round trip on every Explore and dashboard load.
            "mirrorable_operators": sorted(
                operator.value
                for operator in mirrorable_operators(
                    is_monotonic,
                    # Through the same helper `resolve_partition_mapping` uses,
                    # so the glyph cannot advertise an operator the query path
                    # declines to mirror.
                    equality_is_safe=equality_mirrors_safely(
                        mapped_column, self.database.db_engine_spec
                    ),
                )
            )
            if evaluable is True
            else [],
        }

    @property
    def extra_dict(self) -> dict[str, Any]:
        """``extra`` parsed as a JSON object, or ``{}`` when it is not one."""
        try:
            parsed = json.loads(self.extra)
        except (TypeError, ValueError, RecursionError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def get_fetch_values_predicate(
        self,
        template_processor: BaseTemplateProcessor | None = None,
    ) -> TextClause:
        fetch_values_predicate = self.fetch_values_predicate
        try:
            if template_processor:
                fetch_values_predicate = template_processor.process_template(
                    fetch_values_predicate
                )
            # Re-validate the rendered predicate with the same parser policy
            # as stored column and metric expressions before embedding it.
            validate_stored_expression(
                self.database, self.catalog, self.schema, fetch_values_predicate
            )
            if fetch_values_predicate:
                # Embed the query-time form of the predicate, the same one
                # column and metric expressions are embedded in, parsed as
                # the condition it is.
                fetch_values_predicate = self._validate_stored_expression(
                    fetch_values_predicate, predicate=True
                )
            return self.text(fetch_values_predicate)
        except (SupersetSecurityException, QueryClauseValidationException) as ex:
            message = (
                ex.error.message
                if isinstance(ex, SupersetSecurityException)
                else ex.message
            )
            raise QueryObjectValidationError(
                _(
                    "Fetch values predicate failed SQL validation: %(msg)s",
                    msg=message,
                )
            ) from ex
        except (TemplateError, SupersetSyntaxErrorException) as ex:
            msg = getattr(ex, "message", str(ex))
            raise QueryObjectValidationError(
                _(
                    "Error in jinja expression in fetch values predicate: %(msg)s",
                    msg=msg,
                )
            ) from ex

    def get_template_processor(self, /, **kwargs: Any) -> BaseTemplateProcessor:
        return get_template_processor(self.database, self, None, **kwargs)

    def get_sqla_table(self) -> TableClause:
        # For databases that support cross-catalog queries (like BigQuery),
        # include the catalog in the table identifier to generate
        # project.dataset.table format
        if self.catalog and self.database.db_engine_spec.supports_cross_catalog_queries:
            # SQLAlchemy doesn't have built-in catalog support for TableClause,
            # so we need to construct the full identifier manually with proper quoting
            catalog_quoted = self.quote_identifier(self.catalog)
            table_quoted = self.quote_identifier(self.table_name)

            if self.schema:
                schema_quoted = self.quote_identifier(self.schema)
                full_name = f"{catalog_quoted}.{schema_quoted}.{table_quoted}"
            else:
                full_name = f"{catalog_quoted}.{table_quoted}"

            # Use quoted_name with quote=False to prevent SQLAlchemy from re-quoting
            # the already-quoted identifier components
            return table(quoted_name(full_name, quote=False))

        if self.schema:
            if self.database.db_engine_spec.quote_table_includes_schema:
                return table(self.table_name, schema=self.schema)

            # This engine's `quote_table` doesn't qualify the identifier with the
            # schema (e.g. MongoDB/PyMongoSQL, which takes the whole FROM reference
            # as a literal collection name). Build the FROM-clause identifier the
            # same way `select_star` does for SQL Lab, and rely on
            # `adjust_engine_params` to select the schema at the connection level.
            full_table_name = self.database.db_engine_spec.quote_table(
                Table(self.table_name, self.schema),
                self.database.get_dialect(),
            )
            return table(quoted_name(full_table_name, quote=False))

        return table(self.table_name)

    def get_from_clause(
        self,
        template_processor: BaseTemplateProcessor | None = None,
    ) -> tuple[TableClause | Alias, str | None]:
        if not self.is_virtual:
            return self.get_sqla_table(), None

        return super().get_from_clause(template_processor)

    def adhoc_metric_to_sqla(  # noqa: C901
        self,
        metric: AdhocMetric,
        columns_by_name: dict[str, TableColumn],
        template_processor: BaseTemplateProcessor | None = None,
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
            label = utils.get_metric_name(metric, self.verbose_map)
        except ValueError as ex:
            raise QueryObjectValidationError(str(ex)) from ex

        if expression_type == utils.AdhocMetricExpressionType.SIMPLE:
            aggregate: Any = metric.get("aggregate")
            metric_column = metric.get("column") or {}
            column_name = cast(str, metric_column.get("column_name"))
            table_column: TableColumn | None = columns_by_name.get(column_name)
            if table_column:
                sqla_column = table_column.get_sqla_col(
                    template_processor=template_processor
                )
            else:
                sqla_column = column(
                    self.db_engine_spec.prepare_identifier(
                        column_name, exact_case=self.is_virtual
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
            expression: str | None = metric.get("sqlExpression")
            if not isinstance(expression, str) or not expression.strip():
                raise QueryObjectValidationError(
                    _("Adhoc metric SQL expression is invalid")
                )

            if not processed:
                try:
                    expression = self._process_metric_select_expression(
                        expression=expression,
                        engine=self.database.backend,
                        schema=self.schema,
                        template_processor=template_processor,
                    )
                except SupersetSecurityException as ex:
                    raise QueryObjectValidationError(ex.message) from ex

            sqla_metric = literal_column(expression)
        else:
            raise QueryObjectValidationError("Adhoc metric expressionType is invalid")

        return self.make_sqla_column_compatible(sqla_metric, label)

    def _render_adhoc_expression_for_metadata_lookup(
        self,
        sql_expression: str,
        template_processor: BaseTemplateProcessor | None,
    ) -> str:
        """Render Jinja in *sql_expression* so the result can be matched against
        column metadata.  Without this, a templated expression such as
        ``{{ filter_values('x')[0] }}`` is passed raw to ``get_column``, never
        matches, and falls back to ``literal_column`` — which breaks for virtual
        datasets because the rendered name isn't present in the FROM subquery."""
        if not template_processor:
            return sql_expression
        try:
            return template_processor.process_template(sql_expression)
        except (TemplateError, SupersetSyntaxErrorException) as ex:
            raise QueryObjectValidationError(
                _(
                    "Error in jinja expression in adhoc column: %(msg)s",
                    msg=str(ex),
                )
            ) from ex

    def _get_adhoc_column_rls_expression(
        self,
        col: AdhocColumn,
        rendered_sql: str,
        render: Callable[[str], str | None],
    ) -> str | None:
        """Match adhoc execution's metadata lookup and quoted-reference fallback."""
        if saved_column := self.get_column(rendered_sql.strip()):
            return render(saved_column.expression) if saved_column.expression else None
        if col.get("isColumnReference"):
            # Render the quoted source, never the already-rendered lookup SQL.
            return render(self.database.quote_identifier(col["sqlExpression"]))
        return rendered_sql

    def _shift_temporal_column_if_needed(
        self,
        sqla_column: ColumnClause,
        effective_offset_hours: float,
        pdf: str | None = None,
    ) -> tuple[ColumnClause, str | None]:
        """
        Apply a nonzero effective dataset offset to a temporal expression,
        converting text or an epoch stored in the ``pdf`` format first.

        :returns: The expression and the format the time grain still has to
            read it with: ``None`` for an epoch converted here, so that it isn't
            converted twice.
        """
        if not effective_offset_hours:
            return sqla_column, pdf
        shifted = self.db_engine_spec.get_temporal_column_shift_expr(
            self.db_engine_spec.get_parsed_temporal_column_expr(sqla_column, pdf),
            effective_offset_hours,
        )
        return shifted, None if pdf in EPOCH_FORMATS else pdf

    def _probe_adhoc_column(
        self, sql: str, sql_expression: str
    ) -> list[ResultSetColumnType]:
        """
        Run the zero-row type probe for an adhoc column.

        A database error here is typically a user-authored expression the
        database rejects (unknown column, or a function this engine doesn't
        support). Point at the expression instead of surfacing a bare driver
        error, and flag it as a warning rather than an unexpected error.
        """
        try:
            return get_columns_description(
                self.database,
                self.catalog,
                self.schema or None,
                sql,
            )
        except SupersetGenericDBErrorException as ex:
            raise SupersetGenericDBErrorException(
                message=_(
                    "The custom SQL expression %(expression)s could not be "
                    "run against this dataset's database: %(error)s. Check "
                    "that it only uses columns and functions this database "
                    "supports.",
                    expression=sql_expression,
                    error=ex.error.message,
                ),
                level=ErrorLevel.WARNING,
                extra=ex.error.extra,
            ) from ex

    def _type_probed_adhoc_expression(
        self, expression: str | None, native_type: str | None
    ) -> ColumnElement:
        """
        Build the column for an adhoc expression whose type came from the probe.

        A probed TIME or INTERVAL expression reports a STRING generic type, but
        engines such as PostgreSQL and DuckDB reject LIKE/ILIKE on it without
        a string cast. That type is carried on the expression, which is what
        the filter loop checks for the cast. Other types keep an untyped
        column.
        """
        spec = self.db_engine_spec.get_column_spec(native_type) if native_type else None
        if spec and isinstance(spec.sqla_type, (sa.types.Time, sa.types.Interval)):
            return literal_column(expression, type_=spec.sqla_type)
        return literal_column(expression)

    def adhoc_column_to_sqla(  # noqa: C901  # pylint: disable=too-many-locals
        self,
        col: AdhocColumn,
        force_type_check: bool = False,
        template_processor: BaseTemplateProcessor | None = None,
        apply_dataset_offset: bool = False,
        sql_shifted_temporal_labels: set[str] | None = None,
    ) -> tuple[ColumnElement, utils.GenericDataType | None]:
        """
        Turn an adhoc column into a sqlalchemy column.

        :param col: Adhoc column definition
        :param force_type_check: Should the column type be checked in the db.
               This is needed to validate if a filter with an adhoc column
               is applicable.
        :param template_processor: template_processor instance
        :param apply_dataset_offset: shift the selected axis before truncation
        :param sql_shifted_temporal_labels: labels shifted before truncation
        :returns: A tuple of (SQLAlchemy column, generic column type). The
            generic type is populated when the column type is resolved
            (either because the adhoc column matches a physical column, or
            because ``force_type_check`` triggered a DB probe); otherwise
            ``None``. Callers use it to coerce filter values to the correct
            Python type (e.g. numeric casts for numeric adhoc expressions).
        :rtype: tuple[sqlalchemy.sql.ColumnElement, Optional[GenericDataType]]
        """
        label = utils.get_column_name(col)
        sql_expression = col["sqlExpression"]
        time_grain = col.get("timeGrain")
        has_timegrain = col.get("columnType") == "BASE_AXIS" and time_grain
        is_dttm = False
        pdf = None
        is_column_reference = col.get("isColumnReference", False)
        generic_type: utils.GenericDataType | None = None
        native_type: str | None = None

        metadata_lookup_key = self._render_adhoc_expression_for_metadata_lookup(
            sql_expression, template_processor
        )

        # First, check if this is a column reference that exists in metadata
        if col_in_metadata := self.get_column(metadata_lookup_key.strip()):
            # Column exists in metadata - use it directly
            sqla_column = col_in_metadata.get_sqla_col(
                template_processor=template_processor
            )
            is_dttm = col_in_metadata.is_temporal
            pdf = col_in_metadata.python_date_format
            generic_type = col_in_metadata.type_generic
            native_type = col_in_metadata.type
        else:
            # Column doesn't exist in metadata or is not a reference - treat as ad-hoc
            # expression Note: If isColumnReference=true but column not found, we still
            # quote it as a fallback for backwards compatibility, though this indicates
            # the frontend sent incorrect metadata
            try:
                # For column references, conditionally quote identifiers that need it
                expression_to_process = sql_expression
                if is_column_reference:
                    expression_to_process = self.database.quote_identifier(
                        sql_expression
                    )

                expression = self._process_select_expression(
                    expression=expression_to_process,
                    engine=self.database.backend,
                    schema=self.schema,
                    template_processor=template_processor,
                )
            except SupersetSecurityException as ex:
                raise QueryObjectValidationError(ex.message) from ex

            sqla_column = literal_column(expression)
            if has_timegrain or force_type_check:
                # probe adhoc column type
                # Most databases populate cursor.description from query-plan
                # metadata, so WHERE FALSE (zero rows, no table scan) is
                # preferred — it avoids hitting row-read limits enforced by
                # engines like ClickHouse (max_rows_to_read).
                # A small number of drivers (Druid, Pinot) instead build
                # cursor.description by inspecting the first returned row;
                # for those we fall back to LIMIT 1.
                tbl, _unused_cte = self.get_from_clause(template_processor)
                if self.db_engine_spec.type_probe_needs_row:
                    qry = sa.select(sqla_column).limit(1).select_from(tbl)
                else:
                    qry = sa.select(sqla_column).where(sa.false()).select_from(tbl)
                sql = self.database.compile_sqla_query(
                    qry,
                    catalog=self.catalog,
                    schema=self.schema,
                )
                # A real DB/connectivity failure during the probe surfaces as a
                # SupersetGenericDBErrorException from get_columns_description and
                # is allowed to propagate unchanged; only a genuine empty result
                # (the column truly isn't there) is a ColumnNotFoundException.
                col_desc = self._probe_adhoc_column(sql, sql_expression)
                if not col_desc:
                    raise ColumnNotFoundException(message="Column not found")
                is_dttm = col_desc[0]["is_dttm"]  # type: ignore
                # ResultSet already resolves the generic type from the
                # driver's cursor.description; reuse it so callers can
                # coerce filter values correctly (e.g. numeric IN-lists
                # stay unquoted for numeric adhoc expressions like
                # CAST(... AS BIGINT)).
                generic_type = col_desc[0].get("type_generic")
                probed_type = col_desc[0].get("type")
                native_type = str(probed_type) if probed_type is not None else None
                sqla_column = self._type_probed_adhoc_expression(
                    expression, native_type
                )

        if is_dttm and has_timegrain and not self.temporal_semantics.is_unchanged:
            # The adhoc expression has no declared type, so give it the probed one
            # for engines that must tell TIMESTAMP from TIMESTAMPTZ.
            if native_type and isinstance(
                getattr(sqla_column, "type", None), sa.types.NullType
            ):
                spec_ = self.db_engine_spec.get_column_spec(
                    native_type, db_extra=self.db_extra
                )
                if spec_ and spec_.sqla_type:
                    sqla_column = sa.type_coerce(sqla_column, spec_.sqla_type)
            sqla_column = _timezone_bucketed_timestamp_expr(
                self.db_engine_spec,
                self.temporal_semantics,
                sqla_column,
                pdf,
                time_grain,
                label,
                sql_shifted_temporal_labels,
            )
        elif is_dttm and has_timegrain:
            if (
                apply_dataset_offset
                and self.db_engine_spec.supports_temporal_column_shift
                and (offset_hours := self.offset or 0)
                and not self._has_valid_dataset_timezone()
            ):
                effective_offset_hours = get_effective_hours_offset(
                    self.db_engine_spec,
                    native_type,
                    offset_hours,
                    db_extra=self.db_extra,
                    python_date_format=resolve_python_date_format(
                        col_in_metadata.column_name, pdf, self.db_extra
                    )
                    if col_in_metadata
                    else None,
                )
                sqla_column, pdf = self._shift_temporal_column_if_needed(
                    sqla_column,
                    effective_offset_hours,
                    pdf,
                )
                if sql_shifted_temporal_labels is not None:
                    sql_shifted_temporal_labels.add(label)
            sqla_column = self.db_engine_spec.get_timestamp_expr(
                col=sqla_column,
                pdf=pdf,
                time_grain=time_grain,
            )
        return self.make_sqla_column_compatible(sqla_column, label), generic_type

    def _get_series_orderby(
        self,
        series_limit_metric: Metric,
        metrics_by_name: dict[str, SqlMetric],
        columns_by_name: dict[str, TableColumn],
        template_processor: BaseTemplateProcessor | None = None,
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

    def query(self, query_obj: QueryObjectDict) -> QueryResult:
        """
        Executes the query for SqlaTable with additional column ordering logic.

        This overrides ExploreMixin.query() to add SqlaTable-specific behavior
        for handling column_order from extras.
        """
        # Get the base result from ExploreMixin
        # (explicitly, not super() which would hit BaseDatasource first)
        result = ExploreMixin.query(self, query_obj)

        # Apply SqlaTable-specific column ordering
        extras = query_obj.get("extras", {})
        column_order = extras.get("column_order")
        if column_order and isinstance(column_order, list) and not result.df.empty:
            existing_cols = [col for col in column_order if col in result.df.columns]
            remaining_cols = [
                col for col in result.df.columns if col not in existing_cols
            ]
            final_order = existing_cols + remaining_cols
            result.df = result.df[final_order]

        return result

    def get_sqla_table_object(self) -> Table:
        return self.database.get_table(
            Table(
                self.table_name,
                self.schema or None,
                self.catalog,
            )
        )

    def fetch_metadata(self) -> MetadataResult:
        """
        Fetches the metadata for the table and merges it in

        :return: Tuple with lists of added, removed and modified column names.
        """
        # Source connection setup can read metadata (for example impersonation
        # users). Keep those reads from flushing pending dataset changes before
        # an OAuth2 refresh can commit its rotating credentials independently.
        with db.session.no_autoflush:
            new_columns = self.external_metadata()
            metrics = [
                SqlMetric(**metric)
                for metric in self.database.get_metrics(
                    Table(
                        self.table_name,
                        self.schema or None,
                        self.catalog,
                    )
                )
            ]
        any_date_col = None
        db_engine_spec = self.db_engine_spec

        # If no `self.id`, then this is a new table, no need to fetch columns
        # from db.  Passing in `self.id` to query will actually automatically
        # generate a new id, which can be tricky during certain transactions.
        old_columns = (
            (
                db.session.query(TableColumn)
                .filter(TableColumn.table_id == self.id)
                .all()
            )
            if self.id
            else self.columns
        )

        old_columns_by_name: dict[str, TableColumn] = {
            col.column_name: col for col in old_columns
        }
        new_columns = _without_shadowed_nested_fields(new_columns, old_columns_by_name)
        new_column_names = {col["column_name"] for col in new_columns}
        results = MetadataResult(
            removed=[col for col in old_columns_by_name if col not in new_column_names]
        )

        # clear old columns before adding modified columns back
        columns = []
        for col in new_columns:
            old_column = old_columns_by_name.pop(col["column_name"], None)
            # Some engine specs (e.g. Trino, when expanding nested `ROW` columns)
            # provide an explicit SQL expression that must be used to select the
            # physical column, since simply quoting the dotted `column_name` as a
            # single identifier is not valid syntax for these nested fields.
            expression: str = col.get("expression") or ""
            if not old_column:
                results.added.append(col["column_name"])
                new_column = TableColumn(
                    column_name=col["column_name"],
                    type=col["type"],
                    table=self,
                )
                db.session.add(new_column)
                new_column.is_dttm = new_column.is_temporal
                # Set description from comment field if available
                if col.get("comment"):
                    new_column.description = col["comment"]
                db_engine_spec.alter_new_orm_column(new_column)
                if expression:
                    new_column.expression = expression
            else:
                new_column = old_column
                # Type and physical expression both feed generated SQL, so
                # either change is schema drift that must invalidate chart
                # cache keys (see changed_on bump below).
                if new_column.type != col["type"] or (
                    (new_column.expression or "") != expression
                ):
                    results.modified.append(col["column_name"])
                new_column.type = col["type"]
                new_column.expression = expression
                # Set description from comment field if available
                if col.get("comment"):
                    new_column.description = col["comment"]
            _default_unset_column_flags(new_column)
            columns.append(new_column)
            # Never the partition column. It is a technical column -- an epoch
            # integer, a lowercased region key -- that no analyst filters on,
            # which makes it a poor default datetime column on its own merits.
            # It is also the column a mapping points *at*, so choosing it here
            # resolves the mapping onto itself (`partition_mapped_column or
            # main_dttm_col`), a state every later write rejects as a blocking
            # self-mapping -- including a write that changes nothing but the
            # description.
            if (
                not any_date_col
                and new_column.is_temporal
                and col["column_name"] != self.partition_column
            ):
                any_date_col = col["column_name"]

        # Add back calculated (virtual) columns, i.e. those that weren't matched
        # against `new_columns` above and are thus still present in
        # `old_columns_by_name`. Nested physical ROW fields also carry an
        # expression; they are not calculated columns and must not be kept
        # when the source no longer lists them (delete-orphan then removes
        # the TableColumn row).
        leftover_columns = list(old_columns_by_name.values())
        dropped_physical_columns = any(
            not _is_calculated_column(col) for col in leftover_columns
        )
        columns.extend(col for col in leftover_columns if _is_calculated_column(col))
        self.columns = columns

        # A default the owner cleared stays cleared: NULL alone can't tell
        # "cleared" from "never set", so the dataset update marks the clear
        # in `extra`.
        extra = self.extra_dict
        if not self.main_dttm_col and not (
            isinstance(extra, dict) and extra.get(MAIN_DTTM_COL_CLEARED_KEY)
        ):
            self.main_dttm_col = any_date_col
        self.add_missing_metrics(metrics)

        # Apply config supplied mutations.
        current_app.config["SQLA_TABLE_MUTATOR"](self)

        # Child TableColumn rows own the FK, so mutating them (and reassigning
        # ``self.columns``) does not emit an UPDATE on this tables row.
        # AuditMixinNullable.changed_on onupdate therefore never fires, and
        # query_cache_key() keeps serving results computed against the previous
        # column definitions. Force the same bump DatasetDAO.update() applies
        # when columns are saved. See #43918.
        if results.added or results.modified or dropped_physical_columns:
            self.changed_on = datetime.now()

        db.session.merge(self)
        return results

    @classmethod
    def query_datasources_by_name(
        cls,
        database: Database,
        datasource_name: str,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> list[SqlaTable]:
        filters = {
            "database_id": database.id,
            "table_name": datasource_name,
        }
        if catalog:
            filters["catalog"] = catalog
        if schema:
            filters["schema"] = schema

        return db.session.query(cls).filter_by(**filters).all()

    @classmethod
    def query_datasources_by_permissions(  # pylint: disable=invalid-name
        cls,
        database: Database,
        permissions: set[str],
        catalog_perms: set[str],
        schema_perms: set[str],
    ) -> list[SqlaTable]:
        # remove empty sets from the query, since SQLAlchemy produces horrible SQL for
        # Model.column._in({}):
        #
        #   table.column IN (SELECT 1 FROM (SELECT 1) WHERE 1!=1)
        filters = [
            method.in_(perms)  # type: ignore[union-attr]
            for method, perms in zip(
                (SqlaTable.perm, SqlaTable.schema_perm, SqlaTable.catalog_perm),
                (permissions, schema_perms, catalog_perms),
                strict=False,
            )
            if perms
        ]

        return (
            db.session.query(cls)
            .filter_by(database_id=database.id)
            .filter(or_(*filters))
            .all()
        )

    @classmethod
    def get_eager_sqlatable_datasource(cls, datasource_id: int) -> SqlaTable:
        """Returns SqlaTable with columns and metrics."""
        return (
            db.session.query(cls)
            .options(
                sa.orm.subqueryload(cls.columns),
                sa.orm.subqueryload(cls.metrics),
            )
            .filter_by(id=datasource_id)
            .one()
        )

    @classmethod
    def get_all_datasources(cls) -> list[SqlaTable]:
        qry = db.session.query(cls)
        qry = cls.default_query(qry)
        return qry.all()

    @staticmethod
    def default_query(qry: Query) -> Query:
        return qry.filter_by(is_sqllab_view=False)

    def has_extra_cache_key_calls(self, query_obj: QueryObjectDict) -> bool:
        """
        Detects the presence of calls to `ExtraCache` methods in items in query_obj that
        can be templated. If any are present, the query must be evaluated to extract
        additional keys for the cache key. This method is needed to avoid executing the
        template code unnecessarily, as it may contain expensive calls, e.g. to extract
        the latest partition of a database.

        :param query_obj: query object to analyze (QueryObjectDict structure expected)
        :return: True if there are call(s) to an `ExtraCache` method, False otherwise
        """
        return any(
            ExtraCache.regex.search(statement)
            for statement in self.get_templatable_statements(query_obj)
        )

    def filter_value_order_may_matter(self, query_obj: QueryObjectDict) -> bool:
        """
        Whether the rendered SQL of query_obj could depend on the order of a
        filter's values, e.g. ``{{ filter_values('country')[0] }}``. Only a
        template can read that order, so this is False when templating is off
        or when no templatable statement contains a Jinja tag. A custom
        template processor may use its own syntax, so it is always True there.

        :param query_obj: query object to analyze (QueryObjectDict structure expected)
        :return: True unless the value order provably cannot reach the SQL
        """
        if not is_feature_enabled("ENABLE_TEMPLATE_PROCESSING"):
            return False
        processor = get_template_processors().get(
            self.database.backend, JinjaTemplateProcessor
        )
        if processor not in (JinjaTemplateProcessor, *DEFAULT_PROCESSORS.values()):
            return True
        return any(
            _has_jinja_markers(statement)
            for statement in self.get_templatable_statements(query_obj)
        )

    def get_templatable_statements(  # noqa: C901
        self, query_obj: QueryObjectDict
    ) -> list[str]:
        """
        The SQL snippets of query_obj that the template processor renders.

        Both cache-key checks rely on this list being complete:
        ``has_extra_cache_key_calls`` (per-user macros) and
        ``filter_value_order_may_matter`` (whether IN values may be keyed in
        sorted order). Any new templated site must be added here, otherwise
        two requests that render different SQL can share a cache entry.

        :param query_obj: query object to analyze (QueryObjectDict structure expected)
        :return: the templatable statements
        """
        templatable_statements: list[str] = []
        if self.sql:
            templatable_statements.append(self.sql)
        if self.fetch_values_predicate:
            templatable_statements.append(self.fetch_values_predicate)
        extras = query_obj.get("extras", {})
        if "where" in extras:
            templatable_statements.append(extras["where"])
        if "having" in extras:
            templatable_statements.append(extras["having"])
        calculated_columns: dict[str, Any] = {
            c.column_name: c.expression for c in self.columns if c.expression
        }
        calculated_columns_by_verbose_name: dict[str, Any] = {
            c.verbose_name: c.expression
            for c in self.columns
            if c.expression and c.verbose_name
        }
        metrics_by_name: dict[str, Any] = {
            m.metric_name: m.expression for m in self.metrics
        }

        templated_column_lookup: list[str] = []

        def column_expression(column_: Any) -> Any:
            """The templatable expression behind an adhoc or calculated column."""
            if utils.is_adhoc_column(column_):
                # ``adhoc_column_to_sqla`` looks the expression up against the
                # dataset's columns before treating it as SQL of its own, so an
                # adhoc column that only names a calculated column renders that
                # column's expression instead of this string. The frontend
                # builds that shape for an ``x_axis`` column reference.
                expression = column_["sqlExpression"] or ""
                if _has_jinja_markers(expression) or "{#" in expression:
                    # The lookup runs on the rendered expression, so a template
                    # can resolve to any calculated column and render its
                    # expression in place of this string.
                    templated_column_lookup.append(expression)
                return calculated_columns.get(expression.strip(), expression)
            if isinstance(column_, str):
                return calculated_columns.get(column_)
            return None

        def metric_expression(metric: Any) -> Any:
            """The templatable expression behind an adhoc or saved metric."""
            if utils.is_adhoc_metric(metric):
                if sql_expression := metric.get("sqlExpression"):
                    return sql_expression
                # A SIMPLE adhoc metric has no expression of its own, but
                # ``adhoc_metric_to_sqla`` wraps its aggregate around the
                # column's rendered expression, so a macro in a calculated
                # column reaches the SQL through it.
                metric_column = metric.get("column") or {}
                column_name = metric_column.get("column_name")
                return calculated_columns.get(column_name) if column_name else None
            if isinstance(metric, str):
                return metrics_by_name.get(metric)
            return None

        def filter_expression(flt: Any) -> Any:
            """The templatable expression a filter's ``col`` resolves to."""
            col = flt.get("col")
            if expression := column_expression(col):
                return expression
            if isinstance(col, str):
                # A filter column that is not a column name is resolved against
                # the columns' verbose names (right-click "Drill to detail by"
                # passes those) and then against the saved metrics, for a
                # filter that becomes a HAVING clause.
                return calculated_columns_by_verbose_name.get(
                    col
                ) or metrics_by_name.get(col)
            return None

        # ``get_sqla_query`` resolves ``groupby`` through the same column lookup
        # as ``columns``, and prefers it when both are set, so a calculated
        # column grouped on is rendered exactly like a selected one. In
        # practice ``QueryObject.to_dict()`` never emits a ``groupby`` key of
        # its own (``_rename_deprecated_fields`` folds it into ``columns`` at
        # construction time, and that is the only real caller of this
        # method), so this is defensive: it only matters for a caller that
        # builds a ``QueryObjectDict`` directly rather than through
        # ``QueryObject``.
        for column_ in [
            *(query_obj.get("columns") or []),
            *(query_obj.get("groupby") or []),
        ]:
            if expression := column_expression(column_):
                templatable_statements.append(expression)
        for metric in query_obj.get("metrics") or []:
            if expression := metric_expression(metric):
                templatable_statements.append(expression)
        # ``get_sqla_query`` renders these through the same template processor as
        # the columns and metrics above, so a macro in them must trigger the
        # extraction too, otherwise two users whose rendered SQL differs share a
        # cache key:
        #   - an adhoc metric in ``orderby``, or an ``orderby`` entry naming a
        #     saved metric or calculated column not selected by the query
        #   - ``series_limit_metric`` (and its legacy ``timeseries_limit_metric``
        #     alias), via ``_get_series_orderby``
        #   - a filter whose ``col`` resolves to a calculated column or a saved
        #     metric
        #   - the temporal column named by ``granularity``
        for order_by in query_obj.get("orderby") or []:
            entry = order_by[0] if isinstance(order_by, (list, tuple)) else order_by
            if expression := metric_expression(entry) or column_expression(entry):
                templatable_statements.append(expression)
        for limit_metric in (
            query_obj.get("series_limit_metric"),
            query_obj.get("timeseries_limit_metric"),
        ):
            if expression := metric_expression(limit_metric):
                templatable_statements.append(expression)
        for flt in query_obj.get("filter") or []:
            if isinstance(flt, dict) and (expression := filter_expression(flt)):
                templatable_statements.append(expression)
        if (raw_granularity := query_obj.get("granularity")) is not None:
            # The temporal column reaches the select list and the time filter
            # through ``get_timestamp_expression``, which renders its
            # expression. ``get_sqla_query`` falls back to ``main_dttm_col``
            # whenever ``granularity`` is not one of the temporal columns,
            # which includes an empty string, so the fallback is checked on
            # that condition rather than on ``granularity``'s truthiness.
            granularity = (
                self.main_dttm_col
                if raw_granularity not in self.dttm_cols
                else raw_granularity
            )
            if granularity:
                if expression := calculated_columns.get(granularity):
                    templatable_statements.append(expression)
                # When the dataset always filters on ``main_dttm_col`` and it
                # differs from the column ``granularity`` resolved to,
                # ``get_sqla_query`` adds a second, independent time filter on
                # ``main_dttm_col``, rendering that column's own expression
                # regardless of which column was actually named.
                if (
                    self.always_filter_main_dttm
                    and self.main_dttm_col
                    and self.main_dttm_col in self.dttm_cols
                    and self.main_dttm_col != granularity
                    and (expression := calculated_columns.get(self.main_dttm_col))
                ):
                    templatable_statements.append(expression)
        if templated_column_lookup:
            templatable_statements += templated_column_lookup
            templatable_statements += list(calculated_columns.values())
        if self.is_rls_supported:
            templatable_statements += [
                f.clause for f in security_manager.get_rls_filters(self)
            ]
        if is_feature_enabled("EMBEDDED_SUPERSET"):
            # Guest-token RLS clauses are templated when the query is built, so
            # macros they contain (e.g. get_guest_user_attribute) must also
            # trigger extra cache key extraction.
            templatable_statements += security_manager.get_guest_rls_filters_str(self)
        return templatable_statements

    @reuse_discovered_default_schema()
    def get_extra_cache_keys(self, query_obj: QueryObjectDict) -> list[Hashable]:
        """
        The cache key of a SqlaTable needs to consider any keys added by the parent
        class and any keys added via `ExtraCache`.

        For virtual datasets, RLS predicates are included in the cache key to ensure
        users with different RLS rules get different cached results.

        :param query_obj: query object to analyze
        :return: The extra cache keys
        """
        extra_cache_keys = super().get_extra_cache_keys(query_obj)
        if self.has_extra_cache_key_calls(query_obj):
            # Filter out keys that aren't parameters to get_sqla_query
            filtered_query_obj = {
                k: v for k, v in query_obj.items() if k in SQLA_QUERY_KEYS
            }
            # Without the mirrors. This runs *before* the chart cache lookup,
            # unconditionally, so probing here means a warehouse round trip on
            # a cache hit -- and on a relative range like "Last 24 hours" the
            # chart key is deliberately stable while the probe key moves every
            # second, so the probe misses every time. Skipping it cannot change
            # the key: the mirrors contribute nothing to `extra_cache_keys`,
            # which the Jinja template processor collects, and the mapping's own
            # identity is appended below. A miss falls through to SQL
            # generation, which probes.
            # Propagate construction errors without changing the caller's
            # metadata transaction or looking up a partial macro cache key.
            sqla_query = self.get_sqla_query(
                **cast(Any, filtered_query_obj),
                mirror_partition_filters=False,
                execute_prequeries=False,
            )
            extra_cache_keys += sqla_query.extra_cache_keys

        resolve_catalog = cache(self.database.get_default_catalog)
        resolve_schema = cache(self._get_rls_schema)
        extra_cache_keys.extend(
            self.get_inner_rls_cache_key(
                resolve_catalog=resolve_catalog,
                resolve_schema=resolve_schema,
                query_obj=query_obj,
            )
        )
        extra_cache_keys.extend(
            self._get_query_rls_cache_keys(
                query_obj,
                resolve_catalog=resolve_catalog,
                resolve_schema=resolve_schema,
            )
        )
        # An active partition filter mapping changes the SQL a cached result came
        # from, so it has to participate in the key or a mapping fix leaves stale
        # pruned results behind. Only appended when the mapping is actually
        # active, so keys don't churn for the entire installed base over a
        # feature nobody has enabled.
        #
        # Note `PARTITION_FILTER_MAPPING` must be configured as a static boolean.
        # `FEATURE_FLAGS` also accepts per-request callables, and a flag that
        # resolves per user or per tenant would let a flag-off user read a cache
        # entry written from pruned SQL by a flag-on user.
        if mapping := resolve_partition_mapping(self):
            extra_cache_keys.append(
                (
                    "partition_filter_mapping",
                    mapping.partition_column,
                    mapping.mapped_column,
                    mapping.value_transform,
                    mapping.is_monotonic,
                )
            )

        return list(set(extra_cache_keys))

    @reuse_discovered_default_schema()
    def get_fetch_values_predicate_cache_key(
        self, query_obj: QueryObjectDict
    ) -> str | None:
        """Mark a chart result whose query embeds a rewritten fetch values predicate.

        A query that applies the predicate embeds its query-time form, which
        differs from the stored text only when a sub-query in it reads a table
        with row filters. The marker keys exactly those results apart from ones
        computed from the stored text, whose key carried the same row filters.
        The row filters are collected for the predicate alone, rendered the way
        the chart query renders it, so every other key keeps its bytes.

        :param query_obj: the chart query
        :return: the marker, or ``None`` when the query embeds the stored text
        """
        if not (
            query_obj.get("apply_fetch_values_predicate")
            and self.fetch_values_predicate
            and self._get_query_rls_cache_keys(
                {"apply_fetch_values_predicate": True},
                template_processor=self._get_cache_key_template_processor(
                    query_obj, []
                ),
            )
        ):
            return None
        return FETCH_VALUES_PREDICATE_QUERY_TIME_CACHE_KEY

    def get_rendered_rls_cache_key(self) -> list[str]:
        """Fingerprint own RLS when templates can depend on viewer context.

        Scan only own RLS with the chart cache's macro detection, including
        guest-token clauses. Scanning the entire datasource would also load
        unrelated SQL, columns and metrics before every cache lookup.
        Compile the filters rather than collecting macro cache keys so even a
        macro opting out of extra keys cannot hide a different RLS predicate.
        Static RLS is already represented by ``get_rls_cache_key``.
        """
        if not any(
            ExtraCache.regex.search(clause)
            for clause in security_manager.get_rls_cache_key(self)
        ):
            return []
        return sorted(
            str(clause.compile(compile_kwargs={"literal_binds": True}))
            for clause in self.get_sqla_row_level_filters()
        )

    def _reads_request_resolved_tables(self, sql: str) -> bool:
        """Whether ``sql`` reads a table that only a request value names.

        Mirrors ``_authorize_request_resolved_tables``: tables in ``sql`` that
        the dataset SQL does not declare without request values. True when
        either side cannot be parsed. Both sides are qualified with the stored
        catalog and schema only, and the declared side renders with macros
        stubbed, so no connection is opened before the cache lookup.
        """
        raw_sql = self.sql or ""
        if "{{" not in raw_sql and "{%" not in raw_sql:
            return False
        if not any(
            macro in raw_sql
            for macro in JinjaTemplateProcessor.REQUEST_CONTROLLABLE_MACROS
        ):
            return False
        catalog, schema = self.catalog, self.schema or None
        tables = self._parse_qualified_tables(sql, catalog, schema)
        declared_tables = self._declared_tables(
            raw_sql, catalog, schema, discovery=True
        )
        if tables is None or declared_tables is None:
            return True
        return bool(tables - declared_tables)

    def get_inner_rls_cache_key(
        self,
        *,
        resolve_catalog: Callable[[], str | None] | None = None,
        resolve_schema: Callable[[], RLSSchema] | None = None,
        query_obj: QueryObjectDict | None = None,
    ) -> list[str]:
        """Key caches on table-bound inner RLS, with viewer isolation on failure."""
        from superset.utils.rls import (
            _get_cache_identity,
            collect_rls_predicates_for_sql,
        )

        if not (self.is_virtual and self.sql):
            return []
        sql = self.sql
        if query_obj is not None:
            try:
                sql = self._get_cache_key_template_processor(
                    query_obj, []
                ).render_for_discovery(sql.strip("\t\r\n; "))
            except Exception:  # pylint: disable=broad-except  # noqa: BLE001, S110
                # Keep the stored SQL; a parse failure keys per viewer.
                pass
        if self._reads_request_resolved_tables(sql):
            # Tables named by a request value are access-checked only when the
            # query is built, so entries reading them stay in a per-viewer
            # cache partition.
            return [f"rls-predicate-parse-failed-for-user-{_get_cache_identity()}"]
        return collect_rls_predicates_for_sql(
            sql,
            self.database,
            self.catalog,
            self.schema,
            exclude_dataset_id=self.id,
            include_global_guest_rls=False,
            resolve_catalog=resolve_catalog,
            resolve_schema=resolve_schema or self._get_rls_schema,
            key_resolved_schema=True,
        )

    @property
    def quote_identifier(self) -> Callable[[str], str]:
        return self.database.quote_identifier

    @staticmethod
    def before_update(
        mapper: Mapper,
        connection: Connection,
        target: SqlaTable,
    ) -> None:
        """
        Note this listener is called when any fields are being updated

        :param mapper: The table mapper
        :param connection: The DB-API connection
        :param target: The mapped instance being persisted
        :raises Exception: If the target table is not unique
        """
        target.load_database()
        security_manager.dataset_before_update(mapper, connection, target)

    @staticmethod
    def after_insert(
        mapper: Mapper,
        connection: Connection,
        target: SqlaTable,
    ) -> None:
        """
        Update dataset permissions after insert
        """
        target.load_database()
        security_manager.dataset_after_insert(mapper, connection, target)

    @staticmethod
    def after_delete(
        mapper: Mapper,
        connection: Connection,
        sqla_table: SqlaTable,
    ) -> None:
        """
        Update dataset permissions after delete
        """
        security_manager.dataset_after_delete(mapper, connection, sqla_table)

    def load_database(self: SqlaTable) -> None:
        # somehow the database attribute is not loaded on access
        if self.database_id and (
            not self.database or self.database.id != self.database_id
        ):
            session = inspect(self).session  # pylint: disable=disallowed-name
            self.database = session.query(Database).filter_by(id=self.database_id).one()

    def get_query_str(self, query_obj: QueryObjectDict) -> str:
        """Returns a query as a string using ExploreMixin implementation"""
        return ExploreMixin.get_query_str(self, query_obj)

    def text(self, clause: str) -> TextClause:
        """Returns a text clause using ExploreMixin implementation"""
        return ExploreMixin.text(self, clause)


sa.event.listen(SqlaTable, "before_update", SqlaTable.before_update)
sa.event.listen(SqlaTable, "after_insert", SqlaTable.after_insert)
register_delete_listener(
    DeleteListenerDeclaration(
        SqlaTable,
        "datasource_permission_cleanup",
        DeleteListenerEffect.PERMISSION_ARTIFACT,
        SqlaTable.after_delete,
    )
)

RLSFilterSubjects = DBTable(
    "rls_filter_subjects",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "subject_id",
        Integer,
        ForeignKey("subjects.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "rls_filter_id",
        Integer,
        ForeignKey("row_level_security_filters.id", ondelete="CASCADE"),
        nullable=False,
    ),
)

RLSFilterTables = DBTable(
    "rls_filter_tables",
    metadata,
    Column("table_id", Integer, ForeignKey("tables.id"), primary_key=True),
    Column(
        "rls_filter_id",
        Integer,
        ForeignKey("row_level_security_filters.id"),
        primary_key=True,
    ),
)


class RowLevelSecurityFilter(Model, AuditMixinNullable):
    """
    Custom where clauses attached to Tables and Roles.
    """

    __tablename__ = "row_level_security_filters"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), unique=True, nullable=False)
    description = Column(Text)
    filter_type = Column(
        Enum(
            *[filter_type.value for filter_type in utils.RowLevelSecurityFilterType],
            name="filter_type_enum",
            # No migration has ever created a native "filter_type_enum" type in
            # Postgres - the 2020-09-15 migration that added this column only
            # ever created a plain VARCHAR. That mismatch was harmless under
            # SQLAlchemy 1.4, but SQLAlchemy 2.0's postgresql "insertmanyvalues"
            # feature casts every bound parameter to its column type's DDL name
            # (`p2::filter_type_enum`) even for a single-row INSERT, which fails
            # outright since the type doesn't exist. native_enum=False keeps
            # this a plain VARCHAR (with a CHECK constraint) so the type
            # actually matches what's really in the database.
            native_enum=False,
        ),
    )
    group_key = Column(String(255), nullable=True)
    subjects = relationship(
        "Subject",
        secondary=RLSFilterSubjects,
        backref="row_level_security_filters",
    )

    tables = relationship(
        SqlaTable,
        overlaps="table",
        secondary=RLSFilterTables,
        backref="row_level_security_filters",
    )
    clause = Column(utils.MediumText(), nullable=False)
