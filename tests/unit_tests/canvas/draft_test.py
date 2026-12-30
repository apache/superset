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
"""Canvas drafts: isolated, principal-bound, strictly committed."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from superset.canvas.definition.schemas import DraftOperationsRequest, empty_definition
from superset.commands.canvas.exceptions import (
    CanvasDraftNotFoundError,
    CanvasForbiddenError,
    CanvasNotFoundError,
    DefinitionInvalidError,
    DraftConflictError,
)
from superset.exceptions import SupersetSecurityException
from tests.unit_tests.canvas.fixtures import (
    canvas,
    FakeResolver,
    node,
    stacking_widget_types,
)

DRAFT = "superset.commands.canvas.draft"


class Store:
    """An in-memory stand-in for the Explore temporary-state cache."""

    def __init__(self) -> None:
        self.entries: dict[str, Any] = {}
        self.user_id = 1

    def get(self, key: str) -> Any:
        return self.entries.get(key)

    def set(self, key: str, value: Any, timeout: int | None = None) -> bool:
        self.entries[key] = value
        return True

    def add(self, key: str, value: Any, timeout: int | None = None) -> bool:
        if key in self.entries:
            return False
        self.entries[key] = value
        return True

    def delete(self, key: str) -> bool:
        return self.entries.pop(key, None) is not None


@pytest.fixture
def store(mocker: MockerFixture, widget_types: FakeResolver) -> Store:
    fake = Store()
    mocker.patch(f"{DRAFT}.cache_manager", MagicMock(explore_form_data_cache=fake))
    mocker.patch(f"{DRAFT}.get_user_id", side_effect=lambda: fake.user_id)
    mocker.patch(
        f"{DRAFT}.current_app", MagicMock(config={"CANVAS_DRAFT_TTL_SECONDS": 60})
    )
    canvas = MagicMock(id=7, revision=3, is_managed_externally=False)
    dao = mocker.patch(f"{DRAFT}.CanvasDAO")
    dao.find_by_id_or_uuid.return_value = canvas
    dao.load.return_value = empty_definition()
    mocker.patch(f"{DRAFT}.security_manager", new_callable=MagicMock)
    return fake


def ops(*raw: dict[str, Any]) -> Any:
    return DraftOperationsRequest.model_validate({"revision": 0, "ops": list(raw)}).ops


ADD = {"op": "add", "id": "chart", "widgetId": "chart-1"}


def test_a_draft_starts_from_the_canvas_and_changes_only_itself(store: Store) -> None:
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
        load_draft,
    )

    draft = CreateCanvasDraftCommand(7).run()
    assert (draft.base_revision, draft.revision) == (3, 0)

    draft, logged = ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(ADD)).run()

    assert draft.revision == 1
    assert list(draft.definition["nodes"]) == ["chart"]
    assert logged == [
        {
            "op": "add",
            "id": "chart",
            "widgetId": "chart-1",
            "layout": {},
            "parent": "root",
        }
    ]
    assert list(load_draft(draft.token).definition["nodes"]) == ["chart"]


def test_draft_reuses_the_authorized_canvas_without_caching_the_model(
    store: Store,
) -> None:
    from superset.commands.canvas import draft as drafts
    from superset.mcp_service.canvas.tool.canvas_draft_common import draft_url
    from superset.models.canvas import Canvas
    from superset.utils import json

    canvas = Canvas(id=7, slug="sales", revision=3)
    dao: Any = drafts.CanvasDAO
    dao.find_by_id_or_uuid.return_value = canvas
    created = drafts.CreateCanvasDraftCommand(7).run()
    serialized = json.loads(next(iter(store.entries.values())))
    assert serialized["canvasId"] == canvas.id
    assert "canvas" not in serialized

    dao.reset_mock()
    loaded = drafts.load_draft(created.token)
    assert loaded.canvas is canvas
    assert loaded.canvas_id == canvas.id
    url = draft_url(loaded)
    assert url is not None
    assert url.endswith(f"/canvas/sales/#draft={created.token}")
    dao.find_by_id_or_uuid.assert_called_once_with("7")
    dao.find_by_id.assert_not_called()

    dao.reset_mock()
    deleted = drafts.DeleteCanvasDraftCommand(created.token).run()
    assert deleted.canvas is canvas
    assert deleted.token == created.token
    assert store.entries == {}
    dao.find_by_id_or_uuid.assert_called_once_with("7")
    dao.find_by_id.assert_not_called()


def test_a_write_must_be_based_on_the_draft_revision(store: Store) -> None:
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
    )

    draft = CreateCanvasDraftCommand(7).run()
    ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(ADD)).run()

    with pytest.raises(DraftConflictError) as excinfo:
        ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(ADD)).run()
    assert excinfo.value.to_payload()["revision"] == 1
    assert excinfo.value.to_payload()["draftRevision"] == 1
    assert excinfo.value.to_payload()["error_type"] == "DraftRevisionConflict"
    assert "currentCanvasRevision" not in excinfo.value.to_payload()


def test_draft_writes_are_validated_like_canvas_writes(store: Store) -> None:
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
    )

    draft = CreateCanvasDraftCommand(7).run()

    with pytest.raises(DefinitionInvalidError):
        ApplyCanvasDraftOperationsCommand(
            draft.token, 0, ops({"op": "add", "widgetId": "chart-secret"})
        ).run()


def test_only_the_draft_author_can_use_its_token(store: Store) -> None:
    from superset.commands.canvas.draft import CreateCanvasDraftCommand, load_draft

    draft = CreateCanvasDraftCommand(7).run()
    store.user_id = 2

    with pytest.raises(CanvasDraftNotFoundError):
        load_draft(draft.token)


@pytest.mark.parametrize(
    "token", ["not-a-uuid", "00000000-0000-4000-8000-000000000000"]
)
def test_unknown_tokens_are_not_found(store: Store, token: str) -> None:
    from superset.commands.canvas.draft import load_draft

    with pytest.raises(CanvasDraftNotFoundError):
        load_draft(token)


def test_expired_drafts_are_not_found(store: Store) -> None:
    from superset.commands.canvas.draft import CreateCanvasDraftCommand, load_draft

    draft = CreateCanvasDraftCommand(7).run()
    store.entries.clear()  # the cache dropped it after the timeout

    with pytest.raises(CanvasDraftNotFoundError):
        load_draft(draft.token)


def test_losing_editorship_closes_the_draft(store: Store) -> None:
    from superset.commands.canvas import draft as drafts

    draft = drafts.CreateCanvasDraftCommand(7).run()
    security: Any = drafts.security_manager
    security.raise_for_editorship.side_effect = SupersetSecurityException(MagicMock())

    with pytest.raises(CanvasForbiddenError):
        drafts.load_draft(draft.token)
    assert store.entries


def test_a_missing_canvas_keeps_its_existing_not_found_error(store: Store) -> None:
    """An owned token is not reclassified when its canvas disappears."""
    from superset.commands.canvas import draft as drafts

    draft = drafts.CreateCanvasDraftCommand(7).run()
    dao: Any = drafts.CanvasDAO
    dao.find_by_id_or_uuid.return_value = None

    with pytest.raises(CanvasNotFoundError):
        drafts.load_draft(draft.token)
    assert store.entries


@pytest.mark.parametrize("action", ["get", "apply", "commit"])
def test_discarded_drafts_cannot_be_read_changed_or_committed(
    store: Store, action: str
) -> None:
    """A discarded token never reconstructs private or published state."""
    from superset.commands.canvas import draft as drafts

    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.DeleteCanvasDraftCommand(draft.token).run()
    calls: dict[str, Callable[[], object]] = {
        "get": lambda: drafts.load_draft(draft.token),
        "apply": drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(ADD)).run,
        "commit": drafts.CommitCanvasDraftCommand(draft.token, 0).run,
    }

    with pytest.raises(CanvasDraftNotFoundError):
        calls[action]()
    assert store.entries == {}


def test_commit_replays_the_ops_strictly_and_deletes_the_draft(
    store: Store, mocker: MockerFixture
) -> None:
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
    )

    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    command.return_value.run.return_value = MagicMock(revision=4)
    draft = CreateCanvasDraftCommand(7).run()
    ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(ADD)).run()

    result = CommitCanvasDraftCommand(draft.token, 1).run()

    canvas_id, base_revision, replayed = command.call_args.args
    assert (canvas_id, base_revision) == (7, 3)
    assert [op.id for op in replayed] == ["chart"]
    assert command.call_args.kwargs["strict"] is True
    assert command.call_args.kwargs["widgets"] == {}
    # Grouped by the request that carried them, so the replay resolves layout
    # where the draft resolved it.
    batches = command.call_args.kwargs["batches"]
    assert [[op.id for op in batch] for batch in batches] == [["chart"]]
    assert result is not None
    assert result.revision == 4
    assert store.entries == {}


def test_commit_needs_the_current_draft_revision(store: Store) -> None:
    from superset.commands.canvas.draft import (
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
    )

    draft = CreateCanvasDraftCommand(7).run()

    with pytest.raises(DraftConflictError):
        CommitCanvasDraftCommand(draft.token, 5).run()


def test_committing_an_empty_draft_changes_nothing(
    store: Store, mocker: MockerFixture
) -> None:
    from superset.commands.canvas.draft import (
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
    )

    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    draft = CreateCanvasDraftCommand(7).run()

    assert CommitCanvasDraftCommand(draft.token, 0).run().revision == 3
    command.assert_not_called()
    assert store.entries == {}


def test_mutating_commit_keeps_its_revision_after_a_later_published_change(
    store: Store, mocker: MockerFixture
) -> None:
    """A response describes this commit, not a later published write."""
    from superset.commands.canvas import draft as drafts
    from superset.commands.canvas.apply_ops import ApplyResult

    dao: Any = drafts.CanvasDAO

    def publish_then_advance() -> ApplyResult:
        """Return this commit after another writer advances the canvas."""
        dao.find_by_id_or_uuid.return_value.revision = 5
        return ApplyResult(4, [], {}, {})

    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    command.return_value.run.side_effect = publish_then_advance
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(ADD)).run()

    result = drafts.CommitCanvasDraftCommand(draft.token, 1).run()

    assert result.revision == 4
    assert store.entries == {}


def test_drafts_are_stored_as_json_strings(store: Store) -> None:
    from superset.commands.canvas.draft import CreateCanvasDraftCommand

    draft = CreateCanvasDraftCommand(7).run()

    assert isinstance(store.entries[f"canvas_draft:{draft.token}"], str)


def test_draft_payload_reports_whether_the_caller_may_edit(
    store: Store, mocker: MockerFixture
) -> None:
    """
    A client gates drag and resize on ``canEdit`` on either surface, so the
    draft payload carries it too. Object editorship is already settled by
    ``load_draft``; what's left to report is the route-level permission.
    """
    from superset.commands.canvas.draft import CreateCanvasDraftCommand, draft_payload

    draft = CreateCanvasDraftCommand(7).run()

    # Granting every permission would pass whichever one production checks, so
    # each case allows exactly one.
    allowed = mocker.patch(f"{DRAFT}.security_manager.can_access")
    allowed.side_effect = lambda permission, view: (
        permission == "can_write" and view == "Canvas"
    )
    assert draft_payload(draft)["canEdit"] is True
    # Also present on the unresolved payload the create response returns.
    assert draft_payload(draft, resolved=False)["canEdit"] is True

    # Read-only on Canvas: enough to open the draft, not to change it.
    allowed.side_effect = lambda permission, view: (
        permission == "can_read" and view == "Canvas"
    )
    assert draft_payload(draft)["canEdit"] is False


def test_a_draft_holds_the_widgets_it_creates_and_commits_them(
    store: Store, mocker: MockerFixture
) -> None:
    from superset_core.canvas import StoredWidget

    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CommitCanvasDraftCommand,
        CreateCanvasDraftCommand,
        load_draft,
    )

    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    draft = CreateCanvasDraftCommand(7).run()
    draft, logged = ApplyCanvasDraftOperationsCommand(
        draft.token,
        0,
        ops({"op": "add", "id": "sales", "widgetType": "chart", "name": "Sales"}),
    ).run()
    widget_id = logged[0]["widgetId"]
    # Edits to a widget are held with it, not replayed on the canvas.
    ApplyCanvasDraftOperationsCommand(
        draft.token,
        1,
        ops({"op": "set_props", "id": "sales", "props": {"metric": "avg"}}),
    ).run()

    reloaded = load_draft(draft.token)
    assert reloaded.widgets == {
        widget_id: StoredWidget("chart", 1, "Sales", {"metric": "avg"})
    }
    # One group per request. The first carried the `add`; the second changed
    # only the widget's props, which applies to the widget entity rather than
    # the canvas, so its group is empty -- it still marks a step, and the
    # widgets recorded beside it are what undo would put back.
    assert [[op["op"] for op in group] for group in reloaded.ops] == [["add"], []]
    assert len(reloaded.widget_history) == 2

    CommitCanvasDraftCommand(draft.token, 2).run()

    assert command.call_args.kwargs["widgets"] == reloaded.widgets


def test_a_draft_that_only_changes_widgets_still_commits(
    store: Store, mocker: MockerFixture
) -> None:
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas import draft as drafts

    placed = empty_definition()
    placed["root"]["children"] = ["chart"]
    placed["nodes"]["chart"] = {"widgetId": "chart-1", "layout": {}}
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = placed
    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    # It reads the saved widgets, which this store has none of.
    mocker.patch(f"{DRAFT}.widgets_to_write", side_effect=lambda widgets: widgets)
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops({"op": "set_props", "id": "chart", "props": {}})
    ).run()

    drafts.CommitCanvasDraftCommand(draft.token, 1).run()

    assert command.call_args.args[2] == []
    assert set(command.call_args.kwargs["widgets"]) == {"chart-1"}


def test_publishing_a_multi_op_request_lays_out_as_the_draft_showed(
    store: Store, mocker: MockerFixture
) -> None:
    """
    End to end through the commands: what the commit sends has to reproduce
    the layout the draft showed.

    The UI batches gestures into one request while a save is in flight, so a
    request carrying several moves is the ordinary case rather than an edge
    one. ``ApplyCanvasOperationsCommand`` needs a database, so it is replaced
    here and the batches it was handed are replayed against the same starting
    definition instead.
    """
    from superset.canvas.definition.render import render_context
    from superset.commands.canvas import draft as drafts
    from superset.commands.canvas.apply_ops import apply_batches

    def base() -> dict[str, Any]:
        definition = empty_definition()
        definition["root"]["children"] = ["a", "b", "c"]
        for index, node_id in enumerate(("a", "b", "c")):
            definition["nodes"][node_id] = {
                "widgetType": "markdown",
                "schemaVersion": 1,
                "props": {},
                "layout": {
                    "col": 1,
                    "row": index + 1,
                    "colSpan": 24,
                    "rowSpan": 1,
                },
            }
        return definition

    def rows(definition: dict[str, Any]) -> dict[str, int]:
        placements = render_context(definition)["placements"]
        return {node: rect["row"] for node, rect in sorted(placements.items())}

    def place(node_id: str, row: int) -> dict[str, Any]:
        return {
            "op": "place",
            "id": node_id,
            "layout": {"col": 1, "row": row, "colSpan": 24, "rowSpan": 1},
        }

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = base()
    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    command.return_value.run.return_value = MagicMock(revision=4)

    draft = drafts.CreateCanvasDraftCommand(7).run()
    # One request, two moves: 'a' down onto 'b' and 'b' up into its place.
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops(place("a", 2), place("b", 1))
    ).run()

    # What the draft shows: the two swapped, and 'c' left alone.
    assert rows(draft.definition) == {"a": 2, "b": 1, "c": 3}

    drafts.CommitCanvasDraftCommand(draft.token, 1).run()

    batches = command.call_args.kwargs["batches"]
    # One request in, one batch out.
    assert len(batches) == 1
    published, _ = apply_batches(base(), batches)

    assert rows(published) == rows(draft.definition)


@pytest.mark.parametrize(
    "edit",
    [
        {"op": "rename", "id": "f", "name": "Region"},
        {"op": "set_props", "id": "f", "props": {}},
    ],
)
def test_an_edit_a_draft_does_not_replay_leaves_a_short_widget_its_height(
    store: Store, mocker: MockerFixture, edit: dict[str, Any]
) -> None:
    """
    A rename or a widget entity's new props are left out of the draft's log,
    so growing a widget under its row minimum there would show two rows in the
    draft and one once it is published. An edit that replays grows it in both.
    """
    from superset.commands.canvas import draft as drafts
    from superset.commands.canvas.apply_ops import apply_batches

    mocker.patch(
        "superset.canvas.definition.ops.get_widget_types",
        return_value=stacking_widget_types(),
    )
    mocker.patch(f"{DRAFT}.widgets_to_write", side_effect=lambda widgets: widgets)
    one_row = {"col": 1, "row": 1, "colSpan": 6, "rowSpan": 1}
    base = canvas({"f": node("filter-1", layout=one_row)}, children=["f"])
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = base
    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    command.return_value.run.return_value = MagicMock(revision=4)

    def heights(*raw: dict[str, Any]) -> tuple[int, int]:
        """The filter's rows in the draft, and once the draft is published."""
        draft = drafts.CreateCanvasDraftCommand(7).run()
        draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
            draft.token, draft.revision, ops(*raw)
        ).run()
        drafts.CommitCanvasDraftCommand(draft.token, draft.revision).run()
        published, _ = apply_batches(base, command.call_args.kwargs["batches"])
        return (
            draft.definition["nodes"]["f"]["layout"]["rowSpan"],
            published["nodes"]["f"]["layout"]["rowSpan"],
        )

    assert heights(edit) == (1, 1)
    move = {"op": "move", "id": "f", "parent": "root", "index": 0}
    assert heights(edit, move) == (2, 2)


