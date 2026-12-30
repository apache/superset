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

"""Semantic layer models."""

from __future__ import annotations

import hashlib
import logging
import math
import uuid
from collections.abc import Collection, Hashable
from dataclasses import dataclass, field
from typing import Any, cast, TYPE_CHECKING

import pyarrow as pa
import sqlalchemy as sa
from flask_appbuilder import Model
from flask_babel import lazy_gettext as _
from sqlalchemy import Column, ForeignKey, Integer, String, Text
from sqlalchemy.engine.base import Connection
from sqlalchemy.orm import Mapped, object_session, relationship, Session
from sqlalchemy.orm.mapper import Mapper
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy_utils import UUIDType
from sqlalchemy_utils.types.json import JSONType
from superset_core.semantic_layers.layer import (
    SemanticLayer as SemanticLayerABC,
)
from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    Filter,
    Grain,
    GrainDefault,
    Metric,
    Operator,
    PredicateType,
    SemanticQuery,
    SemanticResult,
)
from superset_core.semantic_layers.view import (
    CompatibilityEvidence,
    SemanticView as SemanticViewABC,
)

from superset.common.query_object import QueryObject
from superset.common.utils.dataframe_utils import df_columns_to_num
from superset.common.utils.time_grain_utils import grouping_fields
from superset.exceptions import (
    InvalidPostProcessingError,
    QueryObjectValidationError,
)
from superset.explorables.base import TimeGrainDict
from superset.explorables.capabilities import (
    declared_capabilities,
    ExplorableCapabilities,
    project_operation_flags,
)
from superset.extensions import db, encrypted_field_factory
from superset.models.helpers import AuditMixinNullable, QueryResult, SoftDeleteMixin
from superset.result_set import stringify_extension_columns
from superset.semantic_layers.capabilities import supported_view_feature_names
from superset.semantic_layers.dimension_resolution import (
    dimension_support,
    dimensions_by_name,
    DimensionUsage,
    GrainSelectionError,
    has_grain_options,
    resolve_dimensions,
    select_dimension,
)
from superset.semantic_layers.exceptions import (
    discover_dimensions,
    discover_metrics,
    DiscoveryTarget,
    execute_semantic_query,
    normalize_provider_request_errors,
    provider_code,
    read_compatibility_evidence,
    SemanticLayerQueryRejectedError,
)
from superset.semantic_layers.execution import (
    configured_namespace,
    metadata_namespace,
    SemanticBindingMemo,
    user_cache_partition,
)
from superset.semantic_layers.mapper import (
    calendar_operands,
    get_results,
    IncompleteCalendarDefinitionError,
    SUPPORTED_FILTER_OPERATORS,
    validate_mapped_grains,
)
from superset.semantic_layers.registry import registry
from superset.utils import json
from superset.utils.core import GenericDataType, TIME_COMPARISON
from superset.utils.sqlalchemy_events import (
    DeleteListenerDeclaration,
    DeleteListenerEffect,
    register_delete_listener,
)

if TYPE_CHECKING:
    from superset.superset_typing import ExplorableData, QueryObjectDict, TimeWindow


logger = logging.getLogger(__name__)


def get_column_type(semantic_type: pa.DataType) -> GenericDataType:
    """
    Map Arrow data types to generic data types.
    """
    if pa.types.is_date(semantic_type) or pa.types.is_timestamp(semantic_type):
        return GenericDataType.TEMPORAL
    if pa.types.is_time(semantic_type):
        return GenericDataType.TEMPORAL
    if (
        pa.types.is_integer(semantic_type)
        or pa.types.is_floating(semantic_type)
        or pa.types.is_decimal(semantic_type)
        or pa.types.is_duration(semantic_type)
    ):
        return GenericDataType.NUMERIC
    if pa.types.is_boolean(semantic_type):
        return GenericDataType.BOOLEAN
    return GenericDataType.STRING


@dataclass(frozen=True)
class MetricMetadata:
    metric_name: str
    expression: str
    verbose_name: str | None = None
    description: str | None = None
    d3format: str | None = None
    currency: dict[str, Any] | None = None
    warning_text: str | None = None
    certified_by: str | None = None
    certification_details: str | None = None


@dataclass(frozen=True)
class ColumnMetadata:
    column_name: str
    type: str
    is_dttm: bool
    verbose_name: str | None = None
    description: str | None = None
    groupby: bool = True
    filterable: bool = True
    expression: str | None = None
    python_date_format: str | None = None
    advanced_data_type: str | None = None
    extra: str | None = None


_METADATA_GENERATIONS_KEY: str = "semantic_layer_metadata_generations"


