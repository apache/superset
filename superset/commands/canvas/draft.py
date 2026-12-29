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
"""
Canvas drafts: a private copy of a canvas definition that operations build up
before an explicit commit publishes them, following SIP-231's widget drafts.

A draft lives in the cache that holds Explore's temporary state
(``EXPLORE_FORM_DATA_CACHE_CONFIG``), under an unguessable token, so with a
cache such as Redis behind it editing a draft never writes to the metadata
database; only a commit does. The token locates the draft but never
authorizes it: every use checks that the caller created the draft and can
still edit its canvas. Drafts expire after ``CANVAS_DRAFT_TTL_SECONDS``
without a write, and are deleted on commit.

A principal has at most one open draft per canvas: starting a draft where one
is already open resumes it, so a second tab, or an agent acting for the same
user, works in the draft the first one started rather than beside it.

Widgets the draft creates or changes are held with it too, and saved with the
canvas on commit; a widget created in a draft that is discarded never exists.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any
from uuid import UUID, uuid4

from flask import current_app
from pydantic import TypeAdapter
from superset_core.canvas import StoredWidget

from superset import security_manager
from superset.canvas.definition.ops import (
    current_props,
    FieldGroup,
    named_touches,
    overlapping,
    Touch,
)
from superset.canvas.definition.pending import (
    HidingWidgetResolver,
    pending_from_value,
    pending_to_value,
    PendingWidgetResolver,
)
from superset.canvas.definition.placements import new_placement_id
from superset.canvas.definition.registry import get_widget_resolver, get_widget_types
from superset.canvas.definition.render import render_context
from superset.canvas.definition.schemas import Operation, ROOT_ID
from superset.canvas.definition.scopes import resolve_scopes
from superset.commands.canvas.apply_ops import (
    apply_batches,
    apply_or_raise,
    ApplyCanvasOperationsCommand,
    placement_issues,
    saved_widget_rows,
    widgets_to_write,
)
from superset.commands.canvas.exceptions import (
    CanvasDraftNotFoundError,
    CanvasForbiddenError,
    CanvasNotFoundError,
    DefinitionInvalidError,
    DraftConflictError,
)
from superset.commands.utils import raise_if_managed_externally
from superset.daos.canvas import CanvasDAO
from superset.exceptions import SupersetSecurityException
from superset.extensions import cache_manager
from superset.models.canvas import Canvas
from superset.utils import json
from superset.utils.core import get_user_id

KEY_PREFIX = "canvas_draft:"
# Points at the principal's open draft of a canvas, so starting a draft can
# resume it. Written with the draft and expiring with it.
OPEN_KEY_PREFIX = "canvas_draft_open:"
# How long a draft write may hold the draft's lock before it lapses.
DRAFT_LOCK_TIMEOUT_SECONDS = 30
OPERATIONS = TypeAdapter(list[Operation])


logger = logging.getLogger(__name__)

#: A step read from a draft written before steps were summarised.
_UNKNOWN_STEP: dict[str, Any] = {"by": "user", "changes": []}

#: Who asked for a step. The agent reaches a draft through its own tool, so
#: the two callers are told apart at the door rather than guessed at later.
BY_USER = "user"
BY_AI = "ai"


LAYOUT_OPS = frozenset({"place", "move", "swap"})


def _placed(definition: dict[str, Any]) -> set[str]:
    return {
        node["widgetId"]
        for node in (definition.get("nodes") or {}).values()
        if node.get("widgetId")
    }


def _parent_of(definition: dict[str, Any], node_id: str) -> str:
    """Which container holds ``node_id``, or the root if nothing does."""
    for parent, node in (definition.get("nodes") or {}).items():
        if node_id in (node.get("children") or []):
            return parent
    return ROOT_ID


def _change(
    op: dict[str, Any], before: dict[str, Any], placed: dict[str, dict[str, int]]
) -> dict[str, Any] | None:
    """
    What one operation did, in the words the banner lists it under.

    ``before`` is the definition as it stood when the operation was applied,
    which is the only place a move can be told from a resize: the operation
    carries the layout it asked for, not the one it replaced. ``placed`` is
    where ``before`` resolved each placement, since a stored layout can leave
    its spans to the grid.
    """
    kind = op.get("op")
    node_id = op.get("id")
    if not isinstance(node_id, str):
        return None
    if kind == "move" and op.get("parent") not in (None, _parent_of(before, node_id)):
        # Carried to another grid, which is a move whatever the spans say: a
        # layout is in its own grid's units, so a widget taken from a
        # twelve-column group onto a twenty-four-column canvas has its span
        # doubled to keep the width it had. Compared as numbers that reads as
        # a resize, and the widget came to wear a tag for something nobody
        # did to it.
        return {"kind": "moved", "nodeId": node_id}
    if kind == "add":
        return {"kind": "new", "nodeId": node_id}
    if kind == "remove":
        return {"kind": "removed", "nodeId": node_id}
    if kind in LAYOUT_OPS:
        was = {
            **((before.get("nodes") or {}).get(node_id, {}).get("layout") or {}),
            **placed.get(node_id, {}),
        }
        # A swap carries no layout of its own -- it takes the partner's slot --
        # so it reads as a move, which is what it is. Only the widget that was
        # dragged is listed: the one it changed places with gave way, as the
        # siblings a plain drop pushes aside do.
        now = op.get("layout") or {}
        resized = any(
            span in now and now[span] != was.get(span)
            for span in ("colSpan", "rowSpan")
        )
        return {"kind": "resized" if resized else "moved", "nodeId": node_id}
    # set_props, set_scope, set_settings: the widget itself changed.
    return {"kind": "edited", "nodeId": node_id}


@dataclass
class CanvasDraft:
    token: str
    # The principal that created the draft; only it can use the token.
    owner_id: int | None
    # Authorized request-local model; only its ID is persisted in the cache.
    canvas: Canvas
    # The canvas revision the draft started from; commit requires it unchanged.
    base_revision: int
    # Incremented on every accepted write to the draft.
    revision: int
    definition: dict[str, Any]
    # The operations applied so far that change the canvas, grouped by the
    # request that carried them; commit replays each group as its own batch.
    #
    # The grouping is not bookkeeping: a request's operations are applied
    # together and layout is resolved once for the batch, so an operation in
    # the same request does not see where an earlier one in it pushed the
    # widgets, while one in a later request does. Replaying a flattened log
    # resolves at the wrong boundaries and lays the canvas out differently
    # from the plan that was approved.
    ops: list[list[dict[str, Any]]] = field(default_factory=list)
    # Widgets created or changed so far, by UUID, including new widgets needed
    # to replay earlier operations. Commit saves only new widgets still placed.
    widgets: dict[str, StoredWidget] = field(default_factory=dict)
    # What ``widgets`` held after each group in ``ops``, so undo can put it
    # back. It cannot be replayed: ``add`` rewrites its own logged operation,
    # stripping the widget's type, props and name and leaving a bare UUID, and
    # an edit to a widget's props is not in the log at all (it applies to the
    # widget entity rather than the canvas, so it is never replayed). Entry
    # ``i`` pairs with ``ops[i]``.
    widget_history: list[dict[str, StoredWidget]] = field(default_factory=list)
    # What each group in ``ops`` did, in the same order: who made the request
    # and the change each of its operations was. Recorded when the operations
    # are applied, because telling a move from a resize needs the layout as it
    # stood before them, which a replay of the log no longer has.
    steps: list[dict[str, Any]] = field(default_factory=list)
    # Groups taken off ``ops`` by undo, newest last, each with the widgets it
    # was carrying. Any new write discards them, as a redo stack does.
    undone: list[
        tuple[list[dict[str, Any]], dict[str, StoredWidget], dict[str, Any]]
    ] = field(default_factory=list)
    # Not stored: whether starting a draft returned one already open, the
    # changes a rebase left out because they no longer apply, and whether a
    # rebase carried the draft without checking what it crosses.
    resumed: bool = False
    dropped: list[dict[str, Any]] = field(default_factory=list)
    unchecked: bool = False

    @property
    def can_undo(self) -> bool:
        # Only as far back as the history reaches: a draft written before
        # history was kept has operations but nothing to restore them to.
        return len(self.widget_history) == len(self.ops) and bool(self.ops)

    @property
    def can_redo(self) -> bool:
        return bool(self.undone)

    @property
    def canvas_id(self) -> int:
        return self.canvas.id

    @cached_property
    def _saved_placed(self) -> set[str]:
        # The saved canvas doesn't change under a draft within a request.
        return _placed(CanvasDAO.load(self.canvas))

    def resolver(self) -> PendingWidgetResolver:
        """
        The draft's widgets over the saved ones. A saved widget the draft
        places but the canvas no longer does is read as a version preview
        reads it: only if the user could place it again.
        """
        base = get_widget_resolver()
        returning = _placed(self.definition) - set(self.widgets)
        if returning:
            returning -= self._saved_placed
        if returning and (hidden := returning - base.placeable(returning)):
            base = HidingWidgetResolver(base, hidden)
        return PendingWidgetResolver(base, self.widgets)

    def to_value(self) -> dict[str, Any]:
        return {
            "ownerId": self.owner_id,
            "canvasId": self.canvas_id,
            "baseRevision": self.base_revision,
            "revision": self.revision,
            "definition": self.definition,
            "ops": self.ops,
            # Marks the grouped shape, so a draft written before grouping
            # existed is still readable.
            "opsGrouped": True,
            "widgets": pending_to_value(self.widgets),
            "widgetHistory": [
                pending_to_value(widgets) for widgets in self.widget_history
            ],
            "steps": self.steps,
            "undone": [
                {"ops": ops, "widgets": pending_to_value(widgets), "step": step}
                for ops, widgets, step in self.undone
            ],
        }


def _cache_key(token: str) -> str:
    try:
        return f"{KEY_PREFIX}{UUID(token)}"
    except (TypeError, ValueError) as ex:
        raise CanvasDraftNotFoundError() from ex


def _open_key(owner_id: int, canvas_id: int) -> str:
    return f"{OPEN_KEY_PREFIX}{owner_id}:{canvas_id}"


def _save(draft: CanvasDraft) -> None:
    cache = cache_manager.explore_form_data_cache
    timeout = current_app.config["CANVAS_DRAFT_TTL_SECONDS"]
    # Stored as a JSON string: the Explore cache rewrites dict values on read.
    cache.set(_cache_key(draft.token), json.dumps(draft.to_value()), timeout=timeout)
    if draft.owner_id is None:
        return
    # Kept alive by this draft's writes, and taken back if it lapsed, but never
    # moved off another open draft: resume must keep finding the same one.
    open_key = _open_key(draft.owner_id, draft.canvas_id)
    current = cache.get(open_key)
    if current == draft.token:
        cache.set(open_key, draft.token, timeout=timeout)
    elif current is None:
        cache.add(open_key, draft.token, timeout=timeout)


def _open_draft(canvas: Canvas) -> CanvasDraft | None:
    """The caller's open draft of ``canvas``, if it still has one."""
    if (user_id := get_user_id()) is None:
        return None
    token = cache_manager.explore_form_data_cache.get(_open_key(user_id, canvas.id))
    if not isinstance(token, str):
        return None
    try:
        draft = load_draft(token)
    except CanvasDraftNotFoundError:
        return None
    return draft if draft.canvas_id == canvas.id else None


