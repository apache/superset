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
import re
from collections.abc import Iterable
from typing import Any

from flask import current_app, g
from flask_babel import lazy_gettext as _
from sqlalchemy import and_, false, func, or_
from sqlalchemy.orm import Query
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.expression import cast
from sqlalchemy.sql.sqltypes import JSON

from superset import security_manager
from superset.models.core import Database
from superset.views.base import BaseFilter


def can_access_databases(view_menu_name: str) -> set[str]:
    """
    Return names of databases available in `view_menu_name`.
    """
    return {
        vm.split(".")[0][1:-1]
        for vm in security_manager.user_view_menu_names(view_menu_name)
    }


# The name of a database permission, as built by ``Database.perm``:
# ``[<database_name>].(id:<id>)``. The id is the canonical decimal form, so that
# only names ``Database.perm`` can produce are recognized.
DATABASE_PERM_NAME_REGEX = re.compile(
    r"\[(?P<name>.*)\]\.\(id:(?P<id>0|[1-9][0-9]*)\)", re.DOTALL
)


def parse_database_perms(database_perms: Iterable[str]) -> list[tuple[int, str]]:
    """
    Return the sorted ``(id, database_name)`` pairs named by database permissions.

    Names that don't have the ``[<database_name>].(id:<id>)`` shape can't belong
    to any database, so they are dropped.
    """
    return sorted(
        {
            (int(match.group("id")), match.group("name"))
            for perm in database_perms
            if (match := DATABASE_PERM_NAME_REGEX.fullmatch(perm))
        }
    )


class DatabaseFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    # TODO(bogdan): consider caching.

    def apply(self, query: Query, value: Any) -> Query:
        """
        Dynamic Filters need to be applied to the Query before we filter
        databases with anything else. This way you can show/hide databases using
        Feature Flags for example in conjunction with the regular role filtering.
        If not, if an user has access to all Databases it would skip this dynamic
        filtering.
        """

        if dynamic_filters := current_app.config["EXTRA_DYNAMIC_QUERY_FILTERS"]:
            if dynamic_databases_filter := dynamic_filters.get("databases"):
                query = dynamic_databases_filter(query)

        # We can proceed with default filtering now
        if security_manager.can_access_all_databases():
            return query

        database_perms = security_manager.user_view_menu_names("database_access")
        catalog_access_databases = can_access_databases("catalog_access")
        schema_access_databases = can_access_databases("schema_access")
        datasource_access_databases = can_access_databases("datasource_access")
        database_names = sorted(
            catalog_access_databases
            | schema_access_databases
            | datasource_access_databases
        )

        # A database permission names both the id and the name of its database,
        # and both have to match. They are compared as columns, rather than by
        # building the permission name in SQL (``Database.perm``): on MySQL the
        # concatenation of ``database_name`` and the cast ``id`` has no usable
        # collation when the table's collation differs from the connection's,
        # and the comparison fails with "Illegal mix of collations".
        clauses: list[ColumnElement[bool]] = [
            and_(self.model.id == database_id, self.model.database_name == name)
            for database_id, name in parse_database_perms(database_perms)
        ]
        if database_names:
            clauses.append(self.model.database_name.in_(database_names))

        return query.filter(or_(*clauses) if clauses else false())


class DatabaseUploadEnabledFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    """
    Custom filter for the GET list that filters all databases based on allow_file_upload
    """

    name = _("Upload Enabled")
    arg_name = "upload_is_enabled"

    def apply(self, query: Query, value: Any) -> Query:
        filtered_query = query.filter(Database.allow_file_upload)

        datasource_access_databases = can_access_databases("datasource_access")

        if hasattr(g, "user"):
            allowed_schemas = [
                current_app.config["ALLOWED_USER_CSV_SCHEMA_FUNC"](database, g.user)
                for database in datasource_access_databases
            ]

            if len(allowed_schemas):
                return filtered_query

        return filtered_query.filter(
            or_(
                cast(Database.extra, JSON)["schemas_allowed_for_file_upload"]
                is not None,
                cast(Database.extra, JSON)["schemas_allowed_for_file_upload"] != [],
            )
        )


class DatabaseOAuth2TokensUserFilter(BaseFilter):
    """Search credential owners using the standard FAB filtering protocol."""

    name = _("User")
    arg_name = "oauth2_tokens_user"

    def apply(self, query: Query, value: Any) -> Query:
        """Match username, full name or email without selecting token secrets."""
        if not value:
            return query
        user = security_manager.user_model
        full_name = func.trim(
            func.coalesce(user.first_name, "") + " " + func.coalesce(user.last_name, "")
        )
        return query.filter(
            self.model.user.has(
                or_(
                    *(
                        column.ilike(f"%{value}%")
                        for column in (
                            user.username,
                            user.first_name,
                            user.last_name,
                            user.email,
                            full_name,
                        )
                    )
                )
            )
        )
