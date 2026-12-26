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
from functools import partial
from typing import Any, Optional

from flask import current_app as app
from flask_appbuilder.models.sqla import Model
from marshmallow import ValidationError
from sqlalchemy.exc import DBAPIError, IntegrityError

from superset import db
from superset.commands.base import BaseCommand
from superset.commands.database.exceptions import (
    DatabaseConnectionFailedError,
    DatabaseCreateFailedError,
    DatabaseExistsValidationError,
    DatabaseInvalidError,
    DatabaseRequiredFieldValidationError,
    MissingOAuth2TokenError,
)
from superset.commands.database.ssh_tunnel.exceptions import (
    SSHTunnelCreateFailedError,
    SSHTunnelDatabasePortError,
    SSHTunnelHostKeyVerificationError,
    SSHTunnelingNotEnabledError,
    SSHTunnelInvalidError,
)
from superset.commands.database.test_connection import TestConnectionDatabaseCommand
from superset.commands.database.utils import add_permissions
from superset.daos.database import DatabaseDAO
from superset.databases.utils import make_url_safe
from superset.exceptions import OAuth2RedirectError, SupersetErrorsException
from superset.extensions import event_logger
from superset.models.core import Database
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)
stats_logger = app.config["STATS_LOGGER"]


class CreateDatabaseCommand(BaseCommand):
    def __init__(self, data: dict[str, Any]):
        self._properties = data.copy()

    @transaction(on_error=partial(on_error, reraise=DatabaseCreateFailedError))
    def run(self) -> Model:  # noqa: C901
        self.validate()

        if "sqlalchemy_uri" not in self._properties:
            raise DatabaseRequiredFieldValidationError("sqlalchemy_uri")

        url = make_url_safe(self._properties["sqlalchemy_uri"])
        engine = url.get_backend_name()

        try:
            # Test connection before starting create transaction
            TestConnectionDatabaseCommand(self._properties).run()
        except OAuth2RedirectError:
            # If we can't connect to the database due to an OAuth2 error we can still
            # save the database. Later, the user can sync permissions when setting up
            # data access rules.
            return self._create_database()
        except (
            SupersetErrorsException,
            SSHTunnelingNotEnabledError,
            SSHTunnelDatabasePortError,
            SSHTunnelHostKeyVerificationError,
        ) as ex:
            event_logger.log_with_context(
                action=f"db_creation_failed.{ex.__class__.__name__}",
                engine=engine,
            )
            # So we can show the original message
            raise
        except Exception as ex:
            event_logger.log_with_context(
                action=f"db_creation_failed.{ex.__class__.__name__}",
                engine=engine,
            )
            raise DatabaseConnectionFailedError() from ex

        try:
            # create database and associated schema/catalog permissions
            database = self._create_database()
            try:
                add_permissions(database)
            except (OAuth2RedirectError, MissingOAuth2TokenError):
                # The connection test ran on the connection's own settings, but
                # listing catalogs and schemas runs through impersonation as the
                # creating admin, who has no OAuth2 token yet. The connection is
                # valid; as on update, permissions sync when access is first set
                # up. Failing here reported a 422 while starting the OAuth2 flow
                # had already committed the row.
                pass
            except DBAPIError as ex:
                # Listing catalogs/schemas to sync permissions can fail for
                # reasons that are really connection/config issues rather than
                # bugs (eg, a Snowflake connection string that doesn't specify
                # a default database, so `get_all_catalog_names` can't run
                # `SELECT ... FROM information_schema.databases` without a
                # current database selected). Treat this the same as a failed
                # connection test: a 422 for the user, logged as a warning
                # instead of an unhandled-looking error (customer-config
                # issue, not a code bug).
                logger.warning(
                    "Could not list catalogs/schemas while syncing permissions "
                    "for database %s: %s",
                    engine,
                    ex,
                )
                raise DatabaseConnectionFailedError() from ex
        except (
            SSHTunnelInvalidError,
            SSHTunnelCreateFailedError,
            SSHTunnelingNotEnabledError,
            SSHTunnelDatabasePortError,
        ) as ex:
            event_logger.log_with_context(
                action=f"db_creation_failed.{ex.__class__.__name__}.ssh_tunnel",
                engine=engine,
            )
            # So we can show the original message
            raise
        except DatabaseConnectionFailedError:
            # Already logged (as a warning) and reported with its own message
            # above; don't let the generic handler below re-wrap it as an
            # opaque, error-logged DatabaseCreateFailedError.
            raise
        except DatabaseInvalidError:
            # Validation errors (e.g. a duplicate name caught by the unique
            # constraint) keep their 422 response instead of becoming a 500.
            raise
        except Exception as ex:
            event_logger.log_with_context(
                action=f"db_creation_failed.{ex.__class__.__name__}",
                engine=engine,
            )
            raise DatabaseCreateFailedError() from ex

        return database

    def validate(self) -> None:
        exceptions: list[ValidationError] = []

        sqlalchemy_uri: Optional[str] = self._properties.get("sqlalchemy_uri")
        if not sqlalchemy_uri:
            exceptions.append(DatabaseRequiredFieldValidationError("sqlalchemy_uri"))

        database_name: Optional[str] = self._properties.get("database_name")
        if not database_name:
            exceptions.append(DatabaseRequiredFieldValidationError("database_name"))

        if exceptions:
            exception = DatabaseInvalidError()
            exception.extend(exceptions)
            event_logger.log_with_context(
                # pylint: disable=consider-using-f-string
                action="db_connection_failed.{}.{}".format(
                    exception.__class__.__name__,
                    ".".join(exception.get_list_classnames()),
                )
            )
            raise exception

    def _create_database(self) -> Database:
        # when creating a new database we don't need to unmask encrypted extra
        self._properties["encrypted_extra"] = self._properties.pop(
            "masked_encrypted_extra",
            "{}",
        )

        database = DatabaseDAO.create(attributes=self._properties)
        database.set_sqlalchemy_uri(database.sqlalchemy_uri)

        try:
            # Surface the INSERT here rather than at the transaction decorator's
            # commit, so a duplicate name can be reported as a validation error.
            db.session.flush()
        except IntegrityError as ex:
            # Only a name collision becomes the validation error; anything else
            # (e.g. a client-supplied ``uuid`` already in use) keeps its own path.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            name = self._properties.get("database_name")
            if name and not DatabaseDAO.validate_uniqueness(name):
                raise DatabaseInvalidError(
                    exceptions=[DatabaseExistsValidationError()]
                ) from ex
            raise

        return database
