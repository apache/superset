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

"""Database lookup shared by the MCP SQL tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from superset.models.core import Database


def find_database_for_sql(database_id: int) -> Database | None:
    """Return the database a caller may run SQL against, or ``None``.

    The lookup goes through ``DatabaseDAO`` so ``DatabaseFilter`` applies, as
    in SQL Lab's database dropdown: database, catalog, schema and datasource
    grants all count. A database outside that scope resolves to ``None``,
    exactly like a missing one, so a caller cannot tell the two apart or learn
    the name of a database they have no grant on.

    ``all_datasource_access`` (held by Alpha, for example) is not one of the
    grants ``DatabaseFilter`` counts, yet it lets SQL Lab run queries against
    dataset-backed tables in any database, so such a caller still resolves
    every database. Table-level access is enforced afterwards by
    ``render_and_authorize_sql``.
    """
    # pylint: disable=import-outside-toplevel
    from superset import security_manager
    from superset.daos.database import DatabaseDAO

    return DatabaseDAO.find_by_id(
        database_id,
        skip_base_filter=security_manager.can_access_all_datasources(),
    )