def has_open_draft(canvas: Canvas) -> bool:
    """Whether the caller has a draft of ``canvas`` open, for the viewer."""
    return _open_draft(canvas) is not None


def open_draft_canvas_ids(canvas_ids: Iterable[int]) -> set[int]:
    """
    Which of ``canvas_ids`` the caller has unsaved changes to, for a list.

    The caller passes only canvases it may edit, so this reads the cache and
    nothing else: two batched reads for the whole page.

    A draft with no steps is skipped: opening one, by Edit or by clicking the
    title, changes nothing yet.
    """
    ids = list(canvas_ids)
    if not ids or (user_id := get_user_id()) is None:
        return set()
    cache = cache_manager.explore_form_data_cache
    tokens = cache.get_many(*(_open_key(user_id, canvas_id) for canvas_id in ids))
    opened = [
        (canvas_id, token)
        for canvas_id, token in zip(ids, tokens, strict=True)
        if isinstance(token, str)
    ]
    if not opened:
        return set()
    raws = cache.get_many(*(_cache_key(token) for _, token in opened))
    found = set()
    for (canvas_id, _), raw in zip(opened, raws, strict=True):
        if not isinstance(raw, str):
            continue
        value = json.loads(raw)
        if (
            value.get("ownerId") == user_id
            and value.get("canvasId") == canvas_id
            and value.get("steps")
        ):
            found.add(canvas_id)
    return found


