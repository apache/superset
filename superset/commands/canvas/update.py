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
"""Update a canvas' properties and sharing."""

from __future__ import annotations

from functools import partial
from typing import Any

from marshmallow import ValidationError

from superset import security_manager
from superset.commands.base import BaseCommand, UpdateMixin
from superset.commands.canvas.apply_ops import publish_canvas_changed
from superset.commands.canvas.exceptions import (
    CanvasForbiddenError,
    CanvasInvalidError,
    CanvasNotFoundError,
    CanvasUpdateFailedError,
)
from superset.commands.canvas.utils import validate_metadata
from superset.commands.utils import compute_subjects, raise_if_managed_externally
from superset.daos.canvas import CanvasDAO
from superset.exceptions import SupersetSecurityException
from superset.models.canvas import Canvas
from superset.utils.decorators import on_error, transaction


class UpdateCanvasCommand(UpdateMixin, BaseCommand):
    """
    Update the canvas' properties, metadata and sharing. The definition changes
    only through operations (``ApplyCanvasOperationsCommand``).
    """

    def __init__(self, model_id: int, data: dict[str, Any]) -> None:
        self._model_id = model_id
        self._properties = data.copy()

    def run(self) -> Canvas:
        canvas = self._update()
        # The properties are not in the definition and have no operation log,
        # so this nudge is all an open viewer gets; publishing it after the
        # transaction keeps a rolled-back change unannounced.
        publish_canvas_changed(self._model_id)
        return canvas

    @transaction(on_error=partial(on_error, reraise=CanvasUpdateFailedError))
    def _update(self) -> Canvas:
        model, properties = self._validated_model_and_properties()
        return CanvasDAO.update(model, properties)

    def validate(self) -> None:
        self._validated_model_and_properties()

    def _validated_model_and_properties(self) -> tuple[Canvas, dict[str, Any]]:
        """Load the canvas and check the update without storing either.

        ``compute_subjects`` fills editors and viewers on a copy of the
        submitted payload. ``self._properties`` stays the payload the command
        was constructed with.
        """
        properties = dict(self._properties)
        model = CanvasDAO.find_by_id(self._model_id)
        if model is None:
            raise CanvasNotFoundError()
        # Editorship is checked on the stored canvas first, so a non-editor
        # cannot add themselves to the editors.
        try:
            security_manager.raise_for_editorship(model)
        except SupersetSecurityException as ex:
            raise CanvasForbiddenError() from ex
        raise_if_managed_externally(model, CanvasForbiddenError)
        exceptions: list[ValidationError] = []
        compute_subjects(model, properties, exceptions)
        validate_metadata(properties, exceptions, model.id)
        if exceptions:
            raise CanvasInvalidError(exceptions=exceptions)
        return model, properties
