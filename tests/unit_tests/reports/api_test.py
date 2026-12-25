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


@with_feature_flags(ALERT_REPORTS=True)
def test_create_report_with_log_retention_none(
    mocker: Any, client: Any, full_api_access: None
) -> None:
    """Log retention "None" (0) is accepted on create."""
    create = mocker.patch("superset.reports.api.CreateReportScheduleCommand")
    create.return_value.run.return_value = mocker.MagicMock(id=1)

    response = client.post(
        "/api/v1/report/",
        json={
            "type": "Report",
            "name": "A report",
            "crontab": "0 9 * * *",
            "timezone": "UTC",
            "dashboard": 1,
            "log_retention": 0,
        },
    )

    assert response.status_code == 201
    assert create.call_args.args[0]["log_retention"] == 0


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
    # ERROR, to avoid polluting error monitoring with an actionable-looking signal.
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


@with_feature_flags(ALERT_REPORTS=True, TIME_RANGE_LIMITS=True, ALERT_REPORT_TABS=True)
def test_rendered_charts_reads_the_report_state(
    mocker: Any, client: Any, full_api_access: None
) -> None:
    dashboard = mocker.MagicMock()
    get = mocker.patch(
        "superset.reports.api.DashboardDAO.get_by_id_or_slug", return_value=dashboard
    )
    rendered = mocker.patch(
        "superset.reports.api.report_rendered_chart_ids",
        return_value={"rendered": [2], "hidden": [1], "unplaced_rendered": False},
    )
    params = rison.dumps({"dashboard_id": 7, "dashboard_state": {"anchor": "TAB-B"}})

    rv = client.get(f"/api/v1/report/rendered_charts/?q={params}")

    assert rv.status_code == 200
    assert rv.json["result"] == {
        "rendered": [2],
        "hidden": [1],
        "unplaced_rendered": False,
    }
    get.assert_called_once_with("7")
    rendered.assert_called_once_with(dashboard, {"anchor": "TAB-B"}, True)


@with_feature_flags(ALERT_REPORTS=True, TIME_RANGE_LIMITS=True, ALERT_REPORT_TABS=False)
def test_rendered_charts_passes_the_tabs_flag(
    mocker: Any, client: Any, full_api_access: None
) -> None:
    mocker.patch("superset.reports.api.DashboardDAO.get_by_id_or_slug")
    rendered = mocker.patch(
        "superset.reports.api.report_rendered_chart_ids",
        return_value={"rendered": [], "hidden": [], "unplaced_rendered": True},
    )

    rv = client.get(
        f"/api/v1/report/rendered_charts/?q={rison.dumps({'dashboard_id': 7})}"
    )

    assert rv.status_code == 200
    assert rendered.call_args.args[1:] == (None, False)


@pytest.mark.parametrize(
    "error, status",
    [
        ("DashboardAccessDeniedError", 403),
        ("DashboardNotFoundError", 404),
    ],
)
@with_feature_flags(ALERT_REPORTS=True, TIME_RANGE_LIMITS=True)
def test_rendered_charts_dashboard_access(
    error: str, status: int, mocker: Any, client: Any, full_api_access: None
) -> None:
    from superset.commands.dashboard import exceptions

    mocker.patch(
        "superset.reports.api.DashboardDAO.get_by_id_or_slug",
        side_effect=getattr(exceptions, error)(),
    )
    rendered = mocker.patch("superset.reports.api.report_rendered_chart_ids")

    rv = client.get(
        f"/api/v1/report/rendered_charts/?q={rison.dumps({'dashboard_id': 7})}"
    )

    assert rv.status_code == status
    rendered.assert_not_called()


@with_feature_flags(ALERT_REPORTS=True, TIME_RANGE_LIMITS=True)
def test_rendered_charts_requires_a_dashboard_id(
    client: Any, full_api_access: None
) -> None:
    rv = client.get(f"/api/v1/report/rendered_charts/?q={rison.dumps({})}")

    assert rv.status_code == 400


@with_feature_flags(ALERT_REPORTS=True, TIME_RANGE_LIMITS=False)
def test_rendered_charts_needs_time_range_limits(
    mocker: Any, client: Any, full_api_access: None
) -> None:
    rendered = mocker.patch("superset.reports.api.report_rendered_chart_ids")

    rv = client.get(
        f"/api/v1/report/rendered_charts/?q={rison.dumps({'dashboard_id': 7})}"
    )

    assert rv.status_code == 404
    rendered.assert_not_called()


@pytest.mark.parametrize(
    "query",
    [
        "(dashboard_id:7,dashboard_state:(a:b",
        "(dashboard_id:abc)",
        "(dashboard_id:7,dashboard_state:!(a))",
    ],
    ids=["not_rison", "id_not_integer", "state_not_object"],
)
@with_feature_flags(ALERT_REPORTS=True, TIME_RANGE_LIMITS=True)
def test_rendered_charts_bad_query_is_400(
    query: str, mocker: Any, client: Any, full_api_access: None
) -> None:
    rendered = mocker.patch("superset.reports.api.report_rendered_chart_ids")

    rv = client.get(f"/api/v1/report/rendered_charts/?q={query}")

    assert rv.status_code == 400
    rendered.assert_not_called()


@with_feature_flags(ALERT_REPORTS=True, TIME_RANGE_LIMITS=True, ALERT_REPORT_TABS=True)
def test_rendered_charts_reads_a_deeply_nested_anchor_as_no_anchor(
    mocker: Any, client: Any, full_api_access: None
) -> None:
    position = {
        "ROOT_ID": {"type": "ROOT", "children": ["TABS-1"]},
        "TABS-1": {"type": "TABS", "children": ["TAB-A", "TAB-B"]},
        "TAB-A": {"type": "TAB", "children": ["CHART-1"]},
        "TAB-B": {"type": "TAB", "children": ["CHART-2"]},
        "CHART-1": {"type": "CHART", "meta": {"chartId": 1}},
        "CHART-2": {"type": "CHART", "meta": {"chartId": 2}},
    }
    mocker.patch(
        "superset.reports.api.DashboardDAO.get_by_id_or_slug",
        return_value=mocker.MagicMock(
            slices=[mocker.MagicMock(id=1), mocker.MagicMock(id=2)],
            position_json=json.dumps(position),
        ),
    )
    params = rison.dumps({"dashboard_id": 7, "dashboard_state": {"anchor": "[" * 5000}})

    rv = client.get(f"/api/v1/report/rendered_charts/?q={params}")

    assert rv.status_code == 200
    assert rv.json["result"] == {
        "rendered": [1],
        "hidden": [2],
        "unplaced_rendered": True,
    }
