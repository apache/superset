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
"""Read the row a flush wrote, for versions that must match the live row.

An UPDATE carries only the attributes this session changed. When another
transaction changed a different column of the same row after this session
loaded it, the row in the database holds both changes while the session's
object still holds the stale value of the other column. A version copied
from the object would undo the other change on restore, so versions of
updated rows are copied from the row itself, read on the flushing
connection after the DML and before commit.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy_continuum.utils import versioned_column_properties


def written_row(target: Any, connection: Connection) -> dict[str, Any] | None:
    """Return *target*'s versioned column values as stored, keyed by attribute.

    Returns ``None`` when the row no longer exists (a delete later in the same
    flush) or *target* has no identity yet.
    """
    state: Any = sa.inspect(target)
    if state.identity is None:
        return None
    mapper: Any = state.mapper
    keys: list[str] = []
    columns: list[sa.Column[Any]] = []
    for prop in versioned_column_properties(target):
        keys.append(prop.key)
        columns.append(prop.columns[0])
    if not keys:
        return None
    statement: sa.Select[Any] = sa.select(*columns).where(
        *(
            column == value
            for column, value in zip(mapper.primary_key, state.identity, strict=True)
        )
    )
    row: Any = connection.execute(statement).first()
    if row is None:
        return None
    return dict(zip(keys, row, strict=True))
