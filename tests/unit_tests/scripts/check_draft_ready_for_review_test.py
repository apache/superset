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
from pathlib import Path

import pytest

from scripts import check_draft_ready_for_review as lint

JOB_GATE = """
jobs:
  test:
    if: github.event_name != 'pull_request' || !github.event.pull_request.draft
    runs-on: ubuntu-latest
    steps:
      - run: echo hi
"""

STEP_GATE = """
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - name: Heavy step
        if: ${{ !github.event.pull_request.draft }}
        run: echo hi
"""

NO_GATE = """
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: echo hi
"""


@pytest.mark.parametrize(
    "workflow",
    [
        "on:\n  pull_request:\n    types: [opened, synchronize, ready_for_review]\n"
        + JOB_GATE,
        "on:\n  pull_request:\n    types: [opened, ready_for_review]\n" + STEP_GATE,
        "on:\n  pull_request_target:\n    types: [ready_for_review]\n" + JOB_GATE,
        "on:\n  push:\n    branches: [master]\n" + JOB_GATE,
        "on: [pull_request]\n" + NO_GATE,
        "on:\n  pull_request:\n    types: [opened]\n" + NO_GATE,
        # Gating mentioned only in a comment doesn't count.
        "on: pull_request\n# skips !github.event.pull_request.draft\n" + NO_GATE,
    ],
)
def test_passes(workflow: str) -> None:
    assert lint.check(workflow) == []


@pytest.mark.parametrize(
    "workflow, expected",
    [
        (
            "on:\n  pull_request:\n    types: [opened, synchronize]\n" + JOB_GATE,
            "job `test`",
        ),
        ("on:\n  pull_request:\n    types: opened\n" + STEP_GATE, "step `Heavy step`"),
        # No `types:` means GitHub's defaults, which lack ready_for_review.
        ("on:\n  pull_request:\n    branches: [master]\n" + JOB_GATE, "(defaults)"),
        ("on: pull_request\n" + JOB_GATE, "(defaults)"),
        ("on: [push, pull_request_target]\n" + JOB_GATE, "pull_request_target"),
        # Bracket-index syntax is the same expression as dot access.
        (
            "on: pull_request\n"
            + JOB_GATE.replace(
                "github.event.pull_request.draft", "github.event['pull_request'].draft"
            ),
            "job `test`",
        ),
        (
            "on: pull_request\n"
            + STEP_GATE.replace(
                "github.event.pull_request.draft",
                'github.event["pull_request"][ "draft" ]',
            ),
            "step `Heavy step`",
        ),
        # GitHub context names are case-insensitive.
        (
            "on: pull_request\n"
            + JOB_GATE.replace(
                "github.event.pull_request.draft", "github.event.Pull_Request.Draft"
            ),
            "job `test`",
        ),
        # GitHub matches workflow keys exactly, unlike context names.
        (
            "on:\n  pull_request:\n    types: [opened, Ready_For_Review]\n" + JOB_GATE,
            "job `test`",
        ),
    ],
)
def test_fails(workflow: str, expected: str) -> None:
    problems = lint.check(workflow)
    assert len(problems) == 1
    assert expected in problems[0]


def test_each_pr_trigger_is_checked() -> None:
    workflow = (
        "on:\n"
        "  pull_request:\n    types: [opened, ready_for_review]\n"
        "  pull_request_target:\n    types: [opened]\n" + JOB_GATE
    )
    (problem,) = lint.check(workflow)
    assert problem.startswith("`pull_request_target`")


def test_main_reports_and_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "good.yml"
    good.write_text("on:\n  pull_request:\n    types: [ready_for_review]\n" + JOB_GATE)
    bad = tmp_path / "bad.yml"
    bad.write_text("on: pull_request\n" + JOB_GATE)
    assert lint.main([str(good)]) == 0
    assert lint.main([str(good), str(bad)]) == 1
    assert "bad.yml" in capsys.readouterr().out


def test_repo_workflows_pass() -> None:
    workflows = Path(__file__).parents[3] / ".github" / "workflows"
    files = sorted(workflows.glob("*.y*ml"))
    assert files
    for file in files:
        assert lint.check(file.read_text()) == [], file
