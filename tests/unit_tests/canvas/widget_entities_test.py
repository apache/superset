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
"""Widgets a canvas places are their own entities, saved with the canvas."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from cachelib import SimpleCache
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session
from superset_core.canvas import StoredWidget

from superset.utils import json
from tests.unit_tests.canvas.fixtures import FakeResolver, ops, unavailable

pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)

URL = "/api/v1/canvas/100/definition"


@pytest.fixture
def canvas(
    session: Session, mocker: MockerFixture, widget_types: FakeResolver
) -> Iterator[Any]:
    from superset.canvas.definition import registry
    from superset.canvas.definition.schemas import empty_definition
    from superset.models.canvas import Canvas
    from superset.subjects.models import Subject

    # The test widget types, but widgets from the ``widgets`` table.
    registry.set_widget_resolver(None)
    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    editor = Subject(id=5, label="alice", type=1)
    canvas = Canvas(
        id=100,
        title="Exec overview",
        definition=json.dumps(empty_definition()),
        definition_version=1,
        revision=1,
        editors=[editor],
    )
    session.add(canvas)
    session.commit()
    mocker.patch("superset.canvas.filters.security_manager.is_admin", return_value=True)
    mocker.patch("superset.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.canvas.apply_ops.publish_realtime")
    yield canvas
    session.rollback()


def saved_widget(session: Session, widget_id: str) -> Any:
    from superset.widgets.models import Widget

    return session.query(Widget).filter(Widget.uuid == UUID(widget_id)).one()


@pytest.fixture
def draft_cache(mocker: MockerFixture) -> SimpleCache:
    """Keep draft state isolated while using the real widget database."""
    cache = SimpleCache()
    mocker.patch(
        "superset.commands.canvas.draft.cache_manager",
        SimpleNamespace(explore_form_data_cache=cache),
    )
    mocker.patch("superset.commands.canvas.draft.get_user_id", return_value=5)
    return cache


def apply_ops(base_revision: int, *operations: dict[str, Any]) -> Any:
    """Apply operations to the canvas, as a draft commit does."""
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand

    return ApplyCanvasOperationsCommand(100, base_revision, ops(*operations)).run()


def publish_elsewhere(canvas: Any) -> None:
    """Publish a change to ``canvas`` without a draft, as another writer would."""
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand

    ApplyCanvasOperationsCommand(
        canvas.id, canvas.revision, ops({"op": "add", "widgetType": "markdown"})
    ).run()


def draft_canceling_a_new_widget(canvas: Any, calls: str) -> Any:
    """A draft of ``canvas`` that adds a new chart and then removes it."""
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
    )

    add = {"op": "add", "id": "canceled", "widgetType": "chart"}
    remove = {"op": "remove", "id": "canceled"}
    draft = CreateCanvasDraftCommand(canvas.id).run()
    for batch in [[add, remove]] if calls == "batch" else [[add], [remove]]:
        draft, _ = ApplyCanvasDraftOperationsCommand(
            draft.token, draft.revision, ops(*batch)
        ).run()
    return draft


def commit_draft(client: Any, draft: Any) -> Any:
    """Commit ``draft`` at its current revision through the REST API."""
    return client.post(
        "/api/v1/canvas/draft/commit",
        json={"revision": draft.revision},
        headers={"X-Canvas-Draft": draft.token},
    )


def test_adding_a_chart_creates_a_widget_the_canvas_editors_edit(
    client: Any, full_api_access: None, canvas: Any, session: Session
) -> None:
    result = apply_ops(
        1,
        {
            "op": "add",
            "id": "sales",
            "widgetType": "chart",
            "name": "Sales",
            "props": {"metric": "sum"},
        },
        {"op": "add", "id": "notes", "widgetType": "markdown"},
    )

    nodes = json.loads(canvas.definition)["nodes"]
    widget_id = nodes["sales"]["widgetId"]
    widget = saved_widget(session, widget_id)
    assert (widget.widget_type, widget.name, widget.props) == (
        "chart",
        "Sales",
        {"metric": "sum"},
    )
    assert [subject.id for subject in widget.editors] == [5]
    # Text stays part of the canvas.
    assert nodes["notes"]["widgetType"] == "markdown"
    assert result.render_context["widgets"] == {
        widget_id: {
            "widgetType": "chart",
            "schemaVersion": 1,
            "name": "Sales",
            "props": {"metric": "sum"},
        }
    }

    definition = client.get(URL).json["result"]
    assert definition["widgets"][widget_id]["props"] == {"metric": "sum"}


def test_changing_a_placed_widget_saves_the_widget_not_the_canvas(
    client: Any, full_api_access: None, canvas: Any, session: Session
) -> None:
    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]

    apply_ops(2, {"op": "set_props", "id": "sales", "props": {"metric": "avg"}})

    widget = saved_widget(session, widget_id)
    assert widget.props == {"metric": "avg"}
    assert widget.revision == 2
    # The definition didn't change, but the feed still says what did, so a
    # client following it doesn't keep showing the old props.
    changes = client.get(f"{URL}/changes?since=2").json["result"]
    assert changes["revision"] == 3
    assert changes["changes"] == [
        {
            "revision": 3,
            "ops": [{"op": "set_props", "id": "sales", "widgetId": widget_id}],
        }
    ]


def test_renaming_a_placed_widget_saves_its_name(
    client: Any, full_api_access: None, canvas: Any, session: Session
) -> None:
    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]

    apply_ops(2, {"op": "rename", "id": "sales", "name": "Revenue"})

    assert saved_widget(session, widget_id).name == "Revenue"
    assert client.get(URL).json["result"]["titles"] == {"sales": "Revenue"}


def test_a_draft_commit_fails_if_a_widget_it_changed_was_saved_since(
    client: Any, full_api_access: None, canvas: Any, session: Session
) -> None:
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.commands.canvas.exceptions import DraftConflictError

    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    saved_widget(session, widget_id).props = {"metric": "orders"}
    saved_widget(session, widget_id).revision = 2
    session.commit()

    with pytest.raises(DraftConflictError) as excinfo:
        ApplyCanvasOperationsCommand(
            100,
            2,
            [],
            strict=True,
            widgets={widget_id: StoredWidget("chart", 1, "Chart", {}, revision=1)},
        ).run()

    assert excinfo.value.widgets == [widget_id]
    assert saved_widget(session, widget_id).props == {"metric": "orders"}


def test_a_widget_saved_since_with_the_drafts_content_is_no_conflict(
    client: Any, full_api_access: None, canvas: Any, session: Session
) -> None:
    """
    A draft stages a widget's props, and somebody saves the same props to the
    widget elsewhere, for example from an extension's own page. Writing the
    draft's copy would change nothing, so the commit goes ahead and leaves
    their save, and its revision, as it is.
    """
    from superset.commands.canvas.apply_ops import (
        ApplyCanvasOperationsCommand,
        saved_widget_rows,
    )

    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    # Saved twice since the draft's copy, the last time with its content.
    saved_widget(session, widget_id).props = {"metric": "revenue"}
    saved_widget(session, widget_id).revision = 3
    session.commit()
    copy = StoredWidget("chart", 1, "Chart", {"metric": "revenue"}, revision=1)

    assert saved_widget_rows({widget_id: copy})[1] == []
    ApplyCanvasOperationsCommand(
        100, 2, [], strict=True, widgets={widget_id: copy}
    ).run()

    # Not written back at the copy's revision + 1, which would set the
    # revision back to 2 and hide the last save from a copy taken at 2.
    widget = saved_widget(session, widget_id)
    assert (widget.props, widget.revision) == ({"metric": "revenue"}, 3)


def test_a_widget_saved_during_a_commit_is_a_widget_conflict(
    canvas: Any, session: Session, mocker: MockerFixture
) -> None:
    from superset.commands.canvas import apply_ops as module
    from superset.commands.canvas.exceptions import DraftConflictError
    from superset.widgets.models import Widget

    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    widget_changes = module._widget_changes

    def save_in_between(*args: Any) -> Any:
        # Another save lands after the revision check, before the UPDATE.
        session.query(Widget).filter(Widget.uuid == UUID(widget_id)).update(
            {"revision": 2}, synchronize_session=False
        )
        return widget_changes(*args)

    mocker.patch.object(module, "_widget_changes", side_effect=save_in_between)

    with pytest.raises(DraftConflictError) as excinfo:
        module.ApplyCanvasOperationsCommand(
            100,
            2,
            [],
            strict=True,
            widgets={
                widget_id: StoredWidget(
                    "chart", 1, "Chart", {"metric": "revenue"}, revision=1
                )
            },
        ).run()

    assert excinfo.value.widgets == [widget_id]


@pytest.mark.parametrize(
    ("widget_type", "props", "path"),
    [
        ("chart", {"bogus": 1}, "/props/bogus"),
        ("uninstalled", {}, "/widgetType"),
    ],
)
def test_a_draft_commit_checks_the_widgets_it_saves(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    widget_type: str,
    props: dict[str, Any],
    path: str,
) -> None:
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.commands.canvas.exceptions import DefinitionInvalidError

    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]

    # A commit replays none of the operations that changed a widget's props,
    # and the widget's type may have changed or gone since the draft wrote it.
    with pytest.raises(DefinitionInvalidError) as excinfo:
        ApplyCanvasOperationsCommand(
            100,
            2,
            [],
            strict=True,
            widgets={
                widget_id: StoredWidget(widget_type, 1, "Chart", props, revision=1)
            },
        ).run()

    assert [issue.path for issue in excinfo.value.issues] == [
        f"/widgets/{widget_id}{path}"
    ]
    assert saved_widget(session, widget_id).props == {}
    assert canvas.revision == 2


def test_a_stale_widget_is_a_conflict_before_its_type_checks_it(
    canvas: Any, session: Session
) -> None:
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.commands.canvas.exceptions import DraftConflictError

    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    saved_widget(session, widget_id).props = {"metric": "orders"}
    saved_widget(session, widget_id).revision = 2
    session.commit()

    # The stale copy's type is gone too; the fix is a fresh draft, so 409.
    with pytest.raises(DraftConflictError) as excinfo:
        ApplyCanvasOperationsCommand(
            100,
            2,
            [],
            strict=True,
            widgets={
                widget_id: StoredWidget("uninstalled", 1, "Chart", {}, revision=1)
            },
        ).run()

    assert excinfo.value.widgets == [widget_id]


def test_a_draft_commit_saves_props_at_their_types_current_version(
    canvas: Any, session: Session
) -> None:
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.widgets.registry import registry as widget_registry
    from tests.unit_tests.canvas.fixtures import _widget, ChartProps

    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    # The chart type moved on to version 2 since the draft wrote the props.
    chart_v2 = _widget(
        "chart",
        controls=ChartProps,
        schema_version=2,
        migrators={1: lambda props: {**props, "metric": "revenue"}},
    )

    with patch.dict(widget_registry, {"chart": chart_v2}):
        ApplyCanvasOperationsCommand(
            100,
            2,
            [],
            strict=True,
            widgets={widget_id: StoredWidget("chart", 1, "Chart", {}, revision=1)},
        ).run()

    widget = saved_widget(session, widget_id)
    assert (widget.schema_version, widget.props) == (2, {"metric": "revenue"})


def test_a_draft_commit_doesnt_ask_again_for_the_datasets_its_widgets_bind(
    canvas: Any, session: Session, mocker: MockerFixture
) -> None:
    """
    Access to a binding is checked when the binding changes: someone retitling
    a widget another editor bound doesn't need to read its dataset.
    """
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.widgets.registry import registry as widget_registry
    from tests.unit_tests.canvas.ops_test import _bound_widget_types

    unreadable = mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    bound = {"dataBinding": {"datasetId": 9}}
    # A context manager, so the swap is undone before the fixture's own one.
    with patch.dict(widget_registry, _bound_widget_types()):
        apply_ops(
            1, {"op": "add", "id": "sales", "widgetType": "bound", "props": bound}
        )
        widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
        # From here on, the committer can read no dataset at all.
        unreadable.side_effect = lambda ids: set(ids)

        ApplyCanvasOperationsCommand(
            100,
            2,
            [],
            strict=True,
            widgets={widget_id: StoredWidget("bound", 1, "Renamed", bound, revision=1)},
        ).run()

    assert saved_widget(session, widget_id).name == "Renamed"
    assert canvas.revision == 3


def test_publishing_a_draft_resolves_layout_once_per_request(
    canvas: Any, session: Session
) -> None:
    """
    The real command, so the branch that replays a draft batch by batch is
    the one under test.

    Replaying the whole log with a single resolve reaches a different layout
    from the one the draft showed: drag a widget over another and back, and
    the one that was pushed aside returns to where it started instead of
    staying put. Driving ``apply_batches`` directly would not notice, since
    nothing would check that the command actually chooses it.
    """
    from superset.canvas.definition.render import render_context
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.commands.canvas.draft import OPERATIONS

    def place(node_id: str, row: int) -> dict[str, Any]:
        return {
            "op": "place",
            "id": node_id,
            "layout": {"col": 1, "row": row, "colSpan": 24, "rowSpan": 2},
        }

    # Two full-width widgets, two rows each, stacked at rows 1 and 3. Written
    # through the command: a published canvas no longer takes operations over
    # REST, so the draft is the only way in.
    ApplyCanvasOperationsCommand(
        canvas.id,
        canvas.revision,
        ops(
            *(
                {
                    "op": "add",
                    "id": node_id,
                    "widgetType": "chart",
                    "layout": {"col": 1, "row": row, "colSpan": 24, "rowSpan": 2},
                }
                for node_id, row in (("a", 1), ("b", 3))
            )
        ),
    ).run()
    session.refresh(canvas)
    revision = canvas.revision

    # Two requests, as a draft records them: 'a' dropped onto 'b', then back.
    batches = [
        OPERATIONS.validate_python([place("a", 3)]),
        OPERATIONS.validate_python([place("a", 1)]),
    ]
    ApplyCanvasOperationsCommand(
        canvas.id,
        revision,
        [op for batch in batches for op in batch],
        strict=True,
        batches=batches,
    ).run()

    session.refresh(canvas)
    placements = render_context(json.loads(canvas.definition))["placements"]
    rows = {node: rect["row"] for node, rect in placements.items()}

    # What the draft showed: 'b' was pushed aside and stayed there. Resolving
    # the whole log at once would put it back at row 3.
    assert rows == {"a": 1, "b": 5}


def test_a_type_unavailable_after_a_draft_added_it_stops_the_commit(
    canvas: Any, session: Session, draft_cache: SimpleCache
) -> None:
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
        load_draft,
    )
    from superset.commands.canvas.exceptions import DefinitionInvalidError
    from superset.widgets.models import Widget

    draft = CreateCanvasDraftCommand(canvas.id).run()
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops({"op": "add", "id": "sales", "widgetType": "chart"})
    ).run()

    # Publishing the draft adds the type to the canvas, as an add would.
    with unavailable("chart"), pytest.raises(DefinitionInvalidError) as excinfo:
        CommitCanvasDraftCommand(draft.token, draft.revision).run()

    assert [issue.message for issue in excinfo.value.issues] == [
        "this widget's type is unavailable here"
    ]
    assert canvas.revision == 1
    assert session.query(Widget).count() == 0
    # The draft is kept, so its author can remove the placement and publish.
    assert load_draft(draft.token).revision == draft.revision


@pytest.mark.parametrize(
    "scenario",
    ["separate", "batch", "parent", "sibling", "shared_placement", "readded"],
)
def test_commit_after_removing_a_new_widget(
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    mocker: MockerFixture,
    scenario: str,
) -> None:
    """Canceled draft widgets never prevent commit or leave orphan rows."""
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
        draft_payload,
        load_draft,
    )
    from superset.commands.canvas.exceptions import CanvasDraftNotFoundError
    from superset.widgets.models import Widget

    # ``draft_payload`` reports the route-level write permission, which has no
    # answer outside a request; this test is about pruning, not permissions.
    mocker.patch(
        "superset.commands.canvas.draft.security_manager.can_access",
        return_value=True,
    )
    draft = CreateCanvasDraftCommand(canvas.id).run()
    initial: list[dict[str, Any]] = []
    if scenario == "parent":
        initial.append({"op": "add", "id": "group", "widgetType": "group"})
    initial.append(
        {
            "op": "add",
            "id": "canceled",
            "widgetType": "chart",
            "parent": "group" if scenario == "parent" else "root",
        }
    )
    if scenario == "sibling":
        initial.append({"op": "add", "id": "kept", "widgetType": "chart"})
    removal = {"op": "remove", "id": "group" if scenario == "parent" else "canceled"}
    if scenario == "batch":
        initial.append(removal)
    draft, _ = ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(*initial)).run()
    if scenario in {"shared_placement", "readded"}:
        widget_id = draft.definition["nodes"]["canceled"]["widgetId"]
        placements = [{"op": "add", "id": "kept", "widgetId": widget_id}]
        if scenario == "readded":
            placements.insert(0, removal)
        draft, _ = ApplyCanvasDraftOperationsCommand(
            draft.token,
            draft.revision,
            ops(*placements),
        ).run()
    if scenario not in {"batch", "readded"}:
        draft, _ = ApplyCanvasDraftOperationsCommand(
            draft.token, draft.revision, ops(removal)
        ).run()
    expected = draft.definition
    visible_widget_ids = {
        node["widgetId"] for node in expected["nodes"].values() if "widgetId" in node
    }

    assert session.query(Widget).count() == 0
    assert set(draft_payload(draft)["widgets"]) == visible_widget_ids
    CommitCanvasDraftCommand(draft.token, draft.revision).run()

    assert json.loads(canvas.definition) == expected
    widgets = session.query(Widget).all()
    assert len(widgets) == len(visible_widget_ids)
    if widgets:
        assert str(widgets[0].uuid) == expected["nodes"]["kept"]["widgetId"]
    with pytest.raises(CanvasDraftNotFoundError):
        load_draft(draft.token)


@pytest.mark.parametrize("calls", ["batch", "separate"])
def test_committing_a_canceled_new_widget_publishes_a_revision(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    mocker: MockerFixture,
    calls: str,
) -> None:
    """
    Changes that cancel out do not make an empty draft: it keeps both
    operations, and the canceled widget so they replay. Committing writes them
    as publishing the same batch without a draft does, leaving the definition
    as it was: the revision increments, viewers are notified, and the
    operation log records the ``add`` of a widget that is never saved, then
    its ``remove``. Closing such a draft without a write, as an empty draft
    closes, would be a change of behavior.
    """
    from superset.commands.canvas.draft import load_draft
    from superset.commands.canvas.exceptions import CanvasDraftNotFoundError
    from superset.widgets.models import Widget

    definition = json.loads(canvas.definition)
    draft = draft_canceling_a_new_widget(canvas, calls)
    widget_id = draft.ops[0][0]["widgetId"]
    # Nothing is left to publish, but the draft is not empty.
    assert draft.definition == definition
    assert [op["op"] for group in draft.ops for op in group] == ["add", "remove"]
    assert set(draft.widgets) == {widget_id}
    publish = mocker.patch("superset.commands.canvas.apply_ops.publish_realtime")

    response = commit_draft(client, draft)

    assert response.status_code == 200
    assert response.json["result"] == {"canvasId": canvas.id, "revision": 2}
    assert canvas.revision == 2
    assert json.loads(canvas.definition) == definition
    assert session.query(Widget).count() == 0
    with pytest.raises(CanvasDraftNotFoundError):
        load_draft(draft.token)
    assert [call.kwargs["payload"] for call in publish.call_args_list] == [
        {"entity_type": "canvas", "id": canvas.id}
    ]
    assert client.get(f"{URL}/changes?since=1").json["result"] == {
        "revision": 2,
        "changes": [
            {"revision": 2, "ops": [op for group in draft.ops for op in group]}
        ],
    }


@pytest.mark.parametrize("calls", ["batch", "separate"])
def test_committing_a_canceled_new_widget_conflicts_where_an_empty_draft_closes(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    mocker: MockerFixture,
    calls: str,
) -> None:
    """
    Once the canvas changes after the fork, committing changes that cancel out
    is rejected as a canvas conflict and publishes nothing, while an empty
    draft forked at the same revision closes successfully.
    """
    from superset.commands.canvas.draft import (
        _open_key,
        CreateCanvasDraftCommand,
        load_draft,
    )
    from superset.commands.canvas.exceptions import CanvasDraftNotFoundError
    from superset.widgets.models import Widget

    canceled = draft_canceling_a_new_widget(canvas, calls)
    # Forgotten as the open draft, so the next one starts fresh beside it.
    assert canceled.owner_id is not None
    draft_cache.delete(_open_key(canceled.owner_id, canvas.id))
    empty = CreateCanvasDraftCommand(canvas.id).run()
    publish_elsewhere(canvas)
    assert (canceled.base_revision, empty.base_revision, canvas.revision) == (1, 1, 2)
    published = (canvas.revision, canvas.definition)
    publish = mocker.patch("superset.commands.canvas.apply_ops.publish_realtime")

    rejected = commit_draft(client, canceled)
    closed = commit_draft(client, empty)

    assert rejected.status_code == 409
    assert rejected.json["error_type"] == "CanvasRevisionConflict"
    assert rejected.json["canvasChanged"] is True
    assert rejected.json["revision"] == 2
    assert closed.status_code == 200
    assert closed.json["result"] == {"canvasId": canvas.id, "revision": 2}
    assert (canvas.revision, canvas.definition) == published
    assert session.query(Widget).count() == 0
    publish.assert_not_called()
    assert load_draft(canceled.token).to_value() == canceled.to_value()
    with pytest.raises(CanvasDraftNotFoundError):
        load_draft(empty.token)


@pytest.mark.parametrize(
    ("external_publishes", "published_revision"), [(0, 1), (1, 2), (3, 4)]
)
def test_empty_draft_commit_reports_the_observed_published_revision(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    mocker: MockerFixture,
    external_publishes: int,
    published_revision: int,
) -> None:
    """
    Closing an empty draft reports published state without changing it.

    The draft forks at revision 1, with draft revision 0. Writes published
    after the fork make the observed revision differ from ``base_revision``,
    and three of them from ``base_revision + 1`` as well; they also change
    the definition, which the close must keep as published.
    """
    from superset.commands.canvas.draft import CreateCanvasDraftCommand, load_draft
    from superset.commands.canvas.exceptions import CanvasDraftNotFoundError
    from superset.widgets.models import Widget

    draft = CreateCanvasDraftCommand(canvas.id).run()
    for _ in range(external_publishes):
        publish_elsewhere(canvas)
    definition = canvas.definition
    assert (draft.base_revision, draft.revision) == (1, 0)
    assert canvas.revision == published_revision
    publish = mocker.patch("superset.commands.canvas.apply_ops.publish_realtime")

    response = commit_draft(client, draft)

    assert response.status_code == 200
    assert response.json["result"] == {
        "canvasId": canvas.id,
        "revision": published_revision,
    }
    assert canvas.revision == published_revision
    assert canvas.definition == definition
    assert session.query(Widget).count() == 0
    publish.assert_not_called()
    with pytest.raises(CanvasDraftNotFoundError):
        load_draft(draft.token)


@pytest.mark.parametrize("reset", ["scope", "settings"])
def test_nullable_resets_survive_draft_replay(
    canvas: Any, session: Session, draft_cache: SimpleCache, reset: str
) -> None:
    """Explicit reset values remain valid when the draft is committed."""
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
    )

    draft = CreateCanvasDraftCommand(canvas.id).run()
    operations: list[dict[str, Any]]
    if reset == "scope":
        operations = [
            {"op": "add", "id": "filter", "widgetType": "filter"},
            {
                "op": "set_scope",
                "id": "filter",
                "kind": "filter",
                "scope": {"mode": "global"},
            },
            {"op": "set_scope", "id": "filter", "kind": "filter", "scope": None},
        ]
    else:
        operations = [
            {"op": "set_settings", "key": "display", "value": {"showTimestamps": True}},
            {"op": "set_settings", "key": "display", "value": None},
        ]
    draft, _ = ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(*operations)).run()
    expected = draft.definition

    CommitCanvasDraftCommand(draft.token, draft.revision).run()

    assert json.loads(canvas.definition) == expected


@pytest.mark.parametrize("conflict", ["widget", "canvas", "draft"])
def test_commit_conflicts_preserve_the_draft_and_all_published_widgets(
    canvas: Any, session: Session, draft_cache: SimpleCache, conflict: str
) -> None:
    """Conflicts retain their provenance and roll back earlier widget writes."""
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
        load_draft,
    )
    from superset.commands.canvas.exceptions import DraftConflictError
    from superset.widgets.models import Widget

    ApplyCanvasOperationsCommand(
        canvas.id,
        canvas.revision,
        ops(
            {"op": "add", "id": "first", "widgetType": "chart"},
            {"op": "add", "id": "conflicted", "widgetType": "chart"},
        ),
    ).run()
    draft = CreateCanvasDraftCommand(canvas.id).run()
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token,
        draft.revision,
        ops(
            {"op": "add", "id": "new", "widgetType": "chart"},
            {"op": "set_props", "id": "first", "props": {"metric": "avg"}},
            {"op": "set_props", "id": "conflicted", "props": {"metric": "sum"}},
        ),
    ).run()
    conflicted_id = draft.definition["nodes"]["conflicted"]["widgetId"]
    edited = saved_widget(session, conflicted_id)
    edited.revision += 1
    edited.props = {"metric": "external"}
    if conflict != "widget":
        canvas.revision += 1
    session.commit()
    published_revision = canvas.revision
    published_definition = canvas.definition
    published_widgets = {
        str(widget.uuid): (widget.props, widget.revision)
        for widget in session.query(Widget).all()
    }
    submitted_revision = 0 if conflict == "draft" else draft.revision

    with pytest.raises(DraftConflictError) as excinfo:
        CommitCanvasDraftCommand(draft.token, submitted_revision).run()

    error = excinfo.value
    assert error.draft_revision == draft.revision
    if conflict == "draft":
        assert error.recovery_type == "DraftRevisionConflict"
        assert error.revision == draft.revision
        assert error.current_canvas_revision is None
    else:
        assert error.recovery_type == (
            "CanvasRevisionConflict"
            if conflict == "canvas"
            else "WidgetRevisionConflict"
        )
        assert error.revision == published_revision
        assert error.current_canvas_revision == published_revision
    assert error.canvas_changed is (conflict == "canvas")
    assert error.widgets == ([conflicted_id] if conflict == "widget" else [])
    session.expire_all()
    assert canvas.revision == published_revision
    assert canvas.definition == published_definition
    assert {
        str(widget.uuid): (widget.props, widget.revision)
        for widget in session.query(Widget).all()
    } == published_widgets
    assert load_draft(draft.token).to_value() == draft.to_value()


@pytest.mark.parametrize("draft_write", [True, False])
def test_invalid_middle_operation_leaves_no_draft_or_published_changes(
    canvas: Any, session: Session, draft_cache: SimpleCache, draft_write: bool
) -> None:
    """A valid creation before a bad operation leaves no partial changes."""
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
        load_draft,
    )
    from superset.commands.canvas.exceptions import DefinitionInvalidError
    from superset.widgets.models import Widget

    draft = CreateCanvasDraftCommand(canvas.id).run()
    definition, revision = canvas.definition, canvas.revision
    operations = ops(
        {"op": "add", "id": "first", "widgetType": "chart"},
        {"op": "remove", "id": "missing"},
        {"op": "add", "id": "last", "widgetType": "chart"},
    )
    command = (
        ApplyCanvasDraftOperationsCommand(draft.token, 0, operations)
        if draft_write
        else ApplyCanvasOperationsCommand(canvas.id, revision, operations)
    )

    with pytest.raises(DefinitionInvalidError) as excinfo:
        command.run()

    assert excinfo.value.operation_index == 1
    assert excinfo.value.issues[0].path == "/ops/1"
    assert session.query(Widget).count() == 0
    assert (canvas.definition, canvas.revision) == (definition, revision)
    assert load_draft(draft.token).to_value() == draft.to_value()


def test_removing_a_saved_widget_placement_preserves_its_deliberate_edit(
    canvas: Any, session: Session, draft_cache: SimpleCache
) -> None:
    """Pruning canceled creations never deletes or drops edits to saved widgets."""
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
    )
    from superset.widgets.models import Widget

    ApplyCanvasOperationsCommand(
        canvas.id,
        canvas.revision,
        ops({"op": "add", "id": "shared", "widgetType": "chart"}),
    ).run()
    widget_id = json.loads(canvas.definition)["nodes"]["shared"]["widgetId"]
    draft = CreateCanvasDraftCommand(canvas.id).run()
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token,
        draft.revision,
        ops(
            {"op": "set_props", "id": "shared", "props": {"metric": "avg"}},
            {"op": "remove", "id": "shared"},
        ),
    ).run()

    CommitCanvasDraftCommand(draft.token, draft.revision).run()

    assert json.loads(canvas.definition)["nodes"] == {}
    assert session.query(Widget).count() == 1
    widget = saved_widget(session, widget_id)
    assert widget.props == {"metric": "avg"}
    assert widget.revision == 2


def test_a_committed_draft_that_only_changes_widgets_still_feeds_the_change(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
) -> None:
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
    )

    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    draft = CreateCanvasDraftCommand(canvas.id).run()
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token,
        draft.revision,
        ops(
            {"op": "set_props", "id": "sales", "props": {"metric": "avg"}},
            {"op": "rename", "id": "sales", "name": "Revenue"},
        ),
    ).run()

    assert commit_draft(client, draft).status_code == 200

    changes = client.get(f"{URL}/changes?since=2").json["result"]
    assert changes["changes"] == [
        {
            "revision": 3,
            "ops": [
                {"op": "set_props", "id": "sales", "widgetId": widget_id},
                {"op": "rename", "id": "sales", "widgetId": widget_id},
            ],
        }
    ]


def test_the_changes_feed_carries_no_inline_content(
    client: Any, full_api_access: None, canvas: Any
) -> None:
    apply_ops(
        1,
        {
            "op": "add",
            "id": "notes",
            "widgetType": "markdown",
            "props": {"title": "secret"},
        },
    )
    apply_ops(2, {"op": "set_props", "id": "notes", "props": {"title": "other"}})
    apply_ops(3, {"op": "remove", "id": "notes"})

    changes = client.get(f"{URL}/changes?since=1").json["result"]["changes"]

    assert [op["op"] for change in changes for op in change["ops"]] == [
        "add",
        "set_props",
        "remove",
    ]
    assert not any("props" in op for change in changes for op in change["ops"])


def test_the_changes_feed_stops_at_the_revision_it_reports(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    from superset.daos.canvas import CanvasDAO

    apply_ops(1, {"op": "add", "id": "a", "widgetType": "markdown"})
    ops_since = CanvasDAO.ops_since

    def commit_in_between(canvas_id: int, revision: int, until: Any = None) -> Any:
        # Another write lands after the revision was read.
        apply_ops(2, {"op": "add", "id": "b", "widgetType": "markdown"})
        return ops_since(canvas_id, revision, until)

    mocker.patch.object(CanvasDAO, "ops_since", side_effect=commit_in_between)

    changes = client.get(f"{URL}/changes?since=1").json["result"]

    assert changes["revision"] == 2
    assert [change["revision"] for change in changes["changes"]] == [2]


def test_an_externally_managed_canvas_refuses_operations_and_updates(
    canvas: Any, session: Session, draft_cache: SimpleCache
) -> None:
    from superset.commands.canvas.draft import CreateCanvasDraftCommand
    from superset.commands.canvas.exceptions import CanvasForbiddenError
    from superset.commands.canvas.update import UpdateCanvasCommand

    canvas.is_managed_externally = True
    session.commit()

    with pytest.raises(CanvasForbiddenError):
        apply_ops(1, {"op": "add", "id": "a", "widgetType": "markdown"})
    with pytest.raises(CanvasForbiddenError):
        UpdateCanvasCommand(canvas.id, {"title": "Renamed"}).run()
    with pytest.raises(CanvasForbiddenError):
        CreateCanvasDraftCommand(canvas.id).run()
    session.refresh(canvas)
    assert (canvas.revision, canvas.title) == (1, "Exec overview")


def test_operations_on_a_canvas_deleted_before_the_lock_are_not_found(
    canvas: Any, mocker: MockerFixture
) -> None:
    from sqlalchemy.exc import NoResultFound

    from superset.commands.canvas.exceptions import CanvasNotFoundError
    from superset.daos.canvas import CanvasDAO

    mocker.patch.object(CanvasDAO, "lock", side_effect=NoResultFound())

    with pytest.raises(CanvasNotFoundError):
        apply_ops(1, {"op": "add", "id": "a", "widgetType": "markdown"})


def test_concurrent_draft_writes_lose_nothing(
    canvas: Any, draft_cache: SimpleCache
) -> None:
    from superset.commands.canvas.draft import (
        _cache_key,
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
        load_draft,
    )
    from superset.commands.canvas.exceptions import DraftConflictError

    draft = CreateCanvasDraftCommand(canvas.id).run()
    # Another write to the same draft is in progress.
    draft_cache.add(f"{_cache_key(draft.token)}:lock", "other", timeout=30)

    with pytest.raises(DraftConflictError) as excinfo:
        ApplyCanvasDraftOperationsCommand(
            draft.token, 0, ops({"op": "add", "id": "a", "widgetType": "markdown"})
        ).run()
    assert excinfo.value.draft_revision == 0
    assert load_draft(draft.token).revision == 0

    draft_cache.delete(f"{_cache_key(draft.token)}:lock")
    written, _ = ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops({"op": "add", "id": "a", "widgetType": "markdown"})
    ).run()
    assert written.revision == 1
    # Released after the write, so the next one goes through.
    assert draft_cache.get(f"{_cache_key(draft.token)}:lock") is None


def test_a_second_tab_resumes_the_draft_and_a_stale_one_is_rebased_not_lost(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
) -> None:
    """Edit opened twice is one draft; a commit refused for a moved canvas
    is rebased and published with the draft's changes, its widget included."""
    from superset.widgets.models import Widget

    first = client.post("/api/v1/canvas/100/draft")
    assert first.status_code == 201
    token = first.json["result"]["token"]
    headers = {"X-Canvas-Draft": token}
    written = client.patch(
        "/api/v1/canvas/draft",
        json={
            "revision": 0,
            "ops": [{"op": "add", "id": "sales", "widgetType": "chart"}],
        },
        headers=headers,
    )
    assert written.status_code == 200

    second = client.post("/api/v1/canvas/100/draft")
    assert second.status_code == 200
    assert second.json["result"]["token"] == token
    assert second.json["result"]["resumed"] is True
    assert second.json["result"]["empty"] is False

    publish_elsewhere(canvas)
    refused = client.post(
        "/api/v1/canvas/draft/commit", json={"revision": 1}, headers=headers
    )
    assert refused.status_code == 409
    assert refused.json["canvasChanged"] is True

    rebased = client.post(
        "/api/v1/canvas/draft/rebase", json={"revision": 1}, headers=headers
    )
    assert rebased.status_code == 200
    result = rebased.json["result"]
    assert (result["baseRevision"], result["revision"]) == (2, 2)
    assert result["dropped"] == []
    assert "sales" in result["definition"]["nodes"]

    published = client.post(
        "/api/v1/canvas/draft/commit", json={"revision": 2}, headers=headers
    )
    assert published.status_code == 200
    assert published.json["result"]["revision"] == 3
    assert "sales" in json.loads(canvas.definition)["nodes"]
    assert session.query(Widget).count() == 1


