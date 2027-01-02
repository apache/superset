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
from superset import db
from superset.daos.base import BaseDAO
from superset.widgets.filters import WidgetFilter
from superset.widgets.models import Widget


class WidgetDAO(BaseDAO[Widget]):
    base_filter = WidgetFilter

    @staticmethod
    def lock(widget_id: int) -> Widget:
        """Reload the widget row under a write lock for the transaction."""
        return (
            db.session.query(Widget)
            .filter(Widget.id == widget_id)
            .with_for_update()
            .populate_existing()
            .one()
        )
