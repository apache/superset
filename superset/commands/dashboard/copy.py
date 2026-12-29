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
from datetime import datetime
from functools import partial
from typing import Any

from marshmallow import ValidationError

from superset import is_feature_enabled, security_manager
from superset.commands.base import BaseCommand
from superset.commands.dashboard.exceptions import (
    DashboardCopyError,
    DashboardForbiddenError,
    DashboardInvalidError,
    DashboardRefreshPolicyInvalidError,
    DashboardTimeRangeLimitsShapeError,
)
from superset.daos.dashboard import DashboardDAO
from superset.dashboards.refresh_policy import (
    check_refresh_policy,
    fit_new_dashboard_refresh_settings,
    log_refresh_policy_change,
    merge_stored_policy,
    POLICY_KEY,
    stored_metadata,
)
from superset.models.dashboard import Dashboard
from superset.time_range_limits.adjustments import (
    check_consent,
    FINGERPRINT_KEY,
    limit_adjustments,
    TimeRangeAdjustment,
)
from superset.time_range_limits.policy import (
    clamp_inherited_copy_limits,
    json_text_limits_problems,
    limits_errors,
    stored_limits,
    TIME_RANGE_LIMITS_KEY,
)
from superset.time_range_limits.save_check import fit_copy_filter_defaults
from superset.utils import json
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)


class CopyDashboardCommand(BaseCommand):
    def __init__(self, original_dash: Dashboard, data: dict[str, Any]) -> None:
        self._original_dash = original_dash
        self._properties = data.copy()
        self._adjust_time_ranges = bool(
            self._properties.pop("adjust_time_ranges", False)
        )
        self._fingerprint: str | None = self._properties.pop(FINGERPRINT_KEY, None)
        self._adjustments: list[TimeRangeAdjustment] = []
        self._source_key = str(original_dash.uuid) if original_dash.uuid else ""

    @transaction(on_error=partial(on_error, reraise=DashboardCopyError))
    def run(self) -> Dashboard:
        self.validate()
        # Declare the high-level avenue before the copy touches the
        # session. The change-record listener stamps
        # ``version_transaction.action_kind = 'clone'`` so the new
        # dashboard's baseline records read as "Cloned from <source>"
        # in the timeline instead of "Dashboard created".
        # Method-scoped imports — defer the versioning bootstrap path
        # (``Model.metadata`` and Continuum-adjacent setup) out of this
        # command's module-load graph; see ``changes.py`` module
        # docstring for the broader init-order rationale.
        from superset import db
        from superset.versioning.changes import ACTION_KIND_CLONE, ACTION_KIND_KEY

        db.session.info[ACTION_KIND_KEY] = ACTION_KIND_CLONE
        dashboard = DashboardDAO.copy_dashboard(self._original_dash, self._properties)
        if is_feature_enabled("AUTO_REFRESH_POLICY"):
            metadata = dashboard.params_dict
            if POLICY_KEY in metadata and metadata[POLICY_KEY] is None:
                metadata.pop(POLICY_KEY)
                dashboard.json_metadata = json.dumps(metadata)
        log_refresh_policy_change(
            dashboard.id, None, dashboard.params_dict.get(POLICY_KEY), "copy"
        )
        if errors := fit_copy_filter_defaults(
            dashboard, datetime.now(), self._adjustments, self._source_key
        ):
            raise DashboardInvalidError(exceptions=[ValidationError(errors)])
        check_consent(self._adjustments, self._adjust_time_ranges, self._fingerprint)
        return dashboard

    def validate(self) -> None:
        if not self._properties.get("dashboard_title") or not self._properties.get(
            "json_metadata"
        ):
            raise DashboardInvalidError()
        if not security_manager.is_editor(self._original_dash):
            raise DashboardForbiddenError()

        self._validate_time_range_limits()
        self._validate_refresh_policy()

    def _validate_time_range_limits(self) -> None:
        metadata = json.loads(self._properties["json_metadata"])
        if (
            TIME_RANGE_LIMITS_KEY not in metadata
            and not self._properties.get("replace_metadata", False)
            and TIME_RANGE_LIMITS_KEY in self._original_dash.params_dict
        ):
            metadata[TIME_RANGE_LIMITS_KEY] = self._original_dash.params_dict[
                TIME_RANGE_LIMITS_KEY
            ]
        shape, errors = json_text_limits_problems(
            json.dumps(metadata),
            stored_limits(self._original_dash.json_metadata),
            "dashboard",
            "json_metadata.time_range_limits",
            check_every_unit=True,
        )
        if shape:
            raise DashboardTimeRangeLimitsShapeError(
                exceptions=[ValidationError(shape)]
            )
        if errors:
            raise DashboardInvalidError(exceptions=[ValidationError(errors)])
        self._adjustments = []
        if TIME_RANGE_LIMITS_KEY in metadata:
            raw = metadata[TIME_RANGE_LIMITS_KEY]
            try:
                metadata[TIME_RANGE_LIMITS_KEY] = clamp_inherited_copy_limits(
                    raw, stored_limits(self._original_dash.json_metadata)
                )
            except ValidationError as ex:
                errors = limits_errors(
                    "json_metadata.time_range_limits", ex.normalized_messages()
                )
                raise DashboardInvalidError(
                    exceptions=[ValidationError(errors)]
                ) from ex
            self._adjustments = limit_adjustments(
                self._properties["dashboard_title"],
                raw,
                metadata[TIME_RANGE_LIMITS_KEY],
                self._source_key,
            )
        self._properties["json_metadata"] = json.dumps(metadata)

    def _validate_refresh_policy(self) -> None:
        if not is_feature_enabled("AUTO_REFRESH_POLICY"):
            return

        source_metadata = stored_metadata(self._original_dash.json_metadata)
        stored_policy = source_metadata.get(POLICY_KEY)
        submitted = json.loads(self._properties["json_metadata"])
        replace = bool(self._properties.get("replace_metadata"))
        merged = not replace and merge_stored_policy(submitted, stored_policy)
        metadata = {} if replace else source_metadata
        metadata.update(submitted)
        if errors := check_refresh_policy(metadata):
            raise DashboardRefreshPolicyInvalidError(
                [], errors, fit_new_dashboard_refresh_settings(metadata)
            )
        if merged:
            self._properties["json_metadata"] = json.dumps(submitted)
