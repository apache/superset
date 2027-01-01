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
"""List filters for semantic views."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from flask_appbuilder.models.filters import BaseFilter
from flask_babel import lazy_gettext as _
from sqlalchemy.orm import Query

from superset import security_manager
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.utils.core import get_user_id
from superset.views.filters import BaseDeletedRecencyFilter, BaseDeletedStateFilter


class SemanticViewAccessFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    """Show views the caller can read, and archived views they may restore.

    A live view is readable through its own grant, its layer's grant or
    all-datasource access, as in the combined datasource list. An archived view
    also stays listed for its restore audience after a grant was revoked, so
    whoever may restore it can still find it.
    """

    name = _("Accessible")

    def apply(self, query: Query, value: Any) -> Query:
        if security_manager.can_access_all_datasources():
            return query
        perms: set[str] = security_manager.user_view_menu_names("datasource_access")
        layer_granted: sa.Exists = sa.exists().where(
            SemanticLayer.uuid == SemanticView.semantic_layer_uuid,
            SemanticLayer.perm.in_(perms),
        )
        return query.filter(
            sa.or_(
                SemanticView.perm.in_(perms),
                layer_granted,
                sa.and_(
                    SemanticView.deleted_at.is_not(None),
                    SemanticView.restore_audience_clause(get_user_id()),
                ),
            )
        )


class SemanticViewDeletedStateFilter(  # pylint: disable=too-few-public-methods
    BaseDeletedStateFilter
):
    """Expose archived semantic views to their restore audience."""

    arg_name = "semantic_view_deleted_state"
    model = SemanticView


class SemanticViewDeletedRecencyFilter(  # pylint: disable=too-few-public-methods
    BaseDeletedRecencyFilter
):
    """Archive time-range preset: views archived within the last N days."""

    arg_name = "semantic_view_deleted_recency"
