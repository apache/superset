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
from typing import Any
from urllib.parse import urlparse

import backoff
import pandas as pd
import requests
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app
from flask_babel import gettext as __
from urllib3.exceptions import NewConnectionError

from superset import feature_flag_manager
from superset.reports.models import ReportRecipientType
from superset.reports.notifications.base import BaseNotification
from superset.reports.notifications.exceptions import (
    NotificationParamException,
    NotificationUnprocessableException,
)
from superset.utils import json
from superset.utils.decorators import statsd_gauge
from superset.utils.network import get_ssrf_safe_requester, is_safe_host

logger = logging.getLogger(__name__)

# Number of characters of a failing response body kept in the server-side log
# line. Response bodies are never folded into the exception message raised
# back to the caller -- that message is persisted verbatim as
# ``ReportExecutionLog.error_message`` and readable via the execution log
# API, which would otherwise turn the webhook target into a readback oracle
# for whatever it chooses to return (including an internal host reached via
# DNS rebinding).
_LOGGED_RESPONSE_BODY_LIMIT = 500


def _sanitize_for_log(text: str) -> str:
    """
    Escape newlines and other control characters in text that gets embedded
    in a log line. The webhook target controls the response body verbatim,
    so logging it unescaped would let it forge additional log records or
    corrupt line-oriented log ingestion.
    """
    return text.translate(
        {c: f"\\x{c:02x}" for c in [*range(0x20), 0x7F] if c not in (0x09,)}
    )


def _redact_url(url: str) -> str:
    """
    Reduce a webhook URL to ``scheme://host[:port]`` for logging.

    Chat webhook URLs (Slack, Teams, Google Chat, ...) carry their secret in the
    path or query string, and a URL may embed credentials, so none of those may
    reach application logs or persisted error messages.
    """
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return "<invalid webhook url>"
    if not parsed.scheme or not host:
        return "<invalid webhook url>"
    if ":" in host:
        host = f"[{host}]"
    return f"{parsed.scheme}://{host}" + (f":{port}" if port else "")


# urllib3 reports the request target as ``Max retries exceeded with url: <target>``.
_REQUEST_TARGET_RE = re.compile(r"(url:\s*)\S+")


def _redact_error_text(text: str, url: str) -> str:
    """
    Remove the webhook URL, its path and its query from ``requests`` error text.
    That text becomes the report execution log's error message and is logged by
    callers, so it must not carry the secret that chat webhook URLs hold.
    """
    text = text.replace(url, _redact_url(url))
    try:
        parsed = urlparse(url)
    except ValueError:
        parsed = None
    if parsed is not None:
        target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        # Longest first, so the whole request target goes before its pieces.
        for secret in sorted(
            {target, parsed.path, parsed.query}, key=len, reverse=True
        ):
            if len(secret) > 1:
                text = text.replace(secret, "<redacted>")
    return _REQUEST_TARGET_RE.sub(r"\1<redacted>", text)


class _WebhookRequestError(NotificationUnprocessableException):
    """
    A failed webhook request whose message no longer contains the URL. The
    ``requests`` error is deliberately not chained (its text carries the URL, and
    would be printed with any traceback), so the retry decision it implies is kept
    in ``delivery_may_have_happened``.
    """

    def __init__(self, message: str, *, delivery_may_have_happened: bool) -> None:
        super().__init__(message)
        self.delivery_may_have_happened = delivery_may_have_happened


def _request_may_have_been_delivered(cause: BaseException | None) -> bool:
    """
    Whether a failed request may already have reached the target: the request was
    sent but the reply was lost (read timeout, connection dropped mid-request, or
    a response body cut off while it was being read). Retrying then re-posts the
    same report. A reply from the target (5xx, 429) and a connection that was never
    opened are safe to retry.
    """
    if isinstance(
        cause,
        (requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError),
    ):
        return True
    if isinstance(cause, requests.exceptions.ConnectTimeout):
        return False
    if isinstance(cause, requests.exceptions.ConnectionError):
        reason = cause.args[0] if cause.args else None
        reason = getattr(reason, "reason", reason)
        return not isinstance(reason, NewConnectionError)
    return False


def _delivery_may_have_happened(ex: Exception) -> bool:
    """
    Give up instead of retrying when the POST may already have reached the target,
    since retrying would re-post the same report.
    """
    if isinstance(ex, _WebhookRequestError):
        return ex.delivery_may_have_happened
    return _request_may_have_been_delivered(ex.__cause__)


