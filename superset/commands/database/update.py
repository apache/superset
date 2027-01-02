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
from functools import partial
from typing import Any

from flask_appbuilder.models.sqla import Model
from sqlalchemy.exc import IntegrityError

from superset import db, security_manager
from superset.commands.base import BaseCommand
from superset.commands.database.exceptions import (
    DatabaseConnectionFailedError,
    DatabaseExistsValidationError,
    DatabaseInvalidError,
    DatabaseNotFoundError,
    DatabaseUpdateFailedError,
    DatabaseUpdateUnsafeRebindError,
    MissingOAuth2TokenError,
)
from superset.commands.database.ssh_tunnel.exceptions import (
    SSHTunnelDatabasePortError,
    SSHTunnelHostKeyVerificationError,
    SSHTunnelingNotEnabledError,
)
from superset.commands.database.sync_permissions import SyncPermissionsCommand
from superset.commands.database.utils import (
    encrypted_extra_secrets_reused,
    engine_params_changed,
    oauth2_endpoint_rebind_unsafe,
    ssh_tunnel_rebind_unsafe,
    uri_identity_changed,
)
from superset.constants import PASSWORD_MASK
from superset.daos.database import DatabaseDAO
from superset.databases.utils import make_url_safe
from superset.exceptions import OAuth2Error, OAuth2RedirectError
from superset.models.core import Database
from superset.utils import json
from superset.utils.core import get_username
from superset.utils.decorators import on_error, transaction
from superset.utils.ssh_tunnel import unmask_password_info

logger = logging.getLogger(__name__)


