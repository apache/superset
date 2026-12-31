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
from superset.commands.chart.utils import resolve_trusted_secondary_for_save
from superset.commands.version_restore import BaseRestoreVersionCommand
from superset.exceptions import SupersetSecurityException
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

    def _after_revert(self, entity: Any, live: Any) -> None:
        """Re-authorize a restored secondary datasource for the restoring user.

        The secondary columns are versioned, so a restore can bring back a
        grant that was since removed. Denied access rolls the restore back; a
        secondary that no longer resolves is cleared.
        """
        if getattr(entity, "secondary_datasource_ref", None) is None:
            return
        try:
            resolve_trusted_secondary_for_save(entity.params_dict, entity.viz_type)
        except (SupersetSecurityException, ChartForbiddenError) as ex:
            raise self.forbidden_exc() from ex
        except ValidationError:
            entity.secondary_datasource_id = None
            entity.secondary_datasource_type = None
