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
import logging
from typing import Any, Optional

from marshmallow import Schema
from sqlalchemy.exc import MultipleResultsFound

from superset import db
from superset.charts.schemas import ImportV1ChartSchema
from superset.commands.chart.importers.v1 import ImportChartsCommand
from superset.commands.chart.importers.v1.utils import import_chart
from superset.commands.dashboard.importers.v1 import ImportDashboardsCommand
from superset.commands.dashboard.importers.v1.utils import (
    find_chart_uuids,
    fit_imported_dashboard_defaults,
    import_dashboard,
    update_id_refs,
)
from superset.commands.database.importers.v1 import ImportDatabasesCommand
from superset.commands.database.importers.v1.utils import import_database
from superset.commands.dataset.importers.v1 import ImportDatasetsCommand
from superset.commands.dataset.importers.v1.utils import import_dataset
from superset.commands.exceptions import CommandException
from superset.commands.importers.v1 import ImportModelsCommand
from superset.commands.importers.v1.data_loads import deferred_data_loads
from superset.commands.importers.v1.utils import (
    safe_insert_dashboard_chart_relationships,
)
from superset.commands.utils import update_chart_config_dataset
from superset.daos.base import BaseDAO
from superset.dashboards.schemas import ImportV1DashboardSchema
from superset.databases.schemas import ImportV1DatabaseSchema
from superset.datasets.schemas import ImportV1DatasetSchema
from superset.exceptions import QueryClauseValidationException
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.semantic_layers.import_export import (
    dashboard_targets,
    SemanticReferenceError,
)
from superset.sql.parse import transpile_to_dialect
from superset.subjects.utils import get_default_viewers_for_current_user
from superset.utils.core import get_example_default_schema
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)


def transpile_virtual_dataset_sql(config: dict[str, Any], database_id: int) -> None:
    """
    Transpile virtual dataset SQL to the target database dialect.

    This ensures that virtual datasets exported from one database type
    (e.g., PostgreSQL) can be loaded into a different database type
    (e.g., MySQL, DuckDB, SQLite).

    Args:
        config: Dataset configuration dict (modified in place)
        database_id: ID of the target database
    """
    sql = config.get("sql")
    if not sql:
        return

    database = db.session.get(Database, database_id)
    if not database:
        logger.warning("Database %s not found, skipping SQL transpilation", database_id)
        return

    target_engine = database.db_engine_spec.engine
    source_engine = config.get("source_db_engine")
    # Legacy bundles used "sybase" for both SQL Anywhere and ASE. Keep SQL
    # untouched on either target, and use generic semantics for other targets.
    if source_engine == "sybase":
        source_engine = (
            target_engine if target_engine in {"sybase", "sybase_sqlany"} else None
        )
    elif source_engine == "sybase_ase":
        source_engine = "sybase"
    if target_engine == source_engine:
        logger.info("Source and target dialects are identical, skipping transpilation")
        return

    try:
        transpiled_sql = transpile_to_dialect(sql, target_engine, source_engine)
        if transpiled_sql != sql:
            logger.info(
                "Transpiled virtual dataset SQL for '%s' from %s to %s dialect",
                config.get("table_name", "unknown"),
                source_engine or "generic",
                target_engine,
            )
            config["sql"] = transpiled_sql
    except QueryClauseValidationException as ex:
        logger.warning(
            "Could not transpile SQL for dataset '%s' from %s to %s: %s. "
            "Using original SQL which may not be compatible.",
            config.get("table_name", "unknown"),
            source_engine or "generic",
            target_engine,
            ex,
        )


