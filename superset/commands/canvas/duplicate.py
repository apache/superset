# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""Duplicate a canvas into a new one the caller owns."""

from __future__ import annotations

from copy import deepcopy
from functools import partial
from typing import Any
from uuid import UUID, uuid4

from marshmallow import ValidationError

from superset import db
from superset.canvas.definition.registry import get_widget_resolver
from superset.canvas.definition.schemas import canonical_widget_id
from superset.commands.base import BaseCommand
from superset.commands.canvas.create import CreateCanvasCommand
from superset.commands.canvas.exceptions import (
    CanvasCreateFailedError,
    CanvasInvalidError,
    CanvasNotFoundError,
)
from superset.commands.utils import populate_subjects
from superset.daos.canvas import CanvasDAO
from superset.models.canvas import Canvas
from superset.utils.decorators import on_error, transaction
from superset.widgets.models import Widget

# ``Canvas.title`` is a ``String(500)``; the schema enforces the same bound
# on a title the caller supplies.
TITLE_MAX_LENGTH = 500


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


class DuplicateCanvasCommand(BaseCommand):
    """
    Create a copy of a canvas, owned by the caller.

    The copy carries the definition, description, CSS and theme. It does
    not carry the source's slug (unique), its certification or external
    management (they describe the source, not a copy of it), or its
    editors and viewers: sharing is the caller's to set on the copy, so
    duplicating never grants anyone access they did not already have.

    A viewer may duplicate a canvas shared with them, matching the row
    action the list offers them. Widgets the caller may place stay the
    same saved widgets. A placed widget shared only through this canvas
    (the caller can read it here, as the definition and placement-data
    reads present it, but it was never shared with them directly) is
    copied into a new widget the caller edits, and the copy places that
    instead: requiring direct widget sharing would refuse the typical
    shared canvas, and placing the original would let the copy outlive
    the sharing that made it readable. A placed widget that no longer
    exists is left for creation to refuse, as an unknown widget. A
    canvas the caller cannot read is reported as not found, the same as
    everywhere else in the canvas API.
    """

    def __init__(self, id_or_uuid: int | str, title: str | None = None) -> None:
        self._id_or_uuid = id_or_uuid
        self._title = title

    @transaction(on_error=partial(on_error, reraise=CanvasCreateFailedError))
    def run(self) -> Canvas:
        source = self._validated_source()
        # Declare the high-level avenue before the copy touches the
        # session, as the dashboard and dataset duplicates do, so the new
        # canvas' baseline records read as a clone in the timeline.
        from superset.versioning.changes import ACTION_KIND_CLONE, ACTION_KIND_KEY

        db.session.info[ACTION_KIND_KEY] = ACTION_KIND_CLONE
        return CreateCanvasCommand(self._properties(source)).run()

    def validate(self) -> None:
        self._validated_source()

    def _validated_source(self) -> Canvas:
        # The DAO's base filter scopes the lookup to canvases the caller
        # can read, so an unreadable canvas looks exactly like a missing
        # one.
        source = CanvasDAO.find_by_id_or_uuid(str(self._id_or_uuid))
        if source is None:
            raise CanvasNotFoundError()
        return source

    def _properties(self, source: Canvas) -> dict[str, Any]:
        title = self._title or f"Copy of {source.title}"
        properties: dict[str, Any] = {
            "title": title[:TITLE_MAX_LENGTH],
            "definition": self._definition(source),
        }
        for field in ("description", "css", "theme_id"):
            if (value := getattr(source, field)) is not None:
                properties[field] = value
        return properties

    def _definition(self, source: Canvas) -> dict[str, Any]:
        """The source definition, with canvas-only widgets copied (above)."""
        # Loaded rather than copied raw, so inline props are upgraded to
        # their widgets' current schema versions, as a read of the source
        # would present them.
        definition = CanvasDAO.load(source)
        nodes = definition.get("nodes")
        if not isinstance(nodes, dict):
            return definition
        placed = {
            canonical_widget_id(node["widgetId"])
            for node in nodes.values()
            if isinstance(node, dict) and isinstance(node.get("widgetId"), str)
        }
        if not placed:
            return definition
        resolver = get_widget_resolver()
        unshared = placed - resolver.placeable(placed)
        if not unshared:
            return definition
        # The resolver's unfiltered read, as the definition read uses:
        # reading the source canvas is the gate for the widgets it
        # places. Ids it does not know stay in the definition, so
        # creation refuses them as unknown widgets.
        stored = resolver.widgets(unshared)
        if not stored:
            return definition
        editors = self._caller_editors()
        # ``StoredWidget`` carries no description; the rows do.
        descriptions = {
            str(row.uuid): row.description
            for row in db.session.query(Widget).filter(
                Widget.uuid.in_(
                    [UUID(widget_id) for widget_id in stored if _is_uuid(widget_id)]
                )
            )
        }
        remapped: dict[str, str] = {}
        for widget_id, widget in stored.items():
            clone_id = uuid4()
            db.session.add(
                Widget(
                    uuid=clone_id,
                    widget_type=widget.widget_type,
                    schema_version=widget.schema_version,
                    name=widget.name,
                    description=descriptions.get(canonical_widget_id(widget_id)),
                    props=deepcopy(widget.props),
                    revision=1,
                    editors=list(editors),
                )
            )
            remapped[canonical_widget_id(widget_id)] = str(clone_id)
        # Flushed so creation's placeability check sees the clones as
        # widgets the caller edits; the surrounding transaction still
        # rolls them back if creation refuses the copy.
        db.session.flush()
        for node in nodes.values():
            if isinstance(node, dict) and isinstance(node.get("widgetId"), str):
                if clone := remapped.get(canonical_widget_id(node["widgetId"])):
                    node["widgetId"] = clone
        return definition

    @staticmethod
    def _caller_editors() -> list[Any]:
        """The subjects a canvas the caller creates is edited by."""
        properties: dict[str, Any] = {}
        exceptions: list[ValidationError] = []
        populate_subjects(properties, exceptions, include_viewers=False)
        if exceptions:
            raise CanvasInvalidError(exceptions=exceptions)
        return list(properties.get("editors") or [])