def test_a_draft_written_before_grouping_is_still_readable(store: Store) -> None:
    """
    Drafts are cache entries, so some are open across a deploy. One written as
    a flat log reads as a single group, which is how it would have been
    replayed when it was written.
    """
    from superset.commands.canvas.draft import _op_groups

    flat = [{"op": "place", "id": "a"}, {"op": "place", "id": "b"}]
    assert _op_groups({"ops": flat}) == [flat]
    assert _op_groups({"ops": []}) == []

    grouped = [[{"op": "place", "id": "a"}], [{"op": "place", "id": "b"}]]
    assert _op_groups({"ops": grouped, "opsGrouped": True}) == grouped
    assert _op_groups({"ops": [], "opsGrouped": True}) == []


def test_undo_steps_the_draft_back_a_request_at_a_time(
    store: Store, mocker: MockerFixture
) -> None:
    """
    One request is one step, rebuilt rather than reversed: the last group of
    operations comes off and the rest are replayed.
    """
    from superset.canvas.definition.render import render_context
    from superset.commands.canvas import draft as drafts

    def base() -> dict[str, Any]:
        definition = empty_definition()
        definition["root"]["children"] = ["a", "b"]
        for index, node_id in enumerate(("a", "b")):
            definition["nodes"][node_id] = {
                "widgetType": "markdown",
                "schemaVersion": 1,
                "props": {},
                "layout": {"col": 1, "row": index * 2 + 1, "colSpan": 24, "rowSpan": 2},
            }
        return definition

    def rows(definition: dict[str, Any]) -> dict[str, int]:
        placements = render_context(definition)["placements"]
        return {node: rect["row"] for node, rect in sorted(placements.items())}

    def place(node_id: str, row: int) -> dict[str, Any]:
        return {
            "op": "place",
            "id": node_id,
            "layout": {"col": 1, "row": row, "colSpan": 24, "rowSpan": 2},
        }

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = base()

    draft = drafts.CreateCanvasDraftCommand(7).run()
    assert drafts.draft_payload(draft, resolved=False)["canUndo"] is False

    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops(place("a", 5))
    ).run()
    assert rows(draft.definition) == {"a": 5, "b": 3}

    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 1, ops(place("b", 9))
    ).run()
    assert rows(draft.definition) == {"a": 5, "b": 9}

    # Back one step: the second request is gone, the first still stands.
    draft = drafts.RewindCanvasDraftCommand(draft.token, 2).run()
    assert rows(draft.definition) == {"a": 5, "b": 3}
    payload = drafts.draft_payload(draft, resolved=False)
    assert (payload["canUndo"], payload["canRedo"]) == (True, True)
    # The banner's list goes back with the step: undoing the second request
    # leaves only the first, so what is listed is what Undo would reverse.
    assert payload["changes"] == [{"kind": "moved", "nodeId": "a", "by": "user"}]

    # And back again: the canvas as it started.
    draft = drafts.RewindCanvasDraftCommand(draft.token, draft.revision).run()
    assert rows(draft.definition) == {"a": 1, "b": 3}
    payload = drafts.draft_payload(draft, resolved=False)
    assert payload["canUndo"] is False
    # And the draft reports itself empty, which is what the banner reads to
    # decide there is nothing to save: undone to its start it holds nothing,
    # whatever was done on the way.
    assert (payload["empty"], payload["changes"]) == (True, [])

    # Forward twice returns to where the draft was.
    draft = drafts.RewindCanvasDraftCommand(
        draft.token, draft.revision, forward=True
    ).run()
    draft = drafts.RewindCanvasDraftCommand(
        draft.token, draft.revision, forward=True
    ).run()
    assert rows(draft.definition) == {"a": 5, "b": 9}
    assert drafts.draft_payload(draft, resolved=False)["canRedo"] is False


