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

import logging
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError, NoSuchTableError, SQLAlchemyError
from sqlalchemy.orm import joinedload, Query
from sqlalchemy.sql.elements import ColumnElement

from superset.connectors.sqla.models import (
    RLSFilterTables,
    RowLevelSecurityFilter,
    SqlaTable,
    SqlMetric,
    TableColumn,
)
from superset.connectors.sqla.partition_mapping import (
    drop_unmapped_value_transforms,
    FEATURE_FLAG as PARTITION_FILTER_MAPPING_FLAG,
    follow_partition_column_renames,
)
from superset.daos.base import BaseDAO, ColumnOperator, ColumnOperatorEnum
from superset.daos.exceptions import (
    DatasetColumnUniqueConstraintError,
    DatasetMetricUniqueConstraintError,
)
from superset.dashboards.dataset_references import (
    dashboard_dataset_ids,
    parse_dashboard_metadata,
)
from superset.extensions import db, feature_flag_manager
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.sql.parse import SQLScript, Table
from superset.utils.class_utils import _Unset
from superset.utils.core import DatasourceType
from superset.utils.database import is_unique_constraint_violation
from superset.utils.dates import is_valid_python_date_format
from superset.views.base import DatasourceFilter

logger = logging.getLogger(__name__)

#: Attributes whose presence in an update can change which column the partition
#: mapping mirrors -- and therefore which column is allowed to hold a transform.
#: A request touching none of these cannot invalidate the one-transform
#: invariant, so there is nothing for `clear_unmapped_partition_transforms` to
#: enforce and clearing would be pure loss.
PARTITION_MAPPING_ATTRIBUTES = frozenset(
    {
        "columns",
        "main_dttm_col",
        "partition_column",
        "partition_mapped_column",
    }
)

# Custom filterable fields for datasets (not direct model columns)
DATASET_CUSTOM_FIELDS: dict[str, list[str]] = {
    "database_name": ["eq", "like", "ilike"],
    "editor": ["eq", "in"],
    "certified": ["eq"],
}


def _certified_clause(c: ColumnOperator) -> ColumnElement[bool]:
    """Predicate for the boolean certification flag.

    Shares ``dataset_certified_clause`` with the REST dataset list so the two
    surfaces cannot disagree on what "certified" means.
    """
    from superset.datasets.filters import dataset_certified_clause

    if c.opr != "eq":
        raise ValueError(f"certified only supports 'eq'; got '{c.opr}'")
    if not isinstance(c.value, bool):
        raise ValueError("certified requires a boolean value")
    return dataset_certified_clause(c.value)


def _flush_temporary_name_changes(
    name_updates: list[tuple[Any, str]],
    attribute_name: str,
    used_names: set[str],
    additional_final_names: set[str] | None = None,
) -> None:
    """Flush temporary names when requested names overlap current names.

    SQLAlchemy may update rows one at a time, so a final-state-valid swap can
    still violate an immediate unique constraint halfway through the flush.
    Move the changing rows out of the current name set first, then let the
    caller assign their final names in its normal flush.
    """
    if not name_updates:
        return

    occupied_names = {
        getattr(model, attribute_name).casefold() for model, _ in name_updates
    }
    final_names = {name for _, name in name_updates}
    final_names.update(additional_final_names or set())
    if not any(name.casefold() in occupied_names for name in final_names):
        return

    used = {name.casefold() for name in used_names}
    for model, _ in name_updates:
        while True:
            temporary_name = f"__superset_tmp_{uuid4().hex}"
            normalized_name = temporary_name.casefold()
            if normalized_name not in used:
                used.add(normalized_name)
                setattr(model, attribute_name, temporary_name)
                break

    db.session.flush()


def _flush_explicit_metric_deletions(model: SqlaTable, metric_ids: set[int]) -> None:
    """Release explicitly deleted metric names before applying replacements."""
    deleted_metrics = [metric for metric in model.metrics if metric.id in metric_ids]
    if not deleted_metrics:
        return

    for metric in deleted_metrics:
        db.session.delete(metric)
    db.session.flush()
    db.session.expire(model, ["metrics"])


