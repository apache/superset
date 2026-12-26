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
"""Queue parent versions for child-only saves without updating parent columns.

A dataset's version and ETag must advance when a metric or column changes.
Marking a parent scalar modified to achieve that also writes its loaded value,
which may be stale. Instead, queue the parent operation directly in Continuum
and mark the instance dirty without marking any attribute modified. The baseline,
row-lock and change-record listeners still see the parent, but the ORM only
writes scalars that the caller actually edited.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

from sqlalchemy.orm import attributes, Session
from sqlalchemy_continuum import versioning_manager

from superset.versioning.baseline.collection import (
    child_to_parent_registry,
    resolve_parent,
)
from superset.versioning.unit_of_work import CaptureUnitOfWork


def force_parent_dirty_on_child_change(session: Session) -> None:
    """Queue a parent version for each real child edit, without a scalar write."""
    child_map: dict[type, tuple[str, type]] = child_to_parent_registry()
    unit: CaptureUnitOfWork = cast(
        CaptureUnitOfWork, versioning_manager.unit_of_work(session)
    )
    for child in _real_dirty_versioned_children(session, child_map):
        parent = resolve_parent(session, child, child_map)
        # Imports can attach pending children to a transient parent candidate.
        # Only a parent tracked by this session can receive an UPDATE version.
        if (
            parent is None
            or parent not in session
            or parent in session.new
            or parent in session.deleted
        ):
            continue
        attributes.flag_dirty(parent)
        unit.queue_parent_version(parent)


def _real_dirty_versioned_children(
    session: Session, child_map: dict[type, Any]
) -> Iterator[Any]:
    """Yield registered children with real changes, including inserts and deletes.

    Lazy loads, relationship cascades and audit-only updates can leave a child
    in the dirty set without a versioned edit. Do not queue a parent version
    for those entries. New and deleted rows always represent content changes.
    """
    # pylint: disable=import-outside-toplevel
    from sqlalchemy_continuum import is_modified

    # ``session.dirty`` / ``session.new`` are IdentitySets — ``__contains__``
    # uses identity comparison, which is what we need for the phantom-
    # dirty filter below.
    dirty_set = session.dirty
    obj: Any
    for obj in list(session.dirty) + list(session.new) + list(session.deleted):
        if type(obj) not in child_map:
            continue
        if obj in dirty_set and not is_modified(obj):
            continue
        yield obj
