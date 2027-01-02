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

import os
import socket
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from io import BytesIO, StringIO
from pathlib import Path
from threading import Event, Thread
from typing import Any
from uuid import uuid4
from zipfile import ZipFile

import paramiko
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    PrivateFormat,
)
from flask import current_app
from paramiko.common import AUTH_FAILED, AUTH_SUCCESSFUL, OPEN_SUCCEEDED
from paramiko.sftp import (
    SFTP_FAILURE,
    SFTP_NO_SUCH_FILE,
    SFTP_OK,
    SFTP_PERMISSION_DENIED,
)
from pytest_mock import MockerFixture

from superset.reports.notifications.exceptions import (
    NotificationAuthorizationException,
    NotificationParamException,
    NotificationTransientError,
)

PASSWORD = "s3cret-password"  # noqa: S105
PASSPHRASE = "s3cret-passphrase"  # noqa: S105
HOST_KEY = paramiko.RSAKey.generate(2048)
OTHER_HOST_KEY = paramiko.ECDSAKey.generate()
SCHEDULED = datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)
FILE_NAME = "Daily_sales_20261216T080000+0300.csv"


def _private_key(passphrase: str) -> str:
    return (
        Ed25519PrivateKey.generate()
        .private_bytes(
            Encoding.PEM,
            PrivateFormat.OpenSSH,
            BestAvailableEncryption(passphrase.encode()),
        )
        .decode()
    )


CLIENT_KEY = _private_key(PASSPHRASE)


class _Handle(paramiko.SFTPHandle):
    def __init__(self, server: "SftpTestServer", path: Path) -> None:
        super().__init__()
        self.server = server
        self.writefile = path.open("wb")

    def write(self, offset: int, data: Any) -> int:
        self.server.writes += 1
        self.server.pause("write")
        if self.server.writes <= self.server.drop_writes:
            self.server.transport.close()
        if self.server.disk_full:
            return SFTP_FAILURE
        return super().write(offset, data)

    def close(self) -> None:
        self.writefile.close()


class _Files(paramiko.SFTPServerInterface):
    def __init__(self, ssh: "_Ssh", *args: Any, **kwargs: Any) -> None:
        super().__init__(ssh, *args, **kwargs)
        self.server = ssh.server

    def _run(self, action: Callable[[], Any]) -> int:
        try:
            action()
            return SFTP_OK
        except OSError as ex:
            return paramiko.SFTPServer.convert_errno(ex.errno or 0)

    def _path(self, path: str) -> Path:
        return self.server.root / path.lstrip("/")

    def stat(self, path: str) -> paramiko.SFTPAttributes | int:
        try:
            return paramiko.SFTPAttributes.from_stat(os.stat(self._path(path)))
        except FileNotFoundError:
            return self.server.missing_status
        except OSError as ex:
            return paramiko.SFTPServer.convert_errno(ex.errno or 0)

    def open(self, path: str, flags: int, attr: Any) -> paramiko.SFTPHandle | int:
        self.server.opened.append(path)
        if self.server.read_only or len(self.server.opened) > self.server.max_files:
            return SFTP_PERMISSION_DENIED
        try:
            return _Handle(self.server, self._path(path))
        except OSError as ex:
            return paramiko.SFTPServer.convert_errno(ex.errno or 0)

    def mkdir(self, path: str, attr: Any) -> int:
        if self.server.read_only:
            return SFTP_PERMISSION_DENIED
        return self._run(self._path(path).mkdir)

    def remove(self, path: str) -> int:
        if self.server.remove_denied:
            return SFTP_PERMISSION_DENIED
        return self._run(self._path(path).unlink)

    def rename(self, oldpath: str, newpath: str) -> int:
        self.server.renames += 1
        if self.server.renames in self.server.failing_renames:
            return SFTP_FAILURE
        if self.server.rename_status is not None:
            return self.server.rename_status
        if self._path(newpath).exists():
            return SFTP_FAILURE
        status = self._run(lambda: self._path(oldpath).rename(self._path(newpath)))
        self.server.pause(f"rename {self.server.renames}")
        return status


