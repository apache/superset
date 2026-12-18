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

from typing import Any

import pytest
from flask import current_app
from paramiko import RSAKey

from superset.integrations.sftp.config import (
    list_sftp_servers,
    parse_sftp_servers,
    SftpConfigError,
)

HOST_KEY = RSAKey.generate(2048)
NEGATIVE_RSA_KEY = "AAAAB3NzaC1yc2EAAAAB/wAAAAH/"


def _server(**overrides: Any) -> dict[str, Any]:
    server = {
        "key": "finance",
        "label": "Finance drop",
        "host": "sftp.example.com",
        "username": "superset",
        "password": "s3cret-password",
        "host_key": f"{HOST_KEY.get_name()} {HOST_KEY.get_base64()}",
        "base_path": "/incoming/superset",
        **overrides,
    }
    return {key: value for key, value in server.items() if value is not None}


def test_parse_sftp_servers() -> None:
    password, private_key = parse_sftp_servers(
        [
            _server(),
            _server(
                key="ops",
                port=2222,
                password=None,
                private_key="PEM",
                private_key_passphrase="phrase",  # noqa: S106
            ),
        ]
    )
    assert (password.key, password.port, password.password) == (
        "finance",
        22,
        "s3cret-password",
    )
    assert password.host_key == HOST_KEY
    assert (private_key.port, private_key.password) == (2222, None)
    assert (private_key.private_key, private_key.private_key_passphrase) == (
        "PEM",
        "phrase",
    )
    assert "s3cret-password" not in repr(password)
    assert "PEM" not in repr(private_key)
    assert "phrase'" not in repr(private_key)


def test_parse_sftp_servers_empty() -> None:
    assert parse_sftp_servers([]) == ()


@pytest.mark.parametrize(
    "base_path,expected",
    [
        ("/", "/"),
        ("//incoming//superset/", "/incoming/superset"),
        ("/incoming/./superset", "/incoming/superset"),
    ],
)
def test_parse_sftp_servers_normalizes_base_path(base_path: str, expected: str) -> None:
    assert parse_sftp_servers([_server(base_path=base_path)])[0].base_path == expected


@pytest.mark.parametrize(
    "servers,message",
    [
        ({"key": "finance"}, "must be a list or tuple"),
        (["finance"], "must be a dictionary"),
        ([_server(host=None)], "must contain base_path, host"),
        ([_server(s3cret="x")], "must contain base_path, host"),
        ([_server(username=" ")], "username must be a nonempty string"),
        ([_server(password=123)], "password must be a nonempty string"),
        ([_server(key="finance drop")], "key must be a stable identifier"),
        ([_server(password=None)], "either password or private_key"),
        ([_server(private_key="PEM")], "either password or private_key"),
        (
            [_server(private_key_passphrase="phrase")],  # noqa: S106
            "private_key_passphrase requires private_key",
        ),
        ([_server(port="22")], "port must be an integer"),
        ([_server(port=True)], "port must be an integer"),
        ([_server(port=0)], "port must be an integer"),
        ([_server(port=65536)], "port must be an integer"),
        ([_server(base_path="incoming")], "base_path must be an absolute path"),
        ([_server(base_path="/incoming/../etc")], "base_path must be an absolute path"),
        ([_server(host_key="ssh-ed25519 not-a-key")], "host_key must be in"),
        ([_server(host_key=f"ssh-rsa {NEGATIVE_RSA_KEY}")], "host_key must be in"),
        ([_server(), _server()], "keys must be unique"),
    ],
)
def test_parse_sftp_servers_invalid(servers: Any, message: str) -> None:
    with pytest.raises(SftpConfigError, match=message) as excinfo:
        parse_sftp_servers(servers)
    assert "s3cret" not in str(excinfo.value)
    assert "PEM" not in str(excinfo.value)


def test_list_sftp_servers(app_context: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        current_app.config,
        "ALERT_REPORTS_SFTP_SERVERS",
        [_server(), _server(key="ops", label="Operations")],
    )
    assert list_sftp_servers() == [
        {"key": "finance", "label": "Finance drop"},
        {"key": "ops", "label": "Operations"},
    ]


def test_list_sftp_servers_invalid_config(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setitem(
        current_app.config, "ALERT_REPORTS_SFTP_SERVERS", [_server(port=0)]
    )
    assert list_sftp_servers() == []
    assert "ALERT_REPORTS_SFTP_SERVERS[0] port" in caplog.text
    assert "s3cret" not in caplog.text


@pytest.mark.parametrize("configured", [True, False])
def test_notification_methods(
    app_context: None, monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    from superset.reports.models import ReportRecipientType
    from superset.views.base import _notification_methods

    monkeypatch.setitem(
        current_app.config,
        "ALERT_REPORTS_SFTP_SERVERS",
        [_server()] if configured else [],
    )
    assert (ReportRecipientType.SFTP in _notification_methods()) is configured


def test_sftp_servers_endpoint(
    client: Any, full_api_access: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(current_app.config, "ALERT_REPORTS_SFTP_SERVERS", [_server()])
    response = client.get("/api/v1/report/sftp_servers/")
    assert response.status_code == 200
    assert response.json == {"result": [{"key": "finance", "label": "Finance drop"}]}
