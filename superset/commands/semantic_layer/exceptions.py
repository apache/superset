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
from typing import TypedDict

from flask_babel import lazy_gettext as _, ngettext

from superset.commands.exceptions import (
    CommandException,
    CommandInvalidError,
    CreateFailedError,
    DeleteFailedError,
    ForbiddenError,
    UpdateFailedError,
)


class SemanticViewNotFoundError(CommandException):
    status = 404
    message = _("Semantic view does not exist")


class SemanticViewForbiddenError(ForbiddenError):
    message = _("Changing this semantic view is forbidden")


class SemanticViewInvalidError(CommandInvalidError):
    message = _("Semantic view parameters are invalid.")


class SemanticViewUpdateFailedError(UpdateFailedError):
    message = _("Semantic view could not be updated.")


class SemanticLayerNotFoundError(CommandException):
    status = 404
    message = _("Semantic layer does not exist")


class SemanticLayerForbiddenError(ForbiddenError):
    message = _("Changing this semantic layer is forbidden")


class SemanticLayerInvalidError(CommandInvalidError):
    message = _("Semantic layer parameters are invalid.")


class SemanticLayerCreateFailedError(CreateFailedError):
    message = _("Semantic layer could not be created.")


class SemanticLayerUpdateFailedError(UpdateFailedError):
    message = _("Semantic layer could not be updated.")


class SemanticLayerDeleteFailedError(DeleteFailedError):
    message = _("Semantic layer could not be deleted.")


class SemanticLayerDeleteViewsExistFailedError(SemanticLayerDeleteFailedError):
    """A semantic layer still contains semantic views, so it cannot be deleted."""

    status = 422

    def __init__(
        self, view_count: int | None = None, message: str | None = None
    ) -> None:
        if message is not None:
            super().__init__(message)
            return
        super().__init__(
            ngettext(
                "This semantic layer still contains %(count)s semantic view. "
                "Delete it before deleting the semantic layer.",
                "This semantic layer still contains %(count)s semantic views. "
                "Delete them before deleting the semantic layer.",
                view_count,
                count=view_count,
            )
            if view_count is not None
            else _(
                "This semantic layer still contains semantic views. "
                "Delete them before deleting the semantic layer."
            )
        )


class SemanticLayerDeleteSoftDeletedViewsExistFailedError(
    SemanticLayerDeleteViewsExistFailedError
):
    """Only archived semantic views remain in the layer.

    Subclasses the live-views error so the API maps both to the same 422; only
    the guidance differs, because the archived views are not in the views list.
    """

    def __init__(self, view_count: int, soft_delete_enabled: bool) -> None:
        super().__init__(
            message=ngettext(
                "This semantic layer still contains %(count)s archived semantic "
                "view. Open Recently Archived and delete it permanently before "
                "deleting the semantic layer.",
                "This semantic layer still contains %(count)s archived semantic "
                "views. Open Recently Archived and delete them permanently before "
                "deleting the semantic layer.",
                view_count,
                count=view_count,
            )
            if soft_delete_enabled
            else ngettext(
                "This semantic layer still contains %(count)s archived semantic "
                "view. Turn soft delete back on to delete it permanently from "
                "Recently Archived before deleting the semantic layer.",
                "This semantic layer still contains %(count)s archived semantic "
                "views. Turn soft delete back on to delete them permanently from "
                "Recently Archived before deleting the semantic layer.",
                view_count,
                count=view_count,
            )
        )


class SemanticViewRestoreFailedError(CommandException):
    status = 422
    message = _("Semantic view could not be restored.")


class SemanticViewLogicalDuplicateError(CommandException):
    """Restoring would create a second live view with the same definition."""

    status = 422
    message = _(
        "A semantic view with the same name and definition already exists in "
        "this semantic layer. Delete or rename it before restoring this one."
    )


class SemanticViewSoftDeletedTwinExistsError(SemanticViewInvalidError):
    """An archived view the caller may restore holds this name and definition."""

    def __init__(self) -> None:
        super().__init__(
            str(
                _(
                    "An archived semantic view has the same name and definition. "
                    "Restore it from Recently Archived, or delete it permanently."
                )
            )
        )


class SemanticViewCreateFailedError(CreateFailedError):
    message = _("Semantic view could not be created.")


class SemanticViewDeleteFailedError(DeleteFailedError):
    message = _("Semantic view could not be deleted.")


class SemanticDeleteBlockerDetails(TypedDict):
    """Caller-visible dependency details for one refused semantic view."""

    id: int
    total: int
    dependents: list[dict[str, str | int]]
    inaccessible_count: int
    archived_count: int


class SemanticDeleteDependentsError(CommandException):
    """A semantic view or layer still has live or archived dependent assets."""

    status: int = 409

    def __init__(
        self,
        total: int,
        dependents: list[dict[str, str | int]],
        inaccessible_count: int = 0,
        archived_count: int = 0,
        blocked_view_ids: list[int] | None = None,
        blocked_views: list[SemanticDeleteBlockerDetails] | None = None,
    ) -> None:
        self.blocked_views: list[SemanticDeleteBlockerDetails] = blocked_views or []
        self.archived_count: int = archived_count
        # Bulk view deletes only: which of the selected views have dependents.
        self.blocked_view_ids: list[int] | None = blocked_view_ids
        self.total: int = total
        self.dependents: list[dict[str, str | int]] = dependents
        self.inaccessible_count: int = inaccessible_count
        message: str = ngettext(
            "Semantic source is used by %(count)s dependent asset "
            "and cannot be deleted.",
            "Semantic source is used by %(count)s dependent assets "
            "and cannot be deleted.",
            total,
            count=total,
        )
        message += " " + _(
            "Remove or repoint these assets before deleting the semantic source."
        )
        if archived_count:
            message += " " + ngettext(
                "%(count)s dependent asset is archived.",
                "%(count)s dependent assets are archived.",
                archived_count,
                count=archived_count,
            )
            message += " " + _(
                "Go to Recently Archived to restore and repoint archived assets, "
                "or delete them permanently, or ask an admin for help."
            )
        super().__init__(message)
