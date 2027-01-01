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
"""A collection of ORM sqlalchemy models for SQL Lab"""

import builtins
import inspect
import logging
import re
from collections.abc import Callable, Hashable
from datetime import datetime
from functools import cache
from typing import Any, cast, Optional, TYPE_CHECKING

import sqlalchemy as sqla
from flask import current_app as app
from flask_appbuilder import Model
from flask_appbuilder.models.decorators import renders
from flask_babel import gettext as __
from humanize import naturaltime
from jinja2.exceptions import TemplateError
from markupsafe import Markup
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.engine.url import URL
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import backref, relationship
from sqlalchemy.sql.elements import ColumnElement, literal_column
from superset_core.queries.models import (
    Query as CoreQuery,
    SavedQuery as CoreSavedQuery,
)

from superset import security_manager
from superset.db_engine_specs.base import reuse_discovered_default_schema
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetException,
    SupersetParseError,
    SupersetSecurityException,
)
from superset.explorables.base import TimeGrainDict
from superset.explorables.capabilities import ExplorableCapabilities, sql_capabilities
from superset.jinja_context import BaseTemplateProcessor, get_template_processor
from superset.models.helpers import (
    AuditMixinNullable,
    ExploreMixin,
    ExtraJSONMixin,
    ImportExportMixin,
    SqlExpressionContext,
)
from superset.sql.parse import (
    CTASMethod,
    process_jinja_sql,
    Table,
)
from superset.sqllab.limiting_factor import LimitingFactor
from superset.superset_typing import DatasetColumnData, ExplorableData, QueryObjectDict
from superset.utils import json
from superset.utils.core import (
    GenericDataType,
    get_column_name,
    get_user_id,
    LongText,
    MediumText,
    QueryStatus,
    user_label,
)
from superset.utils.dates import naive_utcnow
from superset.utils.temporal_semantics import (
    resolve_temporal_semantics,
    TemporalSemantics,
)

if TYPE_CHECKING:
    from sqlalchemy.engine.base import Connection
    from sqlalchemy.orm.mapper import Mapper

    from superset.connectors.sqla.models import TableColumn
    from superset.db_engine_specs import BaseEngineSpec
    from superset.utils.rls import RLSSchema


logger = logging.getLogger(__name__)


class SqlTablesMixin:  # pylint: disable=too-few-public-methods
    @property
    def sql_tables(self) -> list[Table]:
        try:
            return list(
                process_jinja_sql(
                    self.sql,  # type: ignore
                    self.database,  # type: ignore
                ).tables
            )
        except (SupersetSecurityException, SupersetParseError, TemplateError):
            return []
        except SupersetException as ex:
            # Jinja macros such as ``{{ dataset(id) }}`` or ``{{ metric(...) }}``
            # may reference resources that no longer exist (e.g. a deleted
            # dataset). Surfacing the failure here would break list endpoints
            # that include ``sql_tables`` in their payload, hiding every saved
            # query from the user. Treat it as a parse failure instead.
            logger.warning("Unable to extract tables from SQL via Jinja: %s", ex)
            return []


