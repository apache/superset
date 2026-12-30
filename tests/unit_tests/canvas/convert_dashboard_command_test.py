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
"""The command that copies a dashboard into a canvas."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.canvas.conversion import Conversion, Issue
from superset.commands.canvas.convert_dashboard import (
    ConvertDashboardToCanvasCommand,
    report_payload,
)
from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
)
from superset.utils import json

MODULE = "superset.commands.canvas.convert_dashboard"


def chart(chart_id: int, name: str) -> MagicMock:
    mock = MagicMock(id=chart_id)
    mock.slice_name = name
    return mock


@pytest.fixture
def dashboard(mocker: MockerFixture) -> MagicMock:
    dash = MagicMock()
    dash.dashboard_title = "Sales"
    dash.description = "Quarterly"
    dash.css = ".x {}"
    dash.theme_id = 3
    dash.certified_by = None
    dash.certification_details = None
    dash.position = {"ROOT_ID": {"type": "ROOT", "children": []}}
    dash.json_metadata = json.dumps({"color_scheme": "supersetColors"})
    dash.slices = [chart(1, "Revenue"), chart(2, "Secret")]
    mocker.patch(f"{MODULE}.DashboardDAO.get_by_id_or_slug", return_value=dash)
    mocker.patch(f"{MODULE}.CanvasDAO.filter_by", return_value=[])
    mocker.patch(
        f"{MODULE}.security_manager.can_access_chart",
        side_effect=lambda c: c.id == 1,
    )
    return dash


@pytest.fixture
def canvas(mocker: MockerFixture) -> MagicMock:
    created = MagicMock(id=42, revision=1)
    mocker.patch(
        f"{MODULE}.CreateCanvasCommand", return_value=MagicMock(run=lambda: created)
    )
    return created


def test_converts_the_dashboard_as_the_user_sees_it(
    app_context: None, mocker: MockerFixture, dashboard: MagicMock, canvas: MagicMock
) -> None:
    convert = mocker.patch(
        f"{MODULE}.convert_dashboard",
        return_value=Conversion(
            ops=[
                {
                    "op": "add",
                    "id": "revenue",
                    "widgetType": "chart",
                    "name": "Revenue",
                    "props": {"chartId": 1},
                }
            ],
            report=[Issue("unreadable_chart", "left out", "CHART-2")],
        ),
    )
    create = mocker.patch(f"{MODULE}.CreateCanvasCommand")
    create.return_value.run.return_value = canvas
    apply = mocker.patch(f"{MODULE}.ApplyCanvasOperationsCommand")
    flush = mocker.patch(f"{MODULE}.db.session.flush")

    converted = ConvertDashboardToCanvasCommand(
        "sales", title=None, slug="sales-2"
    ).run()

    # The canvas has no id until the session flushes it, and the operations
    # are applied to it by id.
    flush.assert_called_once()

    assert converted.canvas is canvas
    assert report_payload(converted.report) == [
        {"code": "unreadable_chart", "message": "left out", "source": "CHART-2"}
    ]
    position, metadata, charts = convert.call_args.args
    assert position == dashboard.position
    assert metadata == {"color_scheme": "supersetColors"}
    assert {c.id: c.readable for c in charts.values()} == {1: True, 2: False}
    assert charts[1].name == "Revenue"
    # The canvas takes the dashboard's title and presentation, not its layout.
    assert create.call_args.args[0] == {
        "title": "Sales",
        "slug": "sales-2",
        "description": "Quarterly",
        "css": ".x {}",
        "theme_id": 3,
    }
    canvas_id, revision, ops = apply.call_args.args
    assert (canvas_id, revision) == (42, 1)
    assert [op.id for op in ops] == ["revenue"]


def test_filters_on_datasets_the_user_cannot_read_are_passed_as_unreadable(
    app_context: None, mocker: MockerFixture, dashboard: MagicMock, canvas: MagicMock
) -> None:
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {"id": "a", "targets": [{"datasetId": 7}]},
                {"id": "b", "targets": [{"datasetId": 8}]},
            ]
        }
    )
    unreadable = mocker.patch(f"{MODULE}.unreadable_datasets", return_value={7})
    convert = mocker.patch(f"{MODULE}.convert_dashboard", return_value=Conversion())
    create = mocker.patch(f"{MODULE}.CreateCanvasCommand")
    create.return_value.run.return_value = canvas

    ConvertDashboardToCanvasCommand(7).run()

    unreadable.assert_called_once_with({7, 8})
    assert convert.call_args.kwargs["readable_datasets"] == {8}


def test_a_given_title_wins_and_an_empty_conversion_applies_nothing(
    app_context: None, mocker: MockerFixture, dashboard: MagicMock, canvas: MagicMock
) -> None:
    mocker.patch(f"{MODULE}.convert_dashboard", return_value=Conversion())
    create = mocker.patch(f"{MODULE}.CreateCanvasCommand")
    create.return_value.run.return_value = canvas
    apply = mocker.patch(f"{MODULE}.ApplyCanvasOperationsCommand")

    converted = ConvertDashboardToCanvasCommand(7, title="Sales v2").run()

    assert converted.report == []
    assert create.call_args.args[0]["title"] == "Sales v2"
    apply.assert_not_called()


def test_converting_again_notes_the_name_already_in_use(
    app_context: None, mocker: MockerFixture, dashboard: MagicMock, canvas: MagicMock
) -> None:
    mocker.patch(f"{MODULE}.convert_dashboard", return_value=Conversion())
    mocker.patch(f"{MODULE}.CanvasDAO.filter_by", return_value=[MagicMock()])

    converted = ConvertDashboardToCanvasCommand(7).run()

    # A notice, not a report entry: nothing of the dashboard was left out.
    assert converted.report == []
    assert [issue.code for issue in converted.notices] == ["duplicate_title"]
    assert "'Sales'" in converted.notices[0].message


@pytest.mark.parametrize("error", [DashboardNotFoundError, DashboardAccessDeniedError])
def test_dashboard_lookup_errors_pass_through(
    app_context: None, mocker: MockerFixture, error: type[Exception]
) -> None:
    mocker.patch(f"{MODULE}.DashboardDAO.get_by_id_or_slug", side_effect=error())
    create = mocker.patch(f"{MODULE}.CreateCanvasCommand")

    with pytest.raises(error):
        ConvertDashboardToCanvasCommand("nope").run()
    create.assert_not_called()


def test_a_failing_apply_rolls_the_canvas_back(
    app_context: None, mocker: MockerFixture, dashboard: MagicMock, canvas: MagicMock
) -> None:
    from superset.commands.canvas.exceptions import (
        CanvasCreateFailedError,
        DefinitionInvalidError,
    )

    mocker.patch(
        f"{MODULE}.convert_dashboard",
        return_value=Conversion(ops=[{"op": "remove", "id": "x"}]),
    )
    create = mocker.patch(f"{MODULE}.CreateCanvasCommand")
    create.return_value.run.return_value = canvas
    mocker.patch(
        f"{MODULE}.ApplyCanvasOperationsCommand",
        return_value=MagicMock(
            run=MagicMock(side_effect=DefinitionInvalidError("bad"))
        ),
    )
    rollback = mocker.patch("superset.db.session.rollback")

    # A command error of the canvas's own keeps its type; anything else reads
    # as a failed creation.
    with pytest.raises((DefinitionInvalidError, CanvasCreateFailedError)):
        ConvertDashboardToCanvasCommand(7).run()
    rollback.assert_called_once()