class _Ssh(paramiko.ServerInterface):
    def __init__(self, server: "SftpTestServer") -> None:
        self.server = server

    def get_allowed_auths(self, username: str) -> str:
        return "password,publickey"

    def check_auth_password(self, username: str, password: str) -> int:
        self.server.logins.append(username)
        if (username, password) == ("superset", PASSWORD):
            return AUTH_SUCCESSFUL
        return AUTH_FAILED

    def check_auth_publickey(self, username: str, key: paramiko.PKey) -> int:
        self.server.logins.append(username)
        expected = paramiko.Ed25519Key.from_private_key(
            StringIO(CLIENT_KEY), password=PASSPHRASE
        )
        return AUTH_SUCCESSFUL if key == expected else AUTH_FAILED

    def check_channel_request(self, kind: str, chanid: int) -> int:
        return OPEN_SUCCEEDED


class SftpTestServer:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.rename_status: int | None = None
        self.failing_renames: set[int] = set()
        self.renames = 0
        self.missing_status = SFTP_NO_SUCH_FILE
        self.remove_denied = False
        self.max_files = 100
        self.pauses: dict[str, float] = {}
        self.read_only = False
        self.disk_full = False
        self.drop_connections = 0
        self.drop_writes = 0
        self.writes = 0
        self.connections = 0
        self.logins: list[str] = []
        self.opened: list[str] = []
        self.transport: paramiko.Transport
        self.closing = False
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.thread = Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            if self.closing:
                connection.close()
                return
            self.connections += 1
            if self.connections <= self.drop_connections:
                connection.close()
                continue
            self.transport = paramiko.Transport(connection)
            self.transport.add_server_key(HOST_KEY)
            self.transport.add_server_key(OTHER_HOST_KEY)
            self.transport.set_subsystem_handler("sftp", paramiko.SFTPServer, _Files)
            try:
                self.transport.start_server(server=_Ssh(self))
            except (EOFError, paramiko.SSHException):
                continue

    def pause(self, action: str) -> None:
        Event().wait(self.pauses.pop(action, 0))

    def close(self) -> None:
        self.closing = True
        socket.create_connection(("127.0.0.1", self.port)).close()
        self.thread.join()
        self.socket.close()

    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }


@pytest.fixture
def server(
    app_context: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SftpTestServer]:
    (tmp_path / "incoming").mkdir()
    server = SftpTestServer(tmp_path)
    monkeypatch.setitem(current_app.config, "ALERT_REPORTS_SFTP_TIMEOUT", 5)
    _configure(monkeypatch, server)
    monkeypatch.setattr("backoff._sync.time.sleep", lambda _seconds: None)
    yield server
    server.close()


def _configure(
    monkeypatch: pytest.MonkeyPatch, server: SftpTestServer, **overrides: Any
) -> None:
    config = {
        "key": "finance",
        "label": "Finance drop",
        "host": "127.0.0.1",
        "port": server.port,
        "username": "superset",
        "password": PASSWORD,
        "host_key": f"{HOST_KEY.get_name()} {HOST_KEY.get_base64()}",
        "base_path": "/incoming",
        **overrides,
    }
    monkeypatch.setitem(
        current_app.config,
        "ALERT_REPORTS_SFTP_SERVERS",
        [{key: value for key, value in config.items() if value is not None}],
    )


def _notification(
    report_format: str = "CSV",
    config: str = '{"target": "finance"}',
    name: str = "Daily sales",
    schedule_timezone: str = "Asia/Riyadh",
    schedule_id: int = 7,
    **content: Any,
) -> Any:
    from superset.reports.models import (
        ReportRecipients,
        ReportRecipientType,
        ReportSchedule,
    )
    from superset.reports.notifications import create_notification
    from superset.reports.notifications.base import NotificationContent

    return create_notification(
        ReportRecipients(
            type=ReportRecipientType.SFTP,
            recipient_config_json=config,
            report_schedule=ReportSchedule(
                id=schedule_id, name=name, timezone=schedule_timezone
            ),
        ),
        NotificationContent(
            name="Subject",
            header_data={  # type: ignore[typeddict-item]
                "notification_type": "Report",
                "notification_format": report_format,
            },
            **{"scheduled_dttm": SCHEDULED, "csv": b"a,b\n1,2\n", **content},
        ),
    )


def _zip(*names: str) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, b"PK\x03\x04" if name.endswith(".xlsx") else b"x")
    return buffer.getvalue()


XLSX = _zip("[Content_Types].xml", "xl/workbook.xml")
CSV_BUNDLE = _zip("one.csv", "two.csv")
XLSX_BUNDLE = _zip("one.xlsx", "two.xlsx")