@contextmanager
def _draft_write_lock(token: str) -> Iterator[None]:
    """
    Hold the draft's write lock while it is read, changed and saved again.

    A write is a read-modify-write of the cache entry, so two of them based on
    the same revision would otherwise both pass the revision check and the
    second save would drop the first one's operations. Held, the second sees
    the revision the first wrote and gets the usual conflict. A writer that
    finds the lock taken is refused the same way rather than kept waiting.
    """
    cache = cache_manager.explore_form_data_cache
    lock_key = f"{_cache_key(token)}:lock"
    holder = uuid4().hex
    if not cache.add(lock_key, holder, timeout=DRAFT_LOCK_TIMEOUT_SECONDS):
        draft = load_draft(token)
        raise DraftConflictError(draft.revision, draft_revision=draft.revision)
    try:
        yield
    finally:
        # Not a compare-and-delete, which the cache has no primitive for; the
        # timeout is far longer than a write takes, so another holder's lock
        # is not dropped in practice.
        if cache.get(lock_key) == holder:
            cache.delete(lock_key)


def _editable_canvas(canvas_ref: int | str) -> Canvas:
    canvas = CanvasDAO.find_by_id_or_uuid(str(canvas_ref))
    if canvas is None:
        raise CanvasNotFoundError()
    try:
        security_manager.raise_for_editorship(canvas)
    except SupersetSecurityException as ex:
        raise CanvasForbiddenError() from ex
    return canvas


