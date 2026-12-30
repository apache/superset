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


import pandas as pd
import pytest
import requests
from celery.exceptions import SoftTimeLimitExceeded
from freezegun import freeze_time
from pytest_mock import MockerFixture
from urllib3.connection import HTTPConnection
from urllib3.connectionpool import HTTPConnectionPool
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

from superset.reports.notifications.exceptions import (
    NotificationParamException,
    NotificationUnprocessableException,
)
from superset.reports.notifications.webhook import WebhookNotification
from superset.utils import json
from superset.utils.core import HeaderDataType


@pytest.fixture
def mock_header_data() -> HeaderDataType:
    return {
        "notification_format": "PNG",
        "notification_type": "Alert",
        "editors": [1],
        "notification_source": None,
        "chart_id": None,
        "dashboard_id": None,
        "slack_channels": None,
        "execution_id": "test-execution-id",
    }


def test_get_webhook_url(mock_header_data) -> None:
    """
    Test the _get_webhook_url function to ensure it correctly extracts
    the webhook URL from recipient configuration
    """
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    content = NotificationContent(
        name="test alert",
        header_data=mock_header_data,
        embedded_data=pd.DataFrame({"A": [1, 2, 3], "B": [4, 5, 6]}),
        description="Test description",
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://example.com/webhook"}',
        ),
        content=content,
    )

    result = webhook_notification._get_webhook_url()

    assert result == "https://example.com/webhook"


def test_get_webhook_url_missing_url(mock_header_data) -> None:
    """
    Test that _get_webhook_url raises an exception when URL is missing
    """
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    content = NotificationContent(
        name="test alert",
        header_data=mock_header_data,
        description="Test description",
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json="{}",
        ),
        content=content,
    )

    with pytest.raises(NotificationParamException, match="Webhook URL is required"):
        webhook_notification._get_webhook_url()


def test_get_req_payload_basic(mock_header_data) -> None:
    """
    Test that _get_req_payload returns correct payload structure
    """
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    content = NotificationContent(
        name="Payload Name",
        header_data=mock_header_data,
        embedded_data=None,
        description="Payload Description",
        url="http://example.com/report",
        text="Report Text",
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://webhook.com"}',
        ),
        content=content,
    )

    payload = webhook_notification._get_req_payload()

    assert payload["name"] == "Payload Name"
    assert payload["description"] == "Payload Description"
    assert payload["url"] == "http://example.com/report"
    assert payload["text"] == "Contact the report owner for error details."
    assert isinstance(payload["header"], dict)
    # Optional fields from header_data
    assert payload["header"]["notification_format"] == "PNG"
    assert payload["header"]["notification_type"] == "Alert"


@pytest.mark.parametrize("notification_type", ["Alert", "Report"])
@pytest.mark.parametrize("notice", ["ordinary", "retry", "final"])
@pytest.mark.parametrize("multipart", [False, True])
def test_send_redacts_failure_diagnostics(
    mocker: MockerFixture,
    mock_header_data: HeaderDataType,
    notification_type: str,
    notice: str,
    multipart: bool,
) -> None:
    """Both webhook encodings redact all failure notices for alerts and reports."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    header = mock_header_data.copy()
    header["notification_type"] = notification_type
    raw_error = "Database password=private-value; SMTP recipient=private@example.com"
    content = NotificationContent(
        name="test report",
        header_data=header,
        text=raw_error,
        retry_attempt=1 if notice == "retry" else None,
        retry_max_attempts=3 if notice != "ordinary" else None,
        csv=b"value\n42" if multipart else None,
    )
    notification = WebhookNotification(
        ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://example.com/webhook"}',
        ),
        content,
    )
    mocker.patch.object(notification, "_validate_webhook_url")
    mocker.patch(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    requester = mocker.patch(
        "superset.reports.notifications.webhook.get_ssrf_safe_requester"
    ).return_value
    requester.post.return_value.status_code = 200

    notification.send()

    requester.post.assert_called_once()
    kwargs = requester.post.call_args.kwargs
    payload = kwargs["data" if multipart else "json"]
    assert payload["text"] == "Contact the report owner for error details."
    assert "private-value" not in str(kwargs)
    assert "private@example.com" not in str(kwargs)
    assert content.text == raw_error


@pytest.mark.parametrize("text", [None, ""])
def test_success_payload_does_not_gain_error_text(
    mock_header_data: HeaderDataType, text: str | None
) -> None:
    """Successful content retains the existing empty-text payload contract."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    notification = WebhookNotification(
        ReportRecipients(type=ReportRecipientType.WEBHOOK),
        NotificationContent(name="report", header_data=mock_header_data, text=text),
    )
    assert notification._get_req_payload()["text"] == text


