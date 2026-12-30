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
from typing import Any, cast

from sqlalchemy.orm import lazyload, load_only

from superset.commands.base import BaseCommand
from superset.commands.database.exceptions import (
    DatabaseNotFoundError,
    DatabaseSchemaNotFoundError,
    DatabaseTablesUnexpectedError,
)
from superset.connectors.sqla.models import SqlaTable
from superset.daos.database import DatabaseDAO
from superset.exceptions import SupersetException
from superset.extensions import db, security_manager
from superset.models.core import Database
from superset.utils.core import DatasourceName

logger = logging.getLogger(__name__)


class TablesDatabaseCommand(BaseCommand):
    def __init__(
        self,
        db_id: int,
        catalog_name: str | None,
        schema_name: str | None,
        force: bool,
    ):
        self._db_id = db_id
        self._catalog_name = catalog_name
        self._schema_name = schema_name
        self._force = force

    def run(self) -> dict[str, Any]:
        model, catalog_name, schema_name = self._load_and_resolve()
        try:
            tables = sorted(
                # get_all_table_names_in_schema may return raw (unserialized) cached
                # results, so we wrap them as DatasourceName objects here instead of
                # directly in the method to ensure consistency.
                DatasourceName(*datasource_name)
                for datasource_name in model.get_all_table_names_in_schema(
                    catalog=catalog_name,
                    schema=schema_name,
                    force=self._force,
                    cache=model.table_cache_enabled,
                    cache_timeout=model.table_cache_timeout,
                )
            )

            views = sorted(
                # get_all_view_names_in_schema may return raw (unserialized) cached
                # results, so we wrap them as DatasourceName objects here instead of
                # directly in the method to ensure consistency.
                DatasourceName(*datasource_name)
                for datasource_name in model.get_all_view_names_in_schema(
                    catalog=catalog_name,
                    schema=schema_name,
                    force=self._force,
                    cache=model.table_cache_enabled,
                    cache_timeout=model.table_cache_timeout,
                )
            )

            # Get materialized views if the database supports them
            materialized_views = sorted(
                DatasourceName(table.table, table.schema, table.catalog)
                for table in (
                    model.get_all_materialized_view_names_in_schema(
                        catalog=catalog_name,
                        schema=schema_name,
                        force=self._force,
                        cache=model.table_cache_enabled,
                        cache_timeout=model.table_cache_timeout,
                    )
                )
            )

            # Filter all three lists in one pass: each call resolves the user's
            # database, catalog, schema and datasource grants afresh, so doing it
            # per list ran the same permission queries three times.
            accessible = set(
                security_manager.get_datasources_accessible_by_user(
                    database=model,
                    catalog=catalog_name,
                    schema=schema_name,
                    datasource_names=[*tables, *views, *materialized_views],
                )
            )
            tables = [table for table in tables if table in accessible]
            views = [view for view in views if view in accessible]
            materialized_views = [mv for mv in materialized_views if mv in accessible]

            # SqlaTable.name is schema-qualified when a schema is set, while
            # DatasourceName.table is the unqualified table name, so key the
            # lookup by table_name (the query already filters by schema).
            extra_dict_by_name = {
                table.table_name: table.extra_dict
                for table in (
                    db.session.query(SqlaTable)
                    .filter(
                        SqlaTable.database_id == model.id,
                        SqlaTable.catalog == catalog_name,
                        SqlaTable.schema == schema_name,
                    )
                    .options(
                        load_only(
                            SqlaTable.catalog,
                            SqlaTable.schema,
                            SqlaTable.table_name,
                            SqlaTable.extra,
                        ),
                        lazyload(SqlaTable.columns),
                        lazyload(SqlaTable.metrics),
                    )
                ).all()
            }

            options = sorted(
                [
                    {
                        "value": table.table,
                        "type": "table",
                        "extra": extra_dict_by_name.get(table.table, None),
                    }
                    for table in tables
                ]
                + [
                    {
                        "value": view.table,
                        "type": "view",
                    }
                    for view in views
                ]
                + [
                    {
                        "value": mv.table,
                        "type": "materialized_view",
                    }
                    for mv in materialized_views
                ],
                key=lambda item: (item["value"].casefold(), item["value"].swapcase()),
            )

            payload = {
                "count": len(tables) + len(views) + len(materialized_views),
                "result": options,
            }
            return payload
        except SupersetException:
            raise
        except Exception as ex:
            raise DatabaseTablesUnexpectedError(str(ex)) from ex

    def validate(self) -> None:
        self._load_and_resolve()

    def _load_and_resolve(self) -> tuple[Database, str | None, str | None]:
        model = cast(Database, DatabaseDAO.find_by_id(self._db_id))
        if not model:
            raise DatabaseNotFoundError()

        catalog_name = self._catalog_name or model.get_default_catalog()
        schema_name = self._schema_name
        if not model.db_engine_spec.supports_schemas:
            schema_name = None

        if schema_name:
            self._validate_schema(model, catalog_name, schema_name)
        return model, catalog_name, schema_name

    def _validate_schema(
        self, model: Database, catalog_name: str | None, schema_name: str
    ) -> None:
        """
        Accept only a schema that the schemas endpoint would list for this user.

        The schema has to exist in the database and be accessible to the user,
        otherwise ``DatabaseSchemaNotFoundError`` is raised before any table or
        view lookup is run.
        """
        try:
            schemas = model.get_all_schema_names(
                catalog=catalog_name,
                cache=model.schema_cache_enabled,
                cache_timeout=model.schema_cache_timeout or None,
                force=self._force,
            )
            accessible = schema_name in schemas and bool(
                security_manager.get_schemas_accessible_by_user(
                    model,
                    catalog_name,
                    {schema_name},
                )
            )
        except SupersetException:
            raise
        except Exception as ex:
            raise DatabaseTablesUnexpectedError(str(ex)) from ex

        if not accessible:
            raise DatabaseSchemaNotFoundError()