def load_draft(token: str) -> CanvasDraft:
    """
    The caller's draft for ``token``. Any other principal's draft, an expired
    or unknown token, or a canvas the caller can no longer edit all look the
    same: not found, or forbidden for the canvas.
    """
    raw = cache_manager.explore_form_data_cache.get(_cache_key(token))
    if not isinstance(raw, str):
        raise CanvasDraftNotFoundError()
    value = json.loads(raw)
    if value.get("ownerId") is None or value["ownerId"] != get_user_id():
        raise CanvasDraftNotFoundError()
    canvas = _editable_canvas(value["canvasId"])
    return CanvasDraft(
        token=token,
        owner_id=value["ownerId"],
        canvas=canvas,
        base_revision=value["baseRevision"],
        revision=value["revision"],
        definition=value["definition"],
        ops=_op_groups(value),
        widgets=pending_from_value(value.get("widgets") or {}),
        # Absent on a draft written before history was kept, which leaves
        # undo unavailable on it rather than wrong.
        widget_history=[
            pending_from_value(widgets) for widgets in value.get("widgetHistory") or []
        ],
        # Absent on a draft written before steps were summarised, which
        # leaves its banner without a list rather than with a wrong one.
        steps=value.get("steps") or [],
        undone=[
            (
                entry["ops"],
                pending_from_value(entry.get("widgets") or {}),
                entry.get("step") or _UNKNOWN_STEP,
            )
            for entry in value.get("undone") or []
        ],
    )


def _op_groups(value: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """
    The stored operation log as request groups.

    A draft written before the log was grouped holds a flat list. It is read
    as a single group, which is how such a draft was replayed when it was
    written; drafts are short-lived cache entries, so this only has to cover
    the ones open across a deploy.
    """
    ops = value["ops"]
    if value.get("opsGrouped"):
        return ops
    return [ops] if ops else []


def draft_payload(draft: CanvasDraft, resolved: bool = True) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "canvasId": draft.canvas_id,
        "baseRevision": draft.base_revision,
        "revision": draft.revision,
        "definition": draft.definition,
        # Whether the toolbar's undo and redo have anything to do.
        "canUndo": draft.can_undo,
        "canRedo": draft.can_redo,
        # What the banner lists, newest first: one entry per change, carrying
        # who made it. The widget's name is not repeated here -- the response
        # already carries ``titles``, keyed by the same node id.
        "changes": [
            {**change, "by": step.get("by", BY_USER)}
            for step in reversed(draft.steps)
            for change in reversed(step.get("changes") or [])
        ],
        # Whether the user has done anything, which is not the same as whether
        # anything is *listed*: an operation with no node to name it after --
        # a canvas setting, say -- is a step that took effect and leaves
        # ``changes`` empty. Saving is offered on this rather than on the list,
        # or a draft that only changed a setting could never be saved. Undo
        # takes a step back off, so undoing to the start empties this too.
        "empty": not draft.steps,
        # A draft only loads for someone who may edit its canvas
        # (``load_draft`` -> ``_editable_canvas``), so object editorship is
        # already settled and only the route-level permission is left. Named
        # as on the definition response, so a client gates its editing
        # affordances the same way on either surface.
        "canEdit": security_manager.can_access("can_write", "Canvas"),
    }
    if resolved:
        resolver = draft.resolver()
        payload.update(resolve_scopes(draft.definition, resolver=resolver))
        payload.update(render_context(draft.definition, resolver=resolver))
    return payload


#: What one widget can put in front of the editor before a save.
MAX_SAVE_NOTES = 5
MAX_SAVE_NOTE_LENGTH = 300


def save_notes(draft: CanvasDraft) -> list[dict[str, Any]]:
    """
    The notes each widget the draft would save gives its editor before they
    save (``Widget.save_notes``). Commit saves every changed widget, placed
    here or not, but only the new widgets still placed. A type that is gone,
    props it can't upgrade, or a type that fails to answer give none: the
    notes are information, and saving checks the widgets itself.
    """
    placed = {node.get("widgetId") for node in draft.definition["nodes"].values()}
    widget_types = get_widget_types()
    result: list[dict[str, Any]] = []
    for widget_id, stored in draft.widgets.items():
        widget = widget_types.get(stored.widget_type)
        if widget is None or (stored.revision is None and widget_id not in placed):
            continue
        try:
            props = current_props(widget, stored.props, stored.schema_version)
            notes = widget.save_notes(props, widget_id=widget_id)
            if not isinstance(notes, (list, tuple)):
                raise TypeError(f"save_notes gave {type(notes).__name__}, not a list")
        except Exception:  # pylint: disable=broad-except
            logger.exception("Widget type %s gave no save notes", stored.widget_type)
            continue
        notes = [
            note.strip()[:MAX_SAVE_NOTE_LENGTH]
            for note in notes
            if isinstance(note, str) and note.strip()
        ][:MAX_SAVE_NOTES]
        if notes:
            result.append({"widgetId": widget_id, "name": stored.name, "notes": notes})
    return sorted(result, key=lambda entry: (entry["name"], entry["widgetId"]))


