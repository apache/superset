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
"""Command that restores a chart to a previous version."""

from __future__ import annotations

from typing import Any

from marshmallow import ValidationError

from superset.commands.chart.exceptions import (
    ChartForbiddenError,
    ChartNotFoundError,
    ChartUpdateFailedError,
)
from superset.commands.chart.utils import (
    raise_for_chart_datasource_access,
    raise_for_saved_query_ownership,
)
from superset.commands.utils import get_datasource_by_id
from superset.commands.version_restore import BaseRestoreVersionCommand
from superset.exceptions import SupersetSecurityException
from superset.extensions import db
from superset.models.slice import Slice
from superset.versioning.queries import resolve_version
from superset.versioning.restore import lock_snapshot_datasource


class RestoreChartVersionCommand(BaseRestoreVersionCommand):
    """Revert a chart to a previous version.

    The restore is non-destructive: it produces a new version row (authored
    by the restoring user), so prior versions remain in the history and the
    change is itself reversible. The base builds the ``@transaction``
    boundary from :attr:`failed_exc`, binding the commit that fires
    Continuum's ``after_flush`` hook — the one that writes the new version
    row — to this command's lifecycle.
    """

    model_cls = Slice
    not_found_exc = ChartNotFoundError
    forbidden_exc = ChartForbiddenError
    failed_exc = ChartUpdateFailedError

    def _lock_dependencies(self, entity: Any) -> None:
        """Lock the version's datasource before the chart row.

        A datasource rename locks the datasource and then its charts, so the
        restore takes the same order to avoid a deadlock. The chart lock that
        follows re-reads and revalidates the chart as before.
        """
        snapshot: tuple[int, int] | None = resolve_version(
            Slice, self._uuid, self._version_uuid, entity=entity
        )
        if snapshot is not None:
            lock_snapshot_datasource(Slice, entity, snapshot[1])

    def _validate_restore_access(self, entity: Any) -> None:
        """Re-run the create/update data-access check on the restored content.

        A chart reads whatever data source its stored ``datasource_id`` /
        ``datasource_type`` name, and a restore can swap those for an earlier
        snapshot's. The editor is re-authorized against the snapshot's data
        source with the same binding checks ``UpdateChartCommand`` applies, in
        the same order: saved-query ownership first, then the datasource-access
        grant. A restore therefore cannot bind the chart to a data source an
        equivalent update would refuse. Editor-legitimate restores (the editor
        holds the grant) are unaffected.

        The data source is resolved the way the restore write path resolves it
        (``lock_snapshot_datasource`` reads under ``skip_visibility_filter``),
        so the row authorized here is the exact row the write path binds,
        including an archived (soft-deleted) data source the visibility-filtered
        lookup would hide. When that resolution raises instead of returning a
        row (nothing bindable at all, or a data source that cannot back a chart
        such as a saved query with no associated database), there is no data
        source that can be authorized, so the restore fails closed.
        """
        # pylint: disable=import-outside-toplevel
        from superset.daos.datasource import DatasourceDAO
        from superset.models.helpers import skip_visibility_filter

        snapshot = self._resolve_target_version(entity)
        if snapshot is None:
            return
        if snapshot.datasource_id is None or not snapshot.datasource_type:
            return
        src_class = DatasourceDAO.sources.get(snapshot.datasource_type)
        lookup_scope = (
            skip_visibility_filter(db.session, src_class)
            if src_class is not None
            else skip_visibility_filter(db.session)
        )
        try:
            with lookup_scope:
                datasource = get_datasource_by_id(
                    snapshot.datasource_id, snapshot.datasource_type
                )
        except ValidationError as ex:
            # Resolving as the write path does either found nothing bindable or
            # refused a data source that cannot back a chart (e.g. a saved query
            # with no associated database). Either way there is no data source
            # to authorize, so fail closed rather than let the restore bind an
            # unchecked data source that an equivalent update would reject.
            raise self.forbidden_exc() from ex
        try:
            raise_for_saved_query_ownership(datasource)
            raise_for_chart_datasource_access(datasource)
        except SupersetSecurityException as ex:
            raise self.forbidden_exc() from ex
