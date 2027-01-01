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

# pylint: disable=unused-argument, import-outside-toplevel, line-too-long, invalid-name

from __future__ import annotations

import base64
from datetime import datetime
from io import BytesIO
from typing import Any
from unittest.mock import ANY, Mock
from uuid import UUID
from zipfile import is_zipfile, ZipFile

import pytest
import sshtunnel
import yaml
from flask import current_app
from flask.testing import FlaskClient
from freezegun import freeze_time
from pytest_mock import MockerFixture
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm.session import Session
from werkzeug.test import TestResponse

from superset import db
from superset.commands.database.uploaders.base import UploadCommand
from superset.commands.database.uploaders.columnar_reader import ColumnarReader
from superset.commands.database.uploaders.csv_reader import CSVReader
from superset.commands.database.uploaders.excel_reader import ExcelReader
from superset.constants import PASSWORD_MASK
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import OAuth2RedirectError, SupersetSecurityException
from superset.sql.parse import Partition, Table
from superset.superset_typing import OAuth2State
from superset.utils import json
from superset.utils.oauth2 import encode_oauth2_state
from tests.unit_tests.conftest import with_feature_flags
from tests.unit_tests.fixtures.common import (
    create_columnar_file,
    create_csv_file,
    create_excel_file,
    make_zip_with_bad_directory_offset,
    make_zip_with_bad_utf8_name,
)