def test_a_new_change_discards_what_was_undone(
    store: Store, mocker: MockerFixture
) -> None:
    from superset.commands.canvas import draft as drafts

    placed = empty_definition()
    placed["root"]["children"] = ["a"]
    placed["nodes"]["a"] = {
        "widgetType": "markdown",
        "schemaVersion": 1,
        "props": {},
        "layout": {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 2},
    }
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = placed

    def place(row: int) -> dict[str, Any]:
        return {
            "op": "place",
            "id": "a",
            "layout": {"col": 1, "row": row, "colSpan": 24, "rowSpan": 2},
        }

    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops(place(5))
    ).run()
    draft = drafts.RewindCanvasDraftCommand(draft.token, draft.revision).run()
    assert draft.can_redo is True

    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, draft.revision, ops(place(9))
    ).run()

    # The branch that was undone is gone, as a redo stack does.
    assert draft.can_redo is False


def test_undo_restores_a_widget_prop_edit(store: Store, mocker: MockerFixture) -> None:
    """
    The case the widget history exists for.

    A prop edit applies to the widget entity rather than to the canvas, so it
    is not in the replayable log at all. Replaying the operations could never
    put it back; the widgets recorded beside each step are what does.
    """
    from superset.commands.canvas import draft as drafts

    mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, logged = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token,
        0,
        ops({"op": "add", "id": "sales", "widgetType": "chart", "name": "Sales"}),
    ).run()
    widget_id = logged[0]["widgetId"]

    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token,
        draft.revision,
        ops({"op": "set_props", "id": "sales", "props": {"metric": "avg"}}),
    ).run()
    assert draft.widgets[widget_id].props == {"metric": "avg"}

    draft = drafts.RewindCanvasDraftCommand(draft.token, draft.revision).run()

    # The props are back, and the widget the `add` minted is still there.
    assert draft.widgets[widget_id].props == {}
    assert "sales" in draft.definition["nodes"]


