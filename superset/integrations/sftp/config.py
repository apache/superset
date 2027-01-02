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
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from flask import current_app
from paramiko import PKey

from superset.extensions.ssh import _parse_authorized_key

logger = logging.getLogger(__name__)

DEFAULT_PORT = 22

REQUIRED_FIELDS = frozenset(
    {"key", "label", "host", "username", "host_key", "base_path"}
)
CREDENTIAL_FIELDS = frozenset({"password", "private_key"})
OPTIONAL_FIELDS = CREDENTIAL_FIELDS | {"port", "private_key_passphrase"}


class SftpConfigError(ValueError):
    pass


@dataclass(frozen=True)
class SftpServer:
    key: str
    label: str
    host: str
    port: int
    username: str
    host_key: PKey
    base_path: str
    password: str | None = field(default=None, repr=False)
    private_key: str | None = field(default=None, repr=False)
    private_key_passphrase: str | None = field(default=None, repr=False)


def _validate_fields(value: Mapping[str, object], path: str) -> None:
    if not REQUIRED_FIELDS <= set(value) <= REQUIRED_FIELDS | OPTIONAL_FIELDS:
        raise SftpConfigError(
            f"{path} must contain {', '.join(sorted(REQUIRED_FIELDS))} "
            f"and may contain {', '.join(sorted(OPTIONAL_FIELDS))}"
        )
    for name in sorted(set(value) - {"port"}):
        text = value[name]
        if not isinstance(text, str) or not text.strip():
            raise SftpConfigError(f"{path} {name} must be a nonempty string")
    if len(CREDENTIAL_FIELDS & set(value)) != 1:
        raise SftpConfigError(f"{path} must contain either password or private_key")
    if "private_key_passphrase" in value and "private_key" not in value:
        raise SftpConfigError(f"{path} private_key_passphrase requires private_key")


def _parse_server(value: object, path: str) -> SftpServer:
    if not isinstance(value, Mapping):
        raise SftpConfigError(f"{path} must be a dictionary")
    _validate_fields(value, path)

    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", value["key"]):
        raise SftpConfigError(f"{path} key must be a stable identifier")

    port = value.get("port", DEFAULT_PORT)
    if type(port) is not int or not 0 < port < 65536:
        raise SftpConfigError(f"{path} port must be an integer from 1 to 65535")

    base_path = value["base_path"]
    if not base_path.startswith("/") or ".." in base_path.split("/"):
        raise SftpConfigError(f"{path} base_path must be an absolute path without ..")

    try:
        host_key = _parse_authorized_key(value["host_key"])
    except (OverflowError, ValueError):
        raise SftpConfigError(
            f"{path} host_key must be in 'ssh-<type> <base64>' form"
        ) from None

    return SftpServer(
        **{
            **value,
            "port": port,
            "host_key": host_key,
            "base_path": "/" + posixpath.normpath(base_path).strip("/"),
        }
    )


def parse_sftp_servers(value: object) -> tuple[SftpServer, ...]:
    if not isinstance(value, (list, tuple)):
        raise SftpConfigError("ALERT_REPORTS_SFTP_SERVERS must be a list or tuple")
    servers = tuple(
        _parse_server(server, f"ALERT_REPORTS_SFTP_SERVERS[{index}]")
        for index, server in enumerate(value)
    )
    if len({server.key for server in servers}) != len(servers):
        raise SftpConfigError("ALERT_REPORTS_SFTP_SERVERS keys must be unique")
    return servers


def get_sftp_servers() -> tuple[SftpServer, ...]:
    return parse_sftp_servers(current_app.config.get("ALERT_REPORTS_SFTP_SERVERS", []))


def list_sftp_servers() -> list[dict[str, str]]:
    try:
        servers = get_sftp_servers()
    except SftpConfigError as ex:
        logger.error("SFTP report delivery is disabled: %s", ex)
        return []
    return [{"key": server.key, "label": server.label} for server in servers]
