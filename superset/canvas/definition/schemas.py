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
The dashboard canvas and the operations that change it.

A canvas is a tree of placements: a flat ``nodes`` map keyed by placement id,
with the tree expressed through ``children`` id lists. A placement shows one
widget: a widget entity referenced by UUID, or a structural widget (a
container or text) whose type, schema version and props are stored on the
placement. It holds its layout; its filter scope lives in ``interactions``.
The root is not a node: it always exists, is always a grid, and is addressed
as ``"root"`` in operations.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal, Union
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel
from superset_core.canvas.base import MAX_GRID_COLUMNS

DEFINITION_VERSION = 1
ROOT_ID = "root"
# Stands in for the settings in the operation log; never a placement id.
SETTINGS_ID = "settings"
# Placement ids are readable slugs, unique within a canvas, e.g.
# ``revenue-trend``; agents read and write them far more cheaply than UUIDs.
NODE_ID_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
NODE_ID_MAX_LENGTH = 64
# Every read resolves each grid, so the node count bounds what a read costs.
MAX_NODES = 500
RESERVED_IDS = frozenset({ROOT_ID, SETTINGS_ID})

NodeId = Annotated[str, Field(pattern=NODE_ID_PATTERN, max_length=NODE_ID_MAX_LENGTH)]


def canonical_widget_id(value: str) -> str:
    """A widget UUID in the one spelling widgets are looked up by."""
    try:
        return str(UUID(value))
    except ValueError:
        return value


WidgetId = Annotated[str, Field(min_length=1), AfterValidator(canonical_widget_id)]


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", alias_generator=to_camel, populate_by_name=True
    )


class RootLayout(_Model):
    columns: int = Field(default=24, ge=1, le=MAX_GRID_COLUMNS)
    gap: int = Field(default=16, ge=0)
    row_unit: int = Field(default=40, ge=1)


class Root(_Model):
    layout: RootLayout = Field(default_factory=RootLayout)
    children: list[str] = Field(default_factory=list)


class Node(_Model):
    """
    A placement: a widget entity by UUID (``widgetId``), or a structural
    widget stored here (``widgetType``, ``schemaVersion``, ``props``).
    """

    widget_id: WidgetId | None = None
    widget_type: str | None = Field(default=None, min_length=1)
    # The widget type's schema version ``props`` conform to.
    schema_version: int | None = Field(default=None, ge=1)
    # Explicitly set values only; defaults come from the widget's schema.
    props: dict[str, Any] | None = None
    # Placement within the parent, validated against the parent's rules.
    layout: dict[str, Any] = Field(default_factory=dict)
    # Present only when the widget is a container.
    children: list[str] | None = None

    @model_validator(mode="after")
    def _one_instance(self) -> Node:
        if (self.widget_id is None) == (self.widget_type is None):
            raise ValueError("a placement takes either widgetId or widgetType")
        if self.widget_id is not None:
            if self.schema_version is not None or self.props is not None:
                raise ValueError(
                    "a widget entity's schemaVersion and props live with the widget"
                )
        elif self.schema_version is None:
            raise ValueError("a structural widget needs its schemaVersion")
        elif self.props is None:
            self.props = {}
        return self


class FilterScopeMode(str, Enum):
    # Filterable widgets under the filter's nearest scoping container.
    AUTO = "auto"
    # Every filterable widget on the canvas.
    GLOBAL = "global"
    # Exactly the listed nodes.
    CUSTOM = "custom"


class FilterScope(_Model):
    mode: FilterScopeMode = FilterScopeMode.AUTO
    # Nodes a custom scope drives.
    targets: list[str] = Field(default_factory=list)
    # Nodes left out of an auto or global scope.
    exclude: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _targets_match_mode(self) -> FilterScope:
        # A custom scope may end up with no targets once they are removed; the
        # filter then drives nothing rather than silently falling back to auto.
        if self.mode == FilterScopeMode.CUSTOM:
            if self.exclude:
                raise ValueError("a custom scope takes targets, not exclude")
        elif self.targets:
            raise ValueError(f"an {self.mode.value} scope takes exclude, not targets")
        return self