def test_a_draft_written_before_history_cannot_undo(store: Store) -> None:
    """
    Drafts are cache entries, so some are open across a deploy. One with
    operations but no recorded widgets reports that undo is unavailable rather
    than rebuilding to a state it cannot know.
    """
    from superset.commands.canvas.draft import CanvasDraft, draft_payload

    draft = CanvasDraft(
        token="tok",  # noqa: S106
        owner_id=1,
        canvas=MagicMock(id=7),
        base_revision=3,
        revision=2,
        definition=empty_definition(),
        ops=[[{"op": "place", "id": "a", "layout": {}}]],
    )

    assert draft.can_undo is False
    assert draft_payload(draft, resolved=False)["canUndo"] is False


def test_a_step_is_listed_as_what_it_did_and_who_asked(
    store: Store, mocker: MockerFixture
) -> None:
    """
    The banner lists changes, not operations, so each one is summarised when
    it is applied: a resize can only be told from a move beside the span it
    replaced, which a replay of the log no longer has.
    """
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
        draft_payload,
    )

    mocker.patch(f"{DRAFT}.security_manager.can_access", return_value=True)
    draft = CreateCanvasDraftCommand(7).run()
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token,
        draft.revision,
        ops(
            {
                "op": "add",
                "id": "tile",
                "widgetType": "chart",
                "layout": {"col": 1, "row": 1, "colSpan": 6, "rowSpan": 4},
            }
        ),
    ).run()

    # Same span, new position: a move.
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token,
        draft.revision,
        ops(
            {
                "op": "place",
                "id": "tile",
                "layout": {"col": 1, "row": 5, "colSpan": 6, "rowSpan": 4},
            }
        ),
    ).run()
    # Same position, wider, and asked for by the agent.
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token,
        draft.revision,
        ops(
            {
                "op": "place",
                "id": "tile",
                "layout": {"col": 1, "row": 5, "colSpan": 12, "rowSpan": 4},
            }
        ),
        by="ai",
    ).run()

    # Newest first, which is the order the banner reads them in.
    assert draft_payload(draft, resolved=False)["changes"] == [
        {"kind": "resized", "nodeId": "tile", "by": "ai"},
        {"kind": "moved", "nodeId": "tile", "by": "user"},
        {"kind": "new", "nodeId": "tile", "by": "user"},
    ]


def test_moving_a_widget_whose_layout_leaves_its_spans_to_the_grid_is_a_move(
    store: Store, mocker: MockerFixture
) -> None:
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.draft import (
        ApplyCanvasDraftOperationsCommand,
        CreateCanvasDraftCommand,
        draft_payload,
    )
    from superset.widgets.builtin import Markdown

    definition = empty_definition()
    definition["root"]["children"] = ["notes"]
    definition["nodes"]["notes"] = {
        "widgetType": "markdown",
        "schemaVersion": Markdown.schema_version,
        "props": {},
        "layout": {},
    }
    mocker.patch(f"{DRAFT}.CanvasDAO.load", return_value=definition)
    mocker.patch(f"{DRAFT}.security_manager.can_access", return_value=True)
    draft = CreateCanvasDraftCommand(7).run()
    draft, _ = ApplyCanvasDraftOperationsCommand(
        draft.token,
        draft.revision,
        ops(
            {
                "op": "place",
                "id": "notes",
                "layout": {"col": 1, "row": 3, "colSpan": 24, "rowSpan": 1},
            }
        ),
    ).run()

    assert draft_payload(draft, resolved=False)["changes"] == [
        {"kind": "moved", "nodeId": "notes", "by": "user"}
    ]


