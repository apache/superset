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
from flask import Blueprint, current_app as app, g, jsonify

from superset import talisman
from superset.stats_logger import BaseStatsLogger
from superset.superset_typing import FlaskResponse

health_blueprint = Blueprint("health", __name__)


@health_blueprint.route("/health")
@health_blueprint.route("/healthcheck")
@health_blueprint.route("/ping")
@talisman(force_https=False)
def health() -> FlaskResponse:
    stats_logger: BaseStatsLogger = app.config["STATS_LOGGER"]
    stats_logger.incr("health")
    return "OK"


@health_blueprint.route("/version")
@talisman(force_https=False)
def version() -> FlaskResponse:
    """
    Return version information. Precise build details (the git SHA and build
    number) are only included for admins, and the release version string only
    for signed-in users; a signed-out caller gets an empty ``version_string``.
    A deployment that sets EXPOSE_BUILD_DETAILS_TO_USERS returns everything to
    every caller. These are the rules ``menu_data`` applies to the bootstrap
    payload.
    """
    from superset import security_manager
    from superset.utils.version import (
        get_version_metadata,
        visible_version_metadata,
    )

    expose_build_details = (
        app.config["EXPOSE_BUILD_DETAILS_TO_USERS"] or security_manager.is_admin()
    )
    # A request with no user at all counts as signed out.
    user = getattr(g, "user", None)
    return jsonify(
        visible_version_metadata(
            get_version_metadata(),
            expose_build_details,
            expose_version_string=user is not None and not user.is_anonymous,
        )
    )
