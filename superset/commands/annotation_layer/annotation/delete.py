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
from typing import Optional

from superset.commands.annotation_layer.annotation.exceptions import (
    AnnotationDeleteFailedError,
    AnnotationNotFoundError,
)
from superset.commands.base import BaseCommand
from superset.daos.annotation_layer import AnnotationDAO
from superset.models.annotations import Annotation
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class DeleteAnnotationCommand(BaseCommand):
    def __init__(self, model_ids: list[int], layer_id: Optional[int] = None):
        self._model_ids = model_ids
        self._layer_id = layer_id

    @transaction(on_error=partial(on_error, reraise=AnnotationDeleteFailedError))
    def run(self) -> None:
        models = self._validate()
        AnnotationDAO.delete(models)

    def validate(self) -> None:
        self._validate()

    def _validate(self) -> list[Annotation]:
        # Validate/populate model exists
        models = AnnotationDAO.find_by_ids(self._model_ids)
        if not models or len(models) != len(self._model_ids):
            raise AnnotationNotFoundError()
        if self._layer_id is not None and any(
            model.layer_id != self._layer_id for model in models
        ):
            raise AnnotationNotFoundError()
        return models
