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
"""Policy shared by widget discovery, authoring and Canvas data requests."""

from __future__ import annotations

import re
from typing import Any

from flask import has_app_context

SANDBOX_TYPE = "superset.sandboxed_html"
BINDING_NAME = r"^[A-Za-z][A-Za-z0-9_]{0,63}$"


def sandbox_enabled() -> bool:
    from superset import is_feature_enabled

    return (
        has_app_context()
        and is_feature_enabled("CANVAS")
        and is_feature_enabled("SANDBOXED_WIDGETS")
    )


def can_author_sandbox() -> bool:
    from superset import security_manager

    return sandbox_enabled() and security_manager.can_access(
        "can_write", "SandboxedWidget"
    )


def require_sandbox_author() -> None:
    if not can_author_sandbox():
        raise ValueError("Sandboxed HTML requires can_write on SandboxedWidget")


def sandbox_warnings(props: dict[str, Any]) -> list[str]:
    """Authoring hints only. Computed names and URLs may be missed."""
    source = props["source"]
    warnings = []
    if re.search(r"https?://|(?:src|href)\s*=\s*['\"]//", source, re.I):
        warnings.append("External resources are blocked. Use inline CSS and scripts.")
    aliases = {"supersetWidget"}
    aliases.update(
        re.findall(
            r"\b(?:const|let|var)\s+([\w$]+)\s*=\s*window\.supersetWidget\s*(?:;|$)",
            source,
            re.MULTILINE,
        )
    )
    names = {
        name
        for receiver, name in re.findall(
            r"""(?<![\w$])([\w$]+)\.data\(\s*['"](\w+)['"]""", source
        )
        if receiver in aliases
    }
    for name in sorted(names - props.get("bindings", {}).keys())[:10]:
        warnings.append(f"Unknown binding: {name[:64]}")
    return warnings
