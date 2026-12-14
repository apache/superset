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

"""
MCP tool: restore_dashboard
"""

import logging
from typing import Any, TYPE_CHECKING

from fastmcp import Context
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.dashboard.exceptions import (
    DashboardForbiddenError,
    DashboardNotFoundError,
    DashboardSlugConflictError,
)
from superset.commands.exceptions import CommandException
from superset.extensions import event_logger
from superset.mcp_service.dashboard.schemas import (
    RestoreDashboardRequest,
    RestoreDashboardResponse,
)
from superset.mcp_service.dashboard.tool.governance_utils import (
    managed_dashboard_refusal,
)
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    report_tool_error,
    safe_error,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from superset.models.dashboard import Dashboard


def _find_dashboard_for_restore(identifier: int | str) -> Any | None:
    """Resolve a dashboard by numeric ID or UUID, including soft-deleted rows.

    Both bypasses mirror ``BaseRestoreCommand.validate``'s own lookup:
    ``skip_visibility_filter`` unhides the soft-deleted row, and
    ``skip_base_filter`` keeps an editor's own trash reachable even when the
    entity's RBAC base_filter has no editorship leg (a lost grant must not
    hide a row from the one audience that can restore it). The restore
    audience is enforced by ``RestoreDashboardCommand`` via
    ``raise_for_editorship``.
    """
    from superset.daos.dashboard import DashboardDAO

    return DashboardDAO.find_by_id_or_uuid(
        str(identifier),
        skip_base_filter=True,
        skip_visibility_filter=True,
    )


def _rollback() -> None:
    from superset import db

    try:
        db.session.rollback()  # pylint: disable=consider-using-transaction
    except SQLAlchemyError:
        logger.warning(
            "Database rollback failed during restore_dashboard error handling"
        )


def _pre_restore_refusal(dashboard: "Dashboard") -> RestoreDashboardResponse | None:
    """Reject externally managed dashboards and rows not in trash."""
    refusal: str | None = managed_dashboard_refusal(dashboard)
    if refusal is not None:
        return RestoreDashboardResponse(
            success=False,
            managed_externally=True,
            error=refusal,
        )

    if dashboard.deleted_at is None:
        return RestoreDashboardResponse(
            success=False,
            error=(
                f"Dashboard '{dashboard.dashboard_title}' (id={dashboard.id}) is not "
                "in trash; nothing to restore."
            ),
            error_type="NotDeleted",
        )
    return None


def _restore_error_type(ex: Exception) -> str:
    """Return the response ``error_type`` for a failed restore.

    The caller can resolve a slug conflict by renaming a dashboard, so it keeps
    a distinct error type; other failures use their ``SupersetErrorType``.
    """
    if isinstance(ex, DashboardSlugConflictError):
        return "DashboardSlugConflictError"
    return safe_error(ex).code


