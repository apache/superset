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
"""Tests for ``scripts/check-env.py``.

The script's name is not a valid module name, so it is loaded via importlib
from its file path.
"""

import importlib.util
from pathlib import Path

import pytest
from click.testing import CliRunner
from packaging.version import Version

from superset.utils import json

_SCRIPT_PATH = Path(__file__).resolve().parents[3] / "scripts" / "check-env.py"
_spec = importlib.util.spec_from_file_location("check_env", _SCRIPT_PATH)
assert _spec is not None, f"Could not load {_SCRIPT_PATH}"
assert _spec.loader is not None, f"No loader on spec for {_SCRIPT_PATH}"
check_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_env)

PYTHON_313_ONLY = (Version("3.13.0"), Version("3.13.999"))


@pytest.mark.parametrize(
    ("version", "status"),
    [
        ("3.13.5", "✅ Ideal"),
        ("3.12.9", "❌ Unsupported"),
        # Above the supported maximum: requires-python is capped at <3.14.
        ("3.14.0", "❌ Unsupported"),
    ],
)
def test_python_version_status_respects_both_bounds(version: str, status: str) -> None:
    requirement = check_env.Requirement(
        "python",
        PYTHON_313_ONLY,
        PYTHON_313_ONLY,
        "backend",
        f"echo Python {version}",
    )
    assert requirement.status == status


def test_version_between_ideal_and_supported_max_is_supported() -> None:
    requirement = check_env.Requirement(
        "docker",
        (Version("20.10.0"), Version("999.999.999")),
        (Version("19.0.0"), Version("999.999.999")),
        "docker",
        "echo Docker version 19.3.0",
    )
    assert requirement.status == "🟡 Supported"


def test_node_required_by_the_frontend_is_not_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--frontend`` accepts the Node major that ``package.json`` requires."""
    package_json = _SCRIPT_PATH.parents[1] / "superset-frontend" / "package.json"
    required = json.loads(package_json.read_text())["engines"]["node"].lstrip("^~>=")
    monkeypatch.setattr(
        check_env.Requirement, "get_version", lambda self: f"v{required}"
    )
    monkeypatch.setattr(check_env, "check_memory", lambda min_gb: "✅ Memory")
    # Host probes, which vary by machine and are not under test.
    monkeypatch.setattr(check_env, "get_cpu_info", lambda: "CPU")
    monkeypatch.setattr(check_env, "get_docker_platform", lambda: "Docker")

    result = CliRunner().invoke(check_env.main, ["--frontend"])

    node_line = next(line for line in result.output.splitlines() if " node " in line)
    assert not node_line.startswith("❌"), node_line
