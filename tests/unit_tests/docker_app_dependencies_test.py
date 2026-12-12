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
import re
import subprocess
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement


@pytest.mark.parametrize(
    "relative_path",
    [
        "docker/install-app-dependencies.sh",
        "tests/unit_tests/docker_app_dependencies_test.py",
    ],
)
def test_dependency_installation_files_have_asf_headers(relative_path: str) -> None:
    repository = Path(__file__).resolve().parents[2]
    header = "\n".join((repository / relative_path).read_text().splitlines()[:20])
    assert "Licensed to the Apache Software Foundation (ASF)" in header
    assert "http://www.apache.org/licenses/LICENSE-2.0" in header


def test_docker_dependency_layer_preserves_source_cache() -> None:
    """Source-only edits must not invalidate dependency or downstream layers."""
    repository = Path(__file__).resolve().parents[2]
    dockerfile = (repository / "Dockerfile").read_text()
    layers = [
        layer.replace("\\\n", " ")
        for layer in re.findall(r"^RUN (?:.*\\\n)*.*", dockerfile, re.MULTILINE)
        if "/app/docker/install-app-dependencies.sh" in layer
    ]
    assert len(layers) == 1
    assert "type=bind" not in layers[0]
    dependency_layer = dockerfile.index("/app/docker/install-app-dependencies.sh")
    assert dockerfile.index("COPY pyproject.toml") < dependency_layer
    assert dockerfile.index("COPY superset-core superset-core") < dependency_layer
    assert (
        "COPY requirements/base.txt requirements/base.in requirements/"
        in (dockerfile[:dependency_layer])
    )
    assert dependency_layer < dockerfile.index("COPY superset superset")


@pytest.mark.parametrize("metadata", [False, True])
def test_dependency_installation_selects_interpreter_contract(metadata: bool) -> None:
    """Use metadata only for interpreters newer than the generated lock baseline."""
    repository = Path(__file__).resolve().parents[2]
    script = (repository / "docker/install-app-dependencies.sh").read_text()
    script = script.replace("/app/docker/pip-install.sh", "printf '%s\\n'").replace(
        "python -c 'import sys; raise SystemExit(sys.version_info < (3, 15))'",
        "true" if metadata else "false",
    )
    result = subprocess.run(
        ["/bin/bash", "-s"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
    )
    arguments = result.stdout.splitlines()
    assert arguments[0] == "--requires-build-essential"
    if metadata:
        assert arguments[1:] == [
            "--no-sources",
            "-e",
            "./superset-core",
            "-r",
            "pyproject.toml",
            "-r",
            "requirements/base.in",
        ]
    else:
        assert arguments[1:] == ["-r", "requirements/base.txt"]


def test_cli_dependency_is_declared() -> None:
    """The CLI must not rely on a test environment to supply rich."""
    repository = Path(__file__).resolve().parents[2]
    project = tomllib.loads((repository / "pyproject.toml").read_text())
    dependency_names = [
        Requirement(dependency).name
        for dependency in project["project"]["dependencies"]
    ]
    assert dependency_names.count("rich") == 1


@pytest.mark.parametrize("installer_exit", [0, 1])
def test_dependency_installation_propagates_errors(installer_exit: int) -> None:
    """Propagate installation failures instead of hiding a broken dependency layer."""
    repository = Path(__file__).resolve().parents[2]
    script = (repository / "docker/install-app-dependencies.sh").read_text()
    script = script.replace(
        "python -c 'import sys; raise SystemExit(sys.version_info < (3, 15))'",
        "true",
    ).replace("/app/docker/pip-install.sh", "install_dependencies")
    result = subprocess.run(
        ["/bin/bash", "-s"],
        input=f"install_dependencies() {{ return {installer_exit}; }}\n" + script,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == installer_exit