def test_a_draft_is_empty_only_until_a_step_is_taken(
    store: Store, mocker: MockerFixture
) -> None:
    """
    What the banner offers Save on.

    A step that lists nothing still counts. Changing a canvas setting names no
    node, so it is summarised as nothing at all -- and read off the list, a
    draft that only changed a setting would be the one kind of change nobody
    could keep.
    """
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = empty_definition()

    draft = drafts.CreateCanvasDraftCommand(7).run()
    assert drafts.draft_payload(draft, resolved=False)["empty"] is True

    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token,
        0,
        ops({"op": "set_settings", "key": "display", "value": {"hiddenTitles": []}}),
    ).run()
    payload = drafts.draft_payload(draft, resolved=False)

    assert payload["changes"] == []
    assert payload["empty"] is False


def test_a_swap_is_listed_as_a_move(store: Store, mocker: MockerFixture) -> None:
    """
    Exchanging two widgets' places moves them; it does not reshape or edit
    them. Listed as an edit it was tagged in the colour content changes use,
    and outlined like one.
    """
    from superset.commands.canvas import draft as drafts

    definition = empty_definition()
    definition["root"]["children"] = ["a", "b"]
    for index, node_id in enumerate(("a", "b")):
        definition["nodes"][node_id] = {
            "widgetType": "markdown",
            "schemaVersion": 1,
            "props": {},
            "layout": {"col": 1, "row": index * 2 + 1, "colSpan": 24, "rowSpan": 2},
        }
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = definition

    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops({"op": "swap", "id": "a", "partner": "b"})
    ).run()

    assert drafts.draft_payload(draft, resolved=False)["changes"] == [
        {"kind": "moved", "nodeId": "a", "by": "user"}
    ]


def test_carrying_a_widget_to_another_grid_is_a_move_not_a_resize(
    store: Store, mocker: MockerFixture
) -> None:
    """
    A layout is in its own grid's units.

    Taken from a twelve-column group onto a twenty-four-column canvas, a
    widget's span is doubled to keep the width it had. Compared as numbers
    that reads as a resize, and the widget wore a tag for something nobody
    did to it.
    """
    from superset.commands.canvas import draft as drafts

    definition = empty_definition()
    definition["root"]["children"] = ["g"]
    definition["nodes"]["g"] = {
        "widgetType": "group",
        "schemaVersion": 1,
        "props": {},
        "layout": {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 4},
        "children": ["c"],
    }
    definition["nodes"]["c"] = {
        "widgetType": "markdown",
        "schemaVersion": 1,
        "props": {},
        "layout": {"col": 1, "row": 1, "colSpan": 4, "rowSpan": 2},
    }
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = definition

    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token,
        0,
        ops(
            {
                "op": "move",
                "id": "c",
                "parent": "root",
                "index": 1,
                # Four of the group's twelve columns, carried across as eight
                # of the canvas's twenty-four.
                "layout": {"col": 1, "row": 5, "colSpan": 8, "rowSpan": 2},
            }
        ),
    ).run()

    assert drafts.draft_payload(draft, resolved=False)["changes"] == [
        {"kind": "moved", "nodeId": "c", "by": "user"}
    ]


def test_a_move_within_one_grid_still_reports_a_changed_span(
    store: Store, mocker: MockerFixture
) -> None:
    """
    Only a move between grids is exempt. Staying put, the spans mean the same
    thing on both sides of the operation, so a changed one is a real resize.
    """
    from superset.commands.canvas import draft as drafts

    definition = empty_definition()
    definition["root"]["children"] = ["a"]
    definition["nodes"]["a"] = {
        "widgetType": "markdown",
        "schemaVersion": 1,
        "props": {},
        "layout": {"col": 1, "row": 1, "colSpan": 4, "rowSpan": 2},
    }
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = definition

    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token,
        0,
        ops(
            {
                "op": "move",
                "id": "a",
                "parent": "root",
                "index": 0,
                "layout": {"col": 1, "row": 1, "colSpan": 10, "rowSpan": 2},
            }
        ),
    ).run()

    assert drafts.draft_payload(draft, resolved=False)["changes"] == [
        {"kind": "resized", "nodeId": "a", "by": "user"}
    ]


def test_replays_keep_widgets_until_a_later_request_places_them(
    store: Store, mocker: MockerFixture
) -> None:
    from superset.commands.canvas import draft as drafts

    draft = drafts.CreateCanvasDraftCommand(7).run()
    add = {"op": "add", "id": "app", "widgetType": "chart"}
    draft, logged = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops(add)
    ).run()
    first = logged[0]["widgetId"]
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 1, ops({"op": "remove", "id": "app"}, add)
    ).run()
    assert first in drafts.load_draft(draft.token).widgets
    draft = drafts.RewindCanvasDraftCommand(draft.token, 2).run()
    draft = drafts.RewindCanvasDraftCommand(draft.token, 3, forward=True).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token,
        4,
        ops(
            {
                "op": "place",
                "id": "app",
                "layout": {"col": 1, "row": 1, "colSpan": 6, "rowSpan": 2},
            }
        ),
    ).run()
    assert first in drafts.load_draft(draft.token).widgets
    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    drafts.CommitCanvasDraftCommand(draft.token, 5).run()
    assert first in command.call_args.kwargs["widgets"]


def test_a_draft_reads_a_widget_the_canvas_dropped_only_if_still_placeable(
    store: Store, widget_types: FakeResolver
) -> None:
    from superset.commands.canvas.draft import CreateCanvasDraftCommand

    draft = CreateCanvasDraftCommand(7).run()
    draft.definition = {
        **empty_definition(),
        "nodes": {
            "a": {"widgetId": "chart-secret", "layout": {}},
            "b": {"widgetId": "chart-1", "layout": {}},
        },
    }

    resolver = draft.resolver()

    assert set(resolver.widgets({"chart-secret", "chart-1"})) == {"chart-1"}
    assert resolver.widget_types({"chart-secret"}) == {}


def test_discarding_a_draft_mid_write_is_a_conflict(store: Store) -> None:
    from superset.commands.canvas import draft as drafts

    draft = drafts.CreateCanvasDraftCommand(7).run()
    store.add(f"{drafts._cache_key(draft.token)}:lock", "writer")

    with pytest.raises(DraftConflictError):
        drafts.DeleteCanvasDraftCommand(draft.token).run()
    assert drafts.load_draft(draft.token).token == draft.token