class Query(
    CoreQuery,
    SqlTablesMixin,
    ExtraJSONMixin,
    ExploreMixin,
):  # pylint: disable=abstract-method,too-many-public-methods
    """ORM model for SQL query

    Now that SQL Lab support multi-statement execution, an entry in this
    table may represent multiple SQL statements executed sequentially"""

    __tablename__ = "query"
    type = "query"

    # Query results are raw rows, so samples are meaningful. Declared
    # explicitly (rather than relying on a fail-open ``getattr`` default)
    # so every member of ``DatasourceDAO.sources`` carries the capability.
    supports_samples: bool = True

    id = Column(Integer, primary_key=True)
    client_id = Column(String(11), unique=True, nullable=False)
    query_language = "sql"
    database_id = Column(Integer, ForeignKey("dbs.id"), nullable=False)

    # Store the tmp table into the DB only if the user asks for it.
    tmp_table_name = Column(String(256))
    tmp_schema_name = Column(String(256))
    user_id = Column(Integer, ForeignKey("ab_user.id"), nullable=True)
    status = Column(String(16), default=QueryStatus.PENDING)
    tab_name = Column(String(256))
    sql_editor_id = Column(String(256), index=True)
    schema = Column(String(256))
    catalog = Column(String(256), nullable=True, default=None)
    sql = Column(LongText())
    # Query to retrieve the results,
    # used only in case of select_as_cta_used is true.
    select_sql = Column(LongText())
    executed_sql = Column(LongText())
    # Could be configured in the superset config.
    limit = Column(Integer)
    limiting_factor = Column(
        Enum(LimitingFactor), server_default=LimitingFactor.UNKNOWN
    )
    select_as_cta = Column(Boolean)
    select_as_cta_used = Column(Boolean, default=False)
    ctas_method = Column(String(16), default=CTASMethod.TABLE.name)

    progress = Column(Integer, default=0)  # 1..100
    # # of rows in the result set or rows modified.
    rows = Column(Integer)
    error_message = Column(Text)
    # key used to store the results in the results backend
    results_key = Column(String(64), index=True)

    # Using Numeric in place of DateTime for sub-second precision
    # stored as seconds since epoch, allowing for milliseconds
    start_time = Column(Numeric(precision=20, scale=6))
    start_running_time = Column(Numeric(precision=20, scale=6))
    end_time = Column(Numeric(precision=20, scale=6))
    end_result_backend_time = Column(Numeric(precision=20, scale=6))
    tracking_url_raw = Column(Text, name="tracking_url")

    changed_on = Column(
        DateTime, default=naive_utcnow, onupdate=naive_utcnow, nullable=True
    )

    @property
    def explorable_capabilities(self) -> ExplorableCapabilities:
        """Describe SQL operations, not saved metrics or compatibility discovery."""
        return sql_capabilities(
            samples=self.supports_samples,
            # Query omits the attribute; subclasses that set it keep their value.
            drill_to_detail=getattr(self, "supports_drill_to_detail", True),
        )

    @hybrid_property
    def duration(self) -> Optional[float]:
        start = self.start_running_time or self.start_time
        if self.end_time is not None and start is not None:
            return float(self.end_time - start)
        return None

    @duration.expression  # type: ignore[no-redef]
    def duration(cls) -> ColumnElement:  # noqa: N805
        return sqla.func.coalesce(
            cls.end_time - sqla.func.coalesce(cls.start_running_time, cls.start_time),
            0,
        )

    database = relationship(
        "Database",
        foreign_keys=[database_id],
        backref=backref(
            "queries",
            cascade="all, delete-orphan",
            # SQLAlchemy 2.0 behavior: assigning `query.database` no longer
            # cascades the Query into the Database's session; callers must
            # add objects to a session explicitly.
            cascade_backrefs=False,
        ),
    )
    user = relationship(security_manager.user_model, foreign_keys=[user_id])

    __table_args__ = (sqla.Index("ti_user_id_changed_on", user_id, changed_on),)

    def get_template_processor(self, /, **kwargs: Any) -> BaseTemplateProcessor:
        return get_template_processor(self.database, None, self, **kwargs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "changed_on": self.changed_on.isoformat(),
            "dbId": self.database_id,
            "db": self.database.database_name if self.database else None,
            "endDttm": self.end_time,
            "errorMessage": self.error_message,
            "executedSql": self.executed_sql,
            "id": self.client_id,
            "queryId": self.id,
            "limit": self.limit,
            "limitingFactor": self.limiting_factor,
            "progress": self.progress,
            "rows": self.rows,
            "catalog": self.catalog,
            "schema": self.schema,
            "ctas": self.select_as_cta,
            "serverId": self.id,
            "sql": self.sql,
            "sqlEditorId": self.sql_editor_id,
            "startDttm": self.start_time,
            "state": self.status.lower(),
            "tab": self.tab_name,
            "tempSchema": self.tmp_schema_name,
            "tempTable": self.tmp_table_name,
            "userId": self.user_id,
            "user": user_label(self.user),
            "resultsKey": self.results_key,
            "trackingUrl": self.tracking_url,
            "extra": self.extra,
        }

    @property
    def name(self) -> str:
        """Name property"""
        ts = datetime.now().isoformat()
        ts = ts.replace("-", "").replace(":", "").split(".")[0]
        tab = self.tab_name.replace(" ", "_").lower() if self.tab_name else "notab"
        tab = re.sub(r"\W+", "", tab)
        return f"sqllab_{tab}_{ts}"

    @property
    def database_name(self) -> str:
        return self.database.name

    @property
    def username(self) -> str:
        return self.user.username

    @property
    def columns(self) -> list["TableColumn"]:
        from superset.connectors.sqla.models import (  # pylint: disable=import-outside-toplevel
            TableColumn,
        )

        return [
            TableColumn(
                column_name=col["column_name"],
                database=self.database,
                is_dttm=col["is_dttm"],
                filterable=True,
                groupby=True,
                type=col["type"],
            )
            for col in self.extra.get("columns", [])
        ]

    @property
    def db_extra(self) -> Optional[dict[str, Any]]:
        return None

    @property
    def data(self) -> ExplorableData:
        """Returns query data for the frontend"""
        order_by_choices = []
        for col in self.columns:
            column_name = str(col.column_name or "")
            order_by_choices.append(
                (json.dumps([column_name, True]), f"{column_name} " + __("[asc]"))
            )
            order_by_choices.append(
                (json.dumps([column_name, False]), f"{column_name} " + __("[desc]"))
            )

        return {
            "time_grain_sqla": [
                (g.duration, g.name) for g in self.database.grains() or []
            ],
            "filter_select": True,
            "name": self.tab_name,
            "columns": [cast(DatasetColumnData, o.data) for o in self.columns],
            "metrics": [],
            "id": self.id,
            "type": self.type,
            "sql": self.sql,
            "database": {"id": self.database_id, "backend": self.database.backend},
            "order_by_choices": order_by_choices,
            "catalog": self.catalog,
            "schema": self.schema,
            "verbose_map": {},
        }

    def raise_for_access(self) -> None:
        """
        Raise an exception if the user cannot access the resource.

        Re-validation of a SQL Lab query uses the same strict scoping as the
        initial execute path (``force_dataset_match=True``) so that fetching
        results, exporting CSV, and streaming-exporting all enforce the same
        per-table dataset-match requirement. ``raise_for_access`` parses
        ``executed_sql`` (the Jinja-rendered query that actually ran) when
        set, keeping the table set aligned with execution even though the
        original ``template_params`` are not persisted on the query record.

        This is the per-table authorization shared by every caller, including
        the Explore ``datasource_type=query`` endpoints (column values,
        expression validation, datasource metadata), so a query-backed chart
        shared with another user keeps working. Result retrieval adds an
        owner scope on top via :meth:`raise_for_results_access`.

        :raises SupersetSecurityException: If the user cannot access the resource
        """

        security_manager.raise_for_access(query=self, force_dataset_match=True)

    def raise_for_results_access(self) -> None:
        """
        Raise an exception if the user cannot retrieve this query's results.

        Beyond the per-table dataset and database checks in
        :meth:`raise_for_access`, retrieving a query's stored results is scoped
        to the user who ran the query, consistent with the visibility filter
        that ``QueryFilter`` applies to the query list and detail endpoints
        (``superset/queries/filters.py``): a user without the
        ``all_query_access`` permission only reaches their own queries. The
        result-retrieval commands look a ``Query`` up by a caller-supplied
        ``client_id`` / ``results_key``, so this owner scope is applied there
        rather than in :meth:`raise_for_access`, keeping the Explore
        ``datasource_type=query`` endpoints (which authorize by table access)
        usable for shared query-backed charts.

        :raises SupersetSecurityException: If the user cannot access the resource
        """

        if self.user_id != get_user_id() and not (
            security_manager.can_access_all_queries()
        ):
            raise SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
                    message=__("Cannot access the query"),
                    level=ErrorLevel.ERROR,
                )
            )

        self.raise_for_access()

    @property
    def db_engine_spec(
        self,
    ) -> builtins.type["BaseEngineSpec"]:  # pylint: disable=unsubscriptable-object
        return self.database.db_engine_spec

    @property
    def uid(self) -> str:
        return f"{self.id}__{self.type}"

    @property
    def is_rls_supported(self) -> bool:
        return False

    @property
    def cache_timeout(self) -> int:
        return 0

    @property
    def column_names(self) -> list[Any]:
        return [col.column_name for col in self.columns]

    @property
    def offset(self) -> int:
        return 0

    @property
    def main_dttm_col(self) -> Optional[str]:
        for col in self.columns:
            if col.get("is_dttm"):
                return col.get("column_name")
        return None

    @property
    def dttm_cols(self) -> list[Any]:
        return [col.column_name for col in self.columns if col.is_dttm]

    @property
    def schema_perm(self) -> str:
        if not self.database:
            return ""
        return (
            security_manager.get_schema_perm(
                self.database.database_name,
                self.catalog or self.database.get_default_catalog(),
                self.schema,
            )
            or ""
        )

    @property
    def perm(self) -> str:
        return f"[{self.database.database_name}].[{self.tab_name}](id:{self.id})"

    @property
    def default_endpoint(self) -> str:
        return ""

    @reuse_discovered_default_schema()
    def get_extra_cache_keys(self, query_obj: QueryObjectDict) -> list[Hashable]:
        """
        Include the RLS predicates that apply to this ad-hoc query's
        underlying tables in the cache key, mirroring what
        ``SqlaTable.get_extra_cache_keys`` already does for virtual datasets.

        ``is_rls_supported`` is ``False`` for a SQL Lab query (it has no RLS
        rules of its own to look up via ``get_rls_cache_key``), which left
        ``security_manager.get_rls_cache_key()`` contributing nothing here.
        Without this, two viewers of the same not-yet-saved query-backed
        chart (e.g. via a shared Explore permalink) with different RLS on
        the tables the query references would collide on the same cache
        entry, regardless of their own access.
        """
        if not self.sql:
            return []
        resolve_catalog = cache(self.database.get_default_catalog)
        resolve_schema = cache(self._get_rls_schema)
        predicates = self.get_inner_rls_cache_key(
            resolve_catalog=resolve_catalog, resolve_schema=resolve_schema
        )
        predicates.extend(
            self._get_query_rls_cache_keys(
                query_obj,
                resolve_catalog=resolve_catalog,
                resolve_schema=resolve_schema,
            )
        )
        return list(dict.fromkeys(predicates))

    def get_inner_rls_cache_key(
        self,
        *,
        resolve_catalog: Callable[[], str | None] | None = None,
        resolve_schema: Callable[[], "RLSSchema"] | None = None,
    ) -> list[str]:
        """Key query-backed caches on the RLS execution injects into inner tables."""
        from superset.utils.rls import collect_rls_predicates_for_sql

        if not self.sql:
            return []
        return collect_rls_predicates_for_sql(
            self.sql,
            self.database,
            self.catalog,
            self.schema,
            # Match ``get_from_clause``: a Query has no outer RLS application.
            include_global_guest_rls=True,
            resolve_catalog=resolve_catalog,
            resolve_schema=resolve_schema or self._get_rls_schema,
            key_resolved_schema=True,
        )

    def get_time_grains(self) -> list[TimeGrainDict]:
        """
        Get available time granularities from the database.

        Delegates to the database's time grain definitions.
        """
        return [
            {
                "name": grain.name,
                "function": grain.function,
                "duration": grain.duration,
            }
            for grain in (self.database.grains() or [])
        ]

    def has_drill_by_columns(self, column_names: list[str]) -> bool:
        """
        Check if the specified columns support drill-by operations.

        For Query objects, all columns are considered drillable since they
        come from ad-hoc SQL queries without predefined metadata.
        """
        if not column_names:
            return False
        return set(column_names).issubset(set(self.column_names))

    @property
    def tracking_url(self) -> Optional[str]:
        """
        Transform tracking url at run time because the exact URL may depend
        on query properties such as execution and finish time.
        """
        transform = app.config.get("TRACKING_URL_TRANSFORMER")
        url = self.tracking_url_raw
        if url and transform:
            sig = inspect.signature(transform)
            # for backward compatibility, users may define a transformer function
            # with only one parameter (`url`).
            args = [url, self][: len(sig.parameters)]
            url = transform(*args)
            logger.debug("Transformed tracking url: %s", url)
        return url

    @tracking_url.setter
    def tracking_url(self, value: str) -> None:
        self.tracking_url_raw = value

    def get_column(self, column_name: Optional[str]) -> Optional["TableColumn"]:
        if not column_name:
            return None
        for col in self.columns:
            if col.column_name == column_name:
                return col
        return None

    @property
    def temporal_semantics(self) -> TemporalSemantics:
        """
        No time zone. A query has no setting for one, so a deployment default
        could not be turned off here. A dataset saved from the query has one.
        """
        return resolve_temporal_semantics(
            dataset_zone_name=None, deployment_default=None
        )

    def adhoc_column_to_sqla(
        self,
        col: "AdhocColumn",  # type: ignore  # noqa: F821
        force_type_check: bool = False,
        template_processor: Optional[BaseTemplateProcessor] = None,
        apply_dataset_offset: bool = False,
        sql_shifted_temporal_labels: set[str] | None = None,
    ) -> tuple[ColumnElement, Optional[GenericDataType]]:
        """
        Turn an adhoc column into a sqlalchemy column.
        :param col: Adhoc column definition
        :param template_processor: template_processor instance
        :returns: A tuple of (SQLAlchemy column, generic column type). The
            generic type is resolved from query result column metadata when
            the adhoc label matches a known column; otherwise ``None``.
        :rtype: tuple[sqlalchemy.sql.ColumnElement, Optional[GenericDataType]]
        """
        label = get_column_name(col)
        sql_expression = col["sqlExpression"]
        time_grain = col.get("timeGrain")
        has_timegrain = col.get("columnType") == "BASE_AXIS" and time_grain
        is_dttm = False
        pdf = None
        sqla_type: Optional[sqla.types.TypeEngine] = None

        if col_in_metadata := self.get_column(sql_expression):
            is_dttm = col_in_metadata.is_temporal
            pdf = col_in_metadata.python_date_format
            # A TIME or INTERVAL result column reports a STRING generic type,
            # but engines such as PostgreSQL and DuckDB reject LIKE/ILIKE on
            # it without a string cast. Carrying that type on the expression
            # lets the filter loop apply the cast; other types keep an
            # untyped column.
            spec = (
                self.db_engine_spec.get_column_spec(col_in_metadata.type)
                if col_in_metadata.type
                else None
            )
            if spec and isinstance(
                spec.sqla_type, (sqla.types.Time, sqla.types.Interval)
            ):
                sqla_type = spec.sqla_type

        expression = self._process_sql_expression(
            sql_expression,
            SqlExpressionContext(
                self.database.backend,
                self.schema,
                template_processor,
            ),
        )
        sqla_column = literal_column(expression, type_=sqla_type)

        if is_dttm and has_timegrain:
            sqla_column = self.db_engine_spec.get_timestamp_expr(
                col=sqla_column,
                pdf=pdf,
                time_grain=time_grain,
            )

        col_meta = next((c for c in self.columns if c.column_name == label), None)
        generic_type = col_meta.type_generic if col_meta else None
        return self.make_sqla_column_compatible(sqla_column, label), generic_type