def test_get_req_payload_includes_embedded_data(
    mock_header_data: HeaderDataType,
) -> None:
    """TEXT-format reports carry the embedded table, as email and Slack do."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    df = pd.DataFrame(
        {
            "name": ["alice", "bob"],
            "count": [3, None],
            "ds": pd.to_datetime(["2026-01-01", "2026-01-02"]),
        }
    )
    notification = WebhookNotification(
        ReportRecipients(type=ReportRecipientType.WEBHOOK),
        NotificationContent(
            name="report", header_data=mock_header_data, embedded_data=df
        ),
    )

    payload = notification._get_req_payload()

    assert payload["embedded_data"] == {
        "columns": ["name", "count", "ds"],
        "index": [0, 1],
        "data": [
            ["alice", 3.0, "2026-01-01T00:00:00.000"],
            ["bob", None, "2026-01-02T00:00:00.000"],
        ],
    }
    # The new field is JSON-serializable as-is (the JSON request body).
    json.dumps(payload)
    # Existing fields are unchanged.
    assert payload["text"] is None
    assert payload["name"] == "report"


def test_get_req_payload_flattens_multi_level_labels(
    mock_header_data: HeaderDataType,
) -> None:
    """Pivot-style multi-level labels are space-joined, like the Slack table."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    df = pd.DataFrame(
        [[1, 2], [3, 4]],
        columns=pd.MultiIndex.from_tuples([("SUM(num)", "boy"), ("SUM(num)", "girl")]),
        index=pd.MultiIndex.from_tuples([("CA",), ("NY",)]),
    )
    notification = WebhookNotification(
        ReportRecipients(type=ReportRecipientType.WEBHOOK),
        NotificationContent(
            name="report", header_data=mock_header_data, embedded_data=df
        ),
    )

    assert notification._get_req_payload()["embedded_data"] == {
        "columns": ["SUM(num) boy", "SUM(num) girl"],
        "index": ["CA", "NY"],
        "data": [[1, 2], [3, 4]],
    }
    # The caller's dataframe is not modified.
    assert isinstance(df.columns, pd.MultiIndex)


def test_get_req_payload_embedded_data_none_without_table(
    mock_header_data: HeaderDataType,
) -> None:
    """Reports without an embedded table send embedded_data as null."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    notification = WebhookNotification(
        ReportRecipients(type=ReportRecipientType.WEBHOOK),
        NotificationContent(name="report", header_data=mock_header_data),
    )
    assert notification._get_req_payload()["embedded_data"] is None


def test_get_req_payload_embedded_data_keeps_float_precision(
    mock_header_data: HeaderDataType,
) -> None:
    """Floats keep up to 15 decimal places instead of the default 10."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    notification = WebhookNotification(
        ReportRecipients(type=ReportRecipientType.WEBHOOK),
        NotificationContent(
            name="report",
            header_data=mock_header_data,
            embedded_data=pd.DataFrame({"value": [1e-12, 0.123456789012345]}),
        ),
    )

    assert notification._get_req_payload()["embedded_data"]["data"] == [
        [1e-12],
        [0.123456789012345],
    ]


