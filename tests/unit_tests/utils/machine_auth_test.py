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
"""Machine-minted sessions and the per-user session-invalidation epoch.

``MachineAuthProvider.get_auth_cookies`` builds the session cookie used by
report execution (CSV/XLSX chart-data fetches and browser screenshots). That
cookie is replayed against the real application, so it has to pass the
``enforce_session_validity`` ``before_request`` hook for users whose
``UserAttribute.sessions_invalidated_at`` epoch is set (for example after a
password change). These tests drive the real hook; nothing in
``superset.security.session_invalidation`` is mocked.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urljoin

import pytest
from flask import current_app, g, request, session
from flask_appbuilder.security.sqla.models import Role, User
from flask_login import current_user
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset import db, security_manager
from superset.security.guest_token import GuestUser
from superset.security.session_invalidation import (
    invalidate_sessions_for_user,
    SESSION_LOGIN_AT_KEY,
)
from superset.utils.core import override_query_log_context
from superset.utils.machine_auth import MachineAuthProvider
from superset.utils.screenshot_utils import PlaywrightError
from tests.unit_tests.conftest import with_feature_flags
from tests.unit_tests.fixtures.common import admin_user, after_each  # noqa: F401

# A route that requires an authenticated user and accepts a browser session
# cookie answers 401 to an anonymous request and 200 to an authenticated one.
AUTHENTICATED_ENDPOINT = "/api/v1/me/"


@pytest.fixture(autouse=True)
def grant_permissions_to_authenticated_users(mocker: MockerFixture) -> None:
    """Grant every permission to authenticated users and none to anonymous ones.

    The unit-test metadata database has no synced permissions, which would
    otherwise turn every authenticated request into a 403. Authentication itself
    (the session cookie and ``enforce_session_validity``) is left untouched: an
    anonymous request still falls through to the JWT check and gets a 401.
    """
    mocker.patch.object(
        security_manager,
        "has_access",
        side_effect=lambda *_args, **_kwargs: current_user.is_authenticated,
    )


def _invalidate_sessions_in_the_past(user_id: int) -> None:
    """Stamp the user's epoch as of a few minutes ago, via the real stamping path."""
    with freeze_time(datetime.now(timezone.utc) - timedelta(minutes=5)):
        invalidate_sessions_for_user(user_id)


def _replay(app: Any, client: Any, cookies: dict[str, str]) -> Any:
    """Send the machine-minted cookies to the app as a browser would.

    Flask-Login caches the resolved user on ``g``, and the unit-test app context
    (shared with ``get_auth_cookies``) outlives each request. Drop that cache so
    the request authenticates from the replayed cookie alone.
    """
    g.pop("_login_user", None)
    for name, value in cookies.items():
        client.set_cookie(name, value, domain=app.config["SERVER_NAME"])
    return client.get(AUTHENTICATED_ENDPOINT)