@dataclass
class _MetadataGenerations:
    """Session-local generations, captured before discovery and forgotten on Save."""

    generations: dict[uuid.UUID, str] = field(default_factory=dict)
    namespaces: dict[sa.engine.Engine, str] = field(default_factory=dict)

    @classmethod
    def for_session(cls, session: Session) -> _MetadataGenerations:
        """Keep the memo's storage convention in one place."""
        if _METADATA_GENERATIONS_KEY not in session.info:
            session.info[_METADATA_GENERATIONS_KEY] = cls()
        return cast(_MetadataGenerations, session.info[_METADATA_GENERATIONS_KEY])

    def capture(self, layer: SemanticLayer, session: Session) -> str:
        """Web, task and MCP operations share a credential-independent identity."""
        if layer.uuid not in self.generations:
            namespace: str = configured_namespace()
            if not namespace:
                engine: sa.engine.Engine = session.get_bind(mapper=SemanticLayer).engine
                if engine not in self.namespaces:
                    self.namespaces[engine] = metadata_namespace(
                        session.connection(bind_arguments={"mapper": SemanticLayer})
                    )
                namespace = self.namespaces[engine]
            identity: list[str] = ["namespace", namespace]
            scope: str = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            self.generations[layer.uuid] = f"{scope}:{layer.uuid}:{layer.cache_version}"
        return self.generations[layer.uuid]

    def forget(self, layer_uuid: uuid.UUID) -> None:
        """Permit a fresh capture after an authorized ``cache_version`` increment."""
        self.generations.pop(layer_uuid, None)


class SemanticLayer(AuditMixinNullable, Model):
    """
    Semantic layer model.

    A semantic layer provides an abstraction over data sources,
    allowing users to query data through a semantic interface.
    """

    __tablename__ = "semantic_layers"

    uuid = Column(UUIDType(binary=True), primary_key=True, default=uuid.uuid4)

    # Core fields
    name = Column(String(250), nullable=False)
    description = Column(Text, nullable=True)
    type = Column(String(250), nullable=False)  # snowflake, etc

    configuration = Column(encrypted_field_factory.create(JSONType), default="{}")
    # Tracks the schema version of the configuration JSON field to aid with
    # migrations as the configuration schema evolves over time.
    configuration_version = Column(Integer, nullable=False, default=1)
    cache_version: Mapped[int] = Column(Integer, nullable=False, server_default="0")
    cache_timeout = Column(Integer, nullable=True)

    # Permission string for FAB's datasource_access PVM mechanism.
    perm = Column(String(1000), nullable=True)

    # The database refuses to delete a layer that still has views, so the ORM
    # must neither delete nor orphan them: ``passive_deletes="all"`` leaves loaded
    # views untouched and lets the restrictive foreign key decide.
    semantic_views: Mapped[list[SemanticView]] = relationship(
        "SemanticView",
        back_populates="semantic_layer",
        passive_deletes="all",
    )

    def __repr__(self) -> str:
        return self.name or str(self.uuid)

    def get_perm(self) -> str:
        """Compute the permission string for this semantic layer."""
        return f"[{self.name}](id:{self.uuid.hex})"

    def raise_for_access(self) -> None:
        """Check that the user has access to this semantic layer."""
        from superset import security_manager
        from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
        from superset.exceptions import SupersetSecurityException

        if security_manager.can_access_all_datasources():
            return

        if self.perm and security_manager.can_access("datasource_access", self.perm):
            return

        raise SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                message=str(_("You don't have access to this semantic layer.")),
                level=ErrorLevel.ERROR,
            )
        )

    @staticmethod
    def after_insert(
        mapper: Mapper,
        connection: Connection,
        target: "SemanticLayer",
    ) -> None:
        from superset import security_manager

        security_manager.semantic_layer_after_insert(mapper, connection, target)

    @staticmethod
    def before_update(
        mapper: Mapper,
        connection: Connection,
        target: "SemanticLayer",
    ) -> None:
        from superset import security_manager

        security_manager.semantic_layer_before_update(mapper, connection, target)

    @staticmethod
    def after_delete(
        mapper: Mapper,
        connection: Connection,
        target: "SemanticLayer",
    ) -> None:
        from superset import security_manager

        security_manager.semantic_layer_after_delete(mapper, connection, target)

    @property
    def metadata_generation(self) -> str:
        """Capture the database-scoped metadata generation once per session.

        This is the host's cache identity for the layer's metadata: it keys host
        caches and is passed to providers as ``cache_token``.
        """
        session: Session = object_session(self) or db.session
        return _MetadataGenerations.for_session(session).capture(self, session)

    def clear_metadata_cache(self) -> None:
        """Rotate atomically in the caller's transaction without provider I/O."""
        session: Session = object_session(self) or db.session
        session.execute(
            sa.update(SemanticLayer)
            .where(SemanticLayer.uuid == self.uuid)
            .values(cache_version=SemanticLayer.cache_version + 1)
            .execution_options(synchronize_session=False)
        )
        session.expire(self, ["cache_version"])
        SemanticBindingMemo.for_layer(self).forget(self)
        _MetadataGenerations.for_session(session).forget(self.uuid)
        instance: object
        for instance in session.identity_map.values():
            if isinstance(instance, SemanticView):
                # Unknown/expired ownership is safe to forget, without a SELECT.
                if (
                    sa.inspect(instance).dict.get("semantic_layer_uuid", self.uuid)
                    == self.uuid
                ):
                    instance.reset_metadata_generation()

    @property
    def implementation(self) -> SemanticLayerABC[Any, SemanticViewABC]:
        """Return the operation's guarded, identity-bound provider layer."""
        return SemanticBindingMemo.for_layer(self).bind(self)[0]


