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
from flask_babel import lazy_gettext as _
from marshmallow.validate import ValidationError

from superset.commands.exceptions import (
    CommandInvalidError,
    CreateFailedError,
    DeleteFailedError,
    ForbiddenError,
    ObjectNotFoundError,
    UpdateFailedError,
)


class DashboardSavedViewDisabledError(ObjectNotFoundError):
    """The DASHBOARD_SAVED_VIEWS feature flag is off."""

    def __init__(self) -> None:
        super().__init__("Dashboard saved views")


class DashboardSavedViewNotFoundError(ObjectNotFoundError):
    def __init__(self, view_id: str | None = None) -> None:
        super().__init__("Dashboard saved view", view_id)


class DashboardSavedViewForbiddenError(ForbiddenError):
    """Guests and anonymous users cannot own a saved view."""

    message = _("Saved views are only available to signed-in users.")


class DashboardSavedViewInvalidError(CommandInvalidError):
    message = _("Dashboard saved view parameters are invalid.")


class DashboardSavedViewNameExistsValidationError(ValidationError):
    def __init__(self) -> None:
        super().__init__(
            [_("You already have a view with this name on this dashboard.")],
            field_name="name",
        )


class DashboardSavedViewLimitValidationError(ValidationError):
    def __init__(self, limit: int) -> None:
        super().__init__(
            [
                _(
                    "You can save at most %(limit)s views per user per dashboard. "
                    "Delete a view to save a new one.",
                    limit=limit,
                )
            ],
            field_name="name",
        )


class DashboardSavedViewDataMaskValidationError(ValidationError):
    def __init__(self, message: str) -> None:
        super().__init__([message], field_name="data_mask")


class DashboardSavedViewCreateFailedError(CreateFailedError):
    message = _("The saved view could not be created.")


class DashboardSavedViewUpdateFailedError(UpdateFailedError):
    message = _("The saved view could not be updated.")


class DashboardSavedViewDeleteFailedError(DeleteFailedError):
    message = _("The saved view could not be deleted.")