class ImportExamplesCommand(ImportModelsCommand):
    """Import examples"""

    dao = BaseDAO
    model_name = "model"
    schemas: dict[str, Schema] = {
        "charts/": ImportV1ChartSchema(),
        "dashboards/": ImportV1DashboardSchema(),
        "datasets/": ImportV1DatasetSchema(),
        "databases/": ImportV1DatabaseSchema(),
    }
    import_error = CommandException

    def __init__(self, contents: dict[str, str], *args: Any, **kwargs: Any):
        super().__init__(contents, *args, **kwargs)
        self.force_data = kwargs.get("force_data", False)

    @transaction()
    def run(self) -> None:
        configs, warnings = self._configs_from_validate()
        self.warnings = warnings

        try:
            with deferred_data_loads():
                self._import(
                    configs,
                    self.overwrite,
                    force_data=self.force_data,
                )
        except SemanticReferenceError:
            raise
        except Exception as ex:
            raise self.import_error() from ex

    @classmethod
    def _get_uuids(cls) -> set[str]:
        # pylint: disable=protected-access
        return (
            ImportDatabasesCommand._get_uuids()
            | ImportDatasetsCommand._get_uuids()
            | ImportChartsCommand._get_uuids()
            | ImportDashboardsCommand._get_uuids()
        )

    @staticmethod
    def _import(  # pylint: disable=too-many-locals, too-many-branches  # noqa: C901
        configs: dict[str, Any],
        overwrite: bool = False,
        contents: Optional[dict[str, Any]] = None,
        force_data: bool = False,
    ) -> None:
        for path, config in configs.items():
            if (path.startswith("charts/") and "datasource_ref" in config) or (
                path.startswith("dashboards/")
                and any(
                    "datasourceRef" in target
                    or target.get("datasourceType") == "semantic_view"
                    for target in dashboard_targets(config.get("metadata") or {})
                )
            ):
                raise SemanticReferenceError(
                    "Semantic references are not supported by the examples loader; "
                    "use the chart, dashboard or assets importer."
                )
        # import databases
        database_ids: dict[str, int] = {}
        for file_name, config in configs.items():
            if file_name.startswith("databases/"):
                database = import_database(
                    config,
                    overwrite=overwrite,
                    ignore_permissions=True,
                )
                database_ids[str(database.uuid)] = database.id

        # import datasets
        dataset_info: dict[str, dict[str, Any]] = {}
        for file_name, config in configs.items():
            if file_name.startswith("datasets/"):
                # Some examples ship a dataset config for a table that another
                # example already defines (same uuid, re-exported under a
                # different folder). Import each uuid once per run --
                # reimporting it just repeats the same column/metric sync
                # against an identical config.
                if config["uuid"] in dataset_info:
                    continue

                # find the ID of the corresponding database
                if config["database_uuid"] not in database_ids:
                    raise Exception(  # pylint: disable=broad-exception-raised
                        f"Database UUID {config['database_uuid']} not found. "
                        "Please ensure the database config is present."
                    )
                config["database_id"] = database_ids[config["database_uuid"]]

                # set schema
                if config["schema"] is None:
                    config["schema"] = get_example_default_schema()

                # transpile virtual dataset SQL to target database dialect
                transpile_virtual_dataset_sql(config, config["database_id"])

                try:
                    dataset = import_dataset(
                        config,
                        overwrite=overwrite,
                        force_data=force_data,
                        ignore_permissions=True,
                    )
                except MultipleResultsFound:
                    # Multiple results can be found for datasets. There was a bug in
                    # load-examples that resulted in datasets being loaded with a NULL
                    # schema. Users could then add a new dataset with the same name in
                    # the correct schema, resulting in duplicates, since the uniqueness
                    # constraint was not enforced correctly in the application logic.
                    # See https://github.com/apache/superset/issues/16051.
                    continue

                dataset_info[str(dataset.uuid)] = {
                    "datasource_id": dataset.id,
                    "datasource_type": "table",
                    "datasource_name": dataset.table_name,
                }

        # Resolve the creator's default viewers once for the whole bundle
        # rather than once per chart/dashboard (a membership query each).
        default_viewers = get_default_viewers_for_current_user()

        # import charts
        chart_ids: dict[str, int] = {}
        for file_name, config in configs.items():
            if (
                file_name.startswith("charts/")
                and config["dataset_uuid"] in dataset_info
            ):
                # update datasource id, type, and name, and the references to
                # them kept in params and query_context
                config = update_chart_config_dataset(
                    config, dataset_info[config["dataset_uuid"]]
                )
                chart = import_chart(
                    config,
                    overwrite=overwrite,
                    ignore_permissions=True,
                    default_viewers=default_viewers,
                )
                chart_ids[str(chart.uuid)] = chart.id

        # import dashboards
        dashboard_chart_ids: list[tuple[int, int]] = []
        clamped_dashboards: list[Dashboard] = []
        for file_name, config in configs.items():
            if file_name.startswith("dashboards/"):
                try:
                    config = update_id_refs(config, chart_ids, dataset_info)
                except KeyError:
                    continue

                dashboard, clamped = import_dashboard(
                    config,
                    overwrite=overwrite,
                    ignore_permissions=True,
                    default_viewers=default_viewers,
                )
                dashboard.published = True
                if clamped:
                    clamped_dashboards.append(dashboard)

                for uuid in find_chart_uuids(config["position"]):
                    # skip charts that weren't part of this import
                    if uuid not in chart_ids:
                        continue
                    dashboard_chart_ids.append((dashboard.id, chart_ids[uuid]))

        # set ref in the dashboard_slices table
        safe_insert_dashboard_chart_relationships(dashboard_chart_ids)
        for dashboard in clamped_dashboards:
            db.session.expire(dashboard, ["slices"])
            fit_imported_dashboard_defaults(dashboard)
