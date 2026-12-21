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

from sqlalchemy_continuum import version_class

from superset.commands.dataset.exceptions import (
    DatasetForbiddenError,
    DatasetLogicalDuplicateError,
    DatasetNotFoundError,
    DatasetUpdateFailedError,
)
from superset.commands.version_restore import BaseRestoreVersionCommand
from superset.connectors.sqla.models import SqlaTable
from superset.daos.dataset import DatasetDAO
from superset.extensions import db
from superset.models.core import Database
from superset.time_range_limits.policy import check_restored_limits
from superset.versioning.baseline import OPERATION_DELETE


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
    conflict_exc = DatasetLogicalDuplicateError

    def _before_revert(self, entity: SqlaTable) -> str | None:
        return entity.extra

    def _validate_snapshot(self, entity: SqlaTable, transaction_id: int) -> None:
        # The snapshot carries the physical identity (database, catalog,
        # schema, table_name), and another active dataset may have claimed
        # it since. Every other write path refuses that twin — create and
        # update via validate_uniqueness, soft-delete restore via this same
        # check — so a version restore must too, rather than landing two
        # active datasets on one physical table (or surfacing the legacy
        # constraint as an opaque IntegrityError where one applies).
        ver_cls = version_class(SqlaTable)
        snapshot = (
            db.session.query(ver_cls)
            .filter(
                ver_cls.id == entity.id,
                ver_cls.uuid == entity.uuid,
                ver_cls.transaction_id == transaction_id,
            )
            .one_or_none()
        )
        if snapshot is None or snapshot.operation_type == OPERATION_DELETE:
            # No snapshot row, or a DELETE version (never a valid restore
            # target): the restore engine reports not-found, so the
            # identity check must not pre-empt it with a conflict.
            return
        database = db.session.get(Database, snapshot.database_id)
        if database is None:
            # The snapshot's database is gone; the revert's own FK
            # handling reports that failure.
            return
        probe = SqlaTable(
            id=entity.id,
            database=database,
            database_id=snapshot.database_id,
            catalog=snapshot.catalog,
            schema=snapshot.schema,
            table_name=snapshot.table_name,
        )
        if DatasetDAO.has_active_logical_duplicate(probe):
            raise DatasetLogicalDuplicateError()

    def _after_revert(self, entity: SqlaTable, live: str | None) -> None:
        check_restored_limits(entity.extra, live, "dataset", "extra.time_range_limits")
