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
Applying operations to a canvas.

Operations are the only way a stored canvas changes. Each applied operation
reports what it touched as ``(node id, field group)`` pairs; the command layer
logs them per revision and rejects a write whose touches overlap a change made
since the revision the caller last saw (see ``overlapping``).
"""

from __future__ import annotations

import copy
import dataclasses
import logging
from collections.abc import Callable, Container, Iterable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from superset_core.canvas import GridPlacement, StoredWidget, WidgetResolver
from superset_core.widgets import PropsVersionError, Widget

from superset.canvas.data import SEMANTIC_VIEW, Source, SOURCE_KEYS, TABLE
from superset.canvas.definition.grid import (
    compact,
    drop_into_row,
    place_index,
    Rect,
    resolve_grid,
    SpanLimits,
    swap_places,
)
from superset.canvas.definition.pending import PendingWidgetResolver
from superset.canvas.definition.placements import (
    new_placement_id,
    placement_types,
    row_limits,
    upgrade_inline_props,
)
from superset.canvas.definition.registry import (
    get_widget_resolver,
    get_widget_types,
    WidgetTypes,
)
from superset.canvas.definition.schemas import (
    AddOp,
    MoveOp,
    Operation,
    PlaceOp,
    RemoveOp,
    RenameOp,
    ROOT_ID,
    SCOPE_FIELDS,
    SetPropsOp,
    SetScopeOp,
    SetSettingsOp,
    SETTINGS_ID,
    SwapOp,
    TidyOp,
)
from superset.canvas.definition.validation import (
    DefinitionValidationError,
    Issue,
    normalize_definition,
    pointer,
)
from superset.widgets.format_validation import control_value_errors

logger = logging.getLogger(__name__)


class FieldGroup(str, Enum):
    # Existence and position in the tree; overlaps with every other group.
    TREE = "tree"
    LAYOUT = "layout"
    # A structural widget's props, or those of the widget a placement holds.
    PROPS = "props"
    # A node's scope override, per kind.
    FILTER_SCOPE = "filterScope"
    CROSS_FILTER_SCOPE = "crossFilterScope"
    CUSTOMIZATION_SCOPE = "customizationScope"
    # Sections of the canvas settings, touched on ``SETTINGS_ID``.
    REFRESH = "refresh"
    COLORS = "colors"
    DISPLAY = "display"
    CROSS_FILTERS = "crossFilters"


SCOPE_GROUPS = {
    "filter": FieldGroup.FILTER_SCOPE,
    "crossFilter": FieldGroup.CROSS_FILTER_SCOPE,
    "customization": FieldGroup.CUSTOMIZATION_SCOPE,
}


@dataclass(frozen=True)
class Touch:
    node_id: str
    group: FieldGroup


@dataclass
class AppliedOperation:
    # The operation as logged; ``add`` always carries the new node's id, and
    # the UUID of a widget it created.
    op: dict[str, Any]
    touched: list[Touch] = field(default_factory=list)
    # Whether replaying ``op`` changes the canvas. A widget's props are saved
    # with the widget instead, so an operation that only changed them is not
    # logged or replayed.
    replay: bool = True


class OperationError(ValueError):
    def __init__(self, index: int, message: str) -> None:
        self.index = index
        self.message = message
        super().__init__(f"operation {index}: {message}")


def current_props(
    widget: type[Widget],
    props: dict[str, Any],
    version: int | None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Upgrade props, preserving opt-in compatibility fields omitted by a writer."""
    try:
        upgraded = widget.upgrade_props(props, version or widget.schema_version)
    except PropsVersionError as ex:
        raise ValueError(str(ex)) from ex
    if previous is not None:
        upgraded = dict(upgraded)
        for name, model_field in widget.controls_class.model_fields.items():
            extra = model_field.json_schema_extra
            key = model_field.alias or name
            if (
                isinstance(extra, dict)
                and extra.get("x-preserve-on-omit")
                and key not in upgraded
                and name not in upgraded
                and key in previous
            ):
                upgraded[key] = previous[key]
    return widget.normalize_control_values(upgraded)


def saved_props(
    widget: type[Widget], props: dict[str, Any], version: int | None
) -> dict[str, Any]:
    """
    Stored props to compare a write against, at ``widget``'s current version.

    Props that can't be upgraded (a newer version, or a failing migrator) are
    kept as stored, as ``upgrade_props`` asks of callers, so a full
    replacement can still repair them.
    """
    try:
        return current_props(widget, props, version)
    except ValueError:
        return props


def bound_sources(props: dict[str, Any]) -> dict[Source, tuple[str, ...]]:
    """
    The datasets and semantic views ``props`` query, with where each is named.

    Raises ``ValueError`` for an id that isn't a plain integer: the data path
    would still run ``17.0`` or ``"17"`` as source 17, so letting one through
    here would skip the access check for it.
    """
    bound: dict[Source, tuple[str, ...]] = {}
    for path, source in (((), props), (("dataBinding",), props.get("dataBinding"))):
        if not isinstance(source, dict):
            continue
        for key, source_type in SOURCE_KEYS.items():
            value = source.get(key)
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"{key} must be an integer, not {value!r}")
            bound.setdefault(Source(source_type, value), (*path, key))
    return bound


def unreadable_datasets(dataset_ids: Iterable[int]) -> set[int]:
    """Those of ``dataset_ids`` that don't exist or the current user can't read."""
    # pylint: disable=import-outside-toplevel
    from superset import db, security_manager
    from superset.connectors.sqla.models import SqlaTable

    wanted = set(dataset_ids)
    if not wanted:
        return set()
    found = {
        dataset.id: dataset
        for dataset in db.session.query(SqlaTable).filter(SqlaTable.id.in_(wanted))  # type: ignore[attr-defined,unused-ignore]
    }
    return {
        dataset_id
        for dataset_id in wanted
        if dataset_id not in found
        or not security_manager.can_access_datasource(found[dataset_id])
    }