ScopeKind = Literal["filter", "crossFilter", "customization"]

# Where each kind's scope overrides live in ``interactions``.
SCOPE_FIELDS: dict[str, str] = {
    "filter": "filters",
    "crossFilter": "crossFilters",
    "customization": "customizations",
}


class Interactions(_Model):
    # Scope overrides by node id, per kind. Nodes without one use auto scope.
    filters: dict[str, FilterScope] = Field(default_factory=dict)
    cross_filters: dict[str, FilterScope] = Field(default_factory=dict)
    customizations: dict[str, FilterScope] = Field(default_factory=dict)


class RefreshSettings(_Model):
    # Seconds between automatic refreshes of every widget's data; 0 is off.
    interval: int = Field(default=0, ge=0)
    # Milliseconds a refresh is spread over across widgets; 0 refreshes all at
    # once.
    stagger: int = Field(default=0, ge=0)
    # Nodes left out of automatic refresh.
    exempt: list[str] = Field(default_factory=list)


class ColorSettings(_Model):
    # Categorical color scheme shared by every widget; the default when unset.
    scheme: str | None = Field(default=None, min_length=1, max_length=255)
    # Fixed colors for series labels across widgets, e.g. {"France": "#1f77b4"}.
    label_colors: dict[str, str] = Field(default_factory=dict)


class DisplaySettings(_Model):
    # Show when each widget's data was last refreshed.
    show_timestamps: bool = False
    # How the title above each widget is aligned.
    title_align: Literal["left", "center", "right"] = "left"
    # Nodes shown without the title above them.
    hidden_titles: list[str] = Field(default_factory=list)


class CrossFilterSettings(_Model):
    # Whether clicking a cross-filter source filters other widgets.
    enabled: bool = True


class Settings(_Model):
    refresh: RefreshSettings = Field(default_factory=RefreshSettings)
    colors: ColorSettings = Field(default_factory=ColorSettings)
    display: DisplaySettings = Field(default_factory=DisplaySettings)
    cross_filters: CrossFilterSettings = Field(default_factory=CrossFilterSettings)


SettingsKey = Literal["refresh", "colors", "display", "crossFilters"]


class CanvasDefinition(_Model):
    version: Literal[1] = 1
    root: Root = Field(default_factory=Root)
    nodes: dict[NodeId, Node] = Field(default_factory=dict, max_length=MAX_NODES)
    interactions: Interactions = Field(default_factory=Interactions)
    settings: Settings = Field(default_factory=Settings)

    @model_validator(mode="after")
    def _no_reserved_ids(self) -> CanvasDefinition:
        if reserved := RESERVED_IDS.intersection(self.nodes):
            raise ValueError(f"reserved placement ids: {sorted(reserved)}")
        return self


def empty_definition() -> dict[str, Any]:
    return CanvasDefinition().model_dump(mode="json", by_alias=True, exclude_none=True)


class AddOp(_Model):
    """
    Place a saved widget (``widgetId``) or a new one (``widgetType`` and
    ``props``) under ``parent``.

    A new structural widget (a container or text) is stored on its placement.
    Any other new widget is created as its own entity, saved with the canvas,
    and the placement holds it by UUID; ``name`` names it.

    The placement id is the caller's ``id`` when given, so later operations in
    the same request can reference it; otherwise the server derives one from
    the widget's name. Props are stored at the widget's current schema
    version.
    """

    op: Literal["add"]
    id: NodeId | None = None
    widget_id: WidgetId | None = None
    widget_type: str | None = Field(default=None, min_length=1)
    name: str | None = Field(default=None, min_length=1, max_length=250)
    props: dict[str, Any] | None = None
    # The schema version ``props`` were written at, e.g. by a draft; older
    # props are migrated. Defaults to the widget's current version.
    schema_version: int | None = Field(default=None, ge=1)
    layout: dict[str, Any] = Field(default_factory=dict)
    parent: str = ROOT_ID
    # Position in the parent's children (reading order); appended when omitted.
    index: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_instance(self) -> AddOp:
        if (self.widget_id is None) == (self.widget_type is None):
            raise ValueError("add takes either widgetId or widgetType")
        if self.widget_id is not None and (
            self.props is not None
            or self.schema_version is not None
            or self.name is not None
        ):
            raise ValueError("props and name are only for a new widget")
        if self.id in RESERVED_IDS:
            raise ValueError(f"{self.id!r} is reserved")
        return self


