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
from typing import Optional, TYPE_CHECKING

from flask_babel import gettext as __, lazy_gettext as _
from marshmallow.validate import ValidationError

if TYPE_CHECKING:
    from superset.models.dashboard import Dashboard

from superset.commands.exceptions import (
    CommandException,
    CommandInvalidError,
    CreateFailedError,
    DeleteFailedError,
    ForbiddenError,
    ImportFailedError,
    ObjectNotFoundError,
    UpdateFailedError,
)
from superset.dashboards.refresh_policy import (
    FittedRefreshSettings,
    RefreshPolicyError,
)


class DashboardSlugExistsValidationError(ValidationError):
    """
    Marshmallow validation error for dashboard slug already exists
    """

    def __init__(self) -> None:
        super().__init__([_("Must be unique")], field_name="slug")


class DashboardInvalidError(CommandInvalidError):
    message = _("Dashboard parameters are invalid.")

    def __init__(
        self,
        message: str = "",
        exceptions: Optional[list[ValidationError]] = None,
        errors: Optional[list[dict[str, str]]] = None,
    ) -> None:
        """Carry optional field codes alongside ordinary validation messages."""
        self.errors = errors
        super().__init__(message=message, exceptions=exceptions)


class DashboardTimeRangeLimitsShapeError(DashboardInvalidError):
    """``json_metadata.time_range_limits`` isn't a valid policy (bad shape, or a
    unit that isn't available), answered with 400 like the schema's checks."""

    status = 400


class DashboardLayoutInvalidError(DashboardInvalidError):
    """A malformed chart layout prevents rebuilding dashboard membership."""


class DashboardSlugReservedValidationError(ValidationError):
    """The slug is held by a soft-deleted dashboard (full-constraint dialects)."""

    def __init__(self, slug: str, holder: "Dashboard") -> None:
        super().__init__(
            [
                __(
                    "Slug %(slug)s belongs to the soft-deleted dashboard "
                    "%(uuid)s. Restore it via POST "
                    "/api/v1/dashboard/%(uuid)s/restore, or use a different "
                    "slug.",
                    slug=slug,
                    uuid=holder.uuid,
                )
            ],
            field_name="slug",
        )


class DashboardRefreshPolicyInvalidError(DashboardInvalidError):
    """
    Invalid auto-refresh policy. ``errors`` lists each policy field with its
    code; ``normalized_messages()`` also keeps the other validation errors.
    """

    def __init__(
        self,
        exceptions: list[ValidationError],
        errors: list[RefreshPolicyError],
        fitted: FittedRefreshSettings | None = None,
    ) -> None:
        """
        Preserve ordinary validation messages alongside coded policy errors.
        ``fitted`` holds the settings within the admin's limits a new
        dashboard could use instead, when only those limits are broken.
        """
        self.fitted = fitted
        field_errors = [
            {
                "field": f"json_metadata.{error.field}",
                "code": error.code,
                "message": error.message,
            }
            for error in errors
        ]
        super().__init__(
            exceptions=exceptions
            + [
                ValidationError([error["message"]], field_name=error["field"])
                for error in field_errors
            ],
            errors=field_errors,
        )


class DashboardNotFoundError(ObjectNotFoundError):
    def __init__(
        self, dashboard_id: Optional[str] = None, exception: Optional[Exception] = None
    ) -> None:
        super().__init__("Dashboard", dashboard_id, exception)


class DashboardCreateFailedError(CreateFailedError):
    message = _("Dashboards could not be created.")


class DashboardUpdateFailedError(UpdateFailedError):
    message = _("Dashboard could not be updated.")


class DashboardNativeFiltersUpdateFailedError(UpdateFailedError):
    message = _("Dashboard native filters could not be patched.")


class DashboardChartCustomizationsUpdateFailedError(UpdateFailedError):
    message = _("Dashboard chart customizations could not be updated.")


class DashboardColorsConfigUpdateFailedError(UpdateFailedError):
    message = _("Dashboard color configuration could not be updated.")


class DashboardRestoreFailedError(UpdateFailedError):
    # Restore semantically clears ``deleted_at``; it is an UPDATE, not a new
    # row. ``UpdateFailedError`` is the nearest typed middle-tier base in the
    # codebase. A dedicated ``RestoreFailedError`` in
    # ``superset/commands/exceptions.py`` would be more precise across the
    # entity rollouts; extracting it there is left as a cross-entity follow-up.
    message = _("Dashboard could not be restored.")


class DashboardSlugConflictError(CommandException):
    status = 422
    message = _(
        "Dashboard cannot be restored because its slug is now used by "
        "another active dashboard. Rename one of the dashboards and retry."
    )


class DashboardDeleteFailedError(DeleteFailedError):
    message = _("Dashboard could not be deleted.")


class DashboardDeleteEmbeddedFailedError(DeleteFailedError):
    message = _("Embedded dashboard could not be deleted.")


class DashboardDeleteFailedReportsExistError(DashboardDeleteFailedError):
    message = _("There are associated alerts or reports")


class DashboardForbiddenError(ForbiddenError):
    message = _("Changing this Dashboard is forbidden")


class DashboardImportError(ImportFailedError):
    message = _("Import dashboard failed for an unknown reason")


class DashboardAccessDeniedError(ForbiddenError):
    message = _("You don't have access to this dashboard.")


class DashboardCopyError(CommandInvalidError):
    message = _("Dashboard cannot be copied due to invalid parameters.")


class DashboardFaveError(CommandInvalidError):
    message = _("Dashboard cannot be favorited.")


class DashboardUnfaveError(CommandInvalidError):
    message = _("Dashboard cannot be unfavorited.")