@pytest.mark.parametrize("recover", ["rebase", "resume"])
def test_a_widget_only_conflict_is_rebased_and_then_commits(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    recover: str,
) -> None:
    """A widget saved elsewhere leaves the canvas revision alone; rebasing,
    or resuming the draft as MCP does, still reads their widget so the next
    commit publishes the rest of the draft instead of refusing again."""
    from superset.commands.canvas.draft import CreateCanvasDraftCommand

    apply_ops(
        1,
        {"op": "add", "id": "sales", "widgetType": "chart"},
        {"op": "add", "id": "notes", "widgetType": "markdown"},
    )
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    token = client.post("/api/v1/canvas/100/draft").json["result"]["token"]
    headers = {"X-Canvas-Draft": token}
    for revision, op in enumerate(
        [
            {"op": "set_props", "id": "sales", "props": {"metric": "avg"}},
            {
                "op": "place",
                "id": "notes",
                "layout": {"col": 13, "row": 1, "colSpan": 12, "rowSpan": 2},
            },
        ]
    ):
        written = client.patch(
            "/api/v1/canvas/draft",
            json={"revision": revision, "ops": [op]},
            headers=headers,
        )
        assert written.status_code == 200

    theirs = saved_widget(session, widget_id)
    theirs.revision += 1
    theirs.props = {"metric": "theirs"}
    session.commit()
    canvas_revision = canvas.revision

    refused = client.post(
        "/api/v1/canvas/draft/commit", json={"revision": 2}, headers=headers
    )
    assert refused.status_code == 409
    assert refused.json["canvasChanged"] is False

    if recover == "rebase":
        rebased = client.post(
            "/api/v1/canvas/draft/rebase", json={"revision": 2}, headers=headers
        )
        assert rebased.status_code == 200
        result = rebased.json["result"]
        revision, dropped, unchecked = (
            result["revision"],
            result["dropped"],
            result["unchecked"],
        )
    else:
        draft = CreateCanvasDraftCommand(100).run()
        assert draft.token == token
        revision, dropped, unchecked = draft.revision, draft.dropped, draft.unchecked
    assert revision == 3
    assert [entry["op"] for entry in dropped] == ["edit"]
    assert unchecked is False

    published = client.post(
        "/api/v1/canvas/draft/commit", json={"revision": revision}, headers=headers
    )
    assert published.status_code == 200
    assert canvas.revision == canvas_revision + 1
    assert saved_widget(session, widget_id).props == {"metric": "theirs"}
    assert json.loads(canvas.definition)["nodes"]["notes"]["layout"]["col"] == 13


