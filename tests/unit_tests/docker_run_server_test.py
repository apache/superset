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
"""Tests for ``docker/entrypoints/run-server.sh``."""

import os
import subprocess
from pathlib import Path

import pytest

RUN_SERVER = (
    Path(__file__).resolve().parents[2] / "docker" / "entrypoints" / "run-server.sh"
)


def _gunicorn_bind(tmp_path: Path, superset_port: str | None) -> str:
    """Run the entrypoint against a stub gunicorn and return its --bind value."""
    stub = tmp_path / "gunicorn"
    stub.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n')
    stub.chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "FLASK_APP": "x"}
    if superset_port is not None:
        env["SUPERSET_PORT"] = superset_port
    result = subprocess.run(  # noqa: S603
        ["bash", str(RUN_SERVER)],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    args = result.stdout.splitlines()
    return args[args.index("--bind") + 1]


@pytest.mark.parametrize(
    ("superset_port", "expected"),
    [
        (None, "0.0.0.0:8088"),
        ("9000", "0.0.0.0:9000"),
        # A Kubernetes Service named "superset" injects this service link
        ("tcp://10.0.0.1:8088", "0.0.0.0:8088"),
    ],
)
def test_run_server_bind_port(
    tmp_path: Path, superset_port: str | None, expected: str
) -> None:
    assert _gunicorn_bind(tmp_path, superset_port) == expected
