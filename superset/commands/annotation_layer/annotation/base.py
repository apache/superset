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
from abc import ABC
from datetime import datetime
from typing import Any, Optional

from marshmallow import ValidationError

from superset.commands.annotation_layer.annotation.exceptions import (
    AnnotationDatesValidationError,
    AnnotationInvalidError,
    AnnotationUniquenessValidationError,
)
from superset.commands.annotation_layer.exceptions import AnnotationLayerNotFoundError
from superset.commands.base import BaseCommand
from superset.daos.annotation_layer import AnnotationDAO, AnnotationLayerDAO
from superset.models.annotations import Annotation
from superset.utils.dates import to_naive_utc


class BaseAnnotationCommand(BaseCommand, ABC):
    """Shared validation for annotation create and update commands."""

    _properties: dict[str, Any]
    _model_id: Optional[int] = None

    def _resolve_layer_and_validate_uniqueness(
        self,
        properties: dict[str, Any],
        exceptions: list[ValidationError],
        model: Optional[Annotation] = None,
    ) -> None:
        layer_id: Optional[int] = properties.get("layer")
        short_descr: str = properties.get("short_descr", "")

        if model is not None and (not isinstance(layer_id, int) or not layer_id):
            properties["layer"] = model.layer
            return
        if not isinstance(layer_id, int):
            raise AnnotationLayerNotFoundError()

        annotation_layer = AnnotationLayerDAO.find_by_id(layer_id)
        if not annotation_layer:
            raise AnnotationLayerNotFoundError()
        properties["layer"] = annotation_layer

        if not AnnotationDAO.validate_update_uniqueness(
            layer_id,
            short_descr,
            annotation_id=self._model_id,
        ):
            exceptions.append(AnnotationUniquenessValidationError())

    def _validate_dates(
        self,
        properties: dict[str, Any],
        exceptions: list[ValidationError],
        model: Optional[Annotation] = None,
    ) -> None:
        # Validate date time sanity against the effective range, so a
        # partial update cannot invert the stored start/end dates. Only
        # run the range check when one of the dates is actually in the
        # payload, so an unrelated update is not blocked by a
        # pre-existing inverted stored range. Payload datetimes may be
        # tz-aware while stored values are naive UTC; normalize before
        # comparing (and persisting) so the comparison cannot raise
        # TypeError.
        for field in ("start_dttm", "end_dttm"):
            if properties.get(field) is not None:
                properties[field] = to_naive_utc(properties[field])
        start_dttm: Optional[datetime] = properties.get("start_dttm") or (
            model.start_dttm if model else None
        )
        end_dttm: Optional[datetime] = properties.get("end_dttm") or (
            model.end_dttm if model else None
        )

        dates_changed = any(
            properties.get(field) is not None for field in ("start_dttm", "end_dttm")
        )
        if dates_changed and start_dttm and end_dttm and end_dttm < start_dttm:
            exceptions.append(AnnotationDatesValidationError())

    def _validate_properties(
        self, model: Optional[Annotation] = None
    ) -> dict[str, Any]:
        exceptions: list[ValidationError] = []
        properties = self._properties.copy()
        self._resolve_layer_and_validate_uniqueness(properties, exceptions, model=model)
        self._validate_dates(properties, exceptions, model=model)
        if exceptions:
            raise AnnotationInvalidError(exceptions=exceptions)
        return properties

    def validate(self) -> None:
        self._validate_properties()