def unreadable_semantic_views(view_ids: Iterable[int]) -> set[int]:
    """Those of ``view_ids`` that don't exist or the current user can't read.

    All of them while semantic layers are disabled: the data path refuses a
    semantic view then too.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.exceptions import SupersetSecurityException
    from superset.semantic_layers.access import is_semantic_layers_enabled
    from superset.semantic_layers.models import SemanticView

    wanted = set(view_ids)
    if not wanted or not is_semantic_layers_enabled():
        return wanted
    readable: set[int] = set()
    for view in db.session.query(SemanticView).filter(SemanticView.id.in_(wanted)):
        try:
            view.raise_for_access()
        except SupersetSecurityException:
            continue
        readable.add(view.id)
    return wanted - readable


def unsupported_semantic_views(view_ids: Iterable[int]) -> dict[int, str]:
    """
    Those of ``view_ids`` whose semantic layer provider is not installed
    here, with the provider's type. Such a view is listed and bound like any
    other, then every query on it fails, so binding one is refused up front.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.semantic_layers.models import SemanticView
    from superset.semantic_layers.registry import registry

    wanted = set(view_ids)
    if not wanted:
        return {}
    return {
        view.id: view.semantic_layer.type
        for view in db.session.query(SemanticView).filter(SemanticView.id.in_(wanted))
        if view.semantic_layer.type not in registry
    }


def installed_semantic_providers() -> list[str]:
    """The semantic layer provider types installed here, by name."""
    # pylint: disable=import-outside-toplevel
    from superset.semantic_layers.registry import registry

    return sorted(registry)


def unsupported_bindings(props: dict[str, Any]) -> dict[tuple[str, ...], str]:
    """
    For each semantic view ``props`` binds whose provider is not installed,
    the path that names it and a message saying which providers are.
    """
    bound = bound_sources(props)
    view_ids = {source.id for source in bound if source.type == SEMANTIC_VIEW}
    unsupported = unsupported_semantic_views(view_ids)
    if not unsupported:
        return {}
    installed = ", ".join(installed_semantic_providers()) or "none"
    return {
        bound[Source(SEMANTIC_VIEW, view_id)]: (
            f"semantic view {view_id} uses the {provider!r} provider, which is "
            f"not installed here; installed providers: {installed}"
        )
        for view_id, provider in unsupported.items()
    }


def current_selection_version(view_id: int) -> str | None:
    """
    The selection version a versioned semantic view takes now, when the
    current user can read it; ``None`` for an unversioned, unreadable or
    missing view, and for every view while semantic layers are disabled.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.semantic_layers.access import is_semantic_layers_enabled
    from superset.semantic_layers.models import SemanticView

    if not is_semantic_layers_enabled():
        return None
    view = db.session.get(SemanticView, view_id)
    if view is None:
        return None
    try:
        view.raise_for_access()
        version = view.implementation.selection_identity_version
    except Exception:  # pylint: disable=broad-except
        # Unreadable, or its provider is gone or failing: the query will say.
        logger.info("Not reading the selection version of semantic view %s", view_id)
        return None
    return version if isinstance(version, str) else None


def _selected_members(source: dict[str, Any]) -> dict[str, Any]:
    """What a binding or a filter picks from its view, which its selection
    version vouches for: a binding's metrics, dimensions, filters and sorting,
    or a filter's column."""
    return {
        key: source.get(key)
        for key in ("metrics", "dimensions", "filters", "orderBy", "column")
    }


def with_selection_versions(
    props: dict[str, Any], previous: dict[str, Any] | None = None
) -> dict[str, Any]:
    """
    ``props`` with each versioned semantic view it binds without a selection
    version stamped with a version. A versioned view refuses a query without
    the version its members were selected under, so a new binding written
    without one, by hand or by an agent, runs as one written with the version
    ``list_metrics`` returned. A version that is set is kept: it says which
    members the binding meant, which the host can't know better. So is the one
    ``previous`` held for the same view: a write that omits it must not mark
    a binding made under an older version as current. For the same reason a
    binding ``previous`` held for the same view without a version takes the
    current one only when the write picks its members again, never on a
    retitle.
    """
    stamped = dict(props)
    for key in (None, "dataBinding"):
        source = stamped if key is None else stamped.get(key)
        if not isinstance(source, dict):
            continue
        view_id = source.get("semanticViewId")
        if not isinstance(view_id, int) or isinstance(view_id, bool):
            continue
        if source.get("semanticSelectionVersion") is not None:
            continue
        before = previous if key is None else (previous or {}).get(key)
        if isinstance(before, dict) and before.get("semanticViewId") == view_id:
            version = before.get("semanticSelectionVersion")
            picked = _selected_members(source) != _selected_members(before)
        else:
            version, picked = None, True
        if version is None and picked:
            version = current_selection_version(view_id)
        if version is None:
            continue
        if key is None:
            stamped["semanticSelectionVersion"] = version
        else:
            stamped[key] = {**source, "semanticSelectionVersion": version}
    return stamped


def newly_unreadable(
    props: dict[str, Any], previous: dict[str, Any] | None
) -> dict[Source, tuple[str, ...]]:
    """
    Sources ``props`` binds that the user can't read, unless only the title
    changed from ``previous``.

    Every other prop counts as part of the binding: its metrics and filters are
    SQL run as every viewer, and the rest (a markdown template, a chart option)
    decides where the rows end up. Someone retitling a widget another editor
    bound doesn't need access to its dataset.
    """
    bound = bound_sources(props)
    if not bound or retitled_only(props, previous):
        return {}
    ids = {
        source_type: {source.id for source in bound if source.type == source_type}
        for source_type in (TABLE, SEMANTIC_VIEW)
    }
    denied = {
        *(Source(TABLE, i) for i in unreadable_datasets(ids[TABLE])),
        *(
            Source(SEMANTIC_VIEW, i)
            for i in unreadable_semantic_views(ids[SEMANTIC_VIEW])
        ),
    }
    return {source: bound[source] for source in denied}


