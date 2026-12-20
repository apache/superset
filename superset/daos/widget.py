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
from collections.abc import Iterable
from uuid import UUID

from superset import db, security_manager
from superset.daos.base import BaseDAO
from superset.widgets.filters import WidgetFilter
from superset.widgets.flags import widgets_enabled
from superset.widgets.models import Widget


def editor_widget_ids(widget_ids: Iterable[str]) -> set[str]:
    """
    Those of the saved widgets ``widget_ids`` (UUIDs) the current user is an
    editor of: an admin, or an editor through their user, roles or groups, as
    widget writes check it. Embedded guests edit none; ids that name no widget
    are left out.

    Editorship alone. Each caller adds the permission of the routes that make
    the change: ``WidgetDAO.editable_widget_ids`` the widget API's, a canvas
    its own ``Canvas`` permission.
    """
    if security_manager.is_guest_user():
        return set()
    uuids: set[UUID] = set()
    for widget_id in widget_ids:
        try:
            uuids.add(UUID(str(widget_id)))
        except (TypeError, ValueError):
            continue
    if not uuids:
        return set()
    widgets = db.session.query(Widget).filter(Widget.uuid.in_(uuids)).all()
    return {
        str(widget.uuid) for widget in widgets if security_manager.is_editor(widget)
    }


class WidgetDAO(BaseDAO[Widget]):
    base_filter = WidgetFilter

    @classmethod
    def editable_widget_ids(cls, widget_ids: Iterable[str]) -> set[str]:
        """
        Those of the saved widgets ``widget_ids`` (UUIDs) the current user may
        change through the widget API: it is on, the user's role has
        ``can_write`` on ``Widget``, and the user is an editor of the widget.
        """
        if not widgets_enabled() or not security_manager.can_access(
            "can_write", "Widget"
        ):
            return set()
        return editor_widget_ids(widget_ids)
