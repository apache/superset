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
from contextlib import closing
from typing import Any, Optional

from flask_babel import gettext as __

from superset import is_feature_enabled
from superset.commands.base import BaseCommand
from superset.commands.database.exceptions import (
    DatabaseInvalidError,
    DatabaseOfflineError,
    DatabaseTestConnectionFailedError,
    InvalidEngineError,
    InvalidParametersError,
)
from superset.commands.database.utils import (
    engine_params_changed,
    ssh_tunnel_endpoint_changed,
    uri_identity_changed,
)
from superset.constants import EMBEDDED_CREDENTIALS_KEY, PASSWORD_MASK
from superset.daos.database import DatabaseDAO
from superset.databases.utils import (
    embedded_credentials_error,
    embedded_credentials_incomplete,
    make_url_safe,
)
from superset.db_engine_specs import get_engine_spec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetException
from superset.extensions import event_logger
from superset.models.core import Database
from superset.utils import json
from superset.utils.ssh_tunnel import unmask_password_info

BYPASS_VALIDATION_ENGINES = {"bigquery", "datastore", "snowflake"}


class ValidateDatabaseParametersCommand(BaseCommand):
    def __init__(self, properties: dict[str, Any]):
        self._properties = properties.copy()
        self._model: Optional[Database] = None

    def run(self) -> None:  # noqa: C901
        self.validate()

        engine = self._properties["engine"]
        driver = self._properties.get("driver")

        if engine in BYPASS_VALIDATION_ENGINES:
            # Skip engines that are only validated onCreate, but still surface
            # database_name uniqueness and SSH tunnel field errors so the
            # progressive validation flow stays consistent across engines.
            errors: list[SupersetError] = []
            if database_name_error := self._get_database_name_error():
                errors.append(database_name_error)
            errors.extend(self._get_ssh_tunnel_errors())
            if embedded_credentials_error := self._get_embedded_credentials_error():
                errors.append(embedded_credentials_error)
            if errors:
                event_logger.log_with_context(action="validation_error", engine=engine)
                raise InvalidParametersError(errors)
            return

        engine_spec = get_engine_spec(engine, driver)
        if not hasattr(engine_spec, "parameters_schema"):
            raise InvalidEngineError(
                SupersetError(
                    message=__(
                        'Engine "%(engine)s" cannot be configured through parameters.',
                        engine=engine,
                    ),
                    error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    level=ErrorLevel.ERROR,
                ),
            )

        if hasattr(engine_spec, "get_extra_from_parameters"):
            self._properties["extra"] = engine_spec.get_extra_from_parameters(
                self._properties.get("parameters", {}),
                self._properties.get("extra", "{}"),
            )
        # perform initial validation (host, port, database, username)
        errors = engine_spec.validate_parameters(self._properties)  # type: ignore

        # Collect database_name errors along with parameter errors
        if database_name_error := self._get_database_name_error():
            errors.append(database_name_error)

        # Collect SSH tunnel errors
        errors.extend(self._get_ssh_tunnel_errors())

        if embedded_credentials_error := self._get_embedded_credentials_error():
            errors.append(embedded_credentials_error)

        if errors:
            event_logger.log_with_context(action="validation_error", engine=engine)
            raise InvalidParametersError(errors)

        # A stored password/encrypted_extra/SSH tunnel credential must never
        # be rehydrated onto a connection whose final effective destination
        # the caller can change. `parameters` only covers what feeds into
        # `sqlalchemy_uri` here -- `extra.engine_params` (merged into the
        # actual DBAPI connect kwargs, e.g. `connect_args.host`/`port`) and
        # the SSH tunnel endpoint can both override it independently.
        identity_changed = False
        ssh_tunnel_changed = False
        if (model := self._model) is not None:
            ssh_tunnel_changed = ssh_tunnel_endpoint_changed(
                model.ssh_tunnel, self._properties.get("ssh_tunnel")
            )
            identity_changed = (
                engine_params_changed(model.extra, self._properties.get("extra", "{}"))
                or ssh_tunnel_changed
            )

        serialized_encrypted_extra = self._properties.get(
            "masked_encrypted_extra",
            "{}",
        )
        if self._model and not identity_changed:
            serialized_encrypted_extra = engine_spec.unmask_encrypted_extra(
                self._model.encrypted_extra,
                serialized_encrypted_extra,
            )
        try:
            encrypted_extra = json.loads(serialized_encrypted_extra)
        except json.JSONDecodeError:
            encrypted_extra = {}

        # try to connect
        sqlalchemy_uri = engine_spec.build_sqlalchemy_uri(  # type: ignore
            self._properties.get("parameters"),
            encrypted_extra,
        )
        if (
            self._model
            and self._properties["engine"] == "databricks"
            and make_url_safe(sqlalchemy_uri).password == PASSWORD_MASK
            and not self._reaches_stored_destination(sqlalchemy_uri)
        ):
            raise InvalidParametersError(
                [
                    SupersetError(
                        message=__(
                            "Re-enter the access token when changing the connection "
                            "destination."
                        ),
                        error_type=SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
                        level=ErrorLevel.ERROR,
                        # Refused before any attempt: the client asks for
                        # the token rather than reporting a failed connection.
                        extra={
                            "invalid": ["access_token"],
                            "credential_required": "access_token",
                        },
                    )
                ]
            )
        if self._model and self._reaches_stored_destination(sqlalchemy_uri):
            if identity_changed:
                raise InvalidParametersError(
                    [
                        SupersetError(
                            message=__(
                                "Testing this connection would change its "
                                "effective destination (engine parameters "
                                "or SSH tunnel endpoint) while reusing the "
                                "stored password. Provide the real "
                                "password to test a connection whose "
                                "destination has changed."
                            ),
                            error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                            level=ErrorLevel.ERROR,
                            # Nothing was tried, so the client asks for the
                            # password rather than reporting a failed attempt.
                            extra={"credential_required": "password"},
                        )
                    ]
                )
            sqlalchemy_uri = self._model.sqlalchemy_uri_decrypted

        # Forward the SSH tunnel into the connection test so that
        # tunnel-only databases are reached through the tunnel rather
        # than directly, mirroring the existing test_connection flow.
        ssh_tunnel_properties = self._properties.get("ssh_tunnel")
        if (
            ssh_tunnel_properties
            and self._model
            and self._model.ssh_tunnel
            and not ssh_tunnel_changed
        ):
            ssh_tunnel_properties = unmask_password_info(
                ssh_tunnel_properties,
                self._model.ssh_tunnel,
            )

        database = DatabaseDAO.build_db_for_connection_test(
            server_cert=self._properties.get("server_cert", ""),
            extra=self._properties.get("extra", "{}"),
            impersonate_user=self._properties.get("impersonate_user", False),
            encrypted_extra=json.dumps(encrypted_extra),
            ssh_tunnel=ssh_tunnel_properties,
        )
        database.set_sqlalchemy_uri(sqlalchemy_uri)
        database.db_engine_spec.mutate_db_for_connection_test(database)

        alive = False
        try:
            with database.get_sqla_engine() as engine:
                try:
                    with closing(engine.raw_connection()) as conn:
                        alive = engine.dialect.do_ping(conn)
                        if alive:
                            database.db_engine_spec.validate_connection_target(
                                database, conn
                            )
                except Exception as ex:
                    # If the connection failed because OAuth2 is needed, we can
                    # save the database and trigger the OAuth2 flow whenever a
                    # user tries to run a query. Returning here, inside the
                    # engine context, keeps ``check_for_oauth2`` from replacing
                    # the driver error with an ``OAuth2RedirectError``.
                    if (
                        database.is_oauth2_enabled()
                        and database.db_engine_spec.needs_oauth2(ex)
                    ):
                        return
                    raise self._connection_failed(database, sqlalchemy_uri, ex) from ex
        except SupersetException:
            # Typed errors (e.g. from SSH tunnel setup, or the failure raised
            # above) already carry their own status and payload.
            raise
        except Exception as ex:
            # Building or connecting the engine can itself fail (e.g. a
            # malformed host resolving to a connection or STS error for cloud
            # warehouses); report it as a 400 rather than an unhandled 500.
            raise self._connection_failed(database, sqlalchemy_uri, ex) from ex

        if not alive:
            raise DatabaseOfflineError(
                SupersetError(
                    message=__("Database is offline."),
                    error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    level=ErrorLevel.ERROR,
                ),
            )

    @staticmethod
    def _connection_failed(
        database: Database, sqlalchemy_uri: str, ex: Exception
    ) -> DatabaseTestConnectionFailedError:
        url = make_url_safe(sqlalchemy_uri)
        context = {
            "hostname": url.host,
            "password": url.password,
            "port": url.port,
            "username": url.username,
            "database": url.database,
        }
        errors = database.db_engine_spec.extract_errors(
            ex, context, database_name=database.unique_name
        )
        return DatabaseTestConnectionFailedError(errors, status=400)

    def _load_model(self) -> None:
        """Load the existing database model if updating."""
        if (database_id := self._properties.get("id")) is not None:
            self._model = DatabaseDAO.find_by_id(database_id)

    def _reaches_stored_destination(self, sqlalchemy_uri: str) -> bool:
        """
        Whether a URI rebuilt from masked parameters names the stored
        connection's destination, even when spelled differently.
        """
        model = self._model
        assert model is not None
        safe_uri = model.safe_sqlalchemy_uri()
        if sqlalchemy_uri == safe_uri:
            return True
        try:
            password = make_url_safe(sqlalchemy_uri).password
        except DatabaseInvalidError:
            return False
        # A newly typed password is the one to test, not the stored one.
        return password == PASSWORD_MASK and not uri_identity_changed(
            safe_uri,
            sqlalchemy_uri,
            model.extra,
            self._properties.get("extra", "{}"),
        )

    def _get_database_name_error(self) -> Optional[SupersetError]:
        """Check for duplicate database name and return error if found."""
        database_id = self._properties.get("id")

        if database_name := self._properties.get("database_name"):
            is_unique = (
                DatabaseDAO.validate_update_uniqueness(database_id, database_name)
                if database_id is not None
                else DatabaseDAO.validate_uniqueness(database_name)
            )
            if not is_unique:
                return SupersetError(
                    message=__("A database with the same name already exists."),
                    error_type=SupersetErrorType.INVALID_PAYLOAD_SCHEMA_ERROR,
                    level=ErrorLevel.ERROR,
                    extra={"invalid": ["database_name"]},
                )
        return None

    def _get_embedded_credentials_error(self) -> Optional[SupersetError]:
        """Reject an embedded fallback credential that is missing one of its halves.

        `Database.get_embedded_fallback_credentials` ignores such a credential, so
        saving one leaves a setting that reads as configured and never applies.

        The connection dialog validates *before* it folds `x-encrypted-extra`
        parameters into `masked_encrypted_extra`, so the value arrives under
        `parameters` from the dialog and under `masked_encrypted_extra` from a direct
        API caller. An explicit form value replaces the stored value, including
        when the credential is cleared. Disabled fields must not block edits.
        """
        if not (
            is_feature_enabled("EMBEDDED_CREDENTIAL_FALLBACK")
            and is_feature_enabled("EMBEDDED_SUPERSET")
        ):
            return None

        parameters = self._properties.get("parameters") or {}
        if EMBEDDED_CREDENTIALS_KEY in parameters:
            credentials = parameters[EMBEDDED_CREDENTIALS_KEY]
        else:
            try:
                encrypted_extra = json.loads(
                    self._properties.get("masked_encrypted_extra") or "{}"
                )
            except json.JSONDecodeError:
                encrypted_extra = {}
            credentials = (
                encrypted_extra.get(EMBEDDED_CREDENTIALS_KEY)
                if isinstance(encrypted_extra, dict)
                else None
            )

        engine_spec = get_engine_spec(
            self._properties["engine"], self._properties.get("driver")
        )
        if not embedded_credentials_incomplete(
            credentials, engine_spec.validate_embedded_credentials
        ):
            if message := embedded_credentials_error(
                engine_spec,
                credentials,
                self._model.encrypted_extra if self._model else None,
            ):
                return SupersetError(
                    message=message,
                    error_type=SupersetErrorType.INVALID_PAYLOAD_SCHEMA_ERROR,
                    level=ErrorLevel.ERROR,
                    extra={"invalid": [EMBEDDED_CREDENTIALS_KEY]},
                )
            return None

        return SupersetError(
            message=__(
                "Embedded guest credentials are invalid or incomplete. Provide "
                "all required fields or clear them to leave embedded viewers "
                "unconfigured."
            ),
            error_type=SupersetErrorType.INVALID_PAYLOAD_SCHEMA_ERROR,
            level=ErrorLevel.ERROR,
            extra={"invalid": [EMBEDDED_CREDENTIALS_KEY]},
        )

    def validate(self) -> None:
        """Load the model in preparation for run()."""
        self._load_model()

    def _get_ssh_tunnel_errors(self) -> list[SupersetError]:
        """Validate SSH tunnel fields and return list of errors."""
        errors: list[SupersetError] = []
        ssh_tunnel = self._properties.get("ssh_tunnel") or {}
        parameters = self._properties.get("parameters") or {}

        # ``parameters.ssh`` is the UI toggle. When it's explicitly false the
        # user has turned SSH off and any stale ``ssh_tunnel`` payload should
        # be ignored — otherwise toggling off after partially filling the
        # tunnel form would still trip validation. When the toggle is absent
        # (older callers / save-time payloads) fall back to inferring from
        # the presence of an ``ssh_tunnel`` object.
        if "ssh" in parameters:
            if not parameters.get("ssh"):
                return errors
            ssh_enabled = True
        else:
            ssh_enabled = bool(ssh_tunnel)
        if not ssh_enabled:
            return errors

        if not is_feature_enabled("SSH_TUNNELING"):
            errors.append(
                SupersetError(
                    message=__("SSH Tunneling is not enabled"),
                    error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    level=ErrorLevel.ERROR,
                    extra={"ssh_tunnel": True},
                )
            )
            return errors

        if not parameters.get("port"):
            # ``port`` is a database parameter (not a tunnel field), so it
            # surfaces via the top-level ``missing`` path and lands on the
            # database port input rather than the SSH tunnel section.
            errors.append(
                SupersetError(
                    message=__(
                        "A database port is required when connecting via SSH Tunnel."
                    ),
                    error_type=SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR,
                    level=ErrorLevel.WARNING,
                    extra={"missing": ["port"]},
                )
            )

        # Required fields on the tunnel itself
        required_fields = ["server_address", "server_port", "username"]
        missing = [f for f in required_fields if not ssh_tunnel.get(f)]

        if missing:
            errors.append(
                SupersetError(
                    message=__(
                        "One or more parameters are missing: %(missing)s",
                        missing=", ".join(missing),
                    ),
                    error_type=SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR,
                    level=ErrorLevel.WARNING,
                    extra={"missing": missing, "ssh_tunnel": True},
                )
            )

        # Either password or private_key is required. The active login
        # method is a client-side toggle, so flag both fields as missing —
        # the modal renders only one pane at a time and will surface the
        # error on whichever field the user can see.
        has_password = bool(ssh_tunnel.get("password"))
        has_private_key = bool(ssh_tunnel.get("private_key"))

        if not has_password and not has_private_key:
            errors.append(
                SupersetError(
                    message=__("Must provide credentials for the SSH Tunnel"),
                    error_type=SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR,
                    level=ErrorLevel.WARNING,
                    extra={
                        "missing": ["password", "private_key"],
                        "ssh_tunnel": True,
                    },
                )
            )

        return errors