def stage_metric(client: Any, token: str, revision: int, metric: str) -> Any:
    """Stage ``metric`` on the ``sales`` widget in the draft ``token``."""
    return client.patch(
        "/api/v1/canvas/draft",
        json={
            "revision": revision,
            "ops": [{"op": "set_props", "id": "sales", "props": {"metric": metric}}],
        },
        headers={"X-Canvas-Draft": token},
    )


def save_elsewhere(session: Session, widget_id: str, metric: str) -> None:
    """Save ``metric`` to the widget without the draft, as another writer would."""
    theirs = saved_widget(session, widget_id)
    theirs.revision += 1
    theirs.props = {"metric": metric}
    session.commit()


@pytest.mark.parametrize("resume", [False, True])
def test_an_edit_on_top_of_a_save_of_the_drafts_content_commits(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    resume: bool,
) -> None:
    """
    Somebody saves the props a draft staged, and the editor then changes that
    widget again, with or without resuming the draft first. Their save holds
    what the draft had, so the new edit is based on it and commits, rather
    than being dropped as changed elsewhere.
    """
    from superset.commands.canvas.draft import CreateCanvasDraftCommand

    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    token = client.post("/api/v1/canvas/100/draft").json["result"]["token"]
    assert stage_metric(client, token, 0, "avg").status_code == 200
    save_elsewhere(session, widget_id, "avg")
    revision = CreateCanvasDraftCommand(100).run().revision if resume else 1

    assert stage_metric(client, token, revision, "max").status_code == 200
    published = client.post(
        "/api/v1/canvas/draft/commit",
        json={"revision": revision + 1},
        headers={"X-Canvas-Draft": token},
    )

    assert published.status_code == 200
    assert saved_widget(session, widget_id).props == {"metric": "max"}


