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
from __future__ import annotations

from typing import Any, TYPE_CHECKING

from superset import security_manager
from superset.sql.parse import Table
from superset.utils import json

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database


def _template_params(raw: str | None) -> dict[str, Any] | None:
    """The stored ``template_params`` string as the mapping a query renders with."""
    if not raw:
        return None
    try:
        params = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return params if isinstance(params, dict) else None


def raise_for_dataset_target_access(  # pylint: disable=too-many-arguments
    dataset: SqlaTable,
    database: Database,
    database_changed: bool,
    sql: str | None,
    table: Table,
    template_params: str | None,
) -> None:
    """
    Check access to what an update points ``dataset`` at.

    Being allowed to edit a dataset is not enough to point it at another
    database, table or SQL: the user also needs access to the new target, as
    when creating a dataset. Nothing is checked when the update leaves the
    target as it is.

    :param database: The database the dataset will read from after the update
    :param database_changed: Whether that is another database than the stored one
    :param sql: The SQL the dataset will have after the update, if any
    :param table: The table name, schema and catalog it will have after the update
    :param template_params: The template parameters it will have after the update
    :raises SupersetSecurityException: If the user cannot access the new target
    """
    # A dataset stored without a catalog reads from the default one, so the
    # default catalog sent back for it is not a change.
    default_catalog = database.get_default_catalog()
    catalog_changed = (table.catalog or default_catalog) != (
        dataset.catalog or default_catalog
    )
    schema_changed = (table.schema or None) != (dataset.schema or None)

    # Moving to another database needs access to it whatever the dataset
    # looks like, so the named table is checked there even for a virtual
    # dataset. Otherwise a physical dataset reads the table it names. For a
    # virtual dataset the name is only a label, so dropping its SQL binds that
    # label to a table even when the label stays the same.
    if database_changed or (
        not sql
        and (
            catalog_changed
            or schema_changed
            or bool(dataset.sql)
            or table.table != dataset.table_name
        )
    ):
        security_manager.raise_for_access(database=database, table=table)

    # Unchanged SQL reads other tables when the database, catalog or schema
    # its unqualified names resolve against changes, or when the parameters a
    # templated table name is rendered with change.
    if sql and (
        database_changed
        or catalog_changed
        or schema_changed
        or sql != dataset.sql
        or (template_params or None) != (dataset.template_params or None)
    ):
        security_manager.raise_for_access(
            database=database,
            sql=sql,
            catalog=table.catalog,
            schema=table.schema,
            template_params=_template_params(template_params),
        )
