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
import ssl
from types import SimpleNamespace
from typing import Any

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.exc import (
    DBAPIError,
    NoSuchModuleError,
    OperationalError,
    ProgrammingError,
    TimeoutError as SQLAlchemyTimeoutError,
)
from sqlalchemy.orm.session import Session

from superset.commands.dataset.exceptions import MultiCatalogDisabledValidationError
from superset.commands.exceptions import CommandInvalidError, ForbiddenError
from superset.commands.importers.v1.errors import import_error_context, ImportAssetError
from superset.databases.error_provenance import mark_database_engine_error
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import OAuth2RedirectError, SupersetErrorException


def _connection_error(
    statement: str | None,
    params: Any,
    message: str,
    error_class: type[DBAPIError] = OperationalError,
) -> Exception:
    """Build an error marked like one from the imported connection's engine."""
    error = error_class(statement, params, Exception(message))
    mark_database_engine_error(SimpleNamespace(sqlalchemy_exception=error))
    return error


@pytest.mark.parametrize(
    "uri,message,expected",
    [
        (
            "postgresql://user@host/db",
            'password authentication failed for user "secret-user"',
            "credentials",
        ),
        (
            "mysql://user@host/db",
            "Access denied for user 'secret-user'@'private-host'",
            "credentials",
        ),
        (
            "postgresql://user@host/db",
            (
                'could not translate host name "private-host" to address: '
                "nodename nor servname provided, or not known"
            ),
            "could not reach",
        ),
        (
            "mysql://user@host/db",
            "Unknown MySQL server host 'private-host'",
            "could not reach",
        ),
        ("snowflake://user@host/db", "251006: Password is empty", "credentials"),
    ],
)
def test_database_import_error_is_actionable_and_redacted(
    uri: str, message: str, expected: str
) -> None:
    """Different engines provide safe instructions, without driver text or SQL."""
    cause = _connection_error(
        "SELECT 'secret-sql'", {"password": "secret-param"}, message
    )
    with pytest.raises(ImportAssetError) as caught:
        with import_error_context("databases/example.yaml", {"sqlalchemy_uri": uri}):
            raise cause
    assert expected in caught.value.message
    assert "databases/example.yaml" in caught.value.message
    assert "retry" in caught.value.message or "Test" in caught.value.message
    assert caught.value.status == 400
    assert caught.value.__cause__ is cause
    for secret in (
        "secret-sql",
        "secret-param",
        "secret-user",
        "private-host",
        message,
    ):
        assert secret not in caught.value.message


@pytest.mark.parametrize(
    "cause,expected,status",
    [
        (NoSuchModuleError("secret-driver-path"), "install the required driver", 400),
        (TimeoutError("secret-host"), "timed out", 400),
        (ssl.SSLError("secret-certificate"), "TLS connection failed", 400),
        (
            OAuth2RedirectError("secret-url", "secret-tab", "secret-redirect"),
            "sign in",
            400,
        ),
        (ForbiddenError("Cannot create charts."), "required access", 403),
        (MultiCatalogDisabledValidationError(), "default catalog", 400),
        (ValidationError("secret-config"), "configuration is invalid", 400),
    ],
)
def test_import_failure_has_context_and_next_step(
    cause: Exception, expected: str, status: int
) -> None:
    """Recognized failures retain useful status and omit internal details."""
    with pytest.raises(ImportAssetError) as caught:
        with import_error_context("datasets/example.yaml"):
            raise cause
    assert expected in caught.value.message
    assert "datasets/example.yaml" in caught.value.message
    assert "secret-" not in caught.value.message
    assert caught.value.status == status


