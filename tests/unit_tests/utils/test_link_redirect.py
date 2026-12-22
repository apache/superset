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

from urllib.parse import parse_qs, quote, unquote, urlparse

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


@pytest.mark.parametrize(
    "href, target",
    [
        # Protocol-relative: no scheme for urlparse to read, but the
        # recipient's mail client resolves it against https.
        ("//evil.example/page", "https://evil.example/page"),
        # Backslash spellings of the same protocol-relative URL; browsers
        # treat backslashes as forward slashes in special schemes.
        ("\\\\evil.example/page", "https://evil.example/page"),
        ("/\\evil.example/page", "https://evil.example/page"),
        # Absolute URL whose path merely contains a redirect segment. Only
        # a link that already points at this deployment's own redirect
        # page may skip the rewrite.
        (
            "https://evil.example/redirect/page",
            "https://evil.example/redirect/page",
        ),
        # Special-scheme URLs with missing or backslash slashes still name
        # a host when a browser parses them.
        ("https:evil.example/page", "https://evil.example/page"),
        ("https:/evil.example/page", "https://evil.example/page"),
        ("https:\\\\evil.example/page", "https://evil.example/page"),
        # Leading C0 controls: the WHATWG URL parser removes them (and any
        # leading space) before parsing, so these navigate exactly like
        # the spellings without them. Keeping the control character would
        # either miss the protocol-relative form entirely or build a
        # malformed ``https://://`` target from the absolute form.
        ("\x01//evil.example/page", "https://evil.example/page"),
        ("\x01https://evil.example/page", "https://evil.example/page"),
        (" \x01\x02https://evil.example/page", "https://evil.example/page"),
        ("&#x01;//evil.example/page", "https://evil.example/page"),
    ],
)
def test_external_link_spellings_are_rewritten(
    app: Flask, href: str, target: str
) -> None:
    """Every spelling a browser resolves to an external host must go
    through the redirect warning page, with the target canonicalised to
    an absolute http(s) URL the warning page will follow."""
    html = f'<a href="{href}">Click</a>'
    result = process_html_links(html)
    assert f"/redirect/?url={quote(target, safe='')}" in result


@pytest.mark.parametrize(
    "href",
    [
        "//superset.example.com/dashboard/1",
        "\\\\superset.example.com/dashboard/1",
        "https:superset.example.com/dashboard/1",
        # Leading C0 controls do not make an internal link external.
        "\x01https://superset.example.com/dashboard/1",
        "\x01//superset.example.com/dashboard/1",
        "\x01/dashboard/1",
        # Already pointing at this deployment's redirect page.
        "https://superset.example.com/redirect/?url=https%3A%2F%2Fevil.example",
        "/redirect/?url=https%3A%2F%2Fevil.example",
    ],
)
def test_internal_link_spellings_are_not_rewritten(app: Flask, href: str) -> None:
    html = f'<a href="{href}">Dashboard</a>'
    assert process_html_links(html) == html


def test_unparseable_href_does_not_block_other_links(app: Flask) -> None:
    """One href whose authority ``urlparse`` rejects (an unterminated IPv6
    literal) is left as written; it must not stop the ordinary external
    link next to it from being rewritten."""
    bad = '<a href="https://[::1/page">Bad</a>'
    html = bad + '<a href="https://evil.example/page">Click</a>'
    result = process_html_links(html)
    assert bad in result
    target = "https://evil.example/page"
    assert f"/redirect/?url={quote(target, safe='')}" in result


@pytest.mark.parametrize(
    "href, target",
    [
        # Percent-encoded TAB/LF/CR in the query is data the recipient's
        # browser sends to the external site (a prefilled issue body, say),
        # not a browser-stripped control character, so the target keeps it
        # exactly as written.
        (
            "https://external.example/issues/new?body=line1%0Aline2",
            "https://external.example/issues/new?body=line1%0Aline2",
        ),
        (
            "https://external.example/search?q=a%09b%0Dc",
            "https://external.example/search?q=a%09b%0Dc",
        ),
        # Backslashes in the query and fragment are literal characters
        # there, unlike in the path where a browser reads them as
        # slashes. They are percent-encoded in the target: the data
        # reaches the receiving site unchanged once decoded, and the
        # warning page, which refuses any target carrying a literal
        # backslash, still offers its Continue flow.
        (
            "https://external.example/page?q=a\\b#frag\\c",
            "https://external.example/page?q=a%5Cb#frag%5Cc",
        ),
        (
            "https://external.example\\page?q=a\\b",
            "https://external.example/page?q=a%5Cb",
        ),
        # Spellings that need a scheme and authority supplied still keep
        # the remainder as written.
        (
            "\\\\evil.example/page?body=line1%0Aline2&q=a\\b",
            "https://evil.example/page?body=line1%0Aline2&q=a%5Cb",
        ),
        (
            "https:evil.example/page?body=line1%0Aline2",
            "https://evil.example/page?body=line1%0Aline2",
        ),
    ],
)
def test_rewritten_target_keeps_remainder_as_written(
    app: Flask, href: str, target: str
) -> None:
    """Only the scheme and host are canonicalised for classification; the
    path, query and fragment reach the warning page as written."""
    html = f'<a href="{href}">Click</a>'
    result = process_html_links(html)
    assert f"/redirect/?url={quote(target, safe='')}" in result


def test_query_backslash_target_is_accepted_by_warning_page(app: Flask) -> None:
    """A rewritten link whose query carries a backslash must not strand
    the recipient: the warning page refuses any target with a literal
    backslash, so the target percent-encodes it, and decoding the
    query value at the receiving site restores the original data."""
    html = '<a href="//evil.example/page?q=a\\b#frag\\c">Click</a>'
    result = process_html_links(html)
    encoded = result.split("/redirect/?url=")[1].split('"')[0]
    target = unquote(encoded)
    assert "\\" not in target
    assert parse_qs(urlparse(target).query) == {"q": ["a\\b"]}
    assert unquote(urlparse(target).fragment) == "frag\\c"


def test_rewritten_target_decodes_html_entities(app: Flask) -> None:
    """The href as written in HTML carries ``&amp;`` for a query separator;
    the redirect target must be the URL the browser would have followed,
    with a plain ``&``."""
    html = '<a href="https://evil.example/?a=1&amp;b=2">Click</a>'
    result = process_html_links(html)
    target = "https://evil.example/?a=1&b=2"
    assert f"/redirect/?url={quote(target, safe='')}" in result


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


def test_normalize_strips_leading_and_trailing_c0_controls(app: Flask) -> None:
    """The WHATWG URL parser removes leading/trailing C0 controls and
    space before parsing, so normalization must too; a C0 control inside
    the URL is not removed and stays."""
    assert normalize_redirect_url("\x01//evil.example/page") == "//evil.example/page"
    assert (
        normalize_redirect_url(" \x01\x1fhttps://evil.example/page\x02")
        == "https://evil.example/page"
    )
    assert normalize_redirect_url("%09\x01//evil.example") == "//evil.example"
    assert (
        normalize_redirect_url("https://evil.example/pa\x01th")
        == "https://evil.example/pa\x01th"
    )


def test_leading_c0_controls_do_not_change_safety(app: Flask) -> None:
    assert not is_safe_redirect_url("\x01//evil.example/x")
    assert not is_safe_redirect_url("\x01https://evil.example/x")
    assert is_safe_redirect_url("\x01https://superset.example.com/dashboard/1")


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