def test_filter_by_uuid(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that we can filter databases by UUID.

    Note: this functionality is not used by the Superset UI, but is needed by 3rd
    party tools that use the Superset API. If this tests breaks, please make sure
    that the functionality is properly deprecated between major versions with
    enough warning so that tools can be adapted.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session

    # create table for databases
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    db.session.add(
        Database(
            database_name="my_db",
            sqlalchemy_uri="sqlite://",
            uuid=UUID("7c1b7880-a59d-47cd-8bf1-f1eb8d2863cb"),
        )
    )
    db.session.commit()

    response = client.get(
        "/api/v1/database/?q=(filters:!((col:uuid,opr:eq,value:"
        "%277c1b7880-a59d-47cd-8bf1-f1eb8d2863cb%27)))"
    )
    assert response.status_code == 200

    payload = response.json
    assert len(payload["result"]) == 1
    assert payload["result"][0]["uuid"] == "7c1b7880-a59d-47cd-8bf1-f1eb8d2863cb"


def test_post_with_uuid(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that we can set the database UUID when creating it.
    """
    from superset.models.core import Database

    # create table for databases
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    response = client.post(
        "/api/v1/database/",
        json={
            "database_name": "my_db",
            "sqlalchemy_uri": "sqlite://",
            "uuid": "7c1b7880-a59d-47cd-8bf1-f1eb8d2863cb",
        },
    )
    assert response.status_code == 201

    # check that response includes UUID
    payload = response.json
    assert payload["result"]["uuid"] == "7c1b7880-a59d-47cd-8bf1-f1eb8d2863cb"

    database = session.query(Database).one()
    assert database.uuid == UUID("7c1b7880-a59d-47cd-8bf1-f1eb8d2863cb")


@pytest.mark.parametrize("body", [[], "abc", 5, None, True])
def test_post_non_object_body_is_rejected(
    session: Session,
    client: Any,
    full_api_access: None,
    body: Any,
) -> None:
    """
    A request body that is valid JSON but not an object is rejected with a 4xx
    instead of crashing with a 500.
    """
    from superset.models.core import Database

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    response = client.post("/api/v1/database/", json=body)

    assert 400 <= response.status_code < 500
    assert session.query(Database).count() == 0


@pytest.mark.parametrize("method", ["POST", "PUT"])
@pytest.mark.parametrize("engine", ["bigquery", "gsheets"])
@pytest.mark.parametrize("credential_type", ["oauth2", "service_account"])
def test_write_response_masks_encrypted_extra(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    method: str,
    engine: str,
    credential_type: str,
) -> None:
    """Mask write responses without changing stored or round-tripped credentials."""
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch("superset.utils.log.DBEventLogger.log")
    # Keep the real commands and persistence, but avoid external connections and
    # permission synchronization, which require a live database and user.
    mocker.patch("superset.commands.database.create.TestConnectionDatabaseCommand.run")
    mocker.patch("superset.commands.database.create.add_permissions")
    mocker.patch("superset.commands.database.update.SyncPermissionsCommand.run")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    mocker.patch.object(Database, "get_default_catalog", return_value=None)
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value=engine)

    if credential_type == "oauth2":
        credential_key = "oauth2_client_info"
        sensitive_field = "secret"
        credentials = {
            "id": "test-client",
            "secret": "test-client-secret",
            "scope": "test-scope",
            "authorization_request_uri": "https://example.com/authorize",
            "token_request_uri": "https://example.com/token",
        }
    else:
        credential_key = (
            "credentials_info" if engine == "bigquery" else "service_account_info"
        )
        sensitive_field = "private_key"
        credentials = {
            "type": "service_account",
            "project_id": "test-project",
            "private_key": "test-private-key",
        }
    encrypted_extra = {credential_key: credentials}
    payload = {
        "database_name": "test_database",
        "sqlalchemy_uri": f"{engine}://",
        "masked_encrypted_extra": json.dumps(encrypted_extra),
    }
    url = "/api/v1/database/"
    if method == "PUT":
        database = Database(
            database_name="test_database",
            sqlalchemy_uri=f"{engine}://",
            encrypted_extra="{}",
        )
        session.add(database)
        session.commit()
        url += str(database.id)

    response = client.open(url, method=method, json=payload)
    assert response.status_code == (201 if method == "POST" else 200)
    database_id = response.json["id"]
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert json.loads(stored.encrypted_extra) == encrypted_extra

    masked_extra = response.json["result"]["masked_encrypted_extra"]
    assert json.loads(masked_extra) == {
        credential_key: {**credentials, sensitive_field: "XXXXXXXXXX"}
    }
    assert credentials[sensitive_field] not in response.get_data(as_text=True)

    # Saving the masked response must preserve the original secret.
    response = client.put(
        f"/api/v1/database/{database_id}",
        json={"masked_encrypted_extra": masked_extra},
    )
    assert response.status_code == 200
    assert json.loads(response.json["result"]["masked_encrypted_extra"]) == json.loads(
        masked_extra
    )
    session.expire_all()
    assert json.loads(stored.encrypted_extra) == encrypted_extra


def test_password_mask(
    mocker: MockerFixture,
    app: Any,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that sensitive information is masked.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session

    # create table for databases
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    database = Database(
        uuid=UUID("02feae18-2dd6-4bb4-a9c0-49e9d4f29d58"),
        database_name="my_database",
        sqlalchemy_uri="gsheets://",
        encrypted_extra=json.dumps(
            {
                "service_account_info": {
                    "type": "service_account",
                    "project_id": "black-sanctum-314419",
                    "private_key_id": "259b0d419a8f840056158763ff54d8b08f7b8173",
                    "private_key": "SECRET",
                    "client_email": "google-spreadsheets-demo-servi@black-sanctum-314419.iam.gserviceaccount.com",  # noqa: E501
                    "client_id": "114567578578109757129",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                    "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/google-spreadsheets-demo-servi%40black-sanctum-314419.iam.gserviceaccount.com",
                },
            }
        ),
    )
    db.session.add(database)
    db.session.commit()

    # mock the lookup so that we don't need to include the driver
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="gsheets")
    mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get("/api/v1/database/1/connection")

    # check that private key is masked
    assert (
        response.json["result"]["parameters"]["service_account_info"]["private_key"]
        == "XXXXXXXXXX"
    )
    assert "encrypted_extra" not in response.json["result"]


def test_database_connection(
    mocker: MockerFixture,
    app: Any,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that connection info is only returned in ``api/v1/database/${id}/connection``.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session

    # create table for databases
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    database = Database(
        uuid=UUID("02feae18-2dd6-4bb4-a9c0-49e9d4f29d58"),
        database_name="my_database",
        sqlalchemy_uri="gsheets://",
        encrypted_extra=json.dumps(
            {
                "service_account_info": {
                    "type": "service_account",
                    "project_id": "black-sanctum-314419",
                    "private_key_id": "259b0d419a8f840056158763ff54d8b08f7b8173",
                    "private_key": "SECRET",
                    "client_email": "google-spreadsheets-demo-servi@black-sanctum-314419.iam.gserviceaccount.com",  # noqa: E501
                    "client_id": "114567578578109757129",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                    "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/google-spreadsheets-demo-servi%40black-sanctum-314419.iam.gserviceaccount.com",
                },
            }
        ),
    )
    db.session.add(database)
    db.session.commit()

    # mock the lookup so that we don't need to include the driver
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="gsheets")
    mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get("/api/v1/database/1/connection")
    assert response.json == {
        "id": 1,
        "result": {
            "allow_ctas": False,
            "allow_cvas": False,
            "allow_dml": False,
            "allow_file_upload": False,
            "allow_run_async": False,
            "backend": "gsheets",
            "cache_timeout": None,
            "configuration_method": "sqlalchemy_form",
            "database_name": "my_database",
            "driver": "gsheets",
            "engine_information": {
                "oauth2_enabled": False,
                "disable_ssh_tunneling": True,
                "encrypted_extra_expirations": {},
                "encrypted_extra_sensitive_fields": {
                    "$.service_account_info.private_key": (
                        "Service Account Private Key"
                    ),
                },
                "supports_dynamic_catalog": False,
                "supports_file_upload": True,
                "supports_oauth2": True,
                "supports_offset": True,
                "supports_partition_filter_mapping": False,
                "partition_value_transform_default": None,
                "supports_schemas": True,
                "identifier_quote": {
                    "start": '"',
                    "end": '"',
                    "escape_by_doubling": True,
                },
            },
            "expose_in_sqllab": True,
            "extra": '{\n    "metadata_params": {},\n    "engine_params": {},\n    "metadata_cache_timeout": {},\n    "schemas_allowed_for_file_upload": []\n}\n',  # noqa: E501
            "force_ctas_schema": None,
            "id": 1,
            "impersonate_user": False,
            "is_managed_externally": False,
            "masked_encrypted_extra": json.dumps(
                {
                    "service_account_info": {
                        "type": "service_account",
                        "project_id": "black-sanctum-314419",
                        "private_key_id": "259b0d419a8f840056158763ff54d8b08f7b8173",  # noqa: E501
                        "private_key": "XXXXXXXXXX",
                        "client_email": "google-spreadsheets-demo-servi@black-sanctum-314419.iam.gserviceaccount.com",  # noqa: E501
                        "client_id": "114567578578109757129",
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                        "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/google-spreadsheets-demo-servi%40black-sanctum-314419.iam.gserviceaccount.com",
                    }
                }
            ),
            "parameters": {
                "service_account_info": {
                    "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "client_email": "google-spreadsheets-demo-servi@black-sanctum-314419.iam.gserviceaccount.com",  # noqa: E501
                    "client_id": "114567578578109757129",
                    "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/google-spreadsheets-demo-servi%40black-sanctum-314419.iam.gserviceaccount.com",
                    "private_key": "XXXXXXXXXX",
                    "private_key_id": "259b0d419a8f840056158763ff54d8b08f7b8173",
                    "project_id": "black-sanctum-314419",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "type": "service_account",
                }
            },
            "parameters_schema": {
                "properties": {
                    "catalog": {"type": "object"},
                    "oauth2_client_info": {
                        "default": {
                            "authorization_request_uri": "https://accounts.google.com/o/oauth2/v2/auth",
                            "scope": (
                                "https://www.googleapis.com/auth/drive.readonly "
                                "https://www.googleapis.com/auth/spreadsheets "
                                "https://spreadsheets.google.com/feeds"
                            ),
                            "token_request_uri": "https://oauth2.googleapis.com/token",
                        },
                        "description": "OAuth2 client information",
                        "nullable": True,
                        "type": "string",
                        "x-encrypted-extra": True,
                    },
                    "service_account_info": {
                        "description": "Contents of GSheets JSON credentials.",
                        "type": "string",
                        "x-encrypted-extra": True,
                    },
                },
                "type": "object",
            },
            "server_cert": None,
            "sqlalchemy_uri": "gsheets://",
            "ssh_tunnel": None,
            "uuid": "02feae18-2dd6-4bb4-a9c0-49e9d4f29d58",
        },
    }

    response = client.get("/api/v1/database/1")
    assert response.json == {
        "id": 1,
        "result": {
            "allow_ctas": False,
            "allow_cvas": False,
            "allow_dml": False,
            "allow_file_upload": False,
            "allow_run_async": False,
            "backend": "gsheets",
            "cache_timeout": None,
            "configuration_method": "sqlalchemy_form",
            "database_name": "my_database",
            "driver": "gsheets",
            "engine_information": {
                "oauth2_enabled": False,
                "disable_ssh_tunneling": True,
                "encrypted_extra_sensitive_fields": {
                    "$.embedded_credentials.password": "Embedded guest password",
                    "$.embedded_credentials.privatekey_body": (
                        "Embedded guest private key (PEM)"
                    ),
                    "$.embedded_credentials.privatekey_pass": (
                        "Embedded guest private key passphrase"
                    ),
                    "$.oauth2_client_info.secret": "OAuth2 Client Secret",
                    "$.service_account_info.private_key": (
                        "Service Account Private Key"
                    ),
                },
                "supports_dynamic_catalog": False,
                "supports_file_upload": True,
                "supports_oauth2": True,
                "supports_offset": True,
                "supports_partition_filter_mapping": False,
                "partition_value_transform_default": None,
                "supports_schemas": True,
                "identifier_quote": {
                    "start": '"',
                    "end": '"',
                    "escape_by_doubling": True,
                },
            },
            "expose_in_sqllab": True,
            "force_ctas_schema": None,
            "id": 1,
            "impersonate_user": False,
            "is_managed_externally": False,
            "uuid": "02feae18-2dd6-4bb4-a9c0-49e9d4f29d58",
        },
    }


JWT_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzZXJ2aWNlIn0.c2lnbmF0dXJlabcde"  # noqa: S105


def add_druid_database(session: Session, encrypted_extra: str) -> None:
    """
    Store a Druid database with the given ``encrypted_extra``.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    db.session.add(
        Database(
            database_name="my_druid",
            sqlalchemy_uri="druid://localhost:8082/druid/v2/sql/",
            encrypted_extra=encrypted_extra,
        )
    )
    db.session.commit()


def test_encrypted_extra_hints(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    The endpoint returns a hint per sensitive field and never the value itself.
    """
    add_druid_database(
        session,
        json.dumps(
            {
                "connect_args": {
                    "scheme": "https",
                    "jwt": JWT_TOKEN,
                    "password": "hunter2",
                }
            }
        ),
    )
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get("/api/v1/database/1/encrypted_extra_hints/")

    assert response.status_code == 200
    assert response.json == {
        "result": [
            {
                "path": "$.connect_args.jwt",
                "label": "JWT Token",
                "suffix": "abcde",
                "expires_at": None,
                "expired": None,
            },
            {
                "path": "$.connect_args.password",
                "label": "Password",
                "suffix": None,
                "expires_at": None,
                "expired": None,
            },
        ]
    }
    assert all(
        set(hint) == {"path", "label", "suffix", "expires_at", "expired"}
        for hint in response.json["result"]
    )
    assert JWT_TOKEN.encode() not in response.data
    assert b"hunter2" not in response.data

    event_log.assert_called_once()
    assert event_log.call_args.args[1] == "DatabaseRestApi.encrypted_extra_hints"
    assert event_log.call_args.kwargs["records"][0]["pk"] == 1
    assert JWT_TOKEN not in str(event_log.call_args)
    assert "hunter2" not in str(event_log.call_args)


def jwt_with_claims(claims: dict[str, Any]) -> str:
    """
    An HS256-shaped token carrying ``claims``, with a fake but decodable signature
    that ends in ``abcde``.
    """
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=")
    return f"eyJhbGciOiJIUzI1NiJ9.{payload.decode()}.c2lnbmF0dXJlXYZabcde"


@freeze_time("2026-11-05T12:00:00Z")
@pytest.mark.parametrize(
    "expires_at,expired",
    [("2027-01-04T12:00:00+00:00", False), ("2026-11-04T12:00:00+00:00", True)],
)
def test_encrypted_extra_hints_jwt_expiry(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    expires_at: str,
    expired: bool,
) -> None:
    """
    A stored JWT's hint says when its exp claim expires; no other claim is returned.
    """
    exp = int(datetime.fromisoformat(expires_at).timestamp())
    token = jwt_with_claims(
        {"sub": "service-account", "email": "owner@example.com", "exp": exp}
    )
    add_druid_database(session, json.dumps({"connect_args": {"jwt": token}}))
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get("/api/v1/database/1/encrypted_extra_hints/")

    assert response.status_code == 200
    assert response.json == {
        "result": [
            {
                "path": "$.connect_args.jwt",
                "label": "JWT Token",
                "suffix": "abcde",
                "expires_at": expires_at,
                "expired": expired,
            }
        ]
    }
    assert token.encode() not in response.data
    assert b"service-account" not in response.data
    assert b"owner@example.com" not in response.data
    assert str(exp).encode() not in response.data


def test_encrypted_extra_hints_only_declared_keys(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Keys outside path, label and suffix never reach the response, not even a
    length.
    """
    from superset.db_engine_specs.druid import DruidEngineSpec

    add_druid_database(session, json.dumps({"connect_args": {"jwt": JWT_TOKEN}}))
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch.object(
        DruidEngineSpec,
        "encrypted_extra_hints",
        return_value=[
            {
                "path": "$.connect_args.jwt",
                "label": "JWT Token",
                "suffix": "abcde",
                "length": len(JWT_TOKEN),
                "expires_at": None,
                "expired": None,
                "value": JWT_TOKEN,
            }
        ],
    )

    response = client.get("/api/v1/database/1/encrypted_extra_hints/")

    assert response.status_code == 200
    assert response.json == {
        "result": [
            {
                "path": "$.connect_args.jwt",
                "label": "JWT Token",
                "suffix": "abcde",
                "expires_at": None,
                "expired": None,
            }
        ]
    }


@pytest.mark.parametrize("hint_chars", [0, -3])
def test_encrypted_extra_hints_disabled(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    hint_chars: int,
) -> None:
    """
    No hints are returned when ``ENCRYPTED_EXTRA_HINT_CHARS`` is 0 or negative.
    """
    add_druid_database(session, json.dumps({"connect_args": {"jwt": JWT_TOKEN}}))
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": hint_chars})
    mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get("/api/v1/database/1/encrypted_extra_hints/")

    assert response.status_code == 200
    assert response.json == {"result": []}


@pytest.mark.parametrize(
    "encrypted_extra",
    ["null", "[]", "{}", '{"connect_args": {"jwt": '],
)
def test_encrypted_extra_hints_malformed(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    encrypted_extra: str,
) -> None:
    """
    An unusable ``encrypted_extra`` yields no hints instead of an error.
    """
    add_druid_database(session, encrypted_extra)
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get("/api/v1/database/1/encrypted_extra_hints/")

    assert response.status_code == 200
    assert response.json == {"result": []}


@pytest.mark.parametrize("database_id", [0, 2])
def test_encrypted_extra_hints_not_found(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    database_id: int,
) -> None:
    """
    An unknown database id returns a JSON 404 and logs only the id.
    """
    add_druid_database(session, json.dumps({"connect_args": {"jwt": JWT_TOKEN}}))
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get(f"/api/v1/database/{database_id}/encrypted_extra_hints/")

    assert response.status_code == 404
    assert response.json == {"message": "Not found"}
    event_log.assert_called_once()
    assert event_log.call_args.kwargs["records"][0]["pk"] == database_id
    assert JWT_TOKEN not in str(event_log.call_args)
    assert "abcde" not in str(event_log.call_args)


@pytest.mark.parametrize("database_id", ["-1", "abc"])
def test_encrypted_extra_hints_invalid_id(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    database_id: str,
) -> None:
    """
    A negative or non-integer id does not match the route.
    """
    add_druid_database(session, json.dumps({"connect_args": {"jwt": JWT_TOKEN}}))
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get(f"/api/v1/database/{database_id}/encrypted_extra_hints/")

    assert response.status_code == 404
    assert JWT_TOKEN.encode() not in response.data
    event_log.assert_not_called()


def test_encrypted_extra_hints_requires_write(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A user who can read databases but not write them gets a 403.
    """
    from superset import security_manager

    add_druid_database(session, json.dumps({"connect_args": {"jwt": JWT_TOKEN}}))
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    mocker.patch("superset.utils.log.DBEventLogger.log")

    def can_read_only(permission_name: str, view_name: str) -> bool:
        return permission_name != "can_write"

    mocker.patch.object(security_manager, "is_item_public", side_effect=can_read_only)
    has_access = mocker.patch.object(
        security_manager, "has_access", side_effect=can_read_only
    )

    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")
    response = client.get("/api/v1/database/1/encrypted_extra_hints/")

    assert response.status_code == 403
    assert JWT_TOKEN.encode() not in response.data
    has_access.assert_any_call("can_write", "Database")
    event_log.assert_not_called()


def test_encrypted_extra_hints_requires_login(
    mocker: MockerFixture,
    session: Session,
    client: Any,
) -> None:
    """
    An anonymous request gets a 401 and leaves no event log row.
    """
    add_druid_database(session, json.dumps({"connect_args": {"jwt": JWT_TOKEN}}))
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get("/api/v1/database/1/encrypted_extra_hints/")

    assert response.status_code == 401
    assert JWT_TOKEN.encode() not in response.data
    assert b"abcde" not in response.data
    event_log.assert_not_called()


def test_encrypted_extra_hints_ignores_query_params(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    The hint length comes only from the server config, never from the request,
    and the audit row records the database id without the request parameters.
    """
    add_druid_database(session, json.dumps({"connect_args": {"jwt": JWT_TOKEN}}))
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 5})
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get(
        "/api/v1/database/1/encrypted_extra_hints/",
        query_string={"length": "500", "path": "$.connect_args.jwt"},
    )

    assert response.status_code == 200
    assert response.json == {
        "result": [
            {
                "path": "$.connect_args.jwt",
                "label": "JWT Token",
                "suffix": "abcde",
                "expires_at": None,
                "expired": None,
            }
        ]
    }
    assert JWT_TOKEN.encode() not in response.data
    assert event_log.call_args.kwargs["records"] == [
        {
            "path": "/api/v1/database/1/encrypted_extra_hints/",
            "url_rule": "/api/v1/database/<int:pk>/encrypted_extra_hints/",
            "object_ref": "DatabaseRestApi.encrypted_extra_hints",
            "pk": 1,
            "database_id": 1,
        }
    ]
    assert event_log.call_args.kwargs["curated_payload"] == {}
    assert event_log.call_args.kwargs["database_id"] == 1


def test_encrypted_extra_hints_accepts_string_config(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A length configured as a string, as from an environment variable, still works.
    """
    add_druid_database(session, json.dumps({"connect_args": {"jwt": JWT_TOKEN}}))
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": "5"})
    mocker.patch("superset.utils.log.DBEventLogger.log")

    response = client.get("/api/v1/database/1/encrypted_extra_hints/")

    assert response.status_code == 200
    assert response.json["result"][0]["suffix"] == "abcde"


@pytest.mark.parametrize("full_payload", [False, True])
@pytest.mark.parametrize("change", [None, "password", "database_name"])
@pytest.mark.parametrize("with_tunnel", [False, True])
def test_update_unreachable_database(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    full_payload: bool,
    change: str | None,
    with_tunnel: bool,
) -> None:
    """Persist offline metadata edits, but roll back changed credentials or names."""
    from superset import security_manager
    from superset.databases.api import DatabaseRestApi
    from superset.databases.ssh_tunnel.models import SSHTunnel
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = Database(
        database_name="Druid",
        expose_in_sqllab=True,
        encrypted_extra='{"connect_args": {"jwt": "original-token"}}',
    )
    database.set_sqlalchemy_uri("druid://user:secret@localhost:8082/druid/v2/sql/")
    if with_tunnel:
        database.ssh_tunnel = SSHTunnel(
            server_address="localhost",
            server_port=22,
            username="ssh-user",
            password="ssh-secret",  # noqa: S106
        )
    session.add(database)
    session.commit()
    database_id = database.id

    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    mocker.patch.object(security_manager, "get_user_by_username")
    mocker.patch.object(Database, "get_sqla_engine")
    ping = mocker.patch(
        "superset.commands.database.sync_permissions.ping",
        side_effect=ConnectionError("Database unavailable"),
    )
    properties: dict[str, Any] = {}
    if full_payload:
        response = client.get(f"/api/v1/database/{database_id}/connection")
        assert response.status_code == 200
        properties = response.json["result"]
    properties["expose_in_sqllab"] = False
    if change == "password":
        properties["sqlalchemy_uri"] = (
            "druid://user:changed@localhost:8082/druid/v2/sql/"
        )
    elif change == "database_name":
        properties["database_name"] = "Renamed"

    response = client.put(f"/api/v1/database/{database_id}", json=properties)

    assert response.status_code == (422 if change else 200)
    if change:
        assert response.json == {
            "message": "Connection failed, please check your connection settings"
        }
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert stored.expose_in_sqllab is bool(change)
    assert stored.database_name == "Druid"
    assert stored.password == "secret"  # noqa: S105
    assert json.loads(stored.encrypted_extra)["connect_args"]["jwt"] == "original-token"
    if with_tunnel:
        assert stored.ssh_tunnel.password == "ssh-secret"  # noqa: S105
    ping.assert_called_once()


@pytest.mark.parametrize("change_connection", [False, True])
def test_put_database_catalog_and_engine_failure_preserves_asset_catalogs(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
    change_connection: bool,
) -> None:
    """
    PUT /api/v1/database/<id> returns 200 without wiping dataset catalogs when
    connection settings are unchanged and ``get_default_catalog`` /
    ``get_sqla_engine`` fails, and returns 422 with a full rollback when connection
    settings changed.
    """
    import sshtunnel

    from superset import security_manager
    from superset.connectors.sqla.models import SqlaTable
    from superset.databases.api import DatabaseRestApi
    from superset.db_engine_specs.exceptions import SupersetDBAPIConnectionError
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = Database(
        database_name="UnreachableCatalogDB",
        expose_in_sqllab=True,
        extra="{}",
    )
    database.set_sqlalchemy_uri("druid://user:secret@localhost:8082/druid/v2/sql/")
    session.add(database)
    session.flush()
    dataset = SqlaTable(
        table_name="orders",
        schema="sales",
        catalog="prod",
        database=database,
    )
    session.add(dataset)
    session.commit()  # pylint: disable=consider-using-transaction
    database_id = database.id
    dataset_id = dataset.id

    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    mocker.patch.object(security_manager, "get_user_by_username")
    mocker.patch.object(
        Database,
        "get_default_catalog",
        side_effect=SupersetDBAPIConnectionError(
            "The database credentials could not be found."
        ),
    )
    mocker.patch.object(
        Database,
        "get_sqla_engine",
        side_effect=sshtunnel.BaseSSHTunnelForwarderError("bastion unreachable"),
    )

    payload: dict[str, Any] = {"expose_in_sqllab": False}
    if change_connection:
        payload["sqlalchemy_uri"] = (
            "druid://user:new-secret@other-host:8082/druid/v2/sql/"
        )

    response = client.put(f"/api/v1/database/{database_id}", json=payload)

    assert response.status_code == (422 if change_connection else 200)
    session.expire_all()
    stored_db = session.get(Database, database_id)
    stored_dataset = session.get(SqlaTable, dataset_id)
    assert stored_db is not None
    assert stored_dataset is not None
    assert stored_db.expose_in_sqllab is change_connection
    assert stored_dataset.catalog == "prod"


@pytest.mark.skip(reason="Works locally but fails on CI")
def test_update_with_password_mask(
    app: Any,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that an update with a masked password doesn't overwrite the existing password.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session

    # create table for databases
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    database = Database(
        database_name="my_database",
        sqlalchemy_uri="gsheets://",
        encrypted_extra=json.dumps(
            {
                "service_account_info": {
                    "project_id": "black-sanctum-314419",
                    "private_key": "SECRET",
                },
            }
        ),
    )
    db.session.add(database)
    db.session.commit()

    client.put(
        "/api/v1/database/1",
        json={
            "encrypted_extra": json.dumps(
                {
                    "service_account_info": {
                        "project_id": "yellow-unicorn-314419",
                        "private_key": "XXXXXXXXXX",
                    },
                }
            ),
        },
    )
    database = db.session.query(Database).one()
    assert (
        database.encrypted_extra
        == '{"service_account_info": {"project_id": "yellow-unicorn-314419", "private_key": "SECRET"}}'  # noqa: E501
    )


def test_import(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that we can import a database export.
    """
    contents = {
        "metadata.yaml": yaml.safe_dump(
            {
                "version": "1.0.0",
                "type": "Database",
                "timestamp": "2021-01-01T00:00:00Z",
            }
        ),
        "databases/test.yaml": yaml.safe_dump(
            {
                "database_name": "test",
                "sqlalchemy_uri": "bigquery://gcp-project-id/",
                "cache_timeout": 0,
                "expose_in_sqllab": True,
                "allow_run_async": False,
                "allow_ctas": False,
                "allow_cvas": False,
                "allow_dml": False,
                "allow_file_upload": False,
                "encrypted_extra": json.dumps({"secret": "info"}),
                "extra": json.dumps({"allows_virtual_table_explore": True}),
                "uuid": "00000000-0000-0000-0000-123456789001",
            }
        ),
    }
    mocker.patch("superset.databases.api.is_zipfile", return_value=True)
    mocker.patch("superset.databases.api.open_import_bundle")
    mocker.patch(
        "superset.databases.api.get_contents_from_bundle",
        return_value=contents,
    )
    command = mocker.patch("superset.databases.api.ImportDatabasesCommand")
    command.return_value.warnings = []

    form_data = {"formData": (BytesIO(b"test"), "test.zip")}
    client.post(
        "/api/v1/database/import/",
        data=form_data,
        content_type="multipart/form-data",
    )

    command.assert_called_with(
        contents,
        passwords=None,
        overwrite=False,
        ignore_unknown_fields=False,
        ssh_tunnel_passwords=None,
        ssh_tunnel_private_keys=None,
        ssh_tunnel_priv_key_passwords=None,
        encrypted_extra_secrets=None,
    )


def test_import_with_encrypted_extra_secrets(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that encrypted_extra_secrets are passed to ImportDatabasesCommand.
    """
    contents = {
        "metadata.yaml": yaml.safe_dump(
            {
                "version": "1.0.0",
                "type": "Database",
                "timestamp": "2021-01-01T00:00:00Z",
            }
        ),
        "databases/test.yaml": yaml.safe_dump(
            {
                "database_name": "test",
                "sqlalchemy_uri": "bigquery://gcp-project-id/",
                "cache_timeout": 0,
                "expose_in_sqllab": True,
                "allow_run_async": False,
                "allow_ctas": False,
                "allow_cvas": False,
                "allow_dml": False,
                "allow_file_upload": False,
                "masked_encrypted_extra": json.dumps(
                    {"credentials_info": {"private_key": "XXXXXXXXXX"}}
                ),
                "extra": json.dumps({"allows_virtual_table_explore": True}),
                "uuid": "00000000-0000-0000-0000-123456789001",
            }
        ),
    }
    mocker.patch("superset.databases.api.is_zipfile", return_value=True)
    mocker.patch("superset.databases.api.open_import_bundle")
    mocker.patch(
        "superset.databases.api.get_contents_from_bundle",
        return_value=contents,
    )
    command = mocker.patch("superset.databases.api.ImportDatabasesCommand")

    secrets = {
        "databases/test.yaml": {
            "$.credentials_info.private_key": "-----BEGIN PRIVATE KEY-----"
        }
    }
    form_data = {
        "formData": (BytesIO(b"test"), "test.zip"),
        "encrypted_extra_secrets": json.dumps(secrets),
    }
    client.post(
        "/api/v1/database/import/",
        data=form_data,
        content_type="multipart/form-data",
    )

    command.assert_called_with(
        contents,
        passwords=None,
        overwrite=False,
        ignore_unknown_fields=False,
        ssh_tunnel_passwords=None,
        ssh_tunnel_private_keys=None,
        ssh_tunnel_priv_key_passwords=None,
        encrypted_extra_secrets=secrets,
    )


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("passwords", "{not json", "Form field 'passwords' is not valid JSON"),
        ("passwords", "123", "Form field 'passwords' must be a JSON object"),
        (
            "encrypted_extra_secrets",
            "{not json",
            "Form field 'encrypted_extra_secrets' is not valid JSON",
        ),
    ],
)
def test_import_invalid_json_form_field(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    field: str,
    value: str,
    message: str,
) -> None:
    """
    Test that a malformed JSON form field returns a 400 instead of a 500.
    """
    mocker.patch("superset.databases.api.is_zipfile", return_value=True)
    mocker.patch("superset.databases.api.open_import_bundle")
    mocker.patch(
        "superset.databases.api.get_contents_from_bundle",
        return_value={"metadata.yaml": "version: 1.0.0\n"},
    )
    command = mocker.patch("superset.databases.api.ImportDatabasesCommand")
    command.return_value.warnings = []

    form_data = {"formData": (BytesIO(b"test"), "test.zip"), field: value}
    response = client.post(
        "/api/v1/database/import/",
        data=form_data,
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert response.json["errors"][0]["message"] == message
    assert response.json["errors"][0]["error_type"] == "INVALID_PAYLOAD_FORMAT_ERROR"
    command.assert_not_called()


def test_non_zip_import(client: Any, full_api_access: None) -> None:
    """
    Test that non-ZIP imports are not allowed.
    """
    buf = BytesIO(b"definitely_not_a_zip_file")
    form_data = {
        "formData": (buf, "evil.pdf"),
    }
    response = client.post(
        "/api/v1/database/import/",
        data=form_data,
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert response.json == {
        "errors": [
            {
                "message": "Not a ZIP file",
                "error_type": "GENERIC_COMMAND_ERROR",
                "level": "warning",
                "extra": {
                    "issue_codes": [
                        {
                            "code": 1010,
                            "message": "Issue 1010 - Superset encountered an error while running a command.",  # noqa: E501
                        }
                    ]
                },
            }
        ]
    }


def test_corrupt_zip_import(client: Any, full_api_access: None) -> None:
    """
    Test that a ZIP with a corrupt central directory returns a 422, not a 500.
    """
    buf = BytesIO()
    with ZipFile(buf, "w") as bundle:
        bundle.writestr("bundle/metadata.yaml", "version: 1.0.0\n")
    corrupt = BytesIO(buf.getvalue().replace(b"PK\x01\x02", b"XXXX"))
    assert is_zipfile(corrupt)
    # is_zipfile leaves the stream at the end record; rewind so the whole file
    # is posted
    corrupt.seek(0)
    form_data = {
        "formData": (corrupt, "corrupt.zip"),
    }
    response = client.post(
        "/api/v1/database/import/",
        data=form_data,
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert response.json == {
        "errors": [
            {
                "message": "Invalid or corrupted ZIP file",
                "error_type": "GENERIC_COMMAND_ERROR",
                "level": "warning",
                "extra": {
                    "issue_codes": [
                        {
                            "code": 1010,
                            "message": (
                                "Issue 1010 - Superset encountered an error while "
                                "running a command."
                            ),
                        }
                    ]
                },
            }
        ]
    }


@pytest.mark.parametrize(
    "make_zip",
    [make_zip_with_bad_directory_offset, make_zip_with_bad_utf8_name],
    ids=["bad-directory-offset", "bad-utf8-name"],
)
def test_damaged_zip_import(make_zip: Any, client: Any, full_api_access: None) -> None:
    """
    A damaged ZIP that makes ``zipfile`` raise ``ValueError`` returns a 422,
    not a 500.
    """
    corrupt = BytesIO(make_zip("bundle/metadata.yaml", b"version: 1.0.0\n"))
    assert is_zipfile(corrupt)
    # is_zipfile leaves the stream at the end record; rewind so the whole file
    # is posted
    corrupt.seek(0)
    response = client.post(
        "/api/v1/database/import/",
        data={"formData": (corrupt, "corrupt.zip")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert response.json["errors"][0]["message"] == "Invalid or corrupted ZIP file"


@pytest.mark.parametrize(
    "make_zip",
    [make_zip_with_bad_directory_offset, make_zip_with_bad_utf8_name],
    ids=["bad-directory-offset", "bad-utf8-name"],
)
def test_columnar_metadata_damaged_zip(
    make_zip: Any, client: Any, full_api_access: None
) -> None:
    """
    A damaged columnar ZIP upload returns a 422 with a message, not a 500.
    """
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "columnar", "file": (BytesIO(make_zip()), "out.zip")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    assert (
        response.json["errors"][0]["message"]
        == "ZIP file is corrupt or password-protected"
    )


def test_apply_dynamic_database_filter(
    mocker: MockerFixture,
    app: Any,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that we can filter the list of databases.
    First test the default behavior without a filter and then
    defining a filter function and patching the config to get
    the filtered results.
    """
    with app.app_context():
        from superset.daos.database import DatabaseDAO
        from superset.databases.api import DatabaseRestApi
        from superset.models.core import Database

        DatabaseRestApi.datamodel._session = session

        # create table for databases
        Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

        # Create our First Database
        database = Database(
            database_name="first-database",
            sqlalchemy_uri="gsheets://",
            encrypted_extra=json.dumps(
                {
                    "metadata_params": {},
                    "engine_params": {},
                    "metadata_cache_timeout": {},
                    "schemas_allowed_for_file_upload": [],
                }
            ),
        )
        db.session.add(database)
        db.session.commit()

        # Create our Second Database
        database = Database(
            database_name="second-database",
            sqlalchemy_uri="gsheets://",
            encrypted_extra=json.dumps(
                {
                    "metadata_params": {},
                    "engine_params": {},
                    "metadata_cache_timeout": {},
                    "schemas_allowed_for_file_upload": [],
                }
            ),
        )
        db.session.add(database)
        db.session.commit()

        # mock the lookup so that we don't need to include the driver
        mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="gsheets")
        mocker.patch("superset.utils.log.DBEventLogger.log")

        def _base_filter(query):
            from superset.models.core import Database

            return query.filter(Database.database_name.startswith("second"))

        # Create a mock object
        base_filter_mock = Mock(side_effect=_base_filter)

        # Get our recently created Databases
        response_databases = DatabaseDAO.find_all()
        assert response_databases
        expected_db_names = ["first-database", "second-database"]
        actual_db_names = [db.database_name for db in response_databases]
        assert actual_db_names == expected_db_names

        # Ensure that the filter has not been called because it's not in our config
        assert base_filter_mock.call_count == 0

        # Temporarily update the config
        original_filters = current_app.config.get("EXTRA_DYNAMIC_QUERY_FILTERS", {})
        current_app.config["EXTRA_DYNAMIC_QUERY_FILTERS"] = {
            "databases": base_filter_mock
        }
        try:
            # Get filtered list
            response_databases = DatabaseDAO.find_all()
            assert response_databases
            expected_db_names = ["second-database"]
            actual_db_names = [db.database_name for db in response_databases]
            assert actual_db_names == expected_db_names

            # Ensure that the filter has been called once
            assert base_filter_mock.call_count == 1
        finally:
            # Restore original config
            current_app.config["EXTRA_DYNAMIC_QUERY_FILTERS"] = original_filters


def test_oauth2_happy_path(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the OAuth2 endpoint when everything goes well.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database, DatabaseUserOAuth2Tokens

    DatabaseRestApi.datamodel._session = session

    # create table for databases
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    db.session.add(
        Database(
            id=1,
            database_name="my_db",
            sqlalchemy_uri="sqlite://",
            uuid=UUID("7c1b7880-a59d-47cd-8bf1-f1eb8d2863cb"),
        )
    )
    db.session.commit()

    mocker.patch.object(
        SqliteEngineSpec,
        "get_oauth2_config",
        return_value={"id": "one", "secret": "two"},
    )
    get_oauth2_token = mocker.patch.object(SqliteEngineSpec, "get_oauth2_token")
    get_oauth2_token.return_value = {
        "access_token": "YYY",
        "expires_in": 3600,
        "refresh_token": "ZZZ",
    }
    mocker.patch(
        "superset.commands.database.oauth2.KeyValueDAO.get_value",
        return_value=None,
    )

    mocker.patch(
        "superset.commands.database.oauth2.get_user_id",
        return_value=1,
    )
    state: OAuth2State = {
        "user_id": 1,
        "database_id": 1,
        "tab_id": "42",
        "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
    }

    mocker.patch("superset.databases.api.render_template", return_value="OK")

    with freeze_time("2024-01-01T00:00:00Z"):
        response = client.get(
            "/api/v1/database/oauth2/",
            query_string={
                "state": encode_oauth2_state(state),
                "code": "XXX",
            },
        )

    assert response.status_code == 200
    get_oauth2_token.assert_called_with(
        {"id": "one", "secret": "two"},
        "XXX",
        code_verifier=None,
    )

    token = db.session.query(DatabaseUserOAuth2Tokens).one()
    assert token.user_id == 1
    assert token.database_id == 1
    assert token.access_token == "YYY"  # noqa: S105
    assert token.access_token_expiration == datetime(2024, 1, 1, 1, 0)
    assert token.refresh_token == "ZZZ"  # noqa: S105


def test_oauth2_permissions(
    mocker: MockerFixture,
    session: Session,
    client: Any,
) -> None:
    """
    Test the OAuth2 endpoint works for users without DB permissions.

    Anyone should be able to authenticate with OAuth2, even if they don't have
    permissions to read the database (which is needed to get the OAuth2 config).
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database, DatabaseUserOAuth2Tokens

    DatabaseRestApi.datamodel._session = session

    # create table for databases
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    db.session.add(
        Database(
            database_name="my_db",
            sqlalchemy_uri="sqlite://",
            uuid=UUID("7c1b7880-a59d-47cd-8bf1-f1eb8d2863cb"),
        )
    )
    db.session.commit()

    mocker.patch.object(
        SqliteEngineSpec,
        "get_oauth2_config",
        return_value={"id": "one", "secret": "two"},
    )
    get_oauth2_token = mocker.patch.object(SqliteEngineSpec, "get_oauth2_token")
    get_oauth2_token.return_value = {
        "access_token": "YYY",
        "expires_in": 3600,
        "refresh_token": "ZZZ",
    }
    mocker.patch(
        "superset.commands.database.oauth2.KeyValueDAO.get_value",
        return_value=None,
    )

    mocker.patch(
        "superset.commands.database.oauth2.get_user_id",
        return_value=1,
    )
    state: OAuth2State = {
        "user_id": 1,
        "database_id": 1,
        "tab_id": "42",
        "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
    }

    mocker.patch("superset.databases.api.render_template", return_value="OK")

    with freeze_time("2024-01-01T00:00:00Z"):
        response = client.get(
            "/api/v1/database/oauth2/",
            query_string={
                "state": encode_oauth2_state(state),
                "code": "XXX",
            },
        )

    assert response.status_code == 200
    get_oauth2_token.assert_called_with(
        {"id": "one", "secret": "two"},
        "XXX",
        code_verifier=None,
    )

    token = db.session.query(DatabaseUserOAuth2Tokens).one()
    assert token.user_id == 1
    assert token.database_id == 1
    assert token.access_token == "YYY"  # noqa: S105
    assert token.access_token_expiration == datetime(2024, 1, 1, 1, 0)
    assert token.refresh_token == "ZZZ"  # noqa: S105


def test_oauth2_multiple_tokens(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the OAuth2 endpoint when a second token is added.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database, DatabaseUserOAuth2Tokens

    DatabaseRestApi.datamodel._session = session

    # create table for databases
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    db.session.add(
        Database(
            database_name="my_db",
            sqlalchemy_uri="sqlite://",
            uuid=UUID("7c1b7880-a59d-47cd-8bf1-f1eb8d2863cb"),
        )
    )
    db.session.commit()

    mocker.patch.object(
        SqliteEngineSpec,
        "get_oauth2_config",
        return_value={"id": "one", "secret": "two"},
    )
    get_oauth2_token = mocker.patch.object(SqliteEngineSpec, "get_oauth2_token")
    get_oauth2_token.side_effect = [
        {
            "access_token": "YYY",
            "expires_in": 3600,
            "refresh_token": "ZZZ",
        },
        {
            "access_token": "YYY2",
            "expires_in": 3600,
            "refresh_token": "ZZZ2",
        },
    ]
    mocker.patch(
        "superset.commands.database.oauth2.KeyValueDAO.get_value",
        return_value=None,
    )

    mocker.patch(
        "superset.commands.database.oauth2.get_user_id",
        return_value=1,
    )
    state: OAuth2State = {
        "user_id": 1,
        "database_id": 1,
        "tab_id": "42",
        "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
    }

    mocker.patch("superset.databases.api.render_template", return_value="OK")

    with freeze_time("2024-01-01T00:00:00Z"):
        response = client.get(
            "/api/v1/database/oauth2/",
            query_string={
                "state": encode_oauth2_state(state),
                "code": "XXX",
            },
        )

        # second request should delete token from the first request
        response = client.get(
            "/api/v1/database/oauth2/",
            query_string={
                "state": encode_oauth2_state(state),
                "code": "XXX",
            },
        )

    assert response.status_code == 200
    tokens = db.session.query(DatabaseUserOAuth2Tokens).all()
    assert len(tokens) == 1
    token = tokens[0]
    assert token.access_token == "YYY2"  # noqa: S105
    assert token.refresh_token == "ZZZ2"  # noqa: S105


def test_oauth2_error(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the OAuth2 endpoint when OAuth2 errors.
    """
    response = client.get(
        "/api/v1/database/oauth2/",
        query_string={
            "error": "Something bad hapened",
        },
    )

    assert response.status_code == 400
    assert response.json == {
        "errors": [
            {
                "message": "The OAuth2 provider denied the request",
                "error_type": "OAUTH2_REDIRECT_ERROR",
                "level": "warning",
                "extra": None,
            }
        ]
    }


@pytest.mark.parametrize(
    "payload,upload_called_with,reader_called_with",
    [
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
            },
            (
                1,
                "table1",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "csv",
                    "already_exists": "fail",
                    "delimiter": ",",
                    "file": ANY,
                    "table_name": "table1",
                },
            ),
        ),
        (
            # an unset schema stringified by a broken client must be treated
            # as absent (see #36305)
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "schema": "undefined",
            },
            (
                1,
                "table1",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "csv",
                    "already_exists": "fail",
                    "delimiter": ",",
                    "file": ANY,
                    "table_name": "table1",
                },
            ),
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "schema": "",
            },
            (
                1,
                "table1",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "csv",
                    "already_exists": "fail",
                    "delimiter": ",",
                    "file": ANY,
                    "table_name": "table1",
                },
            ),
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table2",
                "delimiter": ";",
                "already_exists": "replace",
                "column_dates": "col1,col2",
            },
            (
                1,
                "table2",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "csv",
                    "already_exists": "replace",
                    "column_dates": ["col1", "col2"],
                    "delimiter": ";",
                    "file": ANY,
                    "table_name": "table2",
                },
            ),
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table2",
                "delimiter": ";",
                "already_exists": "replace",
                "columns_read": "col1,col2",
                "day_first": True,
                "rows_to_read": "1",
                "skip_blank_lines": True,
                "skip_initial_space": True,
                "skip_rows": "10",
                "null_values": "None,N/A,''",
                "column_data_types": '{"col1": "str"}',
            },
            (
                1,
                "table2",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "csv",
                    "already_exists": "replace",
                    "columns_read": ["col1", "col2"],
                    "null_values": ["None", "N/A", "''"],
                    "day_first": True,
                    "rows_to_read": 1,
                    "skip_blank_lines": True,
                    "skip_initial_space": True,
                    "skip_rows": 10,
                    "delimiter": ";",
                    "file": ANY,
                    "column_data_types": {"col1": "str"},
                    "table_name": "table2",
                },
            ),
        ),
    ],
)
def test_csv_upload(
    payload: dict[str, Any],
    upload_called_with: tuple[int, str, Any, dict[str, Any]],
    reader_called_with: dict[str, Any],
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test CSV Upload success.
    """
    init_mock = mocker.patch.object(UploadCommand, "__init__")
    init_mock.return_value = None
    _ = mocker.patch.object(UploadCommand, "run")
    reader_mock = mocker.patch.object(CSVReader, "__init__")
    reader_mock.return_value = None
    response = client.post(
        "/api/v1/database/1/upload/",
        data=payload,
        content_type="multipart/form-data",
    )
    assert response.status_code == 201
    assert response.json == {"message": "OK"}
    init_mock.assert_called_with(*upload_called_with)
    reader_mock.assert_called_with(*reader_called_with)


@pytest.mark.parametrize(
    "schema_in,schema_out",
    [
        ("", None),
        ("  ", None),
        ("undefined", None),
        ("null", None),
        (None, None),
        # only the exact JS stringification artifacts are dropped — a quoted
        # schema actually named ``NULL``/``Undefined`` or an identifier with
        # surrounding whitespace is preserved verbatim
        ("NULL", "NULL"),
        ("Undefined", "Undefined"),
        (" public ", " public "),
        ("myschema", "myschema"),
    ],
)
def test_upload_post_schema_normalizes_schema(
    schema_in: str | None,
    schema_out: str | None,
) -> None:
    """
    Empty/whitespace-only values and the exact stringified-unset artifacts
    ("undefined"/"null") are dropped; every other value is preserved verbatim.
    """
    from superset.databases.schemas import UploadPostSchema

    data = {} if schema_in is None else {"schema": schema_in}
    result = UploadPostSchema().load(data, partial=True)
    assert result.get("schema") == schema_out


@pytest.mark.parametrize(
    "payload,expected_response",
    [
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "delimiter": ",",
                "already_exists": "fail",
            },
            {"message": {"table_name": ["Missing data for required field."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "",
                "delimiter": ",",
                "already_exists": "fail",
            },
            {"message": {"table_name": ["Length must be between 1 and 10000."]}},
        ),
        (
            {
                "type": "csv",
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
            },
            {"message": {"file": ["Field may not be null."]}},
        ),
        (
            {
                "type": "csv",
                "file": "xpto",
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
            },
            {"message": {"file": ["Field may not be null."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "xpto",
            },
            {"message": {"already_exists": ["Must be one of: fail, replace, append."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
                "day_first": "test1",
            },
            {"message": {"day_first": ["Not a valid boolean."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
                "header_row": "test1",
            },
            {"message": {"header_row": ["Not a valid integer."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
                "rows_to_read": 0,
            },
            {"message": {"rows_to_read": ["Must be greater than or equal to 1."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
                "skip_blank_lines": "test1",
            },
            {"message": {"skip_blank_lines": ["Not a valid boolean."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
                "skip_initial_space": "test1",
            },
            {"message": {"skip_initial_space": ["Not a valid boolean."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
                "skip_rows": "test1",
            },
            {"message": {"skip_rows": ["Not a valid integer."]}},
        ),
        (
            {
                "type": "csv",
                "file": (create_csv_file(), "out.csv"),
                "table_name": "table1",
                "delimiter": ",",
                "already_exists": "fail",
                "column_data_types": "{test:1}",
            },
            {"message": {"_schema": ["Invalid JSON format for column_data_types"]}},
        ),
    ],
)
def test_csv_upload_validation(
    payload: Any,
    expected_response: dict[str, str],
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test CSV Upload validation fails.
    """
    _ = mocker.patch.object(UploadCommand, "run")

    response = client.post(
        "/api/v1/database/1/upload/",
        data=payload,
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == expected_response


@pytest.mark.parametrize(
    "filename",
    [
        "out.xpto",
        "out.exe",
        "out",
        "out csv",
        "",
        "out.csv.exe",
        ".csv",
        "out.",
        ".",
        "out csv a.exe",
    ],
)
def test_csv_upload_file_extension_invalid(
    filename: str,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test CSV Upload validation fails.
    """
    _ = mocker.patch.object(UploadCommand, "run")
    response = client.post(
        "/api/v1/database/1/upload/",
        data={
            "type": "csv",
            "file": create_csv_file(filename=filename),
            "table_name": "table1",
            "delimiter": ",",
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["File extension is not allowed."]}}


@pytest.mark.parametrize(
    "filename",
    [
        "out.csv",
        "out.txt",
        "out.tsv",
        "spaced name.csv",
        "spaced name.txt",
        "spaced name.tsv",
        "out.exe.csv",
        "out.csv.csv",
    ],
)
def test_csv_upload_file_extension_valid(
    filename: str,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test CSV Upload validation fails.
    """
    _ = mocker.patch.object(UploadCommand, "run")
    response = client.post(
        "/api/v1/database/1/upload/",
        data={
            "type": "csv",
            "file": create_csv_file(filename=filename),
            "table_name": "table1",
            "delimiter": ",",
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 201


@pytest.mark.parametrize(
    "payload,upload_called_with,reader_called_with",
    [
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "table_name": "table1",
            },
            (
                1,
                "table1",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "excel",
                    "already_exists": "fail",
                    "file": ANY,
                    "table_name": "table1",
                },
            ),
        ),
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "table_name": "table2",
                "sheet_name": "Sheet1",
                "already_exists": "replace",
                "column_dates": "col1,col2",
            },
            (
                1,
                "table2",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "excel",
                    "already_exists": "replace",
                    "column_dates": ["col1", "col2"],
                    "sheet_name": "Sheet1",
                    "file": ANY,
                    "table_name": "table2",
                },
            ),
        ),
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "table_name": "table2",
                "sheet_name": "Sheet1",
                "already_exists": "replace",
                "columns_read": "col1,col2",
                "rows_to_read": "1",
                "skip_rows": "10",
                "null_values": "None,N/A,''",
            },
            (
                1,
                "table2",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "excel",
                    "already_exists": "replace",
                    "columns_read": ["col1", "col2"],
                    "null_values": ["None", "N/A", "''"],
                    "rows_to_read": 1,
                    "skip_rows": 10,
                    "sheet_name": "Sheet1",
                    "file": ANY,
                    "table_name": "table2",
                },
            ),
        ),
    ],
)
def test_excel_upload(
    payload: dict[str, Any],
    upload_called_with: tuple[int, str, Any, dict[str, Any]],
    reader_called_with: dict[str, Any],
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test Excel Upload success.
    """
    init_mock = mocker.patch.object(UploadCommand, "__init__")
    init_mock.return_value = None
    _ = mocker.patch.object(UploadCommand, "run")
    reader_mock = mocker.patch.object(ExcelReader, "__init__")
    reader_mock.return_value = None
    response = client.post(
        "/api/v1/database/1/upload/",
        data=payload,
        content_type="multipart/form-data",
    )
    assert response.status_code == 201
    assert response.json == {"message": "OK"}
    init_mock.assert_called_with(*upload_called_with)
    reader_mock.assert_called_with(*reader_called_with)


@pytest.mark.parametrize(
    "payload,expected_response",
    [
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "sheet_name": "Sheet1",
                "already_exists": "fail",
            },
            {"message": {"table_name": ["Missing data for required field."]}},
        ),
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "table_name": "",
                "sheet_name": "Sheet1",
                "already_exists": "fail",
            },
            {"message": {"table_name": ["Length must be between 1 and 10000."]}},
        ),
        (
            {"type": "excel", "table_name": "table1", "already_exists": "fail"},
            {"message": {"file": ["Field may not be null."]}},
        ),
        (
            {
                "type": "excel",
                "file": "xpto",
                "table_name": "table1",
                "already_exists": "fail",
            },
            {"message": {"file": ["Field may not be null."]}},
        ),
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "table_name": "table1",
                "already_exists": "xpto",
            },
            {"message": {"already_exists": ["Must be one of: fail, replace, append."]}},
        ),
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "table_name": "table1",
                "already_exists": "fail",
                "header_row": "test1",
            },
            {"message": {"header_row": ["Not a valid integer."]}},
        ),
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "table_name": "table1",
                "already_exists": "fail",
                "rows_to_read": 0,
            },
            {"message": {"rows_to_read": ["Must be greater than or equal to 1."]}},
        ),
        (
            {
                "type": "excel",
                "file": (create_excel_file(), "out.xls"),
                "table_name": "table1",
                "already_exists": "fail",
                "skip_rows": "test1",
            },
            {"message": {"skip_rows": ["Not a valid integer."]}},
        ),
    ],
)
def test_excel_upload_validation(
    payload: Any,
    expected_response: dict[str, str],
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test Excel Upload validation fails.
    """
    _ = mocker.patch.object(UploadCommand, "run")

    response = client.post(
        "/api/v1/database/1/upload/",
        data=payload,
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == expected_response


@pytest.mark.parametrize(
    "filename",
    [
        "out.xpto",
        "out.exe",
        "out",
        "out xls",
        "",
        "out.slx.exe",
        ".xls",
        "out.",
        ".",
        "out xls a.exe",
    ],
)
def test_excel_upload_file_extension_invalid(
    filename: str,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test Excel Upload file extension fails.
    """
    _ = mocker.patch.object(UploadCommand, "run")
    response = client.post(
        "/api/v1/database/1/upload/",
        data={
            "type": "excel",
            "file": create_excel_file(filename=filename),
            "table_name": "table1",
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["File extension is not allowed."]}}


@pytest.mark.parametrize(
    "payload,upload_called_with,reader_called_with",
    [
        (
            {
                "type": "columnar",
                "file": (create_columnar_file(), "out.parquet"),
                "table_name": "table1",
            },
            (
                1,
                "table1",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "columnar",
                    "already_exists": "fail",
                    "file": ANY,
                    "table_name": "table1",
                },
            ),
        ),
        (
            {
                "type": "columnar",
                "file": (create_columnar_file(), "out.parquet"),
                "table_name": "table2",
                "already_exists": "replace",
                "columns_read": "col1,col2",
                "dataframe_index": True,
                "index_label": "label",
            },
            (
                1,
                "table2",
                ANY,
                None,
                ANY,
            ),
            (
                {
                    "type": "columnar",
                    "already_exists": "replace",
                    "columns_read": ["col1", "col2"],
                    "file": ANY,
                    "table_name": "table2",
                    "dataframe_index": True,
                    "index_label": "label",
                },
            ),
        ),
    ],
)
def test_columnar_upload(
    payload: dict[str, Any],
    upload_called_with: tuple[int, str, Any, dict[str, Any]],
    reader_called_with: dict[str, Any],
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test Excel Upload success.
    """
    init_mock = mocker.patch.object(UploadCommand, "__init__")
    init_mock.return_value = None
    _ = mocker.patch.object(UploadCommand, "run")
    reader_mock = mocker.patch.object(ColumnarReader, "__init__")
    reader_mock.return_value = None
    response = client.post(
        "/api/v1/database/1/upload/",
        data=payload,
        content_type="multipart/form-data",
    )
    assert response.status_code == 201
    assert response.json == {"message": "OK"}
    init_mock.assert_called_with(*upload_called_with)
    reader_mock.assert_called_with(*reader_called_with)


@pytest.mark.parametrize(
    "payload,expected_response",
    [
        (
            {
                "type": "columnar",
                "file": (create_columnar_file(), "out.parquet"),
                "already_exists": "fail",
            },
            {"message": {"table_name": ["Missing data for required field."]}},
        ),
        (
            {
                "type": "columnar",
                "file": (create_columnar_file(), "out.parquet"),
                "table_name": "",
                "already_exists": "fail",
            },
            {"message": {"table_name": ["Length must be between 1 and 10000."]}},
        ),
        (
            {"type": "columnar", "table_name": "table1", "already_exists": "fail"},
            {"message": {"file": ["Field may not be null."]}},
        ),
        (
            {
                "type": "columnar",
                "file": "xpto",
                "table_name": "table1",
                "already_exists": "fail",
            },
            {"message": {"file": ["Field may not be null."]}},
        ),
        (
            {
                "type": "columnar",
                "file": (create_columnar_file(), "out.parquet"),
                "table_name": "table1",
                "already_exists": "xpto",
            },
            {"message": {"already_exists": ["Must be one of: fail, replace, append."]}},
        ),
    ],
)
def test_columnar_upload_validation(
    payload: Any,
    expected_response: dict[str, str],
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test Excel Upload validation fails.
    """
    _ = mocker.patch.object(UploadCommand, "run")

    response = client.post(
        "/api/v1/database/1/upload/",
        data=payload,
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == expected_response


@pytest.mark.parametrize(
    "filename",
    [
        "out.parquet",
        "out.zip",
        "out.parquet.zip",
        "out something.parquet",
        "out something.zip",
    ],
)
def test_columnar_upload_file_extension_valid(
    filename: str,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test Excel Upload file extension fails.
    """
    _ = mocker.patch.object(UploadCommand, "run")
    response = client.post(
        "/api/v1/database/1/upload/",
        data={
            "type": "columnar",
            "file": (create_columnar_file(), filename),
            "table_name": "table1",
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 201


@pytest.mark.parametrize(
    "filename",
    [
        "out.xpto",
        "out.exe",
        "out",
        "out zip",
        "",
        "out.parquet.exe",
        ".parquet",
        "out.",
        ".",
        "out parquet a.exe",
    ],
)
def test_columnar_upload_file_extension_invalid(
    filename: str,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test Excel Upload file extension fails.
    """
    _ = mocker.patch.object(UploadCommand, "run")
    response = client.post(
        "/api/v1/database/1/upload/",
        data={
            "type": "columnar",
            "file": create_columnar_file(filename=filename),
            "table_name": "table1",
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["File extension is not allowed."]}}


def test_csv_metadata(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(CSVReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "csv", "file": create_csv_file()},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200


def test_csv_metadata_bad_extension(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(CSVReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "csv", "file": create_csv_file(filename="test.out")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["File extension is not allowed."]}}


def test_csv_metadata_validation(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(CSVReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "csv"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["Field may not be null."]}}

    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"file": create_csv_file(filename="test.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"type": ["Missing data for required field."]}}


def test_excel_metadata(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(ExcelReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "excel", "file": create_excel_file()},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200


def test_excel_metadata_bad_extension(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(ExcelReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "excel", "file": create_excel_file(filename="test.out")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["File extension is not allowed."]}}


def test_excel_metadata_validation(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(ExcelReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "excel"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["Field may not be null."]}}


def test_columnar_metadata(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(ColumnarReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "columnar", "file": create_columnar_file()},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200


def test_columnar_metadata_bad_extension(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(ColumnarReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "columnar", "file": create_columnar_file(filename="test.out")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["File extension is not allowed."]}}


def test_columnar_metadata_validation(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    _ = mocker.patch.object(ColumnarReader, "file_metadata")
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "columnar"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.json == {"message": {"file": ["Field may not be null."]}}


def test_metadata_file_too_large(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """
    The metadata endpoint rejects an oversized file with a 413 before the
    reader parses it, so the size limit cannot be bypassed by hitting
    ``upload_metadata`` instead of ``upload``.
    """
    file_metadata = mocker.patch.object(CSVReader, "file_metadata")
    mocker.patch.dict(current_app.config, {"UPLOAD_MAX_FILE_SIZE_BYTES": 4})
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "csv", "file": create_csv_file()},
        content_type="multipart/form-data",
    )
    assert response.status_code == 413
    assert (
        response.json["errors"][0]["message"]
        == "Database upload file exceeds the maximum allowed size."
    )
    file_metadata.assert_not_called()


def test_metadata_within_size_limit(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """A file under ``UPLOAD_MAX_FILE_SIZE_BYTES`` passes the metadata endpoint."""
    _ = mocker.patch.object(CSVReader, "file_metadata")
    mocker.patch.dict(current_app.config, {"UPLOAD_MAX_FILE_SIZE_BYTES": 1024 * 1024})
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": "csv", "file": create_csv_file()},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200


def test_table_metadata_happy_path(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_metadata` endpoint.
    """
    database = mocker.MagicMock()
    # Non-ODPS backend: partition detection short-circuits to (False, []).
    database.backend = "postgresql"
    database.db_engine_spec.get_table_metadata.return_value = {"hello": "world"}
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")

    no_partition = Partition(False, ())

    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.json == {"hello": "world"}
    database.db_engine_spec.get_table_metadata.assert_called_with(
        database,
        Table("t"),
        no_partition,
    )

    response = client.get("/api/v1/database/1/table_metadata/?name=t&schema=s")
    database.db_engine_spec.get_table_metadata.assert_called_with(
        database,
        Table("t", "s"),
        no_partition,
    )

    response = client.get("/api/v1/database/1/table_metadata/?name=t&catalog=c")
    database.db_engine_spec.get_table_metadata.assert_called_with(
        database,
        Table("t", None, "c"),
        no_partition,
    )

    response = client.get(
        "/api/v1/database/1/table_metadata/?name=t&schema=s&catalog=c"
    )
    database.db_engine_spec.get_table_metadata.assert_called_with(
        database,
        Table("t", "s", "c"),
        no_partition,
    )


def test_table_metadata_passes_schema_to_partition_lookup(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    The `table_metadata` endpoint hands the requested schema to the ODPS
    partition lookup, so tables outside the default schema are found.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.get_table_metadata.return_value = {"hello": "world"}
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")
    is_partitioned = mocker.patch(
        "superset.databases.api.DatabaseDAO.is_odps_partitioned_table",
        return_value=(True, ["pt"]),
    )

    response = client.get("/api/v1/database/1/table_metadata/?name=t&schema=s")
    assert response.status_code == 200
    is_partitioned.assert_called_once_with(database, "t", "s")
    database.db_engine_spec.get_table_metadata.assert_called_with(
        database,
        Table("t", "s"),
        Partition(True, ("pt",)),
    )

    is_partitioned.reset_mock()
    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 200
    is_partitioned.assert_called_once_with(database, "t", None)


def test_table_metadata_shillelagh_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_metadata` endpoint returns 422, not 500, when a
    shillelagh-backed table (Google Sheets, CSV, etc.) raises its own
    DB-API error, e.g. no adapter matches the requested table name.
    """
    from shillelagh.exceptions import Error as ShillelaghError

    database = mocker.MagicMock()
    database.backend = "postgresql"
    database.db_engine_spec.get_table_metadata.side_effect = ShillelaghError(
        'Unsupported table: "Jordee Golf"'
    )
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")

    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 422


def test_table_metadata_missing_table(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_metadata` endpoint returns 404, the same response as a table
    the caller cannot access, when the table does not exist.
    """
    from sqlalchemy.exc import NoSuchTableError

    database = mocker.MagicMock()
    database.backend = "postgresql"
    database.db_engine_spec.get_table_metadata.side_effect = NoSuchTableError("t")
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")

    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 404
    assert response.json == {
        "errors": [
            {
                "message": "No such table",
                "error_type": "TABLE_NOT_FOUND_ERROR",
                "level": "error",
                "extra": None,
            }
        ]
    }


def test_table_metadata_reflection_error_sanitized_for_guest(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_metadata` endpoint redacts the engine error from the 422 for
    an embedded guest, while other callers keep the raw message.
    """
    from sqlalchemy.exc import OperationalError

    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    raw_error = "column pg_index.indnullsnotdistinct does not exist [SQL: SELECT 1]"
    database = mocker.MagicMock()
    database.backend = "postgresql"
    database.db_engine_spec.get_table_metadata.side_effect = OperationalError(
        "SELECT 1", {}, Exception(raw_error)
    )
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")
    is_guest_user = mocker.patch("superset.security_manager.is_guest_user")

    is_guest_user.return_value = True
    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 422
    assert response.json == {"message": str(GENERIC_ERROR_MESSAGE)}

    is_guest_user.return_value = False
    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 422
    assert "[SQL: SELECT 1]" in response.json["message"]


def test_table_metadata_connection_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    An ``OperationalError`` that is a genuine connection failure must surface
    as a curated 422, not an unhandled 500.
    """
    from sqlalchemy.exc import OperationalError

    database = mocker.MagicMock()
    database.backend = "postgresql"
    database.db_engine_spec.get_table_metadata.side_effect = OperationalError(
        "connection failed",
        None,
        Exception("could not connect to server: Connection refused"),
    )
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")

    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 422
    assert "Unable to connect to the database" in response.json["message"]


def test_table_metadata_query_level_operational_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    An ``OperationalError`` that is a query-level failure (not a connection
    failure) must not get the curated connection message; it falls through to
    the reflection-failure response.
    """
    from sqlalchemy.exc import OperationalError

    database = mocker.MagicMock()
    database.backend = "sqlite"
    database.db_engine_spec.get_table_metadata.side_effect = OperationalError(
        "select", None, Exception("no such column: foo")
    )
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")

    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 422
    assert "Unable to connect to the database" not in response.json["message"]
    assert "no such column" in response.json["message"]


def test_table_metadata_no_table(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_metadata` endpoint when no table name is passed.
    """
    database = mocker.MagicMock()
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)

    response = client.get("/api/v1/database/1/table_metadata/?schema=s&catalog=c")
    assert response.status_code == 422
    assert response.json == {
        "errors": [
            {
                "message": "An error happened when validating the request",
                "error_type": "INVALID_PAYLOAD_SCHEMA_ERROR",
                "level": "error",
                "extra": {
                    "messages": {"name": ["Missing data for required field."]},
                    "issue_codes": [
                        {
                            "code": 1020,
                            "message": "Issue 1020 - The submitted payload has the incorrect schema.",  # noqa: E501
                        }
                    ],
                },
            }
        ]
    }


def test_table_metadata_slashes(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_metadata` endpoint with names that have slashes.
    """
    database = mocker.MagicMock()
    database.backend = "postgresql"
    database.db_engine_spec.get_table_metadata.return_value = {"hello": "world"}
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")

    client.get("/api/v1/database/1/table_metadata/?name=foo/bar")
    database.db_engine_spec.get_table_metadata.assert_called_with(
        database,
        Table("foo/bar"),
        Partition(False, ()),
    )


def test_table_metadata_invalid_database(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_metadata` endpoint when the database is invalid.
    """
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=None)

    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 404
    assert response.json == {
        "errors": [
            {
                "message": "No such database",
                "error_type": "DATABASE_NOT_FOUND_ERROR",
                "level": "error",
                "extra": {
                    "issue_codes": [
                        {
                            "code": 1011,
                            "message": "Issue 1011 - Superset encountered an unexpected error.",  # noqa: E501
                        },
                        {
                            "code": 1036,
                            "message": "Issue 1036 - The database was deleted.",
                        },
                    ]
                },
            }
        ]
    }


def test_table_metadata_unauthorized(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_metadata` endpoint when the user is unauthorized.
    """
    database = mocker.MagicMock()
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch(
        "superset.databases.api.security_manager.raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
                message="You don't have access to the table",
                level=ErrorLevel.ERROR,
            )
        ),
    )

    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 404
    assert response.json == {
        "errors": [
            {
                "message": "No such table",
                "error_type": "TABLE_NOT_FOUND_ERROR",
                "level": "error",
                "extra": None,
            }
        ]
    }


def test_table_extra_metadata_happy_path(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_extra_metadata` endpoint.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.get_extra_table_metadata.return_value = {"hello": "world"}
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")

    response = client.get("/api/v1/database/1/table_metadata/extra/?name=t")
    assert response.json == {"hello": "world"}
    database.db_engine_spec.get_extra_table_metadata.assert_called_with(
        database,
        Table("t"),
    )

    response = client.get("/api/v1/database/1/table_metadata/extra/?name=t&schema=s")
    database.db_engine_spec.get_extra_table_metadata.assert_called_with(
        database,
        Table("t", "s"),
    )

    response = client.get("/api/v1/database/1/table_metadata/extra/?name=t&catalog=c")
    database.db_engine_spec.get_extra_table_metadata.assert_called_with(
        database,
        Table("t", None, "c"),
    )

    response = client.get(
        "/api/v1/database/1/table_metadata/extra/?name=t&schema=s&catalog=c"
    )
    database.db_engine_spec.get_extra_table_metadata.assert_called_with(
        database,
        Table("t", "s", "c"),
    )


def test_table_extra_metadata_database_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_extra_metadata` endpoint when the database itself fails.

    Errors raised by the customer's database should result in a 422 and not be
    logged as unhandled exceptions.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.get_extra_table_metadata.side_effect = OperationalError(
        "SELECT 1", {}, Exception("too many errors talking to a worker node")
    )
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")
    logger = mocker.patch("superset.databases.api.logger")

    response = client.get("/api/v1/database/1/table_metadata/extra/?name=t")

    assert response.status_code == 422
    assert "too many errors talking to a worker node" in response.json["message"]
    logger.warning.assert_called_once()
    logger.exception.assert_not_called()
    logger.error.assert_not_called()


def test_table_extra_metadata_no_table(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_extra_metadata` endpoint when no table name is passed.
    """
    database = mocker.MagicMock()
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)

    response = client.get("/api/v1/database/1/table_metadata/extra/?schema=s&catalog=c")
    assert response.status_code == 422
    assert response.json == {
        "errors": [
            {
                "message": "An error happened when validating the request",
                "error_type": "INVALID_PAYLOAD_SCHEMA_ERROR",
                "level": "error",
                "extra": {
                    "messages": {"name": ["Missing data for required field."]},
                    "issue_codes": [
                        {
                            "code": 1020,
                            "message": "Issue 1020 - The submitted payload has the incorrect schema.",  # noqa: E501
                        }
                    ],
                },
            }
        ]
    }


def test_table_extra_metadata_slashes(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_extra_metadata` endpoint with names that have slashes.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.get_extra_table_metadata.return_value = {"hello": "world"}
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")

    client.get("/api/v1/database/1/table_metadata/extra/?name=foo/bar")
    database.db_engine_spec.get_extra_table_metadata.assert_called_with(
        database,
        Table("foo/bar"),
    )


def test_table_extra_metadata_invalid_database(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_extra_metadata` endpoint when the database is invalid.
    """
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=None)

    response = client.get("/api/v1/database/1/table_metadata/extra/?name=t")
    assert response.status_code == 404
    assert response.json == {
        "errors": [
            {
                "message": "No such database",
                "error_type": "DATABASE_NOT_FOUND_ERROR",
                "level": "error",
                "extra": {
                    "issue_codes": [
                        {
                            "code": 1011,
                            "message": "Issue 1011 - Superset encountered an unexpected error.",  # noqa: E501
                        },
                        {
                            "code": 1036,
                            "message": "Issue 1036 - The database was deleted.",
                        },
                    ]
                },
            }
        ]
    }


def test_table_extra_metadata_unauthorized(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `table_extra_metadata` endpoint when the user is unauthorized.
    """
    database = mocker.MagicMock()
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch(
        "superset.databases.api.security_manager.raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
                message="You don't have access to the table",
                level=ErrorLevel.ERROR,
            )
        ),
    )

    response = client.get("/api/v1/database/1/table_metadata/extra/?name=t")
    assert response.status_code == 404
    assert response.json == {
        "errors": [
            {
                "message": "No such table",
                "error_type": "TABLE_NOT_FOUND_ERROR",
                "level": "error",
                "extra": None,
            }
        ]
    }


def test_catalogs(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `catalogs` endpoint.
    """
    database = mocker.MagicMock()
    database.get_all_catalog_names.return_value = {"db1", "db2"}
    DatabaseDAO = mocker.patch("superset.databases.api.DatabaseDAO")  # noqa: N806
    DatabaseDAO.find_by_id.return_value = database

    security_manager = mocker.patch(
        "superset.databases.api.security_manager",
        new=mocker.MagicMock(),
    )
    security_manager.get_catalogs_accessible_by_user.return_value = {"db2"}

    response = client.get("/api/v1/database/1/catalogs/")
    assert response.status_code == 200
    assert response.json == {"result": ["db2"]}
    database.get_all_catalog_names.assert_called_with(
        cache=database.catalog_cache_enabled,
        cache_timeout=database.catalog_cache_timeout,
        force=False,
    )
    security_manager.get_catalogs_accessible_by_user.assert_called_with(
        database,
        {"db1", "db2"},
    )

    response = client.get("/api/v1/database/1/catalogs/?q=(force:!t)")
    database.get_all_catalog_names.assert_called_with(
        cache=database.catalog_cache_enabled,
        cache_timeout=database.catalog_cache_timeout,
        force=True,
    )


def test_catalogs_unexpected_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `catalogs` endpoint returns a SIP-40 422 for unexpected errors.
    """
    database = mocker.MagicMock()
    database.get_all_catalog_names.side_effect = ValueError("driver exploded")
    database.db_engine_spec.extract_errors.return_value = [
        SupersetError(
            message="driver exploded",
            error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            level=ErrorLevel.ERROR,
        )
    ]
    DatabaseDAO = mocker.patch("superset.databases.api.DatabaseDAO")  # noqa: N806
    DatabaseDAO.find_by_id.return_value = database
    mocker.patch("superset.databases.api.security_manager", new=mocker.MagicMock())

    response = client.get("/api/v1/database/1/catalogs/")
    assert response.status_code == 422
    assert response.json["errors"][0]["message"] == "driver exploded"
    database.db_engine_spec.extract_errors.assert_called_once()


def test_catalogs_ssh_tunnel_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `catalogs` endpoint leaves SSH tunnel errors to the app handler (400).
    """
    database = mocker.MagicMock()
    database.get_all_catalog_names.side_effect = sshtunnel.BaseSSHTunnelForwarderError(
        "Could not establish session to SSH gateway"
    )
    DatabaseDAO = mocker.patch("superset.databases.api.DatabaseDAO")  # noqa: N806
    DatabaseDAO.find_by_id.return_value = database
    mocker.patch("superset.databases.api.security_manager", new=mocker.MagicMock())

    response = client.get("/api/v1/database/1/catalogs/")
    assert response.status_code == 400
    assert (
        response.json["errors"][0]["error_type"]
        == SupersetErrorType.CONNECTION_HOST_DOWN_ERROR.value
    )


def test_catalogs_with_oauth2(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `catalogs` endpoint when OAuth2 is needed.
    """
    database = mocker.MagicMock()
    database.get_all_catalog_names.side_effect = OAuth2RedirectError(
        "url",
        "tab_id",
        "redirect_uri",
    )
    DatabaseDAO = mocker.patch("superset.databases.api.DatabaseDAO")  # noqa: N806
    DatabaseDAO.find_by_id.return_value = database

    security_manager = mocker.patch(
        "superset.databases.api.security_manager",
        new=mocker.MagicMock(),
    )
    security_manager.get_catalogs_accessible_by_user.return_value = {"db2"}

    response = client.get("/api/v1/database/1/catalogs/")
    assert response.status_code == 403
    assert response.json == {
        "errors": [
            {
                "message": "You don't have permission to access the data.",
                "error_type": "OAUTH2_REDIRECT",
                "level": "warning",
                "extra": {
                    "url": "url",
                    "tab_id": "tab_id",
                    "redirect_uri": "redirect_uri",
                },
            }
        ]
    }


def test_schemas(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `schemas` endpoint.
    """
    from superset.databases.api import DatabaseRestApi

    database = mocker.MagicMock()
    database.get_all_schema_names.return_value = {"schema1", "schema2"}
    datamodel = mocker.patch.object(DatabaseRestApi, "datamodel")
    datamodel.get.return_value = database

    security_manager = mocker.patch(
        "superset.databases.api.security_manager",
        new=mocker.MagicMock(),
    )
    security_manager.get_schemas_accessible_by_user.return_value = {"schema2"}

    response = client.get("/api/v1/database/1/schemas/")
    assert response.status_code == 200
    assert response.json == {"result": ["schema2"]}
    database.get_all_schema_names.assert_called_with(
        catalog=None,
        cache=database.schema_cache_enabled,
        cache_timeout=database.schema_cache_timeout,
        force=False,
    )
    security_manager.get_schemas_accessible_by_user.assert_called_with(
        database,
        None,
        {"schema1", "schema2"},
    )

    response = client.get("/api/v1/database/1/schemas/?q=(force:!t)")
    database.get_all_schema_names.assert_called_with(
        catalog=None,
        cache=database.schema_cache_enabled,
        cache_timeout=database.schema_cache_timeout,
        force=True,
    )

    response = client.get("/api/v1/database/1/schemas/?q=(force:!t,catalog:catalog2)")
    database.get_all_schema_names.assert_called_with(
        catalog="catalog2",
        cache=database.schema_cache_enabled,
        cache_timeout=database.schema_cache_timeout,
        force=True,
    )
    security_manager.get_schemas_accessible_by_user.assert_called_with(
        database,
        "catalog2",
        {"schema1", "schema2"},
    )


def test_schemas_with_oauth2(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `schemas` endpoint when OAuth2 is needed.
    """
    from superset.databases.api import DatabaseRestApi

    database = mocker.MagicMock()
    database.get_all_schema_names.side_effect = OAuth2RedirectError(
        "url",
        "tab_id",
        "redirect_uri",
    )
    datamodel = mocker.patch.object(DatabaseRestApi, "datamodel")
    datamodel.get.return_value = database

    security_manager = mocker.patch(
        "superset.databases.api.security_manager",
        new=mocker.MagicMock(),
    )
    security_manager.get_schemas_accessible_by_user.return_value = {"schema2"}

    response = client.get("/api/v1/database/1/schemas/")
    assert response.status_code == 403
    assert response.json == {
        "errors": [
            {
                "message": "You don't have permission to access the data.",
                "error_type": "OAUTH2_REDIRECT",
                "level": "warning",
                "extra": {
                    "url": "url",
                    "tab_id": "tab_id",
                    "redirect_uri": "redirect_uri",
                },
            }
        ]
    }


def test_schemas_unexpected_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `schemas` endpoint returns a SIP-40 422 for unexpected errors.
    """
    from superset.databases.api import DatabaseRestApi

    database = mocker.MagicMock()
    database.get_all_schema_names.side_effect = ValueError("driver exploded")
    database.db_engine_spec.extract_errors.return_value = [
        SupersetError(
            message="driver exploded",
            error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            level=ErrorLevel.ERROR,
        )
    ]
    datamodel = mocker.patch.object(DatabaseRestApi, "datamodel")
    datamodel.get.return_value = database
    mocker.patch("superset.databases.api.security_manager", new=mocker.MagicMock())

    response = client.get("/api/v1/database/1/schemas/")
    assert response.status_code == 422
    assert response.json["errors"][0]["message"] == "driver exploded"
    database.db_engine_spec.extract_errors.assert_called_once()


def test_schemas_ssh_tunnel_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test the `schemas` endpoint leaves SSH tunnel errors to the app handler (400).
    """
    from superset.databases.api import DatabaseRestApi

    database = mocker.MagicMock()
    database.get_all_schema_names.side_effect = sshtunnel.BaseSSHTunnelForwarderError(
        "Could not establish session to SSH gateway"
    )
    datamodel = mocker.patch.object(DatabaseRestApi, "datamodel")
    datamodel.get.return_value = database
    mocker.patch("superset.databases.api.security_manager", new=mocker.MagicMock())

    response = client.get("/api/v1/database/1/schemas/")
    assert response.status_code == 400
    assert (
        response.json["errors"][0]["error_type"]
        == SupersetErrorType.CONNECTION_HOST_DOWN_ERROR.value
    )


def test_export_includes_configuration_method(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """
    Test that exporting a database
    includes the 'configuration_method' field in the YAML.
    """
    import zipfile

    import rison

    from superset.models.core import Database

    # Create a database with a non-default configuration_method
    db_obj = Database(
        database_name="export_test_db",
        sqlalchemy_uri="bigquery://gcp-project-id/",
        configuration_method="dynamic_form",
        uuid=UUID("12345678-1234-5678-1234-567812345678"),
    )
    db.session.add(db_obj)
    db.session.commit()

    rison_ids = rison.dumps([db_obj.id])
    response = client.get(f"/api/v1/database/export/?q={rison_ids}")
    assert response.status_code == 200

    # Read the zip file from the response
    buf = BytesIO(response.data)
    with zipfile.ZipFile(buf) as zf:
        # Find the database yaml file
        db_yaml_path = None
        for name in zf.namelist():
            if (
                name.endswith(".yaml")
                and name.startswith("database_export_")
                and "/databases/" in name
            ):
                db_yaml_path = name
                break
        assert db_yaml_path, "Database YAML not found in export zip"
        with zf.open(db_yaml_path) as f:
            db_yaml = yaml.safe_load(f.read())
    # Assert configuration_method is present and correct
    assert "configuration_method" in db_yaml
    assert db_yaml["configuration_method"] == "dynamic_form"


def test_import_includes_configuration_method(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that importing a database YAML with configuration_method
    sets the value on the imported DB connection.
    """
    from io import BytesIO
    from unittest.mock import patch

    import yaml
    from flask import g, has_app_context, has_request_context

    from superset import db, security_manager
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = db.session
    Database.metadata.create_all(db.session.get_bind())

    def find_by_id_side_effect(db_id):
        return db.session.query(Database).filter_by(id=db_id).first()

    DatabaseDAO = mocker.patch("superset.databases.api.DatabaseDAO")  # noqa: N806
    DatabaseDAO.find_by_id.side_effect = find_by_id_side_effect

    metadata = {
        "version": "1.0.0",
        "type": "Database",
        "timestamp": "2025-12-08T18:06:31.356738+00:00",
    }
    db_yaml = {
        "database_name": "Test_Import_Configuration_Method",
        "sqlalchemy_uri": "bigquery://gcp-project-id/",
        "cache_timeout": 0,
        "expose_in_sqllab": True,
        "allow_run_async": False,
        "allow_ctas": False,
        "allow_cvas": False,
        "allow_dml": False,
        "allow_csv_upload": False,
        "extra": {"allows_virtual_table_explore": True},
        "impersonate_user": False,
        "uuid": "87654321-4321-8765-4321-876543218765",
        "configuration_method": "dynamic_form",
        "version": "1.0.0",
    }
    contents = {
        "metadata.yaml": yaml.safe_dump(metadata),
        "databases/test.yaml": yaml.safe_dump(db_yaml),
    }

    with (
        patch("superset.databases.api.is_zipfile", return_value=True),
        patch("superset.databases.api.open_import_bundle"),
        patch("superset.databases.api.get_contents_from_bundle", return_value=contents),
    ):
        form_data = {"formData": (BytesIO(b"test"), "test.zip")}
        response = client.post(
            "/api/v1/database/import/",
            data=form_data,
            content_type="multipart/form-data",
        )
        db.session.commit()
        db.session.remove()
    assert response.status_code == 200, response.data

    db_obj = (
        db.session.query(Database)
        .filter_by(database_name="Test_Import_Configuration_Method")
        .first()
    )
    assert db_obj is not None, "Database not found in SQLAlchemy session after import"
    assert hasattr(db_obj, "configuration_method"), (
        "'configuration_method' not found on model"
    )
    assert db_obj.configuration_method == "dynamic_form", (
        "Expected configuration_method 'dynamic_form', got "
        f"{db_obj.configuration_method}"
    )

    user = None
    if has_request_context() or has_app_context():
        user = getattr(g, "user", None)
    if user and getattr(user, "is_authenticated", False) and hasattr(user, "id"):
        db_obj.created_by = security_manager.get_user_by_id(user.id)
        db.session.commit()
    get_resp = client.get(
        "/api/v1/database/?q=(filters:!((col:database_name,opr:eq,value:'Test_Import_Configuration_Method')))"
    )
    result = get_resp.json["result"]
    assert result, "No database returned from API after import."
    db_obj_api = result[0]
    assert "configuration_method" in db_obj_api, (
        f"'configuration_method' not found in database list response: {db_obj_api}"
    )
    assert db_obj_api["configuration_method"] == "dynamic_form"


@pytest.mark.parametrize(
    "drivers,expect_parameters",
    [
        # every pydruid dialect (`druid`, `druid+http`, `druid+https`) reports "rest"
        ({"rest"}, True),
        ({"other"}, False),
    ],
)
def test_available_druid_dynamic_form(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    drivers: set[str],
    expect_parameters: bool,
) -> None:
    """
    Druid is offered with the dynamic connection form when pydruid's "rest"
    driver is detected, and falls back to the SQLAlchemy URI box otherwise.
    """
    from superset.db_engine_specs.druid import DruidEngineSpec

    mocker.patch(
        "superset.databases.api.get_available_engine_specs",
        return_value={DruidEngineSpec: drivers},
    )

    response = client.get("/api/v1/database/available/")
    assert response.status_code == 200

    (druid,) = response.json["databases"]
    assert druid["engine"] == "druid"
    assert druid["default_driver"] == "rest"
    assert druid["available_drivers"] == sorted(drivers)
    assert ("parameters" in druid) is expect_parameters
    if expect_parameters:
        assert set(druid["parameters"]["required"]) == {"host", "port"}
        assert "database" not in druid["parameters"]["properties"]
        assert (
            druid["sqlalchemy_uri_placeholder"]
            == "druid://user:password@host:port/druid/v2/sql/"
        )


def test_related_objects_includes_datasets(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """The delete confirmation reads its dependents from this endpoint.

    ``DeleteDatabaseCommand`` refuses to delete a database while any dataset
    references it, so a response without a datasets block leaves the modal
    reporting no dependents for a database that cannot be deleted.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    database = Database(database_name="related_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.add(SqlaTable(table_name="qa_orders", database=database))
    db.session.commit()

    response = client.get(f"/api/v1/database/{database.id}/related_objects/")
    assert response.status_code == 200

    payload = response.json
    assert payload["datasets"]["count"] == 1
    assert payload["datasets"]["result"][0]["table_name"] == "qa_orders"


def test_related_objects_counts_saved_queries(
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """The delete confirmation warns how many saved queries will be deleted.

    Only the count is returned: saved queries are private to the users who saved
    them, and this route only requires ``can_read`` on Database.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database
    from superset.models.sql_lab import SavedQuery

    DatabaseRestApi.datamodel._session = session

    SavedQuery.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    database = Database(database_name="saved_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()
    db.session.add_all(
        [
            SavedQuery(db_id=database.id, label="alice's revenue", sql="select 1"),
            SavedQuery(db_id=database.id, label="bob's orders", sql="select 2"),
        ]
    )
    db.session.commit()

    response = client.get(f"/api/v1/database/{database.id}/related_objects/")
    assert response.status_code == 200

    assert response.json["saved_queries"] == {"count": 2}
    assert "revenue" not in response.text


def test_related_objects_datasets_filtered_by_access(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """Dataset names are access-filtered; the blocking count is not.

    This route only requires ``can_read`` on Database, and ``DatabaseFilter``
    admits a caller holding ``datasource_access`` on a single dataset in the
    database. Returning every dataset name would let such a caller enumerate
    datasets they hold no permission on. The count stays unfiltered because it
    is what explains the delete being blocked, and a bare number discloses far
    less than a name and schema.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.databases.api import DatabaseRestApi
    from superset.extensions import security_manager
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    database = Database(database_name="mixed_access_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.add(SqlaTable(table_name="visible", database=database))
    db.session.add(SqlaTable(table_name="secret", database=database))
    db.session.commit()

    mocker.patch.object(
        security_manager,
        "can_access_datasource",
        side_effect=lambda datasource: datasource.table_name == "visible",
    )

    response = client.get(f"/api/v1/database/{database.id}/related_objects/")
    assert response.status_code == 200

    payload = response.json
    # Both datasets block the delete, so both are counted...
    assert payload["datasets"]["count"] == 2
    # ...but only the accessible one is named.
    assert [d["table_name"] for d in payload["datasets"]["result"]] == ["visible"]


def test_related_objects_limits_dataset_details(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """The response returns only the dataset details the modal can display."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.databases.api import DatabaseRestApi, MAX_RELATED_DATASETS
    from superset.extensions import security_manager
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    database = Database(database_name="large_related_db", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.add_all(
        SqlaTable(table_name=f"table_{index:02}", database=database)
        for index in range(MAX_RELATED_DATASETS + 2)
    )
    db.session.commit()

    can_access = mocker.patch.object(
        security_manager,
        "can_access_datasource",
        return_value=True,
    )

    response = client.get(f"/api/v1/database/{database.id}/related_objects/")
    assert response.status_code == 200

    payload = response.json["datasets"]
    assert payload["count"] == MAX_RELATED_DATASETS + 2
    assert len(payload["result"]) == MAX_RELATED_DATASETS
    assert can_access.call_count == MAX_RELATED_DATASETS


@pytest.mark.parametrize("valid", [True, False])
def test_partial_update_validates_embedded_credentials_with_the_stored_engine(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    valid: bool,
) -> None:
    """PUT retains engine-specific validation when the caller omits the URI."""
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    class TokenEngineSpec(SqliteEngineSpec):
        @classmethod
        def validate_embedded_credentials(
            cls, credentials: Any
        ) -> dict[str, str] | None:
            if isinstance(credentials, dict) and credentials.get("token"):
                return credentials
            return None

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch(
        "superset.extensions.feature_flag_manager.get_feature_flags",
        return_value={"EMBEDDED_CREDENTIAL_FALLBACK": True, "EMBEDDED_SUPERSET": True},
    )
    mocker.patch.object(Database, "get_db_engine_spec", return_value=TokenEngineSpec)
    mocker.patch.object(Database, "get_default_catalog", return_value=None)
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.commands.database.update.SyncPermissionsCommand.run")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    database = Database(
        database_name="test_db", sqlalchemy_uri="sqlite://", encrypted_extra="{}"
    )
    session.add(database)
    session.commit()
    database_id = database.id
    credentials = (
        {"token": "engine-token"} if valid else {"username": "svc", "password": "pw"}
    )
    payload = {
        "masked_encrypted_extra": json.dumps({"embedded_credentials": credentials})
    }

    response = client.put(f"/api/v1/database/{database_id}", json=payload)

    assert response.status_code == (200 if valid else 400)
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert json.loads(stored.encrypted_extra) == (
        {"embedded_credentials": credentials} if valid else {}
    )


@pytest.mark.parametrize("rename", [False, True])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_removed_embedded_credential_round_trips_through_the_dialog(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    rename: bool,
) -> None:
    """
    After the credential is cleared, re-saving what the dialog loaded succeeds.

    The empty password used to come back masked, so the dialog re-posted an
    empty username with a mask, which reads as half-filled: every later save of
    the connection, even a rename, answered 400 (QA OEF-SECRET-07).
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.commands.database.update.SyncPermissionsCommand.run")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    mocker.patch.object(Database, "get_default_catalog", return_value=None)
    # The Snowflake override lists specific paths; the base default masks `$.*`.
    mocker.patch.object(
        SqliteEngineSpec,
        "encrypted_extra_sensitive_fields",
        {"$.embedded_credentials.password": "Embedded Fallback Password"},
    )
    removed = {"embedded_credentials": {"username": "", "password": ""}}
    database = Database(
        database_name="test_database",
        sqlalchemy_uri="sqlite://",
        encrypted_extra=json.dumps(removed),
    )
    session.add(database)
    session.commit()
    database_id = database.id

    loaded = client.get(f"/api/v1/database/{database_id}/connection").json["result"]
    assert json.loads(loaded["masked_encrypted_extra"]) == removed
    payload = {"masked_encrypted_extra": loaded["masked_encrypted_extra"]}
    if rename:
        payload["database_name"] = "renamed"

    response = client.put(f"/api/v1/database/{database_id}", json=payload)

    assert response.status_code == 200, response.json
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert json.loads(stored.encrypted_extra) == removed


_EMBEDDED_CLIENT = {
    "id": "client",
    "secret": "secret",
    "scope": "refresh_token",
    "authorization_request_uri": "https://oauth.example/authorize",
    "token_request_uri": "https://oauth.example/token",
}
_EMBEDDED_CREDENTIALS = {"username": "embedded_svc", "password": "embedded_pw"}


def _stored_embedded_connection(
    mocker: MockerFixture,
    session: Session,
    encrypted_extra: dict[str, Any],
    *,
    impersonate_user: bool = True,
) -> int:
    """Store a connection on an engine that opted into the embedded fallback."""
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch.object(SqliteEngineSpec, "supports_embedded_credential_fallback", True)
    mocker.patch.object(Database, "get_default_catalog", return_value=None)
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.commands.database.update.SyncPermissionsCommand.run")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    database = Database(
        database_name="test_db",
        sqlalchemy_uri="sqlite://",
        impersonate_user=impersonate_user,
        encrypted_extra=json.dumps(encrypted_extra),
    )
    session.add(database)
    session.commit()
    return database.id


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_turning_impersonation_off_is_refused_while_a_credential_is_stored(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    ``{"impersonate_user": false}`` alone used to be accepted, leaving
    the credential stored while every embedded viewer ran as the base account.
    """
    from superset.models.core import Database

    stored_extra = {
        "oauth2_client_info": _EMBEDDED_CLIENT,
        "embedded_credentials": _EMBEDDED_CREDENTIALS,
    }
    database_id = _stored_embedded_connection(mocker, session, stored_extra)

    response = client.put(
        f"/api/v1/database/{database_id}", json={"impersonate_user": False}
    )

    assert response.status_code == 400
    assert "Clear the embedded credentials" in str(response.json)
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert stored.impersonate_user is True
    assert json.loads(stored.encrypted_extra) == stored_extra


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_turning_impersonation_off_while_clearing_the_credential_is_allowed(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    from superset.models.core import Database

    database_id = _stored_embedded_connection(
        mocker,
        session,
        {
            "oauth2_client_info": _EMBEDDED_CLIENT,
            "embedded_credentials": _EMBEDDED_CREDENTIALS,
        },
    )

    response = client.put(
        f"/api/v1/database/{database_id}",
        json={
            "impersonate_user": False,
            "masked_encrypted_extra": json.dumps(
                {"oauth2_client_info": _EMBEDDED_CLIENT}
            ),
        },
    )

    assert response.status_code == 200, response.json
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert stored.impersonate_user is False
    assert "embedded_credentials" not in json.loads(stored.encrypted_extra)


def _fallback_off(mocker: MockerFixture) -> None:
    mocker.patch(
        "superset.extensions.feature_flag_manager.get_feature_flags",
        return_value={"EMBEDDED_CREDENTIAL_FALLBACK": False, "EMBEDDED_SUPERSET": True},
    )


def test_a_credential_is_refused_while_the_fallback_is_off(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    With the fallback off, a credential PUT on a non-impersonating
    connection used to be stored unchecked and go live when the flag came on.
    """
    from superset.models.core import Database

    _fallback_off(mocker)
    database_id = _stored_embedded_connection(
        mocker, session, {}, impersonate_user=False
    )

    response = client.put(
        f"/api/v1/database/{database_id}",
        json={
            "masked_encrypted_extra": json.dumps(
                {"embedded_credentials": {"username": "EMBED_VIEWER"}}
            )
        },
    )

    assert response.status_code == 400
    assert "can't be added or changed" in str(response.json)
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert json.loads(stored.encrypted_extra) == {}


@pytest.mark.parametrize("rename", [False, True])
def test_a_stored_credential_round_trips_while_the_fallback_is_off(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    rename: bool,
) -> None:
    """
    OEF-REG-07: re-saving what the dialog loaded, with its masked secrets, is not
    a change, and the stored credential survives for when the flag returns.
    """
    from superset.constants import PASSWORD_MASK
    from superset.models.core import Database

    _fallback_off(mocker)
    # The Snowflake override lists specific paths; the base default masks `$.*`.
    mocker.patch.object(SqliteEngineSpec, "encrypted_extra_sensitive_fields", set())
    stored_extra = {
        "oauth2_client_info": _EMBEDDED_CLIENT,
        "embedded_credentials": _EMBEDDED_CREDENTIALS,
    }
    database_id = _stored_embedded_connection(mocker, session, stored_extra)

    loaded = client.get(f"/api/v1/database/{database_id}/connection").json["result"]
    masked = json.loads(loaded["masked_encrypted_extra"])
    assert masked["embedded_credentials"]["password"] == PASSWORD_MASK
    payload = {"masked_encrypted_extra": loaded["masked_encrypted_extra"]}
    if rename:
        payload["database_name"] = "renamed"

    response = client.put(f"/api/v1/database/{database_id}", json=payload)

    assert response.status_code == 200, response.json
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert json.loads(stored.encrypted_extra) == stored_extra


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_credential_is_refused_on_a_blank_oauth2_client(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    A client block with an empty id and secret used to pass the
    save check, and guests were then served through the fallback account.
    """
    from flask import current_app

    from superset.models.core import Database

    mocker.patch.dict(current_app.config, {"DATABASE_OAUTH2_CLIENTS": {}})
    blank_client = {**_EMBEDDED_CLIENT, "id": "", "secret": ""}
    database_id = _stored_embedded_connection(
        mocker, session, {"oauth2_client_info": blank_client}
    )

    response = client.put(
        f"/api/v1/database/{database_id}",
        json={
            "masked_encrypted_extra": json.dumps(
                {
                    "oauth2_client_info": blank_client,
                    "embedded_credentials": _EMBEDDED_CREDENTIALS,
                }
            )
        },
    )

    assert response.status_code == 400
    assert "Configure OAuth2 client information" in str(response.json)
    session.expire_all()
    stored = session.get(Database, database_id)
    assert stored is not None
    assert json.loads(stored.encrypted_extra) == {"oauth2_client_info": blank_client}


OAUTH2_ONLY_SNOWFLAKE_URI = "snowflake://account/TEST_DB?warehouse=WAREHOUSE_1"
OAUTH2_ONLY_CLIENT_INFO = {
    "id": "client-id",
    "secret": "client-secret",
    "authorization_request_uri": (
        "https://account.snowflakecomputing.com/oauth/authorize"
    ),
    "token_request_uri": "https://account.snowflakecomputing.com/oauth/token-request",
    "scope": "refresh_token",
}


@pytest.mark.parametrize(
    "sqlalchemy_uri",
    [
        "snowflake://account/TEST_DB?warehouse=WAREHOUSE_2",
        "snowflake://account/OTHER_DB?warehouse=WAREHOUSE_1",
        "snowflake://account/TEST_DB?role=ANALYST&warehouse=WAREHOUSE_1",
    ],
)
@pytest.mark.parametrize(
    "secret, saved",
    [("client-secret", True), ("new-secret", True), (PASSWORD_MASK, False)],
)
def test_update_oauth2_only_snowflake_connection_settings(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    sqlalchemy_uri: str,
    secret: str,
    saved: bool,
) -> None:
    """
    Changing the warehouse, database or role of an OAuth2-only Snowflake
    connection saves once the client secret is re-entered.

    The connection has no URI password, so the destination-change guard only
    looks at the OAuth2 client secret. Re-entering the stored value used to read
    as reusing it, because unmasking it rebuilt the stored blob byte for byte,
    and the save was refused with the "effective destination" error. A secret
    left masked is still refused, and the stored connection is left unchanged.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.commands.database.update.SyncPermissionsCommand.run")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    mocker.patch.object(Database, "get_default_catalog", return_value="TEST_DB")
    # An earlier save stores the blob as `json.dumps` renders it.
    stored = json.dumps({"oauth2_client_info": OAUTH2_ONLY_CLIENT_INFO})
    database = Database(
        database_name="snowflake_oauth2",
        encrypted_extra=stored,
        impersonate_user=True,
    )
    database.set_sqlalchemy_uri(OAUTH2_ONLY_SNOWFLAKE_URI)
    session.add(database)
    session.commit()
    database_id = database.id
    assert database.password is None

    response = client.put(
        f"/api/v1/database/{database_id}",
        json={
            "sqlalchemy_uri": sqlalchemy_uri,
            "masked_encrypted_extra": json.dumps(
                {"oauth2_client_info": {**OAUTH2_ONLY_CLIENT_INFO, "secret": secret}}
            ),
        },
    )

    assert response.status_code == (200 if saved else 422), response.json
    session.expire_all()
    updated = session.get(Database, database_id)
    assert updated is not None
    if saved:
        assert updated.sqlalchemy_uri == sqlalchemy_uri
        assert (
            json.loads(updated.encrypted_extra)["oauth2_client_info"]["secret"]
            == secret
        )
    else:
        assert "effective destination" in response.json["message"]["sqlalchemy_uri"]
        assert updated.sqlalchemy_uri == OAUTH2_ONLY_SNOWFLAKE_URI
        assert updated.encrypted_extra == stored


def test_update_oauth2_only_snowflake_connection_keeps_masked_secret(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    A save that leaves the connection settings alone keeps the masked secret.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.commands.database.update.SyncPermissionsCommand.run")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    mocker.patch.object(Database, "get_default_catalog", return_value="TEST_DB")
    stored = json.dumps({"oauth2_client_info": OAUTH2_ONLY_CLIENT_INFO})
    database = Database(
        database_name="snowflake_oauth2",
        encrypted_extra=stored,
        impersonate_user=True,
    )
    database.set_sqlalchemy_uri(OAUTH2_ONLY_SNOWFLAKE_URI)
    session.add(database)
    session.commit()
    database_id = database.id

    loaded = client.get(f"/api/v1/database/{database_id}/connection").json["result"]
    assert (
        json.loads(loaded["masked_encrypted_extra"])["oauth2_client_info"]["secret"]
        == PASSWORD_MASK
    )

    response = client.put(
        f"/api/v1/database/{database_id}",
        json={
            "database_name": "renamed",
            "sqlalchemy_uri": loaded["sqlalchemy_uri"],
            "masked_encrypted_extra": loaded["masked_encrypted_extra"],
        },
    )

    assert response.status_code == 200, response.json
    session.expire_all()
    updated = session.get(Database, database_id)
    assert updated is not None
    assert updated.database_name == "renamed"
    assert updated.encrypted_extra == stored


def test_available_databricks_includes_dynamic_form(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """An installed official Databricks driver exposes the connection form."""
    from superset.db_engine_specs.databricks import DatabricksPythonConnectorEngineSpec

    mocker.patch(
        "superset.databases.api.get_available_engine_specs",
        return_value={DatabricksPythonConnectorEngineSpec: {"databricks"}},
    )

    response: TestResponse = client.get("/api/v1/database/available/")

    assert response.status_code == 200
    assert response.json is not None
    entry: dict[str, Any] = response.json["databases"][0]
    assert entry["engine"] == "databricks"
    assert entry["available_drivers"] == ["databricks"]
    assert entry["default_driver"] == "databricks"
    assert entry["parameters"]
    assert {"host", "http_path_field", "access_token"} <= set(
        entry["parameters"]["properties"]
    )


def test_available_hides_legacy_databricks(
    mocker: MockerFixture,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """New connections offer the supported Databricks form, not the legacy one."""
    from superset.db_engine_specs.databricks import (
        DatabricksNativeEngineSpec,
        DatabricksPythonConnectorEngineSpec,
    )

    mocker.patch(
        "superset.databases.api.get_available_engine_specs",
        return_value={
            DatabricksNativeEngineSpec: {"connector"},
            DatabricksPythonConnectorEngineSpec: {"databricks-sql-python"},
        },
    )
    response = client.get("/api/v1/database/available/")
    assert response.status_code == 200
    assert [item["name"] for item in response.json["databases"]] == ["Databricks"]


@pytest.mark.parametrize(
    "drivers",
    [{"pyodbc"}, {"pymssql", "pyodbc"}],
)
def test_available_keeps_azure_synapse_on_uri_form(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    drivers: set[str],
) -> None:
    """
    Azure Synapse never gets the dynamic form, whichever MSSQL drivers are
    installed; SQL Server gets it only when pymssql is available.
    """
    from superset.db_engine_specs.mssql import AzureSynapseSpec, MssqlEngineSpec

    mocker.patch(
        "superset.databases.api.get_available_engine_specs",
        return_value={MssqlEngineSpec: drivers, AzureSynapseSpec: drivers},
    )

    response = client.get("/api/v1/database/available/")

    assert response.status_code == 200
    databases = {db["name"]: db for db in response.json["databases"]}
    assert "parameters" not in databases["Azure Synapse"]
    assert ("parameters" in databases["Microsoft SQL Server"]) is ("pymssql" in drivers)


def test_available_includes_sensitive_field_labels(
    mocker: MockerFixture,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """The engine information lists the stored-secret fields of each engine."""
    from superset.db_engine_specs.druid import DruidEngineSpec

    mocker.patch(
        "superset.databases.api.get_available_engine_specs",
        return_value={DruidEngineSpec: {"pydruid"}},
    )
    response = client.get("/api/v1/database/available/")
    assert response.status_code == 200
    information = response.json["databases"][0]["engine_information"]
    assert information["encrypted_extra_sensitive_fields"] == {
        "$.connect_args.jwt": "JWT Token",
        "$.connect_args.password": "Password",
        "$.embedded_credentials.password": "Embedded guest password",
        "$.embedded_credentials.privatekey_body": "Embedded guest private key (PEM)",
        "$.embedded_credentials.privatekey_pass": (
            "Embedded guest private key passphrase"
        ),
        "$.oauth2_client_info.secret": "OAuth2 client secret",
    }


@freeze_time("2026-11-05T12:00:00Z")
def test_connection_lists_stored_secret_expirations(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    The connection endpoint says when each stored JWT expires; the plain GET, the
    list and `available` carry no expirations. The expiry is years past any row
    timestamp, and the checks are on keys, so they hold whatever the clock says.
    """
    from superset.db_engine_specs.druid import DruidEngineSpec

    exp = int(datetime.fromisoformat("2031-06-15T12:00:00+00:00").timestamp())
    token = jwt_with_claims({"sub": "service-account", "exp": exp})
    add_druid_database(
        session,
        json.dumps({"connect_args": {"jwt": token, "password": "hunter2"}}),
    )
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch(
        "superset.databases.api.get_available_engine_specs",
        return_value={DruidEngineSpec: {"pydruid"}},
    )

    response = client.get("/api/v1/database/1/connection")
    assert response.status_code == 200
    information = response.json["result"]["engine_information"]
    assert information["encrypted_extra_expirations"] == {
        "$.connect_args.jwt": {
            "expires_at": "2031-06-15T12:00:00+00:00",
            "expired": False,
        },
    }
    assert token.encode() not in response.data
    assert b"service-account" not in response.data

    response = client.get("/api/v1/database/1")
    assert response.status_code == 200
    assert (
        "encrypted_extra_expirations"
        not in (response.json["result"]["engine_information"])
    )

    response = client.get("/api/v1/database/")
    assert response.status_code == 200
    assert (
        "encrypted_extra_expirations"
        not in (response.json["result"][0]["engine_information"])
    )

    response = client.get("/api/v1/database/available/")
    assert response.status_code == 200
    assert (
        "encrypted_extra_expirations"
        not in (response.json["databases"][0]["engine_information"])
    )


def test_connection_lists_expirations_with_hints_disabled(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    The expiry warning does not depend on `ENCRYPTED_EXTRA_HINT_CHARS`: with hints
    off, the connection endpoint still says when the stored JWT expires.
    """
    exp = int(datetime.fromisoformat("2031-06-15T12:00:00+00:00").timestamp())
    token = jwt_with_claims({"sub": "service-account", "exp": exp})
    add_druid_database(session, json.dumps({"connect_args": {"jwt": token}}))
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch.dict(current_app.config, {"ENCRYPTED_EXTRA_HINT_CHARS": 0})

    response = client.get("/api/v1/database/1/connection")

    assert response.status_code == 200
    assert response.json["result"]["engine_information"][
        "encrypted_extra_expirations"
    ] == {
        "$.connect_args.jwt": {
            "expires_at": "2031-06-15T12:00:00+00:00",
            "expired": False,
        },
    }


def test_connection_lists_stored_sensitive_fields(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    The connection endpoint lists the sensitive fields stored for the database,
    while the plain GET and the list keep the engine's declared patterns.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    DatabaseRestApi.datamodel._session = session
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    db.session.add(
        Database(
            database_name="my_database",
            sqlalchemy_uri="sqlite://",
            encrypted_extra=json.dumps(
                {
                    "api_key": "x",
                    "connect_args": {"timeout": 5},
                    "oauth2_client_info": {"secret": "s"},
                }
            ),
        )
    )
    db.session.commit()
    mocker.patch("superset.utils.log.DBEventLogger.log")

    declared = {
        "$.*": "Encrypted Extra",
        "$.embedded_credentials.password": "Embedded guest password",
        "$.embedded_credentials.privatekey_body": "Embedded guest private key (PEM)",
        "$.embedded_credentials.privatekey_pass": (
            "Embedded guest private key passphrase"
        ),
        "$.oauth2_client_info.secret": "OAuth2 client secret",
    }

    response = client.get("/api/v1/database/1/connection")
    assert response.status_code == 200
    information = response.json["result"]["engine_information"]
    assert information["encrypted_extra_sensitive_fields"] == {
        "$.api_key": "api_key",
        "$.oauth2_client_info.secret": "OAuth2 client secret",
    }

    response = client.get("/api/v1/database/1")
    assert response.status_code == 200
    fields = response.json["result"]["engine_information"][
        "encrypted_extra_sensitive_fields"
    ]
    assert fields == declared
    assert "$.api_key" not in fields

    response = client.get("/api/v1/database/")
    assert response.status_code == 200
    fields = response.json["result"][0]["engine_information"][
        "encrypted_extra_sensitive_fields"
    ]
    assert fields == declared


def test_connection_parses_encrypted_extra_once(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    The connection endpoint reads the sensitive fields and their expirations from
    one parse of the stored `encrypted_extra`.
    """
    from superset.db_engine_specs.druid import DruidEngineSpec

    add_druid_database(
        session,
        json.dumps({"connect_args": {"jwt": jwt_with_claims({"exp": 1})}}),
    )
    mocker.patch("sqlalchemy.engine.URL.get_driver_name", return_value="rest")
    mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch(
        "superset.databases.api.get_available_engine_specs",
        return_value={DruidEngineSpec: {"pydruid"}},
    )
    paths = mocker.spy(json, "get_sensitive_field_paths")
    expirations = mocker.spy(json, "get_sensitive_field_expirations")

    response = client.get("/api/v1/database/1/connection")

    assert response.status_code == 200
    paths.assert_called_once()
    expirations.assert_called_once()
    assert paths.call_args.args[0] is expirations.call_args.args[0]


def test_event_log_never_records_a_secret_typed_into_a_database_update(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """
    The Action Log keeps the request payload, so it must not keep the secrets in it.

    Modelled on the route-level test in apache/superset#45353 (Hugh A Miles II).
    """
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    canary = "CANARY-put-secret-4c1d"
    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.commands.database.update.SyncPermissionsCommand.run")
    mocker.patch("superset.commands.database.update.get_username", return_value="admin")
    mocker.patch.object(Database, "get_default_catalog", return_value=None)
    database = Database(
        database_name="test_database", sqlalchemy_uri="sqlite://", encrypted_extra="{}"
    )
    session.add(database)
    session.commit()

    response = client.put(
        f"/api/v1/database/{database.id}",
        json={
            "masked_encrypted_extra": json.dumps(
                {"oauth2_client_info": {"id": "client", "secret": canary}}
            )
        },
    )

    assert response.status_code == 200, response.json
    assert event_log.called
    assert canary not in str(event_log.call_args_list)


@pytest.mark.parametrize("path", ["test_connection/", "validate_parameters/"])
def test_event_log_never_records_secrets_from_connection_test_and_validation(
    mocker: MockerFixture,
    client: FlaskClient,
    full_api_access: None,
    path: str,
) -> None:
    """The routes that take a connection form do not log what was typed into it."""
    canaries = {
        "password": "CANARY-route-pw-1a2b",
        "key": "CANARY-route-key-3c4d",
        "key_password": "CANARY-route-keypw-5e6f",
    }
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.databases.api.TestConnectionDatabaseCommand")
    mocker.patch("superset.databases.api.ValidateDatabaseParametersCommand")

    response = client.post(
        f"/api/v1/database/{path}",
        json={
            "database_name": "invented-db",
            "engine": "postgresql",
            "configuration_method": "dynamic_form",
            "sqlalchemy_uri": f"postgresql://someuser:{canaries['password']}@db.invalid/app",
            "parameters": {
                "username": "invented-user",
                "password": canaries["password"],
                "host": "db.invalid",
                "port": 5432,
                "database": "app",
            },
            "ssh_tunnel": {
                "password": canaries["password"],
                "private_key": canaries["key"],
                "private_key_password": canaries["key_password"],
            },
        },
    )

    assert response.status_code == 200, response.json
    assert event_log.called
    logged = str(event_log.call_args_list)
    leaked = [canary for canary in canaries.values() if canary in logged]
    assert not leaked, leaked
    assert "invented-db" in logged
    assert "postgresql" in logged


def test_event_log_never_records_import_form_secrets(
    mocker: MockerFixture,
    client: FlaskClient,
    full_api_access: None,
) -> None:
    """The import route logs none of the secrets typed into its form fields."""
    canaries = {
        "passwords": "CANARY-import-pw-1a",
        "ssh_tunnel_passwords": "CANARY-import-sshpw-2b",
        "ssh_tunnel_private_keys": "CANARY-import-sshkey-3c",
        "ssh_tunnel_private_key_passwords": "CANARY-import-sshkeypw-4d",
        "encrypted_extra_secrets": "CANARY-import-extra-5e",
    }
    event_log = mocker.patch("superset.utils.log.DBEventLogger.log")
    mocker.patch("superset.databases.api.is_zipfile", return_value=True)
    mocker.patch("superset.databases.api.open_import_bundle")
    mocker.patch(
        "superset.databases.api.get_contents_from_bundle",
        return_value={
            "metadata.yaml": yaml.safe_dump(
                {
                    "version": "1.0.0",
                    "type": "Database",
                    "timestamp": "2021-01-01T00:00:00Z",
                }
            )
        },
    )
    command = mocker.patch("superset.databases.api.ImportDatabasesCommand")
    command.return_value.warnings = []

    response = client.post(
        "/api/v1/database/import/",
        data={
            "formData": (BytesIO(b"test"), "test.zip"),
            **{
                name: json.dumps({"databases/invented.yaml": canary})
                for name, canary in canaries.items()
            },
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200, response.json
    assert event_log.called
    logged = str(event_log.call_args_list)
    leaked = [canary for canary in canaries.values() if canary in logged]
    assert not leaked, leaked


@pytest.mark.parametrize(
    "endpoint, method",
    [("schemas", "get_all_schema_names"), ("catalogs", "get_all_catalog_names")],
)
def test_schemas_and_catalogs_dbapi_programming_error(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    endpoint: str,
    method: str,
) -> None:
    """
    A `ProgrammingError` raised while connecting (e.g. dialect initialization
    against a Postgres-compatible engine) is reported like other connection errors.
    """
    from sqlalchemy.exc import ProgrammingError

    from superset.databases.api import DatabaseRestApi
    from superset.databases.error_provenance import _DATABASE_ENGINE_ERROR_MARKER

    error = ProgrammingError(
        "show standard_conforming_strings", {}, Exception("unrecognized parameter")
    )
    setattr(error, _DATABASE_ENGINE_ERROR_MARKER, True)  # noqa: B010
    database = mocker.MagicMock()
    getattr(database, method).side_effect = error
    DatabaseDAO = mocker.patch("superset.databases.api.DatabaseDAO")  # noqa: N806
    DatabaseDAO.find_by_id.return_value = database
    mocker.patch.object(DatabaseRestApi, "datamodel").get.return_value = database

    response = client.get(f"/api/v1/database/1/{endpoint}/")

    assert response.status_code == 422
    assert response.json == {"message": "There was an error connecting to the database"}


@pytest.mark.parametrize(
    "endpoint, method",
    [("schemas", "get_all_schema_names"), ("catalogs", "get_all_catalog_names")],
)
def test_schemas_and_catalogs_unmarked_dbapi_error_not_masked(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    endpoint: str,
    method: str,
) -> None:
    """
    A DBAPIError not marked as coming from a Database engine (e.g. a Superset
    metadata-DB failure) is not reported as a customer connection error.
    """
    from sqlalchemy.exc import ProgrammingError

    from superset.databases.api import DatabaseRestApi

    database = mocker.MagicMock()
    getattr(database, method).side_effect = ProgrammingError(
        "select 1", {}, Exception("metadata failure")
    )
    DatabaseDAO = mocker.patch("superset.databases.api.DatabaseDAO")  # noqa: N806
    DatabaseDAO.find_by_id.return_value = database
    mocker.patch.object(DatabaseRestApi, "datamodel").get.return_value = database

    response = client.get(f"/api/v1/database/1/{endpoint}/")

    assert response.status_code == 500
    assert "error connecting to the database" not in response.get_data(as_text=True)


def test_schemas_dialect_initialize_error_is_marked(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A real failure in `dialect.initialize()` on first connect (no pre-set marker)
    is marked by the engine's `handle_error` listener and returns the 422.
    """
    from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite

    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    initialize = SQLiteDialect_pysqlite.initialize

    def failing_initialize(self: Any, connection: Any) -> None:
        initialize(self, connection)
        connection.exec_driver_sql("SHOW standard_conforming_strings")

    mocker.patch.object(SQLiteDialect_pysqlite, "initialize", failing_initialize)
    database = Database(id=1, database_name="db", sqlalchemy_uri="sqlite://")
    mocker.patch.object(DatabaseRestApi, "datamodel").get.return_value = database

    response = client.get("/api/v1/database/1/schemas/")

    assert response.status_code == 422
    assert response.json == {"message": "There was an error connecting to the database"}


def test_table_metadata_driver_error_is_422_but_unexpected_error_propagates(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
) -> None:
    """
    A DB-API driver ``Error`` raised straight out of reflection is a 422, while
    an unrelated exception is not swallowed.
    """

    class DriverError(Exception):
        pass

    database = mocker.MagicMock()
    database.backend = "postgresql"
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")
    mocker.patch(
        "superset.databases.api._reflection_errors",
        return_value=(DriverError,),
    )

    database.db_engine_spec.get_table_metadata.side_effect = DriverError("no access")
    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 422

    database.db_engine_spec.get_table_metadata.side_effect = KeyError("bug")
    response = client.get("/api/v1/database/1/table_metadata/?name=t")
    assert response.status_code == 500


def test_reflection_errors_includes_driver_error(mocker: MockerFixture) -> None:
    """The driver's DB-API ``Error`` is resolved from the database's dialect."""
    from shillelagh.exceptions import Error as ShillelaghError
    from sqlalchemy.exc import SQLAlchemyError

    from superset.databases.api import _reflection_errors

    class DriverError(Exception):
        pass

    dialect_cls = mocker.MagicMock()
    dialect_cls.import_dbapi.return_value = mocker.MagicMock(Error=DriverError)
    mocker.patch(
        "superset.databases.api.make_url_safe"
    ).return_value.get_dialect.return_value = dialect_cls

    assert _reflection_errors(mocker.MagicMock()) == (
        SQLAlchemyError,
        ShillelaghError,
        DriverError,
    )

    dialect_cls.import_dbapi.side_effect = ImportError
    assert _reflection_errors(mocker.MagicMock()) == (SQLAlchemyError, ShillelaghError)


@pytest.mark.parametrize(
    "render_error, status_code",
    [
        pytest.param(
            "dataset_not_found",
            404,
            id="dataset-macro-not-found-keeps-404",
        ),
        pytest.param(
            "operational_error",
            500,
            id="database-error-during-check-is-a-server-error",
        ),
        pytest.param(
            "template_syntax_error",
            400,
            id="template-error-is-a-query-error",
        ),
    ],
)
def test_validate_sql_render_error_status(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    render_error: str,
    status_code: int,
) -> None:
    """
    Errors while rendering or checking the SQL before validation keep their own
    status. Only template errors are reported as a problem with the query.
    """
    from jinja2 import TemplateSyntaxError

    from superset.commands.dataset.exceptions import DatasetNotFoundError

    errors: dict[str, Exception] = {
        "dataset_not_found": DatasetNotFoundError(),
        "operational_error": OperationalError(
            "SELECT 1", {}, Exception("could not connect to host:443")
        ),
        "template_syntax_error": TemplateSyntaxError("unexpected '}'", lineno=1),
    }
    database = mocker.MagicMock()
    database.db_engine_spec.engine = "presto"
    DatabaseDAO = mocker.patch(  # noqa: N806
        "superset.commands.database.validate_sql.DatabaseDAO"
    )
    DatabaseDAO.find_by_id.return_value = database
    validator = mocker.MagicMock()
    validator.name = "PrestoDBSQLValidator"
    mocker.patch(
        "superset.commands.database.validate_sql.get_validator_by_name",
        return_value=validator,
    )
    mocker.patch.dict(
        current_app.config,
        {"SQL_VALIDATORS_BY_ENGINE": {"presto": "PrestoDBSQLValidator"}},
    )
    mocker.patch(
        "superset.commands.database.validate_sql.render_and_authorize_sql",
        side_effect=errors[render_error],
    )

    response = client.post(
        "/api/v1/database/1/validate_sql/",
        json={"sql": "SELECT * FROM t", "schema": "public"},
    )

    assert response.status_code == status_code
    body = response.get_data(as_text=True)
    if status_code != 400:
        assert "Please recheck your query" not in body
    validator.validate.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "/api/v1/database/1/table/t/main/",
        "/api/v1/database/1/table_metadata/extra/?name=t&schema=main",
    ],
)
def test_legacy_table_metadata_errors_sanitized_for_guest(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    url: str,
) -> None:
    """
    The deprecated table metadata and table extra metadata endpoints redact the engine
    error from the 422 for an embedded guest, while other callers keep it.
    """
    from sqlalchemy.exc import OperationalError

    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    raw_error = "column x does not exist [SQL: SELECT 1]"
    error = OperationalError("SELECT 1", {}, Exception(raw_error))
    database = mocker.MagicMock()
    database.db_engine_spec.get_extra_table_metadata.side_effect = error
    mocker.patch("superset.databases.api.DatabaseDAO.find_by_id", return_value=database)
    mocker.patch("superset.databases.api.security_manager.raise_for_access")
    mocker.patch("superset.databases.api.get_table_metadata", side_effect=error)
    mocker.patch(
        "flask_appbuilder.models.sqla.interface.SQLAInterface.get",
        return_value=database,
    )
    mocker.patch(
        "superset.security.SupersetSecurityManager.can_access_table",
        return_value=True,
    )
    is_guest_user = mocker.patch("superset.security_manager.is_guest_user")

    is_guest_user.return_value = True
    response = client.get(url)
    assert response.status_code == 422
    assert response.json == {"message": str(GENERIC_ERROR_MESSAGE)}

    is_guest_user.return_value = False
    response = client.get(url)
    assert response.status_code == 422
    assert "[SQL: SELECT 1]" in response.json["message"]
