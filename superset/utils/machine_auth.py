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

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Callable
from typing import Any, TYPE_CHECKING
from urllib.parse import urljoin, urlparse

from flask import current_app as app, Flask, g, request, Response, session
from flask_login import login_user
from werkzeug.http import parse_cookie

from superset.security.session_invalidation import stamp_login_time
from superset.utils.class_utils import load_class_from_name
from superset.utils.link_redirect import normalize_redirect_url
from superset.utils.screenshot_utils import PlaywrightError

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from flask_appbuilder.security.sqla.models import User

    from superset.security.guest_token import GuestUser

    try:
        from playwright.sync_api import APIResponse, BrowserContext, Route
    except ModuleNotFoundError:
        APIResponse = Any
        BrowserContext = Any
        Route = Any

DEFAULT_PORTS = {"http": 80, "https": 443}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
# Chromium gives up on a redirect chain after 20 hops.
MAX_REDIRECTS = 20
# Characters the WHATWG URL parser strips from both ends of a URL.
C0_CONTROL_OR_SPACE = "".join(chr(code) for code in range(0x21))
# Three or more slashes after an optional scheme: urljoin reads the host as the
# start of the path, while browsers skip the extra slashes and read the host.
EXTRA_SLASHES_BEFORE_HOST = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.\-]*:)?/{3,}")


def _origin(url: str) -> tuple[str, str | None, int | None]:
    """Scheme, host and port of ``url``.

    Browsers drop an explicit default port from request URLs, so
    ``https://host:443`` and ``https://host`` are the same origin.
    """
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    hostname = parsed.hostname.lower() if parsed.hostname else None
    return scheme, hostname, parsed.port or DEFAULT_PORTS.get(scheme)


def _redirects_stay_on_origin(
    route: Route,
    response: APIResponse,
    headers: dict[str, str],
    is_same_origin: Callable[[str], bool],
) -> bool:
    """Whether ``response`` is a redirect whose whole chain stays on the origin.

    Each hop is requested with ``route.fetch`` without following redirects, so
    nothing is sent to a hop on another origin.
    """
    url = route.request.url
    hops = 0
    while response.status in REDIRECT_STATUSES:
        location = response.headers.get("location")
        if not location or hops >= MAX_REDIRECTS:
            return False
        # Browsers read some locations differently from urljoin (backslashes
        # as slashes, control characters dropped, a run of slashes before the
        # host read as two), so the hop checked here might not be the one the
        # browser requests. Such a location gets no header.
        if (
            normalize_redirect_url(location) != location
            or location != location.strip(C0_CONTROL_OR_SPACE)
            or EXTRA_SLASHES_BEFORE_HOST.match(location)
        ):
            return False
        url = urljoin(url, location)
        if not is_same_origin(url):
            return False
        response = route.fetch(url=url, headers=headers, max_redirects=0)
        hops += 1
    return hops > 0


