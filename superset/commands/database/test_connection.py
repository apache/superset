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
import re
from typing import Any, Optional

from flask_babel import gettext as _
from sqlalchemy.exc import DBAPIError, NoSuchModuleError

from superset import is_feature_enabled
from superset.commands.base import BaseCommand
from superset.commands.database.exceptions import (
    DatabaseSecurityUnsafeError,
    DatabaseTestConnectionDriverError,
    DatabaseTestConnectionInvalidDatabaseNameError,
    DatabaseTestConnectionUnexpectedError,
    DatabaseTestConnectionUnsafeRebindError,
)
from superset.commands.database.ssh_tunnel.exceptions import (
    SSHTunnelDatabasePortError,
    SSHTunnelHostKeyVerificationError,
    SSHTunnelingNotEnabledError,
)
from superset.commands.database.utils import (
    engine_params_changed,
    ping,
    reuse_stored_password,
    ssh_tunnel_endpoint_changed,
)
from superset.daos.database import DatabaseDAO
from superset.databases.utils import make_url_safe
from superset.errors import ErrorLevel, SupersetErrorType
from superset.exceptions import (
    OAuth2RedirectError,
    SupersetErrorsException,
    SupersetSecurityException,
    SupersetTimeoutException,
)
from superset.extensions import event_logger
from superset.models.core import Database
from superset.utils.ssh_tunnel import unmask_password_info

logger = logging.getLogger(__name__)

# Matches the raw DBAPI/driver message for a malformed database/catalog name
# (observed e.g. with a leading-space database name such as ``" my_db"``).
# This is deliberately engine-agnostic: multiple drivers phrase their own
# identifier-validation failures this way, and in all of them it signals a
# caller-supplied name the driver rejected outright, not a Superset bug.
INVALID_DATABASE_NAME_REGEX = re.compile(r"bad database name", re.IGNORECASE)


def get_log_connection_action(
    action: str, ssh_tunnel: Optional[Any], exc: Optional[Exception] = None
) -> str:
    action_modified = action
    if exc:
        action_modified += f".{exc.__class__.__name__}"
    if ssh_tunnel:
        action_modified += ".ssh_tunnel"
    return action_modified