def test_a_request_carries_a_bounded_number_of_operations() -> None:
    from pydantic import ValidationError

    from superset.canvas.definition.schemas import MAX_OPS_PER_REQUEST

    op = {"op": "remove", "id": "a"}
    DraftOperationsRequest.model_validate(
        {"revision": 0, "ops": [op] * MAX_OPS_PER_REQUEST}
    )
    with pytest.raises(ValidationError):
        DraftOperationsRequest.model_validate(
            {"revision": 0, "ops": [op] * (MAX_OPS_PER_REQUEST + 1)}
        )


def test_starting_a_draft_resumes_the_callers_open_one(store: Store) -> None:
    """A second tab, or an agent for the same user, gets the open draft."""
    from superset.commands.canvas import draft as drafts

    first = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(first.token, 0, ops(ADD)).run()
    assert first.resumed is False

    again = drafts.CreateCanvasDraftCommand(7).run()
    assert again.resumed is True
    assert again.token == first.token
    assert list(again.definition["nodes"]) == ["chart"]

    # Another principal's draft is never resumed.
    store.user_id = 2
    other = drafts.CreateCanvasDraftCommand(7).run()
    assert (other.resumed, other.token == first.token) == (False, False)


def test_two_starts_at_once_open_one_draft(store: Store, mocker: MockerFixture) -> None:
    from superset.commands.canvas import draft as drafts

    real = drafts._open_draft
    raced: list[Any] = []

    def racing(canvas: Any) -> Any:
        found = real(canvas)
        if not raced:
            # The other start lands between this one's check and its save.
            raced.append(None)
            raced[0] = drafts.CreateCanvasDraftCommand(7).run()
        return found

    mocker.patch.object(drafts, "_open_draft", side_effect=racing)
    first = drafts.CreateCanvasDraftCommand(7).run()
    (other,) = raced

    assert (other.resumed, first.resumed) == (False, True)
    assert first.token == other.token
    assert [key for key in store.entries if key.startswith(drafts.KEY_PREFIX)] == [
        drafts._cache_key(other.token)
    ]


def test_a_write_to_another_draft_does_not_take_the_open_one(store: Store) -> None:
    from superset.commands.canvas import draft as drafts

    first = drafts.CreateCanvasDraftCommand(7).run()
    stray = drafts.CanvasDraft(
        token=str(uuid4()),
        owner_id=1,
        canvas=MagicMock(id=7, revision=3),
        base_revision=3,
        revision=0,
        definition=empty_definition(),
    )
    drafts._save(stray)

    assert drafts.CreateCanvasDraftCommand(7).run().token == first.token


def test_a_lapsed_open_draft_is_replaced(store: Store) -> None:
    from superset.commands.canvas import draft as drafts

    first = drafts.CreateCanvasDraftCommand(7).run()
    store.delete(drafts._cache_key(first.token))

    fresh = drafts.CreateCanvasDraftCommand(7).run()
    assert (fresh.resumed, fresh.token == first.token) == (False, False)
    assert drafts.CreateCanvasDraftCommand(7).run().token == fresh.token


@pytest.mark.parametrize("ending", ["commit", "discard"])
def test_a_closed_draft_is_not_resumed(
    store: Store, mocker: MockerFixture, ending: str
) -> None:
    from superset.commands.canvas import draft as drafts

    mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    first = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(first.token, 0, ops(ADD)).run()
    if ending == "commit":
        drafts.CommitCanvasDraftCommand(first.token, 1).run()
    else:
        drafts.DeleteCanvasDraftCommand(first.token).run()
    assert store.entries == {}

    fresh = drafts.CreateCanvasDraftCommand(7).run()
    assert fresh.resumed is False
    assert fresh.token != first.token


def _two_notes() -> dict[str, Any]:
    definition = empty_definition()
    definition["root"]["children"] = ["a", "b"]
    for index, node_id in enumerate(("a", "b")):
        definition["nodes"][node_id] = {
            "widgetType": "markdown",
            "schemaVersion": 1,
            "props": {},
            "layout": {"col": 1, "row": index * 2 + 1, "colSpan": 12, "rowSpan": 2},
        }
    return definition


def _place(node_id: str, col: int) -> dict[str, Any]:
    return {
        "op": "place",
        "id": node_id,
        "layout": {"col": col, "row": 1, "colSpan": 12, "rowSpan": 2},
    }


def _published(dao: Any, definition: dict[str, Any], *touched: tuple[str, str]) -> None:
    """Someone else published ``definition`` as revision 4, touching ``touched``."""
    dao.find_by_id_or_uuid.return_value.revision = 4
    dao.load.return_value = definition
    dao.oldest_logged_revision.return_value = 4
    dao.ops_since.return_value = [MagicMock(touched_pairs=list(touched))]


def _moved_on_without_b(dao: Any) -> None:
    """Someone else published a revision that removed ``b``."""
    published = _two_notes()
    published["root"]["children"] = ["a"]
    del published["nodes"]["b"]
    _published(dao, published, ("b", "tree"))


def test_rebase_carries_a_draft_onto_the_latest_canvas(store: Store) -> None:
    """What still applies is kept; what no longer does is listed, not lost."""
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops(_place("a", 13))
    ).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 1, ops(_place("b", 13))
    ).run()

    _moved_on_without_b(dao)
    with pytest.raises(DraftConflictError) as excinfo:
        drafts.RewindCanvasDraftCommand(draft.token, 2).run()
    assert excinfo.value.canvas_changed is True

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 2).run()

    assert (rebased.base_revision, rebased.revision) == (4, 3)
    assert list(rebased.definition["nodes"]) == ["a"]
    assert rebased.definition["nodes"]["a"]["layout"]["col"] == 13
    assert [
        {key: entry[key] for key in ("op", "nodeId")} for entry in rebased.dropped
    ] == [{"op": "place", "nodeId": "b"}]
    assert rebased.dropped[0]["reason"]
    # The request that no longer applies stays a step, now changing nothing,
    # so undo still steps through the requests the user made.
    assert [[op["id"] for op in group] for group in rebased.ops] == [["a"], []]
    payload = drafts.draft_payload(rebased, resolved=False)
    assert payload["changes"] == [{"kind": "moved", "nodeId": "a", "by": "user"}]
    assert payload["canRedo"] is False

    stored = drafts.load_draft(draft.token)
    assert (stored.base_revision, stored.revision) == (4, 3)
    # The draft can step again, and commits against the canvas it now has.
    drafts.RewindCanvasDraftCommand(draft.token, 3).run()


