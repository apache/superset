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
Validate the display metadata a semantic layer provider declares.

A provider's logo must come from Superset itself, never from a remote host, so
that registering a third-party extension cannot make the browser fetch remote
images. An extension names an image inside its own frontend bundle; a provider
built into Superset names an image under the host's ``/static/`` path.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import quote

logger: logging.Logger = logging.getLogger(__name__)

LOGO_SUFFIXES: tuple[str, ...] = (".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp")

# One or more slash-separated segments of plain file-name characters. Anything
# else (schemes, "%" escapes, backslashes, whitespace, control or non-ASCII
# characters, query strings, fragments) can make a browser resolve the path
# somewhere other than the file it names, so it is refused outright.
_PLAIN_PATH: re.Pattern[str] = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")

# Paths below these segments of the extension route reach the extension
# storage API instead of the bundle (see ``superset/extensions/storage/api.py``).
_RESERVED_FIRST_SEGMENTS: frozenset[str] = frozenset({"storage"})


@dataclass(frozen=True)
class ExtensionRef:
    """The extension that registers a provider, as named in its manifest."""

    publisher: str
    name: str
    version: str


def _is_image_path(path: str) -> bool:
    """Whether ``path`` is a plain relative path to an image file."""
    return (
        _PLAIN_PATH.fullmatch(path) is not None
        # The bundle loader drops any file whose path contains "..".
        and ".." not in path
        and all(segment != "." for segment in path.split("/"))
        and path.lower().endswith(LOGO_SUFFIXES)
    )


def resolve_extension_logo(logo: str, extension: ExtensionRef) -> str | None:
    """
    Resolve an image path inside an extension's bundle to the URL serving it.

    ``logo`` is relative to the bundle's ``frontend/dist`` directory, for example
    ``images/logo.svg``. The extension route caches files for a year, so the URL
    carries the extension version to make a new release fetch the new image.
    Returns ``None`` when the path is not an image inside the bundle.
    """
    if not _is_image_path(logo):
        return None
    if logo.split("/", 1)[0] in _RESERVED_FIRST_SEGMENTS:
        return None
    return (
        f"/api/v1/extensions/{quote(extension.publisher, safe='')}/"
        f"{quote(extension.name, safe='')}/{logo}"
        f"?v={quote(extension.version, safe='')}"
    )


def resolve_host_logo(logo: str) -> str | None:
    """
    Accept a built-in provider's logo when it is an image under ``/static/``.

    Returns ``None`` for anything else, including other paths on this host.
    """
    prefix: str = "/static/"
    if not logo.startswith(prefix) or not _is_image_path(logo[len(prefix) :]):
        return None
    return logo


def resolve_logo_url(
    logo: object,
    layer_id: str,
    extension: ExtensionRef | None,
) -> str | None:
    """
    Resolve a declared logo, or log why it was refused and return ``None``.

    A refused logo only removes the logo; the provider still registers.
    """
    if logo is None:
        return None
    if not isinstance(logo, str):
        url: str | None = None
    elif extension is not None:
        url = resolve_extension_logo(logo, extension)
    else:
        url = resolve_host_logo(logo)
    if url is None:
        expected: str = (
            "an image path inside the extension's frontend bundle"
            if extension is not None
            else "an image path under /static/"
        )
        logger.warning(
            "Ignoring logo %r for semantic layer %r: the logo must be %s",
            logo,
            layer_id,
            expected,
        )
    return url


def clean_short_name(short_name: object, layer_id: str) -> str | None:
    """Return a usable short name, or ``None`` with a warning when it is not text."""
    if short_name is None:
        return None
    if isinstance(short_name, str) and short_name.strip():
        return short_name.strip()
    logger.warning(
        "Ignoring short_name %r for semantic layer %r: it must be non-empty text",
        short_name,
        layer_id,
    )
    return None
