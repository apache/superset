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
from collections import Counter, deque
from dataclasses import dataclass
from functools import partial
from typing import Any, Optional
from uuid import UUID

from flask_appbuilder.models.sqla import Model
from marshmallow import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from superset import is_feature_enabled, security_manager
from superset.commands.base import BaseCommand, UpdateMixin
from superset.commands.dataset.exceptions import (
    DatabaseNotFoundValidationError,
    DatasetColumnDateFormatValidationError,
    DatasetColumnNotFoundValidationError,
    DatasetColumnsDuplicateValidationError,
    DatasetColumnsExistsValidationError,
    DatasetDataAccessIsNotAllowed,
    DatasetExistsValidationError,
    DatasetForbiddenError,
    DatasetInvalidError,
    DatasetMetricsDuplicateValidationError,
    DatasetMetricsExistsValidationError,
    DatasetMetricsNotFoundValidationError,
    DatasetNotFoundError,
    DatasetSoftDeletedTwinExistsError,
    DatasetSqlRenderValidationError,
    DatasetUpdateFailedError,
    MultiCatalogDisabledValidationError,
    TEMPLATE_RENDER_ERRORS,
    TemplateParamsInvalidValidationError,
)
from superset.commands.dataset.sql_location import derive_catalog_schema_from_sql
from superset.commands.utils import compute_subjects, raise_if_managed_externally
from superset.connectors.sqla.models import (
    MAIN_DTTM_COL_CLEARED_KEY,
    SqlaTable,
    validate_stored_expression,
)
from superset.connectors.sqla.partition_mapping import (
    follow_partition_column_renames,
    is_unfinished,
    stored_expression_error,
    validate_partition_mapping,
    validate_transform,
)
from superset.daos.dataset import DatasetDAO, find_invalid_date_format_column
from superset.datasets.schemas import (
    FolderSchema,
    get_default_time_filter,
    resolve_updated_timezone,
    store_updated_timezone,
    validate_default_time_filter,
    validate_timezone_engine,
)
from superset.exceptions import (
    QueryClauseValidationException,
    SupersetParseError,
    SupersetSecurityException,
)
from superset.models.core import Database
from superset.models.helpers import (
    parse_template_params,
    template_params_equivalent,
    template_params_for_access_check,
)
from superset.sql.parse import Table
from superset.time_range_limits.policy import (
    policy_errors,
    stored_limits,
    TIME_RANGE_LIMITS_KEY,
    validate_extra_time_range_limits,
)
from superset.utils import json
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)

# Default folder UUIDs matching the frontend constants.
# Stored as strings so comparisons work whether obj["uuid"] is str or UUID.
DEFAULT_METRICS_FOLDER_UUID = "255b537d-58c8-443d-9fc1-4e4dc75047e2"
DEFAULT_COLUMNS_FOLDER_UUID = "83a7ae8f-2e8a-4f2b-a8cb-ebaebef95b9b"
DEFAULT_FOLDER_UUIDS = frozenset(
    {DEFAULT_METRICS_FOLDER_UUID, DEFAULT_COLUMNS_FOLDER_UUID}
)


def _keep_case_only_match(derived: str | None, *candidates: str | None) -> str | None:
    """
    The first of ``candidates`` that ``derived`` names in a different case,
    else ``derived``.
    """
    for current in candidates:
        if derived and current and derived.casefold() == current.casefold():
            return current
    return derived


def _template_params_differ(requested: str | None, stored: str | None) -> bool:
    """
    Could replacing ``stored`` params with ``requested`` change what a
    templated SQL renders?

    An identical value is never a change -- including a legacy value that is
    not a JSON object (the editor echoes the stored params back on every save,
    so a metadata-only edit must not be treated as a repoint just because the
    stored params predate object validation). Otherwise, compared the way
    execution reads them, so re-serialized JSON with the same values is no
    change while values of different JSON types (e.g. ``1`` vs ``true``, which
    Jinja distinguishes) are a change.
    """
    if requested == stored:
        return False
    return not template_params_equivalent(requested, stored)


@dataclass
class _DatasetUpdate:
    """
    Loaded dataset and the payload a validation helper normalizes.

    Helpers take this object. They do not read or write the command's
    ``_model`` or ``_properties``. ``location_changed`` is the source move
    detected from the request as sent, before catalog normalization writes
    derived values into the payload.
    """

    model: SqlaTable
    properties: dict[str, Any]
    location_changed: bool | None = None