class SemanticView(SoftDeleteMixin, AuditMixinNullable, Model):
    """
    Semantic view model.

    A semantic view represents a queryable view within a semantic layer. With
    ``SOFT_DELETE`` on, deleting a view archives it, like a dataset.
    """

    __tablename__ = "semantic_views"

    # Semantic views expose pre-defined metrics and dimensions, not raw rows,
    # so neither the "Samples" tab in Explore nor the "Drill to detail"
    # affordance from the chart 3-dots menu can return anything meaningful.
    supports_samples: bool = False
    supports_drill_to_detail: bool = False

    @property
    def explorable_capabilities(self) -> ExplorableCapabilities:
        """Adapt SDK features without advertising host SQL/raw-row operations."""
        return ExplorableCapabilities(
            supported_operators=frozenset(SUPPORTED_FILTER_OPERATORS),
            features=supported_view_feature_names(
                getattr(self.implementation, "features", None)
            ),
        )

    # Semantic views have no dataset-level SQL predicate for fetching filter values.
    fetch_values_predicate: None = None

    # Use integer as the primary key for cross-database auto-increment
    # compatibility (sa.Identity() is not supported in MySQL or SQLite).
    # The uuid column is a secondary unique identifier used in URLs and perms.
    id = Column(Integer, primary_key=True, autoincrement=True)
    uuid = Column(UUIDType(binary=True), unique=True, default=uuid.uuid4)

    # Core fields
    name = Column(String(250), nullable=False)
    description = Column(Text, nullable=True)

    configuration = Column(encrypted_field_factory.create(JSONType), default="{}")
    # Tracks the schema version of the configuration JSON field to aid with
    # migrations as the configuration schema evolves over time.
    configuration_version = Column(Integer, nullable=False, default=1)
    cache_timeout = Column(Integer, nullable=True)

    # Permission string for FAB's datasource_access PVM mechanism.
    perm = Column(String(1000), nullable=True)

    # Semantic layer relationship
    semantic_layer_uuid = Column(
        UUIDType(binary=True),
        ForeignKey("semantic_layers.uuid"),
        nullable=False,
    )
    semantic_layer: SemanticLayer = relationship(
        "SemanticLayer",
        back_populates="semantic_views",
        foreign_keys=[semantic_layer_uuid],
    )

    def __repr__(self) -> str:
        return self.name or str(self.uuid)

    @classmethod
    def restore_audience_clause(cls, user_id: int | None) -> ColumnElement[bool]:
        """Match the archived views a non-admin may list and restore.

        Semantic views have no editors, so the audience is the creator, the
        same person who may delete the view. Guests and anonymous callers
        never match, including views whose creator was deleted.
        """
        from superset import security_manager

        if user_id is None or security_manager.is_guest_user():
            return sa.false()
        return cls.created_by_fk == user_id

    def get_perm(self, layer_name: str | None = None) -> str:
        """Compute the permission string for this semantic view."""
        if layer_name is None:
            layer_name = self.semantic_layer.name if self.semantic_layer else "unknown"
        return f"[{layer_name}].[{self.name}](id:{self.id})"

    @staticmethod
    def after_insert(
        mapper: Mapper,
        connection: Connection,
        target: "SemanticView",
    ) -> None:
        from superset import security_manager

        security_manager.semantic_view_after_insert(mapper, connection, target)

    @staticmethod
    def before_update(
        mapper: Mapper,
        connection: Connection,
        target: "SemanticView",
    ) -> None:
        from superset import security_manager

        security_manager.semantic_view_before_update(mapper, connection, target)

    @staticmethod
    def after_delete(
        mapper: Mapper,
        connection: Connection,
        target: "SemanticView",
    ) -> None:
        from superset import security_manager

        security_manager.semantic_view_after_delete(mapper, connection, target)

    @property
    def implementation(self) -> SemanticViewABC:
        """Return a view from the same memo and identity as its owning layer."""
        layer: SemanticLayerABC[Any, Any]
        views: dict[tuple[str, str], SemanticViewABC]
        layer, views = SemanticBindingMemo.for_layer(self.semantic_layer).bind(
            self.semantic_layer
        )
        self._capture_metadata_generation()
        configuration: dict[str, Any] = json.loads(self.configuration)
        key: tuple[str, str] = (self.name, json.dumps(configuration, sort_keys=True))
        if key not in views:
            with provider_code():
                views[key] = layer.get_semantic_view(self.name, configuration)
        return views[key]

    # =========================================================================
    # Explorable protocol implementation
    # =========================================================================

    def get_query_result(self, query_object: QueryObject) -> QueryResult:
        """Execute a semantic query only when guest row restrictions are enforceable."""
        from superset import security_manager

        security_manager.raise_for_unsupported_guest_rls(self)
        result: QueryResult = get_results(query_object)
        if query_object.post_processing and not result.df.empty:
            # Nullable integer metrics arrive as exact Python ints; calculations
            # need numbers, as for SQL datasets. Plain chart data stays exact.
            metric_names: list[str] = query_object.metric_names
            df_columns_to_num(
                result.df,
                {
                    *metric_names,
                    *(
                        TIME_COMPARISON.join([metric, offset])
                        for metric in metric_names
                        for offset in query_object.time_offsets
                    ),
                },
            )
            try:
                result.df = query_object.exec_post_processing(result.df)
            except InvalidPostProcessingError as ex:
                raise QueryObjectValidationError(ex.message) from ex
        return result

    def get_query_str(self, query_obj: QueryObjectDict) -> str:
        """Reject previews because provider queries are returned with chart data."""
        raise QueryObjectValidationError(
            _(
                "A semantic view's provider query is produced when the chart runs "
                "and returned with its data."
            )
        )

    @property
    def normalize_columns(self) -> bool:
        """Dimension names are provider-verbatim; nothing to (de)normalize.

        Exists for the datasource values endpoint, which reads it before
        requesting filter-value suggestions.
        """
        return False

    @normalize_provider_request_errors()
    def values_for_column(
        self,
        column_name: str,
        limit: int = 10000,
        denormalize_column: bool = False,  # pylint: disable=unused-argument
        array_elements: bool = False,  # pylint: disable=unused-argument
        search: str | None = None,
        time_window: TimeWindow | None = None,  # pylint: disable=unused-argument
    ) -> list[Any]:
        """Return the distinct values of one dimension for filter suggestions.

        Delegates to the provider ABC's purpose-built ``get_values`` — an
        abstract member every provider implements, consumed here for the
        first time. ``search`` narrows at the provider with a containment
        ``LIKE`` filter on string dimensions, so values beyond the first page are
        findable. Non-string dimensions use the bounded page without a LIKE filter.
        Two documented parity gaps with datasets, both inherent to
        the standard filter model: case sensitivity follows the provider's
        collation (no case-folding operator), and ``%``/``_`` in the search
        term act as wildcards (no portable escape declaration; over-matching
        is the safe failure for suggestions). Provider rejections and faults
        use the same host classification as chart queries. A failed search
        never retries without its narrowing filter.

        ``get_values`` takes no limit or order, so both are applied here:
        sorted ascending (nulls first) and then truncated, so the page is
        deterministic and not an arbitrary provider-order subset.
        ``denormalize_column`` and ``array_elements`` are dataset concepts
        (dialect name denormalization, array-element explosion) with no
        semantic-view counterpart; they are accepted for endpoint signature
        compatibility and ignored. So is ``time_window``: time range limits don't
        bound a semantic view's value list.

        Raises ``KeyError`` for a name that is not a dimension of the view —
        a metric name included — which the endpoint reports as the caller's
        error naming the column, exactly as a dataset does.
        """
        dimensions: dict[str, Dimension] = {
            dimension.name: dimension for dimension in self._unique_dimensions
        }
        if column_name not in dimensions:
            raise KeyError(column_name)
        catalog_dimension: Dimension = dimensions[column_name]
        dimension: DimensionSelection = select_dimension(
            catalog_dimension, catalog_dimension.ungrained_filter
        )
        dimension_type: pa.DataType = dimension.type
        if pa.types.is_dictionary(dimension_type):
            dimension_type = dimension_type.value_type
        narrowing: Filter | None = (
            Filter(
                type=PredicateType.WHERE,
                column=dimension,
                operator=Operator.LIKE,
                value=f"%{search}%",
            )
            if search
            and (
                pa.types.is_string(dimension_type)
                or pa.types.is_large_string(dimension_type)
                or pa.types.is_string_view(dimension_type)
            )
            else None
        )
        try:
            result: SemanticResult = execute_semantic_query(
                self.implementation.get_values,
                dimension,
                {narrowing} if narrowing is not None else None,
            )
        except SemanticLayerQueryRejectedError as ex:
            logger.warning(
                "Semantic view %s rejected value suggestions for dimension %s (%s)",
                self.uuid,
                dimension.name,
                ex.code.value,
            )
            raise

        # Some drivers report zero rows as ``results is None``.
        if result.results is None or result.results.num_rows == 0:
            return []
        table = stringify_extension_columns(result.results)
        if dimension.name in table.column_names:
            column = table.column(dimension.name)
        elif table.num_columns == 1:
            column = table.column(0)
        else:
            # A provider-contract violation is the server's fault, not the
            # caller's; surface it rather than mislabeling it a bad column.
            raise ValueError(
                f"Provider result is missing the requested dimension {dimension.name}"
            )
        # Non-finite floats must not leave the model: NaN/Infinity render the
        # endpoint's body as invalid strict JSON (the browser's JSON.parse
        # throws and the picker silently empties, with nothing in the server
        # log), and NaN defeats the ascending sort (every comparison is
        # False). Collapse them to None -- the same outcome the dataset path
        # produces by replacing NaN after the query.
        values = [
            None if isinstance(value, float) and not math.isfinite(value) else value
            for value in column.to_pylist()
        ]
        try:
            values.sort(key=lambda value: (value is not None, value))
        except TypeError:
            # Non-scalar dimension values have no natural order: a STRUCT
            # column arrives as dicts, and a LIST column may hold null
            # elements ([None, "a"] vs ["a"]), either of which makes ``<``
            # raise. Fall back to a canonical-string order -- deterministic,
            # so the truncated page is still stable -- keeping nulls first.
            values.sort(
                key=lambda value: (
                    value is not None,
                    json.dumps(value, sort_keys=True, default=str),
                )
            )
        return values[:limit]

    @property
    def table_name(self) -> str:
        return self.name

    @property
    def kind(self) -> str:
        return "semantic_view"

    @property
    def uid(self) -> str:
        return self.implementation.uid()

    @property
    def type(self) -> str:
        return "semantic_view"

    def _provider_metrics(self) -> set[Metric]:
        """Read the provider's metrics, classifying faults as backend errors."""
        return discover_metrics(lambda: self.implementation, DiscoveryTarget.of(self))

    def has_only_numeric_metrics(self, names: Collection[str]) -> bool:
        """Check declared metric types even when every returned value is NULL."""
        numeric_names: set[str] = {
            metric.name
            for metric in self._provider_metrics()
            if get_column_type(metric.type) == GenericDataType.NUMERIC
        }
        return bool(names) and set(names) <= numeric_names

    def _provider_dimensions(self) -> set[Dimension]:
        """Read the provider's dimensions, classifying faults as backend errors."""
        return discover_dimensions(
            lambda: self.implementation, DiscoveryTarget.of(self)
        )

    @property
    @normalize_provider_request_errors()
    def metrics(self) -> list[MetricMetadata]:
        return [
            MetricMetadata(
                metric_name=metric.name,
                expression=metric.definition,
                verbose_name=metric.verbose_name,
                description=metric.description,
                d3format=metric.d3format,
            )
            for metric in self._provider_metrics()
        ]

    @property
    @normalize_provider_request_errors()
    def _unique_dimensions(self) -> list[Dimension]:
        return list(dimensions_by_name(self._provider_dimensions()).values())

    @property
    def columns(self) -> list[ColumnMetadata]:
        # ``expression`` is intentionally left unset: the explore UI uses a
        # non-empty ``expression`` to mean "this column is a SQL-style adhoc
        # expression" and renders it with the fx icon and no time-grain
        # affordance. Semantic-view dimensions are physical from the UI's
        # perspective; the backend is responsible for any underlying
        # expression. ``dimension.definition`` is not surfaced to the UI —
        # only ``dimension.description`` is passed through.
        return [
            ColumnMetadata(
                column_name=dimension.name,
                type=str(dimension.type),
                is_dttm=pa.types.is_date(dimension.type)
                or pa.types.is_time(dimension.type)
                or pa.types.is_timestamp(dimension.type),
                verbose_name=dimension.verbose_name,
                description=dimension.description,
                expression=None,
                extra=json.dumps(dimension_support(dimension)),
            )
            for dimension in self._unique_dimensions
        ]

    @property
    def column_names(self) -> list[str]:
        return [dimension.name for dimension in self._unique_dimensions]

    @property
    def main_dttm_col(self) -> str | None:
        """Return the preferred exposed temporal dimension for backend and UI."""
        preferred_temporal_dimension: str | None = (
            self.implementation.preferred_temporal_dimension
        )
        if preferred_temporal_dimension is None:
            return None
        matching_dimension: Dimension | None = next(
            (
                dimension
                for dimension in self._unique_dimensions
                if dimension.name == preferred_temporal_dimension
                and get_column_type(dimension.type) == GenericDataType.TEMPORAL
            ),
            None,
        )
        if matching_dimension is None:
            logger.warning(
                "Semantic view %s preferred_temporal_dimension %r is not an "
                "exposed temporal dimension",
                self.name,
                preferred_temporal_dimension,
            )
            return None
        return matching_dimension.name

    @property
    def data(self) -> ExplorableData:
        return self._data(include_grains=True)

    def _data(self, *, include_grains: bool) -> ExplorableData:
        """Expose grain choices in Explore without growing dashboard payloads."""
        # Discovery binds the provider first, so its faults stay classified.
        dimensions = self._unique_dimensions
        metrics = list(self._provider_metrics())
        flags: dict[str, Any] = {
            "supports_samples": self.supports_samples,
            "supports_drill_to_detail": self.supports_drill_to_detail,
        }
        project_operation_flags(flags, declared_capabilities(self))
        verbose_map = {
            **{metric.name: metric.verbose_name or metric.name for metric in metrics},
            **{
                dimension.name: dimension.verbose_name or dimension.name
                for dimension in dimensions
            },
        }
        column_formats: dict[str, str | None] = {
            metric.name: metric.d3format for metric in metrics if metric.d3format
        }

        return {
            # core
            "id": self.id,
            "uid": self.uid,
            "type": "semantic_view",
            # Sorted supported SDK feature values, never provider identity.
            "semantic_view_features": sorted(
                supported_view_feature_names(
                    getattr(self.implementation, "features", None)
                )
            ),
            "semantic_selection_version": (
                self.implementation.selection_identity_version
            ),
            "name": self.name,
            "columns": [
                {
                    "advanced_data_type": None,
                    "certification_details": None,
                    "certified_by": None,
                    "column_name": dimension.name,
                    "description": dimension.description,
                    # See ``columns`` property: leaving ``expression`` empty
                    # avoids the fx-icon / adhoc treatment in the explore UI.
                    "expression": None,
                    "filterable": True,
                    "groupby": True,
                    "id": None,
                    "uuid": None,
                    "is_certified": False,
                    "is_dttm": pa.types.is_date(dimension.type)
                    or pa.types.is_time(dimension.type)
                    or pa.types.is_timestamp(dimension.type),
                    "python_date_format": None,
                    "type": str(dimension.type),
                    "type_generic": get_column_type(dimension.type),
                    **(
                        {"grain_options": dimension.grain_options}
                        if include_grains and has_grain_options(dimension)
                        else {}
                    ),
                    "verbose_name": dimension.verbose_name,
                    "warning_markdown": None,
                }
                for dimension in dimensions
            ],
            "metrics": [
                {
                    "certification_details": None,
                    "certified_by": None,
                    "d3format": metric.d3format,
                    "description": metric.description,
                    "expression": metric.definition,
                    "id": None,
                    "uuid": None,
                    "is_certified": False,
                    "metric_name": metric.name,
                    "warning_markdown": None,
                    "warning_text": None,
                    "verbose_name": metric.verbose_name,
                }
                for metric in metrics
            ],
            "database": {},
            "parent": {"name": self.semantic_layer.name},
            # UI features
            "verbose_map": verbose_map,
            "order_by_choices": [],
            "filter_select": True,
            "filter_select_enabled": True,
            "sql": None,
            "select_star": None,
            "editors": [],
            "supports_samples": flags["supports_samples"],
            "supports_drill_to_detail": flags["supports_drill_to_detail"],
            "description": self.description,
            "table_name": self.name,
            "column_types": [
                get_column_type(dimension.type) for dimension in dimensions
            ],
            "column_names": [dimension.name for dimension in dimensions],
            # rare
            "column_formats": column_formats,
            "datasource_name": self.name,
            "perm": self.perm,
            "offset": self.offset,
            "cache_timeout": self.cache_timeout,
            "params": None,
            # sql-specific
            "schema": None,
            "catalog": None,
            "main_dttm_col": self.main_dttm_col,
            # ``time_grain_sqla`` in ``ExplorableData`` is the ``(duration,
            # name)`` tuple shape the explore UI consumes; the dict shape
            # lives on ``get_time_grains``.
            "time_grain_sqla": [
                (grain["duration"], grain["name"]) for grain in self.get_time_grains()
            ],
            "granularity_sqla": [
                (dimension.name, dimension.verbose_name or dimension.name)
                for dimension in sorted(dimensions, key=lambda item: item.name)
                if get_column_type(dimension.type) == GenericDataType.TEMPORAL
            ],
            "fetch_values_predicate": None,
            "template_params": None,
            "is_sqllab_view": False,
            "extra": None,
            "always_filter_main_dttm": False,
            "normalize_columns": False,
            "edit_url": "",
            "default_endpoint": None,
            "folders": [],
            "health_check_message": None,
        }

    def data_for_slices(self, slices: list[Any]) -> ExplorableData:
        return self._data(include_grains=False)

    _metadata_generation: str | None = None

    def _capture_metadata_generation(self) -> None:
        """Bind this view to the layer generation used by its implementation."""
        if self._metadata_generation is None:
            self._metadata_generation = self.semantic_layer.metadata_generation

    def forget_metadata(self) -> None:
        """Discard this view's implementation and captured generation together."""
        SemanticBindingMemo.for_layer(self.semantic_layer).forget(self.semantic_layer)
        self.reset_metadata_generation()

    def reset_metadata_generation(self) -> None:
        """Forget the captured generation without loading relationships or providers."""
        self._metadata_generation = None

    @property
    def metadata_generation(self) -> str:
        """The host metadata generation that keys this view's cached results.

        Unlike the SDK view's ``metadata_cache_token``, which a provider only
        echoes back, this is the host's own value and the one caches use.
        """
        self._capture_metadata_generation()
        assert self._metadata_generation is not None
        return self._metadata_generation

    @property
    def metadata_cache_token(self) -> str:
        """Deprecated alias of ``metadata_generation``, the host generation.

        Kept only while the containment result cache reads the host generation
        under this name; remove it once that reads ``metadata_generation``.
        Not the SDK view's provider-echoed ``metadata_cache_token``.
        """
        return self.metadata_generation

    @property
    def result_cache_version(self) -> str | None:
        """Read the producer guarantee without constructing its implementation."""
        layer_class: type[SemanticLayerABC[Any, Any]] | None = registry.get(
            self.semantic_layer.type
        )
        if layer_class is None:
            raise QueryObjectValidationError(
                _("The semantic-layer provider is unavailable.")
            )
        version: str | None = layer_class.result_cache_version
        if version is not None and (
            not isinstance(version, str) or not version.strip()
        ):
            raise QueryObjectValidationError(_("Invalid semantic result cache version"))
        return version

    @property
    def result_cache_discriminator(self) -> tuple[str, str] | None:
        """Namespace the producer guarantee consistently across result caches."""
        version: str | None = self.result_cache_version
        return (self.semantic_layer.type, version) if version is not None else None

    def _calendar_keys(
        self, query_obj: QueryObjectDict
    ) -> list[tuple[str, str, str, str]]:
        """Resolve against the bound provider, never against caller definitions."""
        if not (query_obj.get("extras") or {}).get("dimension_grains"):
            if "extras" not in query_obj or not any(
                query_obj.get(key)
                for key in (
                    "columns",
                    "filter",
                    "granularity",
                    "orderby",
                    "series_columns",
                )
            ):
                return []
            if not any(
                grain.kind == "calendar"
                for field in self._unique_dimensions
                for grain in field.grains
            ):
                return []
        args: dict[str, Any] = dict(query_obj)
        query: QueryObject = QueryObject(
            datasource=self, filters=args.pop("filter", []), **args
        )
        # Repeated operands matter: a filter may switch to native while the
        # grouping still uses the same calendar on that field.
        fields: list[tuple[str, str, str, str]] = []
        operand: DimensionSelection
        role: str
        bound: list[SemanticQuery] = validate_mapped_grains(query)
        # A reduced pivot level can have different filter and grouping defaults.
        # The combined frame cannot be certified by the full grouping alone.
        operands: list[tuple[str, DimensionSelection]] = calendar_operands(bound[0])
        implicit: set[str] = {
            item["col"]
            for item in query.filter
            if "col" in item and isinstance(item["col"], str)
        }
        if query.grouping_sets:
            # Ranking and ordering survive a subtotal that drops their field
            # and, with it, the explicit grain used at the detail level.
            if bound[0].group_limit:
                implicit.update(
                    member.name for member in bound[0].group_limit.dimensions
                )
            implicit.update(
                member.name
                for member, _ in bound[0].order or []
                if isinstance(member, DimensionSelection)
            )
        if query.grouping_sets and (
            len(query.columns) > 1 or not query.extras.get("time_grain_sqla")
        ):
            implicit.update(
                grouping_fields(
                    [
                        c
                        for c in query.columns
                        if isinstance(c, str) or not c.get("timeGrain")
                    ]
                ).difference(query.extras.get("dimension_grains") or {})
            )
        if query.grouping_sets and (
            operands
            or any(
                field.name in implicit
                and any(grain.kind == "calendar" for grain in field.grains)
                for field in self._unique_dimensions
            )
        ):
            raise IncompleteCalendarDefinitionError
        for role, operand in operands:
            grain: Grain | None = operand.grain
            if not grain or not grain.definition:
                raise IncompleteCalendarDefinitionError
            fields.append((role, operand.name, grain.representation, grain.definition))
        return sorted(fields)

    def get_extra_cache_keys(self, query_obj: QueryObjectDict) -> list[Hashable]:
        discriminator: tuple[str, str] | None = self.result_cache_discriminator
        # Separate cached pre-normalization results during rolling deployments.
        keys: list[Hashable] = [
            self.metadata_generation,
            "semantic-null-filters-v2",
            "semantic-grain-selection-v2",
        ]
        if discriminator is not None:
            keys.append(("semantic-result-version", *discriminator))
        # A series limit with no Sort by metric now ranks by the first chart
        # metric; keep its cached results apart from earlier name-ranked ones.
        if (
            query_obj.get("series_limit")
            and query_obj.get("series_columns")
            and query_obj.get("columns")
            and query_obj.get("metrics")
            and not query_obj.get("series_limit_metric")
        ):
            keys.append("semantic-series-rank-first-metric-v1")
        if (partition := user_cache_partition()) is not None:
            keys.append(partition)
        calendars: list[tuple[str, str, str, str]] = self._calendar_keys(query_obj)
        if calendars:
            keys.append(("semantic-calendars", *calendars))
        return keys

    @property
    def catalog_perm(self) -> str | None:
        return None

    @property
    def schema_perm(self) -> str | None:
        return None

    @property
    def schema(self) -> str | None:
        return None

    @property
    def url(self) -> str:
        return f"/semantic_view/{self.uuid}/"

    @property
    def explore_url(self) -> str:
        return f"/explore/?datasource_type=semantic_view&datasource_id={self.id}"

    @property
    def offset(self) -> int:
        # always return datetime as UTC
        return 0

    def get_time_grains(self) -> list[TimeGrainDict]:
        # Return the union of grains across all time dimensions, deduped by
        # ISO duration so the explore-time-grain dropdown shows each grain
        # once even when multiple time columns expose the same set.
        seen: dict[str, TimeGrainDict] = {}
        dimension: Dimension
        grain: Grain
        for dimension in self._unique_dimensions:
            for grain in dimension.grains:
                if grain.kind != "standard":
                    continue
                seen.setdefault(
                    grain.representation,
                    {
                        "name": grain.name,
                        "function": "",
                        "duration": grain.representation,
                    },
                )
        known: tuple[str, ...] = (
            "PT1S",
            "PT1M",
            "PT1H",
            "P1D",
            "P1W",
            "P1M",
            "P3M",
            "P1Y",
        )
        return [
            seen[key]
            for key in sorted(
                seen,
                key=lambda duration: (
                    known.index(duration) if duration in known else len(known),
                    duration,
                ),
            )
        ]

    def has_drill_by_columns(self, column_names: list[str]) -> bool:
        dimension_names = {dimension.name for dimension in self._provider_dimensions()}
        return all(column_name in dimension_names for column_name in column_names)

    @property
    def is_rls_supported(self) -> bool:
        return False

    def raise_for_access(self) -> None:
        """Check that the user has access to this semantic view."""
        from superset import security_manager
        from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
        from superset.exceptions import SupersetSecurityException

        security_manager.raise_for_unsupported_guest_rls(self)

        if security_manager.can_access_all_datasources():
            return

        if self.perm and security_manager.can_access("datasource_access", self.perm):
            return

        layer_perm = self.semantic_layer.perm if self.semantic_layer else ""
        if layer_perm and security_manager.can_access("datasource_access", layer_perm):
            return

        raise SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                message=str(_("You don't have access to this semantic view.")),
                level=ErrorLevel.ERROR,
            )
        )

    @property
    def query_language(self) -> str | None:
        return None

    def _compat_selection(
        self,
        selected_metrics: list[str],
        selected_dimensions: list[str],
        dimension_grains: dict[str, str | None] | None = None,
    ) -> tuple[set[Metric], set[DimensionSelection]]:
        """Resolve both compatibility projections through one selection policy."""
        metric_map: dict[str, Metric] = {
            metric.name: metric for metric in self._provider_metrics()
        }
        catalog: dict[str, Dimension] = dimensions_by_name(self._provider_dimensions())
        grains: dict[str, Grain | None] = {}
        name: str
        representation: str | None
        for name, representation in (dimension_grains or {}).items():
            if name not in selected_dimensions or name not in catalog:
                raise GrainSelectionError(
                    "Grain selection requires a selected dimension."
                )
            available: dict[str, Grain] = {
                grain.representation: grain for grain in catalog[name].grains
            }
            if representation is not None and (
                not isinstance(representation, str) or representation not in available
            ):
                raise GrainSelectionError("The selected time grain is not supported.")
            grains[name] = (
                available[representation] if representation is not None else None
            )
        dim_map: dict[str, DimensionSelection] = resolve_dimensions(
            catalog.values(),
            usage=DimensionUsage.COMPATIBILITY,
            names=selected_dimensions,
            grouping_grains=grains,
        )
        return (
            {metric_map[name] for name in selected_metrics if name in metric_map},
            {dim_map[name] for name in selected_dimensions if name in dim_map},
        )

    def get_compatibility_evidence(self) -> CompatibilityEvidence | None:
        """Read the declared SDK capability without exposing provider internals."""
        return read_compatibility_evidence(
            self.implementation, DiscoveryTarget.of(self)
        )

    def advisory_dimension_names(
        self,
        selected_dimensions: list[str],
        dimension_grains: dict[str, str | None] | None = None,
    ) -> list[str]:
        """Drop unpinned REJECT fields from Explore's advisory narrowing.

        Explore asks for compatibility without grains, so a field that declares
        no omitted grain would otherwise refuse the whole lookup. Leaving it out
        keeps narrowing working; queries still require its grain. MCP callers
        can pin grains and keep the strict selection.
        """
        catalog: dict[str, Dimension] = dimensions_by_name(self._provider_dimensions())
        pinned: dict[str, str | None] = dimension_grains or {}
        return [
            name
            for name in selected_dimensions
            if name in pinned
            or name not in catalog
            or catalog[name].omitted_grain is not GrainDefault.REJECT
        ]

    def get_compatible_metrics(
        self,
        selected_metrics: list[str],
        selected_dimensions: list[str],
        dimension_grains: dict[str, str | None] | None = None,
    ) -> list[str]:
        """
        Return metric names compatible with the current selection.

        Translates string names to semantic-layer objects, delegates to the
        view implementation, and translates the result back to names.
        """
        sel_metrics: set[Metric]
        sel_dims: set[DimensionSelection]
        sel_metrics, sel_dims = self._compat_selection(
            selected_metrics, selected_dimensions, dimension_grains
        )
        compatible: set[Metric] = execute_semantic_query(
            self.implementation.get_compatible_metrics, sel_metrics, sel_dims
        )
        return sorted(m.name for m in compatible)

    def get_compatible_dimension_metadata(
        self,
        selected_metrics: list[str],
        selected_dimensions: list[str],
        dimension_grains: dict[str, str | None] | None = None,
    ) -> set[Dimension]:
        """Return support narrowed by the same selection policy as query mapping."""
        sel_metrics: set[Metric]
        sel_dims: set[DimensionSelection]
        sel_metrics, sel_dims = self._compat_selection(
            selected_metrics, selected_dimensions, dimension_grains
        )
        implementation: SemanticViewABC = self.implementation
        return execute_semantic_query(
            implementation.get_compatible_dimensions, sel_metrics, sel_dims
        )

    def get_compatible_dimensions(
        self,
        selected_metrics: list[str],
        selected_dimensions: list[str],
        dimension_grains: dict[str, str | None] | None = None,
    ) -> list[str]:
        """Project contextual support to stable names for existing name pickers."""
        return sorted(
            {
                dimension.name
                for dimension in self.get_compatible_dimension_metadata(
                    selected_metrics, selected_dimensions, dimension_grains
                )
            }
        )


sa.event.listen(SemanticLayer, "after_insert", SemanticLayer.after_insert)
sa.event.listen(SemanticLayer, "before_update", SemanticLayer.before_update)
sa.event.listen(SemanticLayer, "after_delete", SemanticLayer.after_delete)

sa.event.listen(SemanticView, "after_insert", SemanticView.after_insert)
sa.event.listen(SemanticView, "before_update", SemanticView.before_update)
# Declared so the purge registry knows this listener's permission effect;
# purge deletes rows with Core, so its policy removes the permission itself.
register_delete_listener(
    DeleteListenerDeclaration(
        SemanticView,
        "datasource_permission_cleanup",
        DeleteListenerEffect.PERMISSION_ARTIFACT,
        SemanticView.after_delete,
    )
)
