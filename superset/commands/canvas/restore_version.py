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
"""Restore a canvas to an earlier version."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial
from uuid import UUID

from sqlalchemy_continuum import version_class

from superset import db, security_manager
from superset.canvas.versions import version_definition
from superset.commands.base import BaseCommand
from superset.commands.canvas.apply_ops import publish_canvas_changed
from superset.commands.canvas.exceptions import (
    CanvasForbiddenError,
    CanvasNotFoundError,
    CanvasUpdateFailedError,
    CanvasVersionNotFoundError,
)
from superset.daos.canvas import CanvasDAO
from superset.exceptions import SupersetSecurityException
from superset.models.canvas import Canvas
from superset.models.core import Theme
from superset.utils import json
from superset.utils.decorators import on_error, transaction
from superset.versioning.baseline import OPERATION_DELETE
from superset.versioning.etag import raise_for_stale_write
from superset.versioning.queries import resolve_version
from superset.versioning.utils import capture_enabled

# Fields a restore takes from the version. Sharing and external management
# stay as they are now; the slug and theme are restored when still valid.
RESTORED_FIELDS = (
    "title",
    "description",
    "css",
    "certified_by",
    "certification_details",
)


@dataclass(frozen=True)
class RestoreResult:
    revision: int
    # Placements of widgets that were deleted, or that the user may no longer
    # place, since the version; they are left out of the restored canvas.
    skipped_placements: list[str] = field(default_factory=list)


class RestoreCanvasVersionCommand(BaseCommand):
    """
    Make an earlier version the canvas' latest one. The restore is itself a
    save, captured as a new version, so nothing in the history is lost.

    It bumps the revision and clears the operation log, so clients reload the
    whole definition instead of replaying changes, and an open draft is
    carried onto the restored canvas unchecked, for its editor to review.
    """

    # The MCP version tools map these to their stable error types, as the
    # chart, dashboard and dataset restore commands declare theirs. A canvas
    # restore can miss in two ways: the canvas itself, or the version.
    not_found_exc = (CanvasNotFoundError, CanvasVersionNotFoundError)
    forbidden_exc = CanvasForbiddenError
    failed_exc = CanvasUpdateFailedError

    def __init__(
        self,
        canvas_uuid: UUID,
        version_uuid: UUID,
        enforce_if_match: bool = False,
    ) -> None:
        """
        :param enforce_if_match: Refuse the restore when the request's
            ``If-Match`` no longer names the canvas' live version, as the
            chart, dashboard and dataset restores do.
        """
        self._uuid = canvas_uuid
        self._version_uuid = version_uuid
        self._enforce_if_match = enforce_if_match

    def run(self) -> RestoreResult:
        canvas_id, result = self._restore()
        publish_canvas_changed(canvas_id)
        return result

    @transaction(on_error=partial(on_error, reraise=CanvasUpdateFailedError))
    def _restore(self) -> tuple[int, RestoreResult]:
        session = db.session()
        if not session.in_transaction():
            session.begin()
        canvas = CanvasDAO.lock(self._validated_canvas().id)

        resolved = resolve_version(
            Canvas, self._uuid, self._version_uuid, entity=canvas
        )
        if resolved is None:
            raise CanvasVersionNotFoundError()
        if self._enforce_if_match:
            # After the row lock, so no save can land between check and write.
            self._raise_for_stale_canvas(canvas)
        version_number, transaction_id = resolved
        target = (
            db.session.query(version_class(Canvas))
            .filter_by(id=canvas.id, uuid=canvas.uuid, transaction_id=transaction_id)
            .one_or_none()
        )
        if target is None or target.operation_type == OPERATION_DELETE:
            raise CanvasVersionNotFoundError()

        definition, skipped = version_definition(canvas, target.definition)
        self._stamp_restore(canvas, self._version_uuid, version_number)
        for name in RESTORED_FIELDS:
            setattr(canvas, name, getattr(target, name))
        if not target.slug or not CanvasDAO.slug_in_use(target.slug, canvas.id):
            canvas.slug = target.slug
        if target.theme_id is None or db.session.get(Theme, target.theme_id):
            canvas.theme_id = target.theme_id
        canvas.definition = json.dumps(definition)
        canvas.definition_version = definition["version"]
        canvas.revision += 1
        CanvasDAO.prune(canvas.id)
        return canvas.id, RestoreResult(
            revision=canvas.revision, skipped_placements=skipped
        )

    def _raise_for_stale_canvas(self, canvas: Canvas) -> None:
        """Raise ``StaleEntityError`` if ``If-Match`` names an older version."""
        # pylint: disable=import-outside-toplevel
        from superset.versioning.api_helpers import (
            concurrency_token_from,
            current_entity_version_info,
        )

        raise_for_stale_write(
            concurrency_token_from(
                current_entity_version_info(
                    Canvas, canvas.id, self._uuid, lock_for_stale_check=True
                )
            )
        )

    def validate(self) -> None:
        self._validated_canvas()

    def _validated_canvas(self) -> Canvas:
        """Load the canvas and refuse a restore it cannot accept."""
        # Without capture the restore would be an untracked overwrite.
        if not capture_enabled(db.session()):
            raise CanvasNotFoundError()
        canvas = CanvasDAO.find_by_id_or_uuid(str(self._uuid))
        if canvas is None:
            raise CanvasNotFoundError()
        try:
            security_manager.raise_for_editorship(canvas)
        except SupersetSecurityException as ex:
            raise CanvasForbiddenError() from ex
        # Its source of truth is elsewhere, and would overwrite the restore.
        if canvas.is_managed_externally:
            raise CanvasForbiddenError()
        return canvas

    @staticmethod
    def _stamp_restore(canvas: Canvas, version_uuid: UUID, version_number: int) -> None:
        """Mark the save as a restore, so history shows "Restored version N"."""
        # pylint: disable=import-outside-toplevel
        from superset.versioning.changes import (
            ACTION_KIND_KEY,
            ACTION_KIND_RESTORE,
            ACTION_META_KEY,
            build_action_headline,
        )

        db.session.info[ACTION_KIND_KEY] = ACTION_KIND_RESTORE
        db.session.info[ACTION_META_KEY] = build_action_headline(
            "canvas",
            canvas.id,
            {"version_uuid": str(version_uuid), "version_number": version_number},
        )