def _flatten_label(label: Any) -> Any:
    """Join a multi-level (tuple) row or column label with spaces, as Slack does."""
    if isinstance(label, tuple):
        return " ".join(str(part) for part in label).strip()
    return label


def _serialize_embedded_data(df: pd.DataFrame | None) -> dict[str, Any] | None:
    """
    Turn the table that email embeds for TEXT-format reports (Slack messages cut a
    long one short) into a JSON-safe
    ``{"columns": [...], "index": [...], "data": [[...], ...]}`` object (pandas'
    "split" layout). Multi-level labels are flattened the same way the
    Slack message does it, nulls become ``null`` and dates become ISO strings.
    Floats keep 15 decimal places, the most ``to_json`` supports (it rounds to
    10 by default), so longer ones are still rounded.

    :raises NotificationParamException: if the table can't be serialized. The
        report command records it for this recipient and goes on to the others.
    """
    if df is None:
        return None
    try:
        df = df.copy()
        df.columns = [_flatten_label(column) for column in df.columns]
        df.index = [_flatten_label(index) for index in df.index]
        return json.loads(
            df.to_json(orient="split", date_format="iso", double_precision=15)
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as ex:
        logger.exception("Could not serialize the embedded table for the webhook")
        raise NotificationParamException(
            "Webhook failed: the report's table could not be serialized."
        ) from ex


class WebhookNotification(BaseNotification):
    """
    Sends a post request to a webhook url
    """

    type = ReportRecipientType.WEBHOOK

    def _get_webhook_url(self) -> str:
        """
        Get the webhook URL from the recipient configuration
        :returns: The webhook URL
        :raises NotificationParamException: If the webhook URL is not provided in the recipient configuration
        """  # noqa: E501
        try:
            cfg = json.loads(self._recipient.recipient_config_json)
            target = cfg.get("target") if isinstance(cfg, dict) else None
            if not target:
                raise NotificationParamException("Webhook URL is required")
            return target
        except (json.JSONDecodeError, KeyError, TypeError) as ex:
            raise NotificationParamException("Webhook URL is required") from ex

    def _get_req_payload(self) -> dict[str, Any]:
        header_content = {
            "notification_format": self._content.header_data.get("notification_format"),
            "notification_type": self._content.header_data.get("notification_type"),
            "notification_source": self._content.header_data.get("notification_source"),
            "chart_id": self._content.header_data.get("chart_id"),
            "dashboard_id": self._content.header_data.get("dashboard_id"),
        }
        content = {
            "name": self._content.name,
            "header": header_content,
            # NotificationContent.text carries failure diagnostics; successful
            # tabular output uses embedded_data rather than this field.
            "text": (
                __("Contact the report owner for error details.")
                if self._content.text
                else self._content.text
            ),
            "description": self._content.description,
            "url": self._content.url,
            # The whole table that email embeds for TEXT-format reports, with no
            # row cap (Slack messages cut a long one short); null when the
            # report has none.
            "embedded_data": _serialize_embedded_data(self._content.embedded_data),
        }
        return content

    def _get_files(self) -> list[tuple[str, tuple[str, bytes, str]]]:
        files = []
        if self._content.csv:
            files.append(("files", ("report.csv", self._content.csv, "text/csv")))
        if self._content.xlsx:
            files.append(
                (
                    "files",
                    (
                        "report.xlsx",
                        self._content.xlsx,
                        "application/vnd.openxmlformats-officedocument."
                        "spreadsheetml.sheet",
                    ),
                )
            )
        if self._content.pdf:
            files.append(
                ("files", ("report.pdf", self._content.pdf, "application/pdf"))
            )
        if self._content.screenshots:
            for i, screenshot in enumerate(self._content.screenshots):
                files.append(
                    (
                        "files",
                        (f"screenshot_{i}.png", screenshot, "image/png"),
                    )
                )
        return files

    def _validate_webhook_url(self, url: str) -> None:
        """
        Validate the webhook target URL before dispatch.

        Checks that the scheme is HTTP(S) (and HTTPS when required by config),
        that a hostname is present, and, unless the operator opts out via
        ``ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS``, that the host does not
        resolve to a private/internal address.

        :raises NotificationParamException: if any of the above checks fail.
        """
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            raise NotificationParamException(
                "Webhook failed: only HTTP and HTTPS webhook URLs are supported."
            )
        if current_app.config["ALERT_REPORTS_WEBHOOK_HTTPS_ONLY"] and scheme != "https":
            raise NotificationParamException(
                "Webhook failed: HTTPS is required by config for webhook URLs."
            )
        if not parsed.hostname:
            raise NotificationParamException(
                "Webhook failed: URL must include a valid hostname."
            )
        # Operators with internal webhook targets (chatops bridges, internal
        # automation, etc.) can opt out of the private-IP block via
        # ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS.
        if current_app.config["ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS"]:
            return
        if not is_safe_host(parsed.hostname):
            raise NotificationParamException("Webhook URL target host is not allowed.")

    @backoff.on_exception(
        backoff.expo,
        NotificationUnprocessableException,
        factor=10,
        base=2,
        max_tries=5,
        # Bound total wall-clock retry time. Without max_time, a hanging or
        # persistently-failing target can stall a worker for minutes per bad
        # URL, starving sequential report dispatch.
        #
        # backoff measures elapsed after each failed attempt and gives up once
        # it reaches max_time; the sleep before the next attempt is capped to
        # the time remaining. An attempt can still begin just under the 120s
        # mark and run past it. ALERT_REPORTS_WEBHOOK_TIMEOUT (default 60s) is
        # requests' connect/read timeout, which limits each wait for the server
        # rather than the whole request, so 120s is a soft bound: a target that
        # keeps trickling bytes can hold that last attempt open longer.
        # factor is kept at 10 so legitimately-transient 5xx targets are not
        # abandoned early.
        max_time=120,
        giveup=_delivery_may_have_happened,
    )
    @statsd_gauge("reports.webhook.send")
    def send(self) -> None:
        if not feature_flag_manager.is_feature_enabled("ALERT_REPORT_WEBHOOK"):
            raise NotificationUnprocessableException(
                "Attempted to send a Webhook notification but Webhook feature flag \
                is not enabled."
            )
        wh_url = self._get_webhook_url()
        self._validate_webhook_url(wh_url)
        payload = self._get_req_payload()
        files = self._get_files()
        timeout = current_app.config["ALERT_REPORTS_WEBHOOK_TIMEOUT"]
        requester = get_ssrf_safe_requester(
            allow_unsafe_hosts=current_app.config[
                "ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS"
            ]
        )

        try:
            if files:
                data = {}
                for key, value in payload.items():
                    # requests drops None form fields, so embedded_data is
                    # always JSON-encoded ("null" when there is no table).
                    if key == "embedded_data" or isinstance(value, (dict, list)):
                        data[key] = json.dumps(value)
                    else:
                        data[key] = value

                response = requester.post(
                    wh_url,
                    data=data,
                    files=files,
                    timeout=timeout,
                    allow_redirects=False,
                )
            else:
                response = requester.post(
                    wh_url, json=payload, timeout=timeout, allow_redirects=False
                )

            logger.info(
                "Webhook sent to %s, status code: %s",
                _redact_url(wh_url),
                response.status_code,
            )

            if response.status_code >= 500 or response.status_code == 429:
                # The response body is logged server-side only (and
                # truncated) -- it must not be folded into the exception
                # message, which is persisted as the report execution log's
                # error message and surfaced back to whoever can read that
                # log, turning the webhook target into a readback oracle.
                logger.warning(
                    "Webhook to %s failed with status code %s: %s",
                    _redact_url(wh_url),
                    response.status_code,
                    _sanitize_for_log(response.text[:_LOGGED_RESPONSE_BODY_LIMIT]),
                )
                raise NotificationUnprocessableException(
                    f"Webhook failed with status code {response.status_code}"
                )
            if response.status_code >= 400:
                logger.warning(
                    "Webhook to %s failed with status code %s: %s",
                    _redact_url(wh_url),
                    response.status_code,
                    _sanitize_for_log(response.text[:_LOGGED_RESPONSE_BODY_LIMIT]),
                )
                raise NotificationParamException(
                    f"Webhook failed with status code {response.status_code}"
                )
            if response.status_code >= 300:
                # Redirects are intentionally not followed (allow_redirects=False),
                # so a 3xx means the request never reached the final target. Treat
                # it as a failure rather than silently reporting success.
                raise NotificationParamException(
                    f"Webhook returned an unfollowed redirect "
                    f"(status code {response.status_code})"
                )

        except requests.exceptions.RequestException as ex:
            # ``requests`` error text names the full URL, which holds the secret
            # of chat webhook targets, so neither the text nor the chained
            # exception (printed with any traceback) may leave this method.
            raise _WebhookRequestError(
                _redact_error_text(str(ex), wh_url),
                delivery_may_have_happened=_request_may_have_been_delivered(ex),
            ) from None
