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
from unittest.mock import patch

import pytest
import rison

from superset.reports.api import ReportScheduleRestApi
from superset.utils import json
from superset.utils.slack import (
    SlackChannelListingClientError,
    SlackChannelListingError,
)
from tests.unit_tests.conftest import with_feature_flags


@pytest.mark.parametrize("payload", [[], None])
@with_feature_flags(ALERT_REPORTS=True)
def test_configuration_rejects_non_object_json(
    payload: Any, mocker: Any, client: Any, full_api_access: None
) -> None:
    """Malformed configuration bodies produce validation errors, not server errors."""
    mocker.patch("superset.reports.api.security_manager.is_admin", return_value=True)
    update = mocker.patch("superset.reports.api.UpdateReportConfigCommand")

    response = client.put(
        "/api/v1/report/configuration/",
        data=json.dumps(payload),
        content_type="application/json",
    )

    assert response.status_code == 400
    update.assert_not_called()


def test_executor_related_user_search_requires_admin(mocker: Any) -> None:
    """The executor picker must not expose user e-mails to report readers."""
    api = object.__new__(ReportScheduleRestApi)
    forbidden = mocker.patch.object(api, "response_403", return_value="forbidden")
    mocker.patch("superset.reports.api.security_manager.is_admin", return_value=False)

    assert api.ensure_access_list_write_access("run_as") == "forbidden"
    assert api.ensure_access_list_write_access("run_alert_query_as") == "forbidden"
    assert forbidden.call_count == 2


@with_feature_flags(ALERT_REPORTS=True)
@patch("superset.reports.api.get_channels_with_search")
def test_slack_channels_success(
    mock_search: Any,
    client: Any,
    full_api_access: None,
) -> None:
    mock_search.return_value = [{"id": "C123", "name": "general"}]
    params = rison.dumps({})
    rv = client.get(f"/api/v1/report/slack_channels/?q={params}")
    assert rv.status_code == 200
    data = rv.json
    assert data["result"] == [{"id": "C123", "name": "general"}]
    assert data["count"] == 1


@with_feature_flags(ALERT_REPORTS=True)
@patch("superset.reports.api.get_channels_with_search")
def test_slack_channels_forwards_members_only(
    mock_search: Any,
    client: Any,
    full_api_access: None,
) -> None:
    # The dropdown asks for member-only channels; the endpoint must pass the
    # rison flag straight through to the fetch, and default it off when absent.
    mock_search.return_value = [{"id": "C123", "name": "general"}]

    members_q = rison.dumps({"members_only": True})
    client.get(f"/api/v1/report/slack_channels/?q={members_q}")
    assert mock_search.call_args.kwargs["members_only"] is True

    client.get(f"/api/v1/report/slack_channels/?q={rison.dumps({})}")
    assert mock_search.call_args.kwargs["members_only"] is False


@with_feature_flags(ALERT_REPORTS=True)
@patch("superset.reports.api.get_channels_with_search")
def test_slack_channels_paginates(
    mock_search: Any,
    client: Any,
    full_api_access: None,
) -> None:
    # A large workspace: the endpoint must return only the requested page while
    # reporting the full count, so the browser never receives every channel.
    mock_search.return_value = [
        {"id": f"C{i}", "name": f"channel-{i}"} for i in range(250)
    ]
    params = rison.dumps({"page": 1, "page_size": 100})
    rv = client.get(f"/api/v1/report/slack_channels/?q={params}")
    assert rv.status_code == 200
    data = rv.json
    assert data["count"] == 250
    assert len(data["result"]) == 100
    assert data["result"][0] == {"id": "C100", "name": "channel-100"}


@with_feature_flags(ALERT_REPORTS=True)
@patch("superset.reports.api.get_channels_with_search")
def test_slack_channels_page_without_page_size_returns_all(
    mock_search: Any,
    client: Any,
    full_api_access: None,
) -> None:
    # Pagination only kicks in when both page and page_size are supplied; a page
    # without page_size falls through to the full (unsliced) list.
    mock_search.return_value = [
        {"id": f"C{i}", "name": f"channel-{i}"} for i in range(30)
    ]
    params = rison.dumps({"page": 1})
    rv = client.get(f"/api/v1/report/slack_channels/?q={params}")
    assert rv.status_code == 200
    assert rv.json["count"] == 30
    assert len(rv.json["result"]) == 30


@with_feature_flags(ALERT_REPORTS=True)
@patch("superset.reports.api.logger")
@patch("superset.reports.api.get_channels_with_search")
def test_slack_channels_client_error_logs_warning(
    mock_search: Any,
    logger_mock: Any,
    client: Any,
    full_api_access: None,
) -> None:
    # A permanent token/client-setup failure (e.g. a revoked bot token) is
    # expected, already-handled noise, so it must be logged at WARNING, not
    # ERROR, to avoid polluting Sentry with an actionable-looking signal.
    mock_search.side_effect = SlackChannelListingClientError("Slack API error")
    params = rison.dumps({})
    rv = client.get(f"/api/v1/report/slack_channels/?q={params}")
    assert rv.status_code == 422
    assert "Slack API error" in rv.json["message"]
    logger_mock.error.assert_not_called()
    logger_mock.warning.assert_called_once()
    assert "Slack API error" in logger_mock.warning.call_args.args[1]


@with_feature_flags(ALERT_REPORTS=True)
@patch("superset.reports.api.logger")
@patch("superset.reports.api.get_channels_with_search")
def test_slack_channels_transient_error_logs_error(
    mock_search: Any,
    logger_mock: Any,
    client: Any,
    full_api_access: None,
) -> None:
    # A transient listing failure (rate limits, transport errors) means Slack is
    # unavailable, so it must stay ERROR to preserve an actionable signal.
    mock_search.side_effect = SlackChannelListingError("Slack API error")
    params = rison.dumps({})
    rv = client.get(f"/api/v1/report/slack_channels/?q={params}")
    assert rv.status_code == 422
    assert "Slack API error" in rv.json["message"]
    logger_mock.warning.assert_not_called()
    logger_mock.error.assert_called_once()
    assert "Slack API error" in logger_mock.error.call_args.args[1]
