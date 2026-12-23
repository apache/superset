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

from typing import Any

from marshmallow import Schema
from sqlalchemy.orm import Session  # noqa: F401

from superset import db
from superset.commands.database.exceptions import DatabaseImportError
from superset.commands.database.importers.v1.utils import import_database
from superset.commands.dataset.importers.v1.utils import import_dataset
from superset.commands.importers.v1 import ImportModelsCommand
from superset.commands.importers.v1.data_loads import deferred_data_loads
from superset.commands.importers.v1.errors import import_error_context
from superset.daos.database import DatabaseDAO
from superset.databases.schemas import ImportV1DatabaseSchema
from superset.datasets.schemas import ImportV1DatasetSchema
from superset.utils.decorators import transaction


class ImportDatabasesCommand(ImportModelsCommand):
    """Import databases"""

    dao = DatabaseDAO
    model_name = "database"
    prefix = "databases/"
    schemas: dict[str, Schema] = {
        "databases/": ImportV1DatabaseSchema(),
        "datasets/": ImportV1DatasetSchema(),
    }
    import_error = DatabaseImportError

    @transaction()
    def run(self) -> None:
        """
        Run the import like ``ImportModelsCommand.run``, with a bundle-level
        error context around the import step and its deferred data loads.

        Data loads deferred by the per-file imports run when the
        ``deferred_data_loads`` block exits, after the per-file error contexts
        have closed. A failed load is reported against the bundle. Errors
        already reported per file pass through unchanged.
        """
        self.validate()

        # Method-scoped import and action kind, as in ``ImportModelsCommand.run``.
        from superset.versioning.changes import ACTION_KIND_IMPORT, ACTION_KIND_KEY

        db.session.info[ACTION_KIND_KEY] = ACTION_KIND_IMPORT

        with import_error_context("database bundle"), deferred_data_loads():
            self._import(self._configs, self.overwrite, self.contents)

    @staticmethod
    def _import(
        configs: dict[str, Any],
        overwrite: bool = False,
        contents: dict[str, Any] | None = None,
    ) -> None:
        # first import databases
        database_ids: dict[str, int] = {}
        database_configs: dict[str, dict[str, Any]] = {}
        for file_name, config in configs.items():
            if file_name.startswith("databases/"):
                # Keep engine metadata after import_database consumes the config.
                database_config = config.copy()
                # An overwrite replaces the existing connection's name and URI.
                with import_error_context(
                    file_name, database_config, use_existing=not overwrite
                ):
                    database = import_database(config, overwrite=overwrite)
                database_ids[str(database.uuid)] = database.id
                database_configs[str(database.uuid)] = database_config

        # import related datasets
        for file_name, config in configs.items():
            if (
                file_name.startswith("datasets/")
                and config["database_uuid"] in database_ids
            ):
                config["database_id"] = database_ids[config["database_uuid"]]
                # overwrite=False prevents deleting any non-imported columns/metrics
                with import_error_context(
                    file_name, database_configs[config["database_uuid"]]
                ):
                    import_dataset(config, overwrite=False)
