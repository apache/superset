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

from collections.abc import Iterator, Sequence
from typing import Any, TypedDict, TypeVar

from flask_appbuilder.security.sqla.models import (
    Permission,
    PermissionView,
    Role,
    ViewMenu,
)
from flask_babel import gettext as _
from marshmallow import ValidationError
from sqlalchemy import tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from superset.commands.base import BaseCommand
from superset.extensions import db, security_manager
from superset.utils.decorators import transaction

# The REST layer caps an import request at 10 MB, but it is the entity counts in
# that body that drive the work: one role lookup per role and one permission-view
# lookup per pair, all inside a single transaction. These ceilings are above
# anything a 10 MB export of a real instance can describe and keep one request
# from queueing unbounded database work if that byte cap is ever raised.
MAX_ROLES_PER_IMPORT = 10_000
MAX_PERMISSION_PAIRS_PER_IMPORT = 100_000

# A statement can bind a limited number of parameters: older SQLite builds cap
# it at 999, and PostgreSQL at 65535. The ceilings above are well past both, so
# every lookup by name is issued in bounded chunks. A tuple IN binds two
# parameters per pair, hence the smaller pair chunk.
_NAME_LOOKUP_CHUNK = 500
_PERMISSION_VIEW_LOOKUP_CHUNK = 400

_T = TypeVar("_T")
_NamedModel = TypeVar("_NamedModel", Permission, ViewMenu, Role)


def _chunked(items: Sequence[_T], size: int) -> Iterator[Sequence[_T]]:
    """Yield ``items`` in consecutive slices of at most ``size`` elements."""
    for offset in range(0, len(items), size):
        yield items[offset : offset + size]


def _conflict_error() -> ValidationError:
    """Build the input error for a payload that conflicts with stored rows."""
    return ValidationError(
        {
            "roles": [
                _(
                    "A role, permission, or view menu in the file "
                    "conflicts with an existing one."
                )
            ]
        }
    )


def _managed_role_key(name: str) -> str:
    """Fold a role name for comparison with Superset-managed role names.

    Whitespace is stripped from both ends because MySQL/MariaDB use PAD SPACE
    collations, where ``"Admin "`` compares equal to ``"Admin"``; skipping a
    name that differs only in padding is safer than importing into a managed
    role.
    """
    return name.strip().casefold()


def _lookup_key(name: str) -> str:
    """Fold a name for mapping rows the database matched under its collation.

    Only trailing spaces are stripped: SQL PAD SPACE ignores trailing spaces,
    not leading ones.
    """
    return name.rstrip(" ").casefold()


class ImportRolesResult(TypedDict):
    roles_created: int
    roles_updated: int
    permissions_added: int
    roles_skipped: int
    skipped_role_names: list[str]
    created_role_names: list[str]
    updated_role_names: list[str]


