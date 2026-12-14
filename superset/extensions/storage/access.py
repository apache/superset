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
"""Per-entry frontend access for shared extension storage (Tiers 2 and 3).

The storage REST routes take the extension id from the URL, so a request
cannot show which extension made it. What they serve of an extension's
shared entries is therefore bounded twice, and the narrower bound wins:

* the extension's cap, `frontendSharedStorage.access` in its manifest;
* the entry's own `frontend_access`, which only the extension's backend can
  set or widen (`PersistentSetOptions` / `EphemeralSetOptions`, default
  `"none"`).

The DAOs take that cap as `frontend_cap`. `None` means the caller is the
extension's backend, or a user-scoped request, and is not bounded here.
"""

from __future__ import annotations

from flask_babel import gettext as _
from superset_core.extensions.storage.access import (
    FRONTEND_ACCESS_LEVELS,
    FrontendAccess,
)

from superset.exceptions import SupersetGenericErrorException

#: Value for entries the backend writes without saying otherwise, and for
#: rows written before entries carried one.
DEFAULT_FRONTEND_ACCESS: FrontendAccess = "none"


class ExtensionStorageAccessDenied(SupersetGenericErrorException):
    """Raised when a REST write targets a shared entry it may not change."""

    status = 403

    def __init__(self) -> None:
        super().__init__(
            message=_("This storage entry cannot be changed through the REST API."),
        )


def narrower(first: str, second: str) -> FrontendAccess:
    """The more restrictive of two access levels.

    An unrecognised value counts as `"none"`, so a bad row fails closed.
    """
    levels = [
        FRONTEND_ACCESS_LEVELS.index(level) if level in FRONTEND_ACCESS_LEVELS else 0
        for level in (first, second)
    ]
    return FRONTEND_ACCESS_LEVELS[min(levels)]


def allows(access: str, write: bool) -> bool:
    """Whether `access` permits a read, or a write when `write` is set."""
    if write:
        return access == "readwrite"
    return access in {"read", "readwrite"}


def levels_allowing(frontend_cap: str, write: bool) -> list[FrontendAccess]:
    """Row values whose effective access under `frontend_cap` permits the
    operation, for filtering queries."""
    return [
        level
        for level in FRONTEND_ACCESS_LEVELS
        if allows(narrower(level, frontend_cap), write)
    ]


def access_for_write(
    frontend_access: str | None,
    current: str | None,
    frontend_cap: str | None,
) -> FrontendAccess:
    """The `frontend_access` a write stores, or raise if it may not write.

    :param frontend_access: what the caller asked for, if anything.
    :param current: the existing entry's value, or None for a new entry.
    :param frontend_cap: the extension's cap for a REST request, or None
        for a write from the extension's backend.
    :raises ExtensionStorageAccessDenied: if a REST write targets an entry
        whose effective access does not permit writes.
    """
    if frontend_cap is None:
        # The backend sets the value outright, which also reclaims a key a
        # REST write created first.
        return narrower(frontend_access or DEFAULT_FRONTEND_ACCESS, "readwrite")
    limit = frontend_cap if current is None else narrower(current, frontend_cap)
    if not allows(limit, write=True):
        raise ExtensionStorageAccessDenied()
    # REST writes may keep or narrow the entry's access, never widen it.
    return narrower(frontend_access or limit, limit)


def check_delete(current: str, frontend_cap: str | None) -> bool:
    """Whether a delete may remove an entry whose access is `current`.

    Returns False, so the delete behaves as if the key were missing, when a
    REST caller may not read the entry either; that keeps its existence
    hidden.

    :raises ExtensionStorageAccessDenied: if a REST caller may read the entry
        but not change it.
    """
    if frontend_cap is None:
        return True
    effective = narrower(current, frontend_cap)
    if allows(effective, write=True):
        return True
    if allows(effective, write=False):
        raise ExtensionStorageAccessDenied()
    return False
