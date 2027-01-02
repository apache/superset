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
from collections.abc import Iterable
from functools import partial

from flask import current_app as app, g

from superset import security_manager
from superset.commands.base import BaseCommand
from superset.commands.database.exceptions import (
    DatabaseConnectionFailedError,
    DatabaseConnectionSyncPermissionsError,
    DatabaseNotFoundError,
    MissingOAuth2TokenError,
    UserNotFoundInSessionError,
)
from superset.commands.database.ssh_tunnel.exceptions import (
    SSHTunnelDatabasePortError,
    SSHTunnelHostKeyVerificationError,
    SSHTunnelingNotEnabledError,
)
from superset.commands.database.utils import (
    add_pvm,
    ping,
    rename_permission_view_menu,
)
from superset.connectors.sqla.models import SqlaTable
from superset.daos.database import DatabaseDAO
from superset.daos.dataset import DatasetDAO
from superset.db_engine_specs.base import GenericDBException
from superset.exceptions import OAuth2RedirectError
from superset.extensions import celery_app, db
from superset.models.core import Database
from superset.models.helpers import skip_visibility_filter
from superset.models.slice import Slice
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class SyncPermissionsCommand(BaseCommand):
    """
    Command to sync database permissions.

    This command can be called either via its dedicated endpoint, or as part of
    another command. If async mode is enabled, the command is executed through
    a celery task, otherwise it's executed synchronously.
    """

    def __init__(
        self,
        model_id: int,
        username: str | None,
        old_db_connection_name: str | None = None,
        db_connection: Database | None = None,
    ):
        """
        Constructor method.
        """
        self.db_connection_id = model_id
        self.username = username
        self._old_db_connection_name: str | None = old_db_connection_name
        self._db_connection: Database | None = db_connection

        self.async_mode: bool = app.config["SYNC_DB_PERMISSIONS_IN_ASYNC_MODE"]

    @property
    def db_connection(self) -> Database:
        if self._db_connection is None:
            self._db_connection = DatabaseDAO.find_by_id(self.db_connection_id)
        if not self._db_connection:
            raise DatabaseNotFoundError()
        return self._db_connection

    @property
    def old_db_connection_name(self) -> str:
        return (
            self._old_db_connection_name
            if self._old_db_connection_name is not None
            else self.db_connection.database_name
        )

    def validate(self) -> None:
        self._validate_and_resolve_user()

    def _validate_and_resolve_user(self) -> int:
        # Resolve the connection first (raising DatabaseNotFoundError when it is
        # missing) so its precedence over the user check is preserved. Resolve
        # into a local rather than through the ``db_connection`` property: the
        # property caches the loaded model on ``self``, which would make
        # validate() mutate state on the endpoint path (built without an
        # injected connection).
        db_connection = self._db_connection or DatabaseDAO.find_by_id(
            self.db_connection_id
        )
        if not db_connection:
            raise DatabaseNotFoundError()

        # Need user info to impersonate for OAuth2 connections. The id is
        # resolved here, at validation/enqueue time, so that an async run of
        # this command binds to whoever held the username right now, rather
        # than re-resolving the (mutable) username at execution time.
        user_id = self._resolve_user_id()

        try:
            with db_connection.get_sqla_engine() as engine:
                alive = ping(engine)
        except OAuth2RedirectError:
            raise
        except (
            SSHTunnelingNotEnabledError,
            SSHTunnelDatabasePortError,
            SSHTunnelHostKeyVerificationError,
        ):
            raise
        except Exception as err:
            if (
                db_connection.is_oauth2_enabled()
                and db_connection.db_engine_spec.needs_oauth2(err)
            ):
                raise MissingOAuth2TokenError() from err
            raise DatabaseConnectionFailedError() from err

        if not alive:
            raise DatabaseConnectionFailedError()

        return user_id

    def _resolve_user_id(self) -> int:
        if not self.username or not (
            user := security_manager.get_user_by_username(self.username)
        ):
            raise UserNotFoundInSessionError()
        return user.id

    def run(self) -> None:
        """
        Triggers the perm sync in sync or async mode.
        """
        user_id = self._validate_and_resolve_user()
        if self.async_mode:
            sync_database_permissions_task.delay(
                self.db_connection_id, user_id, self.old_db_connection_name
            )
            return

        self.sync_database_permissions()

    @transaction(
        on_error=partial(on_error, reraise=DatabaseConnectionSyncPermissionsError)
    )
    def sync_database_permissions(self) -> None:
        """
        Syncs the permissions for a DB connection.
        """
        for catalog in self._get_catalog_names():
            try:
                schemas = self._get_schema_names(catalog)

                if catalog:
                    perm = security_manager.get_catalog_perm(
                        self.old_db_connection_name,
                        catalog,
                    )
                    existing_pvm = security_manager.find_permission_view_menu(
                        "catalog_access",
                        perm,
                    )
                    if not existing_pvm:
                        # new catalog
                        add_pvm(
                            db.session,
                            security_manager,
                            "catalog_access",
                            security_manager.get_catalog_perm(
                                self.db_connection.database_name,
                                catalog,
                            ),
                        )
                        for schema in schemas:
                            add_pvm(
                                db.session,
                                security_manager,
                                "schema_access",
                                security_manager.get_schema_perm(
                                    self.db_connection.database_name,
                                    catalog,
                                    schema,
                                ),
                            )
                        continue
            except DatabaseConnectionFailedError:
                logger.warning("Error processing catalog %s", catalog or "(default)")
                continue

            # add possible new schemas in catalog
            self._refresh_schemas(catalog, schemas)

            if self.old_db_connection_name != self.db_connection.database_name:
                self._rename_database_in_permissions(catalog, schemas)

    def _get_catalog_names(self) -> set[str | None]:
        """
        Helper method to load catalogs.
        """
        if not self.db_connection.db_engine_spec.supports_catalog:
            return {None}

        try:
            # Adding permissions to all catalogs (and all their schemas) can take a long
            # time (minutes, while importing a chart, eg). If the database does not
            # support cross-catalog queries (like Postgres), and the multi-catalog
            # feature is not enabled, then we only need to add permissions to the
            # default catalog.
            if (
                self.db_connection.db_engine_spec.supports_cross_catalog_queries
                or self.db_connection.allow_multi_catalog
            ):
                return self.db_connection.get_all_catalog_names(force=True)
            else:
                return {self.db_connection.get_default_catalog()}
        except OAuth2RedirectError:
            # raise OAuth2 exceptions as-is
            raise
        except GenericDBException as ex:
            raise DatabaseConnectionFailedError() from ex

    def _get_schema_names(self, catalog: str | None) -> set[str]:
        """
        Helper method to load schemas.
        """
        try:
            return self.db_connection.get_all_schema_names(force=True, catalog=catalog)
        except OAuth2RedirectError:
            # raise OAuth2 exceptions as-is
            raise
        except GenericDBException as ex:
            raise DatabaseConnectionFailedError() from ex

    def _refresh_schemas(self, catalog: str | None, schemas: Iterable[str]) -> None:
        """
        Add new schemas that don't have permissions yet.
        """
        for schema in schemas:
            perm = security_manager.get_schema_perm(
                self.old_db_connection_name,
                catalog,
                schema,
            )
            existing_pvm = security_manager.find_permission_view_menu(
                "schema_access",
                perm,
            )
            if not existing_pvm:
                new_name = security_manager.get_schema_perm(
                    self.db_connection.name,
                    catalog,
                    schema,
                )
                add_pvm(db.session, security_manager, "schema_access", new_name)

    def _rename_database_in_permissions(
        self, catalog: str | None, schemas: Iterable[str]
    ) -> None:
        # rename existing catalog permission
        new_catalog_perm_name = security_manager.get_catalog_perm(
            self.db_connection.name,
            catalog,
        )
        if catalog:
            perm = security_manager.get_catalog_perm(
                self.old_db_connection_name,
                catalog,
            )
            existing_pvm = security_manager.find_permission_view_menu(
                "catalog_access",
                perm,
            )
            if existing_pvm:
                rename_permission_view_menu(existing_pvm, new_catalog_perm_name)

        for schema in schemas:
            new_schema_perm_name = security_manager.get_schema_perm(
                self.db_connection.name,
                catalog,
                schema,
            )

            # rename existing schema permission
            perm = security_manager.get_schema_perm(
                self.old_db_connection_name,
                catalog,
                schema,
            )
            existing_pvm = security_manager.find_permission_view_menu(
                "schema_access",
                perm,
            )
            if existing_pvm:
                rename_permission_view_menu(existing_pvm, new_schema_perm_name)

            # Rename permissions on datasets and charts. Bypass the
            # soft-delete visibility filter: a soft-deleted dataset's
            # ``schema_perm``/``catalog_perm`` (and its charts') must still be
            # rewritten on a database rename — otherwise restoring the dataset
            # later brings back stale perm strings referencing the old
            # database name (fail-closed for legitimate users, and matchable
            # by a schema_access grant on a new database reusing the old
            # name). Mirrors the same bypass in
            # ``security_manager._update_vm_datasources_access``, which
            # maintains the dataset-level ``perm`` string. ``Slice`` is
            # included so chart perm rewrites keep working once charts gain
            # soft delete (a no-op until then).
            with skip_visibility_filter(db.session, SqlaTable, Slice):
                for dataset in DatabaseDAO.get_datasets(
                    self.db_connection_id,
                    catalog=catalog,
                    schema=schema,
                ):
                    dataset.catalog_perm = new_catalog_perm_name
                    dataset.schema_perm = new_schema_perm_name
                    for chart in DatasetDAO.get_charts_for_datasets([dataset.id]):
                        chart.catalog_perm = new_catalog_perm_name
                        chart.schema_perm = new_schema_perm_name


@celery_app.task(name="sync_database_permissions", soft_time_limit=600)
def sync_database_permissions_task(
    database_id: int, user_id: int, old_db_connection_name: str
) -> None:
    """
    Celery task that triggers the SyncPermissionsCommand in async mode.
    """
    with app.test_request_context():
        try:
            user = security_manager.get_user_by_id(user_id)
            if not user:
                raise UserNotFoundInSessionError()
            g.user = user
            logger.info(
                "Syncing permissions for DB connection %s while impersonating user %s",
                database_id,
                user.id,
            )

            db_connection = DatabaseDAO.find_by_id(database_id)
            if not db_connection:
                raise DatabaseNotFoundError()

            SyncPermissionsCommand(
                database_id,
                user.username,
                old_db_connection_name=old_db_connection_name,
                db_connection=db_connection,
            ).sync_database_permissions()

            logger.info(
                "Successfully synced permissions for DB connection %s",
                database_id,
            )

        except Exception:
            logger.error(
                "An error occurred while syncing permissions for DB connection ID %s",
                database_id,
                exc_info=True,
            )