class DatasetDAO(BaseDAO[SqlaTable]):
    """
    DAO for datasets. Supports filtering on model fields, hybrid properties, and custom
    fields:
    - tags: list of tags (eq, in_, like)
    - editor: user id (eq, in_)
    """

    base_filter = DatasourceFilter

    @classmethod
    def hard_delete(cls, items: list[SqlaTable]) -> None:
        """
        Delete datasets together with their editor association rows.

        The association rows are removed with a direct ``DELETE`` and the loaded
        ``editors`` collection is expired afterwards. Otherwise the flush would
        delete the rows a second time from the in-memory collection, and a
        concurrent removal of those rows raises ``StaleDataError``.

        :param items: The datasets to delete
        """
        from superset.subjects.models import sqlatable_editors

        if table_ids := [item.id for item in items if item.id is not None]:
            db.session.execute(
                delete(sqlatable_editors).where(
                    sqlatable_editors.c.table_id.in_(table_ids)
                )
            )
        for item in items:
            db.session.expire(item, ["editors"])
        super().hard_delete(items)

    @classmethod
    def apply_column_operators(
        cls,
        query: Query,
        column_operators: list[ColumnOperator] | None = None,
    ) -> Query:
        """Override to handle database_name filter via subquery on Database.

        database_name lives on Database, not SqlaTable, so we intercept it
        here and use a subquery to avoid duplicate joins with DatasourceFilter.
        """
        if not column_operators:
            return query

        remaining_operators: list[ColumnOperator] = []
        for c in column_operators:
            if not isinstance(c, ColumnOperator):
                c = ColumnOperator.model_validate(c)
            if c.col == "database_name":
                operator_enum = ColumnOperatorEnum(c.opr)
                subq = select(Database.id).where(
                    operator_enum.apply(Database.database_name, c.value)
                )
                query = query.filter(SqlaTable.database_id.in_(subq))
            elif c.col == "editor":
                from superset.subjects.models import sqlatable_editors, Subject

                operator_enum = ColumnOperatorEnum(c.opr)
                subq = (
                    select(sqlatable_editors.c.table_id)
                    .join(
                        Subject.__table__,
                        Subject.__table__.c.id == sqlatable_editors.c.subject_id,
                    )
                    .where(
                        Subject.__table__.c.type == 1,
                        operator_enum.apply(Subject.__table__.c.user_id, c.value),
                    )
                )
                query = query.filter(
                    SqlaTable.id.in_(subq)  # type: ignore[attr-defined,unused-ignore]
                )
            elif c.col == "created_by_fk_or_editor":
                if c.opr != "eq":
                    raise ValueError(
                        f"created_by_fk_or_editor only supports 'eq'; got '{c.opr}'"
                    )
                from superset.subjects.models import sqlatable_editors, Subject

                editor_subq = (
                    select(sqlatable_editors.c.table_id)
                    .join(
                        Subject.__table__,
                        Subject.__table__.c.id == sqlatable_editors.c.subject_id,
                    )
                    .where(
                        Subject.__table__.c.type == 1,
                        Subject.__table__.c.user_id == c.value,
                    )
                )
                query = query.filter(
                    or_(
                        SqlaTable.created_by_fk == c.value,  # type: ignore[attr-defined,unused-ignore]
                        SqlaTable.id.in_(editor_subq),  # type: ignore[attr-defined,unused-ignore]
                    )
                )
            elif c.col == "certified":
                query = query.filter(_certified_clause(c))
            else:
                remaining_operators.append(c)

        if remaining_operators:
            query = super().apply_column_operators(query, remaining_operators)
        return query

    @staticmethod
    def get_database_by_id(database_id: int) -> Database | None:
        try:
            return db.session.query(Database).filter_by(id=database_id).one_or_none()
        except SQLAlchemyError as ex:  # pragma: no cover
            logger.error("Could not get database by id: %s", str(ex), exc_info=True)
            return None

    @staticmethod
    def get_related_objects(dataset_id: int) -> dict[str, Any]:
        return DatasetDAO.get_related_objects_for_datasets([dataset_id])

    @staticmethod
    def get_related_objects_for_datasets(dataset_ids: list[int]) -> dict[str, Any]:
        """
        Return the charts built on any of the datasets and the dashboards that
        depend on them, either through those charts or through a native filter
        or display control targeting one of the datasets. Each chart and
        dashboard is listed once even if it depends on several of the datasets
        or in several ways.
        """
        if not dataset_ids:
            return {"charts": [], "dashboards": []}
        charts = DatasetDAO.get_charts_for_datasets(dataset_ids)
        chart_ids = [chart.id for chart in charts]

        dashboards = (
            (
                db.session.query(Dashboard)
                .join(Dashboard.slices)
                .filter(Slice.id.in_(chart_ids))
            )
            .distinct()
            .all()
        )
        seen_ids = {dashboard.id for dashboard in dashboards}
        extra_ids = [
            dashboard_id
            for dashboard_id in DatasetDAO._dashboard_ids_targeting_datasets(
                dataset_ids
            )
            if dashboard_id not in seen_ids
        ]
        if extra_ids:
            dashboards.extend(
                db.session.query(Dashboard).filter(Dashboard.id.in_(extra_ids)).all()
            )
        return {"charts": charts, "dashboards": dashboards}

    @staticmethod
    def get_charts_for_datasets(dataset_ids: list[int]) -> list[Slice]:
        """
        Return the charts built on any of the datasets. Callers that only need
        charts should use this rather than ``get_related_objects``, which also
        scans dashboard metadata.
        """
        if not dataset_ids:
            return []
        return (
            db.session.query(Slice)
            .filter(
                Slice.datasource_id.in_(dataset_ids),
                Slice.datasource_type == DatasourceType.TABLE,
            )
            .all()
        )

    @staticmethod
    def _dashboard_ids_targeting_datasets(dataset_ids: list[int]) -> list[int]:
        """
        Ids of the dashboards whose native filters or display controls target
        any of the datasets.

        Targets live in ``json_metadata`` text, so a cheap ``LIKE`` prefilter
        narrows the rows, which are streamed in batches, and the parsed metadata
        is then checked exactly. Dashboards with missing or malformed metadata
        never match.

        This is a Core select, so the ORM soft-delete listener does not apply
        and soft-deleted dashboards are excluded explicitly.
        """
        wanted = set(dataset_ids)
        dashboards = Dashboard.__table__
        candidates = (
            select(dashboards.c.id, dashboards.c.json_metadata)
            .where(
                dashboards.c.json_metadata.like('%"datasetId"%'),
                dashboards.c.deleted_at.is_(None),
            )
            .order_by(dashboards.c.id)
        )
        return [
            dashboard_id
            for dashboard_id, json_metadata in db.session.execute(
                candidates.execution_options(yield_per=1000)
            )
            if wanted & dashboard_dataset_ids(parse_dashboard_metadata(json_metadata))
        ]

    @staticmethod
    def validate_table_exists(
        database: Database,
        table: Table,
    ) -> bool:
        try:
            database.get_table(table)
            return True
        except NoSuchTableError:
            return database.db_engine_spec.has_unreflected_view(database, table)
        except SQLAlchemyError as ex:  # pragma: no cover
            logger.warning("Got an error %s validating table: %s", str(ex), table)
            return False

    @staticmethod
    def default_catalog_aliases(
        database: Database, default_catalog: str | None
    ) -> set[str]:
        """Stored spellings that name the database's default catalog.

        A connection limited to its default catalog can only mean that catalog,
        but earlier versions stored it as the URI spelled it (eg, ``my_db`` for
        Snowflake's ``MY_DB``). Every stored value the engine folds onto the
        default is the same catalog, so identity matching must treat them alike
        or a legacy row and a new one become twins of one physical table. With
        multi-catalog enabled another spelling may be a distinct catalog, so
        only the default itself is returned.
        """
        if default_catalog is None:
            return set()
        if not database.folds_catalog_spellings() or database.id is None:
            return {default_catalog}

        # avoid app-init regression: see ``validate_uniqueness``.
        from superset.models.helpers import (  # pylint: disable=import-outside-toplevel
            skip_visibility_filter,
        )

        # Soft-deleted rows count too: they block creates and restores.
        with skip_visibility_filter(db.session, SqlaTable):
            stored = {
                catalog
                for (catalog,) in db.session.query(SqlaTable.catalog)
                .filter(
                    SqlaTable.database_id == database.id,
                    SqlaTable.catalog.is_not(None),
                )
                .distinct()
            }
        return {default_catalog} | {
            catalog
            for catalog in stored
            if database.normalize_catalog(catalog) == default_catalog
        }

    @staticmethod
    def _catalog_identity_filter(
        catalog: str | None,
        default_catalog: str | None,
        database: Database | None = None,
    ) -> Any:
        """Null-aware catalog predicate for physical-identity matching.

        A row stored with ``catalog = NULL`` is semantically the database's
        default catalog (older datasets were created before the catalog column
        existed, and multi-catalog-disabled databases never set it). So when the
        normalized probe catalog resolves to the default, ``catalog = NULL`` rows
        must also match — otherwise create/update/restore/import disagree on what
        counts as the same physical table and let a default-catalog twin slip
        through.

        - probe is the default catalog  → match any stored spelling of the
          default (see ``default_catalog_aliases``) OR ``IS NULL``
        - probe is ``None`` (no catalog support) → match ``IS NULL``
        - probe is a non-default catalog → match ``= probe`` exactly
        """
        if catalog is not None and catalog == default_catalog:
            aliases = (
                DatasetDAO.default_catalog_aliases(database, default_catalog)
                if database is not None
                else {catalog}
            )
            return or_(SqlaTable.catalog.in_(aliases), SqlaTable.catalog.is_(None))
        if catalog is None:
            return SqlaTable.catalog.is_(None)
        return SqlaTable.catalog == catalog

    @staticmethod
    def validate_uniqueness(
        database: Database,
        table: Table,
        dataset_id: int | None = None,
    ) -> bool:
        # The catalog might not be set even if the database supports catalogs, in case
        # multi-catalog is disabled.
        default_catalog = database.get_default_catalog()
        catalog = database.normalize_catalog(table.catalog) or default_catalog

        # Bypass the soft-delete visibility filter so a soft-deleted row with
        # the same physical identity still blocks the create. Otherwise a
        # delete-then-create-then-restore sequence could produce two live
        # datasets pointing at the same physical table.
        #
        # The bypass MUST be session-scoped, not per-query. The
        # ``db.session.query(dataset_query.exists()).scalar()`` pattern below
        # builds an OUTER query whose ``execution_options`` are independent
        # of the inner ``dataset_query`` — the listener fires on the outer
        # execute and would attach ``deleted_at IS NULL`` to all SqlaTable
        # references in the statement (including inside the EXISTS
        # subquery) via ``with_loader_criteria(include_aliases=True)``.
        # A per-query option on the inner query never reaches that listener.
        #
        # avoid app-init regression: a module-top import from
        # ``superset.models.helpers`` eagerly loads ``core.py``, whose model
        # classes evaluate ``encrypted_field_factory.create(...)`` at
        # class-definition time and raise "App not initialized yet" when no
        # Flask app context exists (see PR #40573).
        from superset.models.helpers import (  # pylint: disable=import-outside-toplevel
            skip_visibility_filter,
        )

        with skip_visibility_filter(db.session, SqlaTable):
            # Another stored spelling of the default catalog only claims the
            # table for a new dataset, or for a save that moves this one to
            # another catalog value. A legacy twin pair (``my_db`` and ``MY_DB``
            # rows for one table) predates this matching; widening an unchanged
            # save would block every edit and re-import of either row.
            widen = dataset_id is None or (
                (
                    db.session.query(SqlaTable.catalog)
                    .filter(SqlaTable.id == dataset_id)
                    .scalar()
                    or default_catalog
                )
                != catalog
            )
            dataset_query = db.session.query(SqlaTable).filter(
                SqlaTable.table_name == table.table,
                SqlaTable.schema == table.schema,
                DatasetDAO._catalog_identity_filter(
                    catalog, default_catalog, database if widen else None
                ),
                SqlaTable.database_id == database.id,
            )

            if dataset_id:
                # make sure the dataset found is different from the target (if any)
                dataset_query = dataset_query.filter(SqlaTable.id != dataset_id)

            return not db.session.query(dataset_query.exists()).scalar()

    @staticmethod
    def validate_update_uniqueness(
        database: Database,
        table: Table,
        dataset_id: int,
    ) -> bool:
        """Update-time twin of ``validate_uniqueness``.

        Delegates outright — the identity rule, catalog normalization, and
        the session-scoped visibility bypass (and their rationale) live in
        ``validate_uniqueness`` so they cannot drift between the create and
        update paths.
        """
        return DatasetDAO.validate_uniqueness(database, table, dataset_id)

    @staticmethod
    def has_active_logical_duplicate(
        model: SqlaTable,
        table: Table | None = None,
    ) -> bool:
        """Return True iff another *active* dataset shares model's physical table.

        ``table`` overrides the identity to probe (used by restore-via-import,
        where the uploaded config may rename the dataset — the collision that
        matters is against the *post-update* identity, not the stored one).
        Physical identity is ``(database_id, catalog, schema, table_name)``.
        ``model``'s catalog is normalized to the database default when unset —
        the same rule ``validate_uniqueness``/``validate_update_uniqueness``
        apply — so create, update, restore, and re-import agree on what counts
        as the same physical table. Catalog matching is null-aware via
        ``_catalog_identity_filter``: when the normalized catalog is the database
        default, both ``catalog = default`` and ``catalog IS NULL`` rows match,
        so a default-catalog twin is caught whichever way either row stored its
        catalog.

        Unlike ``validate_uniqueness``, this does NOT use
        ``skip_visibility_filter``: it relies on the ``SoftDeleteMixin`` listener
        to auto-append ``deleted_at IS NULL`` so only *active* rows match. Do not
        add the bypass here — it would broaden the check to soft-deleted rows and
        silently refuse legitimate restores. ``id != model.id`` excludes the row
        itself.

        Assumes an active app context and a session-attached ``model`` so
        ``db.session`` and the lazy ``model.database`` relationship resolve.
        """
        # The catalog might not be set even if the database supports catalogs,
        # in case multi-catalog is disabled.
        default_catalog = model.database.get_default_catalog()
        probe_table_name = table.table if table else model.table_name
        probe_schema = table.schema if table else model.schema
        probe_catalog = (
            model.database.normalize_catalog(table.catalog if table else model.catalog)
            or default_catalog
        )
        # This is a best-effort read for a friendly early error; it does not
        # lock, so two concurrent creates could both pass it. There is no
        # physical unique constraint on (database_id, catalog, schema,
        # table_name) to catch the loser — the UniqueConstraint in
        # SqlaTable.__table_args__ exists only for ``import_from_dict``
        # filter matching and is absent from the migrations — so this
        # application-level check is the only guard, and the residual
        # race stays open until a partial unique index lands.
        return (
            db.session.query(SqlaTable.id)
            .filter(
                SqlaTable.database_id == model.database_id,
                DatasetDAO._catalog_identity_filter(
                    probe_catalog, default_catalog, model.database
                ),
                SqlaTable.schema == probe_schema,
                SqlaTable.table_name == probe_table_name,
                SqlaTable.id != model.id,
            )
            .first()
            is not None
        )

    @staticmethod
    def find_soft_deleted_logical_duplicate(
        database: Database,
        table: Table,
    ) -> SqlaTable | None:
        """Return a *soft-deleted* dataset sharing table's physical identity.

        Used by the YAML importer's create path: ``import_from_dict`` can't see
        soft-deleted rows (the visibility filter hides them), so importing a
        dataset with a fresh UUID but the same physical table as a soft-deleted
        dataset would create an active twin of a hidden row. This bypasses the
        visibility filter (``skip_visibility_filter``) and restricts to
        ``deleted_at IS NOT NULL`` so the caller can block the import and direct
        the user to restore the existing dataset instead. Catalog matching is
        null-aware via ``_catalog_identity_filter`` so a default-catalog twin is
        caught however either row stored its catalog.
        """
        # avoid app-init regression: see ``validate_uniqueness`` — a module-top
        # import of ``skip_visibility_filter`` eagerly loads model classes that
        # raise "App not initialized yet" outside an app context (PR #40573).
        from superset.models.helpers import (  # pylint: disable=import-outside-toplevel
            skip_visibility_filter,
        )

        default_catalog = database.get_default_catalog()
        catalog = database.normalize_catalog(table.catalog) or default_catalog
        with skip_visibility_filter(db.session, SqlaTable):
            return (
                db.session.query(SqlaTable)
                .filter(
                    SqlaTable.database_id == database.id,
                    DatasetDAO._catalog_identity_filter(
                        catalog, default_catalog, database
                    ),
                    SqlaTable.schema == table.schema,
                    SqlaTable.table_name == table.table,
                    SqlaTable.deleted_at.is_not(None),
                )
                .first()
            )

    @staticmethod
    def validate_columns_exist(dataset_id: int, columns_ids: list[int]) -> bool:
        dataset_query = (
            db.session.query(TableColumn.id).filter(
                TableColumn.table_id == dataset_id, TableColumn.id.in_(columns_ids)
            )
        ).all()
        return len(columns_ids) == len(dataset_query)

    @staticmethod
    def validate_metrics_exist(dataset_id: int, metrics_ids: list[int]) -> bool:
        dataset_query = (
            db.session.query(SqlMetric.id).filter(
                SqlMetric.table_id == dataset_id, SqlMetric.id.in_(metrics_ids)
            )
        ).all()
        return len(metrics_ids) == len(dataset_query)

    @staticmethod
    def validate_python_date_format(
        dt_format: str,
        database: Database | None = None,
        column_type: str | None = None,
    ) -> bool:
        """
        Whether ``dt_format`` is a valid ``python_date_format``; with a
        ``database``, also one its engine can filter on for a column of
        ``column_type`` (see `is_valid_python_date_format`).
        """
        return is_valid_python_date_format(
            dt_format, database.db_engine_spec if database else None, column_type
        )

    @classmethod
    def update(
        cls,
        item: SqlaTable | None = None,
        attributes: dict[str, Any] | None = None,
        *,
        preserve_existing_metrics: bool = False,
        delete_metric_ids: set[int] | None = None,
    ) -> SqlaTable:
        """
        Updates a Dataset model on the metadata DB.

        delete_metric_ids removes only explicitly selected metrics, without
        replacing or replaying the remaining metrics.
        """
        # Before anything reads the mapping: every pass below compares the
        # mapping's names against the surviving columns, so a rename it has not
        # followed looks exactly like a deletion.
        if item is not None and attributes:
            attributes = follow_partition_column_renames(item, attributes)

        # Snapshot the keys: the column and metric branches below `pop` theirs
        # out of `attributes`, so by the time the partition-mapping cleanup runs
        # the dict no longer says what the request contained.
        attribute_names = set(attributes or {})
        touches_mapping = not PARTITION_MAPPING_ATTRIBUTES.isdisjoint(attribute_names)

        # Once before the update and once after, because one pass can only ever
        # see one of the two resolutions and the bug lives between them.
        #
        # The cleanup skips whichever column the mapping currently mirrors. Run
        # only afterwards, it therefore skips the column this very request has
        # just *made* the mapped one -- and a transform parked there, invisible
        # because no row but the mapped one renders one, goes live. That turns
        # removing a mapping into adding a different one, exactly what
        # `clear_unmapped_partition_transforms` exists to prevent.
        #
        # This pass clears what is unmapped under the *old* resolution, which
        # includes the column about to become mapped. The pass after clears
        # what the *new* resolution strands. A transform the request itself
        # supplies lands between the two, via `update_columns`, and survives --
        # correctly, since the owner typed it.
        if item is not None and touches_mapping:
            cls.clear_unmapped_partition_transforms(item)
            # The same invariant against what the request *carries*, which the
            # pair of model-level passes cannot answer for: they are gated on
            # the feature flag, correctly -- they discard stored configuration
            # -- so with the flag off a payload could put a transform on a
            # non-mapped column and have `update_columns` write it. Nothing
            # reads it while the flag is off, and then the flag goes on and the
            # mapping resolves onto it. See `drop_unmapped_value_transforms`.
            #
            # Harmless with the flag on, where the pass above has already
            # cleared the same columns on the model and the pass below answers
            # for the resolution this request leaves behind.
            #
            # Each name falls back to the model, because the mapping is
            # `partition_mapped_column or main_dttm_col` and a request may
            # change one of the three without mentioning the others.
            requested = attributes or {}
            if cleared := drop_unmapped_value_transforms(
                requested.get("columns"),
                partition_column=requested.get(
                    "partition_column", item.partition_column
                ),
                partition_mapped_column=requested.get(
                    "partition_mapped_column", item.partition_mapped_column
                ),
                main_dttm_col=requested.get("main_dttm_col", item.main_dttm_col),
                # `_upsert_columns` identifies an existing column by its
                # primary key and lets `column_name` be omitted, which is what
                # the dataset editor's own PUT sends.
                names_by_id={column.id: column.column_name for column in item.columns},
                # So an unchanged echo of stored configuration is left alone;
                # only a value this request introduces is dropped.
                stored_by_name={
                    column.column_name: (
                        column.partition_value_transform,
                        bool(column.partition_transform_is_monotonic),
                    )
                    for column in item.columns
                },
            ):
                logger.info(
                    "Dataset %s: dropped an incoming partition value transform "
                    "from %s, which the mapping does not mirror",
                    item.id,
                    ", ".join(cleared),
                )

        if item and delete_metric_ids:
            _flush_explicit_metric_deletions(item, delete_metric_ids)
            attributes = {**(attributes or {}), "changed_on": datetime.now()}
            if "metrics" in attributes:
                # Explicit deletion wins if the same payload also contains an
                # update for that metric. The row has already been flushed, so
                # drop the stale ID before update_metrics builds its ID map.
                attributes["metrics"] = [
                    metric
                    for metric in attributes["metrics"]
                    if metric.get("id") not in delete_metric_ids
                ]

        surviving_column_names: set[str] | None = None
        if item and attributes:
            surviving_column_names = cls._update_children(
                item, attributes, preserve_existing_metrics
            )

        updated = super().update(item, attributes)

        # After the scalars land, not before. This reads `partition_column` and
        # `partition_mapped_column` off the model, so run from inside
        # `update_columns` it read the *persisted* names: a request that renamed
        # the partition column and said so saw the old name, failed to find it
        # among the surviving columns, and nulled the whole mapping.
        # `BaseDAO.update` then restored only the keys the request carried, so
        # `partition_mapped_column` stayed lost unless the payload happened to
        # mention it -- and the pass below then re-pointed the mapping at the
        # default datetime column and deleted the real mapped column's
        # transform.
        if surviving_column_names is not None:
            cls.clear_dangling_partition_mapping(updated, surviving_column_names)
        # The second half of the pair above: after the dataset-level attributes
        # land, because the mapped column is `partition_mapped_column or
        # main_dttm_col` and either can be part of this very request.
        #
        # Only when the request touches the mapping, though. This discards
        # stored configuration, so running it unconditionally meant a
        # description-only PUT -- or a client that GETs the dataset and PUTs it
        # back -- silently dropped a transform parked on a non-mapped column.
        # Nothing about such a request changes which column is mirrored, so
        # there is nothing for it to enforce.
        if touches_mapping:
            cls.clear_unmapped_partition_transforms(updated)
        return updated

    @classmethod
    def _update_children(
        cls,
        item: SqlaTable,
        attributes: dict[str, Any],
        preserve_existing_metrics: bool,
    ) -> set[str] | None:
        """
        Apply the `columns` and `metrics` members of an update, if present.

        Both are popped rather than handed to `BaseDAO.update`, which only
        knows how to set scalar attributes. Editing either is a change to the
        dataset even when no scalar moved, so `changed_on` is bumped here
        rather than left to the generic path that will not see it.

        Returns the surviving column names when the request carried `columns`,
        and `None` when it did not -- the two are different answers, and an
        empty set is a third.
        """
        force_update = False
        surviving_column_names: set[str] | None = None
        if "columns" in attributes:
            try:
                surviving_column_names = cls.update_columns(
                    item,
                    attributes.pop("columns"),
                    override_columns=bool(attributes.get("override_columns")),
                    # The children land before the scalars, so a repoint in this
                    # same update is not on `item` yet.
                    database=attributes.get("database"),
                )
                db.session.flush()
                db.session.expire(item, ["columns"])
            except IntegrityError as ex:
                if not is_unique_constraint_violation(
                    ex,
                    constraint_names={"uq_table_columns_column_name"},
                    sqlite_columns={
                        "table_columns.table_id",
                        "table_columns.column_name",
                    },
                ):
                    raise
                raise DatasetColumnUniqueConstraintError() from ex
            force_update = True

        if "metrics" in attributes:
            metrics = attributes.pop("metrics")
            try:
                if preserve_existing_metrics:
                    cls.update_metrics(item, metrics, preserve_existing=True)
                else:
                    cls.update_metrics(item, metrics)
                db.session.flush()
                db.session.expire(item, ["metrics"])
            except IntegrityError as ex:
                if not is_unique_constraint_violation(
                    ex,
                    constraint_names={"uq_sql_metrics_metric_name"},
                    sqlite_columns={
                        "sql_metrics.table_id",
                        "sql_metrics.metric_name",
                    },
                ):
                    raise
                raise DatasetMetricUniqueConstraintError() from ex
            force_update = True

        if force_update:
            attributes["changed_on"] = datetime.now()

        return surviving_column_names

    @classmethod
    def _validate_column_date_formats(
        cls,
        model: SqlaTable,
        property_columns: list[dict[str, Any]],
        database: Database,
        override_columns: bool,
    ) -> None:
        for column in property_columns:
            if column.get("python_date_format") is None:
                continue
            if not DatasetDAO.validate_python_date_format(column["python_date_format"]):
                raise ValueError(
                    "python_date_format is an invalid date/timestamp format."
                )
        if find_invalid_date_format_column(
            model, property_columns, database, match_by_id=not override_columns
        ):
            raise ValueError(
                "python_date_format is an invalid date/timestamp format for this "
                "database."
            )

    @staticmethod
    def clear_unmapped_partition_transforms(model: SqlaTable) -> None:
        """
        Drop the value transform from every column the mapping does not mirror.

        A mapping has exactly one mirrored column, so at most one column may
        carry a transform. A transform parked on any other column is invisible
        -- no row but the mapped one renders one -- yet it is still stored, and
        it goes live the moment the mapped column resolves back to it. Clearing
        an override is enough to do that: a null `partition_mapped_column` means
        "follow `main_dttm_col`", so dropping a mapping would otherwise activate
        whatever the default datetime column happened to be holding, turning a
        request to remove a mapping into a request to add a different one.

        Enforced here rather than in the editor alone because the editor is only
        one writer: a PUT, an `override_columns=true` metadata sync and an
        import all reach the columns directly. The same argument
        `clear_dangling_partition_mapping` makes about dangling columns.

        `DatasetDAO.update` calls this twice, before and after it applies the
        request, and the reason is here rather than only at the call site: this
        reads the mapping as it stands, so a single call can only enforce the
        invariant against one of the two resolutions a mapping change has.

        Gated on the feature flag, unlike its sibling, because this discards
        stored configuration rather than repairing a broken reference. With the
        flag off nothing mirrors, so there is no armed mapping to disarm and
        clearing would be pure loss.
        """
        if not feature_flag_manager.is_feature_enabled(PARTITION_FILTER_MAPPING_FLAG):
            return

        mapped_column = (
            (model.partition_mapped_column or model.main_dttm_col)
            if model.partition_column
            else None
        )
        # `_upsert_columns` and `_override_columns` insert a new column with
        # `db.session.add(TableColumn(..., table_id=model.id))` rather than
        # appending to this relationship, and `BaseDAO.update` does not flush --
        # so a column created *and* given a transform in the same request was
        # invisible here and kept it. That is exactly the stray transform this
        # method exists to clear, waiting for the mapping to resolve back to it.
        db.session.flush()
        db.session.expire(model, ["columns"])
        for column in model.columns:
            if column.column_name == mapped_column:
                continue
            if (
                column.partition_value_transform
                or column.partition_transform_is_monotonic
            ):
                column.partition_value_transform = None
                column.partition_transform_is_monotonic = False

    @staticmethod
    def clear_dangling_partition_mapping(
        model: SqlaTable, surviving_column_names: set[str]
    ) -> None:
        """
        Drop parts of the partition filter mapping whose columns no longer exist.

        A metadata sync can remove the partition column at the source, which
        would otherwise leave the dataset pointing at a column that isn't there.
        The query layer bails out defensively on a dangling mapping, so this is
        about the dataset's stored state being honest rather than about
        correctness of the SQL.

        Called from `DatasetDAO.update` for both write paths: the editor clears
        the mapping client-side too, but `override_columns=true` (an API-driven
        metadata sync) bypasses the editor entirely, and the upsert path drops
        every column the payload omits, so either one can take the mapped
        column out from under the mapping.

        Called *after* the dataset-level attributes land, because the names it
        reads off the model can be part of the same request. Run before them it
        compares the surviving columns against the mapping being replaced, so a
        request that renames the partition column and updates
        ``partition_column`` to match looks exactly like one that deleted it.
        """
        if (
            model.partition_column
            and model.partition_column not in surviving_column_names
        ):
            model.partition_column = None
            model.partition_mapped_column = None
            return

        if (
            model.partition_mapped_column
            and model.partition_mapped_column not in surviving_column_names
        ):
            model.partition_mapped_column = None

    @classmethod
    def _override_columns(
        cls, model: SqlaTable, property_columns: list[dict[str, Any]]
    ) -> set[str]:
        """Replace columns by natural key (``column_name``) — update in place
        rather than delete-and-reinsert.

        SPIKE (full-Continuum): the previous
        delete-and-reinsert pattern produced overlapping shadow rows in
        ``table_columns_version`` (the same ``column_name`` had a DELETE
        shadow at tx N alongside an INSERT shadow at tx N for a fresh PK).
        Continuum's ``Reverter`` couldn't unwind this on restore: its flush
        ordering inserts the historical row before deleting the live one,
        hitting the ``UNIQUE (table_id, column_name)`` constraint mid-flush
        (ADR-004 Failure 1).

        The natural-key upsert keeps PKs stable across metadata refresh.
        Continuum captures only real field changes; new columns get plain
        INSERT shadows; removed columns get plain DELETE shadows. No
        natural-key collisions, so Reverter can restore cleanly.

        Behaviour change vs. the previous implementation: PKs of unchanged
        columns are preserved. Charts that reference columns by their
        ``id`` continue to work across a metadata refresh — previously
        such references would be invalidated.

        Returns the names of the columns that survive the write.
        """
        existing_by_name = {c.column_name: c for c in model.columns}
        incoming_by_name = {p["column_name"]: p for p in property_columns}

        # Identity is the natural key here, never the payload's ``id``:
        # setattr-ing an incoming ``id`` onto a name-matched row would
        # rewrite a live primary key, and a renamed column whose payload
        # still carries its old ``id`` would INSERT with a live PK while
        # the old-named row is deleted in the same flush — INSERTs flush
        # before DELETEs, so that collides on the PK / UNIQUE(table_id,
        # column_name) constraints. ``table_id`` is pinned to *model*.
        protected_keys = ("id", "table_id")

        # Update columns present in both: in-place setattr.
        for name, col in existing_by_name.items():
            if name in incoming_by_name:
                for key, value in incoming_by_name[name].items():
                    if key not in protected_keys:
                        setattr(col, key, value)

        # Insert columns present only in incoming.
        # Delete columns present only in existing, and flush the deletes BEFORE
        # inserting new ones. SQLAlchemy's unit of work orders INSERTs before
        # DELETEs within a single flush, so without this intermediate flush an
        # incoming column whose name case-insensitively matches a removed column
        # (a case-only rename under a case-insensitive collation, e.g. MySQL)
        # would collide on ``UNIQUE(table_id, column_name)`` mid-flush.
        deleted_any = False
        for name, col in existing_by_name.items():
            if name not in incoming_by_name:
                db.session.delete(col)
                deleted_any = True
        if deleted_any:
            db.session.flush()

        # Insert columns present only in incoming.
        for name, properties in incoming_by_name.items():
            if name not in existing_by_name:
                cleaned = {
                    key: value
                    for key, value in properties.items()
                    if key not in protected_keys
                }
                db.session.add(TableColumn(**{**cleaned, "table_id": model.id}))

        return set(incoming_by_name)

    @classmethod
    def _upsert_columns(
        cls, model: SqlaTable, property_columns: list[dict[str, Any]]
    ) -> set[str]:
        """
        Create/update the columns in the payload and delete the rest.

        Returns the names of the columns that survive the write.
        """
        columns_by_id = {column.id: column for column in model.columns}
        property_columns_by_id = {
            properties["id"]: properties
            for properties in property_columns
            if "id" in properties
        }

        ids_to_keep = set(property_columns_by_id)
        columns_to_delete = [
            column for column in model.columns if column.id not in ids_to_keep
        ]

        name_updates = [
            (columns_by_id[properties["id"]], properties["column_name"])
            for properties in property_columns_by_id.values()
            if isinstance(properties.get("column_name"), str)
            and properties["column_name"] != columns_by_id[properties["id"]].column_name
        ]
        renamed_column_names = {name.casefold() for _, name in name_updates}
        new_column_names = {
            properties["column_name"]
            for properties in property_columns
            if "id" not in properties and isinstance(properties.get("column_name"), str)
        }
        new_column_names_folded = {name.casefold() for name in new_column_names}
        columns_to_delete_for_renames = [
            column
            for column in columns_to_delete
            if column.column_name.casefold() in renamed_column_names
            and column.column_name.casefold() not in new_column_names_folded
        ]
        deleted_column_ids = {column.id for column in columns_to_delete_for_renames}
        for column in columns_to_delete_for_renames:
            db.session.delete(column)
        if columns_to_delete_for_renames:
            # A column explicitly renamed by ID can take the name of a column
            # omitted from the replacement payload. Keep other omitted rows
            # until after inserts so an id-less replacement cannot silently
            # delete and recreate an existing column.
            db.session.flush()
            db.session.expire(model, ["columns"])

        used_names = {
            column.column_name
            for column in columns_by_id.values()
            if isinstance(column.column_name, str)
        }
        used_names.update(
            properties["column_name"]
            for properties in property_columns
            if isinstance(properties.get("column_name"), str)
        )
        _flush_temporary_name_changes(
            name_updates,
            "column_name",
            used_names,
            additional_final_names=new_column_names,
        )

        surviving_column_names: set[str] = set()

        for properties in property_columns:
            if "id" not in properties:
                db.session.add(TableColumn(**{**properties, "table_id": model.id}))
                surviving_column_names.add(properties["column_name"])

        for properties in property_columns_by_id.values():
            col = columns_by_id[properties["id"]]
            for key, value in properties.items():
                setattr(col, key, value)
            # A partial update may omit ``column_name``, in which case the
            # column keeps the name it already had.
            surviving_column_names.add(col.column_name)

        for column in columns_to_delete:
            if column.id not in deleted_column_ids:
                db.session.delete(column)

        return surviving_column_names

    @classmethod
    def update_columns(
        cls,
        model: SqlaTable,
        property_columns: list[dict[str, Any]],
        override_columns: bool = False,
        database: Database | None = None,
    ) -> set[str]:
        """
        Creates/updates and/or deletes a list of columns, based on a
        list of Dict.

        - If a column Dict has an `id` property then we update.
        - If a column Dict does not have an `id` then we create a new metric.
        - If there are extra columns on the metadata db that are not defined on the List
        then we delete.

        Uses individual ORM operations (not bulk) so that SQLAlchemy-Continuum
        can capture each row change in the version history.

        Returns the names of the columns that survive the write, so the caller
        can repair a dangling mapping *after* the dataset-level attributes land.
        Doing it here would read the persisted `partition_column`, which a
        request renaming that column has already replaced.

        ``database`` is the one the dataset will be on, when the same update
        moves it; date formats are checked against it. Defaults to the model's.
        """
        cls._validate_column_date_formats(
            model, property_columns, database or model.database, override_columns
        )
        if override_columns:
            return cls._override_columns(model, property_columns)
        return cls._upsert_columns(model, property_columns)

    @classmethod
    def update_metrics(
        cls,
        model: SqlaTable,
        property_metrics: list[dict[str, Any]],
        *,
        preserve_existing: bool = False,
    ) -> None:
        """
        Creates/updates and/or deletes a list of metrics, based on a
        list of Dict.

        - If a metric Dict has an `id` property then we update.
        - If a metric Dict does not have an `id` then we create a new metric.
        - If there are extra metrics on the metadata db that are not defined on the List
        then we delete, unless preserve_existing is set.

        Uses individual ORM operations (not bulk) so that SQLAlchemy-Continuum
        can capture each row change in the version history.
        """

        metrics_by_id = {metric.id: metric for metric in model.metrics}

        property_metrics_by_id = {
            properties["id"]: properties
            for properties in property_metrics
            if "id" in properties
        }

        metrics_to_delete: list[SqlMetric] = []
        if not preserve_existing:
            ids_to_keep = set(property_metrics_by_id)
            metrics_to_delete = [
                metric for metric in model.metrics if metric.id not in ids_to_keep
            ]

        name_updates = [
            (metrics_by_id[properties["id"]], properties["metric_name"])
            for properties in property_metrics_by_id.values()
            if isinstance(properties.get("metric_name"), str)
            and properties["metric_name"] != metrics_by_id[properties["id"]].metric_name
        ]
        renamed_metric_names = {name.casefold() for _, name in name_updates}
        new_metric_names = {
            properties["metric_name"]
            for properties in property_metrics
            if "id" not in properties and isinstance(properties.get("metric_name"), str)
        }
        new_metric_names_folded = {name.casefold() for name in new_metric_names}
        metrics_to_delete_for_renames = [
            metric
            for metric in metrics_to_delete
            if metric.metric_name.casefold() in renamed_metric_names
            and metric.metric_name.casefold() not in new_metric_names_folded
        ]
        deleted_metric_ids = {metric.id for metric in metrics_to_delete_for_renames}
        for metric in metrics_to_delete_for_renames:
            db.session.delete(metric)
        if metrics_to_delete_for_renames:
            # An explicitly renamed metric can take the name of an omitted
            # metric; leave other omitted rows in place to reject id-less
            # replacements through the unique constraint.
            db.session.flush()
            db.session.expire(model, ["metrics"])

        used_names = {
            metric.metric_name
            for metric in metrics_by_id.values()
            if isinstance(metric.metric_name, str)
        }
        used_names.update(
            properties["metric_name"]
            for properties in property_metrics
            if isinstance(properties.get("metric_name"), str)
        )
        _flush_temporary_name_changes(
            name_updates,
            "metric_name",
            used_names,
            additional_final_names=new_metric_names,
        )

        # Insert new metrics
        for properties in property_metrics:
            if "id" not in properties:
                db.session.add(SqlMetric(**{**properties, "table_id": model.id}))

        # Update existing metrics
        for properties in property_metrics_by_id.values():
            metric = metrics_by_id[properties["id"]]
            for key, value in properties.items():
                setattr(metric, key, value)

        # Leave omitted rows in place until the new rows flush. The unique
        # constraint then rejects an id-less replacement of an existing metric
        # instead of silently deleting its metadata and creating a new row.
        for metric in metrics_to_delete:
            if metric.id not in deleted_metric_ids:
                db.session.delete(metric)

    @classmethod
    def find_dataset_column(cls, dataset_id: int, column_id: int) -> TableColumn | None:
        # We want to apply base dataset filters
        dataset = DatasetDAO.find_by_id(dataset_id)
        if not dataset:
            return None
        return (
            db.session.query(TableColumn)
            .filter(TableColumn.table_id == dataset_id, TableColumn.id == column_id)
            .one_or_none()
        )

    @classmethod
    def find_dataset_metric(cls, dataset_id: int, metric_id: int) -> SqlMetric | None:
        # We want to apply base dataset filters
        dataset = DatasetDAO.find_by_id(dataset_id)
        if not dataset:
            return None
        return (
            db.session.query(SqlMetric)
            .filter(SqlMetric.table_id == dataset_id, SqlMetric.id == metric_id)
            .one_or_none()
        )

    @staticmethod
    def get_table_by_name(database_id: int, table_name: str) -> SqlaTable | None:
        return (
            db.session.query(SqlaTable)
            .filter_by(database_id=database_id, table_name=table_name)
            .one_or_none()
        )

    @staticmethod
    def get_table_by_catalog_schema_and_name(
        database_id: int,
        table_name: str,
        schema: str | type[_Unset] | None = _Unset,
        catalog: str | type[_Unset] | None = _Unset,
        skip_base_filter: bool = False,
    ) -> SqlaTable | None:
        # Filter by ``database_id`` and ``table_name`` as well as any additional
        # identification attributes provided (``catalog`` or ``schema``).
        # The full identification tuple, using ``database_id`` with ``catalog``
        # and ``schema``, can be used to disambiguate datasets sharing the same
        # ``table_name`` (#30377), while partial criteria may match multiple
        # datasets (#35662).
        query = db.session.query(SqlaTable).filter(
            SqlaTable.database_id == database_id,
            SqlaTable.table_name == table_name,
        )
        query = DatasetDAO._apply_base_filter(query, skip_base_filter)

        if catalog is not _Unset:
            query = query.filter(
                SqlaTable.catalog.is_(None)
                if catalog is None
                else SqlaTable.catalog == catalog
            )

        if schema is not _Unset:
            query = query.filter(
                SqlaTable.schema.is_(None)
                if schema is None
                else SqlaTable.schema == schema
            )

        return query.one_or_none()

    @classmethod
    def get_filterable_columns_and_operators(cls) -> dict[str, list[str]]:
        filterable = super().get_filterable_columns_and_operators()
        # Add custom fields
        filterable.update(DATASET_CUSTOM_FIELDS)
        return filterable

    @staticmethod
    def get_rls_filters_for_datasets(
        dataset_ids: list[int],
    ) -> dict[int, list[dict[str, Any]]]:
        """
        Return a mapping of dataset_id -> list of RLS filter summaries
        for the given dataset IDs. Only returns datasets that have at least
        one RLS filter attached. For virtual datasets, also includes RLS
        filters from physical tables referenced in the dataset's SQL.
        """

        if not dataset_ids:
            return {}

        # Get direct RLS filters for all requested datasets
        rows = (
            db.session.query(
                RLSFilterTables.c.table_id,
                RowLevelSecurityFilter.id,
                RowLevelSecurityFilter.name,
                RowLevelSecurityFilter.filter_type,
                RowLevelSecurityFilter.group_key,
            )
            .join(
                RowLevelSecurityFilter,
                RLSFilterTables.c.rls_filter_id == RowLevelSecurityFilter.id,
            )
            .filter(RLSFilterTables.c.table_id.in_(dataset_ids))
            .all()
        )

        result: dict[int, list[dict[str, Any]]] = {}
        for table_id, rls_id, name, filter_type, group_key in rows:
            result.setdefault(table_id, []).append(
                {
                    "id": rls_id,
                    "name": name,
                    "filter_type": filter_type,
                    "group_key": group_key,
                }
            )

        # For virtual datasets, also check underlying physical tables
        virtual_datasets = (
            db.session.query(
                SqlaTable.id, SqlaTable.sql, SqlaTable.schema, SqlaTable.database_id
            )
            .filter(SqlaTable.id.in_(dataset_ids), SqlaTable.sql.isnot(None))  # type: ignore[attr-defined,unused-ignore]
            .all()
        )

        if virtual_datasets:
            inherited = DatasetDAO._get_inherited_rls_for_virtual_datasets(
                virtual_datasets
            )
            for ds_id, filters in inherited.items():
                existing_ids = {f["id"] for f in result.get(ds_id, [])}
                for f in filters:
                    if f["id"] not in existing_ids:
                        existing_ids.add(f["id"])
                        result.setdefault(ds_id, []).append(f)

        return result

    @staticmethod
    def _parse_tables_from_virtual_datasets(
        virtual_datasets: list[tuple[int, str, str | None, int]],
        db_engines: dict[int, str] | None = None,
    ) -> tuple[dict[int, set[Table]], dict[int, int]]:
        """
        Parse SQL from virtual datasets and return:
        - ds_to_tables: mapping of dataset_id -> set of referenced Table objects
          (with schema/catalog preserved from the SQL, unqualified refs resolved
          to the virtual dataset's own schema)
        - ds_db_map: mapping of dataset_id -> database_id
        """
        if db_engines is None:
            db_engines = {}
        ds_to_tables: dict[int, set[Table]] = {}
        ds_db_map: dict[int, int] = {}
        for ds_id, sql, default_schema, database_id in virtual_datasets:
            ds_db_map[ds_id] = database_id
            engine = db_engines.get(database_id, "")
            try:
                parsed = SQLScript(sql, engine=engine)
                table_refs: set[Table] = set()
                for statement in parsed.statements:
                    for table_ref in statement.tables:
                        # Qualify unqualified references with the virtual dataset's
                        # own schema so we match the correct physical dataset.
                        table_refs.add(table_ref.qualify(schema=default_schema))
                if table_refs:
                    ds_to_tables[ds_id] = table_refs
            except Exception as ex:  # noqa: BLE001
                # Unparseable SQL is an expected, handled condition (the dataset
                # simply gets no inherited RLS) and this runs on every list load,
                # so keep it out of WARNING-level logs.
                logger.debug(
                    "Failed to parse SQL for virtual dataset %d: %s", ds_id, ex
                )
        return ds_to_tables, ds_db_map

    @staticmethod
    def _fetch_physical_rls_map(
        all_tables: set[Table],
        db_ids: set[int],
    ) -> tuple[dict[tuple[str, str | None, int], int], dict[int, list[dict[str, Any]]]]:
        """
        Look up physical datasets matching the given Table objects and database IDs,
        then fetch their RLS filters.

        Returns:
        - physical_map: (table_name, schema, database_id) -> physical dataset id
        - phys_rls: physical dataset id -> list of RLS filter summaries
        """

        all_table_names = {t.table for t in all_tables}
        physical_tables = (
            db.session.query(
                SqlaTable.id,
                SqlaTable.table_name,
                SqlaTable.schema,
                SqlaTable.database_id,
            )
            .filter(
                SqlaTable.table_name.in_(all_table_names),
                SqlaTable.database_id.in_(db_ids),
                SqlaTable.sql.is_(None),
            )
            .all()
        )

        physical_map: dict[tuple[str, str | None, int], int] = {}
        physical_ids: set[int] = set()
        for phys_id, table_name, schema, db_id in physical_tables:
            physical_map[(table_name, schema, db_id)] = phys_id
            physical_ids.add(phys_id)

        if not physical_ids:
            return physical_map, {}

        rls_rows = (
            db.session.query(
                RLSFilterTables.c.table_id,
                RowLevelSecurityFilter.id,
                RowLevelSecurityFilter.name,
                RowLevelSecurityFilter.filter_type,
                RowLevelSecurityFilter.group_key,
            )
            .join(
                RowLevelSecurityFilter,
                RLSFilterTables.c.rls_filter_id == RowLevelSecurityFilter.id,
            )
            .filter(RLSFilterTables.c.table_id.in_(physical_ids))
            .all()
        )

        phys_rls: dict[int, list[dict[str, Any]]] = {}
        for table_id, rls_id, name, filter_type, group_key in rls_rows:
            phys_rls.setdefault(table_id, []).append(
                {
                    "id": rls_id,
                    "name": name,
                    "filter_type": filter_type,
                    "group_key": group_key,
                }
            )
        return physical_map, phys_rls

    @staticmethod
    def _fetch_db_engines(
        db_ids: set[int],
    ) -> dict[int, str]:
        """Return a mapping of database_id -> backend engine string."""
        if not db_ids:
            return {}
        db_objs = (
            db.session.query(Database)
            .filter(Database.id.in_(db_ids))  # type: ignore[attr-defined,unused-ignore]
            .all()
        )
        engines: dict[int, str] = {}
        for database_obj in db_objs:
            try:
                engines[database_obj.id] = database_obj.backend
            except Exception:  # noqa: BLE001
                engines[database_obj.id] = ""
        return engines

    @staticmethod
    def _get_inherited_rls_for_virtual_datasets(
        virtual_datasets: list[tuple[int, str, str | None, int]],
    ) -> dict[int, list[dict[str, Any]]]:
        """
        For virtual datasets, parse their SQL to find referenced physical
        tables and return any RLS filters attached to those tables.

        Each tuple is (dataset_id, sql, schema, database_id).
        """
        unique_db_ids = {row[3] for row in virtual_datasets}
        db_engines = DatasetDAO._fetch_db_engines(unique_db_ids)

        ds_to_tables, ds_db_map = DatasetDAO._parse_tables_from_virtual_datasets(
            virtual_datasets, db_engines=db_engines
        )

        if not ds_to_tables:
            return {}

        all_table_refs: set[Table] = set()
        db_ids: set[int] = set()
        for ds_id, table_refs in ds_to_tables.items():
            all_table_refs.update(table_refs)
            db_ids.add(ds_db_map[ds_id])

        physical_map, phys_rls = DatasetDAO._fetch_physical_rls_map(
            all_table_refs, db_ids
        )

        result: dict[int, list[dict[str, Any]]] = {}
        for ds_id, table_refs in ds_to_tables.items():
            database_id = ds_db_map[ds_id]
            seen_filter_ids: set[int] = set()
            for table_ref in table_refs:
                phys_id = physical_map.get(
                    (table_ref.table, table_ref.schema, database_id)
                )
                if phys_id and phys_id in phys_rls:
                    for f in phys_rls[phys_id]:
                        if f["id"] not in seen_filter_ids:
                            seen_filter_ids.add(f["id"])
                            result.setdefault(ds_id, []).append(f)

        return result

    @staticmethod
    def get_rls_filters_for_dataset(dataset_id: int) -> list[dict[str, Any]]:
        """
        Return full RLS filter details (including roles) for a single dataset.
        For virtual datasets, also includes RLS filters from physical tables
        referenced in the dataset's SQL.
        """

        # Direct RLS filters on this dataset — eager-load subjects to avoid N+1
        filters = (
            db.session.query(RowLevelSecurityFilter)
            .options(joinedload(RowLevelSecurityFilter.subjects))
            .join(
                RLSFilterTables,
                RLSFilterTables.c.rls_filter_id == RowLevelSecurityFilter.id,
            )
            .filter(RLSFilterTables.c.table_id == dataset_id)
            .all()
        )

        result = [
            {
                "id": f.id,
                "name": f.name,
                "filter_type": f.filter_type,
                "group_key": f.group_key,
                "clause": f.clause,
                "roles": [{"id": s.id, "name": s.label} for s in f.subjects],
            }
            for f in filters
        ]

        # For virtual datasets, also check underlying physical tables
        dataset = (
            db.session.query(SqlaTable.sql, SqlaTable.schema, SqlaTable.database_id)
            .filter(SqlaTable.id == dataset_id)
            .one_or_none()
        )
        if dataset and dataset.sql:
            try:
                engine = ""
                database_obj = (
                    db.session.query(Database)
                    .filter(Database.id == dataset.database_id)
                    .one_or_none()
                )
                if database_obj:
                    engine = database_obj.backend
                parsed = SQLScript(dataset.sql, engine=engine)
                table_refs: set[Table] = set()
                for statement in parsed.statements:
                    for table_ref in statement.tables:
                        table_refs.add(table_ref.qualify(schema=dataset.schema))

                if table_refs:
                    # Build filter conditions that respect schema
                    all_table_names = {t.table for t in table_refs}
                    physical_tables = (
                        db.session.query(
                            SqlaTable.id,
                            SqlaTable.table_name,
                            SqlaTable.schema,
                        )
                        .filter(
                            SqlaTable.table_name.in_(all_table_names),
                            SqlaTable.database_id == dataset.database_id,
                            SqlaTable.sql.is_(None),
                        )
                        .all()
                    )
                    # Only select physical tables whose schema matches
                    physical_ids = [
                        row.id
                        for row in physical_tables
                        if any(
                            t.table == row.table_name and t.schema == row.schema
                            for t in table_refs
                        )
                    ]

                    if physical_ids:
                        inherited_filters = (
                            db.session.query(RowLevelSecurityFilter)
                            .options(joinedload(RowLevelSecurityFilter.subjects))
                            .join(
                                RLSFilterTables,
                                RLSFilterTables.c.rls_filter_id
                                == RowLevelSecurityFilter.id,
                            )
                            .filter(RLSFilterTables.c.table_id.in_(physical_ids))
                            .all()
                        )

                        existing_ids = {f["id"] for f in result}
                        for f in inherited_filters:
                            if f.id not in existing_ids:
                                existing_ids.add(f.id)
                                result.append(
                                    {
                                        "id": f.id,
                                        "name": f.name,
                                        "filter_type": f.filter_type,
                                        "group_key": f.group_key,
                                        "clause": f.clause,
                                        "roles": [
                                            {"id": s.id, "name": s.label}
                                            for s in f.subjects
                                        ],
                                        "inherited": True,
                                    }
                                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "Failed to resolve inherited RLS for virtual dataset %d",
                    dataset_id,
                    exc_info=True,
                )

        return result