def test_unknown_import_error_has_log_reference(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unexpected failure gives support a reference without exposing its text."""
    with caplog.at_level(logging.ERROR), pytest.raises(ImportAssetError) as caught:
        with import_error_context("charts/example.yaml"):
            raise RuntimeError("password=secret-token")
    reference = caught.value.message.split("Reference: ")[1]
    assert len(reference) == 32
    assert reference in caplog.text
    assert "Contact an administrator" in caught.value.message
    assert "secret-token" not in caught.value.message
    assert caught.value.status == 500


@pytest.mark.parametrize(
    "cause,config,expected_level",
    [
        (
            SQLAlchemyTimeoutError("QueuePool limit of size 5 reached"),
            {},
            logging.ERROR,
        ),
        (
            _connection_error("SELECT 1", {}, "secret-driver-text", ProgrammingError),
            {"sqlalchemy_uri": "postgresql://user@host/db"},
            logging.ERROR,
        ),
        (TimeoutError("secret-host"), {}, logging.WARNING),
        (ForbiddenError("Cannot create charts."), {}, logging.WARNING),
        (
            _connection_error(
                "SELECT 1",
                {},
                'password authentication failed for user "secret-user"',
            ),
            {"sqlalchemy_uri": "postgresql://user@host/db"},
            logging.WARNING,
        ),
    ],
)
def test_client_error_log_level_follows_failure_origin(
    caplog: pytest.LogCaptureFixture,
    cause: Exception,
    config: dict[str, str],
    expected_level: int,
) -> None:
    """Server-side failures keep a 400 but log at ERROR; other 4xx log a warning."""
    with caplog.at_level(logging.WARNING), pytest.raises(ImportAssetError) as caught:
        with import_error_context("databases/example.yaml", config):
            raise cause
    assert caught.value.status == (403 if isinstance(cause, ForbiddenError) else 400)
    records = [r for r in caplog.records if "Import failed for" in r.getMessage()]
    assert [r.levelno for r in records] == [expected_level]


def test_import_password_prompt_is_preserved() -> None:
    """Structured credential validation must still reach the existing dialog."""
    cause = CommandInvalidError(
        exceptions=[
            ValidationError(
                {
                    "databases/example.yaml": {
                        "_schema": ["Must provide a password for the database"]
                    }
                }
            )
        ]
    )
    with pytest.raises(CommandInvalidError) as caught:
        with import_error_context("dashboard bundle"):
            raise cause
    assert caught.value is cause


@pytest.mark.parametrize(
    "error_type,expected",
    [
        (SupersetErrorType.CONNECTION_INVALID_PASSWORD_ERROR, "credentials"),
        (SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR, "grant access"),
        (SupersetErrorType.CONNECTION_UNKNOWN_DATABASE_ERROR, "Check that it exists"),
        (SupersetErrorType.CONNECTION_HOST_DOWN_ERROR, "could not reach"),
    ],
)
def test_structured_database_error_uses_safe_recovery(
    error_type: SupersetErrorType, expected: str
) -> None:
    """Engine-specific metadata never leaks into the response."""
    cause = SupersetErrorException(
        SupersetError(
            message="secret-driver-message",
            error_type=error_type,
            level=ErrorLevel.ERROR,
            extra={"password": "secret-value"},
        )
    )
    with pytest.raises(ImportAssetError) as caught:
        with import_error_context("databases/example.yaml"):
            raise cause
    assert expected in caught.value.message
    assert "secret-" not in caught.value.message


def test_import_error_retains_engine_after_config_is_consumed() -> None:
    """Database import removes the URI before permission discovery can fail."""
    config = {"sqlalchemy_uri": "postgresql://user@host/db"}

    def fail_after_consuming_config() -> None:
        with import_error_context("databases/example.yaml", config):
            config.pop("sqlalchemy_uri")
            raise _connection_error(
                None,
                None,
                'password authentication failed for user "hidden-user"',
            )

    with pytest.raises(ImportAssetError) as caught:
        fail_after_consuming_config()
    assert "rejected the connection credentials" in caught.value.message
    assert "hidden-user" not in caught.value.message


@pytest.mark.parametrize(
    "driver", ["trino", "pyhive.presto", "snowflake.connector.errors"]
)
@pytest.mark.parametrize("failure", ["connection", "tls", "authentication"])
def test_http_driver_failures(driver: str, failure: str) -> None:
    """Real optional driver wrappers retain HTTP transport recovery and redact URLs."""
    from requests import exceptions, Response

    module = pytest.importorskip(driver)
    transport: Exception
    if failure == "connection":
        transport = exceptions.ConnectionError("https://secret-host/?password=secret")
        expected = "could not reach"
    elif failure == "tls":
        transport = exceptions.SSLError("secret-certificate")
        expected = "TLS connection failed"
    else:
        response = Response()
        response.status_code = 401
        transport = exceptions.HTTPError("secret-token", response=response)
        expected = "credentials"
    if driver == "trino":
        cause = module.exceptions.TrinoConnectionError("failed to execute: secret")
        uri = "trino://user@host/catalog"
    elif driver == "pyhive.presto":
        cause = module.DatabaseError(transport)
        uri = "presto://user@host/catalog"
    else:
        cause = module.OperationalError(msg="secret-account", errno=250003)
        uri = "snowflake://user@host/db"
    cause.__context__ = transport
    with pytest.raises(ImportAssetError) as caught:
        with import_error_context("databases/example.yaml", {"sqlalchemy_uri": uri}):
            raise cause
    assert expected in caught.value.message
    assert caught.value.status == 400
    assert "secret" not in caught.value.message


def test_snowflake_connection_failure_without_transport_cause() -> None:
    """A connector's standalone connection error still has account-specific advice."""
    errors = pytest.importorskip("snowflake.connector.errors")
    cause = errors.OperationalError(
        msg="secret-account failed to connect", errno=250001
    )
    with pytest.raises(ImportAssetError) as caught:
        with import_error_context(
            "databases/example.yaml", {"sqlalchemy_uri": "snowflake://user@host/db"}
        ):
            raise cause
    assert caught.value.status == 400
    assert "account identifier" in caught.value.message
    assert "secret-account" not in caught.value.message


def test_trino_auth_failure_without_transport_cause() -> None:
    """Trino's authentication wrapper has a credential recovery step."""
    errors = pytest.importorskip("trino.exceptions")
    with pytest.raises(ImportAssetError) as caught:
        with import_error_context(
            "databases/example.yaml", {"sqlalchemy_uri": "trino://user@host/catalog"}
        ):
            raise errors.TrinoAuthError("secret-token")
    assert caught.value.status == 400
    assert "credentials" in caught.value.message
    assert "secret-token" not in caught.value.message


def test_metadata_database_error_is_not_a_connection_problem(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    A database error that did not come from a Database connection's engine,
    such as a write timeout on Superset's metadata storage, stays a 500 with a
    reference, logged at ERROR, instead of sending the user to check the
    destination connection.
    """
    cause = OperationalError(
        "INSERT INTO dbs (database_name) VALUES ('secret-sql')",
        {},
        Exception("canceling statement due to statement timeout"),
    )
    with caplog.at_level(logging.WARNING), pytest.raises(ImportAssetError) as caught:
        with import_error_context(
            "databases/example.yaml", {"sqlalchemy_uri": "postgresql://user@host/db"}
        ):
            raise cause
    assert caught.value.status == 500
    records = [r for r in caplog.records if "Import failed for" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.ERROR]
    assert "An unexpected error occurred" in caught.value.message
    assert "Reference: " in caught.value.message
    assert "connection" not in caught.value.message
    assert "secret-sql" not in caught.value.message
    assert caught.value.__cause__ is cause


@pytest.mark.parametrize("can_access", [True, False])
def test_unmarked_database_error_with_stored_connection_stays_500(
    mocker: MockerFixture,
    session: Session,
    caplog: pytest.LogCaptureFixture,
    can_access: bool,
) -> None:
    """
    A database error no Database engine marked stays a 500 logged at ERROR when
    the file matches a stored connection, whether or not the caller can access it.
    """
    from superset import db, security_manager
    from superset.models.core import Database

    Database.metadata.create_all(db.session.get_bind())
    uuid = "b8a1ccd3-779d-4ab7-8ad8-9ab119d7fe89"
    db.session.add(
        Database(
            database_name="stored-name",
            sqlalchemy_uri="postgresql://user@stored-host/db",
            uuid=uuid,
        )
    )
    db.session.flush()
    mocker.patch.object(
        security_manager, "can_access_database", return_value=can_access
    )
    config = {
        "uuid": uuid,
        "database_name": "imported-name",
        "sqlalchemy_uri": "mysql://user@host/db",
    }
    cause = OperationalError(
        "INSERT INTO tables", {}, Exception("Access denied for user 'hidden-user'")
    )
    with caplog.at_level(logging.WARNING), pytest.raises(ImportAssetError) as caught:
        with import_error_context("datasets/example.yaml", config):
            raise cause
    assert caught.value.status == 500
    records = [r for r in caplog.records if "Import failed for" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.ERROR]
    assert "An unexpected error occurred" in caught.value.message
    assert "credentials" not in caught.value.message
    assert "hidden-" not in caught.value.message


@pytest.mark.parametrize(
    "can_access,expected_name,expected_recovery,expected_level",
    [
        # The caller can access the matched connection, so its name and engine
        # describe the failure.
        (True, "stored-name", "A database operation failed", logging.ERROR),
        # Otherwise the imported file's own name and engine describe it. The
        # failure still came from the stored connection, so with these
        # differing engines the log level matches the accessible case.
        (
            False,
            "imported-name",
            "rejected the connection credentials",
            logging.ERROR,
        ),
    ],
)
def test_existing_connection_context_follows_database_access(
    mocker: MockerFixture,
    session: Session,
    caplog: pytest.LogCaptureFixture,
    can_access: bool,
    expected_name: str,
    expected_recovery: str,
    expected_level: int,
) -> None:
    """A connection matched by UUID supplies its name and URI under one check."""
    from superset import db, security_manager
    from superset.models.core import Database

    Database.metadata.create_all(db.session.get_bind())
    uuid = "b8a1ccd3-779d-4ab7-8ad8-9ab119d7fe89"
    db.session.add(
        Database(
            database_name="stored-name",
            sqlalchemy_uri="postgresql://user@stored-host/db",
            uuid=uuid,
        )
    )
    db.session.flush()
    mocker.patch.object(
        security_manager, "can_access_database", return_value=can_access
    )
    config = {
        "uuid": uuid,
        "database_name": "imported-name",
        "sqlalchemy_uri": "mysql://user@host/db",
    }
    # Only the MySQL engine spec recognizes this driver message, so the
    # recovery text shows which URI classified the failure.
    cause = _connection_error(
        None, None, "Access denied for user 'hidden-user'@'hidden-host'"
    )
    with caplog.at_level(logging.WARNING), pytest.raises(ImportAssetError) as caught:
        with import_error_context("datasets/example.yaml", config):
            raise cause
    assert caught.value.status == 400
    records = [r for r in caplog.records if "Import failed for" in r.getMessage()]
    assert [r.levelno for r in records] == [expected_level]
    assert f'(database "{expected_name}")' in caught.value.message
    assert expected_recovery in caught.value.message
    assert "hidden-" not in caught.value.message
    assert "stored-host" not in caught.value.message


@pytest.mark.parametrize(
    "stored_uri,matched,can_access,cause,expected_name,expected_level",
    [
        # Same engine, classified driver error, matched connection accessible:
        # the stored URI classifies it as a credentials problem the caller can
        # fix, so it logs a warning.
        pytest.param(
            "mysql://user@stored-host/db",
            True,
            True,
            "access-denied",
            "stored-name",
            logging.WARNING,
            id="accessible-classified",
        ),
        # The same failure when the caller can't access the matched connection
        # logs at ERROR: they can't repair that connection.
        pytest.param(
            "mysql://user@stored-host/db",
            True,
            False,
            "access-denied",
            "imported-name",
            logging.ERROR,
            id="inaccessible-classified",
        ),
        # A failure that isn't a driver error keeps its usual level even when
        # the matched connection is inaccessible.
        pytest.param(
            "postgresql://user@stored-host/db",
            True,
            False,
            "forbidden",
            "imported-name",
            logging.WARNING,
            id="inaccessible-not-driver",
        ),
        # No connection matches the UUID: the imported file describes the
        # failure, and no access check runs.
        pytest.param(
            "postgresql://user@stored-host/db",
            False,
            True,
            "access-denied",
            "imported-name",
            logging.WARNING,
            id="unmatched-uuid",
        ),
    ],
)
def test_existing_connection_log_level_and_context(
    mocker: MockerFixture,
    session: Session,
    caplog: pytest.LogCaptureFixture,
    stored_uri: str,
    matched: bool,
    can_access: bool,
    cause: str,
    expected_name: str,
    expected_level: int,
) -> None:
    """Pin the log level, name and log detail for each UUID match state."""
    from superset import db, security_manager
    from superset.models.core import Database

    Database.metadata.create_all(db.session.get_bind())
    stored_id = 987654
    db.session.add(
        Database(
            id=stored_id,
            database_name="stored-name",
            sqlalchemy_uri=stored_uri,
            uuid="b8a1ccd3-779d-4ab7-8ad8-9ab119d7fe89",
        )
    )
    db.session.flush()
    can_access_database = mocker.patch.object(
        security_manager, "can_access_database", return_value=can_access
    )
    config = {
        "uuid": (
            "b8a1ccd3-779d-4ab7-8ad8-9ab119d7fe89"
            if matched
            else "0f5f3d0e-2c1a-4b7e-9d3c-5a6b7c8d9e0f"
        ),
        "database_name": "imported-name",
        "sqlalchemy_uri": "mysql://user@host/db",
    }
    error = (
        ForbiddenError("Cannot create charts.")
        if cause == "forbidden"
        else _connection_error(
            None, None, "Access denied for user 'hidden-user'@'hidden-host'"
        )
    )
    with caplog.at_level(logging.WARNING), pytest.raises(ImportAssetError) as caught:
        with import_error_context("datasets/example.yaml", config):
            raise error
    assert caught.value.status == (403 if cause == "forbidden" else 400)
    assert can_access_database.called is matched
    records = [r for r in caplog.records if "Import failed for" in r.getMessage()]
    assert [r.levelno for r in records] == [expected_level]
    message = caught.value.message
    assert f'(database "{expected_name}")' in message
    if expected_name != "stored-name":
        assert "stored-name" not in message
    assert "stored-host" not in message
    assert "hidden-" not in message
    # Only the server log names the matched connection the caller can't see.
    stand_in = matched and not can_access
    assert (f"connection id {stored_id}" in records[0].getMessage()) is stand_in
    assert str(stored_id) not in message
    assert "connection id" not in message
