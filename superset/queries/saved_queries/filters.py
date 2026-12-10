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
from typing import Any

from flask import g, has_request_context, request
from flask_babel import lazy_gettext as _
from sqlalchemy import or_
from sqlalchemy.orm.query import Query

try:
    # Flask-SQLAlchemy 3.x (required by SQLAlchemy 2.0)
    from flask_sqlalchemy.query import Query as BaseQuery
except ImportError:  # pragma: no cover
    # Flask-SQLAlchemy 2.x
    from flask_sqlalchemy import BaseQuery

from superset import security_manager
from superset.models.sql_lab import SavedQuery
from superset.tags.filters import BaseTagIdFilter, BaseTagNameFilter
from superset.views.base import BaseFilter
from superset.views.base_api import BaseFavoriteFilter


class SavedQueryAllTextFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    name = _("All Text")
    arg_name = "all_text"

    def apply(self, query: Query, value: Any) -> Query:
        if not value:
            return query
        ilike_value = f"%{value}%"
        return query.filter(
            or_(
                SavedQuery.schema.ilike(ilike_value),
                SavedQuery.label.ilike(ilike_value),
                SavedQuery.description.ilike(ilike_value),
                SavedQuery.sql.ilike(ilike_value),
            )
        )


class SavedQueryFavoriteFilter(BaseFavoriteFilter):  # pylint: disable=too-few-public-methods
    """
    Custom filter for the GET list that filters all saved queries that a user has
    favored
    """

    arg_name = "saved_query_is_fav"
    class_name = "query"
    model = SavedQuery


class SavedQueryTagNameFilter(BaseTagNameFilter):  # pylint: disable=too-few-public-methods
    """
    Custom filter for the GET list that filters all saved queries associated with
    a certain tag (by its name).
    """

    arg_name = "saved_query_tags"
    class_name = "query"
    model = SavedQuery


class SavedQueryTagIdFilter(BaseTagIdFilter):  # pylint: disable=too-few-public-methods
    """
    Custom filter for the GET list that filters all saved queries associated with
    a certain tag (by its ID).
    """

    arg_name = "saved_query_tag_id"
    class_name = "query"
    model = SavedQuery


class SavedQueryFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    def apply(self, query: BaseQuery, value: Any) -> BaseQuery:
        """
        Filter saved queries to current user's queries unless this is a read
        request and the user can access all queries. Admins can also write
        saved queries that have no owner.

        :returns: flask-sqlalchemy query
        """
        is_read = not has_request_context() or request.method == "GET"
        if is_read and security_manager.can_access_all_queries():
            return query
        owned = SavedQuery.created_by == g.user  # pylint: disable=comparison-with-callable
        if not is_read and security_manager.is_admin():
            # A saved query loses its owner when that user is deleted, and has
            # none if it was created without a logged-in user (e.g. a CLI
            # import). Without this, nobody could edit or delete it.
            return query.filter(or_(owned, SavedQuery.created_by_fk.is_(None)))
        return query.filter(owned)