def test_rebase_commits_against_the_new_base(
    store: Store, mocker: MockerFixture
) -> None:
    from superset.commands.canvas import draft as drafts

    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    command.return_value.run.return_value = MagicMock(revision=5)
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(_place("a", 13))).run()
    _moved_on_without_b(dao)

    drafts.RebaseCanvasDraftCommand(draft.token, 1).run()
    drafts.CommitCanvasDraftCommand(draft.token, 2).run()

    assert command.call_args.args[1] == 4


def test_rebase_keeps_a_draft_placement_off_one_published_with_its_id(
    store: Store,
) -> None:
    """Ids come from names, so both sides adding a "note" is the usual case."""
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    note = {"op": "add", "id": "note", "widgetType": "markdown", "props": {}}
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(note)).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 1, ops(_place("note", 13), {"op": "remove", "id": "a"})
    ).run()
    theirs = _two_notes()
    theirs["root"]["children"].append("note")
    theirs["nodes"]["note"] = {
        "widgetType": "markdown",
        "schemaVersion": 1,
        "props": {},
        "layout": {"col": 1, "row": 5, "colSpan": 12, "rowSpan": 2},
    }
    _published(dao, theirs, ("note", "tree"), ("note", "layout"))

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 2).run()

    assert rebased.dropped == []
    nodes = rebased.definition["nodes"]
    assert set(nodes) == {"b", "note", "note-2"}
    assert nodes["note"]["layout"]["col"] == 1
    assert nodes["note-2"]["layout"]["col"] == 13
    assert [[op["id"] for op in group] for group in rebased.ops] == [
        ["note-2"],
        ["note-2", "a"],
    ]


def test_rebase_leaves_out_what_someone_else_changed_since(store: Store) -> None:
    """Carrying it over would undo their change without telling anyone."""
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops(_place("a", 13), _place("b", 13))
    ).run()
    theirs = _two_notes()
    theirs["nodes"]["a"]["layout"]["col"] = 5
    _published(dao, theirs, ("a", "layout"))

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 1).run()

    assert rebased.definition["nodes"]["a"]["layout"]["col"] == 5
    assert rebased.definition["nodes"]["b"]["layout"]["col"] == 13
    assert [(entry["nodeId"], entry["reason"]) for entry in rebased.dropped] == [
        ("a", drafts.CHANGED_ELSEWHERE)
    ]


def test_rebase_carries_a_draft_unchecked_once_the_log_no_longer_reaches_it(
    store: Store,
) -> None:
    """
    A restored version starts the log over, so nothing says what the draft's
    changes cross. They are all carried, and the draft says it was not checked,
    rather than stranding every change behind a Save that always fails.
    """
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(_place("a", 13))).run()
    _moved_on_without_b(dao)
    dao.oldest_logged_revision.return_value = 6

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 1).run()

    assert (rebased.base_revision, rebased.unchecked, rebased.dropped) == (4, True, [])
    assert rebased.definition["nodes"]["a"]["layout"]["col"] == 13
    dao.ops_since.assert_not_called()
    # Checked carries don't say so.
    assert drafts.load_draft(draft.token).unchecked is False


def test_rebase_leaves_out_an_edit_to_a_widget_someone_saved_since(
    store: Store, mocker: MockerFixture
) -> None:
    """
    Publishing the draft's copy would undo their save, and commit would refuse
    it anyway; left out here, the rest of the draft can still be published and
    the draft reads their widget.
    """
    from superset.commands.canvas import draft as drafts

    placed = _two_notes()
    placed["root"]["children"].append("chart")
    placed["nodes"]["chart"] = {
        "widgetId": "chart-1",
        "layout": {"col": 1, "row": 5, "colSpan": 12, "rowSpan": 2},
    }
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = placed
    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops({"op": "set_props", "id": "chart", "props": {}})
    ).run()
    draft, _ = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 1, ops(_place("a", 13))
    ).run()
    assert "chart-1" in draft.widgets
    _published(dao, placed, ("b", "layout"))
    mocker.patch(f"{DRAFT}.saved_widget_rows", return_value=({}, ["chart-1"]))

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 2).run()

    assert "chart-1" not in rebased.widgets
    assert all("chart-1" not in widgets for widgets in rebased.widget_history)
    assert rebased.definition["nodes"]["a"]["layout"]["col"] == 13
    assert [
        (entry["op"], entry["nodeId"], entry["reason"]) for entry in rebased.dropped
    ] == [("edit", "chart", drafts.CHANGED_ELSEWHERE)]
    payload = drafts.draft_payload(rebased, resolved=False)
    assert payload["changes"] == [{"kind": "moved", "nodeId": "a", "by": "user"}]


def test_a_rebase_that_leaves_nothing_publishes_nothing(
    store: Store, mocker: MockerFixture
) -> None:
    from superset.commands.canvas import draft as drafts

    command = mocker.patch(f"{DRAFT}.ApplyCanvasOperationsCommand")
    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(_place("b", 13))).run()
    _moved_on_without_b(dao)

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 1).run()
    result = drafts.CommitCanvasDraftCommand(draft.token, rebased.revision).run()

    assert rebased.ops == [[]]
    command.assert_not_called()
    assert result.revision == 4


def test_rebase_of_a_current_draft_changes_nothing(store: Store) -> None:
    from superset.commands.canvas import draft as drafts

    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(ADD)).run()

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 1).run()

    assert (rebased.base_revision, rebased.revision, rebased.dropped) == (3, 1, [])


def test_rebase_needs_the_current_draft_revision(store: Store) -> None:
    from superset.commands.canvas import draft as drafts

    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(ADD)).run()

    with pytest.raises(DraftConflictError):
        drafts.RebaseCanvasDraftCommand(draft.token, 0).run()


def test_resuming_a_draft_whose_canvas_moved_on_rebases_it(store: Store) -> None:
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(_place("b", 13))).run()
    _moved_on_without_b(dao)

    resumed = drafts.CreateCanvasDraftCommand(7).run()

    assert resumed.resumed is True
    assert resumed.token == draft.token
    assert resumed.base_revision == 4
    assert [entry["nodeId"] for entry in resumed.dropped] == ["b"]


def _group_with(child: str) -> dict[str, Any]:
    definition = empty_definition()
    definition["root"]["children"] = ["g"]
    definition["nodes"]["g"] = {
        "widgetType": "group",
        "schemaVersion": 1,
        "props": {},
        "layout": {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 4},
        "children": [child],
    }
    definition["nodes"][child] = {
        "widgetType": "markdown",
        "schemaVersion": 1,
        "props": {},
        "layout": {"col": 1, "row": 1, "colSpan": 4, "rowSpan": 2},
    }
    return definition


