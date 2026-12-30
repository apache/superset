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

from flask import current_app
from marshmallow import ValidationError

from superset import db
from superset.commands.base import BaseCommand, CreateMixin
from superset.commands.utils import populate_subjects
from superset.commands.widget.exceptions import (
    WidgetCreateFailedError,
    WidgetInvalidError,
)
from superset.commands.widget.utils import validate_props
from superset.daos.widget import WidgetDAO
from superset.utils.decorators import on_error, transaction
from superset.widgets.models import Widget

logger = logging.getLogger(__name__)


class CreateWidgetCommand(CreateMixin, BaseCommand):
    def __init__(self, data: dict[str, Any]):
        self._properties = data.copy()

    @transaction(on_error=partial(on_error, reraise=WidgetCreateFailedError))
    def run(self) -> Widget:
        widget = WidgetDAO.create(attributes=self._validated_properties())
        if after_create := current_app.config.get("AFTER_ASSET_CREATE"):
            # Flushed first, as a canvas publish does, so the hook gets the
            # widget's id and uuid on either path.
            db.session.flush()
            after_create(widget, "widget")
        return widget

    def validate(self) -> None:
        self._validated_properties()

    def _validated_properties(self) -> dict[str, Any]:
        """Check the create payload on a copy of what the command was given.

        ``populate_subjects`` and the resolved props land on that copy.
        ``self._properties`` stays the payload the command was constructed with.
        """
        properties = dict(self._properties)
        exceptions: list[ValidationError] = []

        # Resolve the ``editors`` and ``viewers`` payloads into Subjects,
        # defaulting editors to the requesting user and preventing self-lockout.
        populate_subjects(properties, exceptions)
        validate_props(properties, exceptions)

        if exceptions:
            raise WidgetInvalidError(exceptions=exceptions)
        return properties
