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

A widget renderer can say what a drawn widget shows: ``outline``, the widget as
text in the YAML shape of Playwright's aria snapshots, and ``checks``, the
problems it shows. Whatever a renderer sends, these helpers accept only those
shapes and keep them small enough for an agent to read.
"""

from __future__ import annotations

from typing import Any, get_args, Literal

from superset.utils import json

Layer = Literal["outline", "checks", "image"]
CheckKind = Literal["empty", "overflow", "clipped", "error", "busy"]

CHECK_KINDS = frozenset(get_args(CheckKind))
MAX_CHECKS = 20
MAX_CHECK_LENGTH = 300
MAX_OUTLINE_LINES = 400
# Bytes of the tool's response, JSON with every non-ASCII character escaped to
# six bytes. Together they stay well under the response size guard, which
# refuses a whole preview that goes over.
MAX_CHECKS_BYTES = 8_000
MAX_OUTLINE_BYTES = 20_000


def checks_of(found: Any) -> list[dict[str, str]] | None:
    """Checks with a known ``kind`` and a ``message``, the rest dropped.

    None when ``found`` isn't a list, or none of its entries is a check, so a
    reader that sent nothing usable is told apart from one that found nothing.
    """
    if not isinstance(found, list):
        return None
    checks: list[dict[str, str]] = []
    size = 0
    for check in found:
        if not (
            isinstance(check, dict)
            and isinstance(check.get("kind"), str)
            and check["kind"] in CHECK_KINDS
            and isinstance(check.get("message"), str)
        ):
            continue
        kept = {"kind": check["kind"], "message": check["message"][:MAX_CHECK_LENGTH]}
        size += len(json.dumps(kept))
        if len(checks) == MAX_CHECKS or size > MAX_CHECKS_BYTES:
            break
        checks.append(kept)
    return checks if checks or not found else None


def _response_size(text: str) -> int:
    """``text``'s size inside the tool's JSON response, its quotes left out."""
    return len(json.dumps(text)) - len('""')


def outline_of(found: Any) -> str | None:
    """An outline as text, a long one, such as a big table's, shortened."""
    if not isinstance(found, str) or not found.strip():
        return None
    lines = found.splitlines()
    kept: list[str] = []
    size = 0
    for line in lines[:MAX_OUTLINE_LINES]:
        size += _response_size(f"{line}\n")
        if size > MAX_OUTLINE_BYTES:
            break
        kept.append(line)
    if len(kept) == len(lines):
        return found
    left_out = len(lines) - len(kept)
    more = f"# {left_out} more {'line' if left_out == 1 else 'lines'} not shown"
    return "\n".join([*kept, more])
