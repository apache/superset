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
Fail when a workflow skips draft PRs but doesn't run on ``ready_for_review``.

A job or step gated on ``github.event.pull_request.draft`` is skipped while
the PR is a draft. If the workflow's ``pull_request`` / ``pull_request_target``
trigger doesn't list ``ready_for_review`` (and no ``types:`` means GitHub's
defaults, which don't include it), marking the PR ready without pushing
starts no new run. The draft run's skipped jobs are then the only results on
the head SHA, and a skipped job satisfies a required check.

Usage: python scripts/check_draft_ready_for_review.py [workflow.yml ...]
(no arguments: every workflow under .github/workflows)
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

DRAFT_EXPR = "pull_request.draft"
PR_EVENTS = ("pull_request", "pull_request_target")
WORKFLOWS_DIR = Path(".github/workflows")


def _triggers(doc: dict[Any, Any]) -> dict[str, Any]:
    # PyYAML reads a bare `on:` key as the boolean True.
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return {event: None for event in on}
    return on if isinstance(on, dict) else {}


def _normalize_if(expr: object) -> str:
    """Convert quoted bracket keys to dot access, remove whitespace, fold case."""
    dotted = re.sub(r"""\[\s*(['"])([^'"]*)\1\s*\]""", r".\2", str(expr))
    return "".join(dotted.split()).lower()


def _draft_gates(doc: dict[Any, Any]) -> list[str]:
    gates = []
    for job_id, job in (doc.get("jobs") or {}).items():
        if not isinstance(job, dict):
            continue
        if DRAFT_EXPR in _normalize_if(job.get("if", "")):
            gates.append(f"job `{job_id}`")
        for i, step in enumerate(job.get("steps") or []):
            if isinstance(step, dict) and DRAFT_EXPR in _normalize_if(
                step.get("if", "")
            ):
                gates.append(f"step `{step.get('name') or step.get('id') or i}`")
    return gates


def check(text: str) -> list[str]:
    """Return problems found in one workflow's YAML text."""
    doc = yaml.safe_load(text)
    if not isinstance(doc, dict):
        return []
    gates = _draft_gates(doc)
    if not gates:
        return []
    problems = []
    for event, config in _triggers(doc).items():
        if event not in PR_EVENTS:
            continue
        types = config.get("types") if isinstance(config, dict) else None
        if isinstance(types, str):
            types = [types]
        if not types or "ready_for_review" not in types:
            problems.append(
                f"`{event}` types {types or '(defaults)'} lack `ready_for_review`, "
                f"but {', '.join(gates)} skip drafts"
            )
    return problems


def main(argv: list[str]) -> int:
    files = [Path(f) for f in argv] or sorted(
        [*WORKFLOWS_DIR.glob("*.yml"), *WORKFLOWS_DIR.glob("*.yaml")]
    )
    failed = False
    for file in files:
        for problem in check(file.read_text()):
            print(f"{file}: {problem}")
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