class UpdateDatabaseCommand(BaseCommand):
    _model: Database | None

    def __init__(self, model_id: int, data: dict[str, Any]):
        self._properties = data.copy()
        self._model_id = model_id
        self._model: Database | None = None

    @transaction(on_error=partial(on_error, reraise=DatabaseUpdateFailedError))
    def run(self) -> Model:
        self._model = DatabaseDAO.find_by_id(self._model_id)

        if not self._model:
            raise DatabaseNotFoundError()

        self.validate()

        if "masked_encrypted_extra" in self._properties:
            # unmask ``encrypted_extra``
            self._properties["encrypted_extra"] = (
                self._model.db_engine_spec.unmask_encrypted_extra(
                    self._model.encrypted_extra,
                    self._properties.pop("masked_encrypted_extra"),
                )
            )

            # Depending on the changes to the OAuth2 configuration we may need to purge
            # existing personal tokens.
            self._handle_oauth2()

        # The DAO updates the model in place, so compare settings before applying them.
        can_skip_failed_sync = self._can_skip_failed_sync()

        original_database_name = self._model.database_name
        original_allow_multi_catalog = self._allow_multi_catalog(self._model)
        original_catalog, force_update = self._resolve_original_catalog(
            original_allow_multi_catalog=original_allow_multi_catalog
        )

        # build new DB
        database = DatabaseDAO.update(self._model, self._properties)
        database.set_sqlalchemy_uri(database.sqlalchemy_uri)
        self._flush_update()

        self._sync_catalog_attributes(
            database,
            original_allow_multi_catalog=original_allow_multi_catalog,
            original_catalog=original_catalog,
            force_update=force_update,
            can_skip_failed_sync=can_skip_failed_sync,
        )
        self._sync_permissions(
            database,
            original_database_name=original_database_name,
            can_skip_failed_sync=can_skip_failed_sync,
        )

        return database

    def _resolve_original_catalog(
        self,
        *,
        original_allow_multi_catalog: bool,
    ) -> tuple[str | None, bool]:
        """
        Read the pre-update default catalog so single-catalog moves can migrate assets.

        Some DBs require running a query to get the default catalog. If the current
        connection is broken, ``force_update`` signals that assets should update
        once the repaired connection resolves its catalog.
        """
        if original_allow_multi_catalog:
            return None, False
        assert self._model
        try:
            return self._model.get_default_catalog(), False
        except Exception:
            return None, True

    def _flush_update(self) -> None:
        """Flush the updated database row so unique name conflicts raise early."""
        try:
            # Surface the UPDATE here rather than at the transaction decorator's
            # commit, so a duplicate name can be reported as a validation error.
            db.session.flush()
        except IntegrityError as ex:
            # Only a name collision becomes the validation error; anything else
            # (e.g. a client-supplied ``uuid`` already in use) keeps its own path.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            name = self._properties.get("database_name")
            if name and not DatabaseDAO.validate_update_uniqueness(
                self._model_id, name
            ):
                raise DatabaseInvalidError(
                    exceptions=[DatabaseExistsValidationError()]
                ) from ex
            raise

    def _sync_catalog_attributes(
        self,
        database: Database,
        *,
        original_allow_multi_catalog: bool,
        original_catalog: str | None,
        force_update: bool,
        can_skip_failed_sync: bool,
    ) -> None:
        """
        Update asset catalogs when the default catalog changes on single-catalog DBs.
        """
        if original_allow_multi_catalog or self._allow_multi_catalog(database):
            return
        assert self._model
        new_catalog, catalog_resolved = self._resolve_updated_catalog(
            database,
            can_skip_failed_sync=can_skip_failed_sync,
        )
        if catalog_resolved and (force_update or new_catalog != original_catalog):
            self._update_catalog_attribute(self._model.id, new_catalog)

    def _sync_permissions(
        self,
        database: Database,
        *,
        original_database_name: str,
        can_skip_failed_sync: bool,
    ) -> None:
        """Synchronize catalog and schema permissions for the updated connection."""
        # if the database name changed we need to update any existing permissions,
        # since they're name based
        try:
            current_username = get_username()
            SyncPermissionsCommand(
                self._model_id,
                current_username,
                old_db_connection_name=original_database_name,
                db_connection=database,
            ).run()
        except (OAuth2RedirectError, MissingOAuth2TokenError):
            pass
        except DatabaseConnectionFailedError:
            if not can_skip_failed_sync:
                raise
            logger.warning(
                "Skipping permission sync for database %s: connection unavailable "
                "and connection settings unchanged",
                self._model_id,
            )

    def _can_skip_failed_sync(self) -> bool:
        """Check that the connection and permission identity remain unchanged."""
        assert self._model

        connection_fields = {
            "database_name",  # Schema and catalog permissions include this name.
            "sqlalchemy_uri",
            "encrypted_extra",
            "extra",
            "server_cert",
            "impersonate_user",
            "ssh_tunnel",
        }
        for key in connection_fields & self._properties.keys():
            incoming = self._properties[key]
            original = getattr(self._model, key)
            if key == "sqlalchemy_uri":
                try:
                    original = make_url_safe(self._model.sqlalchemy_uri_decrypted)
                except Exception:
                    # An unavailable old password store must not block repairs.
                    return False
                incoming = make_url_safe(incoming.strip())
                if incoming.password == PASSWORD_MASK:
                    incoming = incoming.set(password=original.password)
            elif key in {"extra", "encrypted_extra"}:
                try:
                    original = json.loads(original or "{}")
                    incoming = json.loads(incoming or "{}")
                except json.JSONDecodeError:
                    return False
            elif key == "server_cert":
                original = original or None
                incoming = incoming or None
            elif key == "ssh_tunnel" and original is not None and incoming is not None:
                incoming = unmask_password_info(incoming.copy(), original)
                incoming = {
                    field: incoming.get(field) for field in original.export_fields
                }
                original = {
                    field: getattr(original, field) for field in original.export_fields
                }
            if incoming != original:
                return False

        return True

    def _handle_oauth2(self) -> None:
        """
        Handle changes in OAuth2.
        """
        if not self._model:
            return

        if self._properties["encrypted_extra"] is None:
            self._model.purge_oauth2_tokens()
            return

        current_config = self._model.get_oauth2_config()
        if not current_config:
            return

        encrypted_extra = json.loads(self._properties["encrypted_extra"])
        new_config = self._resolve_oauth2_client_info(
            encrypted_extra.get("oauth2_client_info", {})
        )

        # Keys that require purging personal tokens because they probably are no longer
        # valid. For example, if the scope has changed the existing tokens are still
        # associated with the old scope. Similarly, if the endpoints changed the tokens
        # are probably no longer valid.
        keys = {
            "id",
            "scope",
            "authorization_request_uri",
            "token_request_uri",
        }
        for key in keys:
            if current_config.get(key) != new_config.get(key):
                self._model.purge_oauth2_tokens()
                break

    def _resolve_oauth2_client_info(self, client_info: Any) -> dict[str, Any]:
        """
        Fill in the values the engine spec derives, as ``get_oauth2_config`` does.

        The current config has the derived values (e.g. Databricks endpoints from
        the workspace host), so the new one needs them too, otherwise an omitted
        value would count as a change and purge the tokens on every update. The
        new connection URI is used, since a new host means new endpoints.

        A malformed (non-dict) value resolves to an empty config, so the caller
        treats it as a change and purges the tokens instead of crashing.
        """
        if not isinstance(client_info, dict):
            return {}
        if not self._model or not client_info:
            return client_info

        database = self._model
        if sqlalchemy_uri := self._properties.get("sqlalchemy_uri"):
            database = Database(sqlalchemy_uri=sqlalchemy_uri)
        try:
            return database.db_engine_spec.resolve_oauth2_client_info(
                database,
                client_info,
            )
        except OAuth2Error:
            return client_info

    @staticmethod
    def _allow_multi_catalog(database: Database) -> bool:
        """
        Read ``allow_multi_catalog`` from raw ``extra`` JSON when present so the
        lookup neither resolves the engine spec (and password) nor fails on
        malformed stored JSON.
        """
        if isinstance(database.extra, str) or database.extra is None:
            try:
                extra = json.loads(database.extra or "{}")
                return bool(extra.get("allow_multi_catalog", False))
            except Exception:
                return False
        return bool(database.allow_multi_catalog)

    def _resolve_updated_catalog(
        self,
        database: Database,
        *,
        can_skip_failed_sync: bool,
    ) -> tuple[str | None, bool]:
        """
        Resolve the default catalog after applying the update.

        Returns ``(catalog, resolved)`` so callers skip rewriting asset catalogs
        when OAuth2 authorization is missing or an unchanged connection is
        offline, while connection changes whose catalog check fails surface
        ``DatabaseConnectionFailedError`` and validation/SSH policy errors keep
        their typed exceptions.
        """
        try:
            return database.get_default_catalog(), True
        except (OAuth2RedirectError, MissingOAuth2TokenError):
            return None, False
        except (
            DatabaseInvalidError,
            SSHTunnelingNotEnabledError,
            SSHTunnelDatabasePortError,
            SSHTunnelHostKeyVerificationError,
        ):
            raise
        except DatabaseConnectionFailedError:
            if not can_skip_failed_sync:
                raise
        except Exception as ex:
            if not can_skip_failed_sync:
                raise DatabaseConnectionFailedError() from ex
        logger.warning(
            "Skipping catalog update for database %s: unable to resolve "
            "default catalog with unchanged connection settings",
            self._model_id,
        )
        return None, False

    def _update_catalog_attribute(
        self,
        database_id: int,
        new_catalog: str | None,
    ) -> None:
        """
        Update the catalog of the datasets that are associated with database.
        """
        from superset.connectors.sqla.models import SqlaTable
        from superset.models.sql_lab import Query, SavedQuery, TableSchema, TabState

        for model in [
            SqlaTable,
            Query,
            SavedQuery,
            TabState,
            TableSchema,
        ]:
            fk = "db_id" if model == SavedQuery else "database_id"
            predicate = {fk: database_id}
            update = {"catalog": new_catalog}
            db.session.query(model).filter_by(**predicate).update(update)

        # The bulk update above bypasses ``saved_query_before_update``, so
        # re-copy the saved queries' perm strings onto their dependent charts.
        if database := db.session.query(Database).get(database_id):
            security_manager.sync_database_saved_query_chart_perms(
                db.session.connection(), database
            )

    def validate(self) -> None:
        if self._model:
            self._check_no_unsafe_secret_rebind()

    def _check_no_unsafe_secret_rebind(self) -> None:
        """
        Refuse an update that changes the connection's effective destination
        (URI host/port, `extra.engine_params`, the SSH tunnel endpoint, or the
        OAuth2 endpoint URIs in `encrypted_extra`) while leaving the
        corresponding stored secret masked.

        Without this, an editor could silently redirect the real stored
        password/encrypted_extra/SSH tunnel credential to a different
        destination -- and since an update persists, every subsequent use of
        the database (by any user) would send the real secret there, not
        just the editor's own request.
        """
        model = self._model
        assert model is not None

        destination_changed = False
        submitted_password: str | None = None

        if "sqlalchemy_uri" in self._properties:
            submitted_uri = self._properties["sqlalchemy_uri"] or ""
            destination_changed = uri_identity_changed(
                model.sqlalchemy_uri,
                submitted_uri,
                model.extra,
                self._properties.get("extra", model.extra),
            )
            try:
                submitted_password = make_url_safe(submitted_uri).password
            except DatabaseInvalidError:
                submitted_password = None

        if "extra" in self._properties and engine_params_changed(
            model.extra, self._properties["extra"]
        ):
            destination_changed = True

        if destination_changed:
            # The URI password is only one of the secrets that can silently
            # carry over onto a changed destination. `encrypted_extra` (e.g.
            # a service-account key or OAuth2 client secret) is reattached
            # unconditionally in `run()` via `unmask_encrypted_extra` unless
            # we catch it here -- gating on the URI password alone would
            # both miss that reuse when a fresh URI password is supplied,
            # and wrongly block engines that keep credentials entirely in
            # `encrypted_extra` and carry no URI password at all (BigQuery,
            # GSheets), since those never have a "fresh" URI password to
            # give.
            uri_password_reused = model.password is not None and submitted_password in (
                None,
                PASSWORD_MASK,
            )
            # encrypted_extra is a blob with per-field masks, so "reused" is
            # judged per stored secret: one the submission leaves masked (or
            # leaves out entirely) rides along. Comparing whole blobs missed a
            # masked secret whenever any other field changed in the same save,
            # and refused a move where every secret was re-entered unchanged.
            encrypted_extra_reused = bool(
                model.encrypted_extra
            ) and encrypted_extra_secrets_reused(
                model.db_engine_spec.encrypted_extra_sensitive_field_paths(),
                model.encrypted_extra,
                self._properties.get("masked_encrypted_extra"),
                submitted="masked_encrypted_extra" in self._properties,
            )
            if uri_password_reused or encrypted_extra_reused:
                raise DatabaseInvalidError(
                    exceptions=[DatabaseUpdateUnsafeRebindError()]
                )

        if "ssh_tunnel" in self._properties and ssh_tunnel_rebind_unsafe(
            model.ssh_tunnel, self._properties["ssh_tunnel"]
        ):
            raise DatabaseInvalidError(
                exceptions=[DatabaseUpdateUnsafeRebindError(field_name="ssh_tunnel")]
            )

        # The OAuth2 endpoints live inside encrypted_extra, so a change there is
        # invisible to the URI/engine-params check above -- yet the stored client
        # secret is what the next token exchange posts to the new endpoint.
        if "masked_encrypted_extra" in self._properties and (
            oauth2_endpoint_rebind_unsafe(
                model.encrypted_extra, self._properties["masked_encrypted_extra"]
            )
        ):
            raise DatabaseInvalidError(
                exceptions=[
                    DatabaseUpdateUnsafeRebindError(field_name="masked_encrypted_extra")
                ]
            )