def test_machine_auth_cookie_authenticates_without_epoch(
    app: Any,
    client: Any,
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    """Control: with no invalidation epoch the machine-minted cookie is accepted."""
    cookies = MachineAuthProvider.get_auth_cookies(admin_user)

    response = _replay(app, client, cookies)

    assert response.status_code == 200


def test_machine_auth_cookie_survives_epoch(
    app: Any,
    client: Any,
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    """A report executor whose password changed must still get a usable session.

    Changing a password stamps the user's invalidation epoch. A session minted
    for report execution *after* that change is a fresh authentication, so it
    must carry a login time that the epoch does not invalidate.

    The epoch is stamped in the past because ``invalidate_user_sessions`` rounds
    it up to the next whole second, which would otherwise reject any session
    minted within that same second regardless of its login time.
    """
    _invalidate_sessions_in_the_past(admin_user.id)

    cookies = MachineAuthProvider.get_auth_cookies(admin_user)
    response = _replay(app, client, cookies)

    assert response.status_code == 200, (
        "machine-minted session was rejected by enforce_session_validity "
        f"(status {response.status_code}); the session carries no "
        f"{SESSION_LOGIN_AT_KEY!r}, so it is treated as older than the epoch"
    )


def test_machine_auth_refuses_inactive_user(
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    """An inactive user gets no cookies, so callers can report missing auth."""
    admin_user.active = False
    db.session.flush()

    assert MachineAuthProvider.get_auth_cookies(admin_user) == {}


@pytest.mark.parametrize("report_id", [9, None])
def test_get_auth_cookies_carries_the_query_log_context(
    admin_user: User,  # noqa: F811
    report_id: int | None,
) -> None:
    if report_id is None:
        cookies = MachineAuthProvider.get_auth_cookies(admin_user)
    else:
        with override_query_log_context({"report_id": report_id}):
            cookies = MachineAuthProvider.get_auth_cookies(admin_user)

    cookie_header = "; ".join(f"{name}={value}" for name, value in cookies.items())
    with current_app.test_request_context(headers={"Cookie": cookie_header}):
        assert session.get("query_log_context") == (
            {"report_id": report_id} if report_id else None
        )


GUEST_RLS_RULES = [{"dataset": None, "clause": "region = 'EMEA'"}]
GUEST_RESOURCES = [{"type": "dashboard", "id": "7c4b2d8e-0d0a-4c39-9d3b-2b1f5e0f6a11"}]


def _guest_user(mocker: MockerFixture) -> GuestUser:
    """Build a guest user the way the request loader does, from a signed token."""
    mocker.patch.object(security_manager, "find_role", return_value=Role(name="Public"))
    mocker.patch.object(security_manager, "_is_guest_token_revoked", return_value=False)
    token = security_manager.create_guest_access_token(
        user={"username": "embedded_viewer"},
        resources=GUEST_RESOURCES,  # type: ignore[arg-type]
        rls=GUEST_RLS_RULES,  # type: ignore[arg-type]
    )
    header_name = current_app.config["GUEST_TOKEN_HEADER_NAME"]
    with current_app.test_request_context(headers={header_name: token}):
        guest_user = security_manager.get_guest_user_from_request(request)
    assert isinstance(guest_user, GuestUser)
    return guest_user


class _FakeResponse:
    def __init__(self, status: int, location: str | None = None) -> None:
        self.status = status
        self.headers = {"location": location} if location else {}


def _browser_location(location: str) -> str:
    """A ``Location`` the way a browser reads it for http(s) URLs: leading and
    trailing C0 controls and spaces are dropped, backslashes are slashes, and
    any run of slashes before the host counts as two."""
    location = location.strip("".join(map(chr, range(0x21)))).replace("\\", "/")
    return re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*:)?/{3,}", r"\1//", location)


class _FakeBrowser:
    """Loads URLs through the routes a browser context was given, the way
    Playwright does, and records every request that reaches a server.

    ``redirects`` maps a URL to the URL its server redirects to; any other URL
    answers 200. As in Playwright, only the first request of a redirect chain
    goes through the routes: headers given to ``route.continue_`` are applied to
    every following hop, whatever its origin, while a redirect handed to
    ``route.fulfill`` is followed by the browser with its own headers only.
    """

    def __init__(
        self, browser_context: MagicMock, redirects: dict[str, str] | None = None
    ) -> None:
        self.browser_context = browser_context
        self.redirects = redirects or {}
        self.sent: list[tuple[str, dict[str, str]]] = []
        cookies = [
            cookie
            for call in browser_context.add_cookies.call_args_list
            for cookie in call.args[0]
        ]
        self.own_headers: dict[str, str] = {}
        if cookies:
            self.own_headers["Cookie"] = "; ".join(
                f"{c['name']}={c['value']}" for c in cookies
            )

    def _send(self, url: str, headers: dict[str, str]) -> _FakeResponse:
        self.sent.append((url, dict(headers)))
        if url in self.redirects:
            return _FakeResponse(302, self.redirects[url])
        return _FakeResponse(200)

    def _follow(self, url: str, headers: dict[str, str]) -> None:
        response = self._send(url, headers)
        while response.status == 302:
            url = urljoin(url, _browser_location(response.headers["location"]))
            response = self._send(url, headers)

    def load(self, url: str, method: str = "GET") -> list[tuple[str, dict[str, str]]]:
        for call in self.browser_context.route.call_args_list:
            matches, handler = call.args
            if matches(url):
                handler(self._route(url, method))
                return self.sent
        self._follow(url, self.own_headers)
        return self.sent

    def _route(self, url: str, method: str) -> MagicMock:
        browser = self
        route = MagicMock()
        route.request.url = url
        route.request.method = method
        route.request.headers = dict(self.own_headers)

        def fetch(
            url: str | None = None,
            headers: dict[str, str] | None = None,
            max_redirects: int = 20,
        ) -> _FakeResponse:
            assert max_redirects == 0
            return browser._send(url or route.request.url, headers or {})

        def continue_(headers: dict[str, str] | None = None) -> None:
            browser._follow(url, headers or browser.own_headers)

        def fulfill(response: _FakeResponse) -> None:
            if response.status == 302:
                next_url = urljoin(url, _browser_location(response.headers["location"]))
                browser._follow(next_url, browser.own_headers)

        route.fetch.side_effect = fetch
        route.continue_.side_effect = continue_
        route.fulfill.side_effect = fulfill
        return route


def _browser_request_headers(browser_context: MagicMock, url: str) -> dict[str, str]:
    """Headers a browser context set up by ``authenticate_browser_context`` sends
    with a request to ``url``: its cookies plus whatever its routes add."""
    sent = _FakeBrowser(browser_context).load(url)
    return [headers for sent_url, headers in sent if sent_url == url][-1]


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_browser_context_authenticates_as_the_same_guest(
    app: Any,
    mocker: MockerFixture,
) -> None:
    """The screenshot browser of an embedded download acts as the requesting guest.

    A guest user has no session identity, so a ``login_user`` session cookie
    leaves the browser anonymous and the dashboard page never renders. The
    browser has to present the guest's own token, which the app resolves to a
    guest with the same resources and RLS rules.
    """
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    dashboard_url = urljoin(app.config["WEBDRIVER_BASEURL"], "superset/dashboard/p/k/")
    headers = _browser_request_headers(browser_context, dashboard_url)
    with app.test_request_context("/superset/dashboard/p/k/", headers=headers):
        g.pop("_login_user", None)
        user = current_user._get_current_object()

    assert isinstance(user, GuestUser)
    assert user.guest_token == guest_user.guest_token
    assert user.rls == GUEST_RLS_RULES
    assert user.resources == GUEST_RESOURCES
    browser_context.add_cookies.assert_not_called()


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_token_is_only_sent_to_superset(
    app: Any,
    mocker: MockerFixture,
) -> None:
    """Content the dashboard loads from other hosts never receives the token."""
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    header_name = app.config["GUEST_TOKEN_HEADER_NAME"]
    superset_url = urljoin(app.config["WEBDRIVER_BASEURL"], "api/v1/chart/data")
    assert header_name in _browser_request_headers(browser_context, superset_url)
    for other_url in (
        "https://tiles.example.com/0/0/0.png",
        "https://0.0.0.0:8080/api/v1/chart/data",  # same host, other scheme
        "http://0.0.0.0:9090/api/v1/chart/data",  # same host, other port
    ):
        assert header_name not in _browser_request_headers(browser_context, other_url)


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_token_matches_superset_with_an_explicit_default_port(
    app: Any,
    mocker: MockerFixture,
) -> None:
    """Browsers drop an explicit default port from request URLs, so a base URL
    written with ``:443`` still matches requests to the same origin."""
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()
    mocker.patch.dict(
        app.config, {"WEBDRIVER_BASEURL": "https://Superset.example.com:443/"}
    )

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    header_name = app.config["GUEST_TOKEN_HEADER_NAME"]
    assert header_name in _browser_request_headers(
        browser_context, "https://superset.example.com/api/v1/chart/data"
    )
    for other_url in (
        "https://tiles.example.com/0/0/0.png",
        "http://superset.example.com/api/v1/chart/data",
        "https://superset.example.com:8443/api/v1/chart/data",
    ):
        assert header_name not in _browser_request_headers(browser_context, other_url)


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_token_does_not_follow_redirects_off_the_superset_origin(
    app: Any,
    mocker: MockerFixture,
) -> None:
    """A Superset URL that redirects to another origin (e.g. ``/login/`` sending
    an expired guest to an OAuth provider) does not take the token along, even
    when the chain passes through other Superset URLs first."""
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()
    mocker.patch.dict(app.config, {"WEBDRIVER_BASEURL": "http://superset:8088/"})

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    header_name = app.config["GUEST_TOKEN_HEADER_NAME"]
    for location, other_origin in (
        ("https://idp.example.com/authorize", "https://idp.example.com/authorize"),
        # same host, other port
        ("http://superset:9090/authorize", "http://superset:9090/authorize"),
        # same host and port, other scheme
        ("https://superset:8088/authorize", "https://superset:8088/authorize"),
        # urljoin keeps these on Superset, a browser reads them as another host
        ("/\\idp.example.com/authorize", "http://idp.example.com/authorize"),
        ("\\\\idp.example.com/authorize", "http://idp.example.com/authorize"),
        ("///idp.example.com/authorize", "http://idp.example.com/authorize"),
        ("http:///idp.example.com/authorize", "http://idp.example.com/authorize"),
        ("HTTP:////idp.example.com/authorize", "http://idp.example.com/authorize"),
        ("\x01//idp.example.com/authorize", "http://idp.example.com/authorize"),
    ):
        redirects = {
            "http://superset:8088/superset/dashboard/1/": "/login/",
            "http://superset:8088/login/": location,
        }
        for method in ("GET", "POST"):
            sent = _FakeBrowser(browser_context, redirects).load(
                "http://superset:8088/superset/dashboard/1/", method
            )
            assert [url for url, _ in sent if url == other_origin], sent
            for url, headers in sent:
                if url == other_origin:
                    assert header_name not in headers, (method, sent)


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_token_follows_redirects_within_the_superset_origin(
    app: Any,
    mocker: MockerFixture,
) -> None:
    """A redirect that stays on Superset, like a dashboard permalink resolving
    to the dashboard, keeps the token on every hop."""
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()
    mocker.patch.dict(app.config, {"WEBDRIVER_BASEURL": "http://superset:8088/"})

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    header_name = app.config["GUEST_TOKEN_HEADER_NAME"]
    permalink = "http://superset:8088/superset/dashboard/p/k/"
    dashboard = "http://superset:8088/superset/dashboard/1/?permalink_key=k"
    sent = _FakeBrowser(browser_context, {permalink: dashboard}).load(permalink)

    assert {url for url, _ in sent} == {permalink, dashboard}
    assert all(header_name in headers for _, headers in sent)
    assert sent[-1][0] == dashboard


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_token_follows_redirects_with_repeated_slashes_in_the_path(
    app: Any,
    mocker: MockerFixture,
) -> None:
    """Repeated slashes after the start of the path or in the query leave the
    host alone, so those hops keep the token."""
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()
    mocker.patch.dict(app.config, {"WEBDRIVER_BASEURL": "http://superset:8088/"})

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    header_name = app.config["GUEST_TOKEN_HEADER_NAME"]
    permalink = "http://superset:8088/superset/dashboard/p/k/"
    for location in (
        "/superset//dashboard///1/",
        "/superset/dashboard/1/?next=///x",
        "http://superset:8088/superset/dashboard///1/",
    ):
        target = urljoin(permalink, location)
        sent = _FakeBrowser(browser_context, {permalink: location}).load(permalink)

        assert {url for url, _ in sent} == {permalink, target}
        assert all(header_name in headers for _, headers in sent), sent


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_token_skips_redirects_the_browser_reads_differently(
    app: Any,
    mocker: MockerFixture,
) -> None:
    """A redirect whose location a browser reads differently from urljoin gets
    no header, even when it looks same-origin, since the hop that was checked
    might not be the one the browser requests."""
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()
    mocker.patch.dict(app.config, {"WEBDRIVER_BASEURL": "http://superset:8088/"})

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    header_name = app.config["GUEST_TOKEN_HEADER_NAME"]
    permalink = "http://superset:8088/superset/dashboard/p/k/"
    for location, browser_url in (
        (
            "/superset/dashboard/1/?x=a\\b",
            "http://superset:8088/superset/dashboard/1/?x=a/b",
        ),
        ("/superset/dashboard/1/\x01", "http://superset:8088/superset/dashboard/1/"),
    ):
        sent = _FakeBrowser(browser_context, {permalink: location}).load(permalink)

        assert [url for url, _ in sent] == [permalink, browser_url]
        assert header_name not in sent[-1][1]


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_guest_browser_context_keeps_an_expired_token_expired(
    app: Any,
    mocker: MockerFixture,
) -> None:
    """The browser carries the guest's token as issued, expiry included: once it
    has expired the app rejects it, with no other identity to fall back on."""
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    dashboard_url = urljoin(app.config["WEBDRIVER_BASEURL"], "superset/dashboard/p/k/")
    headers = _browser_request_headers(browser_context, dashboard_url)
    expiry = datetime.fromtimestamp(guest_user.guest_token["exp"], tz=timezone.utc)
    with freeze_time(expiry + timedelta(seconds=1)):
        with app.test_request_context("/superset/dashboard/p/k/", headers=headers):
            g.pop("_login_user", None)
            user = current_user._get_current_object()

    assert not isinstance(user, GuestUser)
    assert not user.is_authenticated


@with_feature_flags(EMBEDDED_SUPERSET=True)
@pytest.mark.parametrize("abort_raises", [False, True])
def test_guest_request_failure_is_contained(
    app: Any,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    abort_raises: bool,
) -> None:
    """A guest request that fails in flight (the capture stopped, a timeout, a
    dropped connection) is aborted without raising, and the token, which the
    error message carries with the request headers, is not logged."""
    guest_user = _guest_user(mocker)
    browser_context = MagicMock()

    MachineAuthProvider().authenticate_browser_context(browser_context, guest_user)

    token = security_manager.encode_guest_token(guest_user.guest_token)
    header_name = app.config["GUEST_TOKEN_HEADER_NAME"]
    (matches, handler), _ = browser_context.route.call_args
    url = urljoin(app.config["WEBDRIVER_BASEURL"], "api/v1/chart/data")
    assert matches(url)
    route = MagicMock()
    route.request.url = url
    route.request.method = "GET"
    route.request.headers = {}
    route.fetch.side_effect = PlaywrightError(
        f"Route.fetch: Target page, context or browser has been closed\n"
        f"  - {header_name}: {token}"
    )
    if abort_raises:
        route.abort.side_effect = PlaywrightError("Route is already handled")

    with caplog.at_level(logging.DEBUG):
        handler(route)

    route.abort.assert_called_once_with()
    route.continue_.assert_not_called()
    route.fulfill.assert_not_called()
    assert "Guest screenshot request failed" in caplog.text
    assert token not in caplog.text
