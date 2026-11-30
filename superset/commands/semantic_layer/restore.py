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
"""Restore an archived semantic view."""

from __future__ import annotations

from typing import Any

from superset.commands.restore import BaseRestoreCommand
from superset.commands.semantic_layer.exceptions import (
    SemanticViewForbiddenError,
    SemanticViewLogicalDuplicateError,
    SemanticViewNotFoundError,
    SemanticViewRestoreFailedError,
)
from superset.commands.utils import current_user_can_modify_object
from superset.daos.semantic_layer import SemanticViewDAO
from superset.semantic_layers.models import SemanticView
from superset.utils import json


class RestoreSemanticViewCommand(BaseRestoreCommand[SemanticView]):
    """Restore an archived semantic view with the same identity.

    Restore never calls the provider: the view comes back as it was archived,
    and if its upstream definition changed it fails the way a live view would.
    """

    dao = SemanticViewDAO
    not_found_exc = SemanticViewNotFoundError
    forbidden_exc = SemanticViewForbiddenError
    restore_failed_exc = SemanticViewRestoreFailedError

    def authorize(self, model: SemanticView) -> None:
        """Allow the people who may delete the view: admins and its creator."""
        if not current_user_can_modify_object(model):
            raise SemanticViewForbiddenError()

    def prepare_restore(self, model: SemanticView) -> None:
        """Refuse a restore that would give the layer two live twins."""
        configuration: Any = model.configuration
        twin: SemanticView | None = SemanticViewDAO.find_twin(
            model.name,
            str(model.semantic_layer_uuid),
            json.loads(configuration)
            if isinstance(configuration, str)
            else configuration or {},
            exclude_uuid=str(model.uuid),
        )
        if twin is not None and twin.deleted_at is None:
            raise SemanticViewLogicalDuplicateError()
