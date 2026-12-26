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

from superset.commands.base import BaseCommand
from superset.commands.css.exceptions import (
    CssTemplateDeleteFailedError,
    CssTemplateNotFoundError,
)
from superset.daos.css import CssTemplateDAO
from superset.models.core import CssTemplate
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class DeleteCssTemplateCommand(BaseCommand):
    def __init__(self, model_ids: list[int]):
        self._model_ids = model_ids

    @transaction(on_error=partial(on_error, reraise=CssTemplateDeleteFailedError))
    def run(self) -> None:
        models = self._load_models()
        self._validate_models(models)
        CssTemplateDAO.delete(models)

    def validate(self) -> None:
        self._validate_models(self._load_models())

    def _load_models(self) -> list[CssTemplate]:
        return CssTemplateDAO.find_by_ids(self._model_ids)

    def _validate_models(self, models: list[CssTemplate]) -> None:
        if not models or len(models) != len(self._model_ids):
            raise CssTemplateNotFoundError()