@tool(
    tags=["mutate"],
    class_permission_name="Dashboard",
    annotations=ToolAnnotations(
        title="Restore dashboard",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def restore_dashboard(
    request: RestoreDashboardRequest, ctx: Context
) -> RestoreDashboardResponse:
    """Restore a soft-deleted dashboard from Recently archived (trash).

    Externally managed dashboards refuse mutations with
    ``managed_externally=True``; do not retry or request more permissions.

    Identify the dashboard by numeric ID or UUID string (slug lookup does not
    cover trashed dashboards). Only dashboards that were soft-deleted (moved
    to trash while the ``SOFT_DELETE`` feature flag was enabled) can be
    restored; permanently deleted dashboards are unrecoverable. The caller
    must be an editor of the dashboard (owners and Admins qualify).

    Example:
    ```json
    {"identifier": 42}
    ```

    Returns success with the restored dashboard's id/title, or an error. When
    the caller lacks permission, ``permission_denied`` is true — do not retry;
    ask the user.
    """
    await ctx.info("Restoring dashboard: identifier=%s" % (request.identifier,))

    try:
        dashboard = _find_dashboard_for_restore(request.identifier)
    except SQLAlchemyError:
        _rollback()
        logger.exception("Dashboard lookup failed during restore_dashboard")
        return RestoreDashboardResponse(
            success=False,
            error="Dashboard lookup failed due to a database error.",
            error_type="LookupFailed",
        )
    if not dashboard:
        display_id = str(request.identifier)[:200]
        msg = f"No dashboard found with identifier: {display_id}."
        return RestoreDashboardResponse(success=False, error=msg, error_type="NotFound")

    dashboard_id = dashboard.id

    # The lookup above deliberately bypasses the RBAC base filter (see
    # _find_dashboard_for_restore), so enforce the restore audience *before*
    # composing any response that embeds the dashboard's title: without this
    # gate, iterating identifiers would disclose the existence and exact title
    # of dashboards the caller cannot see (the web API answers 404 for those).
    from superset import security_manager
    from superset.exceptions import SupersetSecurityException

    try:
        try:
            security_manager.raise_for_editorship(dashboard)
        except SupersetSecurityException:
            from superset.daos.dashboard import DashboardDAO

            # Distinguish "visible but not an editor" from "outside the
            # caller's RBAC scope": the latter must be indistinguishable
            # from a dashboard that does not exist.
            visible = DashboardDAO.find_by_id_or_uuid(
                str(request.identifier), skip_visibility_filter=True
            )
            if visible is None:
                display_id = str(request.identifier)[:200]
                return RestoreDashboardResponse(
                    success=False,
                    error=f"No dashboard found with identifier: {display_id}.",
                    error_type="NotFound",
                )
            await ctx.warning(
                "Permission denied restoring dashboard id=%s" % (dashboard_id,)
            )
            return RestoreDashboardResponse(
                success=False,
                permission_denied=True,
                error=(
                    f"You do not have permission to restore dashboard "
                    f"id={dashboard_id}. Ask the user to restore it or grant "
                    "access; do not retry."
                ),
                error_type="Forbidden",
            )
    except SQLAlchemyError:
        _rollback()
        logger.exception("Editorship check failed during restore_dashboard")
        return RestoreDashboardResponse(
            success=False,
            error="Dashboard lookup failed due to a database error.",
            error_type="LookupFailed",
        )

    # Dashboard titles are user-controlled and must remain exact in response text.
    dashboard_name = dashboard.dashboard_title

    pre_restore_refusal: RestoreDashboardResponse | None = _pre_restore_refusal(
        dashboard
    )
    if pre_restore_refusal is not None:
        return pre_restore_refusal

    # The try/except sits inside log_context so failed restore attempts are
    # recorded in the audit log too — the context manager does not log when
    # an exception propagates through it.
    with event_logger.log_context(action="mcp.restore_dashboard"):
        try:
            from superset.commands.dashboard.restore import RestoreDashboardCommand

            command: RestoreDashboardCommand = RestoreDashboardCommand(
                str(dashboard.uuid)
            )
            command.run()

            return RestoreDashboardResponse(
                success=True,
                restored_id=dashboard_id,
                restored_name=dashboard_name,
                message=" ".join(
                    [
                        f"Restored dashboard '{dashboard_name}' "
                        f"(id={dashboard_id}) from trash.",
                        *command.warnings,
                    ]
                ),
            )
        except DashboardForbiddenError:
            await ctx.warning(
                "Permission denied restoring dashboard id=%s" % (dashboard_id,)
            )
            return RestoreDashboardResponse(
                success=False,
                permission_denied=True,
                error=(
                    f"You do not have permission to restore dashboard "
                    f"'{dashboard_name}' (id={dashboard_id}). Ask the user to "
                    "restore it or grant access; do not retry."
                ),
                error_type="Forbidden",
            )
        except DashboardNotFoundError:
            msg = f"Dashboard id={dashboard_id} is no longer restorable."
            return RestoreDashboardResponse(
                success=False, error=msg, error_type="NotFound"
            )
        except (CommandException, SQLAlchemyError, ValueError) as ex:
            _rollback()
            await report_tool_error(
                ctx,
                "Dashboard restore failed",
                ex,
                dashboard_id=dashboard_id,
            )
            return internal_error_response(
                RestoreDashboardResponse,
                "Dashboard restore failed",
                ex,
                log=False,
                success=False,
                error_type=_restore_error_type(ex),
            )