def test_a_draft_whose_edits_were_all_saved_elsewhere_publishes_nothing(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
) -> None:
    apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})
    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    token = client.post("/api/v1/canvas/100/draft").json["result"]["token"]
    assert stage_metric(client, token, 0, "avg").status_code == 200
    save_elsewhere(session, widget_id, "avg")
    canvas_revision = canvas.revision

    published = client.post(
        "/api/v1/canvas/draft/commit",
        json={"revision": 1},
        headers={"X-Canvas-Draft": token},
    )

    assert published.status_code == 200
    assert canvas.revision == canvas_revision
    assert saved_widget(session, widget_id).revision == 2


@pytest.mark.parametrize("widget_type", ["echarts", "markdown"])
def test_legacy_formats_survive_rename_unrelated_edits_and_draft_publish(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    mocker: MockerFixture,
    widget_type: str,
) -> None:
    """REST and Canvas rename/publish preserve unchanged legacy format properties."""
    from copy import deepcopy

    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
    )
    from superset.commands.canvas.exceptions import DefinitionInvalidError
    from superset.widgets.builtin import Echarts, Markdown
    from superset.widgets.models import Widget
    from superset.widgets.registry import registry

    with patch.dict(registry, {"echarts": Echarts, "markdown": Markdown}):
        mocker.patch(
            "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
        )
        props: dict[str, Any] = (
            {
                "dataBinding": {"datasetId": 1, "metrics": []},
                "echartsOptions": {
                    "series": [
                        {
                            "label": {
                                "formatter": {"$template": "{{formatDate value 'DD'}}"}
                            }
                        }
                    ]
                },
                "chrome": {"tooltipTemplate": '{{formatDate value "MMM YYYY"}}'},
            }
            if widget_type == "echarts"
            else {
                "dataBinding": {"datasetId": 1, "metrics": []},
                "content": "{{amount|,$,.2s}}",
            }
        )
        widget = Widget(
            widget_type=widget_type,
            name="Legacy",
            props=deepcopy(props),
            schema_version=registry[widget_type].schema_version,
            editors=list(canvas.editors),
        )
        session.add(widget)
        session.commit()
        widget_id = str(widget.uuid)
        definition = json.loads(canvas.definition)
        definition["root"]["children"] = ["legacy"]
        definition["nodes"]["legacy"] = {"widgetId": widget_id, "layout": {}}
        canvas.definition = json.dumps(definition)
        session.commit()

        response = client.put(
            f"/api/v1/widget/{widget_id}", json={"name": "REST rename"}
        )
        assert response.status_code == 200
        apply_ops(
            canvas.revision, {"op": "rename", "id": "legacy", "name": "Canvas rename"}
        )
        assert widget.name == "Canvas rename"
        apply_ops(
            canvas.revision, {"op": "place", "id": "legacy", "layout": {"colSpan": 6}}
        )
        unrelated = deepcopy(props)
        if widget_type == "echarts":
            unrelated["chrome"]["titleText"] = "Changed title"
        else:
            unrelated["dataBinding"]["rowLimit"] = 5
        apply_ops(
            canvas.revision, {"op": "set_props", "id": "legacy", "props": unrelated}
        )
        assert widget.props == unrelated

        draft = CreateCanvasDraftCommand(canvas.id).run()
        draft, _ = ApplyCanvasDraftOperationsCommand(
            draft.token,
            draft.revision,
            ops({"op": "rename", "id": "legacy", "name": "Published rename"}),
        ).run()
        # A persisted draft can contain formats accepted by an older validator.
        from dataclasses import replace

        from superset.commands.canvas.draft import _save

        draft_props = deepcopy(unrelated)
        if widget_type == "echarts":
            draft_props["chrome"]["tooltipTemplate"] = '{{formatDate value "%F"}}'
        else:
            draft_props["content"] += " saved draft"
        draft.widgets[widget_id] = replace(draft.widgets[widget_id], props=draft_props)
        _save(draft)
        CommitCanvasDraftCommand(draft.token, draft.revision).run()
        assert widget.name == "Published rename"
        assert widget.props == draft_props

        changed = deepcopy(unrelated)
        if widget_type == "echarts":
            changed["chrome"]["tooltipTemplate"] = '{{formatDate value "%D"}}'
        else:
            changed["content"] += " changed"
        with pytest.raises(DefinitionInvalidError):
            apply_ops(
                canvas.revision, {"op": "set_props", "id": "legacy", "props": changed}
            )
        fixed = deepcopy(changed)
        if widget_type == "echarts":
            fixed["chrome"]["tooltipTemplate"] = '{{formatDate value "%b %Y"}}'
        else:
            fixed["content"] = "{{amount|,.2f}}"
        apply_ops(canvas.revision, {"op": "set_props", "id": "legacy", "props": fixed})
        assert widget.props == fixed


