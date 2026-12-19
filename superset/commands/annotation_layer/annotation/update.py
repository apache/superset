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
import logging
from functools import partial
from typing import Any, Optional

from flask_appbuilder.models.sqla import Model

from superset.commands.annotation_layer.annotation.base import BaseAnnotationCommand
from superset.commands.annotation_layer.annotation.exceptions import (
    AnnotationNotFoundError,
    AnnotationUpdateFailedError,
)
from superset.daos.annotation_layer import AnnotationDAO
from superset.models.annotations import Annotation
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class UpdateAnnotationCommand(BaseAnnotationCommand):
    def __init__(
        self, model_id: int, data: dict[str, Any], layer_id: Optional[int] = None
    ) -> None:
        self._model_id = model_id
        self._properties = data.copy()
        self._layer_id = layer_id
        self._model: Optional[Annotation] = None

    @transaction(on_error=partial(on_error, reraise=AnnotationUpdateFailedError))
    def run(self) -> Model:
        self.validate()
        assert self._model
        return AnnotationDAO.update(self._model, self._properties)

    def validate(self) -> None:
        model_id = self._model_id
        assert model_id is not None
        self._model = AnnotationDAO.find_by_id(model_id)
        if not self._model:
            raise AnnotationNotFoundError()
        if self._layer_id is not None and self._model.layer_id != self._layer_id:
            raise AnnotationNotFoundError()
        super().validate()
