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

import errno
import logging
import posixpath
import re
import time
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from io import BytesIO
from threading import Timer
from uuid import uuid4

import backoff
from flask import current_app
from paramiko import (
    AuthenticationException,
    BadHostKeyException,
    PKey,
    RejectPolicy,
    SFTPClient,
    SFTPError,
    SSHClient,
    SSHException,
)
from pytz import timezone as pytz_timezone

from superset.extensions.ssh import _load_private_key
from superset.integrations.sftp.config import DEFAULT_PORT, SftpServer
from superset.integrations.sftp.validation import (
    SftpRecipientValidationError,
    validate_sftp_recipient,
)
from superset.reports.models import ReportRecipientType
from superset.reports.notifications.base import BaseNotification
from superset.reports.notifications.email import (
    _get_csv_attachment_extension,
    _get_xlsx_attachment_extension,
)
from superset.reports.notifications.exceptions import (
    NotificationAuthorizationException,
    NotificationParamException,
    NotificationTransientError,
)
from superset.utils.decorators import statsd_gauge

logger = logging.getLogger(__name__)

CONNECTION_ERRORS = (EOFError, SFTPError, SSHException, TimeoutError)
MAX_TRIES = 3
MAX_RETRY_SECONDS = 120
CLEANUP_TIMEOUT = 5
MAX_STEM_BYTES = 200
UNSAFE_CHARACTERS = re.compile(r'[\x00-\x1f\x7f-\x9f<>:"/\\|?*\s]+')


def _get_file_stem(name: str, schedule_id: int) -> str:
    stem = UNSAFE_CHARACTERS.sub("_", unicodedata.normalize("NFC", name))
    stem = stem.strip("._-").encode()[:MAX_STEM_BYTES].decode(errors="ignore")
    if stem and stem == name.replace(" ", "_"):
        return stem
    return f"{stem or 'report'}_{schedule_id}"


def _get_private_key(server: SftpServer) -> PKey | None:
    if server.private_key is None:
        return None
    try:
        return _load_private_key(server.private_key, server.private_key_passphrase)
    except (SSHException, ValueError):
        raise NotificationParamException(
            f"The private key configured for SFTP server {server.label} can't be read"
        ) from None


def _ensure_folder(sftp: SFTPClient, base_path: str, folder: str) -> str:
    path = base_path
    for part in filter(None, folder.split("/")):
        path = posixpath.join(path, part)
        try:
            sftp.stat(path)
        except OSError as ex:
            if isinstance(ex, TimeoutError) or ex.errno not in (None, errno.ENOENT):
                raise
            with suppress(OSError):
                sftp.mkdir(path)
            sftp.stat(path)
    return path


def _replace(sftp: SFTPClient, source: str, target: str) -> None:
    for rename in (sftp.posix_rename, sftp.rename):
        try:
            rename(source, target)
            return
        except OSError as ex:
            if isinstance(ex, TimeoutError) or ex.errno is not None:
                raise
    previous = f"{source}.old"
    try:
        sftp.rename(target, previous)
        sftp.rename(source, target)
    except BaseException:
        with suppress(OSError, *CONNECTION_ERRORS):
            sftp.rename(previous, target)
        raise
    with suppress(OSError, *CONNECTION_ERRORS):
        sftp.remove(previous)


def _remove_files(sftp: SFTPClient, paths: list[str]) -> None:
    if channel := sftp.get_channel():
        channel.settimeout(CLEANUP_TIMEOUT)
    with suppress(OSError, *CONNECTION_ERRORS):
        for path in paths:
            with suppress(FileNotFoundError):
                sftp.remove(path)


