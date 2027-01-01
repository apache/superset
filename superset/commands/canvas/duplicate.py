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

from functools import partial
from typing import Any

from superset import db, security_manager
from superset.commands.base import BaseCommand
from superset.commands.canvas.create import CreateCanvasCommand
from superset.commands.canvas.exceptions import (
    CanvasCreateFailedError,
    CanvasForbiddenError,
    CanvasNotFoundError,
)
from superset.daos.canvas import CanvasDAO
from superset.exceptions import SupersetSecurityException
from superset.models.canvas import Canvas
from superset.utils.decorators import on_error, transaction

# ``Canvas.title`` is a ``String(500)``; the schema enforces the same bound
# on a title the caller supplies.
TITLE_MAX_LENGTH = 500


class DuplicateCanvasCommand(BaseCommand):
    """
    Create a copy of a canvas, owned by the caller.

    Duplicating is editors-only, as dashboard copy is. A viewer reads
    placed widgets through the canvas; a copy would make them the editor
    of those widgets (or of copies of them), so they could change and
    reshare widgets that were only shared with them through this canvas.
    A viewer is therefore refused, and the list offers the action only
    to editors. An editor whose placed widget they may not place is
    refused by creation's placeability check, exactly as creating that
    canvas by hand would be.

    The copy carries the definition, description, CSS and theme. It does
    not carry the source's slug (unique), its certification or external
    management (they describe the source, not a copy of it), or its
    editors and viewers: sharing is the caller's to set on the copy, so
    duplicating never grants anyone access they did not already have.
    A canvas the caller cannot read is reported as not found, the same
    as everywhere else in the canvas API.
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
        # one. A readable canvas the caller only views is forbidden:
        # duplicating it would hand them editorship of its widgets.
        source = CanvasDAO.find_by_id_or_uuid(str(self._id_or_uuid))
        if source is None:
            raise CanvasNotFoundError()
        try:
            security_manager.raise_for_editorship(source)
        except SupersetSecurityException as ex:
            raise CanvasForbiddenError() from ex
        return source

    def _properties(self, source: Canvas) -> dict[str, Any]:
        title = self._title or f"Copy of {source.title}"
        properties: dict[str, Any] = {
            "title": title[:TITLE_MAX_LENGTH],
            # Loaded rather than copied raw, so inline props are upgraded
            # to their widgets' current schema versions, as a read of the
            # source would present them.
            "definition": CanvasDAO.load(source),
        }
        for field in ("description", "css", "theme_id"):
            if (value := getattr(source, field)) is not None:
                properties[field] = value
        return properties