class SavedQuery(
    CoreSavedQuery,
    SqlTablesMixin,
    AuditMixinNullable,
    ExtraJSONMixin,
    ImportExportMixin,
):
    """ORM model for SQL query"""

    __tablename__ = "saved_query"

    # Saved queries are backed by raw rows, so samples are meaningful.
    # Declared explicitly (rather than relying on a fail-open ``getattr``
    # default) so every member of ``DatasourceDAO.sources`` carries the
    # capability.
    supports_samples: bool = True

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("ab_user.id"), nullable=True)
    db_id = Column(Integer, ForeignKey("dbs.id"), nullable=True)
    schema = Column(String(128))
    catalog = Column(String(256), nullable=True, default=None)
    label = Column(String(256))
    description = Column(Text)
    sql = Column(MediumText())
    template_parameters = Column(Text)
    user = relationship(
        security_manager.user_model,
        backref=backref(
            "saved_queries",
            cascade="all, delete-orphan",
            # SQLAlchemy 2.0 behavior: assigning `saved_query.user` no longer
            # cascades the SavedQuery into the User's session; callers must
            # add objects to a session explicitly.
            cascade_backrefs=False,
        ),
        foreign_keys=[user_id],
    )
    database = relationship(
        "Database",
        foreign_keys=[db_id],
        backref=backref(
            "saved_queries",
            cascade="all, delete-orphan",
            # SQLAlchemy 2.0 behavior: see `user` above.
            cascade_backrefs=False,
        ),
    )
    rows = Column(Integer, nullable=True)
    last_run = Column(DateTime, nullable=True)
    tags = relationship(
        "Tag",
        secondary="tagged_object",
        overlaps="objects,tag,tags",
        primaryjoin="and_(SavedQuery.id == TaggedObject.object_id, "
        "TaggedObject.object_type == 'query')",
        secondaryjoin="TaggedObject.tag_id == Tag.id",
        viewonly=True,  # cascading deletion already handled by superset.tags.models.ObjectUpdater.after_delete  # noqa: E501
    )

    export_parent = "database"
    export_fields = [
        "catalog",
        "schema",
        "label",
        "description",
        "sql",
        "template_parameters",
    ]

    def __repr__(self) -> str:
        return str(self.label)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
        }

    @property
    def type(self) -> str:
        """Datasource type discriminator, mirroring ``Query.type``."""
        return "saved_query"

    @property
    def name(self) -> str:
        """
        Expose ``label`` as ``name`` so callers that treat a ``SavedQuery`` as
        a generic datasource (e.g. chart create/update commands) can rely on
        a uniform ``name`` attribute across all datasource types.

        ``label`` is a nullable column, so fall back to an id-based name
        rather than returning ``None`` from a property typed as ``str``.
        """
        return self.label or f"Saved query {self.id}"

    @property
    def schema_perm(self) -> Optional[str]:
        """
        Schema-level permission string, mirroring ``Query.schema_perm``.

        Required so that ``SecurityManager.raise_for_access(datasource=...)``
        and the ``Slice`` ``before_insert``/``before_update`` listener (which
        copies ``perm``/``catalog_perm``/``schema_perm`` onto the chart) can
        treat a ``SavedQuery`` like any other datasource instead of raising
        ``AttributeError``.

        ``catalog`` is nullable, same as on ``Query``: a saved query against a
        database that has a default catalog can leave it unset, so fall back
        to ``self.database.get_default_catalog()`` the same way
        ``Query.schema_perm`` does -- otherwise this builds a ``[db].[schema]``
        permission string that never matches the ``[db].[catalog].[schema]``
        grant a schema-authorized user actually holds.
        """
        if not self.database:
            return None
        return security_manager.get_schema_perm(
            self.database.database_name,
            self.catalog or self.database.get_default_catalog(),
            self.schema,
        )

    @property
    def catalog_perm(self) -> Optional[str]:
        """Catalog-level permission string; see ``schema_perm`` above."""
        if not self.database:
            return None
        return security_manager.get_catalog_perm(
            self.database.database_name,
            self.catalog or self.database.get_default_catalog(),
        )

    @property
    def perm(self) -> str:
        """Object-level permission string; see ``schema_perm`` above."""
        return f"[{self.database.database_name}].[{self.name}](id:{self.id})"

    @property
    def data(self) -> ExplorableData:
        """
        Minimal explorable payload.

        ``SecurityManager`` builds access-denied error messages (and a few
        dashboard-RBAC lookups) off ``datasource.data["id"]``/``["name"]``
        for *every* datasource type it can be asked to authorize, not just
        ones that are actually explorable; without this a denied saved-query
        chart request fails with ``AttributeError`` instead of the intended
        403.
        """
        result: ExplorableData = {
            "id": self.id,
            "name": self.name,
            "type": "saved_query",
            "schema": self.schema,
            "catalog": self.catalog,
        }
        if self.database:
            result["database"] = {"id": self.db_id, "backend": self.database.backend}
        return result

    @property
    def pop_tab_link(self) -> Markup:
        return Markup(
            """
            <a href="/sqllab?savedQueryId={}">
                <i class="fa fa-link"></i>
            </a>
        """
        ).format(self.id)

    @property
    def user_email(self) -> str:
        return self.user.email

    @property
    def sqlalchemy_uri(self) -> URL:
        return self.database.sqlalchemy_uri

    def url(self) -> str:
        return f"/sqllab?savedQueryId={self.id}"

    @property
    def last_run_humanized(self) -> str:
        return naturaltime(datetime.now() - self.changed_on)

    @property
    def _last_run_delta_humanized(self) -> str:
        return naturaltime(datetime.now() - self.changed_on)

    @renders("changed_on")
    def last_run_delta_humanized(self) -> str:
        return self._last_run_delta_humanized

    def load_database(self) -> None:
        """Reload ``self.database`` from ``db_id`` if it's out of sync.

        Mirrors ``SqlaTable.load_database``: needed in ``before_update``
        because ``db_id`` may have just changed in-memory while the
        ``database`` relationship still points at the previously loaded row.
        """
        # pylint: disable=import-outside-toplevel
        from superset.models.core import Database

        if self.db_id and (not self.database or self.database.id != self.db_id):
            session = sqla.inspect(self).session  # pylint: disable=disallowed-name
            self.database = session.query(Database).filter_by(id=self.db_id).one()

    @staticmethod
    def before_update(
        mapper: "Mapper",
        connection: "Connection",
        target: "SavedQuery",
    ) -> None:
        target.load_database()
        security_manager.saved_query_before_update(mapper, connection, target)

    @staticmethod
    def after_delete(
        mapper: "Mapper",
        connection: "Connection",
        target: "SavedQuery",
    ) -> None:
        security_manager.saved_query_after_delete(mapper, connection, target)


