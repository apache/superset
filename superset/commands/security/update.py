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
from typing import Any, Optional

from superset.commands.security.exceptions import RLSRuleNotFoundError
from superset.commands.security.utils import (
    BaseRLSRuleCommand,
    handle_rls_name_integrity_error,
    raise_for_datasource_access,
)
from superset.commands.utils import populate_subject_list
from superset.connectors.sqla.models import RowLevelSecurityFilter
from superset.daos.security import RLSDAO
from superset.extensions import db
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)


class UpdateRLSRuleCommand(BaseRLSRuleCommand):
    def __init__(self, model_id: int, data: dict[str, Any]) -> None:
        self._model_id = model_id
        self._properties = data.copy()
        self._tables = self._properties.get("tables", [])
        self._subjects = self._properties.get("subjects", [])
        self._model: Optional[RowLevelSecurityFilter] = None

    @transaction()
    def run(self) -> Any:
        self.validate()
        assert self._model
        with handle_rls_name_integrity_error():
            updated_model = RLSDAO.update(self._model, self._properties)
            db.session.flush()
        return updated_model

    def validate(self) -> None:
        self._model = RLSDAO.find_by_id(int(self._model_id))
        if not self._model:
            raise RLSRuleNotFoundError()

        # Datasource access is validated before revealing whether the
        # requested name is already in use, so an unauthorized caller can't
        # use the duplicate-name response to enumerate rule names.
        # Any update mutates the rule, including one that rebinds it to other
        # tables, which lifts the filter from the tables it leaves. The caller
        # must therefore access the rule's current tables, archived ones
        # included, and the new ones when ``tables`` is present.
        current_tables = RLSDAO.get_tables(self._model)
        raise_for_datasource_access(current_tables)
        self._validate_rls_rule(
            rule_id=self._model.id,
            populate_fn=populate_subject_list,
        )