@pytest.mark.parametrize("version", [1, 2, 3])
def test_draft_commit_preserves_saved_metric_compatibility(
    version: int,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Actual draft replacement and commit persist the old display pin."""
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
    )
    from superset.widgets.builtin import MetricTile
    from superset.widgets.registry import registry as widget_registry

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    props = {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
    with patch.dict(widget_registry, {"metric-tile": MetricTile}):
        apply_ops(
            1, {"op": "add", "id": "sales", "widgetType": "metric-tile", "props": props}
        )
        widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
        widget = saved_widget(session, widget_id)
        assert "inheritMetricFormats" not in widget.props
        widget.schema_version = version
        widget.props = {
            **props,
            **({"inheritMetricFormats": False} if version == 3 else {}),
        }
        session.commit()
        draft = CreateCanvasDraftCommand(canvas.id).run()
        draft, _ = ApplyCanvasDraftOperationsCommand(
            draft.token,
            draft.revision,
            ops({"op": "set_props", "id": "sales", "props": {**props, "decimals": 2}}),
        ).run()
        response = commit_draft(client, draft)
        assert response.status_code == 200
        session.refresh(widget)
        assert widget.schema_version == MetricTile.schema_version
        assert widget.props["inheritMetricFormats"] is False
        assert widget.props["decimals"] == 2


@pytest.mark.parametrize("version", [1, 2])
def test_commit_upgrades_pending_legacy_metric_props(
    version: int,
    canvas: Any,
    session: Session,
    mocker: MockerFixture,
) -> None:
    """A draft authored before the upgrade is migrated by checked_widgets."""
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.widgets.builtin import MetricTile
    from superset.widgets.registry import registry as widget_registry

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    props = {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
    with patch.dict(widget_registry, {"metric-tile": MetricTile}):
        apply_ops(
            1, {"op": "add", "id": "sales", "widgetType": "metric-tile", "props": props}
        )
        widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
        ApplyCanvasOperationsCommand(
            100,
            2,
            [],
            strict=True,
            widgets={
                widget_id: StoredWidget(
                    "metric-tile", version, "Sales", props, revision=1
                )
            },
        ).run()
    widget = saved_widget(session, widget_id)
    assert widget.schema_version == MetricTile.schema_version
    assert widget.props["inheritMetricFormats"] is False


@pytest.mark.parametrize("version", [1, 2, 3])
@pytest.mark.parametrize("stale_pending", [False, True])
def test_table_legacy_column_formats_survive_unrelated_draft_saves(
    version: int,
    stale_pending: bool,
    canvas: Any,
    session: Session,
    draft_cache: SimpleCache,
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Read/edit/commit and old cached drafts discard formerly ignored formats."""
    from superset.canvas.definition.render import render_context
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
    )
    from superset.widgets.builtin import AgGridTable
    from superset.widgets.registry import registry as widget_registry

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    props = {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
    legacy: dict[str, Any] = {
        **props,
        "inheritMetricFormats": False,
        "columnDefs": [
            {
                "field": "count",
                "numberFormat": "MMM YYYY",
                "number_format": "invalid",
                "dateFormat": "MMM YYYY",
                "currencyFormat": {},
                "currency_format": {},
                "width": 100,
            },
            {
                "field": "other",
                "date_format": "%b %Y",
                "numberFormat": "$.2s",
                "currencyFormat": {"symbol": "USD"},
            },
        ],
    }
    if version == 1:
        legacy["dataBinding"] = {
            **props["dataBinding"],
            "filters": [
                {
                    "expressionType": "SIMPLE",
                    "subject": "region",
                    "operator": "==",
                    "comparator": "FR",
                }
            ],
        }
    expected_columns = [
        {
            key: value
            for key, value in column.items()
            if key
            not in {
                "dateFormat",
                "date_format",
                "numberFormat",
                "number_format",
                "currencyFormat",
                "currency_format",
            }
        }
        for column in legacy["columnDefs"]
    ]
    with patch.dict(widget_registry, {"ag-grid-table": AgGridTable}):
        apply_ops(
            1,
            {"op": "add", "id": "sales", "widgetType": "ag-grid-table", "props": props},
        )
        widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
        widget = saved_widget(session, widget_id)
        widget.schema_version = version
        widget.props = legacy
        session.commit()
        if stale_pending:
            ApplyCanvasOperationsCommand(
                100,
                2,
                [],
                strict=True,
                widgets={
                    widget_id: StoredWidget(
                        "ag-grid-table", version, "Sales", legacy, revision=1
                    )
                },
            ).run()
        else:
            rendered = render_context(json.loads(canvas.definition))
            read_props = rendered["widgets"][widget_id]["props"]
            assert read_props["columnDefs"] == expected_columns
            read_props["columnDefs"][0]["width"] = 120
            draft = CreateCanvasDraftCommand(canvas.id).run()
            draft, _ = ApplyCanvasDraftOperationsCommand(
                draft.token,
                draft.revision,
                ops({"op": "set_props", "id": "sales", "props": read_props}),
            ).run()
            assert commit_draft(client, draft).status_code == 200
        session.refresh(widget)
        assert widget.schema_version == 4
        expected_columns[0]["width"] = 100 if stale_pending else 120
        assert widget.props["columnDefs"] == expected_columns
        assert widget.props["inheritMetricFormats"] is False

        if version == 1:
            assert widget.props["dataBinding"]["filters"] == [
                {"column": "region", "op": "=", "value": "FR"}
            ]


@pytest.mark.parametrize(
    ("actor_id", "expected_status"),
    [(7, 403), (5, 422)],
    ids=["canvas-viewer", "canvas-editor"],
)
def test_duplicating_a_canvas_whose_widgets_are_shared_only_through_it(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    mocker: MockerFixture,
    actor_id: int,
    expected_status: int,
) -> None:
    """The typical shared canvas: access to the canvas, not its widgets.

    The definition read presents the widget through the canvas, but
    duplicating is editors-only, as dashboard copy is: a copy would make
    a viewer the editor of the placed widgets (or of copies of them),
    so they could reshare widgets that were only shared with them
    through this canvas, and the viewer is refused with 403. The
    canvas's editor (subject 5) may duplicate in principle, but placing
    a widget they have no direct access to is refused by creation's
    placeability check with 422, exactly as creating that canvas by
    hand would be. Either way nothing is made.
    """
    from uuid import uuid4

    from sqlalchemy import select

    from superset.models.canvas import Canvas
    from superset.subjects.models import Subject
    from superset.widgets.models import Widget
    from tests.unit_tests.canvas.fixtures import canvas as definition, node

    owner = Subject(id=6, label="owner", type=1)
    viewer = Subject(id=7, label="viewer", type=1)
    widget = Widget(
        uuid=uuid4(),
        widget_type="chart",
        schema_version=1,
        name="Sales",
        description="Quarterly sales",
        props={"title": "Sales"},
        revision=1,
        editors=[owner],
    )
    canvas.viewers = [viewer]
    canvas.definition = json.dumps(
        definition(
            {
                "a": node(
                    str(widget.uuid),
                    layout={"col": 1, "row": 1, "colSpan": 12, "rowSpan": 4},
                )
            }
        )
    )
    session.add(widget)
    session.commit()

    # The caller is the canvas viewer (subject 7) or its editor
    # (subject 5); neither has direct access to the widget.
    mocker.patch(
        "superset.widgets.filters.security_manager.is_admin", return_value=False
    )
    mocker.patch("superset.widgets.filters.get_user_id", return_value=actor_id)
    mocker.patch("superset.subjects.filters.get_user_id", return_value=actor_id)
    mocker.patch(
        "superset.subjects.utils.get_user_subject_ids_subquery",
        return_value=select(Subject.id).where(Subject.id == actor_id),
    )
    mocker.patch(
        "superset.security_manager.is_admin",
        return_value=False,
    )
    mocker.patch(
        "superset.subjects.utils.get_user_subject_ids", return_value=[actor_id]
    )
    # is_editor resolves the caller's subjects through get_user_id;
    # without it every non-admin looks like a non-editor.
    mocker.patch("superset.security.manager.get_user_id", return_value=actor_id)
    # The fixture stubs the editorship check out; restore the real one so
    # the caller's subjects are what decide the duplicate.
    from superset import security_manager
    from superset.security.manager import SupersetSecurityManager

    mocker.patch.object(
        security_manager,
        "raise_for_editorship",
        lambda resource: SupersetSecurityManager.raise_for_editorship(
            security_manager,
            resource,
        ),
    )

    definition_response = client.get(URL)
    assert definition_response.status_code == 200, definition_response.json
    response = client.post("/api/v1/canvas/100/duplicate", json={})

    assert response.status_code == expected_status, response.json
    # Nothing was copied: no new canvas, and no widget clone either.
    assert session.query(Canvas).count() == 1
    assert session.query(Widget).count() == 1
    session.refresh(widget)
    assert [subject.id for subject in widget.editors] == [owner.id]
