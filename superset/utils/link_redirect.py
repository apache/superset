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

    The returned target carries a canonical scheme and authority: the
    redirect warning page refuses protocol-relative and backslash targets,
    so handing it the href as written would strand the recipient on a
    blocked page instead of warning them. A protocol-relative href takes
    the scheme of the redirect base, which is the scheme the deployment
    itself is reached over. The remainder (path, query and fragment) is
    kept as written, though: the normalized form exists to classify the
    host the way a browser would, and emitting it would silently drop
    percent-encoded TAB/LF/CR data from the query (a prefilled issue
    body, say) and turn query/fragment backslashes into slashes. Only
    backslashes in the path become slashes, because that is how a
    browser reads them there; backslashes in the query and fragment are
    percent-encoded, which keeps the data intact for the receiving
    site while sparing the recipient a warning page that refuses any
    target carrying a literal backslash. Literal TAB/LF/CR are dropped,
    because a browser removes those wherever they appear.

    Internal and relative hrefs return ``None`` and are left untouched;
    that includes a link already pointing at this deployment's own
    redirect page, so no separate double-redirect guard is needed. An
    external URL whose path merely contains a ``/redirect/`` segment is
    still external and is rewritten like any other. An href whose
    authority :func:`urllib.parse.urlparse` rejects outright (an
    unterminated IPv6 literal, say) also returns ``None``: leaving that
    one href as written must not stop every other link in the email from
    being rewritten.
    """
    # The href as written in HTML encodes characters such as the query
    # separator (``&amp;``); decode before classifying so the target is
    # the URL the browser would have followed.
    decoded = html.unescape(href.strip())
    normalized = normalize_redirect_url(decoded)
    try:
        parsed = urlparse(normalized)
    except ValueError:
        return None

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
    remainder = _written_remainder(decoded, bool(parsed.scheme), authority)
    if remainder is None:
        remainder = rest[len(authority) :]
    return f"{scheme}://{authority}{remainder}"


def _written_remainder(
    decoded: str,
    has_scheme: bool,
    authority: str,
) -> str | None:
    """
    Return the path/query/fragment of *decoded* as written, or ``None``.

    The scheme and authority come from the normalized form; this finds
    where that same authority ends in the href as written so the
    remainder can be kept verbatim. Spellings that only separate with
    help from normalization (a percent-encoded TAB before the slashes of
    a protocol-relative href, say) are walked over the same characters
    normalization removes. When the authority as written does not line up
    with the normalized one, the remainder is not separable and ``None``
    tells the caller to fall back to the normalized remainder.
    """
    # Literal TAB/LF/CR are removed by browsers wherever they appear, so
    # they are not part of the remainder as a browser reads it either.
    written = _strip_edge_controls(decoded).translate({9: None, 10: None, 13: None})

    index = 0
    if has_scheme:
        colon = written.find(":")
        if colon == -1:
            return None
        index = colon + 1
    # Walk over the slashes (or backslashes) that introduce the authority,
    # plus anything normalization removes from between them.
    while index < len(written):
        if written[index] in "/\\" or ord(written[index]) <= 0x20:
            index += 1
        elif written[index : index + 3].lower() in ("%09", "%0a", "%0d"):
            index += 3
        else:
            break
    end = index
    while end < len(written) and written[end] not in "/\\?#":
        end += 1
    written_authority = _URL_STRIPPED_CONTROL_CHARS.sub("", written[index:end])
    if written_authority != authority:
        return None

    return _convert_path_backslashes(written[end:])


def _convert_path_backslashes(remainder: str) -> str:
    """Canonicalise backslashes in *remainder* for the warning page.

    Backslashes are slashes in the path of a special-scheme URL, but
    literal characters in the query and fragment. Path backslashes
    become slashes, as a browser reads them; query and fragment
    backslashes are percent-encoded, so the data reaches the receiving
    site unchanged once decoded, while the warning page -- which
    refuses any target carrying a literal backslash -- still offers
    its Continue flow instead of stranding the recipient.
    """
    split = len(remainder)
    for delimiter in ("?", "#"):
        position = remainder.find(delimiter)
        if position != -1:
            split = min(split, position)
    return remainder[:split].replace("\\", "/") + remainder[split:].replace("\\", "%5C")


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


def _strip_edge_controls(url: str) -> str:
    """
    Remove leading/trailing C0 controls and whitespace from *url*.

    The WHATWG URL parser removes leading/trailing C0 controls and space
    before parsing. ``str.strip()`` alone leaves most C0 controls in
    place, so a href like ``\\x01//host`` would not read as
    protocol-relative here even though the recipient's browser navigates
    to ``//host``; and urllib, which does skip leading C0 controls when
    reading the scheme, would report ``https`` for ``\\x01https://host``
    while the string still carries the control character. A plain scan
    from both ends keeps this linear in the length of the URL.
    """
    start = 0
    end = len(url)
    while start < end and (url[start].isspace() or ord(url[start]) <= 0x1F):
        start += 1
    while end > start and (url[end - 1].isspace() or ord(url[end - 1]) <= 0x1F):
        end -= 1
    return url[start:end]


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
    stripped = _strip_edge_controls(url)
    stripped = _URL_STRIPPED_CONTROL_CHARS.sub("", stripped)
    stripped = _strip_edge_controls(stripped)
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
