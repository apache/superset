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
Resolve the logo a semantic layer provider declares into a URL the UI can load.

A provider's logo must come from Superset itself, never from a remote host, so
that registering a third-party extension cannot make the browser fetch remote
images. An extension names a file inside its own frontend bundle; a provider
built into Superset names a static path on the host.
"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath
from urllib.parse import quote

logger = logging.getLogger(__name__)

LOGO_SUFFIXES = frozenset({".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp"})

# Characters that make a path mean something other than a file in the bundle:
# a scheme or drive (":"), a Windows separator, a query or a fragment.
_FORBIDDEN_CHARACTERS = frozenset(":\\?#")


def _is_plain_relative_path(path: str) -> bool:
    """Whether ``path`` names a file below a directory, without escaping it."""
    if not path or path.startswith("/") or _FORBIDDEN_CHARACTERS & set(path):
        return False
    parts = path.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def resolve_extension_logo(logo: str, publisher: str, name: str) -> str | None:
    """
    Resolve a logo path inside an extension's bundle to the URL serving it.

    ``logo`` is relative to the bundle's ``frontend/dist`` directory, for example
    ``images/logo.svg``. Returns ``None`` when the path is not an image inside
    the bundle.
    """
    if (
        not _is_plain_relative_path(logo)
        or PurePosixPath(logo).suffix.lower() not in LOGO_SUFFIXES
    ):
        return None
    return (
        f"/api/v1/extensions/{quote(publisher, safe='')}/{quote(name, safe='')}/"
        f"{quote(logo)}"
    )


def resolve_host_logo(logo: str) -> str | None:
    """
    Accept a built-in provider's logo when it is a static path on this host.

    Returns ``None`` for anything that could reach another origin.
    """
    if not logo.startswith("/") or not _is_plain_relative_path(logo[1:]):
        return None
    return logo


def resolve_logo_url(
    logo: str | None,
    layer_id: str,
    publisher: str | None = None,
    name: str | None = None,
) -> str | None:
    """
    Resolve a declared logo, or log why it was refused and return ``None``.

    Pass ``publisher`` and ``name`` for a provider registered by an extension.
    A refused logo only removes the logo; the provider still registers and the
    UI shows its generic icon.
    """
    if logo is None:
        return None
    if not isinstance(logo, str):
        url = None
        expected = "a string"
    elif publisher is not None and name is not None:
        url = resolve_extension_logo(logo, publisher, name)
        expected = "an image path inside the extension's frontend bundle"
    else:
        url = resolve_host_logo(logo)
        expected = "a static path on this host"
    if url is None:
        logger.warning(
            "Ignoring logo %r for semantic layer %s: the logo must be %s",
            logo,
            layer_id,
            expected,
        )
    return url