class CreateCanvasDraftCommand:
    """
    Start a draft from a canvas's current definition, or resume the caller's
    open draft of it. A resumed draft whose canvas has moved on is rebased onto
    it first, so either way the draft returned can be committed.
    """

    def __init__(self, canvas_ref: int | str) -> None:
        self._canvas_ref = canvas_ref

    def run(self) -> CanvasDraft:
        canvas = _editable_canvas(self._canvas_ref)
        # Refused here too, so nobody builds a draft that commit would reject.
        raise_if_managed_externally(canvas, CanvasForbiddenError)
        if (draft := _open_draft(canvas)) is not None:
            return _resume(draft, canvas)
        draft = CanvasDraft(
            token=str(uuid4()),
            owner_id=get_user_id(),
            canvas=canvas,
            base_revision=canvas.revision,
            revision=0,
            definition=CanvasDAO.load(canvas),
        )
        _save(draft)
        if draft.owner_id is None:
            return draft
        cache = cache_manager.explore_form_data_cache
        open_key = _open_key(draft.owner_id, draft.canvas_id)
        if (claimed := cache.get(open_key)) == draft.token:
            return draft
        # Another start for the same user and canvas got there first.
        if (other := _open_draft(canvas)) is not None:
            cache.delete(_cache_key(draft.token))
            return _resume(other, canvas)
        # What it claimed has lapsed. Taken as the first claim is, so of two
        # starts that both find it lapsed one wins and the other resumes it.
        if cache.get(open_key) == claimed:
            cache.delete(open_key)
        timeout = current_app.config["CANVAS_DRAFT_TTL_SECONDS"]
        if not cache.add(open_key, draft.token, timeout=timeout) and (
            other := _open_draft(canvas)
        ):
            cache.delete(_cache_key(draft.token))
            return _resume(other, canvas)
        return draft


def _resume(draft: CanvasDraft, canvas: Canvas) -> CanvasDraft:
    """
    ``draft`` resumed, rebased first if its canvas has moved on or a widget it
    changed was saved elsewhere.
    """
    if draft.base_revision != canvas.revision or saved_widget_rows(draft.widgets)[1]:
        try:
            draft = RebaseCanvasDraftCommand(draft.token, draft.revision).run()
        except DraftConflictError:
            # Another write holds the draft; commit will rebase later.
            pass
    draft.resumed = True
    return draft


class ApplyCanvasDraftOperationsCommand:
    """
    Apply operations to a draft, validated as they would be on the canvas.
    The write must be based on the draft's current revision.
    """

    def __init__(
        self,
        token: str,
        revision: int,
        ops: list[Operation],
        by: str = BY_USER,
    ) -> None:
        self._token = token
        self._revision = revision
        self._ops = ops
        self._by = by

    def run(self) -> tuple[CanvasDraft, list[dict[str, Any]]]:
        with _draft_write_lock(self._token):
            return self._run()

    def _run(self) -> tuple[CanvasDraft, list[dict[str, Any]]]:
        draft = load_draft(self._token)
        if self._revision != draft.revision:
            raise DraftConflictError(draft.revision, draft_revision=draft.revision)
        resolver = draft.resolver()
        if issues := placement_issues(self._ops, resolver):
            raise DefinitionInvalidError(
                "The operations add widgets that cannot be placed", issues=issues
            )
        before = draft.definition
        definition, applied = apply_or_raise(
            draft.definition, self._ops, draft.widgets, keep_unplaced=True
        )
        logged = [operation.op for operation in applied]
        # Summarised against the definition as it stood, before it is
        # replaced: a resize is only a resize next to the span it replaced.
        placed = (
            render_context(before, resolver=resolver)["placements"]
            if any(op.op.get("op") in LAYOUT_OPS for op in applied)
            else {}
        )
        changes = [
            change
            for operation in applied
            if (change := _change(operation.op, before, placed)) is not None
        ]
        draft.definition = definition
        # One group per request, so the replay resolves where this did, and
        # one undo step per request to match.
        #
        # The group is appended even when nothing in it replays. A request can
        # change only a widget's props, which applies to the widget entity
        # rather than to the canvas; the group is then empty and replays as a
        # no-op, but it still marks a step the user took, and the widgets
        # beside it are what undo puts back.
        draft.ops = [*draft.ops, [a.op for a in applied if a.replay]]
        draft.widget_history = [*draft.widget_history, dict(draft.widgets)]
        draft.steps = [*draft.steps, {"by": self._by, "changes": changes}]
        # A new step discards anything undone, as a redo stack does.
        draft.undone = []
        draft.revision += 1
        _save(draft)
        return draft, logged


@dataclass(frozen=True)
class CommitResult:
    """The revision written by a commit, or observed while closing an empty draft."""

    revision: int


