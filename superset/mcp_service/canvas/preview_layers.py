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

"""What a widget preview reads besides its query, kept to a known shape.

A preview can say what a drawn widget shows: ``outline``, the widget as text
in the YAML shape of Playwright's aria snapshots, and ``checks``, the problems
the inspect kit (``canvas.inspectWidget``) finds. Whoever drew the widget, a
widget renderer or a browser, these helpers accept only those shapes and keep
them small enough for an agent to read.
"""

from __future__ import annotations

from typing import Any, Literal

Layer = Literal["outline", "checks", "image"]

CHECK_KINDS = frozenset({"empty", "overflow", "clipped", "error", "busy"})
MAX_CHECKS = 20
MAX_CHECK_LENGTH = 300
MAX_OUTLINE_LINES = 400
MAX_OUTLINE_CHARS = 40_000


def checks_of(found: Any) -> list[dict[str, str]] | None:
    """Checks with a known ``kind`` and a ``message``, the rest dropped.

    None when ``found`` isn't a list, so a reader that sent none is told
    apart from one that found nothing.
    """
    if not isinstance(found, list):
        return None
    return [
        {"kind": check["kind"], "message": check["message"][:MAX_CHECK_LENGTH]}
        for check in found
        if isinstance(check, dict)
        and check.get("kind") in CHECK_KINDS
        and isinstance(check.get("message"), str)
    ][:MAX_CHECKS]


def outline_of(found: Any) -> str | None:
    """An outline as text, a long one, such as a big table's, shortened."""
    if not isinstance(found, str) or not found.strip():
        return None
    lines = found.splitlines()
    kept: list[str] = []
    size = 0
    for line in lines[:MAX_OUTLINE_LINES]:
        size += len(line) + 1
        if size > MAX_OUTLINE_CHARS:
            break
        kept.append(line)
    if len(kept) == len(lines):
        return found
    return "\n".join([*kept, f"# {len(lines) - len(kept)} more lines not shown"])