class TestConnectionDatabaseCommand(BaseCommand):
    __test__ = False
    _model: Optional[Database] = None
    _context: dict[str, Any]
    _uri: str
    _identity_changed: bool
    _ssh_tunnel_endpoint_changed: bool

    def __init__(self, data: dict[str, Any]):
        self._properties = data.copy()

        if (database_name := self._properties.get("database_name")) is not None:
            self._model = DatabaseDAO.get_database_by_name(database_name)

        uri = self._properties.get("sqlalchemy_uri", "")
        self._identity_changed = False
        self._ssh_tunnel_endpoint_changed = False
        if (model := self._model) is not None:
            # A stored password (and, below, encrypted_extra / SSH tunnel
            # credentials) must never be rehydrated onto a connection whose
            # final effective destination the requester can change. The
            # visible `sqlalchemy_uri` is only one part of that destination:
            # `extra.engine_params` (merged into the DBAPI connect kwargs,
            # e.g. `connect_args.host`/`port`) and the SSH tunnel endpoint
            # can both override it after this decision is made.
            self._ssh_tunnel_endpoint_changed = ssh_tunnel_endpoint_changed(
                model.ssh_tunnel, self._properties.get("ssh_tunnel")
            )
            self._identity_changed = (
                engine_params_changed(model.extra, self._properties.get("extra", "{}"))
                or self._ssh_tunnel_endpoint_changed
            )
            if reusable_uri := reuse_stored_password(
                model, uri, self._properties.get("extra", "{}")
            ):
                if self._identity_changed:
                    raise DatabaseTestConnectionUnsafeRebindError()
                uri = reusable_uri

        url = make_url_safe(uri)

        context = {
            "hostname": url.host,
            "password": url.password,
            "port": url.port,
            "username": url.username,
            "database": url.database,
        }

        self._context = context
        self._uri = uri

    def run(  # noqa: C901
        self,
    ) -> None:  # pylint: disable=too-many-statements,too-many-branches
        self.validate()
        ex_str = ""

        url = make_url_safe(self._uri)
        engine_name = url.get_backend_name()

        serialized_encrypted_extra = self._properties.get(
            "masked_encrypted_extra",
            "{}",
        )
        if self._model and not self._identity_changed:
            serialized_encrypted_extra = (
                self._model.db_engine_spec.unmask_encrypted_extra(
                    self._model.encrypted_extra,
                    serialized_encrypted_extra,
                )
            )

        # collect SSH tunnel info
        ssh_tunnel_properties = self._properties.get("ssh_tunnel")
        if (
            ssh_tunnel_properties
            and self._model
            and self._model.ssh_tunnel
            and not self._ssh_tunnel_endpoint_changed
        ):
            # unmask password while allowing for updated values
            ssh_tunnel_properties = unmask_password_info(
                ssh_tunnel_properties,
                self._model.ssh_tunnel,
            )

        database: Database | None = None
        try:
            database = DatabaseDAO.build_db_for_connection_test(
                server_cert=self._properties.get("server_cert", ""),
                extra=self._properties.get("extra", "{}"),
                impersonate_user=self._properties.get("impersonate_user", False),
                encrypted_extra=serialized_encrypted_extra,
                ssh_tunnel=ssh_tunnel_properties,
            )

            database.set_sqlalchemy_uri(self._uri)
            database.db_engine_spec.mutate_db_for_connection_test(database)

            event_logger.log_with_context(
                action=get_log_connection_action(
                    "test_connection_attempt",
                    ssh_tunnel_properties,
                ),
                engine=engine_name,
            )

            with database.get_sqla_engine() as engine:
                try:
                    alive = ping(engine)
                except SupersetTimeoutException as ex:
                    raise SupersetTimeoutException(
                        error_type=SupersetErrorType.CONNECTION_DATABASE_TIMEOUT,
                        message=(
                            "Please check your connection details and database settings, "  # noqa: E501
                            "and ensure that your database is accepting connections, "
                            "then try connecting again."
                        ),
                        level=ErrorLevel.ERROR,
                        extra={"sqlalchemy_uri": database.sqlalchemy_uri},
                    ) from ex
                except Exception as ex:  # pylint: disable=broad-except
                    # If the connection failed because OAuth2 is needed, start the flow.
                    if (
                        database.is_oauth2_enabled()
                        and database.db_engine_spec.needs_oauth2(ex)
                    ):
                        database.start_oauth2_dance()

                    alive = False
                    # So we stop losing the original message if any
                    ex_str = str(ex)

            if not alive:
                raise DBAPIError(ex_str or None, None, None)

            # Log successful connection test with engine
            event_logger.log_with_context(
                action=get_log_connection_action(
                    "test_connection_success",
                    ssh_tunnel_properties,
                ),
                engine=engine_name,
            )

        except (NoSuchModuleError, ModuleNotFoundError) as ex:
            event_logger.log_with_context(
                action=get_log_connection_action(
                    "test_connection_error",
                    ssh_tunnel_properties,
                    ex,
                ),
                engine=engine_name,
            )
            raise DatabaseTestConnectionDriverError(
                message=_(
                    "Could not load database driver for: %(engine)s",
                    engine=engine_name,
                ),
            ) from ex
        except DBAPIError as ex:
            event_logger.log_with_context(
                action=get_log_connection_action(
                    "test_connection_error",
                    ssh_tunnel_properties,
                    ex,
                ),
                engine=engine_name,
            )

            if not database:
                raise
            # check for custom errors (wrong username, wrong password, etc)
            errors = database.db_engine_spec.extract_errors(
                ex, self._context, database_name=database.unique_name
            )
            if INVALID_DATABASE_NAME_REGEX.search(str(ex)):
                # See the comment on the equivalent check below: this is an
                # expected, caller-fixable input error, not an unanticipated
                # failure.
                raise DatabaseTestConnectionInvalidDatabaseNameError(
                    errors, status=400
                ) from ex
            raise SupersetErrorsException(errors, status=400) from ex
        except OAuth2RedirectError:
            raise
        except SupersetSecurityException as ex:
            event_logger.log_with_context(
                action=get_log_connection_action(
                    "test_connection_error",
                    ssh_tunnel_properties,
                    ex,
                ),
                engine=engine_name,
            )
            raise DatabaseSecurityUnsafeError(message=str(ex)) from ex
        except (
            SupersetTimeoutException,
            SSHTunnelingNotEnabledError,
            SSHTunnelHostKeyVerificationError,
        ) as ex:
            event_logger.log_with_context(
                action=get_log_connection_action(
                    "test_connection_error",
                    ssh_tunnel_properties,
                    ex,
                ),
                engine=engine_name,
            )
            # bubble up the exception (preserving its specific message and status)
            # instead of flattening it into a generic connection failure
            raise
        except Exception as ex:
            if not database:
                raise

            if database.is_oauth2_enabled() and database.db_engine_spec.needs_oauth2(
                ex
            ):
                database.start_oauth2_dance()
            event_logger.log_with_context(
                action=get_log_connection_action(
                    "test_connection_error",
                    ssh_tunnel_properties,
                    ex,
                ),
                engine=engine_name,
            )
            errors = database.db_engine_spec.extract_errors(ex, self._context)
            if INVALID_DATABASE_NAME_REGEX.search(str(ex)):
                # A caller-supplied database/catalog name that the engine's
                # driver rejects outright (e.g. leading/trailing whitespace)
                # is an expected, caller-fixable input error -- not an
                # unanticipated Superset-side failure -- so route it through
                # the same dedicated, non-noisy bucket as other "test
                # connection failed because of bad input" cases instead of
                # the generic unexpected-error bucket.
                raise DatabaseTestConnectionInvalidDatabaseNameError(
                    errors, status=400
                ) from ex
            raise DatabaseTestConnectionUnexpectedError(errors) from ex

    def validate(self) -> None:
        if self._properties.get("ssh_tunnel"):
            if not is_feature_enabled("SSH_TUNNELING"):
                raise SSHTunnelingNotEnabledError()
            if not self._context.get("port"):
                raise SSHTunnelDatabasePortError()