class ImportRolesCommand(BaseCommand):
    """Create roles and add permissions from a CLI-compatible JSON payload.

    Importing is additive, matching ``superset fab import-roles``: existing
    roles keep their permissions and the permissions listed in the payload are
    added to them. Permissions and view menus that do not exist on this
    instance are created.

    Superset-managed roles (``Admin``, ``Alpha``, ``Gamma``, ``Public``,
    ``sql_lab`` and any role defined in ``FAB_ROLES``) are skipped: they are
    rebuilt by ``superset init`` and must not be changed by a file exported
    from another instance. The name match ignores case, because role names are
    unique per database collation and MySQL/MariaDB compare them
    case-insensitively.
    """

    def __init__(self, roles: list[dict[str, Any]]) -> None:
        self._roles = roles

    @transaction()
    def run(self) -> ImportRolesResult:
        try:
            return self._import_roles()
        except IntegrityError as ex:
            # Lookups issue queries with autoflush enabled, so a pending
            # insert can be flushed by a later lookup and collide with an
            # existing row before either explicit flush runs. A concurrent
            # import or a name that only differs in case or padding from a
            # stored row is a conflict with the instance's current state:
            # report it as an input error rather than a server fault.
            raise _conflict_error() from ex

    def _import_roles(self) -> ImportRolesResult:
        self.validate()
        role_permissions = self._normalize_roles()
        managed_role_names = self._get_managed_role_names()
        skipped_role_names = sorted(
            role_name
            for role_name in role_permissions
            if _managed_role_key(role_name) in managed_role_names
        )
        roles_skipped = len(skipped_role_names)
        role_permissions = {
            role_name: permissions
            for role_name, permissions in role_permissions.items()
            if _managed_role_key(role_name) not in managed_role_names
        }

        permission_views_needed = {
            permission_view
            for permissions in role_permissions.values()
            for permission_view in permissions
        }
        permission_names = {
            permission_name for permission_name, _ in permission_views_needed
        }
        view_menu_names = {
            view_menu_name for _, view_menu_name in permission_views_needed
        }

        permissions = self._get_or_create_named(Permission, permission_names)
        view_menus = self._get_or_create_named(ViewMenu, view_menu_names)

        # PermissionView rows reference the Permission and ViewMenu rows above,
        # so flush to assign IDs before querying or creating the pairs.
        db.session.flush()
        permission_views = self._get_or_create_permission_views(
            permission_views_needed,
            permissions,
            view_menus,
        )

        roles_by_name, created_roles = self._lookup_or_create_named(
            Role,
            set(role_permissions),
            options=(
                selectinload(Role.permissions).selectinload(PermissionView.permission),
                selectinload(Role.permissions).selectinload(PermissionView.view_menu),
            ),
        )
        new_role_ids = {id(role) for role in created_roles}
        # A collation that ignores case and accents can resolve a spelling the
        # fold above did not skip to a managed role. Guard the resolved rows
        # themselves, so the skip holds whatever spelling reached them.
        for role in {id(role): role for role in roles_by_name.values()}.values():
            if (
                id(role) not in new_role_ids
                and _managed_role_key(role.name) in managed_role_names
            ):
                raise _conflict_error()
        roles_created = len(created_roles)
        # Count roles, not file entries: two spellings that the database
        # resolves to one stored role are one updated role.
        updated_roles: dict[int, Role] = {}
        permissions_added = 0
        for role_name, permissions_for_role in role_permissions.items():
            role = roles_by_name[role_name]
            is_new = id(role) in new_role_ids

            # A PermissionView whose permission or view menu row is gone -- a
            # row left behind by a delete that bypassed FAB -- grants nothing,
            # so it is not counted as already present. The export filters the
            # same way. Compare by IDs so a stored name that differs in case or
            # padding from the file is still recognized as already present.
            current_permissions = {
                (pvm.permission_id, pvm.view_menu_id)
                for pvm in role.permissions
                if pvm.permission and pvm.view_menu
            }
            role_permissions_added = 0
            for permission_view in permissions_for_role:
                pvm = permission_views[permission_view]
                if (pvm.permission_id, pvm.view_menu_id) in current_permissions:
                    continue
                role.permissions.append(pvm)
                current_permissions.add((pvm.permission_id, pvm.view_menu_id))
                role_permissions_added += 1

            permissions_added += role_permissions_added
            if role_permissions_added and not is_new:
                updated_roles[id(role)] = role

        db.session.flush()

        # Roles created here bypass the FAB RoleApi hooks, so create their
        # Subject rows explicitly: imported roles must be visible to the
        # subject picker just like roles created through the REST API. Roles
        # that already existed have one, so they are left alone.
        from superset.subjects.sync import (  # pylint: disable=import-outside-toplevel
            sync_role_subject,
        )

        for role in created_roles:
            sync_role_subject(role)

        return {
            "roles_created": roles_created,
            "roles_updated": len(updated_roles),
            "permissions_added": permissions_added,
            "roles_skipped": roles_skipped,
            "skipped_role_names": skipped_role_names,
            "created_role_names": sorted(role.name for role in created_roles),
            "updated_role_names": sorted(role.name for role in updated_roles.values()),
        }

    def validate(self) -> None:
        if not self._roles:
            raise ValidationError({"roles": [_("At least one role must be provided.")]})
        if len(self._roles) > MAX_ROLES_PER_IMPORT:
            raise ValidationError(
                {
                    "roles": [
                        _(
                            "At most %(max)s roles can be imported at once.",
                            max=MAX_ROLES_PER_IMPORT,
                        )
                    ]
                }
            )
        permission_pair_count = 0
        for role in self._roles:
            if (
                not isinstance(role, dict)
                or not isinstance(role.get("name"), str)
                or not role["name"].strip()
            ):
                raise ValidationError({"roles": [_("Each role must have a name.")]})
            permissions = role.get("permissions", [])
            if not isinstance(permissions, list):
                raise ValidationError(
                    {"roles": [_("Each role must have a list of permissions.")]}
                )
            permission_pair_count += len(permissions)
            if permission_pair_count > MAX_PERMISSION_PAIRS_PER_IMPORT:
                raise ValidationError(
                    {
                        "roles": [
                            _(
                                "At most %(max)s permission entries can be "
                                "imported at once.",
                                max=MAX_PERMISSION_PAIRS_PER_IMPORT,
                            )
                        ]
                    }
                )
            for permission_view in permissions:
                if (
                    not isinstance(permission_view, dict)
                    or not isinstance(permission_view.get("permission"), dict)
                    or not isinstance(permission_view.get("view_menu"), dict)
                    or not isinstance(permission_view["permission"].get("name"), str)
                    or not permission_view["permission"]["name"].strip()
                    or not isinstance(permission_view["view_menu"].get("name"), str)
                    or not permission_view["view_menu"]["name"].strip()
                ):
                    raise ValidationError(
                        {
                            "roles": [
                                _(
                                    "Each permission must include a permission "
                                    "name and a view menu name."
                                )
                            ]
                        }
                    )

    def _normalize_roles(self) -> dict[str, set[tuple[str, str]]]:
        normalized: dict[str, set[tuple[str, str]]] = {}
        for role in self._roles:
            permissions = normalized.setdefault(role["name"], set())
            for permission_view in role.get("permissions", []):
                permissions.add(
                    (
                        permission_view["permission"]["name"],
                        permission_view["view_menu"]["name"],
                    )
                )
        return normalized

    @staticmethod
    def _get_managed_role_names() -> set[str]:
        """Return the case-insensitive names Superset owns and rebuilds on init.

        Importing into these roles would apply another instance's policy to the
        target instance and could grant more access than the target intends. An
        operator can still extend a managed role through the Roles page.

        Names are folded because role names are unique per database collation
        and MySQL/MariaDB compare them case-insensitively: a payload role named
        ``admin`` would otherwise resolve to the built-in ``Admin`` row.
        """
        managed_roles = {"Admin", "Alpha", "Gamma", "Public", "sql_lab"}
        managed_roles.add(security_manager.auth_role_admin)
        managed_roles.add(security_manager.auth_role_public)
        managed_roles.update(security_manager.builtin_roles)
        return {
            _managed_role_key(role_name) for role_name in managed_roles if role_name
        }

    @staticmethod
    def _query_named(
        model: type[_NamedModel],
        names: Sequence[str],
        options: Sequence[Any] = (),
    ) -> list[_NamedModel]:
        query = db.session.query(model)
        if options:
            query = query.options(*options)
        rows: list[_NamedModel] = []
        for names_chunk in _chunked(names, _NAME_LOOKUP_CHUNK):
            rows.extend(query.filter(model.name.in_(names_chunk)).all())
        return rows

    @staticmethod
    def _create_missing_named(
        model: type[_NamedModel],
        names: Sequence[str],
    ) -> tuple[dict[str, _NamedModel], list[_NamedModel]]:
        resolved: dict[str, _NamedModel] = {}
        created: list[_NamedModel] = []
        created_by_key: dict[str, _NamedModel] = {}
        for name in names:
            key = _lookup_key(name)
            row: _NamedModel | None = None
            if key in created_by_key:
                # Another new name in this payload folds to the same spelling;
                # flush and ask the database whether it treats them as equal.
                matches = ImportRolesCommand._query_named(model, [name])
                if matches and matches[0] is not created_by_key[key]:
                    # The database matched a row this import did not create,
                    # possibly a managed role under a collation that ignores
                    # accents. Using it would grant access on a row the file
                    # did not name, so fail closed instead.
                    raise _conflict_error()
                row = matches[0] if matches else None
            if row is None:
                row = model(name=name)
                db.session.add(row)
                created.append(row)
                created_by_key[key] = row
            resolved[name] = row
        return resolved, created

    @staticmethod
    def _lookup_or_create_named(
        model: type[_NamedModel],
        names: set[str],
        options: Sequence[Any] = (),
    ) -> tuple[dict[str, _NamedModel], list[_NamedModel]]:
        """Resolve names to rows using the database's own comparison rules.

        Rows are queried in bounded chunks. A row returned for a chunk may have
        matched a different spelling in that chunk (case-insensitive/PAD SPACE
        collations), so only names without an exact match are queried again on
        their own. That second lookup decides whether the database considers
        the spelling equal to a stored row; on case-sensitive databases a
        distinct name is created instead of being merged into an existing row.
        """
        if not names:
            return {}, []

        ordered_names = sorted(names)
        rows = ImportRolesCommand._query_named(model, ordered_names, options)
        by_name = {row.name: row for row in rows}
        resolved = {name: by_name[name] for name in ordered_names if name in by_name}
        unmatched = [name for name in ordered_names if name not in by_name]
        if not unmatched:
            return resolved, []

        matched_rows = ImportRolesCommand._query_named(model, unmatched, options)
        by_key = {_lookup_key(row.name): row for row in matched_rows}
        for name in unmatched:
            if _lookup_key(name) not in by_key:
                continue
            # The batch only says that some spelling with this fold key matched
            # a stored row, not which one. Query this name alone so the database
            # decides: when it treats the spellings as different, the name is
            # created instead of being merged into a row the file did not name.
            confirmed = ImportRolesCommand._query_named(model, [name], options)
            if confirmed:
                resolved[name] = confirmed[0]
        remaining = [name for name in unmatched if name not in resolved]
        created_map, created = ImportRolesCommand._create_missing_named(
            model, remaining
        )
        resolved.update(created_map)
        return resolved, created

    @staticmethod
    def _get_or_create_named(
        model: type[_NamedModel], names: set[str]
    ) -> dict[str, _NamedModel]:
        """Load ``model`` rows by name, creating the ones that are missing."""
        resolved, _ = ImportRolesCommand._lookup_or_create_named(model, names)
        return resolved

    @staticmethod
    def _get_or_create_permission_views(
        pairs: set[tuple[str, str]],
        permissions: dict[str, Permission],
        view_menus: dict[str, ViewMenu],
    ) -> dict[tuple[str, str], PermissionView]:
        if not pairs:
            return {}

        # Resolve each pair to the ids of its rows. A case-insensitive database
        # (MySQL/MariaDB) can return a permission or view menu under a stored
        # name that differs from the one in the file; looking the pair up by
        # name would then both miss the stored row and try to create a duplicate
        # of it. Matching on ids avoids that, and a pair whose names did not
        # resolve is a conflict with the instance's current state.
        pair_ids: dict[tuple[str, str], tuple[int, int]] = {}
        for permission_name, view_menu_name in pairs:
            permission = permissions.get(permission_name)
            view_menu = view_menus.get(view_menu_name)
            if permission is None or view_menu is None:
                raise _conflict_error()
            pair_ids[(permission_name, view_menu_name)] = (permission.id, view_menu.id)

        existing_by_ids: dict[tuple[int, int], PermissionView] = {}
        for ids_chunk in _chunked(
            sorted(set(pair_ids.values())), _PERMISSION_VIEW_LOOKUP_CHUNK
        ):
            for permission_view in db.session.query(PermissionView).filter(
                tuple_(PermissionView.permission_id, PermissionView.view_menu_id).in_(
                    ids_chunk
                )
            ):
                existing_by_ids[
                    (permission_view.permission_id, permission_view.view_menu_id)
                ] = permission_view

        permission_views: dict[tuple[str, str], PermissionView] = {}
        for pair, ids in pair_ids.items():
            permission_view = existing_by_ids.get(ids)
            if permission_view is None:
                permission_view = PermissionView(
                    permission_id=ids[0], view_menu_id=ids[1]
                )
                db.session.add(permission_view)
                existing_by_ids[ids] = permission_view
            permission_views[pair] = permission_view
        return permission_views