sqla.event.listen(SavedQuery, "before_update", SavedQuery.before_update)
sqla.event.listen(SavedQuery, "after_delete", SavedQuery.after_delete)


class TabState(AuditMixinNullable, ExtraJSONMixin, Model):
    __tablename__ = "tab_state"

    # basic info
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("ab_user.id"))
    label = Column(String(256))
    active = Column(Boolean, default=False)

    # selected DB and schema
    database_id = Column(Integer, ForeignKey("dbs.id", ondelete="CASCADE"))
    database = relationship("Database", foreign_keys=[database_id])
    schema = Column(String(256))
    catalog = Column(String(256), nullable=True, default=None)

    # tables that are open in the schema browser and their data previews
    table_schemas = relationship(
        "TableSchema",
        cascade="all, delete-orphan",
        backref="tab_state",
        passive_deletes=True,
    )

    # the query in the textarea, and results (if any)
    sql = Column(MediumText())
    query_limit = Column(Integer)

    # latest query that was run
    latest_query_id = Column(
        String(11), ForeignKey("query.client_id", ondelete="SET NULL")
    )
    latest_query = relationship("Query")

    # other properties
    autorun = Column(Boolean, default=False)
    template_params = Column(Text)
    hide_left_bar = Column(Boolean, default=False)

    # any saved queries that are associated with the Tab State
    saved_query_id = Column(
        Integer, ForeignKey("saved_query.id", ondelete="SET NULL"), nullable=True
    )
    saved_query = relationship("SavedQuery", foreign_keys=[saved_query_id])

    def to_dict(self) -> dict[str, Any]:
        latest_query = None
        try:
            if self.latest_query:
                latest_query = self.latest_query.to_dict()
        except Exception:
            query = self.__dict__.get("latest_query")
            logger.warning(
                "Failed to load/serialize latest_query for tab state %s "
                "(latest_query_id=%s, query_status=%s)",
                self.id,
                self.latest_query_id,
                getattr(query, "status", "N/A"),
                exc_info=True,
            )

        return {
            "id": self.id,
            "user_id": self.user_id,
            "label": self.label,
            "active": self.active,
            "database_id": self.database_id,
            "catalog": self.catalog,
            "schema": self.schema,
            "table_schemas": [ts.to_dict() for ts in self.table_schemas],
            "sql": self.sql,
            "query_limit": self.query_limit,
            "latest_query": latest_query,
            "autorun": self.autorun,
            "template_params": self.template_params,
            "hide_left_bar": self.hide_left_bar,
            "saved_query": self.saved_query.to_dict() if self.saved_query else None,
            "extra_json": self.extra,
        }


class TableSchema(AuditMixinNullable, ExtraJSONMixin, Model):
    __tablename__ = "table_schema"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tab_state_id = Column(Integer, ForeignKey("tab_state.id", ondelete="CASCADE"))

    database_id = Column(
        Integer, ForeignKey("dbs.id", ondelete="CASCADE"), nullable=False
    )
    database = relationship("Database", foreign_keys=[database_id])
    schema = Column(String(256))
    catalog = Column(String(256), nullable=True, default=None)
    table = Column(String(256))

    # JSON describing the schema, partitions, latest partition, etc.
    description = Column(Text)

    expanded = Column(Boolean, default=False)

    def to_dict(self) -> dict[str, Any]:
        try:
            description = json.loads(self.description)
        except json.JSONDecodeError:
            description = None

        return {
            "id": self.id,
            "tab_state_id": self.tab_state_id,
            "database_id": self.database_id,
            "catalog": self.catalog,
            "schema": self.schema,
            "table": self.table,
            "description": description,
            "expanded": self.expanded,
        }
