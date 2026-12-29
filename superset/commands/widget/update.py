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

from marshmallow import ValidationError
from sqlalchemy.orm.exc import StaleDataError

from superset import db, security_manager
from superset.commands.base import BaseCommand, UpdateMixin
from superset.commands.utils import compute_subjects
from superset.commands.widget.exceptions import (
    WidgetForbiddenError,
    WidgetInvalidError,
    WidgetNotFoundError,
    WidgetRevisionConflictError,
    WidgetUpdateFailedError,
)
from superset.commands.widget.utils import validate_props
from superset.daos.widget import WidgetDAO
from superset.exceptions import SupersetSecurityException
from superset.utils.decorators import on_error, transaction
from superset.widgets.models import Widget
from superset.widgets.validation import (
    check_structural_change,
    is_structural,
    WidgetContentError,
)

logger = logging.getLogger(__name__)


class UpdateWidgetCommand(UpdateMixin, BaseCommand):
    """
    Update a saved widget.

    When ``expected_revision`` is given (from the ``If-Match`` header), the
    update only applies if the widget is still at that revision.
    """

    def __init__(
        self,
        widget_uuid: str,
        data: dict[str, Any],
        expected_revision: Optional[int] = None,
    ):
        self._widget_uuid = widget_uuid
        self._properties = data.copy()
        self._expected_revision = expected_revision

    @transaction(on_error=partial(on_error, reraise=WidgetUpdateFailedError))
    def run(self) -> Widget:
        model, properties = self._validated_model_and_properties()
        current_revision = model.revision
        properties["revision"] = current_revision + 1
        widget = WidgetDAO.update(model, properties)
        try:
            db.session.flush()
        except StaleDataError as ex:
            # Another writer committed between our read and this UPDATE.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            latest = WidgetDAO.find_by_id(self._widget_uuid, id_column="uuid")
            raise WidgetRevisionConflictError(
                latest.revision if latest else current_revision
            ) from ex
        return widget

    def validate(self) -> None:
        self._validated_model_and_properties()

    def _validated_model_and_properties(self) -> tuple[Widget, dict[str, Any]]:
        """Load the widget and check the update without storing either.

        ``compute_subjects`` and resolved props land on a copy of the submitted
        payload. ``self._properties`` stays the payload the command was
        constructed with. The revision bump belongs to ``run()``.
        """
        properties = dict(self._properties)
        model = WidgetDAO.find_by_id(self._widget_uuid, id_column="uuid")
        if not model:
            raise WidgetNotFoundError(self._widget_uuid)

        # Check editorship on the persisted model first, so that a non-editor
        # cannot PUT themselves onto the editors list.
        try:
            security_manager.raise_for_editorship(model)
        except SupersetSecurityException as ex:
            raise WidgetForbiddenError() from ex

        if (
            self._expected_revision is not None
            and self._expected_revision != model.revision
        ):
            raise WidgetRevisionConflictError(model.revision)

        exceptions: list[ValidationError] = []
        compute_subjects(model, properties, exceptions)
        if is_structural(model.widget_type):
            # ``validate_props`` would refuse the type outright. Values a request
            # only repeats aren't changes, so a client can send the whole widget
            # back with new sharing.
            changed = [
                field
                for field in ("props", "schema_version")
                if field in properties and properties[field] != getattr(model, field)
            ]
            try:
                check_structural_change(model.widget_type, changed)
            except WidgetContentError as ex:
                exceptions.append(
                    ValidationError(ex.messages, field_name=ex.field_name)
                )
        else:
            validate_props(properties, exceptions, model)
        if exceptions:
            raise WidgetInvalidError(exceptions=exceptions)
        return model, properties