class RewindCanvasDraftCommand:
    """
    Step a draft back or forward through the requests that built it.

    One request is one step: the operations it carried are a group in ``ops``,
    and the widgets it left behind are the matching entry in
    ``widget_history``. Undo takes the last group off and rebuilds the
    definition by replaying what remains; redo puts it back.

    Rebuilt rather than reversed. No operation records the state it replaced,
    several are applied with values the server chooses (a minted widget id, a
    derived layout, the reordering a drop does to its siblings), and ``remove``
    takes a whole subtree with it. Replaying a prefix needs none of that, and
    it resolves layout at the same request boundaries the draft did -- which is
    the thing the commit path already goes out of its way to preserve.
    """

    def __init__(self, token: str, revision: int, forward: bool = False) -> None:
        self._token = token
        self._revision = revision
        self._forward = forward

    def run(self) -> CanvasDraft:
        with _draft_write_lock(self._token):
            return self._run()

    def _run(self) -> CanvasDraft:
        draft = load_draft(self._token)
        if self._revision != draft.revision:
            raise DraftConflictError(draft.revision)
        # Replaying starts from the canvas as it was when the draft began, so
        # the canvas must still be there. A draft whose canvas has moved on
        # cannot be published either, so this refuses no more than commit does.
        canvas = _editable_canvas(draft.canvas_id)
        if canvas.revision != draft.base_revision:
            raise DraftConflictError(draft.revision, canvas_changed=True)

        if self._forward:
            if not draft.can_redo:
                return draft
            group, widgets, step = draft.undone[-1]
            draft.undone = draft.undone[:-1]
            draft.ops = [*draft.ops, group]
            draft.widget_history = [*draft.widget_history, widgets]
            draft.steps = [*draft.steps, step]
        else:
            if not draft.can_undo:
                return draft
            draft.undone = [
                *draft.undone,
                (
                    draft.ops[-1],
                    draft.widget_history[-1],
                    draft.steps[-1] if draft.steps else _UNKNOWN_STEP,
                ),
            ]
            draft.ops = draft.ops[:-1]
            draft.widget_history = draft.widget_history[:-1]
            draft.steps = draft.steps[:-1]

        # The widgets a step left behind, not something replay could produce:
        # the log says which widget a placement holds, never what it is.
        draft.widgets = dict(draft.widget_history[-1]) if draft.widget_history else {}
        batches = [OPERATIONS.validate_python(group) for group in draft.ops]
        draft.definition, _ = apply_batches(
            CanvasDAO.load(canvas), batches, draft.widgets, keep_unplaced=True
        )
        # Forward, like every other write: the revision is what concurrent
        # writers compare against, so stepping back must still move it on.
        draft.revision += 1
        _save(draft)
        return draft


