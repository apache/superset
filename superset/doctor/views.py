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
from flask import abort
from flask_appbuilder import expose, permission_name
from flask_appbuilder.security.decorators import has_access

from superset import is_feature_enabled
from superset.superset_typing import FlaskResponse
from superset.views.base import BaseSupersetView


class DoctorView(BaseSupersetView):
    route_base = "/doctor"
    # Same name as DoctorRestApi, so one "can read on Doctor" grants both.
    class_permission_name = "Doctor"

    # "/doctor/list/" is where the page was first served. The first URL is the
    # canonical one, and the one FAB links to from the menu.
    @expose("/list/")
    @expose("/")
    @has_access
    @permission_name("read")
    def list(self) -> FlaskResponse:
        if not is_feature_enabled("DOCTOR_UI"):
            abort(404)
        return super().render_app_template()
