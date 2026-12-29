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
Shared helpers for MCP dashboard mutation tools.

``update_dashboard`` keeps its own variant of the lookup/authorization
helper because its not-found contract differs — it returns a
``DashboardError`` carrying an ``error_type`` rather than the tool's own
response schema; unifying that shape is left to a follow-up.
"""

import logging
from typing import Any, TYPE_CHECKING, TypeVar

from sqlalchemy.exc import SQLAlchemyError

from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
    DashboardRefreshPolicyInvalidError,
)
from superset.exceptions import SupersetSecurityException
from superset.mcp_service.dashboard.schemas import DashboardMutationErrorFields
from superset.mcp_service.utils.url_utils import get_superset_base_url

if TYPE_CHECKING:
    from superset.models.dashboard import Dashboard

logger: logging.Logger = logging.getLogger(__name__)

ResponseT = TypeVar("ResponseT", bound=DashboardMutationErrorFields)


def find_and_authorize_dashboard(
    identifier: int | str,
    response_cls: type[ResponseT],
) -> tuple["Dashboard | None", ResponseT | None]:
    """Return (dashboard, None) on success or (None, error_response) on failure.

    ``response_cls`` is the calling tool's response schema; every failure
    mode is reported through it so the caller has a single pre-condition
    branch. Mirrors the helper in ``update_dashboard``: avoids ImportError
    before Flask app initialisation by co-locating the imports it needs
    with the call site rather than importing them at module load time.
    """
    from superset import security_manager
    from superset.daos.dashboard import DashboardDAO

    try:
        dashboard: Dashboard | None = DashboardDAO.get_by_id_or_slug(identifier)
    except DashboardAccessDeniedError:
        # get_by_id_or_slug re-checks view access and raises access-denied
        # for dashboards the caller cannot see; surface it as the
        # structured permission_denied response instead of an unhandled
        # error.
        return None, response_cls(
            permission_denied=True,
            error=(
                "You do not have permission to access this dashboard. "
                "Ask the user to grant access; do not retry."
            ),
        )
    except DashboardNotFoundError:
        return None, response_cls(
            error=f"Dashboard not found: {identifier!r}",
        )
    except SQLAlchemyError:
        logger.exception("Database error looking up dashboard %r", identifier)
        return None, response_cls(
            error="Failed to look up dashboard due to a database error.",
        )

    if dashboard is None:
        return None, response_cls(
            error=f"Dashboard not found: {identifier!r}",
        )

    try:
        security_manager.raise_for_editorship(dashboard)
    except SupersetSecurityException:
        return None, response_cls(
            permission_denied=True,
            error=(
                f"You don't have permission to edit dashboard "
                f"'{dashboard.dashboard_title}' (ID: {dashboard.id})."
            ),
        )
    except SQLAlchemyError:
        # raise_for_editorship re-queries the dashboard's editor
        # relationship, so a broken session here is just as possible as in
        # the lookup above.
        logger.exception(
            "Database error checking editorship for dashboard %r", identifier
        )
        return None, response_cls(
            error="Failed to verify dashboard edit permission due to a database error.",
        )

    return dashboard, None


def dashboard_url(dashboard: "Dashboard") -> str:
    """Build the user-facing dashboard URL, preferring slug over id."""
    return f"{get_superset_base_url()}/dashboard/{dashboard.slug or dashboard.id}/"


def managed_dashboard_refusal(dashboard: "Dashboard") -> str | None:
    """Return the shared refusal for an externally managed dashboard."""
    if dashboard.is_managed_externally:
        return (
            f"Dashboard '{dashboard.dashboard_title}' (ID: {dashboard.id}) "
            "is managed externally; its source of truth is the external system "
            "and it cannot be changed here. Do not retry."
        )
    return None


def refresh_policy_refusal(dashboard: "Dashboard") -> str | None:
    """Return the refresh-policy refusal for a save that leaves
    ``json_metadata`` unchanged, as ``UpdateDashboardCommand`` would raise it.
    """
    from superset.dashboards.refresh_policy import (
        check_refresh_policy_on_save,
        stored_metadata,
    )

    stored = stored_metadata(dashboard.json_metadata)
    if errors := check_refresh_policy_on_save(stored, stored, {}):
        return "; ".join(error.message for error in errors)
    return None


def save_error_reason(error: DashboardRefreshPolicyInvalidError) -> str:
    """Return the refresh-policy refusal text.

    ``DashboardRefreshPolicyInvalidError`` keeps its reason in ``errors``;
    its ``str()`` is the generic "Dashboard parameters are invalid.". Other
    validation errors raised with it are appended as ``field: message``.
    """
    policy_fields = {item["field"] for item in error.errors or []}
    parts = [item["message"] for item in error.errors or []]
    for field, messages in error.normalized_messages().items():
        if field in policy_fields:
            continue
        text = (
            " ".join(str(message) for message in messages)
            if isinstance(messages, list)
            else str(messages)
        )
        parts.append(f"{field}: {text}")
    return "; ".join(parts)


def time_range_limits_error(
    metadata_overrides: dict[str, Any], stored_json_metadata: str | None
) -> tuple[str, str] | None:
    """``(error_type, message)`` when ``metadata_overrides`` sets dashboard time
    range limits a REST write would refuse, else ``None``.

    The same write check as ``UpdateDashboardCommand``: a bad shape, or a rule
    looser than the global one unless unchanged from ``stored_json_metadata``.
    An omitted or null key has no policy to check.
    """
    from superset.time_range_limits.policy import (
        json_text_limits_errors,
        stored_limits,
        TIME_RANGE_LIMITS_KEY,
        TimeRangeLimitsUnavailableError,
    )
    from superset.utils import json

    if TIME_RANGE_LIMITS_KEY not in metadata_overrides:
        return None
    try:
        errors = json_text_limits_errors(
            json.dumps(
                {TIME_RANGE_LIMITS_KEY: metadata_overrides[TIME_RANGE_LIMITS_KEY]}
            ),
            stored_limits(stored_json_metadata),
            "dashboard",
            f"json_metadata_overrides.{TIME_RANGE_LIMITS_KEY}",
        )
    except TimeRangeLimitsUnavailableError as ex:
        return "TimeRangeLimitsUnavailable", ex.error.message
    if not errors:
        return None
    return "TimeRangeLimitsInvalid", "; ".join(
        f"{field}: {' '.join(messages)}" for field, messages in errors.items()
    )