class SftpNotification(BaseNotification):
    type = ReportRecipientType.SFTP
    _deadline: float | None = None

    @statsd_gauge("reports.sftp.send")
    def send(self) -> None:
        try:
            server, folder = validate_sftp_recipient(
                self._recipient.recipient_config_json,
                self._content.header_data.get("notification_type"),
                self._content.header_data.get("notification_format"),
            )
        except SftpRecipientValidationError as ex:
            raise NotificationParamException(str(ex)) from None
        files = self._get_files()
        if not files:
            raise NotificationParamException("The report has no file to upload")
        if (deadline := self._content.delivery_deadline) is not None:
            now = time.monotonic()
            self._deadline = now + (deadline - now) / 2
        remaining = self._get_remaining_time()
        backoff.on_exception(
            backoff.expo,
            NotificationTransientError,
            factor=5,
            max_tries=MAX_TRIES,
            max_time=MAX_RETRY_SECONDS
            if remaining is None
            else min(MAX_RETRY_SECONDS, remaining),
        )(self._upload)(
            server,
            _get_private_key(server),
            folder,
            files,
            f".superset-{uuid4().hex}",
        )
        logger.info("Report uploaded to SFTP server %s", server.key)

    def _get_files(self) -> dict[str, bytes]:
        schedule = self._recipient.report_schedule
        scheduled = self._content.scheduled_dttm or datetime.now(timezone.utc)
        if scheduled.tzinfo is None:
            scheduled = scheduled.replace(tzinfo=timezone.utc)
        timestamp = scheduled.astimezone(pytz_timezone(schedule.timezone)).strftime(
            "%Y%m%dT%H%M%S%z"
        )
        name = f"{_get_file_stem(schedule.name, schedule.id)}_{timestamp}"

        if content := self._content.csv:
            return {f"{name}.{_get_csv_attachment_extension(content)}": content}
        if content := self._content.xlsx:
            return {f"{name}.{_get_xlsx_attachment_extension(content)}": content}
        if content := self._content.pdf:
            return {f"{name}.pdf": content}
        screenshots = self._content.screenshots or []
        if len(screenshots) == 1:
            return {f"{name}.png": screenshots[0]}
        return {
            f"{name}_{index}.png": screenshot
            for index, screenshot in enumerate(screenshots, start=1)
        }

    def _get_remaining_time(self) -> float | None:
        if self._deadline is None:
            return None
        return max(0.0, self._deadline - time.monotonic())

    def _get_timeout(self) -> float:
        timeout = current_app.config["ALERT_REPORTS_SFTP_TIMEOUT"]
        remaining = self._get_remaining_time()
        if remaining is None:
            return timeout
        if not remaining:
            raise NotificationTransientError("SFTP delivery ran out of time")
        return min(timeout, remaining)

    @contextmanager
    def _close_at_deadline(self, client: SSHClient) -> Iterator[None]:
        remaining = self._get_remaining_time()
        if remaining is None:
            yield
            return
        timer = Timer(remaining, client.close)
        timer.daemon = True
        timer.start()
        try:
            yield
        finally:
            timer.cancel()

    @contextmanager
    def _connect(
        self, server: SftpServer, private_key: PKey | None
    ) -> Iterator[SFTPClient]:
        timeout = self._get_timeout()
        host = server.host
        if server.port != DEFAULT_PORT:
            host = f"[{host}]:{server.port}"
        with SSHClient() as client, self._close_at_deadline(client):
            client.get_host_keys().add(
                host, server.host_key.get_name(), server.host_key
            )
            client.set_missing_host_key_policy(RejectPolicy())
            try:
                client.connect(
                    server.host,
                    port=server.port,
                    username=server.username,
                    password=server.password,
                    pkey=private_key,
                    timeout=timeout,
                    banner_timeout=timeout,
                    auth_timeout=timeout,
                    channel_timeout=timeout,
                    allow_agent=False,
                    look_for_keys=False,
                )
                sftp = client.open_sftp()
            except BadHostKeyException as ex:
                logger.warning("SFTP server %s: %s", server.key, ex)
                raise NotificationAuthorizationException(
                    f"The host key of SFTP server {server.label} doesn't match "
                    "the configured one"
                ) from None
            except AuthenticationException as ex:
                logger.warning("SFTP server %s: %s", server.key, ex)
                raise NotificationAuthorizationException(
                    f"Login to SFTP server {server.label} failed"
                ) from None
            except (OSError, *CONNECTION_ERRORS) as ex:
                logger.warning("SFTP server %s: %r", server.key, ex)
                raise NotificationTransientError(
                    f"SFTP server {server.label} can't be reached"
                ) from None
            if channel := sftp.get_channel():
                channel.settimeout(timeout)
            yield sftp

    def _upload(
        self,
        server: SftpServer,
        private_key: PKey | None,
        folder: str,
        files: dict[str, bytes],
        temporary_prefix: str,
    ) -> None:
        with self._connect(server, private_key) as sftp:
            try:
                path = _ensure_folder(sftp, server.base_path, folder)
                self._upload_files(sftp, path, files, temporary_prefix)
            except (OSError, *CONNECTION_ERRORS) as ex:
                logger.warning("SFTP server %s: %r", server.key, ex)
                channel = sftp.get_channel()
                if isinstance(ex, CONNECTION_ERRORS) or not channel or channel.closed:
                    raise NotificationTransientError(
                        f"The connection to SFTP server {server.label} was lost"
                    ) from None
                raise NotificationParamException(
                    f"SFTP server {server.label} refused the upload. Check that the "
                    "folder exists and can be written to"
                ) from None

    def _upload_files(
        self,
        sftp: SFTPClient,
        path: str,
        files: dict[str, bytes],
        temporary_prefix: str,
    ) -> None:
        temporaries = {
            posixpath.join(path, f"{temporary_prefix}-{index}.part"): name
            for index, name in enumerate(files)
        }
        renamed: list[str] = []
        try:
            for temporary, name in temporaries.items():
                sftp.putfo(BytesIO(files[name]), temporary)
            for temporary, name in temporaries.items():
                target = posixpath.join(path, name)
                _replace(sftp, temporary, target)
                renamed.append(target)
        except BaseException:
            _remove_files(sftp, [*temporaries, *renamed])
            raise
