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

"""Transaction-lifetime resource locks shared by credentials and lifecycle work."""

from uuid import UUID

from sqlalchemy import false, select, Table, update
from sqlalchemy.engine import Connection


def reserve_sqlite_writer(connection: Connection, table: Table) -> None:
    """Reserve SQLite's writer before selecting a mutable candidate set."""
    if connection.dialect.name == "sqlite":
        connection.execute(update(table).where(false()).values(uuid=table.c.uuid))


def lock_resource(
    connection: Connection, table: Table, identifier: UUID, *, shared: bool = False
) -> None:
    """Lock a resource before its secrets, including when no secret exists yet."""
    if connection.dialect.name == "sqlite":
        connection.execute(
            update(table).where(table.c.uuid == identifier).values(uuid=table.c.uuid)
        )
    else:
        connection.execute(
            select(table.c.uuid)
            .where(table.c.uuid == identifier)
            .with_for_update(read=shared)
        ).close()