class MachineAuthProvider:
    def __init__(
        self,
        auth_webdriver_func_override: Callable[[BrowserContext, User], BrowserContext]
        | None = None,
    ):
        # This is here in order to allow for the authenticate_browser_context
        # func to be overridden via config, as opposed to the entire
        # provider implementation
        self._auth_webdriver_func_override = auth_webdriver_func_override

    def authenticate_browser_context(
        self,
        browser_context: BrowserContext,
        user: User,
    ) -> BrowserContext:
        # Short-circuit this method if we have an override configured
        if self._auth_webdriver_func_override:
            return self._auth_webdriver_func_override(browser_context, user)

        # pylint: disable=import-outside-toplevel
        from superset import security_manager

        if security_manager.is_guest_user(user):
            return self.authenticate_guest_browser_context(browser_context, user)

        url = urlparse(app.config["WEBDRIVER_BASEURL"])

        # No navigation is needed before setting cookies: unlike Selenium's
        # driver.add_cookie(), BrowserContext.add_cookies() takes the domain
        # directly. Priming with a page load on /login/ used to leave that page
        # open on the shared cookie jar, and any late response from it carrying
        # an anonymous "Set-Cookie: session=..." could overwrite the cookie
        # injected below, silently deauthenticating the whole context.
        cookies = self.get_cookies(user)

        browser_context.clear_cookies()
        browser_context.add_cookies(
            [
                {
                    "name": cookie_name,
                    "value": cookie_val,
                    "domain": url.netloc,
                    "path": "/",
                    "sameSite": "Lax",
                    "httpOnly": True,
                }
                for cookie_name, cookie_val in cookies.items()
            ]
        )
        return browser_context

    @staticmethod
    def authenticate_guest_browser_context(
        browser_context: BrowserContext,
        user: GuestUser,
    ) -> BrowserContext:
        """
        Authenticate the browser as an embedded guest user.

        A guest user has no session identity: ``get_id()`` is ``None``, so a
        session cookie minted by ``login_user`` carries no user and the app
        treats the browser as anonymous. The app identifies a guest from the
        guest token header instead, so every request the browser makes to
        Superset carries the guest's own token (same claims and expiry) and no
        session cookie. The app resolves that token through the regular request
        loader, so the guest's role, resources and RLS rules apply unchanged.

        The header is added through a route rather than as an extra HTTP header
        so it is only sent to the Superset origin (scheme, host and port of
        ``WEBDRIVER_BASEURL``), never to other hosts the page loads content from
        (map tiles, images, etc.) or redirects to (e.g. an OAuth provider's
        login page).

        Playwright only runs a route for the first request of a redirect chain
        and applies the headers given to ``route.continue_`` to every hop that
        follows, whatever its origin. So the request is first sent with
        ``route.fetch`` without following redirects. A response that is not a
        redirect is handed to the page as is. A redirect chain is walked hop by
        hop, and the header is only put on the browser's own request
        (``route.continue_``) when every hop stays on the Superset origin.
        Otherwise the page gets the redirect response and the browser follows
        it without the header.
        """
        # pylint: disable=import-outside-toplevel
        from superset import security_manager

        header_name = app.config["GUEST_TOKEN_HEADER_NAME"]
        token = security_manager.encode_guest_token(user.guest_token)
        base_origin = _origin(app.config["WEBDRIVER_BASEURL"])

        def is_superset_request(request_url: str) -> bool:
            return _origin(request_url) == base_origin

        def add_guest_token(route: Route) -> None:
            request = route.request
            if not is_superset_request(request.url):
                route.continue_()
                return

            headers = {**request.headers, header_name: token}
            try:
                response = route.fetch(headers=headers, max_redirects=0)
                if request.method in ("GET", "HEAD") and _redirects_stay_on_origin(
                    route, response, headers, is_superset_request
                ):
                    route.continue_(headers=headers)
                else:
                    route.fulfill(response=response)
            except PlaywrightError as ex:
                # A capture that stops while a request is in flight, a timeout or
                # a dropped connection make these calls raise. Left uncaught, the
                # error (whose message lists the request headers) is logged by
                # Playwright and raised again from the next call on the shared
                # browser, so it is handled here: only its type is logged, and the
                # request is aborted.
                logger.warning("Guest screenshot request failed: %s", type(ex).__name__)
                with contextlib.suppress(PlaywrightError):
                    route.abort()

        browser_context.clear_cookies()
        browser_context.route(is_superset_request, add_guest_token)
        return browser_context

    def get_cookies(self, user: User | None) -> dict[str, str]:
        if user:
            cookies = self.get_auth_cookies(user)
        elif request.cookies:
            cookies = request.cookies
        else:
            cookies = {}
        return cookies

    @staticmethod
    def get_auth_cookies(user: User) -> dict[str, str]:
        # Login with the user specified to get the reports
        with app.test_request_context("/login"):
            # enforce_session_validity treats a session with no login time as older
            # than the user's invalidation epoch (e.g. after a password change), so
            # stamp a successful login like a normal one. Inactive users stay out.
            if login_user(user):
                stamp_login_time()
            if query_log_context := g.get("query_log_context"):
                session["query_log_context"] = query_log_context
            # A mock response object to get the cookie information from
            response = Response()
            # To ensure all `after_request` functions are called i.e Websockets JWT Auth
            app.process_response(response)
            app.session_interface.save_session(app, session, response)

        cookies = {}

        # Grab any "set-cookie" headers from the login response
        for name, value in response.headers:
            if name.lower() == "set-cookie":
                # This yields a MultiDict, which is ordered -- something like
                # MultiDict([('session', 'value-we-want), ('HttpOnly', ''), etc...
                # Therefore, we just need to grab the first tuple and add it to our
                # final dict
                cookie = parse_cookie(value)
                cookie_tuple = list(cookie.items())[0]
                cookies[cookie_tuple[0]] = cookie_tuple[1]

        return cookies


class MachineAuthProviderFactory:
    def __init__(self) -> None:
        self._auth_provider: MachineAuthProvider | None = None

    def init_app(self, app: Flask) -> None:
        self._auth_provider = load_class_from_name(
            app.config["MACHINE_AUTH_PROVIDER_CLASS"]
        )(app.config["WEBDRIVER_AUTH_FUNC"])

    @property
    def instance(self) -> MachineAuthProvider:
        return self._auth_provider  # type: ignore
