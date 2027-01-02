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
"""Extensions read placed widgets through ``superset_core.canvas.placements``."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.utils import json
from tests.unit_tests.canvas.fixtures import FakeResolver, unavailable

pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)

BINDING = {"datasetId": 13, "metrics": ["count"], "dimensions": ["country"]}


@pytest.fixture
def canvas(
    session: Session, mocker: MockerFixture, widget_types: FakeResolver
) -> Iterator[Any]:
    from superset.canvas.definition.schemas import empty_definition
    from superset.models.canvas import Canvas

    definition = empty_definition()
    definition["root"]["children"] = ["chart", "text"]
    widget_types.props["chart-1"] = {"dataBinding": BINDING}
    definition["nodes"] = {
        "chart": {"widgetId": "chart-1"},
        "text": {"widgetType": "markdown", "props": {}},
    }
    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    canvas = Canvas(
        id=100,
        title="Exec overview",
        definition=json.dumps(definition),
        definition_version=1,
        revision=1,
    )
    session.add(canvas)
    session.commit()
    mocker.patch("superset.canvas.filters.security_manager.is_admin", return_value=True)
    yield canvas
    session.rollback()


@pytest.fixture
def placements(monkeypatch: pytest.MonkeyPatch) -> Any:
    from superset_core.canvas import placements

    from superset.core.api.core_api_injection import inject_canvas_implementations
    from superset.extensions import security_manager

    # Puts back whatever the app injected, once the test ends.
    for name in ("load_placed_widget", "editable_widgets"):
        monkeypatch.setattr(placements, name, getattr(placements, name))
    inject_canvas_implementations()
    # The role permission the canvas's read routes require; no user is
    # logged in here, so it is granted outright.
    monkeypatch.setattr(security_manager, "can_access", lambda *_: True)
    return placements


def test_a_placement_loads_with_its_widget_type_and_props(
    full_api_access: None, canvas: Any, widget_types: FakeResolver
) -> None:
    from superset.commands.canvas.exceptions import CanvasPlacementNotFoundError
    from superset.commands.canvas.placement_data import load_placement, StoredPlacement

    assert load_placement("100", "chart") == StoredPlacement(
        widget_type="chart",
        props={"dataBinding": BINDING},
        widget_id="chart-1",
        widget=widget_types.widgets({"chart-1"})["chart-1"],
    )
    assert load_placement("100", "text") == StoredPlacement(
        widget_type="markdown", props={}
    )
    with pytest.raises(CanvasPlacementNotFoundError):
        load_placement("100", "missing")


def test_extensions_read_a_placed_widget_with_the_canvas_access_rules(
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    from superset.commands.canvas.exceptions import CanvasForbiddenError

    mocker.patch(
        "superset.commands.canvas.placement_data.load_draft",
        side_effect=CanvasForbiddenError(),
    )

    assert placements.load_placed_widget("100", "chart") == (
        "chart-1",
        widget_types.widgets({"chart-1"})["chart-1"],
    )
    # A missing placement or canvas, a draft the caller may not use, and a
    # placement that stores its own content all look the same.
    for canvas_id, placement_id, token in [
        ("100", "missing", None),
        ("101", "chart", None),
        ("100", "chart", "token"),
        ("100", "text", None),
    ]:
        with pytest.raises(placements.PlacementNotFoundError):
            placements.load_placed_widget(canvas_id, placement_id, token)


def test_a_role_without_canvas_read_sees_no_placement(
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    from superset.extensions import security_manager

    can_access = mocker.patch.object(security_manager, "can_access", return_value=False)
    load = mocker.patch("superset.commands.canvas.placement_data.load_placement")

    with pytest.raises(placements.PlacementNotFoundError):
        placements.load_placed_widget("100", "chart")

    can_access.assert_called_once_with("can_read", "Canvas")
    load.assert_not_called()


def test_a_placement_reads_from_the_callers_own_draft(
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    from unittest.mock import MagicMock

    widget_types.props["chart-2"] = {"dataBinding": {**BINDING, "datasetId": 14}}
    draft = mocker.patch(
        "superset.commands.canvas.placement_data.load_draft",
        return_value=MagicMock(
            canvas_id=100,
            definition={"nodes": {"chart": {"widgetId": "chart-2"}}},
            resolver=lambda: widget_types,
        ),
    )

    widget_id, widget = placements.load_placed_widget("100", "chart", "token")

    assert (widget_id, widget.props["dataBinding"]["datasetId"]) == ("chart-2", 14)
    draft.assert_called_once_with("token")


VERSION = "6f0a3c1e-0000-4000-8000-000000000042"


def test_a_placement_reads_from_the_version_the_canvas_page_previews(
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    from uuid import UUID

    widget_types.props["chart-3"] = {"dataBinding": {**BINDING, "datasetId": 15}}
    snapshot = mocker.patch(
        "superset.commands.canvas.placement_data.version_snapshot",
        return_value={"definition": {"nodes": {"chart": {"widgetId": "chart-3"}}}},
    )

    widget_id, widget = placements.load_placed_widget("100", "chart", version=VERSION)

    assert (widget_id, widget.props["dataBinding"]["datasetId"]) == ("chart-3", 15)
    assert snapshot.call_args.args[1] == UUID(VERSION)
    # Without a version, the canvas as stored.
    assert placements.load_placed_widget("100", "chart")[0] == "chart-1"


def test_a_version_the_caller_cant_read_looks_like_no_placement(
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    from superset.commands.canvas.exceptions import (
        CanvasForbiddenError,
        CanvasVersionNotFoundError,
    )

    snapshot = mocker.patch(
        "superset.commands.canvas.placement_data.version_snapshot",
        side_effect=CanvasForbiddenError(),
    )
    with pytest.raises(placements.PlacementNotFoundError):
        placements.load_placed_widget("100", "chart", version=VERSION)

    snapshot.side_effect = CanvasVersionNotFoundError()
    with pytest.raises(placements.PlacementNotFoundError):
        placements.load_placed_widget("100", "chart", version=VERSION)

    snapshot.reset_mock()
    with pytest.raises(placements.PlacementNotFoundError):
        placements.load_placed_widget("100", "chart", version="not-a-uuid")
    snapshot.assert_not_called()


def test_the_callers_draft_wins_over_a_version(
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    from unittest.mock import MagicMock

    mocker.patch(
        "superset.commands.canvas.placement_data.load_draft",
        return_value=MagicMock(
            canvas_id=100,
            definition={"nodes": {"chart": {"widgetId": "chart-2"}}},
            resolver=lambda: widget_types,
        ),
    )
    snapshot = mocker.patch("superset.commands.canvas.placement_data.version_snapshot")

    widget_id, _ = placements.load_placed_widget(
        "100", "chart", "token", version=VERSION
    )

    assert widget_id == "chart-2"
    snapshot.assert_not_called()
    # Not even parsed: a version that is not read can't refuse the draft.
    widget_id, _ = placements.load_placed_widget(
        "100", "chart", "token", version="not-a-uuid"
    )
    assert widget_id == "chart-2"


def test_extensions_learn_which_widgets_the_caller_may_change(
    full_api_access: None,
    widget_types: FakeResolver,
    placements: Any,
) -> None:
    widget_types.readonly = {"chart-2"}

    assert placements.editable_widgets({"chart-1", "chart-2", "missing-3"}) == {
        "chart-1"
    }
    assert placements.editable_widgets(set()) == set()


def test_a_widget_the_callers_draft_created_is_theirs_to_change(
    full_api_access: None,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    """``load_placed_widget`` reads through the draft's resolver, so the
    editable check must too, or an extension would serve a widget the draft
    just created and then show it read-only."""
    from superset_core.canvas import StoredWidget

    from superset.canvas.definition.pending import PendingWidgetResolver
    from superset.commands.canvas.exceptions import CanvasDraftNotFoundError

    new = StoredWidget(widget_type="chart", schema_version=1, name="New", revision=None)
    resolver = PendingWidgetResolver(widget_types, {"missing-9": new})
    draft = mocker.patch(
        "superset.commands.canvas.draft.load_draft",
        return_value=MagicMock(resolver=lambda: resolver),
    )

    assert placements.editable_widgets({"chart-1", "missing-9"}) == {"chart-1"}
    assert placements.editable_widgets({"chart-1", "missing-9"}, "token") == {
        "chart-1",
        "missing-9",
    }
    draft.assert_called_once_with("token")

    draft.side_effect = CanvasDraftNotFoundError()
    assert placements.editable_widgets({"chart-1"}, "token") == set()


def test_a_placement_of_a_type_unavailable_to_the_request_is_not_found(
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    placements: Any,
) -> None:
    with unavailable("chart"), pytest.raises(placements.PlacementNotFoundError):
        placements.load_placed_widget("100", "chart")
    # Available again, it reads as before.
    assert placements.load_placed_widget("100", "chart")[0] == "chart-1"


def test_nothing_is_placed_while_canvases_are_off(
    full_api_access: None,
    canvas: Any,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.extensions.feature_flag_manager.is_feature_enabled",
        return_value=False,
    )

    with pytest.raises(placements.PlacementNotFoundError):
        placements.load_placed_widget("100", "chart")
    assert placements.editable_widgets({"chart-1"}) == set()


def test_extensions_get_no_unfiltered_read_of_saved_widgets() -> None:
    """Canvases read placed widgets without an access filter, since a canvas
    grants read access to what it places; that resolver stays the host's."""
    from superset_core.canvas import placements

    public = {name for name in vars(placements) if not name.startswith("_")}

    assert "get_widget_resolver" not in public
    assert {"load_placed_widget", "editable_widgets"} <= public


def test_a_role_without_canvas_write_may_change_no_widget(
    full_api_access: None,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    """Reading a placement needs ``can_read`` on Canvas; changing its widget
    goes through the canvas write routes, so it needs ``can_write`` too."""
    from superset.extensions import security_manager

    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda permission, view: (
            (permission, view) == ("can_read", "Canvas")
        ),
    )

    assert placements.editable_widgets({"chart-1"}) == set()
    assert placements.editable_widgets({"chart-1"}, "token") == set()


def test_a_role_without_canvas_write_reads_no_draft(
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    placements: Any,
    mocker: MockerFixture,
) -> None:
    """The canvas's own draft routes need ``can_write``; so does reading a
    draft's placement here, while the published canvas still reads."""
    from superset.extensions import security_manager

    mocker.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda permission, view: (
            (permission, view) == ("can_read", "Canvas")
        ),
    )
    load_draft = mocker.patch("superset.commands.canvas.placement_data.load_draft")

    with pytest.raises(placements.PlacementNotFoundError):
        placements.load_placed_widget("100", "chart", "token")
    load_draft.assert_not_called()
    assert placements.load_placed_widget("100", "chart")[0] == "chart-1"
