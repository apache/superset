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
from superset.commands.security.exceptions import (
    RLSRuleNotFoundError,
    RuleDeleteFailedError,
)
from superset.commands.security.utils import raise_for_datasource_access
from superset.connectors.sqla.models import RowLevelSecurityFilter
from superset.daos.security import RLSDAO
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class DeleteRLSRuleCommand(BaseCommand):
    def __init__(self, model_ids: list[int]):
        self._model_ids = model_ids

    @transaction(on_error=partial(on_error, reraise=RuleDeleteFailedError))
    def run(self) -> None:
        models = self._load_models()
        self._validate_models(models)
        RLSDAO.delete(models)

    def validate(self) -> None:
        self._validate_models(self._load_models())

    def _load_models(self) -> list[RowLevelSecurityFilter]:
        """Return the RLS rules named by ``self._model_ids``."""
        return RLSDAO.find_by_ids(self._model_ids)

    def _validate_models(self, models: list[RowLevelSecurityFilter]) -> None:
        """
        Check that every requested rule exists and that the caller can
        access every datasource those rules reference.
        """
        if not models or len(models) != len(self._model_ids):
            raise RLSRuleNotFoundError()
        # Apply the same datasource access check as create/update: a caller may
        # only delete a rule if they can access every datasource it references,
        # including archived ones the ``tables`` relationship hides.
        raise_for_datasource_access(RLSDAO.find_tables(self._model_ids))
