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
Utilities for processing links in alert/report emails.

External links are rewritten to go through a redirect warning page so that
recipients see a confirmation before navigating to an external site.
"""

import html
import logging
import re
from urllib.parse import quote, urlparse

from flask import current_app

logger = logging.getLogger(__name__)

# Matches href="..." in anchor tags (both single and double quotes)
_HREF_RE = re.compile(
    r"""(<a\s[^>]*?href\s*=\s*)(["'])(.*?)\2""",
    re.IGNORECASE | re.DOTALL,
)


def _get_base_hosts() -> set[str]:
    """Return the set of hosts that are considered internal (lower-cased)."""
    hosts: set[str] = set()
    for key in ("WEBDRIVER_BASEURL_USER_FRIENDLY", "WEBDRIVER_BASEURL"):
        url = current_app.config.get(key, "")
        if url:
            parsed = urlparse(url)
            if parsed.scheme and parsed.netloc:
                hosts.add(parsed.netloc.lower())
    return hosts


def _get_redirect_base() -> str:
    """Return the base URL used to build redirect links."""
    for key in ("WEBDRIVER_BASEURL_USER_FRIENDLY", "WEBDRIVER_BASEURL"):
        url = current_app.config.get(key, "")
        if url:
            return url.rstrip("/")
    return ""


def _canonical_external_target(
    href: str,
    base_hosts: set[str],
    default_scheme: str,
) -> str | None:
    """
    Return the absolute http(s) URL *href* navigates to, if it is external.

    The href is read the way a browser reads it, not the way
    :func:`urllib.parse.urlparse` does. A protocol-relative href
    (``//host/path``) and its backslash spellings (``\\\\host/path``,
    ``/\\host/path``) name a host despite carrying no scheme, and a
    special-scheme href with missing slashes (``https:host/path``) names
    one despite carrying no authority for urlparse to find. Checking only
    ``scheme in ("http", "https") and netloc`` lets every one of those
    spellings reach the recipient unwarned.

    The returned target is canonicalised to an absolute http(s) URL: the
    redirect warning page refuses protocol-relative and backslash targets,
    so handing it the href as written would strand the recipient on a
    blocked page instead of warning them. A protocol-relative href takes
    the scheme of the redirect base, which is the scheme the deployment
    itself is reached over.

    Internal and relative hrefs return ``None`` and are left untouched;
    that includes a link already pointing at this deployment's own
    redirect page, so no separate double-redirect guard is needed. An
    external URL whose path merely contains a ``/redirect/`` segment is
    still external and is rewritten like any other.
    """
    # The href as written in HTML encodes characters such as the query
    # separator (``&amp;``); decode before classifying so the target is
    # the URL the browser would have followed.
    normalized = normalize_redirect_url(html.unescape(href.strip()))
    parsed = urlparse(normalized)

    if parsed.scheme in ("http", "https"):
        scheme = parsed.scheme
        rest = normalized[len(scheme) + 1 :].lstrip("/")
    elif not parsed.scheme and normalized.startswith("//"):
        scheme = default_scheme
        rest = normalized.lstrip("/")
    else:
        return None

    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if not authority or authority.lower() in base_hosts:
        return None
    return f"{scheme}://{rest}"


def _replace_href(
    match: re.Match[str],
    base_hosts: set[str],
    redirect_base: str,
) -> str:
    """Regex replacer: rewrite external hrefs to go through the redirect page."""
    prefix, quote_char, href = match.group(1), match.group(2), match.group(3)

    default_scheme = urlparse(redirect_base).scheme or "https"
    target = _canonical_external_target(href, base_hosts, default_scheme)
    if target is None:
        return match.group(0)

    redirect_url = f"{redirect_base}/redirect/?url={quote(target, safe='')}"
    return f"{prefix}{quote_char}{redirect_url}{quote_char}"


def process_html_links(html_content: str) -> str:
    """
    Rewrite external links in *html_content* to go through the redirect page.

    Internal links (matching the configured base URL hosts) are left untouched.
    """
    if not html_content or not html_content.strip():
        return html_content

    if not current_app.config.get("ALERT_REPORTS_ENABLE_LINK_REDIRECT", True):
        return html_content

    base_hosts = _get_base_hosts()
    if not base_hosts:
        logger.warning("No base URL configured, skipping link redirect processing")
        return html_content

    redirect_base = _get_redirect_base()
    if not redirect_base:
        return html_content

    try:
        return _HREF_RE.sub(
            lambda m: _replace_href(m, base_hosts, redirect_base),
            html_content,
        )
    except Exception:
        logger.warning("Failed to process HTML links", exc_info=True)
        return html_content


# Characters that browsers remove from URLs during parsing per the WHATWG
# URL spec (TAB, LF, CR). Both literal and percent-encoded forms must be
# stripped before any structural check, otherwise a path like
# ``/%09///host`` slips past a leading-``//`` guard because the percent-
# encoded TAB only disappears after the browser parses the URL.
_URL_STRIPPED_CONTROL_CHARS = re.compile(r"[\t\n\r]|%09|%0[ADad]")

# Leading/trailing C0 controls and space, which the WHATWG URL parser also
# removes before parsing. ``str.strip()`` alone leaves most C0 controls in
# place, so a href like ``\x01//host`` would not read as protocol-relative
# here even though the recipient's browser navigates to ``//host``; and
# urllib, which does skip leading C0 controls when reading the scheme,
# would report ``https`` for ``\x01https://host`` while the string still
# carries the control character.
_URL_EDGE_CONTROL_CHARS = re.compile(r"^[\s\x00-\x1f]+|[\s\x00-\x1f]+$")


def normalize_redirect_url(url: str) -> str:
    """
    Return *url* in the form a browser will parse it, so the safety check and
    the value that is ultimately emitted agree on a single string.

    Browsers (per the WHATWG URL spec) remove leading/trailing C0 controls
    and space, drop the TAB/LF/CR characters that the URL parser removes
    (plus their percent-encoded forms, which some browsers also strip when
    following a ``Location`` header), and treat backslashes as forward
    slashes in special schemes, while urllib does neither consistently.
    Applying these transformations up front means
    :func:`is_safe_redirect_url` inspects the same string a caller should
    emit, rather than a stricter normalized form diverging from a looser
    original.
    """
    # Strip the edges again after removing TAB/LF/CR: deleting a
    # percent-encoded TAB at the edge can expose a C0 control behind it
    # (``%09\x01//host``), which the browser would then also remove.
    stripped = _URL_EDGE_CONTROL_CHARS.sub("", url)
    stripped = _URL_STRIPPED_CONTROL_CHARS.sub("", stripped)
    stripped = _URL_EDGE_CONTROL_CHARS.sub("", stripped)
    return stripped.replace("\\", "/")


def is_safe_redirect_url(url: str) -> bool:
    """
    Return True if *url* is an internal Superset URL (safe to redirect to
    without showing a warning).

    The URL is first run through :func:`normalize_redirect_url`; callers that
    act on a safe result must emit that same normalized form so the check and
    the emission agree.
    """
    if not url or not url.strip():
        return False

    normalized = normalize_redirect_url(url)

    # Block protocol-relative URLs (any leading mix of slash and backslash)
    if normalized.startswith("//"):
        return False

    parsed = urlparse(normalized)

    # Relative paths are safe
    if not parsed.scheme and not parsed.netloc:
        return True

    # Only allow http(s)
    if parsed.scheme not in ("http", "https"):
        return False

    base_hosts = _get_base_hosts()
    if not base_hosts:
        return False

    return parsed.netloc.lower() in base_hosts
