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
from typing import Any

from marshmallow import ValidationError

from superset import security_manager
from superset.commands.base import UpdateMixin
from superset.commands.theme.exceptions import (
    SystemThemeInUseError,
    SystemThemeProtectedError,
    ThemeForbiddenError,
    ThemeInvalidError,
    ThemeNotFoundError,
)
from superset.commands.utils import compute_subjects
from superset.daos.theme import ThemeDAO
from superset.exceptions import SupersetSecurityException
from superset.models.core import Theme
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class UpdateThemeCommand(UpdateMixin):
    def __init__(self, model_id: int, data: dict[str, Any]):
        self._model_id = model_id
        self._properties = data.copy()

    @transaction(on_error=partial(on_error, reraise=Exception))
    def run(self) -> Theme:
        model, properties = self._validated_model_and_properties()
        return ThemeDAO.update(model, properties)

    def validate(self) -> None:
        self._validated_model_and_properties()

    def _validated_model_and_properties(self) -> tuple[Theme, dict[str, Any]]:
        """Load the theme and check the update without storing either.

        ``compute_subjects`` fills editors on a copy of the submitted payload.
        ``self._properties`` stays the payload the command was constructed with.
        """
        properties = dict(self._properties)
        model = ThemeDAO.find_by_id(self._model_id)
        if not model:
            raise ThemeNotFoundError()

        if model.is_system:
            raise SystemThemeProtectedError()

        # The active system-default/dark theme slot may be edited by admins
        # only; a non-admin editing it would change the theme rendered for
        # every user, including the login page and other admins.
        if (
            model.is_system_default or model.is_system_dark
        ) and not security_manager.is_admin():
            raise SystemThemeInUseError()

        exceptions: list[ValidationError] = []

        # Check editorship on the persisted model FIRST, so that a non-editor
        # cannot PUT themselves onto the editors list.
        try:
            security_manager.raise_for_editorship(model)
        except SupersetSecurityException as ex:
            raise ThemeForbiddenError() from ex

        compute_subjects(
            model,
            properties,
            exceptions,
            include_viewers=False,
        )

        if exceptions:
            raise ThemeInvalidError(exceptions=exceptions)
        return model, properties
