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

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import false, select, Table, update
from sqlalchemy.engine import Connection

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from superset.semantic_layers.models import SemanticLayer


def initialize_generation(
    layer: "SemanticLayer", session: "Session"
) -> tuple[UUID, bool]:
    """Return the generation and whether this call initialized a legacy layer."""
    from uuid import uuid4

    from sqlalchemy.orm import Session
    from sqlalchemy.orm.attributes import set_committed_value

    from superset.extensions.storage.connection import credential_bind
    from superset.semantic_layers.models import SemanticLayer

    if layer.credential_generation is not None:
        return layer.credential_generation, False
    with Session(bind=credential_bind(session, SemanticLayer)) as independent:
        lock_resource(independent.connection(), SemanticLayer.__table__, layer.uuid)
        initialized = (
            independent.execute(
                update(SemanticLayer)
                .where(
                    SemanticLayer.uuid == layer.uuid,
                    SemanticLayer.credential_generation.is_(None),
                )
                .values(
                    credential_generation=uuid4(),
                    changed_on=SemanticLayer.changed_on,
                    changed_by_fk=SemanticLayer.changed_by_fk,
                )
            ).rowcount
            == 1
        )
        snapshot = independent.execute(
            select(
                SemanticLayer.credential_generation,
                SemanticLayer.configuration,
                SemanticLayer.type,
            ).where(SemanticLayer.uuid == layer.uuid)
        ).first()
        if snapshot is None:
            raise ValueError("Connection is unavailable")
        independent.commit()  # pylint: disable=consider-using-transaction
    # Keep the configuration and its baseline from the same locked snapshot,
    # including when a concurrent writer initialized the generation first.
    for name in ("credential_generation", "configuration", "type"):
        set_committed_value(layer, name, getattr(snapshot, name))
    return snapshot.credential_generation, initialized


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
            update(table)
            .where(table.c.uuid == identifier)
            .values(
                uuid=table.c.uuid,
                changed_on=table.c.changed_on,
                changed_by_fk=table.c.changed_by_fk,
            )
        )
    else:
        connection.execute(
            select(table.c.uuid)
            .where(table.c.uuid == identifier)
            .with_for_update(read=shared)
        ).close()