def test_rebase_keeps_a_container_someone_else_published_into(store: Store) -> None:
    """Removing the group would take their note with it, unannounced."""
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _group_with("c")
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(
        draft.token, 0, ops({"op": "remove", "id": "g"})
    ).run()
    theirs = _group_with("c")
    theirs["nodes"]["g"]["children"].append("x")
    theirs["nodes"]["x"] = {
        "widgetType": "markdown",
        "schemaVersion": 1,
        "props": {},
        "layout": {"col": 5, "row": 1, "colSpan": 4, "rowSpan": 2},
    }
    _published(dao, theirs, ("x", "tree"))

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 1).run()

    assert set(rebased.definition["nodes"]) == {"g", "c", "x"}
    assert [(entry["nodeId"], entry["reason"]) for entry in rebased.dropped] == [
        ("g", drafts.CHANGED_ELSEWHERE)
    ]


def test_rebase_of_an_empty_draft_needs_no_log(store: Store) -> None:
    """
    A draft opened and left alone across a version restore, which prunes the
    log, still resumes on the new canvas instead of being refused every save.
    """
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    _moved_on_without_b(dao)
    dao.oldest_logged_revision.return_value = 6

    resumed = drafts.CreateCanvasDraftCommand(7).run()

    assert (resumed.token, resumed.base_revision, resumed.dropped) == (
        draft.token,
        4,
        [],
    )
    dao.ops_since.assert_not_called()


def test_rebase_reads_the_log_only_up_to_the_canvas_it_loaded(store: Store) -> None:
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 0, ops(_place("a", 13))).run()
    _moved_on_without_b(dao)

    drafts.RebaseCanvasDraftCommand(draft.token, 1).run()

    dao.ops_since.assert_called_once_with(7, 3, until=4)


def test_a_left_out_remove_does_not_free_its_id_for_a_re_add(store: Store) -> None:
    """
    ``remove a, add a, place a`` in one request, while someone else moved
    ``a``: the remove is left out, so the re-added one needs its own id and
    the place has to follow it there, not land on theirs.
    """
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _two_notes()
    draft = drafts.CreateCanvasDraftCommand(7).run()
    drafts.ApplyCanvasDraftOperationsCommand(
        draft.token,
        0,
        ops(
            {"op": "remove", "id": "a"},
            {"op": "add", "id": "a", "widgetType": "markdown", "props": {}},
            _place("a", 13),
        ),
    ).run()
    theirs = _two_notes()
    theirs["nodes"]["a"]["layout"]["col"] = 5
    _published(dao, theirs, ("a", "layout"))

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 1).run()

    nodes = rebased.definition["nodes"]
    assert set(nodes) == {"a", "b", "a-2"}
    assert nodes["a"]["layout"]["col"] == 5
    assert nodes["a-2"]["layout"]["col"] == 13
    assert [entry["nodeId"] for entry in rebased.dropped] == ["a"]
    assert [op["id"] for op in rebased.ops[0]] == ["a-2", "a-2"]


def test_undo_after_a_rebase_does_not_bring_back_a_dropped_widget(
    store: Store,
) -> None:
    from superset.commands.canvas import draft as drafts

    dao: Any = drafts.CanvasDAO
    dao.load.return_value = _group_with("c")
    draft = drafts.CreateCanvasDraftCommand(7).run()
    draft, logged = drafts.ApplyCanvasDraftOperationsCommand(
        draft.token,
        0,
        ops({"op": "add", "id": "sales", "widgetType": "chart", "parent": "g"}),
    ).run()
    widget_id = logged[0]["widgetId"]
    moved = {"op": "place", "id": "c", "layout": {"col": 5, "row": 1, "colSpan": 4}}
    drafts.ApplyCanvasDraftOperationsCommand(draft.token, 1, ops(moved)).run()
    theirs = _group_with("c")
    del theirs["nodes"]["g"]
    theirs["root"]["children"] = ["c"]
    _published(dao, theirs, ("g", "tree"))

    rebased = drafts.RebaseCanvasDraftCommand(draft.token, 2).run()
    assert widget_id not in rebased.widgets
    assert [entry["nodeId"] for entry in rebased.dropped] == ["sales"]

    undone = drafts.RewindCanvasDraftCommand(draft.token, rebased.revision).run()

    assert widget_id not in undone.widgets
    assert "sales" not in undone.definition["nodes"]


def test_save_notes_come_from_the_types_of_the_widgets_a_draft_saves(
    widget_types: FakeResolver,
) -> None:
    from superset_core.canvas import StoredWidget
    from superset_core.widgets import Widget

    from superset.commands.canvas import draft as drafts
    from superset.widgets.registry import registry
    from tests.unit_tests.canvas.fixtures import _widget, ChartProps

    def notes(cls: type[Widget], props: dict[str, Any], *, widget_id: str) -> list[str]:
        if props["metric"] == "broken":
            raise RuntimeError("boom")
        if props["metric"] == "silent":
            return None  # type: ignore[return-value]
        return [
            f"  Loads {props['metric']} in {widget_id}  ",
            "",
            "x" * 500,
            *["more"] * 10,
        ]

    registry["noted"] = _widget(
        "noted", controls=ChartProps, save_notes=classmethod(notes)
    )
    definition = empty_definition()
    definition["nodes"] = {
        name: {"widgetId": f"{name}-1"}
        for name in ("app", "plain", "broken", "silent", "gone")
    }
    draft = drafts.CanvasDraft(
        token="t",  # noqa: S106
        owner_id=1,
        canvas=MagicMock(id=7),
        base_revision=1,
        revision=1,
        definition=definition,
        widgets={
            "app-1": StoredWidget("noted", 1, "App", {"metric": "cdn.example.org"}),
            "plain-1": StoredWidget("chart", 1, "Plain", {"metric": "avg"}),
            "broken-1": StoredWidget("noted", 1, "Broken", {"metric": "broken"}),
            # A type that answers with something other than a list loses only
            # its own notes.
            "silent-1": StoredWidget("noted", 1, "Silent", {"metric": "silent"}),
            "gone-1": StoredWidget("missing", 1, "Gone", {}),
            # New and not placed any more, so the commit won't save it.
            "dropped-1": StoredWidget("noted", 1, "Dropped", {"metric": "a"}),
            # Saved before and edited here, then removed from this canvas:
            # the commit still saves it for the canvases that place it.
            "elsewhere-1": StoredWidget(
                "noted", 1, "Elsewhere", {"metric": "b.example.org"}, revision=3
            ),
        },
    )

    [entry, elsewhere] = drafts.save_notes(draft)

    assert entry["widgetId"] == "app-1"
    assert entry["name"] == "App"
    assert entry["notes"][0] == "Loads cdn.example.org in app-1"
    assert len(entry["notes"][1]) == drafts.MAX_SAVE_NOTE_LENGTH
    assert len(entry["notes"]) == drafts.MAX_SAVE_NOTES
    assert elsewhere["widgetId"] == "elsewhere-1"
    assert elsewhere["notes"][0] == "Loads b.example.org in elsewhere-1"
