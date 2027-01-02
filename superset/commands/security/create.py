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
from typing import Any

from superset.commands.security.utils import (
    BaseRLSRuleCommand,
    handle_rls_name_integrity_error,
)
from superset.daos.security import RLSDAO
from superset.extensions import db
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)


class CreateRLSRuleCommand(BaseRLSRuleCommand):
    def __init__(self, data: dict[str, Any]) -> None:
        self._properties = data.copy()

    @transaction()
    def run(self) -> Any:
        properties = self._validated_properties()
        with handle_rls_name_integrity_error():
            new_model = RLSDAO.create(attributes=properties)
            db.session.flush()
        return new_model

    def validate(self) -> None:
        self._validated_properties()

    def _validated_properties(self) -> dict[str, Any]:
        """
        Return the RLS rule attributes to persist.

        Tables and subjects are resolved on a copy. ``self._properties`` stays
        the submitted payload.
        """
        return self._validate_rls_rule(self._properties)
