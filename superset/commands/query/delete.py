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
from superset.commands.query.exceptions import (
    SavedQueryDeleteFailedError,
    SavedQueryNotFoundError,
)
from superset.daos.query import SavedQueryDAO
from superset.models.sql_lab import SavedQuery
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class DeleteSavedQueryCommand(BaseCommand):
    def __init__(self, model_ids: list[int]):
        self._model_ids = model_ids

    @transaction(on_error=partial(on_error, reraise=SavedQueryDeleteFailedError))
    def run(self) -> None:
        models = self.validate()
        if models is None:
            models = self._validated_models()
        SavedQueryDAO.delete(models)

    def validate(self) -> list[SavedQuery]:  # type: ignore[override]
        return self._validated_models()

    def _validated_models(self) -> list[SavedQuery]:
        """Load every selected saved query without storing it on the command."""
        models = SavedQueryDAO.find_by_ids(self._model_ids)
        if not models or len(models) != len(self._model_ids):
            raise SavedQueryNotFoundError()
        return models
