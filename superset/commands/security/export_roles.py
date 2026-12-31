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

from typing import TypedDict

from flask_appbuilder.security.sqla.models import PermissionView, Role
from sqlalchemy.orm import selectinload

from superset.commands.base import BaseCommand
from superset.commands.security.exceptions import RolesNotFoundError
from superset.extensions import db


class RoleExport(TypedDict):
    name: str
    permissions: list[dict[str, dict[str, str]]]


class ExportRolesCommand(BaseCommand):
    """Serialize roles and their permission/view-menu pairs.

    The output matches the JSON written by ``superset fab export-roles`` so a
    file downloaded from the UI can be imported by the CLI and vice versa.
    """

    def __init__(self, role_ids: list[int] | None = None) -> None:
        self._role_ids = role_ids

    def validate(self) -> None:
        if self._role_ids is None:
            return
        requested_ids = set(self._role_ids)
        if not requested_ids:
            return
        found_ids = {
            role_id
            for (role_id,) in db.session.query(Role.id).filter(
                Role.id.in_(requested_ids)
            )
        }
        if found_ids != requested_ids:
            raise RolesNotFoundError()

    def _load_roles(self) -> list[Role]:
        query = db.session.query(Role).options(
            selectinload(Role.permissions).selectinload(PermissionView.permission),
            selectinload(Role.permissions).selectinload(PermissionView.view_menu),
        )
        if self._role_ids is not None:
            query = query.filter(Role.id.in_(set(self._role_ids)))
        return query.all()

    def run(self) -> list[RoleExport]:
        self.validate()

        db_roles = self._load_roles()
        if self._role_ids is not None:
            # A role can be deleted between validate() and this query; under
            # READ COMMITTED the query would silently omit it and return a
            # successful but incomplete export. Re-check against the rows
            # actually loaded.
            found_ids = {role.id for role in db_roles}
            if found_ids != set(self._role_ids):
                raise RolesNotFoundError()

        roles: list[RoleExport] = []
        for role in db_roles:
            permissions = [
                {
                    "permission": {"name": pvm.permission.name},
                    "view_menu": {"name": pvm.view_menu.name},
                }
                for pvm in role.permissions
                if pvm.permission and pvm.view_menu
            ]
            permissions.sort(
                key=lambda permission: (
                    permission["view_menu"]["name"],
                    permission["permission"]["name"],
                )
            )
            roles.append({"name": role.name, "permissions": permissions})

        # Sort in Python rather than with ORDER BY: collations disagree about
        # whether "dar" sorts before "Gamma", so the row order the database
        # returns for the same data differs between engines. The exported
        # order has to be stable across engines for the audit trail and for
        # the file produced by export.
        roles.sort(key=lambda role: role["name"])

        return roles
