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

from urllib.parse import urlparse

import pytest
from flask import Flask

from superset.utils.link_redirect import (
    is_safe_redirect_url,
    normalize_redirect_url,
    process_html_links,
)


@pytest.fixture
def app():
    """Minimal Flask app with the config keys used by link_redirect."""
    application = Flask(__name__)
    application.config["WEBDRIVER_BASEURL"] = "http://superset.example.com"
    application.config["WEBDRIVER_BASEURL_USER_FRIENDLY"] = (
        "https://superset.example.com"
    )
    application.config["ALERT_REPORTS_ENABLE_LINK_REDIRECT"] = True
    with application.app_context():
        yield application


# --------------------------------------------------------------------------- #
# process_html_links
# --------------------------------------------------------------------------- #


def test_external_link_is_rewritten(app: Flask) -> None:
    html = '<a href="https://evil.com/page">Click</a>'
    result = process_html_links(html)
    assert "superset.example.com/redirect/?url=https%3A%2F%2Fevil.com%2Fpage" in result
    assert "evil.com/page" not in result.split("url=")[0]


def test_internal_link_is_not_rewritten(app: Flask) -> None:
    html = '<a href="https://superset.example.com/dashboard/1">Dashboard</a>'
    result = process_html_links(html)
    assert result == html


def test_relative_link_is_not_rewritten(app: Flask) -> None:
    html = '<a href="/dashboard/1">Dashboard</a>'
    result = process_html_links(html)
    assert result == html


def test_no_double_redirect(app: Flask) -> None:
    html = (
        '<a href="https://superset.example.com/redirect/'
        '?url=https%3A%2F%2Fexternal.com">Already redirected</a>'
    )
    result = process_html_links(html)
    assert result.count("/redirect/") == 1


def test_multiple_links(app: Flask) -> None:
    html = (
        '<a href="https://evil.com">Bad</a>'
        '<a href="https://superset.example.com/x">Good</a>'
        '<a href="https://other.com">Other</a>'
    )
    result = process_html_links(html)
    assert result.count("/redirect/?url=") == 2
    assert "superset.example.com/x" in result


def test_disabled_via_config(app: Flask) -> None:
    app.config["ALERT_REPORTS_ENABLE_LINK_REDIRECT"] = False
    html = '<a href="https://evil.com">Click</a>'
    assert process_html_links(html) == html


def test_empty_html(app: Flask) -> None:
    assert process_html_links("") == ""
    assert process_html_links("   ") == "   "


def test_no_base_url_configured(app: Flask) -> None:
    app.config["WEBDRIVER_BASEURL"] = ""
    app.config["WEBDRIVER_BASEURL_USER_FRIENDLY"] = ""
    html = '<a href="https://evil.com">Click</a>'
    assert process_html_links(html) == html


def test_single_quoted_href(app: Flask) -> None:
    html = "<a href='https://evil.com'>Click</a>"
    result = process_html_links(html)
    assert "/redirect/?url=" in result


def test_html_without_links(app: Flask) -> None:
    html = "<p>No links here</p>"
    assert process_html_links(html) == html


# --------------------------------------------------------------------------- #
# is_safe_redirect_url
# --------------------------------------------------------------------------- #


def test_safe_internal_url(app: Flask) -> None:
    assert is_safe_redirect_url("https://superset.example.com/dashboard/1")


def test_safe_relative_url(app: Flask) -> None:
    assert is_safe_redirect_url("/dashboard/1")


def test_unsafe_external_url(app: Flask) -> None:
    assert not is_safe_redirect_url("https://evil.com/phish")


def test_unsafe_javascript_scheme(app: Flask) -> None:
    assert not is_safe_redirect_url("javascript:alert(1)")


def test_unsafe_protocol_relative(app: Flask) -> None:
    assert not is_safe_redirect_url("//evil.com/x")


def test_unsafe_empty(app: Flask) -> None:
    assert not is_safe_redirect_url("")
    assert not is_safe_redirect_url("   ")


def test_unsafe_no_config(app: Flask) -> None:
    app.config["WEBDRIVER_BASEURL"] = ""
    app.config["WEBDRIVER_BASEURL_USER_FRIENDLY"] = ""
    assert not is_safe_redirect_url("https://anything.com")


@pytest.mark.parametrize(
    "url",
    [
        "/%09///evil.com",  # tab percent-encoded
        "/%0a///evil.com",  # LF percent-encoded
        "/%0A///evil.com",
        "/%0d///evil.com",  # CR percent-encoded
        "/%0D///evil.com",
        "/\t///evil.com",  # literal tab
        "/\n///evil.com",  # literal LF
        "/\r///evil.com",  # literal CR
        "/%09/%09//evil.com",  # multiple TABs
        "/\t\t//evil.com",
    ],
)
def test_unsafe_url_with_browser_stripped_whitespace(app: Flask, url: str) -> None:
    """Browsers per the WHATWG URL spec strip TAB/LF/CR from URLs before
    parsing, so a path like ``/%09///host`` is navigated to ``//host``
    (a protocol-relative URL) even though the unprocessed string does not
    start with ``//``. The check must normalize the input the same way."""
    assert not is_safe_redirect_url(url)


def test_safe_path_with_tab_in_internal_segment(app: Flask) -> None:
    """A tab inside a regular path segment is still a relative URL after
    stripping; it must not flip the result to safe-then-unsafe."""
    assert is_safe_redirect_url("/dashboard/1?from=tab%09inside")


@pytest.mark.parametrize(
    "url",
    [
        "/\\evil.com",  # slash-backslash
        "\\/evil.com",  # backslash-slash
        "\\\\evil.com",  # double backslash
        "/\\/evil.com",  # slash-backslash-slash
        "/%09/\\evil.com",  # browser-stripped TAB then slash-backslash
        "https:/\\evil.com",  # backslash inside an absolute URL
    ],
)
def test_unsafe_backslash_protocol_relative(app: Flask, url: str) -> None:
    """WHATWG URL parsers treat backslashes as forward slashes in special
    schemes, so any leading mix of slash and backslash is navigated as a
    protocol-relative URL and must be rejected."""
    assert not is_safe_redirect_url(url)


# --------------------------------------------------------------------------- #
# normalize_redirect_url
# --------------------------------------------------------------------------- #


def test_normalize_rewrites_backslashes(app: Flask) -> None:
    assert normalize_redirect_url("http://host\\path") == "http://host/path"


def test_normalize_strips_control_chars(app: Flask) -> None:
    assert normalize_redirect_url("/a%09b\tc") == "/abc"


def test_validated_and_normalized_target_share_host(app: Flask) -> None:
    """A backslash before the ``@`` makes urllib read the authority one way
    and the normalized form another. ``is_safe_redirect_url`` validates the
    normalized form, so a caller that emits that same normalized form keeps
    the host the check approved; emitting the raw input would not."""
    url = "http://superset.example.com\\@elsewhere.example/"

    # The check approves it because the normalized authority is the configured
    # host.
    assert is_safe_redirect_url(url)

    # The form a caller must emit resolves to the host the check approved ...
    assert urlparse(normalize_redirect_url(url)).hostname == "superset.example.com"
    # ... whereas the raw input, parsed as urllib and the browser do, does not.
    assert urlparse(url).hostname != "superset.example.com"