class DatasetColumnDAO(BaseDAO[TableColumn]):
    pass


class DatasetMetricDAO(BaseDAO[SqlMetric]):
    pass


def find_invalid_date_format_column(
    model: Any,
    property_columns: list[dict[str, Any]],
    database: Database,
    include_stored: bool = False,
    match_by_id: bool = True,
) -> str | None:
    """
    The name of a column whose ``python_date_format`` ``database`` can't
    filter on after this write, or ``None``.

    A column in ``property_columns`` keeps the stored format or type it
    omits, from the stored column it updates: matched by ``id``, ``uuid`` and
    then name, or without ``id`` when ``match_by_id=False`` (how an override
    write and an import match them). A column that sets neither is only
    checked when the write moves the dataset to another database, so a stored
    format saved before these checks doesn't block an update of another field.
    With ``include_stored``, the stored columns the write leaves alone are
    checked too, for an update that moves the dataset to another database.
    """
    columns = list(model.columns) if model is not None else []
    stored_database = getattr(model, "database", None)
    same_database = stored_database is not None and (
        database is stored_database
        or (database.id is not None and database.id == stored_database.id)
    )
    stored_by_id = {column.id: column for column in columns} if match_by_id else {}
    stored_by_uuid = {str(column.uuid): column for column in columns if column.uuid}
    stored_by_name = {column.column_name: column for column in columns}
    touched: set[str] = set()
    effective: list[tuple[str, str | None, str | None]] = []
    for column in property_columns:
        stored = (
            stored_by_id.get(column.get("id"))
            or stored_by_uuid.get(str(column.get("uuid")))
            or stored_by_name.get(column.get("column_name"))
        )
        if stored is not None:
            touched.add(stored.column_name)
        if (
            same_database
            and "python_date_format" not in column
            and "type" not in column
        ):
            continue
        effective.append(
            (
                str(column.get("column_name") or getattr(stored, "column_name", "")),
                column["python_date_format"]
                if "python_date_format" in column
                else getattr(stored, "python_date_format", None),
                column["type"] if "type" in column else getattr(stored, "type", None),
            )
        )
    if include_stored:
        effective.extend(
            (column.column_name, column.python_date_format, column.type)
            for column in columns
            if column.column_name not in touched
        )
    for name, dt_format, column_type in effective:
        if dt_format and not DatasetDAO.validate_python_date_format(
            dt_format, database, column_type
        ):
            return name
    return None