@pytest.mark.parametrize(
    "report_format,content,expected",
    [
        ("CSV", {"csv": b"a\n"}, {".csv": b"a\n"}),
        ("CSV", {"csv": CSV_BUNDLE}, {".zip": CSV_BUNDLE}),
        ("XLSX", {"csv": None, "xlsx": XLSX}, {".xlsx": XLSX}),
        ("XLSX", {"csv": None, "xlsx": XLSX_BUNDLE}, {".zip": XLSX_BUNDLE}),
        ("PDF", {"csv": None, "pdf": b"pdf"}, {".pdf": b"pdf"}),
        ("PNG", {"csv": None, "screenshots": [b"one"]}, {".png": b"one"}),
        (
            "PNG",
            {"csv": None, "screenshots": [b"one", b"two"]},
            {"_1.png": b"one", "_2.png": b"two"},
        ),
    ],
)
def test_send_formats(
    server: SftpTestServer,
    report_format: str,
    content: dict[str, Any],
    expected: dict[str, bytes],
) -> None:
    _notification(report_format, **content).send()
    assert server.files() == {
        f"incoming/Daily_sales_20261216T080000+0300{suffix}": data
        for suffix, data in expected.items()
    }


def test_send_large_file(server: SftpTestServer) -> None:
    data = os.urandom(3_000_000)
    _notification(csv=data).send()
    assert server.files() == {f"incoming/{FILE_NAME}": data}


@pytest.mark.parametrize(
    "name,expected",
    [
        ("تقرير المبيعات اليومي", "تقرير_المبيعات_اليومي"),
        ("Sales (EU) v1.2", "Sales_(EU)_v1.2"),
        ("../../etc/passwd", "etc_passwd_7"),
        ('a/b\\c:d*e?f"g<h>i|j\nk', "a_b_c_d_e_f_g_h_i_j_k_7"),
        ("-rf .hidden.", "rf_.hidden_7"),
        ("...", "report_7"),
        ("ص" * 150, "ص" * 100 + "_7"),
        ("a" + "ص" * 149, "a" + "ص" * 99 + "_7"),
    ],
)
def test_send_file_names(server: SftpTestServer, name: str, expected: str) -> None:
    _notification(name=name).send()
    assert list(server.files()) == [f"incoming/{expected}_20261216T080000+0300.csv"]


@pytest.mark.parametrize(
    "scheduled_dttm,schedule_timezone,expected",
    [
        (datetime(2026, 12, 15, 21, 0), "Asia/Riyadh", "20261216T000000+0300"),
        (SCHEDULED, "UTC", "20261216T050000+0000"),
        (
            datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc),
            "America/New_York",
            "20261101T013000-0400",
        ),
        (
            datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc),
            "America/New_York",
            "20261101T013000-0500",
        ),
    ],
)
def test_send_timestamps(
    server: SftpTestServer,
    scheduled_dttm: datetime,
    schedule_timezone: str,
    expected: str,
) -> None:
    _notification(
        scheduled_dttm=scheduled_dttm, schedule_timezone=schedule_timezone
    ).send()
    assert list(server.files()) == [f"incoming/Daily_sales_{expected}.csv"]


@pytest.mark.parametrize(
    "first,second",
    [("A/B", "A_B"), ("A/B", "A:B"), ("ص" * 101, "ص" * 102), ("?", "*")],
)
def test_send_keeps_files_of_similar_names_apart(
    server: SftpTestServer, first: str, second: str
) -> None:
    _notification(name=first, schedule_id=1, csv=b"first").send()
    _notification(name=second, schedule_id=2, csv=b"second").send()
    assert sorted(server.files().values()) == [b"first", b"second"]


def test_send_again_replaces_the_file(server: SftpTestServer) -> None:
    _notification(csv=b"first").send()
    _notification(csv=b"second").send()
    assert server.files() == {f"incoming/{FILE_NAME}": b"second"}


@pytest.mark.parametrize("status", [SFTP_PERMISSION_DENIED, SFTP_FAILURE])
def test_send_keeps_the_previous_file_when_renames_fail(
    server: SftpTestServer, status: int
) -> None:
    _notification(csv=b"first").send()
    server.rename_status = status
    with pytest.raises(NotificationParamException, match="refused the upload"):
        _notification(csv=b"second").send()
    assert server.files() == {f"incoming/{FILE_NAME}": b"first"}


