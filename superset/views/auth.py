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

import logging
from typing import Optional

from flask import abort, g, get_flashed_messages, redirect, request, url_for
from flask_appbuilder import expose
from flask_appbuilder.const import (
    AUTH_OAUTH,
    FLAMSG_ERR_SEC_ACCESS_DENIED,
    LOGMSG_ERR_SEC_NO_REGISTER_HASH,
)
from flask_appbuilder.security.decorators import no_cache
from flask_appbuilder.security.views import AuthView, WerkzeugResponse
from flask_babel import lazy_gettext

from superset.security import password_recovery
from superset.views.base import BaseSupersetView

logger = logging.getLogger(__name__)


class SupersetAuthView(BaseSupersetView, AuthView):
    route_base = "/login"

    @expose("/")
    @no_cache
    def login(self, provider: Optional[str] = None) -> WerkzeugResponse:
        if g.user is not None and g.user.is_authenticated:
            return redirect(self.appbuilder.get_url_for_index)

        # Drain pending flash messages (failed logins, session
        # invalidation, forced password change) so they render here
        # instead of accumulating in the session. This must go through
        # per-request extra_bootstrap_data, never the cached common
        # bootstrap payload, so messages can't bleed between users.
        #
        # ``@has_access`` flashes "Access is Denied" before sending a
        # logged-out user here. That message is dropped whatever the auth
        # type, since the user is only being asked to sign in. Each flash is
        # unpacked before comparing: session backends that serialize to plain
        # JSON return it as a ``[category, message]`` list, not a tuple.
        access_denied = ("danger", str(FLAMSG_ERR_SEC_ACCESS_DENIED))
        auth_messages = [
            (category, message)
            for category, message in get_flashed_messages(with_categories=True)
            if (category, message) != access_denied
        ]

        # With a single OAuth provider there is nothing to choose, so go
        # straight to its login. Any pending message keeps the page: OAuth
        # failures flash and return here, and redirecting again would loop
        # back to the provider and hide the error.
        sm = self.appbuilder.sm
        if (
            provider is None
            and not auth_messages
            and sm.auth_type == AUTH_OAUTH
            and len(sm.oauth_remotes) == 1
        ):
            return redirect(
                url_for(
                    f"{sm.auth_view.endpoint}.login",
                    provider=next(iter(sm.oauth_remotes)),
                    next=request.args.get("next"),
                )
            )

        return super().render_app_template({"auth_messages": auth_messages})

    @expose("/forgot_password/")
    @no_cache
    def forgot_password(self) -> WerkzeugResponse:
        """SPA page where an ``AUTH_DB`` user requests a password reset link."""
        return self._render_password_recovery_page()

    @expose("/reset_password/")
    @no_cache
    def reset_password(self) -> WerkzeugResponse:
        """SPA page the emailed reset link opens; the token is in the fragment."""
        return self._render_password_recovery_page()

    def _render_password_recovery_page(self) -> WerkzeugResponse:
        # The reset link carries its token in the URL fragment, which browsers
        # never send to the server or put in a ``Referer`` header.
        if not password_recovery.is_enabled():
            abort(404)
        return super().render_app_template()


class SecondFactorView(BaseSupersetView):
    """SPA page asking for the second sign-in factor's code.

    A view of its own, registered for every auth type, because
    ``SupersetAuthView`` is skipped under ``AUTH_REMOTE_USER``.
    """

    route_base = "/login/second-factor"

    @expose("/")
    @no_cache
    def challenge(self) -> WerkzeugResponse:
        return super().render_app_template()


class SupersetRegisterUserView(BaseSupersetView):
    route_base = "/register"
    activation_template = ""
    error_message = lazy_gettext(
        "Not possible to register you at the moment, try again later"
    )
    false_error_message = lazy_gettext("Registration not found")

    @expose("/")
    @no_cache
    def register(self) -> WerkzeugResponse:
        return super().render_app_template()

    @expose("/activation/<string:activation_hash>")
    def activation(self, activation_hash: str) -> WerkzeugResponse:
        """
        Endpoint to expose an activation url, this url
        is sent to the user by email, when accessed the user is inserted
        and activated
        """
        reg = self.appbuilder.sm.find_register_user(activation_hash)
        if not reg:
            logger.error(LOGMSG_ERR_SEC_NO_REGISTER_HASH, activation_hash)
            logger.error("Registration activation failed: %s", self.false_error_message)
            return redirect(self.appbuilder.get_url_for_index)
        if not self.appbuilder.sm.add_user(
            username=reg.username,
            email=reg.email,
            first_name=reg.first_name,
            last_name=reg.last_name,
            role=self.appbuilder.sm.find_role(
                self.appbuilder.sm.auth_user_registration_role
            ),
            hashed_password=reg.password,
        ):
            logger.error("User registration failed: %s", self.error_message)
            return redirect(self.appbuilder.get_url_for_index)
        else:
            self.appbuilder.sm.del_register_user(reg)
            return super().render_app_template(
                {
                    "username": reg.username,
                    "first_name": reg.first_name,
                    "last_name": reg.last_name,
                },
            )