def test_send_raises_param_exception_when_table_cannot_be_serialized(
    mocker: MockerFixture, mock_header_data: HeaderDataType
) -> None:
    """
    A table that can't be serialized fails this webhook with the error the report
    command collects per recipient, and nothing is posted.
    """
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    notification = WebhookNotification(
        ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://example.com/webhook"}',
        ),
        NotificationContent(
            name="report",
            header_data=mock_header_data,
            # to_json can't decode a non-UTF-8 value, e.g. from a BLOB column.
            embedded_data=pd.DataFrame({"value": [b"\xff\xfe"]}),
        ),
    )
    mocker.patch(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    mocker.patch.object(notification, "_validate_webhook_url")
    requester = mocker.patch(
        "superset.reports.notifications.webhook.get_ssrf_safe_requester"
    ).return_value
    requester.post.return_value.status_code = 200

    with pytest.raises(NotificationParamException, match="could not be serialized"):
        notification.send()

    requester.post.assert_not_called()


def test_get_req_payload_embedded_data_propagates_soft_time_limit(
    mocker: MockerFixture, mock_header_data: HeaderDataType
) -> None:
    """The task's soft time limit isn't reported as a serialization failure."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    mocker.patch.object(pd.DataFrame, "to_json", side_effect=SoftTimeLimitExceeded())
    notification = WebhookNotification(
        ReportRecipients(type=ReportRecipientType.WEBHOOK),
        NotificationContent(
            name="report",
            header_data=mock_header_data,
            embedded_data=pd.DataFrame({"value": [1]}),
        ),
    )

    with pytest.raises(SoftTimeLimitExceeded):
        notification._get_req_payload()


def test_send_multipart_encodes_embedded_data_as_json(
    mocker: MockerFixture, mock_header_data: HeaderDataType
) -> None:
    """With attachments, embedded_data goes in its own JSON-encoded form field."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    notification = WebhookNotification(
        ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://example.com/webhook"}',
        ),
        NotificationContent(
            name="report",
            header_data=mock_header_data,
            embedded_data=pd.DataFrame({"value": [42]}),
            csv=b"value\n42",
        ),
    )
    mocker.patch.object(notification, "_validate_webhook_url")
    mocker.patch(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    requester = mocker.patch(
        "superset.reports.notifications.webhook.get_ssrf_safe_requester"
    ).return_value
    requester.post.return_value.status_code = 200

    notification.send()

    data = requester.post.call_args.kwargs["data"]
    assert json.loads(data["embedded_data"]) == {
        "columns": ["value"],
        "index": [0],
        "data": [[42]],
    }


def test_send_multipart_sends_null_embedded_data_without_table(
    mocker: MockerFixture, mock_header_data: HeaderDataType
) -> None:
    """With attachments but no table, embedded_data is still sent, as "null"."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    notification = WebhookNotification(
        ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://example.com/webhook"}',
        ),
        NotificationContent(
            name="report",
            header_data=mock_header_data,
            csv=b"value\n42",
        ),
    )
    mocker.patch.object(notification, "_validate_webhook_url")
    mocker.patch(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    requester = mocker.patch(
        "superset.reports.notifications.webhook.get_ssrf_safe_requester"
    ).return_value
    requester.post.return_value.status_code = 200

    notification.send()

    data = requester.post.call_args.kwargs["data"]
    # requests drops form fields whose value is None, so a bare None would
    # leave embedded_data out of the multipart body entirely.
    assert data["embedded_data"] == "null"


def test_get_files_includes_all_content_types(mock_header_data) -> None:
    """
    Test that _get_files correctly includes csv, pdf, and multiple screenshot attachments
    """  # noqa: E501

    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    csv_bytes = b"col1,col2\n1,2"
    pdf_bytes = b"%PDF-1.4"
    screenshots = [b"fakeimg1", b"fakeimg2"]

    content = NotificationContent(
        name="file test",
        header_data=mock_header_data,
        csv=csv_bytes,
        pdf=pdf_bytes,
        screenshots=screenshots,
        description="files test",
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://webhook.com"}',
        ),
        content=content,
    )
    files = webhook_notification._get_files()
    # There should be 1 csv, 1 pdf, and 2 screenshots = 4 files total
    assert len(files) == 4

    file_names = [file_info[1][0] for file_info in files]
    assert "report.csv" in file_names
    assert "report.pdf" in file_names
    assert "screenshot_0.png" in file_names
    assert "screenshot_1.png" in file_names

    mime_types = [file_info[1][2] for file_info in files]
    assert "text/csv" in mime_types
    assert "application/pdf" in mime_types
    assert mime_types.count("image/png") == 2


def test_get_files_includes_xlsx(mock_header_data: HeaderDataType) -> None:
    """_get_files attaches xlsx bytes as report.xlsx with the spreadsheet MIME type."""
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    xlsx_bytes: bytes = b"PK\x03\x04 mock xlsx bytes"

    content = NotificationContent(
        name="file test",
        header_data=mock_header_data,
        xlsx=xlsx_bytes,
        description="xlsx files test",
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://webhook.com"}',
        ),
        content=content,
    )
    files = webhook_notification._get_files()

    assert len(files) == 1
    file_name, file_bytes, mime_type = files[0][1]
    assert file_name == "report.xlsx"
    assert file_bytes == xlsx_bytes
    assert mime_type == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def test_get_files_empty_when_no_content(mock_header_data) -> None:
    """
    Test that _get_files returns empty list when no files present
    """
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    content = NotificationContent(
        name="no files",
        header_data=mock_header_data,
        description="no files test",
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://webhook.com"}',
        ),
        content=content,
    )
    files = webhook_notification._get_files()
    assert files == []


def test_send_http_only_https_check(monkeypatch, mock_header_data) -> None:
    """
    Test send raises when URL is not HTTPS and config enforces HTTPS only
    """
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    content = NotificationContent(
        name="test alert", header_data=mock_header_data, description="Test description"
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "http://notsecure.com/webhook"}',
        ),
        content=content,
    )

    class MockCurrentApp:
        config = {"ALERT_REPORTS_WEBHOOK_HTTPS_ONLY": True}

    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", MockCurrentApp
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )

    with pytest.raises(NotificationParamException, match="HTTPS is required by config"):
        webhook_notification.send()


def test_send_treats_redirect_as_failure(monkeypatch, mock_header_data) -> None:
    """
    A 3xx response is a failure: redirects are not followed
    (allow_redirects=False), so the request never reached the final target and
    must not be reported as success.
    """
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    content = NotificationContent(
        name="test alert", header_data=mock_header_data, description="Test description"
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://example.com/webhook"}',
        ),
        content=content,
    )

    class MockCurrentApp:
        config = {
            "ALERT_REPORTS_WEBHOOK_HTTPS_ONLY": True,
            "ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS": True,
            "ALERT_REPORTS_WEBHOOK_TIMEOUT": 60,
        }

    class MockResponse:
        status_code = 302
        text = ""

    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", MockCurrentApp
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post",
        lambda *args, **kwargs: MockResponse(),
    )

    with pytest.raises(NotificationParamException, match="redirect"):
        webhook_notification.send()


def test_send_forwards_configured_timeout(monkeypatch, mock_header_data) -> None:
    """
    send() forwards ALERT_REPORTS_WEBHOOK_TIMEOUT to requests.post so the
    call can't hang forever if the webhook target is unreachable.
    """
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    content = NotificationContent(
        name="test alert", header_data=mock_header_data, description="Test description"
    )
    webhook_notification = WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://example.com/webhook"}',
        ),
        content=content,
    )

    class MockCurrentApp:
        config = {
            "ALERT_REPORTS_WEBHOOK_HTTPS_ONLY": True,
            "ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS": True,
            "ALERT_REPORTS_WEBHOOK_TIMEOUT": 45,
        }

    class MockResponse:
        status_code = 200
        text = ""

    captured_kwargs: dict[str, object] = {}

    def fake_post(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return MockResponse()

    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", MockCurrentApp
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post", fake_post
    )

    webhook_notification.send()

    assert captured_kwargs["timeout"] == 45


def _make_webhook(mock_header_data) -> WebhookNotification:
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    content = NotificationContent(
        name="test alert", header_data=mock_header_data, description="Test description"
    )
    return WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json='{"target": "https://example.com/webhook"}',
        ),
        content=content,
    )


class _MockServerErrorResponse:
    status_code = 500
    text = ""


def _allow_internal_app() -> type:
    class MockCurrentApp:
        config = {
            "ALERT_REPORTS_WEBHOOK_HTTPS_ONLY": True,
            "ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS": True,
            "ALERT_REPORTS_WEBHOOK_TIMEOUT": 60,
        }

    return MockCurrentApp


def test_send_backoff_bounded_by_max_time(monkeypatch, mock_header_data) -> None:
    """
    A persistently failing (500) target gives up on wall-time (``max_time``),
    not just ``max_tries``. ``freeze_time(auto_tick_seconds=30)`` advances the
    clock on every time access (backoff measures elapsed via ``datetime.now``,
    which freezegun freezes and ticks), so cumulative elapsed crosses ``max_time=120``
    before ``max_tries=5`` is exhausted. We assert the discriminating *property*
    — gave up on wall-time strictly before exhausting ``max_tries`` — rather than
    a pinned count, because freezegun's per-call tick count is an opaque
    implementation detail. If ``max_time`` is removed this rises to the full 5
    (RED); the flat-clock companion test below anchors that 5 is the ceiling.
    The terminal exception type is unchanged on giveup.
    """
    webhook_notification = _make_webhook(mock_header_data)
    post_calls: list[int] = []

    def fake_post(*args, **kwargs) -> _MockServerErrorResponse:
        post_calls.append(1)
        return _MockServerErrorResponse()

    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", _allow_internal_app()
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post", fake_post
    )
    monkeypatch.setattr("time.sleep", lambda *a, **k: None)

    with freeze_time("2020-01-01", auto_tick_seconds=30):
        with pytest.raises(NotificationUnprocessableException):
            webhook_notification.send()

    # 1 < count < max_tries(5): wall-time bound fired before tries exhausted.
    assert 1 < len(post_calls) < 5


def test_send_flat_clock_falls_back_to_max_tries(monkeypatch, mock_header_data) -> None:
    """
    Characterization (NOT a RED discriminator): with the clock held flat,
    ``max_time`` can never fire, so ``max_tries=5`` governs and exactly 5 POSTs
    happen. Passes on both buggy and fixed code; its job is to prove the 3-vs-5
    delta in ``test_send_backoff_bounded_by_max_time`` is attributable to
    wall-time, not to ``max_tries``.
    """
    webhook_notification = _make_webhook(mock_header_data)
    post_calls: list[int] = []

    def fake_post(*args, **kwargs) -> _MockServerErrorResponse:
        post_calls.append(1)
        return _MockServerErrorResponse()

    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", _allow_internal_app()
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post", fake_post
    )
    monkeypatch.setattr("time.sleep", lambda *a, **k: None)

    with freeze_time("2020-01-01"):
        with pytest.raises(NotificationUnprocessableException):
            webhook_notification.send()

    assert len(post_calls) == 5


def test_send_max_time_does_not_abandon_recovering_target(
    monkeypatch, mock_header_data
) -> None:
    """
    No-regression guard: a target that fails twice (500) then succeeds on the
    3rd attempt still succeeds, and ``max_time=120`` is not set so low it
    abandons recovery. The clock advances a small +5s per access so ``max_time``
    is genuinely engaged (cumulative elapsed across 3 attempts stays comfortably
    under 120), unlike a flat clock which would pin elapsed at 0 and let the test
    pass at any ``max_time`` — including a misconfigured ``max_time=1``. Lower
    ``max_time`` enough and this test correctly fails.
    """
    webhook_notification = _make_webhook(mock_header_data)
    post_calls: list[int] = []

    class _OkResponse:
        status_code = 200
        text = ""

    def fake_post(*args, **kwargs):
        post_calls.append(1)
        if len(post_calls) < 3:
            return _MockServerErrorResponse()
        return _OkResponse()

    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", _allow_internal_app()
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post", fake_post
    )
    monkeypatch.setattr("time.sleep", lambda *a, **k: None)

    with freeze_time("2020-01-01", auto_tick_seconds=5):
        webhook_notification.send()

    # The clock advances (+5s/access) so ``max_time`` is genuinely engaged, yet
    # cumulative elapsed across 3 attempts stays well under 120: the recovering
    # target (``fake_post`` succeeds on the 3rd) is not abandoned. A flat clock
    # would pin elapsed at 0 and pass at any ``max_time``, including a broken
    # ``max_time=1`` — this non-zero tick keeps the guard real.
    assert len(post_calls) == 3


def test_send_rejects_rebound_peer_despite_passed_hostname_check(
    monkeypatch, mock_header_data
) -> None:
    """
    End-to-end regression for the DNS-rebinding TOCTOU: the hostname check in
    ``_validate_webhook_url`` runs once, ahead of time, and is simulated here
    as having passed (as it would for a low-TTL record that resolves publicly
    at that moment) via monkeypatching ``is_safe_host``. The actual POST
    still connects to a loopback test server. Before the fix this reaches the
    server and succeeds; after the fix the connected peer is validated
    independently and the request is rejected regardless of what the
    hostname check concluded earlier.
    """
    import http.server
    import threading

    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        content = NotificationContent(
            name="test alert",
            header_data=mock_header_data,
            description="Test description",
        )
        webhook_notification = WebhookNotification(
            recipient=ReportRecipients(
                type=ReportRecipientType.WEBHOOK,
                recipient_config_json=(f'{{"target": "http://127.0.0.1:{port}/"}}'),
            ),
            content=content,
        )

        class MockCurrentApp:
            config = {
                "ALERT_REPORTS_WEBHOOK_HTTPS_ONLY": False,
                "ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS": False,
                "ALERT_REPORTS_WEBHOOK_TIMEOUT": 5,
            }

        monkeypatch.setattr(
            "superset.reports.notifications.webhook.current_app", MockCurrentApp
        )
        monkeypatch.setattr(
            "superset.reports.notifications.webhook.feature_flag_manager."
            "is_feature_enabled",
            lambda flag: True,
        )
        # Simulate the hostname check having passed at validation time (a
        # low-TTL DNS record resolving publicly at that instant).
        monkeypatch.setattr(
            "superset.reports.notifications.webhook.is_safe_host",
            lambda host: True,
        )
        monkeypatch.setattr("time.sleep", lambda *a, **k: None)

        with pytest.raises(
            (NotificationParamException, NotificationUnprocessableException)
        ):
            webhook_notification.send()
    finally:
        server.shutdown()


def test_send_error_message_omits_response_body(monkeypatch, mock_header_data) -> None:
    """
    A failing response's body must not be interpolated into the raised
    exception message: that message is persisted verbatim as the report
    execution log's error message and readable via the logs API, which would
    otherwise turn the webhook target into a readback oracle for whatever
    it returns (e.g. a cloud metadata service reached via DNS rebinding).
    """
    webhook_notification = _make_webhook(mock_header_data)
    leaked_response_content = "internal-metadata-service-response-body"

    class _LeakyResponse:
        status_code = 502
        text = leaked_response_content

    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", _allow_internal_app()
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post",
        lambda *args, **kwargs: _LeakyResponse(),
    )
    monkeypatch.setattr("time.sleep", lambda *a, **k: None)

    with pytest.raises(NotificationUnprocessableException) as excinfo:
        webhook_notification.send()

    assert leaked_response_content not in str(excinfo.value)
    assert "502" in str(excinfo.value)


def _count_posts_raising(monkeypatch, mock_header_data, error: Exception) -> int:
    webhook_notification = _make_webhook(mock_header_data)
    post_calls: list[int] = []

    def fake_post(*args, **kwargs):
        post_calls.append(1)
        raise error

    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", _allow_internal_app()
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post", fake_post
    )
    monkeypatch.setattr("time.sleep", lambda *a, **k: None)

    with freeze_time("2020-01-01"):
        with pytest.raises(NotificationUnprocessableException):
            webhook_notification.send()
    return len(post_calls)


def test_send_read_timeout_is_not_reposted(monkeypatch, mock_header_data) -> None:
    """
    A read timeout means the POST was sent and the reply was lost: the target may
    already have the report, so it is not posted again.
    """
    calls = _count_posts_raising(
        monkeypatch, mock_header_data, requests.exceptions.ReadTimeout("read timed out")
    )
    assert calls == 1


def test_send_dropped_connection_is_not_reposted(monkeypatch, mock_header_data) -> None:
    """A connection dropped mid-request may have delivered the POST: no re-post."""
    calls = _count_posts_raising(
        monkeypatch,
        mock_header_data,
        requests.exceptions.ConnectionError(
            ProtocolError("Connection aborted.", ConnectionResetError())
        ),
    )
    assert calls == 1


def test_send_refused_connection_is_retried(monkeypatch, mock_header_data) -> None:
    """A connection that was never opened delivered nothing, so it is retried."""
    refused = requests.exceptions.ConnectionError(
        MaxRetryError(
            pool=HTTPConnectionPool("localhost"),
            url="/webhook",
            reason=NewConnectionError(
                HTTPConnection("localhost"), "Connection refused"
            ),
        )
    )
    calls = _count_posts_raising(monkeypatch, mock_header_data, refused)
    assert calls > 1


def test_send_truncated_response_is_not_reposted(monkeypatch, mock_header_data) -> None:
    """
    A response body cut off while it was read means the target already accepted
    the POST, so it is not posted again.
    """
    calls = _count_posts_raising(
        monkeypatch,
        mock_header_data,
        requests.exceptions.ChunkedEncodingError(
            ProtocolError("Response ended prematurely")
        ),
    )
    assert calls == 1


_URL_MARKER = "xyzzy-url-marker"
_SECRET_URL = (
    f"https://hooks.example.com/services/T000/B000/{_URL_MARKER}?key={_URL_MARKER}2"
)


def _make_secret_url_webhook(mock_header_data) -> WebhookNotification:
    from superset.reports.models import ReportRecipients, ReportRecipientType
    from superset.reports.notifications.base import NotificationContent

    return WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json=json.dumps({"target": _SECRET_URL}),
        ),
        content=NotificationContent(
            name="test alert",
            header_data=mock_header_data,
            description="Test description",
        ),
    )


def _patch_send_environment(monkeypatch, post) -> None:
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.current_app", _allow_internal_app()
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr("superset.reports.notifications.webhook.requests.post", post)
    monkeypatch.setattr("time.sleep", lambda *a, **k: None)


def _assert_no_secret(text: str) -> None:
    assert _URL_MARKER not in text
    assert "/services/" not in text
    assert "key=" not in text


@pytest.mark.parametrize("status_code", [200, 400, 429, 500])
def test_send_logs_only_scheme_and_host(
    monkeypatch, caplog: pytest.LogCaptureFixture, mock_header_data, status_code: int
) -> None:
    """
    Chat webhook URLs carry their secret in the path or query, so delivery logs
    (success and failure) name the scheme and host only.
    """

    class _Response:
        text = ""

    _Response.status_code = status_code  # type: ignore[attr-defined]
    _patch_send_environment(monkeypatch, lambda *args, **kwargs: _Response())

    with caplog.at_level("DEBUG"), freeze_time("2020-01-01"):
        try:
            _make_secret_url_webhook(mock_header_data).send()
        except (NotificationParamException, NotificationUnprocessableException):
            pass

    messages = [record.getMessage() for record in caplog.records]
    assert (
        f"Webhook sent to https://hooks.example.com, status code: {status_code}"
        in messages
    )
    for message in messages:
        _assert_no_secret(message)


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.ConnectionError(
            MaxRetryError(
                pool=HTTPConnectionPool("hooks.example.com"),
                url=f"/services/T000/B000/{_URL_MARKER}?key={_URL_MARKER}2",
                reason=NewConnectionError(
                    HTTPConnection("hooks.example.com"), "Connection refused"
                ),
            )
        ),
        requests.exceptions.ReadTimeout(
            f"Read timed out on {_SECRET_URL} (read timeout=60)"
        ),
        requests.exceptions.InvalidURL(f"Invalid URL '{_SECRET_URL}': no host"),
    ],
    ids=["connection-refused", "read-timeout", "invalid-url"],
)
def test_send_request_error_omits_url(
    monkeypatch, caplog: pytest.LogCaptureFixture, mock_header_data, error: Exception
) -> None:
    """
    ``requests`` errors name the full URL. The raised message is persisted as the
    report execution log's error message and the chained exception is printed with
    any traceback, so neither may carry the URL's path or query.
    """

    def fake_post(*args, **kwargs):
        raise error

    _patch_send_environment(monkeypatch, fake_post)

    with caplog.at_level("DEBUG"), freeze_time("2020-01-01"):
        with pytest.raises(NotificationUnprocessableException) as excinfo:
            _make_secret_url_webhook(mock_header_data).send()

    _assert_no_secret(str(excinfo.value))
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__
    for record in caplog.records:
        _assert_no_secret(record.getMessage())
