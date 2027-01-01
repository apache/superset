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
"""Command that restores a dashboard to a previous version."""

from __future__ import annotations

import logging
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from superset.commands.dashboard.exceptions import (
    DashboardForbiddenError,
    DashboardInvalidError,
    DashboardNotFoundError,
    DashboardSlugConflictError,
    DashboardUpdateFailedError,
)
from superset.commands.version_restore import BaseRestoreVersionCommand
from superset.daos.dashboard import DashboardDAO
from superset.extensions import db
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.time_range_limits.policy import check_restored_limits
from superset.utils import json
from superset.versioning.restore import ChartPurgedDuringRestoreError, RestoreResult

logger: logging.Logger = logging.getLogger(__name__)


class RestoreDashboardVersionCommand(BaseRestoreVersionCommand):
    """Revert a dashboard to a previous version.

    Restores the dashboard's own fields and its chart *membership* — which
    charts sit on it — reattaching only snapshot charts that are still
    available (the rest are left off and reported as skipped). Member
    charts' content is never modified; restoring a chart's content is the
    chart restore endpoint's job. See
    :class:`superset.commands.version_restore.BaseRestoreVersionCommand`
    for the general contract.
    """

    model_cls = Dashboard
    not_found_exc = DashboardNotFoundError
    forbidden_exc = DashboardForbiddenError
    failed_exc = DashboardUpdateFailedError
    conflict_exc = DashboardSlugConflictError
    invalid_exc = DashboardInvalidError

    def _validate_snapshot(self, entity: Dashboard, snapshot: Any) -> None:
        self._validate_slug(entity, snapshot)
        self._validate_native_filter_targets(entity, snapshot)

    @staticmethod
    def _validate_slug(entity: Dashboard, snapshot: Any) -> None:
        # The snapshot carries the slug, and another dashboard may have
        # claimed it since. The update path and soft-delete restore both
        # refuse that twin; a version restore must too, rather than
        # landing two active dashboards on one slug. On the partial-index
        # dialects this is what stands between the user and an opaque
        # IntegrityError at flush; on the full-constraint dialects a
        # soft-deleted claimant can still surface that way (see
        # ``DashboardDAO.validate_update_slug_uniqueness``).
        if snapshot.slug == entity.slug:
            # The restore does not move the dashboard, so it cannot
            # reclaim anything.
            return
        if not DashboardDAO.validate_update_slug_uniqueness(entity.id, snapshot.slug):
            raise DashboardSlugConflictError(snapshot.slug)

    @staticmethod
    def _validate_native_filter_targets(entity: Dashboard, snapshot: Any) -> None:
        # The snapshot carries the native filter configuration, so a restore
        # gets the validation an update of ``json_metadata`` gets: targets the
        # live dashboard lacks go through
        # ``DashboardDAO.validate_native_filter_targets``, and targets it
        # already has are accepted as is.
        try:
            metadata: object = json.loads(snapshot.json_metadata or "{}")
        except (TypeError, ValueError):
            return
        if isinstance(metadata, dict) and "native_filter_configuration" in metadata:
            DashboardDAO.validate_native_filter_targets(
                entity, metadata["native_filter_configuration"]
            )

    def _before_revert(self, entity: Dashboard) -> str | None:
        return entity.json_metadata

    def _after_revert(self, entity: Dashboard, live: str | None) -> None:
        check_restored_limits(
            entity.json_metadata,
            live,
            "dashboard",
            "json_metadata.time_range_limits",
            keep_unchanged_units=True,
        )

    def run(self) -> RestoreResult:
        """Restore, confirming a reported chart-purge race before surfacing it.

        The transaction has rolled back by the time the race reaches here,
        so a fresh read sees the purge's commit. Only when one of the charts
        whose membership the restore was changing is really gone is the
        retryable :class:`ChartPurgedDuringRestoreError` raised. Otherwise,
        or when the confirming read itself fails, the restore fails the
        ordinary way.
        """
        try:
            return super().run()
        except ChartPurgedDuringRestoreError as ex:
            slices: sa.Table = Slice.__table__
            try:
                remaining: set[int] = set(
                    db.session.execute(
                        sa.select(slices.c.id).where(slices.c.id.in_(ex.chart_ids))
                    ).scalars()
                )
            except SQLAlchemyError as read_ex:
                raise self.failed_exc() from read_ex
            if remaining.issuperset(ex.chart_ids):
                raise self.failed_exc() from ex
            logger.info(
                "versioning: dashboard uuid=%s restore lost a race with a purge "
                "of chart(s) %s",
                self._uuid,
                sorted(set(ex.chart_ids) - remaining),
            )
            raise