class RebaseCanvasDraftCommand:
    """
    Carry a draft onto the canvas as it is published now.

    A commit is refused once the canvas has moved on since the draft started.
    This replays the draft's requests on the latest canvas instead, as commit
    would, one request at a time so layout resolves where the draft resolved
    it. An operation that no longer applies -- its widget was removed, say --
    is left out and listed in ``dropped``; the rest are kept. So is an edit to
    a widget somebody saved since: the draft reads their widget instead. The
    result is a new draft revision for the editor to review before committing,
    so nothing is published that its author has not seen.

    When the operation log no longer reaches back to the draft -- the canvas
    was restored to an earlier version, or the draft is older than the log --
    there is nothing to check the draft's changes against, so they are all
    carried and the draft is marked ``unchecked`` for its editor to review.
    """

    def __init__(self, token: str, revision: int) -> None:
        self._token = token
        self._revision = revision

    def run(self) -> CanvasDraft:
        with _draft_write_lock(self._token):
            return self._run()

    def _run(self) -> CanvasDraft:
        draft = load_draft(self._token)
        if self._revision != draft.revision:
            raise DraftConflictError(draft.revision, draft_revision=draft.revision)
        canvas = draft.canvas
        moved = canvas.revision != draft.base_revision
        # A widget saved elsewhere leaves the canvas revision where it was.
        if not moved and not saved_widget_rows(draft.widgets)[1]:
            return draft

        # Named as the draft showed them, since a dropped widget may be gone
        # from the canvas the draft is moving onto.
        titles = render_context(draft.definition, resolver=draft.resolver())["titles"]
        # A draft with nothing to carry onto the canvas needs no log to do it.
        published = (
            _published_touches(canvas, draft.base_revision)
            if moved and (any(draft.ops) or draft.widgets)
            else []
        )
        unchecked = published is None
        definition = CanvasDAO.load(canvas)
        # Every id either side uses, so a renamed placement takes neither.
        taken = set(definition.get("nodes") or {}) | set(
            draft.definition.get("nodes") or {}
        )
        renames: dict[str, str] = {}
        # Placements this draft added, which the published log can't name.
        own: set[str] = set()
        aligned = len(draft.steps) == len(draft.ops)
        ops: list[list[dict[str, Any]]] = []
        steps: list[dict[str, Any]] = []
        dropped: list[dict[str, Any]] = []
        lost_widgets: set[str] = set()
        for index, group in enumerate(draft.ops):
            kept, lost = _carried(
                group, definition, published or [], renames, taken, own
            )
            while True:
                try:
                    definition, _ = apply_or_raise(
                        definition,
                        OPERATIONS.validate_python(kept),
                        draft.widgets,
                        keep_unplaced=True,
                    )
                    break
                except DefinitionInvalidError as ex:
                    reason = ex.issues[0].message if ex.issues else str(ex.message)
                    at = ex.operation_index
                    if at is None or not kept:
                        # An invalid result no one operation is blamed for
                        # leaves the rest of the request out with it.
                        lost += [{"op": op, "reason": reason} for op in kept]
                        kept = []
                        break
                    lost.append({"op": kept.pop(at), "reason": reason})
            ops.append(kept)
            original = {new: old for old, new in renames.items()}
            gone = {entry["op"].get("id") for entry in lost}
            lost_widgets |= {
                entry["op"]["widgetId"]
                for entry in lost
                if entry["op"].get("op") == "add" and entry["op"].get("widgetId")
            }
            dropped += [
                {
                    "op": entry["op"].get("op"),
                    "nodeId": entry["op"].get("id"),
                    "title": titles.get(
                        original.get(entry["op"].get("id"), entry["op"].get("id"))
                    ),
                    "reason": entry["reason"],
                }
                for entry in lost
            ]
            if aligned:
                step = draft.steps[index]
                changes = [
                    {**change, "nodeId": renames.get(node_id, node_id)}
                    if (node_id := change.get("nodeId")) in renames
                    else change
                    for change in step.get("changes") or []
                ]
                steps.append(
                    {
                        **step,
                        "changes": [
                            change
                            for change in changes
                            if change.get("nodeId") not in gone
                        ],
                    }
                )

        # A widget only a dropped ``add`` placed has nothing left to publish.
        still_used = _placed(definition) | {
            op["widgetId"] for group in ops for op in group if op.get("widgetId")
        }
        unused = lost_widgets - still_used
        unused |= _stale_widget_edits(draft, definition, titles, dropped, steps)
        draft.widgets = {k: v for k, v in draft.widgets.items() if k not in unused}
        # Undo restores widgets from here, so they leave the history too.
        draft.widget_history = [
            {k: v for k, v in widgets.items() if k not in unused}
            for widgets in draft.widget_history
        ]
        draft.definition = definition
        draft.ops = ops
        if aligned:
            draft.steps = steps
        draft.base_revision = canvas.revision
        # Redo would replay groups built on the old canvas.
        draft.undone = []
        draft.revision += 1
        draft.dropped = dropped
        draft.unchecked = unchecked
        _save(draft)
        return draft


CHANGED_ELSEWHERE = "changed by someone else since this draft started"


def _stale_widget_edits(
    draft: CanvasDraft,
    definition: dict[str, Any],
    titles: dict[str, Any],
    dropped: list[dict[str, Any]],
    steps: list[dict[str, Any]],
) -> set[str]:
    """
    The widgets the draft changed that somebody saved since it took its copy,
    with other content. Publishing the copy would undo their save, so each is
    listed in ``dropped``, its edits leave ``steps``, and the draft reads their
    widget in its place. The widget's revision and content say so, log or no
    log.
    """
    _, stale = saved_widget_rows(draft.widgets)
    for widget_id in stale:
        holders = [
            node_id
            for node_id, node in definition["nodes"].items()
            if node.get("widgetId") == widget_id
        ]
        dropped.append(
            {
                "op": "edit",
                "nodeId": holders[0] if holders else None,
                "title": titles.get(holders[0]) if holders else None,
                "reason": CHANGED_ELSEWHERE,
            }
        )
        for step in steps:
            step["changes"] = [
                change
                for change in step["changes"]
                if change.get("nodeId") not in holders
                or change.get("kind") not in ("edited", "renamed")
            ]
    return set(stale)


def _published_touches(canvas: Canvas, base_revision: int) -> list[Touch] | None:
    """
    What was published on ``canvas`` since ``base_revision``, read from the
    operation log, or ``None`` when the log no longer reaches back that far:
    a version was restored, which starts the log over, or the draft outlived
    the log's retention. Nothing then says what the draft's changes cross.
    """
    oldest = CanvasDAO.oldest_logged_revision(canvas.id)
    if oldest is None or oldest > base_revision + 1:
        return None
    return [
        Touch(node_id, FieldGroup(group))
        for row in CanvasDAO.ops_since(canvas.id, base_revision, until=canvas.revision)
        for node_id, group in row.touched_pairs
    ]