class UpdateDatasetCommand(UpdateMixin, BaseCommand):
    def __init__(
        self,
        model_id: int,
        data: dict[str, Any],
        override_columns: Optional[bool] = False,
        *,
        preserve_existing_metrics: bool = False,
        preserve_existing_columns: bool = False,
        delete_metric_ids: set[int] | None = None,
    ):
        self._model_id = model_id
        self._properties = data.copy()
        self._model: Optional[SqlaTable] = None
        self.override_columns = override_columns
        self._delete_metric_ids = delete_metric_ids
        self._preserve_existing_metrics = preserve_existing_metrics
        self._preserve_existing_columns = preserve_existing_columns
        self._properties["override_columns"] = override_columns

    @transaction(
        on_error=partial(
            on_error,
            catches=(
                SQLAlchemyError,
                ValueError,
            ),
            reraise=DatasetUpdateFailedError,
        )
    )
    def run(self) -> Model:
        model, properties = self._validated_model_and_properties()
        store_updated_timezone(model, properties)
        return DatasetDAO.update(
            model,
            attributes=properties,
            preserve_existing_metrics=self._preserve_existing_metrics,
            delete_metric_ids=self._delete_metric_ids,
        )

    def validate(self) -> None:
        self._validated_model_and_properties()

    def _validated_model_and_properties(self) -> tuple[SqlaTable, dict[str, Any]]:
        """
        Load the dataset and normalize a copy of the submitted payload.

        The loaded model and the copy travel together as ``_DatasetUpdate``.
        Helpers read and write that object, so the attributes set in
        ``__init__`` stay as the caller left them.
        """
        model = DatasetDAO.find_by_id(self._model_id)
        if not model:
            raise DatasetNotFoundError()
        update = _DatasetUpdate(
            model=model,
            properties=dict(self._properties),
        )
        self._validate_update(update)
        return update.model, update.properties

    def _validate_update(self, update: _DatasetUpdate) -> None:
        exceptions: list[ValidationError] = []
        model = update.model

        # Check permission to update the dataset
        try:
            security_manager.raise_for_editorship(model)
        except SupersetSecurityException as ex:
            raise DatasetForbiddenError() from ex

        raise_if_managed_externally(model, DatasetForbiddenError)

        if self._preserve_existing_columns and "columns" in update.properties:
            update.properties["columns"] = self._with_existing_columns(
                update, update.properties["columns"]
            )

        # Validate/Populate editors
        compute_subjects(model, update.properties, exceptions)

        self._validate_dataset_source(update, exceptions)
        self._validate_semantics(update, exceptions)
        self._validate_date_formats(update, exceptions)
        self._validate_default_time_filter(update, exceptions)
        if (
            self._delete_metric_ids is not None
            and not DatasetDAO.validate_metrics_exist(
                self._model_id, list(self._delete_metric_ids)
            )
        ):
            exceptions.append(DatasetMetricsNotFoundValidationError())
        self._validate_time_range_limits(update, exceptions)

        if exceptions:
            raise DatasetInvalidError(exceptions=exceptions)

        self._mark_cleared_main_dttm_col(update)

    def _mark_cleared_main_dttm_col(self, update: _DatasetUpdate) -> None:
        """
        Record an explicit clear of the default datetime column in ``extra``.

        A cleared default and one that was never set are both stored as NULL, so
        without a marker the next metadata sync would pick a date column again.
        The marker is merged into the ``extra`` this request sends (or the
        stored one), never replacing its other keys. Setting a column again
        removes it. Saving NULL over NULL is not a clear: the editor echoes the
        field back on every save. It does keep an existing marker when the
        request replaces ``extra``, including a request that sends ``extra``
        without ``main_dttm_col``. An ``extra`` that isn't a JSON object can't
        hold the marker: it is saved as sent, and a warning is logged.

        The marker is managed by the server: removing it from ``extra`` by hand
        while the column is still empty has no effect, since the next save
        that carries ``extra`` writes it back.
        """
        if (
            "main_dttm_col" not in update.properties
            and "extra" not in update.properties
        ):
            return
        stored_extra = update.model.extra_dict
        if not isinstance(stored_extra, dict):
            stored_extra = {}
        # A request without main_dttm_col keeps the stored one.
        cleared = not update.properties.get("main_dttm_col", update.model.main_dttm_col)
        if cleared and not update.model.main_dttm_col:
            # Already cleared (or never set): only carry an existing marker
            # into an `extra` the request replaces.
            if "extra" not in update.properties or not stored_extra.get(
                MAIN_DTTM_COL_CLEARED_KEY
            ):
                return

        extra = self._extra_to_store(update, stored_extra)
        if not isinstance(extra, dict):
            if cleared:
                logger.warning(
                    "The extra sent for dataset %s is not a JSON object, so it "
                    "can't record that the default datetime column was cleared; "
                    "the next metadata sync may set one again",
                    self._model_id,
                )
            return

        if cleared:
            extra[MAIN_DTTM_COL_CLEARED_KEY] = True
        elif extra.pop(MAIN_DTTM_COL_CLEARED_KEY, None) is None:
            return
        update.properties["extra"] = json.dumps(extra)

    def _extra_to_store(
        self, update: _DatasetUpdate, stored_extra: dict[str, Any]
    ) -> Any:
        """
        The ``extra`` the dataset has after this request: the parsed one it sends
        (None if that isn't valid JSON), or a copy of the stored one.
        """
        if "extra" not in update.properties:
            return dict(stored_extra)
        try:
            return json.loads(update.properties["extra"] or "{}")
        except (TypeError, json.JSONDecodeError):
            return None

    def _validate_time_range_limits(
        self, update: _DatasetUpdate, exceptions: list[ValidationError]
    ) -> None:
        if "extra" not in update.properties:
            return
        prefix = f"extra.{TIME_RANGE_LIMITS_KEY}"
        stored = stored_limits(update.model.extra)
        shape, errors, _policy = policy_errors(
            lambda: validate_extra_time_range_limits(update.properties["extra"]),
            stored,
            "dataset",
            prefix,
        )
        if shape or errors:
            exceptions.append(ValidationError(shape or errors))

    def _with_existing_columns(
        self, update: _DatasetUpdate, columns: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """
        Complete an additive ``columns`` payload with the stored columns it omits.

        A ``columns`` payload replaces the dataset's column list, so a caller
        that only means to add or edit one column would otherwise have to echo
        every other column back, and a column another writer added or renamed
        after the caller read the dataset would be dropped or reverted. Filling
        the gaps from the model loaded by this command keeps those changes, and
        hands every downstream check (duplicates, partition mapping, folders)
        the complete list it expects.

        Payload entries that carry an ``id`` but no ``column_name`` take the
        stored name, since validation keys on it.
        """
        model = update.model
        names_by_id = {column.id: column.column_name for column in model.columns}
        completed: list[dict[str, Any]] = []
        for column in columns:
            if "id" in column and "column_name" not in column:
                column = {**column, "column_name": names_by_id.get(column["id"])}
            completed.append(column)
        payload_ids = {column["id"] for column in columns if "id" in column}
        for existing in model.columns:
            if existing.id in payload_ids:
                continue
            stub: dict[str, Any] = {
                "id": existing.id,
                "column_name": existing.column_name,
            }
            # The partition mapping check reads the mapped column's transform
            # from the payload, so carry the stored one rather than hide it.
            if existing.partition_value_transform is not None:
                stub["partition_value_transform"] = existing.partition_value_transform
            completed.append(stub)
        return completed

    def _validate_dataset_source(
        self, update: _DatasetUpdate, exceptions: list[ValidationError]
    ) -> None:
        database_id = update.properties.pop("database_id", None)
        new_db_connection = self._get_new_database_connection(
            update, database_id, exceptions
        )
        db = new_db_connection or update.model.database
        database_changed = new_db_connection is not None
        # Fold before deriving from the SQL: derivation keeps a case-only match
        # of the submitted catalog, so an unfolded spelling would be kept and
        # then refused as non-default, skipping the derived schema.
        if update.properties.get("catalog"):
            update.properties["catalog"] = db.normalize_catalog(
                update.properties["catalog"]
            )
        self._derive_location_from_sql(update, db, database_changed)

        # Detect a caller-supplied change to the source binding, inspected
        # before the catalog normalization below injects derived values. The
        # connection, catalog and schema decide where a virtual dataset's SQL
        # resolves its tables; ``table_name`` only names the table a physical
        # dataset reads (for a virtual one it is a label). An empty catalog or
        # schema means "none", as in ``/datasource/save/``: the editor can send
        # ``None`` back for a stored ``""``, which is not a move.
        location_changed = update.location_changed = self._moves_location(
            update, database_changed
        )
        source_changed = location_changed or (
            "table_name" in update.properties
            and update.properties["table_name"] != update.model.table_name
        )

        catalog, schema, table = self._resolve_catalog_schema_table(
            update, db, exceptions
        )

        # Repointing to a different database connection requires access to
        # that connection, independent of the caller's editorship of this
        # dataset -- only persist the change once that's confirmed.
        if new_db_connection:
            self._apply_database_repoint(update, new_db_connection, table, exceptions)

        # Validate uniqueness
        if not DatasetDAO.validate_update_uniqueness(
            db,
            table,
            self._model_id,
        ):
            # Same hidden-twin guidance as the create path: when the blocking
            # row is a SOFT-DELETED dataset, raise the targeted 422 naming
            # the twin's uuid and the restore pointer instead of the opaque
            # "already exists" (the twin is invisible in the caller's list).
            soft_twin: SqlaTable | None
            if soft_twin := DatasetDAO.find_soft_deleted_logical_duplicate(db, table):
                raise DatasetSoftDeletedTwinExistsError(str(soft_twin.uuid))
            exceptions.append(DatasetExistsValidationError(table))

        # Repointing a physical dataset (or converting a virtual dataset to a
        # physical one) runs the same data-access check as the create path.
        # Skip it when the database connection itself changed: that case is
        # already covered by the repoint check above, against the same
        # (db, table) pair.
        sql = update.properties.get("sql", update.model.sql)
        if (
            not new_db_connection
            and not sql
            and (source_changed or ("sql" in update.properties and update.model.sql))
        ):
            self._validate_table_access(db, table, exceptions)

        self._validate_sql_access(
            update, db, catalog, schema, location_changed, exceptions
        )

    def _derive_location_from_sql(
        self, update: _DatasetUpdate, db: Database, database_changed: bool
    ) -> None:
        """
        Reconcile a virtual dataset's catalog and schema with its SQL.

        Same derivation as ``CreateDatasetCommand``: when every table the SQL
        reads is qualified with one ``(catalog, schema)``, that location wins
        over the submitted (or stored) one, so the dataset is bound where its
        SQL actually reads. Only asked when the request changes the SQL, its
        template params, the database, the catalog or the schema; anything the
        derivation can't settle keeps the values as sent.
        Runs before the move detection, so a derived schema that differs from
        the stored one counts as a move.
        """
        model = update.model
        sql = update.properties.get("sql", model.sql)
        if not sql:
            return  # physical dataset

        sql_changed = (
            "sql" in update.properties and update.properties["sql"] != model.sql
        )
        schema_changed = "schema" in update.properties and (
            (update.properties["schema"] or None) != (model.schema or None)
        )
        # A repoint can carry a stored schema the SQL doesn't read from.
        catalog_changed = "catalog" in update.properties and (
            (update.properties["catalog"] or None) != (model.catalog or None)
        )
        # A params-only edit can repoint a templated table reference.
        params_changed = "template_params" in update.properties and (
            _template_params_differ(
                update.properties["template_params"], model.template_params
            )
        )
        if not (
            sql_changed
            or schema_changed
            or params_changed
            or catalog_changed
            or database_changed
        ):
            return

        try:
            template_params = parse_template_params(
                update.properties.get("template_params", model.template_params)
            )
        except ValueError:
            return  # reported by the access check, which fails closed on it

        if not (location := derive_catalog_schema_from_sql(sql, db, template_params)):
            return
        derived_catalog, derived_schema = location
        # Until identifiers are folded per dialect, a derived value that only
        # differs in case from the submitted one, the connection's default
        # catalog or the stored one (tried in that order) keeps that spelling,
        # so an edit doesn't rebind the dataset and its permissions.
        derived_catalog = _keep_case_only_match(
            derived_catalog,
            update.properties.get("catalog"),
            db.get_default_catalog(),
            model.catalog,
        )
        derived_schema = _keep_case_only_match(
            derived_schema, update.properties.get("schema"), model.schema
        )
        if (
            derived_catalog is not None
            and not db.allow_multi_catalog
            and db.normalize_catalog(derived_catalog) != db.get_default_catalog()
        ):
            # The dataset can't be bound to another catalog on this connection,
            # and the derived schema belongs to that catalog.
            logger.debug(
                "Keeping submitted dataset schema because the SQL reads a "
                "non-default catalog on a single-catalog connection"
            )
            return
        update.properties["schema"] = derived_schema
        if derived_catalog is not None and not (
            # A legacy row stored without a catalog already lives in the
            # connection's default one; writing it in would read as a move.
            not model.catalog
            and not update.properties.get("catalog")
            and db.id == model.database.id
            and derived_catalog == db.get_default_catalog()
        ):
            update.properties["catalog"] = derived_catalog

    def _moves_location(self, update: _DatasetUpdate, database_changed: bool) -> bool:
        """Whether the request moves the dataset to another database or location."""
        model = update.model
        return database_changed or any(
            field in update.properties
            and (update.properties[field] or None) != (getattr(model, field) or None)
            for field in ("catalog", "schema")
        )

    def _get_new_database_connection(
        self,
        update: _DatasetUpdate,
        database_id: int | None,
        exceptions: list[ValidationError],
    ) -> Database | None:
        if database_id and database_id != update.model.database.id:
            if new_db_connection := DatasetDAO.get_database_by_id(database_id):
                return new_db_connection
            exceptions.append(DatabaseNotFoundValidationError())
        return None

    def _resolve_catalog_schema_table(
        self, update: _DatasetUpdate, db: Database, exceptions: list[ValidationError]
    ) -> tuple[str | None, str | None, Table]:
        catalog = update.properties.get("catalog")
        default_catalog = db.get_default_catalog()

        # If multi-catalog is disabled, and catalog provided is not
        # the default one, fail
        if (
            "catalog" in update.properties
            and db.normalize_catalog(catalog) != default_catalog
            and not db.allow_multi_catalog
        ):
            exceptions.append(MultiCatalogDisabledValidationError())

        # If the DB connection does not support multi-catalog,
        # use the default catalog
        elif not db.allow_multi_catalog:
            # A submitted spelling of the default was folded above.
            catalog = update.properties["catalog"] = catalog or default_catalog

        # Fallback to using the previous value if not provided
        elif "catalog" not in update.properties:
            catalog = update.model.catalog

        schema = (
            update.properties["schema"]
            if "schema" in update.properties
            else update.model.schema
        )

        table = Table(
            update.properties.get("table_name", update.model.table_name),
            schema,
            catalog,
        )
        return catalog, schema, table

    def _apply_database_repoint(
        self,
        update: _DatasetUpdate,
        new_db_connection: Database,
        table: Table,
        exceptions: list[ValidationError],
    ) -> None:
        try:
            security_manager.raise_for_access(
                database=new_db_connection, table=table, allow_editorship=False
            )
        except SupersetSecurityException as ex:
            exceptions.append(DatasetDataAccessIsNotAllowed(ex.error.message))
        else:
            update.properties["database"] = new_db_connection

    def _validate_table_access(
        self, db: Database, table: Table, exceptions: list[ValidationError]
    ) -> None:
        try:
            security_manager.raise_for_access(
                database=db, table=table, allow_editorship=False
            )
        except SupersetSecurityException as ex:
            exceptions.append(DatasetDataAccessIsNotAllowed(ex.error.message))

    def _validate_sql_access(  # pylint: disable=too-many-arguments
        self,
        update: _DatasetUpdate,
        db: Database,
        catalog: str | None,
        schema: str | None,
        location_changed: bool,
        exceptions: list[ValidationError],
    ) -> None:
        """Validate access to the tables a virtual dataset's SQL will read.

        A virtual dataset's executed tables depend on its SQL text, its
        template params, and the connection, catalog and schema that
        unqualified names resolve against, so a change to any of them
        re-authorizes the SQL -- a params-only edit can repoint a templated
        ``FROM`` and a schema-only edit can repoint ``SELECT * FROM t``. The
        check uses the effective (post-update) values so it matches execution.
        """
        effective_sql = update.properties.get("sql", update.model.sql)
        if not effective_sql:
            return  # physical dataset; the table binding is gated elsewhere

        sql_changed = "sql" in update.properties and (
            update.properties["sql"] != update.model.sql
        )
        params_changed = "template_params" in update.properties and (
            _template_params_differ(
                update.properties["template_params"], update.model.template_params
            )
        )
        if not (sql_changed or params_changed or location_changed):
            return

        try:
            template_params = parse_template_params(
                update.properties.get("template_params", update.model.template_params)
            )
        except ValueError:
            # Fail closed: params execution would read differently can't be
            # authorized.
            exceptions.append(TemplateParamsInvalidValidationError())
            return
        try:
            security_manager.raise_for_access(
                database=db,
                sql=effective_sql,
                catalog=catalog,
                schema=schema,
                template_params=template_params_for_access_check(template_params),
                allow_editorship=False,
            )
        except SupersetSecurityException as ex:
            exceptions.append(DatasetDataAccessIsNotAllowed(ex.error.message))
        except SupersetParseError as ex:
            exceptions.append(
                ValidationError(
                    f"Invalid SQL: {ex.error.message}",
                    field_name="sql",
                )
            )
        except TEMPLATE_RENDER_ERRORS as ex:
            exceptions.append(DatasetSqlRenderValidationError(ex))

    @staticmethod
    def _resolve_surviving_uuids(
        payload: list[dict[str, Any]] | None,
        existing_items: list[Any],
        *,
        preserve_existing: bool,
        match_by_name: bool = False,
        excluded_ids: set[int] | None = None,
    ) -> set[UUID]:
        """Collect column or metric UUIDs that survive this update."""
        surviving = [
            item
            for item in existing_items
            if not excluded_ids or item.id not in excluded_ids
        ]
        if payload is None:
            return {item.uuid for item in surviving if item.uuid is not None}

        existing_by_key = {
            (item.column_name if match_by_name else item.id): item for item in surviving
        }
        matched_keys: set[Any] = set()
        valid_uuids: set[UUID] = set()
        for entry in payload:
            key = entry.get("column_name") if match_by_name else entry.get("id")
            existing = existing_by_key.get(key) if key is not None else None
            if existing is not None:
                matched_keys.add(key)

            if "uuid" in entry:
                if entry["uuid"] is not None:
                    valid_uuids.add(entry["uuid"])
            elif existing is not None and existing.uuid is not None:
                valid_uuids.add(existing.uuid)

        if preserve_existing:
            valid_uuids.update(
                item.uuid
                for key, item in existing_by_key.items()
                if key not in matched_keys and item.uuid is not None
            )
        return valid_uuids

    def _validate_timezone_engine(
        self, update: _DatasetUpdate, exceptions: list[ValidationError]
    ) -> None:
        """
        Reject a time zone the dataset's database cannot bucket in.

        Only when this update changes the zone or the database, so that other edits
        to an existing dataset still save.
        """
        model = update.model
        zone = resolve_updated_timezone(model, update.properties)
        database = update.properties.get("database") or model.database
        if zone == model.get_dataset_timezone() and database == model.database:
            return
        try:
            validate_timezone_engine(zone, database)
        except ValidationError as ex:
            exceptions.append(ex)

    def _validate_semantics(
        self, update: _DatasetUpdate, exceptions: list[ValidationError]
    ) -> None:
        if columns := update.properties.get("columns"):
            self._validate_columns(columns, exceptions)
            self._validate_expressions(update, columns, "columns", exceptions)

        if metrics := update.properties.get("metrics"):
            self._validate_metrics(metrics, exceptions)
            self._validate_expressions(update, metrics, "metrics", exceptions)

        if predicate := update.properties.get("fetch_values_predicate"):
            self._validate_fetch_values_predicate(update, predicate, exceptions)

        self._validate_partition_mapping(update, exceptions)
        self._validate_timezone_engine(update, exceptions)

        if folders := update.properties.get("folders"):
            valid_uuids = self._resolve_surviving_uuids(
                update.properties.get("metrics"),
                update.model.metrics,
                preserve_existing=self._preserve_existing_metrics,
                excluded_ids=self._delete_metric_ids,
            ) | self._resolve_surviving_uuids(
                update.properties.get("columns"),
                update.model.columns,
                preserve_existing=self._preserve_existing_columns,
                match_by_name=bool(self.override_columns),
            )

            schema = FolderSchema(many=True)
            try:
                loaded_folders = schema.load(folders)
                validate_folders(loaded_folders, valid_uuids)
                update.properties["folders"] = schema.dump(loaded_folders)
            except ValidationError as ex:
                exceptions.append(ex)

    def _validate_date_formats(
        self, update: _DatasetUpdate, exceptions: list[ValidationError]
    ) -> None:
        """
        Check column date formats against the dataset's database.

        The request schema has no database, so it accepts any well-formed
        ``python_date_format``; a non-ISO one is only valid on a string column
        whose engine parses it. The database is the one this update moves the
        dataset to, if any. A request without ``columns`` keeps the stored
        ones, which then move with it and are checked too; a ``columns`` list
        replaces them.
        """
        model = update.model
        new_database = update.properties.get("database")
        has_columns = "columns" in update.properties
        if not has_columns and new_database is None:
            return
        if name := find_invalid_date_format_column(
            model,
            update.properties.get("columns") or [],
            new_database or model.database,
            include_stored=not has_columns,
            match_by_id=not self.override_columns,
        ):
            exceptions.append(DatasetColumnDateFormatValidationError(name))

    def _validate_columns(
        self, columns: list[dict[str, Any]], exceptions: list[ValidationError]
    ) -> None:
        # Validate duplicates on data
        if self._get_duplicates(columns, "column_name"):
            exceptions.append(DatasetColumnsDuplicateValidationError())
        else:
            # validate invalid id's
            columns_ids: list[int] = [
                column["id"] for column in columns if "id" in column
            ]
            if not DatasetDAO.validate_columns_exist(self._model_id, columns_ids):
                exceptions.append(DatasetColumnNotFoundValidationError())

            # validate new column names uniqueness
            if not self.override_columns:
                columns_names: list[str] = [
                    column["column_name"] for column in columns if "id" not in column
                ]
                if not DatasetDAO.validate_columns_uniqueness(
                    self._model_id, columns_names
                ):
                    exceptions.append(DatasetColumnsExistsValidationError())

    def _validate_metrics(
        self, metrics: list[dict[str, Any]], exceptions: list[ValidationError]
    ) -> None:
        if self._get_duplicates(metrics, "metric_name"):
            exceptions.append(DatasetMetricsDuplicateValidationError())
        else:
            # validate invalid id's
            metrics_ids: list[int] = [
                metric["id"] for metric in metrics if "id" in metric
            ]
            if not DatasetDAO.validate_metrics_exist(self._model_id, metrics_ids):
                exceptions.append(DatasetMetricsNotFoundValidationError())
            # validate new metric names uniqueness
            metric_names: list[str] = [
                metric["metric_name"] for metric in metrics if "id" not in metric
            ]
            if not DatasetDAO.validate_metrics_uniqueness(self._model_id, metric_names):
                exceptions.append(DatasetMetricsExistsValidationError())

    def _validate_expressions(
        self,
        update: _DatasetUpdate,
        items: list[dict[str, Any]],
        label: str,
        exceptions: list[ValidationError],
    ) -> None:
        """
        Run each item's SQL expression through the parser-based validator that
        already governs adhoc expressions, so stored column and metric
        expressions cannot smuggle sub-queries, set operations, or
        multi-statement SQL into chart queries.
        """
        # `_validate_dataset_source` runs first and rebinds
        # `update.properties["database"]` from the request's `database_id`
        # to the resolved `Database` model when the user is repointing the
        # dataset; otherwise the key is absent and we fall back to the
        # currently-bound database on the model.
        database = update.properties.get("database") or update.model.database
        catalog = update.properties.get("catalog", update.model.catalog)
        schema = update.properties.get("schema", update.model.schema)

        for idx, item in enumerate(items):
            expression = item.get("expression")
            if not expression:
                continue
            try:
                validate_stored_expression(database, catalog, schema, expression)
            except (SupersetSecurityException, QueryClauseValidationException) as ex:
                message = (
                    ex.error.message
                    if isinstance(ex, SupersetSecurityException)
                    else ex.message
                )
                exceptions.append(
                    ValidationError(
                        [message],
                        field_name=f"{label}.{idx}.expression",
                    )
                )

    def _validate_partition_mapping(
        self, update: _DatasetUpdate, exceptions: list[ValidationError]
    ) -> None:
        """
        Validate the dataset's partition filter mapping.

        Only the blocking (Tier 1) issues become validation errors. Tier 2
        issues -- an unparseable transform, a transform missing `:value` --
        deliberately let the save through and leave the mapping inactive, per
        the PRD, so a half-written transform doesn't cost the owner the rest of
        their edits. They are surfaced by the editor, not by rejecting the PUT.

        The transform is authored by a dataset owner, the same principal and
        trust level as a calculated-column expression, so it also goes through
        `validate_stored_expression` -- the parser gate that already governs
        stored expressions. That gate only applies to a transform that parses:
        it rejects an unparseable expression outright, which would turn a Tier-2
        issue into a blocking one and undo the paragraph above. Skipping it
        there costs nothing -- an unparseable transform is never emitted into a
        query -- and it is not a hole for templating, because Jinja in a
        transform is already a Tier-1 blocking issue of its own.

        Not gated on the feature flag. Reading a mapping is, but storing one is
        not: with this check skipped while the flag was off, a PUT could store a
        reference to a column the dataset does not have, or a transform no
        flag-on save would accept, and nothing complained until the flag went on.

        The engine gate (`supports_partition_filter_mapping`) does narrow it,
        but only for the column references. On an engine without the
        capability the editor hides every mapping control and the query path
        ignores the mapping, so a stored mapping whose partition column a sync
        removed would otherwise reject every later save with nothing the owner
        can edit to clear it. The transform is still held to the safety checks
        and the stored-expression gate: the engine is a property of the
        database connection, which can change under the dataset without a
        dataset save, and a transform let through here would then be live
        without ever having been vetted.

        And only what *this request* gets wrong is refused. A problem the stored
        mapping already has -- written before this check, or by a path that
        never ran it -- is not the request's doing, and refusing the request
        over it made every later save fail, including a description-only one
        that says nothing about the mapping and gives the owner no field to fix.
        That is also what keeps the ungated check harmless on a deployment that
        never turns the flag on: an editor that echoes the stored mapping back
        unchanged never trips it.
        """

        # Before anything below reads the names: a rename the mapping has not
        # followed reads as a reference to a column that is gone.
        update.properties = follow_partition_column_renames(
            update.model, update.properties
        )

        columns = update.properties.get("columns")
        column_names = (
            {column["column_name"] for column in columns}
            if columns is not None
            else {column.column_name for column in update.model.columns}
        )

        partition_column = update.properties.get(
            "partition_column", update.model.partition_column
        )
        partition_mapped_column = update.properties.get(
            "partition_mapped_column", update.model.partition_mapped_column
        )
        main_dttm_col = update.properties.get(
            "main_dttm_col", update.model.main_dttm_col
        )
        if not partition_column:
            return

        # A column payload drops every column it omits, and `update_columns`
        # then runs `DatasetDAO.clear_dangling_partition_mapping` to drop a
        # mapping whose columns went with them -- but that happens later, during
        # `run()`. Validate the state that cleanup leaves behind, or a metadata
        # sync that legitimately removes the mapped column is rejected before
        # the cleanup meant to handle it ever runs, which is exactly the
        # orphaned case the cleanup exists for.
        #
        # Only a *stored* reference is forgiven. Asking in this very request to
        # map onto a column the same request does not define is a mistake worth
        # reporting, not something to quietly clean up.
        if columns is not None:
            if (
                "partition_column" not in update.properties
                and partition_column not in column_names
            ):
                return
            if (
                "partition_mapped_column" not in update.properties
                and partition_mapped_column
                and partition_mapped_column not in column_names
            ):
                partition_mapped_column = None

        database = update.properties.get("database") or update.model.database
        catalog = update.properties.get("catalog", update.model.catalog)
        schema = update.properties.get("schema", update.model.schema)

        effective_mapped_column = partition_mapped_column or main_dttm_col
        transform = self._effective_column_attribute(
            update, columns, effective_mapped_column, "partition_value_transform"
        )

        unchanged_fields = self._unchanged_mapping_fields(
            update,
            self._mapping_inputs(
                update,
                columns,
                partition_column,
                partition_mapped_column,
                effective_mapped_column,
                transform,
                database.backend,
            ),
        )
        issues = (
            validate_partition_mapping(
                column_names=column_names,
                partition_column=partition_column,
                partition_mapped_column=partition_mapped_column,
                main_dttm_col=main_dttm_col,
                transform=transform,
                engine=database.backend,
                partition_expression=self._effective_column_attribute(
                    update, columns, partition_column, "expression"
                ),
            )
            if database.db_engine_spec.supports_partition_filter_mapping
            else validate_transform(transform, database.backend)
        )
        for issue in issues:
            if issue.blocking and issue.field not in unchanged_fields:
                exceptions.append(
                    ValidationError(str(issue.message), field_name=issue.field)
                )

        # Everything except a transform that is not SQL yet. A half-typed
        # transform is a Tier-2 issue above -- the mapping saves and stays
        # inactive -- and this gate fails closed on anything that does not
        # parse, so asking it would refuse the save mid-keystroke. Narrower
        # than "parses as a single expression": a set-operation or a
        # multi-statement transform fails that too, and has to reach this gate.
        if (
            transform
            and not self._is_stored_transform(
                update, transform, columns, effective_mapped_column, database
            )
            and not is_unfinished(transform, database.backend)
        ):
            # `stored_expression_error` rather than `validate_stored_expression`
            # alone, which it already includes: it is the gate preview, import
            # and the legacy save path all use, and running a narrower one here
            # left a normal PUT the only door into this field that skipped the
            # function denylist. A transform stored through that door is spliced
            # into the probe as SQL and run by the engine, so it has to clear
            # the same bar everywhere.
            if reason := stored_expression_error(database, catalog, schema, transform):
                exceptions.append(
                    ValidationError(reason, field_name="partition_value_transform")
                )

    def _mapping_inputs(  # pylint: disable=too-many-arguments
        self,
        update: _DatasetUpdate,
        columns: list[dict[str, Any]] | None,
        partition_column: str | None,
        partition_mapped_column: str | None,
        transform_column: str | None,
        transform: str | None,
        engine: str,
    ) -> dict[str, tuple[Any, ...]]:
        """
        What each mapping field's blocking issues are about, keyed by field.

        A column is identified by id rather than by name, so a column renamed in
        place is still the same column; one with no id (new in this request) or
        not on the dataset at all is identified by its name. `columns` is the
        request's column payload, or `None` to read the stored columns.

        Each key holds everything its field's checks read: the partition
        column's expression (a templated one is refused), and the column the
        transform sits on as well as its text, so the same text moved to another
        column is not mistaken for the stored transform.
        """
        model = update.model
        stored_expressions = {column.id: column.expression for column in model.columns}
        if columns is None:
            ids_by_name = {column.column_name: column.id for column in model.columns}
            expressions = {
                column.column_name: column.expression for column in model.columns
            }
        else:
            named = [column for column in columns if column.get("column_name")]
            ids_by_name = {column["column_name"]: column.get("id") for column in named}
            # A column the payload names by id but sends without an expression
            # keeps the stored one.
            expressions = {
                column["column_name"]: column["expression"]
                if "expression" in column
                else stored_expressions.get(column.get("id"))
                for column in named
            }

        def identity(name: str | None) -> Any:
            if not name:
                return None
            column_id = ids_by_name.get(name)
            return column_id if column_id is not None else ("name", name)

        return {
            "partition_column": (
                identity(partition_column),
                identity(partition_mapped_column),
                expressions.get(partition_column) if partition_column else None,
            ),
            "partition_mapped_column": (identity(partition_mapped_column),),
            "partition_value_transform": (
                identity(transform_column),
                transform,
                engine,
            ),
        }

    def _unchanged_mapping_fields(
        self, update: _DatasetUpdate, requested: dict[str, tuple[Any, ...]]
    ) -> set[str]:
        """
        The mapping fields whose blocking issues `_validate_partition_mapping`
        forgives: those whose inputs the request leaves as stored.

        Such an issue was not introduced by the request -- the stored mapping
        has it too -- so refusing the request over it would only make the
        dataset unsaveable. Comparing the inputs rather than the rendered
        message keeps a followed rename from reading as a new problem, and keeps
        a different invalid input that happens to render the same message from
        reading as the stored one.
        """
        model = update.model
        if not model.partition_column:
            return set()
        stored_transform_column = model.partition_mapped_column or model.main_dttm_col
        stored = self._mapping_inputs(
            update,
            None,
            model.partition_column,
            model.partition_mapped_column,
            stored_transform_column,
            self._effective_column_attribute(
                update, None, stored_transform_column, "partition_value_transform"
            ),
            model.database.backend,
        )
        return {field for field, inputs in requested.items() if stored[field] == inputs}

    def _is_stored_transform(
        self,
        update: _DatasetUpdate,
        transform: str,
        columns: list[dict[str, Any]] | None,
        mapped_column: str | None,
        database: Database,
    ) -> bool:
        """
        Whether `transform` is the stored one, on the same column, against the
        same source.

        The expression gate depends on where the transform runs as well as on
        its text, so moving the dataset re-asks it even for an unchanged
        transform. So does moving the mapping: the same text parked on a
        different column is a transform this request introduces. The column is
        matched by id, so a rename the mapping followed is still the same one.

        Whether the source moved is read from the request as sent (see
        `_moves_location`): by now catalog normalization may have written the
        database's default catalog into it, which is not a move.
        """
        model = update.model
        stored_name = model.partition_mapped_column or model.main_dttm_col
        stored_ids = {
            column.id for column in model.columns if column.column_name == stored_name
        }
        if columns is None:
            requested_ids = {
                column.id
                for column in model.columns
                if column.column_name == mapped_column
            }
        else:
            requested_ids = {
                column["id"]
                for column in columns
                if column.get("column_name") == mapped_column and "id" in column
            }
        return (
            bool(stored_ids)
            and requested_ids == stored_ids
            and transform
            == self._effective_column_attribute(
                update, None, stored_name, "partition_value_transform"
            )
            and not (
                update.location_changed
                if update.location_changed is not None
                else self._moves_location(update, database.id != model.database_id)
            )
        )

    def _effective_column_attribute(
        self,
        update: _DatasetUpdate,
        columns: list[dict[str, Any]] | None,
        column_name: str | None,
        attribute: str,
    ) -> str | None:
        """
        One attribute of a named column, as this request will leave it.

        Reads from the payload when the request carries columns, and from the
        persisted model otherwise -- a PUT that changes only `partition_column`
        still has to be validated against the transform already stored, and
        against the expression of the column it now names.

        An entry that omits the attribute keeps whatever the row it writes to
        already holds: `DatasetDAO.update_columns` only sets the keys it is given.
        Which row that is depends on the write. `_upsert_columns` goes by `id`
        and treats an entry without one as new; `_override_columns` goes by
        `column_name` and ignores the `id`. An explicit `None` is a clear.
        """
        if not column_name:
            return None
        model = update.model
        stored_key, stored_value = "column_name", column_name
        if columns is not None:
            entry = next(
                (col for col in columns if col.get("column_name") == column_name),
                None,
            )
            if entry is None:
                return None
            if attribute in entry:
                return entry[attribute]
            if not self.override_columns:
                if "id" not in entry:
                    return None
                stored_key, stored_value = "id", entry["id"]
        for existing in model.columns:
            if getattr(existing, stored_key) == stored_value:
                return getattr(existing, attribute)
        return None

    def _validate_fetch_values_predicate(
        self,
        update: _DatasetUpdate,
        predicate: str,
        exceptions: list[ValidationError],
    ) -> None:
        """
        Validate ``fetch_values_predicate`` with the same parser-based
        validator used for stored column and metric expressions.
        """
        database = update.properties.get("database") or update.model.database
        catalog = update.properties.get("catalog", update.model.catalog)
        schema = update.properties.get("schema", update.model.schema)
        try:
            validate_stored_expression(database, catalog, schema, predicate)
        except (SupersetSecurityException, QueryClauseValidationException) as ex:
            message = (
                ex.error.message
                if isinstance(ex, SupersetSecurityException)
                else ex.message
            )
            exceptions.append(
                ValidationError(
                    [message],
                    field_name="fetch_values_predicate",
                )
            )

    def _validate_default_time_filter(
        self, update: _DatasetUpdate, exceptions: list[ValidationError]
    ) -> None:
        """
        Validate a new or changed ``extra.default_time_filter``. An unchanged value
        is not checked again, so it never blocks an unrelated edit.
        """
        if "extra" not in update.properties:
            return
        model = update.model
        time_range = get_default_time_filter(update.properties["extra"])
        if time_range and time_range != get_default_time_filter(model.extra):
            try:
                validate_default_time_filter(time_range)
            except ValidationError as ex:
                exceptions.append(ex)

    @staticmethod
    def _get_duplicates(data: list[dict[str, Any]], key: str) -> list[str]:
        duplicates = [
            name
            for name, count in Counter([item[key] for item in data]).items()
            if count > 1
        ]
        return duplicates


def validate_folders(  # noqa: C901
    folders: list[FolderSchema],
    valid_uuids: set[UUID],
) -> None:
    """
    Additional folder validation.

    The marshmallow schema will validate the folder structure, but we still need to
    check that UUIDs are valid, names are unique and not reserved, and that there are
    no cycles.
    """
    if not is_feature_enabled("DATASET_FOLDERS"):
        raise ValidationError("Dataset folders are not enabled")

    queue: deque[tuple[FolderSchema, tuple[UUID, ...]]] = deque(
        (folder, ()) for folder in folders
    )
    seen_uuids: set[UUID] = set()
    seen_fqns: set[tuple[UUID | str, ...]] = set()  # fully qualified folder names
    while queue:
        obj, path = queue.popleft()
        uuid, name = obj["uuid"], obj.get("name")

        if uuid in path:
            raise ValidationError(f"Cycle detected: {uuid} appears in its ancestry")

        if uuid in seen_uuids:
            raise ValidationError(f"Duplicate UUID in folder structure: {uuid}")
        seen_uuids.add(uuid)

        # folders can have duplicate name as long as they're not siblings
        if name:
            fqn = (*path, name)
            if fqn in seen_fqns:
                raise ValidationError(f"Duplicate folder name: {name}")
            seen_fqns.add(fqn)

            # Allow default folders (by UUID) to use reserved names
            if (
                name.lower() in {"metrics", "columns"}
                and str(uuid) not in DEFAULT_FOLDER_UUIDS
            ):
                raise ValidationError(f"Folder cannot have name '{name}'")

        # check if metric/column UUID exists (skip default folders)
        elif (
            not name
            and uuid not in valid_uuids
            and str(uuid) not in DEFAULT_FOLDER_UUIDS
        ):
            raise ValidationError(f"Invalid UUID: {uuid}")

        # traverse children
        if children := obj.get("children"):
            child_path = (*path, uuid)
            queue.extend((folder, child_path) for folder in children)
