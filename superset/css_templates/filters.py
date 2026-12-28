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

from superset import security_manager
from superset.models.core import CssTemplate
from superset.views.base import BaseFilter


class CssTemplateAllTextFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    name = _("All Text")
    arg_name = "css_template_all_text"

    def apply(self, query: Query, value: Any) -> Query:
        if not value:
            return query
        ilike_value = f"%{value}%"
        return query.filter(
            or_(
                CssTemplate.template_name.ilike(ilike_value),
                CssTemplate.css.ilike(ilike_value),
            )
        )


class CssTemplateAccessFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    def apply(self, query: Query, value: Any) -> Query:
        """
        Scope CSS template writes to the template's creator.

        Templates are a shared library: any user may read and apply every
        template, so reads pass through unfiltered. Edits and deletes are
        limited to the creator, while admins may manage every template
        (including ones whose creator has since been removed).

        :returns: flask-sqlalchemy query
        """
        is_read = not has_request_context() or request.method == "GET"
        if is_read or security_manager.is_admin():
            return query
        owned = CssTemplate.created_by == g.user  # pylint: disable=comparison-with-callable
        return query.filter(owned)