def test_send_puts_the_previous_file_back(server: SftpTestServer) -> None:
    _notification(csv=b"first").send()
    server.failing_renames = {server.renames + 2}
    with pytest.raises(NotificationParamException, match="refused the upload"):
        _notification(csv=b"second").send()
    assert server.files() == {f"incoming/{FILE_NAME}": b"first"}


def test_send_survives_a_slow_replacement(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _notification(csv=b"first").send()
    monkeypatch.setitem(current_app.config, "ALERT_REPORTS_SFTP_TIMEOUT", 1)
    server.pauses[f"rename {server.renames + 2}"] = 1.5
    _notification(csv=b"second").send()
    assert server.connections == 3
    assert server.files() == {f"incoming/{FILE_NAME}": b"second"}


def test_send_without_permission_to_delete(server: SftpTestServer) -> None:
    server.remove_denied = True
    _notification(csv=b"first").send()
    assert server.files() == {f"incoming/{FILE_NAME}": b"first"}
    _notification(csv=b"second").send()
    assert server.files()[f"incoming/{FILE_NAME}"] == b"second"


def test_send_survives_a_slow_rename(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(current_app.config, "ALERT_REPORTS_SFTP_TIMEOUT", 1)
    server.pauses["rename 1"] = 2
    _notification().send()
    assert server.connections == 2
    assert server.files() == {f"incoming/{FILE_NAME}": b"a,b\n1,2\n"}


def test_send_uploads_every_screenshot_or_none(server: SftpTestServer) -> None:
    server.max_files = 1
    with pytest.raises(NotificationParamException, match="refused the upload"):
        _notification("PNG", csv=None, screenshots=[b"one", b"two"]).send()
    assert server.files() == {}


def test_send_removes_renamed_screenshots_when_a_later_rename_fails(
    server: SftpTestServer,
) -> None:
    stem = FILE_NAME.removesuffix(".csv")
    (server.root / "incoming" / f"{stem}_2.png").mkdir()
    with pytest.raises(NotificationParamException, match="refused the upload"):
        _notification("PNG", csv=None, screenshots=[b"one", b"two"]).send()
    assert server.files() == {}
    assert (server.root / "incoming" / f"{stem}_2.png").is_dir()


@pytest.mark.parametrize("failing", [1, 2, 3, 4])
def test_send_keeps_the_previous_screenshots_when_a_rename_fails(
    server: SftpTestServer, failing: int
) -> None:
    stem = f"incoming/{FILE_NAME.removesuffix('.csv')}"
    previous = {f"{stem}_1.png": b"old one", f"{stem}_2.png": b"old two"}
    for name, data in previous.items():
        (server.root / name).write_bytes(data)
    server.failing_renames = {failing}
    with pytest.raises(NotificationParamException, match="refused the upload"):
        _notification("PNG", csv=None, screenshots=[b"one", b"two"]).send()
    assert server.files() == previous


@pytest.mark.parametrize("dropped", [1, 2, 3, 4])
def test_send_replaces_the_previous_screenshots_after_a_lost_connection(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch, dropped: int
) -> None:
    stem = f"incoming/{FILE_NAME.removesuffix('.csv')}"
    for name in (f"{stem}_1.png", f"{stem}_2.png"):
        (server.root / name).write_bytes(b"old")
    rename = _Files.rename

    def rename_then_drop(files: _Files, oldpath: str, newpath: str) -> int:
        status = rename(files, oldpath, newpath)
        if server.renames == dropped:
            server.transport.close()
        return status

    monkeypatch.setattr(_Files, "rename", rename_then_drop)
    _notification("PNG", csv=None, screenshots=[b"one", b"two"]).send()
    assert server.files() == {f"{stem}_1.png": b"one", f"{stem}_2.png": b"two"}


def test_send_writes_to_a_temporary_name(server: SftpTestServer) -> None:
    _notification().send()
    assert len(server.opened) == 1
    assert server.opened[0].startswith("/incoming/.superset-")
    assert server.opened[0].endswith(".part")


@pytest.mark.parametrize("status", [SFTP_NO_SUCH_FILE, SFTP_FAILURE])
def test_send_creates_folders(server: SftpTestServer, status: int) -> None:
    server.missing_status = status
    config = '{"target": "finance", "path": "/daily/المبيعات/"}'
    _notification(config=config).send()
    _notification(config=config).send()
    assert list(server.files()) == [f"incoming/daily/المبيعات/{FILE_NAME}"]


def test_send_with_private_key(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(
        monkeypatch,
        server,
        password=None,
        private_key=CLIENT_KEY,
        private_key_passphrase=PASSPHRASE,
    )
    _notification().send()
    assert list(server.files()) == [f"incoming/{FILE_NAME}"]


@pytest.mark.parametrize(
    "credentials",
    [
        {"private_key": CLIENT_KEY},
        {"private_key": CLIENT_KEY, "private_key_passphrase": "wrong"},
        {"private_key": "not a key"},
    ],
)
def test_send_with_unreadable_private_key(
    server: SftpTestServer,
    monkeypatch: pytest.MonkeyPatch,
    credentials: dict[str, str],
) -> None:
    _configure(monkeypatch, server, password=None, **credentials)
    with pytest.raises(NotificationParamException, match="private key") as excinfo:
        _notification().send()
    assert str(excinfo.value) == (
        "The private key configured for SFTP server Finance drop can't be read"
    )
    assert server.connections == 0


@pytest.mark.parametrize(
    "credentials",
    [
        {"password": "wrong-password"},
        {
            "password": None,
            "private_key": _private_key("other"),
            "private_key_passphrase": "other",
        },
    ],
)
def test_send_login_failure(
    server: SftpTestServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    credentials: dict[str, str],
) -> None:
    _configure(monkeypatch, server, **credentials)
    with pytest.raises(NotificationAuthorizationException) as excinfo:
        _notification().send()
    assert str(excinfo.value) == "Login to SFTP server Finance drop failed"
    assert "wrong-password" not in caplog.text
    assert server.connections == 1
    assert server.files() == {}


def test_send_verifies_the_host_key_before_login(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = paramiko.RSAKey.generate(2048)
    _configure(monkeypatch, server, host_key=f"{other.get_name()} {other.get_base64()}")
    with pytest.raises(NotificationAuthorizationException, match="host key"):
        _notification().send()
    assert server.logins == []
    assert server.connections == 1
    assert server.files() == {}


@pytest.mark.parametrize("host_key", [HOST_KEY, OTHER_HOST_KEY])
def test_send_to_a_server_with_several_host_keys(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch, host_key: paramiko.PKey
) -> None:
    _configure(
        monkeypatch, server, host_key=f"{host_key.get_name()} {host_key.get_base64()}"
    )
    _notification().send()
    assert list(server.files()) == [f"incoming/{FILE_NAME}"]


@pytest.mark.parametrize(
    "state",
    [
        {"read_only": True},
        {"disk_full": True},
        {"rename_status": SFTP_PERMISSION_DENIED},
        {"rename_status": SFTP_FAILURE},
    ],
)
@pytest.mark.parametrize("folder", ["", "new"])
def test_send_refused_by_the_server(
    server: SftpTestServer, state: dict[str, Any], folder: str
) -> None:
    for name, value in state.items():
        setattr(server, name, value)
    with pytest.raises(NotificationParamException, match="refused the upload"):
        _notification(config=f'{{"target": "finance", "path": "{folder}"}}').send()
    assert server.connections == 1
    assert server.files() == {}


def test_send_without_base_path(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, server, base_path="/missing")
    with pytest.raises(NotificationParamException, match="refused the upload"):
        _notification().send()


@pytest.mark.parametrize("folder", ["", "new"])
def test_send_stops_at_a_folder_without_access(
    server: SftpTestServer, folder: str
) -> None:
    server.missing_status = SFTP_PERMISSION_DENIED
    with pytest.raises(NotificationParamException, match="refused the upload"):
        _notification(config=f'{{"target": "finance", "path": "{folder}"}}').send()
    assert server.files() == {}
    assert not (server.root / "incoming" / "new").exists()


def test_send_retries_connection_errors(server: SftpTestServer) -> None:
    server.drop_connections = 2
    _notification().send()
    assert server.connections == 3
    assert list(server.files()) == [f"incoming/{FILE_NAME}"]


def test_send_retries_a_lost_connection(server: SftpTestServer) -> None:
    server.drop_writes = 1
    _notification().send()
    assert server.connections == 2
    assert server.files() == {f"incoming/{FILE_NAME}": b"a,b\n1,2\n"}


def test_send_gives_up_after_three_attempts(server: SftpTestServer) -> None:
    server.drop_connections = 10
    with pytest.raises(NotificationTransientError) as excinfo:
        _notification().send()
    assert str(excinfo.value) == "SFTP server Finance drop can't be reached"
    assert server.connections == 3


def test_send_stops_retrying_after_the_time_limit(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("superset.reports.notifications.sftp.MAX_RETRY_SECONDS", 0)
    server.drop_connections = 10
    with pytest.raises(NotificationTransientError, match="can't be reached"):
        _notification().send()
    assert server.connections == 1


def test_send_unknown_host(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, server, host="sftp.invalid", port=None)
    with pytest.raises(NotificationTransientError, match="can't be reached"):
        _notification().send()


def test_send_respects_the_delivery_deadline(server: SftpTestServer) -> None:
    _notification(delivery_deadline=time.monotonic() + 60).send()
    assert server.connections == 1
    with pytest.raises(NotificationTransientError, match="ran out of time"):
        _notification(delivery_deadline=time.monotonic() - 1).send()
    assert server.connections == 1


def test_send_keeps_other_errors_before_the_deadline(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, server, password=PASSWORD.upper())
    with pytest.raises(NotificationAuthorizationException, match="Login"):
        _notification(delivery_deadline=time.monotonic() + 60).send()


def test_send_leaves_time_for_other_recipients(server: SftpTestServer) -> None:
    server.pauses["write"] = 10
    started = time.monotonic()
    with pytest.raises(NotificationTransientError, match="ran out of time"):
        _notification(delivery_deadline=started + 4).send()
    assert time.monotonic() - started < 3
    assert f"incoming/{FILE_NAME}" not in server.files()


def test_send_moves_on_when_the_deadline_cuts_the_connection(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    from superset.commands.report.exceptions import (
        ReportScheduleSystemErrorsException,
    )
    from superset.commands.report.execute import BaseReportState
    from superset.reports.models import ReportRecipients, ReportSchedule

    open_sftp = paramiko.SSHClient.open_sftp

    def open_after_the_deadline(client: paramiko.SSHClient) -> paramiko.SFTPClient:
        for _ in range(300):
            if client.get_transport() is None:
                break
            Event().wait(0.01)
        return open_sftp(client)

    monkeypatch.setattr(paramiko.SSHClient, "open_sftp", open_after_the_deadline)
    monkeypatch.setitem(current_app.config, "ALERT_REPORTS_NOTIFICATION_DRY_RUN", False)
    sftp = _notification(delivery_deadline=time.monotonic() + 1)
    email = mocker.Mock()
    mocker.patch(
        "superset.commands.report.execute.create_notification",
        side_effect=[sftp, email],
    )
    state = BaseReportState(mocker.Mock(spec=ReportSchedule), SCHEDULED, uuid4())
    with pytest.raises(ReportScheduleSystemErrorsException) as excinfo:
        state._send(
            sftp._content, [mocker.Mock(spec=ReportRecipients) for _ in range(2)]
        )
    assert [error.message for error in excinfo.value.errors] == [
        "SFTP delivery ran out of time"
    ]
    email.send.assert_called_once()


def test_send_stops_when_the_deadline_passes_before_the_connection(
    server: SftpTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = paramiko.SSHClient.connect

    def connect_late(client: paramiko.SSHClient, *args: Any, **kwargs: Any) -> None:
        Event().wait(1)
        connect(client, *args, **kwargs)

    monkeypatch.setattr(paramiko.SSHClient, "connect", connect_late)
    with pytest.raises(NotificationTransientError, match="ran out of time"):
        _notification(delivery_deadline=time.monotonic() + 1).send()
    assert f"incoming/{FILE_NAME}" not in server.files()


@pytest.mark.parametrize(
    "notification",
    [
        {"csv": None},
        {"csv": None, "screenshots": []},
        {"config": '{"target": "removed"}'},
        {"config": '{"target": "finance", "path": "../etc"}'},
        {"report_format": "TEXT"},
    ],
)
def test_send_invalid(server: SftpTestServer, notification: dict[str, Any]) -> None:
    with pytest.raises(NotificationParamException):
        _notification(**notification).send()
    assert server.connections == 0


def test_send_names_the_file_without_a_schedule_time(server: SftpTestServer) -> None:
    _notification(scheduled_dttm=None).send()
    (name,) = server.files()
    assert name.startswith("incoming/Daily_sales_")
    assert name.endswith("+0300.csv")