def _without_title(props: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in props.items() if key != "title"}


def retitled_only(props: dict[str, Any], previous: dict[str, Any] | None) -> bool:
    """Whether ``props`` differs from ``previous`` in its title alone."""
    return previous is not None and _without_title(props) == _without_title(previous)


class WidgetContentError(ValueError):
    """A widget entity's type or props that a canvas would refuse."""

    def __init__(self, field_name: str, messages: dict[str, list[str]]) -> None:
        self.field_name = field_name
        self.messages = messages
        super().__init__(
            "; ".join(f"{path}: {', '.join(msgs)}" for path, msgs in messages.items())
        )


def checked_props(
    widget: type[Widget],
    props: dict[str, Any],
    version: int | None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    ``props`` written at ``version``, upgraded to ``widget``'s current schema
    version and checked by its own ``validate_control_values``. Raises
    ``WidgetContentError`` naming what it refuses.
    """
    try:
        upgraded = current_props(widget, props, version, previous)
    except ValueError as ex:
        raise WidgetContentError("props", {"/props": [str(ex)]}) from ex
    messages: dict[str, list[str]] = {}
    for error in control_value_errors(widget, upgraded, previous):
        messages.setdefault(pointer("props", *error["loc"]), []).append(
            error["message"]
        )
    if messages:
        raise WidgetContentError("props", messages)
    return upgraded


def entity_props(
    widget_type: str,
    props: dict[str, Any],
    version: int | None,
    widget_types: WidgetTypes | None = None,
    previous: dict[str, Any] | None = None,
    previous_version: int | None = None,
) -> tuple[dict[str, Any], int]:
    """
    ``props`` for a widget entity of ``widget_type``, upgraded to the type's
    current schema version and checked as ``add`` and ``set_props`` check them,
    so a widget saved outside a canvas is one a canvas can place and render.
    ``previous`` is what the widget held, so a retitle alone skips the dataset
    access check. Returns the props and the version they are at.
    """
    widget_types = get_widget_types() if widget_types is None else widget_types
    widget = widget_types.get(widget_type)
    if widget is None:
        raise WidgetContentError(
            "widget_type", {"/widgetType": [f"unknown widget {widget_type!r}"]}
        )
    if previous is not None:
        previous = saved_props(widget, previous, previous_version)
    upgraded = checked_props(widget, props, version, previous)
    try:
        denied = newly_unreadable(upgraded, previous)
    except ValueError as ex:
        raise WidgetContentError("props", {"/props": [str(ex)]}) from ex
    if denied:
        raise WidgetContentError(
            "props",
            {
                pointer("props", *path): [f"unknown {source.noun}, or no access to it"]
                for source, path in denied.items()
            },
        )
    if not retitled_only(upgraded, previous) and (
        unsupported := unsupported_bindings(upgraded)
    ):
        raise WidgetContentError(
            "props",
            {
                pointer("props", *path): [message]
                for path, message in unsupported.items()
            },
        )
    return with_selection_versions(upgraded, previous), widget.schema_version


def overlapping(earlier: Iterable[Touch], later: Iterable[Touch]) -> set[str]:
    """Node ids where ``later`` touches collide with ``earlier`` ones."""
    groups: dict[str, set[FieldGroup]] = {}
    for touch in earlier:
        groups.setdefault(touch.node_id, set()).add(touch.group)
    conflicts: set[str] = set()
    for touch in later:
        seen = groups.get(touch.node_id)
        if seen and (
            touch.group in seen
            or touch.group == FieldGroup.TREE
            or FieldGroup.TREE in seen
        ):
            conflicts.add(touch.node_id)
    return conflicts


def named_touches(ops: Iterable[Operation]) -> list[Touch]:
    """
    What ``ops`` touch on nodes that already exist, known before applying them.

    Lets a stale write be checked for overlap even when an operation could no
    longer apply, e.g. because another writer removed its node.
    """
    touches: list[Touch] = []
    for op in ops:
        if isinstance(op, RemoveOp):
            touches.append(Touch(op.id, FieldGroup.TREE))
        elif isinstance(op, MoveOp):
            touches += [Touch(op.id, FieldGroup.TREE), Touch(op.id, FieldGroup.LAYOUT)]
        elif isinstance(op, PlaceOp):
            touches.append(Touch(op.id, FieldGroup.LAYOUT))
        elif isinstance(op, SwapOp):
            touches += [
                Touch(op.id, FieldGroup.LAYOUT),
                Touch(op.partner, FieldGroup.LAYOUT),
            ]
        elif isinstance(op, (SetPropsOp, RenameOp)):
            touches.append(Touch(op.id, FieldGroup.PROPS))
        elif isinstance(op, SetScopeOp):
            touches.append(Touch(op.id, SCOPE_GROUPS[op.kind]))
        elif isinstance(op, SetSettingsOp):
            touches.append(Touch(SETTINGS_ID, FieldGroup(op.key)))
    return touches


class _Applier:
    def __init__(
        self,
        canvas: dict[str, Any],
        new_id: Callable[[str, Container[str]], str],
        widget_types: WidgetTypes,
        resolver: WidgetResolver,
        pending: dict[str, StoredWidget],
        new_widget_id: Callable[[], str],
    ) -> None:
        # Upgraded as validation upgrades it, so both agree on which stored
        # containers resolve.
        self.canvas = upgrade_inline_props(copy.deepcopy(canvas), widget_types)
        self.new_id = new_id
        self.widget_types = widget_types
        self.pending = copy.deepcopy(pending)
        self.resolver = PendingWidgetResolver(resolver, self.pending)
        self.new_widget_id = new_widget_id
        # Grids to tidy: rows evened out, then compacted upward. Nothing else
        # compacts, so a widget stays where it was put, gaps above included.
        self.tidy: set[str] = set()
        # Containers a write took content out of, shrunk back to what is left.
        self.shrink: set[str] = set()
        # Nodes an operation gave a row span by name, which must meet the
        # minimum where they sit; see ``grow``.
        self.sized: set[str] = set()
        # Nodes to grow to their row minimum though no operation touched
        # them: the children of a container that stopped stacking them.
        self.unstacked: set[str] = set()

    def grow(self, touched: Iterable[str]) -> set[str]:
        """
        The nodes to grow to their row minimum where they sit, rather than
        refuse: those in ``touched``, as a tidy would grow them, and
        ``unstacked``, except any they gave a height by name. A node saved
        before its widget's minimum was raised would otherwise block every
        edit to it.
        """
        return (set(touched) | self.unstacked) - self.sized

    def note_sized(self, node_id: str, layout: dict[str, Any] | None) -> None:
        """Remember ``node_id`` if ``layout`` names its row span."""
        if layout is not None and "rowSpan" in layout:
            self.sized.add(node_id)

    def is_container(self, node_id: str) -> bool:
        # Placements that no longer resolve keep their stored children but
        # accept no new ones.
        resolved = placement_types(
            {node_id: self.nodes[node_id]}, self.widget_types, self.resolver
        )
        return node_id in resolved and resolved[node_id].behavior.container

    @property
    def nodes(self) -> dict[str, Any]:
        return self.canvas["nodes"]

    def node(self, node_id: str) -> dict[str, Any]:
        if node_id not in self.nodes:
            raise ValueError(f"unknown node {node_id!r}")
        return self.nodes[node_id]

    def children(self, parent_id: str) -> list[str]:
        if parent_id == ROOT_ID:
            return self.canvas["root"]["children"]
        parent = self.node(parent_id)
        if not self.is_container(parent_id):
            raise ValueError(f"{parent_id!r} cannot hold children")
        return parent.setdefault("children", [])

    def _siblings(self, parent_id: str) -> list[str]:
        """A parent's existing children, which may be taken from any parent."""
        if parent_id == ROOT_ID:
            return self.canvas["root"]["children"]
        return self.node(parent_id)["children"]

    def parent_of(self, node_id: str) -> str:
        if node_id in self.canvas["root"]["children"]:
            return ROOT_ID
        for parent_id, node in self.nodes.items():
            if node_id in (node.get("children") or []):
                return parent_id
        raise ValueError(f"node {node_id!r} has no parent")

    def subtree(self, node_id: str) -> list[str]:
        ids, stack = [], [node_id]
        while stack:
            current = stack.pop()
            ids.append(current)
            stack.extend(self.nodes[current].get("children") or [])
        return ids

    @staticmethod
    def insert(children: list[str], node_id: str, index: int | None) -> None:
        if index is None:
            children.append(node_id)
        elif index > len(children):
            raise ValueError(f"index {index} is past the end of {len(children)}")
        else:
            children.insert(index, node_id)

    def apply(self, op: Operation) -> AppliedOperation:
        logged = op.model_dump(mode="json", by_alias=True, exclude_none=True)
        if isinstance(op, AddOp):
            return self.add(op, logged)
        if isinstance(op, SetPropsOp):
            return self.set_props(op, logged)
        if isinstance(op, RenameOp):
            return self.rename(op, logged)
        if isinstance(op, RemoveOp):
            return self.remove(op, logged)
        if isinstance(op, MoveOp):
            return self.move(op, logged)
        if isinstance(op, SetScopeOp):
            return self.set_scope(op, logged)
        if isinstance(op, SetSettingsOp):
            return self.set_settings(op, logged)
        if isinstance(op, SwapOp):
            return self.swap(op, logged)
        if isinstance(op, TidyOp):
            return self.tidy_up(op, logged)
        assert isinstance(op, PlaceOp)  # noqa: S101
        return self.place(op, logged)

    def place(self, op: PlaceOp, logged: dict[str, Any]) -> AppliedOperation:
        node = self.node(op.id)
        self.note_sized(op.id, op.layout)
        parent_id = self.parent_of(op.id)
        layout = self.grid_layout(op.id, parent_id, op.layout)
        # Logged as asked: replaying it drops it into the same row again, and
        # the change list reads it as a move. Growing to the row's height is
        # layout help, not a resize anyone asked for.
        node["layout"] = self.into_row(op.id, parent_id, node.get("layout"), layout)
        self.bring_forward(op.id, node["layout"])
        return AppliedOperation(
            {**logged, "layout": layout}, [Touch(op.id, FieldGroup.LAYOUT)]
        )

    def grid_layout(
        self, node_id: str, parent_id: str, layout: dict[str, Any]
    ) -> dict[str, Any]:
        """
        ``layout`` as stored, parsed as a grid placement when ``parent_id`` is
        a grid: ordering siblings does arithmetic on it before the definition
        is validated, so ``"7"`` must not get that far.
        """
        if self.grid_columns(parent_id) is None:
            return layout
        try:
            return GridPlacement.model_validate(layout, strict=True).model_dump(
                mode="json", by_alias=True, exclude_none=True
            )
        except ValidationError as ex:
            raise ValueError(
                f"invalid layout for {node_id!r}: "
                + "; ".join(error["msg"] for error in ex.errors())
            ) from ex

    def set_scope(self, op: SetScopeOp, logged: dict[str, Any]) -> AppliedOperation:
        self.node(op.id)
        overrides = self.scopes(op.kind)
        if op.scope is None:
            logged["scope"] = None
            overrides.pop(op.id, None)
        else:
            overrides[op.id] = op.scope.model_dump(
                mode="json", by_alias=True, exclude_none=True
            )
        return AppliedOperation(logged, [Touch(op.id, SCOPE_GROUPS[op.kind])])

    def set_settings(
        self, op: SetSettingsOp, logged: dict[str, Any]
    ) -> AppliedOperation:
        settings = self.canvas.setdefault("settings", {})
        if op.value is None:
            logged["value"] = None
            settings.pop(op.key, None)
        else:
            settings[op.key] = op.value
        return AppliedOperation(logged, [Touch(SETTINGS_ID, FieldGroup(op.key))])

    def swap(self, op: SwapOp, logged: dict[str, Any]) -> AppliedOperation:
        """
        Exchange two siblings' places, each keeping its own size.

        Resolved first, so a node that was auto-placed exchanges where it
        actually sits rather than the nothing its layout says. Both come out
        explicitly placed: an exchange is a choice about where they go, and an
        auto-placed node would drift back to the cursor on the next write.
        """
        if op.id == op.partner:
            raise ValueError(f"{op.id!r} cannot change places with itself")
        # Named before anything is asked of them, so a partner that is simply
        # gone says so rather than reporting whatever it lacks next.
        self.node(op.id)
        self.node(op.partner)
        parent_id = self.parent_of(op.id)
        if self.parent_of(op.partner) != parent_id:
            raise ValueError(f"{op.id!r} and {op.partner!r} are not on the same grid")
        columns = self.grid_columns(parent_id)
        if columns is None:
            raise ValueError(f"{parent_id!r} does not lay its children out on a grid")

        exchanged, _, _ = swap_places(
            self._siblings(parent_id),
            {
                child: self.nodes[child].get("layout") or {}
                for child in self._siblings(parent_id)
            },
            columns,
            op.id,
            op.partner,
        )
        for node_id, layout in exchanged.items():
            self.nodes[node_id]["layout"] = layout
        # Only the node that was dragged wins its new spot; the one it
        # displaced is going where that node just was, which is free.
        self.bring_forward(op.id, exchanged[op.id])
        return AppliedOperation(
            logged,
            [Touch(op.id, FieldGroup.LAYOUT), Touch(op.partner, FieldGroup.LAYOUT)],
        )

    def remove(self, op: RemoveOp, logged: dict[str, Any]) -> AppliedOperation:
        self.node(op.id)
        parent_id = self.parent_of(op.id)
        self._siblings(parent_id).remove(op.id)
        self.shrink.add(parent_id)
        removed = self.subtree(op.id)
        for node_id in removed:
            del self.nodes[node_id]
        touched = [Touch(node_id, FieldGroup.TREE) for node_id in removed]
        return AppliedOperation(
            logged,
            touched
            + self._prune_scopes(set(removed))
            + self._prune_settings(set(removed)),
        )

    def set_props(self, op: SetPropsOp, logged: dict[str, Any]) -> AppliedOperation:
        node = self.node(op.id)
        if node.get("widgetId"):
            return self.set_widget_props(op, logged)
        widget = self.widget_types.get(node.get("widgetType") or "")
        if widget is None:
            raise ValueError(f"{op.id!r} does not hold a registered widget")
        previous = saved_props(
            widget, node.get("props") or {}, node.get("schemaVersion")
        )
        props = current_props(widget, op.props, op.schema_version, previous)
        self.check_bindings(props, previous)
        stacked = self.stacks_children(op.id)
        node["props"] = with_selection_versions(props, previous)
        node["schemaVersion"] = widget.schema_version
        children = node.get("children") or []
        if stacked and not self.stacks_children(op.id):
            # A vertical filter bar set horizontal: its one-row filters are
            # under the minimum a canvas row needs.
            self.unstacked.update(children)
        elif not stacked and self.stacks_children(op.id):
            self.stack(op.id, children)
        return AppliedOperation(logged, [Touch(op.id, FieldGroup.PROPS)])

    def stack(self, parent_id: str, children: list[str]) -> None:
        """
        Give ``children`` one row each, as a ``move`` into a container that
        stacks them does, except any an operation gave a height by name.

        Settled from where they sit, then compacted, so the rows they give up
        leave no gap between them. All are pinned: an auto-placed child would
        otherwise flow into such a gap, ahead of the ones above it.
        """
        columns = self.grid_columns(parent_id)
        if columns is None:
            return
        layouts = [self.nodes[child].get("layout") or {} for child in children]
        rects, _ = resolve_grid(layouts, columns)
        stacked = compact(
            [
                rect
                if child in self.sized
                else Rect(rect.col, rect.row, rect.col_span, 1)
                for child, rect in zip(children, rects, strict=True)
            ]
        )
        for child, layout, rect in zip(children, layouts, stacked, strict=True):
            self.nodes[child]["layout"] = {
                **layout,
                "col": rect.col,
                "row": rect.row,
                "rowSpan": rect.row_span,
            }

    def set_widget_props(
        self, op: SetPropsOp, logged: dict[str, Any]
    ) -> AppliedOperation:
        """Change the widget a placement holds, everywhere it is placed."""
        widget_id, stored = self.widget_of(op.id)
        widget = self.widget_types.get(stored.widget_type)
        if widget is None:
            raise ValueError(f"{op.id!r} does not hold a registered widget")
        if widget_id not in self.resolver.editable({widget_id}):
            raise ValueError(
                f"you may not change widget {widget_id!r}, which {op.id!r} holds"
            )
        previous = saved_props(widget, stored.props, stored.schema_version)
        props = current_props(widget, op.props, op.schema_version, previous)
        self.check_bindings(props, previous)
        self.pending[widget_id] = dataclasses.replace(
            stored,
            props=with_selection_versions(props, previous),
            schema_version=widget.schema_version,
        )
        return AppliedOperation(
            {**logged, "widgetId": widget_id},
            [Touch(op.id, FieldGroup.PROPS)],
            replay=False,
        )

    def rename(self, op: RenameOp, logged: dict[str, Any]) -> AppliedOperation:
        """Rename the widget a placement holds, everywhere it is placed."""
        if not self.node(op.id).get("widgetId"):
            raise ValueError(f"{op.id!r} holds no widget entity, which has a name")
        widget_id, stored = self.widget_of(op.id)
        widget = self.widget_types.get(stored.widget_type)
        if widget is None:
            raise ValueError(f"{op.id!r} does not hold a registered widget")
        # Its commit saves the widget by its type, so refuse here what that
        # would refuse, against the operation instead.
        current_props(widget, stored.props, stored.schema_version)
        if widget_id not in self.resolver.editable({widget_id}):
            raise ValueError(
                f"you may not change widget {widget_id!r}, which {op.id!r} holds"
            )
        self.pending[widget_id] = dataclasses.replace(stored, name=op.name)
        return AppliedOperation(
            {**logged, "widgetId": widget_id},
            [Touch(op.id, FieldGroup.PROPS)],
            replay=False,
        )

    def bring_forward(self, node_id: str, layout: dict[str, Any]) -> None:
        """
        Reorder ``node_id`` so a widget dropped onto others wins the spot.

        Auto-placed nodes keep their order: they have no ``col`` to drop at.
        See ``insert_index`` for the rule, which the client mirrors.

        The order this settles on depends on nothing but the siblings' layouts
        and the grid's columns, which is what lets a client replay a drop
        before sending it and draw the true result (``replay_places``). Making
        it depend on anything the client does not hold -- a widget's type, the
        caller's permissions, a server-side default -- would break that
        silently, so it must not.
        """
        parent_id = self.parent_of(node_id)
        columns = self.grid_columns(parent_id)
        if columns is None or layout.get("col") is None:
            return
        siblings = self._siblings(parent_id)
        others = [child for child in siblings if child != node_id]
        index = place_index(
            [self.nodes[child].get("layout") or {} for child in others],
            layout,
            columns,
        )
        others.insert(index, node_id)
        siblings[:] = others

    def into_row(
        self,
        node_id: str,
        parent_id: str,
        previous: dict[str, Any] | None,
        layout: dict[str, Any],
    ) -> dict[str, Any]:
        """``layout`` dropped into the row it lands on; see ``drop_into_row``."""
        columns = self.grid_columns(parent_id)
        if columns is None:
            return layout
        return drop_into_row(
            [
                self.nodes[child].get("layout") or {}
                for child in self._siblings(parent_id)
                if child != node_id
            ],
            previous,
            layout,
            columns,
            self.span_limits(node_id),
        )

    def placed_widget(self, node_id: str) -> type[Widget] | None:
        """The registered widget type ``node_id`` places, if any."""
        if node_id == ROOT_ID:
            return None
        return placement_types(
            {node_id: self.nodes[node_id]}, self.widget_types, self.resolver
        ).get(node_id)

    def stacks_children(self, parent_id: str) -> bool:
        """Whether ``parent_id`` stacks its children one to a row of its own."""
        parent = self.placed_widget(parent_id)
        return parent is not None and parent.stacks_children(
            self.nodes[parent_id].get("props")
        )

    def span_limits(self, node_id: str) -> SpanLimits:
        parent_id = self.parent_of(node_id)
        placed = {node_id: self.nodes[node_id]}
        if parent_id != ROOT_ID:
            placed[parent_id] = self.nodes[parent_id]
        resolved = placement_types(placed, self.widget_types, self.resolver)
        widget = resolved.get(node_id)
        if widget is None:
            return SpanLimits()
        return row_limits(
            widget,
            resolved.get(parent_id),
            placed.get(parent_id, {}).get("props"),
        )

    def tidy_up(self, op: TidyOp, logged: dict[str, Any]) -> AppliedOperation:
        """Even out row heights and close gaps on one grid, or every grid."""
        if op.parent is None:
            resolved = placement_types(self.nodes, self.widget_types, self.resolver)
            grids = [ROOT_ID] + [
                node_id
                for node_id, widget in resolved.items()
                if widget.behavior.grid_columns is not None
            ]
        else:
            if op.parent != ROOT_ID:
                self.node(op.parent)
            if self.grid_columns(op.parent) is None:
                raise ValueError(
                    f"{op.parent!r} does not lay its children out on a grid"
                )
            grids = [op.parent]
        self.tidy.update(grids)
        # Touches nothing: a tidy is layout help, so a child
        # whose stored size predates a since-raised minimum is kept as stored
        # rather than failing the whole tidy.
        return AppliedOperation(logged, [])

    def grid_columns(self, parent_id: str) -> int | None:
        """Columns of ``parent_id``'s grid, or ``None`` if it isn't a grid."""
        if parent_id == ROOT_ID:
            return self.canvas["root"].get("layout", {}).get("columns", 24)
        resolved = placement_types(
            {parent_id: self.node(parent_id)}, self.widget_types, self.resolver
        )
        widget = resolved.get(parent_id)
        return widget.behavior.grid_columns if widget is not None else None

    def default_layout(
        self, widget: type[Widget] | None, parent_id: str, layout: dict[str, Any]
    ) -> dict[str, Any]:
        """``layout`` with the widget's default size on a grid, where unset."""
        columns = self.grid_columns(parent_id)
        if widget is None or widget.ui.default_size is None or columns is None:
            return layout
        col_span, row_span = widget.ui.default_size
        return {
            "colSpan": min(col_span, columns),
            "rowSpan": row_span,
            **layout,
        }

    def add(self, op: AddOp, logged: dict[str, Any]) -> AppliedOperation:
        widget: type[Widget] | None
        if op.widget_type is not None:
            widget = self.widget_types.get(op.widget_type)
            if widget is None:
                raise ValueError(f"unknown widget {op.widget_type!r}")
            if widget.behavior.created_elsewhere:
                raise ValueError(
                    f"a new {widget.name} can't be added here: its own tools "
                    "create it. Add an existing one by its widgetId, then set "
                    "its props"
                )
            props = current_props(widget, op.props or {}, op.schema_version)
            self.check_bindings(props, None)
            props = with_selection_versions(props)
            title = props.get("title")
            name = title if isinstance(title, str) and title.strip() else widget.name
            node: dict[str, Any]
            if widget.behavior.structural:
                if op.name is not None:
                    raise ValueError("only a widget entity has a name")
                node = {
                    "widgetType": op.widget_type,
                    "schemaVersion": widget.schema_version,
                    "props": props,
                }
            else:
                # Not part of the canvas: a new widget, saved with the canvas.
                widget_id = self.new_widget_id()
                self.pending[widget_id] = StoredWidget(
                    widget_type=op.widget_type,
                    schema_version=widget.schema_version,
                    name=op.name or name,
                    props=props,
                )
                node = {"widgetId": widget_id}
                logged = {
                    key: value
                    for key, value in logged.items()
                    if key not in {"widgetType", "props", "schemaVersion", "name"}
                }
                logged["widgetId"] = widget_id
        else:
            assert op.widget_id is not None  # noqa: S101
            widget_type = self.resolver.widget_types({op.widget_id}).get(op.widget_id)
            widget = self.widget_types.get(widget_type or "")
            name = widget.name if widget is not None else "widget"
            node = {"widgetId": op.widget_id}
        node_id = op.id or self.new_id(name, self.nodes)
        if node_id in self.nodes:
            raise ValueError(f"node {node_id!r} already exists")
        self.note_sized(node_id, op.layout)
        self.insert(self.children(op.parent), node_id, op.index)
        layout = self.default_layout(
            widget, op.parent, self.grid_layout(node_id, op.parent, op.layout)
        )
        self.nodes[node_id] = {**node, "layout": layout}
        touched = [Touch(node_id, FieldGroup.TREE)]
        if op.widget_type is not None:
            touched.append(Touch(node_id, FieldGroup.PROPS))
        return AppliedOperation({**logged, "id": node_id}, touched)

    @staticmethod
    def check_bindings(props: dict[str, Any], previous: dict[str, Any] | None) -> None:
        if denied := newly_unreadable(props, previous):
            raise ValueError(
                f"unknown {min(denied).label}, or no access to it",
            )
        if retitled_only(props, previous):
            return
        if unsupported := unsupported_bindings(props):
            raise ValueError(min(unsupported.values()))

    def widget_of(self, node_id: str) -> tuple[str, StoredWidget]:
        widget_id = self.node(node_id)["widgetId"]
        stored = self.resolver.widgets({widget_id}).get(widget_id)
        if stored is None:
            raise ValueError(f"{node_id!r} holds a widget that no longer exists")
        return widget_id, stored

    def forget_unplaced(self) -> None:
        """Drop widgets created here that no placement holds any more."""
        placed = {node.get("widgetId") for node in self.nodes.values()}
        for widget_id in [
            widget_id
            for widget_id, widget in self.pending.items()
            if widget.revision is None and widget_id not in placed
        ]:
            del self.pending[widget_id]

    def scopes(self, kind: str) -> dict[str, Any]:
        interactions = self.canvas.setdefault("interactions", {})
        return interactions.setdefault(SCOPE_FIELDS[kind], {})

    def _prune_scopes(self, removed: set[str]) -> list[Touch]:
        """Drop removed nodes from every kind of scope override."""
        touched = []
        for kind, group in SCOPE_GROUPS.items():
            overrides = self.scopes(kind)
            for owner_id in list(overrides):
                if owner_id in removed:
                    del overrides[owner_id]
                    continue
                scope = overrides[owner_id]
                for field_name in ("targets", "exclude"):
                    listed = scope.get(field_name, [])
                    kept = [n for n in listed if n not in removed]
                    if len(kept) != len(listed):
                        scope[field_name] = kept
                        touched.append(Touch(owner_id, group))
        return touched

    def _prune_settings(self, removed: set[str]) -> list[Touch]:
        """Drop removed nodes from the settings that list nodes."""
        settings = self.canvas.get("settings", {})
        touched = []
        for section, key, group in (
            ("refresh", "exempt", FieldGroup.REFRESH),
            ("display", "hiddenTitles", FieldGroup.DISPLAY),
        ):
            values = settings.get(section, {})
            listed = values.get(key, [])
            kept = [node_id for node_id in listed if node_id not in removed]
            if len(kept) != len(listed):
                values[key] = kept
                touched.append(Touch(SETTINGS_ID, group))
        return touched

    def move(self, op: MoveOp, logged: dict[str, Any]) -> AppliedOperation:
        node = self.node(op.id)
        if op.parent != ROOT_ID and op.parent in self.subtree(op.id):
            raise ValueError("cannot move a node into itself or its descendants")
        old_parent = self.parent_of(op.id)
        new_children = self.children(op.parent)
        self.note_sized(op.id, op.layout)
        self._siblings(old_parent).remove(op.id)
        self.insert(new_children, op.id, op.index)
        if op.parent != old_parent:
            self.shrink.add(old_parent)
        # Spans left out are the widget's default size, as on ``add``: a widget
        # re-flowed at one row may be under its minimum. Not where the parent
        # stacks its children one to a row of its own, as a vertical filter
        # bar does: one row each is how they sit there.
        widget = None if self.stacks_children(op.parent) else self.placed_widget(op.id)
        if op.layout is not None:
            layout = self.default_layout(
                widget, op.parent, self.grid_layout(op.id, op.parent, op.layout)
            )
            node["layout"] = self.into_row(
                op.id,
                op.parent,
                node.get("layout") if op.parent == old_parent else None,
                layout,
            )
            logged["layout"] = layout
        elif op.parent != old_parent:
            # Placement is relative to the parent; re-flow in the new one.
            node["layout"] = self.default_layout(widget, op.parent, {})
        return AppliedOperation(
            logged, [Touch(op.id, FieldGroup.TREE), Touch(op.id, FieldGroup.LAYOUT)]
        )


def apply_operations(
    canvas: dict[str, Any],
    ops: list[Operation],
    *,
    widget_types: WidgetTypes | None = None,
    resolver: WidgetResolver | None = None,
    new_id: Callable[[str, Container[str]], str] = new_placement_id,
    pending: dict[str, StoredWidget] | None = None,
    keep_unplaced: bool = False,
    new_widget_id: Callable[[], str] = lambda: str(uuid4()),
) -> tuple[dict[str, Any], list[AppliedOperation]]:
    """
    Apply ``ops`` in order to a copy of ``canvas``.

    All operations apply or none do: a bad operation raises ``OperationError``
    and an invalid result raises ``DefinitionValidationError``. Returns the
    normalized canvas and what each operation touched.

    Widgets the operations create or change are kept in ``pending``, keyed by
    UUID, which is updated only if every operation applies; the caller saves
    them with the canvas. ``pending`` may already hold a draft's widgets.
    ``keep_unplaced`` retains new widgets needed to replay a draft's history;
    otherwise new widgets without a final placement are dropped before saving.
    """
    widget_types = get_widget_types() if widget_types is None else widget_types
    resolver = resolver or get_widget_resolver()
    pending = {} if pending is None else pending
    applier = _Applier(canvas, new_id, widget_types, resolver, pending, new_widget_id)
    applied: list[AppliedOperation] = []
    for index, op in enumerate(ops):
        try:
            applied.append(applier.apply(op))
        except ValueError as ex:
            raise OperationError(index, str(ex)) from ex
    # Widget behavior is enforced on what these operations touched, and props
    # validated where they were written; the rest of the canvas keeps its
    # stored form even if a widget changed since.
    touches = [touch for op in applied for touch in op.touched]
    # Where a widget sits is only checked, and grown to its minimum, by the
    # operations that replay. A rename or a widget entity's new props are left
    # out of a draft's log, so what they did to the canvas would be lost when
    # the draft is committed.
    placed = {t.node_id for op in applied if op.replay for t in op.touched}
    props_nodes = {t.node_id for t in touches if t.group == FieldGroup.PROPS}
    try:
        definition = normalize_definition(
            applier.canvas,
            widget_types,
            applier.resolver,
            strict_nodes=placed,
            props_nodes=props_nodes,
            tidy=applier.tidy,
            shrink=applier.shrink,
            grow=applier.grow(placed),
            # ``pending`` is still as it was before ``ops``: the applier
            # works on a copy.
            previous_props=_previous_props(
                canvas,
                applier.canvas,
                ops,
                PendingWidgetResolver(resolver, pending),
            ),
        )
        _check_unplaced_edits(
            applied, applier, props_nodes, PendingWidgetResolver(resolver, pending)
        )
    except DefinitionValidationError as ex:
        if ex.operation is None:
            ex.operation = _culprit(ex, applied)
        raise
    if not keep_unplaced:
        applier.forget_unplaced()
    pending.clear()
    pending.update(applier.pending)
    return definition, applied


def _check_unplaced_edits(
    applied: list[AppliedOperation],
    applier: _Applier,
    props_nodes: set[str],
    saved: WidgetResolver,
) -> None:
    """
    Check the props of each widget entity a ``set_props`` or ``add`` wrote
    when no placement left on the canvas checks them: the operations removed
    the placement they wrote it through, but the widget is still saved, and a
    draft can place it again later without writing its props.
    """
    nodes = applier.canvas["nodes"]
    checked = {nodes[node_id].get("widgetId") for node_id in props_nodes & set(nodes)}
    edits: dict[str, tuple[int, str]] = {}
    for index, change in enumerate(applied):
        widget_id = change.op.get("widgetId")
        # An ``add`` by ``widgetId`` places a widget without writing its props.
        wrote = any(touch.group == FieldGroup.PROPS for touch in change.touched)
        if (
            change.op.get("op") in {"set_props", "add"}
            and wrote
            and widget_id
            and widget_id not in checked
        ):
            edits[widget_id] = (index, change.op["id"])
    if not edits:
        return
    current = applier.resolver.widgets(edits)
    before = saved.widgets(edits)
    for widget_id, (index, node_id) in edits.items():
        stored = current.get(widget_id)
        widget = applier.widget_types.get(stored.widget_type) if stored else None
        if stored is None or widget is None:
            continue
        previous = before[widget_id].props if widget_id in before else None
        if issues := [
            Issue(pointer("nodes", node_id, "props", *error["loc"]), error["message"])
            for error in control_value_errors(widget, stored.props, previous)
        ]:
            failure = DefinitionValidationError(issues)
            failure.operation = index
            raise failure


def _previous_props(
    before: dict[str, Any],
    after: dict[str, Any],
    ops: list[Operation],
    saved: WidgetResolver,
) -> dict[str, dict[str, Any]]:
    """
    The trusted props each placement in ``after`` held before ``ops``, which
    format rules compare against to grandfather unchanged values.

    A widget entity's are its saved props, wherever it is placed, so a
    placement added in the same operations as an edit keeps them. An inline
    widget's are its own, unless the operations added it again.
    """
    entities = saved.widgets(
        {node["widgetId"] for node in after["nodes"].values() if node.get("widgetId")}
    )
    added = {op.id for op in ops if op.op == "add"}
    previous: dict[str, dict[str, Any]] = {}
    for node_id, node in after["nodes"].items():
        if widget_id := node.get("widgetId"):
            if widget_id in entities:
                previous[node_id] = entities[widget_id].props
            continue
        old = before["nodes"].get(node_id)
        if (
            old is not None
            and node_id not in added
            and not old.get("widgetId")
            and old.get("widgetType") == node.get("widgetType")
        ):
            previous[node_id] = old.get("props", {})
    return previous


def _culprit(
    error: DefinitionValidationError, applied: list[AppliedOperation]
) -> int | None:
    """The last operation that touched the node of the first issue."""
    parts = error.issues[0].path.split("/") if error.issues else []
    if len(parts) < 3 or parts[1] != "nodes":
        return None
    node_id = parts[2].replace("~1", "/").replace("~0", "~")
    for index in reversed(range(len(applied))):
        if any(touch.node_id == node_id for touch in applied[index].touched):
            return index
    return None