class RemoveOp(_Model):
    """Remove a node and its whole subtree from the canvas."""

    op: Literal["remove"]
    id: str


class MoveOp(_Model):
    """Reparent or reorder a node, optionally with a new layout."""

    op: Literal["move"]
    id: str
    parent: str
    index: int | None = Field(default=None, ge=0)
    # Required when the new parent lays children out differently.
    layout: dict[str, Any] | None = None


class PlaceOp(_Model):
    """Replace a node's layout within its current parent (drag/resize)."""

    op: Literal["place"]
    id: str
    layout: dict[str, Any]


class SwapOp(_Model):
    """
    Exchange two siblings' places on their grid, each keeping its own size.

    One operation rather than two ``place``s because the grid is resolved after
    every operation: sent apart, the second would be decided against the grid
    the first left behind, which is not the grid either of them was chosen
    against. A client cannot draw that in advance, so it would show one result
    and write another.
    """

    op: Literal["swap"]
    id: str
    partner: str


class TidyOp(_Model):
    """
    Tidy up the layout: everything starting on the same row takes that row's
    tallest height (within its own limits), then every gap is closed upward.
    On ``parent``'s grid, or on every grid when omitted.
    """

    op: Literal["tidy"]
    parent: str | None = None


class SetPropsOp(_Model):
    """
    Replace the props of the widget a placement holds, stored at its current
    schema version. A widget entity changes everywhere it is placed.
    """

    op: Literal["set_props"]
    id: str
    props: dict[str, Any]
    # As on ``add``: older props are migrated to the current version.
    schema_version: int | None = Field(default=None, ge=1)


class RenameOp(_Model):
    """
    Rename the widget entity a placement holds, everywhere it is placed. The
    name is the title the canvas shows above it.
    """

    op: Literal["rename"]
    id: str
    name: str = Field(min_length=1, max_length=250)


class SetScopeOp(_Model):
    """
    Override which widgets a filter, cross-filter source or customization
    drives; ``scope: null`` restores auto.
    """

    op: Literal["set_scope"]
    kind: ScopeKind
    id: str
    scope: FilterScope | None


class SetSettingsOp(_Model):
    """Replace one section of the canvas settings; ``value: null`` resets it."""

    op: Literal["set_settings"]
    key: SettingsKey
    value: dict[str, Any] | None


Operation = Annotated[
    Union[
        AddOp,
        RemoveOp,
        MoveOp,
        PlaceOp,
        SwapOp,
        TidyOp,
        SetPropsOp,
        RenameOp,
        SetScopeOp,
        SetSettingsOp,
    ],
    Field(discriminator="op"),
]


# Far more than any one gesture or agent turn sends.
MAX_OPS_PER_REQUEST = 1000


class ApplyOperationsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The revision the caller's view of the canvas is based on.
    base_revision: int = Field(ge=0)
    ops: list[Operation] = Field(min_length=1, max_length=MAX_OPS_PER_REQUEST)


class DraftOperationsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The draft revision the caller's view is based on.
    revision: int = Field(ge=0)
    ops: list[Operation] = Field(min_length=1, max_length=MAX_OPS_PER_REQUEST)


class CommitDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=0)
