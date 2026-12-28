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
"""Command that restores a dataset (and its columns/metrics) to a
previous version."""

from __future__ import annotations

from typing import Any

from superset import security_manager
from superset.commands.dataset.exceptions import (
    DatasetForbiddenError,
    DatasetNotFoundError,
    DatasetUpdateFailedError,
)
from superset.commands.version_restore import BaseRestoreVersionCommand
from superset.connectors.sqla.models import SqlaTable
from superset.exceptions import SupersetSecurityException
from superset.extensions import db
from superset.models.core import Database
from superset.models.helpers import (
    parse_template_params,
    template_params_for_access_check,
)
from superset.sql.parse import Table
from superset.time_range_limits.policy import check_restored_limits


class RestoreDatasetVersionCommand(BaseRestoreVersionCommand):
    """Revert a dataset (and its columns + metrics — the aggregate's own
    parts) to a previous version. See
    :class:`superset.commands.chart.restore_version.RestoreChartVersionCommand`
    for the general contract.
    """

    model_cls = SqlaTable
    not_found_exc = DatasetNotFoundError
    forbidden_exc = DatasetForbiddenError
    failed_exc = DatasetUpdateFailedError

    def _validate_restore_access(self, entity: Any) -> None:
        """Re-run the create/update data-access check on the restored content.

        A dataset's executed tables are decided by its stored connection,
        catalog, schema and (for a virtual dataset) SQL text plus template
        params. A restore can swap all of these for an earlier snapshot's,
        so the editor is re-authorized against the snapshot's values with the
        same ``allow_editorship=False`` check ``UpdateDatasetCommand`` applies,
        keeping the two paths consistent: content an update would refuse
        cannot be reached through a restore instead. Editor-legitimate
        restores (the editor does hold the grant) are unaffected.
        """
        snapshot = self._resolve_target_version(entity)
        if snapshot is None:
            return
        database = db.session.get(Database, snapshot.database_id)
        if database is None:
            # The snapshot's connection no longer exists; the restore write
            # fails its own referential checks. Nothing to authorize here.
            return
        try:
            if snapshot.sql:
                security_manager.raise_for_access(
                    database=database,
                    sql=snapshot.sql,
                    catalog=snapshot.catalog,
                    schema=snapshot.schema,
                    template_params=template_params_for_access_check(
                        parse_template_params(snapshot.template_params)
                    ),
                    allow_editorship=False,
                )
            else:
                security_manager.raise_for_access(
                    database=database,
                    table=Table(snapshot.table_name, snapshot.schema, snapshot.catalog),
                    allow_editorship=False,
                )
        except SupersetSecurityException as ex:
            raise self.forbidden_exc() from ex
        except ValueError as ex:
            # Stored template params the current parser can no longer read:
            # fail closed, since the SQL's executed tables can't be resolved
            # to authorize them.
            raise self.forbidden_exc() from ex

    def _before_revert(self, entity: SqlaTable) -> str | None:
        return entity.extra

    def _after_revert(self, entity: SqlaTable, live: str | None) -> None:
        check_restored_limits(entity.extra, live, "dataset", "extra.time_range_limits")
