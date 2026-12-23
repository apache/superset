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
from __future__ import annotations

from unittest.mock import MagicMock

from superset.widgets.builtin import Chart
from superset.widgets.registry import registry


def test_chart_registered_as_a_filterable_content_widget() -> None:
    assert registry.get("chart") is Chart
    assert Chart.behavior.filterable is True
    assert Chart.behavior.structural is False
    assert Chart.ui.show_title is True


def test_chart_schema_requires_a_positive_chart_id() -> None:
    assert Chart.validate_control_values({}) == [
        {"loc": ["chartId"], "message": "Field required"}
    ]
    errors = Chart.validate_control_values({"chartId": 0})
    assert [error["loc"] for error in errors] == [["chartId"]]


def test_chart_refuses_ids_the_renderer_would_not_read(mocker) -> None:
    find = mocker.patch("superset.widgets.builtin.ChartDAO.find_by_id")
    assert Chart.validate_control_values({"chart_id": 7}) == [
        {"loc": ["chartId"], "message": "Field required"}
    ]
    assert Chart.validate_control_values({"chartId": "7"}) == [
        {"loc": ["chartId"], "message": "Input should be a valid integer"}
    ]
    find.assert_not_called()


def test_chart_refuses_a_chart_the_author_cannot_read(mocker) -> None:
    mocker.patch("superset.widgets.builtin.ChartDAO.find_by_id", return_value=None)
    assert Chart.validate_control_values({"chartId": 7}) == [
        {"loc": ["chartId"], "message": "unknown chart, or no access to it"}
    ]

    chart = MagicMock(id=7)
    mocker.patch("superset.widgets.builtin.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.widgets.builtin.security_manager.can_access_chart",
        return_value=False,
    )
    # A forbidden chart reads exactly like a missing one.
    assert Chart.validate_control_values({"chartId": 7}) == [
        {"loc": ["chartId"], "message": "unknown chart, or no access to it"}
    ]


def test_chart_accepts_a_readable_chart(mocker) -> None:
    chart = MagicMock(id=7)
    mocker.patch("superset.widgets.builtin.ChartDAO.find_by_id", return_value=chart)
    mocker.patch(
        "superset.widgets.builtin.security_manager.can_access_chart",
        return_value=True,
    )
    assert Chart.validate_control_values({"chartId": 7}) == []


def test_chart_enum_lists_viewable_charts_and_keeps_the_chosen_one(mocker) -> None:
    listed = MagicMock(id=1, slice_name="Revenue")
    chosen = MagicMock(id=900, slice_name="Churn")
    listing = mocker.patch(
        "superset.widgets.builtin.ChartDAO.list", return_value=([listed], -1)
    )
    mocker.patch("superset.widgets.builtin.ChartDAO.find_by_id", return_value=chosen)

    schema = Chart.get_control_schema({"chartId": 900}, None)

    assert schema["properties"]["chartId"]["enum"] == [1, 900]
    assert schema["properties"]["chartId"]["x-enumNames"] == ["Revenue", "Churn"]
    assert listing.call_args.kwargs["page_size"] == Chart.MAX_CHART_CHOICES


def test_chart_base_schema_does_not_list_charts(mocker) -> None:
    listing = mocker.patch("superset.widgets.builtin.ChartDAO.list")

    schema = Chart.get_control_schema(None, None)

    listing.assert_not_called()
    assert schema["properties"]["chartId"]["enum"] == []


def test_chart_mcp_schema_leaves_the_chart_choice_to_list_charts(mocker) -> None:
    listing = mocker.patch("superset.widgets.builtin.ChartDAO.list")

    schema = Chart.get_control_schema({"chartId": 1}, None, for_mcp=True)

    listing.assert_not_called()
    assert "enum" not in schema["properties"]["chartId"]
    assert "list_charts" in schema["properties"]["chartId"]["description"]