def _carried(
    group: list[dict[str, Any]],
    definition: dict[str, Any],
    published: list[Touch],
    renames: dict[str, str],
    taken: set[str],
    own: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    One request's operations as they carry onto ``definition``, and those left
    out because they change what was published since the draft started.

    Placement ids are made from widget names, so a placement the draft added
    and one published since often share an id. The draft's is given a new one,
    recorded in ``renames`` for the requests after it, so its operations stay
    on its own placement rather than landing on the other one.
    """
    present = set(definition.get("nodes") or {})
    kept: list[dict[str, Any]] = []
    lost: list[dict[str, Any]] = []
    for raw in group:
        op = _renamed(raw, renames)
        node_id = op.get("id")
        if op.get("op") == "add" and isinstance(node_id, str) and node_id in present:
            renames[node_id] = new_placement_id(node_id, taken)
            op = _renamed(op, {node_id: renames[node_id]})
            node_id = op["id"]
        touches = [t for t in _touches(op, definition) if t.node_id not in own]
        if overlapping(published, touches):
            # Left out, so what it would have removed is still there.
            lost.append({"op": op, "reason": CHANGED_ELSEWHERE})
            continue
        if op.get("op") == "remove":
            present.discard(node_id)
        elif op.get("op") == "add" and isinstance(node_id, str):
            taken.add(node_id)
            present.add(node_id)
            own.add(node_id)
        kept.append(op)
    return kept, lost


def _touches(op: dict[str, Any], definition: dict[str, Any]) -> list[Touch]:
    """
    What ``op`` touches on ``definition``. A removal takes its whole subtree,
    which may hold placements published into it since.
    """
    touches = named_touches(OPERATIONS.validate_python([op]))
    if op.get("op") == "remove":
        nodes = definition.get("nodes") or {}
        stack = list((nodes.get(op.get("id")) or {}).get("children") or [])
        while stack:
            child = stack.pop()
            touches.append(Touch(child, FieldGroup.TREE))
            stack.extend((nodes.get(child) or {}).get("children") or [])
    return touches


def _renamed(op: dict[str, Any], renames: dict[str, str]) -> dict[str, Any]:
    """``op`` with every placement id it names mapped through ``renames``."""
    if not renames:
        return op

    def ids(values: Any) -> Any:
        return (
            [renames.get(v, v) for v in values] if isinstance(values, list) else values
        )

    op = {
        **op,
        **{
            key: renames[op[key]]
            for key in ("id", "parent", "partner")
            if op.get(key) in renames
        },
    }
    if isinstance(scope := op.get("scope"), dict):
        op["scope"] = {
            **scope,
            **{key: ids(scope[key]) for key in ("targets", "exclude") if key in scope},
        }
    if isinstance(value := op.get("value"), dict):
        op["value"] = {
            **value,
            **{
                key: ids(value[key])
                for key in ("exempt", "hiddenTitles")
                if key in value
            },
        }
    return op


class CommitCanvasDraftCommand:
    """
    Publish a draft: save its widgets and replay its operations on the canvas,
    neither of which may have changed since the draft started, then delete the
    draft.
    """

    def __init__(self, token: str, revision: int) -> None:
        self._token = token
        self._revision = revision

    def run(self) -> CommitResult:
        with _draft_write_lock(self._token):
            return self._run()

    def _run(self) -> CommitResult:
        draft = load_draft(self._token)
        if self._revision != draft.revision:
            raise DraftConflictError(draft.revision, draft_revision=draft.revision)
        # A rebase can leave every request empty; that publishes nothing. So
        # does a draft whose widgets were all saved elsewhere as it has them.
        widgets = widgets_to_write(draft.widgets)
        if any(draft.ops) or widgets:
            batches = [OPERATIONS.validate_python(group) for group in draft.ops]
            try:
                applied = ApplyCanvasOperationsCommand(
                    draft.canvas_id,
                    draft.base_revision,
                    [op for batch in batches for op in batch],
                    strict=True,
                    widgets=widgets,
                    # Replayed a request at a time, resolving layout once per
                    # request as the draft did. Replaying the whole log as one
                    # batch, or an operation at a time, resolves at boundaries
                    # the draft never used and lays the canvas out differently
                    # from the plan that was approved.
                    batches=batches,
                ).run()
            except DraftConflictError as ex:
                ex.draft_revision = draft.revision
                raise
            result = CommitResult(applied.revision)
        else:
            result = CommitResult(_editable_canvas(draft.canvas_id).revision)
        _discard(self._token)
        return result


class DeleteCanvasDraftCommand:
    """Discard a draft."""

    def __init__(self, token: str) -> None:
        self._token = token

    def run(self) -> CanvasDraft:
        # Under the write lock, or a write in flight saves the draft again
        # after it was discarded.
        with _draft_write_lock(self._token):
            return _discard(self._token)


def _discard(token: str) -> CanvasDraft:
    draft = load_draft(token)
    cache = cache_manager.explore_form_data_cache
    cache.delete(_cache_key(token))
    if draft.owner_id is not None:
        open_key = _open_key(draft.owner_id, draft.canvas_id)
        if cache.get(open_key) == token:
            cache.delete(open_key)
    return draft
