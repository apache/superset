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

"""
Widget Data Access Object API for superset-core.

Provides widget-related DAO classes that will be replaced by host
implementations during initialization.

Usage:
    from superset_core.widgets.daos import WidgetDAO
"""

from abc import abstractmethod
from collections.abc import Iterable

from superset_core.common.daos import BaseDAO
from superset_core.widgets.models import WidgetModel


class WidgetDAO(BaseDAO[WidgetModel]):
    """
    Abstract Widget DAO interface.

    Host implementations will replace this class during initialization
    with a concrete implementation providing actual functionality. Lookups go
    through the host's access filter, so callers only see widgets the current
    user may read.
    """

    # Class variables that will be set by host implementation
    model_cls = None
    base_filter = None
    id_column_name = "id"
    uuid_column_name = "uuid"

    @classmethod
    @abstractmethod
    def editable_widget_ids(cls, widget_ids: Iterable[str]) -> set[str]:
        """
        Those of the saved widgets ``widget_ids`` (UUIDs) whose content the
        current user may change through the widget API. That takes all three
        of: the widget API is on (the ``WIDGETS`` or ``CANVAS`` feature flag),
        the user's role has ``can_write`` on ``Widget``, and the user is an
        editor of the widget, as an admin or through their user, roles or
        groups. Embedded guests change none, and ids that name no widget are
        left out, as are widgets of a structural type or of a type no longer
        registered, whose props the widget API doesn't change (it takes only
        their name, description and sharing).

        A canvas decides this for the widgets it places from editorship and
        its own ``Canvas`` permission instead, through
        ``superset_core.canvas.placements.editable_widgets``.
        """
        ...
